# Reversão segura (rollback) e contingência

Regra central: **nenhuma reversão pode voltar a uma versão sem proteção administrativa**.
A primeira versão implantada com a API administrativa protegida (`2.6.1`, commit de merge do
branch `feat/persistencia-seguranca-horas`) é o **piso de segurança**. Versões anteriores
(`2.5.x`, `api_build` sem `features.api_administrativa_protegida`) expõem sincronização,
importação e limpeza sem autenticação e **não são alvo de rollback**.

Também não são procedimentos de rollback: remover `DATABASE_URL` (só força o modo memória e
não recupera nada), voltar ao armazenamento em memória ou excluir dados do Neon.

## 1. Proteções técnicas

| Proteção | Efeito |
|----------|--------|
| Guarda de inicialização (`assert_admin_routes_protected`) | A API não sobe se existir rota de escrita ou sob `/admin` sem `require_admin`; o Render mantém o deploy anterior no ar |
| Autenticação independente da persistência | `require_admin` não depende de `DATABASE_URL`; sem `ADMIN_API_TOKEN` válido, toda rota administrativa responde 503 |
| Gate de deploy (`render-backend-deploy.yml`) | Deploy só após os testes de segurança e a suíte completa passarem; implanta exatamente o commit testado (`commitId`) |
| Smoke test pós-deploy | Falha o workflow se rota administrativa responder sem segredo |
| Auto-deploy do Render desligado | Nenhum deploy sem o gate e sem duplicidade |
| Esquema mais novo que o código | Versão anterior entra em somente leitura: lê o snapshot ativo e recusa gravações (503) |
| Migrações apenas aditivas | Versões anteriores continuam lendo as tabelas existentes |

Limite conhecido: um `git revert` do merge inteiro removeria também a guarda, os testes e o
gate (o workflow seria revertido junto). Por isso esse comando é proibido (seção 3) e é
recomendado proteger a branch `main` no GitHub: exigir pull request e o check `pytest`
(workflow *Backend tests*). Um PR que apague esse workflow fica sem o check e não pode ser
integrado sem intervenção de administrador.

## 2. Contingência sem reverter código (ordem de preferência)

| Problema | Ação | Desfazer |
|----------|------|----------|
| Dados incorretos publicados | `gestor_admin.py runs` → `activate <id anterior> --yes` | `activate` do snapshot desejado |
| Snapshot perdido ou corrompido | `gestor_admin.py restore <backup> --yes` | `activate` do snapshot anterior |
| Falha nas gravações (sync/importação/restauração) | Render → Environment → `PERSISTENCE_READ_ONLY=true` (reinicia o mesmo código): consulta segue com o snapshot ativo, toda gravação responde 503, autenticação intacta, banco não é alterado | Remover a variável |
| Suspeita de vazamento do segredo administrativo | Gerar novo valor e atualizar `ADMIN_API_TOKEN`; em emergência, remover a variável (todas as rotas administrativas passam a 503) | Definir o novo valor |
| Neon indisponível | Nenhuma: API segue com o cache, gravações falham sem efeito | — |

## 3. Procedimento de reversão

### 3.1 Reversão de código (Git)

1. Antes de qualquer ação: `python tools/gestor_admin.py backup --out <pasta>`.
2. Identificar os commits defeituosos posteriores ao piso.
3. Criar branch a partir de `main` e executar `git revert <sha>` **somente** desses commits.
4. Validar localmente:
   `python -m pytest tests/test_admin_security.py tests/test_rollback_safety.py` (em `backend/`).
5. Abrir PR para `main`; aguardar o check `pytest`; integrar.
6. O workflow executa o gate, implanta o commit e roda o smoke test.

Proibido: `git revert -m 1 <merge do piso>`, `git reset --hard`/force-push em `main`, ou
qualquer reversão que remova `app/core/admin_auth.py`, `require_admin` ou os testes de segurança.

### 3.2 Reversão de infraestrutura (Render, Neon)

1. Render → serviço `gestor-bp-api` → **Deploys**: usar **Rollback** apenas para um deploy
   igual ou posterior ao piso (conferir o commit na lista). Nunca para deploys `2.5.x`.
2. Manter `ADMIN_API_TOKEN`, `DATABASE_URL` (conexão direta) e demais variáveis; não remover
   `DATABASE_URL` como forma de reversão.
3. Se a versão revertida não conhecer migrações aplicadas pela versão mais nova, ela entra em
   somente leitura automaticamente (`/api/status` → `persistencia.somente_leitura=true`). Para
   voltar a gravar, avançar novamente para uma versão que conheça o esquema.
4. Neon: nunca excluir projeto ou branch. O PITR de 6 h do plano Free é último recurso.
5. Após o rollback no painel, a próxima correção deve seguir o fluxo da seção 3.1.

### 3.3 Recuperação de dados

1. Reversão de versão não apaga nem altera snapshots: confirmar `persistencia.carregado=true`
   e `snapshot_ativo` em `/api/status`.
2. Snapshot errado: `activate <id>`; snapshot ausente: `restore <backup>`.
3. Banco perdido: novo projeto Neon Free, `DATABASE_URL` atualizado, `restore` do último
   backup ou nova sincronização (`gestor_admin.py sync --wait`).

### 3.4 Restauração do frontend (Cloudflare)

1. Cloudflare → Workers & Pages → `relatorios` → **Deployments** → versão anterior →
   **Rollback** (ou `wrangler rollback <version-id>` em `frontend/`).
2. O frontend só faz leituras públicas (`GET`); é compatível com qualquer backend a partir
   do piso. Não publicar builds antigos que contenham botões de sincronização/importação.

## 4. Verificação após qualquer reversão

1. `GET /api/meta` → `features.api_administrativa_protegida = true` e `api_build` esperado.
2. `POST /api/admin/sync/sgt` e `DELETE /api/data` sem segredo → **401** (ou 503).
3. `GET /api/health` → `banco_ok=true`; `GET /api/status` → `persistencia.carregado=true`.
4. Conferir contagens com `gestor_admin.py runs` e uma consulta no frontend.
