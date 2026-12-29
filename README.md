# Enterprise NL2SQL Platform (`integration` branch)

Integrated enterprise Natural Language to SQL platform combining:
- **Python FastAPI Orchestrator & AI Pipeline (`NL2SQL/backend/`, `NL2SQL/nl2sql/`):** JWT auth, RBAC policy enforcement, NLU intent/entity extraction, hybrid schema linking (dense + lexical + Java semantic search + Neo4j/FK join paths), ambiguity clarification, model-agnostic SLM SQL generation, independent SQLGlot execution validation, cryptographic SHA-256 single-use approval, PostgreSQL audit logging, and evaluation/benchmarking.
- **Java Metadata, Catalog, Semantic, Graph & Execution Service (`NL2SQL-GitHub/metadata-service/`):** Spring Boot 3.3.5 (JDK 21), JDBC metadata extraction, schema drift detection, governed semantic catalog (`nl2sql_app`), Neo4j graph sync/query, and read-only `/api/execute` with HMAC approval verification and least-privilege `nl2sql_reader` PostgreSQL execution against `bankcorp`.
- **Embedding Service (`NL2SQL-GitHub/embedding-service/`):** FastAPI serving `intfloat/e5-small-v2` (384 dimensions).
- **React + Vite Workbench (`NL2SQL/frontend/`):** OIDC sign-in, session expiry/logout, connection/schema browser, NL query & clarification flow, SQL preview + SHA-256/validation display, explicit approve/reject, controlled execution results, query history, saved-query versions, and MFA-gated user/role administration.

## Database Separation
- **`nl2sql_app`:** Application metadata, catalog, semantic governance, embeddings (`pgvector`), users/roles, revocable sessions, OIDC one-time state/exchanges, connections, `query_versions`, `query_history`, saved-query versions, `approvals`, and `audit_events`.
- **`bankcorp`:** Read-only customer analytics database accessed exclusively via `nl2sql_reader` (`SELECT` on the 10 banking tables).

## Quick Start (Environment Variables Only)
Set `METADATA_DB_URL`, `METADATA_DB_USERNAME`, `METADATA_DB_PASSWORD`, `TARGET_DB_URL`, `TARGET_DB_USERNAME`, `TARGET_DB_PASSWORD`, `NL2SQL_APP_DB_DSN`, `NL2SQL_APPROVAL_SIGNING_SECRET`, `NL2SQL_JWT_SECRET`, and `NL2SQL_METADATA_SERVICE_TOKEN` in your shell or untracked `.env`.

For production sign-in, configure `NL2SQL_OIDC_ISSUER_URL`, `NL2SQL_OIDC_CLIENT_ID`, `NL2SQL_OIDC_CLIENT_SECRET`, `NL2SQL_OIDC_REDIRECT_URI`, and `NL2SQL_OIDC_FRONTEND_URL`. The callback URI must be registered with the identity provider; production requires HTTPS for the issuer, callback, and frontend. `NL2SQL_OIDC_MFA_AMR_VALUES` is a JSON array of accepted `amr` claim values. Configure the provider to require MFA for admin identities.

Apply `scripts/sql/04_app_security_schema.sql` and then `scripts/sql/06_seed_default_rbac.sql` to `nl2sql_app`. Before first SSO login, map the bootstrap administrator to the exact OIDC `sub` claim using a DBA-controlled update, for example:

```sql
UPDATE app_users SET sso_subject = '<identity-provider-subject>'
WHERE user_id = 'admin_1';
```

Do not expose the application database to the browser. The UI never chooses roles or claims MFA; both are server/provider-controlled. App logout revokes the NL2SQL session but does not terminate the identity-provider session.

1. **Start Embedding Service (`:8001`):**
   ```powershell
   cd D:\KPMG\NL2SQL\NL2SQL-GitHub\embedding-service
   D:\KPMG\NL2SQL\NL2SQL\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8001
   ```
