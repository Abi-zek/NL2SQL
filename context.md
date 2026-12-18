# Enterprise Natural Language to SQL (NL2SQL) Platform
## Master Project Context & Engineering Guidelines

**Document:** `context.md`  
**Project:** Enterprise Natural Language to SQL Query and Execution Solution  
**Specification Baseline:** Functional Specification Document (FSD) v0.6  
**FSD Date:** 09 December 2026  
**Development Model:** Two-developer collaboration using GitHub  
**Document Status:** Master Engineering Context  
**Last Context Update:** 18 December 2026

---

# 1. PURPOSE OF THIS DOCUMENT

This document serves as the single shared technical reference for the Enterprise NL2SQL project.

It establishes a common understanding of:

- The business problem being addressed.
- The objectives and scope of the application.
- The functional and non-functional requirements.
- The proposed system architecture.
- The end-to-end application workflow.
- The responsibilities of individual architectural components.
- Natural language understanding and entity recognition.
- Database metadata extraction and schema understanding.
- Knowledge graph integration.
- SQL generation and database dialect management.
- SQL validation and security.
- Human-in-the-loop approval.
- JDBC-based SQL execution.
- Authentication, authorization and auditability.
- Development standards and GitHub collaboration.
- Pending technical decisions and implementation milestones.

**Important instruction for developers and AI coding assistants:**

This document must be treated as the shared project context, not as permission to independently change the project architecture.

The governing Functional Specification Document (FSD) v0.6 takes precedence over this document whenever there is a conflict.

Requirements must not be silently removed, simplified or reinterpreted.

Any architectural change must be discussed and documented before implementation.

---

# 2. PROJECT OVERVIEW

## 2.1 Project Name

Enterprise Natural Language to SQL Query and Execution Solution.

## 2.2 Project Description

The project aims to develop a secure, scalable and enterprise-grade application that allows authorized users to retrieve information from relational and analytical databases using natural language instead of manually writing SQL queries.

The application will accept questions expressed in ordinary language, understand the user's intent, identify relevant database entities, retrieve the necessary schema and business context, generate SQL in the appropriate database dialect, independently validate the generated query, and present the query to the user for explicit approval before execution.

Once the user approves the exact query, the application executes it against the configured database through an appropriate JDBC connection and returns the results in a structured and understandable format.

The system will support multiple database engines, multiple users, role-based access control, audit logging, query history and enterprise security requirements.

A Knowledge Graph will additionally be incorporated to represent relationships between business concepts, database entities, tables, columns, and other relevant metadata.

The Knowledge Graph will help improve semantic understanding, schema linking, relationship discovery and SQL generation accuracy.

## 2.3 Core Objective

Build an enterprise-grade NL2SQL platform that bridges the gap between business users and complex enterprise databases.

The system should allow users to ask questions such as:

- Show total revenue for each region during the previous financial year.
- Which customers generated the highest revenue?
- Compare monthly sales across different business units.
- Find employees whose department is Finance and whose annual compensation exceeds a specified threshold.
- Show the top-performing products by revenue for each geographical region.

These are illustrative examples, not fixed database schemas or hardcoded business rules.

The system must interpret such requests using actual database metadata, business definitions, permissions and available relationships.

It must never assume that a table, column, relationship or business definition exists without sufficient evidence.

---

# 3. BUSINESS PROBLEM

## 3.1 Existing Problem

Enterprise organizations store substantial amounts of business information in relational databases, data warehouses and analytical platforms.

Accessing this information generally requires users to:

1. Understand database structures.
2. Know table and column names.
3. Understand relationships between tables.
4. Know the appropriate SQL dialect.
5. Write SQL queries.
6. Debug incorrect queries.
7. Understand database-specific functions and syntax.
8. Obtain access through appropriate technical teams.

This creates a dependency on database developers, data engineers and analysts.

Business users who understand the business problem may not have the technical knowledge required to retrieve the corresponding information.

## 3.2 Proposed Solution

Develop a natural language interface that translates business questions into executable SQL while retaining enterprise security and governance.

The application should automate the following activities:

1. Natural language interpretation.
2. Intent classification.
3. Entity and business concept recognition.
4. Database schema discovery.
5. Semantic relationship discovery.
6. Schema and business context retrieval.
7. Database dialect identification.
8. SQL generation.
9. Independent SQL validation.
10. Query preview.
11. Explicit user approval.
12. Secure query execution.
13. Result presentation.
14. Audit logging.

## 3.3 Key Differentiators

The application must not be treated as a simple LLM-to-SQL wrapper.

Its distinguishing capabilities should include:

- Metadata-grounded SQL generation.
- Multi-database and multi-dialect support.
- Knowledge Graph-assisted schema understanding.
- Business terminology and semantic mapping.
- Ambiguity detection and clarification.
- Independent SQL validation.
- Human-in-the-loop execution approval.
- Strict read-only execution controls.
- Multi-user authentication and RBAC.
- Comprehensive auditability.
- Enterprise deployment portability.

---

# 4. GOVERNING PROJECT SPECIFICATION

## 4.1 Functional Specification Document

The governing project document is:

**Enterprise Natural Language to SQL Query and Execution Solution — FSD v0.6, dated 09 December 2026.**

The specification contains the following requirement baseline:

| Requirement category | Count |
|---|---:|
| Functional Requirements (FR) | 77 |
| Business Requirements (BR) | 39 |
| Acceptance Tests (AT) | 73 |

These counts must be retained as the initial traceability baseline.

The original FSD is authoritative for the exact requirement identifiers, wording, priorities and acceptance conditions.

Do not invent FR, BR or AT identifiers.

## 4.2 Mandatory Functional Scope

The implementation must account for the following functional areas:

1. User authentication.
2. Single Sign-On (SSO).
3. Multi-Factor Authentication (MFA).
4. Role-Based Access Control (RBAC).
5. Database connection management.
6. Database metadata extraction.
7. Metadata versioning.
8. Natural language query processing.
9. Intent classification.
10. Entity recognition.
11. Schema linking.
12. Business terminology understanding.
13. Knowledge Graph integration.
14. Ambiguity detection and clarification.
15. Context construction.
16. Database-specific SQL generation.
17. Independent SQL validation.
18. SQL preview.
19. Explicit execution approval.
20. Secure read-only SQL execution.
21. Query result presentation.
22. Result exports.
23. Saved queries.
24. User feedback.
25. Data visualization.
26. Execution history.
27. Audit logging.
28. Monitoring and operational management.

The exact implementation details and acceptance conditions must be mapped back to the FSD.

## 4.3 Supported Database Engines

The initial database support baseline includes four database engines:

| Database | SQL dialect |
|---|---|
| PostgreSQL | PostgreSQL SQL |
| Amazon Redshift | Redshift SQL |
| Microsoft SQL Server | T-SQL |
| Databricks SQL | Databricks SQL |

The system must be designed to accommodate differences between these engines.

Database support must not rely on assuming that all SQL dialects are interchangeable.

## 4.4 Deployment Requirements

The solution must be designed for portability across enterprise environments, including:

- On-premises infrastructure.
- AWS.
- Microsoft Azure.
- Google Cloud Platform.

Avoid unnecessary dependencies on a single cloud provider.

Cloud-specific integrations should be isolated behind suitable interfaces or adapters.

## 4.5 Separation of Databases

The application must distinguish between:

**Application Database**

Stores application-related information, including:

- Users and roles.
- Application configurations.
- Database connection metadata.
- Query history.
- Approval records.
- Audit records.
- Saved queries.
- Other application-level information.

**Customer Analytics Database**

Stores the actual enterprise business data against which generated SQL queries are executed.

