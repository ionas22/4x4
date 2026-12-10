"""Teste unitare pentru motorul de reguli, CareLedger RFID, acknowledge și calibrate_mq."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException

from tests.conftest import FakeMonotonicClock


async def _count_events(hub_module: Any, rule: str) -> int:
    events = await hub_module.store.get_recent_events(limit=50)
    return sum(1 for ev in events if ev["rule"] == rule)


async def test_gas_threshold_alarm_hysteresis_and_cooldown(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Gaz peste prag -> alarmă critică + releu; sub (prag - 40) iese din histerezis; cooldown blochează a doua alertă."""
    h = hub_module.hub
    assert h.active_profile == "senior"
    threshold = h.current_gas_threshold()  # 380 în profiles.json

    # 1. Spike peste prag -> declanșează alarmă critică și releu ON
    out1 = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold + 20,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert out1.alarm is True
    assert out1.relay is True
    assert h.alarm_level == "critical"
    assert h.gas_in_alarm_hysteresis is True
    assert await _count_events(hub_module, "gas_threshold") == 1

    # 2. A doua citire peste prag în fereastra de cooldown (10s < 60s) -> blocată
    fake_clock.advance(10.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold + 30,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert await _count_events(hub_module, "gas_threshold") == 1

    # 3. Scădere deasupra pragului de histerezis (prag - 30 > prag - 40) -> rămâne în histerezis
    fake_clock.advance(5.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold - 30,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert h.gas_in_alarm_hysteresis is True

    # 4. Scădere sub (prag - 40) -> iese din histerezis
    fake_clock.advance(5.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold - 40,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert h.gas_in_alarm_hysteresis is False

    # 5. Nou spike la doar 25s de la prima alertă (încă în cooldown 60s) -> cooldown trebuie să blocheze a doua alertă
    fake_clock.advance(5.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold + 25,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert await _count_events(hub_module, "gas_threshold") == 1

    # 6. După expirarea cooldown-ului (>60s) și ieșirea din histerezis -> se poate declanșa o nouă alertă
    fake_clock.advance(45.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=threshold + 25,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert await _count_events(hub_module, "gas_threshold") == 2


async def test_mq_warming_up_ignores_high_gas(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Cu mq_warming_up=True, valorile mari de gaz nu declanșează alarmă sau releu."""
    h = hub_module.hub
    out = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=900,
            mq_warming_up=True,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    assert out.alarm is False
    assert out.relay is False
    assert await _count_events(hub_module, "gas_threshold") == 0


async def test_child_profile_pir_requires_parent_rfid_window(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Profil child: PIR fără RFID -> alertă; PIR după card de părinte în fereastră -> fără alertă."""
    h = hub_module.hub
    h.active_profile = "child"

    # 1. PIR fără autentificare RFID -> declanșează alertă pir_requires_rfid_window_sec
    out_unauth = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=True,
            rfid_uid=None,
            temp_c=22.5,
        )
    )
    assert out_unauth.alarm is True
    assert "pir_requires_rfid_window_sec" in h.active_rules
    assert await _count_events(hub_module, "pir_requires_rfid_window_sec") == 1

    # Resetăm alarma și trecem peste cooldown (30s în profilul child)
    await h.acknowledge()
    fake_clock.advance(35.0)

    # 2. Scan card părinte (04A1B2C3) urmat de PIR în fereastra de 15s -> fără alertă
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid="04A1B2C3",
            temp_c=22.5,
        )
    )
    fake_clock.advance(5.0)
    out_auth = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=True,
            rfid_uid=None,
            temp_c=22.5,
        )
    )
    assert out_auth.alarm is False
    assert await _count_events(hub_module, "pir_requires_rfid_window_sec") == 1


