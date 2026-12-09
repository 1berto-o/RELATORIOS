from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.simple_routes import router
from app.core.config import get_settings

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version="2.2.0",
    description="Consulta operacional pública — funcionários e empresas em execução.",
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    # Multipart upload dispara preflight; aceitar os headers pedidos pelo browser.
    allow_headers=["*"],
    max_age=600,
)

app.include_router(router, prefix=settings.api_prefix)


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
        "message": "GESTOR B+P — API operacional (sem autenticação).",
    }