These databases must remain logically and operationally separate.

The application must not confuse application metadata storage with customer data access.

---

# 5. SYSTEM DESIGN PRINCIPLES

The entire system must follow these principles.

## 5.1 Security First

Security must be enforced at the application, authorization, validation and database execution layers.

An LLM-generated query must never be considered safe merely because the model generated it.

## 5.2 Metadata-Grounded Generation

SQL must be generated using actual database metadata and relevant business context.

The LLM must not invent:

- Table names.
- Column names.
- Foreign keys.
- Join relationships.
- Database functions.
- Business definitions.
- Available data.

## 5.3 Database-Agnostic Architecture

The system should maintain a common internal representation of database metadata and query context while supporting database-specific adapters.

## 5.4 Independent Validation

SQL validation must be independent of the generation model.

The validator must not simply ask the same LLM whether its own query is correct.

Use deterministic checks wherever possible.

## 5.5 Human-in-the-Loop Execution

No generated query should execute automatically without the required explicit user approval.

Approval must be fresh and bound to the exact execution context.

## 5.6 Modularity

Each major capability must be independently maintainable and testable.

Avoid tightly coupling the LLM, metadata extraction, Knowledge Graph, SQL validator and execution engine.

## 5.7 Traceability

Every important action must be traceable to the relevant user, session, database connection, query version and execution record.

## 5.8 No Fabricated Data

The system must never fabricate query results, schema information, database connections or execution outcomes.

If information is unavailable, the system must explicitly communicate that limitation.

---

# 6. HIGH-LEVEL SYSTEM ARCHITECTURE

The proposed architecture follows a modular, layered design.

## 6.1 Architectural Layers

### Layer 1: Presentation Layer

Responsible for user interaction.

Responsibilities:

- Login and authentication interface.
- Natural language query input.
- Query clarification interface.
- SQL preview.
- Validation feedback.
- Approval interface.
- Query execution status.
- Result tables.
- Data visualization.
- Query history.
- Saved queries.
- Export functionality.

### Layer 2: API and Application Layer

Responsible for coordinating the application workflow.

Responsibilities:

- API request handling.
- Session management.
- Authentication integration.
- RBAC enforcement.
- Request validation.
- Workflow orchestration.
- Query lifecycle management.
- Approval management.
- Execution coordination.
- Audit event generation.

### Layer 3: Natural Language Understanding Layer

Responsible for converting user questions into structured representations.

Components:

- Intent classifier.
- Entity recognizer.
- Business terminology resolver.
- Temporal expression resolver.
- Aggregation and filtering intent extraction.
- Schema linker.
- Ambiguity detector.
- Context builder.

### Layer 4: Metadata and Knowledge Layer

Responsible for understanding the connected database.

Components:

- Metadata extraction service.
- Schema registry.
- Metadata versioning.
- Business glossary.
- Schema relationship repository.
- Knowledge Graph.
- Semantic retrieval.
- Metadata search.

### Layer 5: SQL Intelligence Layer

Responsible for generating SQL.

Components:

- Database dialect resolver.
- Query planner/context builder.
- Prompt construction.
- LLM/SLM integration.
- SQL generation.
- SQL normalization.
- Query version management.

### Layer 6: Validation and Governance Layer

Responsible for ensuring generated queries satisfy security and execution requirements.

Components:

- SQL parser.
- Dialect-aware syntax validation.
- Read-only enforcement.
- Table and column authorization.
- Function restrictions.
- Statement validation.
- Resource and complexity controls.
- Query limits.
- Approval verification.

### Layer 7: Database Execution Layer

Responsible for interacting with the configured enterprise databases.

Components:

- JDBC connection manager.
- Database-specific adapters.
- Connection pooling.
- Read-only execution.
- Query timeout management.
- Result retrieval.
- Error handling.
- Result normalization.

### Layer 8: Persistence and Observability Layer

Responsible for storing application state and tracking system activity.

Components:

- Application database.
- Query history.
- Approval records.
- Audit logs.
- Metadata versions.
- Saved queries.
- Feedback.
- Monitoring.
- Metrics and error tracking.

---

# 7. END-TO-END APPLICATION WORKFLOW

The following represents the intended high-level workflow.

## Step 1: User Authentication

The user accesses the application and authenticates.

The application establishes:

- User identity.
- Session identity.
- Assigned roles.
- Permissions.
- Accessible database connections.

Unauthenticated users must not access protected application functionality.

## Step 2: Database Selection

The user selects an authorized database connection.

The system retrieves the associated configuration:

- Database engine.
- Database version.
- SQL dialect.
- Available schemas.
- Connection identity.
- User permissions.
- Relevant metadata version.

The database engine must be determined from trusted connection configuration or database introspection, not guessed from the natural language question.

## Step 3: Natural Language Input

The user enters a business question.

Example:

"Show total revenue by region for the previous financial year."

The system receives the request together with the authenticated user and selected database context.

## Step 4: Intent Classification

The system identifies the requested operation.

For example:

- Retrieve records.
- Aggregate data.
- Filter records.
- Group results.
- Sort results.
- Compare periods.
- Perform joins.
- Calculate metrics.

The intent should be represented in a structured form.

## Step 5: Entity Recognition

The system identifies relevant business concepts.

Example:

"Show total revenue by region for the previous financial year."

Potential entities:

- Revenue.
- Region.
- Previous financial year.

These entities must subsequently be mapped to actual database metadata and business definitions.

Entity recognition alone must not determine the final SQL identifiers.

## Step 6: Schema Linking

The system maps the recognized concepts to actual database objects.

For example:

- Revenue → an appropriate revenue column or approved business metric.
- Region → an appropriate geographical dimension.
- Financial year → the organization's defined financial calendar.

The system must use database metadata, business glossary information and Knowledge Graph relationships to establish mappings.

If multiple mappings are possible, it must resolve the ambiguity or ask the user for clarification.

## Step 7: Context Construction

The system assembles the relevant information required for SQL generation.

Context may include:

- User question.
- Intent representation.
- Recognized entities.
- Relevant tables.
- Relevant columns.
- Column data types.
- Primary keys.
- Foreign keys.
- Join relationships.
- Business definitions.
- Database engine.
- Database version.
- SQL dialect.
- Relevant SQL constraints.
- User authorization scope.
- Metadata version.

Only the relevant context should be provided to the model.

Do not blindly send the entire database schema to the LLM.

## Step 8: SQL Generation

The selected model generates SQL using the structured context.

The generated SQL must:

- Use the correct SQL dialect.
- Reference actual database objects.
- Follow discovered relationships.
- Respect the requested business logic.
- Use appropriate aggregations and filters.
- Use parameterized values where applicable.
- Comply with read-only restrictions.

The model must return structured output rather than unrestricted explanatory text wherever possible.

## Step 9: Independent SQL Validation

The generated SQL is passed to a separate validation component.

The validator performs deterministic checks.

If validation fails, the query must not proceed to approval as an executable query.

The system may attempt a controlled regeneration or correction cycle.

## Step 10: SQL Preview

The application displays:

- Generated SQL.
- Database connection target.
- Database dialect.
- Query explanation.
- Referenced tables and columns.
- Validation results.
- Warnings.
- Relevant execution restrictions.

The user must be able to inspect the exact query.

## Step 11: Explicit User Approval

The user explicitly approves the query.

Approval must be bound to:

1. Exact SQL content or its cryptographic hash.
2. Query version.
3. Bound parameters.
4. Authenticated user.
5. Session.
6. Selected JDBC connection.
7. Relevant execution context.

If any material execution detail changes after approval, the previous approval must no longer authorize the changed execution.

## Step 12: Secure Execution

