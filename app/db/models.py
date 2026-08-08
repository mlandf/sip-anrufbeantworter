from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class CallLog(Base):
    __tablename__ = "call_logs"

    id = Column(Integer, primary_key=True, index=True)
    caller_id = Column(String(100), nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False)
    duration = Column(Float, default=0.0)  # seconds
    recording_path = Column(String(500), nullable=True)
    email_sent = Column(Boolean, default=False)
    email_error = Column(Text, nullable=True)
    line_id = Column(Integer, nullable=True)      # soft FK to sip_lines.id
    line_name = Column(String(100), nullable=True)  # snapshot at call time

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "caller_id": self.caller_id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "duration": self.duration,
            "recording_path": self.recording_path,
            "has_recording": bool(self.recording_path),
            "email_sent": self.email_sent,
            "email_error": self.email_error,
            "line_id": self.line_id,
            "line_name": self.line_name,
        }


class Setting(Base):
    __tablename__ = "settings"

    key = Column(String(200), primary_key=True)
    value = Column(Text, nullable=True)


class SipLine(Base):
    __tablename__ = "sip_lines"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, default="Leitung 1")
    enabled = Column(Boolean, default=True)
    # SIP connection
    sip_username = Column(String(200), default="")
    sip_password = Column(String(200), default="")
    sip_display_name = Column(String(200), default="")
    sip_domain = Column(String(200), default="")
    proxy_server = Column(String(200), default="")
    proxy_port = Column(Integer, default=5060)
    registration_server = Column(String(200), default="")
    registration_port = Column(Integer, default=5060)
    registration_refresh = Column(Integer, default=180)
    public_ip = Column(String(100), default="")  # manual override; empty = auto-detect
    stun_enabled = Column(Boolean, default=False)
    stun_server = Column(String(200), default="stun.l.google.com")
    stun_port = Column(Integer, default=19302)
    nat_refresh = Column(Integer, default=20)
    outbound_proxy_mode = Column(String(20), default="automatic")  # always/automatic/never
    outbound_server = Column(String(200), default="")
    outbound_port = Column(Integer, default=5060)
    network_protocol = Column(String(50), default="UDP only")
    # Answering machine
    greeting_file = Column(String(500), default="")
    recording_enabled = Column(Boolean, default=True)
    max_recording_duration = Column(Integer, default=120)
    silence_timeout = Column(Integer, default=5)
    ring_timeout = Column(Integer, default=30)
    # Email recipients (comma-separated)
    email_to = Column(Text, default="")
    email_subject_template = Column(String(200), default="Neue Voicemail von {caller}")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "sip_username": self.sip_username,
            "sip_password": self.sip_password,
            "sip_display_name": self.sip_display_name,
            "sip_domain": self.sip_domain,
            "proxy_server": self.proxy_server,
            "proxy_port": self.proxy_port,
            "registration_server": self.registration_server,
            "registration_port": self.registration_port,
            "registration_refresh": self.registration_refresh,
            "public_ip": self.public_ip,
            "stun_enabled": self.stun_enabled,
            "stun_server": self.stun_server,
            "stun_port": self.stun_port,
            "nat_refresh": self.nat_refresh,
            "outbound_proxy_mode": self.outbound_proxy_mode,
            "outbound_server": self.outbound_server,
            "outbound_port": self.outbound_port,
            "network_protocol": self.network_protocol,
            "greeting_file": self.greeting_file,
            "recording_enabled": self.recording_enabled,
            "max_recording_duration": self.max_recording_duration,
            "silence_timeout": self.silence_timeout,
            "ring_timeout": self.ring_timeout,
            "email_to": self.email_to,
            "email_subject_template": self.email_subject_template,
        }
