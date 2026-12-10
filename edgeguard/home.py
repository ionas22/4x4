"""Panou Smart Home: termostat, limite de confort, vreme (Open-Meteo), istoric senzori și mementouri.

Totul rulează local pe hub. Singura dependență externă este prognoza meteo, descărcată doar
când uplink-ul (eth0/usb0) este online și păstrată în SQLite pentru afișare offline.
"""

from __future__ import annotations

import asyncio
from collections import deque
import datetime as dt
import math
import time
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from edgeguard.config import logger, utc_now_iso
from edgeguard.meds import MedicationService
from edgeguard.models import HomeSettingsIn
from edgeguard.rooms import RoomsController
from edgeguard.store import SQLiteStore

if TYPE_CHECKING:  # pragma: no cover
    from edgeguard.rules import EdgeGuardHub

SETTINGS_KEY = "home_settings"
WEATHER_CACHE_KEY = "weather_cache"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"

HISTORY_SAMPLE_SEC = 60
HISTORY_RETENTION_SEC = 14 * 24 * 3600
CONTROL_LOOP_SEC = 10.0
COMFORT_BREACH_GRACE_SEC = 120.0
COMFORT_ALERT_COOLDOWN_SEC = 30 * 60.0
VENTILATION_CHECK_INTERVAL_SEC = 10 * 60.0
VENTILATION_ALERT_COOLDOWN_SEC = 6 * 3600.0
NOCTURIA_LAST_CHECKED_KEY = "nocturia_last_checked_date"

# Coduri WMO (Open-Meteo) -> (descriere RO, cheie pictogramă folosită de frontend)
WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("Senin", "sun"),
    1: ("Predominant senin", "sun"),
    2: ("Parțial noros", "partly"),
    3: ("Înnorat", "cloud"),
    45: ("Ceață", "fog"),
    48: ("Ceață cu chiciură", "fog"),
    51: ("Burniță slabă", "drizzle"),
    53: ("Burniță", "drizzle"),
    55: ("Burniță densă", "drizzle"),
    56: ("Burniță înghețată", "drizzle"),
    57: ("Burniță înghețată", "drizzle"),
    61: ("Ploaie slabă", "rain"),
    63: ("Ploaie", "rain"),
    65: ("Ploaie torențială", "rain"),
    66: ("Ploaie înghețată", "rain"),
    67: ("Ploaie înghețată", "rain"),
    71: ("Ninsoare slabă", "snow"),
    73: ("Ninsoare", "snow"),
    75: ("Ninsoare abundentă", "snow"),
    77: ("Fulgi de zăpadă", "snow"),
    80: ("Averse slabe", "rain"),
    81: ("Averse", "rain"),
    82: ("Averse violente", "storm"),
    85: ("Averse de ninsoare", "snow"),
    86: ("Averse de ninsoare", "snow"),
    95: ("Furtună", "storm"),
    96: ("Furtună cu grindină", "storm"),
    99: ("Furtună cu grindină", "storm"),
}


def describe_wmo(code: Any) -> tuple[str, str]:
    try:
        return WMO_CODES.get(int(code), ("Necunoscut", "cloud"))
    except (TypeError, ValueError):
        return ("Necunoscut", "cloud")


def parse_hhmm(value: str) -> dt.time:
    hh, mm = value.split(":", 1)
    return dt.time(int(hh), int(mm))


