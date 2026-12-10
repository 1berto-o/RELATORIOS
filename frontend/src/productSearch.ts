/** Normaliza texto para pesquisa case-insensitive e sem acentos. */
export function foldSearchText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLocaleLowerCase("pt-BR")
    .trim();
}

/** Filtra produtos pelo nome/descrição; seleção não é alterada por esta função. */
export function filterProductsByQuery<T extends { nome: string }>(
  products: T[],
  query: string
): T[] {
  const needle = foldSearchText(query);
  if (!needle) return products;
  return products.filter((p) => foldSearchText(p.nome).includes(needle));
}
