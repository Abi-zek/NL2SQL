"""Enterprise FastAPI orchestrator integrating NLU, Schema Linking, SQL Gen, Validation, RBAC, Approval, and Audit."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any, Callable, Literal
import uuid
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
import httpx
import jwt
from pydantic import BaseModel, Field

from nl2sql.approval import ApprovalError, ApprovalService, VerifiedExecutionEnvelope
from nl2sql.clients import MetadataServiceClient
from nl2sql.config import NL2SQLSettings
from nl2sql.contracts.pipeline import (
    ClarificationAnswer,
    ClarificationQuestion,
    FewShotExample,
    NL2SQLRequest,
    PipelineStatus,
    SQLExplanation,
    SQLParameter,
    ValidationIssue,
)
from nl2sql.contracts.upstream import Dialect, MetadataCatalog
from nl2sql.db import PostgresApprovalStore, PostgresAuditLogger, PostgresRBACRepository
from nl2sql.feedback import (
    FeedbackCategory,
    FeedbackError,
    FeedbackRecord,
    FeedbackStatus,
    InMemoryFeedbackStore,
    PostgresFeedbackStore,
)
from nl2sql.linking import HybridSchemaLinker
from nl2sql.nlu import NLUExtractor
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from nl2sql.security import (
    AuditEvent,
    AuditEventType,
    AuditLogger,
    RBACPolicyEngine,
    RolePolicy,
    UserContext,
)
from nl2sql.validation import ExecutionPolicyValidator


class LoginRequest(BaseModel):
    user_id: str = Field(min_length=1)
    roles: list[str] = Field(default_factory=lambda: ["analyst"])
    mfa_verified: bool = True


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    session_id: str
    user_id: str
    roles: list[str]


class SubmitQueryRequest(BaseModel):
    question: str = Field(min_length=1)
    connection_id: str = Field(min_length=1)
    clarifications: list[ClarificationAnswer] = Field(default_factory=list)
    few_shot_examples: list[FewShotExample] = Field(default_factory=list)
    skip_ambiguity_check: bool = False


class SubmitQueryResponse(BaseModel):
    status: str
    dialect: Dialect
    metadata_version: str = ""
    query_version_id: str | None = None
    sql: str | None = None
    parameters: list[SQLParameter] = Field(default_factory=list)
    sql_sha256: str | None = None
    max_rows: int = 1000
    explanation: SQLExplanation | None = None
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    error_message: str | None = None


class ApproveResponse(BaseModel):
    approval_id: str
    query_version_id: str
    sql_sha256: str
    token: str
    expires_at: datetime


class ExecuteQueryRequest(BaseModel):
    approval_id: str
    token: str
    connection_id: str
    metadata_version: str
    execution_id: str | None = None


class ExecutionStatusResponse(BaseModel):
    execution_id: str
    query_version_id: str | None = None
    approval_id: str | None = None
    connection_id: str | None = None
    status: str
    elapsed_ms: int = 0
    row_count: int | None = None
    error: str | None = None


class ExecuteQueryResponse(BaseModel):
    execution_id: str
    query_version_id: str
    approval_id: str
    columns: list[str] = Field(default_factory=list)
    column_types: dict[str, str] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_ms: int = 0


ActivityEventType = Literal[
    AuditEventType.EXPORT_CSV,
    AuditEventType.EXPORT_EXCEL,
    AuditEventType.VISUALIZE,
]


class TrackActivityRequest(BaseModel):
    event_type: ActivityEventType
    connection_id: str | None = None
    query_version_id: str | None = None
    approval_id: str | None = None
    execution_id: str | None = None
    row_count: int | None = Field(default=None, ge=0)
    format: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class TrackActivityResponse(BaseModel):
    status: str = "RECORDED"
    event_type: AuditEventType
    timestamp: datetime


class FlagQueryRequest(BaseModel):
    category: FeedbackCategory = FeedbackCategory.WRONG_RESULTS
    comment: str = Field(default="", max_length=2000)
    expected_behavior: str = Field(default="", max_length=2000)
    question: str = Field(default="", max_length=4000)


class UpdateFeedbackRequest(BaseModel):
    status: FeedbackStatus
    admin_notes: str = Field(default="", max_length=2000)


def default_rbac_engine() -> RBACPolicyEngine:
    engine = RBACPolicyEngine()
    engine.register_policy(
        RolePolicy(
            role_name="analyst",
            allowed_connections={"*"},
            allowed_tables={"*"},
            denied_columns={"public.customers.phone", "public.customers.email"},
            can_execute=True,
            max_rows=1000,
        )
    )
    engine.register_policy(
        RolePolicy(
            role_name="admin",
            allowed_connections={"*"},
            allowed_tables={"*"},
            can_execute=True,
            max_rows=5000,
        )
    )
    return engine


def create_app(
    *,
    settings: NL2SQLSettings | None = None,
    pipeline: NL2SQLPipeline | None = None,
    schema_linker: HybridSchemaLinker | None = None,
    rbac_engine: RBACPolicyEngine | None = None,
    approval_service: ApprovalService | None = None,
    audit_logger: AuditLogger | None = None,
    feedback_store: Any | None = None,
    catalog_provider: Callable[[str], MetadataCatalog] | None = None,
    executor_fn: Callable[[VerifiedExecutionEnvelope], dict[str, Any]] | None = None,
    jwt_secret: str = "dev-only-jwt-secret-override-via-env-32bytes!",
) -> FastAPI:
    """Create configured FastAPI application for enterprise NL2SQL orchestration."""
    cfg = settings or NL2SQLSettings()
    is_prod = cfg.require_persistence or cfg.environment.strip().lower() == "production"
    if is_prod:
        if not cfg.app_db_dsn.strip():
            raise RuntimeError("Production mode requires NL2SQL_APP_DB_DSN (no silent memory fallback).")
        if not cfg.jwt_secret.strip() or len(cfg.jwt_secret.strip()) < 16:
            raise RuntimeError("Production mode requires NL2SQL_JWT_SECRET (>=16 chars).")
        if not cfg.approval_signing_secret.strip() or len(cfg.approval_signing_secret.strip()) < 16:
            raise RuntimeError("Production mode requires NL2SQL_APPROVAL_SIGNING_SECRET (>=16 chars).")

    rbac_repo = PostgresRBACRepository(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    audit = audit_logger or (PostgresAuditLogger(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else AuditLogger())
    feedback = feedback_store or (
        PostgresFeedbackStore(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else InMemoryFeedbackStore()
    )
    rbac = rbac_engine or (rbac_repo.load_policy_engine() if rbac_repo is not None else default_rbac_engine())
    signing_secret = cfg.approval_signing_secret or "dev-only-approval-secret-override-32bytes!"
    approval_store = PostgresApprovalStore(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    approvals = approval_service or ApprovalService(
        signing_secret=signing_secret,
        ttl_seconds=cfg.approval_ttl_seconds,
        audit_logger=audit,
        store=approval_store,
    )
    resolved_jwt_secret = cfg.jwt_secret or jwt_secret
    validator = ExecutionPolicyValidator(
        rbac_engine=rbac,
        max_joins=cfg.max_execution_joins,
        max_subquery_depth=cfg.max_execution_subquery_depth,
        max_rows=cfg.max_execution_rows,
        require_limit=True,
    )
    metadata_client = MetadataServiceClient(
        cfg.metadata_service_url,
        internal_token=cfg.metadata_service_token,
    )
    nlu = NLUExtractor()
    linker = schema_linker or HybridSchemaLinker(nlu_extractor=nlu, metadata_client=metadata_client)
    executions_lock = threading.Lock()
    executions: dict[str, dict[str, Any]] = {}

    _cached_pipeline: NL2SQLPipeline | None = pipeline

    def get_pipeline() -> NL2SQLPipeline:
        nonlocal _cached_pipeline
        if _cached_pipeline is not None:
            return _cached_pipeline
        embedder = create_embedding_provider(cfg)
        store = InMemoryVectorStore(dimensions=embedder.dimensions)
        retriever = SemanticContextRetriever(embedder, store, default_top_k=cfg.retrieval_top_k)
        _cached_pipeline = NL2SQLPipeline(
            llm_provider=create_llm_provider(cfg),
            retriever=retriever,
            settings=cfg,
        )
        return _cached_pipeline

    def load_catalog(connection_id: str) -> MetadataCatalog:
        if catalog_provider is not None:
            return catalog_provider(connection_id)
        catalog = metadata_client.fetch_metadata_catalog(connection_id=connection_id)
        # Overlay APPROVED semantic descriptions, synonyms, and approved joins when semantic DB is reachable.
        if cfg.app_db_dsn.strip():
            try:
                from nl2sql.semantic import enrich_catalog_from_postgres
                base_dsn = cfg.app_db_dsn.rsplit("/", 1)[0]
                if connection_id == "conn-nabfid":
                    cat_dsn, sem_dsn = f"{base_dsn}/nabfid_catalog", f"{base_dsn}/nabfid_semantic"
                else:
                    cat_dsn, sem_dsn = f"{base_dsn}/bankcorp_catalog", f"{base_dsn}/bankcorp_semantic"
                catalog = enrich_catalog_from_postgres(catalog, catalog_dsn=cat_dsn, semantic_dsn=sem_dsn)
            except Exception:
                pass
        return catalog

    def run_remote_execution(envelope: VerifiedExecutionEnvelope) -> dict[str, Any]:
        if executor_fn is not None:
            return executor_fn(envelope)
        headers = {"Accept": "application/json"}
        if cfg.metadata_service_token:
            headers["X-Internal-Service-Token"] = cfg.metadata_service_token
        payload = {
            "approvalId": envelope.approval_id,
            "queryVersionId": envelope.query_version_id,
            "sql": envelope.sql,
            "dialect": envelope.dialect.value,
            "parameters": [p.model_dump() for p in envelope.parameters],
            "sqlSha256": envelope.sql_sha256,
            "userId": envelope.user_id,
            "sessionId": envelope.session_id,
            "connectionId": envelope.connection_id,
            "metadataVersion": envelope.metadata_version,
            "maxRows": envelope.max_rows,
            "timeoutMs": cfg.execution_timeout_ms,
            "token": envelope.token,
            "executionId": envelope.execution_id,
        }
        with httpx.Client(timeout=max(5.0, cfg.execution_timeout_ms / 1000.0 + 5.0)) as client:
            resp = client.post(f"{cfg.metadata_service_url.rstrip('/')}/api/execute", json=payload, headers=headers)
            if resp.is_error:
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=resp.text,
                )
            return resp.json()

    def get_current_user(authorization: str | None = Header(default=None)) -> UserContext:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token.")
        token = authorization.split(" ", 1)[1].strip()
        try:
            claims = jwt.decode(token, resolved_jwt_secret, algorithms=["HS256"])
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Invalid token: {exc}") from exc
        return UserContext(
            user_id=str(claims["sub"]),
            session_id=str(claims["sid"]),
            roles=list(claims.get("roles") or []),
            mfa_verified=bool(claims.get("mfa", False)),
        )

    app = FastAPI(title="Enterprise NL2SQL Orchestrator", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_status = "MEMORY"
        if cfg.app_db_dsn.strip():
            try:
                import psycopg
                with psycopg.connect(cfg.app_db_dsn, connect_timeout=2) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1;")
                db_status = "UP"
            except Exception:
                db_status = "DOWN"
        return {"status": "UP" if db_status != "DOWN" else "DEGRADED", "app_db": db_status}

    @app.get("/api/v1/connections")
    def list_connections(user: UserContext = Depends(get_current_user)) -> list[dict[str, Any]]:
        if rbac_repo is not None:
            import psycopg
            with psycopg.connect(cfg.app_db_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT connection_id, display_name, dialect, schema_pattern, is_read_only_enforced "
                        "FROM app_db_connections WHERE is_active = TRUE ORDER BY connection_id;"
                    )
                    rows = [
                        {
                            "connection_id": r[0],
                            "display_name": r[1],
                            "dialect": r[2],
                            "schema_pattern": r[3],
                            "is_read_only_enforced": bool(r[4]),
                        }
                        for r in cur.fetchall()
                        if rbac.can_access_connection(user, r[0]).allowed
                    ]
                    if rows:
                        return rows
        default_conn = {
            "connection_id": "conn-bankcorp",
            "display_name": "Bankcorp PostgreSQL",
            "dialect": cfg.default_dialect.value,
            "schema_pattern": "public",
            "is_read_only_enforced": True,
        }
        return [default_conn] if rbac.can_access_connection(user, default_conn["connection_id"]).allowed else []

    @app.get("/api/v1/catalog/tables")
    def list_catalog_tables(
        connection_id: str = "conn-bankcorp",
        user: UserContext = Depends(get_current_user),
    ) -> dict[str, Any]:
        conn_check = rbac.can_access_connection(user, connection_id)
        if not conn_check.allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=conn_check.reason)
        raw_catalog = load_catalog(connection_id)
        catalog = rbac.filter_catalog(user, raw_catalog)
        return {
            "connection_id": catalog.connection_id,
            "database_name": catalog.database_name,
            "dialect": catalog.dialect.value,
            "metadata_version": catalog.metadata_version,
            "tables": [
                {
                    "schema_name": t.schema_name,
                    "table_name": t.table_name,
                    "description": t.description,
                    "columns": [c.name for c in t.columns],
                }
                for t in catalog.tables
            ],
        }

    @app.post("/api/v1/auth/login", response_model=LoginResponse)
    def login(req: LoginRequest) -> LoginResponse:
        roles = req.roles
        if rbac_repo is not None:
            db_roles = rbac_repo.get_user_roles(req.user_id)
            if not db_roles:
                audit.log(
                    AuditEventType.DENY,
                    user_id=req.user_id,
                    outcome="DENIED",
                    details={"reason": "User not registered or has no active RBAC roles."},
                )
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User not authorized.")
            roles = db_roles
        session_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        token = jwt.encode(
            {
                "sub": req.user_id,
                "sid": session_id,
                "roles": roles,
                "mfa": req.mfa_verified,
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(hours=4)).timestamp()),
            },
            resolved_jwt_secret,
            algorithm="HS256",
        )
        audit.log(
            AuditEventType.AUTH,
            user_id=req.user_id,
            session_id=session_id,
            details={"roles": roles, "mfa_verified": req.mfa_verified},
        )
        return LoginResponse(
            access_token=token,
            session_id=session_id,
            user_id=req.user_id,
            roles=roles,
        )

    @app.post("/api/v1/queries/submit", response_model=SubmitQueryResponse)
    def submit_query(req: SubmitQueryRequest, user: UserContext = Depends(get_current_user)) -> SubmitQueryResponse:
        conn_check = rbac.can_access_connection(user, req.connection_id)
        if not conn_check.allowed:
            audit.log(
                AuditEventType.DENY,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="DENIED",
                details={"reason": conn_check.reason},
            )
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=conn_check.reason)

        audit.log(
            AuditEventType.QUERY_SUBMIT,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=req.connection_id,
            details={"question_len": len(req.question)},
        )

        raw_catalog = load_catalog(req.connection_id)
        catalog = rbac.filter_catalog(user, raw_catalog)
        table_id_map: dict[str, int] = {}
        if catalog_provider is None:
            try:
                from nl2sql.clients import CatalogMapper
                table_id_map = CatalogMapper.build_table_id_map(
                    metadata_client.get_catalog_tables(connection_id=req.connection_id)
                )
            except Exception:
                table_id_map = {}
        linking_result = linker.link(req.question, catalog, table_name_to_id=table_id_map or None)
        nl2sql_req = NL2SQLRequest(
            question=req.question,
            catalog=catalog,
            linking_result=linking_result,
            clarifications=req.clarifications,
            few_shot_examples=req.few_shot_examples,
            skip_ambiguity_check=req.skip_ambiguity_check,
        )
        try:
            resp = get_pipeline().run(nl2sql_req)
        except httpx.HTTPStatusError as exc:
            detail = f"LLM provider error ({exc.response.status_code}): {exc.response.text[:300]}"
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="FAILED",
                details={"error": detail},
            )
            return SubmitQueryResponse(
                status=PipelineStatus.FAILED.value,
                dialect=catalog.dialect,
                error_message=detail,
            )
        except httpx.HTTPError as exc:
            detail = f"LLM provider connection error: {exc}"
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="FAILED",
                details={"error": detail},
            )
            return SubmitQueryResponse(
                status=PipelineStatus.FAILED.value,
                dialect=catalog.dialect,
                error_message=detail,
            )

        if resp.status == PipelineStatus.NEEDS_CLARIFICATION:
            audit.log(
                AuditEventType.CLARIFY,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                details={"questions": len(resp.clarification_questions)},
            )
            return SubmitQueryResponse(
                status=resp.status.value,
                dialect=resp.dialect,
                clarification_questions=resp.clarification_questions,
            )

        if resp.status == PipelineStatus.FAILED or resp.generated_sql is None:
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="FAILED",
                details={"error": resp.error_message},
            )
            return SubmitQueryResponse(
                status=PipelineStatus.FAILED.value,
                dialect=resp.dialect,
                validation_issues=resp.validation_issues,
                error_message=resp.error_message,
            )

        # Independent execution-time validation (AST + RBAC + limits + dangerous functions)
        # Validate against full raw_catalog so unauthorized table/column references are explicitly flagged.
        val = validator.validate(
            resp.generated_sql.sql,
            raw_catalog,
            resp.generated_sql.parameters,
            user=user,
        )
        audit.log(
            AuditEventType.VALIDATE,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=req.connection_id,
            outcome="OK" if val.is_allowed else "BLOCKED",
            details={"issues": [i.code for i in val.issues]},
        )
        if not val.is_allowed:
            return SubmitQueryResponse(
                status="validation_blocked",
                dialect=resp.dialect,
                sql=resp.generated_sql.sql,
                parameters=resp.generated_sql.parameters,
                validation_issues=val.issues,
                error_message="Generated SQL blocked by independent execution policy validator.",
            )

        qv = approvals.register_query_version(
            user=user,
            connection_id=req.connection_id,
            metadata_version=catalog.metadata_version,
            dialect=catalog.dialect,
            sql=resp.generated_sql.sql,
            parameters=resp.generated_sql.parameters,
            max_rows=val.effective_max_rows,
            question=req.question,
            explanation=resp.generated_sql.explanation.model_dump(),
        )
        return SubmitQueryResponse(
            status=PipelineStatus.SQL_READY.value,
            dialect=resp.dialect,
            metadata_version=catalog.metadata_version,
            query_version_id=qv.query_version_id,
            sql=qv.sql,
            parameters=qv.parameters,
            sql_sha256=qv.sql_sha256,
            max_rows=qv.max_rows,
            explanation=resp.generated_sql.explanation,
            validation_issues=val.issues,
        )

    @app.post("/api/v1/queries/{query_version_id}/approve", response_model=ApproveResponse)
    def approve_query(query_version_id: str, user: UserContext = Depends(get_current_user)) -> ApproveResponse:
        try:
            rec, token = approvals.approve(query_version_id, user=user)
        except ApprovalError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        return ApproveResponse(
            approval_id=rec.approval_id,
            query_version_id=rec.query_version_id,
            sql_sha256=rec.sql_sha256,
            token=token,
            expires_at=rec.expires_at,
        )

    @app.post("/api/v1/queries/{query_version_id}/reject")
    def reject_query(query_version_id: str, user: UserContext = Depends(get_current_user)) -> dict[str, Any]:
        try:
            invalidated = approvals.reject_version(query_version_id, user=user)
        except ApprovalError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        return {"status": "REJECTED", "query_version_id": query_version_id, "invalidated": invalidated}

    @app.post("/api/v1/queries/{query_version_id}/execute", response_model=ExecuteQueryResponse)
    def execute_query(
        query_version_id: str,
        req: ExecuteQueryRequest,
        user: UserContext = Depends(get_current_user),
    ) -> ExecuteQueryResponse:
        try:
            envelope = approvals.verify_and_consume(
                approval_id=req.approval_id,
                token=req.token,
                user=user,
                connection_id=req.connection_id,
                metadata_version=req.metadata_version,
            )
            if envelope.query_version_id != query_version_id:
                raise ApprovalError("query_version_id does not match approved envelope.")
        except ApprovalError as exc:
            audit.log(
                AuditEventType.DENY,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                query_version_id=query_version_id,
                approval_id=req.approval_id,
                outcome="DENIED",
                details={"reason": str(exc)},
            )
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

        execution_id = (req.execution_id or "").strip() or str(uuid.uuid4())
        envelope = envelope.model_copy(update={"execution_id": execution_id})
        started_monotonic = time.monotonic()
        with executions_lock:
            executions[execution_id] = {
                "execution_id": execution_id,
                "query_version_id": envelope.query_version_id,
                "approval_id": envelope.approval_id,
                "user_id": user.user_id,
                "session_id": user.session_id,
                "connection_id": req.connection_id,
                "status": "RUNNING",
                "started_monotonic": started_monotonic,
                "elapsed_ms": 0,
                "row_count": None,
                "error": None,
            }

        try:
            result = run_remote_execution(envelope)
        except HTTPException as exc:
            elapsed_ms = int((time.monotonic() - started_monotonic) * 1000)
            with executions_lock:
                rec = executions.get(execution_id)
                if rec is not None and rec["status"] == "RUNNING":
                    rec["status"] = "CANCELLED" if exc.status_code == status.HTTP_409_CONFLICT else "FAILED"
                    rec["elapsed_ms"] = elapsed_ms
                    rec["error"] = str(exc.detail)
                current_status = rec["status"] if rec is not None else "FAILED"
            if current_status != "CANCELLED":
                audit.log(
                    AuditEventType.FAIL,
                    user_id=user.user_id,
                    session_id=user.session_id,
                    connection_id=req.connection_id,
                    query_version_id=envelope.query_version_id,
                    approval_id=envelope.approval_id,
                    outcome="FAILED",
                    details={"status_code": exc.status_code, "error": exc.detail, "execution_id": execution_id},
                )
            raise
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started_monotonic) * 1000)
            with executions_lock:
                rec = executions.get(execution_id)
                if rec is not None and rec["status"] == "RUNNING":
                    rec["status"] = "FAILED"
                    rec["elapsed_ms"] = elapsed_ms
                    rec["error"] = str(exc)
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                query_version_id=envelope.query_version_id,
                approval_id=envelope.approval_id,
                outcome="FAILED",
                details={"error": str(exc), "execution_id": execution_id},
            )
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        elapsed_ms = int(result.get("executionMs") or int((time.monotonic() - started_monotonic) * 1000))
        row_count = int(result.get("rowCount") or 0)
        resolved_execution_id = str(result.get("executionId") or execution_id)
        with executions_lock:
            rec = executions.get(execution_id)
            was_cancelled = rec is not None and rec["status"] == "CANCELLED"
            if rec is not None and not was_cancelled:
                rec["status"] = "COMPLETED"
                rec["elapsed_ms"] = elapsed_ms
                rec["row_count"] = row_count
        if was_cancelled:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Execution was cancelled by user.",
            )

        audit.log(
            AuditEventType.EXECUTE,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=req.connection_id,
            query_version_id=envelope.query_version_id,
            approval_id=envelope.approval_id,
            details={
                "sql_sha256": envelope.sql_sha256,
                "execution_id": resolved_execution_id,
                "row_count": row_count,
                "execution_ms": elapsed_ms,
            },
        )
        return ExecuteQueryResponse(
            execution_id=resolved_execution_id,
            query_version_id=envelope.query_version_id,
            approval_id=envelope.approval_id,
            columns=list(result.get("columns") or []),
            column_types=dict(result.get("columnTypes") or {}),
            rows=list(result.get("rows") or []),
            row_count=row_count,
            truncated=bool(result.get("truncated", False)),
            execution_ms=elapsed_ms,
        )

    @app.get("/api/v1/executions/{execution_id}/status", response_model=ExecutionStatusResponse)
    def get_execution_status(
        execution_id: str,
        user: UserContext = Depends(get_current_user),
    ) -> ExecutionStatusResponse:
        with executions_lock:
            rec = executions.get(execution_id)
            if rec is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown execution_id: {execution_id}")
            if rec["user_id"] != user.user_id and not _is_admin(user):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this execution.")
            snapshot = dict(rec)

        if snapshot["status"] == "RUNNING":
            snapshot["elapsed_ms"] = int((time.monotonic() - snapshot["started_monotonic"]) * 1000)
            if executor_fn is None:
                headers = {"Accept": "application/json"}
                if cfg.metadata_service_token:
                    headers["X-Internal-Service-Token"] = cfg.metadata_service_token
                try:
                    with httpx.Client(timeout=3.0) as client:
                        resp = client.get(
                            f"{cfg.metadata_service_url.rstrip('/')}/api/execute/{execution_id}/status",
                            headers=headers,
                        )
                        if resp.is_success:
                            remote = resp.json()
                            snapshot["status"] = str(remote.get("status") or snapshot["status"])
                            snapshot["elapsed_ms"] = int(remote.get("elapsedMs") or snapshot["elapsed_ms"])
                            if remote.get("rowCount") is not None:
                                snapshot["row_count"] = int(remote["rowCount"])
                            if remote.get("error"):
                                snapshot["error"] = str(remote["error"])
                except httpx.HTTPError:
                    pass

        return ExecutionStatusResponse(
            execution_id=snapshot["execution_id"],
            query_version_id=snapshot.get("query_version_id"),
            approval_id=snapshot.get("approval_id"),
            connection_id=snapshot.get("connection_id"),
            status=snapshot["status"],
            elapsed_ms=int(snapshot["elapsed_ms"]),
            row_count=snapshot.get("row_count"),
            error=snapshot.get("error"),
        )

    @app.post("/api/v1/executions/{execution_id}/cancel", response_model=ExecutionStatusResponse)
    def cancel_execution(
        execution_id: str,
        user: UserContext = Depends(get_current_user),
    ) -> ExecutionStatusResponse:
        with executions_lock:
            rec = executions.get(execution_id)
            if rec is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown execution_id: {execution_id}")
            if rec["user_id"] != user.user_id and not _is_admin(user):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized to cancel this execution.")
            was_running = rec["status"] == "RUNNING"
            if was_running:
                rec["status"] = "CANCELLED"
                rec["elapsed_ms"] = int((time.monotonic() - rec["started_monotonic"]) * 1000)
                rec["error"] = "Execution cancelled by user."
            snapshot = dict(rec)

        if was_running:
            if executor_fn is None:
                headers = {"Accept": "application/json"}
                if cfg.metadata_service_token:
                    headers["X-Internal-Service-Token"] = cfg.metadata_service_token
                try:
                    with httpx.Client(timeout=5.0) as client:
                        client.post(
                            f"{cfg.metadata_service_url.rstrip('/')}/api/execute/{execution_id}/cancel",
                            headers=headers,
                        )
                except httpx.HTTPError:
                    pass
            audit.log(
                AuditEventType.CANCEL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=snapshot.get("connection_id"),
                query_version_id=snapshot.get("query_version_id"),
                approval_id=snapshot.get("approval_id"),
                outcome="CANCELLED",
                details={"execution_id": execution_id, "elapsed_ms": int(snapshot["elapsed_ms"])},
            )

        return ExecutionStatusResponse(
            execution_id=snapshot["execution_id"],
            query_version_id=snapshot.get("query_version_id"),
            approval_id=snapshot.get("approval_id"),
            connection_id=snapshot.get("connection_id"),
            status=snapshot["status"],
            elapsed_ms=int(snapshot["elapsed_ms"]),
            row_count=snapshot.get("row_count"),
            error=snapshot.get("error"),
        )

    @app.post("/api/v1/activity/track", response_model=TrackActivityResponse)
    def track_activity(
        req: TrackActivityRequest,
        user: UserContext = Depends(get_current_user),
    ) -> TrackActivityResponse:
        if req.connection_id:
            conn_check = rbac.can_access_connection(user, req.connection_id)
            if not conn_check.allowed:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=conn_check.reason)

        details = dict(req.details)
        if req.execution_id is not None:
            details["execution_id"] = req.execution_id
        if req.row_count is not None:
            details["row_count"] = req.row_count
        if req.format is not None:
            details["format"] = req.format

        event = audit.log(
            req.event_type,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=req.connection_id,
            query_version_id=req.query_version_id,
            approval_id=req.approval_id,
            details=details,
        )
        return TrackActivityResponse(
            event_type=req.event_type,
            timestamp=event.timestamp,
        )

    def _is_admin(user: UserContext) -> bool:
        return "admin" in [r.lower() for r in user.roles]

    @app.post("/api/v1/queries/{query_version_id}/flag", response_model=FeedbackRecord)
    def flag_query(
        query_version_id: str,
        req: FlagQueryRequest,
        user: UserContext = Depends(get_current_user),
    ) -> FeedbackRecord:
        qv = approvals.get_query_version(query_version_id)
        if qv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown query_version_id: {query_version_id}")
        if qv.user_id != user.user_id and not _is_admin(user):
            audit.log(
                AuditEventType.DENY,
                user_id=user.user_id,
                session_id=user.session_id,
                query_version_id=query_version_id,
                outcome="DENIED",
                details={"reason": "Non-owner attempted to flag query version."},
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the owning user or an admin may flag this query.",
            )

        rec = FeedbackRecord(
            query_version_id=qv.query_version_id,
            reported_by=user.user_id,
            connection_id=qv.connection_id,
            question=req.question.strip(),
            sql_text=qv.sql,
            parameters=[p.model_dump() for p in qv.parameters],
            category=req.category,
            comment=req.comment.strip(),
            expected_behavior=req.expected_behavior.strip(),
        )
        saved = feedback.create(rec)
        audit.log(
            AuditEventType.FLAG_SQL,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=qv.connection_id,
            query_version_id=qv.query_version_id,
            details={
                "feedback_id": saved.feedback_id,
                "category": saved.category.value,
            },
        )
        return saved

    @app.get("/api/v1/admin/feedback", response_model=list[FeedbackRecord])
    def list_admin_feedback(
        status_filter: FeedbackStatus | None = None,
        user: UserContext = Depends(get_current_user),
    ) -> list[FeedbackRecord]:
        if not _is_admin(user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required.")
        return feedback.list(status=status_filter)

    @app.get("/api/v1/admin/feedback/summary")
    def get_admin_feedback_summary(user: UserContext = Depends(get_current_user)) -> dict[str, int]:
        if not _is_admin(user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required.")
        return feedback.summary()

    @app.patch("/api/v1/admin/feedback/{feedback_id}", response_model=FeedbackRecord)
    def update_admin_feedback(
        feedback_id: str,
        req: UpdateFeedbackRequest,
        user: UserContext = Depends(get_current_user),
    ) -> FeedbackRecord:
        if not _is_admin(user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required.")
        try:
            updated = feedback.update(
                feedback_id,
                status=req.status,
                admin_notes=req.admin_notes.strip(),
                reviewed_by=user.user_id,
            )
        except FeedbackError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        audit.log(
            AuditEventType.FEEDBACK_REVIEW,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=updated.connection_id or None,
            query_version_id=updated.query_version_id,
            details={
                "feedback_id": updated.feedback_id,
                "status": updated.status.value,
            },
        )
        return updated

    @app.get("/api/v1/audit/events", response_model=list[AuditEvent])
    def get_audit_events(
        event_type: AuditEventType | None = None,
        user: UserContext = Depends(get_current_user),
    ) -> list[AuditEvent]:
        if _is_admin(user):
            return audit.list_events(event_type=event_type)
        return audit.list_events(user_id=user.user_id, event_type=event_type)

    return app


app = create_app()
