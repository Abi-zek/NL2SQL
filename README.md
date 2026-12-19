# Enterprise NL2SQL Platform (`integration` branch)

Integrated enterprise Natural Language to SQL platform combining:
- **Python FastAPI Orchestrator & AI Pipeline (`NL2SQL/backend/`, `NL2SQL/nl2sql/`):** JWT auth, RBAC policy enforcement, NLU intent/entity extraction, hybrid schema linking (dense + lexical + Java semantic search + Neo4j/FK join paths), ambiguity clarification, model-agnostic SLM SQL generation, independent SQLGlot execution validation, cryptographic SHA-256 single-use approval, PostgreSQL audit logging, and evaluation/benchmarking.
- **Java Metadata, Catalog, Semantic, Graph & Execution Service (`NL2SQL-GitHub/metadata-service/`):** Spring Boot 3.3.5 (JDK 21), JDBC metadata extraction, schema drift detection, governed semantic catalog (`nl2sql_app`), Neo4j graph sync/query, and read-only `/api/execute` with HMAC approval verification and least-privilege `nl2sql_reader` PostgreSQL execution against `bankcorp`.
- **Embedding Service (`NL2SQL-GitHub/embedding-service/`):** FastAPI serving `intfloat/e5-small-v2` (384 dimensions).
- **React + Vite Workbench (`NL2SQL/frontend/`):** Login, connection/schema browser, NL query & clarification flow, SQL preview + SHA-256/validation display, explicit approve/reject, controlled execution results, and audit history.

## Database Separation
- **`nl2sql_app`:** Application metadata, catalog, semantic governance, embeddings (`pgvector`), users/roles, connections, `query_versions`, `approvals`, and `audit_events`.
- **`bankcorp`:** Read-only customer analytics database accessed exclusively via `nl2sql_reader` (`SELECT` on the 10 banking tables).

## Quick Start (Environment Variables Only)
Set `METADATA_DB_URL`, `METADATA_DB_USERNAME`, `METADATA_DB_PASSWORD`, `TARGET_DB_URL`, `TARGET_DB_USERNAME`, `TARGET_DB_PASSWORD`, `NL2SQL_APP_DB_DSN`, `NL2SQL_APPROVAL_SIGNING_SECRET`, `NL2SQL_JWT_SECRET`, and `NL2SQL_METADATA_SERVICE_TOKEN` in your shell or untracked `.env`.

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
- **FastAPI Orchestrator (`:8000`):** `GET /health`, `POST /api/v1/auth/login`, `GET /api/v1/connections`, `GET /api/v1/catalog/tables`, `POST /api/v1/queries/submit`, `POST /api/v1/queries/{id}/approve`, `POST /api/v1/queries/{id}/reject`, `POST /api/v1/queries/{id}/execute`, `GET /api/v1/audit/events`.
- **Java Data & Execution Service (`:8080`):** `/api/metadata/*`, `/api/catalog/*`, `/api/semantic/*`, `/api/graph/*`, `POST /api/execute`.
- **Embedding Service (`:8001`):** `GET /health`, `POST /embed/passage`, `POST /embed/query`.

## Security Controls (FSD v0.6)
- **Production Persistence Guard:** Setting `NL2SQL_REQUIRE_PERSISTENCE=true` or `NL2SQL_ENVIRONMENT=production` fails startup if `NL2SQL_APP_DB_DSN`, `NL2SQL_JWT_SECRET`, or `NL2SQL_APPROVAL_SIGNING_SECRET` are missing (no silent memory fallback).
- **RBAC:** Connection, table, column, and `max_rows` enforcement in `/api/v1/catalog/tables`, `/api/v1/queries/submit`, and `ExecutionPolicyValidator`.
- **Cryptographic Single-Use Approval:** SHA-256 hash over `(sql, dialect, parameters, connection_id, metadata_version, user_id, session_id)` + HMAC token + TTL + atomic DB transition (`ACTIVE -> CONSUMED`) + Java-boundary re-verification.
- **Database-Level Read-Only:** `nl2sql_reader` has `SELECT` only on the 10 `bankcorp` banking tables; Java sets `setReadOnly(true)`, `SET TRANSACTION READ ONLY`, `SET LOCAL statement_timeout`, and `setMaxRows`.

## Neo4j Knowledge Graph Status & Limitations
- Neo4j sync (`GraphSyncService` with `APPROVED_JOIN` column-name resolution) and query endpoints (`GraphQueryService`) plus Python `MetadataServiceClient` / `HybridSchemaLinker` are implemented and verified with mocked 2-/3-table integration tests (`tests\test_graph_integration.py`).
- Live Neo4j execution requires starting `docker compose -f docker-compose.neo4j.yml up -d` in an environment where Docker Desktop / Neo4j is installed and running.
