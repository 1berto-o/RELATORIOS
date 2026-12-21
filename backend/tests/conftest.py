from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("FRONTEND_ORIGIN", "http://127.0.0.1:5173,http://localhost:5173")
os.environ.setdefault("MAX_UPLOAD_MB", "15")
# Segredo sintético exclusivo dos testes (nunca usado fora deles).
TEST_ADMIN_TOKEN = "test-admin-token-" + "x" * 32
os.environ["ADMIN_API_TOKEN"] = TEST_ADMIN_TOKEN
# Testes nunca usam o banco de produção: persistência só com TEST_DATABASE_URL explícito.
os.environ.pop("DATABASE_URL", None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings

get_settings.cache_clear()

from app.core.admin_auth import failed_attempts  # noqa: E402
from app.main import app  # noqa: E402
from app.services.simple_store import clear_state  # noqa: E402

ADMIN_HEADERS = {"X-Admin-Token": TEST_ADMIN_TOKEN}


@pytest.fixture(autouse=True)
def _reset_memory_and_settings():
    get_settings.cache_clear()
    clear_state()
    failed_attempts.reset()
    yield
    clear_state()
    failed_attempts.reset()
    get_settings.cache_clear()


@pytest.fixture()
def client():
    """Cliente com o segredo administrativo (operadores/ferramenta administrativa)."""
    with TestClient(app, headers=ADMIN_HEADERS) as c:
        yield c


@pytest.fixture()
def public_client():
    """Visitante anônimo do frontend: sem login e sem segredo."""
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def reference_xlsx() -> Path:
    name = "relatorio_bmp_2026-12-08 (1).xlsx"
    candidates = [
        Path(__file__).resolve().parents[2] / name,
        Path.home() / "Downloads" / name,
    ]
    for path in candidates:
        if path.exists():
            return path
    pytest.skip("Planilha de referência ausente")