After approval verification, the execution service executes the query using the appropriate JDBC adapter.

The execution layer must independently enforce read-only restrictions and connection-level permissions.

## Step 13: Result Processing

The system retrieves and normalizes the results.

It may provide:

- Tabular results.
- Pagination.
- Summary information.
- Data visualization.
- Export functionality.

## Step 14: Audit and History

The system records the relevant events, including:

- User request.
- Query generation.
- SQL versions.
- Validation outcomes.
- Approval.
- Execution attempt.
- Execution status.
- Execution duration.
- Result metadata.
- Relevant errors.

Sensitive information must be handled according to enterprise logging and retention policies.

---

# 8. NATURAL LANGUAGE UNDERSTANDING

The Natural Language Understanding (NLU) component converts a natural language question into a structured representation suitable for schema mapping and SQL generation.

## 8.1 Intent Classification

Intent classification determines what the user wants to accomplish.

Examples:

| User request | Intent |
|---|---|
| Show all customers | Record retrieval |
| Count employees | Aggregation |
| Revenue by region | Grouping and aggregation |
| Find customers from India | Filtering |
| Top 10 products by revenue | Ranking and sorting |
| Compare revenue across years | Comparative analysis |

Intent classification should produce structured information rather than immediately generating SQL.

## 8.2 Entity Recognition

Entity recognition identifies important concepts within a question.

Entity categories may include:

- Business entities.
- Measures.
- Dimensions.
- Attributes.
- Time periods.
- Dates.
- Numeric thresholds.
- Geographic references.
- Ranking criteria.
- Filters.
- Aggregation concepts.

Example:

Input:

"Find the top 10 customers by total purchase value in 2025."

Potential structured extraction:

- Entity: Customer.
- Measure: Total purchase value.
- Operation: Aggregation.
- Ranking: Descending.
- Limit: 10.
- Time period: 2025.

These are semantic interpretations, not verified database identifiers.

## 8.3 Schema Linking

Schema linking maps recognized concepts to actual database objects.

For example:

Business concept: Customer.

Possible database representation:

- `customer`
- `customers`
- `dim_customer`
- `customer_master`

The correct mapping must be determined from metadata and business context.

The system should not simply select the closest string match.

## 8.4 Ambiguity Detection

The system must detect cases where the user request is insufficiently specific.

Examples:

- Revenue could refer to gross revenue or net revenue.
- Customer could refer to an individual customer or customer account.
- Previous year could refer to a calendar year or financial year.
- Region could refer to sales territory or geographical region.

When ambiguity materially affects the query, the system should ask the user for clarification.

It must not silently choose an arbitrary interpretation.

## 8.5 Structured Intermediate Representation

The NLU component should produce a structured intermediate representation before SQL generation.

Illustrative example:

```json
{
  "intent": "aggregation",
  "measures": [
    {
      "concept": "revenue",
      "aggregation": "sum"
    }
  ],
  "dimensions": [
    {
      "concept": "region"
    }
  ],
  "filters": [
    {
      "concept": "financial_year",
      "operator": "=",
      "value": "previous_financial_year"
    }
  ],
  "sorting": [],
  "limit": null,
  "ambiguities": [],
  "requires_clarification": false
}
```

This is an illustrative representation. The final Pydantic models or JSON Schema contracts must be designed and versioned separately.

The intermediate representation must not contain unverified table or column names unless those identifiers have already been resolved through metadata grounding.

---

# 9. DATABASE METADATA MANAGEMENT

Database metadata is one of the most important components of the system.

SQL generation quality depends heavily on the accuracy and completeness of the available schema information.

## 9.1 Metadata Extraction

The application must retrieve relevant information from connected databases.

Metadata should include, where available:

### Database-level information

- Database name.
- Database engine.
- Database version.
- Available schemas.
- Catalog information.

### Table-level information

- Table name.
- Schema name.
- Table type.
- Table description.
- Available metadata.

### Column-level information

- Column name.
- Data type.
- Nullability.
- Default value.
- Column description.
- Primary key information.
- Foreign key information.

### Relationship information

- Primary key relationships.
- Foreign key relationships.
- Join conditions.
- Cardinality where available.
- Relationship direction.
- Relationship confidence and provenance.

### Additional metadata

- Views.
- Materialized views where supported.
- Index information where relevant.
- Constraints.
- Comments.
- Business glossary mappings.

The actual availability of metadata depends on the database engine and user privileges.

## 9.2 Metadata Versioning

The system must maintain metadata versions.

This is necessary because enterprise database schemas change over time.

For example:

- A column may be renamed.
- A table may be removed.
- A new relationship may be introduced.
- A data type may change.
- A view may be modified.

Generated SQL should be associated with the metadata version used during generation.

Before execution, the application must verify that the query is still valid for the applicable execution context.

## 9.3 Metadata Abstraction

Database-specific metadata extraction should be implemented through separate adapters.

The rest of the application should interact with a common metadata representation.

This avoids coupling the entire application to one database engine.

---

# 10. KNOWLEDGE GRAPH INTEGRATION

## 10.1 Purpose

The project includes a Knowledge Graph to improve semantic understanding of enterprise databases.

A traditional relational schema describes tables, columns and database-level constraints.

However, enterprise business questions frequently use terminology that does not directly match the names of database objects.

A Knowledge Graph can provide an additional semantic layer connecting:

- Business concepts.
- Business metrics.
- Database tables.
- Database columns.
- Relationships.
- Business definitions.
- Synonyms.
- Hierarchies.
- Join paths.

The Knowledge Graph must complement the metadata repository, not replace it.

## 10.2 Why a Knowledge Graph Is Needed

Consider the following question:

"Show total revenue by region."

The database might contain:

- `fact_sales`
- `dim_customer`
- `dim_geography`
- `net_sales_amount`
- `geography_id`

The user does not know these internal identifiers.

The Knowledge Graph can represent the relationship between the business concept "Revenue" and its underlying database representation.

It can also represent how sales records connect to geography.

This helps the system identify the correct tables, columns and relationships before generating SQL.

## 10.3 Proposed Knowledge Graph Entities

The following entity types are proposed.

| Node type | Description |
|---|---|
| Database | Database instance |
| Schema | Database schema |
| Table | Database table |
| Column | Database column |
| Business Concept | Business terminology |
| Business Metric | Defined business measure |
| Dimension | Analytical dimension |
| Relationship | Semantic or database relationship |
| Synonym | Alternative business terminology |
| Data Domain | Business domain |
| User Role | Relevant authorization classification |

The exact ontology should be finalized before implementation.

## 10.4 Proposed Relationships

Examples:

- Database CONTAINS Schema.
- Schema CONTAINS Table.
- Table CONTAINS Column.
- Column BELONGS_TO Table.
- Column REFERENCES Column.
- Table RELATED_TO Table.
- Business Concept MAPS_TO Column.
- Business Metric DERIVED_FROM Column.
- Business Concept HAS_SYNONYM Synonym.
- Business Metric BELONGS_TO Data Domain.
- Business Concept RELATED_TO Business Concept.
- Dimension ASSOCIATED_WITH Table.

These relationships are illustrative and should be refined based on the actual FSD and database requirements.

## 10.5 Example Knowledge Graph

Illustrative graph:

```text
Business Concept: Revenue
          |
          | MAPS_TO
          v
Column: net_sales_amount
          |
          | BELONGS_TO
          v
Table: fact_sales
          |
          | RELATED_TO
          v
Table: dim_customer
          |
          | RELATED_TO
          v
Table: dim_geography
          |
          | CONTAINS
          v
Column: region_name
```

This example is not a real database schema.

## 10.6 Knowledge Graph Responsibilities

