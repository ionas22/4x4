"""Telefoane asociate cu panoul (aplicația mobilă).

- Asocierea se face o singură dată: un administrator generează pe panou un cod QR valabil 5 minute;
  telefonul îl scanează, primește un token aleator (păstrat într-un cookie HttpOnly, SameSite=Strict) și
  hub-ul salvează doar hash-ul SHA-256 al token-ului.
- Fiecare telefon are propria sesiune (`PanelAccess` cu `device`): intrarea cu PIN pe telefon nu
  deblochează panoul din casă și invers.
- Telefonul folosește același port HTTP ca panoul (8000), din rețeaua de acasă; fără certificat.
  Rețeaua izolată a Arduino-ului (192.168.4.x) nu are acces.
"""

from __future__ import annotations

import hashlib
import secrets
import socket
import subprocess
import time
from typing import TYPE_CHECKING, Any

from edgeguard.config import utc_now_iso

if TYPE_CHECKING:  # pragma: no cover
    from edgeguard.access import PanelAccess
    from edgeguard.store import SQLiteStore

PAIR_CODE_TTL_SEC = 5 * 60
LAST_SEEN_WRITE_SEC = 60
DEVICE_MODES = ("normal", "accessible")


def local_ips() -> list[str]:
    ips: set[str] = set()
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        ips.update(ip for ip in out.split() if ":" not in ip)
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # nu trimite nimic; doar alege interfața implicită
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ips)


def primary_ip() -> str:
    """Adresa Pi-ului în rețeaua de acasă (nu AP-ul izolat al Arduino-ului, 192.168.4.x)."""
    ips = [ip for ip in local_ips() if not ip.startswith("127.")]
    home = [ip for ip in ips if not ip.startswith("192.168.4.")]
    return (home or ips or ["127.0.0.1"])[0]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class DeviceRegistry:
    def __init__(self, store: "SQLiteStore", kiosk: "PanelAccess") -> None:
        self.store = store
        self.kiosk = kiosk
        self._sessions: dict[int, "PanelAccess"] = {}
        self._pair_codes: dict[str, float] = {}
        self._last_seen_write: dict[int, float] = {}

    # ---------------------------------------------------------------- asociere
    def new_pair_code(self) -> tuple[str, int]:
        now = time.monotonic()
        self._pair_codes = {c: exp for c, exp in self._pair_codes.items() if exp > now}
        code = secrets.token_urlsafe(18)
        self._pair_codes[code] = now + PAIR_CODE_TTL_SEC
        return code, PAIR_CODE_TTL_SEC

    def consume_pair_code(self, code: str) -> bool:
        exp = self._pair_codes.pop(code, None)
        return exp is not None and exp > time.monotonic()

    async def pair(self, name: str, mode: str) -> tuple[dict[str, Any], str]:
        token = secrets.token_urlsafe(32)
        device = await self.store.create_device(name=name, token_hash=hash_token(token), mode=mode)
        return device, token

    # -------------------------------------------------------------- rezolvare
    async def resolve(self, token: str | None) -> "PanelAccess | None":
        """Sesiunea telefonului pentru token-ul din cookie (None dacă e necunoscut sau revocat)."""
        if not token or len(token) > 200:
            return None
        device = await self.store.get_device_by_hash(hash_token(token))
        if device is None:
            return None
        acc = self._sessions.get(device["id"])
        if acc is None:
            acc = self.kiosk.sibling(device)
            self._sessions[device["id"]] = acc
        else:
            acc.device = device  # nume / mod actualizate
        now = time.monotonic()
        if now - self._last_seen_write.get(device["id"], 0.0) >= LAST_SEEN_WRITE_SEC:
            self._last_seen_write[device["id"]] = now
            await self.store.update_device(device["id"], {"last_seen_at": utc_now_iso()})
        return acc

    def session_for(self, device_id: int) -> "PanelAccess | None":
        return self._sessions.get(device_id)

    async def revoke(self, device_id: int) -> bool:
        ok = await self.store.update_device(device_id, {"revoked": True})
        acc = self._sessions.pop(device_id, None)
        if acc is not None:
            acc.logout()
        return ok

    async def set_mode(self, device_id: int, mode: str) -> None:
        await self.store.update_device(device_id, {"mode": mode})
        acc = self._sessions.get(device_id)
        if acc is not None and acc.device is not None:
            acc.device = {**acc.device, "mode": mode}

    def expire_all(self) -> bool:
        changed = False
        for acc in self._sessions.values():
            changed = acc.expire_if_needed() or changed
        return changed
