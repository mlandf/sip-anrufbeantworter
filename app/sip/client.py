"""
SIP client — multi-line manager using pyVoIP.

Public API
----------
start_all()         – start all enabled lines from DB
stop_all()          – stop all running lines
start_line(id)      – start a single line
stop_line(id)       – stop a single line
restart_line(id)    – stop + start a single line
restart_all()       – stop + start all enabled lines
get_status()        – return dict keyed by line_id
get_line_status(id) – return status dict for one line
get_public_ip()     – return currently cached public IP (or None)
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── internal state ─────────────────────────────────────────────────────────────

_phones: dict[int, Any] = {}
_threads: dict[int, threading.Thread] = {}
_stop_events: dict[int, threading.Event] = {}
_statuses: dict[int, dict] = {}
_lock = threading.Lock()
# Serialises start/stop/restart per line (IP watcher and API may race)
_line_locks: dict[int, threading.RLock] = {}
_start_time: float = time.time()

# Public IP cache (shared across all lines that use auto-detection)
_public_ip: Optional[str] = None
_public_ip_lock = threading.Lock()
_ip_watcher_thread: Optional[threading.Thread] = None
_ip_watcher_stop = threading.Event()

# How often to re-check the public IP (seconds). After a forced disconnect the
# line is unreachable until the new address has been noticed.
PUBLIC_IP_REFRESH_INTERVAL = 60

# pyVoIP renews the registration every 115 s. Without a successful renewal for
# this long, the line is considered dead and gets reconnected.
REGISTRATION_TIMEOUT = 300

# Services queried in order; first successful response wins.
IP_ECHO_URLS = [
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
]


# ── public API ─────────────────────────────────────────────────────────────────


def start_all() -> None:
    """Start all enabled SIP lines from the database and the IP watcher."""
    global _start_time
    _start_time = time.time()

    _start_ip_watcher()

    from app.db.database import SessionLocal
    from app.db.models import SipLine
    db = SessionLocal()
    try:
        lines = db.query(SipLine).filter(SipLine.enabled == True).all()  # noqa: E712
        ids = [line.id for line in lines]
    finally:
        db.close()

    for line_id in ids:
        start_line(line_id)


def stop_all() -> None:
    """Stop all running SIP lines and the IP watcher."""
    _stop_ip_watcher()
    with _lock:
        ids = list(_stop_events.keys())
    for line_id in ids:
        stop_line(line_id)


def _line_lock(line_id: int) -> threading.RLock:
    with _lock:
        return _line_locks.setdefault(line_id, threading.RLock())


def start_line(line_id: int) -> None:
    """Start a single SIP line in a background thread."""
    with _line_lock(line_id):
        _start_line_locked(line_id)


def _start_line_locked(line_id: int) -> None:
    stop_line(line_id)

    stop_ev = threading.Event()
    with _lock:
        _stop_events[line_id] = stop_ev
        _statuses[line_id] = {
            "name": "",
            "registered": False,
            "error": None,
            "server": "",
            "username": "",
            "since": None,
        }

    t = threading.Thread(
        target=_run_loop,
        args=(line_id, stop_ev),
        daemon=True,
        name=f"sip-line-{line_id}",
    )
    with _lock:
        _threads[line_id] = t
    t.start()
    logger.info("SIP line %d thread started.", line_id)


def stop_line(line_id: int) -> None:
    """Stop a single SIP line and wait until its socket is released."""
    with _line_lock(line_id):
        with _lock:
            ev = _stop_events.pop(line_id, None)
            thread = _threads.pop(line_id, None)
        if ev is not None:
            ev.set()
        if thread is not None:
            thread.join(timeout=90)
            if thread.is_alive():
                logger.error("SIP line %d: thread did not stop within 90 s.", line_id)
        logger.info("SIP line %d stopped.", line_id)


def restart_line(line_id: int) -> None:
    with _line_lock(line_id):
        stop_line(line_id)
        time.sleep(1)
        start_line(line_id)


def restart_all() -> None:
    stop_all()
    time.sleep(1)
    start_all()


def get_status() -> dict:
    """Return {line_id: status_dict} for all known lines."""
    with _lock:
        return {lid: dict(s) for lid, s in _statuses.items()}


def get_line_status(line_id: int) -> dict:
    with _lock:
        return dict(_statuses.get(line_id, {}))


def get_uptime_seconds() -> float:
    return time.time() - _start_time


def get_public_ip() -> Optional[str]:
    """Return the currently cached public IP, or None if not yet fetched."""
    with _public_ip_lock:
        return _public_ip


# ── IP watcher ─────────────────────────────────────────────────────────────────


def _start_ip_watcher() -> None:
    global _ip_watcher_thread
    _ip_watcher_stop.clear()
    _ip_watcher_thread = threading.Thread(
        target=_ip_watcher_loop,
        daemon=True,
        name="public-ip-watcher",
    )
    _ip_watcher_thread.start()
    logger.info("Public IP watcher started (refresh every %d s).", PUBLIC_IP_REFRESH_INTERVAL)


def _stop_ip_watcher() -> None:
    _ip_watcher_stop.set()


def _ip_watcher_loop() -> None:
    """Periodically fetch public IP via HTTPS; restart SIP lines if it changes."""
    global _public_ip

    while not _ip_watcher_stop.is_set():
        new_ip = _fetch_public_ip_https()

        if new_ip:
            with _public_ip_lock:
                old_ip = _public_ip
                changed = old_ip != new_ip
                _public_ip = new_ip

            if changed:
                if old_ip is None:
                    logger.info("Public IP detected: %s — restarting SIP lines with correct IP", new_ip)
                else:
                    logger.warning("Public IP changed: %s → %s — restarting all SIP lines", old_ip, new_ip)
                # Always restart on first detection and on change
                _restart_auto_ip_lines()
        else:
            logger.warning("Could not determine public IP — will retry in %d s", PUBLIC_IP_REFRESH_INTERVAL)

        # Sleep in small increments so stop is responsive
        for _ in range(PUBLIC_IP_REFRESH_INTERVAL * 2):
            if _ip_watcher_stop.is_set():
                return
            time.sleep(0.5)


def _fetch_public_ip_https() -> Optional[str]:
    """Query IP-echo services over HTTPS. Returns the first successful result."""
    import urllib.request
    import urllib.error

    for url in IP_ECHO_URLS:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                ip = resp.read().decode().strip()
                if ip and _is_valid_ipv4(ip):
                    logger.debug("Public IP from %s: %s", url, ip)
                    return ip
        except Exception as exc:
            logger.debug("IP echo %s failed: %s", url, exc)

    return None


def _is_valid_ipv4(s: str) -> bool:
    parts = s.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def _restart_auto_ip_lines() -> None:
    """Restart lines that rely on auto-detected public IP (no manual override)."""
    from app.db.database import SessionLocal
    from app.db.models import SipLine
    db = SessionLocal()
    try:
        lines = db.query(SipLine).filter(SipLine.enabled == True).all()  # noqa: E712
        auto_ids = [
            line.id for line in lines
            if not (line.public_ip or "").strip()
        ]
    finally:
        db.close()

    for line_id in auto_ids:
        logger.info("Restarting SIP line %d due to IP change.", line_id)
        threading.Thread(
            target=restart_line,
            args=(line_id,),
            daemon=True,
            name=f"restart-line-{line_id}",
        ).start()


# ── internals ──────────────────────────────────────────────────────────────────


def _get_local_ip(remote_host: str) -> str:
    """Determine the local IP used to reach remote_host."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((remote_host, 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception as exc:
        logger.warning("Could not determine local IP: %s — using 0.0.0.0", exc)
        return "0.0.0.0"


