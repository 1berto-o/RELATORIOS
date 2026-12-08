from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import MetricDefinition

DEFINITIONS = [
    {
        "code": "V1_TOTAL",
        "name": "Total de atendimentos",
        "description": "Quantidade de atendimentos no escopo filtrado.",
        "formula": "count(atendimento)",
        "unit": "un",
        "priority": "P1",
        "limitations": "Depende do filtro da exportação.",
        "inclusion_rules": "Registros presentes na importação corrente (exceto missing, por padrão).",
        "exclusion_rules": "Opcionalmente ausentes da exportação atual.",
    },
    {
        "code": "V7_CARTEIRA_ATIVA",
        "name": "Carteira ativa",
        "description": "Atendimentos em status ativos (regra provisória).",
        "formula": "count(status in {Aceito/Em execução, Aceito/Contratado})",
        "unit": "un",
        "priority": "P1",
        "limitations": "Classificação provisória; configurável.",
        "inclusion_rules": "Status ativos configurados.",
        "exclusion_rules": "Concluído, cancelado, arquivado, prospecção.",
    },
    {
        "code": "T1_ACEITE_CONCLUSAO",
        "name": "Lead time aceitação → conclusão",
        "description": "Dias entre aceitação e conclusão.",
        "formula": "data_conclusao - data_aceitacao",
        "unit": "dias",
        "priority": "P1",
        "limitations": "Somente concluídos; diferenças negativas geram alerta e são excluídas.",
        "inclusion_rules": "Status Concluído com ambas as datas.",
        "exclusion_rules": "Nulos ou intervalos negativos.",
    },
    {
        "code": "P2_REALIZACAO_PRODUCAO",
        "name": "Realização de produção",
        "description": "Percentual apropriado/previsto.",
        "formula": "apropriado / previsto * 100",
        "unit": "%",
        "priority": "P1",
        "limitations": "Agregado por atendimento; não individual; null se previsto<=0.",
        "inclusion_rules": "Escopo de sucesso por padrão.",
        "exclusion_rules": "Cancelados/arquivados/prospecção no escopo padrão.",
    },
    {
        "code": "C1_CARGA_CONSULTOR",
        "name": "Atendimentos por consultor",
        "description": "Associação N:N com contagem integral ou rateio.",
        "formula": "count ou sum(1/n)",
        "unit": "un",
        "priority": "P1",
        "limitations": "Não é ranking de desempenho nem produção individual.",
        "inclusion_rules": "Consultores extraídos do campo CONSULTORES.",
        "exclusion_rules": "Não atribui receita/produção.",
    },
]


def ensure_metric_definitions(db: Session) -> None:
    for item in DEFINITIONS:
        exists = db.scalar(select(MetricDefinition).where(MetricDefinition.code == item["code"]))
        if exists:
            continue
        db.add(MetricDefinition(**item, version="1.0.0"))
    db.commit()
