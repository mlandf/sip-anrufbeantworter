"""Sending mail must neither hang forever nor fail on unusual input."""
from __future__ import annotations

import threading
import unittest
from datetime import datetime
from unittest import mock

from tests.fakes import FakeSMTP

from app.email_sender import mailer


class MailerTest(unittest.TestCase):
    def server(self, **kwargs) -> FakeSMTP:
        server = FakeSMTP(**kwargs)
        self.addCleanup(server.close)
        return server

    def send(self, server: FakeSMTP, **overrides) -> dict:
        args = dict(caller="0151", timestamp=datetime(2026, 1, 1), duration=5.0,
                    recording_path=None, settings=server.settings(), recipients=["a@test.invalid"])
        args.update(overrides)
        return mailer.send_voicemail(**args)

    def test_silent_smtp_server_does_not_block(self) -> None:
        server = self.server(hang=True)
        result: dict = {}
        with mock.patch.object(mailer, "SMTP_TIMEOUT", 2, create=True):
            thread = threading.Thread(target=lambda: result.update(self.send(server)), daemon=True)
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive(), "send_voicemail hangs")
        self.assertEqual(result["failed"], ["a@test.invalid"])

    def test_braces_in_subject_template(self) -> None:
        server = self.server()
        result = self.send(server, subject_template="AB {Büro}: {caller} {")
        self.assertEqual(result["sent"], ["a@test.invalid"])

    def test_caller_is_html_escaped(self) -> None:
        html = mailer._build_html("<img src=x>", datetime(2026, 1, 1), 1.0)
        self.assertNotIn("<img", html)
