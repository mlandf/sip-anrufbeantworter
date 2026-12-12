# SIP Anrufbeantworter

> **Security notice:** The web UI has no authentication. Run this container exclusively on a trusted internal network and ensure it is not reachable from the public internet. Firewall rules should allow only the SIP/RTP UDP ports inbound from your provider, and restrict access to port 8107 (web UI) to your local network segment.

A self-hosted SIP answering machine running in Docker. It registers with any SIP provider on **multiple independent lines**, auto-answers incoming calls after a configurable ring delay, plays a custom greeting, records the caller's message, and sends notification emails to per-line recipient lists.

---

## Screenshots

<img src="docs/screenshots/nachrichten.png" alt="Message list on a desktop" width="68%"> <img src="docs/screenshots/handy.png" alt="Message list on a phone" width="24%">

*Demo data.*

---

## What it does

1. **Multi-line SIP registration** – manages N independent SIP connections concurrently, each with its own credentials, greeting, and recipient list. Each line runs in its own background thread and reconnects automatically on failure.
2. **Auto-answer** – waits `ring_timeout` seconds per line, then picks up the call.
3. **Greeting playback** – plays the WAV or MP3 file assigned to the line.
4. **Voice recording** – records until `max_recording_duration` or `silence_timeout` of silence.
5. **Email notification** – sends individual HTML emails (one per recipient) with caller info and WAV attachment. Recipients are configured per line.
6. **Call log** – every call is persisted in SQLite with the originating line stored alongside caller data.
7. **Health endpoint** – `GET /health` returns 200 when at least one line is registered; 503 otherwise — suitable for Uptime Kuma.
8. **Web UI** – a responsive single-page app at `http://localhost:8107` (light and dark) with Nachrichten, Leitungen, Ansagen, and E-Mail views.

---

## Architecture

```
app/
├── main.py              FastAPI entrypoint, lifespan (startup/shutdown)
├── config.py            Global SMTP settings in SQLite key-value store
├── sip/
│   ├── client.py        Multi-line SIP manager (one thread per line, auto-reconnect)
│   └── call_handler.py  Per-call logic: answer → play → record → hang up → email → log
├── audio/
│   └── player.py        PCM conversion (pydub), playback and recording helpers
├── email_sender/
│   └── mailer.py        SMTP/STARTTLS/SSL; sends one email per recipient, collects errors
├── db/
│   ├── models.py        SQLAlchemy models: CallLog (+ line_id/line_name), Setting, SipLine
│   └── database.py      Engine, session factory, init_db(), migrate_db()
├── api/
│   ├── lines.py         CRUD /api/lines + /api/lines/{id}/restart
│   ├── settings.py      GET/POST /api/settings (SMTP only)
│   ├── calls.py         GET /api/calls (filter by line_id), DELETE, recording, status/restart
│   ├── health.py        GET /health — Uptime Kuma endpoint
│   └── audio.py         GET/POST/DELETE /api/greetings, file upload, stream
└── static/
    └── index.html       SPA – Nachrichten, Leitungen, Ansagen, E-Mail views
```

**Technology stack**

| Component | Library |
|-----------|---------|
| Web framework | FastAPI + uvicorn |
| SIP | pyVoIP (pure Python) |
| Audio conversion | pydub + ffmpeg |
| Database | SQLite via SQLAlchemy |
| Email | stdlib smtplib |

---

## Quick start

You only need Docker with Compose on a Linux host, a SIP account and an SMTP account. No clone, no build: the image is published for `linux/amd64` and `linux/arm64`.

### 1. Create a `docker-compose.yml`

```bash
mkdir sip-anrufbeantworter && cd sip-anrufbeantworter
```

```yaml
services:
  sip-anrufbeantworter:
    image: ghcr.io/mlandf/sip-anrufbeantworter:latest
    container_name: sip_anrufbeantworter
    restart: unless-stopped
    network_mode: host        # needed for SIP/RTP behind NAT
    volumes:
      - ./data:/app/data
      - ./recordings:/app/recordings
      - ./greetings:/app/greetings
```

### 2. Start it

```bash
docker compose up -d
```

To update later:

