"""Registration must survive network outages without blocking the SIP port."""
from __future__ import annotations

import socket
import threading
import time
import unittest
from unittest import mock

from tests.base import SIP_PORT, LINE_ID, DbTestCase, client, status
from tests.fakes import FakeProvider, wait_for

from pyVoIP.VoIP import VoIPPhone


def port_is_free() -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("0.0.0.0", SIP_PORT))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def finishes(func, timeout: float = 45.0) -> bool:
    thread = threading.Thread(target=func, daemon=True)
    thread.start()
    thread.join(timeout)
    return not thread.is_alive()


class PyVoipPatchTest(unittest.TestCase):
    def setUp(self) -> None:
        client._patch_pyvoip_registration()
        self.provider = FakeProvider()
        self.addCleanup(self.provider.close)
        self.phone = self.new_phone()
        self.phone.start()

    def new_phone(self) -> VoIPPhone:
        return VoIPPhone(server="127.0.0.1", port=self.provider.port, username="u",
                         password="p", myIP="127.0.0.1", sipPort=SIP_PORT)

    def fail_renewal(self) -> None:
        sip = self.phone.sip
        sip.registerThread.cancel()
        sip.server = "does-not-exist.invalid"  # DNS failure, as at 2026-08-13 01:02
        self.assertTrue(finishes(sip.register))

    def test_dns_failure_on_renewal_releases_lock_and_port(self) -> None:
        self.fail_renewal()
        self.assertTrue(self.phone.sip.registration_error)
        self.assertTrue(finishes(self.phone.stop), "stop() hangs")
        self.assertTrue(port_is_free())
        again = self.new_phone()
        again.start()
        again.stop()

    def test_stop_returns_even_if_lock_was_leaked(self) -> None:
        time.sleep(1.5)  # receive loop is running
        self.phone.sip.NSD = False
        time.sleep(0.2)
        self.phone.sip.recvLock.acquire()  # nobody will ever release this
        self.assertTrue(finishes(self.phone.stop), "stop() hangs")
        self.assertTrue(port_is_free())

    def test_watchdog_detects_failed_and_stale_registration(self) -> None:
        client._check_registration(self.phone)  # healthy: no exception
        self.phone.sip.registered_at -= client.REGISTRATION_TIMEOUT + 1
        with self.assertRaises(RuntimeError):
            client._check_registration(self.phone)
        self.fail_renewal()
        with self.assertRaises(RuntimeError):
            client._check_registration(self.phone)
        self.phone.stop()


class LineLifecycleTest(DbTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.provider = FakeProvider()
        self.addCleanup(self.provider.close)
        self.addCleanup(client.stop_line, LINE_ID)
        self.add_line(self.provider.port)

    def registered(self) -> bool:
        return status().get("registered", False)

    def test_stop_releases_the_port(self) -> None:
        client.start_line(LINE_ID)
        self.assertTrue(wait_for(self.registered))
        client.stop_line(LINE_ID)
        self.assertTrue(port_is_free())

    def test_stop_during_registration_does_not_orphan_the_phone(self) -> None:
        self.provider.silent = True
        client.start_line(LINE_ID)
        self.assertTrue(wait_for(lambda: self.provider.registers > 0))
        threading.Timer(1.0, lambda: setattr(self.provider, "silent", False)).start()
        client.stop_line(LINE_ID)
        self.assertTrue(wait_for(port_is_free, 40))

    def test_concurrent_restarts_leave_exactly_one_working_line(self) -> None:
        client.start_line(LINE_ID)
        threads = [threading.Thread(target=client.restart_line, args=(LINE_ID,)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertTrue(wait_for(self.registered, 20))
        time.sleep(1)
        self.assertIsNone(status()["error"])
        alive = [t for t in threading.enumerate() if t.name == f"sip-line-{LINE_ID}"]
        self.assertEqual(len(alive), 1)
        client.stop_line(LINE_ID)
        self.assertTrue(port_is_free())

    def test_line_reconnects_after_registration_is_lost(self) -> None:
        real_wait = threading.Event.wait
        client.start_line(LINE_ID)
        self.assertTrue(wait_for(self.registered))
        before = self.provider.registers
        with mock.patch.object(client, "REGISTRATION_TIMEOUT", 2):
            self.assertTrue(wait_for(lambda: not self.registered(), 20), "outage not reported")
        self.assertIs(threading.Event.wait, real_wait)
        self.assertTrue(wait_for(self.registered, 45), "no reconnect")
        self.assertGreater(self.provider.registers, before)
