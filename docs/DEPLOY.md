# Implantação do GESTOR B+P (Cloudflare Workers + Render)

Documento de preparação para publicação. **A aplicação não exige autenticação.**

Qualquer pessoa com acesso às URLs poderá consultar os dados carregados e enviar planilhas Excel.

## 1. Arquitetura

| Camada | Plataforma | Função |
|--------|------------|--------|
| Frontend | Cloudflare Workers (Static Assets) | Site estático React/Vite |
| Backend | Render (Web Service) | API FastAPI em memória |
| Código | GitHub | Repositório |

Não há banco de dados. A planilha fica só na memória do processo da API.

## 2. Pré-requisitos

- Conta GitHub com o código
- Conta Cloudflare (Workers)
- Conta Render
- Node.js + npm
- Wrangler (`npx wrangler`) autenticado (`npx wrangler login`)

## 3. Cloudflare Workers (frontend)

**Importante:** publicar sempre o diretório `frontend/dist` gerado por `npm run build`.  
Não publicar a pasta `src/` nem o `index.html` de desenvolvimento (ele aponta para `/src/main.tsx` e resulta em página em branco).

### Deploy local com Wrangler

**Obrigatório:** o script `npm run deploy` só publica `frontend/dist` e falha se o HTML ainda apontar para `/src/main.tsx` ou se o bundle não incluir a URL da API.

```bash
cd frontend
# Windows PowerShell (API no Render):
$env:VITE_API_BASE_URL="https://gestor-bp-api.onrender.com/api"
npm ci
npm run deploy
```

Não execute `wrangler deploy` sem `npm run build` prévio com `VITE_API_BASE_URL`. Publicar a raiz `frontend/` (HTML de desenvolvimento) causa tela branca.

Configuração em `frontend/wrangler.toml`:

- Worker: `relatorios`
- Assets: `./dist` (somente o build Vite)
- SPA: `not_found_handling = "single-page-application"`

URL típica: `https://relatorios.<conta>.workers.dev`

### Build / variável da API

| Variável | Quando |
|----------|--------|
| `VITE_API_BASE_URL` | Definir no build se a API já estiver publicada (ex.: `https://....onrender.com/api`) |

Sem essa variável, a UI ainda carrega; as consultas à API falham até a URL ser configurada e o frontend recompilado.

### Alternativa: Cloudflare Pages

| Campo | Valor |
|-------|--------|
| Root directory | `frontend` |
| Build command | `npm ci && npm run build` |
| Build output directory | `dist` |

SPA: `frontend/public/_redirects` redireciona para `index.html`.

## 4. Render (Web Service)

| Campo | Valor |
|-------|--------|
| Root Directory | `backend` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Health Check Path | `/api/health` |

Variáveis:

| Variável | Obrigatória | Notas |
|----------|-------------|-------|
| `APP_ENV` | Sim | `production` |
| `FRONTEND_ORIGIN` | Sim | URL exacta do Pages (sem barra final) |
| `MAX_UPLOAD_MB` | Não | padrão `15` |
| `PYTHONPATH` | Sim | `.` |
| `PORT` | Automática | fornecida pelo Render |

Alternativa: blueprint `render.yaml` na raiz.

## 5. CORS

- `FRONTEND_ORIGIN` = origem exacta HTTPS do site no Pages.
- Credenciais de cookies **não** são usadas.
- CORS restringe origens do browser; **não** substitui autenticação.

## 6. Testar

1. Abrir o site no Pages — deve ir direto à interface (sem login).
2. `GET /api/health` → `{"status":"ok"}`.
3. Importar um `.xlsx`.
4. Listar funcionários e empresas em execução.

## 7. Reinício da API

- Dados em memória são perdidos.
- É necessário reimportar a planilha.
- Causas comuns no plano gratuito: sleep, redeploy, crash.

## 8. Limitações do plano gratuito

- Suspensão por inatividade e cold start.
- Sem persistência.
- Disponibilidade não garantida.
- Sem autenticação: a URL é pública.

## 9. Desenvolvimento local

```bash
cd backend
set PYTHONPATH=.
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```bash
cd frontend
# VITE_API_BASE_URL=http://127.0.0.1:8000/api
npm run dev -- --host 127.0.0.1 --port 5173
```
