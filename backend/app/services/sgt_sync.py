"""Sincronização SGT → modelo em memória do GESTOR B+P."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from app.services.product_catalog import (
    DEFAULT_PRODUCT_IDS,
    ProductInfo,
    parse_produto_nacional_row,
    product_id_str,
)
from app.services.producao_hours import (
    build_colab_id_to_employee_id,
    build_production_launches,
)
from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.simple_store import (
    STATUS_EM_EXECUCAO,
    UNASSIGNED_EMPLOYEE_ID,
    UNASSIGNED_EMPLOYEE_NAME,
    AppState,
    AttendanceDetail,
    CompanyCard,
    EmployeeCard,
    ParticipantInfo,
)

logger = logging.getLogger(__name__)

# Compatibilidade: IDs da seleção inicial histórica.
KNOWN_PRODUCT_IDS = set(DEFAULT_PRODUCT_IDS)


def _norm_name(name: str) -> str:
    text = name.strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text)


def _digits(value: Any) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    return digits or None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    text = str(value).strip()
    if not text:
        return None
    # Aceita YYYY-MM-DD ou ISO datetime.
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    return None


def _parse_launch_ts(value: Any) -> datetime | None:
    """Interpreta datadeapropriacao; sem timezone assume UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _status_descricao(atd: dict[str, Any]) -> str | None:
    st = atd.get("atendimentostatus")
    if isinstance(st, dict):
        return _text(st.get("descricao"))
    return None


def _produto_nacional(atd: dict[str, Any]) -> tuple[str | None, int | None]:
    pr = atd.get("produtoregional")
    if not isinstance(pr, dict):
        return None, None
    pn = pr.get("produtonacional")
    if not isinstance(pn, dict):
        return None, None
    desc = _text(pn.get("descricao")) or _text(pn.get("nome"))
    pid = pn.get("id")
    try:
        pid_int = int(pid) if pid is not None else None
    except (TypeError, ValueError):
        pid_int = None
    return desc, pid_int


def is_eligible_attendance(atd: dict[str, Any]) -> bool:
    """Elegível para carga: status em execução e produto nacional identificado.

    A restrição aos produtos 869/870 passa a ser filtro de leitura (UI/API),
    não mais exclusão na sincronização.
    """
    status = _status_descricao(atd)
    if status != STATUS_EM_EXECUCAO:
        # Também aceitar variantes "Aceito" / "Em execução" isoladas se aparecerem.
        if status not in {"Aceito", "Em execução"}:
            return False
    desc, pid = _produto_nacional(atd)
    return bool(desc) or pid is not None


