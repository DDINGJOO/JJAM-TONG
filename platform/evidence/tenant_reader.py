"""Explicit administrator operations for a dedicated local evidence database.

Enabling row security changes all non-owner reads. Use only on a fresh installation
with a separate owner and no existing application grants. Assign each created
NOLOGIN role to one dedicated, unprivileged login outside this module.
"""
from psycopg import sql

from .contracts import identifier
from .postgres import PREFIX


_SCHEMA = sql.Identifier(PREFIX.rstrip("."))
_TABLES = ("analysis", "method", "call")


def _role(name):
    # Role and policy names are ASCII identifiers. PostgreSQL truncates at 63 bytes.
    if len(identifier(name)) > 63 - len("jt_scope_"):
        raise ValueError("Reader role name too long for a scoped policy")
    return sql.Identifier(name)


def _check_no_other_grants(conn, role, table):
    if conn.execute(
        "SELECT pg_catalog.has_table_privilege(%s, %s, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"
        " OR pg_catalog.has_any_column_privilege(%s, %s, 'SELECT,INSERT,UPDATE,REFERENCES')",
        (role, PREFIX + table, role, PREFIX + table)
    ).fetchone()[0]:
        raise ValueError("Reader requires a dedicated database without other table grants")


def provision_reader(conn, tenant, role):
    """Create the role and grant tenant-scoped reads atomically. Never reuse a role."""
    principal = _role(role)
    scope = sql.Literal(identifier(tenant))
    with conn.transaction():
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(principal))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(_SCHEMA, principal))
        for table in _TABLES:
            relation = sql.Identifier(PREFIX.rstrip("."), table)
            _check_no_other_grants(conn, role, table)
            conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(relation))
            # A permissive policy admits the tenant. A restrictive one keeps unrelated
            # permissive policies (including PUBLIC) from expanding this role's scope.
            for prefix, mode in (("jt_allow_", "PERMISSIVE"), ("jt_scope_", "RESTRICTIVE")):
                conn.execute(sql.SQL("CREATE POLICY {} ON {} AS {} FOR SELECT TO {} USING (tenant_id = {})")
                             .format(sql.Identifier(prefix + role), relation, sql.SQL(mode), principal, scope))
            conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(relation, principal))


def revoke_reader(conn, role):
    """Revoke the managed grants together. Keep the role, policies and RLS in place."""
    principal = _role(role)
    with conn.transaction():
        for table in _TABLES:
            managed = conn.execute(
                "SELECT 1 FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_roles r ON p.polroles=ARRAY[r.oid] "
                "WHERE p.polrelid=%s::regclass AND p.polname=%s AND NOT p.polpermissive AND r.rolname=%s",
                (PREFIX + table, "jt_scope_" + role, role)
            ).fetchone()
            if managed is None:
                raise ValueError("Missing managed tenant policy for this role")
            relation = sql.Identifier(PREFIX.rstrip("."), table)
            conn.execute(sql.SQL("REVOKE SELECT ON {} FROM {}").format(relation, principal))
            _check_no_other_grants(conn, role, table)
        conn.execute(sql.SQL("REVOKE USAGE ON SCHEMA {} FROM {}").format(_SCHEMA, principal))
