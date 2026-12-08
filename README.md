# GESTOR B+P

Consulta operacional simples a partir de planilha Excel do Brasil Mais Produtivo.

A aplicação **não exige autenticação**. Qualquer pessoa com acesso à URL pode importar planilhas e consultar os dados carregados em memória.

## Fluxo

1. Importar Excel (`.xlsx`)
2. Ver funcionários
3. Selecionar um funcionário
4. Ver empresas com atendimento **Aceito/Em execução**
5. Consultar porte, data de execução, data final prevista e contagem regressiva

## Stack

- **Backend:** FastAPI (dados em memória, sem banco)
- **Frontend:** React + Vite + TypeScript

## Execução local

```bash
# Backend
cd backend
python -m pip install -r requirements.txt
set PYTHONPATH=.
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
- Dados só em memória (reinício da API exige reimportação)
- Um conjunto de dados compartilhado por todos os visitantes
- Plano gratuito do Render pode suspender o serviço por inatividade
