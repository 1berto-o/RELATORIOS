/** Normaliza texto para pesquisa case-insensitive e sem acentos. */
export function foldSearchText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLocaleLowerCase("pt-BR")
    .trim();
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
