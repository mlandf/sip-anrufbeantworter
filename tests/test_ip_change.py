"""After a forced disconnect (new public IP) the line must register again."""
from __future__ import annotations

from unittest import mock

from tests.base import LINE_ID, DbTestCase, client, status
from tests.fakes import FakeProvider, wait_for


class IpChangeTest(DbTestCase):
    def test_new_public_ip_triggers_new_registration(self) -> None:
        provider = FakeProvider()
        self.addCleanup(provider.close)
        self.add_line(provider.port, public_ip="")  # auto-detect
        address = ["192.0.2.1"]
        for name, value in (("_fetch_public_ip_https", lambda: address[0]),
                            ("PUBLIC_IP_REFRESH_INTERVAL", 1), ("_public_ip", None)):
            patcher = mock.patch.object(client, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(client.stop_all)

        def registered_with(ip: str) -> bool:
            phone = client._phones.get(LINE_ID)
            return bool(phone and phone.sip.myIP == ip and status().get("registered"))

        client.start_all()
        self.assertTrue(wait_for(lambda: registered_with("192.0.2.1"), 30))
        before = provider.registers
        address[0] = "192.0.2.2"
        self.assertTrue(wait_for(lambda: registered_with("192.0.2.2"), 30))
        self.assertGreater(provider.registers, before)
