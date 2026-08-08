"""Audio utilities for pyVoIP calls.

pyVoIP 1.6.4 codec contract (verified against source):
  - writeAudio() expects 8-bit UNSIGNED linear PCM (offset binary, center=0x80)
    pyVoIP internally encodes to PCMU via audioop.bias(d,1,-128)+audioop.lin2ulaw(d,1)
  - readAudio()  returns 8-bit UNSIGNED linear PCM (offset binary, center=0x80)
    pyVoIP internally decodes from PCMU via audioop.ulaw2lin(d,1)+audioop.bias(d,1,+128)
  - readAudio(length, blocking=False) ALWAYS returns exactly `length` bytes,
    padding missing frames with b"\\x80" — never returns empty bytes.
  - length unit: bytes (= samples for 8-bit/1-byte-per-sample audio)

We work exclusively in 8-bit unsigned PCM (8000 Hz, 1 byte/sample, mono).
WAV files on disk are saved as 16-bit signed PCM for broad player compatibility.
"""
from __future__ import annotations

import audioop
import io
import logging
import math
import time
import wave
from pathlib import Path

logger = logging.getLogger(__name__)

SAMPLE_RATE = 8000
CHUNK_SAMPLES = 160          # 20 ms at 8000 Hz
CHUNK_BYTES = CHUNK_SAMPLES  # 8-bit = 1 byte per sample
CHUNK_DURATION = 0.020       # seconds

SILENCE_BYTE = 0x80          # 128 = DC offset / silence for 8-bit unsigned PCM
SILENCE_CHUNK = bytes([SILENCE_BYTE] * CHUNK_BYTES)

SILENCE_THRESHOLD = 20       # RMS below this = silence (signed PCM: voice ~20-100, silence ~0-5)


# ── file conversion ────────────────────────────────────────────────────────────