async def test_rfid_careledger_checkin_debounce_checkout_and_unknown(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """RFID: check-in, debounce 3s, check-out și card necunoscut -> eveniment warning."""
    h = hub_module.hub

    # 1. Check-in îngrijitor (04D4E5F6)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=120,
            mq_warming_up=False,
            pir=False,
            rfid_uid="04D4E5F6",
            temp_c=22.0,
        )
    )
    assert "04D4E5F6" in h.careledger_active_sessions
    events = await hub_module.store.get_recent_events(limit=10)
    assert events[0]["rule"] == "careledger_rfid"
    assert "CHECK-IN" in events[0]["message"]

    # 2. Debounce sub 3s (+1.5s) -> ignorat, fără al doilea eveniment
    fake_clock.advance(1.5)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=120,
            mq_warming_up=False,
            pir=False,
            rfid_uid="04D4E5F6",
            temp_c=22.0,
        )
    )
    assert "04D4E5F6" in h.careledger_active_sessions
    assert await _count_events(hub_module, "careledger_rfid") == 1

    # 3. După >= 3s (+4s) -> check-out
    fake_clock.advance(4.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=120,
            mq_warming_up=False,
            pir=False,
            rfid_uid="04D4E5F6",
            temp_c=22.0,
        )
    )
    assert "04D4E5F6" not in h.careledger_active_sessions
    events = await hub_module.store.get_recent_events(limit=10)
    assert events[0]["rule"] == "careledger_rfid"
    assert "CHECK-OUT" in events[0]["message"]

    # 4. Card necunoscut -> eveniment warning rfid_unknown
    fake_clock.advance(5.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=120,
            mq_warming_up=False,
            pir=False,
            rfid_uid="DEADBEEF",
            temp_c=22.0,
        )
    )
    events = await hub_module.store.get_recent_events(limit=10)
    assert events[0]["rule"] == "rfid_unknown"
    assert events[0]["severity"] == "warning"


