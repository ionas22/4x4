"""Niveluri de acces ale panoului: mod liber / utilizator / admin, deblocate cu cartele RFID sau PIN."""

from __future__ import annotations

from typing import Any

import pytest

from edgeguard.access import required_level


def _scan(hub_module: Any, uid: str) -> Any:
    return hub_module.hub.process_telemetry(
        hub_module.TelemetryIn(gas_raw=100, mq_warming_up=False, pir=False, rfid_uid=uid, temp_c=22.0, hum_pct=40.0)
    )


async def _enroll_admin_and_lock(client: Any, hub_module: Any) -> None:
    hub_module.hub.access.open_rfid_config()
    resp = await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
    assert resp.status_code == 200
    await client.post("/api/rfid/add", json={"uid": "B2B2B2B2", "label": "Ion", "role": "senior"})
    await client.post("/api/access/logout")
    assert hub_module.hub.access.effective_level() == "guest"


def test_required_level_table() -> None:
    assert required_level("GET", "/app/js/app.js") == "guest"
    assert required_level("GET", "/ws") == "guest"
    assert required_level("GET", "/api/home/state") == "guest"
    assert required_level("POST", "/api/home/lights") == "guest"
    assert required_level("PUT", "/api/home/thermostat") == "guest"
    assert required_level("PUT", "/api/home/settings") == "user"
    assert required_level("GET", "/api/notes") == "user"
    assert required_level("PATCH", "/api/notes/3") == "user"
    assert required_level("POST", "/api/acknowledge") == "user"
    assert required_level("GET", "/api/vision/frame") == "user"
    assert required_level("POST", "/api/relay") == "admin"
    assert required_level("POST", "/api/rfid/add") == "admin"
    assert required_level("POST", "/api/profile") == "admin"
    assert required_level("GET", "/docs") == "admin"
    assert required_level("GET", "/api/ceva-nou") == "admin"  # implicit: cel mai restrictiv


