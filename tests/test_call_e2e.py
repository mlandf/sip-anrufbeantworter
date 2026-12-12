"""A complete call: INVITE → answer → record → BYE → log entry → e-mail."""
from __future__ import annotations

import os
import socket
import time

from tests.base import SIP_PORT, LINE_ID, DbTestCase, SessionLocal, client, status
from tests.fakes import FakeProvider, FakeSMTP, send_voice, wait_for

from app.config import set_many_settings
from app.db.models import CallLog


class CallTest(DbTestCase):
    def test_voicemail_is_recorded_logged_and_mailed(self) -> None:
        provider, smtp = FakeProvider(), FakeSMTP()
        self.addCleanup(provider.close)
        self.addCleanup(smtp.close)
        self.addCleanup(client.stop_line, LINE_ID)
        set_many_settings(smtp.settings())
        os.makedirs("recordings", exist_ok=True)
        self.add_line(provider.port, ring_timeout=0, email_to="a@test.invalid")

        media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        media.bind(("127.0.0.1", 0))
        self.addCleanup(media.close)

        client.start_line(LINE_ID)
        self.assertTrue(wait_for(lambda: status().get("registered", False)))
        time.sleep(1.5)  # pyVoIP starts its receive loop one second after registering
        provider.invite(SIP_PORT, media.getsockname()[1])
        answer = provider.expect("SIP/2.0 200")
        provider.ack(SIP_PORT)
        rtp_port = int(answer.split("m=audio ")[1].split()[0])

        time.sleep(3)  # silence + beep
        send_voice(media, ("127.0.0.1", rtp_port), 3.0)
        provider.bye(SIP_PORT)

        self.assertTrue(wait_for(lambda: len(smtp.mails) == 1, 30), "no e-mail")
        db = SessionLocal()
        self.addCleanup(db.close)
        self.assertTrue(wait_for(lambda: db.query(CallLog).filter(CallLog.email_sent).count() == 1))
        entry = db.query(CallLog).one()
        self.assertEqual(entry.caller_id, "015100000000")
        self.assertGreater(os.path.getsize(entry.recording_path), 5000)


class InviteCopiesTest(DbTestCase):
    """Further INVITEs during a call: copies must not move the audio, re-INVITEs must."""

    def setUp(self) -> None:
        super().setUp()
        self.provider = FakeProvider()
        self.addCleanup(self.provider.close)
        self.addCleanup(client.stop_line, LINE_ID)
        self.add_line(self.provider.port, ring_timeout=30, recording_enabled=False)
        self.first, self.second = self.media_socket(), self.media_socket()

        client.start_line(LINE_ID)
        self.assertTrue(wait_for(lambda: status().get("registered", False)))
        time.sleep(1.5)
        self.provider.invite(SIP_PORT, self.port(self.first))
        answer = self.provider.expect("SIP/2.0 200")
        self.tag = ";tag=" + answer.split("\r\nTo: ")[1].split("\r\n")[0].split(";tag=")[1]
        self.provider.ack(SIP_PORT)
        time.sleep(0.5)  # pyVoIP marks the call as answered just after sending the 200

    def media_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        self.addCleanup(sock.close)
        return sock

    @staticmethod
    def port(sock: socket.socket) -> int:
        return sock.getsockname()[1]

    @staticmethod
    def packets(sock: socket.socket, seconds: float = 2.0) -> int:
        sock.setblocking(False)
        try:
            while True:
                sock.recv(2048)
        except BlockingIOError:
            pass
        sock.settimeout(0.2)
        count, deadline = 0, time.time() + seconds
        while time.time() < deadline:
            try:
                sock.recv(2048)
                count += 1
            except socket.timeout:
                pass
        return count

    def assert_normal_rate_on(self, sock: socket.socket) -> None:
        time.sleep(0.5)
        count = self.packets(sock)
        self.assertTrue(70 < count < 130, f"{count} packets in 2 s, expected about 100")

    def test_bye_is_confirmed_with_the_dialog_tag(self) -> None:
        """A 200 with another To tag does not match: TNG keeps repeating the BYE."""
        self.provider.bye(SIP_PORT, to_tag=self.tag)
        answer = self.provider.expect("SIP/2.0 200")
        self.assertIn("CSeq: 2 BYE", answer)
        self.assertEqual(answer.split("\r\nTo: ")[1].split("\r\n")[0], "<sip:u@127.0.0.1>" + self.tag)

    def test_forked_copy_is_rejected_and_audio_stays(self) -> None:
        """TNG sends a second INVITE (other branch and media port, no To tag)."""
        self.provider.invite(SIP_PORT, self.port(self.second), branch="fork")
        self.provider.expect("SIP/2.0 482")
        self.assert_normal_rate_on(self.first)

    def test_retransmitted_invite_is_answered_and_audio_stays(self) -> None:
        self.provider.invite(SIP_PORT, self.port(self.second))
        self.provider.expect("SIP/2.0 200")
        self.assert_normal_rate_on(self.first)

    def test_real_reinvite_moves_the_audio_at_normal_speed(self) -> None:
        self.provider.invite(SIP_PORT, self.port(self.second), cseq=3, to_tag=self.tag, branch="re")
        self.provider.expect("SIP/2.0 200")
        self.assert_normal_rate_on(self.second)