async def test_acknowledge_stops_alarm_relay_and_resets_cooldowns_in_demo_mode(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Acknowledge oprește alarma și releul; în Demo Mode resetează cooldown-urile."""
    h = hub_module.hub
    h.demo_mode = True

    out_alarm = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=500,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert out_alarm.alarm is True
    assert out_alarm.relay is True
    assert "gas_threshold" in h.rule_last_fired_mono

    ack_res = await h.acknowledge()
    assert ack_res["ok"] is True
    assert ack_res["alarm"] is False
    assert ack_res["relay"] is False
    assert ack_res["cooldowns_reset"] is True
    assert h.rule_last_fired_mono == {}

    # Confirmă că un nou spike se poate declanșa imediat după ACK în Demo Mode
    fake_clock.advance(1.0)
    out_again = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=500,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=24.0,
        )
    )
    assert out_again.alarm is True
    assert await _count_events(hub_module, "gas_threshold") == 2


async def test_calibrate_mq_requires_telemetry_and_caps_at_1023(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """calibrate_mq -> 400 fără telemetrie, apoi prag = gas_raw + 150 plafonat la 1023."""
    h = hub_module.hub

    with pytest.raises(HTTPException) as exc_info:
        await h.calibrate_mq(force=False)
    assert exc_info.value.status_code == 400

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=260,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    res_mid = await h.calibrate_mq(force=False)
    assert res_mid["gas_threshold"] == 410
    assert h.current_gas_threshold() == 410

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=950,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    res_cap = await h.calibrate_mq(force=False)
    assert res_cap["gas_threshold"] == 1023
    assert h.current_gas_threshold() == 1023


async def test_vision_roi_alert_triggers_and_respects_child_rfid_suppression(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """process_vision declanșează vision_roi_alert și o suprimă în profilul child când există RFID autorizat."""
    h = hub_module.hub
    h.active_profile = "child"

    # 1. Fără RFID autorizat -> alertă ROI
    out1 = await h.process_vision(
        hub_module.VisionIn(
            person_present=True,
            motion_in_roi=True,
            roi_id="kitchen_stove",
            confidence=0.91,
            timestamp="2026-12-09T12:00:00Z",
        )
    )
    assert out1.alarm is True
    assert await _count_events(hub_module, "vision_roi_alert") == 1

    await h.acknowledge()
    fake_clock.advance(40.0)

    # 2. Cu RFID părinte în fereastra activă -> suprimată
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=140,
            mq_warming_up=False,
            pir=False,
            rfid_uid="04A1B2C3",
            temp_c=22.0,
        )
    )
    fake_clock.advance(3.0)
    out2 = await h.process_vision(
        hub_module.VisionIn(
            person_present=True,
            motion_in_roi=True,
            roi_id="kitchen_stove",
            confidence=0.95,
            timestamp="2026-12-09T12:00:43Z",
        )
    )
    assert out2.alarm is False
    assert await _count_events(hub_module, "vision_roi_alert") == 1


async def test_manual_relay_command_queued_one_shot_and_consumed_by_telemetry(
    make_client: Any,
) -> None:
    """POST /api/relay pune comanda one-shot în relay_cmd pe următorul /api/telemetry, apoi dispare."""
    from tests.conftest import TEST_API_KEY

    async with make_client("127.0.0.1", 1234) as client:
        r_cmd = await client.post("/api/relay", json={"action": "UNLOCK", "duration_ms": 25000})
        assert r_cmd.status_code == 200
        assert r_cmd.json()["relay_cmd"] == "UNLOCK:25000"

        telem_payload = {
            "gas_raw": 190,
            "mq_warming_up": False,
            "pir": False,
            "rfid_uid": None,
            "temp_c": 23.2,
            "hum_pct": 47.5,
            "hw_relay": False,
            "hw_gas_alarm": False,
        }
        r_t1 = await client.post(
            "/api/telemetry",
            json=telem_payload,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert r_t1.status_code == 200
        assert r_t1.json() == {
            "ok": True,
            "alarm": False,
            "relay": False,
            "relay_cmd": "UNLOCK:25000",
        }

        # Al doilea pachet de telemetrie nu mai conține relay_cmd (consumat one-shot)
        r_t2 = await client.post(
            "/api/telemetry",
            json=telem_payload,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert r_t2.status_code == 200
        assert r_t2.json() == {"ok": True, "alarm": False, "relay": False}


async def test_rfid_live_enrollment_sqlite_auto_unlock_and_revocation(
    hub_module: Any,
    make_client: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Scan necunoscut -> last_unknown_rfid; POST /api/rfid/add îl salvează în SQLite; rescanarea declanșează UNLOCK:10000 + CareLedger; delete îl revocă."""
    h = hub_module.hub

    # 1. Scan card necunoscut -> setează last_unknown_rfid, fără relay_cmd
    out_unk = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=160,
            mq_warming_up=False,
            pir=False,
            rfid_uid="11223344",
            temp_c=23.0,
            hum_pct=52.0,
            hw_relay=False,
            hw_gas_alarm=False,
        )
    )
    assert h.last_unknown_rfid == "11223344"
    assert out_unk.relay_cmd is None

    # 2. Înrolare live prin POST /api/rfid/add (loopback)
    async with make_client("127.0.0.1", 1234) as client:
        r_add = await client.post(
            "/api/rfid/add",
            json={"uid": "11223344", "label": "Card Nou Demo", "role": "parent"},
        )
        assert r_add.status_code == 200
        assert r_add.json()["ok"] is True
        assert h.last_unknown_rfid is None

        # 3. După debounce (4s), scanarea cardului înrolat rezolvă rolul din SQLite, face CHECK-IN și trimite UNLOCK:10000
        fake_clock.advance(4.0)
        out_ok = await h.process_telemetry(
            hub_module.TelemetryIn(
                gas_raw=160,
                mq_warming_up=False,
                pir=False,
                rfid_uid="11223344",
                temp_c=23.0,
                hum_pct=52.0,
                hw_relay=True,
                hw_gas_alarm=False,
            )
        )
        assert h.sensors["rfid_role"] == "parent"
        assert h.sensors["hum_pct"] == 52.0
        assert out_ok.relay_cmd == "UNLOCK:10000"
        assert "11223344" in h.careledger_active_sessions

        snap = await h.build_ws_snapshot()
        assert snap["sensors"]["hum_pct"] == 52.0
        assert snap["relay"]["active"] is True
        assert snap["relay"]["hw_active"] is True
        assert any(c["uid"] == "11223344" and c["source"] == "db" for c in snap["rfid_cards"])

        # 4. Revocare prin POST /api/rfid/delete
        r_del = await client.post("/api/rfid/delete", json={"uid": "11223344"})
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True

        fake_clock.advance(4.0)
        out_revoked = await h.process_telemetry(
            hub_module.TelemetryIn(
                gas_raw=160,
                mq_warming_up=False,
                pir=False,
                rfid_uid="11223344",
                temp_c=23.0,
                hw_relay=False,
                hw_gas_alarm=True,
            )
        )
        assert h.sensors["rfid_role"] == "unknown"
        assert h.last_unknown_rfid == "11223344"
        assert out_revoked.relay_cmd is None

        # Verifică reflectarea fail-safe gaz Arduino în snapshot WS
        snap_fs = await h.build_ws_snapshot()
        assert snap_fs["relay"]["active"] is True
        assert snap_fs["relay"]["hw_gas_alarm"] is True
        assert snap_fs["relay"]["source"] == "fail_safe"


