"""Worker-e asincrone de fundal: Hardware Watchdog + Inactivitate, Active Net Probe și Telegram Outbox."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import time
from typing import TYPE_CHECKING, Any, Literal

import httpx

from edgeguard.config import (
    NET_PROBE_HOST,
    NET_PROBE_INTERVAL_SEC,
    NET_PROBE_PORT,
    NET_PROBE_TIMEOUT_SEC,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    is_safe_snapshot_path,
    logger,
)

if TYPE_CHECKING:
    from edgeguard.rules import EdgeGuardHub


# =============================================================================
# Background Loop 1: Hardware Watchdog + Inactivity Rule (time.monotonic())
# =============================================================================


RPI_THERMAL_ZONE_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
RPI_THERMAL_CHECK_INTERVAL_SEC = 30.0


def read_rpi_thermal_status() -> tuple[float | None, int | None]:
    """Citește sincron temperatura CPU și flag-urile vcgencmd; degradează silențios la (None, None)."""
    cpu_temp_c: float | None = None
    try:
        raw_temp = RPI_THERMAL_ZONE_PATH.read_text(encoding="utf-8").strip()
        if raw_temp:
            cpu_temp_c = float(raw_temp) / 1000.0
    except (OSError, ValueError):
        cpu_temp_c = None

    throttled_flags: int | None = None
    try:
        proc = subprocess.run(
            ["vcgencmd", "get_throttled"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if proc.returncode == 0 and "=" in proc.stdout:
            throttled_flags = int(proc.stdout.split("=", 1)[1].strip(), 16)
    except (OSError, subprocess.SubprocessError, ValueError):
        throttled_flags = None

    return cpu_temp_c, throttled_flags


async def check_rpi_power_thermal(hub: EdgeGuardHub, now_mono: float) -> bool:
    """Mecanică #30: avertisment de diagnostic RPi4 pe throttling/subtensiune sau temperatură CPU critică."""
    cpu_temp_c, throttled_flags = await asyncio.to_thread(read_rpi_thermal_status)
    ambient = hub.sensors.get("temp_c")

    active_throttle = throttled_flags is not None and (throttled_flags & 0x7) != 0
    high_temp = cpu_temp_c is not None and cpu_temp_c >= 78.0
    high_delta = (
        cpu_temp_c is not None
        and ambient is not None
        and (cpu_temp_c - float(ambient)) >= 50.0
    )
    if not (active_throttle or high_temp or high_delta):
        return False

    temp_rounded = round(cpu_temp_c, 1) if cpu_temp_c is not None else None
    throttled_hex = hex(throttled_flags) if throttled_flags is not None else None
    msg = (
        f"Alertă diagnostic RPi4 (alimentare/termic): "
        f"CPU={temp_rounded}°C, throttled={throttled_hex}"
        + (f", ambient={ambient}°C." if ambient is not None else ".")
    )
    return await hub._emit_diagnostic_warning(
        rule="rpi_power_thermal",
        message=msg,
        now_mono=now_mono,
        cooldown_sec=900.0,
        details={
            "cpu_temp_c": temp_rounded,
            "throttled_hex": throttled_hex,
            "ambient_temp_c": ambient,
        },
    )


def kiosk_ws_count(hub: EdgeGuardHub) -> int:
    """Doar ecranul din casă contează: socket-urile telefoanelor asociate (cu sesiune de dispozitiv) se ignoră."""
    ws_access = getattr(hub, "ws_access", {}) or {}
    return sum(1 for ws in hub.ws_clients if ws_access.get(ws) is None)