The Knowledge Graph should support:

1. Business concept resolution.
2. Synonym resolution.
3. Table and column mapping.
4. Relationship discovery.
5. Join path discovery.
6. Business metric understanding.
7. Semantic search.
8. Context retrieval for SQL generation.
9. Identification of potentially ambiguous mappings.
10. Improved explainability of generated queries.

## 10.7 Knowledge Graph and Metadata Repository

These components have different responsibilities.

**Metadata Repository**

Stores the actual discovered database structure.

It is responsible for factual database information.

**Knowledge Graph**

Stores relationships and semantic interpretations across database and business concepts.

It is responsible for connecting concepts and discovering relevant relationships.

The Knowledge Graph must not invent physical database relationships.

Relationships derived from business definitions must be distinguished from verified database constraints.

## 10.8 Knowledge Graph Query Workflow

1. Receive recognized business entities from NLU.
2. Search for corresponding business concepts.
3. Retrieve mapped tables and columns.
4. Discover related entities.
5. Retrieve candidate join paths.
6. Verify those paths against database metadata and approved semantic definitions.
7. Return relevant context to the context builder.
8. Pass the verified context to SQL generation.

## 10.9 Knowledge Graph Technology

The graph storage technology is not yet finalized.

Possible approaches to evaluate:

- Graph database.
- RDF/triple-store implementation.
- Property graph implementation.
- Relational representation of graph nodes and edges.

Selection should consider:

- Deployment portability.
- Query capabilities.
- Integration complexity.
- Performance.
- Operational overhead.
- Graph traversal requirements.
- Team implementation capacity.

Do not introduce a graph database merely because the project requires a Knowledge Graph. Select the storage technology based on the actual requirements.

---

# 11. DATABASE DIALECT MANAGEMENT

## 11.1 Why Dialect Management Is Necessary

Different database engines implement SQL differently.

A query that works in PostgreSQL may not work in SQL Server or Databricks SQL.

Differences include:

- Date and time functions.
- String functions.
- Pagination.
- Identifier quoting.
- Type casting.
- Window functions.
- JSON operations.
- Common Table Expressions.
- Built-in functions.
- Data type behavior.
- Vendor-specific syntax.

Therefore, SQL generation must be database-aware.

## 11.2 Dialect Resolution

The dialect must be resolved from the selected database connection.

The process should be:

1. User selects a configured connection.
2. The connection manager identifies the database engine.
3. The system obtains the database version.
4. The dialect resolver selects the corresponding dialect.
5. Supported capabilities are retrieved.
6. The context builder provides this information to SQL generation.
7. The model generates SQL for that dialect.
8. The validator parses and validates the SQL using the appropriate dialect configuration.

The system must never depend solely on the LLM to guess the dialect.

## 11.3 Database Capability Registry

A capability registry should be maintained.

Illustrative structure:

```json
{
  "database_engine": "postgresql",
  "database_version": "configured_version",
  "dialect": "postgres",
  "capabilities": {
    "limit": true,
    "offset": true,
    "window_functions": true,
    "common_table_expressions": true
  }
}
```

The values must be obtained from actual database capabilities and version information.

The example is not a complete capability specification.

## 11.4 SQL Generation Strategy

The system should use a dialect-aware generation strategy.

The model receives:

- Database engine.
- Database version.
- SQL dialect.
- Relevant capability constraints.
- Schema metadata.
- Business context.
- User query.
- Intermediate representation.

The model generates SQL according to this context.

## 11.5 SQL Parsing and Dialect Conversion

A SQL parsing/transformation library such as SQLGlot may be evaluated.

Potential responsibilities:

- SQL parsing.
- Dialect-aware syntax validation.
- SQL normalization.
- AST inspection.
- Statement classification.
- Cross-dialect translation where explicitly required.

Dialect translation must not be treated as automatically safe or semantically equivalent.

The original query must be independently validated against the target database.

---

# 12. SQL GENERATION ENGINE

## 12.1 Responsibilities

The SQL generation engine converts verified semantic context into SQL.

It must not independently invent database information.

## 12.2 Generation Inputs

The generation engine should receive a structured request containing:

- Natural language question.
- Intermediate representation.
- Database engine.
- Database version.
- SQL dialect.
- Relevant metadata.
- Verified join relationships.
- Business glossary definitions.
- Relevant Knowledge Graph context.
- Authorization constraints.
- Query-generation rules.

## 12.3 Generation Output

The output should be structured.

Illustrative response:

```json
{
  "status": "generated",
  "dialect": "postgres",
  "sql": "SELECT ...",
  "parameters": [],
  "referenced_tables": [],
  "referenced_columns": [],
  "explanation": "Illustrative explanation",
  "metadata_version": "metadata_version_id",
  "requires_clarification": false
}
```

This is an example response contract, not a finalized API schema.

## 12.4 Model Selection

The project may use an LLM or SLM depending on performance, accuracy, infrastructure and deployment requirements.

Model selection must evaluate:

- SQL generation accuracy.
- Schema linking performance.
- Complex join generation.
- Multi-dialect support.
- Context window.
- Structured output reliability.
- Latency.
- Hardware requirements.
- Deployment flexibility.
- Cost.
- Data privacy.
- Enterprise suitability.

A smaller model must not be selected solely because it is cheaper or easier to deploy.

The selected model must pass representative NL2SQL evaluation tests.

## 12.5 Model Abstraction

The generation component should be designed behind a provider-independent interface.

This should allow models to be changed without rewriting the entire application.

Potential model-provider integrations can be evaluated separately.

The final provider, model and inference infrastructure remain pending technical decisions.

## 12.6 Prompt Engineering

Generation prompts must include:

1. Model role.
2. Database dialect.
3. Database version.
4. Schema context.
5. Business terminology.
6. Verified relationships.
7. User request.
8. Intermediate representation.
9. SQL generation constraints.
10. Required output format.

The prompt must explicitly instruct the model:

- Never invent tables or columns.
- Never invent relationships.
- Generate only the requested query.
- Respect the specified dialect.
- Use only supplied schema context.
- Avoid destructive operations.
- Do not bypass authorization constraints.
- Indicate when information is insufficient.
- Request clarification when required.

Prompt instructions are not security controls. Independent validation remains mandatory.

---

# 13. SQL VALIDATION AND SECURITY

This is one of the most critical components of the project.

Generated SQL must never be executed simply because it was successfully generated.

## 13.1 Validation Architecture

The validation service should be independent of the LLM generation service.

The validation process should include the following checks.

### A. SQL Parsing

- Parse the query.
- Identify the statement type.
- Identify the referenced tables.
- Identify referenced columns.
- Identify joins.
- Identify functions.
- Identify subqueries.
- Identify CTEs.
- Identify potentially unsupported constructs.

### B. Read-Only Enforcement

The application is intended to provide controlled read-only analytical access.

The validator must reject unauthorized write or administrative operations.

Examples of operations to reject include:

- INSERT.
- UPDATE.
- DELETE.
- DROP.
- ALTER.
- TRUNCATE.
- CREATE.
- GRANT.
- REVOKE.
- Other prohibited administrative or side-effecting statements.

The policy must be based on the actual FSD and database security model.

### C. Statement Restrictions

The system should enforce the allowed statement types.

A request must not bypass restrictions through:

- Multiple statements.
- Nested statements.
- Unapproved stored procedures.
- Side-effecting functions.
- Dynamic SQL.
- Other database-specific execution mechanisms.

### D. Identifier Validation

Verify that referenced:

- Databases.
- Schemas.
- Tables.
- Columns.

exist in the applicable metadata version and are authorized for the user.

### E. Authorization Validation