async def test_rail_sag_masks_gas_spike_after_control_relay(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#27 pozitiv (salt gaz): control_relay('UNLOCK') + salt gas_raw peste prag -> relay_rail_sag, fără alarmă gas_threshold."""
    h = hub_module.hub

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )

    await h.control_relay("UNLOCK")
    fake_clock.advance(1.0)

    resp = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=500,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )

    assert resp.alarm is False
    assert resp.relay is False
    assert h.alarm_active is False
    assert await _count_events(hub_module, "relay_rail_sag") == 1
    assert await _count_events(hub_module, "gas_threshold") == 0


async def test_rail_sag_warmup_reset_near_relay_does_not_trigger_brownout(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#27 pozitiv (warmup reset): tranziție releu + mq_warming_up False->True -> relay_rail_sag și NU power_brownout."""
    h = hub_module.hub

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
            hw_relay=False,
        )
    )

    fake_clock.advance(1.0)
    resp = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=True,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
            hw_relay=True,
        )
    )

    assert resp.alarm is False
    assert resp.relay is False
    assert await _count_events(hub_module, "relay_rail_sag") == 1
    assert await _count_events(hub_module, "power_brownout") == 0


async def test_gas_spike_without_relay_transition_triggers_gas_threshold(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#27 negativ: salt gas_raw peste prag fără tranziție releu declanșează normal gas_threshold."""
    h = hub_module.hub

    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )

    fake_clock.advance(5.0)
    resp = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=500,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )

    assert resp.alarm is True
    assert resp.relay is True
    assert await _count_events(hub_module, "gas_threshold") == 1
    assert await _count_events(hub_module, "relay_rail_sag") == 0


async def test_power_brownout_recurrent_and_uplink_drop_correlated(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """#35: două reset-uri mq_warming_up fără releu sau un reset corelat cu _last_uplink_drop_mono declanșează power_brownout (fără alarmă)."""
    h = hub_module.hub

    # A. Două tranziții mq_warming_up: False -> True fără tranziție releu
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    fake_clock.advance(10.0)
    resp1 = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=True,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    assert resp1.alarm is False
    assert await _count_events(hub_module, "power_brownout") == 0

    fake_clock.advance(10.0)
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    fake_clock.advance(10.0)
    resp2 = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=True,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    assert resp2.alarm is False
    assert resp2.relay is False
    assert await _count_events(hub_module, "power_brownout") == 1

    # B. O singură tranziție mq_warming_up: False -> True corelată cu _last_uplink_drop_mono recent
    fake_clock.advance(2000.0)  # expiră fereastra de 1800s și cooldown-ul de 120s
    await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=False,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    h._last_uplink_drop_mono = fake_clock.now
    fake_clock.advance(15.0)
    resp3 = await h.process_telemetry(
        hub_module.TelemetryIn(
            gas_raw=150,
            mq_warming_up=True,
            pir=False,
            rfid_uid=None,
            temp_c=23.0,
        )
    )
    assert resp3.alarm is False
    assert resp3.relay is False
    assert await _count_events(hub_module, "power_brownout") == 2



async def test_vision_roi_alert_once_per_presence_episode(
    hub_module: Any,
    fake_clock: FakeMonotonicClock,
) -> None:
    """Profil senior: o persoană văzută continuu (raport la 10 s) dă o singură alertă, nu una pe minut."""
    h = hub_module.hub
    h.active_profile = "senior"
    h.demo_mode = False

    def seen() -> Any:
        return hub_module.VisionIn(
            person_present=True,
            motion_in_roi=True,
            roi_id="main_zone",
            confidence=1.0,
            timestamp="2026-12-10T12:00:00Z",
        )

    await h.process_vision(seen())
    assert await _count_events(hub_module, "vision_roi_alert") == 1
    await h.acknowledge()

    # 30 de minute de prezență continuă: nicio alertă nouă
    for _ in range(180):
        fake_clock.advance(10.0)
        await h.process_vision(seen())
    assert await _count_events(hub_module, "vision_roi_alert") == 1

    # Persoana pleacă 6 minute, apoi revine: episod nou -> o alertă nouă
    fake_clock.advance(360.0)
    await h.process_vision(seen())
    assert await _count_events(hub_module, "vision_roi_alert") == 2

    # Plecare scurtă (2 min) și revenire: același episod, fără alertă
    await h.acknowledge()
    fake_clock.advance(120.0)
    await h.process_vision(seen())
    assert await _count_events(hub_module, "vision_roi_alert") == 2
