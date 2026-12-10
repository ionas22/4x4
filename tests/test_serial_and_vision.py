"""Teste unitare fără hardware pentru serial_bridge.py și vision.py (RoiMotionDetector + rotație snapshot-uri)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

import serial_bridge


# =============================================================================
# 1. serial_bridge.py (Plan B USB Serial)
# =============================================================================


def test_serial_bridge_env_resolution_prefers_edge_prefix_with_legacy_fallback(tmp_path: Path) -> None:
    """resolve_bridge_config preferă EDGE_SERIAL_* / EDGE_TELEMETRY_URL și păstrează compatibilitatea cu SERIAL_* / HUB_TELEMETRY_URL."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EDGE_SERIAL_PORT=/dev/ttyUSB0\n"
        "EDGE_SERIAL_BAUD=57600\n"
        "EDGE_TELEMETRY_URL=http://127.0.0.1:9000/api/telemetry\n",
        encoding="utf-8",
    )

    # 1. Citește din fișierul .env când mediul curent nu suprascrie
    port, baud, url = serial_bridge.resolve_bridge_config(env={}, explicit_env_file=str(env_file))
    assert (port, baud, url) == ("/dev/ttyUSB0", 57600, "http://127.0.0.1:9000/api/telemetry")

    # 2. Legacy SERIAL_* / HUB_TELEMETRY_URL funcționează când EDGE_* lipsesc
    port_l, baud_l, url_l = serial_bridge.resolve_bridge_config(
        env={
            "SERIAL_PORT": "/dev/ttyACM1",
            "SERIAL_BAUD": "9600",
            "HUB_TELEMETRY_URL": "http://127.0.0.1:8080/api/telemetry",
        },
        explicit_env_file=str(tmp_path / "missing.env"),
    )
    assert (port_l, baud_l, url_l) == ("/dev/ttyACM1", 9600, "http://127.0.0.1:8080/api/telemetry")

    # 3. Variabilele canonice EDGE_* au prioritate față de cele legacy
    port_e, baud_e, url_e = serial_bridge.resolve_bridge_config(
        env={
            "EDGE_SERIAL_PORT": "/dev/ttyACM9",
            "SERIAL_PORT": "/dev/ttyACM1",
            "EDGE_SERIAL_BAUD": "115200",
            "SERIAL_BAUD": "9600",
            "EDGE_TELEMETRY_URL": "http://127.0.0.1:8000/api/telemetry",
            "HUB_TELEMETRY_URL": "http://127.0.0.1:9999/api/telemetry",
        },
        explicit_env_file=str(tmp_path / "missing.env"),
    )
    assert (port_e, baud_e, url_e) == ("/dev/ttyACM9", 115200, "http://127.0.0.1:8000/api/telemetry")


def test_serial_bridge_process_line_ignores_noise_and_returns_relay_cmd() -> None:
    """process_serial_line ignoră linii goale/# diagnostic/JSON invalid și întoarce RELAY:1\\n sau RELAY:0\\n."""

    class _FakeForwarder:
        def __init__(self, relay_value: bool) -> None:
            self.relay_value = relay_value
            self.received: list[dict[str, Any]] = []

        def post(self, payload: dict[str, Any]) -> dict[str, Any]:
            self.received.append(payload)
            return {"ok": True, "alarm": self.relay_value, "relay": self.relay_value}

    fwd_on = _FakeForwarder(relay_value=True)
    assert serial_bridge.process_serial_line(b"", fwd_on) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(b"   \n", fwd_on) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(b"# [MEGA] boot ok\n", fwd_on) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(b"READY\n", fwd_on) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(b"{bad json\n", fwd_on) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(b"[1, 2, 3]\n", fwd_on) is None  # type: ignore[arg-type]
    assert fwd_on.received == []

    sample = json.dumps(
        {"gas_raw": 450, "mq_warming_up": False, "pir": False, "rfid_uid": None, "temp_c": 24.0}
    ).encode("utf-8") + b"\n"
    assert serial_bridge.process_serial_line(sample, fwd_on) == b"RELAY:1\n"  # type: ignore[arg-type]
    assert len(fwd_on.received) == 1
    assert fwd_on.received[0]["gas_raw"] == 450

    fwd_off = _FakeForwarder(relay_value=False)
    assert serial_bridge.process_serial_line(sample, fwd_off) == b"RELAY:0\n"  # type: ignore[arg-type]


