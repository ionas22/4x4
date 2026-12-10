"""Modele Pydantic stricte pentru contractul HTTP API EdgeGuard (Faza 1)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TelemetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gas_raw: int = Field(..., ge=0, le=1023)
    mq_warming_up: bool
    pir: bool
    rfid_uid: str | None = Field(default=None, pattern=r"^[0-9A-Fa-f]{8,14}$")
    temp_c: float | None = Field(default=None, ge=-20.0, le=80.0)
    hum_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    hw_relay: bool | None = None
    hw_gas_alarm: bool | None = None


class TelemetryOut(BaseModel):
    ok: Literal[True] = True
    alarm: bool
    relay: bool
    relay_cmd: str | None = None


class VisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person_present: bool
    motion_in_roi: bool
    roi_id: str = Field(..., min_length=1, max_length=64)
    confidence: float = Field(..., ge=0.0, le=1.0)
    timestamp: str = Field(..., min_length=10, max_length=64)


class VisionOut(BaseModel):
    ok: Literal[True] = True
    alarm: bool
    relay: bool
    received_at: str


class ProfileUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: Literal["senior", "child", "caregiver"]


class DemoModeUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    demo_mode: bool


class PolicyUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alert_media_policy: Literal["metadata_only", "snapshot_on_critical"] | None = None
    telegram_enabled: bool | None = None


class CalibrateMqIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class RelayControlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["UNLOCK", "HOLD_OPEN", "LOCK"]
    duration_ms: int = Field(default=10000, ge=1000, le=60000)


class RfidCardAddIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uid: str = Field(..., pattern=r"^[0-9A-Fa-f]{8,14}$")
    label: str = Field(..., min_length=1, max_length=64)
    role: Literal["parent", "caregiver", "senior"]


class RfidCardDeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uid: str = Field(..., pattern=r"^[0-9A-Fa-f]{8,14}$")


# =============================================================================
# Panou Smart Home: termostat, confort, vreme, notițe
# =============================================================================

_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class ThermostatScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    start: str = Field(default="22:30", pattern=_HHMM)
    end: str = Field(default="06:30", pattern=_HHMM)


class ThermostatSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "heat", "cool", "auto"] = "heat"
    target_c: float = Field(default=21.5, ge=5.0, le=35.0)
    eco_target_c: float = Field(default=18.5, ge=5.0, le=35.0)
    hysteresis_c: float = Field(default=0.5, ge=0.1, le=3.0)
    schedule: ThermostatScheduleIn = Field(default_factory=ThermostatScheduleIn)


class ComfortSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alerts_enabled: bool = True
    temp_min_c: float = Field(default=18.0, ge=-10.0, le=40.0)
    temp_max_c: float = Field(default=27.0, ge=-10.0, le=45.0)
    hum_min_pct: float = Field(default=30.0, ge=0.0, le=100.0)
    hum_max_pct: float = Field(default=65.0, ge=0.0, le=100.0)


class WeatherSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    location_name: str = Field(default="București", min_length=1, max_length=80)
    latitude: float = Field(default=44.4268, ge=-90.0, le=90.0)
    longitude: float = Field(default=26.1025, ge=-180.0, le=180.0)
    refresh_min: int = Field(default=30, ge=10, le=240)


class HomeSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    room_name: str = Field(default="Camera de zi", min_length=1, max_length=40)
    timezone: str = Field(default="Europe/Bucharest", min_length=3, max_length=64)
    thermostat: ThermostatSettingsIn = Field(default_factory=ThermostatSettingsIn)
    comfort: ComfortSettingsIn = Field(default_factory=ComfortSettingsIn)
    weather: WeatherSettingsIn = Field(default_factory=WeatherSettingsIn)


class NoteCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["todo", "note"] = "todo"
    title: str = Field(..., min_length=1, max_length=120)
    body: str = Field(default="", max_length=2000)
    priority: Literal["low", "normal", "high"] = "normal"
    due_at: str | None = Field(default=None, max_length=40)


class NoteUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["todo", "note"] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=120)
    body: str | None = Field(default=None, max_length=2000)
    priority: Literal["low", "normal", "high"] | None = None
    due_at: str | None = Field(default=None, max_length=40)
    clear_due: bool = False
    done: bool | None = None


# =============================================================================
# Acces panou & comenzi de bază disponibile în modul dashboard
# =============================================================================


class LightsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


class ThermostatQuickIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "heat", "cool", "auto"] | None = None
    target_c: float | None = Field(default=None, ge=5.0, le=35.0)


class RoomUpdateIn(BaseModel):
    """Modificări parțiale pentru o cameră din planul casei."""

    model_config = ConfigDict(extra="forbid")

    light_on: bool | None = None
    brightness: int | None = Field(default=None, ge=1, le=100)
    tone: Literal["warm", "neutral", "cool"] | None = None
    climate_on: bool | None = None
    target_c: float | None = Field(default=None, ge=5.0, le=35.0)
    blinds_pct: int | None = Field(default=None, ge=0, le=100)


class VacuumCommandIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["start", "pause", "resume", "dock"]
    rooms: list[str] | None = Field(default=None, min_length=1, max_length=12)
    mode: Literal["eco", "standard", "turbo"] | None = None


class PinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pin: str = Field(..., pattern=r"^\d{4,8}$")


class CodeSetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_code: str = Field(..., pattern=r"^\d{4,8}$")
    current_code: str | None = Field(default=None, pattern=r"^\d{4,8}$")


# =============================================================================
# Persoane fără cartelă (PIN personal) și medicamente
# =============================================================================


class PersonCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=40)
    role: Literal["child", "senior", "adult"] = "child"
    pin: str = Field(..., pattern=r"^\d{4,8}$")


class PersonUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=40)
    role: Literal["child", "senior", "adult"] | None = None
    pin: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class MedicationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=60)
    dose: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=200)
    times: list[str] = Field(..., min_length=1, max_length=8)
    # Doar pentru administrator, când sunt mai mulți vârstnici; vârstnicul își adaugă mereu pentru el.
    person_id: int | None = None
    # Codul de bare de pe cutie (scanat cu camera telefonului), pentru „Ce medicament țin în mână?"
    # Gol = șterge codul existent; lipsă = neschimbat.
    barcode: str | None = Field(default=None, max_length=64, pattern=r"^([0-9A-Za-z\-]{4,64})?$")

    @field_validator("times")
    @classmethod
    def _check_times(cls, v: list[str]) -> list[str]:
        for t in v:
            if not re.match(_HHMM, t):
                raise ValueError(f"Oră invalidă: {t} (format HH:MM)")
        return sorted(set(v))


# =============================================================================
# Telefoane asociate
# =============================================================================


class DevicePairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=10, max_length=64)
    name: str = Field(..., min_length=1, max_length=40)
    mode: Literal["normal", "accessible"] = "normal"


class DeviceModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["normal", "accessible"]
