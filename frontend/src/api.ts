const API_BASE =
  import.meta.env.VITE_API_BASE_URL ??
  import.meta.env.VITE_API_BASE ??
  (import.meta.env.DEV ? "http://127.0.0.1:8000/api" : "");

if (!API_BASE) {
  console.error("VITE_API_BASE_URL não definido no build de produção.");
}

export function getApiBase() {
  return API_BASE;
}

function networkErrorMessage(err: unknown): Error {
  const raw = err instanceof Error ? err.message : String(err);
  if (
    err instanceof TypeError ||
    /failed to fetch|networkerror|load failed|network request failed|fetch failed/i.test(raw)
  ) {
    return new Error(
      "Não foi possível contactar a API. O servidor pode estar iniciando (plano gratuito) ou a conexão falhou. Aguarde cerca de 1 minuto e tente novamente."
    );
  }
  return err instanceof Error ? err : new Error(raw);
}

async function parseError(res: Response): Promise<string> {
  let detail = res.statusText;
  try {
    const body = await res.json();
    detail = body.detail ?? JSON.stringify(body);
  } catch {
    const text = await res.text();
    if (text) detail = text;
  }
  return typeof detail === "string" ? detail : JSON.stringify(detail);
}

/** Acorda a API no Render Free antes de uploads longos. */
export async function ensureApiAwake(): Promise<void> {
  if (!API_BASE) {
    throw new Error(
      "API não configurada. Defina VITE_API_BASE_URL no build (URL do backend incluindo /api)."
    );
  }
  const waitsMs = [0, 2000, 3000, 5000, 8000, 12000];
  let lastErr: unknown;
  for (const wait of waitsMs) {
    if (wait > 0) {
      await new Promise((resolve) => window.setTimeout(resolve, wait));
    }
    try {
      const res = await fetch(`${API_BASE}/health`, { method: "GET", cache: "no-store" });
      if (res.ok) return;
      lastErr = new Error(`Health HTTP ${res.status}`);
    } catch (err) {
      lastErr = err;
    }
  }
  throw networkErrorMessage(lastErr);
}

