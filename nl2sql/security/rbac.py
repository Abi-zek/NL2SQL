"""Role-based access control (RBAC) policy models and enforcement helpers."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RolePolicy(BaseModel):
    """Permissions assigned to an enterprise role."""

    role_name: str
    allowed_connections: set[str] = Field(default_factory=set)
    allowed_schemas: set[str] = Field(default_factory=set)
    allowed_tables: set[str] = Field(default_factory=set)
    denied_schemas: set[str] = Field(default_factory=set)
    denied_tables: set[str] = Field(default_factory=set)
    denied_columns: set[str] = Field(default_factory=set)
    can_execute: bool = True
    max_rows: int = Field(default=1000, ge=1, le=50000)


class UserContext(BaseModel):
    """Authenticated user and session context passed through the backend."""

    user_id: str
    session_id: str
    roles: list[str] = Field(default_factory=list)
    mfa_verified: bool = False


class AccessDecision(BaseModel):
    """Result of an RBAC authorization check."""

    allowed: bool
    reason: str = ""
    denied_objects: list[str] = Field(default_factory=list)


class RBACPolicyEngine:
    """Evaluates connection, schema, table, and column access for authenticated users."""

    def __init__(self, policies: dict[str, RolePolicy] | None = None) -> None:
        self._policies: dict[str, RolePolicy] = {
            k.lower(): v for k, v in (policies or {}).items()
        }

    def replace_policies_from(self, other: "RBACPolicyEngine") -> None:
        """Replace policies in place while preserving this engine's identity."""
        self._policies = dict(other._policies)

    def register_policy(self, policy: RolePolicy) -> None:
        self._policies[policy.role_name.lower()] = policy

    def unregister_policy(self, role_name: str) -> None:
        self._policies.pop(role_name.lower(), None)

    def _active_policies(self, user: UserContext) -> list[RolePolicy]:
        return [
            self._policies[r.lower()]
            for r in user.roles
            if r.lower() in self._policies
        ]

    def can_access_connection(self, user: UserContext, connection_id: str) -> AccessDecision:
        policies = self._active_policies(user)
        if not policies:
            return AccessDecision(allowed=False, reason="User has no active RBAC role policies.")
        for p in policies:
            if not p.allowed_connections or "*" in p.allowed_connections or connection_id in p.allowed_connections:
                return AccessDecision(allowed=True)
        return AccessDecision(
            allowed=False,
            reason=f"User '{user.user_id}' is not authorized for connection '{connection_id}'.",
            denied_objects=[connection_id],
        )

    def max_rows_for(self, user: UserContext, default_max: int = 1000) -> int:
        policies = self._active_policies(user)
        if not policies:
            return min(100, default_max)
        return min(default_max, max(p.max_rows for p in policies))

    def check_sql_objects(
        self,
        user: UserContext,
        referenced_tables: list[str],
        referenced_columns: list[str],
        *,
        uses_wildcard: bool = False,
    ) -> AccessDecision:
        """Check table and column references against union of user's role allowlists minus denylists."""
        policies = self._active_policies(user)
        if not policies:
            return AccessDecision(allowed=False, reason="User has no active RBAC role policies.")
        if not any(p.can_execute for p in policies):
            return AccessDecision(allowed=False, reason="User roles do not permit SQL execution.")

        allow_all_tables = any("*" in p.allowed_tables for p in policies)
        allow_all_schemas = any("*" in p.allowed_schemas for p in policies)
        allowed_schemas = {s.lower() for p in policies for s in p.allowed_schemas if s != "*"}
        allowed_tables = {t.lower() for p in policies for t in p.allowed_tables if t != "*"}
        denied_schemas = {s.lower() for p in policies for s in p.denied_schemas}
        denied_tables = {t.lower() for p in policies for t in p.denied_tables}
        denied_cols = {c.lower() for p in policies for c in p.denied_columns}

        denied_found: list[str] = []
        for tbl in referenced_tables:
            t_low = tbl.lower()
            parts = t_low.split(".")
            schema = parts[-2] if len(parts) > 1 else ""
            bare = parts[-1]
            if schema and (schema in denied_schemas or (
                not allow_all_schemas and allowed_schemas and schema not in allowed_schemas
            )):
                denied_found.append(tbl)
                continue
            if t_low in denied_tables or bare in denied_tables:
                denied_found.append(tbl)
                continue
            if not allow_all_tables and allowed_tables and (t_low not in allowed_tables and bare not in allowed_tables):
                denied_found.append(tbl)

        for col in referenced_columns:
            c_low = col.lower()
            bare_col = c_low.split(".")[-1]
            if c_low in denied_cols or bare_col in denied_cols:
                denied_found.append(col)

        if uses_wildcard and denied_cols:
            for tbl in referenced_tables:
                t_low = tbl.lower()
                bare_t = t_low.split(".")[-1]
                for dc in denied_cols:
                    if dc.startswith(f"{t_low}.") or dc.startswith(f"{bare_t}."):
                        denied_found.append(dc)

        if denied_found:
            return AccessDecision(
                allowed=False,
                reason=f"Access denied to restricted database object(s): {', '.join(sorted(set(denied_found)))}.",
                denied_objects=sorted(set(denied_found)),
            )
        return AccessDecision(allowed=True)

    def filter_catalog(self, user: UserContext, catalog: "MetadataCatalog") -> "MetadataCatalog":
        """Return a copy of catalog containing only schemas/tables/columns authorized for user."""
        from nl2sql.contracts.upstream import MetadataCatalog

        policies = self._active_policies(user)
        if not policies:
            return catalog.model_copy(update={"tables": [], "foreign_keys": []})

        allow_all_tables = any("*" in p.allowed_tables for p in policies)
        allow_all_schemas = any("*" in p.allowed_schemas for p in policies)
        allowed_schemas = {s.lower() for p in policies for s in p.allowed_schemas if s != "*"}
        allowed_tables = {t.lower() for p in policies for t in p.allowed_tables if t != "*"}
        denied_schemas = {s.lower() for p in policies for s in p.denied_schemas}
        denied_tables = {t.lower() for p in policies for t in p.denied_tables}
        denied_cols = {c.lower() for p in policies for c in p.denied_columns}

        visible_tables = []
        visible_keys: set[str] = set()
        for tbl in catalog.tables:
            qname = tbl.qualified_name.lower()
            bare = tbl.table_name.lower()
            schema = tbl.schema_name.lower()
            if schema in denied_schemas:
                continue
            if not allow_all_schemas and allowed_schemas and schema not in allowed_schemas:
                continue
            if qname in denied_tables or bare in denied_tables:
                continue
            if not allow_all_tables and allowed_tables and (qname not in allowed_tables and bare not in allowed_tables):
                continue
            filtered_cols = [
                col
                for col in tbl.columns
                if f"{qname}.{col.name.lower()}" not in denied_cols
                and f"{bare}.{col.name.lower()}" not in denied_cols
                and col.name.lower() not in denied_cols
            ]
            visible_tables.append(tbl.model_copy(update={"columns": filtered_cols}))
            visible_keys.add(qname)
            visible_keys.add(bare)

        visible_fks = [
            fk
            for fk in catalog.foreign_keys
            if (f"{fk.from_schema.lower()}.{fk.from_table.lower()}" in visible_keys or fk.from_table.lower() in visible_keys)
            and (f"{fk.to_schema.lower()}.{fk.to_table.lower()}" in visible_keys or fk.to_table.lower() in visible_keys)
        ]
        return MetadataCatalog(
            connection_id=catalog.connection_id,
            database_name=catalog.database_name,
            dialect=catalog.dialect,
            engine_version=catalog.engine_version,
            metadata_version=catalog.metadata_version,
            tables=visible_tables,
            foreign_keys=visible_fks,
        )
