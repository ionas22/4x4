"""Planul casei: starea fiecărei camere (lumină, climat, jaluzele) și robotul de aspirare.

Camera marcată `hw` este legată de hardware-ul real: lumina comandă releul D6, climatul folosește
termostatul panoului, iar temperatura/umiditatea vin de la DHT11. Celelalte camere nu au încă
elemente de execuție: starea lor este salvată local (SQLite kv) și afișată ca atare, fără valori
de senzori inventate.

Robotul de aspirare este simulat până la integrarea unui robot real: curăță camerele în ordine,
consumă bateria, se întoarce la stație și se încarcă. Interfața (`command`, `snapshot`) rămâne
aceeași când simularea este înlocuită de un driver real.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from edgeguard.config import logger, utc_now_iso
from edgeguard.models import RoomUpdateIn, VacuumCommandIn
from edgeguard.store import SQLiteStore

if TYPE_CHECKING:  # pragma: no cover
    from edgeguard.home import HomeController

ROOMS_KEY = "home_rooms"
VACUUM_KEY = "home_vacuum"

# Planul apartamentului, în metri, peste fotografia `frontend/img/house.jpg` (9,4 × 7,1 m; 1 m = 100 px).
# x/y = colțul stânga-sus. `poly` = conturul camerei (desenat peste poză), `clean` = zona dreptunghiulară
# parcursă de robot (x, y, lățime, adâncime), `door` = punctul de trecere spre restul casei.
FLOOR_W, FLOOR_H = 9.4, 7.1
FLOOR_IMAGE = "img/house.jpg"
ROOM_LAYOUT: list[dict[str, Any]] = [
    {
        "id": "living", "name": None, "icon": "sofa", "hw": True, "blinds": True,
        "poly": [(0.27, 3.4), (4.15, 3.4), (4.15, 6.77), (0.27, 6.77)],
        "clean": (0.45, 3.45, 3.65, 3.1), "door": (4.4, 3.47),
    },
    {
        "id": "kitchen", "name": "Bucătărie & dining", "icon": "kitchen", "blinds": True,
        "poly": [(4.15, 3.4), (7.77, 3.4), (7.77, 3.15), (9.18, 3.15), (9.18, 6.77), (4.15, 6.77)],
        "clean": (4.2, 3.45, 3.35, 2.6), "door": (4.6, 3.47),
    },
    {
        "id": "bedroom", "name": "Dormitor", "icon": "bed", "blinds": True,
        "poly": [(0.27, 0.25), (3.3, 0.25), (3.3, 2.38), (3.63, 2.38), (3.63, 3.27), (0.27, 3.27)],
        "clean": (0.35, 0.3, 2.9, 2.9), "door": (3.5, 2.83),
    },
    {
        "id": "guest", "name": "Dormitor oaspeți", "icon": "bed", "blinds": True,
        "poly": [(6.63, 0.27), (9.18, 0.27), (9.18, 2.75), (7.8, 2.75), (7.8, 3.23), (5.77, 3.23), (5.77, 2.0), (6.63, 2.0)],
        "clean": (6.67, 0.31, 2.46, 2.39), "door": (5.8, 2.7),
    },
    {
        "id": "bath", "name": "Baie", "icon": "bath", "blinds": False,
        "poly": [(4.53, 0.27), (6.45, 0.27), (6.45, 1.88), (4.53, 1.88)],
        "clean": (4.57, 0.31, 1.84, 1.52), "door": (5.3, 1.95),
    },
    {
        "id": "closet", "name": "Dressing", "icon": "hanger", "blinds": False,
        "poly": [(3.37, 0.27), (4.4, 0.27), (4.4, 2.25), (3.37, 2.25)],
        "clean": (3.45, 0.35, 0.9, 1.85), "door": (4.0, 2.33),
    },
    {
        "id": "hall", "name": "Hol", "icon": "door", "blinds": False, "dock": True,
        "poly": [(3.63, 2.38), (4.47, 2.38), (4.47, 2.0), (5.75, 2.0), (5.75, 3.25), (3.63, 3.25)],
        "clean": (3.67, 2.05, 2.04, 1.15), "door": (4.95, 2.85),
    },
]
# Stația robotului (în hol) și ordinea în care robotul parcurge casa
DOCK_POS = (5.57, 3.07)
VACUUM_ORDER = ["living", "kitchen", "guest", "bath", "closet", "bedroom", "hall"]
ROOM_IDS = [r["id"] for r in ROOM_LAYOUT]
assert sorted(VACUUM_ORDER) == sorted(ROOM_IDS)
HW_ROOM = next(r["id"] for r in ROOM_LAYOUT if r.get("hw"))
DOCK_ROOM = next(r["id"] for r in ROOM_LAYOUT if r.get("dock"))

DEFAULT_ROOM_STATE: dict[str, Any] = {
    "light_on": False,
    "brightness": 80,
    "tone": "warm",
    "climate_on": True,
    "target_c": 21.5,
    "blinds_pct": 100,
}

# Simulare robot: secunde pe m² și consum de baterie (%/s) pe mod; încărcare în %/s la stație.
VAC_SEC_PER_M2 = {"eco": 5.0, "standard": 4.0, "turbo": 3.0}
VAC_DRAIN = {"eco": 0.05, "standard": 0.08, "turbo": 0.13}
VAC_CHARGE = 0.4
VAC_RETURN_SEC = 8.0
VAC_MIN_START_BATTERY = 20.0
VAC_LOW_BATTERY = 12.0
VAC_MODES = ("eco", "standard", "turbo")


def room_area(room: dict[str, Any]) -> float:
    """Aria conturului (formula lui Gauss), în m²."""
    poly = room["poly"]
    twice = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]))
    return round(abs(twice) / 2, 1)


class RoomsController:
    """Atașat la HomeController ca `home.rooms`."""

    def __init__(self, home: "HomeController", store: SQLiteStore) -> None:
        self.home = home
        self.store = store
        self.rooms: dict[str, dict[str, Any]] = {rid: dict(DEFAULT_ROOM_STATE) for rid in ROOM_IDS}
        self.vacuum: dict[str, Any] = self._default_vacuum()
        self._lock = asyncio.Lock()

    @staticmethod
    def _default_vacuum() -> dict[str, Any]:
        return {
            "status": "docked",  # docked | cleaning | paused | returning
            "mode": "standard",
            "battery": 100.0,
            "queue": [],
            "room": None,
            "room_progress": 0.0,
            "planned": [],
            "done": [],
            "return_left": 0.0,
            "low_battery": False,  # s-a întors singur la încărcat și poate continua
            "note": None,
            "started_at": None,
            "last_run": None,
        }

    # ------------------------------------------------------------- persistență
    async def load(self) -> None:
        raw = await self.store.kv_get(ROOMS_KEY)
        if isinstance(raw, dict):
            for rid in ROOM_IDS:
                saved = raw.get(rid)
                if isinstance(saved, dict):
                    try:
                        merged = RoomUpdateIn.model_validate(
                            {k: v for k, v in saved.items() if k in DEFAULT_ROOM_STATE}
                        ).model_dump(exclude_none=True)
                        self.rooms[rid].update(merged)
                    except ValueError as exc:
                        logger.warning("Stare invalidă pentru camera %s, se folosesc valorile implicite: %s", rid, exc)
        vac = await self.store.kv_get(VACUUM_KEY)
        if isinstance(vac, dict):
            base = self._default_vacuum()
            base.update({k: v for k, v in vac.items() if k in base})
            if base["mode"] not in VAC_MODES:
                base["mode"] = "standard"
            # Camere care nu mai există în plan (după o schimbare a planului) sunt scoase din traseu.
            for key in ("queue", "planned", "done"):
                base[key] = [r for r in base[key] if r in ROOM_IDS] if isinstance(base[key], list) else []
            if base["room"] not in ROOM_IDS:
                base["room"], base["room_progress"] = None, 0.0
                if base["queue"]:
                    base["room"] = base["queue"].pop(0)
                elif base["status"] in ("cleaning", "paused"):
                    base["status"] = "docked"
            # După o repornire a hub-ului robotul simulat nu continuă curățenia în fundal.
            if base["status"] in ("cleaning", "returning"):
                if base["room"]:
                    base.update(status="paused", note="Curățenie întreruptă de repornirea panoului.")
                else:  # se întorcea deja la stație după o curățenie terminată
                    base.update(status="docked", return_left=0.0, low_battery=False)
            self.vacuum = base

    async def _save_rooms(self) -> None:
        await self.store.kv_set(ROOMS_KEY, self.rooms)

    async def _save_vacuum(self) -> None:
        await self.store.kv_set(VACUUM_KEY, self.vacuum)

    # ------------------------------------------------------------------ camere
    def room_name(self, room: dict[str, Any]) -> str:
        return room["name"] or self.home.settings.room_name

    def _room_view(self, room: dict[str, Any]) -> dict[str, Any]:
        rid = room["id"]
        st = dict(self.rooms[rid])
        cx, cy, cw, ch = room["clean"]
        view: dict[str, Any] = {
            "id": rid,
            "icon": room["icon"],
            "poly": [list(p) for p in room["poly"]],
            "clean": {"x": cx, "y": cy, "w": cw, "h": ch},
            "door": list(room["door"]),
            "name": self.room_name(room),
            "area_m2": room_area(room),
            "hw": bool(room.get("hw")),
            "has_blinds": bool(room.get("blinds")),
            "dimmable": not room.get("hw"),
            "current_c": None,
            "hum_pct": None,
            **st,
        }
        if not room.get("blinds"):
            view["blinds_pct"] = None
        if room.get("hw"):
            hub = self.home.hub
            thermo = self.home.evaluate_thermostat()
            view.update(
                light_on=self._hw_light_on(),
                brightness=100,
                climate_on=thermo["mode"] != "off",
                target_c=thermo["target_c"],
                current_c=hub.sensors.get("temp_c"),
                hum_pct=hub.sensors.get("hum_pct"),
                motion=bool(hub.sensors.get("pir")),
                demand=thermo["demand"],
            )
        return view

    def _hw_light_on(self) -> bool:
        """Starea reală a releului: comanda în așteptare, altfel ce raportează Arduino (hw_relay).

        `hub.relay_active` singur nu ajunge: HOLD_OPEN nu îl setează, iar releul pornit de Arduino
        apare doar în `sensors.hw_relay`. Fără asta planul arăta „Stins” cu lumina aprinsă, iar
        următoarea atingere trimitea din nou „aprinde” în loc de „stinge”.
        """
        hub = self.home.hub
        pending = hub.pending_relay_cmd
        if pending == "HOLD_OPEN":
            return True
        if pending == "LOCK":
            return False
        return bool(hub.relay_active or hub.sensors.get("hw_relay"))

    def snapshot(self) -> dict[str, Any]:
        return {
            "floor": {"w": FLOOR_W, "h": FLOOR_H, "image": FLOOR_IMAGE, "dock": list(DOCK_POS)},
            "items": [self._room_view(r) for r in ROOM_LAYOUT],
            "vacuum": self.vacuum_view(),
        }

    async def update_room(self, rid: str, body: RoomUpdateIn) -> dict[str, Any]:
        room = next((r for r in ROOM_LAYOUT if r["id"] == rid), None)
        if room is None:
            raise KeyError(rid)
        changes = body.model_dump(exclude_none=True)
        if room.get("hw"):
            if "brightness" in changes or "tone" in changes:
                raise ValueError("Lumina din această cameră este pe releu: poate fi doar aprinsă sau stinsă.")
            await self._apply_hw(changes)
            changes = {k: v for k, v in changes.items() if k not in ("light_on", "climate_on", "target_c")}
        if "blinds_pct" in changes and not room.get("blinds"):
            raise ValueError(f"Camera „{self.room_name(room)}” nu are jaluzele.")
        if changes:
            self.rooms[rid].update(changes)
            await self._save_rooms()
            await self.home.hub.broadcast_state()
        return self._room_view(room)

    async def _apply_hw(self, changes: dict[str, Any]) -> None:
        home = self.home
        if "light_on" in changes:
            on = changes["light_on"]
            await home.hub.control_relay(
                action="HOLD_OPEN" if on else "LOCK",
                reason=f"Lumini {'aprinse' if on else 'stinse'} din planul casei (releu D6).",
            )
        if "climate_on" in changes or "target_c" in changes:
            new = home.settings.model_copy(deep=True)
            if "climate_on" in changes:
                if not changes["climate_on"]:
                    new.thermostat.mode = "off"
                elif new.thermostat.mode == "off":
                    new.thermostat.mode = "heat"
            if "target_c" in changes:
                if home.schedule_state()["period"] == "eco":
                    new.thermostat.eco_target_c = changes["target_c"]
                else:
                    new.thermostat.target_c = changes["target_c"]
            await home.update_settings(new)

    # ------------------------------------------------------------------- robot
    def _room(self, rid: str | None) -> dict[str, Any] | None:
        return next((r for r in ROOM_LAYOUT if r["id"] == rid), None)

    def _room_seconds(self, rid: str, mode: str) -> float:
        room = self._room(rid)
        return room_area(room) * VAC_SEC_PER_M2[mode] if room else 0.0

    def vacuum_view(self) -> dict[str, Any]:
        v = self.vacuum
        eta: float | None = None
        if v["status"] in ("cleaning", "paused") and v["room"]:
            eta = self._room_seconds(v["room"], v["mode"]) * (1 - v["room_progress"])
            eta += sum(self._room_seconds(r, v["mode"]) for r in v["queue"])
            eta += VAC_RETURN_SEC
        elif v["status"] == "returning":
            eta = v["return_left"]
        planned_area = sum(room_area(r) for r in ROOM_LAYOUT if r["id"] in v["planned"])
        done_area = sum(room_area(r) for r in ROOM_LAYOUT if r["id"] in v["done"])
        if v["room"] and v["status"] in ("cleaning", "paused"):
            room = self._room(v["room"])
            done_area += room_area(room) * v["room_progress"] if room else 0
        return {
            "status": v["status"],
            "charging": (v["status"] == "docked" or (v["status"] == "paused" and v["low_battery"])) and v["battery"] < 100,
            "mode": v["mode"],
            "battery": round(v["battery"]),
            "room": v["room"],
            "room_progress": round(v["room_progress"], 3),
            "queue": list(v["queue"]),
            "planned": list(v["planned"]),
            "done": list(v["done"]),
            "progress_pct": round(done_area / planned_area * 100) if planned_area else 0,
            "eta_sec": round(eta) if eta is not None else None,
            "return_left": round(v["return_left"], 1),
            "return_total": VAC_RETURN_SEC,
            "dock_room": DOCK_ROOM,
            "note": v["note"],
            "started_at": v["started_at"],
            "last_run": v["last_run"],
            "simulated": True,
        }

    async def command(self, body: VacuumCommandIn) -> dict[str, Any]:
        async with self._lock:
            v = self.vacuum
            if body.mode is not None:
                v["mode"] = body.mode
            if body.action == "start":
                rooms = body.rooms or ROOM_IDS
                unknown = [r for r in rooms if r not in ROOM_IDS]
                if unknown:
                    raise KeyError(unknown[0])
                if v["battery"] < VAC_MIN_START_BATTERY:
                    raise ValueError(f"Bateria robotului este prea descărcată ({round(v['battery'])}%). Lasă-l să se încarce.")
                # Traseul robotului prin casă, fără duplicate
                ordered = [r for r in VACUUM_ORDER if r in rooms]
                v.update(
                    status="cleaning",
                    queue=ordered[1:],
                    room=ordered[0],
                    room_progress=0.0,
                    planned=ordered,
                    done=[],
                    note=None,
                    low_battery=False,
                    started_at=utc_now_iso(),
                )
            elif body.action == "pause":
                if v["status"] != "cleaning":
                    raise ValueError("Robotul nu curăță acum.")
                v["status"] = "paused"
            elif body.action == "resume":
                if v["status"] != "paused" or not v["room"]:
                    raise ValueError("Nu există o curățenie în pauză.")
                need = VAC_MIN_START_BATTERY if v["low_battery"] else VAC_LOW_BATTERY
                if v["battery"] < need:
                    raise ValueError(f"Bateria robotului este prea descărcată ({round(v['battery'])}%). Lasă-l să se încarce.")
                v.update(status="cleaning", note=None, low_battery=False)
            elif body.action == "dock":
                if v["status"] == "docked":
                    raise ValueError("Robotul este deja la stație.")
                # În pauză după baterie scăzută robotul e deja la stație: renunțăm la camerele rămase.
                self._go_home(v, note="Trimis la stație din panou.")
                v["return_left"] = 0.0 if v["low_battery"] else VAC_RETURN_SEC
                v["low_battery"] = False
            await self._save_vacuum()
        await self.home.hub.broadcast_state()
        return self.vacuum_view()

    @staticmethod
    def _go_home(v: dict[str, Any], note: str | None) -> None:
        v.update(status="returning", return_left=VAC_RETURN_SEC, note=note)

    def tick(self, dt_sec: float) -> bool:
        """Avansează simularea cu `dt_sec`; întoarce True la o schimbare de stare (pentru salvare)."""
        v = self.vacuum
        status = v["status"]
        if status == "cleaning":
            v["battery"] = max(0.0, v["battery"] - VAC_DRAIN[v["mode"]] * dt_sec)
            remaining = dt_sec
            while remaining > 0 and v["room"]:
                total = self._room_seconds(v["room"], v["mode"]) or 1.0
                need = (1.0 - v["room_progress"]) * total
                if remaining < need:
                    v["room_progress"] += remaining / total
                    remaining = 0
                else:
                    remaining -= need
                    v["done"].append(v["room"])
                    v["room"] = v["queue"].pop(0) if v["queue"] else None
                    v["room_progress"] = 0.0
            if not v["room"]:
                self._go_home(v, note=None)
                return True
            if v["battery"] <= VAC_LOW_BATTERY:
                self._go_home(v, note="Baterie scăzută: se încarcă la stație, apoi apasă „Continuă”.")
                v["low_battery"] = True
                return True
            return False
        if status == "returning":
            v["return_left"] = max(0.0, v["return_left"] - dt_sec)
            if v["return_left"] > 0:
                return False
            if v["low_battery"] and v["room"]:
                # Păstrăm camerele rămase: după încărcare curățenia poate continua.
                v["status"] = "paused"
                return True
            v["last_run"] = {
                "finished_at": utc_now_iso(),
                "rooms": list(v["done"]),
                "area_m2": round(sum(room_area(r) for r in ROOM_LAYOUT if r["id"] in v["done"]), 1),
                "complete": not v["room"],
            }
            v.update(status="docked", room=None, queue=[], room_progress=0.0, low_battery=False)
            return True
        # Se încarcă doar la stație: „docked” sau în pauză după întoarcerea pentru încărcare.
        at_dock = status == "docked" or (status == "paused" and v["low_battery"])
        if at_dock and v["battery"] < 100:
            v["battery"] = min(100.0, v["battery"] + VAC_CHARGE * dt_sec)
        return False

    async def loop(self, stop_event: asyncio.Event) -> None:
        last = time.monotonic()
        last_broadcast = 0.0
        while not stop_event.is_set():
            try:
                now = time.monotonic()
                dt_sec, last = min(now - last, 10.0), now
                async with self._lock:
                    before_status = self.vacuum["status"]
                    before_battery = round(self.vacuum["battery"])
                    changed = self.tick(dt_sec)
                    if changed:
                        await self._save_vacuum()
                active = self.vacuum["status"] in ("cleaning", "returning")
                battery_step = round(self.vacuum["battery"]) // 5 != before_battery // 5
                if changed or before_status != self.vacuum["status"] or (active and now - last_broadcast >= 2.0) or battery_step:
                    last_broadcast = now
                    await self.home.hub.broadcast_state()
            except Exception as exc:  # pragma: no cover - bucla nu trebuie să moară
                logger.exception("Eroare în simularea robotului de aspirare: %s", exc)
            active = self.vacuum["status"] in ("cleaning", "returning")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=1.0 if active else 5.0)
            except asyncio.TimeoutError:
                pass
