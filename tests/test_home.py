"""Teste pentru panoul Smart Home: setări, termostat, confort, notițe/mementouri, istoric, vreme."""

from __future__ import annotations

import datetime as dt
import time
from typing import Any

import pytest

from edgeguard.home import in_window, normalize_iso_utc, normalize_open_meteo, parse_hhmm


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