def test_serial_bridge_forwarder_sends_api_key_and_handles_http_errors() -> None:
    """TelemetryForwarder trimite header X-API-Key, parsează HTTP 200 și întoarce None la 401/500."""
    seen_headers: dict[str, str] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True, "alarm": True, "relay": True})

    fwd = serial_bridge.TelemetryForwarder("http://127.0.0.1:8000/api/telemetry", "secret-key-123")
    fwd._client = httpx.Client(transport=httpx.MockTransport(_ok_handler))
    try:
        res = fwd.post({"gas_raw": 410, "mq_warming_up": False, "pir": False, "rfid_uid": None, "temp_c": 23.0})
        assert res == {"ok": True, "alarm": True, "relay": True}
        assert seen_headers.get("x-api-key") == "secret-key-123"
    finally:
        fwd.close()

    fwd_err = serial_bridge.TelemetryForwarder("http://127.0.0.1:8000/api/telemetry", "wrong-key")
    fwd_err._client = httpx.Client(transport=httpx.MockTransport(lambda _req: httpx.Response(401, text="Unauthorized")))
    try:
        assert fwd_err.post({"gas_raw": 100}) is None
    finally:
        fwd_err.close()


# =============================================================================
# 2. vision.py (RoiMotionDetector & rotație snapshot-uri)
# =============================================================================


def test_vision_roi_motion_detector_debounce_and_person_present() -> None:
    """RoiMotionDetector ignoră mișcarea din afara ROI, aplică debounce ON/OFF și leagă person_present == motion_in_roi."""
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    import vision

    detector = vision.RoiMotionDetector()
    base_frame = np.full((vision.FRAME_HEIGHT, vision.FRAME_WIDTH, 3), 40, dtype=np.uint8)

    # Frame 1 inițializează fundalul, Frame 2 e identic -> fără detecție
    assert detector.process(base_frame) == (False, False, 0.0)
    p0, m0, c0 = detector.process(base_frame)
    assert (p0, m0, c0) == (False, False, 0.0)

    # Mișcare STRICT în afara ROI (colțul stânga-sus 0..40, 0..30) -> ignorată
    outside_frame = base_frame.copy()
    outside_frame[0:30, 0:40] = 250
    for _ in range(4):
        p_out, m_out, _ = detector.process(outside_frame)
        assert p_out is False
        assert m_out is False

    # Mișcare în interiorul ROI (bloc 120x120 luminos) -> debounce ON după DEBOUNCE_ON_FRAMES cadre
    motion_frame = base_frame.copy()
    y0 = vision.ROI_Y + 30
    x0 = vision.ROI_X + 30
    motion_frame[y0 : y0 + 120, x0 : x0 + 120] = 240

    # Primul cadru cu mișcare (sub pragul debounce ON = 2) -> încă False
    p1, m1, _ = detector.process(motion_frame)
    assert (p1, m1) == (False, False)

    # Al doilea cadru consecutiv cu mișcare -> devine activ (person_present == motion_in_roi == True)
    p2, m2, conf2 = detector.process(motion_frame)
    assert p2 is True
    assert m2 is True
    assert conf2 >= 0.5

    # Revenire la fundal static -> revine la False după DEBOUNCE_OFF_FRAMES cadre
    for _ in range(vision.DEBOUNCE_OFF_FRAMES - 1):
        p_mid, m_mid, _ = detector.process(base_frame)
        assert (p_mid, m_mid) == (True, True)

    p_off, m_off, _ = detector.process(base_frame)
    assert (p_off, m_off) == (False, False)


