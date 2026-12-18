# Enterprise NL2SQL — Project Context

## 1. Project Overview

**Project:** Enterprise Natural Language to SQL Query and Execution Solution  
**Governing Specification:** FSD v0.6 (09 December 2026)  
**Development:** Two developers collaborating through GitHub.

Build a secure, enterprise-grade application that allows authenticated users to query relational and analytical databases using natural language.

The application must understand the user's intent, identify relevant database entities, retrieve schema and business context, generate dialect-correct SQL, independently validate it, display a preview, obtain explicit user approval, and securely execute the approved query.

**This is not a basic LLM-to-SQL wrapper.** It must provide enterprise security, metadata grounding, semantic understanding, authorization, controlled execution and auditability.

## 2. Governing Requirements

The FSD is the authoritative project specification.

Initial requirements baseline:
- 77 Functional Requirements (FR).
- 39 Business Requirements (BR).
- 73 Acceptance Tests (AT).

Preserve the exact requirement definitions and acceptance conditions from the FSD. Do not invent requirement IDs or silently change requirements.

### Core requirements

1. Authenticated multi-user application.
2. Enterprise authentication, including SSO/MFA as specified.
3. Role-Based Access Control (RBAC).
4. Database connection and metadata management.
5. Natural language understanding and entity recognition.
6. Metadata-grounded schema linking.
7. Knowledge Graph integration.
8. Ambiguity detection and clarification.
9. Multi-dialect SQL generation.
10. Independent SQL validation.
11. SQL preview.
12. Mandatory explicit human approval.
13. Secure read-only JDBC execution.
14. Query history and audit logging.
15. Enterprise deployment portability.

## 3. Database Support

Initial target databases:

| Database | Dialect |
|---|---|
| PostgreSQL | PostgreSQL SQL |
| Amazon Redshift | Redshift SQL |
| Microsoft SQL Server | T-SQL |
| Databricks | Databricks SQL |

The dialect must be determined from the selected database connection and its actual capabilities, never guessed by the LLM.

Use database-specific adapters behind common interfaces.

The architecture must support deployment across on-premises infrastructure, AWS, Azure and GCP.

## 4. High-Level Architecture

The system consists of the following logical components:

1. **Frontend:** Authentication, natural language input, clarification, SQL preview, approval, results and history.
2. **Backend/API:** FastAPI application, request handling, orchestration, session management and authorization.
3. **NLU:** Intent classification, entity recognition, temporal interpretation and ambiguity detection.
4. **Metadata Service:** Database introspection, schema extraction, relationships and metadata versioning.
5. **Knowledge Graph:** Business concepts, synonyms, metrics, tables, columns and semantic relationships.
6. **Schema Linking & Context Builder:** Maps user concepts to verified database objects and prepares relevant model context.
7. **SQL Generation:** LLM/SLM integration and dialect-aware SQL generation.
8. **SQL Validation:** Independent parsing, security checks, authorization and read-only enforcement.
9. **Approval Service:** Fresh approval bound to the exact execution context.
10. **JDBC Execution:** Database adapters, secure execution and result normalization.
11. **Persistence & Audit:** Application database, query history, approval records, audit events and monitoring.

## 5. End-to-End Workflow

```text
User Authentication
        |
Database Selection
        |
Natural Language Input
        |
Intent Classification
        |
Entity Recognition
        |
Schema Linking
        |
Metadata + Knowledge Graph Retrieval
        |
Context Construction
        |
Dialect-Aware SQL Generation
        |
Independent SQL Validation
        |
SQL Preview
        |
Explicit User Approval
        |
Approval Verification
        |
JDBC Execution
        |
Result Processing
        |
Audit Logging & Query History
```

If the request is materially ambiguous, ask the user for clarification before generating executable SQL.

If validation fails, execution must be blocked.

## 6. Natural Language Understanding

The NLU layer converts user questions into structured representations.

It should identify:
- Intent (retrieval, filtering, aggregation, grouping, ranking, comparison, etc.).
- Business entities and metrics.
- Dimensions and attributes.
- Dates and time periods.
- Filters and thresholds.
- Sorting and limits.
- Ambiguities.

Entity recognition must be followed by schema linking.

**Important:** Recognized business terms are not automatically database identifiers. Actual tables, columns and relationships must be resolved using verified metadata and semantic context.

Use structured intermediate representations, preferably validated through Pydantic models or equivalent schemas.

## 7. Metadata and Knowledge Graph

### Metadata Repository

Stores factual information extracted from connected databases:

- Database and schema information.
- Tables and columns.
- Data types and descriptions.
- Primary and foreign keys.
- Relationships.
- Views and constraints.
- Metadata versions.

Metadata must be refreshed and versioned to account for schema changes.

