#!/usr/bin/env python3
"""EdgeGuard Phase 3 — Standalone Vision & Snapshot Micro-Service (vision.py).

Rulează ca proces separat de hub.py (prin edge-vision.service):
- Captură 640x360 @ 3-5 FPS cu picamera2 (RGB888) pentru Raspberry Pi Camera v2 (CSI).
- Detecție de mișcare în ROI prin frame differencing în RAM (fundal adaptiv,
  prag de arie minimă și debounce 2-3 frame-uri). Zero video salvat pe disc.
- LIMITARE CUNOSCUTĂ (`person_present`): câmpul `person_present` din payload-ul
  trimis către `POST /api/vision` NU provine dintr-un clasificator ML de persoane;
  este derivat exclusiv din detecția de mișcare în ROI (`person_present == motion_in_roi`),
  astfel încât obiecte în mișcare, animale de companie sau variații bruște de lumină
  pot declanșa `person_present=true`, iar o persoană complet nemișcată poate dispărea
  după adaptarea fundalului. Contractul JSON (`contracts/api_contract.json`) păstrează
  ambele câmpuri separat pentru compatibilitate viitoare cu un detector real de persoane.
- Ultimul frame păstrat exclusiv în RAM, protejat de threading.Lock.
- Trimite POST http://127.0.0.1:8000/api/vision doar la schimbare de stare +
  keepalive la 10s, dintr-un thread dedicat cu timeout 1.5s (nu blochează captura).
- Micro-server HTTP pe 127.0.0.1:8001 cu POST /snapshot: os.makedirs(..., exist_ok=True),
  salvare JPG în /mnt/ssd/snapshots/ (fallback automat /var/lib/edge_guard/snapshots/),
  verificare booleană cv2.imwrite(), rotație strictă la ultimele 200 de fișiere și
  răspuns {"ok": true, "path": "..."}.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import queue
import secrets
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import cv2
import numpy as np

try:
    from picamera2 import Picamera2
except ImportError:
    Picamera2 = None  # type: ignore[assignment]


# =============================================================================
# Logging & Configuration
# =============================================================================

logging.basicConfig(
    level=os.environ.get("EDGE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("edgeguard.vision")

BASE_DIR = Path(__file__).resolve().parent


def load_env_file() -> None:
    """Încarcă .env dacă variabilele nu sunt deja injectate de systemd EnvironmentFile."""
    for candidate in (Path("/opt/edge_guard/.env"), BASE_DIR / ".env"):
        if not candidate.is_file():
            continue
        for raw_line in candidate.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
        break


load_env_file()

# Capture & ROI settings (640x360 @ 3-5 FPS)
FRAME_WIDTH = 640
FRAME_HEIGHT = 360
TARGET_FPS = max(3.0, min(5.0, float(os.environ.get("EDGE_VISION_FPS", "4.0"))))
FRAME_INTERVAL_SEC = 1.0 / TARGET_FPS

ROI_ID = os.environ.get("EDGE_ROI_ID", "main_zone")
ROI_X = max(0, min(FRAME_WIDTH - 32, int(os.environ.get("EDGE_ROI_X", "80"))))
ROI_Y = max(0, min(FRAME_HEIGHT - 32, int(os.environ.get("EDGE_ROI_Y", "45"))))
ROI_W = max(32, min(FRAME_WIDTH - ROI_X, int(os.environ.get("EDGE_ROI_W", "480"))))
ROI_H = max(32, min(FRAME_HEIGHT - ROI_Y, int(os.environ.get("EDGE_ROI_H", "270"))))

# Frame differencing & debounce parameters
DIFF_PIXEL_THRESHOLD = int(os.environ.get("EDGE_VISION_PIXEL_THRESH", "25"))
MIN_CONTOUR_AREA = int(os.environ.get("EDGE_VISION_MIN_AREA", "1200"))
DEBOUNCE_ON_FRAMES = max(2, min(3, int(os.environ.get("EDGE_VISION_DEBOUNCE_ON", "2"))))
DEBOUNCE_OFF_FRAMES = max(2, min(3, int(os.environ.get("EDGE_VISION_DEBOUNCE_OFF", "3"))))
BG_ALPHA = 0.12

# Hub reporting (state change + 10s keepalive, timeout 1.5s)
HUB_VISION_URL = os.environ.get("EDGE_HUB_VISION_URL", "http://127.0.0.1:8000/api/vision")
HUB_POST_TIMEOUT_SEC = 1.5
KEEPALIVE_INTERVAL_SEC = 10.0
EDGE_API_KEY = os.environ.get("EDGE_API_KEY", "").strip()

# Snapshot micro-server (strictly loopback 127.0.0.1:8001)
SNAPSHOT_BIND_HOST = "127.0.0.1"
SNAPSHOT_BIND_PORT = int(os.environ.get("EDGE_SNAPSHOT_PORT", "8001"))
SSD_MOUNT_POINT = Path(os.environ.get("EDGE_SSD_MOUNT", "/mnt/ssd"))
SSD_SNAPSHOT_DIR = SSD_MOUNT_POINT / "snapshots"
FALLBACK_SNAPSHOT_DIR = Path(
    os.environ.get("EDGE_FALLBACK_SNAPSHOT_DIR", "/var/lib/edge_guard/snapshots")
)
MAX_SNAPSHOT_FILES = 200
JPEG_QUALITY = 85
MAX_HTTP_BODY_BYTES = 8192


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# =============================================================================
# RPi4 Thermal & Undervoltage Auto-Throttling (Mecanică #30, fără IPC)
# =============================================================================

THERMAL_ZONE_PATH = Path("/sys/class/thermal/thermal_zone0/temp")


def read_cpu_temp_c() -> float | None:
    """Citește temperatura CPU din sysfs (/1000.0); degradează silențios la None pe sisteme fără sysfs."""
    try:
        raw = THERMAL_ZONE_PATH.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return float(raw) / 1000.0
    except (OSError, ValueError):
        return None


def read_throttled_flags() -> int | None:
    """Citește flag-urile vcgencmd get_throttled (timeout 1.0s); degradează silențios la None dacă lipsește."""
    try:
        proc = subprocess.run(
            ["vcgencmd", "get_throttled"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if proc.returncode != 0 or "=" not in proc.stdout:
            return None
        hex_part = proc.stdout.split("=", 1)[1].strip()
        return int(hex_part, 16)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class ThermalGuard:
    """Controlează FPS-ul de captură exclusiv prin sleep interval, cu histerezis termic (75°C / 68°C)."""

    def __init__(
        self,
        normal_fps: float = TARGET_FPS,
        degraded_fps: float = 1.5,
        check_interval_sec: float = 15.0,
    ) -> None:
        self.normal_fps = float(normal_fps)
        self.degraded_fps = float(degraded_fps)
        self.check_interval_sec = float(check_interval_sec)
        self.degraded: bool = False
        self.effective_fps: float = self.normal_fps
        self.cpu_temp_c: float | None = None
        self.throttled_flags: int | None = None
        self._last_check_mono: float | None = None

    def poll(self, now_mono: float | None = None) -> float:
        now = time.monotonic() if now_mono is None else float(now_mono)
        if (
            self._last_check_mono is not None
            and (now - self._last_check_mono) < self.check_interval_sec
        ):
            return self.effective_fps

        self._last_check_mono = now
        temp_c = read_cpu_temp_c()
        flags = read_throttled_flags()
        self.cpu_temp_c = round(temp_c, 1) if temp_c is not None else None
        self.throttled_flags = flags

        active_throttle = flags is not None and (flags & 0x7) != 0
        should_degrade = (temp_c is not None and temp_c >= 75.0) or active_throttle
        can_recover = (temp_c is None or temp_c <= 68.0) and (
            flags is None or (flags & 0x7) == 0
        )

        if not self.degraded and should_degrade:
            self.degraded = True
            self.effective_fps = self.degraded_fps
            logger.warning(
                "ThermalGuard DEGRADED -> %.1f FPS (cpu_temp_c=%s, throttled=%s).",
                self.effective_fps,
                self.cpu_temp_c,
                hex(flags) if flags is not None else None,
            )
        elif self.degraded and can_recover:
            self.degraded = False
            self.effective_fps = self.normal_fps
            logger.info(
                "ThermalGuard RECOVERED -> %.1f FPS (cpu_temp_c=%s, throttled=%s).",
                self.effective_fps,
                self.cpu_temp_c,
                hex(flags) if flags is not None else None,
            )

        return self.effective_fps


# =============================================================================
# Shared RAM Frame Buffer & Snapshot Writer (Lock-Protected)
# =============================================================================


class FrameBuffer:
    """Păstrează exclusiv ultimul frame în RAM protejat de threading.Lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._captured_at: str | None = None

    def update(self, frame: np.ndarray, timestamp_iso: str) -> None:
        copied = frame.copy()
        with self._lock:
            self._frame = copied
            self._captured_at = timestamp_iso

    def get_copy(self) -> tuple[np.ndarray | None, str | None]:
        with self._lock:
            if self._frame is None:
                return None, None
            return self._frame.copy(), self._captured_at


