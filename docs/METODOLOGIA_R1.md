# Metodologia Release 1

## Carteira ativa (provisória)

- Inclui: `Aceito/Em execução`, `Aceito/Contratado`
- Configurável via `ACTIVE_STATUSES`

## Prazos usados

- Aceitação→Execução
- Execução→Encerramento técnico
- Aceitação→Conclusão (somente Concluído)
- Encerramento→Conclusão

## Prazos não usados como KPI

- Negociação↔Aceitação
- Emissão→Negociação como duração de etapa

## Produção/receita

Totais agregados do atendimento na exportação. Realização = apropriado/previsto×100 apenas se previsto > 0; senão `null`.

## Consultores

N:N com contagem integral e rateio. Sem atribuição de produção/receita e sem ranking de desempenho.

## Snapshots

Observações periódicas do estado. Ausência na exportação ≠ exclusão no SGT.
