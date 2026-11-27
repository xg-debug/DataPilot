from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings, validate_runtime_security
from app.core.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.core.logging import configure_logging
from app.modules.analysis.router import router as analysis_router
from app.modules.datasets.router import router as datasets_router
from app.modules.feedback.router import router as feedback_router
from app.modules.identity.router import router as identity_router
from app.modules.query.router import router as query_router
from app.modules.semantics.router import router as semantics_router
from app.modules.storage.router import router as storage_router
from app.modules.system.router import router as system_router
from app.modules.workers.router import router as workers_router
from app.modules.workspace.router import router as workspace_router

configure_logging()
settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_runtime_security(get_settings())
    yield


app = FastAPI(
    title="DataPilot API",
    version="0.1.0",
    description="DataPilot V1.0 Modular Monolith (aligned with PRD V1.4 & SDD V1.2)",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


@app.get("/healthz", tags=["health"])
async def healthz() -> dict:
    return {"status": "ok", "service": "datapilot-api", "env": settings.app_env}


api_prefix = settings.api_prefix
app.include_router(identity_router, prefix=api_prefix)
app.include_router(datasets_router, prefix=api_prefix)
app.include_router(semantics_router, prefix=api_prefix)
app.include_router(storage_router, prefix=api_prefix)
app.include_router(query_router, prefix=api_prefix)
app.include_router(analysis_router, prefix=api_prefix)
app.include_router(feedback_router, prefix=api_prefix)
app.include_router(workers_router, prefix=api_prefix)
app.include_router(workspace_router, prefix=api_prefix)
app.include_router(system_router, prefix=api_prefix)
