"""Cryptographic SQL approval service with atomic single-use enforcement."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import hmac
import json
import threading
from typing import Any
import uuid
from pydantic import BaseModel, Field

from nl2sql.contracts.pipeline import SQLParameter
from nl2sql.contracts.upstream import Dialect
from nl2sql.security.audit import AuditEventType, AuditLogger
from nl2sql.security.rbac import UserContext


class ApprovalState(str, Enum):
    ACTIVE = "ACTIVE"
    CONSUMED = "CONSUMED"
    INVALIDATED = "INVALIDATED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class ApprovalError(Exception):
    """Raised when execution approval is missing, invalid, expired, tampered, or reused."""


def normalize_sql_for_hash(sql: str) -> str:
    """Normalize SQL whitespace for deterministic cryptographic hashing."""
    return " ".join(sql.strip().split())


def compute_execution_hash(
    *,
    sql: str,
    dialect: Dialect,
    parameters: list[SQLParameter],
    connection_id: str,
    metadata_version: str,
    user_id: str,
    session_id: str,
) -> str:
    """Compute SHA-256 hash binding exact SQL, params, connection, schema version, user, and session."""
    canonical_params = sorted(
        [
            {"name": p.name.lstrip(":$@"), "value": p.value, "data_type": p.data_type}
            for p in parameters
        ],
        key=lambda item: item["name"],
    )
    payload = {
        "dialect": dialect.value,
        "connection_id": connection_id,
        "metadata_version": metadata_version,
        "user_id": user_id,
        "session_id": session_id,
        "sql": normalize_sql_for_hash(sql),
        "parameters": canonical_params,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class QueryVersion(BaseModel):
    """Immutable server-side record of a validated SQL query awaiting approval."""

    query_version_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    session_id: str
    connection_id: str
    metadata_version: str
    dialect: Dialect
    sql: str
    parameters: list[SQLParameter] = Field(default_factory=list)
    sql_sha256: str
    max_rows: int = 1000
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ApprovalRecord(BaseModel):
    """Explicit human approval record bound to a single QueryVersion and execution hash."""

    approval_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    query_version_id: str
    sql_sha256: str
    approved_by: str
    session_id: str
    connection_id: str
    metadata_version: str
    state: ApprovalState = ApprovalState.ACTIVE
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime
    used_at: datetime | None = None
    invalidation_reason: str | None = None


class VerifiedExecutionEnvelope(BaseModel):
    """Server-side verified payload handed to the JDBC execution service."""

    approval_id: str
    query_version_id: str
    sql: str
    dialect: Dialect
    parameters: list[SQLParameter]
    sql_sha256: str
    user_id: str
    session_id: str
    connection_id: str
    metadata_version: str
    max_rows: int
    token: str
    execution_id: str | None = None


class ApprovalService:
    """Manages immutable query versions, explicit approvals, HMAC tokens, and atomic single-use."""

    def __init__(
        self,
        *,
        signing_secret: str,
        ttl_seconds: int = 300,
        audit_logger: Any | None = None,
        store: Any | None = None,
    ) -> None:
        if not signing_secret or len(signing_secret) < 16:
            raise ValueError("ApprovalService requires a signing_secret of at least 16 characters.")
        self._secret = signing_secret.encode("utf-8")
        self._ttl_seconds = max(30, ttl_seconds)
        self._audit = audit_logger or AuditLogger()
        self._store = store
        self._lock = threading.Lock()
        self._versions: dict[str, QueryVersion] = {}
        self._approvals: dict[str, ApprovalRecord] = {}

    def register_query_version(
        self,
        *,
        user: UserContext,
        connection_id: str,
        metadata_version: str,
        dialect: Dialect,
        sql: str,
        parameters: list[SQLParameter] | None = None,
        max_rows: int = 1000,
        question: str = "",
        explanation: dict[str, Any] | None = None,
    ) -> QueryVersion:
        params = list(parameters or [])
        sql_hash = compute_execution_hash(
            sql=sql,
            dialect=dialect,
            parameters=params,
            connection_id=connection_id,
            metadata_version=metadata_version,
            user_id=user.user_id,
            session_id=user.session_id,
        )
        qv = QueryVersion(
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=connection_id,
            metadata_version=metadata_version,
            dialect=dialect,
            sql=sql.strip(),
            parameters=params,
            sql_sha256=sql_hash,
            max_rows=max_rows,
        )
        if self._store is not None:
            self._store.save_query_version(qv, question=question, explanation=explanation)
        else:
            with self._lock:
                self._versions[qv.query_version_id] = qv
        self._audit.log(
            AuditEventType.PREVIEW,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=connection_id,
            query_version_id=qv.query_version_id,
            details={"sql_sha256": sql_hash, "dialect": dialect.value, "max_rows": max_rows},
        )
        return qv

    def get_query_version(self, query_version_id: str) -> QueryVersion | None:
        if self._store is not None:
            return self._store.get_query_version(query_version_id)
        with self._lock:
            return self._versions.get(query_version_id)

    def approve(
        self,
        query_version_id: str,
        *,
        user: UserContext,
        now: datetime | None = None,
    ) -> tuple[ApprovalRecord, str]:
        """Issue a fresh, short-lived, signed approval bound to the exact QueryVersion."""
        ts = now or datetime.now(timezone.utc)
        if self._store is not None:
            qv = self._store.get_query_version(query_version_id)
            if qv is None:
                raise ApprovalError(f"Unknown query_version_id: {query_version_id}")
            if qv.user_id != user.user_id or qv.session_id != user.session_id:
                self._audit.log(
                    AuditEventType.DENY,
                    user_id=user.user_id,
                    session_id=user.session_id,
                    query_version_id=query_version_id,
                    outcome="DENIED",
                    details={"reason": "Approver does not match query owner/session."},
                )
                raise ApprovalError("Only the owning authenticated user/session may approve this query.")
            record = ApprovalRecord(
                query_version_id=qv.query_version_id,
                sql_sha256=qv.sql_sha256,
                approved_by=user.user_id,
                session_id=user.session_id,
                connection_id=qv.connection_id,
                metadata_version=qv.metadata_version,
                created_at=ts,
                expires_at=ts + timedelta(seconds=self._ttl_seconds),
            )
            self._store.save_approval(record)
            token = self._sign_token(record)
        else:
            with self._lock:
                qv = self._versions.get(query_version_id)
                if qv is None:
                    raise ApprovalError(f"Unknown query_version_id: {query_version_id}")
                if qv.user_id != user.user_id or qv.session_id != user.session_id:
                    self._audit.log(
                        AuditEventType.DENY,
                        user_id=user.user_id,
                        session_id=user.session_id,
                        query_version_id=query_version_id,
                        outcome="DENIED",
                        details={"reason": "Approver does not match query owner/session."},
                    )
                    raise ApprovalError("Only the owning authenticated user/session may approve this query.")

                record = ApprovalRecord(
                    query_version_id=qv.query_version_id,
                    sql_sha256=qv.sql_sha256,
                    approved_by=user.user_id,
                    session_id=user.session_id,
                    connection_id=qv.connection_id,
                    metadata_version=qv.metadata_version,
                    created_at=ts,
                    expires_at=ts + timedelta(seconds=self._ttl_seconds),
                )
                self._approvals[record.approval_id] = record
                token = self._sign_token(record)

        self._audit.log(
            AuditEventType.APPROVE,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=qv.connection_id,
            query_version_id=qv.query_version_id,
            approval_id=record.approval_id,
            details={"sql_sha256": qv.sql_sha256, "expires_at": record.expires_at.isoformat()},
        )
        return record, token

    def get_query_version(self, query_version_id: str) -> QueryVersion | None:
        """Return a persisted or in-memory query version for owner-scoped reuse."""
        if self._store is not None:
            return self._store.get_query_version(query_version_id)
        with self._lock:
            return self._versions.get(query_version_id)

    def reject_version(self, query_version_id: str, *, user: UserContext, reason: str = "") -> int:
        """Reject a query version after verifying owning user/session, invalidating active approvals."""
        qv = (
            self._store.get_query_version(query_version_id)
            if self._store is not None
            else self._versions.get(query_version_id)
        )
        if qv is None:
            raise ApprovalError(f"Unknown query_version_id: {query_version_id}")
        if qv.user_id != user.user_id or qv.session_id != user.session_id:
            self._audit.log(
                AuditEventType.DENY,
                user_id=user.user_id,
                session_id=user.session_id,
                query_version_id=query_version_id,
                outcome="DENIED",
                details={"reason": "Non-owner attempted to reject query version."},
            )
            raise ApprovalError("Only the owning authenticated user/session may reject this query.")
        invalidated = self.invalidate_for_version(
            query_version_id,
            reason=reason or f"Rejected by {user.user_id}",
        )
        self._audit.log(
            AuditEventType.REJECT,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=qv.connection_id,
            query_version_id=query_version_id,
            details={"invalidated_approvals": invalidated},
        )
        return invalidated

    def invalidate_for_version(self, query_version_id: str, reason: str) -> int:
        """Invalidate any active approvals for a query version (e.g., on edit or schema drift)."""
        if self._store is not None:
            invalidated = self._store.invalidate_for_version(query_version_id, reason)
            for rec in invalidated:
                self._audit.log(
                    AuditEventType.INVALIDATE,
                    user_id=rec.approved_by,
                    session_id=rec.session_id,
                    connection_id=rec.connection_id,
                    query_version_id=query_version_id,
                    approval_id=rec.approval_id,
                    details={"reason": reason},
                )
            return len(invalidated)

        count = 0
        with self._lock:
            for rec in self._approvals.values():
                if rec.query_version_id == query_version_id and rec.state == ApprovalState.ACTIVE:
                    rec.state = ApprovalState.INVALIDATED
                    rec.invalidation_reason = reason
                    count += 1
                    self._audit.log(
                        AuditEventType.INVALIDATE,
                        user_id=rec.approved_by,
                        session_id=rec.session_id,
                        connection_id=rec.connection_id,
                        query_version_id=query_version_id,
                        approval_id=rec.approval_id,
                        details={"reason": reason},
                    )
        return count

    def verify_and_consume(
        self,
        *,
        approval_id: str,
        token: str,
        user: UserContext,
        connection_id: str,
        metadata_version: str,
        sql_override: str | None = None,
        parameters_override: list[SQLParameter] | None = None,
        now: datetime | None = None,
    ) -> VerifiedExecutionEnvelope:
        """Atomically verify hash, owner, session, TTL, signature, and consume single-use approval."""
        ts = now or datetime.now(timezone.utc)
        if self._store is not None:
            claims = self._decode_and_verify_token_claims(token)
            if claims.get("approval_id") != approval_id:
                raise ApprovalError("Approval token does not match approval_id.")
            qv = self._store.get_query_version(str(claims.get("query_version_id") or ""))
            if qv is None:
                raise ApprovalError("Bound query version no longer exists.")
            effective_sql = qv.sql if sql_override is None else sql_override
            effective_params = qv.parameters if parameters_override is None else parameters_override
            expected_hash = compute_execution_hash(
                sql=effective_sql,
                dialect=qv.dialect,
                parameters=effective_params,
                connection_id=connection_id,
                metadata_version=metadata_version,
                user_id=user.user_id,
                session_id=user.session_id,
            )
            record = self._store.consume_atomic(
                approval_id=approval_id,
                sql_sha256=expected_hash,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=connection_id,
                metadata_version=metadata_version,
                now=ts,
            )
            if not self._verify_token(token, record):
                raise ApprovalError("Approval signature verification failed.")
        else:
            with self._lock:
                record = self._approvals.get(approval_id)
                if record is None:
                    raise ApprovalError(f"Unknown approval_id: {approval_id}")
                qv = self._versions.get(record.query_version_id)
                if qv is None:
                    raise ApprovalError("Bound query version no longer exists.")

                if record.state == ApprovalState.CONSUMED:
                    raise ApprovalError("Approval has already been consumed (replay blocked).")
                if record.state != ApprovalState.ACTIVE:
                    raise ApprovalError(f"Approval is no longer active (state={record.state.value}).")
                if ts >= record.expires_at:
                    record.state = ApprovalState.EXPIRED
                    raise ApprovalError("Approval has expired; request a fresh approval.")
                if record.approved_by != user.user_id or record.session_id != user.session_id:
                    raise ApprovalError("Authenticated user or session does not match approval binding.")
                if record.connection_id != connection_id or record.metadata_version != metadata_version:
                    record.state = ApprovalState.INVALIDATED
                    record.invalidation_reason = "Connection or metadata version changed."
                    raise ApprovalError("Connection or metadata version changed; approval invalidated.")

                if not self._verify_token(token, record):
                    raise ApprovalError("Approval signature verification failed.")

                effective_sql = qv.sql if sql_override is None else sql_override
                effective_params = qv.parameters if parameters_override is None else parameters_override
                recomputed = compute_execution_hash(
                    sql=effective_sql,
                    dialect=qv.dialect,
                    parameters=effective_params,
                    connection_id=connection_id,
                    metadata_version=metadata_version,
                    user_id=user.user_id,
                    session_id=user.session_id,
                )
                if not hmac.compare_digest(recomputed, record.sql_sha256):
                    record.state = ApprovalState.INVALIDATED
                    record.invalidation_reason = "Execution payload hash mismatch."
                    raise ApprovalError("SQL or parameters differ from approved hash; approval invalidated.")

                # Atomic single-use transition
                record.state = ApprovalState.CONSUMED
                record.used_at = ts

        return VerifiedExecutionEnvelope(
            approval_id=record.approval_id,
            query_version_id=qv.query_version_id,
            sql=qv.sql,
            dialect=qv.dialect,
            parameters=qv.parameters,
            sql_sha256=record.sql_sha256,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=connection_id,
            metadata_version=metadata_version,
            max_rows=qv.max_rows,
            token=token,
        )

    def _decode_and_verify_token_claims(self, token: str) -> dict[str, Any]:
        parts = token.split(".")
        if len(parts) != 2:
            raise ApprovalError("Malformed approval token.")
        b64_body, b64_sig = parts
        expected_sig = hmac.new(self._secret, b64_body.encode("ascii"), hashlib.sha256).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
        if not hmac.compare_digest(b64_sig, expected_b64):
            raise ApprovalError("Approval signature verification failed.")
        padded = b64_body + "=" * (-len(b64_body) % 4)
        try:
            return json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        except Exception as exc:
            raise ApprovalError("Failed to decode approval token.") from exc

    def _sign_token(self, record: ApprovalRecord) -> str:
        body: dict[str, Any] = {
            "approval_id": record.approval_id,
            "query_version_id": record.query_version_id,
            "sql_sha256": record.sql_sha256,
            "user_id": record.approved_by,
            "session_id": record.session_id,
            "connection_id": record.connection_id,
            "exp": int(record.expires_at.timestamp()),
        }
        raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        b64_body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        sig = hmac.new(self._secret, b64_body.encode("ascii"), hashlib.sha256).digest()
        b64_sig = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        return f"{b64_body}.{b64_sig}"

    def _verify_token(self, token: str, record: ApprovalRecord) -> bool:
        expected = self._sign_token(record)
        return hmac.compare_digest(token, expected)