def convert_to_pcm(file_path: str) -> bytes:
    """
    Convert audio file to 8-bit unsigned linear PCM at 8 kHz mono.

    Fast paths (no ffmpeg needed):
      - WAV at 8 kHz mono (any bit depth) → loaded via Python's wave module
      - Raw Mu-law (.ulaw / .mulaw) at 8 kHz → decoded via audioop

    Slow path (ffmpeg via pydub):
      - MP3, OGG, Opus, or WAV at other sample rates
    """
    path = Path(file_path)
    if not path.exists():
        logger.error("convert_to_pcm: file not found: %s", file_path)
        return _silence(3.0)

    ext = path.suffix.lower().lstrip(".")

    # ── Fast path: WAV at 8 kHz mono ──────────────────────────────────────────
    if ext == "wav":
        try:
            with wave.open(str(path)) as wf:
                sr, ch, sw = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
                logger.debug("convert_to_pcm: WAV %dHz ch=%d width=%d", sr, ch, sw)
                if ch == 1 and sr == SAMPLE_RATE:
                    raw = wf.readframes(wf.getnframes())
                    if sw == 1:
                        # 8-bit unsigned WAV (standard) — already in pyVoIP format
                        logger.info("convert_to_pcm: fast WAV 8-bit — %d bytes / %.2f s", len(raw), len(raw) / SAMPLE_RATE)
                        return raw
                    elif sw == 2:
                        # 16-bit signed → 8-bit unsigned
                        pcm8u = audioop.bias(audioop.lin2lin(raw, 2, 1), 1, 128)
                        logger.info("convert_to_pcm: fast WAV 16-bit — %d bytes / %.2f s", len(pcm8u), len(pcm8u) / SAMPLE_RATE)
                        return pcm8u
                    # Other widths: fall through to pydub
        except Exception as exc:
            logger.debug("convert_to_pcm: fast WAV path failed (%s), trying pydub", exc)

    # ── Fast path: raw PCM (.pcm) — AWS Polly output: 16-bit signed, 8 kHz ─────
    if ext == "pcm":
        try:
            raw = path.read_bytes()
            # Treat as 16-bit signed PCM at 8 kHz mono (Polly default)
            pcm8u = audioop.bias(audioop.lin2lin(raw, 2, 1), 1, 128)
            logger.info("convert_to_pcm: fast PCM (raw 16-bit) — %d bytes / %.2f s", len(pcm8u), len(pcm8u) / SAMPLE_RATE)
            return pcm8u
        except Exception as exc:
            logger.debug("convert_to_pcm: raw PCM path failed: %s", exc)

    # ── Fast path: raw Mu-law (.ulaw / .mulaw) ─────────────────────────────────
    if ext in ("ulaw", "mulaw"):
        try:
            raw = path.read_bytes()
            # PCMU → signed 8-bit linear → unsigned 8-bit
            pcm8u = audioop.bias(audioop.ulaw2lin(raw, 1), 1, 128)
            logger.info("convert_to_pcm: fast Mu-law — %d bytes / %.2f s", len(pcm8u), len(pcm8u) / SAMPLE_RATE)
            return pcm8u
        except Exception as exc:
            logger.debug("convert_to_pcm: Mu-law path failed: %s", exc)

    # ── Slow path: pydub + ffmpeg ──────────────────────────────────────────────
    try:
        from pydub import AudioSegment  # type: ignore
        logger.debug("convert_to_pcm: pydub loading %s (format=%s)", file_path, ext)
        audio: AudioSegment = AudioSegment.from_file(str(path), format=ext if ext else "wav")
        logger.debug(
            "convert_to_pcm: source — ch=%d rate=%d width=%d dur=%.2fs",
            audio.channels, audio.frame_rate, audio.sample_width, len(audio) / 1000.0,
        )
        audio = audio.set_frame_rate(SAMPLE_RATE).set_channels(1).set_sample_width(2)
        pcm8u = audioop.bias(audioop.lin2lin(audio.raw_data, 2, 1), 1, 128)
        logger.info("convert_to_pcm: OK — %d bytes / %.2f s", len(pcm8u), len(pcm8u) / SAMPLE_RATE)
        return pcm8u
    except Exception as exc:
        logger.error("convert_to_pcm FAILED for %s: %s", file_path, exc, exc_info=True)
        return _silence(3.0)


def _silence(seconds: float) -> bytes:
    """Return 8-bit unsigned PCM silence for the given duration."""
    return bytes([SILENCE_BYTE] * int(SAMPLE_RATE * seconds))


def pcm_to_wav(pcm8u: bytes) -> bytes:
    """Convert pyVoIP-decoded 8-bit signed PCM to a 16-bit WAV container.

    pyVoIP 1.6.4 parsePCMU returns 8-bit SIGNED linear (ulaw2lin, no bias).
    0x80 bytes = padding (packet not received, e.g. VAD suppression). Valid
    decoded µ-law is in ±125, so 0x80 (-128) is provably never a real sample.

    Instead of hard-zeroing padding runs (which creates abrupt clicks), we apply
    packet-loss concealment: linearly interpolate from the last valid sample to
    the next valid sample across each gap. This eliminates the click noise caused
    by abrupt transitions between voice and silence.
    """
    import struct

    # Process in 160-byte RTP-packet-sized chunks. Each chunk is either:
    #   - all 0x80  → padding (packet was suppressed by remote VAD)
    #   - mixed     → real decoded audio
    # For padding chunks: substitute the last received voice chunk (waveform
    # substitution). This preserves speech continuity far better than linear
    # interpolation, which produces an unnatural DC ramp across speech gaps.
    CHUNK = 160
    n = len(pcm8u)
    last_voice_chunk: bytes | None = None
    chunks_out: list[bytes] = []

    for i in range(0, n, CHUNK):
        chunk = pcm8u[i : i + CHUNK]
        if any(b != 0x80 for b in chunk):
            last_voice_chunk = chunk
            chunks_out.append(chunk)
        else:
            # Substitute with last voice or true silence
            if last_voice_chunk is not None:
                chunks_out.append(last_voice_chunk)
            else:
                chunks_out.append(bytes(len(chunk)))  # true silence

    # Decode 8-bit signed PCM → 16-bit signed
    out: list[int] = []
    for chunk in chunks_out:
        for b in chunk:
            s = b if b <= 127 else b - 256
            out.append(s * 256)

    pcm16 = struct.pack(f"<{len(out)}h", *out)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm16)
    return buf.getvalue()


