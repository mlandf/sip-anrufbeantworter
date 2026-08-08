"""Settings API endpoints — global SMTP settings only.

Per-line SIP / answering-machine settings are managed via /api/lines.
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_all_settings, set_many_settings

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsPayload(BaseModel):
    # SMTP
    smtp_host: str = ""
    smtp_port: str = "587"
    smtp_use_tls: str = "true"
    smtp_use_ssl: str = "false"
    smtp_username: str = ""
    smtp_password: str = ""
    email_from: str = ""

    class Config:
        extra = "allow"  # accept unknown keys gracefully


@router.get("")
def read_settings() -> dict:
    return get_all_settings()


@router.post("")
def write_settings(payload: SettingsPayload) -> dict:
    data = payload.model_dump()
    set_many_settings(data)
    return {"status": "ok"}