def in_window(now: dt.time, start: dt.time, end: dt.time) -> bool:
    """Interval [start, end) care poate trece peste miezul nopții (ex. 22:30 → 06:30)."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def normalize_iso_utc(raw: str | None) -> str | None:
    """Acceptă ISO 8601 (cu sau fără fus) și întoarce formatul UTC folosit în DB (…Z)."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def normalize_open_meteo(raw: dict[str, Any], location_name: str) -> dict[str, Any]:
    """Transformă răspunsul Open-Meteo într-un format compact, stabil pentru frontend."""
    cur = raw.get("current") or {}
    desc, icon = describe_wmo(cur.get("weather_code"))
    current = {
        "time": cur.get("time"),
        "temp_c": cur.get("temperature_2m"),
        "feels_c": cur.get("apparent_temperature"),
        "hum_pct": cur.get("relative_humidity_2m"),
        "wind_kmh": cur.get("wind_speed_10m"),
        "code": cur.get("weather_code"),
        "is_day": bool(cur.get("is_day", 1)),
        "desc": desc,
        "icon": icon,
    }

    daily_raw = raw.get("daily") or {}
    daily: list[dict[str, Any]] = []
    for i, day in enumerate(daily_raw.get("time") or []):
        def pick(key: str) -> Any:
            values = daily_raw.get(key) or []
            return values[i] if i < len(values) else None

        d_desc, d_icon = describe_wmo(pick("weather_code"))
        daily.append(
            {
                "date": day,
                "code": pick("weather_code"),
                "desc": d_desc,
                "icon": d_icon,
                "max_c": pick("temperature_2m_max"),
                "min_c": pick("temperature_2m_min"),
                "precip_prob": pick("precipitation_probability_max"),
                "sunrise": pick("sunrise"),
                "sunset": pick("sunset"),
            }
        )

    hourly_raw = raw.get("hourly") or {}
    hourly: list[dict[str, Any]] = []
    cur_time = str(cur.get("time") or "")[:13]  # YYYY-MM-DDTHH
    started = False
    for i, ts in enumerate(hourly_raw.get("time") or []):
        if not started:
            if cur_time and str(ts)[:13] < cur_time:
                continue
            started = True
        h_codes = hourly_raw.get("weather_code") or []
        code = h_codes[i] if i < len(h_codes) else None
        h_desc, h_icon = describe_wmo(code)
        temps = hourly_raw.get("temperature_2m") or []
        probs = hourly_raw.get("precipitation_probability") or []
        hourly.append(
            {
                "time": ts,
                "temp_c": temps[i] if i < len(temps) else None,
                "precip_prob": probs[i] if i < len(probs) else None,
                "code": code,
                "desc": h_desc,
                "icon": h_icon,
            }
        )
        if len(hourly) >= 24:
            break

    return {
        "location": location_name,
        "timezone": raw.get("timezone"),
        "current": current,
        "daily": daily,
        "hourly": hourly,
        "fetched_at": utc_now_iso(),
    }


