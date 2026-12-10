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
    # Medicamente: nivel utilizator + verificare suplimentară (doar vârstnicul cu PIN sau adminul)
    assert required_level("GET", "/api/meds") == "user"
    assert required_level("GET", "/api/meds/history") == "user"
    assert required_level("POST", "/api/meds/manage") == "user"
    assert required_level("POST", "/api/meds/confirm-now") == "user"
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


def _backdate_med(hub_module: Any, med_id: int) -> None:
    """Medicamentul „exista" de mult, ca orele de azi să fie programate."""
    hub_module.store._execute_write_sync(
        "UPDATE medications SET created_at = ? WHERE id = ?", ("2000-01-01T00:00:00.000Z", med_id)
    )


async def _add_med(client: Any, hub_module: Any, name: str, times: list[str], dose: str = "1 cp") -> int:
    resp = await client.post("/api/meds/manage", json={"name": name, "dose": dose, "times": times})
    assert resp.status_code == 200, resp.text
    med_id = resp.json()["id"]
    _backdate_med(hub_module, med_id)
    return med_id


async def _events(hub_module: Any, rule: str) -> list[dict[str, Any]]:
    return [e for e in await hub_module.store.get_events(limit=200) if e["rule"] == rule]


async def _household(client: Any, hub_module: Any) -> tuple[int, int]:
    """Admin cu cartelă + vârstnica „Bunica" (PIN 0000) + copilul „Dan" (PIN 4321). Rămâne admin."""
    await _admin_with_code(client, hub_module)
    senior = await client.post("/api/persons", json={"name": "Bunica", "role": "senior", "pin": "0000"})
    child = await client.post("/api/persons", json={"name": "Dan", "role": "child", "pin": "4321"})
    assert senior.status_code == 200 and child.status_code == 200
    return senior.json()["id"], child.json()["id"]


async def _pin(client: Any, pin: str) -> dict[str, Any]:
    await client.post("/api/access/logout")
    resp = await client.post("/api/access/pin", json={"pin": pin})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_meds_only_for_senior_and_admin(
    make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub_module.hub.home, "local_now", FakeLocalClock())
    async with make_client() as client:
        senior_id, _ = await _household(client, hub_module)
        med_id = await _add_med(client, hub_module, "Aspirină", ["11:50"])
        assert (await hub_module.store.get_medication(med_id))["person_id"] == senior_id

        # Modul dashboard: fără acces și fără detalii în starea live
        await client.post("/api/access/logout")
        assert (await client.get("/api/meds")).status_code == 403
        snap = await hub_module.hub.build_ws_snapshot()
        assert snap["home"]["meds"] is None
        assert snap["access"]["meds_access"] == "none"

        # Copilul (PIN, nivel utilizator): tot blocat
        acc = await _pin(client, "4321")
        assert acc["level"] == "user" and acc["meds_access"] == "none"
        assert (await client.get("/api/meds")).status_code == 403
        assert (await client.post("/api/meds/confirm-now")).status_code == 403
        snap = await hub_module.hub.build_ws_snapshot()
        assert snap["home"]["meds"] is None

        # Vârstnica (PIN 0000): vede, confirmă și gestionează doar medicamentele ei; setările rămân blocate
        acc = await _pin(client, "0000")
        assert acc["level"] == "user" and acc["meds_access"] == "senior"
        assert acc["session"]["label"] == "Bunica"
        data = (await client.get("/api/meds")).json()
        assert [i["name"] for i in data["today"]["items"]] == ["Aspirină"]
        assert (await client.get("/api/persons")).status_code == 403
        assert (await client.put("/api/home/settings", json={"room_name": "X"})).status_code == 403
        r = await client.post("/api/meds/manage", json={"name": "Vitamina D", "times": ["20:00"]})
        assert r.status_code == 200 and r.json()["person_id"] == senior_id
        _backdate_med(hub_module, r.json()["id"])
        snap = await hub_module.hub.build_ws_snapshot()
        assert {i["name"] for i in snap["home"]["meds"]["items"]} == {"Aspirină", "Vitamina D"}

        r = await client.post("/api/meds/confirm-now")
        assert r.status_code == 200 and r.json()["confirmed"] == 1
        item = next(i for i in (await client.get("/api/meds")).json()["today"]["items"] if i["name"] == "Aspirină")
        assert item["status"] == "taken" and item["confirmed_by"] == "Bunica"
        assert (await client.get("/api/meds/history?days=7")).json()["taken"] == 1

        # Adminul vede tot (dar nu e nevoie să fie vârstnic)
        await client.post("/api/access/logout")
        await _scan(hub_module, "A1A1A1A1")
        assert (await client.get("/api/meds")).status_code == 200


