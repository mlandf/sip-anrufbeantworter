"""Health check endpoint for Uptime Kuma and other monitors."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check() -> JSONResponse:
    from app.sip import client as sip_client

    statuses = sip_client.get_status()
    uptime = sip_client.get_uptime_seconds()

    lines_total = len(statuses)
    lines_registered = sum(1 for s in statuses.values() if s.get("registered"))

    lines_detail = [
        {
            "id": lid,
            "name": s.get("name", f"Leitung {lid}"),
            "registered": s.get("registered", False),
            **({"error": s["error"]} if s.get("error") else {}),
        }
        for lid, s in sorted(statuses.items())
    ]

    if lines_registered > 0:
        overall = "ok"
        http_status = 200
    elif lines_total == 0:
        overall = "down"
        http_status = 503
    else:
        overall = "down"
        http_status = 503

    body = {
        "status": overall,
        "lines_total": lines_total,
        "lines_registered": lines_registered,
        "lines": lines_detail,
        "uptime_seconds": int(uptime),
        "public_ip": sip_client.get_public_ip(),
    }
    return JSONResponse(content=body, status_code=http_status)
