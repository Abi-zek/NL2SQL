"""Structured audit logging with automatic credential/secret redaction."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field

_SENSITIVE_KEY_PARTS = ("password", "secret", "token", "api_key", "authorization", "credential", "dsn")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for k, v in value.items():
            if any(part in str(k).lower() for part in _SENSITIVE_KEY_PARTS):
                redacted[k] = "***REDACTED***"
            else:
                redacted[k] = _redact(v)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class AuditEventType(str, Enum):
    AUTH = "AUTH"
    QUERY_SUBMIT = "QUERY_SUBMIT"
    CACHE_HIT = "CACHE_HIT"
    CLARIFY = "CLARIFY"
    SQL_GEN = "SQL_GEN"
    VALIDATE = "VALIDATE"
    PREVIEW = "PREVIEW"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    INVALIDATE = "INVALIDATE"
    EXECUTE = "EXECUTE"
    CANCEL = "CANCEL"
    EXPORT_CSV = "EXPORT_CSV"
    EXPORT_EXCEL = "EXPORT_EXCEL"
    VISUALIZE = "VISUALIZE"
    FLAG_SQL = "FLAG_SQL"
    FEEDBACK_REVIEW = "FEEDBACK_REVIEW"
    DENY = "DENY"
    FAIL = "FAIL"
    SAVED_QUERY = "SAVED_QUERY"
    QUERY_HISTORY = "QUERY_HISTORY"


class AuditEvent(BaseModel):
    """Immutable lifecycle audit entry."""

    event_type: AuditEventType
    user_id: str | None = None
    session_id: str | None = None
    connection_id: str | None = None
    query_version_id: str | None = None
    approval_id: str | None = None
    outcome: str = "OK"
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AuditLogger:
    """In-memory audit sink (replace/wrap with PostgreSQL repository in deployment)."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    def log(
        self,
        event_type: AuditEventType,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        connection_id: str | None = None,
        query_version_id: str | None = None,
        approval_id: str | None = None,
        outcome: str = "OK",
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            event_type=event_type,
            user_id=user_id,
            session_id=session_id,
            connection_id=connection_id,
            query_version_id=query_version_id,
            approval_id=approval_id,
            outcome=outcome,
            details=_redact(details or {}),
        )
        self._events.append(event)
        return event

    def list_events(self, *, user_id: str | None = None, event_type: AuditEventType | None = None) -> list[AuditEvent]:
        out = self._events
        if user_id is not None:
            out = [e for e in out if e.user_id == user_id]
        if event_type is not None:
            out = [e for e in out if e.event_type == event_type]
        return list(out)
