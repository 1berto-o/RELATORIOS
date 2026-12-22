# Implantação do GESTOR B+P (Cloudflare Workers + Render)

Documento oficial de publicação. **A consulta não exige login.**

Qualquer pessoa com acesso às URLs pode consultar os dados. Sincronização, importação,
limpeza, backup e restauração exigem o segredo administrativo `ADMIN_API_TOKEN` e são
executados pela ferramenta local `tools/gestor_admin.py` (ver `docs/PERSISTENCIA_E_BACKUP.md`).

## 1. Arquitetura

| Camada | Plataforma | Função |
|--------|------------|--------|
| Frontend | Cloudflare Workers (Static Assets) | Site estático React/Vite |
| Backend | Render (Web Service, Free) | API FastAPI; memória = cache do snapshot ativo |
| Banco | Neon PostgreSQL (Free, conexão direta) | Snapshots versionados (fonte dos dados) |
| Código | GitHub | Repositório |

Produção exige `DATABASE_URL`. Sem ela a API opera em modo memória, previsto apenas para
desenvolvimento e testes (dados perdidos a cada reinício). Reversões: `docs/ROLLBACK.md`.

## 2. Fluxo único de publicação do frontend (obrigatório)

Só existe **um** fluxo oficial. Não criar pipelines concorrentes (Workers Builds, deploy hooks, publicação da raiz `frontend/`, etc.).

1. **Build Vite** com a URL real da API.
2. **Validação** de `frontend/dist` (bloqueia HTML de desenvolvimento).
3. **Publicação exclusiva** de `frontend/dist/` no Worker `relatorios`.
4. **Verificação pública** de HTML, JS, CSS e renderização.

### Comandos oficiais (Windows PowerShell)

```powershell
cd frontend
$env:VITE_API_BASE_URL="https://gestor-bp-api.onrender.com/api"
npm ci
npm run build
npm run predeploy:check
```

Em seguida, publicar **somente** `frontend/dist/` no Worker existente `relatorios` (Wrangler autenticado **ou** fluxo API/MCP equivalente).

Atalho com Wrangler (após login):

```powershell
cd frontend
$env:VITE_API_BASE_URL="https://gestor-bp-api.onrender.com/api"
npm run deploy
```

`npm run deploy` executa: `build` → `predeploy:check` → `wrangler deploy`.

`predeploy:check` **falha** se:

- `dist/index.html` estiver ausente;
- o HTML apontar para `/src/main.tsx`;
- faltar referência a `/assets/`;
- o bundle JS não contiver `gestor-bp-api.onrender.com`;
- existir `dist/_redirects` (conflita com `not_found_handling` SPA e causa loop de redirect).

Ao publicar assets via API Cloudflare, enviar cada arquivo com nome/extensão e `Content-Type` corretos (`application/javascript`, `text/css`, `text/html`). Upload em base64 sem tipo MIME deixa o Worker sem `Content-Type` e o browser não executa o módulo ES (tela em branco).

### Checklist pós-publish (obrigatório)

1. `GET /` → HTML com `/assets/index-*.js` e `/assets/index-*.css` (nunca `/src/main.tsx`).
2. Assets JS/CSS → HTTP 200.
3. `/src/main.tsx` → não deve servir código-fonte (idealmente erro).
4. Abrir a URL pública e confirmar que a UI renderiza (não tela branca).
5. Conferir o histórico de deployments do Worker: o mais recente deve ser o publish intencional.

### Proibições

- Não publicar a raiz `frontend/` nem `src/`.
- Não executar `wrangler deploy` sem `npm run build` + `VITE_API_BASE_URL`.
- Não ativar Workers Builds / Git auto-deploy para este Worker sem validar que o output é `dist/`.
- Não manter editores do Dashboard com “Save and Deploy” sobre arquivos-fonte.
- Não criar segundo Worker nem segundo fluxo de CI para o mesmo site.

## 3. Configuração Wrangler

Arquivo: `frontend/wrangler.toml`

- Worker: `relatorios`
- Assets: `./dist` (somente o build Vite)
- SPA: `not_found_handling = "single-page-application"`
- `compatibility_date`: alinhar ao valor do publish controlado

URL: `https://relatorios.humbertobezerradeoliveira.workers.dev`

## 4. Render (Web Service)

| Campo | Valor |
|-------|--------|
| Root Directory | `backend` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Health Check Path | `/api/health/live` (não consulta o banco) |
| Auto-Deploy | **Off** (deploy somente pelo workflow com gate, seção 6.1) |

