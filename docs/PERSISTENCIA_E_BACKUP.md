# Persistência, backup e recuperação (PostgreSQL / Neon Free)

## 1. Modelo de dados

- Cada sincronização SGT, importação Excel ou restauração cria uma execução em `sync_runs`.
- Os dados da execução ficam em tabelas próprias (`produtos`, `colaboradores`, `clientes`,
  `atendimentos`, `producao_apropriada`, `responsaveis_estimados`, `excel_uploads`), todas com
  chave estrangeira para `sync_runs` (`ON DELETE CASCADE`).
- Apenas uma execução fica ativa (índice único parcial em `is_active`; `CHECK` exige
  `status = 'succeeded'` para ativar).
- Migrações versionadas em `backend/app/db/migrations/NNNN_nome.sql`, registradas em
  `schema_migrations` e aplicadas automaticamente na inicialização, sob advisory lock.
  Migrações são **apenas aditivas** (teste `test_migracoes_sao_somente_aditivas`). Não há
  migração reversa: uma versão da aplicação que encontre no banco migrações que não conhece
  entra em **somente leitura** (ver `docs/ROLLBACK.md`).

## 2. Fluxo de sincronização (sem dados parciais)

1. `begin_run` registra a execução como `running` (transação própria).
2. Coleta no SGT, montagem e validação em memória (zero atendimentos ou zero lançamentos = rejeição).
3. Em **uma única transação**: gravação via `COPY`, conferência das contagens e ativação.
4. Qualquer falha antes do `COMMIT` descarta tudo; o snapshot anterior continua ativo e servido.
5. Execuções que ficaram `running` (processo reiniciado) são marcadas como `failed` e não podem
   mais ser ativadas.
6. O `SyncGuard` impede sincronizações concorrentes; uma execução reclamada por inatividade não
   consegue publicar nem liberar o lock da execução atual.

## 3. Leitura, verificação de saúde e consumo do Neon

- O banco é consultado na inicialização, em sincronizações/importações, em operações
  administrativas e em `GET /api/health`. Consultas públicas usam o cache em memória.
- `GET /api/health` executa `SELECT 1` real em conexão própria, com timeout rígido
  (`DB_HEALTH_TIMEOUT`, padrão 5 s) e resultado em cache (`DB_HEALTH_CACHE_SECONDS`, padrão 30 s).
  Responde sempre HTTP 200 enquanto a API está no ar; o estado do banco vem nos campos:

  | Campo | Valores |
  |-------|---------|
  | `persistencia` | `postgres` ou `memoria` |
  | `banco_configurado` | `true` se `DATABASE_URL` definido |
  | `banco_ok` | `true` (consulta executada), `false` (falhou), `null` (sem banco configurado) |
  | `banco.estado` | `ok`, `indisponivel`, `timeout`, `falha_consulta`, `nao_configurado` |
  | `banco.latencia_ms`, `banco.verificado_em` | latência e horário da última verificação |
  | `snapshot_carregado`, `somente_leitura` | estado do cache e bloqueio de gravação |

  Nenhum host, usuário ou senha é retornado. Mudança em relação à 2.6.0: `banco_ok` deixou de
  ser inferido do último erro e passou a refletir a consulta real; os campos novos são aditivos.
- `GET /api/health/live` não consulta o banco: é o caminho do health check do Render, para que
  uma indisponibilidade do Neon não reinicie a API nem bloqueie deploys.
- Todos os lançamentos coletados são gravados; na carga para a memória, são lidos apenas os
  atendimentos elegíveis, seus lançamentos e os lançamentos dos últimos `DB_DAILY_WINDOW_DAYS`
  (padrão 3) dias de qualquer atendimento (carga diária global).
- Pool com `min_size=0`: sem conexões ociosas, o Neon suspende após 5 minutos. Conexões são
  validadas ao sair do pool e refeitas após a retomada. SSL obrigatório (`sslmode=require`).
- Não há chamadas periódicas para manter Render ou Neon acordados. Monitores externos que
  consultem `/api/health` com frequência impedem a suspensão do Neon: não configurá-los.

