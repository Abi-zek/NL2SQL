"""Persistence models and stores for user-flagged incorrect SQL and admin review."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import json
import threading
from typing import Any
import uuid
from pydantic import BaseModel, Field


class FeedbackStatus(str, Enum):
    OPEN = "OPEN"
    IN_REVIEW = "IN_REVIEW"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class FeedbackCategory(str, Enum):
    WRONG_RESULTS = "WRONG_RESULTS"
    WRONG_FILTERS = "WRONG_FILTERS"
    WRONG_JOIN = "WRONG_JOIN"
    WRONG_AGGREGATION = "WRONG_AGGREGATION"
    SYNTAX_OR_EXECUTION_ERROR = "SYNTAX_OR_EXECUTION_ERROR"
    OTHER = "OTHER"


class FeedbackError(Exception):
    """Raised for invalid feedback lookup or ownership violations."""


class FeedbackRecord(BaseModel):
    feedback_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    query_version_id: str
    reported_by: str
    connection_id: str = ""
    question: str = ""
    sql_text: str = ""
    parameters: list[dict[str, Any]] = Field(default_factory=list)
    category: FeedbackCategory = FeedbackCategory.WRONG_RESULTS
    comment: str = ""
    expected_behavior: str = ""
    status: FeedbackStatus = FeedbackStatus.OPEN
    admin_notes: str = ""
    reviewed_by: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class InMemoryFeedbackStore:
    """Thread-safe in-memory store used when PostgreSQL DSN is not configured."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, FeedbackRecord] = {}

    def create(self, record: FeedbackRecord) -> FeedbackRecord:
        with self._lock:
            self._items[record.feedback_id] = record
        return record

    def list(self, *, status: FeedbackStatus | None = None, limit: int = 200) -> list[FeedbackRecord]:
        with self._lock:
            items = list(self._items.values())
        if status is not None:
            items = [i for i in items if i.status == status]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return items[:limit]

    def summary(self) -> dict[str, int]:
        with self._lock:
            items = list(self._items.values())
        counts = {st.value: 0 for st in FeedbackStatus}
        for item in items:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        counts["TOTAL"] = len(items)
        return counts

    def update(
        self,
        feedback_id: str,
        *,
        status: FeedbackStatus,
        admin_notes: str,
        reviewed_by: str,
    ) -> FeedbackRecord:
        now = datetime.now(timezone.utc)
        with self._lock:
            existing = self._items.get(feedback_id)
            if existing is None:
                raise FeedbackError(f"Unknown feedback_id: {feedback_id}")
            updated = existing.model_copy(
                update={
                    "status": status,
                    "admin_notes": admin_notes,
                    "reviewed_by": reviewed_by,
                    "updated_at": now,
                }
            )
            self._items[feedback_id] = updated
            return updated


