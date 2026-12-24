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
    // Dados mudam a cada sincronização do SGT; nunca reaproveitar respostas do cache HTTP.
    res = await fetch(`${API_BASE}${path}`, {
      cache: "no-store",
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
  horas_responsavel?: number | null;
  horas_participante?: number | null;
  situacao: "normal" | "atencao" | "excesso" | "sem_lancamentos";
  label: string;
  escopo?: "global";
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
  horas_responsavel?: number | null;
  horas_participante?: number | null;
  horas_total_envolvido?: number | null;
  horas_fonte?: string | null;
  carga_diaria?: CargaDiaria | null;
};

export type ConsultantCardsSummary = {
  cards: number;
  pessoas: number;
  atendimentos_elegiveis: number;
  horas_apropriadas_total: number | null;
  horas_status: string;
  horas_responsavel_total?: number | null;
  horas_participante_total?: number | null;
  horas_fora_dos_cards?: number | null;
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
  horas_responsavel?: number | null;
  horas_participantes?: number | null;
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

export const fetchStatus = (init?: RequestInit) => api<StatusResp>("/status", init);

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

export type IndPrazo = {
  no_prazo: number;
  proximo: number;
  atrasado: number;
  sem_data: number;
  porte_pendente: number;
  calculaveis: number;
  pct_dentro_prazo: number | null;
  pct_atrasado: number | null;
};

export type IndMeta = {
  dentro: number;
  proximo: number;
  na_meta: number;
  excedido: number;
  sem_apropriacao: number;
  porte_pendente: number;
  indisponivel: number;
  avaliaveis: number;
  pct_dentro_meta: number | null;
};

export type IndAgg = {
  atendimentos: number;
  empresas: number;
  responsaveis: number;
  prazo: IndPrazo;
  meta: IndMeta;
  horas_periodo: number | null;
  horas_status: string;
  lancamentos: number;
  horas_acumuladas: number | null;
  horas_previstas: number;
};

export type IndCarga =
  | { disponivel: false }
  | {
      disponivel: true;
      dias_com_apropriacao: number;
      horas: number;
      media_dia_com_apropriacao: number | null;
      max_dia: { data: string; horas: number } | null;
      dias_normal: number;
      dias_atencao: number;
      dias_excesso: number;
    };

export type IndHoras = {
  horas_responsavel: number | null;
  horas_participante: number | null;
  horas_total: number | null;
  horas_status: string;
  lancamentos: number;
};

export type IndFuncionario = IndHoras & {
  employee_id: string;
  nome: string;
  atendimentos_responsavel: number;
  empresas_responsavel: number;
  prazo: IndPrazo;
  meta: IndMeta;
  carga: IndCarga;
};

export type IndGrupo = IndAgg & {
  id: string;
  nome: string;
  papel: string;
  parent_id: string | null;
  selecionado?: boolean;
};
export type IndProjeto = IndAgg & { id: string | null; nome: string; grupo_ids: string[] };

export type IndAtendimento = {
  atendimento_id: string;
  titulo: string | null;
  status: string | null;
  empresa: string;
  porte: string | null;
  produto_id: string | null;
  produto_nome: string | null;
  grupo_ids: string[];
  responsavel_id: string | null;
  responsavel_nome: string | null;
  prazo_situacao: "no_prazo" | "proximo" | "atrasado" | "sem_data" | "porte_pendente";
  data_execucao: string | null;
  data_final_prevista: string | null;
  dias_restantes: number | null;
  meta_situacao: string;
  horas_previstas: number | null;
  horas_consumidas: number | null;
  percentual_consumido: number | null;
  horas_periodo: number | null;
};

export type IndEvolucaoPonto = {
  periodo: string;
  rotulo: string;
  horas: number;
  horas_responsavel: number;
  horas_participante: number;
  lancamentos: number;
  atendimentos_com_apropriacao: number;
  parcial?: boolean;
};

export type IndEvolucao = { granularidade: "dia" | "semana" | "mes" | null; serie: IndEvolucaoPonto[] };

type IndComum = {
  loaded: boolean;
  source_kind: string | null;
  synced_at: string | null;
  referencia: string;
  periodo: { inicio: string | null; fim: string | null };
  disponibilidade: {
    horas: boolean;
    carga_diaria: boolean;
    carga_diaria_desde: string | null;
    carga_diaria_inicio_efetivo: string | null;
    carga_diaria_fim_efetivo: string | null;
    status_carregados: Array<{ status: string; atendimentos: number }>;
    concluidos_disponiveis: boolean;
  };
  observacoes: string[];
};

export type IndicadoresResp = IndComum & {
  geral: IndAgg & {
    horas_responsavel: number | null;
    horas_participante: number | null;
    horas_nao_mapeadas: number | null;
    lancamentos_sem_horas: number;
    lancamentos_sem_data: number;
    sem_consultor: number;
    funcionarios: number;
    dias_atencao: number;
    dias_excesso: number;
  };
  evolucao: IndEvolucao;
  grupos: IndGrupo[];
  projetos: IndProjeto[];
  funcionarios: IndFuncionario[];
  atencao: {
    atrasados_total: number;
    atrasados: IndAtendimento[];
    metas_excedidas_total: number;
    metas_excedidas: IndAtendimento[];
    excesso_carga_total: number;
    excesso_carga: Array<{ employee_id: string; nome: string; data: string; horas: number }>;
  };
};

export type IndFuncionarioDetalhe = IndComum &
  IndHoras & {
    employee_id: string;
    nome: string;
    atendimentos_responsavel: number;
    prazo: IndPrazo;
    meta: IndMeta;
    carga: IndCarga;
    carga_serie: Array<{
      data: string;
      horas: number;
      horas_responsavel: number;
      horas_participante: number;
      situacao: "normal" | "atencao" | "excesso";
    }>;
    evolucao: IndEvolucao;
    atendimentos_total: number;
    atendimentos: IndAtendimento[];
  };

export type IndFiltro = {
  productIds: string[] | null;
  groupIds: string[] | null;
  inicio: string | null;
  fim: string | null;
};

function indicadoresPath(path: string, f: IndFiltro): string {
  const qs = new URLSearchParams();
  if (f.inicio) qs.set("inicio", f.inicio);
  if (f.fim) qs.set("fim", f.fim);
  const encoded = qs.toString();
  return withFilterQuery(encoded ? `${path}?${encoded}` : path, {
    productIds: f.productIds,
    groupIds: f.groupIds,
  });
}

export const fetchIndicadores = (f: IndFiltro, init?: RequestInit) =>
  api<IndicadoresResp>(indicadoresPath("/indicadores", f), init);

export type FinFonte = {
  rota?: string;
  estado?: string;
  detalhe?: string;
  registros?: number;
  [key: string]: unknown;
};

export type FinSeriePonto = { mes: string; valor: number; registros: number };

export type FinDistItem = { id: string; nome: string; valor: number; registros: number; atendimentos: number };

export type FinAtendimentoTop = {
  atendimento_id: string;
  empresa: string | null;
  projeto: string | null;
  status: string | null;
  valor: number;
  registros: number;
  ultima_data: string | null;
};

export type FinStatusLinha = {
  status: string;
  atendimentos: number;
  com_estimada: number;
  receita_estimada: number;
};

export type FinanceiroResp = {
  periodo: { inicio: string | null; fim: string | null };
  atualizado_em: string | null;
  disponivel: boolean;
  fontes: Record<string, FinFonte>;
  receita: {
    fonte: string | null;
    total: number;
    registros: number;
    registros_sem_data: number;
    atendimentos: number;
    empresas: number;
    serie: FinSeriePonto[];
    por_grupo: FinDistItem[];
    por_projeto: FinDistItem[];
    por_empresa: FinDistItem[];
    empresas_total: number;
    sem_empresa_valor: number;
    maiores_atendimentos: FinAtendimentoTop[];
  } | null;
  valor_atendimentos: {
    atendimentos: number;
    com_estimada: number;
    por_status: FinStatusLinha[];
    aceitos_no_periodo: {
      atendimentos: number;
      com_estimada: number;
      receita_estimada: number;
      serie_estimada: FinSeriePonto[];
    };
    estimada_diagnostico: {
      comparados: number;
      igual_registrada: number;
    };
  } | null;
  sync_running: boolean;
};

export const fetchFinanceiro = (f: IndFiltro, init?: RequestInit) =>
  api<FinanceiroResp>(indicadoresPath("/financeiro", f), init);

export const fetchIndicadoresFuncionario = (employeeId: string, f: IndFiltro, init?: RequestInit) =>
  api<IndFuncionarioDetalhe>(
    indicadoresPath(`/indicadores/funcionarios/${encodeURIComponent(employeeId)}`, f),
    init
  );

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
