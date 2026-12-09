"""Leitura e normalização em memória da planilha B+P."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import pandas as pd

from app.services.simple_store import (
    STATUS_EM_EXECUCAO,
    AppState,
    AttendanceDetail,
    CompanyCard,
    EmployeeCard,
)


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == ""


def _text(v: Any) -> str | None:
    if _blank(v):
        return None
    text = str(v).strip()
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text or None


def _digits(v: Any) -> str | None:
    text = _text(v)
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return digits or None


def _date_text(v: Any) -> str | None:
    """Preserva o valor original como data ISO quando parseável; nunca corrige ordem."""
    if _blank(v):
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    text = _text(v)
    if text and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    parsed = pd.to_datetime(v, errors="coerce", dayfirst=True)
    if pd.isna(parsed):
        return text
    return parsed.date().isoformat()


def _norm_name(name: str) -> str:
    text = name.strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text)


def _split_consultores(raw: Any) -> list[str]:
    text = _text(raw)
    if not text:
        return []
    return [p.strip() for p in text.split(";") if p.strip()]


def _porte(row: pd.Series) -> str | None:
    return _text(row.get("PORTE RECEITA")) or _text(row.get("PORTE CONTRATAÇÃO"))


# Produtos nacionais autorizados (comparação exacta após normalização).
AUTHORIZED_PRODUCTS = (
    "NOVO B+P MANUFATURA ENXUTA",
    "NOVO B+P EFICIÊNCIA ENERGÉTICA",
)


def _norm_product(v: Any) -> str | None:
    """Normaliza PRODUTO NACIONAL: trim, colapsa espaços/quebras e casefold."""
    text = _text(v)
    if not text:
        return None
    text = re.sub(r"\s+", " ", text).strip()
    return text.casefold() or None


AUTHORIZED_PRODUCTS_NORM = {_norm_product(p) for p in AUTHORIZED_PRODUCTS}


def _is_authorized_product(v: Any) -> bool:
    norm = _norm_product(v)
    return bool(norm) and norm in AUTHORIZED_PRODUCTS_NORM


def load_workbook_bytes(data: bytes, filename: str) -> AppState:
    return _load_from_handle(BytesIO(data), filename)


def load_workbook(path: Path, filename: str | None = None) -> AppState:
    with path.open("rb") as fh:
        return load_workbook_bytes(fh.read(), filename or path.name)


def _load_from_handle(handle: BinaryIO, filename: str) -> AppState:
    with pd.ExcelFile(handle, engine="openpyxl") as xls:
        if "Atendimentos" not in xls.sheet_names:
            raise ValueError("A planilha precisa conter a aba Atendimentos.")
        atd = pd.read_excel(xls, "Atendimentos", dtype=object)

    atd.columns = [str(c).strip() for c in atd.columns]
    required = {
        "ID",
        "STATUS",
        "CONSULTORES",
        "DATA DE EXECUÇÃO",
        "PRODUTO NACIONAL",
    }
    missing = sorted(required - set(atd.columns))
    if missing:
        raise ValueError(f"Colunas obrigatórias ausentes em Atendimentos: {', '.join(missing)}")

    mask = ~atd.apply(lambda r: all(_blank(v) for v in r), axis=1)
    atd = atd.loc[mask].copy()

    em_exec = atd[atd["STATUS"].map(lambda v: _text(v) == STATUS_EM_EXECUCAO)].copy()
    # Apenas os dois produtos nacionais autorizados entram na consulta.
    em_exec = em_exec[em_exec["PRODUTO NACIONAL"].map(_is_authorized_product)].copy()

    employees: dict[str, dict[str, Any]] = {}

    for _, row in em_exec.iterrows():
        atd_id = _text(row.get("ID"))
        if not atd_id:
            continue
        nomes = _split_consultores(row.get("CONSULTORES"))
        if not nomes:
            continue

        doc = _digits(row.get("CNPJ"))
        nome_emp = _text(row.get("RAZÃO SOCIAL")) or _text(row.get("CLIENTE"))
        if not nome_emp and not doc:
            nome_emp = "Empresa não informada"
        company_key = doc or f"nome:{_norm_name(nome_emp or 'sem-nome')}"
        company_name = nome_emp or f"Empresa {doc[-4:] if doc and len(doc) >= 4 else '—'}"
        porte = _porte(row)
        shared = len(nomes) > 1
        detail = AttendanceDetail(
            atendimento_id=atd_id,
            porte=porte,
            data_execucao=_date_text(row.get("DATA DE EXECUÇÃO")),
            data_emissao=_date_text(row.get("DATA DE EMISSÃO")) if "DATA DE EMISSÃO" in atd.columns else None,
            data_negociacao=_date_text(row.get("DATA DE NEGOCIAÇÃO")) if "DATA DE NEGOCIAÇÃO" in atd.columns else None,
            data_aceitacao=_date_text(row.get("DATA DE ACEITAÇÃO")) if "DATA DE ACEITAÇÃO" in atd.columns else None,
        )

        for nome in nomes:
            eid = _norm_name(nome)
            bucket = employees.setdefault(
                eid,
                {"id": eid, "nome": nome, "companies": {}},
            )
            companies: dict[str, CompanyCard] = bucket["companies"]
            if company_key not in companies:
                companies[company_key] = CompanyCard(
                    company_key=company_key,
                    nome=company_name,
                    porte=porte,
                    shared=shared,
                    atendimentos=[],
                    cnpj=doc,
                )
            else:
                card = companies[company_key]
                if not card.porte and porte:
                    card.porte = porte
                if not card.cnpj and doc:
                    card.cnpj = doc
                if shared:
                    card.shared = True
            existing_ids = {a.atendimento_id for a in companies[company_key].atendimentos}
            if detail.atendimento_id not in existing_ids:
                companies[company_key].atendimentos.append(detail)

    employee_cards = [
        EmployeeCard(id=v["id"], nome=v["nome"])
        for v in sorted(employees.values(), key=lambda x: x["nome"].lower())
    ]
    companies_by_employee: dict[str, list[CompanyCard]] = {}
    company_index: dict[tuple[str, str], CompanyCard] = {}
    for eid, payload in employees.items():
        cards: list[CompanyCard] = sorted(
            payload["companies"].values(),
            key=lambda c: c.nome.lower(),
        )
        for card in cards:
            card.atendimentos.sort(key=lambda a: a.atendimento_id)
            company_index[(eid, card.company_key)] = card
        companies_by_employee[eid] = cards

    return AppState(
        source_filename=filename,
        source_kind="excel",
        synced_at=None,
        employees=employee_cards,
        companies_by_employee=companies_by_employee,
        company_index=company_index,
        stats={
            "funcionarios": len(employee_cards),
            "atendimentos_em_execucao": int(len(em_exec)),
            "atendimentos_sem_consultor": 0,
            "empresas_distintas": len({key for (_, key) in company_index}),
        },
    )
