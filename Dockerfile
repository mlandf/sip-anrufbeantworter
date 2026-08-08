FROM python:3.11-slim

# ── System dependencies ────────────────────────────────────────────────────────
# pydub needs ffmpeg for MP3 decoding; pyVoIP uses pure Python (no native deps)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# ── Working directory ──────────────────────────────────────────────────────────
WORKDIR /app

# ── Python dependencies ────────────────────────────────────────────────────────
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Application code ───────────────────────────────────────────────────────────
COPY app/ ./app/

# ── Persistent directories (mounted as volumes in docker-compose) ──────────────
RUN mkdir -p /app/recordings /app/greetings /app/data

# ── Expose web UI port ─────────────────────────────────────────────────────────
EXPOSE 8107

# ── SIP RTP port range (UDP) ───────────────────────────────────────────────────
EXPOSE 10000-10100/udp

# ── SIP signalling port ────────────────────────────────────────────────────────
EXPOSE 5080/udp

# ── Entrypoint ─────────────────────────────────────────────────────────────────
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8107", "--workers", "1"]
