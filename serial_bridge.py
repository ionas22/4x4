#!/usr/bin/env python3
"""
EdgeGuard Phase 5 — Plan B USB Serial Bridge (serial_bridge.py)

Citeste linii JSON de telemetrie de pe /dev/ttyACM0 (115200 baud) de la
Arduino Mega 2560 (compilat cu #define USE_SERIAL_FALLBACK true), face
POST http://127.0.0.1:8000/api/telemetry cu X-API-Key din .env si trimite
inapoi pe Serial comanda RELAY:1\n sau RELAY:0\n conform campului `relay`
din raspunsul HTTP 200.

Include reconectare automata la deconectarea/reconectarea cablului USB.
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import math
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

try:
    import serial  # type: ignore
    from serial import SerialException  # type: ignore
except ImportError:
    serial = None  # type: ignore[assignment]

    class SerialException(OSError):  # type: ignore[no-redef]
        """Fallback local pentru mediile fara pyserial (ex. teste unitare fara hardware)."""

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None  # Fallback automat pe urllib.request (stdlib)


DEFAULT_PORT = "/dev/ttyACM0"
DEFAULT_BAUD = 115200
DEFAULT_HUB_URL = "http://127.0.0.1:8000/api/telemetry"
RECONNECT_DELAY_SEC = 1.5
HTTP_CONNECT_TIMEOUT_SEC = 1.5
HTTP_READ_TIMEOUT_SEC = 2.5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [SERIAL-BRIDGE] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("edgeguard.serial_bridge")

_stop_requested = False


def _handle_signal(signum: int, _frame: Any) -> None:
    global _stop_requested
    logger.info("Semnal %s primit — oprire curata serial_bridge...", signum)
    _stop_requested = True


def _parse_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key:
                values[key] = val
    except OSError as exc:
        logger.warning("Nu pot citi %s: %s", env_path, exc)
    return values


def resolve_bridge_config(
    env: Optional[Mapping[str, str]] = None,
    explicit_env_file: Optional[str] = None,
) -> tuple[str, int, str]:
    """Rezolva (port, baud, telemetry_url) preferand EDGE_* cu fallback la numele legacy."""
    source: dict[str, str] = {}

    candidates: list[Path] = []
    if explicit_env_file:
        candidates.append(Path(explicit_env_file))
    candidates.extend(
        [
            Path("/opt/edge_guard/.env"),
            Path(__file__).resolve().parent / ".env",
            Path.cwd() / ".env",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            source.update(_parse_env_file(candidate))
            break

    active_env = os.environ if env is None else env
    source.update({k: v for k, v in active_env.items() if v is not None})

    port = (
        source.get("EDGE_SERIAL_PORT", "").strip()
        or source.get("SERIAL_PORT", "").strip()
        or DEFAULT_PORT
    )

    raw_baud = (
        source.get("EDGE_SERIAL_BAUD", "").strip()
        or source.get("SERIAL_BAUD", "").strip()
        or str(DEFAULT_BAUD)
    )
    try:
        baud = int(raw_baud)
    except ValueError:
        logger.warning("Valoare baud invalida '%s'; folosesc implicit %d.", raw_baud, DEFAULT_BAUD)
        baud = DEFAULT_BAUD

    hub_url = (
        source.get("EDGE_TELEMETRY_URL", "").strip()
        or source.get("HUB_TELEMETRY_URL", "").strip()
        or DEFAULT_HUB_URL
    )
    return port, baud, hub_url


def load_edge_api_key(explicit_env: Optional[str] = None) -> str:
    """Incarca EDGE_API_KEY din mediul curent sau din /opt/edge_guard/.env / ./.env."""
    env_val = os.environ.get("EDGE_API_KEY", "").strip()
    if env_val:
        return env_val

    candidates: list[Path] = []
    if explicit_env:
        candidates.append(Path(explicit_env))
    candidates.extend(
        [
            Path("/opt/edge_guard/.env"),
            Path(__file__).resolve().parent / ".env",
            Path.cwd() / ".env",
        ]
    )

    for candidate in candidates:
        parsed = _parse_env_file(candidate)
        key = parsed.get("EDGE_API_KEY", "").strip()
        if key:
            logger.info("EDGE_API_KEY incarcat din %s", candidate)
            return key

    return ""


class TelemetryForwarder:
    """Client HTTP sincron pentru POST /api/telemetry cu X-API-Key."""

    def __init__(self, url: str, api_key: str) -> None:
        self.url = url
        self.headers = {
            "Content-Type": "application/json",
            "X-API-Key": api_key,
        }
        self._client = None
        if httpx is not None:
            self._client = httpx.Client(
                timeout=httpx.Timeout(
                    connect=HTTP_CONNECT_TIMEOUT_SEC,
                    read=HTTP_READ_TIMEOUT_SEC,
                    write=HTTP_CONNECT_TIMEOUT_SEC,
                    pool=HTTP_CONNECT_TIMEOUT_SEC,
                )
            )

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass

    def post(self, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        t0 = time.monotonic()

        if self._client is not None:
            try:
                resp = self._client.post(self.url, content=body_bytes, headers=self.headers)
                rtt_ms = int((time.monotonic() - t0) * 1000)
                if resp.status_code != 200:
                    logger.warning(
                        "HTTP %d de la %s (RTT=%dms): %s",
                        resp.status_code,
                        self.url,
                        rtt_ms,
                        resp.text[:200],
                    )
                    return None
                data = resp.json()
                if isinstance(data, dict):
                    logger.info(
                        "HTTP 200 OK | RTT=%dms | gas=%s pir=%s rfid=%s -> alarm=%s relay=%s",
                        rtt_ms,
                        payload.get("gas_raw"),
                        payload.get("pir"),
                        payload.get("rfid_uid"),
                        data.get("alarm"),
                        data.get("relay"),
                    )
                    return data
                return None
            except Exception as exc:
                logger.warning("Eroare POST %s: %s", self.url, exc)
                return None

        # Fallback stdlib urllib.request (daca httpx nu este instalat)
        req = urllib.request.Request(
            self.url,
            data=body_bytes,
            headers=self.headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_READ_TIMEOUT_SEC) as resp:
                rtt_ms = int((time.monotonic() - t0) * 1000)
                if resp.status != 200:
                    logger.warning("HTTP %d de la %s (RTT=%dms)", resp.status, self.url, rtt_ms)
                    return None
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw)
                if isinstance(data, dict):
                    logger.info(
                        "HTTP 200 OK | RTT=%dms | gas=%s pir=%s rfid=%s -> alarm=%s relay=%s",
                        rtt_ms,
                        payload.get("gas_raw"),
                        payload.get("pir"),
                        payload.get("rfid_uid"),
                        data.get("alarm"),
                        data.get("relay"),
                    )
                    return data
                return None
        except urllib.error.HTTPError as exc:
            logger.warning("HTTPError %d de la %s: %s", exc.code, self.url, exc.reason)
            return None
        except Exception as exc:
            logger.warning("Eroare POST %s: %s", self.url, exc)
            return None


@dataclass
class SerialBridgeState:
    """Păstrează starea ultimei comenzi de releu a Hub-ului pentru anti-clobbering."""

    last_hub_relay: Optional[bool] = None


def resolve_serial_port(preferred_port: str) -> Optional[str]:
    """Returnează preferred_port dacă există, altfel primul /dev/ttyACM* sau /dev/ttyUSB* disponibil."""
    if preferred_port and os.path.exists(preferred_port):
        return preferred_port
    candidates = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
    return candidates[0] if candidates else None


def _to_optional_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def normalize_serial_payload(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], Literal["legacy_usb", "node_mega"]]:
    """Auto-detectează formatul JSON de pe Serial și traduce protocolul firmware-ului testat fizic."""
    if "gas" in payload and "gas_raw" not in payload:
        try:
            gas_val = int(round(float(payload.get("gas", 0))))
        except (TypeError, ValueError):
            gas_val = 0
        gas_val = max(0, min(1023, gas_val))

        raw_rfid = payload.get("rfid")
        rfid_uid: Optional[str] = None
        if isinstance(raw_rfid, str):
            cleaned_rfid = raw_rfid.strip().upper()
            if cleaned_rfid:
                rfid_uid = cleaned_rfid

        translated: dict[str, Any] = {
            "gas_raw": gas_val,
            "mq_warming_up": bool(payload.get("warmup", False)),
            "pir": bool(payload.get("motion", 0)),
            "rfid_uid": rfid_uid,
            "temp_c": _to_optional_float(payload.get("temp")),
            "hum_pct": _to_optional_float(payload.get("hum")),
            "hw_relay": (
                bool(payload["relay"])
                if "relay" in payload and payload["relay"] is not None
                else None
            ),
            "hw_gas_alarm": (
                bool(payload["gas_alarm"])
                if "gas_alarm" in payload and payload["gas_alarm"] is not None
                else None
            ),
        }
        return translated, "legacy_usb"

    return payload, "node_mega"


def _open_serial_port(port: str, baud: int) -> Any:
    if serial is None:
        raise RuntimeError(
            "Lipseste pachetul pyserial. Instaleaza-l cu: /opt/edge_guard/venv/bin/pip install pyserial"
        )
    ser = serial.Serial(
        port=port,
        baudrate=baud,
        timeout=1.0,
        write_timeout=1.0,
    )
    # Permite stabilizarea scurta dupa reset-ul DTR al Arduino Mega 2560
    time.sleep(0.25)
    ser.reset_input_buffer()
    return ser


def process_serial_line(
    raw_line: bytes,
    forwarder: TelemetryForwarder,
    state: Optional[SerialBridgeState] = None,
) -> Optional[bytes]:
    """Parseaza o linie primita pe Serial, traduce protocolul, trimite la Hub si intoarce comanda Serial."""
    if not raw_line:
        return None

    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line:
        return None

    # Liniile de diagnostic din Arduino incep cu '#'
    if line.startswith("#"):
        # Diagnosticul RC522/RFID și erorile sunt vizibile în jurnal (restul doar la debug)
        if any(key in line for key in ("RC522", "RFID", "EROARE")):
            logger.info("MEGA: %s", line)
        else:
            logger.debug("MEGA: %s", line)
        return None

    if not line.startswith("{"):
        logger.debug("Linie non-JSON ignorata: %s", line[:120])
        return None

    try:
        payload = json.loads(line)
    except json.JSONDecodeError as exc:
        logger.warning("JSON invalid pe Serial (%s): %s", exc, line[:140])
        return None

    if not isinstance(payload, dict):
        logger.warning("Payload JSON nu este obiect: %s", line[:140])
        return None

    normalized, protocol = normalize_serial_payload(payload)
    response = forwarder.post(normalized)
    if response is None:
        return None

    if protocol == "node_mega":
        return b"RELAY:1\n" if bool(response.get("relay")) else b"RELAY:0\n"

    # Protocol firmware fizic neatins (anti-clobbering pentru timerele UNLOCK:ms / HOLD_OPEN)
    relay_cmd_raw = response.get("relay_cmd")
    current_relay = bool(response.get("relay"))
    prev_relay = state.last_hub_relay if state is not None else None
    if state is not None:
        state.last_hub_relay = current_relay

    if isinstance(relay_cmd_raw, str) and relay_cmd_raw.strip():
        clean_cmd = relay_cmd_raw.strip().splitlines()[0]
        return f"{clean_cmd}\n".encode("utf-8")

    if prev_relay is None:
        return b"RELAY_ON\n" if current_relay else None

    if current_relay != prev_relay:
        return b"RELAY_ON\n" if current_relay else b"RELAY_OFF\n"

    return None


def run_bridge(port: str, baud: int, hub_url: str, api_key: str) -> int:
    if serial is None:
        logger.error(
            "Lipseste pachetul pyserial. Instaleaza-l in venv cu: "
            "/opt/edge_guard/venv/bin/pip install pyserial"
        )
        return 1

    forwarder = TelemetryForwarder(hub_url, api_key)
    bridge_state = SerialBridgeState()
    waiting_logged = False

    try:
        while not _stop_requested:
            active_port = resolve_serial_port(port)
            if active_port is None:
                if not waiting_logged:
                    logger.warning(
                        "Portul %s (si /dev/ttyACM*, /dev/ttyUSB*) nu este prezent. Astept conectarea cablului USB...",
                        port,
                    )
                    waiting_logged = True
                time.sleep(RECONNECT_DELAY_SEC)
                continue

            ser: Optional[Any] = None
            try:
                ser = _open_serial_port(active_port, baud)
                waiting_logged = False
                logger.info("Conectat la %s @ %d baud -> %s", active_port, baud, hub_url)

                while not _stop_requested:
                    # Detecteaza rapid scoaterea cablului USB chiar daca readline() face timeout
                    if not os.path.exists(active_port):
                        raise SerialException(f"Dispozitivul {active_port} a disparut (cablu deconectat).")

                    raw_line = ser.readline()
                    relay_cmd = process_serial_line(raw_line, forwarder, bridge_state)
                    if relay_cmd is not None:
                        ser.write(relay_cmd)
                        ser.flush()

            except (SerialException, OSError) as exc:
                if not _stop_requested:
                    logger.warning(
                        "Conexiune Serial intrerupta pe %s (%s). Reconectare in %.1fs...",
                        active_port,
                        exc,
                        RECONNECT_DELAY_SEC,
                    )
            finally:
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass

            if not _stop_requested:
                time.sleep(RECONNECT_DELAY_SEC)
    finally:
        forwarder.close()

    logger.info("serial_bridge oprit.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="EdgeGuard Plan B USB Serial Bridge (/dev/ttyACM0 -> /api/telemetry)"
    )
    parser.add_argument(
        "--port",
        default=None,
        help=f"Portul serial Arduino Mega (env: EDGE_SERIAL_PORT / SERIAL_PORT, default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=None,
        help=f"Viteza seriala baud (env: EDGE_SERIAL_BAUD / SERIAL_BAUD, default: {DEFAULT_BAUD})",
    )
    parser.add_argument(
        "--hub-url",
        default=None,
        help=f"Endpoint POST telemetrie hub (env: EDGE_TELEMETRY_URL / HUB_TELEMETRY_URL, default: {DEFAULT_HUB_URL})",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Cale explicita catre fisierul .env (default: /opt/edge_guard/.env sau ./.env)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Afiseaza si mesajele de diagnostic # [MEGA] de pe Serial",
    )
    args = parser.parse_args(argv)

    if args.debug:
        logger.setLevel(logging.DEBUG)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    env_port, env_baud, env_hub_url = resolve_bridge_config(explicit_env_file=args.env_file)
    port = args.port if args.port is not None else env_port
    baud = args.baud if args.baud is not None else env_baud
    hub_url = args.hub_url if args.hub_url is not None else env_hub_url

    api_key = load_edge_api_key(args.env_file)
    if not api_key or api_key.startswith("replace_with_"):
        logger.error(
            "EDGE_API_KEY lipseste sau are valoare placeholder! "
            "Seteaza EDGE_API_KEY in /opt/edge_guard/.env (sau in variabila de mediu)."
        )
        return 2

    return run_bridge(port, baud, hub_url, api_key)


if __name__ == "__main__":
    sys.exit(main())
