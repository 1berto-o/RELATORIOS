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
    enrich_attendances_with_clients,
    is_eligible_attendance,
    sync_from_sgt,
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
    other_product = _atd(3, produto="OUTRO PRODUTO", produto_id=1)
    assert is_eligible_attendance(ok) is True
    assert is_eligible_attendance(bad_status) is False
    # Outros produtos entram na carga; o filtro dinâmico ocorre na leitura.
    assert is_eligible_attendance(other_product) is True

    state = build_app_state_from_sgt(
        atendimentos=[ok, bad_status, other_product],
        producao=[
            _prod(1, 1, "Ana", "2026-01-01T10:00:00.000Z"),
            _prod(3, 1, "Ana", "2026-01-02T10:00:00.000Z"),
        ],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    assert state.stats["atendimentos_em_execucao"] == 2
    assert {p.id for p in state.products} >= {"869", "1"}
    all_pids = {
        a.produto_id
        for cards in state.companies_by_employee.values()
        for c in cards
        for a in c.atendimentos
    }
    assert all_pids == {"869", "1"}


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
    assert companies[0].cnpj == "12345678000190"
    assert companies[0].cliente_id == "1"
    assert state.stats["atendimentos_sem_empresa_resolvida"] == 0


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
    assert state.stats["atendimentos_sem_empresa_resolvida"] == 1


def test_nested_cliente_object_and_numeric_id():
    atd = _atd(21, cnpj="11222333000181", razao="Beta Indústria", porte="Micro Empresa")
    atd["cliente"]["id"] = 98765
    state = build_app_state_from_sgt(
        atendimentos=[atd],
        producao=[_prod(21, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    card = state.companies_by_employee[state.employees[0].id][0]
    assert card.nome == "Beta Indústria"
    assert card.cnpj == "11222333000181"
    assert card.cliente_id == "98765"


def test_textual_cliente_id_becomes_company_key_when_no_cnpj():
    atd = _atd(22, cnpj="", razao="Gamma Serviços", porte="Demais")
    atd["cliente"]["id"] = "cli-22"
    atd["cliente"]["cpfcnpj"] = None
    state = build_app_state_from_sgt(
        atendimentos=[atd],
        producao=[_prod(22, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    card = state.companies_by_employee[state.employees[0].id][0]
    assert card.nome == "Gamma Serviços"
    assert card.company_key == "cliente:cli-22"
    assert card.cliente_id == "cli-22"


def test_same_company_multiple_attendances_no_duplicate():
    state = build_app_state_from_sgt(
        atendimentos=[
            _atd(31, cnpj="12345678000190", razao="Empresa Alpha"),
            _atd(32, cnpj="12345678000190", razao="Empresa Alpha"),
        ],
        producao=[
            _prod(31, 1, "Ana", "2026-01-01T10:00:00.000Z"),
            _prod(32, 1, "Ana", "2026-01-02T10:00:00.000Z"),
        ],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    companies = state.companies_by_employee[state.employees[0].id]
    assert len(companies) == 1
    assert {a.atendimento_id for a in companies[0].atendimentos} == {"31", "32"}
    assert state.stats["empresas_distintas"] == 1


def test_same_consultant_multiple_companies():
    state = build_app_state_from_sgt(
        atendimentos=[
            _atd(41, cnpj="11111111000111", razao="Empresa Um"),
            _atd(42, cnpj="22222222000122", razao="Empresa Dois"),
        ],
        producao=[
            _prod(41, 1, "Ana", "2026-01-01T10:00:00.000Z"),
            _prod(42, 1, "Ana", "2026-01-02T10:00:00.000Z"),
        ],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    companies = state.companies_by_employee[state.employees[0].id]
    assert {c.nome for c in companies} == {"Empresa Um", "Empresa Dois"}
    assert state.stats["empresas_distintas"] == 2


def _cliente_payload(
    cid: int | str,
    *,
    cnpj: str = "12345678000190",
    razao: str = "Empresa Alpha",
    porte: str = "Micro Empresa",
) -> dict:
    return {
        "id": cid,
        "cpfcnpj": cnpj,
        "razaosocial": razao,
        "nome": razao,
        "portecliente": {"id": 1, "descricao": porte},
    }


def test_enrich_from_v2_stakeholder_nested_cliente():
    atd = _atd(50)
    atd["cliente"] = None
    atd["proposta"] = {"id": 1, "descricao": "sem-cnpj.pdf"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/integracao-atendimento/v2"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 50,
                            "atendimentoStakeholders": [
                                {
                                    "is_stakeholder_principal": True,
                                    "idAtendimentoStakeholdersClassificacao": {
                                        "descricao": "Empresa Atendida"
                                    },
                                    "idCliente": _cliente_payload(
                                        777, cnpj="99888777000166", razao="Empresa V2"
                                    ),
                                },
                                {
                                    "is_stakeholder_principal": False,
                                    "idAtendimentoStakeholdersClassificacao": {
                                        "descricao": "Cliente"
                                    },
                                    "idCliente": _cliente_payload(
                                        1, cnpj="00000000000191", razao="Outro"
                                    ),
                                },
                            ],
                        }
                    ],
                    "meta": {"totalPages": 1, "totalItems": 1},
                },
            )
        raise AssertionError(f"unexpected path {path}")

    client = SgtClient("token", transport=httpx.MockTransport(handler))
    stats = enrich_attendances_with_clients(client, [atd])
    assert stats["clientes_enriquecidos"] == 1
    assert atd["cliente"]["razaosocial"] == "Empresa V2"
    assert atd["cliente"]["cpfcnpj"] == "99888777000166"

    state = build_app_state_from_sgt(
        atendimentos=[atd],
        producao=[_prod(50, 1, "Ana", "2026-01-01T10:00:00.000Z")],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    card = state.companies_by_employee[state.employees[0].id][0]
    assert card.nome == "Empresa V2"
    assert card.cnpj == "99888777000166"
    assert card.porte == "Micro Empresa"


def test_enrich_from_proposta_cnpj_and_client_api():
    atd = _atd(51)
    atd["cliente"] = None
    atd["proposta"] = {"id": 9, "descricao": "12345678000190_CNPJ.pdf"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/integracao-atendimento/v2"):
            return httpx.Response(
                200,
                json={"data": [{"id": 51, "atendimentoStakeholders": []}], "meta": {}},
            )
        if path.endswith("/integracao-cliente"):
            assert request.url.params.get("filter.cpfcnpj") == "$eq:12345678000190"
            return httpx.Response(
                200,
                json={
                    "data": [_cliente_payload(55, porte="Pequeno Porte")],
                    "meta": {"totalItems": 1, "totalPages": 1},
                },
            )
        raise AssertionError(path)

    client = SgtClient("token", transport=httpx.MockTransport(handler))
    stats = enrich_attendances_with_clients(client, [atd])
    assert stats["clientes_enriquecidos"] == 1
    assert atd["cliente"]["id"] == 55
    assert atd["cliente"]["portecliente"]["descricao"] == "Pequeno Porte"


def test_enrich_from_numeric_and_textual_client_id_filters():
    atd_num = _atd(60)
    atd_num["cliente"] = None
    atd_num["idcliente"] = 101
    atd_txt = _atd(61)
    atd_txt["cliente"] = None
    atd_txt["id_cliente"] = "202"

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/integracao-atendimento/v2"):
            return httpx.Response(200, json={"data": [], "meta": {}})
        if path.endswith("/integracao-cliente"):
            filt = request.url.params.get("filter.id")
            seen.append(filt or "")
            cid = filt.split(":")[-1]
            return httpx.Response(
                200,
                json={
                    "data": [
                        _cliente_payload(
                            cid,
                            cnpj=f"{str(cid).zfill(8)}000191"[:14],
                            razao=f"Empresa {cid}",
                        )
                    ],
                    "meta": {"totalItems": 1},
                },
            )
        raise AssertionError(path)

    client = SgtClient("token", transport=httpx.MockTransport(handler))
    stats = enrich_attendances_with_clients(client, [atd_num, atd_txt])
    assert stats["clientes_enriquecidos"] == 2
    assert "$eq:101" in seen and "$eq:202" in seen
    assert atd_num["cliente"]["razaosocial"] == "Empresa 101"
    assert atd_txt["cliente"]["razaosocial"] == "Empresa 202"


def test_enrich_client_not_found_keeps_unresolved():
    atd = _atd(70)
    atd["cliente"] = None
    atd["proposta"] = {"descricao": "arquivo.pdf"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/integracao-atendimento/v2"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 70,
                            "atendimentoStakeholders": [
                                {
                                    "idCliente": {"id": 999},
                                    "idAtendimentoStakeholdersClassificacao": {
                                        "descricao": "Empresa Atendida"
                                    },
                                    "is_stakeholder_principal": True,
                                }
                            ],
                        }
                    ],
                    "meta": {},
                },
            )
        if request.url.path.endswith("/integracao-cliente"):
            return httpx.Response(200, json={"data": [], "meta": {"totalItems": 0}})
        raise AssertionError(request.url.path)

    client = SgtClient("token", transport=httpx.MockTransport(handler))
    stats = enrich_attendances_with_clients(client, [atd])
    assert stats["clientes_enriquecidos"] == 0
    assert stats["clientes_pendentes"] == 1
    assert atd.get("cliente") in (None, {})


def test_sync_from_sgt_enriches_and_keeps_background_contract(monkeypatch):
    pages = {
        "/integracao-atendimento/v1": {
            "data": [
                {
                    **_atd(80),
                    "cliente": None,
                    "proposta": {"id": 1, "descricao": "12345678000190_CNPJ.pdf"},
                }
            ],
            "meta": {"totalPages": 1, "totalItems": 1},
        },
        "/integracao-producao-apropriada": {
            "data": [_prod(80, 1, "Ana Silva", "2026-01-01T10:00:00.000Z")],
            "meta": {"totalPages": 1, "totalItems": 1},
        },
        "/integracao-atendimento/v2": {
            "data": [{"id": 80, "atendimentoStakeholders": []}],
            "meta": {"totalPages": 1},
        },
        "/integracao-cliente": {
            "data": [_cliente_payload(55, razao="Empresa Sync", porte="Micro Empresa")],
            "meta": {"totalItems": 1, "totalPages": 1},
        },
        "/integracao-produto-nacional": {
            "data": [
                {
                    "id": 869,
                    "descricao": "NOVO B+P MANUFATURA ENXUTA",
                    "isativo": True,
                    "isbasenacional": True,
                    "codigodn": "412155",
                },
                {
                    "id": 870,
                    "descricao": "NOVO B+P EFICIÊNCIA ENERGÉTICA",
                    "isativo": True,
                    "isbasenacional": True,
                    "codigodn": "412156",
                },
            ],
            "meta": {"totalPages": 1, "totalItems": 2},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, payload in pages.items():
            if request.url.path.endswith(suffix):
                return httpx.Response(200, json=payload)
        raise AssertionError(request.url.path)

    client = SgtClient("token", transport=httpx.MockTransport(handler))
    progress: list[str] = []
    state = sync_from_sgt(client, on_progress=progress.append)
    assert state.stats["atendimentos_em_execucao"] == 1
    assert state.stats["empresas_distintas"] == 1
    assert state.stats["clientes_enriquecidos"] == 1
    assert state.stats["atendimentos_sem_empresa_resolvida"] == 0
    assert state.stats["produtos"] >= 1
    assert any(p.id == "869" for p in state.products)
    card = state.companies_by_employee[state.employees[0].id][0]
    assert card.nome == "Empresa Sync"
    assert card.cnpj == "12345678000190"
    assert card.atendimentos[0].produto_id == "869"
    assert any("Produtos nacionais" in msg for msg in progress)
    assert any("Resolvendo empresas" in msg for msg in progress)
    assert progress[-1] == "Sincronização concluída"


def test_company_serialization_exposes_cnpj(client: TestClient):
    from app.services.simple_store import (
        AppState,
        AttendanceDetail,
        CompanyCard,
        EmployeeCard,
        set_state,
    )

    clear_state()
    set_state(
        AppState(
            source_filename="SGT API",
            source_kind="sgt",
            synced_at="2026-01-01T00:00:00+00:00",
            employees=[EmployeeCard(id="ana", nome="Ana")],
            companies_by_employee={
                "ana": [
                    CompanyCard(
                        company_key="12345678000190",
                        nome="Empresa Alpha",
                        porte="Micro Empresa",
                        shared=False,
                        cnpj="12345678000190",
                        cliente_id="55",
                        atendimentos=[
                            AttendanceDetail(
                                atendimento_id="1",
                                porte="Micro Empresa",
                                data_execucao="2026-01-10",
                                status="Aceito/Em execução",
                                produto_nacional="NOVO B+P MANUFATURA ENXUTA",
                            )
                        ],
                    )
                ]
            },
            company_index={},
            stats={},
        )
    )
    emp = client.get("/api/funcionarios/ana/empresas").json()["items"][0]
    assert emp["nome"] == "Empresa Alpha"
    assert emp["cnpj"] == "12345678000190"
    assert emp["cliente_id"] == "55"
    assert emp["porte"] == "Micro Empresa"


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

    from app.services.sgt_sync import SgtRawData

    def fake_collect(sgt_client, on_progress=None):
        if on_progress:
            on_progress("mock")
        return SgtRawData(
            atendimentos=[_atd(1)],
            producao=[
                _prod(1, 1, "Ana Silva", "2026-01-01T10:00:00.000Z"),
                _prod(1, 2, "Bruno Costa", "2026-01-02T10:00:00.000Z"),
            ],
            api_products=[],
            enrich_stats={},
        )

    monkeypatch.setattr("app.api.admin_routes.collect_sgt_data", fake_collect)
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
    # Simula execução sem heartbeat (updated_at antigo).
    stale = datetime.now(timezone.utc) - timedelta(seconds=10)
    guard._started_at = stale  # noqa: SLF001
    guard._updated_at = stale  # noqa: SLF001
    assert guard.snapshot().running is True
    assert guard.try_acquire(progress="reclaimed") is True
    assert guard.snapshot().progress == "reclaimed"
    guard.release()
    assert guard.snapshot().running is False


def test_sync_guard_stale_execution_cannot_release_current():
    from app.services.sync_guard import SyncGuard
    from datetime import datetime, timedelta, timezone

    guard = SyncGuard(max_age_seconds=10.0)
    first = guard.acquire(progress="first")
    stale = datetime.now(timezone.utc) - timedelta(seconds=11)
    guard._updated_at = stale  # noqa: SLF001
    second = guard.acquire(progress="second")
    assert first is not None and second is not None and second != first
    # Thread abandonada termina depois: não pode liberar nem alterar a execução atual.
    guard.heartbeat("velha", execution_id=first)
    assert guard.release(error="velha", execution_id=first) is False
    snap = guard.snapshot()
    assert snap.running is True and snap.progress == "second"
    assert guard.is_current(second) and not guard.is_current(first)
    assert guard.release(execution_id=second) is True
    assert guard.snapshot().running is False


def test_status_exposes_sgt_flags(client: TestClient, monkeypatch):
    monkeypatch.setenv("SGT_INTEGRATION_TOKEN", "x")
    get_settings.cache_clear()
    st = client.get("/api/status").json()
    assert st["sgt_configured"] is True
    assert "shared_memory" in st
    assert "sync_running" in st
