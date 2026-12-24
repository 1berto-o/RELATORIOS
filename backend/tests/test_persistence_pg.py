"""Persistência PostgreSQL: migração, snapshots, reinício, falhas, recuperação e backup.

Executa somente com TEST_DATABASE_URL apontando para um banco descartável (o esquema
`public` é recriado a cada teste). Por segurança, hosts remotos exigem
TEST_DATABASE_ALLOW_REMOTE=1. Somente dados sintéticos.

Teste opcional de queda real do servidor: TEST_PG_CTL (caminho do pg_ctl) e
TEST_PG_DATA (diretório de dados) do servidor local de teste.
"""

from __future__ import annotations

import io
import os
import subprocess
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from psycopg.conninfo import conninfo_to_dict

from app.core.config import get_settings
from app.db.migrate import available_migrations, current_version, migrate
from app.db.postgres import Database, DatabaseUnavailable
from app.main import app
from app.services import snapshot_store as snapshot_module
from app.services.consultant_cards import build_consultant_cards
from app.services.deadline import today_sao_paulo
from app.services.persistence_runtime import PersistenceRuntime, set_runtime
from app.services.sgt_sync import SgtRawData, build_state_from_raw
from app.services.simple_store import clear_state, get_state
from app.services.snapshot_store import (
    SnapshotValidationError,
    decode_backup,
    encode_backup,
)
from conftest import ADMIN_HEADERS
from test_sgt_sync import _atd

TEST_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL não definido")


def _assert_disposable(url: str) -> None:
    host = str(conninfo_to_dict(url).get("host") or "")
    if host not in {"localhost", "127.0.0.1", "::1", ""} and os.environ.get(
        "TEST_DATABASE_ALLOW_REMOTE"
    ) != "1":
        pytest.skip("TEST_DATABASE_URL remoto sem TEST_DATABASE_ALLOW_REMOTE=1")


@pytest.fixture()
def fresh_db():
    _assert_disposable(TEST_URL)
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
    yield TEST_URL


def _settings(url: str, **extra):
    return get_settings().model_copy(
        update={"database_url": url, "db_connect_timeout": 2.0, **extra}
    )


@pytest.fixture()
def runtime_factory(fresh_db):
    created: list[PersistenceRuntime] = []

    def make(url: str | None = None, **extra) -> PersistenceRuntime:
        rt = PersistenceRuntime(_settings(url or fresh_db, **extra))
        created.append(rt)
        return rt

    yield make
    for rt in created:
        try:
            rt.shutdown()
        except Exception:  # noqa: BLE001
            pass
    set_runtime(None)
    clear_state()


def _today_ts(hour_utc: int) -> str:
    d = today_sao_paulo()
    return datetime(d.year, d.month, d.day, hour_utc, tzinfo=timezone.utc).isoformat()


def _prod(lid, atd, colab, nome, when, horas):
    return {
        "id": lid,
        "idatendimento": atd,
        "idcolaborador": colab,
        "datadeapropriacao": when,
        "quantidadeapropriadas": horas,
        "idcolaborador2": {"id": colab, "nome": nome},
    }


def _raw(variant: int = 0) -> SgtRawData:
    """Ana: B+P 4 h + Construção 3 h + Smart Factory (concluído) 6 h hoje = 13 h."""
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    atendimentos = [
        _atd(100, produto_id=869, cnpj="10000000000110", razao="Alfa"),
        _atd(200, produto="CONSULTORIA EM CONSTRUÇÃO CIVIL", produto_id=15,
             cnpj="20000000000120", razao="Obra"),
        _atd(300, status="Concluído", produto="SMART FACTORY", produto_id=873,
             cnpj="30000000000130", razao="Fábrica"),
        _atd(400, produto_id=869, cnpj="40000000000140", razao="Delta"),
    ]
    producao = [
        _prod(1, 100, 1, "Ana Silva", _today_ts(13), 4.0),
        _prod(2, 200, 1, "Ana Silva", _today_ts(14), 3.0),
        _prod(3, 300, 1, "Ana Silva", _today_ts(15), 6.0),
        # Lançamento antigo de atendimento fora do status exibido: fora da janela.
        _prod(4, 300, 2, "Bruno Costa", old, 9.0),
        # Atendimento 400: Ana participa, Bruno responsável.
        _prod(5, 400, 1, "Ana Silva", old, 2.0),
        _prod(6, 400, 2, "Bruno Costa", _today_ts(16), 1.5 + variant),
    ]
    return SgtRawData(atendimentos=atendimentos, producao=producao, api_products=[], enrich_stats={})


