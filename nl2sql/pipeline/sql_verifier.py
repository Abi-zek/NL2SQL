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
        virtual_cols: dict[str, set[str] | None] = {}
        resolved_table_keys: list[str] = []
        referenced_tables: list[str] = []

        for cte in tree.find_all(exp.CTE):
            cname = (cte.alias_or_name or "").lower()
            if not cname:
                continue
            tbl_alias = cte.args.get("alias")
            explicit_cols = (
                {c.name.lower() for c in tbl_alias.columns if c.name}
                if isinstance(tbl_alias, exp.TableAlias) and tbl_alias.columns
                else None
            )
            virtual_cols[f"__cte__:{cname}"] = (
                explicit_cols
                if explicit_cols
                else self._extract_projected_columns(cte.this)
            )

        for tbl in tree.find_all(exp.Table):
            raw_table = tbl.name
            if not raw_table:
                continue
            raw_schema = tbl.db
            bare_lower = raw_table.lower()

            # CTE references look like bare Table nodes without a schema qualifier.
            if not raw_schema and bare_lower in cte_names:
                vkey = f"__cte__:{bare_lower}"
                alias = tbl.alias_or_name.lower()
                if alias:
                    alias_to_table_key[alias] = vkey
                alias_to_table_key.setdefault(bare_lower, vkey)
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

        # Register derived table / subquery aliases and their projected columns.
        for sub in tree.find_all(exp.Subquery):
            if sub.alias:
                vkey = f"__subquery__:{sub.alias.lower()}"
                alias_to_table_key.setdefault(sub.alias.lower(), vkey)
                virtual_cols[vkey] = self._extract_projected_columns(sub.this)

        # 3. Verify columns against resolved tables (skipping CTE columns & SELECT aliases)
        select_aliases = {
            alias.alias.lower()
            for alias in tree.find_all(exp.Alias)
            if alias.alias
        }
        for cte in tree.find_all(exp.CTE):
            tbl_alias = cte.args.get("alias")
            if isinstance(tbl_alias, exp.TableAlias):
                for col_ident in tbl_alias.columns:
                    if col_ident.name:
                        select_aliases.add(col_ident.name.lower())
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
                    proj_cols = virtual_cols.get(target_key)
                    if proj_cols is not None and col_lower not in proj_cols:
                        issues.append(
                            ValidationIssue(
                                code="UNKNOWN_COLUMN",
                                severity=ValidationSeverity.ERROR,
                                message=(
                                    f"Column '{col_name}' is not projected by derived table/CTE '{qualifier}'. "
                                    f"Projected columns: {', '.join(sorted(proj_cols)) or '(none)'}."
                                ),
                            )
                        )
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

        # 3d. Warn when a parent-side aggregate may be multiplied by a child join.
        for select_node in tree.find_all(exp.Select):
            issues.extend(
                self._detect_join_aggregation_fanout(
                    select_node, catalog, dialect_name, cte_names, col_map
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

        # Reject inline string filter literals inside top-level WHERE / HAVING comparisons
        # (allow string literals inside aggregate FILTER (WHERE ...) clauses).
        _PREDICATE_PARENTS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike, exp.In)
        unparameterized_literals: list[str] = []
        for clause in [*tree.find_all(exp.Where), *tree.find_all(exp.Having)]:
            if isinstance(clause.parent, exp.Filter):
                continue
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
    def _detect_join_aggregation_fanout(
        select_node: exp.Select,
        catalog: MetadataCatalog,
        dialect_name: str,
        cte_names: set[str],
        col_map: dict[str, set[str]],
    ) -> list[ValidationIssue]:
        """Warn when verified FK joins can multiply aggregate input rows."""
        table_lookup = catalog.table_lookup()
        alias_to_key: dict[str, str] = {}

        from_clause = select_node.args.get("from_")
        source_nodes: list[exp.Expression] = []
        if from_clause is not None and isinstance(from_clause.this, exp.Table):
            source_nodes.append(from_clause.this)

        joins = select_node.args.get("joins") or []
        for join in joins:
            if isinstance(join.this, exp.Table):
                source_nodes.append(join.this)

        for table_node in source_nodes:
            bare_name = table_node.name.lower()
            if not table_node.db and bare_name in cte_names:
                continue

            candidate = (
                f"{table_node.db.lower()}.{bare_name}"
                if table_node.db
                else bare_name
            )
            metadata = table_lookup.get(candidate)
            if metadata is None:
                continue

            alias_to_key[table_node.alias_or_name.lower()] = (
                metadata.qualified_name.lower()
            )

        if not alias_to_key:
            return []

        # Directed edges represent verified parent -> child FK relationships.
        children_by_parent: dict[str, set[str]] = {}
        parents_by_child: dict[str, set[str]] = {}

        for join in joins:
            on_expr = join.args.get("on")
            if on_expr is None:
                continue

            for equality in on_expr.find_all(exp.EQ):
                left, right = equality.left, equality.right
                if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                    continue

                left_alias = left.table.lower()
                right_alias = right.table.lower()
                left_key = alias_to_key.get(left_alias)
                right_key = alias_to_key.get(right_alias)
                if not left_key or not right_key:
                    continue

                for fk in catalog.foreign_keys:
                    child_key = f"{fk.from_schema}.{fk.from_table}".lower()
                    parent_key = f"{fk.to_schema}.{fk.to_table}".lower()

                    matches_forward = (
                        left_key == child_key
                        and left.name.lower() == fk.from_column.lower()
                        and right_key == parent_key
                        and right.name.lower() == fk.to_column.lower()
                    )
                    matches_reverse = (
                        right_key == child_key
                        and right.name.lower() == fk.from_column.lower()
                        and left_key == parent_key
                        and left.name.lower() == fk.to_column.lower()
                    )

                    if matches_forward:
                        parent_alias, child_alias = right_alias, left_alias
                    elif matches_reverse:
                        parent_alias, child_alias = left_alias, right_alias
                    else:
                        continue

                    children_by_parent.setdefault(parent_alias, set()).add(child_alias)
                    parents_by_child.setdefault(child_alias, set()).add(parent_alias)

        if not children_by_parent:
            return []

        # Inspect aggregates owned by this SELECT only.
        aggregates: list[exp.Expression] = []
        stack = list(select_node.iter_expressions())
        while stack:
            node = stack.pop()
            if isinstance(node, (exp.Select, exp.Subquery, exp.CTE)):
                continue
            if isinstance(node, exp.AggFunc):
                aggregates.append(node)
                continue
            stack.extend(node.iter_expressions())

        def descendants(alias: str) -> set[str]:
            result: set[str] = set()
            pending = list(children_by_parent.get(alias, set()))
            while pending:
                current = pending.pop()
                if current in result:
                    continue
                result.add(current)
                pending.extend(children_by_parent.get(current, set()) - result)
            return result

        def ancestors(alias: str) -> set[str]:
            result: set[str] = set()
            pending = list(parents_by_child.get(alias, set()))
            while pending:
                current = pending.pop()
                if current in result:
                    continue
                result.add(current)
                pending.extend(parents_by_child.get(current, set()) - result)
            return result

        issues: list[ValidationIssue] = []
        seen: set[tuple[str, str, str]] = set()

        def add_warning(
            aggregate: exp.Expression,
            parent_alias: str,
            affected_aliases: set[str],
            reason: str,
        ) -> None:
            parent_key = alias_to_key.get(parent_alias, "")
            child_names = sorted({
                alias_to_key[alias]
                for alias in affected_aliases
                if alias in alias_to_key
            })
            identity = (
                aggregate.sql(dialect=dialect_name),
                parent_alias,
                reason,
            )
            if identity in seen or not parent_key or not child_names:
                return
            seen.add(identity)

            issues.append(
                ValidationIssue(
                    code="JOIN_AGGREGATION_FANOUT",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Aggregate '{aggregate.sql(dialect=dialect_name)}' may be "
                        f"multiplied by joined rows around '{parent_key}'. "
                        f"Affected child table(s): {', '.join(child_names)}. "
                        "Consider aggregating each measure at its own grain "
                        "before joining."
                    ),
                    details={
                        "aggregate": aggregate.sql(dialect=dialect_name),
                        "parent_table": parent_key,
                        "child_tables": child_names,
                        "fanout_type": reason,
                    },
                )
            )

        for aggregate in aggregates:
            aggregate_name = aggregate.key.upper()
            if aggregate_name not in {"SUM", "AVG", "COUNT"}:
                continue

            if (
                aggregate_name == "COUNT"
                and isinstance(aggregate.this, exp.Distinct)
            ):
                continue

            if (
                aggregate_name == "COUNT"
                and isinstance(aggregate.this, exp.Star)
                and children_by_parent
            ):
                for p_alias, c_aliases in children_by_parent.items():
                    add_warning(
                        aggregate,
                        p_alias,
                        c_aliases,
                        "count_star_over_child_join",
                    )
                continue

            aggregate_aliases: set[str] = set()
            for column in aggregate.find_all(exp.Column):
                alias = column.table.lower()
                if alias:
                    if alias in alias_to_key:
                        aggregate_aliases.add(alias)
                    continue

                # Resolve unqualified columns only when exactly one joined
                # alias can own the column.
                column_name = column.name.lower()
                matching_aliases = [
                    candidate_alias
                    for candidate_alias, table_key in alias_to_key.items()
                    if column_name in col_map.get(table_key, set())
                ]
                if len(matching_aliases) == 1:
                    aggregate_aliases.add(matching_aliases[0])

            for aggregate_alias in aggregate_aliases:
                # Preserve the original direct parent -> child detection.
                direct_children = children_by_parent.get(aggregate_alias, set())
                if direct_children:
                    add_warning(
                        aggregate,
                        aggregate_alias,
                        direct_children,
                        "direct_parent_child",
                    )

                # Detect competing sibling branches under a common ancestor.
                for ancestor_alias in ancestors(aggregate_alias):
                    sibling_children = children_by_parent.get(ancestor_alias, set())
                    if len(sibling_children) < 2:
                        continue

                    containing_branches = {
                        child_alias
                        for child_alias in sibling_children
                        if child_alias == aggregate_alias
                        or aggregate_alias in descendants(child_alias)
                    }
                    if len(containing_branches) != 1:
                        continue

                    competing_branches = sibling_children - containing_branches
                    if not competing_branches:
                        continue

                    add_warning(
                        aggregate,
                        ancestor_alias,
                        sibling_children,
                        "sibling_branches",
                    )

        return issues

    @staticmethod
    def _extract_projected_columns(expr: exp.Expression | None) -> set[str] | None:
        """Return lowercase projected column names for a CTE/Subquery, or None if wildcard (`*`)."""
        if expr is None:
            return None
        target = expr
        while isinstance(target, exp.Subquery):
            target = target.this
        if isinstance(target, exp.Union):
            target = target.this
        if not isinstance(target, exp.Select):
            return None

        projected: set[str] = set()
        for sel_expr in target.expressions:
            if isinstance(sel_expr, exp.Star):
                return None
            if isinstance(sel_expr, exp.Column) and sel_expr.name == "*":
                return None
            if isinstance(sel_expr, exp.Alias) and sel_expr.alias:
                projected.add(sel_expr.alias.lower())
            elif isinstance(sel_expr, exp.Column) and sel_expr.name:
                projected.add(sel_expr.name.lower())
        return projected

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
