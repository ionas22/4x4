"""Aplicația FastAPI EdgeGuard: lifespan, middleware strict IP + X-API-Key și rute HTTP/WS."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from edgeguard.config import (
    CONTROL_EXACT_PATHS,
    CONTROL_PREFIX_PATHS,
    DEVICE_COOKIE,
    AP_SUBNET_PREFIX,
    MOBILE_ENABLED,
    FIXED_PROFILE,
    FRONTEND_DIR,
    VISION_LATEST_FRAME_ENDPOINT,
    is_loopback_ip,
    is_telemetry_ip_allowed,
    logger,
    utc_now_iso,
    verify_api_key,
)
from edgeguard.models import (
    CalibrateMqIn,
    CodeSetIn,
    DemoModeUpdateIn,
    HomeSettingsIn,
    LightsIn,
    DeviceModeIn,
    DevicePairIn,
    MedicationIn,
    NoteCreateIn,
    NoteUpdateIn,
    PersonCreateIn,
    PersonUpdateIn,
    PinIn,
    PolicyUpdateIn,
    ProfileUpdateIn,
    RelayControlIn,
    RfidCardAddIn,
    RfidCardDeleteIn,
    RoomUpdateIn,
    TelemetryIn,
    TelemetryOut,
    ThermostatQuickIn,
    VacuumCommandIn,
    VisionIn,
    VisionOut,
)
from edgeguard.access import LEVEL_LABELS, PERSON_ROLES, AccessRouter, PanelAccess, has_level, required_level
from edgeguard.devices import DEVICE_MODES, DeviceRegistry
from edgeguard.home import HomeController, normalize_iso_utc
from edgeguard.rules import EdgeGuardHub
from edgeguard.store import SQLiteStore

# =============================================================================
# Singleton Runtime Instances & FastAPI Lifespan
# =============================================================================

store = SQLiteStore()
hub = EdgeGuardHub(store)
home = HomeController(hub, store)
hub.home = home
kiosk_access = PanelAccess(store)
# `access` urmează sesiunea ecranului care face cererea: kiosk-ul sau un telefon asociat.
access = AccessRouter(kiosk_access)
hub.access = access
devices = DeviceRegistry(store, kiosk_access)
hub.devices = devices
stop_bg_event = asyncio.Event()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await store.initialize()
    await access.refresh_cards()
    await access.load_code()
    await access.refresh_persons()
    if FIXED_PROFILE and FIXED_PROFILE in hub.profiles_doc.get("profiles", {}) and hub.active_profile != FIXED_PROFILE:
        logger.info("Profil fixat la '%s' (era '%s').", FIXED_PROFILE, hub.active_profile)
        hub.active_profile = FIXED_PROFILE  # type: ignore[assignment]
        await hub.save_runtime_state()
    await home.load()
    tasks = [
        asyncio.create_task(home.control_loop(stop_bg_event)),
        asyncio.create_task(home.weather_loop(stop_bg_event)),
        asyncio.create_task(home.rooms.loop(stop_bg_event)),
        asyncio.create_task(hub.monitor_watchdog_and_inactivity_loop(stop_bg_event)),
        asyncio.create_task(hub.active_net_probe_loop(stop_bg_event)),
        asyncio.create_task(hub.alert_outbox_worker_loop(stop_bg_event)),
    ]
    logger.info(
        "EdgeGuard Hub pornit (profile=%s, storage_mode=%s, db=%s).",
        hub.active_profile,
        store.storage_mode,
        store.db_path,
    )
    try:
        yield
    finally:
        stop_bg_event.set()
        hub.net_online_event.set()
        hub.outbox_wakeup_event.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await store.close()


app = FastAPI(title="EdgeGuard Core Hub", version="2.0.0", lifespan=lifespan)


# =============================================================================
# Strict Access Control Middleware (IP + Constant-Time X-API-Key)
# =============================================================================


# Rute publice pentru telefoanele din rețeaua de acasă (fără date: paginile statice și asocierea)
MOBILE_PUBLIC_EXACT = frozenset({"/api/pair"})


def _is_phone_host(client_host: str | None) -> bool:
    """Telefon posibil: aplicația mobilă pornită, client din rețeaua de acasă (nu localhost, nu AP-ul Arduino)."""
    return (
        MOBILE_ENABLED
        and bool(client_host)
        and not is_loopback_ip(client_host)
        and not str(client_host).startswith(AP_SUBNET_PREFIX)
    )


def _is_mobile_request(request: Request) -> bool:
    return _is_phone_host(request.client.host if request.client else None)


@app.middleware("http")
async def strict_ip_and_key_middleware(request: Request, call_next):
    path = request.url.path
    client_host = request.client.host if request.client else None

    # 0. Telefoane asociate (rețeaua de acasă), recunoscute după cookie-ul primit la asocierea prin QR.
    device_access: PanelAccess | None = None
    if _is_phone_host(client_host):
        if path in MOBILE_PUBLIC_EXACT or (request.method == "GET" and (path == "/app" or path.startswith("/app/"))):
            response = await call_next(request)
            if path.startswith("/app"):
                response.headers["Cache-Control"] = "no-cache"
            return response
        if path in CONTROL_EXACT_PATHS or path.startswith(CONTROL_PREFIX_PATHS):
            device_access = await devices.resolve(request.cookies.get(DEVICE_COOKIE))
            if device_access is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Telefon neasociat. Scanează codul QR din panou.", "pair_required": True},
                )
            with access.use(device_access):
                return await _control_request(request, call_next, path)

    # 1. Rutele de control și GET / acceptă exclusiv 127.0.0.1 / ::1
    if path in CONTROL_EXACT_PATHS or path.startswith(CONTROL_PREFIX_PATHS):
        if not is_loopback_ip(client_host):
            return JSONResponse(
                status_code=403,
                content={"detail": "Acces interzis: ruta acceptă exclusiv localhost (127.0.0.1/::1)."},
            )
        return await _control_request(request, call_next, path)
    # 2. /api/telemetry acceptă exclusiv 192.168.4.x sau 127.0.0.1 + X-API-Key
    if path == "/api/telemetry":
        if not is_telemetry_ip_allowed(client_host):
            return JSONResponse(
                status_code=403,
                content={"detail": "Acces interzis: /api/telemetry acceptă exclusiv 192.168.4.x sau 127.0.0.1."},
            )
        if not verify_api_key(request.headers.get("X-API-Key")):
            return JSONResponse(
                status_code=401,
                content={"detail": "Neautorizat: header X-API-Key lipsă sau invalid."},
            )
        return await call_next(request)

    # 3. /api/vision rulează local pe RPi (127.0.0.1 / ::1) + X-API-Key
    if path == "/api/vision":
        if not is_loopback_ip(client_host):
            return JSONResponse(
                status_code=403,
                content={"detail": "Acces interzis: /api/vision acceptă exclusiv localhost."},
            )
        if not verify_api_key(request.headers.get("X-API-Key")):
            return JSONResponse(
                status_code=401,
                content={"detail": "Neautorizat: header X-API-Key lipsă sau invalid."},
            )
        return await call_next(request)

    return await call_next(request)


async def _control_request(request: Request, call_next, path: str):
    """Verificările de nivel pentru rutele de control (kiosk sau telefon, după `access.current`)."""
    # Nivel de acces al panoului (mod dashboard / utilizator / admin, deblocat cu RFID)
    needed = required_level(request.method, path)
    # Camera live: copiii intrați cu PIN nu au acces (pe niciun ecran).
    if path == "/api/vision/frame" and has_level(access.effective_level(), needed) and not access.camera_allowed():
        return JSONResponse(status_code=403, content={"detail": "Camera live nu este disponibilă pentru acest profil."})
    current = access.effective_level()
    if not has_level(current, needed):
        return JSONResponse(
            status_code=403,
            content={
                "detail": f"Acces restricționat: necesită cartelă de {LEVEL_LABELS[needed].lower()}.",
                "required_level": needed,
                "level": current,
            },
        )
    # Configurarea cartelelor cere, în plus, codul de admin introdus recent.
    if (
        path.startswith("/api/rfid/") or (path.startswith("/api/persons") and request.method != "GET")
    ) and not access.rfid_config_open():
        return JSONResponse(
            status_code=403,
            content={"detail": "Configurarea cartelelor necesită codul de admin.", "code_required": True},
        )
    if request.method != "GET" and current != "guest":
        access.touch()
    response = await call_next(request)
    if path.startswith("/app"):
        # Kiosk-ul trebuie să preia imediat fișierele noi după un deploy (revalidare ETag).
        response.headers["Cache-Control"] = "no-cache"
    return response


# =============================================================================
# HTTP & WebSocket Routes
# =============================================================================


@app.get("/")
async def serve_root() -> RedirectResponse:
    """Kiosk-ul vechi a fost înlocuit de panoul multi-pagină de la /app/."""
    return RedirectResponse(url="/app/", status_code=307)


@app.get("/health")
async def health_check() -> dict[str, Any]:
    return {
        "ok": True,
        "status": "healthy",
        "storage_mode": store.storage_mode,
        "active_profile": hub.active_profile,
        "demo_mode": hub.demo_mode,
        "node_status": hub.node_status,
        "uplink_online": hub.uplink_online,
        "timestamp": utc_now_iso(),
    }


@app.post("/api/telemetry", response_model=TelemetryOut, response_model_exclude_none=True)
async def post_telemetry(request: Request, payload: TelemetryIn) -> TelemetryOut:
    client_host = request.client.host if request.client else None
    hub.record_ap_client(client_host)
    return await hub.process_telemetry(payload)


@app.post("/api/vision", response_model=VisionOut)
async def post_vision(payload: VisionIn) -> VisionOut:
    return await hub.process_vision(payload)


@app.post("/api/acknowledge")
async def post_acknowledge() -> dict[str, Any]:
    return await hub.acknowledge()


@app.post("/api/profile")
async def post_profile(body: ProfileUpdateIn) -> dict[str, Any]:
    hub.active_profile = body.profile
    hub.last_activity_mono = time.monotonic()
    await hub.save_runtime_state()
    await store.insert_event(
        rule="profile_changed",
        severity="info",
        message=f"Profil activ schimbat la '{body.profile}'.",
        acknowledged=True,
    )
    await hub.broadcast_state()
    return {
        "ok": True,
        "active_profile": hub.active_profile,
        "gas_threshold": hub.current_gas_threshold(),
    }


@app.post("/api/demo_mode")
async def post_demo_mode(body: DemoModeUpdateIn) -> dict[str, Any]:
    hub.demo_mode = body.demo_mode
    hub.last_activity_mono = time.monotonic()
    if body.demo_mode:
        hub.rule_last_fired_mono.clear()
    await hub.save_runtime_state()
    inact_sec = int(hub.current_inactivity_threshold())
    wd_sec = int(hub.current_watchdog_timeout())
    await store.insert_event(
        rule="demo_mode_changed",
        severity="info",
        message=(
            f"Demo Mode ACTIVAT (inactivitate {inact_sec}s, Watchdog {wd_sec}s)."
            if body.demo_mode
            else f"Demo Mode DEZACTIVAT (praguri producție, Watchdog {wd_sec}s)."
        ),
        acknowledged=True,
    )
    await hub.broadcast_state()
    return {
        "ok": True,
        "demo_mode": hub.demo_mode,
        "watchdog_timeout_sec": wd_sec,
        "inactivity_threshold_sec": inact_sec,
    }


@app.post("/api/policy")
async def post_policy(body: PolicyUpdateIn) -> dict[str, Any]:
    if body.alert_media_policy is not None:
        hub.alert_media_policy = body.alert_media_policy
    if body.telegram_enabled is not None:
        hub.telegram_enabled = body.telegram_enabled
    await hub.save_runtime_state()
    await store.insert_event(
        rule="policy_changed",
        severity="info",
        message=(
            f"Politică notificări actualizată: telegram={hub.telegram_enabled}, "
            f"alert_media_policy={hub.alert_media_policy}."
        ),
        acknowledged=True,
    )
    await hub.broadcast_state()
    return {
        "ok": True,
        "telegram_enabled": hub.telegram_enabled,
        "alert_media_policy": hub.alert_media_policy,
    }


@app.post("/api/calibrate_mq")
async def post_calibrate_mq(body: CalibrateMqIn | None = None) -> dict[str, Any]:
    force = body.force if body is not None else False
    return await hub.calibrate_mq(force=force)


@app.post("/api/relay")
async def post_relay_control(body: RelayControlIn) -> dict[str, Any]:
    return await hub.control_relay(action=body.action, duration_ms=body.duration_ms)


@app.post("/api/rfid/add")
async def post_rfid_add(body: RfidCardAddIn) -> dict[str, Any]:
    return await hub.add_rfid_card(uid_raw=body.uid, label=body.label, role=body.role)


@app.post("/api/rfid/delete")
async def post_rfid_delete(body: RfidCardDeleteIn) -> dict[str, Any]:
    return await hub.delete_rfid_card(uid_raw=body.uid)


@app.get("/api/vision/frame")
async def get_vision_frame() -> Response:
    """Proxy local RAM-only către http://127.0.0.1:8001/latest.jpg (timeout 1.5s, zero disc)."""
    if access.is_device:
        await hub.note_camera_viewer(access.device["name"], access.session or {})
    timeout = httpx.Timeout(1.5)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(VISION_LATEST_FRAME_ENDPOINT)
            if resp.status_code == 200 and resp.content:
                return Response(
                    content=resp.content,
                    media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"},
                )
    except Exception as exc:
        logger.debug("Proxy /api/vision/frame indisponibil: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Cadru cameră indisponibil momentan (vision.py)."},
    )