snapshot_io_lock = threading.Lock()


def resolve_snapshot_dir() -> Path:
    """Selectează /mnt/ssd/snapshots/ dacă /mnt/ssd e montat, altfel /var/lib/edge_guard/snapshots/."""
    if os.path.ismount(str(SSD_MOUNT_POINT)):
        try:
            os.makedirs(SSD_SNAPSHOT_DIR, exist_ok=True)
            return SSD_SNAPSHOT_DIR
        except OSError as exc:
            logger.warning("Nu s-a putut pregăti %s (%s); fallback pe SD.", SSD_SNAPSHOT_DIR, exc)

    os.makedirs(FALLBACK_SNAPSHOT_DIR, exist_ok=True)
    return FALLBACK_SNAPSHOT_DIR


def rotate_snapshots(directory: Path, max_files: int = MAX_SNAPSHOT_FILES) -> None:
    """Păstrează strict ultimele `max_files` fișiere JPG (șterge cele mai vechi)."""
    try:
        entries = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".jpg"]
    except OSError as exc:
        logger.warning("Eroare la listarea directorului snapshot %s: %s", directory, exc)
        return

    if len(entries) <= max_files:
        return

    entries.sort(key=lambda p: p.stat().st_mtime)
    excess = len(entries) - max_files
    for old_file in entries[:excess]:
        try:
            old_file.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Nu s-a putut șterge snapshot-ul vechi %s: %s", old_file, exc)


