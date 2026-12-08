from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models.entities import Atendimento, AtendimentoConsultor, Consultor, DataQualityIssue, ImportBatch, ImportDiff
from app.services.status_rules import (
    FUNNEL_LABELS,
    exclude_from_success_realization,
    group_for,
    is_active,
    is_concluded,
)


@dataclass
class MetricFilters:
    date_from: date | None = None
    date_to: date | None = None
    date_field: str = "data_emissao"  # reference for period filter on list/overview subsets
    status: list[str] | None = None
    produto: list[str] | None = None
    consultor_id: int | None = None
    include_missing: bool = False


def _in_period(d: date | None, start: date | None, end: date | None) -> bool:
    if d is None:
        return False
    if start and d < start:
        return False
    if end and d > end:
        return False
    return True


def realization(apropriado: float | None, previsto: float | None) -> float | None:
    if previsto is None or previsto <= 0:
        return None
    if apropriado is None:
        return None
    return (apropriado / previsto) * 100.0


def days_between(a: date | None, b: date | None) -> int | None:
    if a is None or b is None:
        return None
    return (b - a).days


class MetricsService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def _base_query(self):
        return select(Atendimento).options(selectinload(Atendimento.consultores))

    def list_atendimentos(self, filters: MetricFilters) -> list[Atendimento]:
        rows = list(self.db.scalars(self._base_query()).all())
        return [a for a in rows if self._match(a, filters)]

    def _match(self, a: Atendimento, filters: MetricFilters) -> bool:
        if not filters.include_missing and a.missing_in_current_import:
            return False
        if filters.status and a.status not in filters.status:
            return False
        if filters.produto and (a.produto_nome or "") not in filters.produto:
            return False
        if filters.consultor_id is not None:
            current_batch = self.db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))
            if not current_batch:
                return False
            links = [
                l
                for l in a.consultores
                if l.import_batch_id == current_batch.id and l.consultor_id == filters.consultor_id
            ]
            if not links:
                return False
        # period filter uses configured date field when present
        ref = getattr(a, filters.date_field, None)
        if filters.date_from or filters.date_to:
            if ref is None:
                return False
            if not _in_period(ref, filters.date_from, filters.date_to):
                return False
        return True

    def overview(self, filters: MetricFilters) -> dict[str, Any]:
        items = self.list_atendimentos(filters)
        active = [a for a in items if is_active(a.status, self.settings.active_status_set)]
        concluded = [a for a in items if is_concluded(a.status)]
        canceled = [a for a in items if group_for(a.status) == "cancelado"]
        overdue_active = self._overdue_active(active)
        late_conclusions = self._late_conclusions(concluded)

        prod_prev = sum(a.producao_prevista or 0 for a in items if not exclude_from_success_realization(a.status))
        prod_apr = sum(a.producao_apropriada or 0 for a in items if not exclude_from_success_realization(a.status))
        rec_prev = sum(a.receita_prevista or 0 for a in items if not exclude_from_success_realization(a.status))
        rec_apr = sum(a.receita_apropriada or 0 for a in items if not exclude_from_success_realization(a.status))

        return {
            "total": len(items),
            "carteira_ativa": len(active),
            "carteira_ativa_regra": "provisória: Aceito/Em execução + Aceito/Contratado",
            "concluidos": len(concluded),
            "cancelados": len(canceled),
            "ativos_previsao_vencida": len(overdue_active),
            "concluidos_com_atraso_previsao": len(late_conclusions),
            "producao_prevista": prod_prev,
            "producao_apropriada": prod_apr,
            "receita_prevista": rec_prev,
            "receita_apropriada": rec_apr,
            "realizacao_producao_pct": realization(prod_apr, prod_prev),
            "realizacao_receita_pct": realization(rec_apr, rec_prev),
            "limitacoes": [
                "Produção/receita são totais agregados por atendimento na data da exportação.",
                "Não representam série mensal nem produção individual por consultor.",
                "Negociação→Aceitação não é usada como KPI de prazo.",
            ],
            "by_status": self._count_by(items, lambda a: a.status),
            "by_produto": self._count_by(items, lambda a: a.produto_nome or "Sem produto"),
            "funnel": self.funnel(filters),
            "monthly": self.monthly_series(filters),
            "deadlines": self.deadline_stats(filters),
        }

    def funnel(self, filters: MetricFilters) -> dict[str, Any]:
        items = self.list_atendimentos(filters)
        counts: dict[str, int] = {k: 0 for k in FUNNEL_LABELS}
        by_product: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for a in items:
            g = group_for(a.status)
            label = FUNNEL_LABELS.get(g, "Outro")
            counts[label] = counts.get(label, 0) + 1
            by_product[a.produto_nome or "Sem produto"][label] += 1
        return {
            "description": "Distribuição atual dos registros (não é conversão histórica).",
            "counts": counts,
            "by_product": {k: dict(v) for k, v in by_product.items()},
        }

    def monthly_series(self, filters: MetricFilters) -> dict[str, Any]:
        # Independent of date_field filter for series construction; still apply status/produto/consultor
        base_filters = MetricFilters(
            status=filters.status,
            produto=filters.produto,
            consultor_id=filters.consultor_id,
            include_missing=filters.include_missing,
        )
        items = self.list_atendimentos(base_filters)

        def month_count(getter, extra_pred=None):
            buckets: dict[str, int] = defaultdict(int)
            for a in items:
                if extra_pred and not extra_pred(a):
                    continue
                d = getter(a)
                if filters.date_from or filters.date_to:
                    if not _in_period(d, filters.date_from, filters.date_to):
                        continue
                if d:
                    buckets[d.strftime("%Y-%m")] += 1
            return dict(sorted(buckets.items()))

        return {
            "emissoes": month_count(lambda a: a.data_emissao),
            "aceites": month_count(lambda a: a.data_aceitacao),
            "conclusoes": month_count(lambda a: a.data_conclusao, lambda a: is_concluded(a.status)),
            "notes": [
                "Cada série usa sua própria data de referência.",
                "Conclusões exigem status Concluído.",
            ],
        }

    def deadline_stats(self, filters: MetricFilters) -> dict[str, Any]:
        items = self.list_atendimentos(filters)
        active = [a for a in items if is_active(a.status, self.settings.active_status_set)]
        concluded = [a for a in items if is_concluded(a.status)]

        def collect(pair_name: str, start_attr: str, end_attr: str, subset: Iterable[Atendimento]):
            values = []
            negatives = 0
            for a in subset:
                start = getattr(a, start_attr)
                end = getattr(a, end_attr)
                delta = days_between(start, end)
                if delta is None:
                    continue
                if delta < 0:
                    negatives += 1
                    continue
                values.append(delta)
            return {
                "pair": pair_name,
                "n": len(values),
                "negatives_excluded": negatives,
                "median": _median(values),
                "average": (sum(values) / len(values)) if values else None,
                "p90": _percentile(values, 0.9),
            }

        return {
            "pairs": [
                collect("aceitacao_execucao", "data_aceitacao", "data_execucao", items),
                collect("execucao_encerramento", "data_execucao", "data_encerramento_tecnico", items),
                collect("aceitacao_conclusao", "data_aceitacao", "data_conclusao", concluded),
                collect("encerramento_conclusao", "data_encerramento_tecnico", "data_conclusao", concluded),
            ],
            "ativos_previsao_vencida": [
                {
                    "external_id": a.external_id,
                    "status": a.status,
                    "produto": a.produto_nome,
                    "data_conclusao_prevista": a.data_conclusao_prevista.isoformat()
                    if a.data_conclusao_prevista
                    else None,
                    "dias_vencidos": (date.today() - a.data_conclusao_prevista).days
                    if a.data_conclusao_prevista
                    else None,
                }
                for a in self._overdue_active(active)
            ],
            "concluidos_com_atraso_previsao": [
                {
                    "external_id": a.external_id,
                    "produto": a.produto_nome,
                    "data_conclusao_prevista": a.data_conclusao_prevista.isoformat()
                    if a.data_conclusao_prevista
                    else None,
                    "data_conclusao": a.data_conclusao.isoformat() if a.data_conclusao else None,
                    "dias_atraso": (a.data_conclusao - a.data_conclusao_prevista).days
                    if a.data_conclusao and a.data_conclusao_prevista
                    else None,
                }
                for a in self._late_conclusions(concluded)
            ],
            "blocked_pairs": [
                "negociacao_aceitacao (inversões frequentes — não usado como KPI)",
                "emissao_negociacao (quase sempre D+0 — não usado como duração de etapa)",
            ],
            "stalled_threshold_days": self.settings.stalled_days_threshold,
            "stalled_active": [
                {
                    "external_id": a.external_id,
                    "status": a.status,
                    "days_since_aceitacao": (date.today() - a.data_aceitacao).days if a.data_aceitacao else None,
                }
                for a in active
                if a.data_aceitacao
                and (date.today() - a.data_aceitacao).days >= self.settings.stalled_days_threshold
            ],
            "notes": [
                "Ativos com previsão vencida e concluídos com atraso são grupos distintos.",
                "Limiar de 'parado' é parâmetro gerencial configurável, não meta oficial.",
            ],
        }

    def production_revenue(self, filters: MetricFilters) -> dict[str, Any]:
        items = self.list_atendimentos(filters)
        success_items = [a for a in items if not exclude_from_success_realization(a.status)]

        def agg(subset):
            pp = sum(a.producao_prevista or 0 for a in subset)
            pa = sum(a.producao_apropriada or 0 for a in subset)
            rp = sum(a.receita_prevista or 0 for a in subset)
            ra = sum(a.receita_apropriada or 0 for a in subset)
            return {
                "n": len(subset),
                "producao_prevista": pp,
                "producao_apropriada": pa,
                "producao_gap": pp - pa,
                "realizacao_producao_pct": realization(pa, pp),
                "receita_prevista": rp,
                "receita_apropriada": ra,
                "receita_gap": rp - ra,
                "realizacao_receita_pct": realization(ra, rp),
            }

        by_produto = {}
        by_status = {}
        for a in success_items:
            by_produto.setdefault(a.produto_nome or "Sem produto", []).append(a)
            by_status.setdefault(a.status, []).append(a)

        return {
            "default_scope": "exclui cancelados/arquivados/prospecção (realização de sucesso)",
            "totals_success_scope": agg(success_items),
            "totals_all_filtered": agg(items),
            "by_produto": {k: agg(v) for k, v in by_produto.items()},
            "by_status": {k: agg(v) for k, v in by_status.items()},
            "limitacoes": [
                "Valores agregados por atendimento na data da exportação.",
                "Não dividir por consultor.",
                "Percentual só é calculado com previsto > 0; caso contrário retorna null (não zero artificial).",
            ],
        }

    def consultores(self, filters: MetricFilters, mode: str = "integral") -> dict[str, Any]:
        current = self.db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))
        if not current:
            return {"items": [], "mode": mode}
        items = self.list_atendimentos(filters)
        item_ids = {a.id for a in items}
        links = self.db.scalars(
            select(AtendimentoConsultor).where(AtendimentoConsultor.import_batch_id == current.id)
        ).all()
        cons_map = {c.id: c for c in self.db.scalars(select(Consultor)).all()}

        buckets: dict[int, dict[str, Any]] = {}
        for link in links:
            if link.atendimento_id not in item_ids:
                continue
            atd = next(a for a in items if a.id == link.atendimento_id)
            b = buckets.setdefault(
                link.consultor_id,
                {
                    "consultor_id": link.consultor_id,
                    "nome": cons_map[link.consultor_id].nome if link.consultor_id in cons_map else "?",
                    "atendimentos_integral": 0.0,
                    "carga_rateada": 0.0,
                    "carteira_ativa_integral": 0.0,
                    "carteira_ativa_rateada": 0.0,
                    "multi_count": 0,
                    "by_produto": defaultdict(float),
                },
            )
            weight = 1.0 if mode == "integral" else link.share
            b["atendimentos_integral"] += 1
            b["carga_rateada"] += link.share
            if is_active(atd.status, self.settings.active_status_set):
                b["carteira_ativa_integral"] += 1
                b["carteira_ativa_rateada"] += link.share
            if atd.has_multiple_consultores:
                b["multi_count"] += 1
            b["by_produto"][atd.produto_nome or "Sem produto"] += weight

        result = []
        for b in buckets.values():
            result.append(
                {
                    **b,
                    "by_produto": dict(b["by_produto"]),
                    "valor_exibido": b["atendimentos_integral"] if mode == "integral" else b["carga_rateada"],
                    "carteira_ativa_exibida": b["carteira_ativa_integral"]
                    if mode == "integral"
                    else b["carteira_ativa_rateada"],
                }
            )
        result.sort(key=lambda x: x["valor_exibido"], reverse=True)
        return {
            "mode": mode,
            "disclaimer": (
                "Contagem integral associa o atendimento a todos os consultores. "
                "Rateio é estimativa de distribuição de carga, não comprovação de participação. "
                "Não constitui ranking de desempenho nem produção individual."
            ),
            "items": result,
            "concentration_active_by_consultor": [
                {"nome": r["nome"], "carteira_ativa": r["carteira_ativa_exibida"]} for r in result[:15]
            ],
        }

    def quality(self, import_batch_id: int | None = None) -> dict[str, Any]:
        q = select(DataQualityIssue)
        if import_batch_id:
            q = q.where(DataQualityIssue.import_batch_id == import_batch_id)
        else:
            current = self.db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))
            if current:
                q = q.where(DataQualityIssue.import_batch_id == current.id)
        issues = list(self.db.scalars(q.order_by(DataQualityIssue.id.desc())).all())
        by_code: dict[str, int] = defaultdict(int)
        by_sev: dict[str, int] = defaultdict(int)
        for i in issues:
            by_code[i.code] += 1
            by_sev[i.severity] += 1
        items = self.list_atendimentos(MetricFilters(include_missing=True))
        with_ind = sum(1 for a in items if a.has_indicadores)
        with_inp = sum(1 for a in items if a.has_inputs)
        multi = sum(1 for a in items if a.has_multiple_consultores)
        return {
            "summary": {
                "total_issues": len(issues),
                "by_severity": dict(by_sev),
                "by_code": dict(by_code),
                "multi_consultores": multi,
                "indicadores_coverage": {"with": with_ind, "total": len(items)},
                "inputs_coverage": {"with": with_inp, "total": len(items)},
            },
            "issues": [
                {
                    "id": i.id,
                    "severity": i.severity,
                    "code": i.code,
                    "entity_type": i.entity_type,
                    "entity_key": i.entity_key,
                    "field_name": i.field_name,
                    "message": i.message,
                    "recommendation": i.recommendation,
                    "import_batch_id": i.import_batch_id,
                }
                for i in issues[:500]
            ],
        }

    def import_diffs(self, import_batch_id: int) -> dict[str, Any]:
        diffs = list(
            self.db.scalars(select(ImportDiff).where(ImportDiff.import_batch_id == import_batch_id)).all()
        )
        by_type: dict[str, int] = defaultdict(int)
        for d in diffs:
            by_type[d.change_type] += 1
        return {
            "disclaimer": "Mudanças entre importações — não constituem histórico real de eventos do SGT.",
            "by_type": dict(by_type),
            "items": [
                {
                    "change_type": d.change_type,
                    "atendimento_external_id": d.atendimento_external_id,
                    "field_name": d.field_name,
                    "old_value": d.old_value,
                    "new_value": d.new_value,
                    "note": d.note,
                }
                for d in diffs[:1000]
            ],
        }

    def _overdue_active(self, active: list[Atendimento]) -> list[Atendimento]:
        today = date.today()
        return [
            a
            for a in active
            if a.data_conclusao_prevista is not None and a.data_conclusao_prevista < today
        ]

    def _late_conclusions(self, concluded: list[Atendimento]) -> list[Atendimento]:
        return [
            a
            for a in concluded
            if a.data_conclusao
            and a.data_conclusao_prevista
            and a.data_conclusao > a.data_conclusao_prevista
        ]

    @staticmethod
    def _count_by(items: list[Atendimento], key_fn) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for a in items:
            out[str(key_fn(a))] += 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def _median(values: list[int | float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2:
        return float(s[mid])
    return float(s[mid - 1] + s[mid]) / 2.0


def _percentile(values: list[int | float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round(p * (len(s) - 1)))))
    return float(s[idx])
