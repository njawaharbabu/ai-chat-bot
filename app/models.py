"""SQLAlchemy ORM models matching NRI India Desk workspace entities."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class WorkspaceSession(Base):
    """Represents a family workspace chat session, consent state, and FEMA allowance."""

    __tablename__ = "workspace_sessions"

    session_id = Column(String(64), primary_key=True, index=True)
    family_id = Column(String(64), nullable=False, index=True)
    user_name = Column(String(120), nullable=False)
    country_of_residence = Column(String(120), nullable=False, default="United Arab Emirates")
    residency_indication = Column(String(48), nullable=False, default="likely_non_resident")
    consent_granted = Column(Boolean, nullable=False, default=True)
    consent_version = Column(String(48), nullable=False, default="v1.0-2026-11-18")
    annual_query_limit = Column(Integer, nullable=False, default=5)
    queries_used = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow)

    messages = relationship("ChatMessage", back_populates="session", cascade="all, delete-orphan")
    escalations = relationship("FemaCaseEscalation", back_populates="session", cascade="all, delete-orphan")


class ChatMessage(Base):
    """Auditable chat turn with masked PII and rule metadata."""

    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), ForeignKey("workspace_sessions.session_id"), nullable=False, index=True)
    role = Column(String(16), nullable=False)
    content = Column(Text, nullable=False)
    intent = Column(String(64), nullable=True)
    metadata_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    session = relationship("WorkspaceSession", back_populates="messages")


class FemaCaseEscalation(Base):
    """Case record created when escalating to a named FEMA Advocate / CA (Screens D3, Workbench)."""

    __tablename__ = "fema_case_escalations"

    case_id = Column(String(32), primary_key=True, index=True)
    session_id = Column(String(64), ForeignKey("workspace_sessions.session_id"), nullable=False, index=True)
    service = Column(String(32), nullable=False, default="FEMA")
    request_type = Column(String(48), nullable=False)
    urgency = Column(String(16), nullable=False, default="standard")
    assigned_owner = Column(String(120), nullable=False, default="A. Kumar (FEMA Advocate)")
    status = Column(String(48), nullable=False, default="intake")
    summary = Column(Text, nullable=False)
    attachments_json = Column(Text, nullable=False, default="[]")
    payload_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    session = relationship("WorkspaceSession", back_populates="escalations")


class AuditLog(Base):
    """Immutable event trail across consent, rule evaluation, and advocate escalation."""

    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), nullable=False, index=True)
    event_type = Column(String(64), nullable=False)
    rule_version = Column(String(48), nullable=True)
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
