from __future__ import annotations

from typing import Any

import psycopg
from psycopg import errors

from ..application.ports import (
    AnalysisTimeoutError,
    DatabaseError,
    IndexTrialResult,
    InvalidQueryError,
    QueryOrder,
    QueryStat,
)
from ..domain.plan import Plan, PlanParseError, parse_explain

_ORDER_COLUMN: dict[str, str] = {
    "total_time": "total_exec_time",
    "mean_time": "mean_exec_time",
    "calls": "calls",
    "rows": "rows",
}

# Housekeeping statements (ours and the driver's) are not workload.
_NOISE = (
    r"^\s*(EXPLAIN|SET|SHOW|BEGIN|COMMIT|ROLLBACK|DEALLOCATE|DISCARD|RESET"
    r"|SELECT hypopg|SELECT pg_|SELECT set_config|SELECT version|SELECT current_)"
)

_SLOW_SQL = """
SELECT s.queryid::text, s.query, s.calls, s.total_exec_time, s.mean_exec_time, s.max_exec_time,
       s.rows,
       CASE WHEN s.shared_blks_hit + s.shared_blks_read = 0 THEN NULL
            ELSE s.shared_blks_hit::float8 / (s.shared_blks_hit + s.shared_blks_read) END
  FROM pg_stat_statements s
  JOIN pg_database d ON d.oid = s.dbid
 WHERE d.datname = current_database()
   AND s.toplevel
   AND s.query !~* %s
   AND s.query NOT ILIKE '%%pg_stat_statements%%'
   AND s.query NOT ILIKE '%%hypopg%%'
   AND s.query NOT ILIKE '%%pg_catalog%%'
 ORDER BY {order} DESC
 LIMIT %s
"""


def _plan(document: Any) -> Plan:
    try:
        return parse_explain(document)
    except PlanParseError as error:
        raise DatabaseError(str(error)) from error


def _translate(error: psycopg.Error) -> DatabaseError:
    if isinstance(error, errors.QueryCanceled):
        return AnalysisTimeoutError("The query exceeded the analysis timeout and was cancelled.")
    if isinstance(
        error,
        (
            errors.SyntaxError,
            errors.UndefinedTable,
            errors.UndefinedColumn,
            errors.UndefinedFunction,
            errors.AmbiguousColumn,
            errors.DatatypeMismatch,
            errors.InvalidTextRepresentation,
            errors.DivisionByZero,
            errors.ReadOnlySqlTransaction,
            errors.InsufficientPrivilege,
        ),
    ):
        return InvalidQueryError(error.diag.message_primary or str(error))
    return DatabaseError(error.diag.message_primary or "database error")


class PgDatabase:
    """PostgreSQL adapter. Every analysis runs in a read-only transaction with a statement timeout
    and is rolled back, whatever the statement did."""

    def __init__(self, dsn: str, statement_timeout_ms: int = 15_000) -> None:
        self._dsn = dsn
        self._timeout = int(statement_timeout_ms)

    def _connect(self) -> psycopg.Connection[Any]:
        try:
            conn = psycopg.connect(self._dsn, autocommit=False)
        except psycopg.OperationalError as error:
            raise DatabaseError("cannot connect to the database") from error
        conn.read_only = True
        return conn

    def _prepare(self, conn: psycopg.Connection[Any]) -> None:
        conn.execute(f"SET LOCAL statement_timeout = {self._timeout}")

    @staticmethod
    def _explain_sql(sql: str, *, analyze: bool, generic: bool) -> str:
        if generic:
            return f"EXPLAIN (GENERIC_PLAN, VERBOSE, FORMAT JSON) {sql}"
        if analyze:
            return f"EXPLAIN (ANALYZE, BUFFERS, VERBOSE, FORMAT JSON) {sql}"
        return f"EXPLAIN (VERBOSE, FORMAT JSON) {sql}"

    def _run_explain(self, conn: psycopg.Connection[Any], sql: str, *, analyze: bool, generic: bool) -> Plan:
        row = conn.execute(self._explain_sql(sql, analyze=analyze, generic=generic)).fetchone()
        if row is None:
            raise DatabaseError("EXPLAIN returned nothing")
        return _plan(row[0])

    def slow_queries(self, limit: int, order: QueryOrder) -> list[QueryStat]:
        sql = _SLOW_SQL.format(order=_ORDER_COLUMN[order])
        try:
            with self._connect() as conn:
                rows = conn.execute(sql, (_NOISE, limit)).fetchall()
                conn.rollback()
        except psycopg.Error as error:
            raise _translate(error) from error
        return [
            QueryStat(
                queryid=r[0],
                query=r[1],
                calls=int(r[2]),
                total_time_ms=float(r[3]),
                mean_time_ms=float(r[4]),
                max_time_ms=float(r[5]),
                rows=int(r[6]),
                cache_hit_ratio=None if r[7] is None else float(r[7]),
            )
            for r in rows
        ]

    def query_text(self, queryid: str) -> str | None:
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT query FROM pg_stat_statements s JOIN pg_database d ON d.oid = s.dbid "
                    "WHERE s.queryid::text = %s AND d.datname = current_database() AND s.toplevel "
                    "AND s.query !~* %s ORDER BY s.calls DESC LIMIT 1",
                    (queryid, _NOISE),
                ).fetchone()
                conn.rollback()
        except psycopg.Error as error:
            raise _translate(error) from error
        return None if row is None else str(row[0])

    def explain(self, sql: str, *, analyze: bool, generic: bool) -> Plan:
        try:
            with self._connect() as conn:
                self._prepare(conn)
                plan = self._run_explain(conn, sql, analyze=analyze, generic=generic)
                conn.rollback()
                return plan
        except psycopg.Error as error:
            raise _translate(error) from error

    def try_index(self, sql: str, ddl: str, *, generic: bool) -> IndexTrialResult:
        try:
            with self._connect() as conn:
                self._prepare(conn)
                conn.execute("SELECT hypopg_reset()")
                before = self._run_explain(conn, sql, analyze=False, generic=generic)
                created = conn.execute("SELECT indexrelid FROM hypopg_create_index(%s)", (ddl,)).fetchone()
                if created is None:
                    raise InvalidQueryError("hypopg could not create the hypothetical index")
                size = conn.execute("SELECT hypopg_relation_size(%s)", (created[0],)).fetchone()
                after = self._run_explain(conn, sql, analyze=False, generic=generic)
                conn.execute("SELECT hypopg_reset()")
                conn.rollback()
                return IndexTrialResult(ddl, before, after, int(size[0]) if size else 0)
        except psycopg.Error as error:
            raise _translate(error) from error
