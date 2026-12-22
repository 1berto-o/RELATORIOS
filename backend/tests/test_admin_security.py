"""Consulta pública sem login e proteção das operações administrativas."""

from __future__ import annotations

import logging
import time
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


@pytest.mark.parametrize("value", [None, "", "curto-demais", "x" * 40, "ab" * 20])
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


BAD = {"X-Admin-Token": "z" * 40}
RUNS = "/api/admin/runs"


def _hdrs(*pairs: tuple[str, str], token: str | None = None) -> list[tuple[str, str]]:
    """Cabeçalhos como lista (permite repetir o mesmo cabeçalho)."""
    return [("X-Admin-Token", token or "z" * 40), *pairs]


def _fail_until_blocked(c: TestClient, headers, attempts: int = 10) -> None:
    codes = [c.get(RUNS, headers=headers).status_code for _ in range(attempts)]
    assert codes == [401] * attempts
    assert c.get(RUNS, headers=headers).status_code == 429


def test_tentativas_repetidas_com_segredo_errado(public_client: TestClient):
    _fail_until_blocked(public_client, BAD)
    resp = public_client.get(RUNS, headers=BAD)
    assert resp.status_code == 429 and resp.headers.get("retry-after") == "300"
    assert TEST_ADMIN_TOKEN not in resp.text


def test_bloqueio_expira_apos_a_janela(monkeypatch, public_client: TestClient):
    monkeypatch.setenv("ADMIN_FAILED_WINDOW_SECONDS", "1")
    get_settings.cache_clear()
    _fail_until_blocked(public_client, BAD)
    time.sleep(1.2)
    assert public_client.get(RUNS, headers=BAD).status_code == 401


def test_autenticacao_correta_apos_varias_incorretas(public_client: TestClient):
    origin = ("CF-Connecting-IP", "203.0.113.20")
    _fail_until_blocked(public_client, _hdrs(origin))
    # Segredo correto nunca é bloqueado (terceiros na mesma origem não travam o administrador).
    assert public_client.delete("/api/admin/data", headers=_hdrs(origin, token=TEST_ADMIN_TOKEN)).status_code == 200
    # E zera o contador da origem.
    assert public_client.get(RUNS, headers=_hdrs(origin)).status_code == 401


def test_cf_connecting_ip_ausente_usa_endereco_da_conexao(public_client: TestClient):
    # Sem o cabeçalho, todas as tentativas contam para o endereço da conexão.
    _fail_until_blocked(public_client, BAD)
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "198.51.100.1"))).status_code == 401
    assert public_client.delete("/api/admin/data", headers=ADMIN_HEADERS).status_code == 200


def test_cf_connecting_ip_forjado_nao_bloqueia_o_administrador(public_client: TestClient):
    # Na entrada pública do Render a Cloudflare recusa (403) o cabeçalho enviado pelo cliente.
    # Mesmo que alguém consiga apresentar o IP do administrador, só tentativas inválidas param.
    admin_ip = ("CF-Connecting-IP", "203.0.113.10")
    _fail_until_blocked(public_client, _hdrs(admin_ip))
    resp = public_client.delete("/api/admin/data", headers=_hdrs(admin_ip, token=TEST_ADMIN_TOKEN))
    assert resp.status_code == 200


def test_cabecalho_de_borda_desativado_ignora_cf_connecting_ip(monkeypatch, public_client: TestClient):
    monkeypatch.setenv("ADMIN_CLIENT_IP_HEADER", "")
    get_settings.cache_clear()
    for i in range(10):
        hdr = _hdrs(("CF-Connecting-IP", f"198.51.100.{i}"))
        assert public_client.get(RUNS, headers=hdr).status_code == 401
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "198.51.100.99"))).status_code == 429


def test_x_forwarded_for_com_ip_falso_a_esquerda_e_ignorado(public_client: TestClient):
    # Padrão (ADMIN_TRUSTED_PROXY_HOPS=0): X-Forwarded-For não escolhe a origem.
    origin = ("CF-Connecting-IP", "198.51.100.66")
    for i in range(10):
        hdr = _hdrs(origin, ("X-Forwarded-For", f"10.0.0.{i}, 198.51.100.66, 172.70.1.1"))
        assert public_client.get(RUNS, headers=hdr).status_code == 401
    hdr = _hdrs(origin, ("X-Forwarded-For", "10.9.9.9"))
    assert public_client.get(RUNS, headers=hdr).status_code == 429
    # Sem CF-Connecting-IP, variar o X-Forwarded-For também não muda a origem.
    for i in range(10):
        assert public_client.get(RUNS, headers=_hdrs(("X-Forwarded-For", f"10.1.1.{i}"))).status_code == 401
    assert public_client.get(RUNS, headers=_hdrs(("X-Forwarded-For", "10.2.2.2"))).status_code == 429


