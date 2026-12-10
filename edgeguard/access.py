"""Niveluri de acces ale panoului (liber / utilizator / admin) deblocate cu cartele RFID.

Panoul rulează pe un singur ecran (kiosk loopback), deci sesiunea este globală pentru hub:
o cartelă scanată la cititor deblochează panoul, iar după `EDGE_PANEL_IDLE_SEC` secunde fără
activitate el revine automat în modul dashboard.

Cât timp nu există nicio cartelă de administrator înrolată în SQLite, panoul este în
„mod configurare" (acces complet), ca prima cartelă de admin să poată fi înregistrată.
Cartelele demonstrative din profiles.json NU deblochează panoul.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import hmac
import os
import secrets
import time
from typing import Any, Literal

from edgeguard.config import logger, utc_now_iso
from edgeguard.store import SQLiteStore

Level = Literal["guest", "user", "admin"]
LEVEL_RANK: dict[str, int] = {"guest": 0, "user": 1, "admin": 2}
LEVEL_LABELS: dict[str, str] = {"guest": "Mod dashboard", "user": "Utilizator", "admin": "Administrator"}
# Rolurile RFID existente -> nivel de acces în panou
ROLE_LEVEL: dict[str, Level] = {"senior": "user", "caregiver": "admin", "parent": "admin"}
ADMIN_ROLES = frozenset(r for r, lvl in ROLE_LEVEL.items() if lvl == "admin")

PIN_MAX_FAILURES = 5
PIN_LOCKOUT_SEC = 60.0
CODE_KV_KEY = "admin_code"
CODE_ITERATIONS = 120_000
# PIN-urile personale (4–8 cifre) au oricum entropie mică; hash-ul doar evită stocarea în clar,
# iar numărul mai mic de iterații ține verificarea sub ~0,5s pe RPi 4 pentru câteva persoane.
PERSON_PIN_ITERATIONS = 20_000
PERSON_ROLES: dict[str, str] = {"child": "Copil", "senior": "Senior", "adult": "Adult"}
# Cât timp rămâne deschisă configurarea cartelelor după introducerea codului de admin
RFID_CONFIG_WINDOW_SEC = 10 * 60.0


def hash_code(code: str, salt: str, iterations: int = CODE_ITERATIONS) -> str:
    return hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), bytes.fromhex(salt), iterations).hex()

# Rute GET permise în modul dashboard (citire)
_GUEST_GET = frozenset(
    {
        "/api/home/state",
        "/api/home/settings",
        "/api/home/weather",
        "/api/home/history",
        "/api/home/events",
        "/api/access",
    }
)
# Rute de comandă permise în modul dashboard (lumini, temperatură, sesiune)
_GUEST_ANY = frozenset(
    {
        "/api/home/lights",
        "/api/home/thermostat",
        "/api/home/vacuum",
        "/api/access/ping",
        "/api/access/logout",
        "/api/access/pin",
        "/api/device/self",
        "/api/sos",
    }
)
# Camerele din planul casei (lumină, climat, jaluzele) — comenzi de bază, ca luminile și termostatul
ROOMS_PREFIX = "/api/home/rooms"
# Medicamentele: nivel utilizator + verificare suplimentară `meds_scope()` (doar vârstnicul sau adminul)
MEDS_PREFIX = "/api/meds"
_USER_PATHS = frozenset(
    {
        "/api/acknowledge",
        "/api/home/settings",
        "/api/home/weather/refresh",
        "/api/home/geocode",
        "/api/vision/frame",
    }
)


def required_level(method: str, path: str) -> Level:
    """Nivelul minim pentru o rută de control loopback; implicit admin pentru orice rută nelistată."""
    if path in ("/", "/ws") or path == "/app" or path.startswith("/app/"):
        return "guest"
    if path in _GUEST_ANY or (method == "GET" and path in _GUEST_GET):
        return "guest"
    if path == ROOMS_PREFIX or path.startswith(ROOMS_PREFIX + "/"):
        return "guest"
    if path.startswith(MEDS_PREFIX):
        return "user"
    if path in _USER_PATHS or path == "/api/notes" or path.startswith("/api/notes/"):
        return "user"
    return "admin"


def has_level(current: str, needed: str) -> bool:
    return LEVEL_RANK.get(current, 0) >= LEVEL_RANK.get(needed, 2)


class _SharedAccessState:
    """Starea comună tuturor ecranelor (kiosk + telefoane): cod de admin, cartele, persoane și
    limitarea încercărilor PIN (5 greșeli pe orice ecran -> blocare 60s peste tot)."""

    def __init__(self) -> None:
        # Codul de admin: salvat ca hash PBKDF2 în SQLite (kv_settings); EDGE_ADMIN_PIN servește doar
        # ca valoare inițială până la setarea unui cod din panou.
        self.env_code = os.environ.get("EDGE_ADMIN_PIN", "").strip()
        self.code_record: dict[str, Any] | None = None
        self.admin_cards_configured = False
        self.pin_failures = 0
        self.pin_locked_until_mono: float | None = None
        self.persons_count = 0


def _shared(name: str) -> property:
    return property(
        lambda self: getattr(self._shared, name),
        lambda self, value: setattr(self._shared, name, value),
    )


class PanelAccess:
    """Sesiunea unui ecran. Kiosk-ul are una; fiecare telefon asociat are propria sesiune (`is_device`)."""

    env_code = _shared("env_code")
    code_record = _shared("code_record")
    admin_cards_configured = _shared("admin_cards_configured")
    pin_failures = _shared("pin_failures")
    pin_locked_until_mono = _shared("pin_locked_until_mono")
    persons_count = _shared("persons_count")

    def __init__(
        self, store: SQLiteStore, shared: _SharedAccessState | None = None, device: dict[str, Any] | None = None
    ) -> None:
        self.store = store
        self._shared = shared or _SharedAccessState()
        # Telefonul asociat căruia îi aparține sesiunea (None = ecranul kiosk)
        self.device = device
        # Telefonul e personal: ieșirea automată poate fi mai lungă decât pe panoul comun.
        idle_key = "EDGE_DEVICE_IDLE_SEC" if device is not None else "EDGE_PANEL_IDLE_SEC"
        self.idle_timeout_sec = float(os.environ.get(idle_key, "") or (900 if device is not None else 300))
        self.rfid_config_until_mono: float | None = None
        self.level: Level = "guest"
        self.session: dict[str, Any] | None = None
        self.expires_mono: float | None = None

    @property
    def is_device(self) -> bool:
        return self.device is not None

    def sibling(self, device: dict[str, Any]) -> "PanelAccess":
        """Sesiune nouă pentru un telefon, cu aceleași reguli comune."""
        return PanelAccess(self.store, self._shared, device=device)

    # ------------------------------------------------------------- stare
    @property
    def setup_mode(self) -> bool:
        return not self.admin_cards_configured

    @property
    def code_configured(self) -> bool:
        return self.code_record is not None or len(self.env_code) >= 4

    async def load_code(self) -> None:
        raw = await self.store.kv_get(CODE_KV_KEY)
        if isinstance(raw, dict) and {"salt", "hash", "iterations"} <= set(raw):
            self.code_record = raw

    async def set_code(self, new_code: str) -> None:
        salt = secrets.token_hex(16)
        record = {"salt": salt, "hash": hash_code(new_code, salt), "iterations": CODE_ITERATIONS, "set_at": utc_now_iso()}
        await self.store.kv_set(CODE_KV_KEY, record)
        self.code_record = record

    def _code_matches(self, code: str) -> bool:
        if self.code_record is not None:
            r = self.code_record
            candidate = hash_code(code, r["salt"], int(r["iterations"]))
            return hmac.compare_digest(candidate, str(r["hash"]))
        if len(self.env_code) >= 4:
            return hmac.compare_digest(code.encode("utf-8"), self.env_code.encode("utf-8"))
        return False

    def verify_code(self, code: str, now_mono: float | None = None) -> Literal["ok", "bad", "locked", "disabled"]:
        """Verifică codul de admin cu limitare: 5 greșeli -> blocare 60s."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        if not self.code_configured:
            return "disabled"
        if self.pin_locked_until_mono is not None and now_mono < self.pin_locked_until_mono:
            return "locked"
        if self._code_matches(code):
            self.pin_failures = 0
            self.pin_locked_until_mono = None
            return "ok"
        self.pin_failures += 1
        if self.pin_failures >= PIN_MAX_FAILURES:
            self.pin_failures = 0
            self.pin_locked_until_mono = now_mono + PIN_LOCKOUT_SEC
            return "locked"
        return "bad"

    def open_rfid_config(self) -> None:
        self.rfid_config_until_mono = time.monotonic() + RFID_CONFIG_WINDOW_SEC

    def rfid_config_open(self, now_mono: float | None = None) -> bool:
        """Configurarea cartelelor e permisă după cod; fără cod setat, doar nivelul admin contează."""
        if not self.code_configured:
            return True
        now_mono = time.monotonic() if now_mono is None else now_mono
        return self.rfid_config_until_mono is not None and now_mono < self.rfid_config_until_mono

    async def refresh_cards(self) -> None:
        cards = await self.store.list_rfid_cards()
        self.admin_cards_configured = any(c["role"] in ADMIN_ROLES for c in cards)

    def expire_if_needed(self, now_mono: float | None = None) -> bool:
        """Revine în modul dashboard la expirarea sesiunii; întoarce True dacă s-a schimbat ceva."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        if self.session is not None and self.expires_mono is not None and now_mono >= self.expires_mono:
            logger.info("Sesiune panou expirată (%s).", self.session.get("label"))
            self.logout()
            return True
        return False

    def effective_level(self, now_mono: float | None = None) -> Level:
        # Modul configurare (fără cartelă de admin) deschide doar ecranul kiosk, nu și telefoanele.
        if self.setup_mode and not self.is_device:
            return "admin"
        self.expire_if_needed(now_mono)
        return self.level

    # ----------------------------------------------------------- sesiune
    def login(self, level: Level, label: str, via: str, uid: str | None = None, role: str | None = None) -> None:
        self.level = level
        self.session = {
            "label": label,
            "via": via,
            "uid": uid,
            "role": role,
            "started_at": utc_now_iso(),
        }
        self.expires_mono = time.monotonic() + self.idle_timeout_sec

    def touch(self) -> None:
        if self.session is not None:
            self.expires_mono = time.monotonic() + self.idle_timeout_sec

    def logout(self) -> None:
        self.level = "guest"
        self.session = None
        self.expires_mono = None
        self.rfid_config_until_mono = None

    def login_card(self, uid: str, role: str, label: str) -> Level | None:
        level = ROLE_LEVEL.get(role)
        if level is None:
            return None
        self.login(level, label, via="rfid", uid=uid, role=role)
        return level

    async def refresh_persons(self) -> None:
        self.persons_count = len(await self.store.list_persons())

    @staticmethod
    def hash_person_pin(pin: str) -> dict[str, Any]:
        salt = secrets.token_hex(16)
        return {
            "pin_salt": salt,
            "pin_hash": hash_code(pin, salt, PERSON_PIN_ITERATIONS),
            "pin_iterations": PERSON_PIN_ITERATIONS,
        }

    async def find_person_by_pin(self, pin: str, exclude_id: int | None = None) -> dict[str, Any] | None:
        persons = await self.store.list_persons(with_secret=True)

        def _match() -> dict[str, Any] | None:
            for p in persons:
                if p["id"] == exclude_id:
                    continue
                candidate = hash_code(pin, p["pin_salt"], int(p["pin_iterations"]))
                if hmac.compare_digest(candidate, p["pin_hash"]):
                    return {k: p[k] for k in ("id", "name", "role")}
            return None

        return await asyncio.to_thread(_match)

    async def pin_conflicts(self, pin: str, exclude_id: int | None = None) -> bool:
        """Un PIN personal trebuie să fie unic și diferit de codul de admin."""
        if self._code_matches(pin):
            return True
        return await self.find_person_by_pin(pin, exclude_id) is not None

    async def check_pin(
        self, pin: str, now_mono: float | None = None
    ) -> tuple[Literal["ok", "bad", "locked", "disabled"], dict[str, Any] | None]:
        """Deblocare din ecranul de blocare: codul de admin (sesiune admin) sau PIN-ul unei persoane
        fără cartelă (sesiune utilizator). Greșelile se numără comun: 5 -> blocare 60s."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        if not self.code_configured and self.persons_count == 0:
            return "disabled", None
        if self.pin_locked_until_mono is not None and now_mono < self.pin_locked_until_mono:
            return "locked", None
        if self.code_configured and self._code_matches(pin):
            self.pin_failures = 0
            self.pin_locked_until_mono = None
            self.login("admin", "Cod administrator", via="pin")
            return "ok", None
        person = await self.find_person_by_pin(pin) if self.persons_count else None
        if person is not None:
            self.pin_failures = 0
            self.pin_locked_until_mono = None
            self.login("user", person["name"], via="person_pin", role=person["role"])
            self.session["person_id"] = person["id"]  # type: ignore[index]
            return "ok", person
        self.pin_failures += 1
        if self.pin_failures >= PIN_MAX_FAILURES:
            self.pin_failures = 0
            self.pin_locked_until_mono = now_mono + PIN_LOCKOUT_SEC
            return "locked", None
        return "bad", None

    def meds_scope(self) -> tuple[Literal["none", "senior", "admin"], int | None]:
        """Cine vede medicamentele: vârstnicul intrat cu PIN-ul lui (doar ale lui) sau administratorul (toate).
        Ceilalți (copii, cartele de utilizator, modul dashboard) nu au acces."""
        level = self.effective_level()
        sess = self.session or {}
        if sess.get("via") == "person_pin" and sess.get("role") == "senior" and sess.get("person_id") is not None:
            return "senior", int(sess["person_id"])
        if level == "admin":
            return "admin", None
        return "none", None

    def camera_allowed(self) -> bool:
        """Camera live: nivel utilizator, dar nu pentru copiii intrați cu PIN."""
        if not has_level(self.effective_level(), "user"):
            return False
        return (self.session or {}).get("role") != "child"

    def snapshot(self) -> dict[str, Any]:
        level = self.effective_level()
        remaining = None
        if self.session is not None and self.expires_mono is not None:
            remaining = max(0, int(self.expires_mono - time.monotonic()))
        return {
            "level": level,
            "level_label": LEVEL_LABELS[level],
            "setup_mode": self.setup_mode,
            "session": dict(self.session) if self.session else None,
            "expires_in_sec": remaining,
            "idle_timeout_sec": int(self.idle_timeout_sec),
            "pin_enabled": self.code_configured or self.persons_count > 0,
            "persons_count": self.persons_count,
            "meds_access": self.meds_scope()[0],
            "device": {k: self.device[k] for k in ("id", "name", "mode")} if self.device else None,
            "camera_allowed": self.camera_allowed(),
            "code_configured": self.code_configured,
            "rfid_config_open": self.rfid_config_open() if level == "admin" else False,
        }


# =============================================================================
# Ruterul de acces: codul existent folosește un singur obiect `access`; cererile venite de la un
# telefon rulează cu sesiunea acelui telefon (contextvar), restul cu sesiunea kiosk-ului.
# =============================================================================

_current_access: contextvars.ContextVar["PanelAccess | None"] = contextvars.ContextVar(
    "edgeguard_current_access", default=None
)


class AccessRouter:
    def __init__(self, kiosk: PanelAccess) -> None:
        object.__setattr__(self, "kiosk", kiosk)

    @property
    def current(self) -> PanelAccess:
        return _current_access.get() or self.kiosk

    @contextlib.contextmanager
    def use(self, acc: "PanelAccess | None"):
        token = _current_access.set(acc)
        try:
            yield acc or self.kiosk
        finally:
            _current_access.reset(token)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.current, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.current, name, value)