def _resolve_my_ip(public_ip_override: str, server: str, line_id: int) -> str:
    """
    Determine the IP to advertise in SDP.
    Priority: manual override > HTTPS-fetched public IP > local IP
    """
    if public_ip_override:
        logger.info("SIP line %d: using manually configured public IP: %s", line_id, public_ip_override)
        return public_ip_override

    cached = get_public_ip()
    if cached:
        logger.info("SIP line %d: using auto-detected public IP: %s", line_id, cached)
        return cached

    # Fall back to local IP — warn the user
    local = _get_local_ip(server)
    logger.warning(
        "SIP line %d: public IP not yet available — using local IP %s. "
        "If behind NAT, audio may not work until public IP is fetched.",
        line_id, local,
    )
    return local


def _make_callback(line_id: int):
    def callback(call):
        from app.sip.call_handler import handle_incoming_call
        handle_incoming_call(call, line_id)
    return callback


def _run_loop(line_id: int, stop_ev: threading.Event) -> None:
    """Keep a single SIP line connected. Reconnects on failure every 30 s."""
    while not stop_ev.is_set():
        try:
            _connect_line(line_id, stop_ev)
        except Exception as exc:
            logger.error("SIP line %d connect error: %s", line_id, exc)
            with _lock:
                if line_id in _statuses:
                    _statuses[line_id]["registered"] = False
                    _statuses[line_id]["error"] = str(exc)

        for _ in range(60):
            if stop_ev.is_set():
                return
            time.sleep(0.5)

        if stop_ev.is_set():
            return
        logger.info("SIP line %d: attempting reconnect…", line_id)