2. **Start Java Metadata & Execution Service (`:8080`, JDK 21):**
   ```powershell
   cd D:\KPMG\NL2SQL\NL2SQL-GitHub\metadata-service
   .\mvnw.cmd -B clean package -DskipTests
   java -jar target\metadata-service-0.1.0-SNAPSHOT.jar
   ```
3. **Start Python FastAPI Orchestrator (`:8000`):**
   ```powershell
   cd D:\KPMG\NL2SQL\NL2SQL
   .\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```
4. **Start React + Vite UI (`:5173`):**
   ```powershell
   cd D:\KPMG\NL2SQL\NL2SQL\frontend
   npm install
   npm run dev
   ```

## Tests & SLM Benchmarking
- **Offline Python suite:** `pytest tests -m "not live" -v`
- **Live PostgreSQL + Java E2E test:** `pytest tests\test_postgres_persistence.py -v`
- **Java unit tests:** `.\mvnw.cmd -B test`
- **Local SLM benchmark (Ollama):** `.\.venv\Scripts\python.exe -m scripts.benchmark_models --models phi-4-mini-instruct=phi4-mini:3.8b-q4_K_M llama-3.2-3b-instruct=llama3.2:3b`

## Key APIs
- **FastAPI Orchestrator (`:8000`):** OIDC `GET /api/v1/auth/oidc/start`, OIDC callback/exchange, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`, `GET /api/v1/connections`, `GET /api/v1/catalog/tables`, `POST /api/v1/queries/submit`, `POST /api/v1/queries/{id}/reuse`, user-scoped `GET`/`DELETE /api/v1/queries/history`, saved-query CRUD/version endpoints under `/api/v1/saved-queries`, MFA-gated user/role endpoints under `/api/v1/admin`, query approval/execution, and `GET /api/v1/audit/events`.
- **Java Data & Execution Service (`:8080`):** `/api/metadata/*`, `/api/catalog/*`, `/api/semantic/*`, `/api/graph/*`, `POST /api/execute`.
- **Embedding Service (`:8001`):** `GET /health`, `POST /embed/passage`, `POST /embed/query`.

## Security Controls (FSD v0.6)
- **Production Persistence Guard:** Setting `NL2SQL_REQUIRE_PERSISTENCE=true` or `NL2SQL_ENVIRONMENT=production` fails startup if `NL2SQL_APP_DB_DSN`, `NL2SQL_JWT_SECRET`, or `NL2SQL_APPROVAL_SIGNING_SECRET` are missing (no silent memory fallback).
- **RBAC:** Connection, table, column, and `max_rows` enforcement in `/api/v1/catalog/tables`, `/api/v1/queries/submit`, and `ExecutionPolicyValidator`.
- **Identity and lifecycle:** Provider-validated OIDC authorization-code flow with PKCE, nonce and one-time state/exchange, provider-asserted MFA, persisted role assignments, revocable server sessions, and session expiry. Development passwordless login is only enabled when test identities are explicitly injected and is rejected in production.
- **User query data:** History and saved queries are scoped to the authenticated user. Saved SQL versions are immutable references to owned query versions; saved-query rename/delete does not mutate prior versions.
- **Cryptographic Single-Use Approval:** SHA-256 hash over `(sql, dialect, parameters, connection_id, metadata_version, user_id, session_id)` + HMAC token + TTL + atomic DB transition (`ACTIVE -> CONSUMED`) + Java-boundary re-verification.
- **Database-Level Read-Only:** `nl2sql_reader` has `SELECT` only on the 10 `bankcorp` banking tables; Java sets `setReadOnly(true)`, `SET TRANSACTION READ ONLY`, `SET LOCAL statement_timeout`, and `setMaxRows`.

## Neo4j Knowledge Graph Status & Limitations
- Neo4j sync (`GraphSyncService` with `APPROVED_JOIN` column-name resolution) and query endpoints (`GraphQueryService`) plus Python `MetadataServiceClient` / `HybridSchemaLinker` are implemented and verified with mocked 2-/3-table integration tests (`tests\test_graph_integration.py`).
- Live Neo4j execution requires starting `docker compose -f docker-compose.neo4j.yml up -d` in an environment where Docker Desktop / Neo4j is installed and running.
