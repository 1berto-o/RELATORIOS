from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models.entities import (
    Atendimento,
    AtendimentoConsultor,
    Consultor,
    Empresa,
    ImportBatch,
    ImportDiff,
)
from app.services.parsing import mask_documento
from app.services.status_rules import group_for, is_active, is_concluded


class DirectoryService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def _current_batch(self) -> ImportBatch | None:
        return self.db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))

    def _current_links(self) -> list[AtendimentoConsultor]:
        batch = self._current_batch()
        if not batch:
            return []
        return list(
            self.db.scalars(
                select(AtendimentoConsultor).where(AtendimentoConsultor.import_batch_id == batch.id)
            ).all()
        )

    def _atendimentos_map(self) -> dict[int, Atendimento]:
        rows = self.db.scalars(
            select(Atendimento).options(selectinload(Atendimento.empresa)).where(
                Atendimento.missing_in_current_import.is_(False)
            )
        ).all()
        return {a.id: a for a in rows}

    def list_funcionarios(self, q: str | None = None, sort: str = "nome") -> list[dict[str, Any]]:
        links = self._current_links()
        atd_map = self._atendimentos_map()
        cons = {c.id: c for c in self.db.scalars(select(Consultor)).all()}
        today = date.today()

        buckets: dict[int, dict[str, Any]] = {}
        for link in links:
            atd = atd_map.get(link.atendimento_id)
            if not atd:
                continue
            b = buckets.setdefault(
                link.consultor_id,
                {
                    "id": link.consultor_id,
                    "nome": cons.get(link.consultor_id).nome if link.consultor_id in cons else "?",
                    "status_profissional": cons.get(link.consultor_id).status if link.consultor_id in cons else None,
                    "unidade": cons.get(link.consultor_id).unidade if link.consultor_id in cons else None,
                    "atendimento_ids": set(),
                    "empresa_ids": set(),
                    "ativos": 0,
                    "concluidos": 0,
                    "cancelados": 0,
                    "atrasados": 0,
                    "compartilhados": 0,
                    "by_status": Counter(),
                },
            )
            if atd.id in b["atendimento_ids"]:
                continue
            b["atendimento_ids"].add(atd.id)
            if atd.empresa_id:
                b["empresa_ids"].add(atd.empresa_id)
            b["by_status"][atd.status] += 1
            if is_active(atd.status, self.settings.active_status_set):
                b["ativos"] += 1
                if atd.data_conclusao_prevista and atd.data_conclusao_prevista < today:
                    b["atrasados"] += 1
            if is_concluded(atd.status):
                b["concluidos"] += 1
            if group_for(atd.status) == "cancelado":
                b["cancelados"] += 1
            if atd.has_multiple_consultores:
                b["compartilhados"] += 1

        items = []
        for b in buckets.values():
            item = {
                "id": b["id"],
                "nome": b["nome"],
                "status_profissional": b["status_profissional"],
                "unidade": b["unidade"],
                "atendimentos": len(b["atendimento_ids"]),
                "empresas": len(b["empresa_ids"]),
                "carteira_ativa": b["ativos"],
                "concluidos": b["concluidos"],
                "cancelados": b["cancelados"],
                "atrasados": b["atrasados"],
                "compartilhados": b["compartilhados"],
                "by_status": dict(b["by_status"]),
                "disclaimer": "Quantidade de atendimentos não comprova produtividade ou desempenho.",
            }
            items.append(item)

        if q:
            ql = q.lower()
            items = [i for i in items if ql in i["nome"].lower()]

        reverse = sort.startswith("-")
        key = sort.lstrip("-")
        allowed = {
            "nome": lambda i: i["nome"].lower(),
            "atendimentos": lambda i: i["atendimentos"],
            "empresas": lambda i: i["empresas"],
            "carteira_ativa": lambda i: i["carteira_ativa"],
            "atrasados": lambda i: i["atrasados"],
        }
        items.sort(key=allowed.get(key, allowed["nome"]), reverse=reverse)
        return items

    def funcionario_detail(self, consultor_id: int) -> dict[str, Any] | None:
        cons = self.db.get(Consultor, consultor_id)
        if not cons:
            return None
        batch = self._current_batch()
        if not batch:
            return {"id": cons.id, "nome": cons.nome, "atendimentos": [], "empresas": [], "resumo": {}}

        link_ids = {
            l.atendimento_id
            for l in self.db.scalars(
                select(AtendimentoConsultor).where(
                    AtendimentoConsultor.import_batch_id == batch.id,
                    AtendimentoConsultor.consultor_id == consultor_id,
                )
            )
        }
        atds: list[Atendimento] = []
        if link_ids:
            atds = list(
                self.db.scalars(
                    select(Atendimento)
                    .options(selectinload(Atendimento.empresa))
                    .where(Atendimento.id.in_(link_ids))
                ).all()
            )

        today = date.today()
        empresas: dict[int, dict[str, Any]] = {}
        for a in atds:
            if not a.empresa_id or not a.empresa:
                continue
            e = empresas.setdefault(
                a.empresa_id,
                {
                    "id": a.empresa_id,
                    "nome": a.empresa.nome,
                    "documento_mascarado": mask_documento(a.empresa.documento),
                    "atendimentos": 0,
                    "produtos": set(),
                    "statuses": Counter(),
                    "atrasados": 0,
                    "ultima_aceitacao": None,
                    "compartilhado": False,
                },
            )
            e["atendimentos"] += 1
            if a.produto_nome:
                e["produtos"].add(a.produto_nome)
            e["statuses"][a.status] += 1
            if (
                is_active(a.status, self.settings.active_status_set)
                and a.data_conclusao_prevista
                and a.data_conclusao_prevista < today
            ):
                e["atrasados"] += 1
            if a.has_multiple_consultores:
                e["compartilhado"] = True
            if a.data_aceitacao and (
                e["ultima_aceitacao"] is None or a.data_aceitacao.isoformat() > e["ultima_aceitacao"]
            ):
                e["ultima_aceitacao"] = a.data_aceitacao.isoformat()

        empresas_list = []
        for e in empresas.values():
            empresas_list.append(
                {
                    **e,
                    "produtos": sorted(e["produtos"]),
                    "statuses": dict(e["statuses"]),
                }
            )
        empresas_list.sort(key=lambda x: (-x["atrasados"], -x["atendimentos"], x["nome"]))

        return {
            "id": cons.id,
            "nome": cons.nome,
            "status_profissional": cons.status,
            "unidade": cons.unidade,
            "regional": cons.regional,
            "disclaimer": (
                "Empresas e atendimentos associados a este funcionário. "
                "Registros com vários consultores aparecem em mais de um perfil e não "
                "indicam responsabilidade exclusiva."
            ),
            "resumo": {
                "atendimentos": len(atds),
                "empresas": len(empresas_list),
                "ativos": sum(1 for a in atds if is_active(a.status, self.settings.active_status_set)),
                "concluidos": sum(1 for a in atds if is_concluded(a.status)),
                "cancelados": sum(1 for a in atds if group_for(a.status) == "cancelado"),
                "atrasados": sum(
                    1
                    for a in atds
                    if is_active(a.status, self.settings.active_status_set)
                    and a.data_conclusao_prevista
                    and a.data_conclusao_prevista < today
                ),
                "compartilhados": sum(1 for a in atds if a.has_multiple_consultores),
                "by_status": dict(Counter(a.status for a in atds)),
                "by_produto": dict(Counter(a.produto_nome or "Sem produto" for a in atds)),
            },
            "empresas": empresas_list,
            "atendimentos": [self._atd_brief(a, today) for a in sorted(atds, key=lambda x: x.external_id)],
        }

    def list_empresas(self, q: str | None = None, sort: str = "nome") -> list[dict[str, Any]]:
        batch = self._current_batch()
        atds = list(
            self.db.scalars(
                select(Atendimento).options(selectinload(Atendimento.empresa)).where(
                    Atendimento.missing_in_current_import.is_(False)
                )
            )
        )
        links = self._current_links()
        cons = {c.id: c for c in self.db.scalars(select(Consultor)).all()}
        atd_cons: dict[int, set[int]] = defaultdict(set)
        for l in links:
            atd_cons[l.atendimento_id].add(l.consultor_id)

        today = date.today()
        buckets: dict[int, dict[str, Any]] = {}
        for a in atds:
            if not a.empresa_id or not a.empresa:
                continue
            b = buckets.setdefault(
                a.empresa_id,
                {
                    "id": a.empresa_id,
                    "nome": a.empresa.nome,
                    "documento_mascarado": mask_documento(a.empresa.documento),
                    "setor": a.empresa.setor,
                    "atendimentos": 0,
                    "produtos": set(),
                    "statuses": Counter(),
                    "funcionarios": set(),
                    "atrasados": 0,
                },
            )
            b["atendimentos"] += 1
            if a.produto_nome:
                b["produtos"].add(a.produto_nome)
            b["statuses"][a.status] += 1
            for cid in atd_cons.get(a.id, set()):
                b["funcionarios"].add(cid)
            if (
                is_active(a.status, self.settings.active_status_set)
                and a.data_conclusao_prevista
                and a.data_conclusao_prevista < today
            ):
                b["atrasados"] += 1

        items = []
        for b in buckets.values():
            status_pref = b["statuses"].most_common(1)[0][0] if b["statuses"] else None
            items.append(
                {
                    "id": b["id"],
                    "nome": b["nome"],
                    "documento_mascarado": b["documento_mascarado"],
                    "setor": b["setor"],
                    "atendimentos": b["atendimentos"],
                    "produtos": sorted(b["produtos"]),
                    "status_predominante": status_pref,
                    "by_status": dict(b["statuses"]),
                    "funcionarios_count": len(b["funcionarios"]),
                    "funcionarios": [
                        {"id": cid, "nome": cons[cid].nome}
                        for cid in sorted(b["funcionarios"], key=lambda i: cons.get(i).nome if i in cons else "")
                        if cid in cons
                    ],
                    "atrasados": b["atrasados"],
                    "tem_pendencias": b["atrasados"] > 0,
                }
            )

        if q:
            ql = q.lower()
            items = [i for i in items if ql in i["nome"].lower() or ql in (i["setor"] or "").lower()]

        reverse = sort.startswith("-")
        key = sort.lstrip("-")
        allowed = {
            "nome": lambda i: i["nome"].lower(),
            "atendimentos": lambda i: i["atendimentos"],
            "atrasados": lambda i: i["atrasados"],
            "funcionarios": lambda i: i["funcionarios_count"],
        }
        items.sort(key=allowed.get(key, allowed["nome"]), reverse=reverse)
        return items

    def empresa_detail(self, empresa_id: int) -> dict[str, Any] | None:
        empresa = self.db.get(Empresa, empresa_id)
        if not empresa:
            return None
        batch = self._current_batch()
        atds = list(
            self.db.scalars(
                select(Atendimento).where(
                    Atendimento.empresa_id == empresa_id,
                    Atendimento.missing_in_current_import.is_(False),
                )
            )
        )
        links = []
        if batch and atds:
            ids = [a.id for a in atds]
            links = list(
                self.db.scalars(
                    select(AtendimentoConsultor).where(
                        AtendimentoConsultor.import_batch_id == batch.id,
                        AtendimentoConsultor.atendimento_id.in_(ids),
                    )
                )
            )
        cons = {c.id: c for c in self.db.scalars(select(Consultor)).all()}
        today = date.today()
        funcionarios: dict[int, dict[str, Any]] = {}
        for l in links:
            a = next((x for x in atds if x.id == l.atendimento_id), None)
            if not a or l.consultor_id not in cons:
                continue
            f = funcionarios.setdefault(
                l.consultor_id,
                {
                    "id": l.consultor_id,
                    "nome": cons[l.consultor_id].nome,
                    "atendimentos": 0,
                    "compartilhados": 0,
                },
            )
            f["atendimentos"] += 1
            if a.has_multiple_consultores:
                f["compartilhados"] += 1

        diffs = []
        if batch:
            ext_ids = [a.external_id for a in atds]
            if ext_ids:
                diffs = list(
                    self.db.scalars(
                        select(ImportDiff)
                        .where(ImportDiff.atendimento_external_id.in_(ext_ids))
                        .order_by(ImportDiff.id.desc())
                        .limit(100)
                    )
                )

        return {
            "id": empresa.id,
            "nome": empresa.nome,
            "nome_fantasia": empresa.nome_fantasia,
            "documento_mascarado": mask_documento(empresa.documento),
            "setor": empresa.setor,
            "porte_receita": empresa.porte_receita,
            "porte_contratacao": empresa.porte_contratacao,
            "municipio": empresa.municipio,
            "uf": empresa.uf,
            "disclaimer": (
                "Funcionários listados possuem atendimentos associados a esta empresa. "
                "Não implica exclusividade de responsabilidade."
            ),
            "resumo": {
                "atendimentos": len(atds),
                "funcionarios": len(funcionarios),
                "ativos": sum(1 for a in atds if is_active(a.status, self.settings.active_status_set)),
                "concluidos": sum(1 for a in atds if is_concluded(a.status)),
                "atrasados": sum(
                    1
                    for a in atds
                    if is_active(a.status, self.settings.active_status_set)
                    and a.data_conclusao_prevista
                    and a.data_conclusao_prevista < today
                ),
                "by_status": dict(Counter(a.status for a in atds)),
                "by_produto": dict(Counter(a.produto_nome or "Sem produto" for a in atds)),
            },
            "funcionarios": sorted(funcionarios.values(), key=lambda x: (-x["atendimentos"], x["nome"])),
            "atendimentos": [self._atd_brief(a, today) for a in sorted(atds, key=lambda x: x.external_id)],
            "mudancas_entre_importacoes": {
                "disclaimer": "Observações entre importações — não são histórico real de eventos do SGT.",
                "items": [
                    {
                        "atendimento_external_id": d.atendimento_external_id,
                        "change_type": d.change_type,
                        "field_name": d.field_name,
                        "old_value": d.old_value,
                        "new_value": d.new_value,
                    }
                    for d in diffs
                ],
            },
        }

    def _atd_brief(self, a: Atendimento, today: date) -> dict[str, Any]:
        overdue = bool(
            is_active(a.status, self.settings.active_status_set)
            and a.data_conclusao_prevista
            and a.data_conclusao_prevista < today
        )
        return {
            "external_id": a.external_id,
            "empresa_id": a.empresa_id,
            "empresa_nome": a.empresa.nome if a.empresa else None,
            "produto_nome": a.produto_nome,
            "status": a.status,
            "data_emissao": a.data_emissao.isoformat() if a.data_emissao else None,
            "data_aceitacao": a.data_aceitacao.isoformat() if a.data_aceitacao else None,
            "data_execucao": a.data_execucao.isoformat() if a.data_execucao else None,
            "data_conclusao": a.data_conclusao.isoformat() if a.data_conclusao else None,
            "data_conclusao_prevista": a.data_conclusao_prevista.isoformat()
            if a.data_conclusao_prevista
            else None,
            "prazo_status": "vencido" if overdue else ("previsto" if a.data_conclusao_prevista else "sem_previsao"),
            "has_multiple_consultores": a.has_multiple_consultores,
            "consultores_raw": a.consultores_raw,
        }