## 4. Configuração do Neon (uma vez, pelo titular da conta)

1. Em <https://console.neon.tech>, criar (ou reutilizar) um projeto **Free** na região
   **AWS US East (N. Virginia) `us-east-1`** (mesma região do Render `virginia`).
   Não adicionar cartão nem alterar o plano.
2. Em **Connect**, desativar a opção **Connection pooling** e copiar a connection string
   **direta**: o host **não** pode conter `-pooler` (formato
   `postgresql://<usuario>:<senha>@ep-<id>.us-east-1.aws.neon.tech/<banco>?sslmode=require`).
   - A conexão pooled (PgBouncer) **não deve ser usada** nesta aplicação: o backend envia
     `statement_timeout` como parâmetro de inicialização, que o pooler rejeita
     (`unsupported startup parameter`). A API registra um aviso se detectar `-pooler`.
   - A conexão direta comporta folgadamente o pool da aplicação (máximo 4 conexões +
     1 da verificação de saúde).
3. No painel do Render → serviço `gestor-bp-api` → **Environment** → variável `DATABASE_URL`
   com esse valor. Não colar o valor em chats, issues, commits ou arquivos versionados.
4. Segredo administrativo: o valor fica na variável de usuário do Windows `GESTOR_ADMIN_TOKEN`
   (gerada localmente com `secrets.token_urlsafe(48)`). Para levá-lo ao Render sem exibi-lo:
   ```powershell
   [Environment]::GetEnvironmentVariable("GESTOR_ADMIN_TOKEN","User") | Set-Clipboard
   ```
   Colar em **Environment** → `ADMIN_API_TOKEN` (nome exato) → salvar. Em seguida limpar a área
   de transferência (`Set-Clipboard -Value " "`) e, se o histórico da área de transferência do
   Windows estiver ativo (Win+V), remover o item ou usar **Limpar tudo**. Para gerar um novo
   segredo (rotação):
   ```powershell
   [Environment]::SetEnvironmentVariable("GESTOR_ADMIN_TOKEN", (python -c "import secrets; print(secrets.token_urlsafe(48))"), "User")
   ```
   e repetir a cópia. Variáveis de usuário só valem para terminais abertos **depois** da
   alteração: abrir um novo terminal antes de usar `tools/gestor_admin.py`. Sem
   `ADMIN_API_TOKEN` no Render, toda rota administrativa responde 503.

## 5. Limites do plano gratuito e monitoramento

