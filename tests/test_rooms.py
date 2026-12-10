"""Teste pentru planul casei (camere) și robotul de aspirare simulat."""

from __future__ import annotations

from typing import Any

import pytest

from edgeguard.access import required_level
from edgeguard.rooms import DOCK_ROOM, HW_ROOM, ROOM_IDS, VAC_RETURN_SEC


def test_rooms_and_vacuum_are_basic_controls() -> None:
    assert required_level("PATCH", "/api/home/rooms/kitchen") == "guest"
    assert required_level("GET", "/api/home/rooms") == "guest"
    assert required_level("POST", "/api/home/vacuum") == "guest"
    # Un prefix asemănător nu primește acces implicit
    assert required_level("POST", "/api/home/roomsx") == "admin"


@pytest.mark.asyncio
async def test_rooms_are_localhost_only(make_client: Any) -> None:
    async with make_client("192.168.4.20") as client:
        assert (await client.get("/api/home/rooms")).status_code == 403
        assert (await client.patch("/api/home/rooms/kitchen", json={"light_on": True})).status_code == 403
        assert (await client.post("/api/home/vacuum", json={"action": "start"})).status_code == 403


@pytest.mark.asyncio
async def test_room_update_persists_and_validates(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        resp = await client.patch("/api/home/rooms/kitchen", json={"light_on": True, "brightness": 40, "tone": "cool"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["light_on"] is True and body["brightness"] == 40 and body["tone"] == "cool"
        # Fără senzor în bucătărie: nu inventăm temperatura
        assert body["current_c"] is None

        assert (await client.patch("/api/home/rooms/kitchen", json={"brightness": 0})).status_code == 422
        assert (await client.patch("/api/home/rooms/bath", json={"blinds_pct": 50})).status_code == 422
        assert (await client.patch("/api/home/rooms/garaj", json={"light_on": True})).status_code == 404
        assert (await client.patch("/api/home/rooms/kitchen", json={"color": "red"})).status_code == 422

        snap = (await client.get("/api/home/state")).json()
        kitchen = next(r for r in snap["rooms"]["items"] if r["id"] == "kitchen")
        assert kitchen["light_on"] is True and kitchen["tone"] == "cool"

    # Starea supraviețuiește unei reîncărcări din SQLite
    rooms = hub_module.hub.home.rooms
    rooms.rooms["kitchen"]["brightness"] = 1
    await rooms.load()
    assert rooms.rooms["kitchen"]["brightness"] == 40


@pytest.mark.asyncio
async def test_hw_room_drives_relay_and_thermostat(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        resp = await client.patch(f"/api/home/rooms/{HW_ROOM}", json={"light_on": True})
        assert resp.status_code == 200
        assert hub_module.hub.pending_relay_cmd == "HOLD_OPEN"
        assert resp.json()["light_on"] is True

        # Arduino a preluat comanda și raportează releul pornit: lumina rămâne „aprinsă”
        hub_module.hub.pending_relay_cmd = None
        hub_module.hub.relay_active = False
        hub_module.hub.sensors["hw_relay"] = True
        assert (await client.get("/api/home/rooms")).json()["items"][0]["light_on"] is True

        # Următoarea atingere stinge lumina (nu mai trimite iar „aprinde”)
        resp = await client.patch(f"/api/home/rooms/{HW_ROOM}", json={"light_on": False})
        assert hub_module.hub.pending_relay_cmd == "LOCK"
        assert resp.json()["light_on"] is False

        # Releul nu poate fi dimat
        assert (await client.patch(f"/api/home/rooms/{HW_ROOM}", json={"brightness": 50})).status_code == 422

        resp = await client.patch(f"/api/home/rooms/{HW_ROOM}", json={"climate_on": False})
        assert resp.json()["climate_on"] is False
        assert hub_module.hub.home.settings.thermostat.mode == "off"

        resp = await client.patch(f"/api/home/rooms/{HW_ROOM}", json={"climate_on": True, "target_c": 23})
        assert resp.json()["climate_on"] is True
        assert hub_module.hub.home.settings.thermostat.mode == "heat"
        assert resp.json()["target_c"] == 23


@pytest.mark.asyncio
async def test_vacuum_cleans_rooms_returns_and_charges(make_client: Any, hub_module: Any) -> None:
    rooms = hub_module.hub.home.rooms
    async with make_client() as client:
        assert (await client.post("/api/home/vacuum", json={"action": "pause"})).status_code == 409
        assert (await client.post("/api/home/vacuum", json={"action": "start", "rooms": ["pivnita"]})).status_code == 404

        resp = await client.post("/api/home/vacuum", json={"action": "start", "rooms": ["bath", "kitchen"], "mode": "turbo"})
        assert resp.status_code == 200, resp.text
        v = resp.json()
        # Ordinea din plan, nu cea din cerere
        assert v["status"] == "cleaning" and v["room"] == "kitchen" and v["queue"] == ["bath"]
        assert v["mode"] == "turbo" and v["eta_sec"] > 0 and v["simulated"] is True

        assert (await client.post("/api/home/vacuum", json={"action": "pause"})).json()["status"] == "paused"
        rooms.tick(30)
        assert rooms.vacuum["room_progress"] == 0  # în pauză nu avansează
        assert (await client.post("/api/home/vacuum", json={"action": "resume"})).json()["status"] == "cleaning"

    battery_before = rooms.vacuum["battery"]
    rooms.tick(10)
    assert 0 < rooms.vacuum["room_progress"] < 1
    assert rooms.vacuum["battery"] < battery_before

    # Termină ambele camere într-un singur pas lung, apoi se întoarce la stație
    assert rooms.tick(500) is True
    assert rooms.vacuum["status"] == "returning" and rooms.vacuum["done"] == ["kitchen", "bath"]
    rooms.tick(VAC_RETURN_SEC + 0.1)
    v = rooms.vacuum_view()
    assert v["status"] == "docked" and v["last_run"]["complete"] is True
    assert v["last_run"]["rooms"] == ["kitchen", "bath"] and v["dock_room"] == DOCK_ROOM
    assert v["charging"] is True
    battery = rooms.vacuum["battery"]
    rooms.tick(10)
    assert rooms.vacuum["battery"] > battery


@pytest.mark.asyncio
async def test_vacuum_low_battery_returns_and_resumes(make_client: Any, hub_module: Any) -> None:
    rooms = hub_module.hub.home.rooms
    async with make_client() as client:
        await client.post("/api/home/vacuum", json={"action": "start"})
        rooms.vacuum["battery"] = 12.5
        rooms.tick(10)
        assert rooms.vacuum["status"] == "returning" and rooms.vacuum["low_battery"] is True
        remaining = [rooms.vacuum["room"], *rooms.vacuum["queue"]]
        rooms.tick(VAC_RETURN_SEC + 0.1)
        assert rooms.vacuum["status"] == "paused"
        assert rooms.vacuum_view()["charging"] is True

        # Prea puțină baterie pentru a continua
        assert (await client.post("/api/home/vacuum", json={"action": "resume"})).status_code == 409
        rooms.tick(200)  # se încarcă la stație
        resp = await client.post("/api/home/vacuum", json={"action": "resume"})
        assert resp.status_code == 200
        assert [resp.json()["room"], *resp.json()["queue"]] == remaining

        assert (await client.post("/api/home/vacuum", json={"action": "dock"})).json()["status"] == "returning"
        rooms.tick(VAC_RETURN_SEC + 0.1)
        assert rooms.vacuum["status"] == "docked"
        assert rooms.vacuum["last_run"]["complete"] is False
        assert (await client.post("/api/home/vacuum", json={"action": "dock"})).status_code == 409


@pytest.mark.asyncio
async def test_vacuum_does_not_resume_after_restart(hub_module: Any) -> None:
    rooms = hub_module.hub.home.rooms
    rooms.vacuum.update(status="cleaning", room="living", queue=[], planned=["living"])
    await rooms._save_vacuum()
    await rooms.load()
    assert rooms.vacuum["status"] == "paused"
    assert set(ROOM_IDS) >= set(rooms.vacuum["planned"])


@pytest.mark.asyncio
async def test_vacuum_state_drops_rooms_removed_from_plan(hub_module: Any) -> None:
    rooms = hub_module.hub.home.rooms
    rooms.vacuum.update(status="paused", room="office", queue=["kitchen", "attic"], planned=["office", "kitchen"], done=["office"])
    await rooms._save_vacuum()
    await rooms.load()
    v = rooms.vacuum
    assert v["room"] == "kitchen" and v["queue"] == [] and v["planned"] == ["kitchen"] and v["done"] == []

    rooms.vacuum.update(status="returning", room=None, queue=[], planned=["office"], done=["office"])
    await rooms._save_vacuum()
    await rooms.load()
    assert rooms.vacuum["status"] == "docked" and rooms.vacuum["planned"] == []


def test_plan_geometry_is_consistent() -> None:
    from edgeguard.rooms import DOCK_POS, FLOOR_H, FLOOR_W, ROOM_LAYOUT, VACUUM_ORDER, room_area

    assert sorted(VACUUM_ORDER) == sorted(ROOM_IDS)
    assert 0 <= DOCK_POS[0] <= FLOOR_W and 0 <= DOCK_POS[1] <= FLOOR_H
    for room in ROOM_LAYOUT:
        assert room_area(room) > 1
        x, y, w, h = room["clean"]
        assert 0 <= x and x + w <= FLOOR_W and 0 <= y and y + h <= FLOOR_H
        assert all(0 <= px <= FLOOR_W and 0 <= py <= FLOOR_H for px, py in room["poly"])