### Knowledge Graph

The Knowledge Graph provides the semantic layer connecting:

- Business concepts.
- Business metrics.
- Synonyms.
- Data domains.
- Tables and columns.
- Relationships and join paths.

Example:

```text
Revenue
   |
   v
Business Metric
   |
   v
net_sales_amount
   |
   v
fact_sales
   |
   v
Verified Relationships
   |
   v
dim_geography
   |
   v
region_name
```

The graph assists with semantic resolution, schema linking, relationship discovery and context retrieval.

**Metadata and Knowledge Graph are complementary:**
- Metadata establishes what actually exists in the database.
- Knowledge Graph establishes how business concepts relate to database objects.

Graph-derived relationships must be verified against database metadata or explicitly approved business definitions.

Graph storage technology and ontology are pending technical decisions.

## 8. SQL Generation

The generation engine receives:

- Natural language question.
- Structured intent representation.
- Verified schema metadata.
- Relevant Knowledge Graph context.
- Business definitions.
- Database engine and version.
- SQL dialect and capabilities.
- Applicable authorization constraints.

It must generate structured SQL output.

Rules:
- Never invent tables, columns or relationships.
- Use only supplied and verified schema context.
- Respect the selected dialect.
- Use parameterized values.
- Do not generate unauthorized or destructive operations.
- Identify insufficient information and request clarification.

LLM/SLM selection is pending evaluation based on accuracy, latency, hardware requirements, context size, security and deployment constraints.

Model integrations should use a provider-independent interface.

## 9. SQL Validation and Security

SQL generation and validation must be independent.

Validation should include:

- Dialect-aware SQL parsing.
- Statement classification.
- Read-only enforcement.
- Multiple-statement rejection where prohibited.
- Table and column existence checks.
- User authorization checks.
- Function and operation restrictions.
- Parameter validation.
- Query complexity and resource limits.
- Execution timeout and result-size policies.

SQLGlot may be evaluated for parsing and dialect handling.

Do not rely on LLM-generated assurances for security.

Use defense in depth:
- Least-privilege database accounts.
- Database-level read-only permissions.
- Backend authorization.
- Parameterized execution.
- Secure credential management.
- Protected database connections.

Failed validation must block execution.

## 10. Mandatory Human Approval

No generated SQL may execute without fresh, explicit approval from an authorized user.

Approval must be bound to:

1. Exact SQL content/hash.
2. Query version.
3. Bound parameters.
4. Authenticated user.
5. Session.
6. JDBC connection identity.
7. Relevant execution context.

SHA-256 may be used for cryptographic hashing.

Any material change to SQL, parameters, connection or execution context must invalidate the previous approval.

The backend must verify approval independently. The frontend must never be trusted to authorize execution.

Only the approved server-side execution payload may be executed.

## 11. JDBC Execution

Use a common execution interface with database-specific adapters for PostgreSQL, Redshift, SQL Server and Databricks.

Responsibilities:
- Connection management.
- JDBC driver integration.
- Connection pooling.
- Parameter binding.
- Read-only execution.
- Timeouts.
- Result retrieval.
- Error normalization.
- Resource cleanup.

The execution service must independently verify approval and enforce database-level permissions.

Keep the application database separate from customer analytics databases.

## 12. Authentication, Persistence and Audit

### Authentication and Authorization
- Enterprise authentication.
- SSO/MFA as required by the FSD.
- RBAC.
- Database, schema, table and column access restrictions.
- Backend-enforced authorization.

### Application Database

Stores application-level information such as:
- Users and roles.
- Connection configurations.
- Metadata versions.
- Query records and versions.
- Approval records.
- Execution history.
- Saved queries.
- Feedback.
- Audit events.

Database credentials must use secure secrets management.

### Audit Logging

Record relevant lifecycle events:
- Authentication.
- Query submission.
- SQL generation.
- Validation.
- Approval and rejection.
- Approval invalidation.
- Execution.
- Failures.
- Relevant administrative changes.

Do not expose credentials or sensitive information through logs.

## 13. Technology Stack

Current candidates, not all finalized:

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Data validation | Pydantic |
| ORM | SQLAlchemy |
| Application DB | PostgreSQL |
| SQL parsing | SQLGlot |
| Database execution | JDBC drivers |
| SQL generation | LLM/SLM |
| Testing | pytest |
| Version control | Git/GitHub |
| Knowledge Graph | Pending evaluation |
| Frontend | Pending decision |

Choose technologies based on requirements, portability, security, maintainability and performance. Do not introduce unnecessary dependencies.

## 14. Two-Developer Ownership

### Developer 1 — NL2SQL Intelligence & Data Understanding

