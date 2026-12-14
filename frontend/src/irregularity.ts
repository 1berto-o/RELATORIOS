/** Irregularidade = prazo.status === "late" (mesma regra do backend). */

export type NomeAlerta = "vermelho" | "amarelo" | null;

export type IrregularityStats = {
  irregulares: number;
  total: number;
  ratio: number;
};

export function attendanceIsIrregular(status: string | null | undefined): boolean {
  return status === "late";
}

export function irregularityStatsFromStatuses(
  statuses: Array<string | null | undefined>
): IrregularityStats {
  const total = statuses.length;
  const irregulares = statuses.filter((s) => attendanceIsIrregular(s)).length;
  return {
    irregulares,
    total,
    ratio: total > 0 ? irregulares / total : 0,
  };
}

/** 50%+ vermelho; 30%–<50% amarelo; <30% ou sem atendimentos → null. */
export function nomeAlertaFromRatio(ratio: number | null | undefined, total = 1): NomeAlerta {
  if (total <= 0 || ratio == null) return null;
  if (ratio >= 0.5) return "vermelho";
  if (ratio >= 0.3) return "amarelo";
  return null;
}

export function sortCompaniesByIrregularity<
  T extends { nome: string; atendimentos: Array<{ prazo?: { status?: string } | null }> },
>(companies: T[]): T[] {
  return [...companies].sort((a, b) => {
    const sa = irregularityStatsFromStatuses(a.atendimentos.map((x) => x.prazo?.status));
    const sb = irregularityStatsFromStatuses(b.atendimentos.map((x) => x.prazo?.status));
    if (sb.ratio !== sa.ratio) return sb.ratio - sa.ratio;
    if (sb.irregulares !== sa.irregulares) return sb.irregulares - sa.irregulares;
    return a.nome.localeCompare(b.nome, "pt-BR");
  });
}