```bash
docker compose pull && docker compose up -d
```

The web UI becomes available at:

```
http://<docker-host>:8107
```

### 3. Configure SMTP (global)

Open the **E-Mail** view and fill in your SMTP credentials. These are shared by all lines.

### 4. Add SIP lines

Go to the **Leitungen** tab and click **Neue Leitung**. For each line configure:

- SIP credentials (username, password, domain, proxy)
- Answering machine settings (greeting, timings)
- Email recipients — comma-separated, one email per recipient is sent

Click **Speichern**. The line connects automatically.

### 5. Upload greetings

Go to the **Ansagen** tab, drag-and-drop WAV or MP3 files. Then assign a greeting to each line in the **Leitungen** form.

---

## Multi-line architecture

Each `SipLine` row in the database represents one independent SIP connection.

Port allocation is automatic:

| Line ID | SIP port | RTP range |
|---------|----------|-----------|
| 1 | 5080 | 10000–10199 |
| 2 | 5081 | 10200–10399 |
| 3 | 5082 | 10400–10599 |
| N | 5079+N | 10000+(N-1)*200 … |

If a line loses its registration it reconnects after 30 seconds without affecting other lines.

The call log records `line_id` and a snapshot of `line_name` at the time of the call, so renaming a line does not corrupt historical records.

---

## Per-line email recipients

The `email_to` field on each `SipLine` is a comma-separated list:

```
foo@example.com, bar@example.com, third@example.com
```

The mailer sends **one individual email per recipient**. This means a delivery failure to one address does not block the others. The call log records `email_sent = true` if at least one delivery succeeded, and stores any failure details in `email_error`.

The `email_subject_template` field is also per line and supports the `{caller}` placeholder.

---

## Health endpoint (`/health`)

```
GET http://localhost:8107/health
```

Returns HTTP **200** when at least one SIP line is registered, **503** otherwise.

Example response body:

```json
{
  "status": "ok",
  "lines_total": 2,
  "lines_registered": 1,
  "lines": [
    {"id": 1, "name": "Leitung 1", "registered": true},
    {"id": 2, "name": "Leitung 2", "registered": false, "error": "credentials missing"}
  ],
  "uptime_seconds": 3600
}
```

**Uptime Kuma setup** — add an HTTP(s) monitor:
- URL: `http://<host>:8107/health`
- Expected status code: `200`
- Optional keyword check: `"ok"`

---

## REST API

### Lines

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/lines` | List all SIP lines |
| POST | `/api/lines` | Create a new line (JSON body) |
| GET | `/api/lines/{id}` | Get one line |
| PUT | `/api/lines/{id}` | Update a line (JSON body, all fields optional) |
| DELETE | `/api/lines/{id}` | Delete a line (also stops it) |
| POST | `/api/lines/{id}/restart` | Reconnect a single line |

### Calls

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/calls` | List calls (`?limit=N&line_id=N`) |
| DELETE | `/api/calls` | Delete all call logs and recordings |
| DELETE | `/api/calls/{id}` | Delete one call log + recording |
| DELETE | `/api/calls/{id}/recording` | Delete recording only, keep log entry |
| GET | `/api/calls/{id}/recording` | Download/stream recording |
| GET | `/api/status` | Aggregated SIP status |
| POST | `/api/sip/restart` | Restart all lines |

### Settings (SMTP)

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/settings` | Read SMTP settings |
| POST | `/api/settings` | Write SMTP settings (JSON body) |

### Greetings

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/greetings` | List greeting files |
| POST | `/api/greetings/upload` | Upload a greeting (multipart form) |
| DELETE | `/api/greetings/{name}` | Delete a greeting file |
| GET | `/api/greetings/play/{name}` | Stream a greeting for preview |

Interactive API docs: `http://localhost:8107/docs`

---

## Configuration reference

### Global settings (`/api/settings`)

| Key | Default | Description |
|-----|---------|-------------|
| `smtp_host` | – | SMTP server hostname |
| `smtp_port` | `587` | SMTP port |
| `smtp_use_tls` | `true` | STARTTLS (port 587) |
| `smtp_use_ssl` | `false` | Implicit SSL (port 465) |
| `smtp_username` | – | SMTP login username |
| `smtp_password` | – | SMTP login password |
| `email_from` | – | Sender address |
| `call_retention` | `10` | Maximum number of call log entries to keep |

