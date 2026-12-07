from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

logging.getLogger("sqlglot").setLevel(logging.ERROR)  # Command fallback warnings are expected here

MAX_SQL_CHARS = 20_000

# Statement kinds that can change data or state. Looked for anywhere in the tree (CTEs, subqueries).
_WRITE_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Copy,
    exp.TruncateTable,
    exp.Set,
    exp.Lock,
    exp.Into,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

# Functions that read the server's files, reach other servers or change session / server state.
_DENIED_FUNCTIONS = frozenset(
    {
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "lo_import",
        "lo_export",
        "dblink",
        "dblink_exec",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "set_config",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_stat_statements_reset",
        "hypopg_reset",
        "hypopg_create_index",
    }
)

_PARAM = re.compile(r"\$\d+")
_INDEX_DDL = re.compile(r"^\s*create\s+(unique\s+)?index\b", re.IGNORECASE)


class UnsafeSqlError(ValueError):
    """The statement is not a single read-only query."""


def validate_readonly(sql: str) -> str:
    """Return the statement unchanged if it is exactly one read-only SELECT, else raise.

    This is the first of three layers (the others: ``SET TRANSACTION READ ONLY`` and a statement
    timeout, both enforced by the database adapter, plus a final ROLLBACK).
    """
    text = sql.strip().rstrip(";").strip()
    if not text:
        raise UnsafeSqlError("empty statement")
    if len(text) > MAX_SQL_CHARS:
        raise UnsafeSqlError(f"statement longer than {MAX_SQL_CHARS} characters")
    try:
        statements = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except SqlglotError as error:
        raise UnsafeSqlError(f"cannot parse statement: {error}") from error
    if len(statements) != 1:
        raise UnsafeSqlError("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise UnsafeSqlError(f"only SELECT statements can be analysed, got {type(tree).__name__}")
    for node in tree.walk():
        if isinstance(node, _WRITE_NODES):
            raise UnsafeSqlError(f"{type(node).__name__} is not allowed inside an analysed query")
        if isinstance(node, (exp.Anonymous, exp.Func)):
            name = node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
            if name in _DENIED_FUNCTIONS:
                raise UnsafeSqlError(f"function {name}() is not allowed")
    return text


def has_parameters(sql: str) -> bool:
    """True for pg_stat_statements-style text ($1, $2 ...): only a generic plan is possible."""
    return bool(_PARAM.search(sql))


def validate_index_ddl(ddl: str) -> str:
    """A hypothetical index must be one plain CREATE INDEX statement."""
    text = ddl.strip().rstrip(";").strip()
    if not _INDEX_DDL.match(text):
        raise UnsafeSqlError("only CREATE INDEX statements can be tried")
    if ";" in text:
        raise UnsafeSqlError("a single statement is required")
    try:
        parsed = sqlglot.parse_one(text, read="postgres")
    except SqlglotError as error:
        raise UnsafeSqlError(f"cannot parse index definition: {error}") from error
    if not isinstance(parsed, exp.Create) or str(parsed.args.get("kind", "")).upper() != "INDEX":
        raise UnsafeSqlError("only CREATE INDEX statements can be tried")
    return text
