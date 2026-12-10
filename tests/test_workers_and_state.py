"""Teste pentru workers.py (watchdog stale->offline, backoff alert_outbox), runtime_state.json și seconds_since_activity."""

from __future__ import annotations

import asyncio
import importlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import FakeMonotonicClock, REPO_ROOT


def _active_workers() -> Any:
    return importlib.import_module("edgeguard.workers")


async def _run_single_loop_iteration(
    loop_coro_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rulează exact o iterație a unei bucle async care așteaptă pe stop_event via asyncio.wait_for."""
    workers = _active_workers()
    stop_event = asyncio.Event()

    async def _stop_after_first_wait(_awaitable: Any, timeout: float = 0.0) -> None:
        if hasattr(_awaitable, "close"):
            _awaitable.close()
        stop_event.set()
        raise asyncio.TimeoutError

    monkeypatch.setattr(workers.asyncio, "wait_for", _stop_after_first_wait)
    await loop_coro_factory(stop_event)


async def test_watchdog_transitions_online_to_stale_to_offline_and_recovers(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Watchdog: online -> stale la 50% (fără alertă) -> offline la 100% (warning) -> recovered la reluare."""
    workers = _active_workers()
    h = hub_module.hub
    assert h.current_watchdog_timeout() == 25.0  # production_watchdog_seconds din profiles.json

    # 1. Primim telemetrie -> nodul devine online
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=140,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    assert h.node_status == "online"

    # 2. Avansăm la jumătatea timeout-ului (12.5s) -> STALE fără alertă
    fake_clock.advance(12.5)
    await _run_single_loop_iteration(
        lambda ev: workers.monitor_watchdog_and_inactivity_loop(h, ev),
        monkeypatch,
    )
    assert h.node_status == "stale"
    assert h.alarm_active is False
    events_stale = await hub_module.store.get_recent_events(limit=20)
    assert not any(ev["rule"] == "node_watchdog" for ev in events_stale)

    # 3. Avansăm peste timeout complet (+13.5s -> total 26s >= 25s) -> OFFLINE cu alertă warning
    fake_clock.advance(13.5)
    await _run_single_loop_iteration(
        lambda ev: workers.monitor_watchdog_and_inactivity_loop(h, ev),
        monkeypatch,
    )
    assert h.node_status == "offline"
    assert h.alarm_active is True
    assert h.alarm_level == "warning"
    assert h.relay_active is False
    events_offline = await hub_module.store.get_recent_events(limit=20)
    assert any(ev["rule"] == "node_watchdog" and ev["severity"] == "warning" for ev in events_offline)

    # 4. Reluarea telemetriei -> revine online și loghează node_watchdog_recovered
    fake_clock.advance(2.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=142,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.1,
        )
    )
    assert h.node_status == "online"
    events_rec = await hub_module.store.get_recent_events(limit=20)
    assert any(ev["rule"] == "node_watchdog_recovered" for ev in events_rec)