def _patch_pyvoip_rtp_symmetric() -> None:
    """
    Monkey-patch pyVoIP's RTPClient so that RTP is sent FROM the same socket
    that is bound to inPort (sin), not from a separate unbound socket (sout).

    Many SIP carriers (including TNG) use symmetric RTP (RFC 4961): they reply
    to the source address:port of the first packet they receive, ignoring the
    SDP m=audio port entirely.  With the default two-socket design, pyVoIP sends
    from an OS-assigned ephemeral port (e.g. 31100) while the SDP advertises a
    different inPort (e.g. 10103).  The carrier sends back to the ephemeral port,
    which has no NAT port-forward → packets are dropped, recv() returns silence.

    Fix: after start(), set sout = sin so that outbound RTP leaves from inPort.
    The carrier then replies to inPort, which has a port-forward and an active
    listener.
    """
    import pyVoIP.RTP as _rtp

    if getattr(_rtp.RTPClient, "_sout_patched", False):
        return  # already patched (called once per process)

    _orig_start = _rtp.RTPClient.start

    def _patched_start(self) -> None:
        # pyVoIP calls start() again on a re-INVITE. A second transmitter thread
        # would share the audio buffer and play the greeting at double speed.
        if getattr(self, "_started", False):
            return
        _orig_start(self)
        self._started = True
        # Replace the unbound send-socket with the bound receive-socket so that
        # outbound packets leave from self.inPort, enabling symmetric-RTP peers.
        self.sout = self.sin
        logger.debug("RTP symmetric-patch: sout=sin (inPort=%d)", self.inPort)

    _rtp.RTPClient.start = _patched_start
    _rtp.RTPClient._sout_patched = True
    logger.info("pyVoIP RTPClient patched for symmetric RTP (sout=sin)")


def _patch_pyvoip_invite_copies() -> None:
    """
    Monkey-patch pyVoIP 1.6.4: every further INVITE of a running call was treated
    as a re-INVITE and redirected our audio to the address in its SDP.

    TNG sends the initial INVITE twice (different branch and media port, no To
    tag) but only uses the media leg we answered first, so the caller heard the
    greeting for one second only. Only an INVITE with a To tag is a re-INVITE.
    """
    from pyVoIP.VoIP import VoIPCall

    if getattr(VoIPCall, "_invite_patched", False):
        return

    _orig_renegotiate = VoIPCall.renegotiate

    def _patched_renegotiate(self, request) -> None:  # noqa: ANN001
        if request.headers["To"]["tag"]:
            _orig_renegotiate(self, request)
            return
        if request.headers["Via"][0].get("branch") == self.request.headers["Via"][0].get("branch"):
            # Retransmission: repeat the answer, keep the media destination.
            response = self.sip.gen_answer(request, self.session_id, self.gen_ms(), self.sendmode)
        else:
            # Second copy of the same request (RFC 3261, 8.2.2.2).
            response = self.sip.gen_busy(request).replace("486 Busy Here", "482 Loop Detected", 1)
            logger.info("Rejected a second copy of the INVITE with 482")
        self.sip.out.sendto(response.encode("utf8"), (self.phone.server, self.phone.port))

    VoIPCall.renegotiate = _patched_renegotiate
    VoIPCall._invite_patched = True


