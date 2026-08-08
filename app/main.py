"""FastAPI application entry point."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import audio as audio_router
from app.api import calls as calls_router
from app.api import settings as settings_router
from app.api import lines as lines_router
from app.api import health as health_router
from app.config import init_defaults
from app.db.database import init_db

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Keep uvicorn/fastapi access logs at INFO to avoid noise
logging.getLogger("uvicorn.access").setLevel(logging.INFO)
logging.getLogger("uvicorn.error").setLevel(logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ANN001
    # Startup
    logger.info("Initialising database…")
    os.makedirs("data", exist_ok=True)
    os.makedirs("recordings", exist_ok=True)
    os.makedirs("greetings", exist_ok=True)
    init_db()
    init_defaults()

    logger.info("Starting SIP client (all lines)…")
    try:
        from app.sip import client as sip_client
        sip_client.start_all()
    except Exception as exc:
        logger.error("SIP client failed to start: %s", exc)

    yield

    # Shutdown
    logger.info("Stopping SIP client…")
    try:
        from app.sip import client as sip_client
        sip_client.stop_all()
    except Exception:
        pass


app = FastAPI(
    title="SIP Anrufbeantworter",
    version="2.0.0",
    lifespan=lifespan,
)

# ── routers ────────────────────────────────────────────────────────────────────
app.include_router(settings_router.router)
app.include_router(calls_router.router)
app.include_router(audio_router.router)
app.include_router(lines_router.router)
app.include_router(health_router.router)

# ── static UI ──────────────────────────────────────────────────────────────────
STATIC_DIR = Path(__file__).parent / "static"


@app.get("/", include_in_schema=False)
async def serve_ui() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
