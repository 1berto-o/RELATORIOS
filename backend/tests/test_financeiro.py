"""Área Financeiro: coleta no SGT (somente dados sintéticos), agregação e rota pública."""

from __future__ import annotations

from datetime import date

import httpx
from fastapi.testclient import TestClient

from app.services.financeiro import (
    FinanceiroSnapshot,
    FinAtendimento,
    FinReceita,
    build_financeiro_payload,
    collect_financeiro,
    fin_receita_from_raw,
    parse_valor,
)
from app.services.product_catalog import ProductInfo
from app.services.sgt_client import SgtClient
from app.services.sgt_sync import SgtRawData, build_state_from_raw
from app.services.simple_store import set_state
from test_sgt_sync import _atd

BP = "NOVO B+P MANUFATURA ENXUTA"
PRODUCTS = [ProductInfo(id="869", nome=BP, isativo=True, isbasenacional=True, codigodn="412155", categoria=None)]


def _fin_atd(atd_id: int, **values) -> dict:
    atd = _atd(atd_id, **{k: v for k, v in values.items() if k in {"status", "produto", "produto_id", "cnpj", "razao"}})
    for key in ("vlrfinanceiro", "vlreconomico", "numerodereceitaestimada", "isvalorhora"):
        if key in values:
            atd[key] = values[key]
    return atd


def test_parse_valor_formatos():
    assert parse_valor(1500) == 1500.0
    assert parse_valor("1234.5") == 1234.5
    assert parse_valor("R$ 1.234,56") == 1234.56
    assert parse_valor("") is None
    assert parse_valor(None) is None
    assert parse_valor(True) is None
    assert parse_valor("abc") is None


def test_receita_normalizada_pelo_esquema_documentado():
    item = fin_receita_from_raw(
        {
            "id": 7,
            "id_atendimento": {"id": 100},
            "data": "2026-03-15",
            "valor": "2500.00",
            "id_condicaopagamento": {"id": 1, "descricao": "À vista"},
            "origem": {"id": 2, "descricao": "Integração"},
        }
    )
    assert item == FinReceita(
        receita_id=7,
        atendimento_id=100,
        data="2026-03-15",
        valor=2500.0,
        condicao_pagamento="À vista",
        origem="Integração",
    )
    assert fin_receita_from_raw({"id": 8, "id_atendimento": 101, "valor": 1}).atendimento_id == 101
    assert fin_receita_from_raw({"id": 9, "valor": 1}) is None


def _handler(receita_status: int = 200):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path.endswith("/integracao-receita-faturamento"):
            if receita_status != 200:
                return httpx.Response(receita_status, json={"message": "Forbidden"})
            assert request.url.params["filter.atendimento.produtoregional.produtonacional.id"] == "$in:869"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": 1, "id_atendimento": 100, "data": "2026-02-10", "valor": 1000},
                        {"id": 2, "id_atendimento": 100, "data": "2026-03-05", "valor": 500.5},
                        {"id": 3, "id_atendimento": 999, "data": "2026-03-05", "valor": 70},
                    ],
                    "meta": {"totalPages": 1, "totalItems": 3},
                },
            )
        if path.endswith("/integracao-atendimento/atd-receita"):
            return httpx.Response(200, json={"data": [{"idatendimento": 100, "valor": 1}], "meta": {"totalItems": 1}})
        raise AssertionError(path)

    return handler, calls


def _atendimentos_raw() -> list[dict]:
    return [
        _fin_atd(100, vlrfinanceiro=12000, vlreconomico="3.000,00", isvalorhora=False),
        _fin_atd(101, status="Concluído", vlrfinanceiro=None),
        _fin_atd(500, produto="OUTRO SERVIÇO", produto_id=1, vlrfinanceiro=999999),
    ]