def _patch_pyvoip_ok_tag() -> None:
    """
    Monkey-patch pyVoIP 1.6.4: the 200 OK for a BYE carried a new random To tag
    instead of the dialog's, so TNG did not accept it and kept repeating the BYE.
    """
    import pyVoIP.SIP as _sip

    if getattr(_sip.SIPClient, "_ok_tag_patched", False):
        return

    _orig_gen_ok = _sip.SIPClient.gen_ok

    def _patched_gen_ok(self, request) -> str:  # noqa: ANN001
        response = _orig_gen_ok(self, request)
        to = request.headers["To"]
        if to["tag"]:
            line = f"\r\nTo: {to['raw']};tag="
            head, rest = response.split(line, 1)
            response = head + line + to["tag"] + rest[rest.index("\r\n"):]
        return response

    _sip.SIPClient.gen_ok = _patched_gen_ok
    _sip.SIPClient._ok_tag_patched = True


def _patch_pyvoip_registration() -> None:
    """
    Monkey-patch two lock/socket leaks in pyVoIP 1.6.4's SIPClient.

    register() and deregister() acquire recvLock and do not release it when they
    raise (e.g. DNS failure during the nightly reconnect of the router). A failed
    renewal therefore ends registration for good, and the next stop() blocks
    forever in deregister() without closing the SIP socket, so every reconnect
    fails with "Address already in use".
    """
    import pyVoIP.SIP as _sip

    if getattr(_sip.SIPClient, "_registration_patched", False):
        return

    _orig_register = _sip.SIPClient.register

    def _release(client) -> None:
        if client.recvLock.locked():
            client.recvLock.release()

    def _patched_register(self) -> bool:
        try:
            result = _orig_register(self)
        except Exception as exc:
            _release(self)
            if self.registerThread is None:
                raise  # initial registration: let phone.start() fail
            # Renewal runs in a Timer thread: flag it for the line's watchdog.
            self.registration_error = str(exc) or type(exc).__name__
            logger.warning("SIP registration renewal failed: %s", self.registration_error)
            return False
        self.registered_at = time.monotonic()
        self.registration_error = None
        return result

    def _patched_stop(self) -> None:
        self.NSD = False
        try:
            if self.registerThread:
                self.registerThread.cancel()
                # pyVoIP may have leaked the lock elsewhere: never block on it.
                if not self.recvLock.acquire(timeout=10):
                    logger.warning("SIP lock stuck — releasing it to deregister")
                _release(self)
                self.deregister()
        except Exception as exc:
            _release(self)
            logger.warning("SIP deregistration failed: %s", exc)
        finally:
            self._close_sockets()

    _sip.SIPClient.register = _patched_register
    _sip.SIPClient.stop = _patched_stop
    _sip.SIPClient._registration_patched = True


def _check_registration(phone) -> None:
    """Raise if the phone's registration is no longer being renewed."""
    sip = phone.sip
    if sip.registration_error:
        raise RuntimeError(f"Registration lost: {sip.registration_error}")
    if time.monotonic() - sip.registered_at > REGISTRATION_TIMEOUT:
        raise RuntimeError("Registration lost: no successful renewal")


