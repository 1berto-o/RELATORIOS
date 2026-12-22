"""Indicadores gerenciais agregados: visão geral, setores (grupos/projetos) e funcionários.

Somente leitura sobre o estado publicado e sem consultas externas. Reutiliza as regras
centrais, de modo que os totais coincidem com os cards existentes:

- horas: `HoursLedger` (responsável × participante; cada lançamento uma única vez);
- meta de horas por atendimento: `build_attendance_hours_payload` (76/96/120 h por porte),
  sobre todas as horas já apropriadas no atendimento;
- prazo: `compute_deadline` (75/90/120 dias a partir da execução, America/Sao_Paulo);
- carga diária: `global_daily_entries` (todos os grupos, projetos e status; 8 h / 10 h).

O período filtra apenas as horas (data de apropriação). Contagens de atendimentos,
prazos e metas refletem a posição atual dos atendimentos carregados.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, timedelta
from threading import Lock
from typing import Any

from app.services.attendance_hours import (
    CONSUMO_PROXIMO_PCT,
    META_HORAS_DEMAIS,
    META_HORAS_MICRO,
    META_HORAS_PEQUENA,
    build_attendance_hours_payload,
)
from app.services.consultant_cards import global_daily_entries
from app.services.deadline import (
    PRAZO_DEMAIS,
    PRAZO_MICRO,
    PRAZO_PEQUENA,
    STATUS_LATE,
    STATUS_OK,
    STATUS_WARN,
    compute_deadline,
)
from app.services.hours_ledger import DateHours, EmployeeHours, HoursBucket, HoursLedger
from app.services.producao_hours import DAILY_ATTENTION_MAX, DAILY_NORMAL_MAX, classify_daily_load
from app.services.service_groups import (
    GROUP_PARENT_ID,
    GROUP_ROLE,
    SERVICE_GROUPS,
    groups_for_attendance,
    iter_eligible_attendances,
)
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AppState,
    AttendanceDetail,
    CompanyCard,
    products_by_id_map,
)

PRAZO_KEYS = ("no_prazo", "proximo", "atrasado", "sem_data", "porte_pendente")
META_KEYS = (
    "dentro",
    "proximo",
    "na_meta",
    "excedido",
    "sem_apropriacao",
    "porte_pendente",
    "indisponivel",
)
META_OK_KEYS = ("dentro", "proximo", "na_meta")
ATTENTION_LIMIT = 8
EMPLOYEE_ATTENDANCE_LIMIT = 300
_CACHE_KEY = "management_indicators"
_CACHE_MAX = 16
_CTX_CACHE_KEY = "management_indicators_ctx"
_CTX_CACHE_MAX = 3
_cache_lock = Lock()


def granularity_for(inicio: date, fim: date) -> str:
    days = (fim - inicio).days + 1
    if days <= 45:
        return "dia"
    if days <= 370:
        return "semana"
    return "mes"


def bucket_start(day: date, granularidade: str) -> date:
    if granularidade == "semana":
        return day - timedelta(days=day.weekday())
    if granularidade == "mes":
        return day.replace(day=1)
    return day


def _next_bucket(day: date, granularidade: str) -> date:
    if granularidade == "semana":
        return day + timedelta(days=7)
    if granularidade == "mes":
        return (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return day + timedelta(days=1)


def bucket_label(day: date, granularidade: str) -> str:
    if granularidade == "mes":
        return day.strftime("%m/%Y")
    return day.strftime("%d/%m")


def _pct(part: int, whole: int) -> float | None:
    return round(part * 100.0 / whole, 1) if whole else None


def _prazo_key(prazo: dict[str, Any]) -> str:
    status = prazo["status"]
    if status == STATUS_OK:
        return "no_prazo"
    if status == STATUS_WARN:
        return "proximo"
    if status == STATUS_LATE:
        return "atrasado"
    return "sem_data" if prazo["motivo"] == "sem_data_execucao" else "porte_pendente"


@dataclass
class _AttendanceInfo:
    attendance: AttendanceDetail
    company: CompanyCard
    owner: str | None
    group_ids: list[str]
    prazo: dict[str, Any]
    prazo_key: str
    horas: dict[str, Any]
    horas_periodo: HoursBucket


@dataclass
class _Agg:
    atendimentos: int = 0
    empresas: set[str] = field(default_factory=set)
    responsaveis: set[str] = field(default_factory=set)
    prazo: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PRAZO_KEYS, 0))
    meta: dict[str, int] = field(default_factory=lambda: dict.fromkeys(META_KEYS, 0))
    horas_periodo: HoursBucket = field(default_factory=HoursBucket)
    horas_acumuladas: float = 0.0
    horas_previstas: float = 0.0

    def add(self, info: _AttendanceInfo) -> None:
        self.atendimentos += 1
        self.empresas.add(info.company.company_key)
        if info.owner:
            self.responsaveis.add(info.owner)
        self.prazo[info.prazo_key] += 1
        self.meta[info.horas["situacao"]] += 1
        self.horas_periodo.merge(info.horas_periodo)
        if info.horas["horas_previstas"] is not None:
            self.horas_previstas += info.horas["horas_previstas"]
        if info.horas["horas_consumidas"] is not None:
            self.horas_acumuladas += info.horas["horas_consumidas"]

    def payload(self, *, hours_available: bool) -> dict[str, Any]:
        calculaveis = self.prazo["no_prazo"] + self.prazo["proximo"] + self.prazo["atrasado"]
        dentro_meta = sum(self.meta[k] for k in META_OK_KEYS)
        avaliaveis = dentro_meta + self.meta["excedido"]
        horas, status = self.horas_periodo.value_status()
        return {
            "atendimentos": self.atendimentos,
            "empresas": len(self.empresas),
            "responsaveis": len(self.responsaveis),
            "prazo": {
                **self.prazo,
                "calculaveis": calculaveis,
                "pct_dentro_prazo": _pct(self.prazo["no_prazo"] + self.prazo["proximo"], calculaveis),
                "pct_atrasado": _pct(self.prazo["atrasado"], calculaveis),
            },
            "meta": {
                **self.meta,
                "avaliaveis": avaliaveis if hours_available else 0,
                "pct_dentro_meta": _pct(dentro_meta, avaliaveis) if hours_available else None,
            },
            "horas_periodo": (horas if horas is not None else 0.0) if hours_available else None,
            "horas_status": status if hours_available else "unavailable",
            "lancamentos": self.horas_periodo.lancamentos if hours_available else 0,
            "horas_acumuladas": round(self.horas_acumuladas, 4) if hours_available else None,
            "horas_previstas": self.horas_previstas,
        }


def _hours_split(hours: EmployeeHours, *, available: bool) -> dict[str, Any]:
    if not available:
        return {
            "horas_responsavel": None,
            "horas_participante": None,
            "horas_total": None,
            "horas_status": "unavailable",
            "lancamentos": 0,
        }
    total = hours.total
    value, status = total.value_status()
    return {
        "horas_responsavel": hours.responsavel.amount(),
        "horas_participante": hours.participante.amount(),
        "horas_total": value if value is not None else 0.0,
        "horas_status": status,
        "lancamentos": total.lancamentos,
    }


def _employee_names(state: AppState) -> dict[str, str]:
    names: dict[str, str] = {}
    for colab_id, employee_id in state.colab_id_to_employee_id.items():
        nome = state.colab_names.get(str(colab_id))
        if nome:
            names.setdefault(employee_id, nome)
    for employee in state.employees:
        names[employee.id] = employee.nome
    return names


def _normalize_scope(
    group_ids: set[str] | None, product_ids: set[str] | None
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None]:
    return (
        tuple(sorted(group_ids)) if group_ids is not None else None,
        tuple(sorted(product_ids)) if product_ids is not None else None,
    )


def _bucketize(
    by_date: dict[str, DateHours], keys: list[date], start: date, end: date, gran: str
) -> list[dict[str, Any]]:
    series: OrderedDict[str, dict[str, Any]] = OrderedDict()
    attendances: dict[str, set[str]] = {}
    for cursor in keys:
        key = cursor.isoformat()
        series[key] = {
            "periodo": key,
            "rotulo": bucket_label(cursor, gran),
            "horas": 0.0,
            "horas_responsavel": 0.0,
            "horas_participante": 0.0,
            "lancamentos": 0,
            "atendimentos_com_apropriacao": 0,
            "parcial": cursor < start or _next_bucket(cursor, gran) - timedelta(days=1) > end,
        }
        attendances[key] = set()
    for day_iso, hours in by_date.items():
        day = date.fromisoformat(day_iso)
        if day < start or day > end:
            continue
        key = bucket_start(day, gran).isoformat()
        row = series[key]
        row["lancamentos"] += hours.lancamentos
        row["horas_responsavel"] += hours.horas_responsavel
        row["horas_participante"] += hours.horas_participante
        row["horas"] += hours.horas
        attendances[key] |= hours.atendimentos
    for key, row in series.items():
        row["atendimentos_com_apropriacao"] = len(attendances[key])
    return list(series.values())


class _LedgerView:
    """Agregados do período retidos do `HoursLedger` (sem detalhe por atendimento ou data)."""

    def __init__(self, ledger: HoursLedger) -> None:
        self.by_employee = ledger.by_employee
        self.unmapped = ledger.unmapped
        self.sem_data = ledger.sem_data

    def employee(self, employee_id: str) -> EmployeeHours:
        return self.by_employee.get(employee_id) or EmployeeHours()


class _Context:
    """Dados compartilhados entre a visão geral e o detalhe do funcionário."""

    def __init__(
        self,
        state: AppState,
        *,
        selected_group_ids: set[str] | None,
        selected_product_ids: set[str] | None,
        inicio: date | None,
        fim: date | None,
        today: date,
    ) -> None:
        self.state = state
        self.today = today
        self.inicio = inicio
        self.fim = fim
        self.selected_group_ids = selected_group_ids
        self.hours_available = state.source_kind == "sgt"
        self.products_by_id = products_by_id_map(state)
        self.names = _employee_names(state)

        location: dict[str, tuple[CompanyCard, str | None]] = {}
        for employee_id, companies in state.companies_by_employee.items():
            owner = None if employee_id == UNASSIGNED_EMPLOYEE_ID else employee_id
            for company in companies:
                for att in company.atendimentos:
                    location.setdefault(att.atendimento_id, (company, owner))

        scope = list(
            iter_eligible_attendances(
                state.companies_by_employee,
                selected_group_ids=selected_group_ids,
                selected_product_ids=selected_product_ids,
                products_by_id=self.products_by_id,
            )
        )
        self.scope_ids = {att.atendimento_id for att in scope}
        self.has_period = inicio is not None or fim is not None
        if self.has_period:
            self.ledger_total = HoursLedger(state, atendimento_ids=self.scope_ids)
            self.ledger = HoursLedger(
                state, atendimento_ids=self.scope_ids, periodo=(inicio, fim), track_dates=True
            )
        else:
            self.ledger = HoursLedger(state, atendimento_ids=self.scope_ids, track_dates=True)
            self.ledger_total = self.ledger

        self.attendances: list[_AttendanceInfo] = []
        for att in scope:
            company, owner = location[att.atendimento_id]
            consumo = self.ledger_total.by_attendance.get(att.atendimento_id)
            consumidas, status = consumo.total.value_status() if consumo else (None, "no_launches")
            periodo = self.ledger.by_attendance.get(att.atendimento_id)
            prazo = compute_deadline(att.data_execucao, att.porte, today=today)
            self.attendances.append(
                _AttendanceInfo(
                    attendance=att,
                    company=company,
                    owner=owner,
                    group_ids=[
                        g.id for g in groups_for_attendance(att, products_by_id=self.products_by_id)
                    ],
                    prazo=prazo,
                    prazo_key=_prazo_key(prazo),
                    horas=build_attendance_hours_payload(
                        att.porte,
                        consumidas=consumidas,
                        hours_status=status,
                        source_kind=state.source_kind,
                    ),
                    horas_periodo=periodo.total if periodo else HoursBucket(),
                )
            )
        # O contexto fica em cache: mantém só os agregados necessários, não os ledgers completos.
        self.known_employees = set(self.ledger_total.by_employee)
        self._build_series(self.ledger)
        self.ledger = _LedgerView(self.ledger)
        del self.ledger_total

    # ------------------------------------------------------------------ período
    def _build_series(self, ledger: HoursLedger) -> None:
        """Séries por período no mesmo eixo para o recorte e para cada funcionário."""
        self.granularidade: str | None = None
        self.series: list[dict[str, Any]] = []
        self.series_by_employee: dict[str, list[dict[str, Any]]] = {}
        if not self.hours_available or not ledger.by_date:
            return
        start = self.inicio or date.fromisoformat(min(ledger.by_date))
        end = self.fim or date.fromisoformat(max(ledger.by_date))
        if start > end:
            return
        gran = granularity_for(start, end)
        keys: list[date] = []
        cursor = bucket_start(start, gran)
        while cursor <= end:
            keys.append(cursor)
            cursor = _next_bucket(cursor, gran)
        self.granularidade = gran
        self.series = _bucketize(ledger.by_date, keys, start, end, gran)
        self.series_by_employee = {
            employee_id: _bucketize(by_date, keys, start, end, gran)
            for employee_id, by_date in ledger.by_employee_date.items()
        }

    def evolution(self, employee_id: str | None = None) -> tuple[str | None, list[dict[str, Any]]]:
        if employee_id is None:
            return self.granularidade, self.series
        return self.granularidade, self.series_by_employee.get(employee_id, [])

    def daily_window(self) -> tuple[date | None, date | None, str | None]:
        """Intervalo válido para a carga diária global, respeitando a cobertura dos dados."""
        coverage = self.state.launch_coverage_start
        start = self.inicio
        if coverage:
            cov = date.fromisoformat(coverage)
            start = cov if start is None or start < cov else start
        return start, self.fim, coverage

    def daily_entries_by_employee(self) -> dict[str, list[tuple[str, Any]]]:
        if not self.hours_available:
            return {}
        start, end, _ = self.daily_window()
        start_iso = start.isoformat() if start else None
        end_iso = end.isoformat() if end else None
        out: dict[str, list[tuple[str, Any]]] = {}
        for (employee_id, day), entry in global_daily_entries(self.state).items():
            if start_iso and day < start_iso:
                continue
            if end_iso and day > end_iso:
                continue
            out.setdefault(employee_id, []).append((day, entry))
        for rows in out.values():
            rows.sort(key=lambda item: item[0])
        return out

    # ---------------------------------------------------------------- payloads
    def attendance_row(self, info: _AttendanceInfo) -> dict[str, Any]:
        att = info.attendance
        product = self.products_by_id.get(att.produto_id) if att.produto_id else None
        horas_periodo, _ = info.horas_periodo.value_status()
        return {
            "atendimento_id": att.atendimento_id,
            "titulo": att.titulo,
            "status": att.status,
            "empresa": info.company.nome,
            "company_key": info.company.company_key,
            "porte": info.prazo["porte"],
            "produto_id": att.produto_id,
            "produto_nome": product.nome if product else (att.produto_nacional or None),
            "grupo_ids": info.group_ids,
            "responsavel_id": info.owner,
            "responsavel_nome": self.names.get(info.owner) if info.owner else None,
            "prazo_situacao": info.prazo_key,
            "data_execucao": att.data_execucao,
            "data_final_prevista": info.prazo["data_final_prevista"],
            "dias_restantes": info.prazo["dias_restantes"],
            "meta_situacao": info.horas["situacao"],
            "horas_previstas": info.horas["horas_previstas"],
            "horas_consumidas": info.horas["horas_consumidas"],
            "percentual_consumido": (
                round(info.horas["percentual_consumido"], 1)
                if info.horas["percentual_consumido"] is not None
                else None
            ),
            "horas_periodo": (horas_periodo or 0.0) if self.hours_available else None,
        }

    def daily_stats(self, rows: list[tuple[str, Any]]) -> dict[str, Any]:
        if not self.hours_available:
            return {"disponivel": False}
        counts = {"normal": 0, "atencao": 0, "excesso": 0}
        horas = 0.0
        maximo: tuple[str, float] | None = None
        for day, entry in rows:
            counts[classify_daily_load(entry.horas)] += 1
            horas += entry.horas
            if maximo is None or entry.horas > maximo[1]:
                maximo = (day, entry.horas)
        dias = len(rows)
        return {
            "disponivel": True,
            "dias_com_apropriacao": dias,
            "horas": horas,
            "media_dia_com_apropriacao": round(horas / dias, 2) if dias else None,
            "max_dia": {"data": maximo[0], "horas": maximo[1]} if maximo else None,
            "dias_normal": counts["normal"],
            "dias_atencao": counts["atencao"],
            "dias_excesso": counts["excesso"],
        }

    def common(self) -> dict[str, Any]:
        start, end, coverage = self.daily_window()
        statuses: dict[str, int] = {}
        for info in self.attendances:
            label = (info.attendance.status or "Não informado").strip() or "Não informado"
            statuses[label] = statuses.get(label, 0) + 1
        observacoes = [
            "Responsável estimado pelo colaborador do lançamento mais recente; não é vínculo oficial do SGT.",
            "Somente atendimentos com status Aceito/Em execução são carregados; concluídos não estão disponíveis.",
            "O período filtra as horas pela data de apropriação; prazos e metas refletem a posição atual.",
            "Horas apropriadas medem esforço registrado, não produtividade.",
        ]
        if not self.hours_available:
            observacoes.insert(0, "Fonte sem horas apropriadas: indicadores de horas, metas e carga indisponíveis.")
        if coverage:
            observacoes.append(
                f"Carga diária completa a partir de {date.fromisoformat(coverage).strftime('%d/%m/%Y')} "
                "(dados recarregados do banco)."
            )
        return {
            "loaded": bool(self.state.source_filename),
            "source_kind": self.state.source_kind,
            "synced_at": self.state.synced_at,
            "referencia": self.today.isoformat(),
            "timezone": "America/Sao_Paulo",
            "periodo": {
                "inicio": self.inicio.isoformat() if self.inicio else None,
                "fim": self.fim.isoformat() if self.fim else None,
            },
            "disponibilidade": {
                "horas": self.hours_available,
                "carga_diaria": self.hours_available,
                "carga_diaria_desde": coverage,
                "carga_diaria_inicio_efetivo": start.isoformat() if start else None,
                "carga_diaria_fim_efetivo": end.isoformat() if end else None,
                "status_carregados": [
                    {"status": k, "atendimentos": v} for k, v in sorted(statuses.items())
                ],
                "concluidos_disponiveis": False,
            },
            "regras": {
                "meta_horas": {
                    "micro": META_HORAS_MICRO,
                    "pequena": META_HORAS_PEQUENA,
                    "demais": META_HORAS_DEMAIS,
                    "proximo_pct": CONSUMO_PROXIMO_PCT,
                    "dentro_da_meta": "horas consumidas ≤ meta (dentro, próximo do limite ou na meta)",
                    "base_percentual": "atendimentos com porte identificado e horas apropriadas",
                },
                "prazo_dias": {"micro": PRAZO_MICRO, "pequena": PRAZO_PEQUENA, "demais": PRAZO_DEMAIS},
                "prazo": "no prazo ≥ 5 dias; próximo do vencimento 0–4 dias; atrasado < 0",
                "carga_diaria": {"normal_ate": DAILY_NORMAL_MAX, "atencao_ate": DAILY_ATTENTION_MAX},
            },
            "observacoes": observacoes,
        }


def _context(
    state: AppState,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    inicio: date | None,
    fim: date | None,
    today: date,
) -> _Context:
    groups, products = _normalize_scope(selected_group_ids, selected_product_ids)
    return _cached(
        state,
        ("contexto", groups, products, inicio, fim, today),
        lambda: _Context(
            state,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            inicio=inicio,
            fim=fim,
            today=today,
        ),
        bucket=_CTX_CACHE_KEY,
        limit=_CTX_CACHE_MAX,
    )


def _cached(state: AppState, key: tuple, factory, *, bucket: str = _CACHE_KEY, limit: int = _CACHE_MAX):
    """Cache LRU limitado por estado publicado (o estado é imutável após a publicação)."""
    with _cache_lock:
        cache: OrderedDict = state.derived_cache.setdefault(bucket, OrderedDict())
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
    value = factory()
    with _cache_lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)
    return value


def build_management_indicators(
    state: AppState,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    inicio: date | None,
    fim: date | None,
    today: date,
) -> dict[str, Any]:
    groups, products = _normalize_scope(selected_group_ids, selected_product_ids)
    key = ("geral", groups, products, inicio, fim, today)
    return _cached(
        state,
        key,
        lambda: _build_overview(
            _context(
                state,
                selected_group_ids=selected_group_ids,
                selected_product_ids=selected_product_ids,
                inicio=inicio,
                fim=fim,
                today=today,
            )
        ),
    )


def _build_overview(ctx: _Context) -> dict[str, Any]:
    available = ctx.hours_available
    geral = _Agg()
    by_group: dict[str, _Agg] = {}
    by_product: dict[str, _Agg] = {}
    product_groups: dict[str, set[str]] = {}
    by_owner: dict[str, _Agg] = {}
    sem_consultor = 0
    for info in ctx.attendances:
        geral.add(info)
        for gid in info.group_ids:
            by_group.setdefault(gid, _Agg()).add(info)
        pid = info.attendance.produto_id or ""
        by_product.setdefault(pid, _Agg()).add(info)
        product_groups.setdefault(pid, set()).update(info.group_ids)
        if info.owner:
            by_owner.setdefault(info.owner, _Agg()).add(info)
        else:
            sem_consultor += 1

    daily = ctx.daily_entries_by_employee()
    employee_ids = set(by_owner) | set(ctx.ledger.by_employee)
    funcionarios: list[dict[str, Any]] = []
    excess_days: list[dict[str, Any]] = []
    total_atencao = 0
    total_excesso = 0
    for employee_id in employee_ids:
        agg = by_owner.get(employee_id, _Agg())
        payload = agg.payload(hours_available=available)
        carga = ctx.daily_stats(daily.get(employee_id, []))
        total_atencao += carga.get("dias_atencao", 0)
        total_excesso += carga.get("dias_excesso", 0)
        for day, entry in daily.get(employee_id, []):
            if classify_daily_load(entry.horas) == "excesso":
                excess_days.append(
                    {
                        "employee_id": employee_id,
                        "nome": ctx.names.get(employee_id, employee_id),
                        "data": day,
                        "horas": entry.horas,
                    }
                )
        funcionarios.append(
            {
                "employee_id": employee_id,
                "nome": ctx.names.get(employee_id, employee_id),
                "atendimentos_responsavel": payload["atendimentos"],
                "empresas_responsavel": payload["empresas"],
                "prazo": payload["prazo"],
                "meta": payload["meta"],
                **_hours_split(ctx.ledger.employee(employee_id), available=available),
                "carga": carga,
            }
        )
    funcionarios.sort(
        key=lambda row: (-(row["horas_total"] or 0.0), -row["atendimentos_responsavel"], row["nome"].casefold())
    )

    # Com filtro de grupos: só os selecionados e os subgrupos de guarda-chuvas selecionados
    # (um grupo não selecionado não aparece só por sobreposição, ex.: CPP ao filtrar B+P).
    selected = ctx.selected_group_ids
    visible_groups = (
        None
        if selected is None
        else set(selected) | {gid for gid, parent in GROUP_PARENT_ID.items() if parent in selected}
    )
    group_rows = []
    for group in SERVICE_GROUPS:
        agg = by_group.get(group.id)
        if agg is None or (visible_groups is not None and group.id not in visible_groups):
            continue
        group_rows.append(
            {
                "id": group.id,
                "nome": group.nome,
                "papel": GROUP_ROLE.get(group.id, "especifico"),
                "parent_id": GROUP_PARENT_ID.get(group.id),
                "selecionado": selected is None or group.id in selected,
                **agg.payload(hours_available=available),
            }
        )

    project_rows = []
    for pid, agg in by_product.items():
        product = ctx.products_by_id.get(pid) if pid else None
        project_rows.append(
            {
                "id": pid or None,
                "nome": product.nome if product else "Sem projeto identificado",
                "grupo_ids": sorted(product_groups.get(pid, set())),
                **agg.payload(hours_available=available),
            }
        )
    project_rows.sort(key=lambda row: (-row["atendimentos"], row["nome"].casefold()))

    unassigned_hours = ctx.ledger.unmapped
    resp = HoursBucket()
    part = HoursBucket()
    for hours in ctx.ledger.by_employee.values():
        resp.merge(hours.responsavel)
        part.merge(hours.participante)
    part.merge(unassigned_hours)
    sem_horas = resp.sem_horas + part.sem_horas

    granularidade, evolucao = ctx.evolution()

    late = sorted(
        (i for i in ctx.attendances if i.prazo_key == "atrasado"),
        key=lambda i: (i.prazo["dias_restantes"], i.attendance.atendimento_id),
    )
    exceeded = sorted(
        (i for i in ctx.attendances if i.horas["situacao"] == "excedido"),
        key=lambda i: (-(i.horas["percentual_consumido"] or 0.0), i.attendance.atendimento_id),
    )
    excess_days.sort(key=lambda row: (-row["horas"], row["data"], row["nome"].casefold()))

    geral_payload = geral.payload(hours_available=available)
    geral_payload.update(
        {
            "horas_responsavel": resp.amount() if available else None,
            "horas_participante": part.amount() if available else None,
            "horas_nao_mapeadas": unassigned_hours.amount() if available else None,
            "lancamentos_sem_horas": sem_horas if available else 0,
            "lancamentos_sem_data": ctx.ledger.sem_data,
            "sem_consultor": sem_consultor,
            "funcionarios": len(employee_ids),
            "dias_atencao": total_atencao,
            "dias_excesso": total_excesso,
        }
    )
    return {
        **ctx.common(),
        "geral": geral_payload,
        "evolucao": {"granularidade": granularidade, "serie": evolucao},
        "grupos": group_rows,
        "projetos": project_rows,
        "funcionarios": funcionarios,
        "atencao": {
            "atrasados_total": len(late),
            "atrasados": [ctx.attendance_row(i) for i in late[:ATTENTION_LIMIT]],
            "metas_excedidas_total": len(exceeded),
            "metas_excedidas": [ctx.attendance_row(i) for i in exceeded[:ATTENTION_LIMIT]],
            "excesso_carga_total": len(excess_days),
            "excesso_carga": excess_days[:ATTENTION_LIMIT],
        },
    }


def build_employee_indicators(
    state: AppState,
    employee_id: str,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    inicio: date | None,
    fim: date | None,
    today: date,
) -> dict[str, Any] | None:
    groups, products = _normalize_scope(selected_group_ids, selected_product_ids)
    key = ("funcionario", employee_id, groups, products, inicio, fim, today)
    return _cached(
        state,
        key,
        lambda: _build_employee(
            _context(
                state,
                selected_group_ids=selected_group_ids,
                selected_product_ids=selected_product_ids,
                inicio=inicio,
                fim=fim,
                today=today,
            ),
            employee_id,
        ),
    )


def _prazo_order(info: _AttendanceInfo) -> tuple:
    order = {"atrasado": 0, "proximo": 1, "no_prazo": 2, "porte_pendente": 3, "sem_data": 4}
    remaining = info.prazo["dias_restantes"]
    return (order[info.prazo_key], remaining if remaining is not None else 10**6, info.attendance.atendimento_id)


def _build_employee(ctx: _Context, employee_id: str) -> dict[str, Any] | None:
    known = employee_id in ctx.names or employee_id in ctx.known_employees
    if not known or employee_id == UNASSIGNED_EMPLOYEE_ID:
        return {"found": False}
    owned = sorted((i for i in ctx.attendances if i.owner == employee_id), key=_prazo_order)
    agg = _Agg()
    for info in owned:
        agg.add(info)
    payload = agg.payload(hours_available=ctx.hours_available)

    rows = ctx.daily_entries_by_employee().get(employee_id, [])
    carga_serie = [
        {
            "data": day,
            "horas": entry.horas,
            "horas_responsavel": entry.horas_responsavel,
            "horas_participante": entry.horas_participante,
            "situacao": classify_daily_load(entry.horas),
        }
        for day, entry in rows
    ]
    granularidade, evolucao = ctx.evolution(employee_id)
    return {
        "found": True,
        **ctx.common(),
        "employee_id": employee_id,
        "nome": ctx.names.get(employee_id, employee_id),
        **_hours_split(ctx.ledger.employee(employee_id), available=ctx.hours_available),
        "atendimentos_responsavel": payload["atendimentos"],
        "empresas_responsavel": payload["empresas"],
        "prazo": payload["prazo"],
        "meta": payload["meta"],
        "carga": ctx.daily_stats(rows),
        "carga_serie": carga_serie if ctx.hours_available else [],
        "evolucao": {"granularidade": granularidade, "serie": evolucao},
        "atendimentos_total": len(owned),
        "atendimentos": [ctx.attendance_row(i) for i in owned[:EMPLOYEE_ATTENDANCE_LIMIT]],
    }
