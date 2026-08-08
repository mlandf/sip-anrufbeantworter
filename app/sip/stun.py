"""
Minimal STUN Binding Request (RFC 5389) for NAT port discovery.

Used to find the external IP:port that a local RTP socket appears as
behind double-NAT, so the SDP can advertise the correct reachable port.
"""
from __future__ import annotations

import logging
import os
import socket
import struct

logger = logging.getLogger(__name__)

STUN_SERVERS = [
    ("stun.l.google.com", 19302),
    ("stun1.l.google.com", 19302),
    ("stun.cloudflare.com", 3478),
    ("stun.stunprotocol.org", 3478),
]

_MAGIC_COOKIE = 0x2112A442


def discover_external_address(
    local_port: int,
    timeout: float = 1.5,
) -> tuple[str, int] | None:
    """
    Send a STUN Binding Request from *local_port* (UDP, bound to 0.0.0.0).
    Returns (external_ip, external_port) or None if all servers fail.

    The socket is closed before returning so the caller can re-bind
    the same port (e.g. pyVoIP's RTPClient).
    """
    for stun_host, stun_port in STUN_SERVERS:
        sock: socket.socket | None = None
        try:
            stun_ip = socket.gethostbyname(stun_host)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except (AttributeError, OSError):
                pass
            sock.bind(("0.0.0.0", local_port))
            sock.settimeout(timeout)

            transaction_id = os.urandom(12)
            request = struct.pack("!HHI12s", 0x0001, 0, _MAGIC_COOKIE, transaction_id)
            sock.sendto(request, (stun_ip, stun_port))

            data, _ = sock.recvfrom(512)

            if len(data) < 20:
                continue

            resp_type = struct.unpack("!H", data[0:2])[0]
            if resp_type != 0x0101:
                continue

            result = _parse_mapped_address(data)
            if result:
                logger.info(
                    "STUN via %s: local port %d → external %s:%d",
                    stun_host, local_port, result[0], result[1],
                )
                return result

        except Exception as exc:
            logger.debug("STUN %s:%d failed: %s", stun_host, stun_port, exc)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    logger.warning("STUN: all servers failed for local port %d", local_port)
    return None


def _parse_mapped_address(data: bytes) -> tuple[str, int] | None:
    """Extract XOR-MAPPED-ADDRESS (preferred) or MAPPED-ADDRESS from STUN response."""
    offset = 20  # skip 20-byte header
    xor_result: tuple[str, int] | None = None
    fallback: tuple[str, int] | None = None

    while offset + 4 <= len(data):
        attr_type, attr_len = struct.unpack("!HH", data[offset : offset + 4])
        offset += 4
        attr_data = data[offset : offset + attr_len]

        if attr_type == 0x0020 and attr_len >= 8 and attr_data[1] == 0x01:  # XOR-MAPPED-ADDRESS IPv4
            port = struct.unpack("!H", attr_data[2:4])[0] ^ (_MAGIC_COOKIE >> 16)
            ip_int = struct.unpack("!I", attr_data[4:8])[0] ^ _MAGIC_COOKIE
            xor_result = (socket.inet_ntoa(struct.pack("!I", ip_int)), port)

        elif attr_type == 0x0001 and attr_len >= 8 and attr_data[1] == 0x01:  # MAPPED-ADDRESS IPv4
            port = struct.unpack("!H", attr_data[2:4])[0]
            fallback = (socket.inet_ntoa(attr_data[4:8]), port)

        # advance, 4-byte aligned
        offset += attr_len + (4 - attr_len % 4) % 4

    return xor_result or fallback
