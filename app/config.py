"""Settings management: read/write from SQLite via simple key-value store.

Only global SMTP settings are stored here.
Per-line SIP and answering-machine settings live in SipLine rows.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from app.db.database import SessionLocal
from app.db.models import Setting

# ─────────────────────────── defaults ────────────────────────────────────────

DEFAULTS: dict[str, Any] = {
    # SMTP (global)
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_use_tls": "true",
    "smtp_use_ssl": "false",
    "smtp_username": "",
    "smtp_password": "",
    "email_from": "",
    # Call log retention
    "call_retention": "10",
}


# ─────────────────────────── helpers ─────────────────────────────────────────


def _get_db() -> Session:
    return SessionLocal()


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    db = _get_db()
    try:
        row = db.query(Setting).filter(Setting.key == key).first()
        if row is not None:
            return row.value
        return DEFAULTS.get(key, default)
    finally:
        db.close()


def set_setting(key: str, value: Any) -> None:
    db = _get_db()
    try:
        row = db.query(Setting).filter(Setting.key == key).first()
        if row:
            row.value = str(value)
        else:
            db.add(Setting(key=key, value=str(value)))
        db.commit()
    finally:
        db.close()


def get_all_settings() -> dict[str, str]:
    db = _get_db()
    try:
        rows = db.query(Setting).all()
        result: dict[str, str] = dict(DEFAULTS)
        for row in rows:
            result[row.key] = row.value if row.value is not None else ""
        return result
    finally:
        db.close()


def set_many_settings(data: dict[str, Any]) -> None:
    db = _get_db()
    try:
        for key, value in data.items():
            row = db.query(Setting).filter(Setting.key == key).first()
            if row:
                row.value = str(value)
            else:
                db.add(Setting(key=key, value=str(value)))
        db.commit()
    finally:
        db.close()


def init_defaults() -> None:
    """Write default values for any key not yet in the DB."""
    db = _get_db()
    try:
        existing = {row.key for row in db.query(Setting.key).all()}
        new_rows = [
            Setting(key=k, value=str(v))
            for k, v in DEFAULTS.items()
            if k not in existing
        ]
        if new_rows:
            db.add_all(new_rows)
            db.commit()
    finally:
        db.close()