Verify that the user has access to the requested database objects and data.

### F. Dialect Validation

Validate using the appropriate database dialect.

### G. Resource Controls

Evaluate:

- Query complexity.
- Execution limits.
- Timeouts.
- Result-size limits.
- Maximum rows.
- Expensive operations.
- Potentially excessive joins or scans.

### H. Parameter Validation

Validate query parameters and their data types.

User-provided values must not be inserted into SQL through unsafe string concatenation.

Use parameterized execution wherever supported.

## 13.2 Defense in Depth

The SQL validator is not the only security mechanism.

The execution environment must also enforce security.

Required principles:

- Database accounts should have minimum necessary permissions.
- Read-only access should be enforced at the database level.
- Application authorization must be enforced independently.
- Database connection credentials must be protected.
- Query execution must be restricted to approved connections.
- SQL must not be executed through arbitrary user-controlled connection strings.
- Secrets must not be stored in source code.
- Sensitive query and result information must be handled appropriately.

## 13.3 Validation Result

The validator should return a structured response.

Illustrative structure:

```json
{
  "valid": true,
  "dialect": "postgres",
  "read_only": true,
  "authorized": true,
  "syntax_valid": true,
  "referenced_objects_valid": true,
  "warnings": [],
  "errors": []
}
```

The actual validation schema must be designed during implementation.

## 13.4 Validation Failure

If validation fails:

- The query must not be approved for execution.
- The user must receive an understandable explanation.
- The failure must be logged.
- A controlled regeneration or correction may be attempted.
- The corrected SQL must undergo the complete validation process again.

The application must not bypass failed validation.

---

# 14. HUMAN-IN-THE-LOOP APPROVAL

Explicit user approval is a mandatory security requirement.

## 14.1 Approval Principle

The system must not execute a generated SQL query without fresh and explicit approval from an authorized user.

Viewing the query preview does not constitute approval.

A previous approval must not authorize a subsequently modified query.

## 14.2 Approval Binding

Approval must be bound to:

1. Exact SQL content or cryptographic SQL hash.
2. Query version.
3. Bound parameters.
4. User identity.
5. Session identity.
6. JDBC connection identity.
7. Relevant database execution context.

## 14.3 Approval Workflow

1. SQL is generated.
2. SQL is independently validated.
3. SQL preview is displayed.
4. User reviews the query.
5. User explicitly approves the query.
6. Server verifies the approval context.
7. Server checks that the SQL and parameters have not changed.
8. Server verifies the database connection identity.
9. Server checks the session and user authorization.
10. Execution is authorized.
11. Query is executed.
12. Execution outcome is recorded.

## 14.4 SQL Hash

A cryptographic hash should be calculated over a canonical representation of the exact execution payload.

The design must clearly define which elements are included, including:

- SQL text.
- Parameter names.
- Parameter values or secure parameter bindings.
- Parameter types.
- Relevant execution settings.
- Database connection identity.

The canonicalization and serialization strategy must be consistent between approval and execution.

A cryptographic hash such as SHA-256 may be evaluated.

## 14.5 Approval Invalidation

Approval must be invalidated when any material execution detail changes.

Examples:

- SQL text changes.
- SQL version changes.
- Parameters change.
- Database connection changes.
- Relevant execution context changes.
- Session becomes invalid.
- Authorization is revoked.

The server must enforce these conditions. Client-side checks alone are insufficient.

## 14.6 Approval Security

The approval endpoint must not trust an arbitrary SQL string submitted by the frontend.

It should retrieve and verify the server-side query version and approval record.

Execution must use the approved server-side execution payload.

## 14.7 Approval States

A proposed lifecycle:

- DRAFT
- GENERATED
- VALIDATION_FAILED
- VALIDATED
- PENDING_APPROVAL
- APPROVED
- EXECUTING
- EXECUTED
- EXECUTION_FAILED
- REJECTED
- EXPIRED
- INVALIDATED

The final state machine must be reviewed against the FSD.

---

# 15. JDBC EXECUTION LAYER

## 15.1 Purpose

The execution layer connects the application to enterprise databases and executes approved SQL queries.

The initial supported database engines are:

- PostgreSQL.
- Amazon Redshift.
- Microsoft SQL Server.
- Databricks SQL.

## 15.2 Adapter Architecture

Use a common execution interface with database-specific implementations.

Illustrative architecture:

```text
                Execution Service
                       |
                JDBC Interface
                       |
          +------------+------------+
          |            |            |
      PostgreSQL    Redshift    SQL Server
       Adapter      Adapter      Adapter
                       |
                 Databricks SQL
                    Adapter
```

Each adapter should implement the common execution contract.

## 15.3 Responsibilities

- Connection establishment.
- Connection verification.
- Authentication.
- Connection pooling.
- JDBC driver management.
- Read-only execution.
- Parameter binding.
- Query timeout.
- Result retrieval.
- Error normalization.
- Resource cleanup.

## 15.4 Execution Restrictions

The execution layer must:

- Accept only approved query versions.
- Verify approval before execution.
- Use the approved database connection.
- Enforce read-only database permissions.
- Apply configured timeouts.
- Restrict result sizes.
- Close resources safely.
- Record execution outcomes.

## 15.5 Result Normalization

Different database drivers may return data using different representations.

The execution layer should normalize results into a common application representation.

This allows the frontend and result-processing components to remain database-independent.

---

# 16. AUTHENTICATION AND AUTHORIZATION

## 16.1 Authentication

The application must support enterprise authentication requirements specified in the FSD.

These include:

- Single Sign-On.
- Multi-Factor Authentication.
- Secure session management.

The exact identity provider and integration mechanism remain implementation decisions unless already prescribed by the FSD.

## 16.2 Role-Based Access Control

RBAC must determine what each user is allowed to access.

Potential role categories include:

- Administrator.
- Database Administrator.
- Analyst.
- Business User.
- Read-Only User.

These are illustrative roles, not a finalized role matrix.

## 16.3 Authorization Scope

Authorization should be enforced at multiple levels:

- Application functionality.
- Database connections.
- Schemas.
- Tables.
- Columns.
- Data access restrictions where applicable.
- Query execution.

The application must not assume that all authenticated users can access every connected database.

## 16.4 Authorization Enforcement

The backend must independently verify authorization for every protected operation.

The frontend must not be treated as the security boundary.

---

# 17. APPLICATION DATA AND PERSISTENCE

The application database must store information required to manage the application independently of customer analytics databases.

Potential data domains include:

### User Management

- User records.
- Role assignments.
- Authentication references.
- Session metadata.

### Connection Management

- Database connection configurations.
- Database engine.
- Database version.
- Connection status.
- Credential references.

Secrets must be stored in an appropriate secure secrets-management mechanism.

### Metadata Management

- Database metadata.
- Schema versions.
- Extraction timestamps.
- Metadata synchronization status.

### Query Management

- User natural language requests.
- Query identifiers.
- Generated SQL versions.
- Query metadata.
- Validation outcomes.
- Query status.

### Approval Management

- Approval identifiers.
- User identity.
- Session identity.
- SQL hash.
- Query version.
- Parameter binding information.
- Database connection identity.
- Approval timestamp.
- Approval status.

### Execution History

- Execution identifiers.
- Query identifiers.
- Execution status.
- Execution duration.
- Error information.
- Result metadata.

### Feedback

- User feedback.
- Query correctness feedback.
- User-reported issues.
- Relevant feedback timestamps.

The final database schema must be designed using the FSD and actual workflow requirements.

---

# 18. AUDIT LOGGING AND MONITORING

Enterprise auditability is mandatory.

The application should record important events across the complete query lifecycle.

