/** Testes leves das regras de irregularidade (sem runner externo). */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

function irregularityStatsFromStatuses(statuses) {
  const total = statuses.length;
  const irregulares = statuses.filter((s) => s === "late").length;
  return { irregulares, total, ratio: total > 0 ? irregulares / total : 0 };
}

function nomeAlertaFromRatio(ratio, total = 1) {
  if (total <= 0 || ratio == null) return null;
  if (ratio >= 0.5) return "vermelho";
  if (ratio >= 0.3) return "amarelo";
  return null;
}

function sortCompaniesByIrregularity(companies) {
  return [...companies].sort((a, b) => {
    const sa = irregularityStatsFromStatuses(a.atendimentos.map((x) => x.prazo?.status));
    const sb = irregularityStatsFromStatuses(b.atendimentos.map((x) => x.prazo?.status));
    if (sb.ratio !== sa.ratio) return sb.ratio - sa.ratio;
    if (sb.irregulares !== sa.irregulares) return sb.irregulares - sa.irregulares;
    return a.nome.localeCompare(b.nome, "pt-BR");
  });
}

assert.equal(nomeAlertaFromRatio(0.29), null);
assert.equal(nomeAlertaFromRatio(0.3), "amarelo");
assert.equal(nomeAlertaFromRatio(0.49), "amarelo");
assert.equal(nomeAlertaFromRatio(0.5), "vermelho");
assert.equal(nomeAlertaFromRatio(1), "vermelho");
assert.equal(nomeAlertaFromRatio(0, 0), null);

const sorted = sortCompaniesByIrregularity([
  { nome: "LOW", atendimentos: [{ prazo: { status: "ok" } }] },
  {
    nome: "HIGH",
    atendimentos: [{ prazo: { status: "late" } }, { prazo: { status: "late" } }],
  },
  {
    nome: "MID",
    atendimentos: [{ prazo: { status: "late" } }, { prazo: { status: "ok" } }],
  },
]);
assert.deepEqual(
  sorted.map((c) => c.nome),
  ["HIGH", "MID", "LOW"]
);

const root = dirname(fileURLToPath(import.meta.url));
const app = readFileSync(join(root, "../src/App.tsx"), "utf8");
assert.match(app, /setSelectedEmployeeId\(null\)/);
assert.match(app, /function goBack\(\)[\s\S]*?setQuery\(""\)/);
assert.match(app, /sortCompaniesByIrregularity/);
assert.match(app, /name-alerta-vermelho/);
assert.match(app, /name-alerta-amarelo/);

console.log("test-irregularity: ok");