def pcm_to_mp3(pcm8u: bytes) -> bytes:
    """Convert 8-bit unsigned PCM to MP3 bytes via pydub/ffmpeg."""
    from pydub import AudioSegment  # type: ignore
    wav_bytes = pcm_to_wav(pcm8u)
    audio = AudioSegment.from_wav(io.BytesIO(wav_bytes))
    buf = io.BytesIO()
    audio.export(buf, format="mp3", bitrate="64k")
    return buf.getvalue()


def pcm16_to_mp3(pcm16: bytes) -> bytes:
    """Convert 16-bit signed PCM (8 kHz mono) to MP3 bytes via pydub/ffmpeg."""
    from pydub import AudioSegment  # type: ignore
    audio = AudioSegment(data=pcm16, sample_width=2, frame_rate=SAMPLE_RATE, channels=1)
    buf = io.BytesIO()
    audio.export(buf, format="mp3", bitrate="64k")
    return buf.getvalue()


# Cache for pre-converted greeting PCM (path → (mtime, pcm8u_bytes))
_greeting_cache: dict[str, tuple[float, bytes]] = {}


def load_greeting_pcm(file_path: str) -> bytes:
    """
    Return 8-bit unsigned PCM for the greeting file, using an in-process cache.
    Re-converts only when the file has been modified since last load.
    """
    import os
    try:
        mtime = os.path.getmtime(file_path)
    except OSError:
        logger.error("load_greeting_pcm: file not found: %s", file_path)
        return _silence(3.0)

    cached = _greeting_cache.get(file_path)
    if cached and cached[0] == mtime:
        logger.debug("load_greeting_pcm: cache hit for %s", file_path)
        return cached[1]

    logger.info("load_greeting_pcm: converting %s", file_path)
    pcm = convert_to_pcm(file_path)
    _greeting_cache[file_path] = (mtime, pcm)
    return pcm


# ── tone generation ────────────────────────────────────────────────────────────


