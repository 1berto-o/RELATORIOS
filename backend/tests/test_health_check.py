"""/api/health: verificação real do banco, sem falso positivo e sem derrubar a API.

Banco funcional real: test_persistence_pg.py (requer TEST_DATABASE_URL).
"""

from __future__ import annotations

import threading
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db import postgres as pg_module
from app.db.postgres import Database, DatabaseProbeError
from app.main import app
from app.services.persistence_runtime import PersistenceRuntime, set_runtime

UNREACHABLE_DB = "postgresql://sintetico:senha-sintetica@127.0.0.1:1/inexistente"


class FakeDb:
    target = "fake/db"

    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = 0

    def probe(self, timeout: float) -> float:
        self.calls += 1
        return self.behavior(timeout)

    def open(self):
        pass

    def close(self):
        pass


def _runtime(db, **extra) -> PersistenceRuntime:
    settings = get_settings().model_copy(
        update={"db_health_timeout": 0.3, "db_health_cache_seconds": 0.0, **extra}
    )
    return PersistenceRuntime(settings, database=db)


@pytest.fixture()
def install_runtime():
    created = []

    def install(rt: PersistenceRuntime) -> PersistenceRuntime:
        created.append(rt)
        set_runtime(rt)
        return rt

    yield install
    for rt in created:
        rt.shutdown()
    set_runtime(None)


def test_banco_nao_configurado(public_client: TestClient):
    body = public_client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["persistencia"] == "memoria"
    assert body["banco_configurado"] is False
    assert body["banco_ok"] is None
    assert body["banco"]["estado"] == "nao_configurado"


def test_liveness_nao_consulta_banco(install_runtime):
    db = FakeDb(lambda t: (_ for _ in ()).throw(AssertionError("não deveria consultar")))
    install_runtime(_runtime(db))
    with TestClient(app) as c:
        assert c.get("/api/health/live").json()["status"] == "ok"
    assert db.calls == 0


def test_banco_funcional_simulado(install_runtime):
    db = FakeDb(lambda t: 12.34)
    install_runtime(_runtime(db))
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    assert body["banco_configurado"] is True and body["banco_ok"] is True
    assert body["banco"]["estado"] == "ok" and body["banco"]["latencia_ms"] == 12.3


def test_banco_configurado_mas_indisponivel_real():
    rt = PersistenceRuntime(get_settings().model_copy(update={
        "database_url": UNREACHABLE_DB, "db_connect_timeout": 1.0, "db_health_timeout": 3.0,
    }))
    try:
        result = rt.check_database()
    finally:
        rt.shutdown()
    assert result["configurado"] is True
    assert result["acessivel"] is False
    # Linux recusa a conexão (indisponivel); o Windows retém o SYN até o timeout.
    assert result["estado"] in {"indisponivel", "timeout"}


def test_health_http_com_banco_indisponivel_nao_expoe_credenciais(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DB)
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "1")
    get_settings.cache_clear()
    with TestClient(app) as c:
        resp = c.get("/api/health")
        assert resp.status_code == 200  # a API continua no ar
        body = resp.json()
        assert body["persistencia"] == "postgres"
        assert body["banco_configurado"] is True and body["banco_ok"] is False
        for secret in ("senha-sintetica", "sintetico:", "127.0.0.1", "inexistente"):
            assert secret not in resp.text
        assert c.get("/api/health/live").status_code == 200


@pytest.mark.parametrize(
    "error,estado",
    [
        (psycopg.errors.UndefinedFunction("falha sintética"), "falha_consulta"),
        (psycopg.errors.QueryCanceled("statement timeout"), "timeout"),
        (psycopg.OperationalError("connection refused"), "indisponivel"),
        (psycopg.OperationalError("connection timeout expired"), "timeout"),
    ],
)
def test_probe_classifica_falhas(monkeypatch, error, estado):
    class FailingConn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args, **kwargs):
            raise error

    def fake_connect(*args, **kwargs):
        if isinstance(error, psycopg.OperationalError) and not isinstance(error, psycopg.errors.QueryCanceled):
            raise error
        return FailingConn()

    monkeypatch.setattr(pg_module.psycopg, "connect", fake_connect)
    db = Database("postgresql://u:p@127.0.0.1:5432/db", connect_timeout=1.0)
    with pytest.raises(DatabaseProbeError) as info:
        db.probe(1.0)
    assert info.value.estado == estado


def test_falha_durante_a_consulta_nao_informa_sucesso(install_runtime):
    def boom(_t):
        raise DatabaseProbeError("falha_consulta")

    install_runtime(_runtime(FakeDb(boom)))
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    assert body["banco_ok"] is False and body["banco"]["estado"] == "falha_consulta"


def test_erro_inesperado_vira_falha_consulta():
    rt = _runtime(FakeDb(lambda t: (_ for _ in ()).throw(RuntimeError("x"))))
    try:
        assert rt.check_database()["estado"] == "falha_consulta"
    finally:
        rt.shutdown()


def test_timeout_rigido_e_sem_empilhar_verificacoes():
    release = threading.Event()

    def hang(_t):
        release.wait(5)
        return 1.0

    db = FakeDb(hang)
    rt = _runtime(db, db_health_timeout=0.2)
    try:
        started = time.monotonic()
        first = rt.check_database()
        assert time.monotonic() - started < 1.5
        assert first["estado"] == "timeout" and first["acessivel"] is False
        second = rt.check_database()  # anterior ainda presa: não abre outra conexão
        assert second["estado"] == "timeout"
        assert db.calls == 1
    finally:
        release.set()
        rt.shutdown()


def test_resultado_em_cache():
    db = FakeDb(lambda t: 5.0)
    rt = _runtime(db, db_health_cache_seconds=60.0)
    try:
        assert rt.check_database()["estado"] == "ok"
        assert rt.check_database()["estado"] == "ok"
        assert db.calls == 1
    finally:
        rt.shutdown()