Potential events:

- User login.
- Authentication failure.
- Database connection selection.
- Metadata extraction.
- Metadata version creation.
- Natural language request.
- SQL generation.
- SQL regeneration.
- Validation success.
- Validation failure.
- Approval request.
- Approval granted.
- Approval rejected.
- Approval invalidated.
- Execution started.
- Execution completed.
- Execution failed.
- Query export.
- Saved query changes.
- Authorization failure.

Logs should contain sufficient information for traceability without unnecessarily exposing sensitive data.

Monitoring should consider:

- Request latency.
- SQL generation latency.
- Validation latency.
- Execution latency.
- Model errors.
- Database connectivity errors.
- Failed authentication.
- Failed authorization.
- Query failure rate.
- Resource utilization.

---

# 19. API DESIGN

The backend should expose well-defined API contracts.

The following are proposed API groups, not finalized endpoint names.

## 19.1 Authentication APIs

Potential operations:

- Login.
- Logout.
- Session retrieval.
- User profile.
- Role information.

## 19.2 Database Connection APIs

Potential operations:

- Create connection configuration.
- List authorized connections.
- Retrieve connection details.
- Test connection.
- Select connection.
- Update connection.
- Delete connection configuration.

## 19.3 Metadata APIs

Potential operations:

- Extract metadata.
- Retrieve schemas.
- Retrieve tables.
- Retrieve columns.
- Retrieve relationships.
- Retrieve metadata versions.
- Refresh metadata.

## 19.4 NL2SQL APIs

Potential operations:

- Submit natural language request.
- Classify intent.
- Resolve entities.
- Request clarification.
- Generate SQL.
- Retrieve generated SQL.
- Regenerate SQL.

## 19.5 Validation APIs

Potential operations:

- Validate SQL.
- Retrieve validation results.
- Retrieve validation warnings.
- Retrieve validation errors.

## 19.6 Approval APIs

Potential operations:

- Request approval.
- Approve query.
- Reject query.
- Retrieve approval status.

## 19.7 Execution APIs

Potential operations:

- Execute approved query.
- Retrieve execution status.
- Retrieve results.
- Export results.

## 19.8 Query History APIs

Potential operations:

- Retrieve query history.
- Retrieve query details.
- Save query.
- Retrieve saved queries.
- Delete saved query.
- Submit feedback.

API contracts must be agreed upon between the two developers before implementation of dependent modules.

---

# 20. PROPOSED TECHNOLOGY ARCHITECTURE

The exact technology stack must be finalized and recorded in a separate architecture decision record.

The following technologies are candidates for evaluation.

| Area | Candidate technology |
|---|---|
| Backend | Python |
| API framework | FastAPI |
| Data validation | Pydantic |
| ORM / persistence | SQLAlchemy |
| Application database | PostgreSQL |
| SQL parsing | SQLGlot |
| Database connectivity | JDBC drivers |
| SQL generation | LLM / SLM |
| Knowledge Graph | Graph database or graph abstraction |
| Frontend | To be finalized |
| Authentication | Enterprise SSO / OIDC integration |
| Testing | pytest |
| Version control | Git and GitHub |
| Deployment | Containerized, cloud-portable deployment |

These are proposed technologies, not all confirmed implementation choices.

## 20.1 Technology Selection Criteria

Every major technology decision should consider:

- Functional requirement coverage.
- Enterprise security.
- Scalability.
- Maintainability.
- Portability.
- Integration complexity.
- Licensing.
- Performance.
- Operational requirements.
- Developer familiarity.

Avoid unnecessary technology additions.

---

# 21. TWO-DEVELOPER COLLABORATION MODEL

The project is being developed by two developers using GitHub.

Work must be divided by component ownership while maintaining shared architectural standards.

## 21.1 Developer 1 — NL2SQL Intelligence and Metadata

Primary ownership:

1. Natural Language Understanding.
2. Intent classification.
3. Entity recognition.
4. Schema linking.
5. Metadata extraction.
6. Metadata versioning.
7. Business glossary integration.
8. Knowledge Graph design.
9. Knowledge Graph implementation.
10. Semantic retrieval.
11. Context construction.
12. Database dialect resolution.
13. SQL generation.
14. LLM/SLM integration.
15. SQL generation evaluation.

Primary responsibility:

Build the intelligence layer that understands the user's question, understands the database and generates grounded SQL.

## 21.2 Developer 2 — Backend, Security and Execution

Primary ownership:

1. FastAPI application structure.
2. Authentication integration.
3. RBAC.
4. Session management.
5. Database connection management.
6. Application database.
7. Query lifecycle management.
8. SQL validation service.
9. Read-only enforcement.
10. Approval workflow.
11. SQL hash and version binding.
12. JDBC execution architecture.
13. Execution result management.
14. Query history.
15. Audit logging.
16. Monitoring.

Primary responsibility:

Build the secure application infrastructure that validates, governs, approves and executes queries.

## 21.3 Shared Responsibilities

Both developers must collaborate on:

- Overall system architecture.
- Shared data contracts.
- API design.
- Security reviews.
- Integration.
- End-to-end testing.
- Acceptance testing.
- Performance evaluation.
- Documentation.
- Deployment.
- Final demonstration.

## 21.4 Ownership Rules

Component ownership does not mean exclusive access to the entire project.

Both developers must understand the overall architecture.

Each developer should own the implementation of their assigned modules while coordinating changes that affect shared interfaces.

Neither developer should independently modify another developer's core component without discussing the change.

## 21.5 Integration Dependencies

The following dependencies should be considered:

| Component | Depends on |
|---|---|
| NLU | Input contract and application context |
| Metadata extraction | Database connection abstraction |
| Knowledge Graph | Metadata and business glossary |
| Schema linking | NLU + metadata + Knowledge Graph |
| Context builder | NLU + metadata + graph results |
| SQL generation | Context builder + dialect resolver |
| SQL validation | SQL generation output + database dialect |
| Approval | Validated query + query version |
| JDBC execution | Approved execution payload |
| Result processing | JDBC execution |
| Audit | All relevant application services |

Both developers should agree on shared contracts early to avoid integration delays.

---

# 22. GITHUB COLLABORATION GUIDELINES

## 22.1 Repository Structure

Proposed repository structure:

```text
enterprise-nl2sql/
│
├── context.md
├── README.md
├── CONTRIBUTING.md
├── .gitignore
├── .env.example
│
├── docs/
│   ├── architecture/
│   │   ├── system-architecture.md
│   │   ├── workflow.md
│   │   ├── knowledge-graph.md
│   │   └── diagrams/
│   │
│   ├── specifications/
│   │   └── fsd-reference.md
│   │
│   ├── api/
│   │
│   └── decisions/
│       ├── ADR-001-technology-stack.md
│       ├── ADR-002-knowledge-graph.md
│       ├── ADR-003-sql-validation.md
│       └── ADR-004-model-selection.md
│
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── services/
│   │   ├── repositories/
│   │   ├── middleware/
│   │   └── main.py
│   │
│   ├── tests/
│   └── requirements.txt
│
├── frontend/
│
├── nl2sql/
│   ├── nlu/
│   ├── entity_recognition/
│   ├── schema_linking/
│   ├── context_builder/
│   └── generation/
│
├── metadata/
│   ├── extractors/
│   ├── models/
│   ├── registry/
│   └── versioning/
│
├── knowledge_graph/
│   ├── models/
│   ├── repositories/
│   ├── services/
│   └── retrieval/
│
├── validation/
│   ├── parser/
│   ├── rules/
│   ├── authorization/
│   └── validators/
│
├── execution/
│   ├── jdbc/
│   ├── adapters/
│   ├── connection_manager/
│   └── result_processor/
│
├── database/
│   ├── migrations/
│   └── schemas/
│
├── scripts/
│
└── tests/
    ├── integration/
    ├── security/
    └── acceptance/
```