@app.post("/api/vision/snapshot")
async def post_vision_snapshot() -> Any:
    """Declanșează un snapshot manual pe disc prin serviciul local vision.py (:8001)."""
    path = await hub._request_snapshot_nonblocking("manual_kiosk", "info")
    if path is None:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "detail": "Snapshot indisponibil (verifică vision.py)."},
        )
    await store.insert_event(
        rule="manual_snapshot",
        severity="info",
        message=f"Snapshot manual capturat din Kiosk: {path}",
        acknowledged=True,
        details={"snapshot_path": path},
    )
    await hub.broadcast_state()
    return {"ok": True, "snapshot_path": path}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    client_host = websocket.client.host if websocket.client else None
    device_access: PanelAccess | None = None
    if not is_loopback_ip(client_host):
        # Telefon asociat din rețeaua de acasă: cookie-ul dispozitivului.
        if _is_phone_host(client_host):
            device_access = await devices.resolve(websocket.cookies.get(DEVICE_COOKIE))
        if device_access is None:
            await websocket.close(code=1008, reason="Forbidden: localhost only")
            return

    await websocket.accept()
    hub.ws_clients.add(websocket)
    hub.ws_access[websocket] = device_access
    try:
        with access.use(device_access):
            snapshot = await hub.build_ws_snapshot(msg_type="state_snapshot")
        await websocket.send_json(snapshot)
        while True:
            # Menține conexiunea deschisă; mesajele clientului pot cere re-snapshot
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"type": "pong", "timestamp": utc_now_iso()})
    except WebSocketDisconnect:
        pass
    finally:
        hub.ws_clients.discard(websocket)
        hub.ws_access.pop(websocket, None)


