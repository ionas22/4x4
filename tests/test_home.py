"""Teste pentru panoul Smart Home: setări, termostat, confort, notițe/mementouri, istoric, vreme."""

from __future__ import annotations

import datetime as dt
import time
from typing import Any

import pytest

from edgeguard.home import (
    evaluate_nocturnal_fragmentation,
    evaluate_ventilation_deficit,
    in_window,
    normalize_iso_utc,
    normalize_open_meteo,
    parse_hhmm,
)


# ----------------------------------------------------------------- utilitare pure
def test_schedule_window_crosses_midnight() -> None:
    start, end = parse_hhmm("22:30"), parse_hhmm("06:30")
    assert in_window(dt.time(23, 0), start, end)
    assert in_window(dt.time(3, 0), start, end)
    assert not in_window(dt.time(6, 30), start, end)
    assert not in_window(dt.time(12, 0), start, end)
    assert in_window(dt.time(9, 0), parse_hhmm("08:00"), parse_hhmm("17:00"))
    assert not in_window(dt.time(9, 0), parse_hhmm("08:00"), parse_hhmm("08:00"))


def test_normalize_iso_utc_formats() -> None:
    assert normalize_iso_utc("2026-12-10T16:00:00Z") == "2026-12-10T16:00:00.000Z"
    assert normalize_iso_utc("2026-12-10T18:00:00+02:00") == "2026-12-10T16:00:00.000Z"
    assert normalize_iso_utc(None) is None
    with pytest.raises(ValueError):
        normalize_iso_utc("mâine dimineață")