async def check_kiosk_ws_escalation(hub: EdgeGuardHub, now_mono: float) -> bool:
    """Mecanică #38: escaladează pe Telegram (priority=3) dacă alarma e activă fără client Kiosk WS conectat."""
    if (
        not hub.alarm_active
        or hub.alarm_acknowledged
        or hub._alarm_started_mono is None
        or kiosk_ws_count(hub) != 0
    ):
        return False

    grace_sec = 5.0 if hub.demo_mode else 15.0
    elapsed = now_mono - hub._alarm_started_mono
    if elapsed < grace_sec:
        return False

    if not hub._can_fire_rule("kiosk_ws_disconnected", now_mono, cooldown_sec=300.0):
        return False

    hub.rule_last_fired_mono["kiosk_ws_disconnected"] = now_mono
    msg = (
        f"Panou Kiosk WS deconectat în timpul alarmei active "
        f"(neconfirmată de {int(elapsed)}s, 0 clienți WS) — escaladare Telegram."
    )
    await hub.store.insert_event(
        rule="kiosk_ws_disconnected",
        severity="warning",
        message=msg,
        acknowledged=False,
        details={
            "elapsed_sec": round(elapsed, 1),
            "grace_sec": grace_sec,
            "active_rules": sorted(hub.active_rules),
        },
    )
    outbox_msg = (
        f"[EdgeGuard · {hub.active_profile.upper()} · CRITICAL] "
        f"kiosk_ws_disconnected: {msg}"
    )
    await hub.store.enqueue_outbox(outbox_msg, None, priority=3)
    hub.outbox_wakeup_event.set()
    return True


async def monitor_watchdog_and_inactivity_loop(
    hub: EdgeGuardHub, stop_event: asyncio.Event
) -> None:
    last_thermal_check_mono: float | None = None
    while not stop_event.is_set():
        now_mono = time.monotonic()

        # 1. Watchdog nod hardware (stale la 50% din timeout fără alertă, offline la 100% edge-triggered)
        if hub.node_ever_seen and hub.last_node_seen_mono is not None:
            elapsed = now_mono - hub.last_node_seen_mono
            timeout_sec = hub.current_watchdog_timeout()
            stale_sec = timeout_sec / 2.0
            if elapsed >= timeout_sec and hub.node_status != "offline":
                hub.node_status = "offline"
                await hub.trigger_alert(
                    rule="node_watchdog",
                    severity="warning",
                    message=(
                        f"Nod hardware OFFLINE: lipsă telemetrie de {int(elapsed)}s "
                        f"(prag Watchdog {int(timeout_sec)}s)."
                    ),
                    latch_relay=False,
                    now_mono=now_mono,
                    request_snapshot=True,
                    details={"elapsed_sec": round(elapsed, 1), "timeout_sec": timeout_sec},
                )
                await hub.broadcast_state()
            elif stale_sec <= elapsed < timeout_sec and hub.node_status == "online":
                hub.node_status = "stale"
                logger.info(
                    "Nod hardware STALE: lipsă telemetrie de %.1fs (prag Watchdog %.0fs).",
                    elapsed,
                    timeout_sec,
                )
                await hub.broadcast_state()

        # 2. Regula 2: inactivity_seconds (15s Demo Mode / profil în producție)
        inactivity_rule = hub.current_profile_rules()["inactivity_seconds"]
        if inactivity_rule.get("enabled", False):
            inactivity_elapsed = now_mono - hub.last_activity_mono
            inactivity_limit = hub.current_inactivity_threshold()
            if inactivity_elapsed >= inactivity_limit:
                if hub._can_fire_rule("inactivity_seconds", now_mono):
                    sev: Literal["warning", "critical"] = (
                        "critical" if inactivity_rule.get("severity") == "critical" else "warning"
                    )
                    await hub.trigger_alert(
                        rule="inactivity_seconds",
                        severity=sev,
                        message=(
                            f"Inactivitate detectată de {int(inactivity_elapsed)}s "
                            f"(prag {int(inactivity_limit)}s)."
                        ),
                        latch_relay=bool(inactivity_rule.get("relay_on_trigger", False)),
                        now_mono=now_mono,
                        request_snapshot=True,
                        details={
                            "inactivity_sec": round(inactivity_elapsed, 1),
                            "threshold_sec": inactivity_limit,
                        },
                    )
                    await hub.broadcast_state()

        # 3. Mecanică #30: monitorizare termică / subtensiune RPi4 la fiecare 30s
        if (
            last_thermal_check_mono is None
            or (now_mono - last_thermal_check_mono) >= RPI_THERMAL_CHECK_INTERVAL_SEC
        ):
            last_thermal_check_mono = now_mono
            if await check_rpi_power_thermal(hub, now_mono):
                await hub.broadcast_state()

        # 4. Mecanică #38: escaladare la absență client Kiosk WS în timpul alarmei active
        if await check_kiosk_ws_escalation(hub, now_mono):
            await hub.broadcast_state()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass


