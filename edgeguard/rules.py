"""EdgeGuardHub: motor de reguli, CareLedger RFID, acknowledge, calibrare MQ și stare runtime."""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import HTTPException, WebSocket

from edgeguard.config import (
    AP_CLIENT_WINDOW_SEC,
    GAS_HYSTERESIS_DELTA,
    LOCAL_FALLBACK_STATE_PATH,
    OUTBOX_MAX_BACKOFF_SEC,
    OUTBOX_MAX_RETRIES,
    OUTBOX_RETRY_BACKOFF_SEC,
    PROFILES_PATH,
    RFID_DEBOUNCE_SEC,
    RUNTIME_STATE_PATH,
    SNAPSHOT_ENDPOINT,
    WATCHDOG_DEMO_SEC,
    WATCHDOG_NORMAL_SEC,
    check_wlan0_isolated,
    is_ap_client_ip,
    is_safe_snapshot_path,
    logger,
    utc_now_iso,
)
from edgeguard.models import TelemetryIn, TelemetryOut, VisionIn, VisionOut
from edgeguard.store import SQLiteStore
from edgeguard import workers as _workers


class EdgeGuardHub:
    def __init__(self, store: SQLiteStore) -> None:
        self.store = store
        self._state_lock = threading.Lock()
        self.runtime_state_path: Path = RUNTIME_STATE_PATH
        self.profiles_doc: dict[str, Any] = self._load_profiles()
        self.active_profile: Literal["senior", "child", "caregiver"] = self.profiles_doc.get(
            "active_profile", "senior"
        )
        self.demo_mode: bool = bool(self.profiles_doc.get("demo_mode", False))

        notif = self.profiles_doc.get("notifications", {})
        self.telegram_enabled: bool = bool(notif.get("telegram_enabled", True))
        self.alert_media_policy: Literal["metadata_only", "snapshot_on_critical"] = notif.get(
            "alert_media_policy", "metadata_only"
        )

        # Override dinamic prag MQ-2 per profil (setat prin /api/calibrate_mq și persistat în runtime_state.json)
        self.gas_threshold_override: dict[str, int] = {}

        # Încarcă starea runtime persistată peste valorile implicite din profiles.json (fără a modifica profiles.json)
        self._load_runtime_state()

        # Latest sensor snapshot
        self.sensors: dict[str, Any] = {
            "gas_raw": 0,
            "mq_warming_up": True,
            "pir": False,
            "rfid_uid": None,
            "rfid_role": None,
            "temp_c": None,
            "hum_pct": None,
            "hw_relay": None,
            "hw_gas_alarm": False,
            "vision": {
                "person_present": False,
                "motion_in_roi": False,
                "roi_id": "main_zone",
                "confidence": 0.0,
                "timestamp": None,
            },
        }
        self.has_received_telemetry: bool = False

        # Relay & Alarm latched state
        self.alarm_active: bool = False
        self.alarm_level: Literal["ok", "warning", "critical"] = "ok"
        self.active_rules: set[str] = set()
        self.alarm_acknowledged: bool = True
        self._alarm_started_mono: float | None = None
        self.relay_active: bool = False
        self.relay_source: Literal["auto", "manual", "fail_safe"] = "auto"
        self.relay_updated_at: str = utc_now_iso()
        self.pending_relay_cmd: str | None = None
        self.last_unknown_rfid: str | None = None

        # Timere monotonice (exclusiv time.monotonic())
        now_mono = time.monotonic()
        self.last_activity_mono: float = now_mono
        self.last_node_seen_mono: float | None = None
        self.last_node_seen_iso: str | None = None
        self.node_status: Literal["online", "stale", "offline"] = "offline"
        self.node_ever_seen: bool = False

        # Evidență reală a clienților AP 192.168.4.x văzuți în ultimele 60s (time.monotonic())
        self.ap_clients_seen_mono: dict[str, float] = {}

        # Cooldowns & hysteresis (exclusiv time.monotonic())
        self.rule_last_fired_mono: dict[str, float] = {}
        self.gas_in_alarm_hysteresis: bool = False

        # Scadențe retry outbox în memorie (time.monotonic()) pentru trezire precisă a worker-ului
        self._outbox_retry_due_mono: dict[int, float] = {}
        # Fereastră storm-shedding outbox (time.monotonic()): degradare text-only pentru warning/info
        self._outbox_storm_until_mono: float = 0.0
        # Ultima detecție vizuală care ar fi declanșat vision_roi_alert (episoade de prezență)
        self._vision_last_trigger_mono: float | None = None

        # Diagnostic hardware #27 (Relay-Induced Rail Sag) & #35 (Brownout Recurent), exclusiv time.monotonic()
        self._last_relay_transition_mono: float | None = None
        self._prev_mq_warming_up: bool | None = None
        self._prev_gas_raw: int | None = None
        self._prev_hw_relay: bool | None = None
        self._rail_sag_mask_until_mono: float = 0.0
        self._brownout_events_mono: list[float] = []
        self._last_uplink_drop_mono: float | None = None

        # RFID CareLedger tracking (distinct from alarms)
        self.last_rfid_seen_mono: dict[str, float] = {}
        self.last_authorized_rfid_mono: float | None = None
        self.careledger_active_sessions: dict[str, dict[str, Any]] = {}

        # Network probe & outbox wake signals
        self.uplink_online: bool = False
        self.net_online_event = asyncio.Event()
        self.outbox_wakeup_event = asyncio.Event()

        # Active WebSocket clients (127.0.0.1 / ::1 only)
        self.ws_clients: set[WebSocket] = set()
        self._background_tasks: set[asyncio.Task[Any]] = set()

        # Panoul Smart Home (edgeguard.home.HomeController) și accesul pe niveluri
        # (edgeguard.access.PanelAccess), atașate din api.py
        self.home: Any = None
        self.access: Any = None
        self.devices: Any = None
        # Sesiunea fiecărui client WS (None = kiosk); telefoanele primesc starea lor proprie
        self.ws_access: dict[Any, Any] = {}
        # Telefoane care privesc camera live: nume -> ultima cerere (monotonic)
        self.camera_viewers: dict[str, float] = {}
        self._camera_view_logged: dict[str, float] = {}

    def _load_profiles(self) -> dict[str, Any]:
        if not PROFILES_PATH.is_file():
            raise FileNotFoundError(f"Fișierul profiles.json lipsește la {PROFILES_PATH}")
        return json.loads(PROFILES_PATH.read_text(encoding="utf-8"))

    def _load_runtime_state(self) -> None:
        """Încarcă starea runtime persistată (EDGE_STATE_PATH sau fallback lângă hub.py) peste profiles.json."""
        candidates: list[Path] = [self.runtime_state_path]
        if LOCAL_FALLBACK_STATE_PATH not in candidates:
            candidates.append(LOCAL_FALLBACK_STATE_PATH)

        loaded_path: Path | None = None
        raw_state: Any = None
        for path in candidates:
            if not path.is_file():
                continue
            try:
                raw_state = json.loads(path.read_text(encoding="utf-8"))
                loaded_path = path
                break
            except (OSError, ValueError) as exc:
                logger.warning("Nu s-a putut citi starea runtime din %s: %s", path, exc)

        if not isinstance(raw_state, dict):
            return

        valid_profiles = set(self.profiles_doc.get("profiles", {}).keys())
        ap = raw_state.get("active_profile")
        if isinstance(ap, str) and ap in valid_profiles:
            self.active_profile = ap  # type: ignore[assignment]

        if isinstance(raw_state.get("demo_mode"), bool):
            self.demo_mode = raw_state["demo_mode"]

        if isinstance(raw_state.get("telegram_enabled"), bool):
            self.telegram_enabled = raw_state["telegram_enabled"]

        policy = raw_state.get("alert_media_policy")
        if policy in ("metadata_only", "snapshot_on_critical"):
            self.alert_media_policy = policy

        overrides = raw_state.get("gas_threshold_override")
        if isinstance(overrides, dict):
            cleaned: dict[str, int] = {}
            for prof_name, thresh in overrides.items():
                if (
                    isinstance(prof_name, str)
                    and prof_name in valid_profiles
                    and isinstance(thresh, int)
                    and not isinstance(thresh, bool)
                    and 0 <= thresh <= 1023
                ):
                    cleaned[prof_name] = thresh
            self.gas_threshold_override = cleaned

        logger.info(
            "Stare runtime încărcată din %s (profil=%s, demo=%s).",
            loaded_path,
            self.active_profile,
            self.demo_mode,
        )

    def _build_runtime_state_payload(self) -> dict[str, Any]:
        return {
            "active_profile": self.active_profile,
            "demo_mode": self.demo_mode,
            "telegram_enabled": self.telegram_enabled,
            "alert_media_policy": self.alert_media_policy,
            "gas_threshold_override": dict(self.gas_threshold_override),
            "updated_at": utc_now_iso(),
        }

    def _save_runtime_state_sync(self, payload: dict[str, Any]) -> Path:
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        targets: list[Path] = [self.runtime_state_path]
        if LOCAL_FALLBACK_STATE_PATH not in targets:
            targets.append(LOCAL_FALLBACK_STATE_PATH)

        with self._state_lock:
            last_exc: OSError | None = None
            for target in targets:
                tmp_path: str | None = None
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        dir=str(target.parent),
                        prefix=".runtime_state_",
                        suffix=".tmp",
                        delete=False,
                    ) as tmp_file:
                        tmp_path = tmp_file.name
                        tmp_file.write(serialized)
                        tmp_file.flush()
                        os.fsync(tmp_file.fileno())
                    os.replace(tmp_path, str(target))
                    self.runtime_state_path = target
                    return target
                except OSError as exc:
                    last_exc = exc
                    if tmp_path:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                    logger.warning(
                        "Scriere atomică stare runtime eșuată în %s (%s); se încearcă fallback.",
                        target,
                        exc,
                    )
            if last_exc is not None:
                raise last_exc
            return self.runtime_state_path

    async def save_runtime_state(self) -> None:
        payload = self._build_runtime_state_payload()
        try:
            await asyncio.to_thread(self._save_runtime_state_sync, payload)
        except OSError as exc:
            logger.error("Nu s-a putut persista runtime_state.json: %s", exc)

    def record_ap_client(self, client_host: str | None) -> None:
        """Înregistrează un client 192.168.4.x activ folosind time.monotonic()."""
        ap_ip = is_ap_client_ip(client_host)
        if ap_ip is not None:
            self.ap_clients_seen_mono[ap_ip] = time.monotonic()

    def get_active_ap_clients_count(self) -> int:
        """Returnează numărul real de IP-uri 192.168.4.x văzute în ultimele 60s."""
        now_mono = time.monotonic()
        expired = [
            ip
            for ip, last_mono in self.ap_clients_seen_mono.items()
            if (now_mono - last_mono) > AP_CLIENT_WINDOW_SEC
        ]
        for ip in expired:
            self.ap_clients_seen_mono.pop(ip, None)
        return len(self.ap_clients_seen_mono)

    def current_profile_rules(self) -> dict[str, Any]:
        return self.profiles_doc["profiles"][self.active_profile]["rules"]

    def current_gas_threshold(self) -> int:
        override = self.gas_threshold_override.get(self.active_profile)
        if override is not None:
            return override
        return int(self.current_profile_rules()["gas_threshold"]["raw_threshold"])

    def current_watchdog_timeout(self) -> float:
        mult = self.profiles_doc.get("demo_mode_multiplier", {})
        if self.demo_mode:
            return max(2.0, float(mult.get("watchdog_seconds", WATCHDOG_DEMO_SEC)))
        return max(2.0, float(mult.get("production_watchdog_seconds", WATCHDOG_NORMAL_SEC)))

    def outbox_max_retries(self) -> int:
        notif = self.profiles_doc.get("notifications", {})
        return max(1, int(notif.get("outbox_max_retries", OUTBOX_MAX_RETRIES)))

    def outbox_retry_backoff_sec(self) -> float:
        notif = self.profiles_doc.get("notifications", {})
        return max(1.0, float(notif.get("outbox_retry_backoff_sec", OUTBOX_RETRY_BACKOFF_SEC)))

    def compute_outbox_backoff_sec(self, retry_number: int) -> float:
        """Calculează backoff exponențial: outbox_retry_backoff_sec * 2^(retry-1), plafonat la 900s."""
        base = self.outbox_retry_backoff_sec()
        exponent = max(0, retry_number - 1)
        return min(OUTBOX_MAX_BACKOFF_SEC, base * (2**exponent))

    def current_inactivity_threshold(self) -> float:
        if self.demo_mode:
            mult = self.profiles_doc.get("demo_mode_multiplier", {})
            return float(mult.get("inactivity_seconds", 15))
        return float(self.current_profile_rules()["inactivity_seconds"]["threshold_seconds"])

    def _effective_cooldown(self, rule_name: str, default_sec: float = 60.0) -> float:
        rules = self.current_profile_rules()
        base = float(rules.get(rule_name, {}).get("cooldown_seconds", default_sec))
        if self.demo_mode:
            scale = float(
                self.profiles_doc.get("demo_mode_multiplier", {}).get("cooldown_scale_factor", 0.25)
            )
            return max(3.0, base * scale)
        return base

    def _can_fire_rule(self, rule_name: str, now_mono: float, cooldown_sec: float | None = None) -> bool:
        last_mono = self.rule_last_fired_mono.get(rule_name)
        if last_mono is None:
            return True
        effective_cd = cooldown_sec if cooldown_sec is not None else self._effective_cooldown(rule_name)
        return (now_mono - last_mono) >= effective_cd

    def _spawn_bg_task(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _request_snapshot_nonblocking(self, rule: str, severity: str) -> str | None:
        """Apel async non-blocant POST http://127.0.0.1:8001/snapshot (timeout 2s)."""
        timeout = httpx.Timeout(2.0)
        payload = {
            "rule": rule,
            "severity": severity,
            "profile": self.active_profile,
            "timestamp": utc_now_iso(),
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(SNAPSHOT_ENDPOINT, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_path = data.get("snapshot_path") or data.get("path")
                    safe_path = is_safe_snapshot_path(raw_path)
                    if safe_path is not None:
                        return str(safe_path)
                    if raw_path:
                        logger.warning("snapshot_path respins de validarea directorului: %s", raw_path)
                else:
                    logger.warning("Snapshot service a răspuns HTTP %d", resp.status_code)
        except Exception as exc:
            logger.warning("Apelul non-blocant /snapshot a eșuat: %s", exc)
        return None

    async def _dispatch_alert_side_effects(
        self,
        *,
        rule: str,
        severity: Literal["info", "warning", "critical"],
        message: str,
        request_snapshot: bool,
    ) -> None:
        """Rulează non-blocant: solicită /snapshot (timeout 2s), scrie în alert_outbox și trezește worker-ul."""
        snapshot_path: str | None = None
        if request_snapshot:
            captured_path = await self._request_snapshot_nonblocking(rule, severity)
            if self.alert_media_policy == "snapshot_on_critical" and severity == "critical":
                snapshot_path = captured_path

        outbox_msg = (
            f"[EdgeGuard · {self.active_profile.upper()} · {severity.upper()}] "
            f"{rule}: {message}"
        )
        priority_map = {"critical": 3, "warning": 2, "info": 1}
        priority = priority_map.get(severity, 1)
        await self.store.enqueue_outbox(outbox_msg, snapshot_path, priority=priority)
        self.outbox_wakeup_event.set()
        await self.broadcast_state()

    def _mark_relay_transition(self, now_mono: float | None = None) -> None:
        self._last_relay_transition_mono = time.monotonic() if now_mono is None else now_mono

    async def _emit_diagnostic_warning(
        self,
        *,
        rule: str,
        message: str,
        now_mono: float,
        cooldown_sec: float,
        details: dict[str, Any] | None = None,
    ) -> bool:
        """Emite un avertisment de diagnostic hardware fără a activa alarma sau releul."""
        if not self._can_fire_rule(rule, now_mono, cooldown_sec=cooldown_sec):
            return False
        self.rule_last_fired_mono[rule] = now_mono
        await self.store.insert_event(
            rule=rule,
            severity="warning",
            message=message,
            acknowledged=False,
            details=details,
        )
        self._spawn_bg_task(
            self._dispatch_alert_side_effects(
                rule=rule,
                severity="warning",
                message=message,
                request_snapshot=False,
            )
        )
        return True

    async def trigger_alert(
        self,
        *,
        rule: str,
        severity: Literal["warning", "critical"],
        message: str,
        latch_relay: bool,
        now_mono: float,
        request_snapshot: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.rule_last_fired_mono[rule] = now_mono
        if not self.alarm_active:
            self._alarm_started_mono = now_mono
        self.alarm_active = True
        self.alarm_acknowledged = False
        self.active_rules.add(rule)

        if severity == "critical":
            self.alarm_level = "critical"
        elif self.alarm_level != "critical":
            self.alarm_level = "warning"

        # Logica releu: relay=true strict pe regulile cu relay_on_trigger până la ACKNOWLEDGE
        if latch_relay:
            if not self.relay_active:
                self.relay_active = True
                self.relay_source = "auto"
                self.relay_updated_at = utc_now_iso()
                self._mark_relay_transition(now_mono)

        await self.store.insert_event(
            rule=rule,
            severity=severity,
            message=message,
            acknowledged=False,
            details=details,
        )

        # Non-blocking: nu blochează răspunsul HTTP 200 al /api/telemetry sau /api/vision
        self._spawn_bg_task(
            self._dispatch_alert_side_effects(
                rule=rule,
                severity=severity,
                message=message,
                request_snapshot=request_snapshot,
            )
        )

    async def _handle_rfid_careledger(self, uid_raw: str, now_mono: float) -> str:
        uid = uid_raw.upper()
        last_scan = self.last_rfid_seen_mono.get(uid)

        # Rezolvă rolul din SQLite (rfid_cards) prioritar, apoi fallback la profiles.json
        db_card = await self.store.get_rfid_card(uid)
        rfid_roles: dict[str, Any] = self.profiles_doc.get("rfid_roles", {})
        entry: dict[str, Any] | None = db_card if db_card is not None else rfid_roles.get(uid)
        role = str(entry["role"]) if entry else "unknown"
        label = str(entry["label"]) if entry else "Card Necunoscut"

        if entry:
            if self.last_unknown_rfid == uid:
                self.last_unknown_rfid = None
        else:
            self.last_unknown_rfid = uid

        # Actualizează fereastra RFID autorizată pentru regulile PIR/Vision
        pir_allowed = self.current_profile_rules()["pir_requires_rfid_window_sec"].get(
            "allowed_roles", ["parent", "caregiver"]
        )
        if role in pir_allowed:
            self.last_authorized_rfid_mono = now_mono

        # Debounce 3s via time.monotonic() pentru a evita dublarea intrărilor CareLedger
        if last_scan is not None and (now_mono - last_scan) < RFID_DEBOUNCE_SEC:
            return role
        self.last_rfid_seen_mono[uid] = now_mono

        if entry:
            # Card autorizat -> comandă one-shot UNLOCK:10000 către Arduino (fără a afecta CareLedger)
            self.pending_relay_cmd = "UNLOCK:10000"
            self._mark_relay_transition(now_mono)
            # Doar cartelele înrolate în SQLite deblochează panoul (nu și cele demo din profiles.json)
            if db_card is not None and self.access is not None:
                level = self.access.login_card(uid, role, label)
                if level is not None:
                    await self.store.insert_event(
                        rule="panel_login",
                        severity="info",
                        message=f"Panou deblocat cu cartela: {label} ({'Administrator' if level == 'admin' else 'Utilizator'})",
                        acknowledged=True,
                        details={"uid": uid, "role": role, "level": level},
                    )
            if uid in self.careledger_active_sessions:
                started = self.careledger_active_sessions.pop(uid)
                duration_s = int(max(0.0, now_mono - started["started_mono"]))
                msg = f"CareLedger CHECK-OUT: {label} ({role}, UID {uid}, durată {duration_s}s)"
                action = "check_out"
            else:
                self.careledger_active_sessions[uid] = {
                    "uid": uid,
                    "role": role,
                    "label": label,
                    "started_mono": now_mono,
                    "started_at": utc_now_iso(),
                }
                msg = f"CareLedger CHECK-IN: {label} ({role}, UID {uid})"
                action = "check_in"

            await self.store.insert_event(
                rule="careledger_rfid",
                severity="info",
                message=msg,
                acknowledged=True,
                details={"uid": uid, "role": role, "label": label, "action": action},
            )
        else:
            await self.store.insert_event(
                rule="rfid_unknown",
                severity="warning",
                message=f"Scan RFID neautorizat: UID {uid}",
                acknowledged=False,
                details={"uid": uid, "role": "unknown"},
            )

        return role

    async def process_telemetry(self, payload: TelemetryIn) -> TelemetryOut:
        now_mono = time.monotonic()
        now_iso = utc_now_iso()

        # Watchdog edge-triggered recovery: OFFLINE -> ONLINE
        was_offline = self.node_ever_seen and self.node_status == "offline"
        self.node_ever_seen = True
        self.has_received_telemetry = True
        self.last_node_seen_mono = now_mono
        self.last_node_seen_iso = now_iso
        self.node_status = "online"

        if was_offline:
            recovery_msg = "Nod hardware RECOVERED — telemetria Arduino Mega a fost reluată."
            await self.store.insert_event(
                rule="node_watchdog_recovered",
                severity="info",
                message=recovery_msg,
                acknowledged=True,
            )
            self._spawn_bg_task(
                self._dispatch_alert_side_effects(
                    rule="node_watchdog_recovered",
                    severity="info",
                    message=recovery_msg,
                    request_snapshot=False,
                )
            )

        # RFID CareLedger (distinct de sistemul de alarme)
        rfid_role: str | None = None
        if payload.rfid_uid:
            rfid_role = await self._handle_rfid_careledger(payload.rfid_uid, now_mono)
            self.last_activity_mono = now_mono

        # Actualizează snapshot senzori
        self.sensors["gas_raw"] = payload.gas_raw
        self.sensors["mq_warming_up"] = payload.mq_warming_up
        self.sensors["pir"] = payload.pir
        self.sensors["rfid_uid"] = payload.rfid_uid.upper() if payload.rfid_uid else None
        self.sensors["rfid_role"] = rfid_role
        self.sensors["temp_c"] = payload.temp_c
        self.sensors["hum_pct"] = payload.hum_pct
        self.sensors["hw_relay"] = payload.hw_relay
        hw_gas_alarm = bool(payload.hw_gas_alarm) if payload.hw_gas_alarm is not None else False
        self.sensors["hw_gas_alarm"] = hw_gas_alarm
        if hw_gas_alarm and self.relay_source != "fail_safe":
            self.relay_source = "fail_safe"
            self.relay_updated_at = now_iso

        rules = self.current_profile_rules()

        # Reset timer inactivitate la PIR
        if payload.pir and rules["inactivity_seconds"].get("reset_on_pir", True):
            self.last_activity_mono = now_mono

        # Detecție tranziție releu hardware (pentru #27)
        if (
            payload.hw_relay is not None
            and self._prev_hw_relay is not None
            and payload.hw_relay != self._prev_hw_relay
        ):
            self._mark_relay_transition(now_mono)

        # Mecanică #27 (Relay-Induced Rail Sag) — evaluată ÎNAINTE de gas_threshold
        near_relay = (
            self._last_relay_transition_mono is not None
            and (now_mono - self._last_relay_transition_mono) <= 3.0
        )
        warmup_reset = self._prev_mq_warming_up is False and payload.mq_warming_up is True
        gas_delta = abs(payload.gas_raw - self._prev_gas_raw) if self._prev_gas_raw is not None else 0
        gas_jump = (
            self._prev_gas_raw is not None
            and gas_delta >= 25
            and (gas_delta / max(1, self._prev_gas_raw)) > 0.15
        )
        if near_relay and (warmup_reset or gas_jump):
            self._rail_sag_mask_until_mono = now_mono + 5.0
            await self._emit_diagnostic_warning(
                rule="relay_rail_sag",
                message=(
                    "Cădere de tensiune pe bara 5V (rail sag) indusă de comutarea releului"
                    + (
                        " — reset warm-up MQ-2 detectat."
                        if warmup_reset
                        else f" — salt MQ-2 {self._prev_gas_raw} -> {payload.gas_raw} (mascat 5s)."
                    )
                ),
                now_mono=now_mono,
                cooldown_sec=60.0,
                details={
                    "prev_gas_raw": self._prev_gas_raw,
                    "gas_raw": payload.gas_raw,
                    "gas_delta": gas_delta,
                    "warmup_reset": warmup_reset,
                    "gas_jump": gas_jump,
                    "dt_since_relay_sec": (
                        round(now_mono - self._last_relay_transition_mono, 2)
                        if self._last_relay_transition_mono is not None
                        else None
                    ),
                },
            )

        # Mecanică #35 (Instabilitate Rețea / Brownout Recurent)
        if warmup_reset and not near_relay:
            brownout_window_sec = 60.0 if self.demo_mode else 1800.0
            self._brownout_events_mono.append(now_mono)
            self._brownout_events_mono = [
                ts for ts in self._brownout_events_mono if (now_mono - ts) <= brownout_window_sec
            ]
            correlated_drop = was_offline or (
                self._last_uplink_drop_mono is not None
                and (now_mono - self._last_uplink_drop_mono) <= 45.0
            )
            if correlated_drop or len(self._brownout_events_mono) >= 2:
                await self._emit_diagnostic_warning(
                    rule="power_brownout",
                    message=(
                        f"Instabilitate alimentare / brownout recurent detectat "
                        f"({len(self._brownout_events_mono)} reset-uri MQ-2 în {int(brownout_window_sec)}s"
                        + (", corelat cu pierdere rețea/nod)." if correlated_drop else ").")
                    ),
                    now_mono=now_mono,
                    cooldown_sec=120.0,
                    details={
                        "brownout_count": len(self._brownout_events_mono),
                        "window_sec": brownout_window_sec,
                        "was_offline": was_offline,
                        "correlated_drop": correlated_drop,
                        "dt_since_uplink_drop_sec": (
                            round(now_mono - self._last_uplink_drop_mono, 2)
                            if self._last_uplink_drop_mono is not None
                            else None
                        ),
                    },
                )

        # Regula 1: gas_threshold (cu hysteresis și cooldown time.monotonic())
        gas_rule = rules["gas_threshold"]
        if gas_rule.get("enabled", True):
            threshold = self.current_gas_threshold()
            ignore_warmup = gas_rule.get("ignore_during_warmup", True) and payload.mq_warming_up
            ignore_rail_sag = now_mono < self._rail_sag_mask_until_mono and not hw_gas_alarm
            if not ignore_warmup:
                if payload.gas_raw >= threshold:
                    if (
                        not ignore_rail_sag
                        and not self.gas_in_alarm_hysteresis
                        and self._can_fire_rule("gas_threshold", now_mono)
                    ):
                        self.gas_in_alarm_hysteresis = True
                        await self.trigger_alert(
                            rule="gas_threshold",
                            severity="critical",
                            message=f"Nivel gaz MQ-2 critic: {payload.gas_raw} >= prag {threshold}",
                            latch_relay=bool(gas_rule.get("relay_on_trigger", True)),
                            now_mono=now_mono,
                            request_snapshot=True,
                            details={"gas_raw": payload.gas_raw, "threshold": threshold},
                        )
                elif payload.gas_raw <= max(0, threshold - GAS_HYSTERESIS_DELTA):
                    self.gas_in_alarm_hysteresis = False

        # Regula 3: pir_requires_rfid_window_sec
        pir_rule = rules["pir_requires_rfid_window_sec"]
        if pir_rule.get("enabled", False) and payload.pir:
            window_sec = float(pir_rule.get("window_seconds", 15))
            allowed_roles = pir_rule.get("allowed_roles", ["parent", "caregiver"])
            has_recent_rfid = (
                self.last_authorized_rfid_mono is not None
                and (now_mono - self.last_authorized_rfid_mono) <= window_sec
            )
            current_scan_ok = rfid_role in allowed_roles if rfid_role else False
            if not current_scan_ok and not has_recent_rfid:
                if self._can_fire_rule("pir_requires_rfid_window_sec", now_mono):
                    sev: Literal["warning", "critical"] = (
                        "critical" if pir_rule.get("severity") == "critical" else "warning"
                    )
                    await self.trigger_alert(
                        rule="pir_requires_rfid_window_sec",
                        severity=sev,
                        message=(
                            f"Mișcare PIR detectată fără autentificare RFID "
                            f"({', '.join(allowed_roles)}) în fereastra de {int(window_sec)}s"
                        ),
                        latch_relay=bool(pir_rule.get("relay_on_trigger", False)),
                        now_mono=now_mono,
                        request_snapshot=True,
                    )

        relay_cmd = self.pending_relay_cmd
        self.pending_relay_cmd = None
        await self.broadcast_state()

        self._prev_mq_warming_up = payload.mq_warming_up
        self._prev_gas_raw = payload.gas_raw
        if payload.hw_relay is not None:
            self._prev_hw_relay = payload.hw_relay

        return TelemetryOut(
            ok=True,
            alarm=self.alarm_active,
            relay=self.relay_active,
            relay_cmd=relay_cmd,
        )

    async def process_vision(self, payload: VisionIn) -> VisionOut:
        now_mono = time.monotonic()
        received_at = utc_now_iso()

        self.sensors["vision"] = {
            "person_present": payload.person_present,
            "motion_in_roi": payload.motion_in_roi,
            "roi_id": payload.roi_id,
            "confidence": payload.confidence,
            "timestamp": payload.timestamp,
        }

        rules = self.current_profile_rules()
        if (payload.person_present or payload.motion_in_roi) and rules["inactivity_seconds"].get(
            "reset_on_vision", True
        ):
            self.last_activity_mono = now_mono

        # Regula 4: vision_roi_alert
        vision_rule = rules["vision_roi_alert"]
        if vision_rule.get("enabled", False):
            require_both = bool(vision_rule.get("require_person_and_motion", True))
            triggered = (
                (payload.person_present and payload.motion_in_roi)
                if require_both
                else (payload.person_present or payload.motion_in_roi)
            )
            # O singură alertă pe „episod” de prezență: cât timp persoana e văzută continuu (camera
            # raportează la ~10 s), nu se repetă alerta; un episod nou începe după `episode_gap_seconds`
            # fără detecție. 0 = comportamentul vechi (doar cooldown-ul).
            episode_gap = float(vision_rule.get("episode_gap_seconds", 300))
            prev_seen = self._vision_last_trigger_mono
            same_episode = (
                triggered
                and episode_gap > 0
                and prev_seen is not None
                and (now_mono - prev_seen) < episode_gap
            )
            if triggered:
                self._vision_last_trigger_mono = now_mono
            if triggered and not same_episode:
                suppress_rfid = bool(vision_rule.get("suppress_when_authorized_rfid", False))
                rfid_window = float(
                    rules["pir_requires_rfid_window_sec"].get("window_seconds", 20)
                )
                rfid_authorized = (
                    self.last_authorized_rfid_mono is not None
                    and (now_mono - self.last_authorized_rfid_mono) <= rfid_window
                )
                if not (suppress_rfid and rfid_authorized):
                    if self._can_fire_rule("vision_roi_alert", now_mono):
                        sev: Literal["warning", "critical"] = (
                            "critical" if vision_rule.get("severity") == "critical" else "warning"
                        )
                        await self.trigger_alert(
                            rule="vision_roi_alert",
                            severity=sev,
                            message=(
                                f"Detecție ROI '{payload.roi_id}' "
                                f"(persoană={payload.person_present}, mișcare={payload.motion_in_roi}, "
                                f"conf={payload.confidence:.2f})"
                            ),
                            latch_relay=bool(vision_rule.get("relay_on_trigger", False)),
                            now_mono=now_mono,
                            request_snapshot=True,
                            details=payload.model_dump(),
                        )

        await self.broadcast_state()
        return VisionOut(
            ok=True,
            alarm=self.alarm_active,
            relay=self.relay_active,
            received_at=received_at,
        )

    async def acknowledge(self) -> dict[str, Any]:
        ack_latency_sec: float | None = None
        if self._alarm_started_mono is not None:
            ack_latency_sec = round(max(0.0, time.monotonic() - self._alarm_started_mono), 1)
            self._alarm_started_mono = None

        self.alarm_active = False
        self.alarm_level = "ok"
        self.active_rules.clear()
        self.alarm_acknowledged = True
        self.gas_in_alarm_hysteresis = False

        if self.relay_active:
            self.relay_active = False
            self.relay_source = "manual"
            self.relay_updated_at = utc_now_iso()
            self._mark_relay_transition()

        cooldowns_reset = False
        if self.demo_mode:
            self.rule_last_fired_mono.clear()
            self.last_activity_mono = time.monotonic()
            cooldowns_reset = True

        ack_count = await self.store.acknowledge_all_events()
        await self.store.insert_event(
            rule="acknowledge",
            severity="info",
            message=(
                "Alarmă și releu oprite prin ACKNOWLEDGE"
                + (" (cooldown-uri resetate în Demo Mode)." if cooldowns_reset else ".")
            ),
            acknowledged=True,
        )

        # Mecanică #38: profilare latență ACK (stocare ultimele 50 valori în kv_settings)
        if ack_latency_sec is not None:
            raw_prev = await self.store.kv_get("ack_latencies_sec")
            prev_values = (
                [float(v) for v in raw_prev if isinstance(v, (int, float))]
                if isinstance(raw_prev, list)
                else []
            )
            if len(prev_values) >= 5:
                median_prev = float(statistics.median(prev_values))
                if ack_latency_sec > max(60.0, 3.0 * median_prev):
                    await self.store.insert_event(
                        rule="ack_latency_anomaly",
                        severity="info",
                        message=(
                            f"Latență neobișnuită la confirmare alarmă (ACK): "
                            f"{ack_latency_sec:.1f}s (mediană anterioară {median_prev:.1f}s)."
                        ),
                        acknowledged=True,
                        details={
                            "latency_sec": ack_latency_sec,
                            "median_sec": round(median_prev, 1),
                        },
                    )
            updated_latencies = (prev_values + [ack_latency_sec])[-50:]
            await self.store.kv_set("ack_latencies_sec", updated_latencies)

        await self.broadcast_state()
        return {
            "ok": True,
            "alarm": self.alarm_active,
            "relay": self.relay_active,
            "acknowledged_events": ack_count,
            "cooldowns_reset": cooldowns_reset,
        }

    async def calibrate_mq(self, force: bool = False) -> dict[str, Any]:
        if not self.has_received_telemetry and not force:
            raise HTTPException(
                status_code=400,
                detail="Nu există încă telemetrie MQ-2 pentru calibrare.",
            )
        if self.sensors["mq_warming_up"] and not force:
            raise HTTPException(
                status_code=400,
                detail="Senzorul MQ-2 este încă în warm-up; așteaptă finalizarea sau folosește force=true.",
            )

        current_raw = int(self.sensors["gas_raw"])
        new_threshold = min(1023, current_raw + 150)
        self.gas_threshold_override[self.active_profile] = new_threshold
        await self.save_runtime_state()

        await self.store.insert_event(
            rule="calibrate_mq",
            severity="info",
            message=(
                f"Calibrare MQ-2 aplicată ({self.active_profile}): "
                f"gas_threshold = {current_raw} + 150 -> {new_threshold}"
            ),
            acknowledged=True,
            details={
                "profile": self.active_profile,
                "current_gas_raw": current_raw,
                "new_gas_threshold": new_threshold,
            },
        )
        await self.broadcast_state()
        return {
            "ok": True,
            "profile": self.active_profile,
            "current_gas_raw": current_raw,
            "gas_threshold": new_threshold,
        }

    async def control_relay(
        self,
        action: Literal["UNLOCK", "HOLD_OPEN", "LOCK"],
        duration_ms: int = 10000,
        reason: str | None = None,
    ) -> dict[str, Any]:
        if action == "UNLOCK":
            cmd = f"UNLOCK:{int(duration_ms)}"
        elif action == "HOLD_OPEN":
            cmd = "HOLD_OPEN"
        else:
            cmd = "LOCK"
            self.relay_active = False

        self.pending_relay_cmd = cmd
        self._mark_relay_transition()
        self.relay_source = "manual"
        self.relay_updated_at = utc_now_iso()

        await self.store.insert_event(
            rule="relay_manual",
            severity="info",
            message=reason or f"Comandă manuală releu/ușă: {cmd}",
            acknowledged=True,
            details={"action": action, "duration_ms": duration_ms, "relay_cmd": cmd},
        )
        await self.broadcast_state()
        return {
            "ok": True,
            "action": action,
            "relay_cmd": cmd,
            "relay": self.relay_active,
        }

    async def add_rfid_card(
        self,
        uid_raw: str,
        label: str,
        role: Literal["parent", "caregiver", "senior"],
    ) -> dict[str, Any]:
        uid = uid_raw.strip().upper()
        card = await self.store.upsert_rfid_card(uid, label, role)
        if self.last_unknown_rfid == uid:
            self.last_unknown_rfid = None
        if self.access is not None:
            was_setup = self.access.setup_mode
            await self.access.refresh_cards()
            # Prima cartelă de admin activează blocarea: cine a înrolat-o rămâne autentificat.
            if was_setup and not self.access.setup_mode:
                self.access.login("admin", label, via="enroll", uid=uid, role=role)
        await self.store.insert_event(
            rule="rfid_enrolled",
            severity="info",
            message=f"Card RFID înrolat: {card['label']} ({card['role']}, UID {uid})",
            acknowledged=True,
            details=card,
        )
        await self.broadcast_state()
        return {"ok": True, "card": card}

    async def delete_rfid_card(self, uid_raw: str) -> dict[str, Any]:
        uid = uid_raw.strip().upper()
        deleted = await self.store.delete_rfid_card(uid)
        if deleted and self.access is not None:
            await self.access.refresh_cards()
            if self.access.session and self.access.session.get("uid") == uid:
                self.access.logout()
        if deleted:
            await self.store.insert_event(
                rule="rfid_revoked",
                severity="info",
                message=f"Card RFID revocat din SQLite: UID {uid}",
                acknowledged=True,
                details={"uid": uid},
            )
            await self.broadcast_state()
        return {"ok": True, "uid": uid, "deleted": deleted}

    def _merge_rfid_cards(self, db_cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen_uids: set[str] = set()
        for c in db_cards:
            uid = str(c["uid"]).upper()
            seen_uids.add(uid)
            merged.append(
                {
                    "uid": uid,
                    "label": str(c["label"]),
                    "role": str(c["role"]),
                    "source": "db",
                    "created_at": c.get("created_at"),
                }
            )
        rfid_roles: dict[str, Any] = self.profiles_doc.get("rfid_roles", {})
        for raw_uid, entry in rfid_roles.items():
            uid = str(raw_uid).upper()
            if uid in seen_uids or not isinstance(entry, dict):
                continue
            merged.append(
                {
                    "uid": uid,
                    "label": str(entry.get("label", uid)),
                    "role": str(entry.get("role", "caregiver")),
                    "source": "profile",
                    "created_at": None,
                }
            )
        return merged

    async def build_ws_snapshot(
        self, msg_type: Literal["state_snapshot", "state_update"] = "state_snapshot"
    ) -> dict[str, Any]:
        events = await self.store.get_recent_events(limit=15)
        outbox_stats = await self.store.get_outbox_stats()
        db_rfid_cards = await self.store.list_rfid_cards()
        storage_metrics = await asyncio.to_thread(self.store.get_storage_metrics)
        wlan0_isolated = await asyncio.to_thread(check_wlan0_isolated)
        ap_clients_count = self.get_active_ap_clients_count()

        now_mono = time.monotonic()
        seconds_since_seen: float | None = None
        if self.last_node_seen_mono is not None:
            seconds_since_seen = round(max(0.0, now_mono - self.last_node_seen_mono), 1)
        seconds_since_activity = round(max(0.0, now_mono - self.last_activity_mono), 1)

        hw_relay = self.sensors.get("hw_relay")
        hw_gas_alarm = bool(self.sensors.get("hw_gas_alarm", False))
        effective_relay_active = bool(self.relay_active or hw_relay or hw_gas_alarm)
        effective_relay_source = "fail_safe" if hw_gas_alarm else self.relay_source

        snapshot = {
            "type": msg_type,
            "timestamp": utc_now_iso(),
            "active_profile": self.active_profile,
            "demo_mode": self.demo_mode,
            "storage_mode": self.store.storage_mode,
            "gas_threshold": self.current_gas_threshold(),
            "seconds_since_activity": seconds_since_activity,
            "sensors": self.sensors,
            "relay": {
                "active": effective_relay_active,
                "hub_active": self.relay_active,
                "hw_active": hw_relay,
                "hw_gas_alarm": hw_gas_alarm,
                "pending_cmd": self.pending_relay_cmd,
                "source": effective_relay_source,
                "updated_at": self.relay_updated_at,
            },
            "alarm": {
                "active": self.alarm_active,
                "level": self.alarm_level,
                "active_rules": sorted(self.active_rules),
                "acknowledged": self.alarm_acknowledged,
            },
            "last_unknown_rfid": self.last_unknown_rfid,
            "camera_viewers": self.active_camera_viewers(),
            "rfid_cards": self._merge_rfid_cards(db_rfid_cards),
            "careledger_active": list(self.careledger_active_sessions.values()),
            "events": events,
            "outbox": {
                **outbox_stats,
                "telegram_enabled": self.telegram_enabled,
                "alert_media_policy": self.alert_media_policy,
            },
            "system": {
                "network": {
                    "ap_ssid": os.environ.get("AP_SSID", "EdgeGuardAP"),
                    "ap_ip": "192.168.4.1",
                    "ap_clients": ap_clients_count,
                    "uplink_online": self.uplink_online,
                    "wlan0_isolated": wlan0_isolated,
                },
                "storage": storage_metrics,
                "node": {
                    "status": self.node_status,
                    "last_seen_at": self.last_node_seen_iso,
                    "seconds_since_seen": seconds_since_seen,
                    "watchdog_timeout_sec": int(self.current_watchdog_timeout()),
                },
            },
            "home": await self.home.build_snapshot() if self.home is not None else None,
            "access": self.access.snapshot() if self.access is not None else None,
        }
        # În modul dashboard nu expunem cartelele, CareLedger sau sarcinile personale.
        if self.access is not None and snapshot["access"]["level"] == "guest":
            snapshot["rfid_cards"] = []
            snapshot["careledger_active"] = []
            snapshot["last_unknown_rfid"] = None
            if snapshot["home"]:
                snapshot["home"]["notes"]["upcoming"] = []
        return snapshot

    async def broadcast_state(self) -> None:
        if not self.ws_clients:
            return
        # Un snapshot pentru fiecare sesiune (kiosk + fiecare telefon): nivelul și datele diferă.
        groups: dict[int, tuple[Any, list[WebSocket]]] = {}
        for ws in list(self.ws_clients):
            acc = self.ws_access.get(ws)
            groups.setdefault(id(acc), (acc, []))[1].append(ws)
        dead: list[WebSocket] = []
        for acc, sockets in groups.values():
            if acc is not None and self.access is not None:
                with self.access.use(acc):
                    snapshot = await self.build_ws_snapshot(msg_type="state_update")
            else:
                snapshot = await self.build_ws_snapshot(msg_type="state_update")
            for ws in sockets:
                try:
                    await ws.send_json(snapshot)
                except Exception:
                    dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)
            self.ws_access.pop(ws, None)

    async def note_camera_viewer(self, device_name: str, session: dict[str, Any]) -> None:
        """Camera privită de pe un telefon: indicator pe panou + jurnal (cel mult o dată la 10 min)."""
        now = time.monotonic()
        is_new = now - self.camera_viewers.get(device_name, 0.0) > 15
        self.camera_viewers[device_name] = now
        if now - self._camera_view_logged.get(device_name, -1e9) >= 600:
            self._camera_view_logged[device_name] = now
            who = session.get("label")
            await self.store.insert_event(
                rule="camera_remote_view",
                severity="info",
                message=f"Camera live este privită de pe telefonul „{device_name}”{f' ({who})' if who else ''}.",
                acknowledged=True,
            )
        if is_new:
            await self.broadcast_state()

    def active_camera_viewers(self) -> list[str]:
        now = time.monotonic()
        return sorted(name for name, seen in self.camera_viewers.items() if now - seen <= 15)

    # -------------------------------------------------------------------------
    # Delegare către worker-ele din edgeguard.workers (păstrează interfața de metode pe hub)
    # -------------------------------------------------------------------------
    async def monitor_watchdog_and_inactivity_loop(self, stop_event: asyncio.Event) -> None:
        await _workers.monitor_watchdog_and_inactivity_loop(self, stop_event)

    async def active_net_probe_loop(self, stop_event: asyncio.Event) -> None:
        await _workers.active_net_probe_loop(self, stop_event)

    async def _send_telegram_row(
        self, client: httpx.AsyncClient, row: dict[str, Any]
    ) -> tuple[Literal["sent", "pending", "failed"], str | None]:
        return await _workers.send_telegram_row(client, row)

    async def _compute_outbox_wait_timeout(self) -> float:
        return await _workers.compute_outbox_wait_timeout(self)

    async def alert_outbox_worker_loop(self, stop_event: asyncio.Event) -> None:
        await _workers.alert_outbox_worker_loop(self, stop_event)