def save_latest_snapshot(buffer: FrameBuffer) -> tuple[bool, str]:
    """Salvează ultimul frame din RAM ca JPG, verifică cv2.imwrite() și aplică rotația de 200 fișiere."""
    frame, _captured_at = buffer.get_copy()
    if frame is None:
        return False, "Niciun frame disponibil încă în RAM."

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
    filename = f"snap_{stamp}_{secrets.token_hex(2)}.jpg"

    with snapshot_io_lock:
        candidate_dirs: list[Path] = []
        primary_dir = resolve_snapshot_dir()
        candidate_dirs.append(primary_dir)
        if primary_dir != FALLBACK_SNAPSHOT_DIR:
            candidate_dirs.append(FALLBACK_SNAPSHOT_DIR)

        last_err = "cv2.imwrite() a returnat False"
        for target_dir in candidate_dirs:
            try:
                os.makedirs(target_dir, exist_ok=True)
            except OSError as exc:
                last_err = f"os.makedirs eșuat pentru {target_dir}: {exc}"
                continue

            out_path = target_dir / filename
            try:
                written = bool(
                    cv2.imwrite(
                        str(out_path),
                        frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY],
                    )
                )
            except cv2.error as exc:
                written = False
                last_err = f"Eroare OpenCV imwrite: {exc}"

            if written and out_path.is_file() and out_path.stat().st_size > 0:
                rotate_snapshots(target_dir, MAX_SNAPSHOT_FILES)
                logger.info("Snapshot salvat: %s", out_path)
                return True, str(out_path)

            # Curăță eventualul fișier incomplet
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            logger.warning("cv2.imwrite() a eșuat pe %s; se încearcă fallback dacă există.", out_path)

        return False, last_err


# =============================================================================
# Non-Blocking Hub Poster Thread (Timeout 1.5s, Never Blocks Capture Loop)
# =============================================================================