# =============================================================================
# Background Loop 2: Active Net Probe (1.1.1.1:443, timeout 1.5s, fără DNS)
# =============================================================================


async def active_net_probe_loop(hub: EdgeGuardHub, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        is_online = False
        writer: asyncio.StreamWriter | None = None
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(NET_PROBE_HOST, NET_PROBE_PORT),
                timeout=NET_PROBE_TIMEOUT_SEC,
            )
            is_online = True
        except Exception:
            is_online = False
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

        prev = hub.uplink_online
        hub.uplink_online = is_online

        if not prev and is_online:
            logger.info("Net Probe: OFFLINE -> ONLINE (trezire instantă worker alert_outbox).")
            await hub.store.reset_pending_outbox_backoff()
            hub.net_online_event.set()
            await hub.broadcast_state()
        elif prev and not is_online:
            logger.warning("Net Probe: ONLINE -> OFFLINE (alertele rămân în coada alert_outbox).")
            hub._last_uplink_drop_mono = time.monotonic()
            hub.net_online_event.clear()
            await hub.broadcast_state()

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=NET_PROBE_INTERVAL_SEC)
        except asyncio.TimeoutError:
            pass


# =============================================================================
# Background Loop 3: Telegram Alert Outbox Worker (httpx connect=2.0, read=3.0)
# =============================================================================


async def send_telegram_row(
    client: httpx.AsyncClient, row: dict[str, Any]
) -> tuple[Literal["sent", "pending", "failed"], str | None]:
    base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    message = str(row["message"])
    snapshot_raw = row.get("snapshot_path")

    async def _post_text() -> httpx.Response:
        return await client.post(
            f"{base_url}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message},
        )

    resp: httpx.Response | None = None
    safe_photo = is_safe_snapshot_path(snapshot_raw) if snapshot_raw else None

    if safe_photo is not None:
        try:
            photo_bytes = await asyncio.to_thread(safe_photo.read_bytes)
            resp = await client.post(
                f"{base_url}/sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": message[:1024]},
                files={"photo": (safe_photo.name, photo_bytes, "image/jpeg")},
            )
        except FileNotFoundError:
            logger.warning(
                "Snapshot lipsă (%s) pentru outbox #%s; fallback automat text-only.",
                safe_photo,
                row["id"],
            )
            resp = await _post_text()
        except OSError as exc:
            logger.warning(
                "Eroare citire snapshot (%s) pentru outbox #%s; fallback text-only.",
                exc,
                row["id"],
            )
            resp = await _post_text()
    else:
        resp = await _post_text()

    if 200 <= resp.status_code < 300:
        return "sent", None

    sanitized_err = f"Telegram HTTP {resp.status_code}"
    if 400 <= resp.status_code < 500 and resp.status_code != 429:
        return "failed", sanitized_err
    return "pending", sanitized_err


async def compute_outbox_wait_timeout(hub: EdgeGuardHub) -> float:
    """Calculează timeout-ul până la cea mai apropiată scadență pending din outbox."""
    now_mono = time.monotonic()
    # Curăță intrările expirate din harta monotonică
    expired_ids = [rid for rid, due in hub._outbox_retry_due_mono.items() if due <= now_mono]
    for rid in expired_ids:
        hub._outbox_retry_due_mono.pop(rid, None)

    candidates: list[float] = [10.0]
    if hub._outbox_retry_due_mono:
        nearest_mono = min(hub._outbox_retry_due_mono.values())
        candidates.append(max(0.2, nearest_mono - now_mono))

    next_db_ts = await hub.store.get_next_outbox_attempt()
    if next_db_ts is not None:
        candidates.append(max(0.2, next_db_ts - time.time()))

    return min(candidates)


STORM_WINDOW_SEC = 60.0
STORM_PENDING_THRESHOLD = 5
STORM_SLOW_CALL_SEC = 2.5