def test_normalize_open_meteo_payload() -> None:
    raw = {
        "timezone": "Europe/Bucharest",
        "current": {"time": "2026-12-10T04:00", "temperature_2m": -1.4, "apparent_temperature": -4.8,
                    "relative_humidity_2m": 83, "wind_speed_10m": 4.9, "weather_code": 61, "is_day": 0},
        "daily": {"time": ["2026-12-10", "2026-12-11"], "weather_code": [3, 95],
                  "temperature_2m_max": [3.2, 6.7], "temperature_2m_min": [-1.6, 0.1],
                  "sunrise": ["2026-12-10T07:40", "2026-12-11T07:41"], "sunset": ["2026-12-10T16:36", "2026-12-11T16:36"],
                  "precipitation_probability_max": [3, 40]},
        "hourly": {"time": [f"2026-12-10T{h:02d}:00" for h in range(48 // 2)],
                   "temperature_2m": list(range(24)), "weather_code": [0] * 24, "precipitation_probability": [0] * 24},
    }
    out = normalize_open_meteo(raw, "București")
    assert out["current"]["desc"] == "Ploaie slabă" and out["current"]["icon"] == "rain"
    assert out["current"]["is_day"] is False
    assert out["daily"][1]["icon"] == "storm"
    # Prognoza orară începe de la ora curentă (04:00), nu de la miezul nopții
    assert out["hourly"][0]["time"] == "2026-12-10T04:00"
    assert out["location"] == "București"


# --------------------------------------------------------------- acces & setări
@pytest.mark.asyncio
async def test_home_routes_are_localhost_only(make_client: Any) -> None:
    async with make_client("192.168.4.20") as client:
        for method, path in [("GET", "/api/home/settings"), ("GET", "/api/notes"), ("POST", "/api/notes"),
                             ("DELETE", "/api/notes/1"), ("GET", "/app/"), ("GET", "/api/home/history")]:
            resp = await client.request(method, path)
            assert resp.status_code == 403, (method, path)


@pytest.mark.asyncio
async def test_settings_roundtrip_and_validation(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        resp = await client.get("/api/home/settings")
        assert resp.status_code == 200
        settings = resp.json()
        assert settings["thermostat"]["mode"] == "heat"

        settings["thermostat"]["target_c"] = 23.0
        settings["thermostat"]["schedule"]["start"] = "23:15"
        resp = await client.put("/api/home/settings", json=settings)
        assert resp.status_code == 200
        assert resp.json()["thermostat"]["target_c"] == 23.0
        # persistat în SQLite (kv_settings)
        assert (await hub_module.store.kv_get("home_settings"))["thermostat"]["schedule"]["start"] == "23:15"

        bad = {**settings, "timezone": "Mars/Base"}
        assert (await client.put("/api/home/settings", json=bad)).status_code == 422
        bad = {**settings, "comfort": {**settings["comfort"], "temp_min_c": 30, "temp_max_c": 20}}
        assert (await client.put("/api/home/settings", json=bad)).status_code == 422
        bad = {**settings, "thermostat": {**settings["thermostat"], "target_c": 99}}
        assert (await client.put("/api/home/settings", json=bad)).status_code == 422


# ------------------------------------------------------------------ termostat
def _set_comfort_schedule(home: Any) -> None:
    home.settings.thermostat.schedule.enabled = False


def test_thermostat_heat_hysteresis(hub_module: Any) -> None:
    home = hub_module.hub.home
    hub = hub_module.hub
    _set_comfort_schedule(home)
    home.settings.thermostat.mode = "heat"
    home.settings.thermostat.target_c = 21.0
    home.settings.thermostat.hysteresis_c = 0.5
    hub.node_status = "online"

    for temp, expected in [(21.0, "idle"), (20.6, "idle"), (20.5, "heat"), (20.9, "heat"), (21.0, "idle"), (20.8, "idle")]:
        hub.sensors["temp_c"] = temp
        assert home.evaluate_thermostat()["demand"] == expected, temp


def test_thermostat_cool_auto_and_off(hub_module: Any) -> None:
    home = hub_module.hub.home
    hub = hub_module.hub
    _set_comfort_schedule(home)
    hub.node_status = "online"
    home.settings.thermostat.target_c = 22.0
    home.settings.thermostat.hysteresis_c = 0.5

    home.settings.thermostat.mode = "cool"
    hub.sensors["temp_c"] = 22.5
    assert home.evaluate_thermostat()["demand"] == "cool"
    hub.sensors["temp_c"] = 22.0
    assert home.evaluate_thermostat()["demand"] == "idle"

    home.settings.thermostat.mode = "auto"
    hub.sensors["temp_c"] = 21.4
    assert home.evaluate_thermostat()["demand"] == "heat"

    home.settings.thermostat.mode = "off"
    assert home.evaluate_thermostat()["demand"] == "off"

    home.settings.thermostat.mode = "heat"
    hub.node_status = "offline"
    assert home.evaluate_thermostat()["demand"] == "idle"


def test_thermostat_uses_eco_target_in_schedule(hub_module: Any) -> None:
    home = hub_module.hub.home
    sched = home.settings.thermostat.schedule
    sched.enabled = True
    sched.start, sched.end = "00:00", "23:59"
    now = home.local_now()
    state = home.schedule_state(now.replace(hour=12, minute=0))
    assert state["period"] == "eco"
    assert home.active_target("eco") == home.settings.thermostat.eco_target_c
    state = home.schedule_state(now.replace(hour=23, minute=59, second=30))
    assert state["period"] == "comfort"
    assert state["next_change_local"] == "00:00"


# --------------------------------------------------------------------- confort
@pytest.mark.asyncio
async def test_comfort_alert_after_grace_with_cooldown(hub_module: Any) -> None:
    home = hub_module.hub.home
    hub = hub_module.hub
    hub.node_status = "online"
    hub.sensors["temp_c"] = 15.0
    hub.sensors["hum_pct"] = 45.0

    assert await home.check_comfort(now_mono=1000.0) == []          # breșă nouă: încă în perioada de grație
    assert home.comfort_active == ["comfort_temp_low"]
    fired = await home.check_comfort(now_mono=1000.0 + 121)
    assert [e["rule"] for e in fired] == ["comfort_temp_low"]
    assert fired[0]["severity"] == "warning" and fired[0]["acknowledged"] is False
    assert await home.check_comfort(now_mono=1000.0 + 600) == []    # cooldown 30 min

    hub.sensors["temp_c"] = 21.0                                      # revenire în limite
    assert await home.check_comfort(now_mono=1000.0 + 700) == []
    assert home.comfort_active == []

    home.settings.comfort.alerts_enabled = False
    hub.sensors["hum_pct"] = 90.0
    await home.check_comfort(now_mono=5000.0)
    assert await home.check_comfort(now_mono=9000.0) == []
    assert home.comfort_active == ["comfort_hum_high"]


# -------------------------------------------------------- notițe & mementouri
@pytest.mark.asyncio
async def test_notes_crud_and_reminders(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        resp = await client.post("/api/notes", json={"title": "  Udă florile ", "priority": "high",
                                                       "due_at": "2020-01-01T08:00:00+02:00"})
        assert resp.status_code == 200
        note = resp.json()
        assert note["title"] == "Udă florile"
        assert note["due_at"] == "2020-01-01T06:00:00.000Z"
        assert note["kind"] == "todo" and note["done"] is False

        assert (await client.post("/api/notes", json={"title": "x", "due_at": "poimâine"})).status_code == 422
        assert (await client.post("/api/notes", json={"title": ""})).status_code == 422
        await client.post("/api/notes", json={"kind": "note", "title": "Cod Wi-Fi", "body": "pe frigider"})

        fired = await hub_module.hub.home.fire_due_reminders()
        assert [e["rule"] for e in fired] == ["reminder"]
        assert "Udă florile" in fired[0]["message"]
        assert await hub_module.hub.home.fire_due_reminders() == []   # o singură dată

        resp = await client.patch(f"/api/notes/{note['id']}", json={"done": True})
        assert resp.json()["done"] is True
        resp = await client.patch(f"/api/notes/{note['id']}", json={"clear_due": True})
        assert resp.json()["due_at"] is None

        snap = await hub_module.hub.home.build_snapshot()
        assert snap["notes"]["open_todos"] == 0
        assert snap["notes"]["done_todos"] == 1
        assert snap["notes"]["notes_count"] == 1

        assert (await client.patch("/api/notes/9999", json={"done": True})).status_code == 404
        assert (await client.delete(f"/api/notes/{note['id']}")).status_code == 200
        assert (await client.delete(f"/api/notes/{note['id']}")).status_code == 404
        notes = (await client.get("/api/notes")).json()["notes"]
        assert [n["title"] for n in notes] == ["Cod Wi-Fi"]


# ------------------------------------------------------------- istoric & WS
@pytest.mark.asyncio
async def test_history_buckets_and_events_filter(make_client: Any, hub_module: Any) -> None:
    store = hub_module.store
    now = int(time.time()) // 3600 * 3600
    for i, temp in enumerate([20.0, 22.0, 24.0]):
        await store.insert_history_sample(ts=now - 3600 + i * 60, temp_c=temp, hum_pct=40.0, gas_raw=50, pir=i == 1)
    await store.insert_history_sample(ts=now - 10 * 24 * 3600, temp_c=5.0, hum_pct=10.0, gas_raw=1, pir=False)
    await store.insert_event(rule="gas_threshold", severity="critical", message="gaz")
    await store.insert_event(rule="reminder", severity="info", message="memento")

    async with make_client() as client:
        pts = (await client.get("/api/home/history?hours=3&bucket_min=60")).json()["points"]
        assert len(pts) == 1
        assert pts[0]["temp_c"] == 22.0 and pts[0]["pir"] is True and pts[0]["samples"] == 3

        crit = (await client.get("/api/home/events?severity=critical")).json()["events"]
        assert [e["rule"] for e in crit] == ["gas_threshold"]
        assert (await client.get("/api/home/events?severity=bogus")).status_code == 422

    assert await store.prune_history(now - 24 * 3600) == 1


@pytest.mark.asyncio
async def test_ws_snapshot_contains_home_block(hub_module: Any) -> None:
    snap = await hub_module.hub.build_ws_snapshot()
    home = snap["home"]
    assert home["room_name"] == "Camera de zi"
    assert home["thermostat"]["mode"] in ("off", "heat", "cool", "auto")
    assert set(home["notes"]) >= {"open_todos", "overdue", "upcoming"}
    assert "weather" in home


@pytest.mark.asyncio
async def test_frontend_served_with_no_cache(make_client: Any) -> None:
    async with make_client() as client:
        resp = await client.get("/app/")
        assert resp.status_code == 200
        assert "EdgeGuard" in resp.text
        assert resp.headers["cache-control"] == "no-cache"
        assert (await client.get("/app/js/app.js")).status_code == 200


# ------------------------------------------- analitică istoric (#37 și #28)
def _make_ventilation_samples(
    *,
    base_ts: int,
    hum_pct: float,
    gas_start: int = 120,
    gas_end: int = 132,
    hours: int = 4,
    step_sec: int = 180,
) -> list[dict[str, Any]]:
    count = (hours * 3600) // step_sec + 1
    out: list[dict[str, Any]] = []
    for i in range(count):
        ts = base_ts + i * step_sec
        frac = i / max(1, count - 1)
        gas = int(round(gas_start + (gas_end - gas_start) * frac))
        out.append({"ts": ts, "temp_c": 22.0, "hum_pct": hum_pct, "gas_raw": gas, "pir": False})
    return out


def test_ventilation_deficit_positive_and_outdoor_humidity_and_airing_reset() -> None:
    """#37: pozitiv (hum>68%, gas +12 fără aerisire), negativ la aerisire (-10% hum cu 6h înainte) și prag adaptiv pe ploaie."""
    base_ts = 1_700_000_000

    # 1. Pozitiv: umiditate 72% timp de 4h, gas crescător 120 -> 136 (delta ~ +12 între prima și ultima oră)
    pos_samples = _make_ventilation_samples(base_ts=base_ts, hum_pct=72.0, gas_start=120, gas_end=136)
    res = evaluate_ventilation_deficit(pos_samples, outdoor_hum_pct=55.0)
    assert res is not None
    assert res["hum_threshold"] == 68.0
    assert res["hum_avg"] == 72.0
    assert res["gas_delta"] >= 8.0

    # 2. Negativ 1: aerisire cu 6h înainte (scădere bruscă de umiditate -10% în 20 min) -> None
    airing_prefix = [
        {"ts": base_ts - 6 * 3600, "temp_c": 22.0, "hum_pct": 74.0, "gas_raw": 125, "pir": False},
        {"ts": base_ts - 6 * 3600 + 20 * 60, "temp_c": 21.5, "hum_pct": 64.0, "gas_raw": 118, "pir": False},
    ]
    assert evaluate_ventilation_deficit(airing_prefix + pos_samples, outdoor_hum_pct=55.0) is None

    # 3. Negativ 2: ploaie afară (outdoor_hum_pct=90 -> prag 76%), interior 72% -> None; interior 78% -> declanșează
    assert evaluate_ventilation_deficit(pos_samples, outdoor_hum_pct=90.0) is None
    rain_high_samples = _make_ventilation_samples(base_ts=base_ts, hum_pct=78.0, gas_start=120, gas_end=136)
    res_rain = evaluate_ventilation_deficit(rain_high_samples, outdoor_hum_pct=90.0)
    assert res_rain is not None
    assert res_rain["hum_threshold"] == 76.0
    assert res_rain["outdoor_hum_pct"] == 90.0


@pytest.mark.asyncio
async def test_ventilation_deficit_controller_persists_event_outbox_and_cooldown(
    hub_module: Any,
) -> None:
    """HomeController.check_ventilation_deficit citește sensor_history, emite warning + outbox prio=2 și respectă cooldown 6h."""
    home = hub_module.hub.home
    store = hub_module.store
    now_wall = 1_700_050_000
    samples = _make_ventilation_samples(
        base_ts=now_wall - 4 * 3600,
        hum_pct=72.0,
        gas_start=120,
        gas_end=136,
    )
    for s in samples:
        await store.insert_history_sample(**s)

    home.weather = {"current": {"hum_pct": 50.0}}
    fired = await home.check_ventilation_deficit(now_wall=float(now_wall), now_mono=1000.0)
    assert [e["rule"] for e in fired] == ["ventilation_deficit"]
    assert fired[0]["severity"] == "warning"

    pending = await store.fetch_pending_outbox(limit=10)
    assert any("ventilation_deficit" in r["message"] and r["priority"] == 2 for r in pending)

    # Cooldown 6h: nu mai emite din nou după 1h
    assert await home.check_ventilation_deficit(now_wall=float(now_wall), now_mono=1000.0 + 3600.0) == []


def test_nocturnal_fragmentation_episodes_continuous_pir_and_baseline() -> None:
    """#28: 5 episoade separate -> declanșează; 20 min PIR continuu -> 1 episod (None); baseline 7 nopți exclude target_date."""
    tz = dt.timezone.utc
    target_date = dt.date(2026, 12, 10)

    def _ts(day: dt.date, hh: int, mm: int) -> int:
        return int(dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).timestamp())

    # Baseline: 7 nopți anterioare cu câte 1 episod PIR la 02:00
    baseline_samples: list[dict[str, Any]] = []
    for delta in range(7, 0, -1):
        d = target_date - dt.timedelta(days=delta)
        baseline_samples.append(
            {"ts": _ts(d, 2, 0), "temp_c": 21.0, "hum_pct": 50.0, "gas_raw": 120, "pir": True}
        )

    # 1. 5 episoade PIR separate de >= 20 min între 00:30 și 04:45 -> declanșează și baseline exclude target_date
    five_episodes = [
        {"ts": _ts(target_date, hh, mm), "temp_c": 21.0, "hum_pct": 50.0, "gas_raw": 120, "pir": True}
        for hh, mm in [(0, 30), (1, 15), (2, 10), (3, 30), (4, 45)]
    ]
    report = evaluate_nocturnal_fragmentation(baseline_samples + five_episodes, tz, target_date)
    assert report is not None
    assert report["date"] == "2026-12-10"
    assert report["episodes_count"] == 5
    assert report["baseline_nights"] == 7
    assert report["baseline_mean"] == 1.0
    assert report["threshold"] == 4.0

    # 2. 20 de minute continue de PIR fără pauză (1 eșantion/min) -> 1 singur episod, NU declanșează
    continuous_pir = [
        {"ts": _ts(target_date, 2, mm), "temp_c": 21.0, "hum_pct": 50.0, "gas_raw": 120, "pir": True}
        for mm in range(0, 21)
    ]
    assert evaluate_nocturnal_fragmentation(baseline_samples + continuous_pir, tz, target_date) is None


@pytest.mark.asyncio
async def test_nocturnal_fragmentation_controller_runs_once_per_day_after_6am(
    hub_module: Any,
) -> None:
    """HomeController.check_nocturnal_fragmentation rulează după 06:00, salvează kv_settings și trimite în outbox prio=2."""
    home = hub_module.hub.home
    store = hub_module.store
    tz = dt.timezone.utc
    target_date = dt.date(2026, 12, 10)

    for hh, mm in [(0, 30), (1, 15), (2, 10), (3, 30), (4, 45)]:
        ts = int(dt.datetime(target_date.year, target_date.month, target_date.day, hh, mm, tzinfo=tz).timestamp())
        await store.insert_history_sample(ts=ts, temp_c=21.0, hum_pct=50.0, gas_raw=120, pir=True)

    # Înainte de 06:00 -> nu rulează
    assert await home.check_nocturnal_fragmentation(
        now_local=dt.datetime(2026, 12, 10, 5, 45, tzinfo=tz)
    ) == []

    # După 06:00 -> emite warning + outbox prio=2 și salvează nocturia_last_checked_date
    morning = dt.datetime(2026, 12, 10, 6, 15, tzinfo=tz)
    fired = await home.check_nocturnal_fragmentation(now_local=morning)
    assert [e["rule"] for e in fired] == ["nocturnal_fragmentation"]
    assert fired[0]["severity"] == "warning"
    assert await store.kv_get("nocturia_last_checked_date") == "2026-12-10"

    pending = await store.fetch_pending_outbox(limit=10)
    assert any("nocturnal_fragmentation" in r["message"] and r["priority"] == 2 for r in pending)

    # A doua apelare în aceeași zi -> ignorată
    assert await home.check_nocturnal_fragmentation(now_local=morning) == []