Limites oficiais do Neon Free (documentação <https://neon.com/docs/introduction/plans>):

| Recurso | Limite Free | Efeito ao exceder |
|---------|-------------|-------------------|
| Armazenamento | 1 GB por projeto | escrita bloqueada |
| Computação | 100 CU-horas/projeto/mês | computação suspensa até o próximo ciclo |
| Egress | 5 GB/projeto/mês | computação suspensa (HTTP 402) até o próximo ciclo |
| Suspensão | após 5 min sem uso | retomada automática na próxima conexão |
| Histórico (PITR) | 6 h, até 1 GB de alterações | — |

Nenhum desses limites gera cobrança no plano Free; ao exceder, o serviço é suspenso.
A API continua respondendo com o último snapshot em memória enquanto o processo não reiniciar.

Monitoramento:

- `python tools/gestor_admin.py db` — tamanho do banco versus 1 GB, por tabela.
- `python tools/gestor_admin.py runs` — contagem de linhas por snapshot.
- Painel do Neon → **Usage** — CU-horas e egress do mês.
- Estimativa de egress: (tamanho do backup × backups/mês) + (volume lido por inicialização ×
  inicializações/mês). Revisar mensalmente; se passar de 60% de qualquer limite, reduzir
  `DB_SNAPSHOT_RETENTION`, a frequência de backups ou de sincronizações.

## 6. Cobertura do backup e da retenção

O SGT é a fonte oficial dos dados; o banco guarda snapshots do que a consulta precisa.

| Item | No backup? | Observação |
|------|------------|------------|
| Metadados do snapshot (origem, `synced_at`, estatísticas) | Sim | bloco `run` |
| Produtos, colaboradores, clientes | Sim | todas as linhas do snapshot |
| Atendimentos elegíveis (status exibidos) | Sim | — |
| Lançamentos de produção coletados, de qualquer atendimento | Sim | horas por papel e carga diária global; lançamentos repetidos (mesmo id) e sem atendimento são descartados na coleta |
| Responsáveis estimados | Sim | estimativa pela apropriação mais recente |
| Planilha original (snapshot de importação Excel) | Sim | conteúdo + SHA-256 |
| Metadados de atendimentos com status não exibidos | Não | não são persistidos (seus lançamentos sim) |
| Outros snapshots retidos, execuções com falha | Não | backup = um snapshot (ativo ou `--run-id`) |
| Segredos e configuração (`ADMIN_API_TOKEN`, `DATABASE_URL`, SGT) | Não | nunca exportados |

- O backup contém o estado completo necessário para reconstruir a consulta do snapshot
  exportado (cards, horas por papel, carga diária, empresas e prazos). O teste
  `test_backup_e_restauracao_em_banco_limpo` exporta, apaga o esquema, restaura e compara.
- Integridade: cada backup traz `integrity` com a contagem de linhas por tabela e o SHA-256 do
  conteúdo. A restauração e o comando `verify` recusam arquivo com tabela ausente, contagem
  divergente, conteúdo alterado ou gzip truncado. Backups sem esse bloco (formato anterior)
  continuam aceitos, com verificação estrutural.
- Retenção (`DB_SNAPSHOT_RETENTION`, padrão 3): após cada gravação bem-sucedida, permanecem os
  3 snapshots concluídos mais recentes; os mais antigos são **apagados definitivamente** (com
  suas linhas). O snapshot ativo nunca é apagado. Execuções com falha são removidas após 30 dias.
  Para preservar um snapshot além da retenção, exportá-lo com `backup --run-id <id>`.

### Perda de dados por cenário

| Cenário | O que se perde |
|---------|----------------|
| Sincronização rejeitada ou falha de gravação | Nada: transação desfeita, snapshot anterior ativo |
| Queda do processo durante a gravação | Nada: execução marcada como falha na reinicialização |
| Neon indisponível | Nada; novas sincronizações ficam impossíveis até o retorno |
| Snapshot removido pela retenção | Aquele snapshot (salvo se houver backup local) |
| Perda do projeto Neon | Tudo após o último backup local; o estado atual é refeito com nova sincronização do SGT |
| Perda do backup local único | Histórico de snapshots; mitigado pela segunda cópia (seção 8) |

## 7. Backup lógico (independente do Neon)

O PITR do Neon (6 h) não é a estratégia de backup. O backup oficial é lógico e fica fora do
Render e do Neon:

```powershell
python tools/gestor_admin.py backup --out "<pasta local>" --keep 14
```

- Formato: JSON compactado (`gestor-bp-backup` v1). A ferramenta verifica a integridade antes
  de gravar o arquivo e exibe o SHA-256 do arquivo.
- Recomendado após cada sincronização relevante e, no mínimo, semanalmente.
- Os arquivos contêm dados do SGT: armazenar somente em local autorizado pela instituição.
  Não enviar a serviços externos, repositórios, GitHub Releases ou arquivos versionados
  (`backups/` e `*.json.gz` estão no `.gitignore`).
- Limitações: a cópia local fica sujeita a falha, perda ou furto do computador; não há
  criptografia aplicada pela ferramenta; contém apenas o snapshot exportado.

## 8. Segunda cópia fora do servidor (procedimento operacional)

1. Após cada backup, copiar o arquivo `.json.gz` para um **segundo local de armazenamento**,
   independente do computador onde foi gerado e autorizado pela instituição para dados do SGT.
   O destino deve: ter acesso restrito; não ser público nem sincronizar com serviços não
   autorizados; preferencialmente aplicar criptografia em repouso.
2. Verificar a cópia no destino (sem rede):
   ```powershell
   python tools/gestor_admin.py verify "<destino>\<arquivo>.json.gz"
   ```
   e conferir que o `arquivo_sha256` é igual ao exibido no momento do backup.
3. Manter ao menos as duas cópias mais recentes em cada local e registrar data e SHA-256.
4. Automação opcional no Windows: Agendador de Tarefas executando o `backup` (o segredo vem da
   variável de usuário; não gravá-lo no script). Em outros sistemas, `cron` com o mesmo comando.
5. Testar a restauração periodicamente em banco descartável local (nunca em produção):
   apontar uma instância local para PostgreSQL de teste e usar `restore`.

## 9. Restauração

```powershell
python tools/gestor_admin.py restore <arquivo>.json.gz --yes
```

- A ferramenta verifica o arquivo localmente antes do envio.
- Cria um novo snapshot (`source_kind = restore`) e o ativa em uma única transação; o snapshot
  que estava ativo continua retido e pode ser reativado com `activate`.
- Arquivo corrompido, incompatível ou com violação de integridade é rejeitado sem alterar o ativo.
- Banco vazio/novo: as migrações criam o esquema na inicialização; em seguida, restaurar.
- Retorno a um snapshot anterior ainda retido: `gestor_admin.py runs` e
  `gestor_admin.py activate <id> --yes`.
- `gestor_admin.py clear --yes` apenas desativa o snapshot (reversível com `activate`).
- Em modo somente leitura, restauração, ativação, limpeza e sincronização respondem 503.

## 10. Procedimento de recuperação

| Situação | Ação |
|----------|------|
| Neon suspenso por inatividade | Nenhuma; retomada automática na próxima conexão |
| Neon indisponível / limite excedido | API segue com o cache; `/api/health` mostra `banco_ok=false`. Após o retorno, a próxima carga reconecta sozinha |
| Sincronização falhou | Snapshot anterior permanece ativo; ver `sync_last_error` em `/api/status` |
| Dados incorretos publicados | `runs` → `activate <id anterior> --yes` |
| Projeto Neon perdido | Criar projeto Free, atualizar `DATABASE_URL` (conexão direta) no Render, aguardar inicialização e `restore` do último backup |
| Problema na versão implantada | Seguir `docs/ROLLBACK.md` (nunca remover `DATABASE_URL` nem voltar a versão sem proteção administrativa) |
| Sincronização automática falhando | Ver o log do workflow “Sincronização SGT” (seção 11); dados anteriores permanecem ativos |

## 11. Sincronização automática (GitHub Actions)

- Workflow `.github/workflows/sgt-sync.yml`, a cada 6 horas (00:17, 06:17, 12:17 e 18:17 em
  America/Sao_Paulo) e sob demanda (**Actions → Sincronização SGT → Run workflow**).
- Executa a mesma rotina oficial: `python tools/gestor_admin.py sync --wait --skip-if-running`.
  Não há lógica de sincronização no workflow; o backend coleta, valida e publica.
- Segredo: `GESTOR_ADMIN_TOKEN` (mesmo valor do `ADMIN_API_TOKEN` do Render) somente no
  environment `sgt-sync`, restrito à branch `main`. Ao trocar o segredo no Render, atualizar
  também esse environment.
- Concorrência: grupo `sgt-sync` no GitHub (uma execução por vez) e trava do backend (HTTP 409).
  Com outra carga em andamento, a execução programada termina como “ignorada”, sem erro.
- Cada execução registra início, término, duração e resultado no log e no resumo do job; o
  backend registra a execução em `sync_runs` (`gestor_admin.py runs`).
- Sucesso exige snapshot novo publicado; falha, tempo esgotado ou reinício do serviço durante a
  coleta encerram o job com erro e mantêm o snapshot anterior ativo.
- Limites: o agendador do GitHub pode atrasar execuções; em repositório público, agendamentos
  são desativados após 60 dias sem atividade no repositório (reativar em Actions). Cada
  execução acorda o Render Free (primeira resposta pode levar cerca de 1 minuto).
