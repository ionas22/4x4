"""Aplicația pentru telefon: asociere prin QR, sesiuni separate pe telefon (HTTP, fără certificat), camera live, SOS,
coduri de bare citite din poze."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest

PHONE_IP = "192.168.0.50"


@pytest.fixture
def mobile_hub(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Hub-ul cu aplicația mobilă pornită (variabila trebuie setată înainte de importul hub.py)."""
    monkeypatch.setenv("EDGE_MOBILE_ENABLED", "true")
    return request.getfixturevalue("hub_module")


def _client(hub_module: Any, host: str, scheme: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=hub_module.app, client=(host, 40000))
    return httpx.AsyncClient(transport=transport, base_url=f"{scheme}://testserver")


@asynccontextmanager
async def _clients(hub_module: Any) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient]]:
    async with _client(hub_module, "127.0.0.1", "http") as kiosk, _client(hub_module, PHONE_IP, "http") as phone:
        yield kiosk, phone


async def _setup_household(kiosk: httpx.AsyncClient, hub_module: Any) -> None:
    """Cartelă de admin (panoul rămâne deschis ca admin), cod de admin, un copil și un vârstnic."""
    assert (await kiosk.post("/api/rfid/add", json={"uid": "A1A1A1A1", "label": "Maria", "role": "caregiver"})).status_code == 200
    await hub_module.hub.access.set_code("9999")
    hub_module.hub.access.open_rfid_config()
    assert (await kiosk.post("/api/persons", json={"name": "Ana", "role": "child", "pin": "1234"})).status_code == 200
    assert (await kiosk.post("/api/persons", json={"name": "Bunica", "role": "senior", "pin": "0000"})).status_code == 200


async def _pair(kiosk: httpx.AsyncClient, phone: httpx.AsyncClient, name: str = "Telefon Ana") -> dict[str, Any]:
    info = (await kiosk.post("/api/devices/pair-code")).json()
    code = info["url"].split("#", 1)[1]
    resp = await phone.post("/api/pair", json={"code": code, "name": name, "mode": "normal"})
    assert resp.status_code == 200, resp.text
    return {"code": code, **resp.json()}


@pytest.mark.asyncio
async def test_mobile_is_off_by_default(make_client: Any, hub_module: Any) -> None:
    async with make_client() as kiosk:
        assert (await kiosk.post("/api/devices/pair-code")).status_code == 409
    async with _client(hub_module, PHONE_IP, "http") as phone:
        # Fără EDGE_MOBILE_ENABLED, rețeaua de acasă nu ajunge la rutele de control (ca înainte).
        assert (await phone.get("/api/access")).status_code == 403
        assert (await phone.post("/api/pair", json={"code": "x" * 12, "name": "T"})).status_code == 404


