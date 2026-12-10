import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchEmpresas,
  fetchFuncionarios,
  fetchGrupos,
  fetchProdutos,
  fetchStatus,
  importExcel,
  syncSgt,
  waitForSgtSync,
  type AtendimentoPrazo,
  type EmpresaCard,
  type Funcionario,
  type GrupoServico,
  type Produto,
} from "./api";
import {
  countdownLabel,
  daysRemaining,
  msUntilNextSaoPauloMidnight,
  statusFromRemaining,
  todaySaoPauloIso,
} from "./countdown";
import { filterProductsByQuery } from "./productSearch";
import "./styles.css";

type Screen = "funcionarios" | "empresas";

function formatDateLabel(value: string | null | undefined): string {
  if (!value) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (m) return `${m[3]}/${m[2]}/${m[1]}`;
  return value;
}

function formatSyncedAt(value: string | null | undefined): string | null {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo" });
}

function formatCnpj(value: string): string {
  const digits = value.replace(/\D/g, "");
  if (digits.length !== 14) return value;
  return `${digits.slice(0, 2)}.${digits.slice(2, 5)}.${digits.slice(5, 8)}/${digits.slice(8, 12)}-${digits.slice(12)}`;
}

function statusClass(status: string): string {
  if (status === "ok") return "badge-ok";
  if (status === "warn") return "badge-warn";
  if (status === "late") return "badge-late";
  return "badge-none";
}

function AttendanceBlock({
  a,
  showIndex,
  index,
  todayIso,
  groupNames,
}: {
  a: AtendimentoPrazo;
  showIndex: boolean;
  index: number;
  todayIso: string;
  groupNames?: string[];
}) {
  const iniciada = Boolean(a.data_execucao);
  const due = a.prazo.data_final_prevista;
  const podeCalcular = Boolean(iniciada && due);

  let status = "none";
  let contagem: string | null = null;
  if (podeCalcular && due) {
    const remaining = daysRemaining(due, todayIso);
    status = statusFromRemaining(remaining);
    contagem = countdownLabel(remaining);
  }

  return (
    <div className={`atendimento-row status-${status}${a.sem_consultor ? " sem-consultor" : ""}`}>
      {showIndex ? (
        <p className="atd-label">
          Atendimento {index + 1}
          <span>ID {a.atendimento_id}</span>
        </p>
      ) : (
        <p className="atd-label">
          <span>ID {a.atendimento_id}</span>
        </p>
      )}

      <div className="meta-grid">
        <div>
          <span className="meta-label">Porte</span>
          <span className="meta-value">{a.porte}</span>
        </div>
        <div>
          <span className="meta-label">Data de execução</span>
          <span className="meta-value">
            {iniciada ? formatDateLabel(a.data_execucao) : "Não informada"}
          </span>
        </div>
        <div>
          <span className="meta-label">Data final prevista</span>
          <span className="meta-value">{podeCalcular ? formatDateLabel(due) : "—"}</span>
        </div>
        {a.status ? (
          <div>
            <span className="meta-label">Status</span>
            <span className="meta-value">{a.status}</span>
          </div>
        ) : null}
        {a.produto_nacional ? (
          <div>
            <span className="meta-label">Projeto</span>
            <span className="meta-value">{a.produto_nacional}</span>
          </div>
        ) : null}
        {groupNames && groupNames.length > 0 ? (
          <div>
            <span className="meta-label">
              {groupNames.length === 1 ? "Grupo" : "Grupos"}
            </span>
            <span className="meta-value">{groupNames.join(" · ")}</span>
          </div>
        ) : null}
        {a.titulo ? (
          <div>
            <span className="meta-label">Título</span>
            <span className="meta-value">{a.titulo}</span>
          </div>
        ) : null}
      </div>

      <div className="prazo-row">
        {podeCalcular && contagem ? (
          <>
            <span className={`countdown ${statusClass(status)}`}>{contagem}</span>
            <span className={`badge ${statusClass(status)}`} aria-label="Situação do prazo">
              {status === "ok" ? "No prazo" : status === "warn" ? "Atenção" : "Atrasado"}
            </span>
          </>
        ) : iniciada ? (
          <span className="badge badge-none">Porte não identificado</span>
        ) : (
          <span className="badge badge-none">Não iniciada</span>
        )}
        {a.sem_consultor ? (
          <span className="badge badge-none">Sem consultor identificado</span>
        ) : (
          <span className="badge badge-shared">Responsável estimado</span>
        )}
        {a.participantes && a.participantes.length > 0 ? (
          <span className="badge badge-none" title={a.participantes.map((p) => p.nome).join(", ")}>
            +{a.participantes.length}{" "}
            {a.participantes.length === 1 ? "participante" : "participantes"}
          </span>
        ) : null}
      </div>
      {a.participantes && a.participantes.length > 0 ? (
        <p className="participantes-line">
          Também registraram horas: {a.participantes.map((p) => p.nome).join(", ")}
        </p>
      ) : null}
    </div>
  );
}