# =============================================================================
# Panou Smart Home (exclusiv localhost prin CONTROL_PREFIX_PATHS)
# =============================================================================


@app.get("/api/home/settings")
async def get_home_settings() -> dict[str, Any]:
    return home.settings_dict()


@app.put("/api/home/settings")
async def put_home_settings(body: HomeSettingsIn) -> dict[str, Any]:
    if access.effective_level() != "admin" and (
        body.room_name != home.settings.room_name or body.timezone != home.settings.timezone
    ):
        raise HTTPException(status_code=403, detail="Numele camerei și fusul orar pot fi schimbate doar de administrator.")
    if not home.validate_timezone(body.timezone):
        raise HTTPException(status_code=422, detail=f"Fus orar necunoscut: {body.timezone}")
    c = body.comfort
    if c.temp_min_c >= c.temp_max_c or c.hum_min_pct >= c.hum_max_pct:
        raise HTTPException(status_code=422, detail="Limitele minime trebuie să fie sub cele maxime.")
    return await home.update_settings(body)


@app.get("/api/home/state")
async def get_home_state() -> dict[str, Any]:
    return await home.build_snapshot()


@app.get("/api/home/weather")
async def get_home_weather() -> dict[str, Any]:
    return home.weather_status()


@app.post("/api/home/weather/refresh")
async def post_home_weather_refresh() -> dict[str, Any]:
    home.weather_refresh_event.set()
    return {"ok": True}


