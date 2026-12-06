"""FastAPI application factory."""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from bondcore import __version__
from bondcore.config import get_settings
from bondcore.db.privileges import describe_current_role
from bondcore.db.session import get_engine
from bondcore.engine.errors import EngineError
from bondcore.logging_setup import configure_logging, get_logger

from .routers import analytics, auth, bonds, curves, identifiers, marketdata, pricing
from .security import TokenBucketLimiter

log = get_logger("bondcore.api")


def _error(status: int, code: str, message: str, request: Request, details=None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "details": details or {},
                           "request_id": getattr(request.state, "request_id", None)}},
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            with get_engine().connect() as conn:
                role = describe_current_role(conn)
            if role.get("least_privilege") is False:
                log.warning("db.role_not_least_privilege", role=role.get("role"),
                            detail="the API should connect as the runtime role, not the schema owner or a superuser")
        except Exception as exc:  # noqa: BLE001
            log.warning("db.role_check_failed", error=type(exc).__name__)
        if settings.warm_analytics_cache:
            from bondcore.services.analytics import warm_cache

            threading.Thread(target=warm_cache, name="analytics-warmup", daemon=True).start()
        yield

    app = FastAPI(
        lifespan=lifespan,
        title="BondCore API",
        version=__version__,
        description=(
            "High-precision bond pricing and market analytics. Market observations (RBI auction results) and "
            "model outputs are kept separate and labelled with their data category. No live market feed is configured."
        ),
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["GET", "POST"],
        allow_headers=["X-API-Key", "Authorization", "Content-Type"],
    )
    limiter = TokenBucketLimiter(settings.rate_limit_per_minute, settings.rate_limit_burst)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        client = (request.headers.get("Authorization") or request.headers.get("X-API-Key")
                  or (request.client.host if request.client else "unknown"))
        if not request.url.path.startswith("/api/health"):
            ok, retry = limiter.allow(client)
            if not ok:
                resp = _error(429, "rate_limited", "Too many requests", request, {"retry_after_s": round(retry, 2)})
                resp.headers["Retry-After"] = str(max(1, int(retry + 0.999)))
                return resp
        t0 = time.perf_counter()
        response = await call_next(request)
        dt = (time.perf_counter() - t0) * 1000
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        log.info("http.request", method=request.method, path=request.url.path, status=response.status_code,
                 ms=round(dt, 2), request_id=rid)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            resp = _error(exc.status_code, exc.detail["code"], exc.detail["message"], request, exc.detail.get("details"))
            for k, v in (exc.headers or {}).items():
                resp.headers[k] = v
            return resp
        return _error(exc.status_code, "http_error", str(exc.detail), request)

    @app.exception_handler(RequestValidationError)
    async def validation_exc(request: Request, exc: RequestValidationError):
        errs = [{"loc": [str(x) for x in e.get("loc", [])], "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
        return _error(422, "validation_error", "Request validation failed", request, {"errors": errs})

    @app.exception_handler(EngineError)
    async def engine_exc(request: Request, exc: EngineError):
        return _error(422, exc.code, str(exc), request)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.error("http.unhandled", path=request.url.path, error=type(exc).__name__, request_id=getattr(request.state, "request_id", None))
        return _error(500, "internal_error", "Internal server error (see server logs with the request id)", request)

    @app.get("/api/health", tags=["system"])
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/health/ready", tags=["system"])
    def ready(request: Request):
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
                rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                role = describe_current_role(conn)
        except Exception as exc:  # noqa: BLE001
            return _error(503, "not_ready", f"database unavailable: {type(exc).__name__}", request)
        return {"status": "ready", "database": "ok", "migration": rev,
                "least_privilege_role": role.get("least_privilege")}

    for r in (auth.router, bonds.router, pricing.router, curves.router, marketdata.router, analytics.router, identifiers.router):
        app.include_router(r, prefix="/api/v1")
    return app


app = create_app()