### Per-line settings (SipLine model)

| Field | Default | Description |
|-------|---------|-------------|
| `name` | `Leitung 1` | Friendly label |
| `enabled` | `true` | Whether the line should connect on startup |
| `sip_username` | – | SIP authentication username |
| `sip_password` | – | SIP password |
| `sip_display_name` | – | Caller ID display name |
| `sip_domain` | – | SIP registrar domain |
| `proxy_server` | – | Proxy/registrar host |
| `proxy_port` | `5060` | Proxy port |
| `registration_server` | – | Registrar host |
| `registration_port` | `5060` | Registrar port |
| `registration_refresh` | `180` | Re-register interval (seconds) |
| `stun_enabled` | `false` | Enable STUN |
| `stun_server` | – | STUN server hostname |
| `stun_port` | `3478` | STUN port |
| `nat_refresh` | `20` | NAT keepalive interval (seconds) |
| `outbound_proxy_mode` | `automatic` | `always` / `automatic` / `never` |
| `outbound_server` | – | Alternative outbound proxy |
| `outbound_port` | `5060` | Outbound proxy port |
| `network_protocol` | `UDP only` | `UDP only` / `TCP only` / `TLS only` / `UDP+TCP` |
| `greeting_file` | – | Path to greeting file (set via Ansagen tab) |
| `ring_timeout` | `30` | Seconds to wait before auto-answering |
| `max_recording_duration` | `120` | Maximum recording length in seconds |
| `silence_timeout` | `5` | Hang up after N seconds of silence |
| `email_to` | – | Comma-separated recipient addresses |
| `email_subject_template` | `Neue Voicemail von {caller}` | Subject; `{caller}` is replaced |

---

## Database migration

When upgrading from a single-line version, `init_db()` calls `migrate_db()` which issues `ALTER TABLE` statements to add the `line_id` and `line_name` columns to existing `call_logs` tables. The migration is safe to run multiple times — each statement is wrapped in a `try/except` that ignores "column already exists" errors.

---

## Audio format

pyVoIP delivers and expects raw PCM audio:
- Sample rate: **8000 Hz**
- Bit depth: **16-bit signed little-endian**
- Channels: **mono**
- Chunk size: **20 ms** (320 bytes per chunk)

`pydub` + `ffmpeg` handle conversion from WAV/MP3 automatically.

---

## Troubleshooting

### A line shows "Offline" after saving
- Check credentials in the **Leitungen** tab for that line.
- Click **Neu verbinden** next to the line in the Nachrichten view.
- View logs: `docker compose logs -f`

### No audio in recordings
- Ensure ffmpeg is installed (it is in the Dockerfile).
- Verify the greeting file path is accessible inside the container.
- Confirm the RTP port range for that line is reachable (use `network_mode: host` if NAT is a problem).

### Recordings sound choppy or have gaps
Some SIP providers use Voice Activity Detection (VAD) and suppress RTP packets during silence. The container sends `a=silenceSupp:off` in the SDP answer to request continuous packet delivery, but not all providers honour it. If you experience gaps, this is a provider-side behaviour and cannot be fully controlled from the client. The recording engine fills suppressed intervals with silence automatically.

### Emails not sending
- Check SMTP settings in the **E-Mail** view.
- For Gmail: use an App Password and port 587 with STARTTLS.
- For port 465: set `smtp_use_ssl=true`, `smtp_use_tls=false`.
- Check the call log for the `email_error` field.

### Container logs
```bash
docker compose logs -f sip-anrufbeantworter
```

### Reset database
```bash
docker compose down
rm data/sip_anrufbeantworter.db
docker compose up -d
```

---

## Building from source

```bash
git clone https://github.com/mlandf/sip-anrufbeantworter.git
cd sip-anrufbeantworter
docker compose up -d --build
```

---

