from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("FRONTEND_ORIGIN", "http://127.0.0.1:5173,http://localhost:5173")
os.environ.setdefault("MAX_UPLOAD_MB", "15")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings

get_settings.cache_clear()

from app.main import app  # noqa: E402
from app.services.simple_store import clear_state  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_memory_and_settings():
    get_settings.cache_clear()
    clear_state()
    yield
    clear_state()
    get_settings.cache_clear()


@pytest.fixture()
def client():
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
