"""Independent execution-time SQL policy validator (separate from LLM generation checks)."""

from __future__ import annotations

from dataclasses import dataclass, field
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from nl2sql.contracts.pipeline import SQLParameter, ValidationIssue, ValidationSeverity
from nl2sql.contracts.upstream import Dialect, MetadataCatalog
from nl2sql.pipeline.sql_verifier import SQLGlotVerifier
from nl2sql.security.rbac import RBACPolicyEngine, UserContext

_SQLGLOT_DIALECT: dict[Dialect, str] = {
    Dialect.POSTGRESQL: "postgres",
    Dialect.REDSHIFT: "redshift",
    Dialect.TSQL: "tsql",
    Dialect.DATABRICKS: "databricks",
}

_DANGEROUS_FUNCTIONS = {
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "pg_sleep",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "dblink",
    "dblink_exec",
    "lo_import",
    "lo_export",
    "copy_to",
    "xp_cmdshell",
    "openrowset",
    "opendatasource",
}


@dataclass
class ExecutionValidationResult:
    """Outcome of independent execution-time validation."""

    is_allowed: bool
    is_read_only: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    referenced_tables: list[str] = field(default_factory=list)
    referenced_columns: list[str] = field(default_factory=list)
    effective_max_rows: int = 1000
    has_limit: bool = False


class ExecutionPolicyValidator:
    """Enforces independent AST, RBAC, function denylist, complexity, and row-limit policies."""

    def __init__(
        self,
        *,
        rbac_engine: RBACPolicyEngine | None = None,
        max_joins: int = 6,
        max_subquery_depth: int = 3,
        max_rows: int = 1000,
        require_limit: bool = True,
    ) -> None:
        self._base_verifier = SQLGlotVerifier()
        self._rbac = rbac_engine
        self._max_joins = max_joins
        self._max_subquery_depth = max_subquery_depth
        self._max_rows = max_rows
        self._require_limit = require_limit

    def validate(
        self,
        sql: str,
        catalog: MetadataCatalog,
        parameters: list[SQLParameter] | None = None,
        *,
        user: UserContext | None = None,
    ) -> ExecutionValidationResult:
        """Independently verify SQL before preview, approval, or database execution."""
        base = self._base_verifier.verify(sql, catalog, parameters)
        issues = list(base.issues)

        effective_max = (
            self._rbac.max_rows_for(user, self._max_rows)
            if (self._rbac is not None and user is not None)
            else self._max_rows
        )
        has_limit = False

        if catalog.dialect not in _SQLGLOT_DIALECT:
            return ExecutionValidationResult(
                is_allowed=False,
                is_read_only=False,
                issues=issues,
                referenced_tables=base.referenced_tables,
                referenced_columns=base.referenced_columns,
                effective_max_rows=effective_max,
                has_limit=False,
            )

        dialect_name = _SQLGLOT_DIALECT[catalog.dialect]

        try:
            expressions = [e for e in sqlglot.parse(sql.strip(), read=dialect_name) if e is not None]
        except ParseError:
            expressions = []

        if len(expressions) == 1:
            tree = expressions[0]

            # 0. Explicit system schema denylist
            for tbl in tree.find_all(exp.Table):
                schema_low = (tbl.db or "").lower()
                if schema_low in {"pg_catalog", "information_schema", "pg_toast", "sys"}:
                    issues.append(
                        ValidationIssue(
                            code="SYSTEM_SCHEMA_ACCESS",
                            severity=ValidationSeverity.ERROR,
                            message=f"Access to system schema '{schema_low}' is prohibited.",
                        )
                    )

            # 1. Dangerous function denylist
            found_dangerous: list[str] = []
            for fn in tree.find_all(exp.Func):
                fn_name = (fn.sql_name() or "").lower()
                if fn_name in _DANGEROUS_FUNCTIONS and fn_name not in found_dangerous:
                    found_dangerous.append(fn_name)
            for anon in tree.find_all(exp.Anonymous):
                fn_name = (anon.name or "").lower()
                if fn_name in _DANGEROUS_FUNCTIONS and fn_name not in found_dangerous:
                    found_dangerous.append(fn_name)
            if found_dangerous:
                issues.append(
                    ValidationIssue(
                        code="FORBIDDEN_FUNCTION",
                        severity=ValidationSeverity.ERROR,
                        message=f"Query invokes disallowed database function(s): {', '.join(sorted(found_dangerous))}.",
                    )
                )

            # 2. Complexity guardrails (join count & subquery nesting depth)
            join_count = len(list(tree.find_all(exp.Join)))
            if join_count > self._max_joins:
                issues.append(
                    ValidationIssue(
                        code="MAX_JOINS_EXCEEDED",
                        severity=ValidationSeverity.ERROR,
                        message=f"Query uses {join_count} JOINs, exceeding limit of {self._max_joins}.",
                    )
                )

            sub_depth = self._max_nesting_depth(tree)
            if sub_depth > self._max_subquery_depth:
                issues.append(
                    ValidationIssue(
                        code="MAX_SUBQUERY_DEPTH_EXCEEDED",
                        severity=ValidationSeverity.ERROR,
                        message=f"Subquery nesting depth ({sub_depth}) exceeds limit of {self._max_subquery_depth}.",
                    )
                )

            # 3. Row-limit policy
            limit_node = tree.args.get("limit")
            if limit_node is not None:
                has_limit = True
                try:
                    lit = limit_node.expression
                    if isinstance(lit, exp.Literal) and lit.is_number:
                        limit_val = int(str(lit.this))
                        if limit_val > effective_max:
                            issues.append(
                                ValidationIssue(
                                    code="LIMIT_EXCEEDED",
                                    severity=ValidationSeverity.ERROR,
                                    message=f"LIMIT {limit_val} exceeds authorized maximum of {effective_max} rows.",
                                )
                            )
                except ValueError:
                    pass
            elif self._require_limit:
                issues.append(
                    ValidationIssue(
                        code="MISSING_LIMIT",
                        severity=ValidationSeverity.WARNING,
                        message=f"Query has no explicit LIMIT; execution will enforce max_rows={effective_max}.",
                    )
                )

        # 4. RBAC authorization over connection, tables, and columns
        if self._rbac is not None and user is not None:
            conn_decision = self._rbac.can_access_connection(user, catalog.connection_id)
            if not conn_decision.allowed:
                issues.append(
                    ValidationIssue(
                        code="RBAC_CONNECTION_DENIED",
                        severity=ValidationSeverity.ERROR,
                        message=conn_decision.reason,
                    )
                )
            obj_decision = self._rbac.check_sql_objects(
                user, base.referenced_tables, base.referenced_columns
            )
            if not obj_decision.allowed:
                issues.append(
                    ValidationIssue(
                        code="RBAC_OBJECT_DENIED",
                        severity=ValidationSeverity.ERROR,
                        message=obj_decision.reason,
                        details={"denied_objects": obj_decision.denied_objects},
                    )
                )

        has_errors = any(i.severity == ValidationSeverity.ERROR for i in issues)
        return ExecutionValidationResult(
            is_allowed=not has_errors,
            is_read_only=base.is_read_only,
            issues=issues,
            referenced_tables=base.referenced_tables,
            referenced_columns=base.referenced_columns,
            effective_max_rows=effective_max,
            has_limit=has_limit,
        )

    @staticmethod
    def _max_nesting_depth(node: exp.Expression, current: int = 0) -> int:
        best = current
        for child in node.iter_expressions():
            next_depth = current + 1 if isinstance(child, (exp.Select, exp.Subquery)) else current
            best = max(best, ExecutionPolicyValidator._max_nesting_depth(child, next_depth))
        return best
