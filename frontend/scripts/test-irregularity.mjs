/** Testes leves das regras de irregularidade e ordenação por atraso (sem runner externo). */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

function daysRemaining(dataFinalPrevista, todayIso) {
  const [y1, m1, d1] = dataFinalPrevista.slice(0, 10).split("-").map(Number);
  const [y2, m2, d2] = todayIso.slice(0, 10).split("-").map(Number);
  const due = Date.UTC(y1, m1 - 1, d1);
  const tod = Date.UTC(y2, m2 - 1, d2);
  return Math.round((due - tod) / 86_400_000);
}

function nomeAlertaFromRatio(ratio, total = 1) {
  if (total <= 0 || ratio == null) return null;
  if (ratio >= 0.5) return "vermelho";
  if (ratio >= 0.3) return "amarelo";
  return null;
}

function attendanceRemainingDays(prazo, todayIso) {
  if (!prazo) return null;
  if (prazo.data_final_prevista && todayIso) {
    return daysRemaining(prazo.data_final_prevista, todayIso);
  }
  if (typeof prazo.dias_restantes === "number" && Number.isFinite(prazo.dias_restantes)) {
    return prazo.dias_restantes;
  }
  return null;
}

function compareRemaining(a, b) {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  return a - b;
}

function sortAttendancesByDeliveryOrder(atendimentos, todayIso) {
  return [...atendimentos].sort((a, b) => {
    const cmp = compareRemaining(
      attendanceRemainingDays(a.prazo, todayIso),
      attendanceRemainingDays(b.prazo, todayIso)
    );
    if (cmp !== 0) return cmp;
    return String(a.atendimento_id ?? "").localeCompare(String(b.atendimento_id ?? ""), "pt-BR");
  });
}

function sortCompaniesByIrregularity(companies, todayIso) {
  return [...companies]
    .map((company) => ({
      ...company,
      atendimentos: sortAttendancesByDeliveryOrder(company.atendimentos, todayIso),
    }))
    .sort((a, b) => {
      const remsA = a.atendimentos
        .map((x) => attendanceRemainingDays(x.prazo, todayIso))
        .filter((r) => r != null);
      const remsB = b.atendimentos
        .map((x) => attendanceRemainingDays(x.prazo, todayIso))
        .filter((r) => r != null);
      const bestA = remsA.length > 0 ? Math.min(...remsA) : null;
      const bestB = remsB.length > 0 ? Math.min(...remsB) : null;
      const cmp = compareRemaining(bestA, bestB);
      if (cmp !== 0) return cmp;
      return a.nome.localeCompare(b.nome, "pt-BR");
    });
}

assert.equal(nomeAlertaFromRatio(0.29), null);
assert.equal(nomeAlertaFromRatio(0.3), "amarelo");
assert.equal(nomeAlertaFromRatio(0.49), "amarelo");
assert.equal(nomeAlertaFromRatio(0.5), "vermelho");
assert.equal(nomeAlertaFromRatio(1), "vermelho");
assert.equal(nomeAlertaFromRatio(0, 0), null);

const today = "2026-06-01";

assert.equal(
  attendanceRemainingDays({ data_final_prevista: "2026-05-01", status: "late" }, today),
  -31
);
assert.equal(
  attendanceRemainingDays({ data_final_prevista: "2026-06-03", status: "warn" }, today),
  2
);
assert.equal(
  attendanceRemainingDays({ data_final_prevista: "2026-06-20", status: "ok" }, today),
  19
);
assert.equal(attendanceRemainingDays({ status: "none", pode_calcular: false }, today), null);

const atdSorted = sortAttendancesByDeliveryOrder(
  [
    { atendimento_id: "ok", prazo: { data_final_prevista: "2026-07-01", status: "ok" } },
    { atendimento_id: "late-deep", prazo: { data_final_prevista: "2026-04-01", status: "late" } },
    { atendimento_id: "none", prazo: { status: "none", pode_calcular: false } },
    { atendimento_id: "warn", prazo: { data_final_prevista: "2026-06-03", status: "warn" } },
    { atendimento_id: "late-mild", prazo: { data_final_prevista: "2026-05-20", status: "late" } },
  ],
  today
);
assert.deepEqual(
  atdSorted.map((a) => a.atendimento_id),
  ["late-deep", "late-mild", "warn", "ok", "none"]
);

const sorted = sortCompaniesByIrregularity(
  [
    {
      nome: "AMARELA COM POUCO ATRASO",
      atendimentos: [
        { atendimento_id: "1", prazo: { data_final_prevista: "2026-05-25", status: "late" } },
      ],
    },
    {
      nome: "VERMELHA COM MUITO ATRASO",
      atendimentos: [
        { atendimento_id: "2", prazo: { data_final_prevista: "2026-01-01", status: "late" } },
        { atendimento_id: "3", prazo: { data_final_prevista: "2026-06-10", status: "ok" } },
      ],
    },
    {
      nome: "REGULAR PROXIMA",
      atendimentos: [
        { atendimento_id: "4", prazo: { data_final_prevista: "2026-06-04", status: "warn" } },
      ],
    },
    {
      nome: "REGULAR LONGE",
      atendimentos: [
        { atendimento_id: "5", prazo: { data_final_prevista: "2026-08-01", status: "ok" } },
      ],
    },
    {
      nome: "SEM PRAZO",
      atendimentos: [{ atendimento_id: "6", prazo: { status: "none", pode_calcular: false } }],
    },
  ],
  today
);
assert.deepEqual(
  sorted.map((c) => c.nome),
  [
    "VERMELHA COM MUITO ATRASO",
    "AMARELA COM POUCO ATRASO",
    "REGULAR PROXIMA",
    "REGULAR LONGE",
    "SEM PRAZO",
  ]
);

const warnVsOk = sortCompaniesByIrregularity(
  [
    {
      nome: "OK",
      atendimentos: [{ prazo: { data_final_prevista: "2026-07-01", status: "ok" } }],
    },
    {
      nome: "WARN",
      atendimentos: [{ prazo: { data_final_prevista: "2026-06-02", status: "warn" } }],
    },
  ],
  today
);
assert.deepEqual(
  warnVsOk.map((c) => c.nome),
  ["WARN", "OK"]
);

const root = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(root, "../src/irregularity.ts"), "utf8");
assert.match(src, /attendanceRemainingDays/);
assert.match(src, /sortAttendancesByDeliveryOrder/);
assert.match(src, /Math\.min/);
assert.doesNotMatch(src, /sb\.ratio !== sa\.ratio/);

const app = readFileSync(join(root, "../src/App.tsx"), "utf8");
assert.match(app, /setSelectedEmployeeId\(null\)/);
assert.match(app, /function goBack\(\)[\s\S]*?setQuery\(""\)/);
assert.match(app, /sortCompaniesByIrregularity\(items,\s*today\)/);
assert.match(app, /name-alerta-vermelho/);
assert.match(app, /name-alerta-amarelo/);

console.log("test-irregularity: ok");
