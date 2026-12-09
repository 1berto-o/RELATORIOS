"""Sincronização SGT → modelo em memória do GESTOR B+P."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.simple_excel import AUTHORIZED_PRODUCTS_NORM, _norm_product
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

# IDs observados na auditoria; a filtragem principal usa descrição normalizada.
KNOWN_PRODUCT_IDS = {869, 870}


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
    status = _status_descricao(atd)
    if status != STATUS_EM_EXECUCAO:
        # Também aceitar variantes "Aceito" / "Em execução" isoladas se aparecerem.
        if status not in {"Aceito", "Em execução"}:
            return False
    desc, pid = _produto_nacional(atd)
    if pid in KNOWN_PRODUCT_IDS:
        return True
    norm = _norm_product(desc)
    return bool(norm) and norm in AUTHORIZED_PRODUCTS_NORM


def _company_from_attendance(atd: dict[str, Any]) -> tuple[str, str, str | None]:
    cliente = atd.get("cliente") if isinstance(atd.get("cliente"), dict) else {}
    doc = _digits(cliente.get("cpfcnpj"))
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
    company_key = doc or f"nome:{_norm_name(nome)}"
    return company_key, nome, porte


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

    def ensure_employee(eid: str, nome: str) -> dict[str, Any]:
        return employees.setdefault(eid, {"id": eid, "nome": nome, "companies": {}})

    for atd in eligible:
        try:
            atd_id_int = int(atd.get("id"))
        except (TypeError, ValueError):
            continue
        atd_id = str(atd_id_int)
        status = _status_descricao(atd) or STATUS_EM_EXECUCAO
        produto, _ = _produto_nacional(atd)
        company_key, company_name, porte = _company_from_attendance(atd)
        detail = AttendanceDetail(
            atendimento_id=atd_id,
            porte=porte,
            data_execucao=_iso_date(atd.get("dataexecucao")),
            data_emissao=_iso_date(atd.get("dataemissao")),
            data_negociacao=_iso_date(atd.get("datanegociacao")),
            data_aceitacao=_iso_date(atd.get("dataaceitacao")),
            status=status,
            produto_nacional=produto,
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
            if company_key not in companies:
                companies[company_key] = CompanyCard(
                    company_key=company_key,
                    nome=company_name,
                    porte=porte,
                    shared=False,
                    atendimentos=[],
                )
            else:
                card = companies[company_key]
                if not card.porte and porte:
                    card.porte = porte
            existing = {a.atendimento_id for a in companies[company_key].atendimentos}
            if detail.atendimento_id not in existing:
                companies[company_key].atendimentos.append(detail)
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
        if company_key not in companies:
            companies[company_key] = CompanyCard(
                company_key=company_key,
                nome=company_name,
                porte=porte,
                shared=has_others,
                atendimentos=[],
            )
        else:
            card = companies[company_key]
            if not card.porte and porte:
                card.porte = porte
            if has_others:
                card.shared = True
        existing = {a.atendimento_id for a in companies[company_key].atendimentos}
        if detail.atendimento_id not in existing:
            companies[company_key].atendimentos.append(
                AttendanceDetail(
                    atendimento_id=detail.atendimento_id,
                    porte=detail.porte,
                    data_execucao=detail.data_execucao,
                    data_emissao=detail.data_emissao,
                    data_negociacao=detail.data_negociacao,
                    data_aceitacao=detail.data_aceitacao,
                    status=detail.status,
                    produto_nacional=detail.produto_nacional,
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

    synced_at = datetime.now(timezone.utc).isoformat()
    return AppState(
        source_filename=source_label,
        source_kind="sgt",
        synced_at=synced_at,
        employees=employee_cards,
        companies_by_employee=companies_by_employee,
        company_index=company_index,
        stats={
            "funcionarios": len([e for e in employee_cards if e.id != UNASSIGNED_EMPLOYEE_ID]),
            "atendimentos_em_execucao": len(eligible),
            "atendimentos_sem_consultor": unassigned_count,
            "empresas_distintas": len({key for (_, key) in company_index}),
            "producao_lancamentos": len(producao),
            "atendimentos_brutos": len(atendimentos),
        },
    )


def sync_from_sgt(
    client: SgtClient,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> AppState:
    """Coleta páginas da API e monta o AppState filtrado.

    Otimizações:
    - Cliente HTTP reutilizado (aberto pelo caller via context manager).
    - Atendimentos e produção em paralelo.
    - Colaboradores resolvidos preferencialmente via `idcolaborador2` embutido
      (evita paginar a base inteira de colaboradores).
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

    _progress("Coletando atendimentos e produção apropriada em paralelo")
    atendimentos: list[dict[str, Any]] = []
    producao: list[dict[str, Any]] = []
    # Dois clientes derivados compartilhariam o mesmo token/deadline; usamos o
    # mesmo client sequencialmente em threads com um lock interno do httpx Client
    # (thread-safe para requests).
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(_fetch_atendimentos): "atendimentos",
            pool.submit(_fetch_producao): "producao",
        }
        for fut in as_completed(futures):
            label = futures[fut]
            data = fut.result()
            if label == "atendimentos":
                atendimentos = data
            else:
                producao = data

    _progress(
        f"Coleta concluída: {len(atendimentos)} atendimentos, "
        f"{len(producao)} lançamentos de produção"
    )
    _progress("Montando relacionamento consultor ↔ atendimento ↔ empresa")
    # Nomes vêm de idcolaborador2 embutido; lista vazia força o fallback em build.
    state = build_app_state_from_sgt(
        atendimentos=atendimentos,
        producao=producao,
        colaboradores=[],
    )
    _progress("Sincronização concluída")
    return state


__all__ = [
    "KNOWN_PRODUCT_IDS",
    "SgtApiError",
    "SgtAuthError",
    "AttendanceConsultants",
    "build_attendance_consultant_index",
    "build_app_state_from_sgt",
    "is_eligible_attendance",
    "sync_from_sgt",
]
