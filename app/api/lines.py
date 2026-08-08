"""CRUD API for SIP lines."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import SipLine

router = APIRouter(prefix="/api/lines", tags=["lines"])


class SipLinePayload(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None
    sip_username: Optional[str] = None
    sip_password: Optional[str] = None
    sip_display_name: Optional[str] = None
    sip_domain: Optional[str] = None
    proxy_server: Optional[str] = None
    proxy_port: Optional[int] = None
    registration_server: Optional[str] = None
    registration_port: Optional[int] = None
    registration_refresh: Optional[int] = None
    stun_enabled: Optional[bool] = None
    stun_server: Optional[str] = None
    stun_port: Optional[int] = None
    nat_refresh: Optional[int] = None
    outbound_proxy_mode: Optional[str] = None
    outbound_server: Optional[str] = None
    outbound_port: Optional[int] = None
    network_protocol: Optional[str] = None
    greeting_file: Optional[str] = None
    recording_enabled: Optional[bool] = None
    max_recording_duration: Optional[int] = None
    silence_timeout: Optional[int] = None
    ring_timeout: Optional[int] = None
    email_to: Optional[str] = None
    email_subject_template: Optional[str] = None

    class Config:
        extra = "allow"


@router.get("")
def list_lines(db: Session = Depends(get_db)) -> list[dict]:
    lines = db.query(SipLine).order_by(SipLine.id).all()
    return [line.to_dict() for line in lines]


@router.post("")
def create_line(payload: SipLinePayload, db: Session = Depends(get_db)) -> dict:
    line = SipLine()
    _apply_payload(line, payload)
    db.add(line)
    db.commit()
    db.refresh(line)
    return line.to_dict()


@router.get("/{line_id}")
def get_line(line_id: int, db: Session = Depends(get_db)) -> dict:
    line = db.query(SipLine).filter(SipLine.id == line_id).first()
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")
    return line.to_dict()


@router.put("/{line_id}")
def update_line(line_id: int, payload: SipLinePayload, db: Session = Depends(get_db)) -> dict:
    line = db.query(SipLine).filter(SipLine.id == line_id).first()
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")
    _apply_payload(line, payload)
    db.commit()
    db.refresh(line)
    return line.to_dict()


@router.delete("/{line_id}")
def delete_line(line_id: int, db: Session = Depends(get_db)) -> dict:
    line = db.query(SipLine).filter(SipLine.id == line_id).first()
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")
    # Stop the line if running
    try:
        from app.sip import client as sip_client
        sip_client.stop_line(line_id)
    except Exception:
        pass
    db.delete(line)
    db.commit()
    return {"status": "deleted"}


@router.post("/{line_id}/restart")
def restart_line(line_id: int, db: Session = Depends(get_db)) -> dict:
    line = db.query(SipLine).filter(SipLine.id == line_id).first()
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")
    try:
        from app.sip import client as sip_client
        sip_client.restart_line(line_id)
        return {"status": "restarting", "line_id": line_id}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ── helpers ────────────────────────────────────────────────────────────────────


def _apply_payload(line: SipLine, payload: SipLinePayload) -> None:
    """Write non-None fields from payload onto the ORM object."""
    data = payload.model_dump(exclude_none=True)
    for key, value in data.items():
        if hasattr(line, key):
            setattr(line, key, value)