Variáveis:

| Variável | Obrigatória | Notas |
|----------|-------------|-------|
| `APP_ENV` | Sim | `production` |
| `FRONTEND_ORIGIN` | Sim | URL exacta do Worker (sem barra final) |
| `MAX_UPLOAD_MB` | Não | padrão `15` |
| `PYTHONPATH` | Sim | `.` |
| `PORT` | Automática | fornecida pelo Render |
| `SGT_INTEGRATION_TOKEN` | Para sync SGT | Bearer da API de integração (somente backend) |
| `SGT_API_BASE_URL` | Não | padrão `https://api.sgt.isitics.com` |
| `SGT_HTTP_TIMEOUT` | Não | padrão `45` |
| `SGT_PAGE_LIMIT` | Não | padrão `100` |
| `ADMIN_API_TOKEN` | Para operações administrativas | ≥ 32 caracteres; sem ele toda rota administrativa responde 503 |
| `DATABASE_URL` | Sim (produção) | connection string **direta** do Neon (host sem `-pooler`; a pooled é incompatível), somente no painel do Render |
| `DB_POOL_MAX_SIZE` | Não | padrão `4` |
| `DB_SNAPSHOT_RETENTION` | Não | snapshots concluídos mantidos (padrão `3`) |
| `PERSISTENCE_READ_ONLY` | Não | `true` = contingência: lê o snapshot ativo e bloqueia gravações (`docs/ROLLBACK.md`) |
| `DB_HEALTH_TIMEOUT` / `DB_HEALTH_CACHE_SECONDS` | Não | verificação do banco em `/api/health` (padrões `5` e `30`) |
| `ADMIN_CLIENT_IP_HEADER` / `ADMIN_TRUSTED_PROXY_HOPS` | Não | origem do cliente no limite de tentativas (padrões `cf-connecting-ip` e `0`; não alterar no Render) |

Alternativa: blueprint `render.yaml` na raiz.

## 5. CORS

- `FRONTEND_ORIGIN` = origem exacta HTTPS do frontend.
- Credenciais de cookies **não** são usadas.
- CORS restringe origens do browser; **não** substitui autenticação.

## 5.1 Limite de tentativas administrativas

- 10 tentativas **inválidas** em 5 minutos fazem as tentativas inválidas seguintes daquela
  origem receberem HTTP 429 (`Retry-After`) enquanto continuarem; o bloqueio termina 5 minutos
  após cessarem.
- O segredo correto **nunca é bloqueado** e zera o contador da origem: terceiros que
  compartilham a origem (mesma rede/NAT, origem não identificada) não impedem o administrador.
- Consequência: a resistência a força bruta vem do segredo, não do limite. `ADMIN_API_TOKEN`
  exige ≥ 32 caracteres e ≥ 10 distintos e deve ser gerado com `secrets.token_urlsafe(48)`
  (≈ 384 bits). O limite reduz ruído e registra tentativas, sem ser a barreira principal.
- Origem da tentativa:
  1. `CF-Connecting-IP`, aceito uma única vez e com IP válido. Na entrada pública do Render a
     Cloudflare o define e recusa requisições que já o tragam (HTTP 403, erro 1000:
     documentação da Cloudflare/Render, confirmado em teste contra `onrender.com`).
  2. `X-Forwarded-For` é ignorado (`ADMIN_TRUSTED_PROXY_HOPS=0`): a Cloudflare acrescenta ao
     valor enviado pelo cliente (entradas à esquerda são forjáveis) e o Render não documenta
     se/como o seu balanceador altera a cadeia. Valor > 0 só para implantação própria com
     proxies conhecidos.
  3. Sem cabeçalho válido: endereço da conexão (no Render, o proxy; chave compartilhada).
  IPv6 é agrupado por prefixo /64; IPv4 mapeado em IPv6 equivale ao IPv4.
- Condição da confiança no `CF-Connecting-IP`: tráfego pela entrada pública. A rede privada do
  Render contorna a Cloudflare, mas serviços web Free não recebem tráfego privado; ao mudar
  de plano ou adicionar serviços no mesmo workspace/região, reavaliar.
- Requisições do frontend e diretas ao `onrender.com` seguem o mesmo caminho: o frontend é
  estático (sem Worker intermediário) e o navegador chama `onrender.com` diretamente.

## 6. Testar

1. Abrir o Worker — deve ir direto à interface (sem login).
2. `GET /api/health/live` → `{"status":"ok","api_build":"…"}`; `GET /api/health` →
   `banco_configurado=true`, `banco_ok=true` (campos em `docs/PERSISTENCIA_E_BACKUP.md`, seção 3).
