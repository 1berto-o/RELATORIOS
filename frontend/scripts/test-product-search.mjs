/**
 * Valida pesquisa local do catálogo de produtos (case/acentos).
 * Executar: node ./scripts/test-product-search.mjs
 */
import assert from "node:assert/strict";
import {
  filterProductsByQuery,
  foldSearchText,
  textMatchesQuery,
} from "../src/productSearch.ts";

const catalog = [
  { id: "869", nome: "NOVO B+P MANUFATURA ENXUTA" },
  { id: "870", nome: "NOVO B+P EFICIÊNCIA ENERGÉTICA" },
  { id: "1", nome: "ADEQUAÇÃO PARA ATENDIMENTO À NR 12" },
  { id: "2", nome: "Consultoria em Manufatura Avançada" },
];

assert.equal(foldSearchText("EFICIÊNCIA"), foldSearchText("eficiencia"));
assert.equal(foldSearchText("  Manufatura  "), "manufatura");

assert.deepEqual(
  filterProductsByQuery(catalog, "").map((p) => p.id),
  ["869", "870", "1", "2"]
);

assert.deepEqual(
  filterProductsByQuery(catalog, "manufatura enxuta").map((p) => p.id),
  ["869"]
);

assert.deepEqual(
  filterProductsByQuery(catalog, "EFICIENCIA").map((p) => p.id),
  ["870"]
);

assert.deepEqual(
  filterProductsByQuery(catalog, "eficiência").map((p) => p.id),
  ["870"]
);

assert.deepEqual(
  filterProductsByQuery(catalog, "nr 12").map((p) => p.id),
  ["1"]
);

assert.deepEqual(
  filterProductsByQuery(catalog, "manufatura").map((p) => p.id),
  ["869", "2"]
);

assert.deepEqual(filterProductsByQuery(catalog, "xyz-inexistente"), []);

// Pesquisa não altera a seleção de referência
const selected = ["869", "870"];
const visible = filterProductsByQuery(catalog, "eficiencia");
assert.deepEqual(
  selected.filter((id) => !visible.some((p) => p.id === id)),
  ["869"]
);
assert.deepEqual(selected, ["869", "870"]);

assert.equal(textMatchesQuery("José da Silva", "jose"), true);
assert.equal(textMatchesQuery("Empresa Açúcar Ltda", "acucar"), true);
assert.equal(textMatchesQuery("Outra", "acucar"), false);

console.log("productSearch: ok");