def _connect_line(line_id: int, stop_ev: threading.Event) -> None:
    from pyVoIP.VoIP import VoIPPhone  # type: ignore

    _patch_pyvoip_rtp_symmetric()
    _patch_pyvoip_registration()
    _patch_pyvoip_invite_copies()
    _patch_pyvoip_ok_tag()

    from app.db.database import SessionLocal
    from app.db.models import SipLine

    db = SessionLocal()
    try:
        line = db.query(SipLine).filter(SipLine.id == line_id).first()
        if not line:
            logger.warning("SIP line %d not found in DB.", line_id)
            stop_ev.wait()
            return
        name = line.name
        server = line.sip_domain or ""
        username = line.sip_username or ""
        password = line.sip_password or ""
        port = line.proxy_port or 5060
        public_ip_override = (line.public_ip or "").strip()
    finally:
        db.close()

    with _lock:
        if line_id in _statuses:
            _statuses[line_id]["name"] = name

    if not server or not username or not password:
        with _lock:
            if line_id in _statuses:
                _statuses[line_id]["registered"] = False
                _statuses[line_id]["error"] = "SIP credentials not configured."
                _statuses[line_id]["server"] = server
                _statuses[line_id]["username"] = username
        logger.warning("SIP line %d not started: credentials missing.", line_id)
        stop_ev.wait()
        return

    sip_port = 5080 + line_id - 1
    rtp_low = 10000 + (line_id - 1) * 200
    rtp_high = rtp_low + 199

    advertised_ip = _resolve_my_ip(public_ip_override, server, line_id)
    logger.info(
        "SIP line %d: connecting to %s:%d as %s (bind=0.0.0.0, SDP-IP=%s)",
        line_id, server, port, username, advertised_ip,
    )

    # Always bind to 0.0.0.0 — the container cannot bind to the public IP.
    # Patch sip.myIP *after* start() so the socket binds to 0.0.0.0 but
    # SDP/Contact headers in subsequent messages use the public IP.
    phone = VoIPPhone(
        server=server,
        port=port,
        username=username,
        password=password,
        callCallback=_make_callback(line_id),
        myIP="0.0.0.0",
        sipPort=sip_port,
        rtpPortLow=rtp_low,
        rtpPortHigh=rtp_high,
    )
    phone.start()
    # This thread owns the phone: it must be stopped however we leave.
    try:
        if advertised_ip and advertised_ip != "0.0.0.0":
            phone.sip.myIP = advertised_ip
            logger.debug("SIP line %d: patched sip.myIP to %s after start", line_id, advertised_ip)

        with _lock:
            _phones[line_id] = phone
            if line_id in _statuses:
                _statuses[line_id]["registered"] = True
                _statuses[line_id]["error"] = None
                _statuses[line_id]["server"] = f"{server}:{port}"
                _statuses[line_id]["username"] = username
                _statuses[line_id]["since"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        logger.info("SIP line %d registered as %s@%s (SDP-IP=%s)", line_id, username, server, advertised_ip)

        # Send RFC 5626 double-CRLF keepalives to keep the NAT/firewall state alive.
        # Without this, the stateful firewall drops the UDP session after ~30 s of
        # inactivity and TNG can no longer reach our SIP port with OPTIONS or INVITEs.
        KEEPALIVE_INTERVAL = 25  # seconds — must be shorter than the firewall UDP timeout
        last_keepalive = 0.0

        while not stop_ev.is_set():
            now = time.time()
            if now - last_keepalive >= KEEPALIVE_INTERVAL:
                try:
                    phone.sip.out.sendto(b"\r\n\r\n", (server, port))
                    logger.debug("SIP line %d: sent keepalive to %s:%d", line_id, server, port)
                except Exception as exc:
                    logger.debug("SIP line %d: keepalive error: %s", line_id, exc)
                last_keepalive = now
            _check_registration(phone)
            stop_ev.wait(1)
    finally:
        _disconnect_line(line_id, phone)


def _disconnect_line(line_id: int, phone) -> None:  # noqa: ANN001
    with _lock:
        if _phones.get(line_id) is phone:
            del _phones[line_id]
        if line_id in _statuses:
            _statuses[line_id]["registered"] = False

    try:
        phone.stop()
    except Exception as exc:
        logger.warning("Error stopping phone for line %d: %s", line_id, exc)


# ── backwards-compat shims ────────────────────────────────────────────────────


def start() -> None:
    start_all()


def stop() -> None:
    stop_all()


def restart() -> None:
    restart_all()
