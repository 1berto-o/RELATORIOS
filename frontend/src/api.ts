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

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  if (!API_BASE) {
    throw new Error(
      "API não configurada. Defina VITE_API_BASE_URL no build (URL do backend incluindo /api)."
    );
  }

  const headers = new Headers(init?.headers ?? undefined);
  if (init?.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  });

  if (!res.ok) {
    throw new Error(await parseError(res));
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export type Funcionario = { id: string; nome: string; empresas_count: number };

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

export type AtendimentoPrazo = {
  atendimento_id: string;
  porte: string;
  data_execucao: string | null;
  data_execucao_label: string;
  prazo: PrazoInfo;
};

export type EmpresaCard = {
  company_key: string;
  nome: string;
  porte: string;
  shared: boolean;
  atendimentos_count: number;
  atendimentos: AtendimentoPrazo[];
};

export type StatusResp = {
  loaded: boolean;
  source_filename: string | null;
  stats: Record<string, number>;
  funcionarios: number;
  shared_memory?: boolean;
  note?: string;
};

export const fetchStatus = () => api<StatusResp>("/status");

export const fetchFuncionarios = (q?: string) =>
  api<{ loaded: boolean; source_filename: string | null; items: Funcionario[] }>(
    `/funcionarios${q ? `?q=${encodeURIComponent(q)}` : ""}`
  );

export const fetchEmpresas = (employeeId: string) =>
  api<{ funcionario: Funcionario; referencia: string; items: EmpresaCard[] }>(
    `/funcionarios/${encodeURIComponent(employeeId)}/empresas`
  );

export async function importExcel(file: File) {
  const form = new FormData();
  form.append("file", file);
  return api<{
    ok: boolean;
    message: string;
    source_filename: string;
    stats: Record<string, number>;
  }>("/import", { method: "POST", body: form });
}
