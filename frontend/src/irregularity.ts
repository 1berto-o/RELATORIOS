/** Irregularidade = prazo.status === "late" (mesma regra do backend).
 * Ordenação da página de empresas usa dias restantes/atraso, não a cor.
 */

import { daysRemaining } from "./countdown";

export type NomeAlerta = "vermelho" | "amarelo" | null;

export type IrregularityStats = {
  irregulares: number;
  total: number;
  ratio: number;
};

export type PrazoSortFields = {
  dias_restantes?: number | null;
  data_final_prevista?: string | null;
  pode_calcular?: boolean;
  status?: string;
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

/**
 * Dias restantes (calendário) para ordenação por entrega.
 * Negativo = atraso em dias. Null = prazo não confiável (não inventa valor).
 */
export function attendanceRemainingDays(
  prazo: PrazoSortFields | null | undefined,
  todayIso?: string
): number | null {
  if (!prazo) return null;
  const due = prazo.data_final_prevista;
  if (due && todayIso) {
    return daysRemaining(due, todayIso);
  }
  if (typeof prazo.dias_restantes === "number" && Number.isFinite(prazo.dias_restantes)) {
    return prazo.dias_restantes;
  }
  return null;
}

/** Maior atraso primeiro; sem atraso depois; sem prazo confiável ao final. */
function compareRemaining(a: number | null, b: number | null): number {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  return a - b;
}

export function sortAttendancesByDeliveryOrder<
  T extends { atendimento_id?: string | number; prazo?: PrazoSortFields | null },
>(atendimentos: T[], todayIso?: string): T[] {
  return [...atendimentos].sort((a, b) => {
    const cmp = compareRemaining(
      attendanceRemainingDays(a.prazo, todayIso),
      attendanceRemainingDays(b.prazo, todayIso)
    );
    if (cmp !== 0) return cmp;
    return String(a.atendimento_id ?? "").localeCompare(String(b.atendimento_id ?? ""), "pt-BR");
  });
}

/**
 * Ordena empresas (e atendimentos internos) pela urgência de entrega/atraso.
 * Usa dias restantes reais — inclui late, warn e ok com prazo; ignora só status visual.
 * Mantém o nome histórico usado em App.tsx.
 */
export function sortCompaniesByIrregularity<
  T extends {
    nome: string;
    atendimentos: Array<{ atendimento_id?: string | number; prazo?: PrazoSortFields | null }>;
  },
>(companies: T[], todayIso?: string): T[] {
  return [...companies]
    .map((company) => ({
      ...company,
      atendimentos: sortAttendancesByDeliveryOrder(company.atendimentos, todayIso),
    }))
    .sort((a, b) => {
      const remsA = a.atendimentos
        .map((x) => attendanceRemainingDays(x.prazo, todayIso))
        .filter((r): r is number => r != null);
      const remsB = b.atendimentos
        .map((x) => attendanceRemainingDays(x.prazo, todayIso))
        .filter((r): r is number => r != null);
      const bestA = remsA.length > 0 ? Math.min(...remsA) : null;
      const bestB = remsB.length > 0 ? Math.min(...remsB) : null;
      const cmp = compareRemaining(bestA, bestB);
      if (cmp !== 0) return cmp;
      return a.nome.localeCompare(b.nome, "pt-BR");
    });
}