function withFilterQuery(
  path: string,
  opts?: { productIds?: string[] | null; groupIds?: string[] | null }
): string {
  const qs = new URLSearchParams();
  const productIds = opts?.productIds;
  const groupIds = opts?.groupIds;
  if (productIds !== undefined && productIds !== null) {
    if (productIds.length === 0) qs.append("produto", "");
    else for (const id of productIds) qs.append("produto", id);
  }
  if (groupIds !== undefined && groupIds !== null) {
    if (groupIds.length === 0) qs.append("grupo", "");
    else for (const id of groupIds) qs.append("grupo", id);
  }
  const encoded = qs.toString();
  if (!encoded) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}${encoded}`;
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  if (!API_BASE) {
    throw new Error(
      "API não configurada. Defina VITE_API_BASE_URL no build (URL do backend incluindo /api)."
    );
  }

  const headers = new Headers(init?.headers ?? undefined);
  // Não definir Content-Type em FormData — o browser precisa do boundary multipart.
  if (init?.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
    });
  } catch (err) {
    throw networkErrorMessage(err);
  }

  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  if (res.status === 204) return undefined as T;
  return res.json() as T;
}

export type Funcionario = {
  id: string;
  nome: string;
  empresas_count: number;
  sem_consultor?: boolean;
};

export type CargaDiaria = {
  data: string;
  horas: number | null;
  situacao: "normal" | "atencao" | "excesso" | "sem_lancamentos";
  label: string;
};

export type ConsultantCard = {
  card_id: string;
  employee_id: string;
  employee_nome: string;
  sem_consultor?: boolean;
  segment_type: string;
  segment_id: string | null;
  segment_label: string;
  segment_index: number | null;
  segment_total: number | null;
  atendimentos_count: number;
  atendimentos_irregulares?: number;
  irregularidade_ratio?: number | null;
  irregularidade_pct?: number | null;
  nome_alerta?: "vermelho" | "amarelo" | null;
  empresas_count: number;
  horas_apropriadas: number | null;
  horas_status: string;
  horas_fonte?: string | null;
  carga_diaria?: CargaDiaria | null;
};

export type ConsultantCardsSummary = {
  cards: number;
  pessoas: number;
  atendimentos_elegiveis: number;
  horas_apropriadas_total: number | null;
  horas_status: string;
  horas_fonte?: string | null;
  lancamentos_contabilizados: number;
};

export type ConsultantCardsResp = {
  loaded: boolean;
  source_filename?: string | null;
  source_kind?: string | null;
  synced_at?: string | null;
  items: ConsultantCard[];
  summary: ConsultantCardsSummary;
};

export type PrazoInfo = {
  data_execucao: string | null;
  porte: string | null;
  porte_categoria: "micro" | "pequena" | "demais" | null;
  prazo_dias: number | null;
  data_final_prevista: string | null;
  status: "ok" | "warn" | "late" | "none";
  status_label: string | null;
  contagem: string | null;
  dias_restantes: number | null;
  iniciada: boolean;
  pode_calcular: boolean;
  motivo: string | null;
};

export type ProdutoGrupo = {
  id: string;
  nome: string;
};

export type Produto = {
  id: string;
  nome: string;
  isativo?: boolean | null;
  isbasenacional?: boolean | null;
  codigodn?: string | null;
  categoria?: string | null;
  atendimentos_count: number;
  source?: string;
  /** Grupos oficiais associados; o nome do projeto permanece em `nome`. */
  grupos?: ProdutoGrupo[];
  multi_grupo?: boolean;
};

export type ProdutosResp = {
  loaded: boolean;
  source_kind?: string | null;
  source?: string;
  source_endpoint_referencia?: string;
  default_selected_ids: string[];
  grupo_ids?: string[] | null;
  atendimentos_no_escopo?: number | null;
  items: Produto[];
};

export type GrupoProduto = {
  id: string;
  nome: string;
  atendimentos_count: number;
  multi_grupo?: boolean;
  grupo_ids?: string[];
};

export type GrupoServico = {
  id: string;
  nome: string;
  product_ids: string[];
  confianca: string;
  criterio: string;
  atendimentos_count: number;
  parent_id?: string | null;
  papel?: string;
  produtos?: GrupoProduto[];
  produtos_count?: number;
};

export type GruposResp = {
  loaded: boolean;
  source_kind?: string | null;
  default_selected_ids: string[];
  hierarquia?: string;
  atendimentos_nao_classificados?: number;
  combinacao?: {
    grupos: string;
    produtos: string;
    selecao_vazia: string;
  };
  items: GrupoServico[];
};

export type AtendimentoHoras = {
  porte_origem?: string;
  porte_categoria: "micro" | "pequena" | "demais" | null;
  porte_label?: string | null;
  horas_previstas: number | null;
  horas_consumidas: number | null;
  horas_restantes: number | null;
  percentual_consumido: number | null;
  situacao: string;
  situacao_label: string;
  horas_status?: string;
  horas_fonte?: string | null;
  porte_pendente?: boolean;
  meta_regra?: {
    micro: number;
    pequena: number;
    demais: number;
    proximo_pct: number;
  };
};

export type AtendimentoPrazo = {
  atendimento_id: string;
  porte: string;
  data_execucao: string | null;
  data_execucao_label: string;
  status?: string | null;
  produto_nacional?: string | null;
  produto_id?: string | null;
  titulo?: string | null;
  sem_consultor?: boolean;
  shared?: boolean;
  responsavel_estimado_id?: string | null;
  responsavel_estimado_nome?: string | null;
  ultimo_consultor_id?: string | null;
  ultimo_consultor_nome?: string | null;
  participantes?: Array<{ id: string; nome: string }>;
  grupos?: ProdutoGrupo[];
  nao_classificado?: boolean;
  prazo: PrazoInfo;
  horas?: AtendimentoHoras | null;
};

export type EmpresaCard = {
  company_key: string;
  nome: string;
  cnpj?: string | null;
  cliente_id?: string | null;
  porte: string;
  shared: boolean;
  atendimentos_count: number;
  atendimentos: AtendimentoPrazo[];
};

export type StatusResp = {
  loaded: boolean;
  source_filename: string | null;
  source_kind?: string | null;
  synced_at?: string | null;
  stats: Record<string, number>;
  funcionarios: number;
  produtos?: number;
  produtos_com_atendimento?: number;
  atendimentos_nao_classificados?: number;
  hierarquia?: string;
  sgt_configured?: boolean;
  shared_memory?: boolean;
  note?: string;
  sync_running?: boolean;
  sync_started_at?: string | null;
  sync_updated_at?: string | null;
  sync_progress?: string | null;
  sync_elapsed_seconds?: number | null;
  sync_last_error?: string | null;
  sync_max_age_seconds?: number;
};

export const fetchStatus = () => api<StatusResp>("/status");

export const fetchProdutos = (groupIds?: string[] | null) =>
  api<ProdutosResp>(withFilterQuery("/produtos", { groupIds }));

export const fetchGrupos = () => api<GruposResp>("/grupos");

export const fetchFuncionariosCatalogo = () =>
  api<{ loaded: boolean; source_kind?: string | null; items: Funcionario[] }>(
    "/funcionarios/catalogo"
  );

export const fetchConsultantCards = (
  q?: string,
  productIds?: string[] | null,
  groupIds?: string[] | null
) => {
  const base = `/funcionarios/cards${q ? `?q=${encodeURIComponent(q)}` : ""}`;
  return api<ConsultantCardsResp>(withFilterQuery(base, { productIds, groupIds }));
};

export const fetchFuncionarios = (
  q?: string,
  productIds?: string[] | null,
  groupIds?: string[] | null
) => {
  const base = `/funcionarios${q ? `?q=${encodeURIComponent(q)}` : ""}`;
  return api<{
    loaded: boolean;
    source_filename: string | null;
    source_kind?: string | null;
    synced_at?: string | null;
    items: Funcionario[];
  }>(withFilterQuery(base, { productIds, groupIds }));
};

export const fetchEmpresas = (
  employeeId: string,
  productIds?: string[] | null,
  groupIds?: string[] | null,
  q?: string
) => {
  const path = `/funcionarios/${encodeURIComponent(employeeId)}/empresas${
    q ? `?q=${encodeURIComponent(q)}` : ""
  }`;
  return api<{ funcionario: Funcionario; referencia: string; items: EmpresaCard[] }>(
    withFilterQuery(path, {
      productIds,
      groupIds,
    })
  );
};

export async function importExcel(file: File) {
  await ensureApiAwake();
  const form = new FormData();
  form.append("file", file, file.name);
  return api<{
    ok: boolean;
    message: string;
    source_filename: string;
    source_kind?: string;
    stats: Record<string, number>;
  }>("/import", { method: "POST", body: form });
}

export async function syncSgt() {
  await ensureApiAwake();
  return api<{
    ok: boolean;
    accepted?: boolean;
    message: string;
    source_filename?: string;
    source_kind?: string;
    synced_at?: string | null;
    stats?: Record<string, number>;
    sync_running?: boolean;
    sync_progress?: string | null;
  }>("/sync/sgt", { method: "POST" });
}

/** Aguarda conclusão da sincronização em background, com progresso opcional. */
export async function waitForSgtSync(
  onProgress?: (status: StatusResp) => void,
  { timeoutMs = 15 * 60 * 1000, intervalMs = 2000 }: { timeoutMs?: number; intervalMs?: number } = {}
): Promise<StatusResp> {
  const started = Date.now();
  let last: StatusResp | null = null;
  while (Date.now() - started < timeoutMs) {
    last = await fetchStatus();
    onProgress?.(last);
    if (!last.sync_running) {
      if (last.sync_last_error) {
        throw new Error(last.sync_last_error);
      }
      if (!last.loaded || last.source_kind !== "sgt") {
        throw new Error(
          last.sync_last_error || "A sincronização SGT terminou sem carregar dados."
        );
      }
      return last;
    }
    await new Promise((resolve) => window.setTimeout(resolve, intervalMs));
  }
  throw new Error(
    last?.sync_progress
      ? `Tempo esgotado aguardando a sincronização SGT. Último progresso: ${last.sync_progress}`
      : "Tempo esgotado aguardando a sincronização SGT."
  );
}
