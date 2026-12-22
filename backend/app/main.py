from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.admin_routes import router as admin_router
from app.api.simple_routes import router
from app.core.admin_auth import assert_admin_routes_protected
from app.core.config import get_settings
from app.services.persistence_runtime import PersistenceRuntime, get_runtime, set_runtime

settings = get_settings()
logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Testes podem instalar um runtime próprio antes de iniciar a aplicação.
    runtime = get_runtime()
    owns_runtime = runtime is None
    if owns_runtime:
        runtime = PersistenceRuntime(get_settings())
        set_runtime(runtime)
        runtime.startup()
    try:
        yield
    finally:
        if owns_runtime and runtime is not None:
            runtime.shutdown()
            set_runtime(None)


app = FastAPI(
    title=settings.app_name,
    version="2.6.1",
    description="Consulta operacional pública (sem login) com API administrativa protegida.",
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    # O frontend público só consulta; operações administrativas usam a ferramenta local.
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
    max_age=600,
)

app.include_router(router, prefix=settings.api_prefix)
app.include_router(admin_router, prefix=settings.api_prefix)
assert_admin_routes_protected(app)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception):
    if settings.is_production:
        return JSONResponse(status_code=500, content={"detail": "Erro interno."})
    return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.get("/")
def root():
    return {
        "app": settings.app_name,
        "api": settings.api_prefix,
        "health": f"{settings.api_prefix}/health",
        "message": "GESTOR B+P — consulta pública sem login; operações administrativas protegidas.",
    }
