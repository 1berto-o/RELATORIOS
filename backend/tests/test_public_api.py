from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook


def test_health_is_public_and_minimal(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "api_build" in body


def test_consulta_and_import_without_auth(client, tmp_path: Path):
    assert client.get("/api/funcionarios").status_code == 200
    assert client.get("/api/status").status_code == 200

    path = tmp_path / "a.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(
        [
            "ID",
            "STATUS",
            "CONSULTORES",
            "CNPJ",
            "RAZÃO SOCIAL",
            "CLIENTE",
            "PORTE RECEITA",
            "PRODUTO NACIONAL",
            "DATA DE EXECUÇÃO",
        ]
    )
    ws.append(
        [
            "1",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha",
            "Alpha",
            "Micro Empresa",
            "NOVO B+P MANUFATURA ENXUTA",
            "2026-01-01",
        ]
    )
    wb.save(path)

    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={"file": ("a.xlsx", fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert resp.status_code == 200, resp.text
    assert client.get("/api/funcionarios").json()["items"][0]["nome"] == "Ana Silva"


def test_rejects_invalid_upload(client):
    resp = client.post(
        "/api/import",
        files={"file": ("nota.txt", b"nao-e-excel", "text/plain")},
    )
    assert resp.status_code == 400
    assert "xlsx" in resp.json()["detail"].lower()


def test_rejects_oversized_upload(client, tmp_path: Path):
    from types import SimpleNamespace

    from app.core.config import get_settings
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
        max_upload_mb=1,
        max_upload_bytes=64,
    )
    try:
        big = tmp_path / "big.xlsx"
        big.write_bytes(b"PK" + b"0" * 128)
        with big.open("rb") as fh:
            resp = client.post(
                "/api/import",
                files={
                    "file": (
                        "big.xlsx",
                        fh,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
        assert resp.status_code == 400
        assert "excede" in resp.json()["detail"].lower()
    finally:
        app.dependency_overrides.pop(get_settings, None)


def test_cors_allowed_and_blocked(client):
    allowed = client.options(
        "/api/health",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.status_code in {200, 204}
    assert allowed.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

    preflight_import = client.options(
        "/api/import",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert preflight_import.status_code in {200, 204}
    assert preflight_import.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
    assert "POST" in (preflight_import.headers.get("access-control-allow-methods") or "").upper()

    blocked = client.options(
        "/api/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") != "https://evil.example"