Primary ownership:
- NLU and intent classification.
- Entity recognition.
- Metadata extraction.
- Schema linking.
- Knowledge Graph.
- Business glossary.
- Semantic retrieval.
- Context construction.
- Dialect resolution.
- SQL generation.
- Model evaluation.

### Developer 2 — Backend, Security & Execution

Primary ownership:
- FastAPI architecture.
- Authentication and RBAC.
- Session management.
- Database connection management.
- Application database.
- Query lifecycle.
- SQL validation.
- Read-only enforcement.
- Approval and SQL hash verification.
- JDBC execution.
- Query history.
- Audit and monitoring.

### Shared Responsibilities

- Architecture decisions.
- API contracts.
- Integration.
- Security reviews.
- Frontend integration.
- Unit and integration testing.
- Acceptance testing.
- Deployment and documentation.

Ownership is intended to reduce conflicts, not isolate developers from the complete architecture.

Shared interfaces must be agreed upon before dependent implementations begin.

## 15. GitHub Collaboration

Recommended repository structure:

```text
enterprise-nl2sql/
├── context.md
├── README.md
├── CONTRIBUTING.md
├── .gitignore
├── .env.example
├── docs/
│   ├── architecture/
│   ├── specifications/
│   ├── api/
│   └── decisions/
├── backend/
├── frontend/
├── nl2sql/
├── metadata/
├── knowledge_graph/
├── validation/
├── execution/
├── database/
└── tests/
```

Use feature branches and pull requests.

Examples:
- `feature/metadata-extraction`
- `feature/knowledge-graph`
- `feature/nl2sql-generation`
- `feature/sql-validation`
- `feature/approval-workflow`
- `feature/jdbc-execution`

Rules:
- Never commit credentials or `.env` files.
- Maintain `.env.example`.
- Review significant changes before merging.
- Keep shared API contracts consistent.
- Write tests for implemented features.
- Update documentation after architectural changes.

## 16. Testing

Testing must cover:

**Unit tests:** NLU, schema linking, metadata extraction, graph retrieval, SQL generation, validation and approval.

**Integration tests:** Metadata + Knowledge Graph, NLU + generation, generation + validation, approval + execution.

**Security tests:** SQL injection, destructive statements, unauthorized access, approval bypass, SQL modification after approval, parameter tampering and session expiry.

**Acceptance tests:** All 73 FSD acceptance tests.

**NL2SQL evaluation:** Syntax correctness, schema-linking accuracy, execution accuracy, semantic correctness, clarification accuracy, security and latency.

A successful happy path alone is insufficient.

## 17. Development Status

**Current stage:** Architecture definition and implementation planning.

Established:
- Enterprise NL2SQL objective.
- FSD v0.6 requirements baseline.
- Four target database engines.
- Metadata-grounded SQL generation.
- Knowledge Graph integration.
- Independent SQL validation.
- Mandatory approval workflow.
- JDBC execution.
- Multi-user security requirements.
- Two-developer ownership model.

Pending:
- Final technology stack.
- Model selection.
- Knowledge Graph storage and ontology.
- Detailed API contracts.
- Final database schemas.
- Frontend architecture.
- Deployment strategy.
- Requirement-to-module traceability.

Do not confuse proposed architecture with completed implementation.

## 18. Rules for AI Coding Assistants

Every AI assistant working on this repository must:

1. Read this document and relevant project documentation before implementation.
2. Inspect existing code before modifying it.
3. Follow the governing FSD.
4. Preserve existing architecture unless an agreed change is made.
5. Avoid unnecessary dependencies and duplicate implementations.
6. Use structured, typed and validated interfaces.
7. Never hardcode database schemas or credentials.
8. Never bypass SQL validation, authorization or approval.
9. Never trust LLM output as inherently safe.
10. Never claim implementation or tests succeeded without verification.
11. Clearly identify assumptions and unresolved decisions.
12. Report modified files, tests performed and remaining limitations.

Update documentation when major architectural decisions change.

## 19. Non-Negotiable Principles

- FSD v0.6 is authoritative.
- All generated SQL must be grounded in verified metadata.
- Support all four target database engines.
- Knowledge Graph complements actual database metadata.
- Ambiguity must be resolved before unsafe assumptions are made.
- SQL generation and validation remain independent.
- Read-only restrictions must be enforced at application and database levels.
- Explicit, fresh approval is mandatory.
- Approval is bound to SQL hash/version, parameters, user/session and JDBC connection.
- Changed execution payloads require new approval.
- Application data and customer analytics data remain separate.
- Security, auditability and portability are fundamental requirements.

---

**Guiding Principle:** Build a secure, modular, metadata-grounded and explainable enterprise NL2SQL platform. The LLM assists with understanding and SQL generation, but verified metadata, deterministic validation, backend authorization, database permissions and explicit human approval govern what can actually be executed.
