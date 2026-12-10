"""Fixture-uri pytest izolate pentru suita EdgeGuard (fără hardware și fără acces la internet)."""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

import httpx
import pytest
import pytest_asyncio

REPO_ROOT = Path(__file__).resolve().parent.parent

# Plasă de siguranță: setate înainte de ORICE import `edgeguard.*` (inclusiv importurile de la nivel de
# modul din teste, făcute la colectare). Altfel `edgeguard.config` ar citi căile implicite de producție
# (/var/lib/edge_guard/events.db, /opt/edge_guard/.env) și testele ar scrie în baza reală a panoului.
_SAFE_DIR = Path(tempfile.mkdtemp(prefix="edgeguard-tests-"))
os.environ["EDGE_SSD_MOUNT"] = str(_SAFE_DIR / "unmounted_ssd")
os.environ["EDGE_FALLBACK_DB"] = str(_SAFE_DIR / "events.db")
os.environ["EDGE_STATE_PATH"] = str(_SAFE_DIR / "runtime_state.json")
os.environ["EDGE_MOBILE_ENABLED"] = "false"  # nu prelua valoarea din /opt/edge_guard/.env
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TELEGRAM_CHAT_ID"] = ""
TEST_API_KEY = "test-edgeguard-api-key-2026"


class FakeMonotonicClock:
    """Ceas determinist pentru monkeypatch pe time.monotonic() în testele de reguli."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now: float = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


@pytest_asyncio.fixture
async def hub_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """Configurează variabilele de mediu izolate înainte de importul hub.py și dezactivează sonda de rețea."""
    ip_fwd_file = tmp_path / "ip_forward"
    ip_fwd_file.write_text("0\n", encoding="utf-8")

    monkeypatch.setenv("EDGE_API_KEY", TEST_API_KEY)
    monkeypatch.setenv("EDGE_SSD_MOUNT", str(tmp_path / "unmounted_ssd"))
    monkeypatch.setenv("EDGE_FALLBACK_DB", str(tmp_path / "events.db"))
    monkeypatch.setenv("EDGE_STATE_PATH", str(tmp_path / "runtime_state.json"))
    monkeypatch.setenv("EDGE_PROFILES_PATH", str(REPO_ROOT / "profiles.json"))
    monkeypatch.setenv("EDGE_IP_FORWARD_PATH", str(ip_fwd_file))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")

    # Import curat al modulului hub.py după setarea tuturor variabilelor de mediu
    sys.modules.pop("hub", None)
    hub_mod = importlib.import_module("hub")

    # Evită pauzele de 1s la verificarea /mnt/ssd în teste
    monkeypatch.setattr(hub_mod.time, "sleep", lambda _s: None)

    # Dezactivează sonda de rețea și apelurile HTTP externe spre /snapshot
    async def _noop_loop(stop_event: asyncio.Event) -> None:
        await stop_event.wait()

    async def _noop_snapshot(_rule: str, _severity: str) -> None:
        return None

    monkeypatch.setattr(hub_mod.hub, "active_net_probe_loop", _noop_loop)
    monkeypatch.setattr(hub_mod.hub, "alert_outbox_worker_loop", _noop_loop)
    monkeypatch.setattr(hub_mod.hub, "_request_snapshot_nonblocking", _noop_snapshot)

    await hub_mod.store.initialize()
    try:
        yield hub_mod
    finally:
        # Așteaptă eventualele task-uri background pornite de trigger_alert înainte de închiderea DB
        bg_tasks = list(hub_mod.hub._background_tasks)
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        await hub_mod.store.close()
        sys.modules.pop("hub", None)


@pytest.fixture
def make_client(hub_module: Any) -> Callable[[str, int], Any]:
    """Creează un httpx.AsyncClient cu ASGITransport și client=(host, port) explicit."""

    @asynccontextmanager
    async def _factory(host: str = "127.0.0.1", port: int = 1234) -> AsyncIterator[httpx.AsyncClient]:
        transport = httpx.ASGITransport(app=hub_module.app, client=(host, port))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client

    return _factory


@pytest.fixture
def fake_clock(hub_module: Any, monkeypatch: pytest.MonkeyPatch) -> FakeMonotonicClock:
    """Monkeypatch determinist pe hub.time.monotonic pentru testarea cooldown/histerezis/debounce."""
    clock = FakeMonotonicClock(1000.0)
    monkeypatch.setattr(hub_module.time, "monotonic", clock)
    hub_module.hub.last_activity_mono = clock.now
    return clock