def test_coleta_separa_valores_receita_e_escopo():
    handler, calls = _handler()
    client = SgtClient("token", transport=httpx.MockTransport(handler))
    snap = collect_financeiro(client, _atendimentos_raw(), PRODUCTS)

    assert [a.atendimento_id for a in snap.atendimentos] == [100, 101]
    atd = snap.atendimentos[0]
    assert (atd.vlr_financeiro, atd.vlr_economico, atd.valor_hora) == (12000.0, 3000.0, False)
    assert atd.empresa_nome == "Empresa Alpha"
    assert [r.receita_id for r in snap.receitas] == [1, 2]

    receita = snap.fontes["receita_faturamento"]
    assert receita["estado"] == "ok"
    assert receita["registros"] == 2
    assert receita["fora_do_escopo"] == 1
    assert receita["campos"]["valor"] == "numero"
    assert snap.fontes["atendimento_valores"]["preenchidos"]["vlrfinanceiro"] == 1
    assert snap.fontes["atd_receita"]["uso"] == "diagnostico"
    assert snap.fontes["atd_receita"]["campos"] == {"idatendimento": "numero", "valor": "numero"}
    assert all("authorization" in {k.lower() for k in c.headers} for c in calls)


def test_coleta_sem_permissao_nao_interrompe():
    handler, _calls = _handler(receita_status=403)
    client = SgtClient("token", transport=httpx.MockTransport(handler))
    snap = collect_financeiro(client, _atendimentos_raw(), PRODUCTS)
    assert snap.fontes["receita_faturamento"]["estado"] == "sem_permissao"
    assert snap.receitas == []
    assert len(snap.atendimentos) == 2


def _state_com_financeiro(fin: FinanceiroSnapshot | None):
    raw = SgtRawData(
        atendimentos=[_atd(100), _atd(101, status="Concluído")],
        producao=[],
        api_products=PRODUCTS,
        enrich_stats={},
        financeiro=fin,
    )
    state = build_state_from_raw(raw)
    state.synced_at = "2026-04-01T10:00:00+00:00"
    return state


def _fin(atd_id: int, *, status="Aceito/Em execução", empresa="Empresa Alpha", aceite="2026-01-20", vf=None, ve=None, est=None):
    return FinAtendimento(
        atendimento_id=atd_id,
        status=status,
        produto_id="869",
        produto_nome=BP,
        titulo=None,
        empresa_key=empresa and empresa.upper(),
        empresa_nome=empresa,
        data_aceitacao=aceite,
        data_conclusao=None,
        vlr_financeiro=vf,
        vlr_economico=ve,
        receita_estimada=est,
        valor_hora=None,
    )


def _snapshot() -> FinanceiroSnapshot:
    return FinanceiroSnapshot(
        atendimentos=[
            _fin(100, vf=12000.0, ve=3000.0),
            _fin(101, status="Concluído", empresa=None, aceite="2025-11-02", vf=8000.0),
        ],
        receitas=[
            FinReceita(1, 100, "2026-01-10", 1000.0, "À vista", None),
            FinReceita(2, 100, "2026-03-05", 500.5, "À vista", None),
            FinReceita(3, 101, "2025-12-01", 300.0, None, None),
            FinReceita(4, 101, None, 50.0, None, None),
        ],
        fontes={"receita_faturamento": {"estado": "ok", "registros": 4}},
    )


