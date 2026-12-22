"""Regras centrais de horas apropriadas: responsável, participante e total envolvido.

Fonte única para cards, resumo e detalhes. Cada lançamento SGT (deduplicado pelo
identificador) pertence a exatamente um colaborador e um atendimento, portanto entra
em uma única dimensão:

- responsável: lançamento do funcionário em atendimento cujo responsável estimado
  (colaborador do lançamento mais recente) é ele mesmo;
- participante: lançamento do funcionário em atendimento de outro responsável ou sem
  responsável identificado.

Total envolvido = responsável + participante. O responsável é uma estimativa, não uma
atribuição oficial do SGT. Nenhuma hora é criada: lançamentos sem quantidade são
contados como "sem horas" e tornam o status parcial/indisponível.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from app.services.producao_hours import ProductionLaunch
from app.services.simple_store import UNASSIGNED_EMPLOYEE_ID, AppState

ROLE_RESPONSAVEL = "responsavel"
ROLE_PARTICIPANTE = "participante"


@dataclass
class HoursBucket:
    horas: float = 0.0
    lancamentos: int = 0
    sem_horas: int = 0

    def add(self, launch: ProductionLaunch) -> None:
        self.lancamentos += 1
        if launch.hours is None:
            self.sem_horas += 1
        else:
            self.horas += launch.hours

    def merge(self, other: HoursBucket) -> None:
        self.horas += other.horas
        self.lancamentos += other.lancamentos
        self.sem_horas += other.sem_horas

    def value_status(self) -> tuple[float | None, str]:
        """Mesma semântica de `sum_launch_hours`."""
        if self.lancamentos == 0:
            return None, "no_launches"
        if self.sem_horas and self.horas > 0:
            return self.horas, "partial"
        if self.sem_horas and self.horas == 0:
            return None, "unavailable"
        return self.horas, "calculated"

    def amount(self) -> float:
        return self.horas


@dataclass
class EmployeeHours:
    responsavel: HoursBucket = field(default_factory=HoursBucket)
    participante: HoursBucket = field(default_factory=HoursBucket)

    @property
    def total(self) -> HoursBucket:
        combined = HoursBucket()
        combined.merge(self.responsavel)
        combined.merge(self.participante)
        return combined


@dataclass
class AttendanceHours:
    responsavel_employee_id: str | None
    responsavel: HoursBucket = field(default_factory=HoursBucket)
    participantes: HoursBucket = field(default_factory=HoursBucket)
    por_colaborador: dict[str, HoursBucket] = field(default_factory=dict)

    @property
    def total(self) -> HoursBucket:
        combined = HoursBucket()
        combined.merge(self.responsavel)
        combined.merge(self.participantes)
        return combined


@dataclass
class DateHours:
    """Horas de uma data de apropriação (SP) por papel; sem funcionário mapeado = participante."""

    horas_responsavel: float = 0.0
    horas_participante: float = 0.0
    lancamentos: int = 0
    atendimentos: set[str] = field(default_factory=set)

    @property
    def horas(self) -> float:
        return self.horas_responsavel + self.horas_participante


def attendance_responsible_employees(state: AppState) -> dict[str, str | None]:
    """atendimento_id → funcionário responsável estimado (None = sem consultor)."""
    out: dict[str, str | None] = {}
    for employee_id, companies in state.companies_by_employee.items():
        owner = None if employee_id == UNASSIGNED_EMPLOYEE_ID else employee_id
        for company in companies:
            for att in company.atendimentos:
                out.setdefault(att.atendimento_id, owner)
    return out


def unique_launches(launches: Iterable[ProductionLaunch]) -> Iterable[ProductionLaunch]:
    seen: set[str] = set()
    for launch in launches:
        if launch.launch_id in seen:
            continue
        seen.add(launch.launch_id)
        yield launch


class HoursLedger:
    """Agregação única dos lançamentos de um escopo de atendimentos.

    `periodo` (datas de apropriação em America/Sao_Paulo, inclusivas) restringe os
    lançamentos; com período definido, lançamentos sem data de apropriação ficam de fora.
    `track_dates` acumula, na mesma passagem, as horas por data (geral e por funcionário).
    """

    def __init__(
        self,
        state: AppState,
        *,
        atendimento_ids: set[str] | None,
        periodo: tuple[date | None, date | None] | None = None,
        track_dates: bool = False,
    ) -> None:
        self.state = state
        self.scope = atendimento_ids
        inicio, fim = periodo or (None, None)
        self._inicio = inicio.isoformat() if inicio else None
        self._fim = fim.isoformat() if fim else None
        self.responsible = attendance_responsible_employees(state)
        self.colab_to_employee = dict(state.colab_id_to_employee_id)
        self.by_employee: dict[str, EmployeeHours] = {}
        self.by_attendance: dict[str, AttendanceHours] = {}
        self.unmapped = HoursBucket()
        self.track_dates = track_dates
        self.by_date: dict[str, DateHours] = {}
        self.by_employee_date: dict[str, dict[str, DateHours]] = {}
        self.sem_data = 0
        for launch in unique_launches(state.production_launches):
            if self.included(launch):
                self._add(launch)

    def included(self, launch: ProductionLaunch) -> bool:
        if self.scope is not None and launch.atendimento_id not in self.scope:
            return False
        if self._inicio is None and self._fim is None:
            return True
        day = launch.apropriacao_date
        if not day:
            return False
        if self._inicio is not None and day < self._inicio:
            return False
        return self._fim is None or day <= self._fim

    def classify(self, launch: ProductionLaunch) -> tuple[str | None, str]:
        """(funcionário, papel) do lançamento; sem funcionário mapeado conta como participante."""
        employee = self.colab_to_employee.get(launch.colaborador_id)
        owner = self.responsible.get(launch.atendimento_id)
        if employee and owner is not None and owner == employee:
            return employee, ROLE_RESPONSAVEL
        return employee, ROLE_PARTICIPANTE

    def _add_date(self, launch: ProductionLaunch, employee: str | None, role: str) -> None:
        day = launch.apropriacao_date
        if not day:
            self.sem_data += 1
            return
        targets = [self.by_date.setdefault(day, DateHours())]
        if employee:
            targets.append(self.by_employee_date.setdefault(employee, {}).setdefault(day, DateHours()))
        for bucket in targets:
            bucket.lancamentos += 1
            bucket.atendimentos.add(launch.atendimento_id)
            if launch.hours is None:
                continue
            if role == ROLE_RESPONSAVEL:
                bucket.horas_responsavel += launch.hours
            else:
                bucket.horas_participante += launch.hours

    def _add(self, launch: ProductionLaunch) -> None:
        owner = self.responsible.get(launch.atendimento_id)
        att = self.by_attendance.get(launch.atendimento_id)
        if att is None:
            att = AttendanceHours(responsavel_employee_id=owner)
            self.by_attendance[launch.atendimento_id] = att
        att.por_colaborador.setdefault(launch.colaborador_id, HoursBucket()).add(launch)

        employee, role = self.classify(launch)
        if self.track_dates:
            self._add_date(launch, employee, role)
        if not employee:
            # Não esperado após o mapeamento completo; mantido visível para auditoria.
            self.unmapped.add(launch)
            att.participantes.add(launch)
            return
        hours = self.by_employee.setdefault(employee, EmployeeHours())
        if role == ROLE_RESPONSAVEL:
            hours.responsavel.add(launch)
            att.responsavel.add(launch)
        else:
            hours.participante.add(launch)
            att.participantes.add(launch)

    def employee(self, employee_id: str) -> EmployeeHours:
        return self.by_employee.get(employee_id) or EmployeeHours()

    def attendance(self, atendimento_id: str) -> AttendanceHours:
        return self.by_attendance.get(atendimento_id) or AttendanceHours(
            responsavel_employee_id=self.responsible.get(atendimento_id)
        )


def _dimension_value(bucket: HoursBucket, total: float | None) -> float | None:
    """Dimensão sem lançamentos vale 0 quando o total existe; sem quantidade = None."""
    if bucket.lancamentos == 0:
        return 0.0 if total is not None else None
    value, _ = bucket.value_status()
    return value


def employee_hours_payload(hours: EmployeeHours, *, available: bool) -> dict[str, Any]:
    """Campos de horas de um funcionário (cards e detalhe)."""
    if not available:
        return {
            "horas_apropriadas": None,
            "horas_status": "unavailable",
            "horas_responsavel": None,
            "horas_participante": None,
            "horas_total_envolvido": None,
            "lancamentos_responsavel": 0,
            "lancamentos_participante": 0,
        }
    total, status = hours.total.value_status()
    return {
        # Compatibilidade: horas_apropriadas = total envolvido no escopo.
        "horas_apropriadas": total,
        "horas_status": status,
        "horas_responsavel": _dimension_value(hours.responsavel, total),
        "horas_participante": _dimension_value(hours.participante, total),
        "horas_total_envolvido": total,
        "lancamentos_responsavel": hours.responsavel.lancamentos,
        "lancamentos_participante": hours.participante.lancamentos,
    }


def attendance_hours_breakdown(
    att: AttendanceHours,
    *,
    colab_names: dict[str, str],
    colab_to_employee: dict[str, str],
) -> dict[str, Any]:
    """Origem auditável das horas de um atendimento (por colaborador e papel)."""
    rows = []
    for colab_id, bucket in sorted(att.por_colaborador.items(), key=lambda kv: kv[0]):
        employee = colab_to_employee.get(colab_id)
        value, status = bucket.value_status()
        rows.append(
            {
                "colaborador_id": colab_id,
                "nome": colab_names.get(colab_id, f"Colaborador {colab_id}"),
                "employee_id": employee,
                "papel": (
                    ROLE_RESPONSAVEL
                    if employee is not None and employee == att.responsavel_employee_id
                    else ROLE_PARTICIPANTE
                ),
                "horas": value,
                "horas_status": status,
                "lancamentos": bucket.lancamentos,
            }
        )
    total, _ = att.total.value_status()
    return {
        "horas_responsavel": _dimension_value(att.responsavel, total),
        "horas_participantes": _dimension_value(att.participantes, total),
        "lancamentos_por_colaborador": rows,
    }
