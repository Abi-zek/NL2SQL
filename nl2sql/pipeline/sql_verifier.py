"""Deterministic SQLGlot verification for generation-time grounding & self-correction.

Note: This is generation-side syntactic and schema-grounding verification to power
Person 2's SQL correction loop. Per context.md Section 9, backend security/RBAC
validation before execution remains independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from nl2sql.contracts.pipeline import SQLParameter, ValidationIssue, ValidationSeverity
from nl2sql.contracts.upstream import Dialect, MetadataCatalog

_SQLGLOT_DIALECT: dict[Dialect, str] = {
    Dialect.POSTGRESQL: "postgres",
    Dialect.REDSHIFT: "redshift",
    Dialect.TSQL: "tsql",
    Dialect.DATABRICKS: "databricks",
}

_FORBIDDEN_EXPRESSIONS = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Merge,
    exp.Command,
)


@dataclass
class SQLVerificationResult:
    """Result of deterministic SQLGlot verification."""

    is_valid: bool
    is_read_only: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    referenced_tables: list[str] = field(default_factory=list)
    referenced_columns: list[str] = field(default_factory=list)


class SQLGlotVerifier:
    """Parses generated SQL with SQLGlot and verifies read-only and schema grounding."""

    def verify(
        self,
        sql: str,
        catalog: MetadataCatalog,
        parameters: list[SQLParameter] | None = None,
    ) -> SQLVerificationResult:
        """Verify syntax, single-statement read-only semantics, tables, columns, and parameters."""
        if catalog.dialect not in _SQLGLOT_DIALECT:
            return SQLVerificationResult(
                is_valid=False,
                is_read_only=False,
                issues=[
                    ValidationIssue(
                        code="UNSUPPORTED_DIALECT",
                        severity=ValidationSeverity.ERROR,
                        message=f"Unsupported SQL dialect: '{catalog.dialect}'.",
                    )
                ],
            )
        dialect_name = _SQLGLOT_DIALECT[catalog.dialect]
        stripped = sql.strip()
        if not stripped:
            return SQLVerificationResult(
                is_valid=False,
                is_read_only=False,
                issues=[
                    ValidationIssue(
                        code="EMPTY_SQL",
                        severity=ValidationSeverity.ERROR,
                        message="Generated SQL is empty.",
                    )
                ],
            )

        try:
            expressions = sqlglot.parse(stripped, read=dialect_name)
        except ParseError as exc:
            return SQLVerificationResult(
                is_valid=False,
                is_read_only=False,
                issues=[
                    ValidationIssue(
                        code="SYNTAX_ERROR",
                        severity=ValidationSeverity.ERROR,
                        message=f"SQLGlot failed to parse {catalog.dialect.value} SQL: {exc}",
                    )
                ],
            )

        expressions = [e for e in expressions if e is not None]
        if len(expressions) != 1:
            return SQLVerificationResult(
                is_valid=False,
                is_read_only=False,
                issues=[
                    ValidationIssue(
                        code="MULTI_STATEMENT",
                        severity=ValidationSeverity.ERROR,
                        message=f"Expected exactly 1 SQL statement, found {len(expressions)}.",
                    )
                ],
            )

        tree = expressions[0]
        issues: list[ValidationIssue] = []

        # 1. Read-only AST enforcement
        is_allowed_root = isinstance(tree, (exp.Select, exp.Union, exp.Subquery))
        forbidden_nodes = [
            type(node).__name__ for node in tree.walk() if isinstance(node, _FORBIDDEN_EXPRESSIONS)
        ]
        if tree.find(exp.Into) is not None:
            forbidden_nodes.append("Into")
        is_read_only = is_allowed_root and not forbidden_nodes
        if not is_read_only:
            issues.append(
                ValidationIssue(
                    code="NON_READ_ONLY",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "Only single read-only SELECT/WITH queries are allowed. "
                        f"Found root={type(tree).__name__}, forbidden={forbidden_nodes}."
                    ),
                )
            )

        # 2. Collect CTEs and verify every real table against MetadataCatalog
        cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
        table_lookup = catalog.table_lookup()
        col_map = catalog.column_names_by_table()

        alias_to_table_key: dict[str, str] = {}
        resolved_table_keys: list[str] = []
        referenced_tables: list[str] = []

        for tbl in tree.find_all(exp.Table):
            raw_table = tbl.name
            if not raw_table:
                continue
            raw_schema = tbl.db
            bare_lower = raw_table.lower()

            # CTE references look like bare Table nodes without a schema qualifier.
            if not raw_schema and bare_lower in cte_names:
                alias = tbl.alias_or_name.lower()
                if alias:
                    alias_to_table_key[alias] = f"__cte__:{bare_lower}"
                continue

            candidate_key = f"{raw_schema.lower()}.{bare_lower}" if raw_schema else bare_lower
            matched = table_lookup.get(candidate_key)
            if matched is None:
                issues.append(
                    ValidationIssue(
                        code="UNKNOWN_TABLE",
                        severity=ValidationSeverity.ERROR,
                        message=f"Table '{tbl.sql(dialect=dialect_name)}' does not exist in verified metadata.",
                        details={"table": tbl.sql(dialect=dialect_name)},
                    )
                )
                continue

            canonical_key = matched.qualified_name.lower()
            if canonical_key not in resolved_table_keys:
                resolved_table_keys.append(canonical_key)
                referenced_tables.append(matched.qualified_name)

            if tbl.alias:
                alias_to_table_key[tbl.alias.lower()] = canonical_key
            alias_to_table_key[bare_lower] = canonical_key
            alias_to_table_key[canonical_key] = canonical_key

        # Register derived table / subquery aliases so `sub.col` does not raise UNKNOWN_QUALIFIER.
        for sub in tree.find_all(exp.Subquery):
            if sub.alias:
                alias_to_table_key.setdefault(sub.alias.lower(), f"__subquery__:{sub.alias.lower()}")

        # 3. Verify columns against resolved tables (skipping CTE columns & SELECT aliases)
        select_aliases = {
            alias.alias.lower()
            for alias in tree.find_all(exp.Alias)
            if alias.alias
        }
        referenced_columns: list[str] = []
        union_columns: set[str] = set()
        for key in resolved_table_keys:
            union_columns.update(col_map.get(key, set()))

        for col in tree.find_all(exp.Column):
            col_name = col.name
            if not col_name or col_name == "*":
                continue
            col_lower = col_name.lower()
            qualifier = col.table.lower() if col.table else ""

            if qualifier:
                target_key = alias_to_table_key.get(qualifier)
                if target_key is None:
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_QUALIFIER",
                            severity=ValidationSeverity.ERROR,
                            message=f"Column '{col.sql(dialect=dialect_name)}' references unknown table/alias '{qualifier}'.",
                        )
                    )
                    continue
                if target_key.startswith(("__cte__:", "__subquery__:")):
                    continue
                allowed_cols = col_map.get(target_key, set())
                if col_lower not in allowed_cols:
                    valid_cols_str = ", ".join(sorted(allowed_cols))
                    alt_tables = [
                        tkey
                        for tkey in resolved_table_keys
                        if tkey != target_key and col_lower in col_map.get(tkey, set())
                    ]
                    hint = (
                        f" Hint: column '{col_name}' exists on {', '.join(alt_tables)}."
                        if alt_tables
                        else ""
                    )
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_COLUMN",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Column '{col_name}' does not exist on table '{target_key}'. "
                                f"Valid columns on '{target_key}': {valid_cols_str}.{hint}"
                            ),
                        )
                    )
                else:
                    qualified_col = f"{target_key}.{col_lower}"
                    if qualified_col not in referenced_columns:
                        referenced_columns.append(qualified_col)
            else:
                if col_lower in select_aliases:
                    continue
                if resolved_table_keys and col_lower not in union_columns:
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_COLUMN",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Unqualified column '{col_name}' does not exist on any referenced "
                                f"table ({', '.join(referenced_tables)})."
                            ),
                        )
                    )
                elif col_lower not in referenced_columns:
                    referenced_columns.append(col_lower)

        # 3b. Detect ambiguous unqualified columns within any SELECT joining 2+ real tables
        for select_node in tree.find_all(exp.Select):
            direct_tables: list[str] = []
            from_clause = select_node.args.get("from_")
            joins = select_node.args.get("joins") or []
            for clause in [from_clause, *joins]:
                if clause is None or not hasattr(clause, "this"):
                    continue
                target = clause.this
                if isinstance(target, exp.Table) and target.name:
                    raw_schema = target.db
                    bare_lower = target.name.lower()
                    if not raw_schema and bare_lower in cte_names:
                        continue
                    candidate_key = f"{raw_schema.lower()}.{bare_lower}" if raw_schema else bare_lower
                    matched = table_lookup.get(candidate_key)
                    if matched is not None:
                        ckey = matched.qualified_name.lower()
                        if ckey not in direct_tables:
                            direct_tables.append(ckey)

            if len(direct_tables) < 2:
                continue

            owners_by_col: dict[str, list[str]] = {}
            for tkey in direct_tables:
                for cname in col_map.get(tkey, set()):
                    owners_by_col.setdefault(cname, []).append(tkey)

            for col in self._direct_select_columns(select_node):
                if col.table or not col.name or col.name == "*":
                    continue
                col_lower = col.name.lower()
                if col_lower in select_aliases:
                    continue
                owners = owners_by_col.get(col_lower, [])
                if len(owners) > 1:
                    issues.append(
                        ValidationIssue(
                            code="AMBIGUOUS_COLUMN",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Unqualified column '{col.name}' is ambiguous across joined tables "
                                f"({', '.join(owners)}); qualify it with a table alias."
                            ),
                            details={"column": col.name, "tables": owners},
                        )
                    )

        # 3c. Reject tautological join predicates (e.g. a.id = a.id)
        for join_node in tree.find_all(exp.Join):
            on_expr = join_node.args.get("on")
            if on_expr is not None:
                for eq in on_expr.find_all(exp.EQ):
                    if (
                        isinstance(eq.left, exp.Column)
                        and isinstance(eq.right, exp.Column)
                        and eq.left.sql(dialect=dialect_name).lower()
                        == eq.right.sql(dialect=dialect_name).lower()
                    ):
                        issues.append(
                            ValidationIssue(
                                code="TAUTOLOGICAL_JOIN",
                                severity=ValidationSeverity.ERROR,
                                message=(
                                    f"Tautological JOIN predicate '{eq.sql(dialect=dialect_name)}' "
                                    "compares a column to itself."
                                ),
                            )
                        )

        # 4. Verify parameter placeholders match declared SQLParameters cleanly
        sql_placeholders = {
            ph.name.lstrip(":$@")
            for ph in tree.find_all(exp.Placeholder)
            if ph.name
        }
        param_names = [p.name.lstrip(":$@") for p in (parameters or [])]
        seen_names: set[str] = set()
        dup_names: list[str] = []
        for pname in param_names:
            if not pname:
                issues.append(
                    ValidationIssue(
                        code="INVALID_PARAMETER_NAME",
                        severity=ValidationSeverity.ERROR,
                        message="Parameter name must not be empty.",
                    )
                )
            elif pname in seen_names and pname not in dup_names:
                dup_names.append(pname)
            seen_names.add(pname)
        if dup_names:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_PARAMETER_NAME",
                    severity=ValidationSeverity.ERROR,
                    message=f"Duplicate parameter names declared: {', '.join(sorted(dup_names))}.",
                )
            )

        declared_params = seen_names
        missing_params = sorted(sql_placeholders - declared_params)
        if missing_params:
            issues.append(
                ValidationIssue(
                    code="MISSING_PARAMETER_BINDING",
                    severity=ValidationSeverity.ERROR,
                    message=f"SQL contains placeholders without declared values: {', '.join(missing_params)}.",
                )
            )
        unused_params = sorted(declared_params - sql_placeholders)
        if unused_params:
            issues.append(
                ValidationIssue(
                    code="UNUSED_PARAMETER_BINDING",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Declared parameters not referenced as :param_name in SQL: {', '.join(unused_params)}. "
                        "Replace inline literal values in SQL with :param_name placeholders."
                    ),
                )
            )

        # Reject inline string filter literals inside WHERE / HAVING comparisons.
        _PREDICATE_PARENTS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike, exp.In)
        unparameterized_literals: list[str] = []
        for clause in [*tree.find_all(exp.Where), *tree.find_all(exp.Having)]:
            for lit in clause.find_all(exp.Literal):
                if lit.is_string and isinstance(lit.parent, _PREDICATE_PARENTS):
                    val = str(lit.this)
                    if val not in unparameterized_literals:
                        unparameterized_literals.append(val)
        if unparameterized_literals:
            issues.append(
                ValidationIssue(
                    code="UNPARAMETERIZED_LITERAL",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "Inline string filter literals must use named :param_name placeholders "
                        f"and entries in `parameters`: {', '.join(repr(v) for v in unparameterized_literals)}."
                    ),
                )
            )

        # 4b. Validate declared parameter values against their declared data_type
        for p in parameters or []:
            dtype = (p.data_type or "text").strip().lower()
            val = p.value
            if val is None:
                continue
            if dtype == "date":
                try:
                    date.fromisoformat(str(val).strip())
                except ValueError:
                    issues.append(
                        ValidationIssue(
                            code="INVALID_PARAMETER_VALUE",
                            severity=ValidationSeverity.ERROR,
                            message=f"Parameter '{p.name}' has data_type='date' but invalid ISO date value {val!r}.",
                        )
                    )
            elif dtype in {"timestamp", "timestamptz"}:
                try:
                    datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
                except ValueError:
                    issues.append(
                        ValidationIssue(
                            code="INVALID_PARAMETER_VALUE",
                            severity=ValidationSeverity.ERROR,
                            message=f"Parameter '{p.name}' has data_type='{dtype}' but invalid timestamp value {val!r}.",
                        )
                    )
            elif dtype in {"int", "integer", "int4", "bigint", "int8", "long"}:
                if isinstance(val, bool):
                    issues.append(
                        ValidationIssue(
                            code="INVALID_PARAMETER_VALUE",
                            severity=ValidationSeverity.ERROR,
                            message=f"Parameter '{p.name}' has data_type='{dtype}' but boolean value {val!r}.",
                        )
                    )
                else:
                    try:
                        int(str(val).strip())
                    except ValueError:
                        issues.append(
                            ValidationIssue(
                                code="INVALID_PARAMETER_VALUE",
                                severity=ValidationSeverity.ERROR,
                                message=f"Parameter '{p.name}' has data_type='{dtype}' but non-integer value {val!r}.",
                            )
                        )
            elif dtype in {"numeric", "decimal", "float", "double", "real"}:
                try:
                    Decimal(str(val).strip())
                except InvalidOperation:
                    issues.append(
                        ValidationIssue(
                            code="INVALID_PARAMETER_VALUE",
                            severity=ValidationSeverity.ERROR,
                            message=f"Parameter '{p.name}' has data_type='{dtype}' but non-numeric value {val!r}.",
                        )
                    )
            elif dtype in {"boolean", "bool"}:
                if not isinstance(val, bool) and str(val).strip().lower() not in {"true", "false", "1", "0"}:
                    issues.append(
                        ValidationIssue(
                            code="INVALID_PARAMETER_VALUE",
                            severity=ValidationSeverity.ERROR,
                            message=f"Parameter '{p.name}' has data_type='{dtype}' but invalid boolean value {val!r}.",
                        )
                    )

        has_errors = any(i.severity == ValidationSeverity.ERROR for i in issues)
        return SQLVerificationResult(
            is_valid=not has_errors,
            is_read_only=is_read_only,
            issues=issues,
            referenced_tables=referenced_tables,
            referenced_columns=referenced_columns,
        )

    @staticmethod
    def _direct_select_columns(select_node: exp.Select) -> list[exp.Column]:
        """Return Column nodes owned directly by select_node without descending into nested SELECTs."""
        columns: list[exp.Column] = []
        stack: list[exp.Expression] = list(select_node.iter_expressions())
        while stack:
            node = stack.pop()
            if isinstance(node, (exp.Select, exp.Subquery, exp.CTE)):
                continue
            if isinstance(node, exp.Column):
                columns.append(node)
            stack.extend(node.iter_expressions())
        return columns