This is a proposed logical structure. Directories should be introduced as implementation begins rather than creating unnecessary empty files.

## 22.2 Branching Strategy

Use the following branches:

- `main` — stable and reviewed code.
- `develop` — integration branch, if the team adopts a separate integration branch.
- `feature/<module-name>` — individual feature development.
- `fix/<issue-name>` — bug fixes.
- `docs/<document-name>` — documentation changes.

Examples:

```text
feature/metadata-extraction
feature/knowledge-graph
feature/nl2sql-generation
feature/sql-validation
feature/approval-workflow
feature/jdbc-execution
```

## 22.3 Pull Request Rules

Every significant feature should be merged through a pull request.

Before merging:

- Code must run.
- Relevant tests must pass.
- No secrets should be committed.
- API contracts must remain compatible.
- Documentation must be updated where necessary.
- Security-sensitive changes must be reviewed.
- The other developer must understand the changes.

## 22.4 Commit Messages

Use clear commit messages.

Examples:

```text
feat: implement database metadata extraction
feat: add knowledge graph relationship mapping
feat: implement schema linking
feat: add dialect resolver
feat: implement SQL validation service
feat: add explicit query approval workflow
feat: implement JDBC execution adapters

fix: prevent unauthorized table access
fix: invalidate approval on SQL modification

docs: update architecture documentation
test: add SQL validation test cases
```

## 22.5 Shared Development Rules

- Never commit `.env` files.
- Never commit passwords, API keys or database credentials.
- Maintain `.env.example`.
- Keep dependencies documented.
- Use consistent naming conventions.
- Avoid duplicate implementations.
- Write unit tests for individual modules.
- Write integration tests for connected modules.
- Keep API contracts version-controlled.
- Update `context.md` when major architectural decisions change.

---

# 23. TESTING STRATEGY

Testing must cover individual components and the entire end-to-end workflow.

## 23.1 Unit Testing

Test individual components independently.

Examples:

- Entity extraction.
- Intent classification.
- Schema linking.
- Metadata extraction.
- Knowledge Graph traversal.
- Dialect resolution.
- SQL parsing.
- SQL validation rules.
- SQL hash generation.
- Approval verification.
- Parameter binding.

## 23.2 Integration Testing

Test interactions between components.

Examples:

- NLU + metadata.
- Schema linking + Knowledge Graph.
- Context builder + SQL generator.
- SQL generator + validator.
- Validator + approval.
- Approval + JDBC execution.
- Execution + result processor.

## 23.3 Security Testing

Test:

- Unauthorized database access.
- Unauthorized table access.
- Unauthorized column access.
- SQL injection attempts.
- Multiple statement injection.
- Destructive SQL attempts.
- Approval bypass attempts.
- SQL modification after approval.
- Parameter modification after approval.
- Connection modification after approval.
- Expired sessions.
- RBAC enforcement.
- Read-only execution restrictions.

## 23.4 Acceptance Testing

The project must be evaluated against the 73 acceptance tests defined in the governing FSD.

The exact AT identifiers and conditions must be preserved.

Do not consider a feature complete merely because its happy path works.

## 23.5 NL2SQL Evaluation

Model evaluation should include:

- Simple SELECT queries.
- Filtering.
- Aggregation.
- GROUP BY.
- ORDER BY.
- JOIN operations.
- Multiple JOIN operations.
- Nested queries.
- CTEs.
- Window functions.
- Date calculations.
- Ambiguous questions.
- Missing schema mappings.
- Unsupported operations.
- Dialect-specific syntax.
- Authorization-constrained queries.

Evaluation should measure more than whether generated SQL parses.

Consider:

- Execution accuracy.
- Result equivalence.
- Schema-linking accuracy.
- Semantic correctness.
- Syntax validity.
- Security compliance.
- Clarification accuracy.
- Latency.

---

# 24. ERROR HANDLING

The application must provide structured and understandable errors.

Potential error categories:

| Error category | Example |
|---|---|
| Authentication | Invalid session |
| Authorization | User cannot access selected table |
| Connection | Database unavailable |
| Metadata | Metadata unavailable or outdated |
| NLU | Unable to interpret request |
| Ambiguity | Multiple possible metric definitions |
| Schema linking | No verified mapping found |
| Generation | Model generation failure |
| Validation | Invalid or prohibited SQL |
| Approval | Approval missing or expired |
| Execution | Database execution failure |
| Result processing | Result conversion failure |

Errors must not expose credentials, internal secrets, sensitive infrastructure details or unrestricted database information.

---

# 25. PERFORMANCE AND SCALABILITY

The system must be designed to support enterprise usage.

Consider:

- Concurrent authenticated users.
- Concurrent query-generation requests.
- Database connection pooling.
- Metadata caching.
- Knowledge Graph retrieval performance.
- LLM inference latency.
- SQL validation overhead.
- Query execution timeouts.
- Large result sets.
- Pagination.
- Background metadata refresh.
- Resource utilization.

Performance optimizations must not bypass security or validation.

Caching must account for user permissions, database identity and metadata versioning.

---

# 26. IMPLEMENTATION PHASES

The following is a proposed development sequence.

## Phase 1 — Project Foundation

- Establish GitHub repository.
- Create shared context documentation.
- Finalize architecture.
- Finalize technology stack.
- Establish coding conventions.
- Define shared interfaces.
- Establish development environments.

## Phase 2 — Database Connectivity and Metadata

- Implement connection management.
- Implement database engine identification.
- Implement metadata extraction.
- Implement schema representation.
- Implement metadata versioning.
- Validate support for the four target database engines.

## Phase 3 — Semantic Understanding and Knowledge Graph

- Implement intent classification.
- Implement entity recognition.
- Implement schema linking.
- Define Knowledge Graph ontology.
- Implement graph storage.
- Implement relationship retrieval.
- Integrate business glossary.
- Implement ambiguity detection.

## Phase 4 — SQL Generation

- Implement dialect resolution.
- Evaluate LLM/SLM candidates.
- Implement generation interface.
- Implement structured prompt construction.
- Generate SQL from verified context.
- Implement generation output contracts.

## Phase 5 — SQL Validation

- Implement dialect-aware SQL parsing.
- Implement read-only restrictions.
- Implement identifier validation.
- Implement authorization checks.
- Implement parameter validation.
- Implement resource restrictions.
- Implement validation reporting.

## Phase 6 — Approval and Execution

- Implement query versioning.
- Implement SQL hash calculation.
- Implement approval records.
- Implement approval verification.
- Implement approval invalidation.
- Implement JDBC adapters.
- Implement secure read-only execution.
- Implement result processing.

## Phase 7 — Enterprise Application Features

- Authentication.
- SSO/MFA integration.
- RBAC.
- Query history.
- Saved queries.
- Feedback.
- Export.
- Visualization.
- Audit logging.
- Monitoring.

## Phase 8 — Integration and Testing

- Integrate all modules.
- Execute end-to-end tests.
- Run security tests.
- Run acceptance tests.
- Evaluate model performance.
- Test all supported database engines.
- Fix integration issues.

## Phase 9 — Deployment and Demonstration

- Containerize application components where appropriate.
- Configure environment-specific settings.
- Deploy to the selected target environment.
- Verify connectivity and permissions.
- Run acceptance scenarios.
- Prepare demonstration workflows.
- Complete technical documentation.

The actual schedule and phase boundaries should be established by the two developers.

---

