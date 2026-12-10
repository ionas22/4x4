"""Configurație, variabile de mediu, constante și helper-e de securitate EdgeGuard."""

from __future__ import annotations

import datetime as dt
import hmac
import ipaddress
import logging
import os
from pathlib import Path

# =============================================================================
# Logging & Configuration
# =============================================================================

logging.basicConfig(
    level=os.environ.get("EDGE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("edgeguard.hub")

# Rădăcina proiectului (/opt/edge_guard în producție sau rădăcina repo-ului)
BASE_DIR = Path(__file__).resolve().parent.parent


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

PROFILES_PATH = Path(os.environ.get("EDGE_PROFILES_PATH", str(BASE_DIR / "profiles.json")))

SSD_MOUNT_POINT = Path(os.environ.get("EDGE_SSD_MOUNT", "/mnt/ssd"))
SSD_DB_PATH = SSD_MOUNT_POINT / "events.db"
FALLBACK_DB_PATH = Path(os.environ.get("EDGE_FALLBACK_DB", "/var/lib/edge_guard/events.db"))
RUNTIME_STATE_PATH = Path(
    os.environ.get("EDGE_STATE_PATH", "/var/lib/edge_guard/runtime_state.json")
)
LOCAL_FALLBACK_STATE_PATH = BASE_DIR / "runtime_state.json"
IP_FORWARD_PROC_PATH = Path(
    os.environ.get("EDGE_IP_FORWARD_PATH", "/proc/sys/net/ipv4/ip_forward")
)

SNAPSHOT_ENDPOINT = os.environ.get("EDGE_SNAPSHOT_URL", "http://127.0.0.1:8001/snapshot")
VISION_LATEST_FRAME_ENDPOINT = os.environ.get(
    "EDGE_VISION_FRAME_URL", "http://127.0.0.1:8001/latest.jpg"
)
ALLOWED_SNAPSHOT_DIRS = (
    (SSD_MOUNT_POINT / "snapshots").resolve(),
    Path("/var/lib/edge_guard/snapshots").resolve(),
    Path("/opt/edge_guard/snapshots").resolve(),
    Path("/tmp/edge_guard_snapshots").resolve(),
)

AP_NETWORK = ipaddress.ip_network("192.168.4.0/24")
LOOPBACK_IPS = frozenset({"127.0.0.1", "::1"})

CONTROL_EXACT_PATHS = frozenset(
    {
        "/",
        "/ws",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/acknowledge",
        "/api/profile",
        "/api/demo_mode",
        "/api/policy",
        "/api/calibrate_mq",
        "/api/relay",
        "/api/rfid/add",
        "/api/rfid/delete",
        "/api/vision/frame",
        "/api/vision/snapshot",
    }
)

# Prefixe accesibile exclusiv din localhost (panoul Smart Home și resursele lui statice)
CONTROL_PREFIX_PATHS: tuple[str, ...] = (
    "/api/home/",
    "/api/notes",
    "/api/access",
    "/api/persons",
    "/api/meds",
    "/api/devices",
    "/api/device/",
    "/api/sos",
    "/app",
)

# Aplicația pentru telefon (HTTP pe rețeaua de acasă, fără certificat; doar telefoane asociate prin QR).
# Oprită = comportamentul vechi: rutele panoului acceptă exclusiv localhost.
MOBILE_ENABLED = os.environ.get("EDGE_MOBILE_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
DEVICE_COOKIE = "eg_device"
# Rețeaua izolată a Arduino-ului (AP wlan0) nu are acces la aplicația de telefon.
AP_SUBNET_PREFIX = "192.168.4."

# Profil unic de reguli (panoul nu mai expune Senior/Copil/Îngrijitor). Gol = profilul rămâne cel salvat.
FIXED_PROFILE = os.environ.get("EDGE_FIXED_PROFILE", "senior").strip()

# Frontend-ul multi-pagină al panoului Smart Home (servit la /app/)
FRONTEND_DIR = Path(os.environ.get("EDGE_FRONTEND_DIR", str(BASE_DIR / "frontend")))

# Valori implicite de rezervă (suprascrise automat din profiles.json)
WATCHDOG_NORMAL_SEC = 25.0
WATCHDOG_DEMO_SEC = 12.0
GAS_HYSTERESIS_DELTA = 40
RFID_DEBOUNCE_SEC = 3.0
AP_CLIENT_WINDOW_SEC = 60.0
NET_PROBE_HOST = "1.1.1.1"
NET_PROBE_PORT = 443
NET_PROBE_INTERVAL_SEC = 3.0
NET_PROBE_TIMEOUT_SEC = 1.5
OUTBOX_MAX_RETRIES = 5
OUTBOX_RETRY_BACKOFF_SEC = 30.0
OUTBOX_MAX_BACKOFF_SEC = 900.0

EDGE_API_KEY = os.environ.get("EDGE_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _normalize_client_ip(host: str | None) -> str | None:
    if not host:
        return None
    try:
        addr = ipaddress.ip_address(host)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(addr)
    except ValueError:
        return None


def is_loopback_ip(host: str | None) -> bool:
    norm = _normalize_client_ip(host)
    return norm in LOOPBACK_IPS if norm else False


def is_telemetry_ip_allowed(host: str | None) -> bool:
    norm = _normalize_client_ip(host)
    if not norm:
        return False
    if norm == "127.0.0.1":
        return True
    try:
        addr = ipaddress.ip_address(norm)
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and addr in AP_NETWORK


def is_ap_client_ip(host: str | None) -> str | None:
    """Returnează IPv4 normalizat dacă aparține subrețelei AP 192.168.4.0/24, altfel None."""
    norm = _normalize_client_ip(host)
    if not norm:
        return None
    try:
        addr = ipaddress.ip_address(norm)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv4Address) and addr in AP_NETWORK:
        return norm
    return None


def check_wlan0_isolated() -> bool | None:
    """Verifică efectiv /proc/sys/net/ipv4/ip_forward == 0; întoarce None dacă nu se poate citi."""
    try:
        raw = IP_FORWARD_PROC_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if raw == "0":
        return True
    if raw == "1":
        return False
    return None


def verify_api_key(provided: str | None) -> bool:
    if not EDGE_API_KEY or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), EDGE_API_KEY.encode("utf-8"))


def is_safe_snapshot_path(raw_path: str | None) -> Path | None:
    """Validează că snapshot_path rămâne strict în directoarele permise."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    try:
        resolved = Path(raw_path).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return None
    for allowed_dir in ALLOWED_SNAPSHOT_DIRS:
        try:
            if resolved.is_relative_to(allowed_dir):
                return resolved
        except ValueError:
            continue
    return None