def fetch_produto_nacional_catalog(
    client: SgtClient,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> list[ProductInfo]:
    """Obtém catálogo em GET /integracao-produto-nacional."""

    def _progress(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    rows = client.iter_pages(
        "/integracao-produto-nacional",
        on_page=lambda page, total, n: _progress(
            f"Produtos nacionais: página {page}"
            + (f"/{total}" if total else "")
            + f" ({n} registros)"
        ),
    )
    products: list[ProductInfo] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        info = parse_produto_nacional_row(row)
        if not info or info.id in seen:
            continue
        seen.add(info.id)
        products.append(info)
    products.sort(key=lambda p: p.nome.casefold())
    return products


def _merge_products_catalog(
    api_products: list[ProductInfo],
    attendance_products: dict[str, tuple[str, int]],
) -> list[ProductInfo]:
    """Une catálogo SGT com produtos observados nos atendimentos elegíveis."""
    by_id: dict[str, ProductInfo] = {p.id: p for p in api_products}
    for pid, (nome, count) in attendance_products.items():
        existing = by_id.get(pid)
        if existing:
            by_id[pid] = ProductInfo(
                id=existing.id,
                nome=existing.nome or nome,
                isativo=existing.isativo,
                isbasenacional=existing.isbasenacional,
                codigodn=existing.codigodn,
                categoria=existing.categoria,
                atendimentos_count=count,
                source=existing.source,
            )
        else:
            by_id[pid] = ProductInfo(
                id=pid,
                nome=nome,
                atendimentos_count=count,
                source="attendance",
            )
    # Zera contagem nos que não aparecem em atendimentos
    for pid, p in list(by_id.items()):
        if pid not in attendance_products and p.atendimentos_count:
            by_id[pid] = ProductInfo(
                id=p.id,
                nome=p.nome,
                isativo=p.isativo,
                isbasenacional=p.isbasenacional,
                codigodn=p.codigodn,
                atendimentos_count=0,
                source=p.source,
            )
    return sorted(by_id.values(), key=lambda p: p.nome.casefold())


def _cliente_tem_identidade(cliente: Any) -> bool:
    if not isinstance(cliente, dict):
        return False
    return bool(
        _digits(cliente.get("cpfcnpj"))
        or _text(cliente.get("razaosocial"))
        or _text(cliente.get("nome"))
    )


def _cliente_id(cliente: dict[str, Any] | None) -> str | None:
    if not isinstance(cliente, dict) or cliente.get("id") is None:
        return None
    return str(cliente.get("id"))


def _cnpj_from_proposta(atd: dict[str, Any]) -> str | None:
    """Extrai CNPJ de 14 dígitos embutido em proposta.descricao (ex.: arquivo PDF)."""
    prop = atd.get("proposta")
    if not isinstance(prop, dict):
        return None
    digits = re.sub(r"\D", "", str(prop.get("descricao") or ""))
    match = re.search(r"\d{14}", digits)
    return match.group(0) if match else None


def _pick_cliente_from_stakeholders(stakes: Any) -> dict[str, Any] | None:
    """Escolhe o cliente da empresa atendida entre stakeholders do atendimento v2."""
    if not isinstance(stakes, list):
        return None
    ranked: list[tuple[int, dict[str, Any]]] = []
    for stake in stakes:
        if not isinstance(stake, dict):
            continue
        raw = stake.get("idCliente")
        if raw is None:
            raw = stake.get("idcliente")
        cliente: dict[str, Any] | None
        if isinstance(raw, dict):
            cliente = raw
        elif raw is not None:
            cliente = {"id": raw}
        else:
            nested = stake.get("cliente")
            cliente = nested if isinstance(nested, dict) else None
        if not cliente:
            continue

        classif_obj = stake.get("idAtendimentoStakeholdersClassificacao")
        classif = ""
        if isinstance(classif_obj, dict):
            classif = (_text(classif_obj.get("descricao")) or "").casefold()

        score = 0
        if stake.get("is_stakeholder_principal"):
            score += 100
        if "empresa atendida" in classif:
            score += 50
        elif classif == "cliente":
            score += 10
        if _cliente_tem_identidade(cliente):
            score += 5
        ranked.append((score, cliente))

    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked[0][1]


def _company_from_attendance(
    atd: dict[str, Any],
) -> tuple[str, str, str | None, str | None, str | None]:
    cliente = atd.get("cliente") if isinstance(atd.get("cliente"), dict) else {}
    doc = _digits(cliente.get("cpfcnpj"))
    cliente_id = _cliente_id(cliente)
    nome = (
        _text(cliente.get("razaosocial"))
        or _text(cliente.get("nome"))
        or "Empresa não informada"
    )
    porte = None
    porte_obj = cliente.get("portecliente")
    if isinstance(porte_obj, dict):
        porte = _text(porte_obj.get("descricao"))
    if not porte:
        # Fallbacks observados em outros formatos.
        for key in ("porte_cliente_faturamento", "porte_cliente_rais"):
            obj = cliente.get(key)
            if isinstance(obj, dict):
                porte = _text(obj.get("descricao"))
                if porte:
                    break
    if doc:
        company_key = doc
    elif cliente_id:
        company_key = f"cliente:{cliente_id}"
    else:
        company_key = f"nome:{_norm_name(nome)}"
    return company_key, nome, porte, doc, cliente_id


@dataclass
class AttendanceConsultants:
    colaborador_ids: set[int] = field(default_factory=set)
    last_colaborador_id: int | None = None
    last_launched_at: datetime | None = None
    launch_count: int = 0


def build_attendance_consultant_index(
    producao_rows: list[dict[str, Any]],
) -> dict[int, AttendanceConsultants]:
    """Relaciona idatendimento → consultores via idcolaborador2 / idcolaborador."""
    index: dict[int, AttendanceConsultants] = {}

    for row in producao_rows:
        atd_id = row.get("idatendimento")
        if atd_id is None and isinstance(row.get("atendimento"), dict):
            atd_id = row["atendimento"].get("id")
        try:
            atd_id_int = int(atd_id)
        except (TypeError, ValueError):
            continue

        colab = row.get("idcolaborador2")
        colab_id: int | None = None
        if isinstance(colab, dict):
            try:
                colab_id = int(colab.get("id"))
            except (TypeError, ValueError):
                colab_id = None
        if colab_id is None:
            try:
                colab_id = int(row.get("idcolaborador"))
            except (TypeError, ValueError):
                colab_id = None
        if colab_id is None:
            continue

        ts = _parse_launch_ts(row.get("datadeapropriacao"))
        bucket = index.setdefault(atd_id_int, AttendanceConsultants())
        bucket.colaborador_ids.add(colab_id)
        bucket.launch_count += 1

        # Último lançamento: só atualiza com timestamp confiável.
        if ts is not None:
            if bucket.last_launched_at is None or ts > bucket.last_launched_at:
                bucket.last_launched_at = ts
                bucket.last_colaborador_id = colab_id
            elif bucket.last_launched_at == ts:
                # Empate temporal: não inventar ordem; mantém o já registrado.
                pass

    return index


def _colaborador_nome(row: dict[str, Any], colab_id: int) -> str:
    nome = _text(row.get("nome"))
    return nome or f"Colaborador {colab_id}"


def build_app_state_from_sgt(
    *,
    atendimentos: list[dict[str, Any]],
    producao: list[dict[str, Any]],
    colaboradores: list[dict[str, Any]],
    source_label: str = "SGT API",
    api_products: list[ProductInfo] | None = None,
) -> AppState:
    cons_index = build_attendance_consultant_index(producao)
    colab_by_id: dict[int, str] = {}
    for row in colaboradores:
        try:
            cid = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        colab_by_id[cid] = _colaborador_nome(row, cid)

    # Preenche nomes ausentes a partir de idcolaborador2 embutido na produção.
    for row in producao:
        colab = row.get("idcolaborador2")
        if isinstance(colab, dict) and colab.get("id") is not None:
            try:
                cid = int(colab["id"])
            except (TypeError, ValueError):
                continue
            if cid not in colab_by_id:
                colab_by_id[cid] = _colaborador_nome(colab, cid)

    eligible = [a for a in atendimentos if isinstance(a, dict) and is_eligible_attendance(a)]

    employees: dict[str, dict[str, Any]] = {}
    unassigned_count = 0
    unresolved_company_count = 0
    attendance_products: dict[str, tuple[str, int]] = {}

    def ensure_employee(eid: str, nome: str) -> dict[str, Any]:
        return employees.setdefault(eid, {"id": eid, "nome": nome, "companies": {}})

    for atd in eligible:
        try:
            atd_id_int = int(atd.get("id"))
        except (TypeError, ValueError):
            continue
        atd_id = str(atd_id_int)
        status = _status_descricao(atd) or STATUS_EM_EXECUCAO
        produto, produto_id_int = _produto_nacional(atd)
        pid = product_id_str(produto_id_int) or (f"nome:{produto}" if produto else None)
        if pid and produto:
            prev = attendance_products.get(pid)
            attendance_products[pid] = (produto, (prev[1] if prev else 0) + 1)
        company_key, company_name, porte, cnpj, cliente_id = _company_from_attendance(atd)
        if company_name == "Empresa não informada":
            unresolved_company_count += 1
        detail = AttendanceDetail(
            atendimento_id=atd_id,
            porte=porte,
            data_execucao=_iso_date(atd.get("dataexecucao")),
            data_emissao=_iso_date(atd.get("dataemissao")),
            data_negociacao=_iso_date(atd.get("datanegociacao")),
            data_aceitacao=_iso_date(atd.get("dataaceitacao")),
            status=status,
            produto_nacional=produto,
            produto_id=pid,
            titulo=_text(atd.get("titulo")),
            sem_consultor=False,
            shared=False,
        )

        links = cons_index.get(atd_id_int)
        participantes: list[ParticipantInfo] = []
        if links and links.colaborador_ids:
            for cid in sorted(links.colaborador_ids):
                participantes.append(
                    ParticipantInfo(
                        id=str(cid),
                        nome=colab_by_id.get(cid, f"Colaborador {cid}"),
                    )
                )

        def upsert_company(
            companies: dict[str, CompanyCard],
            *,
            shared: bool,
        ) -> CompanyCard:
            if company_key not in companies:
                companies[company_key] = CompanyCard(
                    company_key=company_key,
                    nome=company_name,
                    porte=porte,
                    shared=shared,
                    atendimentos=[],
                    cnpj=cnpj,
                    cliente_id=cliente_id,
                )
            else:
                card = companies[company_key]
                if not card.porte and porte:
                    card.porte = porte
                if not card.cnpj and cnpj:
                    card.cnpj = cnpj
                if not card.cliente_id and cliente_id:
                    card.cliente_id = cliente_id
                if company_name != "Empresa não informada" and (
                    not card.nome or card.nome == "Empresa não informada"
                ):
                    card.nome = company_name
                if shared:
                    card.shared = True
            return companies[company_key]

        # Responsável estimado = colaborador do lançamento mais recente com data confiável.
        # Sem data confiável: não inventar; atendimento vai para categoria sem consultor.
        owner_id: int | None = links.last_colaborador_id if links else None
        if not links or not links.colaborador_ids or owner_id is None:
            unassigned_count += 1
            detail.sem_consultor = True
            detail.participantes = participantes
            detail.shared = len(participantes) > 1
            bucket = ensure_employee(UNASSIGNED_EMPLOYEE_ID, UNASSIGNED_EMPLOYEE_NAME)
            companies: dict[str, CompanyCard] = bucket["companies"]
            card = upsert_company(companies, shared=False)
            existing = {a.atendimento_id for a in card.atendimentos}
            if detail.atendimento_id not in existing:
                card.atendimentos.append(detail)
            continue

        owner_nome = colab_by_id.get(owner_id, f"Colaborador {owner_id}")
        others = [p for p in participantes if p.id != str(owner_id)]
        has_others = len(others) > 0
        detail.shared = has_others
        detail.responsavel_estimado_id = str(owner_id)
        detail.responsavel_estimado_nome = owner_nome
        detail.ultimo_consultor_id = detail.responsavel_estimado_id
        detail.ultimo_consultor_nome = detail.responsavel_estimado_nome
        detail.participantes = others

        eid = _norm_name(owner_nome) or f"colab:{owner_id}"
        bucket = ensure_employee(eid, owner_nome)
        companies = bucket["companies"]
        card = upsert_company(companies, shared=has_others)
        existing = {a.atendimento_id for a in card.atendimentos}
        if detail.atendimento_id not in existing:
            card.atendimentos.append(
                AttendanceDetail(
                    atendimento_id=detail.atendimento_id,
                    porte=detail.porte,
                    data_execucao=detail.data_execucao,
                    data_emissao=detail.data_emissao,
                    data_negociacao=detail.data_negociacao,
                    data_aceitacao=detail.data_aceitacao,
                    status=detail.status,
                    produto_nacional=detail.produto_nacional,
                    produto_id=detail.produto_id,
                    titulo=detail.titulo,
                    sem_consultor=False,
                    shared=has_others,
                    responsavel_estimado_id=detail.responsavel_estimado_id,
                    responsavel_estimado_nome=detail.responsavel_estimado_nome,
                    ultimo_consultor_id=detail.ultimo_consultor_id,
                    ultimo_consultor_nome=detail.ultimo_consultor_nome,
                    participantes=list(others),
                )
            )

    # Ordenação estável: sem consultor no fim da lista de funcionários.
    employee_cards: list[EmployeeCard] = []
    regular = [
        EmployeeCard(id=v["id"], nome=v["nome"])
        for k, v in employees.items()
        if k != UNASSIGNED_EMPLOYEE_ID
    ]
    regular.sort(key=lambda x: x.nome.lower())
    employee_cards.extend(regular)
    if UNASSIGNED_EMPLOYEE_ID in employees:
        employee_cards.append(
            EmployeeCard(id=UNASSIGNED_EMPLOYEE_ID, nome=UNASSIGNED_EMPLOYEE_NAME)
        )

    companies_by_employee: dict[str, list[CompanyCard]] = {}
    company_index: dict[tuple[str, str], CompanyCard] = {}
    for eid, payload in employees.items():
        cards = sorted(payload["companies"].values(), key=lambda c: c.nome.lower())
        for card in cards:
            card.atendimentos.sort(key=lambda a: a.atendimento_id)
            company_index[(eid, card.company_key)] = card
        companies_by_employee[eid] = cards

    products = _merge_products_catalog(api_products or [], attendance_products)
    # Catálogo da UI: produtos com atendimentos + restantes ativos do SGT (sem inventar campos).
    catalog = [
        p
        for p in products
        if p.atendimentos_count > 0 or p.isativo is not False
    ]

    production_launches = build_production_launches(producao)
    # Colaboradores sem nome embutido recebem o mesmo rótulo usado para o responsável,
    # garantindo que todo lançamento tenha vínculo com exatamente um funcionário.
    for launch in production_launches:
        cid = int(launch.colaborador_id)
        if cid not in colab_by_id:
            colab_by_id[cid] = f"Colaborador {cid}"
    colab_id_to_employee_id = build_colab_id_to_employee_id(colab_by_id)
    attendance_owner_colab = {
        str(atd): str(bucket.last_colaborador_id)
        for atd, bucket in cons_index.items()
        if bucket.last_colaborador_id is not None
    }

    synced_at = datetime.now(timezone.utc).isoformat()
    return AppState(
        source_filename=source_label,
        source_kind="sgt",
        synced_at=synced_at,
        employees=employee_cards,
        companies_by_employee=companies_by_employee,
        company_index=company_index,
        products=catalog,
        production_launches=production_launches,
        colab_id_to_employee_id=colab_id_to_employee_id,
        attendance_owner_colab=attendance_owner_colab,
        colab_names={str(cid): nome for cid, nome in colab_by_id.items()},
        stats={
            "funcionarios": len([e for e in employee_cards if e.id != UNASSIGNED_EMPLOYEE_ID]),
            "atendimentos_em_execucao": len(eligible),
            "atendimentos_sem_consultor": unassigned_count,
            "empresas_distintas": len({key for (_, key) in company_index}),
            "atendimentos_sem_empresa_resolvida": unresolved_company_count,
            "producao_lancamentos": len(producao),
            # Nomes normalizados compartilhados por mais de um idcolaborador (homônimos fundidos).
            "funcionarios_com_homonimos": sum(
                1
                for count in Counter(colab_id_to_employee_id.values()).values()
                if count > 1
            ),
            "atendimentos_brutos": len(atendimentos),
            "produtos": len(catalog),
        },
    )


def _fetch_cliente_by_id(client: SgtClient, cliente_id: Any) -> dict[str, Any] | None:
    try:
        cid = int(cliente_id)
    except (TypeError, ValueError):
        cid = cliente_id
    payload = client.get_json(
        "/integracao-cliente",
        {"page": 1, "limit": 5, "filter.id": f"$eq:{cid}"},
    )
    if not isinstance(payload, dict):
        return None
    items = payload.get("data") or []
    if not isinstance(items, list) or not items:
        return None
    row = items[0]
    return row if isinstance(row, dict) else None


def _fetch_cliente_by_cnpj(client: SgtClient, cnpj: str) -> dict[str, Any] | None:
    payload = client.get_json(
        "/integracao-cliente",
        {"page": 1, "limit": 5, "filter.cpfcnpj": f"$eq:{cnpj}"},
    )
    if not isinstance(payload, dict):
        return None
    items = payload.get("data") or []
    if not isinstance(items, list) or not items:
        return None
    row = items[0]
    return row if isinstance(row, dict) else None


def enrich_attendances_with_clients(
    client: SgtClient,
    atendimentos: list[dict[str, Any]],
    *,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Associa cliente/empresa aos atendimentos elegíveis com `cliente` ausente.

    Estratégia (eficiente, sem paginar a base inteira de clientes):
    1. Mantém `cliente` embutido quando já traz identidade.
    2. Busca atendimento v2 e usa stakeholder "Empresa Atendida"/principal
       (`idCliente` pode vir como objeto completo ou só id).
    3. Fallback: CNPJ extraído de `proposta.descricao` → `/integracao-cliente`.
    4. Fallback: `filter.id` em `/integracao-cliente` quando só há id.
    """
    pending = [
        atd
        for atd in atendimentos
        if isinstance(atd, dict)
        and is_eligible_attendance(atd)
        and not _cliente_tem_identidade(atd.get("cliente"))
    ]
    if not pending:
        return {
            "clientes_enriquecidos": 0,
            "clientes_pendentes": 0,
            "clientes_ja_embutidos": sum(
                1
                for atd in atendimentos
                if isinstance(atd, dict)
                and is_eligible_attendance(atd)
                and _cliente_tem_identidade(atd.get("cliente"))
            ),
        }

    cache_by_id: dict[str, dict[str, Any] | None] = {}
    cache_by_cnpj: dict[str, dict[str, Any] | None] = {}
    enriched = 0

    def resolve_by_id(raw_id: Any) -> dict[str, Any] | None:
        key = str(raw_id)
        if key not in cache_by_id:
            try:
                cache_by_id[key] = _fetch_cliente_by_id(client, raw_id)
            except SgtApiError:
                cache_by_id[key] = None
        return cache_by_id[key]

    def resolve_by_cnpj(cnpj: str) -> dict[str, Any] | None:
        if cnpj not in cache_by_cnpj:
            try:
                cache_by_cnpj[cnpj] = _fetch_cliente_by_cnpj(client, cnpj)
            except SgtApiError:
                cache_by_cnpj[cnpj] = None
        return cache_by_cnpj[cnpj]

    total = len(pending)
    for idx, atd in enumerate(pending, start=1):
        if on_progress and (idx == 1 or idx == total or idx % 10 == 0):
            on_progress(f"Resolvendo empresas: {idx}/{total}")

        chosen: dict[str, Any] | None = None

        # 1) Referências diretas no próprio atendimento v1.
        for key in ("idcliente", "id_cliente", "idCliente"):
            if atd.get(key) is not None:
                raw = atd.get(key)
                if isinstance(raw, dict) and _cliente_tem_identidade(raw):
                    chosen = raw
                else:
                    cid = raw.get("id") if isinstance(raw, dict) else raw
                    if cid is not None:
                        chosen = resolve_by_id(cid)
                if _cliente_tem_identidade(chosen):
                    break

        # 2) Stakeholders do atendimento v2 (fonte oficial quando v1 omite cliente).
        if not _cliente_tem_identidade(chosen):
            try:
                payload = client.get_json(
                    "/integracao-atendimento/v2",
                    {"page": 1, "limit": 1, "filter.id": f"$eq:{atd.get('id')}"},
                )
            except SgtApiError:
                payload = None
            row = None
            if isinstance(payload, dict):
                data = payload.get("data") or []
                if isinstance(data, list) and data:
                    row = data[0]
            if isinstance(row, dict):
                picked = _pick_cliente_from_stakeholders(
                    row.get("atendimentoStakeholders")
                )
                if _cliente_tem_identidade(picked):
                    chosen = picked
                elif isinstance(picked, dict) and picked.get("id") is not None:
                    chosen = resolve_by_id(picked.get("id"))

        # 3) CNPJ embutido na descrição da proposta.
        if not _cliente_tem_identidade(chosen):
            cnpj = _cnpj_from_proposta(atd)
            if cnpj:
                chosen = resolve_by_cnpj(cnpj)

        if _cliente_tem_identidade(chosen):
            assert isinstance(chosen, dict)
            atd["cliente"] = chosen
            enriched += 1

    still_pending = sum(
        1
        for atd in atendimentos
        if isinstance(atd, dict)
        and is_eligible_attendance(atd)
        and not _cliente_tem_identidade(atd.get("cliente"))
    )
    already = sum(
        1
        for atd in atendimentos
        if isinstance(atd, dict)
        and is_eligible_attendance(atd)
        and _cliente_tem_identidade(atd.get("cliente"))
    ) - enriched

    return {
        "clientes_enriquecidos": enriched,
        "clientes_pendentes": still_pending,
        "clientes_ja_embutidos": max(0, already),
    }


@dataclass
class SgtRawData:
    """Dados coletados do SGT, antes da montagem do estado (persistidos no PostgreSQL)."""

    atendimentos: list[dict[str, Any]]
    producao: list[dict[str, Any]]
    api_products: list[ProductInfo]
    enrich_stats: dict[str, Any]
    # FinanceiroSnapshot (app.services.financeiro); None = coleta financeira não executada.
    financeiro: Any = None


def build_state_from_raw(raw: SgtRawData) -> AppState:
    # Nomes vêm de idcolaborador2 embutido; lista vazia força o fallback em build.
    state = build_app_state_from_sgt(
        atendimentos=raw.atendimentos,
        producao=raw.producao,
        colaboradores=[],
        api_products=raw.api_products,
    )
    state.stats.update(raw.enrich_stats)
    state.financeiro = raw.financeiro
    return state


def _collect_financeiro_safely(
    client: SgtClient,
    atendimentos: list[dict[str, Any]],
    api_products: list[ProductInfo],
    on_progress: Callable[[str], None],
) -> Any:
    """Coleta financeira opcional: qualquer falha fica no diagnóstico, nunca na sincronização."""
    from app.services.financeiro import FinanceiroSnapshot, collect_financeiro

    try:
        return collect_financeiro(client, atendimentos, api_products, on_progress=on_progress)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Coleta financeira falhou: %s", exc.__class__.__name__)
        return FinanceiroSnapshot(
            fontes={"geral": {"estado": "erro", "detalhe": f"Falha na coleta financeira ({exc.__class__.__name__})."}}
        )


def sync_from_sgt(
    client: SgtClient,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> AppState:
    raw = collect_sgt_data(client, on_progress=on_progress)
    if on_progress:
        on_progress("Montando relacionamento consultor ↔ atendimento ↔ empresa")
    state = build_state_from_raw(raw)
    if on_progress:
        on_progress("Sincronização concluída")
    return state


def collect_sgt_data(
    client: SgtClient,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> SgtRawData:
    """Coleta páginas da API (atendimentos, produção, produtos e clientes).

    Otimizações:
    - Cliente HTTP reutilizado (aberto pelo caller via context manager).
    - Atendimentos e produção em paralelo.
    - Colaboradores resolvidos preferencialmente via `idcolaborador2` embutido
      (evita paginar a base inteira de colaboradores).
    - Clientes resolvidos sob demanda só para atendimentos elegíveis sem
      `cliente` embutido (v2 stakeholders / CNPJ da proposta / filtro por id).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _progress(msg: str) -> None:
        logger.info("SGT sync: %s", msg)
        if on_progress:
            on_progress(msg)

    def _fetch_atendimentos() -> list[dict[str, Any]]:
        return client.iter_pages(
            "/integracao-atendimento/v1",
            on_page=lambda page, total, n: _progress(
                f"Atendimentos: página {page}"
                + (f"/{total}" if total else "")
                + f" ({n} registros)"
            ),
        )

    def _fetch_producao() -> list[dict[str, Any]]:
        return client.iter_pages(
            "/integracao-producao-apropriada",
            on_page=lambda page, total, n: _progress(
                f"Produção apropriada: página {page}"
                + (f"/{total}" if total else "")
                + f" ({n} registros)"
            ),
        )

    _progress("Coletando produtos, atendimentos e produção apropriada")
    atendimentos: list[dict[str, Any]] = []
    producao: list[dict[str, Any]] = []
    api_products: list[ProductInfo] = []

    def _fetch_produtos() -> list[ProductInfo]:
        return fetch_produto_nacional_catalog(client, on_progress=_progress)

    # httpx.Client é thread-safe para requests; três coletas em paralelo.
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {
            pool.submit(_fetch_atendimentos): "atendimentos",
            pool.submit(_fetch_producao): "producao",
            pool.submit(_fetch_produtos): "produtos",
        }
        for fut in as_completed(futures):
            label = futures[fut]
            data = fut.result()
            if label == "atendimentos":
                atendimentos = data
            elif label == "producao":
                producao = data
            else:
                api_products = data

    _progress(
        f"Coleta concluída: {len(atendimentos)} atendimentos, "
        f"{len(producao)} lançamentos de produção, "
        f"{len(api_products)} produtos nacionais"
    )
    enrich_stats = enrich_attendances_with_clients(
        client,
        atendimentos,
        on_progress=_progress,
    )
    _progress(
        "Clientes resolvidos: "
        f"{enrich_stats['clientes_enriquecidos']} enriquecidos, "
        f"{enrich_stats['clientes_ja_embutidos']} já embutidos, "
        f"{enrich_stats['clientes_pendentes']} pendentes"
    )
    _progress("Coletando dados financeiros (receita/faturamento e valores dos atendimentos)")
    financeiro = _collect_financeiro_safely(client, atendimentos, api_products, _progress)
    return SgtRawData(
        atendimentos=atendimentos,
        producao=producao,
        api_products=api_products,
        enrich_stats=dict(enrich_stats),
        financeiro=financeiro,
    )


__all__ = [
    "KNOWN_PRODUCT_IDS",
    "SgtApiError",
    "SgtAuthError",
    "AttendanceConsultants",
    "build_attendance_consultant_index",
    "build_app_state_from_sgt",
    "build_state_from_raw",
    "collect_sgt_data",
    "SgtRawData",
    "enrich_attendances_with_clients",
    "is_eligible_attendance",
    "sync_from_sgt",
]
