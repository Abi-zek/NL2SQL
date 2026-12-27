"""Enterprise FastAPI orchestrator integrating NLU, Schema Linking, SQL Gen, Validation, RBAC, Approval, and Audit."""

from __future__ import annotations
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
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
from nl2sql.linking import HybridSchemaLinker
from nl2sql.nlu import NLUExtractor
from nl2sql.pipeline.ambiguity import AmbiguityDetector
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.base import LLMRateLimitError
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
    clarification_session_id: str | None = None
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
    clarification_session_id: str | None = None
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


class ExecuteQueryResponse(BaseModel):
    execution_id: str
    query_version_id: str
    approval_id: str
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_ms: int = 0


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
    clarification_lock = threading.Lock()
    clarification_sessions: dict[str, dict[str, Any]] = {}
    pipeline_lock = threading.Lock()
    cached_pipeline: NL2SQLPipeline | None = pipeline
    perf_logger = logging.getLogger("nl2sql.perf")
    perf_logger.setLevel(logging.INFO)
    perf_logger.propagate = False

    if not perf_logger.handlers:
        handler = logging.StreamHandler()
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
            )
        )
        perf_logger.addHandler(handler)

    def get_pipeline() -> NL2SQLPipeline:
        nonlocal cached_pipeline
        if cached_pipeline is not None:
            return cached_pipeline
        with pipeline_lock:
            if cached_pipeline is None:
                t_init = time.perf_counter()
                embedder = create_embedding_provider(cfg)
                store = InMemoryVectorStore(dimensions=embedder.dimensions)
                retriever = SemanticContextRetriever(embedder, store, default_top_k=cfg.retrieval_top_k)
                cached_pipeline = NL2SQLPipeline(
                    llm_provider=create_llm_provider(cfg),
                    retriever=retriever,
                    settings=cfg,
                )
                perf_logger.info(
                    "pipeline_initialized_ms=%.1f embedding_model=%s llm_model=%s",
                    (time.perf_counter() - t_init) * 1000.0,
                    cfg.embedding_model_id,
                    cfg.resolved_model_id(),
                )
        return cached_pipeline

    def load_catalog(connection_id: str) -> MetadataCatalog:
        if catalog_provider is not None:
            return catalog_provider(connection_id)
        return metadata_client.fetch_metadata_catalog(connection_id=connection_id)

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
            "parameters": [
                {"name": p.name, "value": p.value, "dataType": p.data_type}
                for p in envelope.parameters
            ],
            "sqlSha256": envelope.sql_sha256,
            "userId": envelope.user_id,
            "sessionId": envelope.session_id,
            "connectionId": envelope.connection_id,
            "metadataVersion": envelope.metadata_version,
            "maxRows": envelope.max_rows,
            "timeoutMs": cfg.execution_timeout_ms,
            "token": envelope.token,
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
        return {
            "status": "UP" if db_status != "DOWN" else "DEGRADED",
            "app_db": db_status,
            "llm": {
                "model_profile": cfg.model_profile.value,
                "model_id": cfg.resolved_model_id(),
            },
        }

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

        effective_question = req.question
        issued_questions: list[ClarificationQuestion] = []
        active_questions: list[ClarificationQuestion] = []
        accepted_answers: dict[str, ClarificationAnswer] = {}
        clar_session_id = (req.clarification_session_id or "").strip() or None

        if clar_session_id is not None:
            with clarification_lock:
                sess = clarification_sessions.get(clar_session_id)
            if sess is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Clarification session not found or expired.",
                )
            if (
                sess["user_id"] != user.user_id
                or sess["session_id"] != user.session_id
                or sess["connection_id"] != req.connection_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Clarification session does not belong to current user/session/connection.",
                )
            if sess["question"] != req.question:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Original question cannot be modified during an active clarification session.",
                )
            effective_question = sess["question"]
            issued_questions = list(sess["issued_questions"])
            active_questions = list(sess["active_questions"])
            accepted_answers = dict(sess["accepted_answers"])
            if not req.clarifications:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Clarification answers are required to continue this clarification session.",
                )
            clar_errors = AmbiguityDetector.validate_clarifications(
                req.clarifications,
                active_questions,
                accepted_question_ids=set(accepted_answers.keys()),
                require_known_questions=True,
            )
            if clar_errors:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="; ".join(clar_errors),
                )
        elif req.clarifications:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Clarification answers require an active server-issued clarification_session_id.",
            )

        t_submit_start = time.perf_counter()
        raw_catalog = load_catalog(req.connection_id)
        catalog = rbac.filter_catalog(user, raw_catalog)
        t_catalog_ms = (time.perf_counter() - t_submit_start) * 1000.0
        if clar_session_id is not None and sess["metadata_version"] != catalog.metadata_version:
            with clarification_lock:
                clarification_sessions.pop(clar_session_id, None)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Catalog metadata version changed during clarification; please resubmit the question.",
            )

        table_id_map: dict[str, int] = {}
        if catalog_provider is None:
            try:
                from nl2sql.clients import CatalogMapper
                table_id_map = CatalogMapper.build_table_id_map(metadata_client.get_catalog_tables())
            except Exception:
                table_id_map = {}

        t_link_start = time.perf_counter()
        base_linking = linker.link(
            effective_question,
            catalog,
            table_name_to_id=table_id_map or None,
        )
        t_link_ms = (time.perf_counter() - t_link_start) * 1000.0

        resolved_clarifications = []
        combined_answers: list[ClarificationAnswer] = []
        effective_linking = base_linking
        if clar_session_id is not None:
            # Combine previously accepted answers with the answers from this single interaction.
            combined_answers = list(accepted_answers.values()) + list(req.clarifications)
            effective_linking, resolved_clarifications, _ = linker.apply_clarifications(
                effective_question,
                catalog,
                base_linking,
                combined_answers,
                issued_questions,
                table_name_to_id=table_id_map or None,
            )
            # Retain every validated answer for this interaction, resolved or unresolved.
            for ans in req.clarifications:
                accepted_answers.setdefault(ans.question_id, ans)

        nl2sql_req = NL2SQLRequest(
            question=effective_question,
            catalog=catalog,
            linking_result=effective_linking,
            clarifications=combined_answers,
            clarification_questions=issued_questions,
            resolved_clarifications=resolved_clarifications,
            few_shot_examples=req.few_shot_examples,
            skip_ambiguity_check=req.skip_ambiguity_check,
        )
        t_pipe_start = time.perf_counter()
        try:
            resp = get_pipeline().run(nl2sql_req)
        except LLMRateLimitError as exc:
            retry_after = (exc.retry_after or "").strip()
            headers = (
                {"Retry-After": retry_after}
                if retry_after.isdigit()
                else None
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="LLM provider is rate limited. Please retry later.",
                headers=headers,
            ) from exc

        t_pipe_ms = (time.perf_counter() - t_pipe_start) * 1000.0
        perf_logger.info(
            "submit_query_timing status=%s catalog_ms=%.1f link_ms=%.1f pipeline_ms=%.1f total_ms=%.1f",
            resp.status.value,
            t_catalog_ms,
            t_link_ms,
            t_pipe_ms,
            (time.perf_counter() - t_submit_start) * 1000.0,
        )

        if resp.status == PipelineStatus.NEEDS_CLARIFICATION:
            if clar_session_id is not None:
                with clarification_lock:
                    clarification_sessions.pop(clar_session_id, None)
                unresolved = "; ".join(
                    f"{issue.term}: {issue.message}" for issue in resp.ambiguities
                ) or "The remaining ambiguity could not be resolved by the supplied answers."
                return SubmitQueryResponse(
                    status=PipelineStatus.FAILED.value,
                    dialect=resp.dialect,
                    metadata_version=catalog.metadata_version,
                    error_message=f"Essential ambiguity remains unresolved after this clarification interaction. {unresolved}",
                )
            active_sid = clar_session_id or str(uuid.uuid4())
            with clarification_lock:
                issued_by_id = {q.question_id: q for q in issued_questions}
                for q in resp.clarification_questions:
                    issued_by_id.setdefault(q.question_id, q)
                clarification_sessions[active_sid] = {
                    "user_id": user.user_id,
                    "session_id": user.session_id,
                    "connection_id": req.connection_id,
                    "metadata_version": catalog.metadata_version,
                    "question": effective_question,
                    "issued_questions": list(issued_by_id.values()),
                    "active_questions": list(resp.clarification_questions),
                    "accepted_answers": accepted_answers,
                }
            audit.log(
                AuditEventType.CLARIFY,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                details={
                    "questions": len(resp.clarification_questions),
                },
            )
            return SubmitQueryResponse(
                status=resp.status.value,
                dialect=resp.dialect,
                metadata_version=catalog.metadata_version,
                clarification_session_id=active_sid,
                clarification_questions=resp.clarification_questions,
            )

        if clar_session_id is not None:
            with clarification_lock:
                clarification_sessions.pop(clar_session_id, None)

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

        try:
            result = run_remote_execution(envelope)
        except HTTPException as exc:
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                query_version_id=envelope.query_version_id,
                approval_id=envelope.approval_id,
                outcome="FAILED",
                details={"status_code": exc.status_code, "error": exc.detail},
            )
            raise
        except Exception as exc:
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                query_version_id=envelope.query_version_id,
                approval_id=envelope.approval_id,
                outcome="FAILED",
                details={"error": str(exc)},
            )
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        audit.log(
            AuditEventType.EXECUTE,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=req.connection_id,
            query_version_id=envelope.query_version_id,
            approval_id=envelope.approval_id,
            details={
                "sql_sha256": envelope.sql_sha256,
                "execution_id": str(result.get("executionId") or ""),
                "row_count": int(result.get("rowCount") or 0),
                "execution_ms": int(result.get("executionMs") or 0),
            },
        )
        return ExecuteQueryResponse(
            execution_id=str(result.get("executionId") or ""),
            query_version_id=envelope.query_version_id,
            approval_id=envelope.approval_id,
            columns=list(result.get("columns") or []),
            rows=list(result.get("rows") or []),
            row_count=int(result.get("rowCount") or 0),
            truncated=bool(result.get("truncated", False)),
            execution_ms=int(result.get("executionMs") or 0),
        )

    @app.get("/api/v1/audit/events", response_model=list[AuditEvent])
    def get_audit_events(user: UserContext = Depends(get_current_user)) -> list[AuditEvent]:
        if "admin" in [r.lower() for r in user.roles]:
            return audit.list_events()
        return audit.list_events(user_id=user.user_id)

    return app


app = create_app()
