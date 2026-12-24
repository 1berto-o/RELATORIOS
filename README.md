# GESTOR B+P

Consulta operacional do Brasil Mais Produtivo a partir de **sincronização SGT** ou planilha Excel.

A consulta **não exige login**. Sincronização, importação, limpeza, backup e restauração são
operações administrativas protegidas pelo segredo `ADMIN_API_TOKEN` e executadas pela
ferramenta local `tools/gestor_admin.py`. Em produção os dados persistem em PostgreSQL (Neon).

## Fluxo

1. Administrador sincroniza com o SGT **ou** importa Excel (`.xlsx`) via `tools/gestor_admin.py`
2. Escolher um ou vários produtos no filtro dinâmico
3. Ver responsáveis estimados
4. Selecionar um responsável
5. Ver empresas com atendimento **Aceito/Em execução** nos produtos selecionados
6. Consultar porte, produto, datas, prazo e contagem regressiva

Seleção inicial: Manufatura Enxuta e Eficiência Energética (IDs 869/870 quando presentes). O filtro é por navegador e não altera o estado global. O catálogo SGT vem de `GET /integracao-produto-nacional` na sincronização.

Atendimentos sem horas de produção apropriada aparecem em **Sem consultor identificado**.

## Indicadores gerenciais

Área **Indicadores** (visão geral, setores e funcionários), com os mesmos filtros de grupos e
projetos e seleção de período. Agregação no backend, em cache por snapshot publicado:

- `GET /api/indicadores?grupo=…&produto=…&inicio=AAAA-MM-DD&fim=AAAA-MM-DD`
- `GET /api/indicadores/funcionarios/{id}` (mesmos parâmetros): carga diária, evolução e
  atendimentos sob responsabilidade estimada

Regras: meta de horas por atendimento 76/96/120 h (micro/pequena/demais; consumo acumulado);
prazo 75/90/120 dias a partir da execução; carga diária ≤ 8 h normal, até 10 h atenção, acima
excesso (todos os grupos, projetos e status); responsável × participante sem duplicidade;
datas em America/Sao_Paulo. O período filtra apenas as horas; prazos e metas refletem a posição
atual. Somente atendimentos Aceito/Em execução são carregados (concluídos indisponíveis).

## Financeiro

Área **Financeiro**, com os mesmos filtros e período. Fontes da API de integração do SGT,
coletadas na sincronização (etapa opcional: falhas ficam no diagnóstico `fontes`):

- `GET /api/financeiro?grupo=…&produto=…&inicio=AAAA-MM-DD&fim=AAAA-MM-DD`
- Receita/faturamento registrado: `GET /integracao-receita-faturamento` (data e valor por
  atendimento dos CRs, todos os status).
- Valor financeiro/econômico informado no atendimento: `vlrfinanceiro`/`vlreconomico` de
  `GET /integracao-atendimento/v1` (posição atual; não é faturamento).
- Recebimentos e valores pendentes não são fornecidos pela API de integração e não são estimados.

## Stack

- **Backend:** FastAPI; PostgreSQL (Neon, conexão direta) com snapshots versionados; memória
  como cache do snapshot ativo (sem `DATABASE_URL`: modo memória, só para desenvolvimento)
- **Frontend:** React + Vite + TypeScript (somente leituras públicas)

## Integração SGT

Backend consome `https://api.sgt.isitics.com` com `Authorization: Bearer <token>`.

| Variável | Onde | Uso |
|----------|------|-----|
| `SGT_INTEGRATION_TOKEN` | Render / `.env` backend | Token de integração |
| `SGT_API_BASE_URL` | opcional | padrão `https://api.sgt.isitics.com` |

Endpoint administrativo: `POST /api/admin/sync/sgt` (exige `X-Admin-Token`); uso recomendado:
`python tools/gestor_admin.py sync --wait`.

Vínculo consultor↔atendimento: lançamentos de `/integracao-producao-apropriada` (`idatendimento` + `idcolaborador2`).

## Execução local

```bash
# Backend
cd backend
python -m pip install -r requirements.txt
set PYTHONPATH=.
# opcional: set SGT_INTEGRATION_TOKEN=...
uvicorn app.main:app --host 127.0.0.1 --port 8000

# Frontend (outro terminal)
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

- API: http://127.0.0.1:8000
- Health: http://127.0.0.1:8000/api/health (banco) e `/api/health/live` (processo)
- UI: http://127.0.0.1:5173

Variáveis de exemplo: `.env.example` e `frontend/.env.example`.

## Testes

```bash
cd backend
pytest -q
# Persistência: TEST_DATABASE_URL apontando para um PostgreSQL descartável (nunca produção)
```

## Hospedagem

Ver `docs/DEPLOY.md` (Cloudflare Workers + Render), `docs/PERSISTENCIA_E_BACKUP.md` e
`docs/ROLLBACK.md`.

Frontend (Cloudflare Workers):

```bash
cd frontend
npm run deploy
```

Publicar sempre o build em `frontend/dist` (nunca a pasta `src` de desenvolvimento).

## Limitações

- Consulta pública sem login (operações administrativas protegidas por segredo)
- Um conjunto de dados compartilhado por todos os visitantes
- Plano gratuito do Render pode suspender o serviço por inatividade
- Atendimentos sem produção apropriada não têm consultor identificável via API
