"""Common setup: tests only ever touch a throw-away database and directory."""
from __future__ import annotations

import os
import tempfile
import unittest

_tmp = tempfile.mkdtemp(prefix="ab-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.chdir(_tmp)  # recordings/, greetings/ and data/ are relative paths

from app.db.database import SessionLocal, engine, init_db  # noqa: E402
from app.db.models import Base, SipLine  # noqa: E402
from app.sip import client  # noqa: E402

# line id 101 → SIP port 5180, RTP 30000-30199: clear of the productive line 1
LINE_ID = 101
SIP_PORT = 5080 + LINE_ID - 1


class DbTestCase(unittest.TestCase):
    def setUp(self) -> None:
        Base.metadata.drop_all(bind=engine)
        init_db()

    def add_line(self, provider_port: int, **fields) -> None:
        values = dict(
            id=LINE_ID, name="Test", sip_username="u", sip_password="p",
            sip_domain="127.0.0.1", proxy_port=provider_port, public_ip="127.0.0.1",
        )
        values.update(fields)
        db = SessionLocal()
        db.add(SipLine(**values))
        db.commit()
        db.close()


def status() -> dict:
    return client.get_line_status(LINE_ID)
