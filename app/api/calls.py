"""Call log API endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import CallLog
from app.sip import client as sip_client

router = APIRouter(prefix="/api", tags=["calls"])


@router.get("/calls")
def list_calls(
    limit: int = 20,
    line_id: int | None = None,
    db: Session = Depends(get_db),
) -> list[dict]:
    q = db.query(CallLog).order_by(CallLog.timestamp.desc())
    if line_id is not None:
        q = q.filter(CallLog.line_id == line_id)
    rows = q.limit(limit).all()
    return [r.to_dict() for r in rows]


@router.get("/calls/{call_id}/recording")
def get_recording(call_id: int, db: Session = Depends(get_db)) -> FileResponse:
    row = db.query(CallLog).filter(CallLog.id == call_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Call not found")
    if not row.recording_path:
        raise HTTPException(status_code=404, detail="No recording for this call")
    import os
    if not os.path.exists(row.recording_path):
        raise HTTPException(status_code=404, detail="Recording file missing on disk")
    ext = os.path.splitext(row.recording_path)[1].lower()
    media_type = "audio/mpeg" if ext == ".mp3" else "audio/wav"
    filename = f"voicemail_{call_id}{ext}"
    return FileResponse(path=row.recording_path, media_type=media_type, filename=filename)


@router.delete("/calls/{call_id}/recording")
def delete_call_recording(call_id: int, db: Session = Depends(get_db)) -> dict:
    """Delete only the recording file; keep the call log entry (sets recording_path=null)."""
    row = db.query(CallLog).filter(CallLog.id == call_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Call not found")
    if not row.recording_path:
        raise HTTPException(status_code=404, detail="No recording for this call")
    import os
    try:
        os.remove(row.recording_path)
    except FileNotFoundError:
        pass
    row.recording_path = None
    db.commit()
    return {"status": "recording_deleted"}


@router.delete("/calls")
def delete_all_calls(db: Session = Depends(get_db)) -> dict:
    """Delete all call log entries and their recording files."""
    import os
    rows = db.query(CallLog).all()
    count = len(rows)
    for row in rows:
        if row.recording_path:
            try:
                os.remove(row.recording_path)
            except FileNotFoundError:
                pass
        db.delete(row)
    db.commit()
    return {"status": "deleted", "count": count}


@router.delete("/calls/{call_id}")
def delete_call(call_id: int, db: Session = Depends(get_db)) -> dict:
    row = db.query(CallLog).filter(CallLog.id == call_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Call not found")
    if row.recording_path:
        import os
        try:
            os.remove(row.recording_path)
        except FileNotFoundError:
            pass
    db.delete(row)
    db.commit()
    return {"status": "deleted"}


@router.get("/status")
def get_status() -> dict:
    """Aggregated SIP status (for backwards compatibility)."""
    statuses = sip_client.get_status()
    registered_count = sum(1 for s in statuses.values() if s.get("registered"))
    any_registered = registered_count > 0
    return {
        "registered": any_registered,
        "lines": statuses,
        "lines_registered": registered_count,
        "lines_total": len(statuses),
    }


@router.post("/sip/restart")
def restart_sip() -> dict:
    try:
        sip_client.restart_all()
        return {"status": "restarting"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