def test_vision_rotate_snapshots_and_save_latest_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rotate_snapshots păstrează doar cele mai noi N fișiere .jpg, iar save_latest_snapshot scrie JPG valid cu rotație."""
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    import vision

    # 1. Test direct rotate_snapshots (păstrează ultimele 5 JPG și nu atinge fișierele non-JPG)
    rot_dir = tmp_path / "rot"
    rot_dir.mkdir()
    keep_txt = rot_dir / "notes.txt"
    keep_txt.write_text("keep me", encoding="utf-8")

    created: list[Path] = []
    for idx in range(8):
        p = rot_dir / f"snap_{idx:02d}.jpg"
        p.write_bytes(b"fake-jpg")
        ts = 1_700_000_000 + idx * 10
        os.utime(p, (ts, ts))
        created.append(p)

    vision.rotate_snapshots(rot_dir, max_files=5)
    remaining_jpgs = sorted(p.name for p in rot_dir.glob("*.jpg"))
    assert remaining_jpgs == [f"snap_{i:02d}.jpg" for i in range(3, 8)]
    assert keep_txt.is_file()

    # 2. Test save_latest_snapshot cu FrameBuffer real + fallback directory + rotație max 3 fișiere
    snap_dir = tmp_path / "snaps"
    monkeypatch.setattr(vision, "SSD_MOUNT_POINT", tmp_path / "unmounted_ssd")
    monkeypatch.setattr(vision, "FALLBACK_SNAPSHOT_DIR", snap_dir)
    monkeypatch.setattr(vision, "MAX_SNAPSHOT_FILES", 3)

    buf = vision.FrameBuffer()
    ok_empty, _err = vision.save_latest_snapshot(buf)
    assert ok_empty is False

    frame = np.full((vision.FRAME_HEIGHT, vision.FRAME_WIDTH, 3), 128, dtype=np.uint8)
    buf.update(frame, "2026-12-09T12:00:00.000Z")

    for _ in range(5):
        ok, saved_path = vision.save_latest_snapshot(buf)
        assert ok is True
        saved = Path(saved_path)
        assert saved.is_file()
        assert saved.stat().st_size > 0

    assert len(list(snap_dir.glob("*.jpg"))) == 3


def test_serial_bridge_dual_protocol_translation_and_port_autodetect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Testează traducerea JSON pentru firmware-ul Arduino neatins și auto-detecția portului USB."""
    # 1. Traducere firmware Arduino neatins ("gas", "warmup", "motion", "rfid", "temp", "hum", "relay", "gas_alarm")
    legacy_raw = {
        "gas": 312,
        "warmup": False,
        "motion": True,
        "rfid": "04a1b2c3",
        "temp": 24.6,
        "hum": 49.2,
        "relay": True,
        "gas_alarm": False,
    }
    translated, proto = serial_bridge.normalize_serial_payload(legacy_raw)
    assert proto == "legacy_usb"
    assert translated == {
        "gas_raw": 312,
        "mq_warming_up": False,
        "pir": True,
        "rfid_uid": "04A1B2C3",
        "temp_c": 24.6,
        "hum_pct": 49.2,
        "hw_relay": True,
        "hw_gas_alarm": False,
    }

    # 2. Valorile NaN / empty RFID / gas clamp sunt curățate sigur
    edge_raw = {
        "gas": 1500,
        "warmup": True,
        "motion": False,
        "rfid": "   ",
        "temp": "nan",
        "hum": float("inf"),
        "relay": False,
        "gas_alarm": True,
    }
    edge_translated, edge_proto = serial_bridge.normalize_serial_payload(edge_raw)
    assert edge_proto == "legacy_usb"
    assert edge_translated["gas_raw"] == 1023
    assert edge_translated["rfid_uid"] is None
    assert edge_translated["temp_c"] is None
    assert edge_translated["hum_pct"] is None
    assert edge_translated["hw_gas_alarm"] is True

    # 3. Formatul node_mega.ino ("gas_raw") trece neatins
    mega_raw = {
        "gas_raw": 220,
        "mq_warming_up": False,
        "pir": False,
        "rfid_uid": None,
        "temp_c": 22.1,
    }
    mega_translated, mega_proto = serial_bridge.normalize_serial_payload(mega_raw)
    assert mega_proto == "node_mega"
    assert mega_translated == mega_raw

    # 4. Auto-detecție port USB: dacă portul preferat lipsește, alege primul /dev/ttyACM* sau /dev/ttyUSB*
    existing_dev = tmp_path / "ttyACM0"
    existing_dev.write_text("", encoding="utf-8")
    assert serial_bridge.resolve_serial_port(str(existing_dev)) == str(existing_dev)

    monkeypatch.setattr(
        serial_bridge.glob,
        "glob",
        lambda pattern: ["/dev/ttyUSB0"] if "ttyUSB" in pattern else [],
    )
    assert serial_bridge.resolve_serial_port(str(tmp_path / "missing_ttyACM0")) == "/dev/ttyUSB0"


def test_serial_bridge_legacy_anti_clobbering_on_unlock_and_transitions() -> None:
    """Anti-clobbering: UNLOCK:10000 nu este suprascris de RELAY_OFF pe heartbeat-urile următoare; RELAY_ON/OFF doar la tranziție."""

    class _SeqForwarder:
        def __init__(self, responses: list[dict[str, Any]]) -> None:
            self._responses = list(responses)
            self.received: list[dict[str, Any]] = []

        def post(self, payload: dict[str, Any]) -> dict[str, Any]:
            self.received.append(payload)
            return self._responses.pop(0)

    state = serial_bridge.SerialBridgeState()
    legacy_line = (
        json.dumps(
            {
                "gas": 180,
                "warmup": False,
                "motion": False,
                "rfid": "",
                "temp": 23.0,
                "hum": 45.0,
                "relay": False,
                "gas_alarm": False,
            }
        ).encode("utf-8")
        + b"\n"
    )

    fwd = _SeqForwarder(
        [
            # 1. Primul pachet (relay=False) -> NU trimite RELAY_OFF inutil
            {"ok": True, "alarm": False, "relay": False},
            # 2. Hub returnează comandă one-shot UNLOCK:10000 -> trimite UNLOCK:10000\n
            {"ok": True, "alarm": False, "relay": False, "relay_cmd": "UNLOCK:10000"},
            # 3. Heartbeat următor (relay=False, fără relay_cmd) -> NU trimite RELAY_OFF\n (nu anulează UNLOCK!)
            {"ok": True, "alarm": False, "relay": False},
            # 4. Alarmă critică Hub (tranziție False -> True) -> trimite RELAY_ON\n
            {"ok": True, "alarm": True, "relay": True},
            # 5. Încă în alarmă (True -> True) -> NU spamează RELAY_ON\n
            {"ok": True, "alarm": True, "relay": True},
            # 6. Acknowledge (tranziție True -> False) -> trimite RELAY_OFF\n
            {"ok": True, "alarm": False, "relay": False},
            # 7. Comandă explicită HOLD_OPEN -> trimite HOLD_OPEN\n
            {"ok": True, "alarm": False, "relay": False, "relay_cmd": "HOLD_OPEN"},
        ]
    )

    assert serial_bridge.process_serial_line(legacy_line, fwd, state) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) == b"UNLOCK:10000\n"  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) == b"RELAY_ON\n"  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) is None  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) == b"RELAY_OFF\n"  # type: ignore[arg-type]
    assert serial_bridge.process_serial_line(legacy_line, fwd, state) == b"HOLD_OPEN\n"  # type: ignore[arg-type]


