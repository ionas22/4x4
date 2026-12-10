"""Persoane fără cartelă (PIN personal -> nivel utilizator) și mementouri de medicamente confirmate cu RFID."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from edgeguard.access import required_level


def _scan(hub_module: Any, uid: str) -> Any:
    return hub_module.hub.process_telemetry(
        hub_module.TelemetryIn(gas_raw=100, mq_warming_up=False, pir=False, rfid_uid=uid, temp_c=22.0, hum_pct=40.0)
    )


async def _admin_with_code(client: Any, hub_module: Any) -> None:
    """Înrolează o cartelă de admin (rămâne autentificat), setează codul și deschide configurarea."""
    resp = await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
    assert resp.status_code == 200
    await hub_module.hub.access.set_code("9999")
    hub_module.hub.access.open_rfid_config()


def test_required_levels_for_new_routes() -> None:
    assert required_level("GET", "/api/meds") == "guest"
    assert required_level("GET", "/api/meds/history") == "guest"
    assert required_level("POST", "/api/meds/manage") == "admin"
    assert required_level("POST", "/api/meds/confirm-now") == "admin"
    assert required_level("GET", "/api/persons") == "admin"
    assert required_level("POST", "/api/persons") == "admin"


@pytest.mark.asyncio
async def test_person_pin_login_gives_user_level(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _admin_with_code(client, hub_module)

        resp = await client.post("/api/persons", json={"name": "Ana", "role": "child", "pin": "1234"})
        assert resp.status_code == 200, resp.text
        ana_id = resp.json()["id"]
        # PIN duplicat sau identic cu codul de admin -> refuzat
        assert (await client.post("/api/persons", json={"name": "Dan", "pin": "1234"})).status_code == 409
        assert (await client.post("/api/persons", json={"name": "Dan", "pin": "9999"})).status_code == 409
        assert (await client.post("/api/persons", json={"name": "Dan", "pin": "4321"})).status_code == 200

        persons = (await client.get("/api/persons")).json()["persons"]
        assert {p["name"] for p in persons} == {"Ana", "Dan"}
        assert all("pin_hash" not in p for p in persons)

        await client.post("/api/access/logout")
        acc = (await client.get("/api/access")).json()
        assert acc["level"] == "guest" and acc["pin_enabled"] is True and acc["persons_count"] == 2

        resp = await client.post("/api/access/pin", json={"pin": "1234"})
        assert resp.status_code == 200
        acc = resp.json()
        assert acc["level"] == "user"
        assert acc["session"]["label"] == "Ana" and acc["session"]["via"] == "person_pin"

        # Nivel utilizator: notițe da, administrarea persoanelor nu
        assert (await client.get("/api/notes")).status_code == 200
        assert (await client.get("/api/persons")).status_code == 403
        assert (await client.post("/api/relay", json={"action": "LOCK"})).status_code == 403

        await client.post("/api/access/logout")
        assert (await client.post("/api/access/pin", json={"pin": "0000"})).status_code == 401

        # Codul de admin deblochează în continuare ca administrator
        acc = (await client.post("/api/access/pin", json={"pin": "9999"})).json()
        assert acc["level"] == "admin"

        # Ștergerea persoanei revocă PIN-ul
        hub_module.hub.access.open_rfid_config()
        assert (await client.delete(f"/api/persons/{ana_id}")).status_code == 200
        await client.post("/api/access/logout")
        assert (await client.post("/api/access/pin", json={"pin": "1234"})).status_code == 401


@pytest.mark.asyncio
async def test_person_management_needs_admin_code(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _admin_with_code(client, hub_module)
        hub_module.hub.access.rfid_config_until_mono = None
        resp = await client.post("/api/persons", json={"name": "Ana", "pin": "1234"})
        assert resp.status_code == 403 and resp.json().get("code_required") is True


@pytest.mark.asyncio
async def test_person_pin_lockout_is_shared(make_client: Any, hub_module: Any) -> None:
    async with make_client() as client:
        await _admin_with_code(client, hub_module)
        await client.post("/api/persons", json={"name": "Ana", "pin": "1234"})
        await client.post("/api/access/logout")
        codes = [(await client.post("/api/access/pin", json={"pin": "0000"})).status_code for _ in range(5)]
        assert codes[-1] == 429
        # Chiar și PIN-ul corect e refuzat cât timp e blocat
        assert (await client.post("/api/access/pin", json={"pin": "1234"})).status_code == 429


# ----------------------------------------------------------------- medicamente


class FakeLocalClock:
    def __init__(self, tz: str = "Europe/Bucharest") -> None:
        self.now = dt.datetime(2026, 3, 10, 12, 0, tzinfo=ZoneInfo(tz))

    def __call__(self) -> dt.datetime:
        return self.now


async def _add_med(client: Any, hub_module: Any, name: str, times: list[str], dose: str = "1 cp") -> int:
    resp = await client.post("/api/meds/manage", json={"name": name, "dose": dose, "times": times})
    assert resp.status_code == 200, resp.text
    med_id = resp.json()["id"]
    # Medicamentul „exista" de mult, ca orele de azi să fie programate.
    await hub_module.store.update_medication(med_id, {})
    hub_module.store._execute_write_sync(
        "UPDATE medications SET created_at = ? WHERE id = ?", ("2000-01-01T00:00:00.000Z", med_id)
    )
    return med_id


async def _events(hub_module: Any, rule: str) -> list[dict[str, Any]]:
    return [e for e in await hub_module.store.get_events(limit=200) if e["rule"] == rule]


@pytest.mark.asyncio
async def test_meds_due_missed_and_rfid_confirmation(
    make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeLocalClock()
    monkeypatch.setattr(hub_module.hub.home, "local_now", clock)
    async with make_client() as client:
        await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
        await client.post("/api/rfid/add", json={"uid": "B2B2B2B2", "label": "Bunicul Ion", "role": "senior"})

        await _add_med(client, hub_module, "Aspirină", ["10:00"])
        await _add_med(client, hub_module, "Vitamina D", ["11:55", "20:00"])
        await _add_med(client, hub_module, "Metformin", ["12:20"], dose="500 mg")

        await hub_module.hub.home.meds.tick()
        today = await hub_module.hub.home.meds.today_view()
        status = {(i["name"], i["time"]): i["status"] for i in today["items"]}
        assert status[("Aspirină", "10:00")] == "missed"
        assert status[("Vitamina D", "11:55")] == "pending"
        assert status[("Metformin", "12:20")] == "upcoming"
        assert status[("Vitamina D", "20:00")] == "upcoming"
        assert today["next"]["name"] == "Vitamina D" and today["next"]["time"] == "11:55"
        assert len(await _events(hub_module, "medication_due")) == 2
        assert len(await _events(hub_module, "medication_missed")) == 1

        # O nouă rulare nu dublează evenimentele
        await hub_module.hub.home.meds.tick()
        assert len(await _events(hub_module, "medication_due")) == 2

        # Cartela seniorului confirmă doza scadentă și pe cea din următoarele 30 de minute
        await _scan(hub_module, "B2B2B2B2")
        today = await hub_module.hub.home.meds.today_view()
        status = {(i["name"], i["time"]): i for i in today["items"]}
        assert status[("Vitamina D", "11:55")]["status"] == "taken"
        assert status[("Vitamina D", "11:55")]["confirmed_by"] == "Bunicul Ion"
        assert status[("Metformin", "12:20")]["status"] == "taken"
        assert status[("Vitamina D", "20:00")]["status"] == "upcoming"
        assert status[("Aspirină", "10:00")]["status"] == "missed"
        taken_events = await _events(hub_module, "medication_taken")
        assert len(taken_events) == 1 and "Bunicul Ion" in taken_events[0]["message"]

        hist = (await client.get("/api/meds/history?days=7")).json()
        assert hist["taken"] == 2 and hist["missed"] == 1
        assert hist["adherence_pct"] == 67
        assert hist["daily"][-1]["date"] == "2026-03-10"

        # Doza de seară devine scadent la 20:00, apoi ratat după 60 min
        clock.now = clock.now.replace(hour=21, minute=5)
        await hub_module.hub.home.meds.tick()
        today = await hub_module.hub.home.meds.today_view()
        assert {i["time"]: i["status"] for i in today["items"] if i["name"] == "Vitamina D"}["20:00"] == "missed"
        assert today["next"] is None


@pytest.mark.asyncio
async def test_meds_guest_can_view_but_not_manage(
    make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub_module.hub.home, "local_now", FakeLocalClock())
    async with make_client() as client:
        await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
        med_id = await _add_med(client, hub_module, "Aspirină", ["11:50"])
        await client.post("/api/access/logout")

        resp = await client.get("/api/meds")
        assert resp.status_code == 200
        assert resp.json()["today"]["items"][0]["name"] == "Aspirină"
        assert (await client.get("/api/meds/history")).status_code == 200
        assert (await client.post("/api/meds/manage", json={"name": "X", "times": ["08:00"]})).status_code == 403
        assert (await client.post("/api/meds/confirm-now")).status_code == 403

        # Ora invalidă e respinsă
        await _scan(hub_module, "A1A1A1A1")  # admin din nou (confirmă și doza)
        bad = await client.post("/api/meds/manage", json={"name": "X", "times": ["25:00"]})
        assert bad.status_code == 422

        # Arhivarea păstrează istoricul, dar scoate medicamentul din program
        assert (await client.delete(f"/api/meds/manage/{med_id}")).status_code == 200
        data = (await client.get("/api/meds")).json()
        assert data["medications"] == [] and data["today"]["items"] == []
        assert (await client.get("/api/meds/history")).json()["taken"] == 1


@pytest.mark.asyncio
async def test_meds_manual_confirm_from_panel(
    make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub_module.hub.home, "local_now", FakeLocalClock())
    async with make_client() as client:
        await client.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})
        await _add_med(client, hub_module, "Aspirină", ["11:40"])
        resp = await client.post("/api/meds/confirm-now")
        assert resp.status_code == 200 and resp.json()["confirmed"] == 1
        item = (await client.get("/api/meds")).json()["today"]["items"][0]
        assert item["status"] == "taken" and item["confirmed_by"] == "Maria"

        snap = await hub_module.hub.build_ws_snapshot()
        assert snap["home"]["meds"]["taken"] == 1