@pytest.mark.asyncio
async def test_pairing_and_separate_sessions(mobile_hub: Any) -> None:
    async with _clients(mobile_hub) as (kiosk, phone):
        await _setup_household(kiosk, mobile_hub)

        # Telefon neasociat: paginile statice merg, datele nu.
        assert (await phone.get("/app/m/index.html")).status_code == 200
        resp = await phone.get("/api/access")
        assert resp.status_code == 401 and resp.json()["pair_required"] is True
        assert (await phone.post("/api/pair", json={"code": "gresit-gresit", "name": "X"})).status_code == 403

        info = (await kiosk.post("/api/devices/pair-code")).json()
        assert info["qr_svg"].startswith("<svg") and "ca_qr_svg" not in info
        assert info["url"].startswith("http://") and ":8000/app/m/pair.html#" in info["url"]

        paired = await _pair(kiosk, phone)
        assert paired["device"]["name"] == "Telefon Ana"
        # Codul QR merge o singură dată
        async with _client(mobile_hub, "192.168.0.51", "http") as other:
            assert (await other.post("/api/pair", json={"code": paired["code"], "name": "Y"})).status_code == 403

        # Rețeaua izolată a Arduino-ului (AP 192.168.4.x) nu poate folosi aplicația, nici cu cookie
        async with _client(mobile_hub, "192.168.4.20", "http") as ap_client:
            ap_client.cookies.update(phone.cookies)
            assert (await ap_client.get("/api/access")).status_code == 403
            assert (await ap_client.post("/api/pair", json={"code": "x" * 12, "name": "T"})).status_code == 404

        # Telefonul pornește ca vizitator, deși panoul din casă e deschis ca administrator
        kiosk_acc = (await kiosk.get("/api/access")).json()
        assert kiosk_acc["level"] == "admin" and kiosk_acc["device"] is None
        phone_acc = (await phone.get("/api/access")).json()
        assert phone_acc["level"] == "guest" and phone_acc["device"]["name"] == "Telefon Ana"
        assert (await phone.get("/api/notes")).status_code == 403

        # Bunica intră pe telefon: panoul din casă nu se schimbă
        acc = (await phone.post("/api/access/pin", json={"pin": "0000"})).json()
        assert acc["level"] == "user" and acc["session"]["label"] == "Bunica" and acc["meds_access"] == "senior"
        assert (await kiosk.get("/api/access")).json()["session"]["label"] == "Maria"
        assert (await phone.get("/api/meds")).status_code == 200
        assert (await phone.get("/api/devices")).status_code == 403  # doar administratorul

        # Ieșirea de pe telefon nu blochează panoul
        await phone.post("/api/access/logout")
        assert (await phone.get("/api/access")).json()["level"] == "guest"
        assert (await kiosk.get("/api/access")).json()["level"] == "admin"

        devices = (await kiosk.get("/api/devices")).json()["devices"]
        assert [d["name"] for d in devices] == ["Telefon Ana"]

        # Modul vocal ales de pe telefon
        assert (await phone.put("/api/device/self", json={"mode": "accessible"})).status_code == 200
        assert (await phone.get("/api/access")).json()["device"]["mode"] == "accessible"

        # Dezasociere: telefonul pierde accesul imediat
        assert (await kiosk.delete(f"/api/devices/{devices[0]['id']}")).status_code == 200
        assert (await phone.get("/api/access")).status_code == 401


@pytest.mark.asyncio
async def test_phone_camera_rules_and_viewer_indicator(mobile_hub: Any) -> None:
    async with _clients(mobile_hub) as (kiosk, phone):
        await _setup_household(kiosk, mobile_hub)
        await _pair(kiosk, phone)

        # Vizitator: fără cameră
        assert (await phone.get("/api/vision/frame")).status_code == 403
        # Copil intrat cu PIN: nici atunci
        assert (await phone.post("/api/access/pin", json={"pin": "1234"})).json()["camera_allowed"] is False
        resp = await phone.get("/api/vision/frame")
        assert resp.status_code == 403 and "Camera" in resp.json()["detail"]
        await phone.post("/api/access/logout")

        # Vârstnicul (nivel utilizator) are acces; serviciul de cameră lipsește în teste -> nu 401/403
        assert (await phone.post("/api/access/pin", json={"pin": "0000"})).json()["camera_allowed"] is True
        resp = await phone.get("/api/vision/frame")
        assert resp.status_code not in (401, 403)
        assert mobile_hub.hub.active_camera_viewers() == ["Telefon Ana"]
        events = await mobile_hub.store.get_recent_events(limit=5)
        assert any(e["rule"] == "camera_remote_view" for e in events)


@pytest.mark.asyncio
async def test_sos_from_phone_without_login(mobile_hub: Any) -> None:
    async with _clients(mobile_hub) as (kiosk, phone):
        await _setup_household(kiosk, mobile_hub)
        await _pair(kiosk, phone, name="Telefon bunica")
        assert (await phone.post("/api/sos")).status_code == 200
        assert mobile_hub.hub.alarm_active is True and "sos" in mobile_hub.hub.active_rules
        events = await mobile_hub.store.get_recent_events(limit=3)
        assert events[0]["rule"] == "sos" and "Telefon bunica" in events[0]["message"]