def generate_beep(frequency: float = 1000.0, duration: float = 0.5, amplitude: float = 0.6) -> bytes:
    """Generate a sine-wave beep as 8-bit unsigned PCM bytes."""
    n_samples = int(SAMPLE_RATE * duration)
    fade_samples = min(int(SAMPLE_RATE * 0.010), n_samples // 4)
    out = bytearray(n_samples)
    for i in range(n_samples):
        s = amplitude * math.sin(2 * math.pi * frequency * i / SAMPLE_RATE)
        if i < fade_samples:
            s *= i / fade_samples
        elif i >= n_samples - fade_samples:
            s *= (n_samples - i) / fade_samples
        # s is in [-1, 1]; convert to 8-bit unsigned (0-255, center=128)
        out[i] = max(0, min(255, int(s * 127) + 128))
    return bytes(out)


# ── playback ───────────────────────────────────────────────────────────────────


def play_audio(call, pcm8u_data: bytes) -> bool:
    """
    Write 8-bit unsigned PCM to a pyVoIP call (pyVoIP encodes to PCMU internally).

    All chunks are written into pyVoIP's transmit buffer immediately — no per-chunk
    sleep here. pyVoIP's internal RTP sender thread reads 160 bytes every 20 ms,
    so writing the whole buffer at once avoids timing collisions that cause choppy audio.

    Returns False if the call ended before playback completed.
    """
    total = len(pcm8u_data)
    n_chunks = (total + CHUNK_BYTES - 1) // CHUNK_BYTES
    duration_s = n_chunks * CHUNK_DURATION
    logger.info("play_audio: %d bytes / %d chunks (%.2f s)", total, n_chunks, duration_s)

    # Dump all chunks into pyVoIP's transmit buffer in one pass
    offset = 0
    written = 0
    while offset < total:
        if _call_ended(call):
            logger.info("play_audio: call ended while buffering at chunk %d/%d", written, n_chunks)
            return False
        chunk = pcm8u_data[offset: offset + CHUNK_BYTES]
        if len(chunk) < CHUNK_BYTES:
            chunk = chunk + bytes([SILENCE_BYTE] * (CHUNK_BYTES - len(chunk)))
        try:
            call.writeAudio(chunk)
            written += 1
        except Exception as exc:
            logger.warning("play_audio: writeAudio error at chunk %d: %s", written, exc)
        offset += CHUNK_BYTES

    # Wait for the RTP sender thread to finish transmitting (~50 pps)
    deadline = time.time() + duration_s
    while time.time() < deadline:
        if _call_ended(call):
            logger.info("play_audio: call ended during playback")
            return False
        time.sleep(0.2)

    logger.info("play_audio: done — %d chunks transmitted", written)
    return True


def play_silence(call, seconds: float) -> bool:
    """
    Buffer 8-bit unsigned PCM silence then wait for the RTP thread to transmit it.
    Returns False if the call ended early.
    """
    n_chunks = max(1, int(seconds / CHUNK_DURATION))

    for i in range(n_chunks):
        if _call_ended(call):
            logger.info("play_silence: call ended at chunk %d/%d", i, n_chunks)
            return False
        try:
            call.writeAudio(SILENCE_CHUNK)
        except Exception as exc:
            logger.warning("play_silence: writeAudio error: %s", exc)
            return False

    deadline = time.time() + seconds
    while time.time() < deadline:
        if _call_ended(call):
            return False
        time.sleep(0.2)

    return True


def drain_audio_buffer(call, drain_seconds: float) -> int:
    """
    Discard accumulated inbound audio that built up during ring/greeting playback.
    Reads at full speed (no sleep) for the estimated backlog duration.
    Returns the number of chunks drained.
    """
    drain_chunks = max(1, int(drain_seconds / CHUNK_DURATION))
    drained = 0
    for _ in range(drain_chunks):
        if _call_ended(call):
            break
        try:
            call.readAudio(CHUNK_BYTES, blocking=False)
            drained += 1
        except Exception:
            break
    logger.info("drain_audio_buffer: discarded %d chunks (~%.1f s of backlog)", drained, drained * CHUNK_DURATION)
    return drained


# ── recording ─────────────────────────────────────────────────────────────────


def record_audio(
    call,
    max_duration: float = 120.0,
    silence_timeout: float = 5.0,
    skip_seconds: float = 0.0,
) -> bytes:
    """
    Record 8-bit unsigned PCM audio from a pyVoIP call.

    skip_seconds: discard this many seconds of backlog at real-time pace before
    starting to capture. This replaces a separate drain step — reading at real-time
    pace (50 pps) keeps the BytesIO read-pointer in sync with the recv() write-pointer,
    preventing the over-read that causes all-padding results.

    Returns raw 8-bit unsigned PCM bytes (can be converted to WAV via pcm_to_wav).
    """
    pcm_chunks: list[bytes] = []
    silence_start: float | None = None
    start_time = time.time()
    last_log = time.time()

    # Fast-drain the backlog accumulated during ring/greeting/beep.
    # Reading without sleep clears the BytesIO buffer in milliseconds instead of
    # waiting skip_seconds in real-time (which would make the caller hang up).
    if skip_seconds > 0:
        skip_bytes_target = int(skip_seconds * SAMPLE_RATE)
        bytes_drained = 0
        logger.info(
            "record_audio: fast-draining %.0f s backlog (%d bytes) then recording up to %.0f s (silence %.0f s)",
            skip_seconds, skip_bytes_target, max_duration, silence_timeout,
        )
        while bytes_drained < skip_bytes_target:
            if _call_ended(call):
                logger.info("record_audio: call ended during drain after %.1f s", time.time() - start_time)
                total_bytes = sum(len(c) for c in pcm_chunks)
                logger.info("record_audio: done — %d chunks / %d bytes / %.2f s", 0, 0, 0)
                return b""
            try:
                chunk = call.readAudio(CHUNK_BYTES, blocking=False)
                bytes_drained += len(chunk) if chunk else 0
            except Exception:
                break
        logger.info("record_audio: drain done (%d bytes in %.2f s), now recording", bytes_drained, time.time() - start_time)
    else:
        logger.info("record_audio: start (max=%.0fs silence_timeout=%.0fs)", max_duration, silence_timeout)

    record_start = time.time()

    while True:
        now = time.time()
        elapsed = now - record_start

        if elapsed >= max_duration:
            logger.info("record_audio: max_duration reached (%.1f s recorded)", elapsed)
            break

        if _call_ended(call):
            logger.info("record_audio: call ended by remote after %.1f s", elapsed)
            break

        try:
            chunk = call.readAudio(CHUNK_BYTES, blocking=False)
        except Exception as exc:
            logger.warning("record_audio: readAudio error: %s", exc)
            time.sleep(CHUNK_DURATION)
            continue

        time.sleep(CHUNK_DURATION)

        if not chunk:
            continue

        pcm_chunks.append(chunk)
        rms = _rms(chunk)

        # First 20 chunks: log raw bytes at INFO level to diagnose padding vs real audio
        if len(pcm_chunks) <= 20:
            sample_vals = list(chunk[:16])
            non_silence = sum(1 for v in chunk if v != 0x80)
            logger.info(
                "record_audio chunk %d: first16=%s non_silence=%d rms=%.0f",
                len(pcm_chunks), sample_vals, non_silence, rms,
            )

        if time.time() - last_log >= 2.0:
            logger.info(
                "record_audio: %.1f s recorded / %d chunks / RMS=%.0f (%s)",
                elapsed, len(pcm_chunks), rms,
                "VOICE" if rms >= SILENCE_THRESHOLD else "silence",
            )
            last_log = time.time()

        if rms < SILENCE_THRESHOLD:
            if silence_start is None:
                silence_start = time.time()
            elif time.time() - silence_start >= silence_timeout:
                logger.info("record_audio: silence timeout (%.1f s)", time.time() - silence_start)
                break
        else:
            silence_start = None

    total_bytes = sum(len(c) for c in pcm_chunks)
    if pcm_chunks:
        all_pcm = b"".join(pcm_chunks)
        n_silence = sum(1 for b in all_pcm if b == 0x80)
        pct_silence = 100 * n_silence / len(all_pcm) if all_pcm else 0
        logger.info(
            "record_audio: done — %d chunks / %d bytes / %.2f s  (%.1f%% silence bytes)",
            len(pcm_chunks), total_bytes, total_bytes / SAMPLE_RATE, pct_silence,
        )
        return all_pcm
    logger.info("record_audio: done — 0 chunks")
    return b""


# ── helpers ───────────────────────────────────────────────────────────────────


def _call_ended(call) -> bool:
    try:
        from pyVoIP.VoIP import CallState  # type: ignore
        return call.state == CallState.ENDED
    except Exception:
        return False


def _rms(pcm8u: bytes) -> float:
    """RMS of pyVoIP-decoded 8-bit signed PCM (center=0x00).

    0x80 bytes are padding (silence fill) and are excluded from the computation.
    Non-0x80 bytes are interpreted as signed: values > 127 become negative.
    """
    if not pcm8u:
        return 0.0
    total = 0
    count = 0
    for b in pcm8u:
        if b == 0x80:
            continue  # padding — treat as silence, skip
        s = b if b <= 127 else b - 256  # signed interpretation
        total += s * s
        count += 1
    if count == 0:
        return 0.0
    return (total / count) ** 0.5
