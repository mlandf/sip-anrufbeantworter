"""Send voicemail notification emails via SMTP with WAV attachment."""
from __future__ import annotations

import html
import logging
import smtplib
import ssl
from datetime import datetime
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Without a timeout a stalled mail server blocks the call thread forever.
SMTP_TIMEOUT = 30


def _format_duration(seconds: float) -> str:
    mins = int(seconds) // 60
    secs = int(seconds) % 60
    return f"{mins}:{secs:02d}"


def _build_html(caller: str, timestamp: datetime, duration: float) -> str:
    ts_str = timestamp.strftime("%d.%m.%Y %H:%M:%S")
    dur_str = _format_duration(duration)
    return f"""<!DOCTYPE html>
<html lang="de">
<head><meta charset="UTF-8"></head>
<body style="font-family: Arial, sans-serif; background: #f5f5f5; padding: 24px;">
  <div style="max-width: 480px; background: #fff; border-radius: 8px; padding: 32px;
              box-shadow: 0 2px 8px rgba(0,0,0,0.08);">
    <h2 style="color: #2c3e50; margin-top: 0;">&#128222; Neue Voicemail</h2>
    <table style="width: 100%; border-collapse: collapse; margin: 16px 0;">
      <tr>
        <td style="padding: 8px 0; color: #666; width: 40%;">Anrufer:</td>
        <td style="padding: 8px 0; font-weight: bold; color: #2c3e50;">{html.escape(caller)}</td>
      </tr>
      <tr style="background: #f9f9f9;">
        <td style="padding: 8px 4px; color: #666;">Datum &amp; Uhrzeit:</td>
        <td style="padding: 8px 4px; font-weight: bold; color: #2c3e50;">{ts_str}</td>
      </tr>
      <tr>
        <td style="padding: 8px 0; color: #666;">Dauer:</td>
        <td style="padding: 8px 0; font-weight: bold; color: #2c3e50;">{dur_str}</td>
      </tr>
    </table>
    <p style="color: #555; margin-bottom: 0;">
      Die Aufnahme ist als Anhang beigef&#252;gt.
    </p>
  </div>
</body>
</html>"""


def _build_attachment(recording_path: Optional[str]) -> Optional[MIMEBase]:
    """Build the WAV attachment part, or None if file not found."""
    if not recording_path:
        return None
    rec_path = Path(recording_path)
    if not rec_path.exists():
        logger.warning("Recording file not found: %s", recording_path)
        return None
    with open(rec_path, "rb") as f:
        attachment_data = f.read()
    part = MIMEBase("audio", "wav")
    part.set_payload(attachment_data)
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=rec_path.name)
    return part


def _send_single(
    smtp_host: str,
    smtp_port: int,
    use_tls: bool,
    use_ssl: bool,
    smtp_user: str,
    smtp_pass: str,
    from_addr: str,
    to_addr: str,
    subject: str,
    html_body: str,
    attachment: Optional[MIMEBase],
) -> None:
    """Send one email to one recipient. Raises on failure."""
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["X-Mailer"] = "SIP-Anrufbeantworter"
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    if attachment is not None:
        msg.attach(attachment)

    if use_ssl:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=SMTP_TIMEOUT, context=context) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.sendmail(from_addr, [to_addr], msg.as_bytes())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=SMTP_TIMEOUT) as server:
            server.ehlo()
            if use_tls:
                context = ssl.create_default_context()
                server.starttls(context=context)
                server.ehlo()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.sendmail(from_addr, [to_addr], msg.as_bytes())


def send_voicemail(
    caller: str,
    timestamp: datetime,
    duration: float,
    recording_path: Optional[str],
    settings: dict,
    recipients: list[str],
    subject_template: str = "Neue Voicemail von {caller}",
) -> dict:
    """
    Send voicemail notification emails to each recipient individually.

    Returns {"sent": [addr, ...], "failed": [addr, ...]}.
    """
    smtp_host: str = settings.get("smtp_host", "")
    smtp_port: int = int(settings.get("smtp_port", 587))
    use_tls: bool = settings.get("smtp_use_tls", "true").lower() == "true"
    use_ssl: bool = settings.get("smtp_use_ssl", "false").lower() == "true"
    smtp_user: str = settings.get("smtp_username", "")
    smtp_pass: str = settings.get("smtp_password", "")
    from_addr: str = settings.get("email_from", smtp_user)

    if not smtp_host:
        raise ValueError("SMTP host not configured.")
    if not recipients:
        raise ValueError("No email recipients provided.")

    subject = subject_template.replace("{caller}", caller)
    html_body = _build_html(caller, timestamp, duration)
    attachment = _build_attachment(recording_path)

    sent: list[str] = []
    failed: list[str] = []

    for addr in recipients:
        try:
            _send_single(
                smtp_host=smtp_host,
                smtp_port=smtp_port,
                use_tls=use_tls,
                use_ssl=use_ssl,
                smtp_user=smtp_user,
                smtp_pass=smtp_pass,
                from_addr=from_addr,
                to_addr=addr,
                subject=subject,
                html_body=html_body,
                attachment=attachment,
            )
            sent.append(addr)
            logger.info("Voicemail email sent to %s for caller %s", addr, caller)
        except Exception as exc:
            failed.append(addr)
            logger.error("Failed to send voicemail to %s: %s", addr, exc)

    return {"sent": sent, "failed": failed}
