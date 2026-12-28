"""Deterministic SQLGlot verification for generation-time grounding & self-correction.

Note: This is generation-side syntactic and schema-grounding verification to power
Person 2's SQL correction loop. Per context.md Section 9, backend security/RBAC
validation before execution remains independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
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
        dialect_name = _SQLGLOT_DIALECT.get(catalog.dialect, "postgres")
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

                select_node = col.find_ancestor(exp.Select)
                if select_node is None:
                    continue

                local_tables: list[str] = []
                has_opaque_source = False

                from_clause = select_node.args.get("from_")
                joins = select_node.args.get("joins") or []

                for clause in [from_clause, *joins]:
                    if clause is None or not hasattr(clause, "this"):
                        continue

                    target = clause.this

                    if isinstance(target, exp.Subquery):
                        has_opaque_source = True
                        continue

                    if not isinstance(target, exp.Table) or not target.name:
                        continue

                    bare_name = target.name.lower()
                    raw_schema = target.db

                    if not raw_schema and bare_name in cte_names:
                        has_opaque_source = True
                        continue

                    candidate_key = (
                        f"{raw_schema.lower()}.{bare_name}"
                        if raw_schema else bare_name
                    )
                    matched = table_lookup.get(candidate_key)

                    if matched is not None:
                        key = matched.qualified_name.lower()
                        if key not in local_tables:
                            local_tables.append(key)

                owners = [
                    key for key in local_tables
                    if col_lower in col_map.get(key, set())
                ]

                if len(owners) == 1 and not has_opaque_source:
                    qualified_col = f"{owners[0]}.{col_lower}"
                    if qualified_col not in referenced_columns:
                        referenced_columns.append(qualified_col)

                elif len(owners) > 1:
                    # The existing ambiguity check below reports this condition.
                    continue

                elif has_opaque_source:
                    if local_tables:
                        issues.append(
                            ValidationIssue(
                                code="AMBIGUOUS_COLUMN",
                                severity=ValidationSeverity.ERROR,
                                message=(
                                    f"Cannot safely resolve unqualified column '{col_name}' "
                                    "because the SELECT mixes physical tables with CTE or "
                                    "derived-table sources. Qualify the column."
                                ),
                            )
                        )
                    # A CTE/subquery-only scope is validated in its own SELECT.
                    continue

                elif local_tables:
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_COLUMN",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Unqualified column '{col_name}' does not exist on "
                                f"the tables in its SELECT scope ({', '.join(local_tables)})."
                            ),
                        )
                    )

                elif col_lower in union_columns:
                    # Do not use another SELECT's tables to resolve this column.
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_COLUMN",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Unqualified column '{col_name}' cannot be resolved "
                                "against a physical table in its SELECT scope."
                            ),
                        )
                    )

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

        # 3c. Detect 1-to-many join fanout: SUM/AVG on a parent (FK target) table column
        # when a child (FK source) table referencing it is joined in the same SELECT.
        child_by_parent: dict[str, list[str]] = {}
        for fk in catalog.foreign_keys:
            child_q = f"{fk.from_schema}.{fk.from_table}".lower()
            parent_q = f"{fk.to_schema}.{fk.to_table}".lower()
            if child_q != parent_q:
                child_by_parent.setdefault(parent_q, []).append(child_q)

        if child_by_parent:
            for select_node in tree.find_all(exp.Select):
                local_aliases: dict[str, str] = {}
                local_tables: set[str] = set()
                from_clause = select_node.args.get("from_")
                joins = select_node.args.get("joins") or []
                for clause in [from_clause, *joins]:
                    if clause is None or not hasattr(clause, "this"):
                        continue
                    target = clause.this
                    if not isinstance(target, exp.Table) or not target.name:
                        continue
                    raw_schema = target.db
                    bare_lower = target.name.lower()
                    if not raw_schema and bare_lower in cte_names:
                        continue
                    candidate_key = f"{raw_schema.lower()}.{bare_lower}" if raw_schema else bare_lower
                    matched = table_lookup.get(candidate_key)
                    if matched is not None:
                        qname = matched.qualified_name.lower()
                        local_tables.add(qname)
                        local_aliases[bare_lower] = qname
                        if target.alias:
                            local_aliases[target.alias.lower()] = qname

                if len(local_tables) < 2:
                    continue

                # Check direct SUM/AVG expressions (ignore nested subqueries inside this SELECT)
                for expr in select_node.expressions:
                    for agg in expr.find_all(exp.Sum, exp.Avg):
                        if agg.find_ancestor(exp.Select) is not select_node:
                            continue
                        for col in agg.find_all(exp.Column):
                            if not col.table or not col.name:
                                continue
                            owner_q = local_aliases.get(col.table.lower())
                            if not owner_q:
                                continue
                            joined_children = [
                                ch for ch in child_by_parent.get(owner_q, []) if ch in local_tables
                            ]
                            if joined_children:
                                agg_name = "SUM" if isinstance(agg, exp.Sum) else "AVG"
                                issues.append(
                                    ValidationIssue(
                                        code="JOIN_FANOUT_RISK",
                                        severity=ValidationSeverity.ERROR,
                                        message=(
                                            f"{agg_name}({col.table}.{col.name}) risks join fanout "
                                            f"(row multiplication) because parent table '{owner_q}' is "
                                            f"joined with child table(s) ({', '.join(joined_children)}) "
                                            f"in the same SELECT. Pre-aggregate '{owner_q}' and child "
                                            f"metrics separately using CTEs before joining at the target grain."
                                        ),
                                        details={
                                            "aggregation": agg_name,
                                            "column": f"{owner_q}.{col.name.lower()}",
                                            "parent_table": owner_q,
                                            "child_tables": joined_children,
                                        },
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
