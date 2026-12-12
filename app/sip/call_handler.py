"""
Incoming call handler for pyVoIP.

Flow:
  1. Wait ring_timeout seconds
  2. Answer the call
  3. Play greeting (WAV/MP3 converted to raw PCM)
  4. Record caller's message
  5. Hang up
  6. Save recording as WAV
  7. Send notification email(s)
  8. Write call log to DB
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    pass  # pyVoIP types imported at runtime


def _patch_sdp_for_nat(call) -> "callable | None":  # noqa: ANN001
    """
    Run STUN to discover the external port for pyVoIP's RTP socket, then
    temporarily monkey-patch phone.sip.send so the 200 OK SDP advertises
    the external port instead of the internal one.

    Returns a restore callable (to undo the patch) or None if no patch needed.
    """
    from app.sip.stun import discover_external_address

    try:
        internal_port: int = call.RTPClients[0].inPort
    except Exception as exc:
        logger.debug("_patch_sdp_for_nat: cannot read RTP port: %s", exc)
        return None

    try:
        stun_result = discover_external_address(internal_port, timeout=1.5)
    except Exception as exc:
        logger.warning("_patch_sdp_for_nat: STUN error: %s", exc)
        return None

    if stun_result is None:
        return None

    ext_ip, ext_port = stun_result
    if ext_port == internal_port:
        logger.info("NAT: RTP port %d unchanged externally — no SDP patch needed", internal_port)
        return None

    logger.info("NAT: RTP %d → external %s:%d — patching 200 OK SDP", internal_port, ext_ip, ext_port)

    try:
        sip_client = call.phone.sip
    except AttributeError as exc:
        logger.debug("_patch_sdp_for_nat: no call.phone.sip: %s", exc)
        return None

    # VoIPCall.answer() calls self.sip.genAnswer(...) which returns a plain str.
    # Patch genAnswer on the SIPClient instance to replace m=audio port in that string.
    method_name = "genAnswer" if hasattr(sip_client, "genAnswer") else "gen_answer"
    original_method = getattr(sip_client, method_name, None)
    if original_method is None:
        logger.warning("_patch_sdp_for_nat: SIPClient has no %s — skipping patch", method_name)
        return None

    def _patched_gen_answer(*args, **kwargs):  # noqa: ANN002 ANN003
        result = original_method(*args, **kwargs)
        if isinstance(result, str) and f"m=audio {internal_port} " in result:
            result = result.replace(f"m=audio {internal_port} ", f"m=audio {ext_port} ", 1)
            logger.info("NAT SDP patch applied: m=audio %d → %d", internal_port, ext_port)
        return result

    setattr(sip_client, method_name, _patched_gen_answer)
    return lambda: setattr(sip_client, method_name, original_method)


def _autopurge_old_calls(db) -> None:  # noqa: ANN001
    """Delete call log entries beyond the configured retention limit."""
    from app.config import get_setting
    from app.db.models import CallLog

    try:
        retention = int(get_setting("call_retention") or "10")
    except (ValueError, TypeError):
        retention = 10

    try:
        keep_ids_rows = (
            db.query(CallLog.id)
            .order_by(CallLog.timestamp.desc())
            .limit(retention)
            .all()
        )
        keep_ids = {r[0] for r in keep_ids_rows}
        old_entries = db.query(CallLog).filter(CallLog.id.notin_(keep_ids)).all()
        for entry in old_entries:
            if entry.recording_path:
                try:
                    os.remove(entry.recording_path)
                except FileNotFoundError:
                    pass
            db.delete(entry)
        if old_entries:
            db.commit()
            logger.info("Auto-purge: removed %d old call log entries", len(old_entries))
    except Exception as exc:
        logger.error("Auto-purge failed: %s", exc)
        try:
            db.rollback()
        except Exception:
            pass


def _record_buffered(call, line_id: int, max_duration: float, silence_timeout: float) -> bytes:
    """
    Record by intercepting raw PCMU packets from pyVoIP's RTP write path.

    Instead of reading pyVoIP's decoded buffer (which has timing races and
    0x80 padding artefacts), we monkey-patch pmin.write() to collect every
    received PCMU packet keyed by its RTP timestamp.  After the call ends or
    silence times out we:
      1. Sort packets by timestamp and decode PCMU → 16-bit signed PCM.
      2. Fill timestamp gaps with true silence (zeros) — no waveform substitution.
      3. Normalise the peak to -3 dBFS so the level is always consistent.

    Returns raw 16-bit signed PCM bytes at 8 000 Hz, mono.
    """
    import audioop
    from pyVoIP.VoIP import CallState  # type: ignore

    raw_rtp: dict[int, bytes] = {}   # RTP timestamp → raw µ-law payload
    last_pkt_time: list[float] = [time.time()]

    # ── Intercept pmin.write for every RTPClient on this call ────────────────
    rtpclients = []
    orig_writes = []
    try:
        rtpclients = list(call.RTPClients)
    except Exception:
        pass

    for rtpc in rtpclients:
        orig = rtpc.pmin.write

        def _make_capture(original):
            # pyVoIP 1.6.4 calls pmin.write(timestamp, decoded_pcm_bytes) —
            # the data is already decoded 8-bit signed linear PCM (A-law or µ-law).
            def _capture(timestamp, data):
                original(timestamp, data)
                try:
                    raw_rtp[timestamp] = bytes(data)
                    last_pkt_time[0] = time.time()
                except Exception:
                    pass
            return _capture

        rtpc.pmin.write = _make_capture(orig)
        orig_writes.append((rtpc, orig))

    record_start = time.time()
    try:
        while True:
            time.sleep(0.25)
            elapsed = time.time() - record_start

            try:
                if call.state != CallState.ANSWERED:
                    logger.info("record_buffered: call ended by remote after %.1f s", elapsed)
                    break
            except Exception:
                break

            if elapsed >= max_duration:
                logger.info("record_buffered: max duration %.0f s reached", max_duration)
                break

            # Only start silence-timeout after 3 s so the caller has time to react
            if elapsed > 3.0 and (time.time() - last_pkt_time[0]) >= silence_timeout:
                logger.info(
                    "record_buffered: %.0f s silence → stopping after %.1f s total",
                    silence_timeout, elapsed,
                )
                break
    finally:
        for rtpc, orig in orig_writes:
            rtpc.pmin.write = orig

    if not raw_rtp:
        logger.warning("record_buffered: no PCMU packets collected")
        return b""

    # ── Assemble: decode PCMU → 16-bit, gaps filled with silence ────────────
    ts_sorted = sorted(raw_rtp)
    first_ts = ts_sorted[0]
    last_ts  = ts_sorted[-1]
    last_payload_len = len(raw_rtp[last_ts])
    total_samples = (last_ts - first_ts) + last_payload_len
    pcm16 = bytearray(total_samples * 2)   # zero-initialised = silence

    for ts, payload in raw_rtp.items():
        # pyVoIP applies audioop.bias(data, 1, 128) after alaw2lin(payload, 1),
        # so silence = 0x80 (128 unsigned = -128 signed).  audioop.lin2lin treats
        # 8-bit as signed, mapping 0x80 → -32768 in 16-bit = full-scale clipping.
        # Remove the bias first so silence = 0, then widen to 16-bit.
        unbiased = audioop.bias(payload, 1, -128)
        decoded = audioop.lin2lin(unbiased, 1, 2)
        byte_pos = (ts - first_ts) * 2
        end = byte_pos + len(decoded)
        if end <= len(pcm16):
            pcm16[byte_pos:end] = decoded

    pcm16_bytes = bytes(pcm16)

    # ── Normalise to -18 dBFS RMS (telephony voicemail standard) ────────────
    peak = audioop.max(pcm16_bytes, 2)
    rms  = audioop.rms(pcm16_bytes, 2)
    logger.info(
        "record_buffered: %d packets / %.2f s audio / peak=%d / rms=%d",
        len(raw_rtp), total_samples / 8000, peak, rms,
    )
    if rms > 100:
        target_rms = 4125  # -18 dBFS: 32767 * 10^(-18/20) ≈ 4125
        factor = min(float(target_rms) / rms, 20.0)
        pcm16_bytes = audioop.mul(pcm16_bytes, 2, factor)

    return pcm16_bytes


def handle_incoming_call(call, line_id: int) -> None:  # noqa: ANN001
    """Called by the SIP client in a new thread for every incoming call."""
    thread = threading.Thread(
        target=_process_call,
        args=(call, line_id),
        daemon=True,
    )
    thread.start()


def _process_call(call, line_id: int) -> None:  # noqa: ANN001
    from pyVoIP.VoIP import CallState  # type: ignore

    from app.audio.player import generate_beep, load_greeting_pcm, pcm_to_mp3, play_audio, play_silence, record_audio
    from app.config import get_all_settings
    from app.db.database import SessionLocal
    from app.db.models import CallLog, SipLine
    from app.email_sender.mailer import send_voicemail

    # ── Load line configuration ──────────────────────────────────────────────
    db = SessionLocal()
    try:
        line = db.query(SipLine).filter(SipLine.id == line_id).first()
        if line:
            line_name = line.name
            greeting_file = line.greeting_file or ""
            recording_enabled = line.recording_enabled if line.recording_enabled is not None else True
            max_rec = float(line.max_recording_duration if line.max_recording_duration is not None else 120)
            silence_to = float(line.silence_timeout if line.silence_timeout is not None else 15)
            ring_timeout = float(line.ring_timeout if line.ring_timeout is not None else 30)
            email_to_raw = line.email_to or ""
            subject_tpl = line.email_subject_template or "Neue Voicemail von {caller}"
        else:
            logger.error("SIP line %d not found; using defaults.", line_id)
            line_name = f"Leitung {line_id}"
            greeting_file = ""
            recording_enabled = True
            max_rec = 120.0
            silence_to = 15.0
            ring_timeout = 30.0
            email_to_raw = ""
            subject_tpl = "Neue Voicemail von {caller}"
    finally:
        db.close()

    recipients = [r.strip() for r in email_to_raw.split(",") if r.strip()]

    # ── Parse caller ID ──────────────────────────────────────────────────────
    caller_id: str = "unknown"
    try:
        caller_id = str(call.request.headers.get("From", "unknown"))
        from_header = caller_id
        if "<" in from_header and ">" in from_header:
            inner = from_header[from_header.index("<") + 1 : from_header.index(">")]
            caller_id = inner.replace("sip:", "").split("@")[0]
        elif "sip:" in from_header:
            caller_id = from_header.replace("sip:", "").split("@")[0].split(";")[0]
    except Exception:
        pass

    logger.info("Incoming call from %s on line %d (%s)", caller_id, line_id, line_name)

    # ── Log RTP port pyVoIP allocated for this call ──────────────────────────
    try:
        rtp_in_port = call.RTPClients[0].inPort
        logger.info("RTP inPort for call from %s: %d", caller_id, rtp_in_port)
    except Exception as exc:
        logger.debug("Could not read RTP inPort: %s", exc)

    # ── Patch SDP to request silence suppression disabled (RFC 3108) ─────────
    # TNG uses aggressive VAD and suppresses ~50% of RTP packets during speech.
    # a=silenceSupp:off asks the remote end to send every packet without VAD.
    try:
        sip_client = call.phone.sip
        _gm = "genAnswer" if hasattr(sip_client, "genAnswer") else "gen_answer"
        _orig_ga = getattr(sip_client, _gm, None)
        if _orig_ga and not getattr(_orig_ga, "_no_silence_supp", False):
            def _ga_no_silence_supp(*args, **kwargs):
                sdp = _orig_ga(*args, **kwargs)
                if isinstance(sdp, str) and "m=audio" in sdp:
                    lines = sdp.split("\r\n")
                    out = []
                    for ln in lines:
                        out.append(ln)
                        if ln.startswith("m=audio"):
                            out.append("a=silenceSupp:off - - - -")
                    sdp = "\r\n".join(out)
                    logger.info("SDP patched: a=silenceSupp:off added")
                return sdp
            _ga_no_silence_supp._no_silence_supp = True
            setattr(sip_client, _gm, _ga_no_silence_supp)
    except Exception as _e:
        logger.debug("silenceSupp SDP patch failed: %s", _e)

    # ── Answer immediately (SIP requires a quick 200 OK) ─────────────────────
    try:
        call.answer()
    except Exception as exc:
        logger.error("Failed to answer call from %s: %s", caller_id, exc)
        return

    logger.info("Answered call from %s on line %d", caller_id, line_id)

    answer_time = time.time()

    # ── RTP diagnostic: after 2 s, inspect pyVoIP's internal buffer ─────────
    # If TNG is delivering RTP, pmin.buffer should have non-padding bytes.
    def _rtp_diag(rtpc) -> None:
        time.sleep(2.0)
        try:
            buf_bytes = rtpc.pmin.buffer.getvalue()
            n_non80 = sum(1 for b in buf_bytes if b != 0x80)
            logger.info(
                "RTP-diag: pmin buffer after 2 s = %d bytes total, %d non-0x80 (real audio), first8=%s",
                len(buf_bytes), n_non80, list(buf_bytes[:8]),
            )
        except Exception as exc:
            logger.info("RTP-diag: cannot inspect pmin buffer: %s", exc)

    try:
        _rtpc = call.RTPClients[0]
        threading.Thread(target=_rtp_diag, args=(_rtpc,), daemon=True, name="rtp-diag").start()
    except Exception as exc:
        logger.debug("RTP-diag setup failed: %s", exc)

    # ── Pre-load greeting in background while ringing ─────────────────────────
    _preloaded: list[bytes] = []
    _preload_done = threading.Event()

    def _preload_greeting() -> None:
        try:
            if greeting_file and Path(greeting_file).exists():
                _preloaded.append(load_greeting_pcm(greeting_file))
            else:
                _preloaded.append(b"")
        except Exception as exc:
            logger.error("Greeting preload error: %s", exc)
            _preloaded.append(b"")
        _preload_done.set()

    threading.Thread(target=_preload_greeting, daemon=True, name="greeting-preload").start()

    # ── Initial silence — always sent, even when ring_timeout=0 ──────────────
    # Ensures pyVoIP's trans() thread is running and TNG establishes the
    # inbound RTP media path before we play the greeting.
    INITIAL_SILENCE = 0.3
    if not play_silence(call, INITIAL_SILENCE):
        logger.info("Call from %s ended during initial setup", caller_id)
        _preload_done.wait(timeout=1.0)
        return

    # ── Simulate ringing with PCMU silence ───────────────────────────────────
    remaining_ring = ring_timeout - INITIAL_SILENCE
    if remaining_ring > 0:
        if not play_silence(call, remaining_ring):
            logger.info("Call from %s ended during simulated ring", caller_id)
            _preload_done.wait(timeout=1.0)
            return

    # Wait for greeting to be ready (should already be done after ring silence)
    _preload_done.wait(timeout=10.0)
    pcm_data = _preloaded[0] if _preloaded else b""

    # ── Play greeting ────────────────────────────────────────────────────────
    logger.info("Playing greeting for call from %s (file: %r)", caller_id, greeting_file)
    if pcm_data:
        logger.info("Greeting PCM: %d bytes (%.2f s)", len(pcm_data), len(pcm_data) / 8000)
        play_audio(call, pcm_data)
        logger.info("Greeting playback finished for %s", caller_id)
    else:
        logger.warning("No greeting file configured or file missing (path: %r) — playing 1 s silence", greeting_file)
        play_silence(call, 1.0)

    # ── Record message ───────────────────────────────────────────────────────
    recording_path: str | None = None
    if recording_enabled:
        # ── Beep before recording ────────────────────────────────────────────
        logger.info("Playing beep for %s", caller_id)
        beep = generate_beep(frequency=1000, duration=0.5)
        if not play_audio(call, beep):
            logger.info("Call from %s ended during beep", caller_id)

        # ── Buffered recording: intercept raw RTP packets, assemble offline ────
        # This bypasses pyVoIP's readAudio() entirely, avoiding all race
        # conditions, buffer backlog, and 0x80 padding artefacts.
        effective_silence = max(silence_to, 5.0)
        logger.info(
            "Starting buffered recording for %s (silence_to=%.0f s, max=%.0f s)",
            caller_id, effective_silence, max_rec,
        )
        try:
            pcm_recorded = _record_buffered(call, line_id, max_rec, effective_silence)
            logger.info(
                "Recording finished: %d bytes 16-bit PCM from %s",
                len(pcm_recorded) if pcm_recorded else 0, caller_id,
            )
            if pcm_recorded:
                os.makedirs("recordings", exist_ok=True)
                ts_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
                safe_caller = "".join(c if c.isalnum() else "_" for c in caller_id)
                rec_filename = f"recordings/{ts_str}_{safe_caller}_line{line_id}.mp3"
                from app.audio.player import pcm16_to_mp3
                mp3_data = pcm16_to_mp3(pcm_recorded)
                with open(rec_filename, "wb") as f:
                    f.write(mp3_data)
                logger.info("Recording saved as MP3: %s (%d bytes)", rec_filename, len(mp3_data))
                recording_path = rec_filename
                logger.info("Recording saved to %s", rec_filename)
        except Exception as exc:
            logger.error("Error during recording: %s", exc)
    else:
        logger.info("Recording disabled for line %d — hanging up after greeting", line_id)

    # ── Hang up ──────────────────────────────────────────────────────────────
    try:
        call.hangup()
    except Exception:
        pass

    end_time = time.time()
    duration = end_time - (answer_time or end_time)

    # ── Write call log ───────────────────────────────────────────────────────
    timestamp = datetime.utcnow()
    email_sent = False
    email_error: str | None = None

    db = SessionLocal()
    try:
        log_entry = CallLog(
            caller_id=caller_id,
            timestamp=timestamp,
            duration=duration,
            recording_path=recording_path,
            email_sent=False,
            email_error=None,
            line_id=line_id,
            line_name=line_name,
        )
        db.add(log_entry)
        db.commit()
        db.refresh(log_entry)
        log_id = log_entry.id

        # ── Auto-purge: keep only the most recent 10 call log entries ────────
        _autopurge_old_calls(db)
    except Exception as exc:
        logger.error("Failed to write call log: %s", exc)
        db.rollback()
        log_id = None
    finally:
        db.close()

    # ── Send email(s) ────────────────────────────────────────────────────────
    if recipients:
        try:
            settings = get_all_settings()
            result = send_voicemail(
                caller=caller_id,
                timestamp=timestamp,
                duration=duration,
                recording_path=recording_path,
                settings=settings,
                recipients=recipients,
                subject_template=subject_tpl,
            )
            if result["failed"]:
                email_error = "Failed: " + ", ".join(result["failed"])
                email_sent = len(result["sent"]) > 0
            else:
                email_sent = True
            logger.info("Voicemail email result for call %s: %s", log_id, result)
        except Exception as exc:
            email_error = str(exc)
            logger.error("Failed to send voicemail email: %s", exc)
    else:
        email_error = "No recipients configured for this line."
        logger.warning("No email recipients for line %d", line_id)

    # ── Update email status in call log ──────────────────────────────────────
    if log_id is not None:
        db = SessionLocal()
        try:
            entry = db.query(CallLog).filter(CallLog.id == log_id).first()
            if entry:
                entry.email_sent = email_sent
                entry.email_error = email_error
                db.commit()
        except Exception as exc:
            logger.error("Failed to update call log email status: %s", exc)
            db.rollback()
        finally:
            db.close()

    logger.info(
        "Call from %s on line %d finished. Duration: %.1f s, Recording: %s, Email sent: %s",
        caller_id,
        line_id,
        duration,
        recording_path,
        email_sent,
    )
