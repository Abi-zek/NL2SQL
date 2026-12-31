"""Enterprise FastAPI orchestrator integrating NLU, Schema Linking, SQL Gen, Validation, RBAC, Approval, and Audit."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import threading
import time
from typing import Any, Callable, Literal
from urllib.parse import urlencode, urlparse
import uuid
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
import httpx
import jwt
from pydantic import BaseModel, Field
from starlette.responses import RedirectResponse

from nl2sql.approval import ApprovalError, ApprovalService, VerifiedExecutionEnvelope
from nl2sql.cache import (
    InMemoryQueryCacheStore,
    PostgresQueryCacheStore,
    QueryCacheService,
)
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
from nl2sql.db import (
    PostgresApprovalStore,
    PostgresAuthRepository,
    PostgresAuditLogger,
    PostgresQueryRepository,
    PostgresRBACRepository,
)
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


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    session_id: str
    user_id: str
    roles: list[str]
    mfa_verified: bool
    expires_at: datetime


class OIDCExchangeRequest(BaseModel):
    code: str = Field(min_length=32, max_length=128)


class UserCreateRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=255)
    sso_subject: str = Field(min_length=1, max_length=255)
    roles: list[str] = Field(min_length=1)


class UserRolesRequest(BaseModel):
    roles: list[str] = Field(min_length=1)


class UserStatusRequest(BaseModel):
    is_active: bool


class RoleSaveRequest(BaseModel):
    description: str = Field(default="", max_length=1000)
    policy: RolePolicy


class SavedQueryCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    query_version_id: str = Field(min_length=1)


class SavedQueryVersionRequest(BaseModel):
    query_version_id: str = Field(min_length=1)


class SavedQueryRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class ReuseQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class SubmitQueryRequest(BaseModel):
    question: str = Field(min_length=1)
    connection_id: str = Field(min_length=1)
    clarifications: list[ClarificationAnswer] = Field(default_factory=list)
    few_shot_examples: list[FewShotExample] = Field(default_factory=list)
    skip_ambiguity_check: bool = False


class SubmitQueryResponse(BaseModel):
    status: str
    dialect: Dialect
    connection_id: str | None = None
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
    cache_hit: bool = False
    cache_hit_type: str | None = None
    cache_similarity: float | None = None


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
    query_cache: QueryCacheService | None = None,
    catalog_provider: Callable[[str], MetadataCatalog] | None = None,
    executor_fn: Callable[[VerifiedExecutionEnvelope], dict[str, Any]] | None = None,
    jwt_secret: str = "dev-only-jwt-secret-override-via-env-32bytes!",
    development_users: dict[str, dict[str, Any]] | None = None,
) -> FastAPI:
    """Create configured FastAPI application for enterprise NL2SQL orchestration."""
    cfg = settings or NL2SQLSettings()
    is_prod = cfg.environment.strip().lower() == "production"

    if is_prod and cfg.dev_mfa_simulation_enabled:
        raise RuntimeError(
            "Development MFA simulation is forbidden in production."
        )

    requires_persistence = cfg.require_persistence or is_prod

    if requires_persistence:
        if not cfg.app_db_dsn.strip():
            raise RuntimeError("Persistent mode requires NL2SQL_APP_DB_DSN (no silent memory fallback).")
        if not cfg.jwt_secret.strip() or len(cfg.jwt_secret.strip()) < 16:
            raise RuntimeError("Persistent mode requires NL2SQL_JWT_SECRET (>=16 chars).")
        if not cfg.approval_signing_secret.strip() or len(cfg.approval_signing_secret.strip()) < 16:
            raise RuntimeError("Persistent mode requires NL2SQL_APPROVAL_SIGNING_SECRET (>=16 chars).")

    if is_prod:
        if development_users is not None:
            raise RuntimeError("Development authentication fixtures are forbidden in production.")
        oidc_values = (
            cfg.oidc_issuer_url,
            cfg.oidc_client_id,
            cfg.oidc_client_secret,
            cfg.oidc_redirect_uri,
            cfg.oidc_frontend_url,
        )
        if not all(value.strip() for value in oidc_values):
            raise RuntimeError("Production mode requires complete OIDC issuer, client, callback, and frontend settings.")
        oidc_urls = tuple(
            urlparse(value)
            for value in (cfg.oidc_issuer_url, cfg.oidc_redirect_uri, cfg.oidc_frontend_url)
        )
        if any(parsed.scheme != "https" or not parsed.netloc for parsed in oidc_urls):
            raise RuntimeError("Production OIDC issuer, callback, and frontend URLs must use HTTPS.")

    rbac_repo = PostgresRBACRepository(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    auth_repo = PostgresAuthRepository(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    audit = audit_logger or (PostgresAuditLogger(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else AuditLogger())
    feedback = feedback_store or (
        PostgresFeedbackStore(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else InMemoryFeedbackStore()
    )
    rbac = rbac_engine or (rbac_repo.load_policy_engine() if rbac_repo is not None else default_rbac_engine())
    signing_secret = cfg.approval_signing_secret or "dev-only-approval-secret-override-32bytes!"
    approval_store = PostgresApprovalStore(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    query_repo = PostgresQueryRepository(cfg.app_db_dsn) if cfg.app_db_dsn.strip() else None
    memory_query_history: list[dict[str, Any]] = []
    approvals = approval_service or ApprovalService(
        signing_secret=signing_secret,
        ttl_seconds=cfg.approval_ttl_seconds,
        audit_logger=audit,
        store=approval_store,
    )
    resolved_jwt_secret = cfg.jwt_secret or jwt_secret
    auth_lock = threading.Lock()
    memory_sessions: dict[str, tuple[str, datetime, bool]] = {}
    memory_oidc_states: dict[str, tuple[str, str, datetime]] = {}
    memory_login_exchanges: dict[str, tuple[str, str, bool, datetime]] = {}
    oidc_discovery: dict[str, Any] | None = None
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

    def hash_token(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def make_session_token(
        *, user_id: str, session_id: str, roles: list[str], mfa_verified: bool,
        expires_at: datetime,
    ) -> str:
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {
                "sub": user_id,
                "sid": session_id,
                "roles": roles,
                "mfa": mfa_verified,
                "iat": int(now.timestamp()),
                "exp": int(expires_at.timestamp()),
            },
            resolved_jwt_secret,
            algorithm="HS256",
        )

    def issue_local_session(
        *, user_id: str, roles: list[str], mfa_verified: bool
    ) -> tuple[str, str, datetime]:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=cfg.session_ttl_seconds)
        session_id = str(uuid.uuid4())
        if auth_repo is not None:
            auth_repo.create_session(
                session_id=session_id, user_id=user_id, expires_at=expires_at
            )
        else:
            with auth_lock:
                memory_sessions[session_id] = (user_id, expires_at, False)
        token = make_session_token(
            user_id=user_id,
            session_id=session_id,
            roles=roles,
            mfa_verified=mfa_verified,
            expires_at=expires_at,
        )
        return token, session_id, expires_at

    def get_oidc_discovery() -> dict[str, Any]:
        nonlocal oidc_discovery
        if not cfg.oidc_issuer_url.strip():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OIDC SSO is not configured.",
            )
        if oidc_discovery is None:
            discovery_url = f"{cfg.oidc_issuer_url.rstrip('/')}/.well-known/openid-configuration"
            try:
                response = httpx.get(discovery_url, timeout=10.0)
                response.raise_for_status()
                document = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Could not load OIDC provider configuration.",
                ) from exc
            if not isinstance(document, dict):
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="OIDC provider configuration must be a JSON object.",
                )
            if document.get("issuer") != cfg.oidc_issuer_url:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="OIDC discovery issuer did not match configured issuer.",
                )
            oidc_discovery = document
        return oidc_discovery

    def save_oidc_state(
        state: str, nonce: str, verifier: str, expires_at: datetime
    ) -> None:
        state_hash = hash_token(state)
        if auth_repo is not None:
            auth_repo.create_oidc_state(
                state_hash=state_hash,
                nonce=nonce,
                code_verifier=verifier,
                expires_at=expires_at,
            )
        else:
            with auth_lock:
                memory_oidc_states[state_hash] = (nonce, verifier, expires_at)

    def consume_oidc_state(state: str) -> tuple[str, str] | None:
        state_hash = hash_token(state)
        if auth_repo is not None:
            return auth_repo.consume_oidc_state(state_hash)
        now = datetime.now(timezone.utc)
        with auth_lock:
            saved = memory_oidc_states.pop(state_hash, None)
        if saved is None or saved[2] <= now:
            return None
        return saved[0], saved[1]

    def create_login_exchange(
        code: str, user_id: str, session_id: str, mfa_verified: bool
    ) -> None:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=60)
        code_hash = hash_token(code)
        if auth_repo is not None:
            auth_repo.create_login_exchange(
                exchange_hash=code_hash,
                user_id=user_id,
                session_id=session_id,
                mfa_verified=mfa_verified,
                expires_at=expires_at,
            )
        else:
            with auth_lock:
                memory_login_exchanges[code_hash] = (
                    user_id, session_id, mfa_verified, expires_at
                )

    def consume_login_exchange(code: str) -> tuple[str, str, bool] | None:
        code_hash = hash_token(code)
        if auth_repo is not None:
            return auth_repo.consume_login_exchange(code_hash)
        now = datetime.now(timezone.utc)
        with auth_lock:
            saved = memory_login_exchanges.pop(code_hash, None)
        if saved is None or saved[3] <= now:
            return None
        return saved[0], saved[1], saved[2]

    _cached_pipeline: NL2SQLPipeline | None = pipeline
    _cached_embedder: Any | None = None

    def get_embedder():
        nonlocal _cached_embedder
        if _cached_embedder is None:
            _cached_embedder = create_embedding_provider(cfg)
        return _cached_embedder

    if query_cache is not None:
        cache_service: QueryCacheService = query_cache
    else:
        cache_store = (
            PostgresQueryCacheStore(cfg.app_db_dsn, dimensions=cfg.embedding_dimensions)
            if cfg.app_db_dsn.strip()
            else InMemoryQueryCacheStore()
        )
        cache_service = QueryCacheService(
            store=cache_store,
            embedder_provider=get_embedder if cfg.query_cache_semantic_enabled else None,
            enabled=cfg.query_cache_enabled,
            semantic_enabled=cfg.query_cache_semantic_enabled,
            semantic_threshold=cfg.query_cache_semantic_threshold,
            ttl_seconds=cfg.query_cache_ttl_seconds,
            prompt_version=cfg.query_cache_prompt_version,
        )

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
        nonlocal rbac
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token.")
        token = authorization.split(" ", 1)[1].strip()
        try:
            claims = jwt.decode(token, resolved_jwt_secret, algorithms=["HS256"])
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Invalid token: {exc}") from exc
        user_id = str(claims["sub"])
        session_id = str(claims["sid"])
        if auth_repo is not None:
            session_active = auth_repo.is_session_active(session_id, user_id)
        else:
            now = datetime.now(timezone.utc)
            with auth_lock:
                session = memory_sessions.get(session_id)
            session_active = bool(
                session
                and session[0] == user_id
                and session[1] > now
                and not session[2]
            )
        if not session_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has expired or been revoked.",
            )
        if rbac_repo is not None:
            refreshed_rbac = rbac_repo.load_policy_engine()
            rbac.replace_policies_from(refreshed_rbac)
        current_roles = list(claims.get("roles") or [])

        if auth_repo is not None:
            # PostgreSQL is authoritative for current account status and roles.
            account = rbac_repo.get_user(user_id) if rbac_repo is not None else None

            if account is None or not account.get("is_active", False):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User account is inactive or no longer exists.",
                )

            current_roles = [
                str(role) for role in account.get("roles", [])
            ]

            if not current_roles:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User has no active role assignments.",
                )

        return UserContext(
            user_id=user_id,
            session_id=session_id,
            roles=current_roles,
            mfa_verified=bool(claims.get("mfa", False)),
        )

    def require_admin(user: UserContext = Depends(get_current_user)) -> UserContext:
        if "admin" not in {role.lower() for role in user.roles}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator role required.",
            )

        if is_prod and not user.mfa_verified:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="MFA is required for administration.",
            )

        return user

    def record_query_history(
        *,
        user: UserContext,
        req: SubmitQueryRequest,
        status_value: str,
        metadata_version: str,
        query_version_id: str | None = None,
        sql_text: str | None = None,
        parameters: list[SQLParameter] | None = None,
        explanation: SQLExplanation | None = None,
        error_message: str | None = None,
    ) -> None:
        parameter_rows = [item.model_dump() for item in (parameters or [])]
        explanation_row = explanation.model_dump() if explanation else {}
        if query_repo is not None:
            query_repo.record_history(
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                metadata_version=metadata_version,
                question=req.question,
                status=status_value,
                query_version_id=query_version_id,
                sql_text=sql_text,
                parameters=parameter_rows,
                explanation=explanation_row,
                error_message=error_message,
            )
            return
        memory_query_history.append(
            {
                "history_id": str(uuid.uuid4()),
                "user_id": user.user_id,
                "session_id": user.session_id,
                "connection_id": req.connection_id,
                "metadata_version": metadata_version,
                "question": req.question,
                "status": status_value,
                "query_version_id": query_version_id,
                "sql": sql_text,
                "parameters": parameter_rows,
                "explanation": explanation_row,
                "error_message": error_message,
                "created_at": datetime.now(timezone.utc),
            }
        )

    app = FastAPI(title="Enterprise NL2SQL Orchestrator", version="0.1.0")
    allowed_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
    frontend_parts = urlparse(cfg.oidc_frontend_url)
    frontend_origin = f"{frontend_parts.scheme}://{frontend_parts.netloc}"
    if frontend_origin not in allowed_origins:
        allowed_origins.append(frontend_origin)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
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

    @app.get("/api/v1/auth/oidc/start")
    def start_oidc_login() -> dict[str, str]:
        if not cfg.oidc_client_id.strip() or not cfg.oidc_client_secret.strip():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OIDC client credentials are not configured.",
            )
        discovery = get_oidc_discovery()
        authorization_endpoint = discovery.get("authorization_endpoint")
        if not authorization_endpoint:
            raise HTTPException(status_code=502, detail="OIDC provider has no authorization endpoint.")
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).decode("ascii").rstrip("=")
        save_oidc_state(
            state,
            nonce,
            verifier,
            datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        query = urlencode(
            {
                "client_id": cfg.oidc_client_id,
                "redirect_uri": cfg.oidc_redirect_uri,
                "response_type": "code",
                "scope": "openid profile email",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        separator = "&" if "?" in authorization_endpoint else "?"
        return {"authorization_url": f"{authorization_endpoint}{separator}{query}"}

    @app.get("/api/v1/auth/oidc/callback")
    def oidc_callback(code: str, state: str) -> RedirectResponse:
        if not cfg.oidc_client_id.strip() or not cfg.oidc_client_secret.strip():
            raise HTTPException(status_code=503, detail="OIDC client credentials are not configured.")
        saved_state = consume_oidc_state(state)
        if saved_state is None:
            raise HTTPException(status_code=400, detail="OIDC state is invalid, expired, or already used.")
        nonce, verifier = saved_state
        discovery = get_oidc_discovery()
        token_endpoint = discovery.get("token_endpoint")
        jwks_uri = discovery.get("jwks_uri")
        if not token_endpoint or not jwks_uri:
            raise HTTPException(status_code=502, detail="OIDC provider configuration is incomplete.")
        try:
            token_response = httpx.post(
                token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": cfg.oidc_redirect_uri,
                    "code_verifier": verifier,
                },
                auth=(cfg.oidc_client_id, cfg.oidc_client_secret),
                timeout=15.0,
            )
            token_response.raise_for_status()
            token_payload = token_response.json()
            if not isinstance(token_payload, dict) or not isinstance(token_payload.get("id_token"), str):
                raise ValueError("OIDC token response did not contain an ID token.")
            id_token = token_payload["id_token"]
            signing_key = jwt.PyJWKClient(jwks_uri, timeout=10).get_signing_key_from_jwt(id_token).key
            claims = jwt.decode(
                id_token,
                signing_key,
                algorithms=["RS256", "RS384", "RS512", "ES256"],
                audience=cfg.oidc_client_id,
                issuer=cfg.oidc_issuer_url,
                options={"require": ["exp", "iat", "sub", "nonce"]},
            )
        except (httpx.HTTPError, KeyError, TypeError, ValueError, jwt.PyJWTError) as exc:
            audit.log(
                AuditEventType.DENY,
                outcome="DENIED",
                details={"reason": "OIDC token exchange or validation failed."},
            )
            raise HTTPException(status_code=401, detail="OIDC authentication failed.") from exc
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise HTTPException(status_code=401, detail="OIDC nonce validation failed.")
        subject = str(claims.get("sub", "")).strip()
        account = rbac_repo.get_user_by_sso_subject(subject) if rbac_repo is not None else None
        if account is None or not account["is_active"] or not account["roles"]:
            audit.log(
                AuditEventType.DENY,
                user_id=account["user_id"] if account else None,
                outcome="DENIED",
                details={"reason": "OIDC subject is not mapped to an active application user."},
            )
            raise HTTPException(status_code=403, detail="User is not authorized for this application.")
        amr_claim = claims.get("amr") or []
        if isinstance(amr_claim, str):
            amr_claim = [amr_claim]
        amr_values = {str(value).lower() for value in amr_claim}
        mfa_verified = bool(amr_values & {value.lower() for value in cfg.oidc_mfa_amr_values})
        if is_prod and account["mfa_enabled"] and not mfa_verified:
            audit.log(
                AuditEventType.DENY,
                user_id=account["user_id"],
                outcome="DENIED",
                details={"reason": "OIDC identity did not assert a required MFA method."},
            )
            raise HTTPException(status_code=403, detail="The identity provider did not confirm required MFA.")
        local_token, session_id, _ = issue_local_session(
            user_id=account["user_id"], roles=account["roles"], mfa_verified=mfa_verified
        )
        del local_token
        exchange_code = secrets.token_urlsafe(48)
        create_login_exchange(exchange_code, account["user_id"], session_id, mfa_verified)
        audit.log(
            AuditEventType.AUTH,
            user_id=account["user_id"],
            session_id=session_id,
            details={"roles": account["roles"], "mfa_verified": mfa_verified, "method": "oidc"},
        )
        return RedirectResponse(
            f"{cfg.oidc_frontend_url.rstrip('/')}/?{urlencode({'login_code': exchange_code})}",
            status_code=303,
        )

    @app.post("/api/v1/auth/oidc/exchange", response_model=LoginResponse)
    def exchange_oidc_login(req: OIDCExchangeRequest) -> LoginResponse:
        exchange = consume_login_exchange(req.code)
        if exchange is None:
            raise HTTPException(status_code=401, detail="Login exchange code is invalid, expired, or already used.")
        user_id, session_id, mfa_verified = exchange
        if auth_repo is not None:
            session_active = auth_repo.is_session_active(session_id, user_id)
        else:
            with auth_lock:
                session = memory_sessions.get(session_id)
            session_active = bool(
                session and session[0] == user_id and session[1] > datetime.now(timezone.utc) and not session[2]
            )
        roles = rbac_repo.get_user_roles(user_id) if rbac_repo is not None else []
        if not session_active or not roles:
            raise HTTPException(status_code=401, detail="Login session is no longer active.")
        expires_at = (
            auth_repo.get_session_expires_at(session_id, user_id)
            if auth_repo is not None
            else session[1]
        )
        if expires_at is None:
            raise HTTPException(status_code=401, detail="Login session has expired.")
        token = make_session_token(
            user_id=user_id,
            session_id=session_id,
            roles=roles,
            mfa_verified=mfa_verified,
            expires_at=expires_at,
        )
        return LoginResponse(
            access_token=token,
            session_id=session_id,
            user_id=user_id,
            roles=roles,
            mfa_verified=mfa_verified,
            expires_at=expires_at,
        )

    @app.post("/api/v1/auth/login", response_model=LoginResponse)
    def login(req: LoginRequest) -> LoginResponse:
        # Passwordless login is never available in the production environment.
        if cfg.environment.strip().lower() == "production":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Passwordless development login is disabled; use configured OIDC SSO.",
            )

        if rbac_repo is not None:
            # PostgreSQL is authoritative for account status and role assignments.
            account = rbac_repo.get_user(req.user_id)
            if account is None or not account["is_active"]:
                audit.log(
                    AuditEventType.DENY,
                    user_id=req.user_id,
                    outcome="DENIED",
                    details={"reason": "Database account is missing or inactive."},
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User not authorized.",
                )

            roles = [str(role) for role in account.get("roles", [])]
            if not roles:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User has no assigned roles.",
                )

            # PostgreSQL remains authoritative for account status and roles.
            # MFA simulation is explicitly opt-in and development-only.
            identity = (development_users or {}).get(req.user_id)

            mfa_verified = bool(
                not is_prod
                and identity is not None
                and identity.get("mfa_verified", False)
            )

            auth_method = (
                "database_development_mfa_simulation"
                if mfa_verified
                else "database_development"
            )
        else:
            if development_users is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Passwordless development login is disabled; use configured OIDC SSO.",
                )

            identity = development_users.get(req.user_id)
            if identity is None:
                audit.log(
                    AuditEventType.DENY,
                    user_id=req.user_id,
                    outcome="DENIED",
                    details={"reason": "Development test identity is not configured."},
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User not authorized.",
                )

            roles = [str(role) for role in identity.get("roles", [])]
            if not roles:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User has no assigned roles.",
                )
            mfa_verified = bool(identity.get("mfa_verified", False))
            auth_method = "development_test"

        token, session_id, expires_at = issue_local_session(
            user_id=req.user_id, roles=roles, mfa_verified=mfa_verified
        )
        audit.log(
            AuditEventType.AUTH,
            user_id=req.user_id,
            session_id=session_id,
            details={
                "roles": roles,
                "mfa_verified": mfa_verified,
                "method": auth_method,
            },
        )
        return LoginResponse(
            access_token=token,
            session_id=session_id,
            user_id=req.user_id,
            roles=roles,
            mfa_verified=mfa_verified,
            expires_at=expires_at,
        )

    @app.post("/api/v1/auth/logout")
    def logout(user: UserContext = Depends(get_current_user)) -> dict[str, str]:
        if auth_repo is not None:
            revoked = auth_repo.revoke_session(user.session_id, user.user_id)
        else:
            with auth_lock:
                session = memory_sessions.get(user.session_id)
                revoked = bool(session and session[0] == user.user_id and not session[2])
                if revoked and session is not None:
                    memory_sessions[user.session_id] = (session[0], session[1], True)
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK" if revoked else "DENIED",
            details={"action": "logout"},
        )
        return {"status": "logged_out"}

    @app.get("/api/v1/auth/me")
    def current_user(user: UserContext = Depends(get_current_user)) -> dict[str, Any]:
        return {
            "user_id": user.user_id,
            "session_id": user.session_id,
            "roles": user.roles,
            "mfa_verified": user.mfa_verified,
        }

    @app.get("/api/v1/queries/history")
    def list_query_history(
        limit: int = 50, user: UserContext = Depends(get_current_user)
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 100))
        if query_repo is not None:
            return query_repo.list_history(user.user_id, bounded_limit)
        rows = [row for row in memory_query_history if row["user_id"] == user.user_id]
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)[:bounded_limit]

    @app.delete("/api/v1/queries/history/{history_id}", status_code=204)
    def delete_query_history_item(
        history_id: uuid.UUID, user: UserContext = Depends(get_current_user)
    ) -> None:
        if query_repo is not None:
            deleted = query_repo.delete_history_item(user.user_id, str(history_id))
        else:
            before = len(memory_query_history)
            memory_query_history[:] = [
                row for row in memory_query_history
                if not (row["user_id"] == user.user_id and row["history_id"] == str(history_id))
            ]
            deleted = len(memory_query_history) != before
        if not deleted:
            raise HTTPException(status_code=404, detail="Query history item was not found.")
        audit.log(
            AuditEventType.QUERY_HISTORY,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK",
            details={"action": "deleted", "history_id": str(history_id)},
        )

    @app.get("/api/v1/saved-queries")
    def list_saved_queries(user: UserContext = Depends(get_current_user)) -> list[dict[str, Any]]:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        return query_repo.list_saved_queries(user.user_id)

    @app.post("/api/v1/saved-queries", status_code=201)
    def create_saved_query(
        req: SavedQueryCreateRequest, user: UserContext = Depends(get_current_user)
    ) -> dict[str, str]:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        try:
            saved_query_id = query_repo.create_saved_query(
                user.user_id, req.name.strip(), req.query_version_id
            )
        except PermissionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit.log(
            AuditEventType.SAVED_QUERY,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK",
            details={"action": "created", "saved_query_id": saved_query_id},
        )
        return {"saved_query_id": saved_query_id}

    @app.get("/api/v1/saved-queries/{saved_query_id}/versions")
    def list_saved_query_versions(
        saved_query_id: uuid.UUID, user: UserContext = Depends(get_current_user)
    ) -> list[dict[str, Any]]:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        versions = query_repo.get_saved_query_versions(user.user_id, str(saved_query_id))
        if versions is None:
            raise HTTPException(status_code=404, detail="Saved query was not found.")
        return versions

    @app.post("/api/v1/saved-queries/{saved_query_id}/versions", status_code=201)
    def append_saved_query_version(
        saved_query_id: uuid.UUID,
        req: SavedQueryVersionRequest,
        user: UserContext = Depends(get_current_user),
    ) -> dict[str, int]:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        try:
            version = query_repo.append_saved_query_version(
                user.user_id, str(saved_query_id), req.query_version_id
            )
        except PermissionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if version is None:
            raise HTTPException(status_code=404, detail="Saved query was not found.")
        audit.log(
            AuditEventType.SAVED_QUERY,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK",
            details={
                "action": "version_created",
                "saved_query_id": str(saved_query_id),
                "version_number": version,
            },
        )
        return {"version_number": version}

    @app.patch("/api/v1/saved-queries/{saved_query_id}")
    def rename_saved_query(
        saved_query_id: uuid.UUID,
        req: SavedQueryRenameRequest,
        user: UserContext = Depends(get_current_user),
    ) -> dict[str, str]:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        try:
            renamed = query_repo.rename_saved_query(
                user.user_id, str(saved_query_id), req.name.strip()
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not renamed:
            raise HTTPException(status_code=404, detail="Saved query was not found.")
        audit.log(
            AuditEventType.SAVED_QUERY,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK",
            details={"action": "renamed", "saved_query_id": str(saved_query_id)},
        )
        return {"status": "renamed"}

    @app.delete("/api/v1/saved-queries/{saved_query_id}", status_code=204)
    def delete_saved_query(
        saved_query_id: uuid.UUID, user: UserContext = Depends(get_current_user)
    ) -> None:
        if query_repo is None:
            raise HTTPException(status_code=503, detail="Saved queries require configured PostgreSQL persistence.")
        if not query_repo.delete_saved_query(user.user_id, str(saved_query_id)):
            raise HTTPException(status_code=404, detail="Saved query was not found.")
        audit.log(
            AuditEventType.SAVED_QUERY,
            user_id=user.user_id,
            session_id=user.session_id,
            outcome="OK",
            details={"action": "deleted", "saved_query_id": str(saved_query_id)},
        )

    @app.get("/api/v1/admin/users")
    def list_users(_: UserContext = Depends(require_admin)) -> list[dict[str, Any]]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="User management requires PostgreSQL persistence.")
        return rbac_repo.list_users()

    @app.post("/api/v1/admin/users", status_code=201)
    def create_user(
        req: UserCreateRequest,
        user: UserContext = Depends(require_admin),
    ) -> dict[str, str]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="User management requires PostgreSQL persistence.")
        valid_roles = {role.role_name for role in rbac_repo.list_roles()}
        unknown_roles = set(req.roles) - valid_roles
        if unknown_roles:
            raise HTTPException(status_code=422, detail=f"Unknown role(s): {', '.join(sorted(unknown_roles))}.")
        try:
            rbac_repo.create_user(
                user_id=req.user_id,
                username=req.username,
                display_name=req.display_name,
                sso_subject=req.sso_subject,
                role_names=req.roles,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            details={"action": "user_created", "target_user_id": req.user_id, "roles": req.roles},
        )
        return {"user_id": req.user_id, "status": "created"}

    @app.put("/api/v1/admin/users/{user_id}/roles")
    def update_user_roles(
        user_id: str,
        req: UserRolesRequest,
        user: UserContext = Depends(require_admin),
    ) -> dict[str, str]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="User management requires PostgreSQL persistence.")
        valid_roles = {role.role_name for role in rbac_repo.list_roles()}
        unknown_roles = set(req.roles) - valid_roles
        if unknown_roles:
            raise HTTPException(status_code=422, detail=f"Unknown role(s): {', '.join(sorted(unknown_roles))}.")
        if not rbac_repo.assign_user_roles(user_id, req.roles):
            raise HTTPException(status_code=404, detail="User does not exist or is inactive.")
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            details={"action": "user_roles_updated", "target_user_id": user_id, "roles": req.roles},
        )
        return {"user_id": user_id, "status": "updated"}

    @app.put("/api/v1/admin/users/{user_id}/status")
    def update_user_status(
        user_id: str,
        req: UserStatusRequest,
        user: UserContext = Depends(require_admin),
    ) -> dict[str, str]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="User management requires PostgreSQL persistence.")
        if not rbac_repo.set_user_active(user_id, req.is_active):
            raise HTTPException(status_code=404, detail="User does not exist.")
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            details={"action": "user_status_updated", "target_user_id": user_id, "is_active": req.is_active},
        )
        return {"user_id": user_id, "status": "active" if req.is_active else "disabled"}

    @app.get("/api/v1/admin/roles")
    def list_roles(_: UserContext = Depends(require_admin)) -> list[RolePolicy]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="Role management requires PostgreSQL persistence.")
        return rbac_repo.list_roles()

    @app.put("/api/v1/admin/roles/{role_name}")
    def save_role(
        role_name: str,
        req: RoleSaveRequest,
        user: UserContext = Depends(require_admin),
    ) -> dict[str, str]:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="Role management requires PostgreSQL persistence.")
        if role_name != req.policy.role_name:
            raise HTTPException(status_code=422, detail="Role name in path and policy must match.")
        rbac_repo.save_role(req.policy, req.description)
        rbac.register_policy(req.policy)
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            details={"action": "role_policy_updated", "role_name": role_name},
        )
        return {"role_name": role_name, "status": "saved"}

    @app.delete("/api/v1/admin/roles/{role_name}", status_code=204)
    def delete_role(role_name: str, user: UserContext = Depends(require_admin)) -> None:
        if rbac_repo is None:
            raise HTTPException(status_code=503, detail="Role management requires PostgreSQL persistence.")
        if not any(role.role_name == role_name for role in rbac_repo.list_roles()):
            raise HTTPException(status_code=404, detail="Role does not exist.")
        if not rbac_repo.delete_role(role_name):
            raise HTTPException(status_code=409, detail="Role is assigned to users and cannot be deleted.")
        rbac.unregister_policy(role_name)
        audit.log(
            AuditEventType.AUTH,
            user_id=user.user_id,
            session_id=user.session_id,
            details={"action": "role_deleted", "role_name": role_name},
        )

    @app.post(
        "/api/v1/queries/{query_version_id}/reuse",
        response_model=SubmitQueryResponse,
    )
    def reuse_query_version(
        query_version_id: uuid.UUID,
        req: ReuseQueryRequest,
        user: UserContext = Depends(get_current_user),
    ) -> SubmitQueryResponse:
        source = approvals.get_query_version(str(query_version_id))
        if source is None or source.user_id != user.user_id:
            raise HTTPException(status_code=404, detail="Query version was not found.")
        conn_check = rbac.can_access_connection(user, source.connection_id)
        if not conn_check.allowed:
            raise HTTPException(status_code=403, detail=conn_check.reason)
        raw_catalog = load_catalog(source.connection_id)
        if source.dialect != raw_catalog.dialect:
            raise HTTPException(status_code=409, detail="The saved query dialect no longer matches its connection.")
        validation = validator.validate(source.sql, raw_catalog, source.parameters, user=user)
        if not validation.is_allowed:
            raise HTTPException(status_code=403, detail="Saved SQL is no longer authorized by current policy.")

        query = approvals.register_query_version(
            user=user,
            connection_id=source.connection_id,
            metadata_version=raw_catalog.metadata_version,
            dialect=raw_catalog.dialect,
            sql=source.sql,
            parameters=source.parameters,
            max_rows=validation.effective_max_rows,
            question=req.question,
        )
        audit.log(
            AuditEventType.QUERY_SUBMIT,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=source.connection_id,
            query_version_id=query.query_version_id,
            details={"action": "reuse_saved_version"},
        )
        audit.log(
            AuditEventType.VALIDATE,
            user_id=user.user_id,
            session_id=user.session_id,
            connection_id=source.connection_id,
            query_version_id=query.query_version_id,
            outcome="OK",
            details={"issues": [issue.code for issue in validation.issues]},
        )
        record_query_history(
            user=user,
            req=SubmitQueryRequest(question=req.question, connection_id=source.connection_id),
            status_value=PipelineStatus.SQL_READY.value,
            metadata_version=raw_catalog.metadata_version,
            query_version_id=query.query_version_id,
            sql_text=query.sql,
            parameters=query.parameters,
        )
        return SubmitQueryResponse(
            status=PipelineStatus.SQL_READY.value,
            dialect=query.dialect,
            connection_id=query.connection_id,
            metadata_version=query.metadata_version,
            query_version_id=query.query_version_id,
            sql=query.sql,
            parameters=query.parameters,
            sql_sha256=query.sql_sha256,
            max_rows=query.max_rows,
            validation_issues=validation.issues,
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

        # Layer 1 NL->SQL cache lookup (exact normalized + strict semantic).
        # Every hit still undergoes independent validation and fresh QueryVersion registration.
        model_id = cfg.resolved_runtime_model_id()
        cache_result = None
        if cache_service.enabled:
            try:
                cache_result = cache_service.lookup(
                    question=req.question,
                    connection_id=req.connection_id,
                    metadata_version=catalog.metadata_version,
                    dialect=catalog.dialect,
                    user=user,
                    rbac_engine=rbac,
                    clarifications=req.clarifications,
                    few_shot_examples=req.few_shot_examples,
                    skip_ambiguity_check=req.skip_ambiguity_check,
                    model_id=model_id,
                )
            except Exception:
                cache_result = None

        if cache_result is not None:
            cached = cache_result.entry
            val = validator.validate(
                cached.sql,
                raw_catalog,
                cached.parameters,
                user=user,
            )
            if val.is_allowed:
                qv = approvals.register_query_version(
                    user=user,
                    connection_id=req.connection_id,
                    metadata_version=catalog.metadata_version,
                    dialect=catalog.dialect,
                    sql=cached.sql,
                    parameters=cached.parameters,
                    max_rows=val.effective_max_rows,
                    question=req.question,
                    explanation=cached.explanation.model_dump() if cached.explanation else None,
                )
                audit.log(
                    AuditEventType.CACHE_HIT,
                    user_id=user.user_id,
                    session_id=user.session_id,
                    connection_id=req.connection_id,
                    query_version_id=qv.query_version_id,
                    details={
                        "hit_type": cache_result.hit_type.value,
                        "similarity": cache_result.similarity,
                        "cache_key": cached.cache_key,
                    },
                )
                audit.log(
                    AuditEventType.VALIDATE,
                    user_id=user.user_id,
                    session_id=user.session_id,
                    connection_id=req.connection_id,
                    query_version_id=qv.query_version_id,
                    outcome="OK",
                    details={"issues": [i.code for i in val.issues], "cache_hit": True},
                )
                record_query_history(
                    user=user,
                    req=req,
                    status_value=PipelineStatus.SQL_READY.value,
                    metadata_version=catalog.metadata_version,
                    query_version_id=qv.query_version_id,
                    sql_text=qv.sql,
                    parameters=qv.parameters,
                    explanation=cached.explanation,
                )
                return SubmitQueryResponse(
                    status=PipelineStatus.SQL_READY.value,
                    dialect=catalog.dialect,
                    connection_id=req.connection_id,
                    metadata_version=catalog.metadata_version,
                    query_version_id=qv.query_version_id,
                    sql=qv.sql,
                    parameters=qv.parameters,
                    sql_sha256=qv.sql_sha256,
                    max_rows=qv.max_rows,
                    explanation=cached.explanation,
                    validation_issues=val.issues,
                    cache_hit=True,
                    cache_hit_type=cache_result.hit_type.value,
                    cache_similarity=cache_result.similarity,
                )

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
            detail = f"LLM provider request failed (HTTP {exc.response.status_code})."
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="FAILED",
                details={"error": detail},
            )
            record_query_history(
                user=user,
                req=req,
                status_value=PipelineStatus.FAILED.value,
                metadata_version=catalog.metadata_version,
                error_message=detail,
            )
            return SubmitQueryResponse(
                status=PipelineStatus.FAILED.value,
                dialect=catalog.dialect,
                error_message=detail,
            )
        except httpx.HTTPError:
            detail = "Could not connect to the configured LLM provider."
            audit.log(
                AuditEventType.FAIL,
                user_id=user.user_id,
                session_id=user.session_id,
                connection_id=req.connection_id,
                outcome="FAILED",
                details={"error": detail},
            )
            record_query_history(
                user=user,
                req=req,
                status_value=PipelineStatus.FAILED.value,
                metadata_version=catalog.metadata_version,
                error_message=detail,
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
            record_query_history(
                user=user,
                req=req,
                status_value=resp.status.value,
                metadata_version=catalog.metadata_version,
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
            record_query_history(
                user=user,
                req=req,
                status_value=PipelineStatus.FAILED.value,
                metadata_version=catalog.metadata_version,
                error_message=resp.error_message,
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
            record_query_history(
                user=user,
                req=req,
                status_value="validation_blocked",
                metadata_version=catalog.metadata_version,
                sql_text=resp.generated_sql.sql,
                parameters=resp.generated_sql.parameters,
                explanation=resp.generated_sql.explanation,
                error_message="Generated SQL blocked by independent execution policy validator.",
            )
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
        if cache_service.enabled:
            try:
                cache_service.store(
                    question=req.question,
                    connection_id=req.connection_id,
                    metadata_version=catalog.metadata_version,
                    dialect=catalog.dialect,
                    sql=qv.sql,
                    parameters=qv.parameters,
                    explanation=resp.generated_sql.explanation,
                    referenced_tables=resp.generated_sql.referenced_tables,
                    referenced_columns=resp.generated_sql.referenced_columns,
                    user=user,
                    rbac_engine=rbac,
                    clarifications=req.clarifications,
                    few_shot_examples=req.few_shot_examples,
                    skip_ambiguity_check=req.skip_ambiguity_check,
                    model_id=model_id,
                )
            except Exception:
                pass
        record_query_history(
            user=user,
            req=req,
            status_value=PipelineStatus.SQL_READY.value,
            metadata_version=catalog.metadata_version,
            query_version_id=qv.query_version_id,
            sql_text=qv.sql,
            parameters=qv.parameters,
            explanation=resp.generated_sql.explanation,
        )
        return SubmitQueryResponse(
            status=PipelineStatus.SQL_READY.value,
            dialect=resp.dialect,
            connection_id=req.connection_id,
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
            if rec["user_id"] != user.user_id:
                if not _is_admin(user):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Not authorized for this execution.",
                    )
                if is_prod and not user.mfa_verified:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="MFA is required for cross-user execution access.",
                    )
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
            if rec["user_id"] != user.user_id:
                if not _is_admin(user):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Not authorized to cancel this execution.",
                    )
                if is_prod and not user.mfa_verified:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="MFA is required for cross-user execution access.",
                    )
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
        if cache_service.enabled:
            try:
                cache_service.invalidate_for_feedback(
                    connection_id=qv.connection_id,
                    sql_text=qv.sql,
                    dialect=qv.dialect,
                    reason=f"Flagged via feedback {saved.feedback_id} ({saved.category.value})",
                )
            except Exception:
                pass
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
        user: UserContext = Depends(require_admin),
    ) -> list[FeedbackRecord]:
        return feedback.list(status=status_filter)

    @app.get("/api/v1/admin/feedback/summary")
    def get_admin_feedback_summary(
        user: UserContext = Depends(require_admin),
    ) -> dict[str, int]:
        return feedback.summary()

    @app.patch("/api/v1/admin/feedback/{feedback_id}", response_model=FeedbackRecord)
    def update_admin_feedback(
        feedback_id: str,
        req: UpdateFeedbackRequest,
        user: UserContext = Depends(require_admin),
    ) -> FeedbackRecord:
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
            if is_prod and not user.mfa_verified:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="MFA is required for global audit access.",
                )

            return audit.list_events(event_type=event_type)

        return audit.list_events(
            user_id=user.user_id,
            event_type=event_type,
        )

    return app


_app_settings = NL2SQLSettings()

app = create_app(
    settings=_app_settings,
    development_users=(
        None
        if _app_settings.environment.strip().lower() == "production"
        else {
            "alice": {
                "roles": ["analyst", "admin"],
                "mfa_verified": True,
            },
            "admin_1": {
                "roles": ["admin"],
                "mfa_verified": True,
            },
        }
    ),
)