# 27. ARCHITECTURAL DECISIONS STILL TO BE FINALIZED

The following decisions must be explicitly discussed and documented before they become permanent implementation assumptions.

| Decision | Current status |
|---|---|
| Backend framework | FastAPI is a candidate |
| Frontend framework | Pending |
| Application database | PostgreSQL is a candidate |
| SQL parsing library | SQLGlot is a candidate |
| LLM/SLM model | Pending evaluation |
| Model hosting/inference | Pending |
| Knowledge Graph storage | Pending |
| Knowledge Graph ontology | Pending design |
| Embedding model | Pending evaluation |
| Vector retrieval | Need-based; pending |
| Business glossary storage | Pending design |
| Enterprise identity provider | Pending |
| JDBC driver strategy | Pending implementation design |
| Deployment platform | Must support portability |
| API contracts | Pending finalization |
| Final RBAC matrix | Pending FSD mapping |

## 27.1 Architecture Decision Records

Every major decision should be documented in an ADR.

Suggested format:

```text
# ADR-XXX: Decision Title

## Status
Proposed / Accepted / Rejected / Superseded

## Context
What problem are we solving?

## Options Considered
What alternatives were evaluated?

## Decision
What was selected?

## Rationale
Why was it selected?

## Consequences
What are the benefits and limitations?

## References
Relevant FSD requirements and technical documentation.
```

Do not silently change an accepted decision.

If a decision needs to change, create or update the relevant ADR and communicate the change to both developers.

---

# 28. IMPORTANT DEVELOPMENT RULES FOR AI CODING ASSISTANTS

Any AI coding assistant working on this repository must follow these rules.

## 28.1 Understand Before Implementing

Before modifying code:

1. Read this `context.md`.
2. Read the relevant architecture documentation.
3. Read the relevant FSD requirements.
4. Inspect the existing repository structure.
5. Understand existing interfaces.
6. Identify dependencies.
7. Explain the proposed implementation when architectural changes are involved.

Do not assume that a feature does not exist simply because it is not immediately visible.

## 28.2 Preserve Existing Architecture

Do not:

- Replace existing components unnecessarily.
- Introduce a completely different architecture without approval.
- Create duplicate services.
- Hardcode database schemas.
- Hardcode database-specific behavior across unrelated modules.
- Bypass the validation layer.
- Bypass explicit approval.
- Execute generated SQL directly.
- Treat LLM output as trusted.
- Introduce unnecessary frameworks or dependencies.

## 28.3 Code Quality

Generated code should be:

- Modular.
- Readable.
- Maintainable.
- Testable.
- Properly typed.
- Secure.
- Documented where necessary.
- Consistent with existing conventions.

Use Pydantic or an equivalent explicitly defined contract for structured application inputs and outputs where appropriate.

Do not create inconsistent request and response formats across modules.

## 28.4 No Fabricated Implementations

AI assistants must not:

- Claim an API integration works without testing it.
- Invent database schemas.
- Invent successful execution results.
- Claim security validation is complete without tests.
- Claim a database connection exists without verifying it.
- Assume a package or driver is installed.
- Invent FSD requirement identifiers.
- Replace unresolved decisions with unannounced assumptions.

When information is missing, explicitly state what is missing.

## 28.5 Before Completing a Task

For each implementation task:

1. Explain what was implemented.
2. Identify files created or modified.
3. Explain relevant design decisions.
4. List tests performed.
5. Report test results accurately.
6. Identify remaining limitations.
7. Mention any integration changes required from the other developer.

---

# 29. DEFINITION OF DONE

A feature should not be considered complete simply because code has been written.

A feature is complete when:

- Its intended functionality is implemented.
- It follows the agreed architecture.
- Its interfaces are documented.
- Relevant tests exist.
- Tests pass.
- Security implications are considered.
- Error handling is implemented.
- Relevant documentation is updated.
- Integration requirements are communicated.
- The corresponding GitHub pull request is reviewed and merged.

For security-critical components, successful tests must include negative and failure scenarios, not just successful execution.

---

# 30. NON-NEGOTIABLE PROJECT CONSTRAINTS

The following requirements must remain central throughout development.

1. The FSD v0.6 dated 09 December 2026 is the governing specification.

2. The initial traceability baseline is 77 FR, 39 BR and 73 AT.

3. The application must support authenticated multi-user access.

4. RBAC must be enforced on the backend.

5. SQL generation must be grounded in actual database metadata.

6. The system must support PostgreSQL, Amazon Redshift, Microsoft SQL Server and Databricks SQL.

7. Database dialect resolution must be based on the selected database connection and its capabilities.

8. The Knowledge Graph must improve semantic understanding and relationship discovery.

9. The Knowledge Graph must complement, not replace, verified database metadata.

10. Ambiguous requests must be clarified when ambiguity materially affects query correctness.

11. SQL generation and SQL validation must be separate responsibilities.

12. Generated SQL must undergo independent validation.

13. Read-only restrictions must be enforced through both application controls and database permissions.

14. SQL preview must be provided before execution.

15. Explicit and fresh human approval is mandatory.

16. Approval must be bound to the exact SQL hash/version, parameters, user/session and JDBC connection.

17. Any material change to the approved execution payload must invalidate the previous approval.

18. Only appropriately authorized and approved queries may reach the execution layer.

19. Customer analytics databases must remain separate from the application database.

20. Auditability and traceability must be maintained throughout the workflow.

21. The architecture must remain portable across on-premises, AWS, Azure and GCP environments.

22. Security must never be sacrificed for convenience, speed or model performance.

---

# 31. CURRENT PROJECT STATUS

**Project stage:** Architecture definition and development planning.

The following items have been established as project context:

- Enterprise NL2SQL objective.
- FSD v0.6 as governing specification.
- Multi-user and RBAC requirements.
- Four target database engines.
- Metadata-grounded SQL generation.
- SQL preview and independent validation.
- Mandatory explicit approval.
- JDBC-based execution.
- Application database separation.
- Knowledge Graph as an additional semantic layer.
- Two-developer GitHub collaboration.

The following areas still require implementation planning or explicit technical decisions:

- Final technology stack.
- Repository implementation structure.
- Detailed component interfaces.
- Knowledge Graph ontology and storage.
- SLM/LLM selection and evaluation.
- NLU and schema-linking implementation.
- SQL validation rule catalogue.
- Approval data model.
- JDBC adapter implementation.
- Frontend architecture.
- Detailed FSD-to-module traceability.
- Deployment architecture.
- Testing and acceptance evidence.

Do not interpret the presence of an item in this document as proof that the functionality has already been implemented.

Update this section as development progresses.

---

# 32. FINAL PROJECT DIRECTION

The objective is to build a complete enterprise NL2SQL platform, not merely a proof of concept that translates a question into a SQL statement.

The final system should demonstrate that a natural language request can be transformed into a database-aware, semantically grounded, independently validated and explicitly approved SQL query, which is then securely executed against an authorized enterprise database.

The Knowledge Graph should enhance the system's understanding of business terminology and relationships.

The metadata layer should provide the factual foundation.

The NLU layer should understand the user's intent.

The generation layer should produce dialect-correct SQL.

The validation layer should enforce correctness and security.

The approval layer should ensure explicit user authorization.

The JDBC execution layer should perform controlled database operations.

The audit layer should make the entire process traceable.

All these components must work together as one coherent enterprise application.

**The guiding principle for both developers:**

Build a secure, modular, metadata-grounded and explainable NL2SQL platform in which the LLM assists with understanding and generation, but deterministic application logic, verified metadata, authorization controls and explicit human approval govern what can actually be executed.

---

**END OF MASTER PROJECT CONTEXT**
