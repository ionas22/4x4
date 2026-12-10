"""Teste de control al accesului (middleware IP + X-API-Key) pentru hub.py."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from tests.conftest import TEST_API_KEY


VALID_TELEMETRY = {
    "gas_raw": 180,
    "mq_warming_up": False,
    "pir": False,
    "rfid_uid": None,
    "temp_c": 23.5,
}

VALID_VISION = {
    "person_present": False,
    "motion_in_roi": False,
    "roi_id": "main_zone",
    "confidence": 0.12,
    "timestamp": "2026-12-09T12:00:00Z",
}


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/", None),
        ("POST", "/api/acknowledge", {}),
        ("POST", "/api/profile", {"profile": "child"}),
        ("POST", "/api/demo_mode", {"demo_mode": True}),
        ("POST", "/api/policy", {"alert_media_policy": "metadata_only"}),
        ("POST", "/api/calibrate_mq", {"force": True}),
        ("POST", "/api/relay", {"action": "UNLOCK", "duration_ms": 10000}),
        ("POST", "/api/rfid/add", {"uid": "AABBCCDD", "label": "Test", "role": "parent"}),
        ("POST", "/api/rfid/delete", {"uid": "AABBCCDD"}),
        ("GET", "/api/vision/frame", None),
        ("POST", "/api/vision/snapshot", {}),
    ],
)
async def test_control_routes_forbidden_from_ap_client(
    make_client: Callable[[str, int], Any],
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    """Rutele de control și GET / trebuie să întoarcă 403 de pe 192.168.4.20."""
    async with make_client("192.168.4.20", 1234) as client:
        if method == "GET":
            resp = await client.get(path)
        else:
            resp = await client.post(path, json=payload)
        assert resp.status_code == 403


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/", None),
        ("POST", "/api/acknowledge", {}),
        ("POST", "/api/profile", {"profile": "child"}),
        ("POST", "/api/demo_mode", {"demo_mode": True}),
        ("POST", "/api/policy", {"alert_media_policy": "metadata_only"}),
        ("POST", "/api/calibrate_mq", {"force": True}),
        ("POST", "/api/relay", {"action": "UNLOCK", "duration_ms": 10000}),
        ("POST", "/api/rfid/add", {"uid": "AABBCCDD", "label": "Test", "role": "parent"}),
        ("POST", "/api/rfid/delete", {"uid": "AABBCCDD"}),
    ],
)
async def test_control_routes_allowed_from_loopback(
    make_client: Callable[[str, int], Any],
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    """Rutele de control sunt permise de pe 127.0.0.1; GET / duce la /app/."""
    async with make_client("127.0.0.1", 1234) as client:
        if method == "GET":
            resp = await client.get(path)
            # Kiosk-ul vechi a fost scos: GET / redirecționează către panoul /app/
            assert resp.status_code == 307
            assert resp.headers["location"] == "/app/"
        else:
            resp = await client.post(path, json=payload)
            assert resp.status_code == 200


async def test_telemetry_access_controls(make_client: Callable[[str, int], Any]) -> None:
    """Verifică 401 fără cheie / cheie greșită, 403 din 10.0.0.5 și 200 de pe 192.168.4.20 cu cheie validă."""
    async with make_client("192.168.4.20", 1234) as ap_client:
        resp_no_key = await ap_client.post("/api/telemetry", json=VALID_TELEMETRY)
        assert resp_no_key.status_code == 401

        resp_bad_key = await ap_client.post(
            "/api/telemetry",
            json=VALID_TELEMETRY,
            headers={"X-API-Key": "cheie-gresita"},
        )
        assert resp_bad_key.status_code == 401

        resp_ok = await ap_client.post(
            "/api/telemetry",
            json=VALID_TELEMETRY,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert resp_ok.status_code == 200
        assert resp_ok.json() == {"ok": True, "alarm": False, "relay": False}

    async with make_client("10.0.0.5", 1234) as external_client:
        resp_ext = await external_client.post(
            "/api/telemetry",
            json=VALID_TELEMETRY,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert resp_ext.status_code == 403


async def test_vision_forbidden_from_ap_client_allowed_from_loopback(
    make_client: Callable[[str, int], Any],
) -> None:
    """POST /api/vision trebuie să întoarcă 403 de pe 192.168.4.20 și 200 de pe 127.0.0.1 cu X-API-Key."""
    async with make_client("192.168.4.20", 1234) as ap_client:
        resp_ap = await ap_client.post(
            "/api/vision",
            json=VALID_VISION,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert resp_ap.status_code == 403

    async with make_client("127.0.0.1", 1234) as local_client:
        resp_local = await local_client.post(
            "/api/vision",
            json=VALID_VISION,
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert resp_local.status_code == 200
        body = resp_local.json()
        assert body["ok"] is True
        assert body["alarm"] is False
        assert body["relay"] is False