## Development (without Docker)

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8107
```

---

## Tests

The tests use only the standard library and run inside the running container, with their own database, directories and ports (SIP 5180 on the host). They include a complete call against a fake provider and take about two minutes:

```bash
tests/run_in_container.sh user@docker-host
```

---

## Firewall and NAT

### Required open ports (inbound)

For each SIP line the container needs to receive traffic on the following ports:

| Port | Protocol | Direction | Purpose |
|------|----------|-----------|---------|
| 5080 + (N−1) | UDP | inbound | SIP signalling for line N |
| 10000 + (N−1)×200 … +199 | UDP | inbound | RTP audio for line N |

**Example for a single line (line 1):**

```
UDP 5080   → SIP (REGISTER, INVITE, BYE, OPTIONS)
UDP 10000–10199 → RTP media (audio packets)
```

**Example for two lines:**

```
UDP 5080        → SIP line 1
UDP 5081        → SIP line 2
UDP 10000–10199 → RTP line 1
UDP 10200–10399 → RTP line 2
```

### Behind NAT / router

If the container runs behind a home router or firewall you need port-forwarding rules that send the above UDP ports to the container host. The container itself always binds to `0.0.0.0`; it detects its public IP automatically via HTTPS (ipify.org) and advertises it in SIP/SDP headers. The address is re-checked every 60 seconds; after a forced disconnect (new IP) all lines register again.

**iptables example** (host-level, adjust interface and IP):

```bash
# SIP signalling — line 1
iptables -A FORWARD -p udp --dport 5080 -d 192.168.1.100 -j ACCEPT

# RTP audio — line 1
iptables -A FORWARD -p udp --dport 10000:10199 -d 192.168.1.100 -j ACCEPT
```

**docker-compose** already maps these ports; ensure your router forwards them to the Docker host:

```yaml
ports:
  - "5080:5080/udp"
  - "10000-10199:10000-10199/udp"
```

### SIP keepalives

The container sends a double-CRLF keepalive packet to the SIP server every **25 seconds** (RFC 5626). This keeps the NAT/firewall state alive so incoming calls can reach the container without a static mapping for the outbound SIP port.

### Symmetric RTP

pyVoIP is patched to use **symmetric RTP** (RFC 4961): audio is sent from the same port it listens on (`inPort`). Many SIP providers require this — they reply to the source port of the first packet they receive. Without this patch, outbound RTP would leave from a random ephemeral port, and the provider's reply would be dropped by the NAT.

### `network_mode: host` alternative

If port-forwarding is not possible or you experience audio issues, switch the container to host networking:

```yaml
# docker-compose.yml
services:
  sip-anrufbeantworter:
    network_mode: host
```

In host mode the container binds directly to the host's network interfaces. Remove the `ports:` section when using this mode — it is ignored and causes a warning.

---

## Tested with

| Provider | Codec | Notes |
|----------|-------|-------|
| TNG (tng.de) | G.711 A-law (PCMA) | Uses aggressive VAD; symmetric RTP required (RFC 4961) |

**Provider compatibility notes:**

- **Codec:** Most German VoIP providers send **G.711 A-law (PCMA, payload type 8)**. The container handles this automatically.
- **Symmetric RTP:** Some providers (including TNG) ignore the SDP `m=audio` port and instead reply to the source port of the first RTP packet they receive. pyVoIP is patched to send from its listen port so that replies arrive on the correct port-forwarded socket.
- **VAD / silence suppression:** Providers may suppress RTP packets during pauses in speech to save bandwidth. The container requests continuous delivery via `a=silenceSupp:off` in the SDP, but provider support varies. Suppressed intervals are filled with silence in the recording.

The container should work with any standards-compliant SIP provider. If you have tested it with another provider, please open a PR to extend this table.

---

## Port summary

| Port | Protocol | Purpose |
|------|----------|---------|
| 8107 | TCP | Web UI / REST API |
| 5080 | UDP | SIP signalling — line 1 |
| 5081 | UDP | SIP signalling — line 2 |
| 5080+N-1 | UDP | SIP signalling — line N |
| 10000–10199 | UDP | RTP audio — line 1 |
| 10200–10399 | UDP | RTP audio — line 2 |
| 10000+(N-1)*200 … | UDP | RTP audio — line N |