class VisionPoster:
    def __init__(self, url: str, api_key: str, stop_event: threading.Event) -> None:
        self.url = url
        self.api_key = api_key
        self.stop_event = stop_event
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        self._thread = threading.Thread(target=self._worker, name="vision-hub-poster", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit_latest(self, payload: dict[str, Any]) -> None:
        """Înlocuiește payload-ul neexpediat cu cel mai nou pentru a evita backpressure."""
        try:
            self._queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            pass

    def _worker(self) -> None:
        while not self.stop_event.is_set():
            try:
                payload = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            body = json.dumps(payload).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if self.api_key:
                headers["X-API-Key"] = self.api_key

            req = urllib.request.Request(
                url=self.url,
                data=body,
                method="POST",
                headers=headers,
            )
            try:
                with urllib.request.urlopen(req, timeout=HUB_POST_TIMEOUT_SEC) as resp:
                    _ = resp.read(256)
            except urllib.error.HTTPError as exc:
                logger.warning("POST %s -> HTTP %d", self.url, exc.code)
            except Exception as exc:
                logger.warning("POST %s eșuat (timeout %.1fs): %s", self.url, HUB_POST_TIMEOUT_SEC, exc)


# =============================================================================
# ROI Frame Differencing Detector (Pure RAM, 2-3 Frame Debounce)
# =============================================================================


class RoiMotionDetector:
    """Detector de mișcare în ROI bazat exclusiv pe frame differencing adaptiv.

    Notă / limitare:
    Metoda ``process()`` setează ``person_present = motion_in_roi = self.state_active``
    fără inferență ML de clasificare a persoanelor. Ambele câmpuri sunt menținute
    pentru a respecta contractul JSON din ``contracts/api_contract.json``.
    """

    def __init__(self) -> None:
        self._bg_float: np.ndarray | None = None
        self._on_streak: int = 0
        self._off_streak: int = 0
        self.state_active: bool = False

    def process(self, frame: np.ndarray) -> tuple[bool, bool, float]:
        """Evaluează mișcarea în ROI; ``person_present`` este derivat doar din mișcare."""
        roi = frame[ROI_Y : ROI_Y + ROI_H, ROI_X : ROI_X + ROI_W]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (21, 21), 0)

        if self._bg_float is None:
            self._bg_float = blurred.astype("float32")
            return False, False, 0.0

        bg_uint8 = cv2.convertScaleAbs(self._bg_float)
        delta = cv2.absdiff(bg_uint8, blurred)
        _, thresh = cv2.threshold(delta, DIFF_PIXEL_THRESHOLD, 255, cv2.THRESH_BINARY)
        thresh = cv2.dilate(thresh, None, iterations=2)

        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        total_area = sum(cv2.contourArea(c) for c in contours if cv2.contourArea(c) >= 150.0)

        # Adaptează fundalul mai lent când există mișcare, mai rapid în repaus
        alpha = 0.03 if total_area >= MIN_CONTOUR_AREA else BG_ALPHA
        cv2.accumulateWeighted(blurred, self._bg_float, alpha)

        raw_hit = total_area >= MIN_CONTOUR_AREA
        if raw_hit:
            self._on_streak += 1
            self._off_streak = 0
            if not self.state_active and self._on_streak >= DEBOUNCE_ON_FRAMES:
                self.state_active = True
        else:
            self._off_streak += 1
            self._on_streak = 0
            if self.state_active and self._off_streak >= DEBOUNCE_OFF_FRAMES:
                self.state_active = False

        confidence = min(1.0, round(total_area / max(1.0, float(MIN_CONTOUR_AREA * 4)), 2))
        if self.state_active and confidence < 0.5:
            confidence = 0.5

        # Limitare documentată: fără clasificator ML, person_present reflectă doar mișcarea în ROI.
        person_present = self.state_active
        motion_in_roi = self.state_active
        return person_present, motion_in_roi, confidence


# =============================================================================
# Loopback Micro-HTTP Server (127.0.0.1:8001 -> POST /snapshot)
# =============================================================================


def create_snapshot_handler(
    buffer: FrameBuffer,
    thermal_guard: ThermalGuard | None = None,
) -> type[BaseHTTPRequestHandler]:
    class SnapshotHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            logger.debug("snapshot-http %s - " + fmt, self.address_string(), *args)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            route = self.path.split("?", 1)[0]
            if route == "/health":
                frame, captured_at = buffer.get_copy()
                health_payload: dict[str, Any] = {
                    "ok": True,
                    "has_frame": frame is not None,
                    "last_frame_at": captured_at,
                }
                if thermal_guard is not None:
                    health_payload["thermal_degraded"] = thermal_guard.degraded
                    health_payload["effective_fps"] = thermal_guard.effective_fps
                    health_payload["cpu_temp_c"] = thermal_guard.cpu_temp_c
                self._send_json(200, health_payload)
                return
            if route == "/latest.jpg":
                frame, _captured_at = buffer.get_copy()
                if frame is None:
                    self._send_json(503, {"ok": False, "error": "Niciun frame disponibil încă în RAM."})
                    return
                try:
                    ok, encoded = cv2.imencode(
                        ".jpg",
                        frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), 75],
                    )
                except cv2.error as exc:
                    self._send_json(500, {"ok": False, "error": f"Eroare codare JPEG: {exc}"})
                    return
                if not ok:
                    self._send_json(500, {"ok": False, "error": "Codarea JPEG a eșuat."})
                    return
                jpg_bytes = encoded.tobytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpg_bytes)
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/snapshot":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            # Citește corpul opțional cu limită strictă (nu folosim input-ul ca path!)
            try:
                content_len = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send_json(400, {"ok": False, "error": "Header Content-Length invalid"})
                return
            if content_len < 0 or content_len > MAX_HTTP_BODY_BYTES:
                self._send_json(413, {"ok": False, "error": "Payload prea mare sau invalid"})
                return
            if content_len > 0:
                _ = self.rfile.read(content_len)

            ok, result = save_latest_snapshot(buffer)
            if ok:
                self._send_json(200, {"ok": True, "path": result})
            else:
                self._send_json(503, {"ok": False, "error": result})

    return SnapshotHandler


