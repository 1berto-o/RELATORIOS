/** Normaliza texto para pesquisa case-insensitive e sem acentos. */
export function foldSearchText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLocaleLowerCase("pt-BR")
    .replace(/\s+/g, " ")
    .trim();
}

export function textMatchesQuery(haystack: string | null | undefined, query: string): boolean {
  const needle = foldSearchText(query);
  if (!needle) return true;
  return foldSearchText(haystack ?? "").includes(needle);
}

type AttendanceSearchable = {
  atendimento_id: string;
  titulo?: string | null;
  produto_nacional?: string | null;
  responsavel_estimado_nome?: string | null;
  ultimo_consultor_nome?: string | null;
  participantes?: Array<{ nome: string }>;
};

type EmpresaSearchable = {
  nome: string;
  cnpj?: string | null;
  atendimentos: AttendanceSearchable[];
};

function attendanceMatchesQuery(a: AttendanceSearchable, needle: string): boolean {
  if (textMatchesQuery(a.atendimento_id, needle)) return true;
  if (textMatchesQuery(a.titulo, needle)) return true;
  if (textMatchesQuery(a.produto_nacional, needle)) return true;
  if (textMatchesQuery(a.responsavel_estimado_nome, needle)) return true;
  if (textMatchesQuery(a.ultimo_consultor_nome, needle)) return true;
  return (a.participantes ?? []).some((p) => textMatchesQuery(p.nome, needle));
}

/** Filtra empresas/atendimentos localmente (fold); não altera contagens oficiais. */
export function filterEmpresasByQuery<T extends EmpresaSearchable>(empresas: T[], query: string): T[] {
  const needle = foldSearchText(query);
  if (!needle) return empresas;
  const out: T[] = [];
  for (const e of empresas) {
    if (textMatchesQuery(e.nome, needle) || textMatchesQuery(e.cnpj, needle)) {
      out.push(e);
      continue;
    }
    const atds = e.atendimentos.filter((a) => attendanceMatchesQuery(a, needle));
    if (atds.length > 0) out.push({ ...e, atendimentos: atds });
  }
  return out;
}

export type SearchableProduct = {
  nome: string;
  grupos?: Array<{ id?: string; nome: string }>;
};

/** Filtra por nome do projeto/produto e, se houver, pelo nome dos grupos. */
export function filterProductsByQuery<T extends SearchableProduct>(
  products: T[],
  query: string
): T[] {
  const needle = foldSearchText(query);
  if (!needle) return products;
  return products.filter((p) => {
    if (foldSearchText(p.nome).includes(needle)) return true;
    return (p.grupos ?? []).some((g) => foldSearchText(g.nome).includes(needle));
  });
}