def _publish(rt: PersistenceRuntime, raw: SgtRawData | None = None) -> int:
    raw = raw or _raw()
    state = build_state_from_raw(raw)
    run_id = rt.begin_run(source_kind="sgt", source_label="SGT API (teste)")
    rt.publish_sgt(run_id, raw, state)
    return run_id


def _cards_view(state):
    payload = build_consultant_cards(
        state, selected_group_ids=None, selected_product_ids=None, query=None
    )
    return (
        sorted(
            (
                c["employee_nome"],
                c["atendimentos_count"],
                c["empresas_count"],
                c["horas_responsavel"],
                c["horas_participante"],
                c["horas_total_envolvido"],
                (c["carga_diaria"] or {}).get("horas"),
            )
            for c in payload["items"]
        ),
        payload["summary"]["horas_apropriadas_total"],
    )


def _count(url: str, sql: str, *params) -> int:
    with psycopg.connect(url) as conn:
        return int(conn.execute(sql, params).fetchone()[0])


# ------------------------------------------------------------------- migração


def test_migracao_versionada_idempotente(fresh_db):
    with psycopg.connect(fresh_db) as conn:
        first = migrate(conn)
        second = migrate(conn)
        version = current_version(conn)
    assert first == [v for v, _ in available_migrations()]
    assert second == []
    assert version == available_migrations()[-1][0]


def test_integridade_referencial(fresh_db):
    with psycopg.connect(fresh_db) as conn:
        migrate(conn)
        run = conn.execute(
            "INSERT INTO sync_runs (source_kind, status, data_kind) VALUES ('sgt','running','sgt') RETURNING id"
        ).fetchone()[0]
        conn.commit()
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO atendimentos (sync_run_id, atendimento_id, status, cliente_key)"
                " VALUES (%s, 1, 'Aceito/Em execução', 'inexistente')",
                (run,),
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE sync_runs SET is_active = TRUE WHERE id = %s", (run,))
        conn.rollback()


# ---------------------------------------------------------- reinício/consulta


def test_sincronizacao_persiste_e_sobrevive_ao_reinicio(runtime_factory, fresh_db):
    rt1 = runtime_factory()
    rt1.startup(background=False)
    assert rt1.loaded and not get_state().source_filename  # banco vazio
    run_id = _publish(rt1)
    before = _cards_view(get_state())
    rt1.shutdown()
    set_runtime(None)
    clear_state()  # simula reinício do processo (memória perdida)

    rt2 = runtime_factory()
    rt2.startup(background=False)
    state = get_state()
    assert state.sync_run_id == run_id
    after = _cards_view(state)
    assert after == before
    ana = next(row for row in after[0] if row[0] == "Ana Silva")
    assert ana[6] == pytest.approx(13.0)  # carga diária global preservada após reinício
    assert ana[3] == pytest.approx(7.0) and ana[4] == pytest.approx(2.0)
    assert rt2.status_payload()["snapshot_ativo"] == run_id


