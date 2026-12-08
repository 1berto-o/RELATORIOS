const TZ = "America/Sao_Paulo";

/** Data civil atual em America/Sao_Paulo no formato YYYY-MM-DD. */
export function todaySaoPauloIso(now: Date = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
}

/** Diferença em dias de calendário: dataFinal - hoje (SP). */
export function daysRemaining(dataFinalPrevista: string, todayIso: string = todaySaoPauloIso()): number {
  const [y1, m1, d1] = dataFinalPrevista.slice(0, 10).split("-").map(Number);
  const [y2, m2, d2] = todayIso.slice(0, 10).split("-").map(Number);
  const due = Date.UTC(y1, m1 - 1, d1);
  const tod = Date.UTC(y2, m2 - 1, d2);
  return Math.round((due - tod) / 86_400_000);
}

export function countdownLabel(remaining: number): string {
  if (remaining > 1) return `Faltam ${remaining} dias`;
  if (remaining === 1) return "Falta 1 dia";
  if (remaining === 0) return "Vence hoje";
  const late = Math.abs(remaining);
  if (late === 1) return "Atrasado há 1 dia";
  return `Atrasado há ${late} dias`;
}

export function statusFromRemaining(remaining: number): "ok" | "warn" | "late" {
  if (remaining >= 5) return "ok";
  if (remaining >= 0) return "warn";
  return "late";
}

/** Ms até a próxima virada de dia em America/Sao_Paulo. */
export function msUntilNextSaoPauloMidnight(now: Date = new Date()): number {
  const today = todaySaoPauloIso(now);
  let lo = now.getTime();
  let hi = lo + 26 * 60 * 60 * 1000;
  while (hi - lo > 500) {
    const mid = Math.floor((lo + hi) / 2);
    if (todaySaoPauloIso(new Date(mid)) === today) lo = mid;
    else hi = mid;
  }
  return Math.max(1000, hi - now.getTime() + 250);
}
