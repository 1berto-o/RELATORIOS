"""Área Financeiro: coleta no SGT e indicadores financeiros.

Conceitos mantidos separados (nunca somados entre si):
- Receita/faturamento registrado: lançamentos de GET /integracao-receita-faturamento
  (data e valor por atendimento).
- Valor financeiro e valor econômico do atendimento: campos `vlrfinanceiro` e
  `vlreconomico` de GET /integracao-atendimento/v1 (posição atual de cada atendimento).
- Recebimentos (pagamentos efetivados) e valores pendentes não são fornecidos pela API de
  integração e não são estimados.

A coleta é opcional: qualquer falha (permissão, tempo, formato) é registrada no
diagnóstico das fontes e não interrompe a sincronização dos demais dados.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterable

from app.services.product_catalog import ProductInfo, product_id_str
from app.services.service_groups import (
    SERVICE_GROUPS,
    attendance_is_eligible,
    attendance_matches_any_group,
    groups_for_attendance,
)
from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.simple_store import AppState, AttendanceDetail

logger = logging.getLogger(__name__)

RECEITA_PATH = "/integracao-receita-faturamento"
ATD_RECEITA_PATH = "/integracao-atendimento/atd-receita"
ATD_V2_PATH = "/integracao-atendimento/v2"
CLIENTE_PATH = "/integracao-cliente"

RECEITA_PAGE_LIMIT = 500
V2_PAGE_LIMIT = 100
IN_CHUNK = 100
# Reserva de tempo para montar o estado e gravar o snapshot após a coleta financeira.
DEADLINE_RESERVE_SECONDS = 120.0
MAX_CLIENT_LOOKUPS = 120
TOP_EMPRESAS = 15
TOP_ATENDIMENTOS = 10

ALL_GROUP_IDS = frozenset(g.id for g in SERVICE_GROUPS)
VALOR_FIELDS = ("vlrfinanceiro", "vlreconomico", "numerodereceitaestimada")


@dataclass
class FinAtendimento:
    atendimento_id: int
    status: str | None
    produto_id: str | None
    produto_nome: str | None
    titulo: str | None
    empresa_key: str | None
    empresa_nome: str | None
    data_aceitacao: str | None
    data_conclusao: str | None
    vlr_financeiro: float | None
    vlr_economico: float | None
    receita_estimada: float | None
    valor_hora: bool | None


@dataclass
class FinReceita:
    receita_id: int
    atendimento_id: int
    data: str | None
    valor: float | None
    condicao_pagamento: str | None
    origem: str | None


@dataclass
class FinanceiroSnapshot:
    atendimentos: list[FinAtendimento] = field(default_factory=list)
    receitas: list[FinReceita] = field(default_factory=list)
    fontes: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------- normalização
def parse_valor(value: Any) -> float | None:
    """Número em reais; aceita número, "1234.56" ou "1.234,56". Inválido → None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("R$", "").replace(" ", "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    return None


def _ref_id(value: Any) -> int | None:
    if isinstance(value, dict):
        value = value.get("id")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _descricao(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    for key in ("descricao", "nome", "codigo"):
        text = value.get(key)
        if text is not None and str(text).strip():
            return str(text).strip()
    return None


def _value_kind(value: Any) -> str:
    if value is None:
        return "nulo"
    if isinstance(value, bool):
        return "booleano"
    if isinstance(value, (int, float)):
        return "numero"
    if isinstance(value, dict):
        return "objeto"
    if isinstance(value, list):
        return "lista"
    return "texto"


def observed_fields(rows: Iterable[dict[str, Any]], limit: int = 200) -> dict[str, str]:
    """Campos observados e tipo do primeiro valor não nulo (sem expor valores)."""
    kinds: dict[str, str] = {}
    for idx, row in enumerate(rows):
        if idx >= limit:
            break
        for key, value in row.items():
            if kinds.get(key) in (None, "nulo"):
                kinds[key] = _value_kind(value)
    return dict(sorted(kinds.items()))


def _probe(atd: dict[str, Any]) -> AttendanceDetail:
    from app.services.sgt_sync import _iso_date, _produto_nacional, _text

    produto, pid_int = _produto_nacional(atd)
    pid = product_id_str(pid_int) or (f"nome:{produto}" if produto else None)
    return AttendanceDetail(
        atendimento_id=str(atd.get("id")),
        porte=None,
        data_execucao=_iso_date(atd.get("dataexecucao")),
        produto_nacional=produto,
        produto_id=pid,
        titulo=_text(atd.get("titulo")),
    )


def _empresa(atd: dict[str, Any]) -> tuple[str | None, str | None]:
    from app.services.sgt_sync import _cliente_tem_identidade, _company_from_attendance

    if not _cliente_tem_identidade(atd.get("cliente")):
        return None, None
    key, nome, _porte, _doc, _cid = _company_from_attendance(atd)
    return key, nome


def fin_atendimento_from_raw(atd: dict[str, Any]) -> FinAtendimento | None:
    from app.services.sgt_sync import _iso_date, _status_descricao, _text

    atd_id = _ref_id(atd.get("id"))
    if atd_id is None:
        return None
    probe = _probe(atd)
    key, nome = _empresa(atd)
    return FinAtendimento(
        atendimento_id=atd_id,
        status=_status_descricao(atd),
        produto_id=probe.produto_id,
        produto_nome=probe.produto_nacional,
        titulo=_text(atd.get("titulo")),
        empresa_key=key,
        empresa_nome=nome,
        data_aceitacao=_iso_date(atd.get("dataaceitacao")),
        data_conclusao=_iso_date(atd.get("dataconclusao")),
        vlr_financeiro=parse_valor(atd.get("vlrfinanceiro")),
        vlr_economico=parse_valor(atd.get("vlreconomico")),
        receita_estimada=parse_valor(atd.get("numerodereceitaestimada")),
        valor_hora=_bool(atd.get("isvalorhora")),
    )


def fin_receita_from_raw(row: dict[str, Any]) -> FinReceita | None:
    from app.services.sgt_sync import _iso_date

    rid = _ref_id(row.get("id"))
    atd_id = None
    for key in ("id_atendimento", "atendimento", "idatendimento"):
        atd_id = _ref_id(row.get(key))
        if atd_id is not None:
            break
    if rid is None or atd_id is None:
        return None
    return FinReceita(
        receita_id=rid,
        atendimento_id=atd_id,
        data=_iso_date(row.get("data")),
        valor=parse_valor(row.get("valor")),
        condicao_pagamento=_descricao(
            row.get("id_condicaopagamento") or row.get("idcondicaopagamento") or row.get("condicaopagamento")
        ),
        origem=_descricao(row.get("origem")),
    )


def attendance_in_any_group(atd: dict[str, Any], products_by_id: dict[str, ProductInfo]) -> bool:
    return attendance_matches_any_group(_probe(atd), ALL_GROUP_IDS, products_by_id=products_by_id)


# ----------------------------------------------------------------------- coleta
class _Budget:
    def __init__(self, client: SgtClient, reserve: float) -> None:
        deadline = client.deadline_monotonic
        self.stop_at = None if deadline is None else deadline - reserve

    def exhausted(self) -> bool:
        return self.stop_at is not None and time.monotonic() >= self.stop_at


def _fonte_erro(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, SgtAuthError):
        return {"estado": "sem_permissao", "detalhe": "A credencial de integração não tem acesso a esta rota."}
    if isinstance(exc, SgtApiError):
        return {"estado": "erro", "detalhe": str(exc)}
    return {"estado": "erro", "detalhe": f"Falha inesperada ({exc.__class__.__name__})."}


def _chunks(items: list[Any], size: int) -> Iterable[list[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _fetch_receitas(
    client: SgtClient,
    product_ids: list[str],
    budget: _Budget,
    progress: Callable[[str], None],
) -> tuple[list[dict[str, Any]], bool]:
    """Pagina a receita/faturamento dos produtos; devolve (linhas, completo)."""
    rows: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for chunk in _chunks(product_ids, IN_CHUNK):
        page = 1
        while True:
            if budget.exhausted():
                return rows, False
            payload = client.get_json(
                RECEITA_PATH,
                {
                    "page": page,
                    "limit": RECEITA_PAGE_LIMIT,
                    "filter.atendimento.produtoregional.produtonacional.id": f"$in:{','.join(chunk)}",
                },
            )
            if not isinstance(payload, dict) or not isinstance(payload.get("data") or [], list):
                raise SgtApiError(f"Formato inesperado em {RECEITA_PATH}.")
            batch = payload.get("data") or []
            for row in batch:
                if isinstance(row, dict) and row.get("id") not in seen:
                    seen.add(row.get("id"))
                    rows.append(row)
            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            total_pages = _ref_id(meta.get("totalPages"))
            progress(f"Receita/faturamento: página {page}" + (f"/{total_pages}" if total_pages else "") + f" ({len(rows)} registros)")
            if not batch or (total_pages is not None and page >= total_pages) or (
                total_pages is None and len(batch) < RECEITA_PAGE_LIMIT
            ):
                break
            page += 1
    return rows, True


def _resolve_empresas(
    client: SgtClient,
    pending: dict[int, FinAtendimento],
    budget: _Budget,
    progress: Callable[[str], None],
) -> int:
    """Completa a empresa pelos stakeholders do atendimento v2 (lotes por id)."""
    from app.services.sgt_sync import (
        _cliente_tem_identidade,
        _fetch_cliente_by_id,
        _pick_cliente_from_stakeholders,
    )

    resolved = 0
    only_ids: dict[int, Any] = {}
    ids = sorted(pending)
    for idx, chunk in enumerate(_chunks(ids, IN_CHUNK), start=1):
        if budget.exhausted():
            return resolved
        payload = client.get_json(
            ATD_V2_PATH,
            {"page": 1, "limit": V2_PAGE_LIMIT, "filter.id": f"$in:{','.join(str(i) for i in chunk)}"},
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        for row in data if isinstance(data, list) else []:
            atd_id = _ref_id(row.get("id")) if isinstance(row, dict) else None
            if atd_id not in pending:
                continue
            picked = _pick_cliente_from_stakeholders(row.get("atendimentoStakeholders"))
            if _cliente_tem_identidade(picked):
                key, nome = _empresa({"cliente": picked})
                pending[atd_id].empresa_key, pending[atd_id].empresa_nome = key, nome
                resolved += 1
            elif isinstance(picked, dict) and picked.get("id") is not None:
                only_ids[atd_id] = picked.get("id")
        progress(f"Empresas dos registros financeiros: lote {idx}")

    cache: dict[str, dict[str, Any] | None] = {}
    for atd_id, cid in only_ids.items():
        if budget.exhausted() or (len(cache) >= MAX_CLIENT_LOOKUPS and str(cid) not in cache):
            break
        if str(cid) not in cache:
            try:
                cache[str(cid)] = _fetch_cliente_by_id(client, cid)
            except SgtApiError:
                cache[str(cid)] = None
        cliente = cache[str(cid)]
        if _cliente_tem_identidade(cliente):
            key, nome = _empresa({"cliente": cliente})
            pending[atd_id].empresa_key, pending[atd_id].empresa_nome = key, nome
            resolved += 1
    return resolved


def collect_financeiro(
    client: SgtClient,
    atendimentos_raw: list[dict[str, Any]],
    api_products: list[ProductInfo],
    *,
    on_progress: Callable[[str], None] | None = None,
) -> FinanceiroSnapshot:
    def progress(msg: str) -> None:
        logger.info("SGT financeiro: %s", msg)
        if on_progress:
            on_progress(msg)

    budget = _Budget(client, DEADLINE_RESERVE_SECONDS)
    products_by_id = {p.id: p for p in api_products}
    snap = FinanceiroSnapshot()

    scoped_raw = [
        atd for atd in atendimentos_raw if isinstance(atd, dict) and attendance_in_any_group(atd, products_by_id)
    ]
    by_id: dict[int, FinAtendimento] = {}
    for atd in scoped_raw:
        item = fin_atendimento_from_raw(atd)
        if item is not None and item.atendimento_id not in by_id:
            by_id[item.atendimento_id] = item
    present = {f: sum(1 for atd in scoped_raw if f in atd) for f in VALOR_FIELDS}
    filled = {
        "vlrfinanceiro": sum(1 for a in by_id.values() if a.vlr_financeiro is not None),
        "vlreconomico": sum(1 for a in by_id.values() if a.vlr_economico is not None),
        "numerodereceitaestimada": sum(1 for a in by_id.values() if a.receita_estimada is not None),
    }
    snap.fontes["atendimento_valores"] = {
        "rota": "/integracao-atendimento/v1",
        "estado": "ok" if any(present.values()) else "campos_ausentes",
        "registros": len(by_id),
        "campos_presentes": present,
        "preenchidos": filled,
    }

    receitas: dict[int, FinReceita] = {}
    product_ids = sorted({a.produto_id for a in by_id.values() if a.produto_id and a.produto_id.isdigit()}, key=int)
    if budget.exhausted():
        snap.fontes["receita_faturamento"] = {"rota": RECEITA_PATH, "estado": "nao_coletado", "detalhe": "Tempo da sincronização esgotado."}
    elif not product_ids:
        snap.fontes["receita_faturamento"] = {"rota": RECEITA_PATH, "estado": "sem_escopo", "registros": 0}
    else:
        try:
            rows, complete = _fetch_receitas(client, product_ids, budget, progress)
            descartadas = 0
            for row in rows:
                item = fin_receita_from_raw(row)
                if item is None or item.atendimento_id not in by_id:
                    descartadas += 1
                    continue
                receitas.setdefault(item.receita_id, item)
            snap.fontes["receita_faturamento"] = {
                "rota": RECEITA_PATH,
                "estado": "ok" if complete else "parcial",
                "registros": len(receitas),
                "fora_do_escopo": descartadas,
                "com_valor": sum(1 for r in receitas.values() if r.valor is not None),
                "com_data": sum(1 for r in receitas.values() if r.data),
                "campos": observed_fields(rows),
            }
        except Exception as exc:  # noqa: BLE001 — coleta financeira nunca derruba a sincronização
            logger.warning("Receita/faturamento indisponível: %s", exc.__class__.__name__)
            snap.fontes["receita_faturamento"] = {"rota": RECEITA_PATH, **_fonte_erro(exc)}

    relevant = {a.atendimento_id for a in by_id.values() if a.vlr_financeiro is not None or a.vlr_economico is not None}
    relevant |= {r.atendimento_id for r in receitas.values()}
    pending = {i: by_id[i] for i in relevant if by_id[i].empresa_key is None}
    empresas: dict[str, Any] = {"pendentes_antes": len(pending), "resolvidas": 0}
    if pending and not budget.exhausted():
        try:
            empresas["resolvidas"] = _resolve_empresas(client, pending, budget, progress)
        except Exception as exc:  # noqa: BLE001
            empresas.update(_fonte_erro(exc))
    empresas["sem_empresa"] = sum(1 for i in relevant if by_id[i].empresa_key is None)
    snap.fontes["empresas"] = empresas

    snap.fontes["atd_receita"] = _diagnose_atd_receita(client, sorted({r.atendimento_id for r in receitas.values()})[:20], budget)

    snap.atendimentos = sorted(by_id.values(), key=lambda a: a.atendimento_id)
    snap.receitas = sorted(receitas.values(), key=lambda r: r.receita_id)
    progress(
        f"Financeiro: {len(snap.atendimentos)} atendimentos no escopo, {len(snap.receitas)} registros de receita/faturamento"
    )
    return snap


def _diagnose_atd_receita(client: SgtClient, ids: list[int], budget: _Budget) -> dict[str, Any]:
    """Somente estrutura (campos e tipos) da rota sem esquema documentado."""
    fonte: dict[str, Any] = {"rota": ATD_RECEITA_PATH, "uso": "diagnostico"}
    if budget.exhausted():
        return {**fonte, "estado": "nao_coletado"}
    params: dict[str, Any] = {"page": 1, "limit": 5}
    if ids:
        params["filter.idatendimento"] = f"$in:{','.join(str(i) for i in ids)}"
    try:
        payload = client.get_json(ATD_RECEITA_PATH, params)
    except Exception as exc:  # noqa: BLE001
        return {**fonte, **_fonte_erro(exc)}
    data = payload.get("data") if isinstance(payload, dict) else None
    meta = payload.get("meta") if isinstance(payload, dict) and isinstance(payload.get("meta"), dict) else {}
    rows = [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    return {**fonte, "estado": "ok", "amostra": len(rows), "total_informado": meta.get("totalItems"), "campos": observed_fields(rows)}


# ------------------------------------------------------------------- indicadores
def _detail(a: FinAtendimento) -> AttendanceDetail:
    return AttendanceDetail(
        atendimento_id=str(a.atendimento_id),
        porte=None,
        data_execucao=None,
        produto_nacional=a.produto_nome,
        produto_id=a.produto_id,
        titulo=a.titulo,
    )


def _in_period(iso: str | None, inicio: date | None, fim: date | None) -> bool:
    if not iso:
        return False
    try:
        day = date.fromisoformat(iso[:10])
    except ValueError:
        return False
    return (inicio is None or day >= inicio) and (fim is None or day <= fim)


def _months(inicio: date, fim: date) -> list[str]:
    out: list[str] = []
    year, month = inicio.year, inicio.month
    while (year, month) <= (fim.year, fim.month):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def _round(value: float) -> float:
    return round(value + 0.0, 2)


def _monthly(items: list[tuple[str, float]], inicio: date | None, fim: date | None) -> list[dict[str, Any]]:
    totals: dict[str, list[float]] = {}
    for iso, valor in items:
        bucket = totals.setdefault(iso[:7], [0.0, 0])
        bucket[0] += valor
        bucket[1] += 1
    if not totals:
        return []
    keys = sorted(totals)
    start = inicio or date.fromisoformat(f"{keys[0]}-01")
    end = fim or date.fromisoformat(f"{keys[-1]}-01")
    months = _months(start, end)
    if len(months) > 120:
        months = months[-120:]
    return [
        {"mes": m, "valor": _round(totals.get(m, [0.0, 0])[0]), "registros": int(totals.get(m, [0.0, 0])[1])}
        for m in months
    ]


def build_financeiro_payload(
    state: AppState,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    inicio: date | None,
    fim: date | None,
) -> dict[str, Any]:
    fin: FinanceiroSnapshot | None = state.financeiro
    base: dict[str, Any] = {
        "periodo": {"inicio": inicio.isoformat() if inicio else None, "fim": fim.isoformat() if fim else None},
        "atualizado_em": state.synced_at,
    }
    if fin is None:
        return {**base, "disponivel": False, "fontes": {}, "receita": None, "valor_atendimentos": None}
    if (fin.fontes.get("gravacao") or {}).get("estado") == "erro" or (fin.fontes.get("geral") or {}).get("estado") == "erro":
        return {**base, "disponivel": False, "fontes": fin.fontes, "receita": None, "valor_atendimentos": None}

    products_by_id = {p.id: p for p in state.products}
    scope: dict[int, FinAtendimento] = {}
    groups_of: dict[int, list[tuple[str, str]]] = {}
    for a in fin.atendimentos:
        detail = _detail(a)
        if not attendance_is_eligible(
            detail,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id,
        ):
            continue
        scope[a.atendimento_id] = a
        groups_of[a.atendimento_id] = [
            (g.id, g.nome)
            for g in groups_for_attendance(detail, products_by_id=products_by_id)
            if selected_group_ids is None or g.id in selected_group_ids
        ]

    return {
        **base,
        "disponivel": True,
        "fontes": fin.fontes,
        "receita": _receita_payload(fin, scope, groups_of, inicio, fim),
        "valor_atendimentos": _valores_payload(fin, scope, inicio, fim),
    }


def _receita_payload(
    fin: FinanceiroSnapshot,
    scope: dict[int, FinAtendimento],
    groups_of: dict[int, list[tuple[str, str]]],
    inicio: date | None,
    fim: date | None,
) -> dict[str, Any]:
    fonte = fin.fontes.get("receita_faturamento") or {}
    rows = [
        r
        for r in fin.receitas
        if r.atendimento_id in scope and r.valor is not None and _in_period(r.data, inicio, fim)
    ]
    total = sum(r.valor for r in rows if r.valor is not None)
    por_atd: dict[int, list[float]] = {}
    ultima: dict[int, str] = {}
    for r in rows:
        por_atd.setdefault(r.atendimento_id, []).append(r.valor or 0.0)
        if r.data and r.data > ultima.get(r.atendimento_id, ""):
            ultima[r.atendimento_id] = r.data

    def acc(key_fn: Callable[[FinReceita], list[tuple[str, str]]]) -> list[dict[str, Any]]:
        bucket: dict[str, dict[str, Any]] = {}
        for r in rows:
            for key, nome in key_fn(r):
                item = bucket.setdefault(key, {"id": key, "nome": nome, "valor": 0.0, "registros": 0, "_atd": set()})
                item["valor"] += r.valor or 0.0
                item["registros"] += 1
                item["_atd"].add(r.atendimento_id)
        out = []
        for item in bucket.values():
            atds = item.pop("_atd")
            out.append({**item, "valor": _round(item["valor"]), "atendimentos": len(atds)})
        return sorted(out, key=lambda x: (-x["valor"], x["nome"]))

    por_grupo = acc(lambda r: groups_of.get(r.atendimento_id) or [])
    por_projeto = acc(
        lambda r: [(scope[r.atendimento_id].produto_id or "?", scope[r.atendimento_id].produto_nome or "Projeto não informado")]
    )
    empresas_all = acc(
        lambda r: [(scope[r.atendimento_id].empresa_key, scope[r.atendimento_id].empresa_nome or "")]
        if scope[r.atendimento_id].empresa_key
        else []
    )
    sem_empresa = sum(r.valor or 0.0 for r in rows if not scope[r.atendimento_id].empresa_key)
    condicoes = acc(lambda r: [(r.condicao_pagamento, r.condicao_pagamento)] if r.condicao_pagamento else [])

    maiores = sorted(por_atd.items(), key=lambda kv: -sum(kv[1]))[:TOP_ATENDIMENTOS]
    sem_data = sum(1 for r in fin.receitas if r.atendimento_id in scope and r.valor is not None and not r.data)
    return {
        "fonte": fonte.get("estado"),
        "total": _round(total),
        "registros": len(rows),
        "registros_sem_data": sem_data,
        "atendimentos": len(por_atd),
        "empresas": len(empresas_all),
        "serie": _monthly([(r.data, r.valor or 0.0) for r in rows if r.data], inicio, fim),
        "por_grupo": por_grupo,
        "por_projeto": por_projeto,
        "por_empresa": empresas_all[:TOP_EMPRESAS],
        "empresas_total": len(empresas_all),
        "sem_empresa_valor": _round(sem_empresa),
        "por_condicao_pagamento": condicoes,
        "maiores_atendimentos": [
            {
                "atendimento_id": str(atd_id),
                "empresa": scope[atd_id].empresa_nome,
                "projeto": scope[atd_id].produto_nome,
                "status": scope[atd_id].status,
                "valor": _round(sum(vals)),
                "registros": len(vals),
                "ultima_data": ultima.get(atd_id),
            }
            for atd_id, vals in maiores
        ],
    }


def _valores_payload(
    fin: FinanceiroSnapshot, scope: dict[int, FinAtendimento], inicio: date | None, fim: date | None
) -> dict[str, Any]:
    por_status: dict[str, dict[str, Any]] = {}
    for a in scope.values():
        item = por_status.setdefault(
            a.status or "Status não informado",
            {
                "status": a.status or "Status não informado",
                "atendimentos": 0,
                "com_valor": 0,
                "vlr_financeiro": 0.0,
                "vlr_economico": 0.0,
                "com_estimada": 0,
                "receita_estimada": 0.0,
            },
        )
        item["atendimentos"] += 1
        if a.vlr_financeiro is not None:
            item["com_valor"] += 1
            item["vlr_financeiro"] += a.vlr_financeiro
        if a.vlr_economico is not None:
            item["vlr_economico"] += a.vlr_economico
        if a.receita_estimada is not None:
            item["com_estimada"] += 1
            item["receita_estimada"] += a.receita_estimada
    status_rows = [
        {
            **v,
            "vlr_financeiro": _round(v["vlr_financeiro"]),
            "vlr_economico": _round(v["vlr_economico"]),
            "receita_estimada": _round(v["receita_estimada"]),
        }
        for v in por_status.values()
    ]
    status_rows.sort(key=lambda x: (-x["atendimentos"], x["status"]))

    aceitos = [a for a in scope.values() if _in_period(a.data_aceitacao, inicio, fim)]
    com_valor = [a for a in aceitos if a.vlr_financeiro is not None]
    com_estimada = [a for a in aceitos if a.receita_estimada is not None]
    return {
        "atendimentos": len(scope),
        "com_valor": sum(1 for a in scope.values() if a.vlr_financeiro is not None),
        "com_estimada": sum(1 for a in scope.values() if a.receita_estimada is not None),
        "por_status": status_rows,
        "aceitos_no_periodo": {
            "atendimentos": len(aceitos),
            "com_valor": len(com_valor),
            "vlr_financeiro": _round(sum(a.vlr_financeiro or 0.0 for a in com_valor)),
            "vlr_economico": _round(sum(a.vlr_economico or 0.0 for a in aceitos if a.vlr_economico is not None)),
            "serie": _monthly([(a.data_aceitacao, a.vlr_financeiro or 0.0) for a in com_valor if a.data_aceitacao], inicio, fim),
            "com_estimada": len(com_estimada),
            "receita_estimada": _round(sum(a.receita_estimada or 0.0 for a in com_estimada)),
            "serie_estimada": _monthly(
                [(a.data_aceitacao, a.receita_estimada or 0.0) for a in com_estimada if a.data_aceitacao], inicio, fim
            ),
        },
        "estimada_diagnostico": _estimada_diagnostico(fin, scope),
    }


def _estimada_diagnostico(fin: FinanceiroSnapshot, scope: dict[int, FinAtendimento]) -> dict[str, Any]:
    """Agregados para verificar a semântica de `numerodereceitaestimada` (sem valores individuais)."""
    registrada: dict[int, float] = {}
    for r in fin.receitas:
        if r.atendimento_id in scope and r.valor is not None:
            registrada[r.atendimento_id] = registrada.get(r.atendimento_id, 0.0) + r.valor
    valores = [a.receita_estimada for a in scope.values() if a.receita_estimada is not None]
    positivos = sorted(v for v in valores if v > 0)
    igual = maior = menor = 0
    for atd_id, total in registrada.items():
        est = scope[atd_id].receita_estimada
        if est is None or est <= 0:
            continue
        if abs(est - total) <= max(1.0, 0.01 * abs(total)):
            igual += 1
        elif est > total:
            maior += 1
        else:
            menor += 1
    return {
        "atendimentos_com_campo": len(valores),
        "zerados": len(valores) - len(positivos),
        "positivos_ate_10": sum(1 for v in positivos if v <= 10),
        "inteiros": sum(1 for v in positivos if float(v).is_integer()),
        "mediana_positivos": _round(positivos[len(positivos) // 2]) if positivos else None,
        "atendimentos_com_registrada": len(registrada),
        "comparados": igual + maior + menor,
        "igual_registrada": igual,
        "maior_que_registrada": maior,
        "menor_que_registrada": menor,
    }


__all__ = [
    "FinAtendimento",
    "FinReceita",
    "FinanceiroSnapshot",
    "build_financeiro_payload",
    "collect_financeiro",
    "fin_atendimento_from_raw",
    "fin_receita_from_raw",
    "parse_valor",
]