async def test_outbox_exponential_backoff_and_max_retries_failure(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outbox aplică backoff exponențial (30s, 60s, 120s...), respectă next_attempt_at și marchează failed la max_retries."""
    workers = _active_workers()
    h = hub_module.hub
    assert h.outbox_max_retries() == 5
    assert h.outbox_retry_backoff_sec() == 30.0
    assert h.compute_outbox_backoff_sec(1) == 30.0
    assert h.compute_outbox_backoff_sec(2) == 60.0
    assert h.compute_outbox_backoff_sec(3) == 120.0
    assert h.compute_outbox_backoff_sec(10) == 900.0  # plafonat la OUTBOX_MAX_BACKOFF_SEC

    fake_wall = {"now": 1_700_000_000.0}
    monkeypatch.setattr(workers.time, "time", lambda: fake_wall["now"])
    monkeypatch.setattr(hub_module.store, "_sync_fetch_pending_outbox_orig", None, raising=False)
    monkeypatch.setattr(workers, "TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setattr(workers, "TELEGRAM_CHAT_ID", "123456")

    h.uplink_online = True
    h.telegram_enabled = True
    row_id = await hub_module.store.enqueue_outbox("Test alert backoff", None)

    async def _always_503(_client: httpx.AsyncClient, _row: dict[str, Any]) -> tuple[str, str]:
        return "pending", "Telegram HTTP 503"

    monkeypatch.setattr(h, "_send_telegram_row", _always_503)

    # Rulează 1 iterație a worker-ului outbox
    stop_event = asyncio.Event()
    orig_wait = workers.asyncio.wait

    async def _stop_after_one_pass(tasks: Any, timeout: float = 0.0, return_when: Any = None) -> Any:
        stop_event.set()
        return await orig_wait(tasks, timeout=0.05, return_when=return_when)

    monkeypatch.setattr(workers.asyncio, "wait", _stop_after_one_pass)
    await workers.alert_outbox_worker_loop(h, stop_event)

    # După primul eșec: retry_count=1, next_attempt_at ~ now + 30s, nu mai e scadent imediat
    stats1 = await hub_module.store.get_outbox_stats()
    assert stats1["pending_count"] == 1
    assert stats1["failed_count"] == 0
    assert stats1["last_error"] == "Telegram HTTP 503"

    next_attempt = await hub_module.store.get_next_outbox_attempt()
    assert next_attempt is not None
    assert abs(next_attempt - (fake_wall["now"] + 30.0)) < 1.0
    assert await hub_module.store.fetch_pending_outbox(limit=10) == []

    # Verifică compute_outbox_wait_timeout când mai sunt 4s până la scadență
    h._outbox_retry_due_mono[row_id] = fake_clock.now + 4.0
    wait_sec = await workers.compute_outbox_wait_timeout(h)
    assert 3.5 <= wait_sec <= 4.5

    # Avansează ceasul real în viitor și duce retry-urile până la max_retries=5 -> status='failed'
    for expected_retry in range(2, 6):
        fake_wall["now"] += 1000.0
        fake_clock.advance(1000.0)
        # Actualizăm explicit next_attempt_at în trecut pentru SQLite fetch_pending_outbox (folosește time.time())
        due_rows = await hub_module.store.fetch_pending_outbox(limit=10)
        assert len(due_rows) == 1
        stop_ev = asyncio.Event()

        async def _stop_pass(tasks: Any, timeout: float = 0.0, return_when: Any = None, _ev: asyncio.Event = stop_ev) -> Any:
            _ev.set()
            return await orig_wait(tasks, timeout=0.05, return_when=return_when)

        monkeypatch.setattr(workers.asyncio, "wait", _stop_pass)
        await workers.alert_outbox_worker_loop(h, stop_ev)

        stats = await hub_module.store.get_outbox_stats()
        if expected_retry < 5:
            assert stats["pending_count"] == 1
            assert stats["failed_count"] == 0
        else:
            assert stats["pending_count"] == 0
            assert stats["failed_count"] == 1


async def test_send_telegram_row_status_mapping(
    hub_module: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """send_telegram_row: 200 -> sent, 400 -> failed, 429/502 -> pending."""
    workers = _active_workers()
    monkeypatch.setattr(workers, "TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setattr(workers, "TELEGRAM_CHAT_ID", "9999")

    cases = [
        (200, "sent"),
        (400, "failed"),
        (429, "pending"),
        (502, "pending"),
    ]
    for status_code, expected_state in cases:
        transport = httpx.MockTransport(lambda _req, code=status_code: httpx.Response(code, json={"ok": code == 200}))
        async with httpx.AsyncClient(transport=transport) as client:
            state, err = await workers.send_telegram_row(
                client,
                {"id": 1, "message": "EdgeGuard test", "snapshot_path": None},
            )
        assert state == expected_state
        if expected_state == "sent":
            assert err is None
        else:
            assert err == f"Telegram HTTP {status_code}"


async def test_runtime_state_atomic_persistence_and_reload(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
    tmp_path: Path,
) -> None:
    """Starea runtime (profil, demo_mode, policy, gas_threshold_override) se persistă atomic și se reîncarcă fără a modifica profiles.json."""
    profiles_file = REPO_ROOT / "profiles.json"
    profiles_before = profiles_file.read_bytes()

    h = hub_module.hub
    h.active_profile = "child"
    h.demo_mode = True
    h.telegram_enabled = False
    h.alert_media_policy = "snapshot_on_critical"
    await h.save_runtime_state()

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=210,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    cal = await h.calibrate_mq(force=False)
    assert cal["gas_threshold"] == 360

    state_file = tmp_path / "runtime_state.json"
    assert state_file.is_file()
    persisted = json.loads(state_file.read_text(encoding="utf-8"))
    assert persisted["active_profile"] == "child"
    assert persisted["demo_mode"] is True
    assert persisted["telegram_enabled"] is False
    assert persisted["alert_media_policy"] == "snapshot_on_critical"
    assert persisted["gas_threshold_override"]["child"] == 360

    # Reinstanțiere EdgeGuardHub -> trebuie să încarce exact starea persistată
    reloaded = hub_module.EdgeGuardHub(hub_module.store)
    assert reloaded.active_profile == "child"
    assert reloaded.demo_mode is True
    assert reloaded.telegram_enabled is False
    assert reloaded.alert_media_policy == "snapshot_on_critical"
    assert reloaded.current_gas_threshold() == 360
    assert reloaded.current_watchdog_timeout() == 12.0

    # profiles.json versionat rămâne neatins
    assert profiles_file.read_bytes() == profiles_before


async def test_ws_snapshot_exposes_server_seconds_since_activity(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """build_ws_snapshot trimite seconds_since_activity calculat pe server și resetat la PIR/Vision."""
    h = hub_module.hub
    fake_clock.advance(42.5)
    snap1 = await h.build_ws_snapshot()
    assert snap1["seconds_since_activity"] == 42.5

    # PIR activ resetează last_activity_mono
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=140,
            mq_warming_up=False,
            pir=True,
            rfid_uid=None,
            temp_c=22.0,
        )
    )
    snap2 = await h.build_ws_snapshot()
    assert snap2["seconds_since_activity"] == 0.0


async def test_outbox_priority_ordering_and_severity_mapping(
    hub_module: Any,
) -> None:
    """fetch_pending_outbox livrează critical (3) înaintea warning (2) și info (1), iar _dispatch_alert_side_effects mapează severitățile."""
    id_info = await hub_module.store.enqueue_outbox("Info veche", "/tmp/info.jpg", priority=1)
    id_warn = await hub_module.store.enqueue_outbox("Warning mediu", "/tmp/warn.jpg", priority=2)
    id_crit_1 = await hub_module.store.enqueue_outbox("Critical 1", "/tmp/crit1.jpg", priority=3)
    id_crit_2 = await hub_module.store.enqueue_outbox("Critical 2", "/tmp/crit2.jpg", priority=3)

    rows = await hub_module.store.fetch_pending_outbox(limit=10)
    assert [r["id"] for r in rows] == [id_crit_1, id_crit_2, id_warn, id_info]
    assert [r["priority"] for r in rows] == [3, 3, 2, 1]

    # Marchează rândurile anterioare sent și verifică maparea severității din _dispatch_alert_side_effects
    for r in rows:
        await hub_module.store.update_outbox_row(r["id"], "sent", 0, None)

    h = hub_module.hub
    h.telegram_enabled = True
    await h._dispatch_alert_side_effects(
        rule="test_info", severity="info", message="Alertă info", request_snapshot=False
    )
    await h._dispatch_alert_side_effects(
        rule="test_warn", severity="warning", message="Alertă warning", request_snapshot=False
    )
    await h._dispatch_alert_side_effects(
        rule="test_crit", severity="critical", message="Alertă critical", request_snapshot=False
    )

    mapped_rows = await hub_module.store.fetch_pending_outbox(limit=10)
    assert len(mapped_rows) == 3
    assert [r["priority"] for r in mapped_rows] == [3, 2, 1]
    assert "CRITICAL]" in mapped_rows[0]["message"]
    assert "WARNING]" in mapped_rows[1]["message"]
    assert "INFO]" in mapped_rows[2]["message"]


async def test_outbox_priority_migration_idempotent_on_legacy_db(
    hub_module: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Migrarea SQLite adaugă idempotent coloana priority și indexul pe o bază existentă fără coloana priority."""
    store_mod = importlib.import_module("edgeguard.store")
    legacy_db = tmp_path / "legacy_events.db"

    # Creează o bază legacy fără coloana `priority` și cu un rând pending preexistent
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE alert_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            message TEXT NOT NULL,
            snapshot_path TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            retry_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            next_attempt_at REAL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO alert_outbox (created_at, message, snapshot_path, status, retry_count, last_error, next_attempt_at)
        VALUES ('2026-01-01T00:00:00Z', 'Legacy alert', '/tmp/legacy.jpg', 'pending', 0, NULL, NULL)
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(store_mod, "SSD_MOUNT_POINT", tmp_path / "no_ssd_mount")
    monkeypatch.setattr(store_mod, "FALLBACK_DB_PATH", legacy_db)

    legacy_store = store_mod.SQLiteStore()
    try:
        await legacy_store.initialize()

        # Re-inițializare a doua oară -> trebuie să fie complet idempotentă
        await legacy_store.close()
        await legacy_store.initialize()

        with sqlite3.connect(str(legacy_db)) as check_conn:
            cols = {row[1] for row in check_conn.execute("PRAGMA table_info(alert_outbox)").fetchall()}
            indexes = {
                row[0]
                for row in check_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='alert_outbox'"
                ).fetchall()
            }

        assert "priority" in cols
        assert "idx_outbox_status_prio_id" in indexes

        rows = await legacy_store.fetch_pending_outbox(limit=10)
        assert len(rows) == 1
        assert rows[0]["message"] == "Legacy alert"
        assert rows[0]["priority"] == 1
    finally:
        await legacy_store.close()