def test_cadeia_com_multiplos_proxies_confiaveis(monkeypatch, public_client: TestClient):
    # Implantação própria com dois proxies confiáveis: origem = 2ª entrada da direita.
    monkeypatch.setenv("ADMIN_CLIENT_IP_HEADER", "")
    monkeypatch.setenv("ADMIN_TRUSTED_PROXY_HOPS", "2")
    get_settings.cache_clear()
    for i in range(10):
        hdr = _hdrs(("X-Forwarded-For", f"10.0.0.{i}, 198.51.100.7, 10.200.0.1"))
        assert public_client.get(RUNS, headers=hdr).status_code == 401
    hdr = _hdrs(("X-Forwarded-For", "10.9.9.9, 198.51.100.7, 10.200.0.1"))
    assert public_client.get(RUNS, headers=hdr).status_code == 429
    other = _hdrs(("X-Forwarded-For", "198.51.100.8, 10.200.0.1"))
    assert public_client.get(RUNS, headers=other).status_code == 401
    # Cadeia mais curta que o número de proxies: endereço da conexão.
    short = _hdrs(("X-Forwarded-For", "198.51.100.9"))
    assert public_client.get(RUNS, headers=short).status_code == 401


def test_cabecalhos_duplicados_sao_ignorados(monkeypatch, public_client: TestClient):
    monkeypatch.setenv("ADMIN_TRUSTED_PROXY_HOPS", "1")
    get_settings.cache_clear()
    for i in range(10):
        hdr = _hdrs(
            ("CF-Connecting-IP", f"198.51.100.{i}"),
            ("CF-Connecting-IP", "203.0.113.1"),
            ("X-Forwarded-For", f"10.0.0.{i}"),
            ("X-Forwarded-For", "203.0.113.2"),
        )
        assert public_client.get(RUNS, headers=hdr).status_code == 401
    # Todas contaram para o endereço da conexão.
    assert public_client.get(RUNS, headers=BAD).status_code == 429


@pytest.mark.parametrize("value", ["lixo", "", "203.0.113.1, 198.51.100.1", "999.1.1.1", "203.0.113.1:443", "unknown"])
def test_cf_connecting_ip_invalido_usa_endereco_da_conexao(public_client: TestClient, value: str):
    for _ in range(10):
        assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", value))).status_code == 401
    assert public_client.get(RUNS, headers=BAD).status_code == 429


def test_ipv4_e_ipv6(public_client: TestClient):
    for i in range(10):
        hdr = _hdrs(("CF-Connecting-IP", f"2001:db8:1:2::{i + 1:x}"))
        assert public_client.get(RUNS, headers=hdr).status_code == 401
    # Mesmo prefixo /64: mesma origem.
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "2001:db8:1:2:ffff::1"))).status_code == 429
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "2001:db8:9:9::1"))).status_code == 401
    # IPv4 e o mesmo IPv4 mapeado em IPv6 são a mesma origem.
    for _ in range(10):
        assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "198.51.100.5"))).status_code == 401
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "::ffff:198.51.100.5"))).status_code == 429
    assert public_client.get(RUNS, headers=_hdrs(("CF-Connecting-IP", "198.51.100.6"))).status_code == 401


def test_origem_desconhecida():
    from starlette.requests import Request

    from app.core.admin_auth import client_key

    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": None})
    assert client_key(request, get_settings()) == "desconhecido"


def test_limitador_tem_memoria_limitada():
    from app.core.admin_auth import FailedAttemptLimiter

    limiter = FailedAttemptLimiter(max_keys=5)
    for i in range(50):
        limiter.register_failure(f"198.51.100.{i}", limit=3, window=300)
    assert limiter.tracked_keys() <= 5
    assert not limiter.blocked("198.51.100.49", limit=3, window=300)
    for _ in range(1000):
        limiter.register_failure("198.51.100.49", limit=3, window=300)
    assert limiter.blocked("198.51.100.49", limit=3, window=300)
    assert len(limiter._attempts["198.51.100.49"]) == 3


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
