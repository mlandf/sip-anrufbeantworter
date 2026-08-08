"""Greeting file management endpoints."""
from __future__ import annotations

import os
from pathlib import Path

import aiofiles
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.config import get_setting, set_setting

GREETINGS_DIR = Path("greetings")
ALLOWED_EXTENSIONS = {".wav", ".mp3", ".pcm", ".ulaw", ".mulaw"}

router = APIRouter(prefix="/api/greetings", tags=["greetings"])


def _list_files() -> list[dict]:
    GREETINGS_DIR.mkdir(exist_ok=True)
    active = get_setting("greeting_file", "")
    files = []
    for p in sorted(GREETINGS_DIR.iterdir()):
        if p.suffix.lower() in ALLOWED_EXTENSIONS:
            files.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "size": p.stat().st_size,
                    "active": str(p) == active,
                }
            )
    return files


@router.get("")
def list_greetings() -> list[dict]:
    return _list_files()


@router.post("/upload")
async def upload_greeting(file: UploadFile = File(...)) -> dict:
    GREETINGS_DIR.mkdir(exist_ok=True)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Erlaubte Formate: WAV, MP3, PCM (roh, 16-bit 8kHz), ULAW/MULAW",
        )
    safe_name = Path(file.filename).name
    dest = GREETINGS_DIR / safe_name
    async with aiofiles.open(dest, "wb") as f:
        content = await file.read()
        await f.write(content)
    return {"status": "uploaded", "name": safe_name, "path": str(dest)}


@router.post("/activate")
def activate_greeting(body: dict) -> dict:
    name = body.get("name", "")
    if not name:
        raise HTTPException(status_code=400, detail="name required")
    path = GREETINGS_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    set_setting("greeting_file", str(path))
    return {"status": "activated", "path": str(path)}


@router.delete("/{name}")
def delete_greeting(name: str) -> dict:
    path = GREETINGS_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    active = get_setting("greeting_file", "")
    if str(path) == active:
        set_setting("greeting_file", "")
    os.remove(path)
    return {"status": "deleted"}


@router.get("/play/{name}")
def play_greeting(name: str) -> FileResponse:
    path = GREETINGS_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    suffix = path.suffix.lower()
    media_type = {".mp3": "audio/mpeg", ".ulaw": "audio/basic", ".mulaw": "audio/basic"}.get(suffix, "audio/wav")
    return FileResponse(path=str(path), media_type=media_type, filename=name)
