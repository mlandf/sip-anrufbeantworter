import logging
import os

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base

logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./data/sip_anrufbeantworter.db")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {},
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def migrate_db() -> None:
    """Add missing columns to existing tables (safe to run multiple times)."""
    migrations = [
        # call_logs additions
        ("ALTER TABLE call_logs ADD COLUMN line_id INTEGER", "call_logs.line_id"),
        ("ALTER TABLE call_logs ADD COLUMN line_name VARCHAR(100)", "call_logs.line_name"),
        # sip_lines additions
        ("ALTER TABLE sip_lines ADD COLUMN public_ip VARCHAR(100) DEFAULT ''", "sip_lines.public_ip"),
        ("ALTER TABLE sip_lines ADD COLUMN recording_enabled BOOLEAN DEFAULT 1", "sip_lines.recording_enabled"),
    ]
    with engine.connect() as conn:
        for sql, desc in migrations:
            try:
                conn.execute(text(sql))
                conn.commit()
                logger.info("Migration applied: %s", desc)
            except Exception:
                # Column already exists — safe to ignore
                pass


def init_db() -> None:
    """Create all tables and run migrations."""
    os.makedirs("data", exist_ok=True)
    Base.metadata.create_all(bind=engine)
    migrate_db()


def get_db() -> Session:
    """FastAPI dependency: yields a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