@app.get("/api/home/geocode")
async def get_home_geocode(q: str = Query(..., min_length=2, max_length=80)) -> dict[str, Any]:
    if not hub.uplink_online:
        raise HTTPException(status_code=503, detail="Căutarea localității necesită internet (uplink offline).")
    try:
        return {"results": await home.geocode(q)}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Căutare eșuată: {exc}") from exc


@app.get("/api/home/history")
async def get_home_history(
    hours: int = Query(24, ge=1, le=336),
    bucket_min: int = Query(60, ge=1, le=1440),
) -> dict[str, Any]:
    since = int(time.time()) - hours * 3600
    points = await store.get_history(since_ts=since, bucket_sec=bucket_min * 60)
    return {"hours": hours, "bucket_min": bucket_min, "points": points}


@app.get("/api/home/events")
async def get_home_events(
    limit: int = Query(100, ge=1, le=500),
    severity: str | None = Query(None, pattern="^(info|warning|critical)$"),
) -> dict[str, Any]:
    return {"events": await store.get_events(limit=limit, severity=severity)}


def _parse_due(raw: str | None) -> str | None:
    try:
        return normalize_iso_utc(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Dată scadentă invalidă: {raw}") from exc


@app.get("/api/notes")
async def get_notes() -> dict[str, Any]:
    return {"notes": await store.list_notes()}


@app.post("/api/notes")
async def post_note(body: NoteCreateIn) -> dict[str, Any]:
    note = await store.create_note(
        kind=body.kind,
        title=body.title.strip(),
        body=body.body.strip(),
        priority=body.priority,
        due_at=_parse_due(body.due_at),
    )
    await hub.broadcast_state()
    return note


@app.patch("/api/notes/{note_id}")
async def patch_note(note_id: int, body: NoteUpdateIn) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True, exclude={"clear_due"})
    fields = {k: v for k, v in fields.items() if v is not None}
    if "title" in fields:
        fields["title"] = fields["title"].strip()
    if "due_at" in fields:
        fields["due_at"] = _parse_due(fields["due_at"])
        fields["reminded"] = False
    if body.clear_due:
        fields["due_at"] = None
        fields["reminded"] = False
    note = await store.update_note(note_id, fields)
    if note is None:
        raise HTTPException(status_code=404, detail="Notița nu există.")
    await hub.broadcast_state()
    return note