3. `GET /api/meta` → `features.funcionarios_cards` e `funcionarios_catalogo` em `true`.
4. `GET /api/funcionarios/cards` e `/api/funcionarios/catalogo` → **200** (não 404).
5. `GET /api/indicadores` → **200**; `features.indicadores_gerenciais=true` em `/api/meta`.

Com `DATABASE_URL` configurado, o snapshot ativo é recarregado do PostgreSQL após cada
reinício; não é necessário sincronizar de novo. A sincronização é feita com
`python tools/gestor_admin.py sync --wait`.

## 6.1 Automação GitHub → Render (recomendado)

Workflow: `.github/workflows/render-backend-deploy.yml`

Mecanismo **único** de deploy do backend:

1. Criar API Key em [Render → Account Settings → API Keys](https://dashboard.render.com/u/settings#api-keys) (escopo de deploy no workspace).
2. No GitHub `1berto-o/RELATORIOS`: **Settings → Environments → `production`** → secret
   `RENDER_API_KEY` (preferível ao secret do repositório; ver `docs/ROLLBACK.md`, seção 1.1).
3. A cada push em `main` que altere `backend/` ou `render.yaml`: job `security-gate`
   (workflow reutilizável `security-gate.yml`: verificação de inicialização, testes de
   segurança e suíte completa com PostgreSQL descartável) → `trigger-deploy` (environment
   `production`, deploy do commit testado, aguarda `live`) → `smoke-test` (rotas
   administrativas devem responder 401/503).
   O mesmo `security-gate` roda em todo pull request.
4. Deploy manual alternativo: **Actions** → **Deploy backend (Render)** → **Run workflow** (passa pelo mesmo gate).
5. **Auto-Deploy do Render deve estar Off** (Settings → Build & Deploy → Auto-Deploy → Off).
   Com On Commit, cada merge gera dois deploys do mesmo commit, e um deles sem o gate.
   O `render.yaml` declara `autoDeployTrigger: "off"`, mas só vale se o serviço for gerenciado
   pelo Blueprint; caso contrário, ajustar no painel.
6. **Start Command** (Settings → Build & Deploy):
   `python -m app.security_check && uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
   Versões sem a verificação ou com rota administrativa desprotegida não iniciam.
   **Configurar somente depois que a versão ≥ 2.6.1 estiver `live`**: antes disso, o próximo
   reinício da versão antiga falharia.

Sem o secret, o job falha no passo de validação (não imprime o valor da chave).

## 6.2 Render — deploy não refletiu o Git

Se `main` no GitHub estiver à frente e as rotas novas continuarem em 404:

- Confirmar no Dashboard que o serviço aponta para `1berto-o/RELATORIOS`, branch `main`, Root Directory `backend`.
- Reexecutar o workflow **Deploy backend (Render)** (preferível ao Manual Deploy do painel,
  que não passa pelo gate).
- Validar `GET /api/meta` antes de considerar o backend atualizado.

## 7. Reinício da API

- Com PostgreSQL: o snapshot ativo é recarregado na inicialização (primeira consulta pode
  aguardar o cold start do Render e a retomada do Neon).
- Sem PostgreSQL (modo memória, somente desenvolvimento): dados perdidos a cada reinício.
- Causas comuns no plano gratuito: sleep, redeploy, crash.
- Problemas após um deploy: `docs/ROLLBACK.md` (nunca reverter para versão sem proteção administrativa).

## 8. Limitações do plano gratuito

- Suspensão por inatividade e cold start (Render e Neon).
- Limites do Neon Free monitorados conforme `docs/PERSISTENCIA_E_BACKUP.md`.
- Disponibilidade não garantida.
- Consulta pública sem login; operações administrativas protegidas por segredo.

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

## 10. Incidentes de tela branca (referência)

Sintoma típico: HTML público com `<script type="module" src="/src/main.tsx">` e assets `/assets/*` em 404.

Causa típica: um publish `source: wrangler` sobrescreveu o Worker com a árvore de desenvolvimento, em vez de `dist/`.

Fingerprints observados em publishes incorretos:

- `compatibility_date` diferente do `wrangler.toml` controlado;
- ausência de `not_found_handling = single-page-application`;
- sequência de audit log com `script_update` → `script_deploy` → `patch_settings` → `script_on_subdomain`.

Recuperação: republicar exclusivamente `frontend/dist/` pelo fluxo da secção 2 e revalidar a URL pública.
