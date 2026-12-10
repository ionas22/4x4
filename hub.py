#!/usr/bin/env python3
"""EdgeGuard Core Hub — Punct de intrare compatibil (`uvicorn hub:app`).

Implementarea completă este modularizată în pachetul `edgeguard/`:
- `edgeguard/config.py`: variabile de mediu, constante, `load_env_file()`, helper-e securitate
- `edgeguard/models.py`: modele Pydantic stricte (contract Faza 1)
- `edgeguard/store.py`: `SQLiteStore` (WAL, fallback automat SD, `events` + `alert_outbox`)
- `edgeguard/rules.py`: `EdgeGuardHub` (motor reguli, CareLedger RFID, acknowledge, calibrare MQ)
- `edgeguard/workers.py`: watchdog + inactivitate, Active Net Probe și worker Telegram outbox
- `edgeguard/api.py`: aplicația FastAPI `app`, middleware IP + `X-API-Key` și rutele HTTP/WS
"""

from __future__ import annotations

import os
import sys
import time

# Dacă hub.py este re-importat proaspăt după `sys.modules.pop("hub")` (ex. în fixture-urile pytest
# cu variabile de mediu noi), reîncărcăm curat și submodulele `edgeguard.*`.
if any(m == "edgeguard" or m.startswith("edgeguard.") for m in sys.modules):
    for _mod_name in [
        m for m in list(sys.modules) if m == "edgeguard" or m.startswith("edgeguard.")
    ]:
        sys.modules.pop(_mod_name, None)

from edgeguard.api import app, hub, lifespan, stop_bg_event, store  # noqa: E402
from edgeguard.config import (  # noqa: E402
    ALLOWED_SNAPSHOT_DIRS,
    AP_CLIENT_WINDOW_SEC,
    AP_NETWORK,
    BASE_DIR,
    CONTROL_EXACT_PATHS,
    EDGE_API_KEY,
    FALLBACK_DB_PATH,
    GAS_HYSTERESIS_DELTA,
    IP_FORWARD_PROC_PATH,
    LOCAL_FALLBACK_STATE_PATH,
    LOOPBACK_IPS,
    NET_PROBE_HOST,
    NET_PROBE_INTERVAL_SEC,
    NET_PROBE_PORT,
    NET_PROBE_TIMEOUT_SEC,
    OUTBOX_MAX_BACKOFF_SEC,
    OUTBOX_MAX_RETRIES,
    OUTBOX_RETRY_BACKOFF_SEC,
    PROFILES_PATH,
    RFID_DEBOUNCE_SEC,
    RUNTIME_STATE_PATH,
    SNAPSHOT_ENDPOINT,
    SSD_DB_PATH,
    SSD_MOUNT_POINT,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    VISION_LATEST_FRAME_ENDPOINT,
    WATCHDOG_DEMO_SEC,
    WATCHDOG_NORMAL_SEC,
    check_wlan0_isolated,
    is_ap_client_ip,
    is_loopback_ip,
    is_safe_snapshot_path,
    is_telemetry_ip_allowed,
    load_env_file,
    logger,
    utc_now_iso,
    verify_api_key,
)
from edgeguard.models import (  # noqa: E402
    CalibrateMqIn,
    DemoModeUpdateIn,
    PolicyUpdateIn,
    ProfileUpdateIn,
    RelayControlIn,
    RfidCardAddIn,
    RfidCardDeleteIn,
    TelemetryIn,
    TelemetryOut,
    VisionIn,
    VisionOut,
)
from edgeguard.rules import EdgeGuardHub  # noqa: E402
from edgeguard.store import SQLiteStore  # noqa: E402

__all__ = [
    "app",
    "hub",
    "store",
    "stop_bg_event",
    "lifespan",
    "EdgeGuardHub",
    "SQLiteStore",
    "TelemetryIn",
    "TelemetryOut",
    "VisionIn",
    "VisionOut",
    "ProfileUpdateIn",
    "DemoModeUpdateIn",
    "PolicyUpdateIn",
    "CalibrateMqIn",
    "RelayControlIn",
    "RfidCardAddIn",
    "RfidCardDeleteIn",
    "load_env_file",
    "is_safe_snapshot_path",
    "is_loopback_ip",
    "is_telemetry_ip_allowed",
    "is_ap_client_ip",
    "check_wlan0_isolated",
    "verify_api_key",
    "utc_now_iso",
    "logger",
    "time",
    "BASE_DIR",
    "PROFILES_PATH",
    "SSD_MOUNT_POINT",
    "SSD_DB_PATH",
    "FALLBACK_DB_PATH",
    "RUNTIME_STATE_PATH",
    "LOCAL_FALLBACK_STATE_PATH",
    "IP_FORWARD_PROC_PATH",
    "SNAPSHOT_ENDPOINT",
    "VISION_LATEST_FRAME_ENDPOINT",
    "ALLOWED_SNAPSHOT_DIRS",
    "AP_NETWORK",
    "LOOPBACK_IPS",
    "CONTROL_EXACT_PATHS",
    "WATCHDOG_NORMAL_SEC",
    "WATCHDOG_DEMO_SEC",
    "GAS_HYSTERESIS_DELTA",
    "RFID_DEBOUNCE_SEC",
    "AP_CLIENT_WINDOW_SEC",
    "NET_PROBE_HOST",
    "NET_PROBE_PORT",
    "NET_PROBE_INTERVAL_SEC",
    "NET_PROBE_TIMEOUT_SEC",
    "OUTBOX_MAX_RETRIES",
    "OUTBOX_RETRY_BACKOFF_SEC",
    "OUTBOX_MAX_BACKOFF_SEC",
    "EDGE_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
]


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("EDGE_HOST", "0.0.0.0")
    port = int(os.environ.get("EDGE_PORT", "8000"))
    uvicorn.run("hub:app", host=host, port=port, reload=False)