@pytest.mark.asyncio
async def test_medication_barcode_match(make_client: Any, hub_module: Any) -> None:
    async with make_client() as kiosk:
        await _setup_household(kiosk, hub_module)
        await kiosk.post("/api/access/logout")
        assert (await kiosk.post("/api/access/pin", json={"pin": "0000"})).status_code == 200

        resp = await kiosk.post(
            "/api/meds/manage", json={"name": "Aspirină", "dose": "1 comprimat", "times": ["08:00"], "barcode": "5941234567890"}
        )
        assert resp.status_code == 200, resp.text
        med = resp.json()
        assert med["barcode"] == "5941234567890"

        found = (await kiosk.get("/api/meds/match", params={"code": "5941234567890"})).json()
        assert found["found"] is True and found["medication"]["name"] == "Aspirină"
        assert (await kiosk.get("/api/meds/match", params={"code": "0000000000"})).json() == {"found": False}
        assert (await kiosk.post("/api/meds/manage", json={"name": "X", "times": ["08:00"], "barcode": "<script>"})).status_code == 422

        # Câmp gol = codul se șterge
        body = {"name": "Aspirină", "dose": "1 comprimat", "times": ["08:00"], "barcode": ""}
        assert (await kiosk.put(f"/api/meds/manage/{med['id']}", json=body)).json()["barcode"] is None

        # Copilul nu are acces la căutare
        await kiosk.post("/api/access/logout")
        await kiosk.post("/api/access/pin", json={"pin": "1234"})
        assert (await kiosk.get("/api/meds/match", params={"code": "5941234567890"})).status_code == 403


@pytest.mark.asyncio
async def test_medication_found_from_box_photo(make_client: Any, hub_module: Any) -> None:
    """Poza cu cutia: Pi-ul citește codul EAN-13 (OpenCV) și spune ce medicament este."""
    pytest.importorskip("cv2")
    from edgeguard import barcode

    if not barcode.available():
        pytest.skip("OpenCV fără modulul barcode")
    sys.path.insert(0, str(Path(__file__).parent))
    from ean13 import ean13_png, with_checksum

    code = with_checksum("594123456789")
    async with make_client() as kiosk:
        await _setup_household(kiosk, hub_module)
        await kiosk.post("/api/access/logout")
        await kiosk.post("/api/access/pin", json={"pin": "0000"})
        await kiosk.post("/api/meds/manage", json={"name": "Aspirină", "times": ["08:00"], "barcode": code})

        photo = ean13_png(code, rotate=10, noise=True)
        r = (await kiosk.post("/api/meds/barcode", content=photo, headers={"Content-Type": "image/jpeg"})).json()
        assert r["code"] == code and r["found"] is True and r["medication"]["name"] == "Aspirină"

        other = with_checksum("400638133393")
        r = (await kiosk.post("/api/meds/barcode", content=ean13_png(other), headers={"Content-Type": "image/jpeg"})).json()
        assert r == {"code": other, "found": False}
        r = (await kiosk.post("/api/meds/barcode", content=b"nu e poza", headers={"Content-Type": "image/jpeg"})).json()
        assert r == {"code": None, "found": False}


@pytest.mark.asyncio
async def test_websocket_state_is_per_screen(mobile_hub: Any) -> None:
    """Telefonul primește pe WebSocket starea sesiunii lui; fără cookie valid, conexiunea e refuzată."""
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    async with _clients(mobile_hub) as (kiosk, phone):
        await _setup_household(kiosk, mobile_hub)
        await _pair(kiosk, phone)
        await phone.post("/api/access/pin", json={"pin": "0000"})
        cookie = "; ".join(f"{k}={v}" for k, v in phone.cookies.items())

    # Clientul TestClient are adresa „testclient": nu e localhost, deci e tratat ca un telefon din rețea.
    with TestClient(mobile_hub.app, base_url="http://testserver") as tc:
        with tc.websocket_connect("ws://testserver/ws", headers={"cookie": cookie}) as ws:
            msg = ws.receive_json()
            assert msg["access"]["session"]["label"] == "Bunica"
            assert msg["access"]["device"]["name"] == "Telefon Ana"
        with pytest.raises(WebSocketDisconnect):
            with tc.websocket_connect("ws://testserver/ws") as ws:
                ws.receive_json()


def test_kiosk_escalation_ignores_phone_sockets() -> None:
    """Un telefon conectat nu înlocuiește ecranul din casă la escaladarea „panou deconectat”."""
    from types import SimpleNamespace

    from edgeguard.workers import kiosk_ws_count

    kiosk_ws, phone_ws = object(), object()
    hub = SimpleNamespace(ws_clients={phone_ws}, ws_access={phone_ws: object()})
    assert kiosk_ws_count(hub) == 0
    hub.ws_clients.add(kiosk_ws)
    hub.ws_access[kiosk_ws] = None
    assert kiosk_ws_count(hub) == 1
