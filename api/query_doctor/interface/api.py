from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from ..application.ports import AnalysisTimeoutError, DatabaseError, InvalidQueryError, QueryOrder
from ..application.service import QueryDoctor, QueryNotFoundError
from ..domain.sqlguard import UnsafeSqlError
from .schemas import (
    AnalyzeIn,
    IndexTrialOut,
    QueryStatOut,
    ReportOut,
    TrialIn,
)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def create_app(doctor: QueryDoctor, cors_origins: list[str] | None = None) -> FastAPI:
    app = FastAPI(
        title="query-doctor",
        version="1.0.0",
        description="Find slow PostgreSQL queries, read their plans, get rule-based findings with an "
        "optional plain-English explanation, and test an index with hypopg before creating it.",
    )
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins or [], allow_methods=["*"], allow_headers=["*"])

    def get_doctor() -> QueryDoctor:
        return doctor

    Doctor = Annotated[QueryDoctor, Depends(get_doctor)]

    @app.exception_handler(UnsafeSqlError)
    async def _unsafe(_: Request, error: UnsafeSqlError) -> JSONResponse:
        return _error(400, "UNSAFE_SQL", str(error))

    @app.exception_handler(InvalidQueryError)
    async def _invalid(_: Request, error: InvalidQueryError) -> JSONResponse:
        return _error(422, "INVALID_QUERY", str(error))

    @app.exception_handler(AnalysisTimeoutError)
    async def _timeout(_: Request, error: AnalysisTimeoutError) -> JSONResponse:
        return _error(408, "ANALYSIS_TIMEOUT", str(error))

    @app.exception_handler(DatabaseError)
    async def _db(_: Request, error: DatabaseError) -> JSONResponse:
        return _error(503, "DATABASE_ERROR", str(error))

    @app.exception_handler(QueryNotFoundError)
    async def _missing(_: Request, error: QueryNotFoundError) -> JSONResponse:
        return _error(404, "NOT_FOUND", f"no statement with queryid {error}")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/api/queries",
        response_model=list[QueryStatOut],
        summary="Slowest statements (pg_stat_statements)",
    )
    def queries(
        d: Doctor,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        order: QueryOrder = "total_time",
    ) -> list[QueryStatOut]:
        return [QueryStatOut.model_validate(q) for q in d.slow_queries(limit, order)]

    @app.post(
        "/api/analyze",
        response_model=ReportOut,
        summary="Plan, rules, candidates, optional explanation",
    )
    def analyze(body: AnalyzeIn, d: Doctor) -> ReportOut:
        return _report(d.analyze(body.sql, analyze=body.analyze, explain=body.explain))

    @app.post(
        "/api/queries/{queryid}/analyze",
        response_model=ReportOut,
        summary="Generic-plan analysis of a pg_stat_statements entry",
    )
    def analyze_stat(queryid: str, d: Doctor, explain: bool = False) -> ReportOut:
        return _report(d.analyze_stat(queryid, explain=explain))

    @app.post(
        "/api/try-index",
        response_model=IndexTrialOut,
        summary="Test an index with hypopg (nothing is created)",
    )
    def try_index(body: TrialIn, d: Doctor) -> IndexTrialOut:
        return IndexTrialOut.model_validate(d.try_index(body.sql, body.ddl))

    @app.exception_handler(HTTPException)
    async def _http(_: Request, error: HTTPException) -> JSONResponse:
        return _error(error.status_code, "HTTP_ERROR", str(error.detail))

    return app


def _report(report: object) -> ReportOut:
    out = ReportOut.model_validate(report)
    return out