async def alert_outbox_worker_loop(hub: EdgeGuardHub, stop_event: asyncio.Event) -> None:
    timeout = httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=2.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        while not stop_event.is_set():
            # Curăță semnalele înainte de citire pentru a evita race-conditions și busy-loop
            hub.outbox_wakeup_event.clear()
            hub.net_online_event.clear()

            if hub.telegram_enabled and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID and hub.uplink_online:
                pending_rows = await hub.store.fetch_pending_outbox(limit=10)
                max_retries = hub.outbox_max_retries()
                storm_until = float(getattr(hub, "_outbox_storm_until_mono", 0.0))
                if len(pending_rows) >= STORM_PENDING_THRESHOLD:
                    now_mono = time.monotonic()
                    if now_mono + STORM_WINDOW_SEC > storm_until:
                        storm_until = now_mono + STORM_WINDOW_SEC
                        hub._outbox_storm_until_mono = storm_until
                        logger.warning(
                            "Outbox storm-shedding activat/extins %.0fs (%d alerte pending).",
                            STORM_WINDOW_SEC,
                            len(pending_rows),
                        )

                for row in pending_rows:
                    if stop_event.is_set() or not hub.uplink_online:
                        break
                    row_id = int(row["id"])
                    retries = int(row["retry_count"])
                    storm_until = float(getattr(hub, "_outbox_storm_until_mono", storm_until))
                    row_priority = int(row.get("priority", 1))
                    t0 = time.monotonic()
                    if t0 < storm_until and row_priority < 3:
                        effective_row: dict[str, Any] = {**row, "snapshot_path": None}
                    else:
                        effective_row = row

                    try:
                        new_status, err = await hub._send_telegram_row(client, effective_row)
                    except httpx.HTTPError as exc:
                        new_status = "pending"
                        err = f"Network error: {type(exc).__name__}"

                    call_end = time.monotonic()
                    if err == "Telegram HTTP 429" or (call_end - t0) > STORM_SLOW_CALL_SEC:
                        new_until = max(storm_until, call_end + STORM_WINDOW_SEC)
                        storm_until = new_until
                        hub._outbox_storm_until_mono = new_until
                        logger.warning(
                            "Outbox storm-shedding activat/extins %.0fs (err=%s, dur=%.2fs).",
                            STORM_WINDOW_SEC,
                            err,
                            call_end - t0,
                        )

                    if new_status == "sent":
                        hub._outbox_retry_due_mono.pop(row_id, None)
                        await hub.store.update_outbox_row(row_id, "sent", retries, None, None)
                    elif new_status == "failed":
                        hub._outbox_retry_due_mono.pop(row_id, None)
                        await hub.store.update_outbox_row(row_id, "failed", retries + 1, err, None)
                    else:
                        next_retries = retries + 1
                        if next_retries >= max_retries:
                            hub._outbox_retry_due_mono.pop(row_id, None)
                            await hub.store.update_outbox_row(
                                row_id, "failed", next_retries, err, None
                            )
                        else:
                            backoff_sec = hub.compute_outbox_backoff_sec(next_retries)
                            next_attempt_ts = time.time() + backoff_sec
                            hub._outbox_retry_due_mono[row_id] = time.monotonic() + backoff_sec
                            logger.info(
                                "Outbox #%d reprogramat după %.0fs (încercarea %d/%d, eroare: %s).",
                                row_id,
                                backoff_sec,
                                next_retries,
                                max_retries,
                                err,
                            )
                            await hub.store.update_outbox_row(
                                row_id, "pending", next_retries, err, next_attempt_ts
                            )

                if pending_rows:
                    await hub.broadcast_state()

            wait_timeout = await hub._compute_outbox_wait_timeout()
            wait_tasks = [
                asyncio.create_task(hub.outbox_wakeup_event.wait()),
                asyncio.create_task(hub.net_online_event.wait()),
                asyncio.create_task(stop_event.wait()),
            ]
            try:
                _done, pending = await asyncio.wait(
                    wait_tasks,
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
            except asyncio.CancelledError:
                for t in wait_tasks:
                    t.cancel()
                raise
