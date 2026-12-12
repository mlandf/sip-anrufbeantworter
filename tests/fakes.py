"""Minimal fake SIP provider and SMTP server, bound to 127.0.0.1 only."""
from __future__ import annotations

import queue
import socket
import struct
import threading
import time


def wait_for(predicate, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _headers(message: str) -> dict:
    head = message.split("\r\n\r\n", 1)[0].split("\r\n")[1:]
    return dict(line.split(": ", 1) for line in head if ": " in line)


class FakeProvider:
    """Answers REGISTER with 200 OK; everything else is queued for the test."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.silent = False
        self.registers = 0
        self.messages: queue.Queue = queue.Queue()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                data, addr = self.sock.recvfrom(8192)
            except OSError:
                return
            text = data.decode(errors="replace")
            if text.startswith("REGISTER"):
                self.registers += 1
                if self.silent:
                    continue
                headers = _headers(text)
                echoed = "".join(f"{k}: {headers[k]}\r\n" for k in ("Via", "From", "To", "Call-ID", "CSeq"))
                self.sock.sendto(f"SIP/2.0 200 OK\r\n{echoed}Content-Length: 0\r\n\r\n".encode(), addr)
            elif text.strip():
                self.messages.put(text)

    def expect(self, start: str, timeout: float = 15.0) -> str:
        deadline = time.time() + timeout
        while True:
            message = self.messages.get(timeout=max(0.1, deadline - time.time()))
            if message.startswith(start):
                return message

    def _request(self, method: str, phone_port: int, cseq: int, to_tag: str = "", body: str = "",
                 branch: str = "") -> None:
        content_type = "Content-Type: application/sdp\r\n" if body else ""
        message = (
            f"{method} sip:u@127.0.0.1:{phone_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch=z9hG4bKtest{cseq}{method}{branch}\r\n"
            "Max-Forwards: 70\r\n"
            f"From: <sip:015100000000@127.0.0.1>;tag=caller\r\n"
            f"To: <sip:u@127.0.0.1>{to_tag}\r\n"
            "Call-ID: test-call@127.0.0.1\r\n"
            f"CSeq: {cseq} {method}\r\n"
            f"Contact: <sip:015100000000@127.0.0.1:{self.port}>\r\n"
            f"{content_type}Content-Length: {len(body)}\r\n\r\n{body}"
        )
        self.sock.sendto(message.encode(), ("127.0.0.1", phone_port))

    def invite(self, phone_port: int, media_port: int, cseq: int = 1, to_tag: str = "", branch: str = "") -> None:
        sdp = (
            "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=test\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
            f"m=audio {media_port} RTP/AVP 8 101\r\n"
            "a=rtpmap:8 PCMA/8000\r\na=rtpmap:101 telephone-event/8000\r\na=sendrecv\r\n"
        )
        self._request("INVITE", phone_port, cseq, to_tag, sdp, branch)

    def ack(self, phone_port: int) -> None:
        self._request("ACK", phone_port, 1)

    def bye(self, phone_port: int, to_tag: str = "") -> None:
        self._request("BYE", phone_port, 2, to_tag)

    def close(self) -> None:
        self.sock.close()


def send_voice(sock: socket.socket, addr: tuple, seconds: float) -> None:
    """Send a loud square wave as PCMA RTP packets in real time."""
    payload = (bytes([0x2A]) * 8 + bytes([0xAA]) * 8) * 10  # 160 bytes = 20 ms
    for seq in range(int(seconds * 50)):
        header = struct.pack("!BBHII", 0x80, 8, seq, seq * 160, 1234)
        sock.sendto(header + payload, addr)
        time.sleep(0.02)


class FakeSMTP:
    """Accepts mail and stores it. With hang=True it never says anything."""

    def __init__(self, hang: bool = False) -> None:
        self.hang = hang
        self.mails: list[str] = []
        self._open: list[socket.socket] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self._open.append(conn)
            if not self.hang:
                threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn: socket.socket) -> None:
        stream = conn.makefile("rb")
        conn.sendall(b"220 fake\r\n")
        for line in stream:
            command = line[:4].upper()
            if command == b"DATA":
                conn.sendall(b"354 go\r\n")
                body = []
                for data in stream:
                    if data == b".\r\n":
                        break
                    body.append(data.decode(errors="replace"))
                self.mails.append("".join(body))
            if command == b"QUIT":
                conn.sendall(b"221 bye\r\n")
                break
            conn.sendall(b"250 ok\r\n")
        conn.close()

    def settings(self) -> dict:
        return {
            "smtp_host": "127.0.0.1", "smtp_port": str(self.port),
            "smtp_use_tls": "false", "smtp_use_ssl": "false",
            "smtp_username": "", "smtp_password": "", "email_from": "ab@test.invalid",
        }

    def close(self) -> None:
        for conn in self._open:
            conn.close()
        self.sock.close()
