import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, select
from starlette.middleware.sessions import SessionMiddleware

from app.config import Settings, get_settings
from app.context import AppContext
from app.db import SessionLocal, init_engine
from app.iot import build_transport
from app.iot.base import DeviceTransport
from app.models import Telemetry
from app.routers import api, auth, pages
from app.schemas import TelemetryOut
from app.services.broadcaster import Broadcaster
from app.services.ingest import Ingestor
from app.services.notifier import EmailNotifier
from app.services.state import DeviceState

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


def _restore_state(state: DeviceState) -> None:
    with SessionLocal() as s:
        last = s.scalars(
            select(Telemetry)
            .where(Telemetry.device_id == state.device_id)
            .order_by(Telemetry.ts.desc())
            .limit(1)
        ).first()
        if last:
            state.telemetry = TelemetryOut.model_validate(last).model_dump(mode="json")


def _purge_old(days: int) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=days)
    with SessionLocal() as s:
        n = s.execute(delete(Telemetry).where(Telemetry.ts < cutoff)).rowcount
        s.commit()
        return n or 0


async def _housekeeping(ctx: AppContext) -> None:
    """Purge old telemetry and notify dashboards when the device goes silent."""
    last_online = ctx.state.online
    tick = 0
    while True:
        await asyncio.sleep(10)
        tick += 1
        if ctx.state.online != last_online:
            last_online = ctx.state.online
            await ctx.ingestor.publish_status()
        if tick % 360 == 0:  # hourly
            n = await asyncio.to_thread(_purge_old, ctx.settings.telemetry_retention_days)
            if n:
                log.info("Purged %d old telemetry rows", n)


def create_app(settings: Settings | None = None, transport: DeviceTransport | None = None):
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_engine(settings.database_url)
        state = DeviceState(settings.device_id, settings.device_offline_after_s)
        await asyncio.to_thread(_restore_state, state)
        broadcaster = Broadcaster()
        ingestor = Ingestor(state, broadcaster, EmailNotifier(settings))
        tr = transport or build_transport(settings)
        ctx = AppContext(settings, tr, broadcaster, state, ingestor)
        app.state.ctx = ctx

        reported = await tr.reported_state()
        state.led = reported.get("led", state.led)
        state.firmware = reported.get("fw", state.firmware)

        await tr.start(ingestor.handle)
        hk = asyncio.create_task(_housekeeping(ctx))
        log.info("Started in %s mode for device %s", settings.iot_mode, settings.device_id)
        try:
            yield
        finally:
            hk.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hk
            await tr.stop()

    app = FastAPI(title="Smart Monitor", version="2.0.0", lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="sm_session",
        max_age=7 * 24 * 3600,
        same_site="strict",
        https_only=settings.secure_cookies,
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(pages.router)
    app.include_router(auth.router)
    app.include_router(api.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True}

    return app


def __getattr__(name: str):
    # Lets `uvicorn app.main:app` work while keeping imports side-effect free for tests.
    if name == "app":
        return create_app()
    raise AttributeError(name)
