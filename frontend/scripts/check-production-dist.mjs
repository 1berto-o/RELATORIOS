import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";

const root = path.dirname(fileURLToPath(import.meta.url));
const dist = path.resolve(root, "..", "dist");
const indexPath = path.join(dist, "index.html");

if (!fs.existsSync(indexPath)) {
  console.error("predeploy:check FAILED: dist/index.html ausente. Execute npm run build.");
  process.exit(1);
}

const redirectsPath = path.join(dist, "_redirects");
if (fs.existsSync(redirectsPath)) {
  console.error(
    "predeploy:check FAILED: dist/_redirects presente. Remova-o — conflita com not_found_handling SPA do Worker e causa loop de redirect.",
  );
  process.exit(1);
}

const html = fs.readFileSync(indexPath, "utf8");
if (html.includes("/src/main.tsx") || html.includes('src="/src/')) {
  console.error(
    "predeploy:check FAILED: dist/index.html ainda aponta para fonte de desenvolvimento (/src/main.tsx).",
  );
  process.exit(1);
}
if (!html.includes("/assets/")) {
  console.error("predeploy:check FAILED: dist/index.html nao referencia /assets/.");
  process.exit(1);
}

const assetRefs = [...html.matchAll(/\/assets\/[A-Za-z0-9._-]+/g)].map((m) => m[0]);
for (const rel of assetRefs) {
  const file = path.join(dist, rel.replace(/^\//, ""));
  if (!fs.existsSync(file)) {
    console.error(`predeploy:check FAILED: asset ausente em dist: ${rel}`);
    process.exit(1);
  }
}

const jsFiles = fs.readdirSync(path.join(dist, "assets")).filter((f) => f.endsWith(".js"));
const js = jsFiles.map((f) => fs.readFileSync(path.join(dist, "assets", f), "utf8")).join("\n");
if (!js.includes("gestor-bp-api.onrender.com")) {
  console.error(
    "predeploy:check FAILED: bundle sem gestor-bp-api.onrender.com. Defina VITE_API_BASE_URL no build.",
  );
  process.exit(1);
}

console.log("predeploy:check OK — dist de producao valido.");