def evaluate_ventilation_deficit(
    samples: list[dict[str, Any]],
    outdoor_hum_pct: float | None = None,
) -> dict[str, Any] | None:
    """Mecanică #37: detectează stagnarea calității aerului (umiditate ridicată + MQ-2 crescător fără aerisire în 18h)."""
    if not samples:
        return None

    latest_ts = int(samples[-1]["ts"])
    recent_4h = [s for s in samples if int(s["ts"]) >= latest_ts - 4 * 3600]
    if not recent_4h:
        return None

    valid_recent = [
        s for s in recent_4h if s.get("hum_pct") is not None and s.get("gas_raw") is not None
    ]
    if len(valid_recent) < 60:
        return None
    if int(recent_4h[-1]["ts"]) - int(recent_4h[0]["ts"]) < 3 * 3600:
        return None

    hum_threshold = 76.0 if (outdoor_hum_pct is not None and outdoor_hum_pct >= 85.0) else 68.0

    # Condiția (a): cel puțin 80% din eșantioanele valide din ultimele 4h au umiditate peste prag
    above_count = sum(1 for s in valid_recent if float(s["hum_pct"]) > hum_threshold)
    if (above_count / len(valid_recent)) < 0.80:
        return None

    # Condiția (b): media gas_raw din ultima oră față de prima oră a ferestrei >= +8.0
    first_start_ts = int(recent_4h[0]["ts"])
    first_hour_gas = [
        float(s["gas_raw"]) for s in valid_recent if int(s["ts"]) <= first_start_ts + 3600
    ]
    last_hour_gas = [
        float(s["gas_raw"]) for s in valid_recent if int(s["ts"]) >= latest_ts - 3600
    ]
    if not first_hour_gas or not last_hour_gas:
        return None

    gas_delta = (sum(last_hour_gas) / len(last_hour_gas)) - (
        sum(first_hour_gas) / len(first_hour_gas)
    )
    if gas_delta < 8.0:
        return None

    # Condiția (c): lipsă semnătură de aerisire (scădere hum >= 8% sau temp >= 1.5°C în 30 min) pe ultimele 18h
    hum_max_win: deque[tuple[int, float]] = deque()
    temp_max_win: deque[tuple[int, float]] = deque()
    for sample in samples:
        curr_ts = int(sample["ts"])
        cutoff = curr_ts - 1800

        while hum_max_win and hum_max_win[0][0] < cutoff:
            hum_max_win.popleft()
        if sample.get("hum_pct") is not None:
            curr_hum = float(sample["hum_pct"])
            if hum_max_win and (hum_max_win[0][1] - curr_hum) >= 8.0:
                return None
            while hum_max_win and hum_max_win[-1][1] <= curr_hum:
                hum_max_win.pop()
            hum_max_win.append((curr_ts, curr_hum))

        while temp_max_win and temp_max_win[0][0] < cutoff:
            temp_max_win.popleft()
        if sample.get("temp_c") is not None:
            curr_temp = float(sample["temp_c"])
            if temp_max_win and (temp_max_win[0][1] - curr_temp) >= 1.5:
                return None
            while temp_max_win and temp_max_win[-1][1] <= curr_temp:
                temp_max_win.pop()
            temp_max_win.append((curr_ts, curr_temp))

    hum_avg = round(sum(float(s["hum_pct"]) for s in valid_recent) / len(valid_recent), 1)
    return {
        "hum_avg": hum_avg,
        "hum_threshold": hum_threshold,
        "gas_delta": round(gas_delta, 1),
        "outdoor_hum_pct": outdoor_hum_pct,
    }


def _count_pir_episodes(timestamps: list[int], gap_sec: int = 600) -> int:
    """Numără episoadele PIR distincte (două eșantioane cu diferență < gap_sec aparțin aceluiași episod)."""
    if not timestamps:
        return 0
    ordered = sorted(timestamps)
    episodes = 1
    prev_ts = ordered[0]
    for ts in ordered[1:]:
        if (ts - prev_ts) >= gap_sec:
            episodes += 1
        prev_ts = ts
    return episodes


def evaluate_nocturnal_fragmentation(
    samples: list[dict[str, Any]],
    tz: dt.tzinfo,
    target_date: dt.date,
) -> dict[str, Any] | None:
    """Mecanică #28: detectează fragmentarea nocturnă (episoade PIR între 00:00 și 05:30) față de baseline-ul anterior."""
    night_start = dt.time(0, 0)
    night_end = dt.time(5, 30)

    observed_nights: set[dt.date] = set()
    pir_by_date: dict[dt.date, list[int]] = {}
    for sample in samples:
        ts = int(sample["ts"])
        local_dt = dt.datetime.fromtimestamp(ts, tz=tz)
        if night_start <= local_dt.time() < night_end:
            day = local_dt.date()
            observed_nights.add(day)
            if sample.get("pir"):
                pir_by_date.setdefault(day, []).append(ts)

    episodes_count = _count_pir_episodes(pir_by_date.get(target_date, []))

    # Baseline strict din datele anterioare (d < target_date, maxim ultimele 14 nopți)
    baseline_dates = sorted(d for d in observed_nights if d < target_date)[-14:]
    baseline_counts = [_count_pir_episodes(pir_by_date.get(d, [])) for d in baseline_dates]
    baseline_nights = len(baseline_counts)
    baseline_mean = (sum(baseline_counts) / baseline_nights) if baseline_nights > 0 else 0.0

    if baseline_nights >= 5:
        variance = sum((c - baseline_mean) ** 2 for c in baseline_counts) / baseline_nights
        std = math.sqrt(variance)
        threshold = max(4.0, baseline_mean + 2.0 * std)
    else:
        threshold = 4.0

    if episodes_count < threshold:
        return None

    return {
        "date": target_date.isoformat(),
        "episodes_count": episodes_count,
        "baseline_nights": baseline_nights,
        "baseline_mean": round(baseline_mean, 2),
        "threshold": round(threshold, 2),
    }


