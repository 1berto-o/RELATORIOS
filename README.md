# GESTOR B+P

Consulta operacional do Brasil Mais Produtivo a partir de **sincronização SGT** ou planilha Excel.

A aplicação **não exige autenticação** de usuário final. Qualquer pessoa com acesso à URL pode sincronizar/importar e consultar os dados carregados em memória.

## Fluxo

1. Sincronizar com o SGT **ou** importar Excel (`.xlsx`)
2. Escolher um ou vários produtos no filtro dinâmico
3. Ver responsáveis estimados
4. Selecionar um responsável
5. Ver empresas com atendimento **Aceito/Em execução** nos produtos selecionados
6. Consultar porte, produto, datas, prazo e contagem regressiva

Seleção inicial: Manufatura Enxuta e Eficiência Energética (IDs 869/870 quando presentes). O filtro é por navegador e não altera o estado global. O catálogo SGT vem de `GET /integracao-produto-nacional` na sincronização.

Atendimentos sem horas de produção apropriada aparecem em **Sem consultor identificado**.

## Stack

- **Backend:** FastAPI (dados em memória, sem banco)
- **Frontend:** React + Vite + TypeScript

## Integração SGT

Backend consome `https://api.sgt.isitics.com` com `Authorization: Bearer <token>`.

| Variável | Onde | Uso |
|----------|------|-----|
| `SGT_INTEGRATION_TOKEN` | Render / `.env` backend | Token de integração |
| `SGT_API_BASE_URL` | opcional | padrão `https://api.sgt.isitics.com` |

Endpoint: `POST /api/sync/sgt`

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
- Health: http://127.0.0.1:8000/api/health
- UI: http://127.0.0.1:5173

Variáveis de exemplo: `.env.example` e `frontend/.env.example`.

## Testes

```bash
cd backend
pytest -q
```

## Hospedagem

Ver `docs/DEPLOY.md` (Cloudflare Workers + Render).

Frontend (Cloudflare Workers):

```bash
cd frontend
npm run deploy
```

Publicar sempre o build em `frontend/dist` (nunca a pasta `src` de desenvolvimento).

## Limitações

- Sem autenticação (acesso público à URL)
- Dados só em memória (reinício da API exige nova sync/importação)
- Um conjunto de dados compartilhado por todos os visitantes
- Plano gratuito do Render pode suspender o serviço por inatividade
- Atendimentos sem produção apropriada não têm consultor identificável via API