function MultiFilter<
  T extends {
    id: string;
    nome: string;
    atendimentos_count: number;
    grupos?: Array<{ id?: string; nome: string }>;
  },
>({
  label,
  items,
  selectedIds,
  onChange,
  disabled,
  emptySearchLabel,
  searchPlaceholder,
  showProjectGroupLabels = false,
}: {
  label: string;
  items: T[];
  selectedIds: string[];
  onChange: (ids: string[]) => void;
  disabled?: boolean;
  emptySearchLabel: string;
  searchPlaceholder: string;
  /** Quando true, exibe Projeto e Grupo(s) como campos distintos. */
  showProjectGroupLabels?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const allSelected = items.length > 0 && selectedIds.length === items.length;
  const visibleItems = useMemo(
    () => filterProductsByQuery(items, search),
    [items, search]
  );

  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  useEffect(() => {
    if (open) {
      requestAnimationFrame(() => searchRef.current?.focus());
    }
  }, [open]);

  const valueLabel =
    selectedIds.length === 0
      ? `Nenhum selecionado`
      : selectedIds.length === items.length
        ? `Todos`
        : `${selectedIds.length} selecionado${selectedIds.length === 1 ? "" : "s"}`;

  function toggle(id: string) {
    if (selectedSet.has(id)) onChange(selectedIds.filter((x) => x !== id));
    else onChange([...selectedIds, id]);
  }

  return (
    <div className={`product-filter${open ? " open" : ""}`} ref={rootRef}>
      <button
        type="button"
        className="product-filter-trigger"
        disabled={disabled || items.length === 0}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="product-filter-label">{label}</span>
        <span className="product-filter-value">{valueLabel}</span>
      </button>
      {open ? (
        <div className="product-filter-panel" role="listbox" aria-multiselectable="true">
          <div className="product-filter-search">
            <input
              ref={searchRef}
              type="search"
              className="product-filter-search-input"
              placeholder={searchPlaceholder}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label={searchPlaceholder}
              autoComplete="off"
            />
          </div>
          <div className="product-filter-actions">
            <button
              type="button"
              className="linkish"
              onClick={() => onChange(items.map((p) => p.id))}
              disabled={allSelected}
            >
              Selecionar todos
            </button>
            <button
              type="button"
              className="linkish"
              onClick={() => onChange([])}
              disabled={selectedIds.length === 0}
            >
              Limpar
            </button>
          </div>
          <ul className="product-filter-list">
            {visibleItems.length === 0 ? (
              <li className="product-filter-empty">{emptySearchLabel}</li>
            ) : (
              visibleItems.map((p) => {
                const checked = selectedSet.has(p.id);
                const groupLabel = (p.grupos ?? []).map((g) => g.nome).join(" · ");
                return (
                  <li key={p.id}>
                    <label className={`product-option${checked ? " active" : ""}`}>
                      <input type="checkbox" checked={checked} onChange={() => toggle(p.id)} />
                      <span className="product-option-text">
                        {showProjectGroupLabels ? (
                          <>
                            <span className="product-option-kicker">Projeto</span>
                            <span className="product-option-name">{p.nome}</span>
                            {groupLabel ? (
                              <>
                                <span className="product-option-kicker">
                                  {(p.grupos?.length ?? 0) > 1 ? "Grupos" : "Grupo"}
                                </span>
                                <span className="product-option-groups">{groupLabel}</span>
                              </>
                            ) : (
                              <span className="product-option-groups">Sem grupo classificado</span>
                            )}
                          </>
                        ) : (
                          <span className="product-option-name">{p.nome}</span>
                        )}
                        <span className="product-option-count">
                          {p.atendimentos_count}{" "}
                          {p.atendimentos_count === 1 ? "atendimento" : "atendimentos"}
                        </span>
                      </span>
                    </label>
                  </li>
                );
              })
            )}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

export default function App() {
  const [screen, setScreen] = useState<Screen>("funcionarios");
  const [loaded, setLoaded] = useState(false);
  const [sgtConfigured, setSgtConfigured] = useState(false);
  const [sourceKind, setSourceKind] = useState<string | null>(null);
  const [syncedAt, setSyncedAt] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [funcionarios, setFuncionarios] = useState<Funcionario[]>([]);
  const [products, setProducts] = useState<Produto[]>([]);
  const [groups, setGroups] = useState<GrupoServico[]>([]);
  const [selectedProductIds, setSelectedProductIds] = useState<string[]>([]);
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);
  const [filtersReady, setFiltersReady] = useState(false);
  const [selectedFunc, setSelectedFunc] = useState<Funcionario | null>(null);
  const [empresas, setEmpresas] = useState<EmpresaCard[]>([]);
  const [todayIso, setTodayIso] = useState(() => todaySaoPauloIso());
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const selectionBootstrapped = useRef(false);

  useEffect(() => {
    let timer: number | undefined;
    const schedule = () => {
      setTodayIso(todaySaoPauloIso());
      timer = window.setTimeout(schedule, msUntilNextSaoPauloMidnight());
    };
    timer = window.setTimeout(schedule, msUntilNextSaoPauloMidnight());
    return () => {
      if (timer) window.clearTimeout(timer);
    };
  }, []);

  const loadFilters = useCallback(async (preferDefaults = false) => {
    const [prodData, groupData] = await Promise.all([fetchProdutos(), fetchGrupos()]);
    setProducts(prodData.items);
    setGroups(groupData.items);
    setFiltersReady(true);

    if (!selectionBootstrapped.current || preferDefaults) {
      const productInitial =
        prodData.default_selected_ids.length > 0
          ? prodData.default_selected_ids
          : prodData.items.map((p) => p.id);
      const groupInitial =
        groupData.default_selected_ids.length > 0
          ? groupData.default_selected_ids
          : groupData.items.map((g) => g.id);
      setSelectedProductIds(productInitial);
      setSelectedGroupIds(groupInitial);
      selectionBootstrapped.current = true;
      return { prodData, groupData, productInitial, groupInitial };
    }

    setSelectedProductIds((prev) => {
      const known = new Set(prodData.items.map((p) => p.id));
      const kept = prev.filter((id) => known.has(id));
      if (kept.length > 0) return kept;
      return prodData.default_selected_ids.length > 0
        ? prodData.default_selected_ids
        : prodData.items.map((p) => p.id);
    });
    setSelectedGroupIds((prev) => {
      const known = new Set(groupData.items.map((g) => g.id));
      const kept = prev.filter((id) => known.has(id));
      if (kept.length > 0) return kept;
      return groupData.default_selected_ids.length > 0
        ? groupData.default_selected_ids
        : groupData.items.map((g) => g.id);
    });
    return { prodData, groupData, productInitial: null, groupInitial: null };
  }, []);

  const refreshFuncionarios = useCallback(
    async (q?: string, productIds?: string[] | null, groupIds?: string[] | null) => {
      setBusy(true);
      setError(null);
      try {
        // Args explícitos sempre vencem; senão usa a seleção atual do navegador.
        const pIds = productIds !== undefined ? productIds : selectedProductIds;
        const gIds = groupIds !== undefined ? groupIds : selectedGroupIds;
        const data = await fetchFuncionarios(q, pIds, gIds);
        setLoaded(data.loaded);
        setSourceKind(data.source_kind ?? null);
        setSyncedAt(data.synced_at ?? null);
        setFuncionarios(data.items);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Falha ao carregar funcionários.");
      } finally {
        setBusy(false);
      }
    },
    [selectedProductIds, selectedGroupIds]
  );

  const refreshStatus = useCallback(async () => {
    try {
      const st = await fetchStatus();
      setLoaded(st.loaded);
      setSgtConfigured(Boolean(st.sgt_configured));
      setSourceKind(st.source_kind ?? null);
      setSyncedAt(st.synced_at ?? null);
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    void (async () => {
      await refreshStatus();
      try {
        const boot = await loadFilters(true);
        if (boot.prodData.loaded) {
          await refreshFuncionarios(
            undefined,
            boot.productInitial ?? undefined,
            boot.groupInitial ?? undefined
          );
        }
      } catch {
        await refreshFuncionarios(undefined, undefined, undefined);
      }
    })();
    // bootstrap único
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!filtersReady || !loaded) return;
    const t = window.setTimeout(() => {
      void refreshFuncionarios(query.trim() || undefined, selectedProductIds, selectedGroupIds);
    }, 220);
    return () => window.clearTimeout(t);
  }, [query, selectedProductIds, selectedGroupIds, filtersReady, loaded, refreshFuncionarios]);

  useEffect(() => {
    if (screen !== "empresas" || !selectedFunc || !filtersReady) return;
    let cancelled = false;
    void (async () => {
      setBusy(true);
      try {
        const data = await fetchEmpresas(selectedFunc.id, selectedProductIds, selectedGroupIds);
        if (!cancelled) {
          setEmpresas(data.items);
          setTodayIso(todaySaoPauloIso());
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Falha ao carregar empresas.");
        }
      } finally {
        if (!cancelled) setBusy(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [screen, selectedFunc, selectedProductIds, selectedGroupIds, filtersReady]);

  async function onPickFile(file: File | undefined) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".xlsx")) {
      setError("Envie um arquivo no formato .xlsx.");
      if (fileRef.current) fileRef.current.value = "";
      return;
    }
    if (loaded) {
      const ok = window.confirm(
        "Já existem dados carregados. A nova importação substituirá todos os dados atuais. Continuar?"
      );
      if (!ok) {
        if (fileRef.current) fileRef.current.value = "";
        return;
      }
    }
    setImporting(true);
    setError(null);
    setMessage(null);
    try {
      const result = await importExcel(file);
      setMessage(result.message);
      setLoaded(true);
      setSourceKind(result.source_kind ?? "excel");
      setSyncedAt(null);
      setScreen("funcionarios");
      setSelectedFunc(null);
      setEmpresas([]);
      setQuery("");
      selectionBootstrapped.current = false;
      const boot = await loadFilters(true);
      await refreshFuncionarios(
        undefined,
        boot.productInitial ?? undefined,
        boot.groupInitial ?? undefined
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro na importação.");
    } finally {
      setImporting(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function onSyncSgt() {
    if (loaded) {
      const ok = window.confirm(
        "A sincronização com o SGT substituirá os dados atuais em memória. Continuar?"
      );
      if (!ok) return;
    }
    setSyncing(true);
    setError(null);
    setMessage(null);
    try {
      const accepted = await syncSgt();
      setMessage(accepted.message);
      const finalStatus = await waitForSgtSync((st) => {
        if (st.sync_progress) {
          setMessage(`Sincronizando SGT… ${st.sync_progress}`);
        }
      });
      setMessage("Sincronização SGT concluída. Os dados anteriores foram substituídos.");
      setLoaded(true);
      setSourceKind(finalStatus.source_kind ?? "sgt");
      setSyncedAt(finalStatus.synced_at ?? null);
      setSgtConfigured(Boolean(finalStatus.sgt_configured));
      setScreen("funcionarios");
      setSelectedFunc(null);
      setEmpresas([]);
      setQuery("");
      selectionBootstrapped.current = false;
      const boot = await loadFilters(true);
      await refreshFuncionarios(
        undefined,
        boot.productInitial ?? undefined,
        boot.groupInitial ?? undefined
      );
      await refreshStatus();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro na sincronização SGT.");
      await refreshStatus();
    } finally {
      setSyncing(false);
    }
  }

  async function openFuncionario(f: Funcionario) {
    setBusy(true);
    setError(null);
    setSelectedFunc(f);
    try {
      const data = await fetchEmpresas(f.id, selectedProductIds, selectedGroupIds);
      setEmpresas(data.items);
      setTodayIso(todaySaoPauloIso());
      setScreen("empresas");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Falha ao carregar empresas.");
    } finally {
      setBusy(false);
    }
  }

  function goBack() {
    setError(null);
    setScreen("funcionarios");
    setSelectedFunc(null);
    setEmpresas([]);
  }

  const syncedLabel = formatSyncedAt(syncedAt);
  const sourceLabel =
    sourceKind === "sgt" ? "SGT" : sourceKind === "excel" ? "Excel" : null;
  const productsById = useMemo(() => {
    const map = new Map<string, Produto>();
    for (const p of products) map.set(p.id, p);
    return map;
  }, [products]);
  const activeGroupNames = groups
    .filter((g) => selectedGroupIds.includes(g.id))
    .map((g) => g.nome);
  const activeProductNames = products
    .filter((p) => selectedProductIds.includes(p.id))
    .map((p) => p.nome);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-block">
          <p className="brand">GESTOR B+P</p>
          {loaded && sourceLabel ? (
            <p className="source-meta">
              Fonte: {sourceLabel}
              {syncedLabel ? ` · Atualizado em ${syncedLabel}` : null}
            </p>
          ) : null}
        </div>
        <div className="import-block">
          <input
            ref={fileRef}
            type="file"
            accept=".xlsx"
            className="file-input"
            onChange={(e) => void onPickFile(e.target.files?.[0])}
          />
          <div className="action-row">
            <button
              type="button"
              className="btn-import"
              disabled={importing || syncing}
              onClick={() => fileRef.current?.click()}
            >
              {importing ? "Importando…" : "Importar planilha Excel"}
            </button>
            <button
              type="button"
              className="btn-sync"
              disabled={syncing || importing || !sgtConfigured}
              title={
                sgtConfigured
                  ? "Sincronizar atendimentos e consultores a partir do SGT"
                  : "Integração SGT não configurada no servidor"
              }
              onClick={() => void onSyncSgt()}
            >
              {syncing ? "Sincronizando SGT…" : "Sincronizar SGT"}
            </button>
          </div>
        </div>
      </header>

      <main className="main">
        <div className="screen-head">
          {screen === "empresas" ? (
            <button type="button" className="btn-back" onClick={goBack}>
              Voltar aos funcionários
            </button>
          ) : null}
          <div className="screen-titles">
            {screen === "funcionarios" ? (
              <>
                <h1>Responsáveis estimados</h1>
                <p className="context-note">
                  Lista principal por responsável estimado (último lançamento de horas). Outros
                  colaboradores que registraram horas aparecem nos atendimentos. Os grupos de
                  serviços são o filtro principal; projetos/produtos com atendimentos refinam
                  por interseção e exibem o grupo correspondente.
                </p>
              </>
            ) : null}
            {screen === "empresas" && selectedFunc ? (
              <p className="context">
                {selectedFunc.nome}
                {selectedFunc.sem_consultor ? (
                  <span className="context-note"> · sem vínculo por produção apropriada</span>
                ) : (
                  <span className="context-note"> · responsável estimado</span>
                )}
              </p>
            ) : null}
          </div>
        </div>

        {message ? <div className="banner ok">{message}</div> : null}
        {error ? <div className="banner err">{error}</div> : null}
        {busy && !importing && !syncing ? <div className="banner info">Carregando…</div> : null}

        {loaded && groups.length > 0 ? (
          <div className="filter-bar">
            <div className="filter-controls">
              <MultiFilter
                label="Grupos"
                items={groups}
                selectedIds={selectedGroupIds}
                onChange={setSelectedGroupIds}
                disabled={importing || syncing}
                emptySearchLabel="Nenhum grupo encontrado para esta pesquisa."
                searchPlaceholder="Pesquisar grupo de serviço..."
              />
              {products.length > 0 ? (
                <MultiFilter
                  label="Projetos"
                  items={products}
                  selectedIds={selectedProductIds}
                  onChange={setSelectedProductIds}
                  disabled={importing || syncing}
                  emptySearchLabel="Nenhum projeto encontrado para esta pesquisa."
                  searchPlaceholder="Pesquisar projeto ou grupo..."
                  showProjectGroupLabels
                />
              ) : null}
            </div>
            <p className="filter-summary" aria-live="polite">
              {selectedGroupIds.length === 0
                ? "Nenhum grupo selecionado — nenhum atendimento será exibido."
                : selectedProductIds.length === 0
                  ? "Nenhum produto selecionado — nenhum atendimento será exibido."
                  : [
                      selectedGroupIds.length === groups.length
                        ? "Grupos: todos."
                        : `Grupos: ${activeGroupNames.join(" · ")}.`,
                      selectedProductIds.length === products.length
                        ? "Projetos: todos (complementar)."
                        : `Projetos: ${activeProductNames.join(" · ")} (interseção).`,
                    ].join(" ")}
            </p>
          </div>
        ) : null}

        {screen === "funcionarios" ? (
          <section className="panel plain">
            {!loaded ? (
              <div className="empty">
                <p>Não há dados carregados na memória da API.</p>
                <p>
                  Sincronize com o SGT ou importe um arquivo Excel (.xlsx) para consultar os
                  funcionários e empresas em execução.
                </p>
                <p className="empty-note">
                  Após reinícios do servidor, é necessário sincronizar ou importar novamente.
                </p>
              </div>
            ) : (
              <>
                <div className="toolbar">
                  <input
                    className="search"
                    type="search"
                    placeholder="Pesquisar por nome"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    aria-label="Pesquisar funcionário"
                  />
                  <p className="count">
                    {funcionarios.length} {funcionarios.length === 1 ? "funcionário" : "funcionários"}
                  </p>
                </div>
                {funcionarios.length === 0 ? (
                  <div className="empty">
                    <p>
                      {selectedGroupIds.length === 0
                        ? "Selecione ao menos um grupo de serviço para ver responsáveis."
                        : selectedProductIds.length === 0
                          ? "Selecione ao menos um produto para ver responsáveis."
                          : "Nenhum funcionário encontrado com atendimentos Aceito/Em execução nos filtros selecionados."}
                    </p>
                  </div>
                ) : (
                  <div className="card-grid employees">
                    {funcionarios.map((f) => (
                      <button
                        key={f.id}
                        type="button"
                        className={`person-card${f.sem_consultor ? " person-unassigned" : ""}`}
                        onClick={() => void openFuncionario(f)}
                      >
                        <span className="person-name">{f.nome}</span>
                        <span
                          className="person-empresas"
                          aria-label={`${f.empresas_count} ${f.empresas_count === 1 ? "empresa" : "empresas"}`}
                        >
                          <span className="person-empresas-count">{f.empresas_count}</span>
                          <span className="person-empresas-label">
                            {f.empresas_count === 1 ? "empresa" : "empresas"}
                          </span>
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </>
            )}
          </section>
        ) : null}

        {screen === "empresas" ? (
          <section className="panel plain">
            {empresas.length === 0 ? (
              <div className="empty">
                <p>
                  {selectedGroupIds.length === 0
                    ? "Selecione ao menos um grupo de serviço para ver empresas e atendimentos."
                    : selectedProductIds.length === 0
                      ? "Selecione ao menos um produto para ver empresas e atendimentos."
                      : "Este funcionário não possui empresas com atendimento Aceito/Em execução nos filtros selecionados."}
                </p>
              </div>
            ) : (
              <div className="card-grid companies">
                {empresas.map((e) => (
                  <article key={e.company_key} className="company-card">
                    <header className="company-head">
                      <h2>{e.nome}</h2>
                      {e.shared ? (
                        <span className="badge badge-shared">Com participantes adicionais</span>
                      ) : null}
                    </header>
                    {e.cnpj ? (
                      <p className="company-cnpj">CNPJ {formatCnpj(e.cnpj)}</p>
                    ) : null}
                    {e.porte && e.porte !== "Não informado" ? (
                      <p className="company-porte">Porte: {e.porte}</p>
                    ) : null}
                    {e.atendimentos.map((a, idx) => (
                      <AttendanceBlock
                        key={a.atendimento_id}
                        a={a}
                        showIndex={e.atendimentos.length > 1}
                        index={idx}
                        todayIso={todayIso}
                        groupNames={
                          a.produto_id
                            ? productsById.get(a.produto_id)?.grupos?.map((g) => g.nome)
                            : undefined
                        }
                      />
                    ))}
                  </article>
                ))}
              </div>
            )}
          </section>
        ) : null}
      </main>
    </div>
  );
}