@pytest.mark.asyncio
async def test_setup_mode_until_first_admin_card(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        acc = (await client.get("/api/access")).json()
        assert acc["setup_mode"] is True and acc["level"] == "admin"

        # O cartelă de utilizator nu activează blocarea
        await client.post("/api/rfid/add", json={"uid": "B2B2B2B2", "label": "Ion", "role": "senior"})
        assert (await client.get("/api/access")).json()["setup_mode"] is True

        # Prima cartelă de admin activează blocarea, iar cel care a înrolat-o rămâne autentificat
        await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
        acc = (await client.get("/api/access")).json()
        assert acc["setup_mode"] is False
        assert acc["level"] == "admin" and acc["session"]["label"] == "Maria"

        # Revocarea singurei cartele de admin readuce modul configurare
        assert (await client.post("/api/rfid/delete", json={"uid": "A1A1A1A1"})).status_code == 200
        acc = (await client.get("/api/access")).json()
        assert acc["setup_mode"] is True and acc["session"] is None


@pytest.mark.asyncio
async def test_guest_can_only_use_basic_controls(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _enroll_admin_and_lock(client, hub_module)

        # Permis în modul liber: citire stare/alerte, lumini, temperatură
        assert (await client.get("/api/home/state")).status_code == 200
        assert (await client.get("/api/home/events")).status_code == 200
        assert (await client.get("/app/")).status_code == 200
        resp = await client.post("/api/home/lights", json={"on": True})
        assert resp.status_code == 200 and resp.json()["relay_cmd"] == "HOLD_OPEN"
        resp = await client.put("/api/home/thermostat", json={"mode": "cool", "target_c": 23.5})
        assert resp.status_code == 200
        assert hub_module.hub.home.settings.thermostat.mode == "cool"

        # Interzis în modul liber
        for method, path, body in [
            ("POST", "/api/acknowledge", {}),
            ("GET", "/api/notes", None),
            ("PUT", "/api/home/settings", hub_module.hub.home.settings_dict()),
            ("POST", "/api/relay", {"action": "LOCK"}),
            ("POST", "/api/demo_mode", {"demo_mode": True}),
            ("POST", "/api/rfid/add", {"uid": "C3C3C3C3", "label": "x", "role": "caregiver"}),
            ("GET", "/api/vision/frame", None),
        ]:
            resp = await client.request(method, path, json=body)
            assert resp.status_code == 403, (method, path)
            assert resp.json()["level"] == "guest"

        snap = await hub_module.hub.build_ws_snapshot()
        assert snap["access"]["level"] == "guest"
        assert snap["rfid_cards"] == []  # cartelele nu sunt expuse în modul liber


@pytest.mark.asyncio
async def test_user_card_unlocks_limited_access(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _enroll_admin_and_lock(client, hub_module)
        await _scan(hub_module, "B2B2B2B2")
        acc = (await client.get("/api/access")).json()
        assert acc["level"] == "user" and acc["session"]["label"] == "Ion"

        assert (await client.get("/api/notes")).status_code == 200
        assert (await client.post("/api/acknowledge")).status_code == 200
        settings = hub_module.hub.home.settings_dict()
        settings["thermostat"]["target_c"] = 22.0
        assert (await client.put("/api/home/settings", json=settings)).status_code == 200
        # Numele camerei / fusul orar rămân rezervate administratorului
        settings["room_name"] = "Dormitor"
        assert (await client.put("/api/home/settings", json=settings)).status_code == 403
        assert (await client.post("/api/demo_mode", json={"demo_mode": True})).status_code == 403
        assert (await client.post("/api/rfid/delete", json={"uid": "A1A1A1A1"})).status_code == 403

        await client.post("/api/access/logout")
        assert (await client.get("/api/notes")).status_code == 403


@pytest.mark.asyncio
async def test_admin_card_full_access_and_events(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _enroll_admin_and_lock(client, hub_module)
        out = await _scan(hub_module, "A1A1A1A1")
        assert out.relay_cmd == "UNLOCK:10000"
        assert hub_module.hub.access.effective_level() == "admin"
        assert (await client.post("/api/demo_mode", json={"demo_mode": True})).status_code == 200
        events = (await client.get("/api/home/events?limit=20")).json()["events"]
        assert any(e["rule"] == "panel_login" and "Maria" in e["message"] for e in events)


@pytest.mark.asyncio
async def test_unknown_and_demo_cards_do_not_unlock(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _enroll_admin_and_lock(client, hub_module)
        await _scan(hub_module, "DEADBEEF")              # necunoscută
        assert hub_module.hub.access.effective_level() == "guest"
        assert hub_module.hub.last_unknown_rfid == "DEADBEEF"
        await _scan(hub_module, "04D4E5F6")              # cartelă demo din profiles.json (caregiver)
        assert hub_module.hub.access.effective_level() == "guest"


@pytest.mark.asyncio
async def test_session_expires_after_idle(make_client: Any, hub_module: Any, fake_clock: Any) -> None:
    access = hub_module.hub.access
    async with make_client() as client:
        await _enroll_admin_and_lock(client, hub_module)
        await _scan(hub_module, "A1A1A1A1")
        assert access.effective_level() == "admin"
    import edgeguard.access as access_mod

    now = access_mod.time.monotonic()
    assert access.effective_level(now + access.idle_timeout_sec - 1) == "admin"
    access.touch()
    assert access.effective_level(access.expires_mono + 0.1) == "guest"
    assert access.session is None


@pytest.mark.asyncio
async def test_admin_code_unlocks_panel_with_lockout(make_client: Any, hub_module: Any) -> None:
    access = hub_module.hub.access
    async with make_client() as client:
        assert (await client.post("/api/access/pin", json={"pin": "2468"})).status_code == 404  # cod nesetat
        resp = await client.post("/api/access/code/set", json={"new_code": "2468"})
        assert resp.status_code == 200 and resp.json()["code_configured"] is True
        stored = await hub_module.store.kv_get("admin_code")
        assert "2468" not in str(stored) and len(stored["hash"]) == 64  # doar hash PBKDF2, nu codul

        await _enroll_admin_and_lock(client, hub_module)
        assert (await client.post("/api/access/pin", json={"pin": "1111"})).status_code == 401
        assert (await client.post("/api/access/pin", json={"pin": "12"})).status_code == 422
        resp = await client.post("/api/access/pin", json={"pin": "2468"})
        assert resp.status_code == 200 and resp.json()["level"] == "admin"

        await client.post("/api/access/logout")
        for _ in range(4):
            assert (await client.post("/api/access/pin", json={"pin": "0000"})).status_code == 401
        assert (await client.post("/api/access/pin", json={"pin": "0000"})).status_code == 429
        assert (await client.post("/api/access/pin", json={"pin": "2468"})).status_code == 429
    assert access.effective_level() == "guest"


@pytest.mark.asyncio
async def test_rfid_config_requires_admin_code(make_client: Any, hub_module: Any) -> None:
    access = hub_module.hub.access
    async with make_client() as client:
        await client.post("/api/access/code/set", json={"new_code": "1357"})
        await client.post("/api/access/code/close")
        # Chiar și ca admin (mod configurare), cartelele cer codul introdus recent
        resp = await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
        assert resp.status_code == 403 and resp.json()["code_required"] is True

        assert (await client.post("/api/access/code/verify", json={"pin": "9999"})).status_code == 401
        resp = await client.post("/api/access/code/verify", json={"pin": "1357"})
        assert resp.status_code == 200 and resp.json()["rfid_config_open"] is True
        assert (await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})).status_code == 200

        # Schimbarea codului cere codul curent
        assert (await client.post("/api/access/code/set", json={"new_code": "2222"})).status_code == 401
        assert (await client.post("/api/access/code/set", json={"new_code": "2222", "current_code": "0000"})).status_code == 401
        assert (await client.post("/api/access/code/set", json={"new_code": "2222", "current_code": "1357"})).status_code == 200

        # Utilizatorul (nivel user) nu poate verifica codul sau configura cartele
        await client.post("/api/rfid/add", json={"uid": "B2B2B2B2", "label": "Ion", "role": "senior"})
        await client.post("/api/access/logout")
        assert access.rfid_config_open() is False
        await _scan(hub_module, "B2B2B2B2")
        assert access.effective_level() == "user"
        assert (await client.post("/api/access/code/verify", json={"pin": "2222"})).status_code == 403
        assert (await client.post("/api/rfid/delete", json={"uid": "A1A1A1A1"})).status_code == 403


def test_fixed_profile_default() -> None:
    from edgeguard.config import FIXED_PROFILE

    assert FIXED_PROFILE == "senior"