class HomeController:
    """Logica panoului de ambianță; atașată la EdgeGuardHub ca `hub.home`."""

    def __init__(self, hub: "EdgeGuardHub", store: SQLiteStore) -> None:
        self.hub = hub
        self.store = store
        self.settings = HomeSettingsIn()
        self.weather: dict[str, Any] | None = None
        self.weather_error: str | None = None
        self.weather_last_attempt: str | None = None
        self.weather_refresh_event = asyncio.Event()

        self.thermo_demand: Literal["off", "idle", "heat", "cool"] = "off"
        self.thermo_demand_since: str = utc_now_iso()
        self.comfort_breach_since: dict[str, float] = {}
        self.comfort_last_fired: dict[str, float] = {}
        self.comfort_active: list[str] = []
        self._pir_seen_since_sample = False
        self._ventilation_last_fired_mono: float | None = None
        self.meds = MedicationService(self, store)
        self.rooms = RoomsController(self, store)

    # ------------------------------------------------------------------ setări
    async def load(self) -> None:
        raw = await self.store.kv_get(SETTINGS_KEY)
        if isinstance(raw, dict):
            try:
                self.settings = HomeSettingsIn.model_validate(raw)
            except ValueError as exc:
                logger.warning("Setări panou invalide în DB, se folosesc valorile implicite: %s", exc)
        cached = await self.store.kv_get(WEATHER_CACHE_KEY)
        if isinstance(cached, dict):
            self.weather = cached
        await self.rooms.load()
        self.evaluate_thermostat()

    def settings_dict(self) -> dict[str, Any]:
        return self.settings.model_dump()

    @staticmethod
    def validate_timezone(name: str) -> bool:
        try:
            ZoneInfo(name)
            return True
        except (ZoneInfoNotFoundError, ValueError):
            return False

    async def update_settings(self, new_settings: HomeSettingsIn) -> dict[str, Any]:
        old_weather = self.settings.weather
        self.settings = new_settings
        await self.store.kv_set(SETTINGS_KEY, new_settings.model_dump())
        if new_settings.weather != old_weather:
            if (
                new_settings.weather.latitude != old_weather.latitude
                or new_settings.weather.longitude != old_weather.longitude
            ):
                self.weather = None
            self.weather_refresh_event.set()
        self.evaluate_thermostat()
        await self.hub.broadcast_state()
        return self.settings_dict()

    # ------------------------------------------------------------- termostat
    def tz(self) -> dt.tzinfo:
        try:
            return ZoneInfo(self.settings.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return dt.timezone.utc

    def local_now(self) -> dt.datetime:
        return dt.datetime.now(self.tz())

    def schedule_state(self, now: dt.datetime | None = None) -> dict[str, Any]:
        sched = self.settings.thermostat.schedule
        now = now or self.local_now()
        start, end = parse_hhmm(sched.start), parse_hhmm(sched.end)
        eco_now = sched.enabled and in_window(now.time(), start, end)
        next_change: dt.datetime | None = None
        if sched.enabled and start != end:
            boundary = end if eco_now else start
            candidate = now.replace(hour=boundary.hour, minute=boundary.minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += dt.timedelta(days=1)
            next_change = candidate
        return {
            "period": "eco" if eco_now else "comfort",
            "next_change_local": next_change.strftime("%H:%M") if next_change else None,
            "minutes_to_change": (
                int((next_change - now).total_seconds() // 60) if next_change else None
            ),
        }

    def active_target(self, period: str) -> float:
        t = self.settings.thermostat
        return t.eco_target_c if period == "eco" else t.target_c

    def evaluate_thermostat(self) -> dict[str, Any]:
        t = self.settings.thermostat
        sched = self.schedule_state()
        target = self.active_target(sched["period"])
        temp = self.hub.sensors.get("temp_c")
        previous = self.thermo_demand

        if t.mode == "off":
            demand: Literal["off", "idle", "heat", "cool"] = "off"
        elif temp is None or self.hub.node_status == "offline":
            demand = "idle"
        else:
            demand = previous if previous in ("heat", "cool") else "idle"
            can_heat = t.mode in ("heat", "auto")
            can_cool = t.mode in ("cool", "auto")
            if demand == "heat" and (not can_heat or temp >= target):
                demand = "idle"
            if demand == "cool" and (not can_cool or temp <= target):
                demand = "idle"
            if demand == "idle":
                if can_heat and temp <= target - t.hysteresis_c:
                    demand = "heat"
                elif can_cool and temp >= target + t.hysteresis_c:
                    demand = "cool"

        if demand != previous:
            self.thermo_demand = demand
            self.thermo_demand_since = utc_now_iso()

        return {
            "mode": t.mode,
            "target_c": target,
            "comfort_target_c": t.target_c,
            "eco_target_c": t.eco_target_c,
            "hysteresis_c": t.hysteresis_c,
            "schedule": t.schedule.model_dump(),
            "period": sched["period"],
            "next_change_local": sched["next_change_local"],
            "minutes_to_change": sched["minutes_to_change"],
            "current_c": temp,
            "delta_c": round(temp - target, 1) if temp is not None else None,
            "demand": self.thermo_demand,
            "demand_since": self.thermo_demand_since,
            # Releul D6 este folosit pentru încuietoare; încă nu există un element de execuție termic.
            "actuator": None,
        }

    # --------------------------------------------------------------- confort
    def _comfort_checks(self) -> list[tuple[str, bool, str]]:
        c = self.settings.comfort
        temp = self.hub.sensors.get("temp_c")
        hum = self.hub.sensors.get("hum_pct")
        checks: list[tuple[str, bool, str]] = []
        if temp is not None:
            checks.append(
                ("comfort_temp_low", temp < c.temp_min_c,
                 f"Temperatură scăzută în cameră: {temp:.1f}°C (minim {c.temp_min_c:.1f}°C).")
            )
            checks.append(
                ("comfort_temp_high", temp > c.temp_max_c,
                 f"Temperatură ridicată în cameră: {temp:.1f}°C (maxim {c.temp_max_c:.1f}°C).")
            )
        if hum is not None:
            checks.append(
                ("comfort_hum_low", hum < c.hum_min_pct,
                 f"Aer prea uscat: umiditate {hum:.0f}% (minim {c.hum_min_pct:.0f}%).")
            )
            checks.append(
                ("comfort_hum_high", hum > c.hum_max_pct,
                 f"Umiditate ridicată: {hum:.0f}% (maxim {c.hum_max_pct:.0f}%).")
            )
        return checks

    async def check_comfort(self, now_mono: float | None = None) -> list[dict[str, Any]]:
        now_mono = time.monotonic() if now_mono is None else now_mono
        fired: list[dict[str, Any]] = []
        active: list[str] = []
        if self.hub.node_status == "offline":
            self.comfort_breach_since.clear()
            self.comfort_active = []
            return fired
        for rule, breached, message in self._comfort_checks():
            if not breached:
                self.comfort_breach_since.pop(rule, None)
                continue
            active.append(rule)
            since = self.comfort_breach_since.setdefault(rule, now_mono)
            if not self.settings.comfort.alerts_enabled:
                continue
            if now_mono - since < COMFORT_BREACH_GRACE_SEC:
                continue
            last = self.comfort_last_fired.get(rule)
            if last is not None and now_mono - last < COMFORT_ALERT_COOLDOWN_SEC:
                continue
            self.comfort_last_fired[rule] = now_mono
            fired.append(
                await self.store.insert_event(rule=rule, severity="warning", message=message)
            )
        self.comfort_active = active
        return fired

    # ------------------------------------------ analitică istoric (#37, #28)
    async def check_ventilation_deficit(
        self,
        now_wall: float | None = None,
        now_mono: float | None = None,
    ) -> list[dict[str, Any]]:
        """Mecanică #37: verifică deficitul de ventilație pe ultimele 18h cu cooldown 6h."""
        now_wall = time.time() if now_wall is None else now_wall
        now_mono = time.monotonic() if now_mono is None else now_mono
        if (
            self._ventilation_last_fired_mono is not None
            and (now_mono - self._ventilation_last_fired_mono) < VENTILATION_ALERT_COOLDOWN_SEC
        ):
            return []

        samples = await self.store.get_raw_history(int(now_wall - 18 * 3600), int(now_wall))
        outdoor_raw = (self.weather or {}).get("current", {}).get("hum_pct")
        outdoor_hum_pct = float(outdoor_raw) if outdoor_raw is not None else None

        result = evaluate_ventilation_deficit(samples, outdoor_hum_pct=outdoor_hum_pct)
        if result is None:
            return []

        self._ventilation_last_fired_mono = now_mono
        msg = (
            f"Aer stagnant / deficit de ventilație: umiditate medie {result['hum_avg']:.1f}% "
            f"(prag {result['hum_threshold']:.0f}%), creștere MQ-2 +{result['gas_delta']:.1f} "
            f"fără aerisire detectată în ultimele 18h."
        )
        ev = await self.store.insert_event(
            rule="ventilation_deficit",
            severity="warning",
            message=msg,
            details=result,
        )
        outbox_msg = (
            f"[EdgeGuard · {self.hub.active_profile.upper()} · WARNING] "
            f"ventilation_deficit: {msg}"
        )
        await self.store.enqueue_outbox(outbox_msg, None, priority=2)
        self.hub.outbox_wakeup_event.set()
        return [ev]

    async def check_nocturnal_fragmentation(
        self,
        now_local: dt.datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Mecanică #28: evaluează fragmentarea nocturnă (00:00–05:30) o singură dată pe zi după 06:00."""
        now_local = self.local_now() if now_local is None else now_local
        if now_local.hour < 6:
            return []

        target_date = now_local.date()
        target_iso = target_date.isoformat()
        if await self.store.kv_get(NOCTURIA_LAST_CHECKED_KEY) == target_iso:
            return []

        until_ts = int(now_local.timestamp())
        since_ts = until_ts - 15 * 24 * 3600
        samples = await self.store.get_raw_history(since_ts, until_ts)
        await self.store.kv_set(NOCTURIA_LAST_CHECKED_KEY, target_iso)

        tz_info = now_local.tzinfo or self.tz()
        result = evaluate_nocturnal_fragmentation(samples, tz_info, target_date)
        if result is None:
            return []

        msg = (
            f"Fragmentare nocturnă detectată ({result['date']}): "
            f"{result['episodes_count']} episoade PIR între 00:00–05:30 "
            f"(prag {result['threshold']:.1f}, medie anterioară {result['baseline_mean']:.1f} "
            f"pe {result['baseline_nights']} nopți)."
        )
        ev = await self.store.insert_event(
            rule="nocturnal_fragmentation",
            severity="warning",
            message=msg,
            details=result,
        )
        outbox_msg = (
            f"[EdgeGuard · {self.hub.active_profile.upper()} · WARNING] "
            f"nocturnal_fragmentation: {msg}"
        )
        await self.store.enqueue_outbox(outbox_msg, None, priority=2)
        self.hub.outbox_wakeup_event.set()
        return [ev]

    # ------------------------------------------------------------ mementouri
    async def fire_due_reminders(self) -> list[dict[str, Any]]:
        fired: list[dict[str, Any]] = []
        for note in await self.store.list_due_reminders(utc_now_iso()):
            await self.store.update_note(note["id"], {"reminded": True})
            fired.append(
                await self.store.insert_event(
                    rule="reminder",
                    severity="info",
                    message=f"Memento: {note['title']}",
                    details={"note_id": note["id"]},
                )
            )
        return fired

    # ---------------------------------------------------------------- vreme
    async def fetch_weather(self, client: httpx.AsyncClient) -> dict[str, Any]:
        w = self.settings.weather
        params = {
            "latitude": w.latitude,
            "longitude": w.longitude,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,"
            "wind_speed_10m,is_day",
            "hourly": "temperature_2m,weather_code,precipitation_probability",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,"
            "precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": 7,
            "wind_speed_unit": "kmh",
        }
        self.weather_last_attempt = utc_now_iso()
        resp = await client.get(OPEN_METEO_FORECAST_URL, params=params)
        resp.raise_for_status()
        data = normalize_open_meteo(resp.json(), w.location_name)
        self.weather = data
        self.weather_error = None
        await self.store.kv_set(WEATHER_CACHE_KEY, data)
        return data

    async def geocode(self, query: str) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
            resp = await client.get(
                OPEN_METEO_GEOCODE_URL,
                params={"name": query, "count": 6, "language": "ro", "format": "json"},
            )
            resp.raise_for_status()
            results = resp.json().get("results") or []
        return [
            {
                "name": r.get("name"),
                "admin": r.get("admin1"),
                "country": r.get("country"),
                "latitude": r.get("latitude"),
                "longitude": r.get("longitude"),
                "timezone": r.get("timezone"),
            }
            for r in results
            if r.get("latitude") is not None and r.get("longitude") is not None
        ]

    def weather_status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.weather.enabled,
            "location": self.settings.weather.location_name,
            "uplink_online": self.hub.uplink_online,
            "error": self.weather_error,
            "last_attempt": self.weather_last_attempt,
            "data": self.weather,
        }

    async def _meds_for_session(self) -> dict[str, Any] | None:
        if self.hub.access is None:
            return None
        scope, person_id = self.hub.access.meds_scope()
        if scope == "none":
            return None
        return await self.meds.today_view(person_id)

    # ---------------------------------------------------------- snapshot WS
    async def build_snapshot(self) -> dict[str, Any]:
        notes = await self.store.list_notes()
        now_iso = utc_now_iso()
        open_todos = [n for n in notes if n["kind"] == "todo" and not n["done"]]
        overdue = [n for n in open_todos if n["due_at"] and n["due_at"] <= now_iso]
        weather_compact = None
        if self.weather:
            weather_compact = {
                "location": self.weather.get("location"),
                "current": self.weather.get("current"),
                "daily": (self.weather.get("daily") or [])[:4],
                "fetched_at": self.weather.get("fetched_at"),
            }
        return {
            "room_name": self.settings.room_name,
            "timezone": self.settings.timezone,
            "local_time": self.local_now().strftime("%Y-%m-%dT%H:%M:%S"),
            "thermostat": self.evaluate_thermostat(),
            "comfort": {**self.settings.comfort.model_dump(), "active": list(self.comfort_active)},
            "weather": weather_compact,
            "weather_error": self.weather_error,
            "rooms": self.rooms.snapshot(),
            # Detaliile medicamentelor doar pentru vârstnic/admin; pe ecranul comun doar mementoul generic.
            "meds": await self._meds_for_session(),
            "meds_alert": await self.meds.alert_view(),
            "notes": {
                "open_todos": len(open_todos),
                "overdue": len(overdue),
                "done_todos": sum(1 for n in notes if n["kind"] == "todo" and n["done"]),
                "upcoming": open_todos[:5],
                "notes_count": sum(1 for n in notes if n["kind"] == "note"),
            },
        }

    # ---------------------------------------------------------------- bucle
    async def control_loop(self, stop_event: asyncio.Event) -> None:
        last_sample = 0.0
        last_prune = 0.0
        last_vent_check: float | None = None
        while not stop_event.is_set():
            try:
                if self.hub.sensors.get("pir"):
                    self._pir_seen_since_sample = True
                expired = bool(self.hub.access and self.hub.access.kiosk.expire_if_needed())
                if self.hub.devices is not None:
                    expired = self.hub.devices.expire_all() or expired
                # Indicatorul „camera e privită" dispare după 15s fără cereri
                viewers = self.hub.active_camera_viewers()
                if viewers != getattr(self, "_last_viewers", []):
                    self._last_viewers = viewers
                    expired = True
                before = self.thermo_demand
                self.evaluate_thermostat()
                fired = await self.check_comfort()
                fired += await self.fire_due_reminders()
                fired += await self.meds.tick()

                now_mono = time.monotonic()
                now_wall = time.time()
                if now_wall - last_sample >= HISTORY_SAMPLE_SEC:
                    last_sample = now_wall
                    if self.hub.node_status != "offline" and self.hub.has_received_telemetry:
                        s = self.hub.sensors
                        await self.store.insert_history_sample(
                            ts=int(now_wall // HISTORY_SAMPLE_SEC * HISTORY_SAMPLE_SEC),
                            temp_c=s.get("temp_c"),
                            hum_pct=s.get("hum_pct"),
                            gas_raw=s.get("gas_raw"),
                            pir=self._pir_seen_since_sample or bool(s.get("pir")),
                        )
                        self._pir_seen_since_sample = False
                if now_wall - last_prune >= 3600:
                    last_prune = now_wall
                    await self.store.prune_history(int(now_wall - HISTORY_RETENTION_SEC))

                if (
                    last_vent_check is None
                    or (now_mono - last_vent_check) >= VENTILATION_CHECK_INTERVAL_SEC
                ):
                    last_vent_check = now_mono
                    fired += await self.check_ventilation_deficit(
                        now_wall=now_wall, now_mono=now_mono
                    )

                now_local = self.local_now()
                if now_local.hour >= 6:
                    fired += await self.check_nocturnal_fragmentation(now_local=now_local)

                if fired or expired or before != self.thermo_demand:
                    await self.hub.broadcast_state()
            except Exception as exc:  # pragma: no cover - bucla nu trebuie să moară
                logger.exception("Eroare în bucla panoului smart home: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=CONTROL_LOOP_SEC)
            except asyncio.TimeoutError:
                pass

    async def weather_loop(self, stop_event: asyncio.Event) -> None:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            while not stop_event.is_set():
                wait_sec = float(self.settings.weather.refresh_min * 60)
                if self.settings.weather.enabled:
                    if self.hub.uplink_online:
                        try:
                            await self.fetch_weather(client)
                            await self.hub.broadcast_state()
                        except Exception as exc:
                            self.weather_error = f"Prognoza nu a putut fi descărcată: {exc}"
                            logger.warning(self.weather_error)
                            wait_sec = 120.0
                    else:
                        self.weather_error = "Fără conexiune la internet (uplink offline)."
                        wait_sec = 60.0
                self.weather_refresh_event.clear()
                stop_task = asyncio.create_task(stop_event.wait())
                refresh_task = asyncio.create_task(self.weather_refresh_event.wait())
                done, pending = await asyncio.wait(
                    {stop_task, refresh_task}, timeout=wait_sec, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
