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
  Migrações são apenas aditivas.
- Retenção: os `DB_SNAPSHOT_RETENTION` (padrão 3) snapshots concluídos mais recentes; execuções
  com falha são removidas após 30 dias. O snapshot ativo nunca é removido.

## 2. Fluxo de sincronização (sem dados parciais)

1. `begin_run` registra a execução como `running` (transação própria).
2. Coleta no SGT, montagem e validação em memória (zero atendimentos ou zero lançamentos = rejeição).
3. Em **uma única transação**: gravação via `COPY`, conferência das contagens e ativação.
4. Qualquer falha antes do `COMMIT` descarta tudo; o snapshot anterior continua ativo e servido.
5. Execuções que ficaram `running` (processo reiniciado) são marcadas como `failed` e não podem
   mais ser ativadas.
6. O `SyncGuard` impede sincronizações concorrentes; uma execução reclamada por inatividade não
   consegue publicar nem liberar o lock da execução atual.

## 3. Leitura e consumo do Neon

- O banco é consultado somente na inicialização, em sincronizações/importações e em operações
  administrativas. Health check e consultas públicas usam o cache em memória.
- Na carga, são lidos apenas os atendimentos elegíveis, seus lançamentos e os lançamentos dos
  últimos `DB_DAILY_WINDOW_DAYS` (padrão 3) dias de qualquer atendimento (carga diária global).
- Pool com `min_size=0`: sem conexões ociosas, o Neon suspende após 5 minutos. Conexões são
  validadas ao sair do pool e refeitas após a retomada. SSL obrigatório (`sslmode=require`).
- Não há chamadas periódicas para manter Render ou Neon acordados.

## 4. Configuração do Neon (uma vez, pelo titular da conta)

1. Em <https://console.neon.tech>, criar (ou reutilizar) um projeto **Free** na região
   **AWS US East (N. Virginia) `us-east-1`** (mesma região do Render `virginia`).
   Não adicionar cartão nem alterar o plano.
2. Copiar a connection string **pooled** (host com `-pooler`), com `sslmode=require`.
3. No painel do Render → serviço `gestor-bp-api` → **Environment** → adicionar `DATABASE_URL`
   com esse valor. Não colar o valor em chats, issues, commits ou arquivos.
4. Segredo administrativo: o valor fica na variável de usuário do Windows `GESTOR_ADMIN_TOKEN`
   (gerada localmente com `secrets.token_urlsafe(48)`). Para levá-lo ao Render sem exibi-lo:
   ```powershell
   [Environment]::GetEnvironmentVariable("GESTOR_ADMIN_TOKEN","User") | Set-Clipboard
   ```
   Colar em **Environment** → `ADMIN_API_TOKEN` → salvar, e limpar a área de transferência
   (`Set-Clipboard -Value " "`). Para gerar um novo segredo (rotação):
   ```powershell
   [Environment]::SetEnvironmentVariable("GESTOR_ADMIN_TOKEN", (python -c "import secrets; print(secrets.token_urlsafe(48))"), "User")
   ```
   e repetir a cópia. Sem `ADMIN_API_TOKEN` no Render, toda rota administrativa responde 503.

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

## 6. Backup lógico (independente do Neon)

O PITR do Neon (6 h) não é a estratégia de backup. O backup oficial é lógico e fica fora do
Render e do Neon:

```powershell
python tools/gestor_admin.py backup --out "<pasta local ou unidade institucional>" --keep 14
```

- Formato: JSON compactado (`gestor-bp-backup` v1) com todas as tabelas do snapshot ativo.
- Recomendado após cada sincronização relevante e, no mínimo, semanalmente.
- Os arquivos contêm dados do SGT: armazenar somente em local autorizado pela instituição.
  Não enviar a serviços externos não autorizados nem versionar (`backups/` e `*.json.gz`
  estão no `.gitignore`).

## 7. Restauração

```powershell
python tools/gestor_admin.py restore <arquivo>.json.gz --yes
```

- Cria um novo snapshot (`source_kind = restore`) e o ativa em uma única transação.
- Arquivo corrompido, incompatível ou com violação de integridade é rejeitado sem alterar o ativo.
- Banco vazio/novo: as migrações criam o esquema na inicialização; em seguida, restaurar.
- Retorno a um snapshot anterior ainda retido: `gestor_admin.py runs` e
  `gestor_admin.py activate <id> --yes`.
- `gestor_admin.py clear --yes` apenas desativa o snapshot (reversível com `activate`).

Teste de restauração automatizado: `tests/test_persistence_pg.py::test_backup_e_restauracao_em_banco_limpo`
(exporta, apaga o esquema, restaura e compara cards/horas, inclusive após novo reinício).

## 8. Procedimento de recuperação

| Situação | Ação |
|----------|------|
| Neon suspenso por inatividade | Nenhuma; retomada automática na próxima conexão |
| Neon indisponível / limite excedido | API segue com o cache; `/api/health` mostra `banco_ok=false`. Após o retorno, a próxima carga reconecta sozinha |
| Sincronização falhou | Snapshot anterior permanece ativo; ver `sync_last_error` em `/api/status` |
| Dados incorretos publicados | `runs` → `activate <id anterior> --yes` |
| Projeto Neon perdido | Criar projeto Free, atualizar `DATABASE_URL` no Render, aguardar inicialização e `restore` do último backup |
| Remover a persistência (rollback) | Remover `DATABASE_URL` do Render: a API volta ao modo memória sem apagar o banco |
