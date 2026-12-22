"""Consulta pública sem login e proteção das operações administrativas."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from conftest import ADMIN_HEADERS, TEST_ADMIN_TOKEN

REPO = Path(__file__).resolve().parents[2]

PUBLIC_GETS = [
    "/api/health",
    "/api/meta",
    "/api/status",
    "/api/grupos",
    "/api/produtos",
    "/api/funcionarios",
    "/api/funcionarios/cards",
    "/api/funcionarios/catalogo",
]

ADMIN_CALLS = [
    ("post", "/api/sync/sgt"),
    ("post", "/api/admin/sync/sgt"),
    ("post", "/api/import"),
    ("post", "/api/admin/import"),
    ("delete", "/api/data"),
    ("delete", "/api/admin/data"),
    ("get", "/api/admin/runs"),
    ("post", "/api/admin/runs/1/activate"),
    ("get", "/api/admin/db"),
    ("get", "/api/admin/backup"),
    ("post", "/api/admin/restore"),
]


@pytest.mark.parametrize("path", PUBLIC_GETS)
def test_consulta_publica_sem_login(public_client: TestClient, path: str):
    resp = public_client.get(path)
    assert resp.status_code == 200, (path, resp.text)


@pytest.mark.parametrize("method,path", ADMIN_CALLS)
def test_admin_bloqueado_sem_segredo(public_client: TestClient, method: str, path: str):
    resp = getattr(public_client, method)(path)
    assert resp.status_code == 401, (path, resp.text)
    assert TEST_ADMIN_TOKEN not in resp.text


@pytest.mark.parametrize("method,path", ADMIN_CALLS)
def test_admin_bloqueado_com_segredo_errado(public_client: TestClient, method: str, path: str):
    resp = getattr(public_client, method)(path, headers={"X-Admin-Token": "errado-" + "y" * 40})
    assert resp.status_code == 401


def test_admin_autorizado_por_header_e_bearer(public_client: TestClient):
    resp = public_client.delete("/api/admin/data", headers=ADMIN_HEADERS)
    assert resp.status_code == 200
    resp = public_client.delete(
        "/api/admin/data", headers={"Authorization": f"Bearer {TEST_ADMIN_TOKEN}"}
    )
    assert resp.status_code == 200
    # Sem DATABASE_URL, rotas de snapshot respondem 409 explicando a ausência.
    resp = public_client.get("/api/admin/runs", headers=ADMIN_HEADERS)
    assert resp.status_code == 409


@pytest.mark.parametrize("value", [None, "", "curto-demais"])
def test_admin_desabilitado_sem_segredo_configurado(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ADMIN_API_TOKEN", value)
    get_settings.cache_clear()
    with TestClient(app) as c:
        for method, path in ADMIN_CALLS:
            resp = getattr(c, method)(path, headers=ADMIN_HEADERS)
            assert resp.status_code == 503, (path, resp.text)
        # A consulta continua pública.
        assert c.get("/api/funcionarios/cards").status_code == 200
        assert c.get("/api/status").json()["admin_configured"] is False


def test_limite_de_tentativas_invalidas(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    codes = [public_client.get("/api/admin/runs", headers=bad).status_code for _ in range(10)]
    assert codes == [401] * 10
    assert public_client.get("/api/admin/runs", headers=bad).status_code == 429
    # Bloqueio por origem vale também para o segredo correto durante a janela.
    assert public_client.get("/api/admin/runs", headers=ADMIN_HEADERS).status_code == 429
    # Outra origem (IP real acrescentado pelo proxy) não é afetada.
    other = {**ADMIN_HEADERS, "X-Forwarded-For": "203.0.113.9"}
    assert public_client.delete("/api/admin/data", headers=other).status_code == 200


def test_cabecalho_forjado_nao_escapa_do_limite(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    for i in range(10):
        # O cliente controla apenas os valores à esquerda; o proxy acrescenta o IP real.
        hdr = {**bad, "X-Forwarded-For": f"10.0.0.{i}, 198.51.100.7"}
        assert public_client.get("/api/admin/runs", headers=hdr).status_code == 401
    hdr = {**bad, "X-Forwarded-For": "10.9.9.9, 198.51.100.7"}
    assert public_client.get("/api/admin/runs", headers=hdr).status_code == 429


# Cadeia observada no Render: "<valor do cliente>, <cliente>, <cloudflare>, <render>",
# com CF-Connecting-IP definido pela Cloudflare (valor enviado pelo cliente é rejeitado).
RENDER_CHAIN = "172.70.1.1, 10.200.0.1"


def _via_render(client_ip: str, *, forged: str = "") -> dict[str, str]:
    prefix = f"{forged}, " if forged else ""
    return {"CF-Connecting-IP": client_ip, "X-Forwarded-For": f"{prefix}{client_ip}, {RENDER_CHAIN}"}


def test_terceiros_nao_bloqueiam_o_administrador_atras_do_proxy(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    attacker = _via_render("198.51.100.66")
    for _ in range(10):
        assert public_client.get("/api/admin/runs", headers={**bad, **attacker}).status_code == 401
    assert public_client.get("/api/admin/runs", headers={**bad, **attacker}).status_code == 429
    # Mesmo proxy (mesma última entrada do X-Forwarded-For), cliente diferente: liberado.
    admin = {**ADMIN_HEADERS, **_via_render("203.0.113.10")}
    assert public_client.delete("/api/admin/data", headers=admin).status_code == 200


def test_cabecalhos_forjados_nao_contornam_o_limite_atras_do_proxy(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    for i in range(10):
        hdr = {**bad, **_via_render("198.51.100.66", forged=f"10.1.1.{i}")}
        assert public_client.get("/api/admin/runs", headers=hdr).status_code == 401
    hdr = {**bad, **_via_render("198.51.100.66", forged="10.9.9.9")}
    assert public_client.get("/api/admin/runs", headers=hdr).status_code == 429


def test_valor_invalido_no_cabecalho_de_borda_usa_o_proxy_confiavel(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    for i in range(10):
        hdr = {**bad, "CF-Connecting-IP": f"lixo-{i}", "X-Forwarded-For": "198.51.100.7"}
        assert public_client.get("/api/admin/runs", headers=hdr).status_code == 401
    hdr = {**bad, "CF-Connecting-IP": "outro-lixo", "X-Forwarded-For": "198.51.100.7"}
    assert public_client.get("/api/admin/runs", headers=hdr).status_code == 429


def test_ipv6_agrupado_por_prefixo(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40}
    for i in range(10):
        hdr = {**bad, "CF-Connecting-IP": f"2001:db8:1:2::{i + 1:x}"}
        assert public_client.get("/api/admin/runs", headers=hdr).status_code == 401
    hdr = {**bad, "CF-Connecting-IP": "2001:db8:1:2:ffff::1"}
    assert public_client.get("/api/admin/runs", headers=hdr).status_code == 429
    other = {**ADMIN_HEADERS, "CF-Connecting-IP": "2001:db8:9:9::1"}
    assert public_client.delete("/api/admin/data", headers=other).status_code == 200


def test_autenticacao_valida_zera_contador_da_origem(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40, "CF-Connecting-IP": "203.0.113.20"}
    good = {**ADMIN_HEADERS, "CF-Connecting-IP": "203.0.113.20"}
    for _ in range(9):
        assert public_client.get("/api/admin/runs", headers=bad).status_code == 401
    assert public_client.delete("/api/admin/data", headers=good).status_code == 200
    for _ in range(9):
        assert public_client.get("/api/admin/runs", headers=bad).status_code == 401
    assert public_client.delete("/api/admin/data", headers=good).status_code == 200


def test_resposta_429_informa_espera(public_client: TestClient):
    bad = {"X-Admin-Token": "z" * 40, "CF-Connecting-IP": "203.0.113.30"}
    for _ in range(10):
        public_client.get("/api/admin/runs", headers=bad)
    resp = public_client.get("/api/admin/runs", headers=bad)
    assert resp.status_code == 429 and resp.headers.get("retry-after") == "300"


def test_sem_proxy_confiavel_ignora_x_forwarded_for(monkeypatch, public_client: TestClient):
    monkeypatch.setenv("ADMIN_TRUSTED_PROXY_HOPS", "0")
    get_settings.cache_clear()
    bad = {"X-Admin-Token": "z" * 40}
    for i in range(10):
        hdr = {**bad, "X-Forwarded-For": f"198.51.100.{i}"}
        assert public_client.get("/api/admin/runs", headers=hdr).status_code == 401
    # Todas as tentativas contam para o endereço da conexão, qualquer que seja o cabeçalho.
    assert public_client.get("/api/admin/runs", headers={**bad, "X-Forwarded-For": "1.2.3.4"}).status_code == 429


def test_limitador_tem_memoria_limitada():
    from app.core.admin_auth import FailedAttemptLimiter

    limiter = FailedAttemptLimiter(max_keys=5)
    for i in range(50):
        limiter.register_failure(f"198.51.100.{i}", window=300)
    assert limiter.tracked_keys() <= 5
    assert limiter.blocked("198.51.100.49", limit=1, window=300)


def test_autenticacao_antes_de_ler_upload(public_client: TestClient):
    big = b"PK" + b"0" * (2 * 1024 * 1024)
    resp = public_client.post(
        "/api/admin/import", files={"file": ("x.xlsx", big, "application/octet-stream")}
    )
    assert resp.status_code == 401


def test_upload_valida_extensao_e_conteudo(public_client: TestClient):
    resp = public_client.post(
        "/api/admin/import",
        headers=ADMIN_HEADERS,
        files={"file": ("dados.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert resp.status_code == 400
    resp = public_client.post(
        "/api/admin/import",
        headers=ADMIN_HEADERS,
        files={"file": ("dados.xlsx", b"nao-e-zip", "application/octet-stream")},
    )
    assert resp.status_code == 400
    resp = public_client.post("/api/admin/import", headers=ADMIN_HEADERS, data={"x": "1"})
    assert resp.status_code == 400


def test_cors_nao_permite_metodos_de_escrita(public_client: TestClient):
    resp = public_client.options(
        "/api/admin/data",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "DELETE",
        },
    )
    assert "DELETE" not in resp.headers.get("access-control-allow-methods", "")


def test_segredo_nao_aparece_em_logs(public_client: TestClient, caplog):
    caplog.set_level(logging.DEBUG)
    public_client.get("/api/admin/runs", headers={"X-Admin-Token": "w" * 40})
    public_client.delete("/api/admin/data", headers=ADMIN_HEADERS)
    public_client.get("/api/status")
    assert TEST_ADMIN_TOKEN not in caplog.text
    assert "w" * 40 not in caplog.text


def test_segredo_nao_aparece_em_respostas_publicas(public_client: TestClient):
    for path in PUBLIC_GETS:
        assert TEST_ADMIN_TOKEN not in public_client.get(path).text


def _frontend_files():
    roots = [REPO / "frontend" / "src", REPO / "frontend" / "dist", REPO / "frontend" / "public"]
    exts = {".ts", ".tsx", ".js", ".mjs", ".html", ".json", ".css"}
    for root in roots:
        if root.exists():
            for path in root.rglob("*"):
                if path.is_file() and path.suffix in exts:
                    yield path


def test_frontend_nao_contem_segredo_nem_operacoes_admin():
    forbidden = ("X-Admin-Token", "ADMIN_API_TOKEN", "VITE_ADMIN", "DATABASE_URL", "postgres://", "postgresql://")
    files = list(_frontend_files())
    assert files, "frontend/src não encontrado"
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for needle in forbidden:
            assert needle not in text, f"{needle} em {path}"
