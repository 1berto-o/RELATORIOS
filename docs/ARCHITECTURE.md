# Arquitetura — Release 1

> **Documento histórico.** Descreve a camada SQLAlchemy da Release 1, que não é usada pela API
> atual (`app.main`). Arquitetura vigente: persistência por snapshots em PostgreSQL
> (`docs/PERSISTENCIA_E_BACKUP.md`), publicação (`docs/DEPLOY.md`) e reversão
> (`docs/ROLLBACK.md`).

## Camadas

1. **Raw / Importação** (`import_batches`, `raw_sheet_rows`, arquivos em `backend/uploads/committed`)
2. **Normalização** (`atendimentos`, `consultores`, `atendimento_consultores`, `produtos`, `unidades`, `status_catalog`, indicadores/inputs)
3. **Snapshots** (`atendimento_snapshots`, `import_diffs`) — mudanças entre importações
4. **Métricas / Qualidade** (`services/metrics.py`, `data_quality_issues`, `metric_definitions`)

## Origens

- `adapters/excel` — implementado
- `adapters/api_future` — stub para evolução

## Regras de negócio centralizadas

- Status/carteira ativa: `services/status_rules.py` + `ACTIVE_STATUSES` env
- Cálculos: `services/metrics.py` (não na UI)
- Versão de métricas: `metric_definitions.version`

## Segurança

- Importação exige `ADMIN_API_TOKEN`
- PII de clientes não persiste na camada analítica
- Sem segredos hardcoded de produção (token default apenas para desenvolvimento local)
