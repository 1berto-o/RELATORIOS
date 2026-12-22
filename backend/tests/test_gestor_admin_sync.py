"""Rotina de sincronização da ferramenta administrativa (usada pelo agendamento do GitHub Actions).

A API é simulada: nenhum acesso de rede, nenhum segredo real.
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

import pytest


def _load_tool():
    path = Path(__file__).resolve().parents[2] / "tools" / "gestor_admin.py"
    spec = importlib.util.spec_from_file_location("gestor_admin_sync_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def tool(monkeypatch, tmp_path):
    module = _load_tool()
    monkeypatch.setattr(module, "_wake", lambda: None)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    monkeypatch.setenv("GESTOR_ADMIN_TOKEN", "t" * 40)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    return module


def _args(**kw):
    base = {"wait": True, "timeout": 60, "skip_if_running": False}
    base.update(kw)
    return argparse.Namespace(**base)


OLD = {"sync_running": False, "synced_at": "2026-12-22T03:23:12+00:00", "sync_run_id": 1, "sync_last_error": None}


def _fake(monkeypatch, tool, statuses, post=None):
    """Primeiro GET devolve o estado anterior; os seguintes seguem `statuses`."""
    calls = {"post": 0, "get": 0}
    queue = list(statuses)

    def fake_request(method, path, **_kw):
        if method == "POST":
            calls["post"] += 1
            if isinstance(post, Exception):
                raise post
            return {"message": "Sincronização SGT iniciada em segundo plano."}
        calls["get"] += 1
        if calls["get"] == 1:
            return dict(OLD)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(tool, "_request", fake_request)
    return calls


def test_sucesso_registra_inicio_termino_duracao_e_resultado(tool, monkeypatch, capsys, tmp_path):
    done = {
        "sync_running": False,
        "synced_at": "2026-12-22T09:20:00+00:00",
        "sync_run_id": 2,
        "sync_last_error": None,
        "stats": {"atendimentos_em_execucao": 116, "producao_lancamentos": 37327},
    }
    _fake(monkeypatch, tool, [{"sync_running": True, "sync_progress": "Coletando…"}, done])
    tool.cmd_sync(_args())
    out = capsys.readouterr().out
    for marker in ("Início:", "Término:", "Duração:", "Resultado: sucesso", "snapshot 2", "116 atendimentos"):
        assert marker in out
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "| sucesso |" in summary
    assert "t" * 40 not in out + summary


def test_falha_do_backend_preserva_dados_e_retorna_erro(tool, monkeypatch, capsys):
    failed = dict(OLD, sync_last_error="Falha na API SGT.")
    _fake(monkeypatch, tool, [failed])
    with pytest.raises(tool.AdminError, match="Dados anteriores preservados"):
        tool.cmd_sync(_args())
    assert "Resultado: falha" in capsys.readouterr().out


def test_termino_sem_novo_snapshot_e_falha(tool, monkeypatch):
    # Ex.: o serviço reiniciou durante a coleta: sem erro registrado e sem snapshot novo.
    _fake(monkeypatch, tool, [{"sync_running": True}, dict(OLD)])
    with pytest.raises(tool.AdminError, match="sem publicar um novo snapshot"):
        tool.cmd_sync(_args())


def test_execucao_simultanea_e_ignorada_sem_erro(tool, monkeypatch, capsys):
    busy = tool.AdminError("HTTP 409: Já existe uma sincronização SGT em andamento.")
    calls = _fake(monkeypatch, tool, [dict(OLD)], post=busy)
    tool.cmd_sync(_args(skip_if_running=True))
    assert calls["post"] == 1
    assert "Resultado: ignorada" in capsys.readouterr().out


def test_execucao_simultanea_sem_flag_continua_sendo_erro(tool, monkeypatch):
    busy = tool.AdminError("HTTP 409: Já existe uma sincronização SGT em andamento.")
    _fake(monkeypatch, tool, [dict(OLD)], post=busy)
    with pytest.raises(tool.AdminError, match="HTTP 409"):
        tool.cmd_sync(_args())


def test_falhas_transitorias_de_consulta_sao_toleradas(tool, monkeypatch, capsys):
    done = dict(OLD, synced_at="2026-12-22T09:20:00+00:00", sync_run_id=2)
    blip = tool.AdminError("Falha de conexão com a API: timed out")
    _fake(monkeypatch, tool, [blip, blip, {"sync_running": True}, done])
    tool.cmd_sync(_args())
    assert "Resultado: sucesso" in capsys.readouterr().out


def test_api_indisponivel_por_muito_tempo_e_falha(tool, monkeypatch):
    blip = tool.AdminError("Falha de conexão com a API: timed out")
    _fake(monkeypatch, tool, [blip])
    with pytest.raises(tool.AdminError, match="deixou de responder"):
        tool.cmd_sync(_args())


def test_erro_de_autorizacao_nao_e_mascarado(tool, monkeypatch):
    _fake(monkeypatch, tool, [dict(OLD)], post=tool.AdminError("HTTP 401: Não autorizado."))
    with pytest.raises(tool.AdminError, match="HTTP 401"):
        tool.cmd_sync(_args(skip_if_running=True))