class PostgresFeedbackStore:
    """PostgreSQL store for sql_feedback in nl2sql_app."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresFeedbackStore requires a non-empty DSN.")
        self._dsn = dsn
        self._initialized = False
        self._init_lock = threading.Lock()

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL persistence requires `psycopg[binary]`. Install with `pip install .[pgvector]`."
            ) from exc
        return psycopg.connect(self._dsn)

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sql_feedback (
                            feedback_id UUID PRIMARY KEY,
                            query_version_id UUID NOT NULL,
                            reported_by TEXT NOT NULL,
                            connection_id TEXT NOT NULL DEFAULT '',
                            question TEXT NOT NULL DEFAULT '',
                            sql_text TEXT NOT NULL DEFAULT '',
                            parameters_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                            category TEXT NOT NULL DEFAULT 'WRONG_RESULTS',
                            comment TEXT NOT NULL DEFAULT '',
                            expected_behavior TEXT NOT NULL DEFAULT '',
                            status TEXT NOT NULL DEFAULT 'OPEN',
                            admin_notes TEXT NOT NULL DEFAULT '',
                            reviewed_by TEXT NULL,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        );
                        """
                    )
                conn.commit()
            self._initialized = True

    def create(self, record: FeedbackRecord) -> FeedbackRecord:
        self._ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sql_feedback (
                        feedback_id, query_version_id, reported_by, connection_id,
                        question, sql_text, parameters_json, category, comment,
                        expected_behavior, status, admin_notes, reviewed_by,
                        created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        record.feedback_id,
                        record.query_version_id,
                        record.reported_by,
                        record.connection_id,
                        record.question,
                        record.sql_text,
                        json.dumps(record.parameters, default=str),
                        record.category.value,
                        record.comment,
                        record.expected_behavior,
                        record.status.value,
                        record.admin_notes,
                        record.reviewed_by,
                        record.created_at,
                        record.updated_at,
                    ),
                )
            conn.commit()
        return record

    def list(self, *, status: FeedbackStatus | None = None, limit: int = 200) -> list[FeedbackRecord]:
        self._ensure_schema()
        params: list[Any] = []
        where = ""
        if status is not None:
            where = "WHERE status = %s"
            params.append(status.value)
        params.append(limit)
        sql = f"""
            SELECT feedback_id::text, query_version_id::text, reported_by, connection_id,
                   question, sql_text, parameters_json, category, comment,
                   expected_behavior, status, admin_notes, reviewed_by,
                   created_at, updated_at
            FROM sql_feedback
            {where}
            ORDER BY created_at DESC
            LIMIT %s;
        """
        out: list[FeedbackRecord] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                for row in cur.fetchall():
                    raw_params = row[6] if isinstance(row[6], list) else json.loads(row[6] or "[]")
                    out.append(
                        FeedbackRecord(
                            feedback_id=row[0],
                            query_version_id=row[1],
                            reported_by=row[2],
                            connection_id=row[3],
                            question=row[4],
                            sql_text=row[5],
                            parameters=raw_params,
                            category=FeedbackCategory(row[7]),
                            comment=row[8],
                            expected_behavior=row[9],
                            status=FeedbackStatus(row[10]),
                            admin_notes=row[11],
                            reviewed_by=row[12],
                            created_at=row[13],
                            updated_at=row[14],
                        )
                    )
        return out

    def summary(self) -> dict[str, int]:
        self._ensure_schema()
        counts = {st.value: 0 for st in FeedbackStatus}
        total = 0
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status, COUNT(*) FROM sql_feedback GROUP BY status;")
                for status_val, cnt in cur.fetchall():
                    counts[str(status_val)] = int(cnt)
                    total += int(cnt)
        counts["TOTAL"] = total
        return counts

    def update(
        self,
        feedback_id: str,
        *,
        status: FeedbackStatus,
        admin_notes: str,
        reviewed_by: str,
    ) -> FeedbackRecord:
        self._ensure_schema()
        now = datetime.now(timezone.utc)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE sql_feedback
                    SET status = %s,
                        admin_notes = %s,
                        reviewed_by = %s,
                        updated_at = %s
                    WHERE feedback_id = %s
                    RETURNING feedback_id::text, query_version_id::text, reported_by, connection_id,
                              question, sql_text, parameters_json, category, comment,
                              expected_behavior, status, admin_notes, reviewed_by,
                              created_at, updated_at;
                    """,
                    (status.value, admin_notes, reviewed_by, now, feedback_id),
                )
                row = cur.fetchone()
                conn.commit()
        if row is None:
            raise FeedbackError(f"Unknown feedback_id: {feedback_id}")
        raw_params = row[6] if isinstance(row[6], list) else json.loads(row[6] or "[]")
        return FeedbackRecord(
            feedback_id=row[0],
            query_version_id=row[1],
            reported_by=row[2],
            connection_id=row[3],
            question=row[4],
            sql_text=row[5],
            parameters=raw_params,
            category=FeedbackCategory(row[7]),
            comment=row[8],
            expected_behavior=row[9],
            status=FeedbackStatus(row[10]),
            admin_notes=row[11],
            reviewed_by=row[12],
            created_at=row[13],
            updated_at=row[14],
        )