@app.delete("/api/notes/{note_id}")
async def delete_note(note_id: int) -> dict[str, Any]:
    if not await store.delete_note(note_id):
        raise HTTPException(status_code=404, detail="Notița nu există.")
    await hub.broadcast_state()
    return {"ok": True}


@app.get("/app")
async def redirect_app() -> RedirectResponse:
    return RedirectResponse(url="/app/")


if FRONTEND_DIR.is_dir():
    app.mount("/app", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


# =============================================================================
# Acces panou (RFID / PIN) și comenzile de bază din modul dashboard
# =============================================================================


@app.get("/api/access")
async def get_access() -> dict[str, Any]:
    return access.snapshot()


@app.post("/api/access/ping")
async def post_access_ping() -> dict[str, Any]:
    access.touch()
    return access.snapshot()


@app.post("/api/access/logout")
async def post_access_logout() -> dict[str, Any]:
    access.logout()
    await hub.broadcast_state()
    return access.snapshot()


@app.post("/api/access/pin")
async def post_access_pin(body: PinIn) -> Any:
    result, person = await access.check_pin(body.pin)
    if result == "disabled":
        raise HTTPException(status_code=404, detail="Nu există încă niciun cod de admin sau PIN personal.")
    if result == "locked":
        raise HTTPException(status_code=429, detail="Prea multe încercări greșite. Încearcă din nou peste un minut.")
    if result == "bad":
        raise HTTPException(status_code=401, detail="PIN incorect.")
    if person is not None:
        await store.insert_event(
            rule="panel_login",
            severity="info",
            message=f"Panou deblocat cu PIN personal: {person['name']} (Utilizator)",
            acknowledged=True,
            details={"person_id": person["id"], "role": person["role"], "level": "user"},
        )
    else:
        await store.insert_event(
            rule="panel_login", severity="info", message="Panou deblocat cu PIN de administrator.", acknowledged=True
        )
    await hub.broadcast_state()
    return access.snapshot()


@app.post("/api/home/lights")
async def post_home_lights(body: LightsIn) -> dict[str, Any]:
    """Lumini (demonstrativ): comandă releul D6 — HOLD_OPEN = aprins, LOCK = stins."""
    result = await hub.control_relay(
        action="HOLD_OPEN" if body.on else "LOCK",
        reason=f"Lumini {'aprinse' if body.on else 'stinse'} din panou (releu D6).",
    )
    return {"ok": True, "on": body.on, "relay_cmd": result["relay_cmd"]}


@app.put("/api/home/thermostat")
async def put_home_thermostat(body: ThermostatQuickIn) -> dict[str, Any]:
    """Setări rapide de temperatură (disponibile și în modul dashboard): mod și țintă pentru perioada activă."""
    new = home.settings.model_copy(deep=True)
    if body.mode is not None:
        new.thermostat.mode = body.mode
    if body.target_c is not None:
        if home.schedule_state()["period"] == "eco":
            new.thermostat.eco_target_c = body.target_c
        else:
            new.thermostat.target_c = body.target_c
    await home.update_settings(new)
    return home.evaluate_thermostat()


@app.get("/api/home/rooms")
async def get_home_rooms() -> dict[str, Any]:
    return home.rooms.snapshot()


@app.patch("/api/home/rooms/{room_id}")
async def patch_home_room(room_id: str, body: RoomUpdateIn) -> dict[str, Any]:
    """Lumină, climat și jaluzele pentru o cameră; camera cu hardware comandă releul și termostatul."""
    try:
        return await home.rooms.update_room(room_id, body)
    except KeyError:
        raise HTTPException(status_code=404, detail="Cameră necunoscută.") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@app.post("/api/home/vacuum")
async def post_home_vacuum(body: VacuumCommandIn) -> dict[str, Any]:
    """Robotul de aspirare (simulat): pornire pe camere, pauză, continuare, întoarcere la stație."""
    try:
        return await home.rooms.command(body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Cameră necunoscută: {exc.args[0]}") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.post("/api/access/code/verify")
async def post_access_code_verify(body: PinIn) -> Any:
    """Deschide configurarea cartelelor RFID pentru 10 minute (necesită nivel admin + cod)."""
    result = access.verify_code(body.pin)
    if result == "disabled":
        raise HTTPException(status_code=409, detail="Codul de admin nu este setat încă.")
    if result == "locked":
        raise HTTPException(status_code=429, detail="Prea multe încercări greșite. Încearcă din nou peste un minut.")
    if result == "bad":
        raise HTTPException(status_code=401, detail="Cod incorect.")
    access.open_rfid_config()
    await hub.broadcast_state()
    return access.snapshot()


@app.post("/api/access/code/set")
async def post_access_code_set(body: CodeSetIn) -> Any:
    """Setează (prima dată) sau schimbă codul de admin; schimbarea cere codul curent."""
    if access.code_configured:
        if body.current_code is None:
            raise HTTPException(status_code=401, detail="Introdu codul curent.")
        result = access.verify_code(body.current_code)
        if result == "locked":
            raise HTTPException(status_code=429, detail="Prea multe încercări greșite. Încearcă din nou peste un minut.")
        if result != "ok":
            raise HTTPException(status_code=401, detail="Codul curent este incorect.")
    await access.set_code(body.new_code)
    access.open_rfid_config()
    await store.insert_event(
        rule="admin_code_changed", severity="info", message="Codul de admin a fost setat/schimbat.", acknowledged=True
    )
    await hub.broadcast_state()
    return access.snapshot()


@app.post("/api/access/code/close")
async def post_access_code_close() -> dict[str, Any]:
    access.rfid_config_until_mono = None
    await hub.broadcast_state()
    return access.snapshot()



# =============================================================================
# Persoane fără cartelă: intră doar cu PIN personal și primesc nivel utilizator.
# Gestionarea cere nivel admin + codul de admin introdus recent (ca la cartele).
# =============================================================================


@app.get("/api/persons")
async def get_persons() -> dict[str, Any]:
    return {"persons": await store.list_persons(), "roles": PERSON_ROLES}


@app.post("/api/persons")
async def post_person(body: PersonCreateIn) -> dict[str, Any]:
    if await access.pin_conflicts(body.pin):
        raise HTTPException(status_code=409, detail="PIN-ul este deja folosit. Alege alt PIN.")
    person = await store.create_person(name=body.name.strip(), role=body.role, **_person_secret(body.pin))
    await access.refresh_persons()
    await store.insert_event(
        rule="person_added", severity="info", message=f"Persoană adăugată (acces cu PIN): {person['name']}", acknowledged=True
    )
    await hub.broadcast_state()
    return person


def _person_secret(pin: str) -> dict[str, Any]:
    h = access.hash_person_pin(pin)
    return {"salt": h["pin_salt"], "pin_hash": h["pin_hash"], "iterations": h["pin_iterations"]}


@app.patch("/api/persons/{person_id}")
async def patch_person(person_id: int, body: PersonUpdateIn) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.role is not None:
        fields["role"] = body.role
    if body.pin is not None:
        if await access.pin_conflicts(body.pin, exclude_id=person_id):
            raise HTTPException(status_code=409, detail="PIN-ul este deja folosit. Alege alt PIN.")
        fields.update(access.hash_person_pin(body.pin))
    if not fields:
        raise HTTPException(status_code=422, detail="Nimic de modificat.")
    if not await store.update_person(person_id, fields):
        raise HTTPException(status_code=404, detail="Persoana nu există.")
    await hub.broadcast_state()
    return {"ok": True}


@app.delete("/api/persons/{person_id}")
async def delete_person(person_id: int) -> dict[str, Any]:
    if not await store.delete_person(person_id):
        raise HTTPException(status_code=404, detail="Persoana nu există.")
    # Medicamentele vârstnicului șters ies din program (istoricul rămâne).
    await store.archive_person_medications(person_id)
    await access.refresh_persons()
    sess = access.session or {}
    if sess.get("person_id") == person_id:
        access.logout()
    await store.insert_event(
        rule="person_removed", severity="info", message="Persoană ștearsă (PIN revocat).", acknowledged=True
    )
    await hub.broadcast_state()
    return {"ok": True}


# =============================================================================
# Medicamente: doar vârstnicul (intrat cu PIN-ul lui, vede doar ale lui) și administratorul.
# Middleware-ul cere nivel utilizator; aici se verifică în plus cine este sesiunea.
# =============================================================================


def _meds_scope() -> int | None:
    """Întoarce persoana la care se limitează cererea (None = admin, toate) sau 403."""
    scope, person_id = access.meds_scope()
    if scope == "none":
        raise HTTPException(
            status_code=403,
            detail="Medicamentele sunt doar pentru persoana vârstnică (intră cu PIN-ul ei) sau administrator.",
        )
    return person_id


def _who() -> str:
    return str((access.session or {}).get("label") or "panou")


async def _owned_med(med_id: int, person_id: int | None) -> dict[str, Any]:
    med = await store.get_medication(med_id)
    if med is None or med["archived"] or (person_id is not None and med["person_id"] != person_id):
        raise HTTPException(status_code=404, detail="Medicamentul nu există.")
    return med


@app.get("/api/meds")
async def get_meds() -> dict[str, Any]:
    person_id = _meds_scope()
    return {
        "medications": await home.meds.active_meds(person_id),
        "today": await home.meds.today_view(person_id),
        "seniors": [{"id": k, "name": v} for k, v in (await home.meds.seniors()).items()],
    }


@app.get("/api/meds/history")
async def get_meds_history(days: int = Query(14, ge=1, le=90)) -> dict[str, Any]:
    return await home.meds.history(days, _meds_scope())


@app.post("/api/meds/manage")
async def post_med(body: MedicationIn) -> dict[str, Any]:
    person_id = _meds_scope()
    seniors = await home.meds.seniors()
    if person_id is None:  # administrator: pentru vârstnicul ales sau singurul înregistrat
        if body.person_id is not None:
            person_id = body.person_id
        elif len(seniors) == 1:
            person_id = next(iter(seniors))
    if person_id not in seniors:
        raise HTTPException(
            status_code=409,
            detail="Înregistrează întâi persoana vârstnică (Setări → Cartele → Persoane cu PIN, tip Senior)."
            if not seniors
            else "Alege persoana vârstnică pentru acest medicament.",
        )
    med = await store.create_medication(body.name.strip(), body.dose.strip(), body.notes.strip(), body.times, person_id)
    if body.barcode:
        med = await store.update_medication(med["id"], {"barcode": body.barcode}) or med
    await hub.broadcast_state()
    return med


@app.put("/api/meds/manage/{med_id}")
async def put_med(med_id: int, body: MedicationIn) -> dict[str, Any]:
    await _owned_med(med_id, _meds_scope())
    updated = await store.update_medication(
        med_id,
        {
            "name": body.name.strip(),
            "dose": body.dose.strip(),
            "notes": body.notes.strip(),
            "times": body.times,
            **({"barcode": body.barcode or None} if body.barcode is not None else {}),
        },
    )
    await hub.broadcast_state()
    return updated or {}


@app.delete("/api/meds/manage/{med_id}")
async def delete_med(med_id: int) -> dict[str, Any]:
    """Arhivează medicamentul: dispare din program, dar istoricul aderenței rămâne."""
    await _owned_med(med_id, _meds_scope())
    await store.update_medication(med_id, {"archived": True})
    await home.meds.tick()
    await hub.broadcast_state()
    return {"ok": True}


@app.post("/api/meds/doses/{dose_id}/confirm")
async def post_confirm_dose(dose_id: int) -> dict[str, Any]:
    person_id = _meds_scope()
    dose = await store.get_dose(dose_id)
    if dose is None or (person_id is not None and dose["person_id"] != person_id):
        raise HTTPException(status_code=404, detail="Doza nu există.")
    confirmed = await home.meds.confirm_dose(dose_id, by=_who())
    await hub.broadcast_state()
    return confirmed or {}


@app.post("/api/meds/confirm-now")
async def post_confirm_now() -> dict[str, Any]:
    """„Am luat pastila": confirmă toate dozele scadente acum ale vârstnicului (sau toate, pentru admin)."""
    person_id = _meds_scope()
    doses = await home.meds.confirm_doses(await home.meds.confirmable_doses(person_id), by=_who(), via="panel")
    await hub.broadcast_state()
    return {"ok": True, "confirmed": len(doses)}



@app.get("/api/meds/match")
async def get_meds_match(code: str = Query(..., min_length=4, max_length=64)) -> dict[str, Any]:
    """„Ce medicament țin în mână?": caută codul de bare scanat printre medicamentele vârstnicului."""
    return await _match_barcode(code, _meds_scope())


@app.post("/api/meds/barcode")
async def post_meds_barcode(request: Request) -> dict[str, Any]:
    """Poză cu cutia (corpul cererii = imaginea JPEG/PNG): Pi-ul citește codul de bare și caută medicamentul.
    Poza se procesează în memorie și nu se salvează."""
    person_id = _meds_scope()
    from edgeguard import barcode

    if not barcode.available():
        raise HTTPException(status_code=501, detail="Citirea codurilor de bare nu este disponibilă (lipsește OpenCV).")
    data = await request.body()
    if len(data) > barcode.MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail="Poza este prea mare.")
    codes = await asyncio.to_thread(barcode.decode_codes, data)
    if not codes:
        return {"code": None, "found": False}
    for code in codes:
        result = await _match_barcode(code, person_id)
        if result["found"]:
            return {"code": code, **result}
    return {"code": codes[0], "found": False}


async def _match_barcode(code: str, person_id: int | None) -> dict[str, Any]:
    from edgeguard.barcode import normalize_code

    wanted = normalize_code(code)
    meds = [m for m in await home.meds.active_meds(person_id) if m.get("barcode") and normalize_code(m["barcode"]) == wanted]
    if not meds:
        return {"found": False}
    med = meds[0]
    today = await home.meds.today_view(person_id)
    slots = [i for i in today["items"] if i["med_id"] == med["id"]]
    due_now = [i for i in slots if i["can_confirm"] and i["status"] != "taken"]
    upcoming = [i for i in slots if i["status"] == "upcoming" and not i["can_confirm"]]
    return {
        "found": True,
        "medication": med,
        "due_now": bool(due_now),
        "next_time": upcoming[0]["time"] if upcoming else None,
        "taken_today": [i["time"] for i in slots if i["status"] == "taken"],
    }


# =============================================================================
# Aplicația pentru telefon: asociere, gestionarea telefoanelor, SOS
# =============================================================================

@app.post("/api/devices/pair-code")
async def post_device_pair_code() -> dict[str, Any]:
    """Cod QR de asociere (5 minute, o singură folosire). Doar administratorul."""
    if not MOBILE_ENABLED:
        raise HTTPException(status_code=409, detail="Aplicația pentru telefon este oprită (EDGE_MOBILE_ENABLED).")
    import segno

    from edgeguard.devices import primary_ip

    code, ttl = devices.new_pair_code()
    base = f"http://{primary_ip()}:{os.environ.get('EDGE_PORT', '8000') or '8000'}"
    url = f"{base}/app/m/pair.html#{code}"
    return {
        "url": url,
        "base_url": base,
        "expires_in": ttl,
        "qr_svg": segno.make(url, error="m").svg_inline(scale=5, dark="#111", light="#fff", border=2),
    }


@app.post("/api/pair")
async def post_pair(body: DevicePairIn, request: Request) -> Any:
    """Telefonul scanează codul QR: primește cookie-ul dispozitivului (valabil un an)."""
    if not _is_mobile_request(request):
        raise HTTPException(status_code=404, detail="Asocierea se face doar de pe un telefon din rețeaua de acasă.")
    if not devices.consume_pair_code(body.code):
        raise HTTPException(status_code=403, detail="Cod QR expirat sau deja folosit. Generează altul din panou.")
    device, token = await devices.pair(body.name.strip(), body.mode)
    await store.insert_event(
        rule="device_paired", severity="info", message=f"Telefon asociat: {device['name']}", acknowledged=True
    )
    await hub.broadcast_state()
    response = JSONResponse({"ok": True, "device": device})
    response.set_cookie(
        DEVICE_COOKIE, token, max_age=365 * 24 * 3600, httponly=True, secure=False, samesite="strict", path="/"
    )
    return response


@app.get("/api/devices")
async def get_devices() -> dict[str, Any]:
    return {"devices": await store.list_devices(), "mobile_enabled": MOBILE_ENABLED}


@app.patch("/api/devices/{device_id}")
async def patch_device(device_id: int, body: DeviceModeIn) -> dict[str, Any]:
    await devices.set_mode(device_id, body.mode)
    await hub.broadcast_state()
    return {"ok": True}


@app.delete("/api/devices/{device_id}")
async def delete_device(device_id: int) -> dict[str, Any]:
    if not await devices.revoke(device_id):
        raise HTTPException(status_code=404, detail="Telefonul nu există.")
    # Conexiunile live deschise ale telefonului se închid imediat.
    for ws, acc in list(hub.ws_access.items()):
        if acc is not None and (acc.device or {}).get("id") == device_id:
            hub.ws_clients.discard(ws)
            hub.ws_access.pop(ws, None)
            with contextlib.suppress(Exception):
                await ws.close(code=1008, reason="Telefon dezasociat")
    await store.insert_event(rule="device_revoked", severity="info", message="Telefon dezasociat.", acknowledged=True)
    await hub.broadcast_state()
    return {"ok": True}


@app.get("/api/device/self")
async def get_device_self() -> dict[str, Any]:
    return {"device": access.device, "modes": list(DEVICE_MODES)}


@app.put("/api/device/self")
async def put_device_self(body: DeviceModeIn) -> dict[str, Any]:
    """Telefonul își alege singur modul: normal sau accesibil (comenzi vocale)."""
    if not access.is_device:
        raise HTTPException(status_code=409, detail="Disponibil doar pe un telefon asociat.")
    await devices.set_mode(access.device["id"], body.mode)
    return {"ok": True, "mode": body.mode}


@app.post("/api/sos")
async def post_sos() -> dict[str, Any]:
    """Buton / comandă vocală „Ajutor": alarmă critică pe panou (și notificările configurate)."""
    who = (access.session or {}).get("label") or (access.device or {}).get("name") or "panou"
    await hub.trigger_alert(
        rule="sos",
        severity="critical",
        message=f"SOS: {who} a cerut ajutor!",
        latch_relay=False,
        now_mono=time.monotonic(),
        details={"by": who, "device": (access.device or {}).get("name")},
    )
    await hub.broadcast_state()
    return {"ok": True}