@pytest.mark.asyncio
async def test_meds_reminders_generic_and_missed(
    make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeLocalClock()
    monkeypatch.setattr(hub_module.hub.home, "local_now", clock)
    async with make_client() as client:
        await _household(client, hub_module)
        await _add_med(client, hub_module, "Aspirină", ["10:00"])
        await _add_med(client, hub_module, "Vitamina D", ["11:55", "20:00"])
        await _add_med(client, hub_module, "Metformin", ["12:20"], dose="500 mg")
        await client.post("/api/access/logout")

        await hub_module.hub.home.meds.tick()
        due = await _events(hub_module, "medication_due")
        missed = await _events(hub_module, "medication_missed")
        assert len(due) == 1 and "Bunica" in due[0]["message"]
        assert len(missed) == 1
        # Evenimentele (vizibile tuturor în Alerte) nu dezvăluie medicamentele
        for e in due + missed:
            assert not any(n in e["message"] for n in ("Aspirină", "Vitamina", "Metformin"))

        alert = (await hub_module.hub.build_ws_snapshot())["home"]["meds_alert"]
        assert alert == {"due_now": 1, "persons": ["Bunica"]}

        await hub_module.hub.home.meds.tick()  # fără dubluri
        assert len(await _events(hub_module, "medication_due")) == 1

        # O cartelă RFID nu mai confirmă dozele (vârstnicul confirmă din pagina lui)
        await _scan(hub_module, "A1A1A1A1")
        assert (await hub_module.hub.home.meds.today_view())["taken"] == 0

        # Vârstnica confirmă: doza scadentă + cea din următoarele 30 de minute
        await _pin(client, "0000")
        assert (await client.post("/api/meds/confirm-now")).json()["confirmed"] == 2
        status = {(i["name"], i["time"]): i["status"] for i in (await client.get("/api/meds")).json()["today"]["items"]}
        assert status == {
            ("Aspirină", "10:00"): "missed",
            ("Vitamina D", "11:55"): "taken",
            ("Metformin", "12:20"): "taken",
            ("Vitamina D", "20:00"): "upcoming",
        }
        hist = (await client.get("/api/meds/history?days=7")).json()
        assert hist["taken"] == 2 and hist["missed"] == 1 and hist["adherence_pct"] == 67

        clock.now = clock.now.replace(hour=21, minute=5)
        await hub_module.hub.home.meds.tick()
        today = (await client.get("/api/meds")).json()["today"]
        assert today["next"] is None and today["missed"] == 2


@pytest.mark.asyncio
async def test_meds_need_a_senior_person(make_client: Any, hub_module: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_module.hub.home, "local_now", FakeLocalClock())
    async with make_client() as client:
        await _admin_with_code(client, hub_module)
        # Fără vârstnic înregistrat, adminul nu poate adăuga medicamente
        r = await client.post("/api/meds/manage", json={"name": "X", "times": ["08:00"]})
        assert r.status_code == 409
        # Medicament vechi, fără proprietar -> trece la vârstnic când acesta e înregistrat
        orphan = await hub_module.store.create_medication("Vechi", "", "", ["11:50"])
        _backdate_med(hub_module, orphan["id"])
        assert await hub_module.hub.home.meds.active_meds() == []
        senior = (await client.post("/api/persons", json={"name": "Bunica", "role": "senior", "pin": "0000"})).json()
        meds = await hub_module.hub.home.meds.active_meds()
        assert [m["person_id"] for m in meds] == [senior["id"]]

        # Ora invalidă e respinsă
        assert (await client.post("/api/meds/manage", json={"name": "X", "times": ["25:00"]})).status_code == 422

        # Ștergerea vârstnicului scoate medicamentele lui din program (istoricul rămâne în baza de date)
        hub_module.hub.access.open_rfid_config()
        assert (await client.delete(f"/api/persons/{senior['id']}")).status_code == 200
        assert (await hub_module.store.get_medication(orphan["id"]))["archived"] is True