def test_vision_http_latest_jpg_ram_only_endpoint(tmp_path: Path) -> None:
    """GET /latest.jpg pe SnapshotHandler returnează 503 fără cadru și 200 image/jpeg RAM-only cu Cache-Control: no-store."""
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    import threading
    from http.server import ThreadingHTTPServer
    import vision

    buf = vision.FrameBuffer()
    handler_cls = vision.create_snapshot_handler(buf)

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(timeout=2.0) as client:
            # 1. Fără cadru în RAM -> 503
            r_empty = client.get(f"http://127.0.0.1:{port}/latest.jpg")
            assert r_empty.status_code == 503

            # 2. Cadru în RAM -> 200 image/jpeg cu semnătură JPEG (0xFFD8), Cache-Control: no-store și 0 scrieri pe disc
            frame = np.full((vision.FRAME_HEIGHT, vision.FRAME_WIDTH, 3), 90, dtype=np.uint8)
            buf.update(frame, "2026-12-09T12:00:00.000Z")

            r_ok = client.get(f"http://127.0.0.1:{port}/latest.jpg?t=12345")
            assert r_ok.status_code == 200
            assert r_ok.headers.get("content-type") == "image/jpeg"
            assert r_ok.headers.get("cache-control") == "no-store"
            assert r_ok.content[:2] == b"\xff\xd8"
            assert list(tmp_path.iterdir()) == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_vision_thermal_guard_hysteresis_and_throttled_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#30: ThermalGuard degradează la 1.5 FPS la 78°C sau 0x50005, păstrează histerezisul la 71°C și revine la TARGET_FPS la 65°C + 0x0."""
    pytest.importorskip("cv2")
    pytest.importorskip("numpy")
    import vision

    state: dict[str, Any] = {"temp": 55.0, "flags": 0x0}
    monkeypatch.setattr(vision, "read_cpu_temp_c", lambda: state["temp"])
    monkeypatch.setattr(vision, "read_throttled_flags", lambda: state["flags"])

    guard = vision.ThermalGuard(normal_fps=vision.TARGET_FPS, degraded_fps=1.5, check_interval_sec=15.0)
    assert guard.poll(now_mono=100.0) == vision.TARGET_FPS
    assert guard.degraded is False

    # 1. Temperatură 78°C -> degradează la 1.5 FPS
    state["temp"] = 78.0
    assert guard.poll(now_mono=115.0) == 1.5
    assert guard.degraded is True
    assert guard.cpu_temp_c == 78.0

    # 2. Temperatură 71°C (> 68°C) -> rămâne degradat datorită histerezisului
    state["temp"] = 71.0
    assert guard.poll(now_mono=130.0) == 1.5
    assert guard.degraded is True

    # 3. Temperatură 65°C + flags 0x0 -> revine la TARGET_FPS
    state["temp"] = 65.0
    state["flags"] = 0x0
    assert guard.poll(now_mono=145.0) == vision.TARGET_FPS
    assert guard.degraded is False

    # 4. Flag subtensiune/throttling 0x50005 chiar la temperatură scăzută -> 1.5 FPS
    state["temp"] = 58.0
    state["flags"] = 0x50005
    assert guard.poll(now_mono=160.0) == 1.5
    assert guard.degraded is True

    # 5. În interiorul intervalului check_interval_sec (5s < 15s) nu re-citește senzorii
    state["flags"] = 0x0
    assert guard.poll(now_mono=165.0) == 1.5
    assert guard.degraded is True

    # 6. După check_interval_sec cu 65°C + 0x0 -> revine la TARGET_FPS
    state["temp"] = 65.0
    assert guard.poll(now_mono=176.0) == vision.TARGET_FPS
    assert guard.degraded is False

