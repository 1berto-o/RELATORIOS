"""Testes da integração SGT: vínculo atendimento ↔ consultores."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.services.sgt_client import SgtAuthError, SgtClient
from app.services.sgt_sync import (
    build_app_state_from_sgt,
    build_attendance_consultant_index,
    is_eligible_attendance,
)
from app.services.simple_store import UNASSIGNED_EMPLOYEE_ID, clear_state


def _atd(
    atd_id: int,
    *,
    status: str = "Aceito/Em execução",
    produto: str = "NOVO B+P MANUFATURA ENXUTA",
    produto_id: int = 869,
    cnpj: str = "12345678000190",
    razao: str = "Empresa Alpha",
    porte: str = "Micro Empresa",
    data_execucao: str = "2026-01-10T12:00:00.000Z",
) -> dict:
    return {
        "id": atd_id,
        "dataexecucao": data_execucao,
        "dataemissao": "2025-12-01",
        "datanegociacao": "2025-12-05T10:00:00.000Z",
        "dataaceitacao": "2025-12-08T10:00:00.000Z",
        "atendimentostatus": {"id": 8, "chave": "emexecucao", "descricao": status},
        "produtoregional": {
            "id": 1,
            "nome": produto,
            "produtonacional": {"id": produto_id, "descricao": produto},
        },
        "cliente": {
            "id": 1,
            "cpfcnpj": cnpj,
            "razaosocial": razao,
            "nome": razao,
            "portecliente": {"id": 1, "descricao": porte},
        },
    }


def _prod(atd_id: int, colab_id: int, nome: str, when: str) -> dict:
    return {
        "id": atd_id * 1000 + colab_id,
        "idatendimento": atd_id,
        "idcolaborador": colab_id,
        "datadeapropriacao": when,
        "idcolaborador2": {"id": colab_id, "nome": nome},
        "atendimento": {"id": atd_id},
    }


def test_single_consultant_link():
    index = build_attendance_consultant_index(
        [_prod(10, 1, "Ana", "2026-01-01T10:00:00.000Z")]
    )
    assert index[10].colaborador_ids == {1}
    assert index[10].last_colaborador_id == 1


def test_multiple_consultants_preserved():
    rows = [
        _prod(10, 1, "Ana", "2026-01-01T10:00:00.000Z"),
        _prod(10, 2, "Bruno", "2026-01-02T10:00:00.000Z"),
        _prod(10, 3, "Carla", "2026-01-03T10:00:00.000Z"),
    ]
    index = build_attendance_consultant_index(rows)
    assert index[10].colaborador_ids == {1, 2, 3}
    assert index[10].last_colaborador_id == 3
    assert index[10].last_launched_at is not None


def test_duplicate_launches_same_consultant_deduped():
    rows = [
        _prod(10, 1, "Ana", "2026-01-01T10:00:00.000Z"),
        _prod(10, 1, "Ana", "2026-01-05T10:00:00.000Z"),
    ]
    index = build_attendance_consultant_index(rows)
    assert index[10].colaborador_ids == {1}
    assert index[10].launch_count == 2
    assert index[10].last_colaborador_id == 1


def test_last_launch_uses_timestamp_not_list_order():
    rows = [
        _prod(10, 2, "Bruno", "2026-01-10T10:00:00.000Z"),
        _prod(10, 1, "Ana", "2026-01-20T10:00:00.000Z"),
        _prod(10, 3, "Carla", "2026-01-15T10:00:00.000Z"),
    ]
    # Ordem da lista ≠ ordem cronológica
    index = build_attendance_consultant_index(rows)
    assert index[10].last_colaborador_id == 1


def test_attendance_without_production_is_unassigned():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(99)],
        producao=[],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    assert any(e.id == UNASSIGNED_EMPLOYEE_ID for e in state.employees)
    unassigned = state.companies_by_employee[UNASSIGNED_EMPLOYEE_ID]
    assert len(unassigned) == 1
    assert unassigned[0].atendimentos[0].sem_consultor is True
    assert state.stats["atendimentos_sem_consultor"] == 1


def test_multi_consultant_same_company_no_duplicate_company_count():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(10)],
        producao=[
            _prod(10, 1, "Ana Silva", "2026-01-01T10:00:00.000Z"),
            _prod(10, 2, "Bruno Costa", "2026-01-02T10:00:00.000Z"),
        ],
        colaboradores=[
            {"id": 1, "nome": "Ana Silva"},
            {"id": 2, "nome": "Bruno Costa"},
        ],
    )
    # Visão principal apenas pelo responsável estimado (último lançamento = Bruno).
    nomes = {e.nome for e in state.employees}
    assert nomes == {"Bruno Costa"}
    companies = state.companies_by_employee[state.employees[0].id]
    assert len(companies) == 1
    atd = companies[0].atendimentos[0]
    assert atd.responsavel_estimado_nome == "Bruno Costa"
    assert {p.nome for p in atd.participantes} == {"Ana Silva"}
    assert atd.shared is True
    assert companies[0].shared is True
    assert state.stats["empresas_distintas"] == 1


def test_no_reliable_launch_date_goes_unassigned():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(11)],
        producao=[
            {
                "id": 1,
                "idatendimento": 11,
                "idcolaborador": 1,
                "datadeapropriacao": None,
                "idcolaborador2": {"id": 1, "nome": "Ana"},
            }
        ],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    assert any(e.id == UNASSIGNED_EMPLOYEE_ID for e in state.employees)
    atd = state.companies_by_employee[UNASSIGNED_EMPLOYEE_ID][0].atendimentos[0]
    assert atd.sem_consultor is True
    assert atd.responsavel_estimado_id is None
    assert {p.nome for p in atd.participantes} == {"Ana"}


def test_status_and_product_filters():
    ok = _atd(1)
    bad_status = _atd(2, status="Concluído")
    bad_product = _atd(3, produto="OUTRO PRODUTO", produto_id=1)
    assert is_eligible_attendance(ok) is True
    assert is_eligible_attendance(bad_status) is False
    assert is_eligible_attendance(bad_product) is False

    state = build_app_state_from_sgt(
        atendimentos=[ok, bad_status, bad_product],
        producao=[_prod(1, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    assert state.stats["atendimentos_em_execucao"] == 1


def test_company_association_and_porte():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(1, porte="Pequeno Porte")],
        producao=[_prod(1, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    companies = state.companies_by_employee[state.employees[0].id]
    assert companies[0].nome == "Empresa Alpha"
    assert companies[0].porte == "Pequeno Porte"
    assert companies[0].company_key == "12345678000190"


def test_optional_fields_missing():
    atd = {
        "id": 7,
        "atendimentostatus": {"descricao": "Aceito/Em execução"},
        "produtoregional": {
            "produtonacional": {"id": 870, "descricao": "NOVO B+P EFICIÊNCIA ENERGÉTICA"}
        },
        "cliente": {"cpfcnpj": None, "razaosocial": None, "nome": None},
    }
    state = build_app_state_from_sgt(
        atendimentos=[atd],
        producao=[_prod(7, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    card = state.companies_by_employee[state.employees[0].id][0]
    assert card.nome == "Empresa não informada"
    assert card.atendimentos[0].data_execucao is None


def test_pagination_client(monkeypatch):
    pages = {
        1: {
            "data": [{"id": 1}, {"id": 2}],
            "meta": {"totalPages": 2, "currentPage": 1, "itemsPerPage": 2, "totalItems": 3},
        },
        2: {
            "data": [{"id": 3}],
            "meta": {"totalPages": 2, "currentPage": 2, "itemsPerPage": 2, "totalItems": 3},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json=pages[page])

    transport = httpx.MockTransport(handler)
    client = SgtClient("dummy-token", transport=transport, page_limit=2)
    items = client.iter_pages("/integracao-atendimento/v1")
    assert [i["id"] for i in items] == [1, 2, 3]


def test_auth_failure(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Token inválido."})

    transport = httpx.MockTransport(handler)
    client = SgtClient("bad-token", transport=transport)
    with pytest.raises(SgtAuthError):
        client.get_json("/integracao-atendimento/v1", {"page": 1, "limit": 1})


def test_api_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    transport = httpx.MockTransport(handler)
    client = SgtClient("token", transport=transport)
    from app.services.sgt_client import SgtApiError

    with pytest.raises(SgtApiError):
        client.get_json("/integracao-atendimento/v1")


def test_sync_endpoint_requires_token(client: TestClient):
    get_settings.cache_clear()
    resp = client.post("/api/sync/sgt")
    assert resp.status_code == 503
    assert "SGT_INTEGRATION_TOKEN" in resp.json()["detail"]


def test_sync_endpoint_with_mock(monkeypatch, client: TestClient):
    monkeypatch.setenv("SGT_INTEGRATION_TOKEN", "test-token-value")
    get_settings.cache_clear()

    def fake_sync(sgt_client, on_progress=None):
        if on_progress:
            on_progress("mock")
        return build_app_state_from_sgt(
            atendimentos=[_atd(1)],
            producao=[
                _prod(1, 1, "Ana Silva", "2026-01-01T10:00:00.000Z"),
                _prod(1, 2, "Bruno Costa", "2026-01-02T10:00:00.000Z"),
            ],
            colaboradores=[
                {"id": 1, "nome": "Ana Silva"},
                {"id": 2, "nome": "Bruno Costa"},
            ],
        )

    monkeypatch.setattr("app.api.simple_routes.sync_from_sgt", fake_sync)
    clear_state()
    from app.services.sync_guard import sync_guard

    sync_guard.release()
    resp = client.post("/api/sync/sgt")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body.get("accepted") is True

    # Aguarda job em background.
    for _ in range(50):
        st = client.get("/api/status").json()
        if not st.get("sync_running"):
            break
        time.sleep(0.05)
    else:
        raise AssertionError("sync background não concluiu a tempo")

    assert st["loaded"] is True
    assert st["source_kind"] == "sgt"
    assert st["stats"]["atendimentos_em_execucao"] == 1

    funcs = client.get("/api/funcionarios").json()["items"]
    assert {f["nome"] for f in funcs} == {"Bruno Costa"}
    bruno = next(f for f in funcs if f["nome"] == "Bruno Costa")
    assert bruno["empresas_count"] == 1
    emp = client.get(f"/api/funcionarios/{bruno['id']}/empresas").json()["items"]
    assert emp[0]["shared"] is True
    atd = emp[0]["atendimentos"][0]
    assert atd["shared"] is True
    assert atd["responsavel_estimado_nome"] == "Bruno Costa"
    assert {p["nome"] for p in atd["participantes"]} == {"Ana Silva"}


def test_sync_guard_reclaims_stale_lock():
    from app.services.sync_guard import SyncGuard
    from datetime import datetime, timedelta, timezone

    guard = SyncGuard(max_age_seconds=10.0)
    assert guard.try_acquire(progress="first") is True
    assert guard.try_acquire(progress="second") is False
    # Simula execução antiga (força started_at no passado).
    guard._started_at = datetime.now(timezone.utc) - timedelta(seconds=10)  # noqa: SLF001
    assert guard.snapshot().running is True
    assert guard.try_acquire(progress="reclaimed") is True
    assert guard.snapshot().progress == "reclaimed"
    guard.release()
    assert guard.snapshot().running is False


def test_status_exposes_sgt_flags(client: TestClient, monkeypatch):
    monkeypatch.setenv("SGT_INTEGRATION_TOKEN", "x")
    get_settings.cache_clear()
    st = client.get("/api/status").json()
    assert st["sgt_configured"] is True
    assert "shared_memory" in st
    assert "sync_running" in st
