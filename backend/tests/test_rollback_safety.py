"""Reversão segura: proteção administrativa independente de versão/persistência.

- Nenhuma rota de escrita (ou sob /admin) pode existir sem `require_admin`; a aplicação
  não inicializa se isso ocorrer (protege reversões parciais de código).
- A proteção não depende de DATABASE_URL.
- Modo somente leitura (contingência) bloqueia gravações sem afrouxar a autenticação.
- Migrações são apenas aditivas (versão anterior do código continua lendo os dados).
- Pipeline: um único caminho de deploy, condicionado aos testes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.admin_auth import (
    assert_admin_routes_protected,
    require_admin,
    unprotected_admin_routes,
)
from app.core.config import get_settings
from app.db.migrate import MIGRATIONS_DIR, available_migrations
from app.main import app
from conftest import ADMIN_HEADERS

REPO = Path(__file__).resolve().parents[2]
UNREACHABLE_DB = "postgresql://sintetico:sintetico@127.0.0.1:1/inexistente"

WRITE_CALLS = [
    ("post", "/api/import"),
    ("post", "/api/admin/import"),
    ("delete", "/api/data"),
    ("delete", "/api/admin/data"),
    ("post", "/api/admin/runs/1/activate"),
    ("post", "/api/admin/restore"),
]


def test_aplicacao_nao_tem_rota_de_escrita_sem_protecao():
    assert unprotected_admin_routes(app) == []
    write_routes = [
        r for r in app.routes if getattr(r, "methods", None) and set(r.methods) - {"GET", "HEAD", "OPTIONS"}
    ]
    assert len(write_routes) >= 8


def _app_with(*routers: APIRouter) -> FastAPI:
    test_app = FastAPI()
    for r in routers:
        test_app.include_router(r, prefix="/api")
    return test_app


def test_guarda_de_inicializacao_aborta_rota_desprotegida():
    protected = APIRouter(dependencies=[Depends(require_admin)])

    @protected.post("/admin/ok")
    def ok():
        return {}

    public = APIRouter()

    @public.get("/consulta")
    def consulta():
        return {}

    assert_admin_routes_protected(_app_with(protected, public))

    legacy = APIRouter()

    @legacy.post("/sync/sgt")
    def legacy_sync():
        return {}

    with pytest.raises(RuntimeError, match="POST /api/sync/sgt"):
        assert_admin_routes_protected(_app_with(protected, public, legacy))

    leak = APIRouter()

    @leak.get("/admin/backup")
    def leak_backup():
        return {}

    with pytest.raises(RuntimeError, match="/api/admin/backup"):
        assert_admin_routes_protected(_app_with(leak))


def test_dependencia_por_rota_tambem_e_aceita():
    router = APIRouter()

    @router.delete("/data", dependencies=[Depends(require_admin)])
    def clear():
        return {}

    assert unprotected_admin_routes(_app_with(router)) == []


@pytest.mark.parametrize("database_url", [None, UNREACHABLE_DB])
def test_protecao_nao_depende_de_database_url(monkeypatch, database_url):
    if database_url:
        monkeypatch.setenv("DATABASE_URL", database_url)
        monkeypatch.setenv("DB_CONNECT_TIMEOUT", "1")
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    with TestClient(app) as c:
        for method, path in WRITE_CALLS + [("post", "/api/sync/sgt"), ("get", "/api/admin/backup")]:
            assert getattr(c, method)(path).status_code == 401, path
        if database_url is None:
            assert c.get("/api/funcionarios/cards").status_code == 200
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    get_settings.cache_clear()
    with TestClient(app) as c:
        for method, path in WRITE_CALLS:
            assert getattr(c, method)(path, headers=ADMIN_HEADERS).status_code == 503, path


def test_contingencia_somente_leitura_bloqueia_gravacoes_e_mantem_autenticacao(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DB)
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "1")
    monkeypatch.setenv("PERSISTENCE_READ_ONLY", "true")
    get_settings.cache_clear()
    with TestClient(app) as c:
        for method, path in WRITE_CALLS:
            assert getattr(c, method)(path).status_code == 401, path
            resp = getattr(c, method)(path, headers=ADMIN_HEADERS)
            assert resp.status_code == 503, (path, resp.text)
            assert "somente leitura" in resp.text.lower() or "contingência" in resp.text.lower()
            assert "sintetico" not in resp.text
        persist = c.get("/api/status").json()["persistencia"]
        assert persist["somente_leitura"] is True
        assert c.get("/api/health").json()["somente_leitura"] is True


_DESTRUCTIVE = re.compile(
    r"\b(DROP\s+(TABLE|COLUMN|SCHEMA|INDEX|CONSTRAINT)|TRUNCATE|DELETE\s+FROM|RENAME\s+(TO|COLUMN)|ALTER\s+COLUMN\s+\w+\s+TYPE)\b",
    re.IGNORECASE,
)


def test_migracoes_sao_somente_aditivas():
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert files and len(files) == len(available_migrations())
    for path in files:
        sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        assert not _DESTRUCTIVE.search(sql), f"migração destrutiva: {path.name}"


WORKFLOWS = REPO / ".github" / "workflows"


def test_pipeline_tem_um_unico_deploy_condicionado_aos_testes():
    render = (REPO / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r'^\s*autoDeployTrigger:\s*"off"\s*$', render, re.MULTILINE)
    assert not re.search(r"^\s*autoDeploy:\s*true", render, re.MULTILINE)
    assert "healthCheckPath: /api/health/live" in render
    assert re.search(r"^\s*startCommand:\s*python -m app\.security_check && uvicorn ", render, re.MULTILINE)
    wf = (WORKFLOWS / "render-backend-deploy.yml").read_text(encoding="utf-8")
    assert re.search(r"^\s*uses:\s*\./\.github/workflows/security-gate\.yml\s*$", wf, re.MULTILINE)
    deploy_job = wf.split("trigger-deploy:", 1)[1].split("smoke-test:", 1)[0]
    assert re.search(r"^\s*needs:\s*security-gate\s*$", deploy_job, re.MULTILINE)
    assert re.search(r"^\s*environment:\s*production\s*$", deploy_job, re.MULTILINE)
    assert "commitId" in wf  # implanta exatamente o commit testado
    assert "smoke-test:" in wf and "needs: trigger-deploy" in wf


def test_security_gate_roda_em_todo_pull_request():
    import yaml

    wf = yaml.safe_load((WORKFLOWS / "security-gate.yml").read_text(encoding="utf-8"))
    triggers = wf.get(True, wf.get("on"))  # PyYAML lê a chave "on" como True
    assert "pull_request" in triggers and not triggers["pull_request"]  # sem filtro de caminhos
    assert "workflow_call" in triggers
    steps = " ".join(s.get("run", "") for s in wf["jobs"]["security-gate"]["steps"])
    assert "python -m app.security_check" in steps
    assert "tests/test_admin_security.py tests/test_rollback_safety.py" in steps
    assert re.search(r"python -m pytest -q -p no:cacheprovider\s*$", steps)


def test_verificacao_de_inicializacao_do_render():
    from app.security_check import main

    assert main() == 0
    leak = APIRouter()

    @leak.post("/sync/sgt")
    def legacy_sync():
        return {}

    assert main(_app_with(leak)) == 1


def test_verificacao_de_inicializacao_em_processo_separado():
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k not in {"DATABASE_URL", "TEST_DATABASE_URL"}}
    proc = subprocess.run(
        [sys.executable, "-m", "app.security_check"],
        cwd=REPO / "backend",
        env={**env, "PYTHONPATH": ".", "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Verificação de segurança OK" in proc.stdout


def test_documentacao_nao_recomenda_pooler_nem_rollback_inseguro():
    docs = "\n".join(
        (REPO / p).read_text(encoding="utf-8")
        for p in ("docs/PERSISTENCIA_E_BACKUP.md", "docs/DEPLOY.md", "README.md", ".env.example")
    )
    assert "pooled** (host com `-pooler`)" not in docs
    assert "Remover `DATABASE_URL` do Render: a API volta ao modo memória" not in docs
    assert "conexão direta" in docs.lower() or "connection string direta" in docs.lower()