async def _run_outbox_one_pass(
    h: Any,
    workers: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()
    orig_wait = workers.asyncio.wait

    async def _stop_after_one_pass(tasks: Any, timeout: float = 0.0, return_when: Any = None) -> Any:
        stop_event.set()
        return await orig_wait(tasks, timeout=0.05, return_when=return_when)

    monkeypatch.setattr(workers.asyncio, "wait", _stop_after_one_pass)
    await workers.alert_outbox_worker_loop(h, stop_event)


async def test_outbox_storm_shedding_volume_429_and_slow_call(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storm-shedding elimină snapshot_path pentru warning/info, păstrează snapshot_path pentru critical (volum >=5, HTTP 429, latență >2.5s)."""
    workers = _active_workers()
    h = hub_module.hub
    monkeypatch.setattr(workers, "TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setattr(workers, "TELEGRAM_CHAT_ID", "123456")
    h.uplink_online = True
    h.telegram_enabled = True

    # --- A. Trigger prin volum >= 5 rânduri pending ---
    await hub_module.store.enqueue_outbox("Info 1", "/tmp/info1.jpg", priority=1)
    await hub_module.store.enqueue_outbox("Warn 1", "/tmp/warn1.jpg", priority=2)
    await hub_module.store.enqueue_outbox("Info 2", "/tmp/info2.jpg", priority=1)
    await hub_module.store.enqueue_outbox("Warn 2", "/tmp/warn2.jpg", priority=2)
    await hub_module.store.enqueue_outbox("Crit 1", "/tmp/crit1.jpg", priority=3)

    calls_vol: list[dict[str, Any]] = []

    async def _spy_ok(_client: httpx.AsyncClient, row: dict[str, Any]) -> tuple[str, str | None]:
        calls_vol.append(dict(row))
        return "sent", None

    monkeypatch.setattr(h, "_send_telegram_row", _spy_ok)
    await _run_outbox_one_pass(h, workers, monkeypatch)

    assert len(calls_vol) == 5
    # Critical este livrat primul și păstrează snapshot_path intact
    assert calls_vol[0]["message"] == "Crit 1"
    assert calls_vol[0]["priority"] == 3
    assert calls_vol[0]["snapshot_path"] == "/tmp/crit1.jpg"
    # Warning și info primesc snapshot_path=None în fereastra de storm
    for row in calls_vol[1:]:
        assert row["priority"] < 3
        assert row["snapshot_path"] is None
    assert h._outbox_storm_until_mono == fake_clock.now + 60.0

    # --- B. Trigger prin Telegram HTTP 429 ---
    fake_clock.advance(65.0)  # expiră fereastra anterioară de storm
    crit_429_id = await hub_module.store.enqueue_outbox("Crit 429", "/tmp/crit429.jpg", priority=3)
    await hub_module.store.enqueue_outbox("Warn after 429", "/tmp/warn429.jpg", priority=2)
    await hub_module.store.enqueue_outbox("Info after 429", "/tmp/info429.jpg", priority=1)

    calls_429: list[dict[str, Any]] = []

    async def _spy_429(_client: httpx.AsyncClient, row: dict[str, Any]) -> tuple[str, str | None]:
        calls_429.append(dict(row))
        if row["id"] == crit_429_id:
            return "pending", "Telegram HTTP 429"
        return "sent", None

    monkeypatch.setattr(h, "_send_telegram_row", _spy_429)
    await _run_outbox_one_pass(h, workers, monkeypatch)

    assert len(calls_429) == 3
    assert calls_429[0]["message"] == "Crit 429"
    assert calls_429[0]["snapshot_path"] == "/tmp/crit429.jpg"
    assert calls_429[1]["message"] == "Warn after 429"
    assert calls_429[1]["snapshot_path"] is None
    assert calls_429[2]["message"] == "Info after 429"
    assert calls_429[2]["snapshot_path"] is None
    assert h._outbox_storm_until_mono == fake_clock.now + 60.0

    # Un alt critical sosit în aceeași fereastră activă de storm păstrează snapshot_path
    await hub_module.store.enqueue_outbox("Crit during storm", "/tmp/crit_storm.jpg", priority=3)
    calls_during_storm: list[dict[str, Any]] = []

    async def _spy_storm_crit(_client: httpx.AsyncClient, row: dict[str, Any]) -> tuple[str, str | None]:
        calls_during_storm.append(dict(row))
        return "sent", None

    monkeypatch.setattr(h, "_send_telegram_row", _spy_storm_crit)
    await _run_outbox_one_pass(h, workers, monkeypatch)
    assert len(calls_during_storm) == 1
    assert calls_during_storm[0]["message"] == "Crit during storm"
    assert calls_during_storm[0]["snapshot_path"] == "/tmp/crit_storm.jpg"

    # Curăță rândul crit_429 (care e în backoff) ca să nu interfereze cu C
    await hub_module.store.update_outbox_row(crit_429_id, "sent", 1, None)

    # --- C. Trigger prin apel lent (> 2.5s) ---
    fake_clock.advance(65.0)  # expiră fereastra de storm
    await hub_module.store.enqueue_outbox("Warn slow", "/tmp/warn_slow.jpg", priority=2)
    await hub_module.store.enqueue_outbox("Info after slow", "/tmp/info_slow.jpg", priority=1)

    calls_slow: list[dict[str, Any]] = []

    async def _spy_slow(_client: httpx.AsyncClient, row: dict[str, Any]) -> tuple[str, str | None]:
        calls_slow.append(dict(row))
        if row["message"] == "Warn slow":
            fake_clock.advance(3.0)  # > 2.5s -> activează storm-shedding
        return "sent", None

    monkeypatch.setattr(h, "_send_telegram_row", _spy_slow)
    await _run_outbox_one_pass(h, workers, monkeypatch)

    assert len(calls_slow) == 2
    assert calls_slow[0]["message"] == "Warn slow"
    assert calls_slow[0]["snapshot_path"] == "/tmp/warn_slow.jpg"
    assert calls_slow[1]["message"] == "Info after slow"
    assert calls_slow[1]["snapshot_path"] is None
    assert h._outbox_storm_until_mono == fake_clock.now + 60.0


async def test_rpi_power_thermal_diagnostic_warning_and_outbox(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#30: check_rpi_power_thermal cu 0x50005 emite eveniment rpi_power_thermal + outbox, fără alarm_active=True."""
    workers = _active_workers()
    h = hub_module.hub

    monkeypatch.setattr(workers, "read_rpi_thermal_status", lambda: (64.2, 0x50005))

    fired = await workers.check_rpi_power_thermal(h, fake_clock.now)
    assert fired is True
    assert h.alarm_active is False
    assert h.relay_active is False

    # Așteaptă task-ul background de enqueue outbox
    bg_tasks = list(h._background_tasks)
    if bg_tasks:
        await asyncio.gather(*bg_tasks)

    events = await hub_module.store.get_recent_events(limit=10)
    assert any(ev["rule"] == "rpi_power_thermal" and ev["severity"] == "warning" for ev in events)

    pending = await hub_module.store.fetch_pending_outbox(limit=10)
    assert any("rpi_power_thermal" in r["message"] and r["priority"] == 2 for r in pending)

    # Cooldown 900s: nu se re-emite după 60s
    fake_clock.advance(60.0)
    assert await workers.check_rpi_power_thermal(h, fake_clock.now) is False


async def test_ack_latency_anomaly_detected_after_baseline(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#38: 5 ACK-uri anterioare de 10s + un ACK nou la 90s declanșează eveniment info ack_latency_anomaly."""
    h = hub_module.hub
    await hub_module.store.kv_set("ack_latencies_sec", [10.0, 10.0, 10.0, 10.0, 10.0])

    await h.trigger_alert(
        rule="gas_threshold",
        severity="critical",
        message="Test gaz ACK latency",
        latch_relay=True,
        now_mono=fake_clock.now,
        request_snapshot=False,
    )
    assert h._alarm_started_mono == fake_clock.now

    fake_clock.advance(90.0)
    await h.acknowledge()
    assert h._alarm_started_mono is None

    events = await hub_module.store.get_recent_events(limit=10)
    assert any(
        ev["rule"] == "ack_latency_anomaly" and ev["severity"] == "info" and ev["acknowledged"] is True
        for ev in events
    )
    stored = await hub_module.store.kv_get("ack_latencies_sec")
    assert stored == [10.0, 10.0, 10.0, 10.0, 10.0, 90.0]


async def test_kiosk_ws_escalation_enqueues_priority_3_when_no_ws_clients(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#38: alarmă activă neconfirmată de 20s cu ws_clients gol -> kiosk_ws_disconnected + outbox priority=3."""
    workers = _active_workers()
    h = hub_module.hub
    h.ws_clients.clear()

    await h.trigger_alert(
        rule="gas_threshold",
        severity="critical",
        message="Test gaz WS drop",
        latch_relay=True,
        now_mono=fake_clock.now,
        request_snapshot=False,
    )

    # Sub pragul de grație (10s < 15s) -> nu escaladează încă
    fake_clock.advance(10.0)
    assert await workers.check_kiosk_ws_escalation(h, fake_clock.now) is False

    # La 20s (>= 15s) cu 0 clienți WS -> escaladează cu priority=3
    fake_clock.advance(10.0)
    assert await workers.check_kiosk_ws_escalation(h, fake_clock.now) is True

    events = await hub_module.store.get_recent_events(limit=10)
    assert any(ev["rule"] == "kiosk_ws_disconnected" and ev["severity"] == "warning" for ev in events)

    pending = await hub_module.store.fetch_pending_outbox(limit=10)
    assert any("kiosk_ws_disconnected" in r["message"] and r["priority"] == 3 for r in pending)

    # Cooldown 300s -> a doua apelare imediată nu re-emite
    assert await workers.check_kiosk_ws_escalation(h, fake_clock.now) is False