def test_payload_agrega_por_periodo_cr_projeto_e_empresa():
    state = _state_com_financeiro(_snapshot())
    payload = build_financeiro_payload(
        state, selected_group_ids=None, selected_product_ids=None, inicio=date(2026, 1, 1), fim=date(2026, 3, 31)
    )
    receita = payload["receita"]
    assert payload["disponivel"] is True
    assert receita["total"] == 1500.5
    assert receita["registros"] == 2
    assert [p["valor"] for p in receita["serie"]] == [1000.0, 0.0, 500.5]
    assert [p["mes"] for p in receita["serie"]] == ["2026-01", "2026-02", "2026-03"]
    assert receita["por_projeto"][0] == {"id": "869", "nome": BP, "valor": 1500.5, "registros": 2, "atendimentos": 1}
    assert {g["id"] for g in receita["por_grupo"]} >= {"bp"}
    assert receita["por_empresa"][0]["nome"] == "Empresa Alpha"
    assert receita["sem_empresa_valor"] == 0.0
    assert receita["maiores_atendimentos"][0]["ultima_data"] == "2026-03-05"

    valores = payload["valor_atendimentos"]
    assert valores["atendimentos"] == 2
    assert valores["aceitos_no_periodo"]["atendimentos"] == 1
    assert valores["aceitos_no_periodo"]["vlr_financeiro"] == 12000.0
    assert valores["aceitos_no_periodo"]["vlr_economico"] == 3000.0

    sem_periodo = build_financeiro_payload(
        state, selected_group_ids=None, selected_product_ids=None, inicio=None, fim=None
    )["receita"]
    # Registro sem data fica fora do total e da série; só é contado à parte.
    assert sem_periodo["total"] == 1800.5
    assert sum(p["valor"] for p in sem_periodo["serie"]) == 1800.5
    assert sem_periodo["registros_sem_data"] == 1
    assert sem_periodo["sem_empresa_valor"] == 300.0


def test_diagnostico_da_receita_estimada():
    snap = _snapshot()
    snap.atendimentos[0].receita_estimada = 1500.5  # igual à soma registrada do atendimento 100
    snap.atendimentos[1].receita_estimada = 3.0  # menor que os 350 registrados do atendimento 101
    valores = build_financeiro_payload(
        _state_com_financeiro(snap), selected_group_ids=None, selected_product_ids=None, inicio=None, fim=None
    )["valor_atendimentos"]
    diag = valores["estimada_diagnostico"]
    assert diag["atendimentos_com_campo"] == 2
    assert diag["positivos_ate_10"] == 1
    assert (diag["igual_registrada"], diag["maior_que_registrada"], diag["menor_que_registrada"]) == (1, 0, 1)
    assert valores["aceitos_no_periodo"]["receita_estimada"] == 1503.5
    assert valores["com_estimada"] == 2


def test_payload_respeita_filtro_de_cr():
    state = _state_com_financeiro(_snapshot())
    payload = build_financeiro_payload(
        state, selected_group_ids={"smart_factory"}, selected_product_ids=None, inicio=None, fim=None
    )
    assert payload["receita"]["total"] == 0
    assert payload["valor_atendimentos"]["atendimentos"] == 0


def test_payload_indisponivel_sem_coleta_ou_com_erro_de_gravacao():
    assert build_financeiro_payload(
        _state_com_financeiro(None), selected_group_ids=None, selected_product_ids=None, inicio=None, fim=None
    )["disponivel"] is False
    com_erro = _snapshot()
    com_erro.fontes["gravacao"] = {"estado": "erro"}
    payload = build_financeiro_payload(
        _state_com_financeiro(com_erro), selected_group_ids=None, selected_product_ids=None, inicio=None, fim=None
    )
    assert payload["disponivel"] is False
    assert payload["receita"] is None


def test_rota_publica_financeiro(public_client: TestClient):
    set_state(_state_com_financeiro(_snapshot()))
    resp = public_client.get("/api/financeiro", params={"grupo": "bp", "inicio": "2026-01-01", "fim": "2026-03-31"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["receita"]["total"] == 1500.5
    assert body["grupo_ids"] == ["bp"]
    assert body["fontes"]["receita_faturamento"]["estado"] == "ok"
    assert body["sync_running"] is False
    for params in ({"inicio": "2026-13-01"}, {"inicio": "2026-03-01", "fim": "2026-01-01"}, {"grupo": "x"}):
        assert public_client.get("/api/financeiro", params=params).status_code == 400, params
    assert public_client.get("/api/meta").json()["features"]["financeiro"] is True