# =============================================================================
# Main Capture Loop (picamera2 RGB888, 640x360 @ 3-5 FPS)
# =============================================================================


def main() -> int:
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        logger.info("Semnal %d primit; oprire curată edge-vision...", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    frame_buffer = FrameBuffer()
    thermal_guard = ThermalGuard()
    detector = RoiMotionDetector()
    poster = VisionPoster(HUB_VISION_URL, EDGE_API_KEY, stop_event)
    poster.start()

    # Pornește micro-serverul HTTP pe 127.0.0.1:8001 într-un thread dedicat
    http_server = ThreadingHTTPServer(
        (SNAPSHOT_BIND_HOST, SNAPSHOT_BIND_PORT),
        create_snapshot_handler(frame_buffer, thermal_guard=thermal_guard),
    )
    http_thread = threading.Thread(
        target=http_server.serve_forever,
        kwargs={"poll_interval": 0.5},
        name="snapshot-http-server",
        daemon=True,
    )
    http_thread.start()
    logger.info(
        "Micro-server snapshot activ pe http://%s:%d/snapshot (rotație max %d JPG).",
        SNAPSHOT_BIND_HOST,
        SNAPSHOT_BIND_PORT,
        MAX_SNAPSHOT_FILES,
    )

    picam2: Any = None
    try:
        if Picamera2 is None:
            raise RuntimeError(
                "Pachetul de sistem python3-picamera2 lipsește. Instalează-l prin apt pe Raspberry Pi 4."
            )
        picam2 = Picamera2()
        # În picamera2, RGB888 produce ordinea de octeți compatibilă direct cu OpenCV BGR
        video_cfg = picam2.create_video_configuration(
            main={"size": (FRAME_WIDTH, FRAME_HEIGHT), "format": "RGB888"},
            controls={"FrameDurationLimits": (200000, 333333)},  # 3 - 5 FPS hardware
        )
        picam2.configure(video_cfg)
        picam2.start()
        logger.info(
            "Picamera2 pornită (%dx%d RGB888 @ %.1f FPS, ROI=%s [%d,%d %dx%d], debounce=%d/%d).",
            FRAME_WIDTH,
            FRAME_HEIGHT,
            TARGET_FPS,
            ROI_ID,
            ROI_X,
            ROI_Y,
            ROI_W,
            ROI_H,
            DEBOUNCE_ON_FRAMES,
            DEBOUNCE_OFF_FRAMES,
        )

        last_sent_state: tuple[bool, bool] | None = None
        last_post_mono = 0.0

        while not stop_event.is_set():
            loop_start = time.monotonic()

            frame = picam2.capture_array("main")
            now_iso = utc_now_iso()
            frame_buffer.update(frame, now_iso)

            person_present, motion_in_roi, confidence = detector.process(frame)
            current_state = (person_present, motion_in_roi)
            now_mono = time.monotonic()

            state_changed = last_sent_state is None or current_state != last_sent_state
            keepalive_due = (now_mono - last_post_mono) >= KEEPALIVE_INTERVAL_SEC

            if state_changed or keepalive_due:
                payload = {
                    "person_present": person_present,
                    "motion_in_roi": motion_in_roi,
                    "roi_id": ROI_ID,
                    "confidence": confidence,
                    "timestamp": now_iso,
                }
                poster.submit_latest(payload)
                last_sent_state = current_state
                last_post_mono = now_mono

            frame_interval = 1.0 / max(0.1, thermal_guard.poll())
            elapsed = time.monotonic() - loop_start
            sleep_for = frame_interval - elapsed
            if sleep_for > 0:
                stop_event.wait(sleep_for)

    finally:
        stop_event.set()
        http_server.shutdown()
        http_server.server_close()
        if picam2 is not None:
            try:
                picam2.stop()
                picam2.close()
            except Exception as exc:
                logger.warning("Eroare la închiderea picamera2: %s", exc)
        logger.info("edge-vision oprit curat.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