def test_leitura_publica_apos_reinicio(runtime_factory, fresh_db):
    rt1 = runtime_factory()
    rt1.startup(background=False)
    _publish(rt1)
    rt1.shutdown()
    set_runtime(None)
    clear_state()

    rt2 = runtime_factory()
    set_runtime(rt2)
    rt2.startup(background=False)
    with TestClient(app) as c:
        cards = c.get("/api/funcionarios/cards").json()
        assert cards["loaded"] is True
        assert {x["employee_nome"] for x in cards["items"]} == {"Ana Silva", "Bruno Costa"}
        health = c.get("/api/health").json()
        assert health["persistencia"] == "postgres" and health["banco_ok"] is True
        status_text = c.get("/api/status").text
        host = str(conninfo_to_dict(fresh_db).get("host"))
        assert "destino" not in c.get("/api/status").json()["persistencia"]
        assert f"{host}/" not in status_text  # host do banco só nas rotas administrativas
        admin_runs = c.get("/api/admin/runs", headers=ADMIN_HEADERS).json()
        assert admin_runs["destino"].startswith(host)
        password = conninfo_to_dict(fresh_db).get("password")
        if password:
            assert password not in status_text  # senha nunca exposta
            assert password not in c.get("/api/health").text


def test_gravacao_somente_do_necessario_para_carga(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    run_id = _publish(rt)
    # Atendimento concluído não é gravado; seus lançamentos sim (carga diária global).
    assert _count(fresh_db, "SELECT count(*) FROM atendimentos WHERE sync_run_id=%s", run_id) == 3
    assert _count(fresh_db, "SELECT count(*) FROM producao_apropriada WHERE sync_run_id=%s", run_id) == 6
    state = get_state()
    loaded_ids = {launch.launch_id for launch in state.production_launches}
    # Recarga: lançamento antigo de atendimento não exibido fica fora da memória.
    rt.reload_active()
    reloaded = {launch.launch_id for launch in get_state().production_launches}
    assert "id:4" in loaded_ids and "id:4" not in reloaded
    assert {"id:1", "id:2", "id:3", "id:5", "id:6"} <= reloaded


# ------------------------------------------------------- falhas e atomicidade


def test_sincronizacao_invalida_preserva_snapshot_anterior(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    empty = SgtRawData(atendimentos=[], producao=[], api_products=[], enrich_stats={})
    bad = rt.begin_run(source_kind="sgt", source_label="vazio")
    with pytest.raises(SnapshotValidationError):
        rt.publish_sgt(bad, empty, build_state_from_raw(empty))
    rt.fail_run(bad, "rejeitada")
    assert get_state().sync_run_id == good
    rt.reload_active()
    assert get_state().sync_run_id == good
    assert _count(fresh_db, "SELECT count(*) FROM sync_runs WHERE id=%s AND status='failed'", bad) == 1


def test_sincronizacao_interrompida_nao_deixa_dados_parciais(runtime_factory, fresh_db, monkeypatch):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    before = _cards_view(get_state())

    original = snapshot_module._copy_rows
    calls = {"n": 0}

    def flaky(cur, table, run_id, rows):
        calls["n"] += 1
        if table == "producao_apropriada":
            raise psycopg.errors.QueryCanceled("simulação de queda no meio da gravação")
        return original(cur, table, run_id, rows)

    monkeypatch.setattr(snapshot_module, "_copy_rows", flaky)
    run = rt.begin_run(source_kind="sgt", source_label="interrompida")
    raw = _raw(variant=1)
    with pytest.raises(Exception):
        rt.publish_sgt(run, raw, build_state_from_raw(raw))
    monkeypatch.setattr(snapshot_module, "_copy_rows", original)
    assert calls["n"] >= 4

    # Nenhuma linha da execução interrompida permaneceu (transação única).
    for table in ("produtos", "colaboradores", "clientes", "atendimentos", "producao_apropriada"):
        assert _count(fresh_db, f"SELECT count(*) FROM {table} WHERE sync_run_id=%s", run) == 0
    # Processo "reinicia": execução pendente vira falha; o snapshot anterior continua ativo.
    with psycopg.connect(fresh_db) as conn:
        marked = rt.store.mark_interrupted(conn, older_than_seconds=0)
    assert marked == 1
    assert get_state().sync_run_id == good
    rt.reload_active()
    assert _cards_view(get_state()) == before


def test_execucao_marcada_como_interrompida_nao_ativa(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    run = rt.begin_run(source_kind="sgt", source_label="lenta")
    with psycopg.connect(fresh_db) as conn:
        rt.store.mark_interrupted(conn, older_than_seconds=0)
    raw = _raw(variant=2)
    with pytest.raises(SnapshotValidationError):
        rt.publish_sgt(run, raw, build_state_from_raw(raw))
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == good
    assert _count(fresh_db, "SELECT count(*) FROM producao_apropriada WHERE sync_run_id=%s", run) == 0


def test_banco_indisponivel_na_inicializacao_e_recuperacao(runtime_factory, fresh_db):
    seed = runtime_factory()
    seed.startup(background=False)
    good = _publish(seed)
    seed.shutdown()
    set_runtime(None)
    clear_state()

    params = conninfo_to_dict(fresh_db)
    params["port"] = "1"  # porta sem servidor
    bad_url = psycopg.conninfo.make_conninfo(**params)
    rt = runtime_factory(bad_url)
    set_runtime(rt)
    rt.startup(background=False)
    assert rt.loaded is False
    assert rt.last_error and "indisponível" in rt.last_error
    password = params.get("password")
    if password:
        assert password not in rt.last_error
    with TestClient(app) as c:
        assert c.get("/api/health").json()["banco_ok"] is False
        assert c.get("/api/funcionarios/cards").status_code == 200  # API segue no ar
        public_err = c.get("/api/status").json()["persistencia"]["ultimo_erro"]
        assert public_err and "127.0.0.1" not in public_err
        resp = c.post("/api/admin/sync/sgt", headers=ADMIN_HEADERS)
        assert resp.status_code in (200, 503)

    # Recuperação: banco volta (URL válida) e o snapshot é carregado sem perda.
    rt.db.close()
    rt.db = Database(fresh_db, connect_timeout=2.0)
    rt.db.open()
    rt.ensure_loaded(force=True)
    assert rt.loaded and rt.last_error is None
    assert get_state().sync_run_id == good


def test_falha_de_gravacao_preserva_cache_em_memoria(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    real_db = rt.db
    params = conninfo_to_dict(fresh_db)
    params["port"] = "1"
    rt.db = Database(psycopg.conninfo.make_conninfo(**params), connect_timeout=1.0)
    rt.db.open()
    with pytest.raises(DatabaseUnavailable):
        rt.begin_run(source_kind="sgt", source_label="sem banco")
    assert get_state().sync_run_id == good  # consulta continua com os dados anteriores
    rt.db.close()
    rt.db = real_db
    assert _publish(rt) > good  # recuperado com o mesmo runtime


@pytest.mark.skipif(
    not (os.environ.get("TEST_PG_CTL") and os.environ.get("TEST_PG_DATA")),
    reason="queda real do servidor requer TEST_PG_CTL e TEST_PG_DATA",
)
def test_queda_real_do_servidor_e_reconexao(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    pg_ctl, data = os.environ["TEST_PG_CTL"], os.environ["TEST_PG_DATA"]
    port = conninfo_to_dict(fresh_db).get("port") or "5432"
    log = os.path.join(data, "..", "pg_test_restart.log")
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "check": True}
    subprocess.run([pg_ctl, "-D", data, "-m", "fast", "-w", "stop"], **quiet)
    try:
        with pytest.raises(DatabaseUnavailable):
            rt.begin_run(source_kind="sgt", source_label="servidor parado")
        assert get_state().sync_run_id == good
    finally:
        # Saída em arquivo: o postgres herda os handles e manteria um pipe aberto.
        subprocess.run(
            [pg_ctl, "-D", data, "-l", log, "-o", f"-p {port} -c listen_addresses=127.0.0.1", "-w", "start"],
            **quiet,
        )
    # Mesmo pool reconecta após o retorno do servidor (equivalente à retomada do Neon).
    assert _publish(rt) > good
    rt.reload_active()
    assert get_state().sync_run_id > good


# ----------------------------------------------------------- retenção/admin


def test_retencao_mantem_ultimos_snapshots(runtime_factory, fresh_db):
    rt = runtime_factory(db_snapshot_retention=2)
    rt.startup(background=False)
    ids = [_publish(rt, _raw(variant=i)) for i in range(4)]
    remaining = _count(fresh_db, "SELECT count(*) FROM sync_runs WHERE status='succeeded'")
    assert remaining == 2
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == ids[-1]
    assert _count(fresh_db, "SELECT count(*) FROM producao_apropriada WHERE sync_run_id=%s", ids[0]) == 0


def test_limpeza_reversivel_e_reativacao(runtime_factory, fresh_db):
    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    good = _publish(rt)
    with TestClient(app) as c:
        resp = c.delete("/api/admin/data", headers=ADMIN_HEADERS)
        assert resp.status_code == 200 and resp.json()["snapshot_desativado"] == good
        assert c.get("/api/funcionarios/cards").json()["loaded"] is False
        runs = c.get("/api/admin/runs", headers=ADMIN_HEADERS).json()["items"]
        assert runs[0]["id"] == good and runs[0]["is_active"] is False
        resp = c.post(f"/api/admin/runs/{good}/activate", headers=ADMIN_HEADERS)
        assert resp.status_code == 200
        assert c.get("/api/funcionarios/cards").json()["loaded"] is True
        usage = c.get("/api/admin/db", headers=ADMIN_HEADERS).json()["uso"]
        assert usage["database_bytes"] > 0


# ------------------------------------------------------------ backup/restore


def test_backup_e_restauracao_em_banco_limpo(runtime_factory, fresh_db):
    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    _publish(rt)
    before = _cards_view(get_state())
    with TestClient(app) as c:
        resp = c.get("/api/admin/backup", headers=ADMIN_HEADERS)
        assert resp.status_code == 200
        backup_bytes = resp.content
    payload = decode_backup(backup_bytes)
    assert payload["format"] == "gestor-bp-backup"
    assert len(payload["tables"]["producao_apropriada"]) == 6

    # Desastre: esquema inteiro perdido.
    rt.shutdown()
    set_runtime(None)
    clear_state()
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")

    rt2 = runtime_factory()
    set_runtime(rt2)
    rt2.startup(background=False)
    assert not get_state().source_filename
    with TestClient(app) as c:
        resp = c.post(
            "/api/admin/restore",
            headers=ADMIN_HEADERS,
            files={"file": ("backup.json.gz", backup_bytes, "application/gzip")},
        )
        assert resp.status_code == 200, resp.text
    assert _cards_view(get_state()) == before
    # Restauração sobrevive a novo reinício.
    rt2.shutdown()
    set_runtime(None)
    clear_state()
    rt3 = runtime_factory()
    rt3.startup(background=False)
    assert _cards_view(get_state()) == before


def test_restauracao_corrompida_nao_altera_ativo(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    with psycopg.connect(fresh_db) as conn:
        payload = rt.store.export_run(conn)
    cliente_key_idx = snapshot_module._COLUMNS["atendimentos"].index("cliente_key")
    for row in payload["tables"]["atendimentos"]:
        row[cliente_key_idx] = "cliente-inexistente"  # viola a chave estrangeira
    with psycopg.connect(fresh_db) as conn:
        with pytest.raises(Exception):
            rt.store.restore_backup(conn, decode_backup(encode_backup(payload)))
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == good
    assert _count(fresh_db, "SELECT count(*) FROM sync_runs WHERE source_kind='restore' AND status='failed'") == 1
    with pytest.raises(SnapshotValidationError):
        decode_backup(b"\x1f\x8b" + b"lixo")


def _admin_tool():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "tools" / "gestor_admin.py"
    spec = importlib.util.spec_from_file_location("gestor_admin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backup_contem_integridade_e_rejeita_adulteracao(runtime_factory, fresh_db):
    rt = runtime_factory()
    rt.startup(background=False)
    good = _publish(rt)
    with psycopg.connect(fresh_db) as conn:
        payload = rt.store.export_run(conn)
    integrity = payload["integrity"]
    assert integrity["row_counts"] == {t: len(rows) for t, rows in payload["tables"].items()}
    assert set(integrity["row_counts"]) == set(snapshot_module._COLUMNS)
    assert len(integrity["sha256"]) == 64

    horas_idx = snapshot_module._COLUMNS["producao_apropriada"].index("horas")
    tampered = decode_backup(encode_backup(payload))
    tampered["tables"]["producao_apropriada"][0][horas_idx] = 999.0
    missing = decode_backup(encode_backup(payload))
    del missing["tables"]["responsaveis_estimados"]
    truncated = decode_backup(encode_backup(payload))
    truncated["tables"]["producao_apropriada"].pop()
    with psycopg.connect(fresh_db) as conn:
        with pytest.raises(SnapshotValidationError, match="sha256"):
            rt.store.restore_backup(conn, tampered)
        with pytest.raises(SnapshotValidationError, match="incompleto"):
            rt.store.restore_backup(conn, missing)
        with pytest.raises(SnapshotValidationError, match="contagem"):
            rt.store.restore_backup(conn, truncated)
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == good

    # Verificação offline da ferramenta local usa o mesmo critério do servidor.
    admin_tool = _admin_tool()
    summary = admin_tool.verify_backup_bytes(encode_backup(payload))
    assert summary["integridade"] == "verificada"
    assert summary["linhas"] == integrity["row_counts"]
    for bad in (tampered, missing, truncated):
        with pytest.raises(admin_tool.AdminError):
            admin_tool.verify_backup_bytes(encode_backup(bad))
    with pytest.raises(admin_tool.AdminError):
        admin_tool.verify_backup_bytes(encode_backup(payload)[:-20])

    # Backup sem bloco de integridade (formato anterior) continua restaurável.
    legacy = decode_backup(encode_backup(payload))
    del legacy["integrity"]
    with psycopg.connect(fresh_db) as conn:
        restored = rt.store.restore_backup(conn, legacy)
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == restored


def test_retencao_nao_remove_execucoes_com_falha_recentes(runtime_factory, fresh_db):
    rt = runtime_factory(db_snapshot_retention=1)
    rt.startup(background=False)
    _publish(rt, _raw(variant=0))
    failed = rt.begin_run(source_kind="sgt", source_label="falhou")
    rt.fail_run(failed, "falha sintética")
    active = _publish(rt, _raw(variant=1))
    assert _count(fresh_db, "SELECT count(*) FROM sync_runs WHERE status='succeeded'") == 1
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == active
    assert _count(fresh_db, "SELECT count(*) FROM sync_runs WHERE id=%s AND status='failed'", failed) == 1


def test_esquema_mais_novo_bloqueia_gravacoes_e_preserva_dados(runtime_factory, fresh_db):
    seed = runtime_factory()
    seed.startup(background=False)
    good = _publish(seed)
    before = _cards_view(get_state())
    seed.shutdown()
    set_runtime(None)
    clear_state()
    # Versão mais nova da aplicação aplicou a migração 9999; o código atual não a conhece.
    with psycopg.connect(fresh_db) as conn:
        conn.execute("INSERT INTO schema_migrations (version, name) VALUES ('9999', '9999_futura.sql')")
        conn.commit()
    counts_sql = "SELECT (SELECT count(*) FROM sync_runs) * 100000 + (SELECT count(*) FROM producao_apropriada)"
    snapshot_before = _count(fresh_db, counts_sql)

    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    assert rt.read_only and rt.loaded
    assert _cards_view(get_state()) == before  # consulta continua com os dados persistidos
    with TestClient(app) as c:
        assert c.get("/api/status").json()["persistencia"]["somente_leitura"] is True
        writes = [
            ("delete", "/api/admin/data", {}),
            ("post", f"/api/admin/runs/{good}/activate", {}),
            ("post", "/api/admin/restore", {"files": {"file": ("b.json.gz", b"\x1f\x8b", "application/gzip")}}),
            ("post", "/api/admin/import", {"files": {"file": ("a.xlsx", b"PK", "application/octet-stream")}}),
        ]
        for method, path, extra in writes:
            assert getattr(c, method)(path, **extra).status_code == 401, path  # autenticação intacta
            resp = getattr(c, method)(path, headers=ADMIN_HEADERS, **extra)
            assert resp.status_code == 503, (path, resp.text)
        # Leituras administrativas (backup, runs) continuam disponíveis.
        assert c.get("/api/admin/backup", headers=ADMIN_HEADERS).status_code == 200
        assert c.get("/api/funcionarios/cards").json()["loaded"] is True
    with pytest.raises(Exception):
        rt.begin_run(source_kind="sgt", source_label="não deve gravar")
    assert _count(fresh_db, counts_sql) == snapshot_before
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == good


def test_contingencia_somente_leitura_com_banco_real(runtime_factory, fresh_db):
    seed = runtime_factory()
    seed.startup(background=False)
    good = _publish(seed)
    seed.shutdown()
    set_runtime(None)
    clear_state()
    rt = runtime_factory(persistence_read_only=True)
    rt.startup(background=False)
    assert rt.loaded and get_state().sync_run_id == good
    with pytest.raises(Exception, match="PERSISTENCE_READ_ONLY"):
        rt.begin_run(source_kind="sgt", source_label="bloqueada")
    assert _count(fresh_db, "SELECT count(*) FROM sync_runs") == 1


def test_contingencia_somente_leitura_nao_cria_esquema(runtime_factory, fresh_db):
    rt = runtime_factory(persistence_read_only=True)
    rt.startup(background=False)
    assert rt.loaded is False and rt.last_error
    assert _count(fresh_db, "SELECT count(*) FROM pg_tables WHERE schemaname='public'") == 0


def test_health_com_banco_funcional(runtime_factory, fresh_db):
    rt = runtime_factory(db_health_cache_seconds=0.0)
    set_runtime(rt)
    rt.startup(background=False)
    result = rt.check_database()
    assert result["estado"] == "ok" and result["acessivel"] is True
    assert result["latencia_ms"] is not None and result["latencia_ms"] >= 0
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    assert body["banco_configurado"] is True and body["banco_ok"] is True
    assert body["snapshot_carregado"] is True


def test_importacao_excel_persistida(runtime_factory, fresh_db):
    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(["ID", "STATUS", "CONSULTORES", "CNPJ", "RAZÃO SOCIAL", "CLIENTE",
               "PORTE RECEITA", "PORTE CONTRATAÇÃO", "PRODUTO NACIONAL", "DATA DE EXECUÇÃO"])
    ws.append(["A1", "Aceito/Em execução", "Ana Silva", "12.345.678/0001-90", "Empresa Alpha",
               "Alpha", "Micro Empresa", None, "NOVO B+P MANUFATURA ENXUTA", "2026-01-01"])
    buf = io.BytesIO()
    wb.save(buf)
    with TestClient(app) as c:
        resp = c.post(
            "/api/admin/import",
            headers=ADMIN_HEADERS,
            files={"file": ("sintetica.xlsx", buf.getvalue(), "application/octet-stream")},
        )
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["sync_run_id"]
    rt.shutdown()
    set_runtime(None)
    clear_state()
    rt2 = runtime_factory()
    rt2.startup(background=False)
    state = get_state()
    assert state.sync_run_id == run_id and state.source_kind == "excel"
    assert {e.nome for e in state.employees} == {"Ana Silva"}


# ------------------------------------------------------------------ financeiro


def _raw_financeiro() -> SgtRawData:
    from app.services.financeiro import FinanceiroSnapshot, FinAtendimento, FinReceita

    raw = _raw()
    raw.financeiro = FinanceiroSnapshot(
        atendimentos=[
            FinAtendimento(100, "Aceito/Em execução", "869", "NOVO B+P MANUFATURA ENXUTA", None,
                           "10000000000110", "Alfa", "2026-01-20", None, 12000.0, 3000.0, None, False),
            FinAtendimento(300, "Concluído", "873", "SMART FACTORY", "Título", None, None,
                           None, "2026-02-01", None, None, None, None),
        ],
        receitas=[
            FinReceita(1, 100, "2026-02-10", 1000.0, "À vista", None),
            FinReceita(2, 300, None, 250.5, None, "Integração"),
        ],
        fontes={"receita_faturamento": {"estado": "ok", "registros": 2}},
    )
    return raw


def _fin_view(state):
    fin = state.financeiro
    return fin.atendimentos, fin.receitas, fin.fontes


def test_financeiro_persiste_recarrega_e_restaura(runtime_factory, fresh_db):
    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    raw = _raw_financeiro()
    expected = (raw.financeiro.atendimentos, raw.financeiro.receitas, raw.financeiro.fontes)
    run_id = _publish(rt, raw)
    cards_before = _cards_view(get_state())
    assert _count(fresh_db, "SELECT count(*) FROM fin_receitas WHERE sync_run_id=%s", run_id) == 2
    rt.shutdown()
    set_runtime(None)
    clear_state()

    rt2 = runtime_factory()
    set_runtime(rt2)
    rt2.startup(background=False)
    assert _fin_view(get_state()) == expected
    assert _cards_view(get_state()) == cards_before
    with TestClient(app) as c:
        body = c.get("/api/financeiro", params={"inicio": "2026-01-01", "fim": "2026-12-31"}).json()
    assert body["disponivel"] is True and body["receita"]["total"] == 1000.0

    with psycopg.connect(fresh_db) as conn:
        payload = rt2.store.export_run(conn)
    assert set(payload["tables"]) == set(snapshot_module._COLUMNS)
    assert payload["financeiro"]["integrity"]["row_counts"] == {"fin_atendimentos": 2, "fin_receitas": 2}
    admin_tool = _admin_tool()
    assert admin_tool.verify_backup_bytes(encode_backup(payload))["financeiro_linhas"] == {
        "fin_atendimentos": 2,
        "fin_receitas": 2,
    }

    tampered = decode_backup(encode_backup(payload))
    tampered["financeiro"]["tables"]["fin_receitas"][0][3] = 9_999_999.0
    with psycopg.connect(fresh_db) as conn:
        with pytest.raises(SnapshotValidationError, match="financeiro"):
            rt2.store.restore_backup(conn, tampered)
    with pytest.raises(admin_tool.AdminError):
        admin_tool.verify_backup_bytes(encode_backup(tampered))

    with psycopg.connect(fresh_db) as conn:
        restored = rt2.store.restore_backup(conn, decode_backup(encode_backup(payload)))
        assert rt2.store.load_active_state(conn).financeiro is not None
    assert _count(fresh_db, "SELECT count(*) FROM fin_atendimentos WHERE sync_run_id=%s", restored) == 2
    with psycopg.connect(fresh_db) as conn:
        assert _fin_view(rt2.store.load_active_state(conn)) == expected

    # Backup sem bloco financeiro (formato anterior) continua restaurável, sem financeiro.
    legacy = decode_backup(encode_backup(payload))
    del legacy["financeiro"]
    with psycopg.connect(fresh_db) as conn:
        rt2.store.restore_backup(conn, legacy)
        assert rt2.store.load_active_state(conn).financeiro is None


def test_falha_na_gravacao_financeira_preserva_snapshot(runtime_factory, fresh_db):
    from app.services.financeiro import FinAtendimento

    rt = runtime_factory()
    set_runtime(rt)
    rt.startup(background=False)
    raw = _raw_financeiro()
    duplicate = raw.financeiro.atendimentos[0]
    raw.financeiro.atendimentos.append(FinAtendimento(**{**duplicate.__dict__}))  # viola a chave primária
    run_id = _publish(rt, raw)
    assert _count(fresh_db, "SELECT id FROM sync_runs WHERE is_active") == run_id
    assert _count(fresh_db, "SELECT count(*) FROM atendimentos WHERE sync_run_id=%s", run_id) == 3
    assert _count(fresh_db, "SELECT count(*) FROM fin_atendimentos WHERE sync_run_id=%s", run_id) == 0
    with psycopg.connect(fresh_db) as conn:
        state = rt.store.load_active_state(conn)
    assert state.financeiro.fontes["gravacao"]["estado"] == "erro"
    with TestClient(app) as c:
        assert c.get("/api/financeiro").json()["disponivel"] is False
