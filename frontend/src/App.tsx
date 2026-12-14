import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchConsultantCards,
  fetchEmpresas,
  fetchFuncionarios,
  fetchFuncionariosCatalogo,
  fetchGrupos,
  fetchProdutos,
  fetchStatus,
  importExcel,
  syncSgt,
  waitForSgtSync,
  type AtendimentoPrazo,
  type ConsultantCard,
  type ConsultantCardsSummary,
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
import { sortCompaniesByIrregularity } from "./irregularity";
import {
  filterEmpresasByQuery,
  filterProductsByQuery,
  foldSearchText,
  textMatchesQuery,
} from "./productSearch";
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

function formatHorasApropriadas(value: number | null): string {
  if (value == null) return "—";
  return value.toLocaleString("pt-BR", { maximumFractionDigits: 2, minimumFractionDigits: 0 });
}

function horasStatusLabel(status: string, sourceKind: string | null): string {
  if (status === "calculated") return "Produção apropriada (SGT)";
  if (status === "partial") return "Parcial — alguns lançamentos sem quantidade";
  if (status === "no_launches") return "Sem lançamentos de produção no escopo";
  if (sourceKind === "excel") return "Indisponível na importação Excel";
  return "Indisponível";
}

function statusClass(status: string): string {
  if (status === "ok") return "badge-ok";
  if (status === "warn") return "badge-warn";
  if (status === "late") return "badge-late";
  return "badge-none";
}

function hoursSituacaoClass(situacao: string | undefined): string {
  if (situacao === "excedido") return "hours-excedido";
  if (situacao === "proximo" || situacao === "na_meta") return "hours-proximo";
  if (situacao === "dentro") return "hours-dentro";
  if (situacao === "porte_pendente") return "hours-pendente";
  return "hours-muted";
}

function formatHoursValue(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(2).replace(/\.?0+$/, "");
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
  const horas = a.horas;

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
        ) : a.nao_classificado ? (
          <div>
            <span className="meta-label">Grupo</span>
            <span className="meta-value">Não classificado nos 9 grupos oficiais</span>
          </div>
        ) : null}
        {a.responsavel_estimado_nome ? (
          <div>
            <span className="meta-label">Responsável estimado</span>
            <span className="meta-value">{a.responsavel_estimado_nome}</span>
          </div>
        ) : null}
        {a.titulo ? (
          <div>
            <span className="meta-label">Título</span>
            <span className="meta-value">{a.titulo}</span>
          </div>
        ) : null}
      </div>

      {horas ? (
        <div className={`atendimento-hours ${hoursSituacaoClass(horas.situacao)}`}>
          <div className="hours-grid">
            <div>
              <span className="meta-label">Meta (atendimento)</span>
              <span className="meta-value">
                {horas.horas_previstas != null
                  ? `${formatHoursValue(horas.horas_previstas)} h`
                  : "Pendente"}
              </span>
            </div>
            <div>
              <span className="meta-label">Consumidas</span>
              <span className="meta-value">
                {horas.horas_consumidas != null
                  ? `${formatHoursValue(horas.horas_consumidas)} h`
                  : "—"}
              </span>
            </div>
            <div>
              <span className="meta-label">Restantes</span>
              <span className="meta-value">
                {horas.horas_restantes != null
                  ? `${formatHoursValue(horas.horas_restantes)} h`
                  : "—"}
              </span>
            </div>
            <div>
              <span className="meta-label">Consumo</span>
              <span className="meta-value">
                {horas.percentual_consumido != null
                  ? `${formatHoursValue(horas.percentual_consumido)}%`
                  : "—"}
              </span>
            </div>
          </div>
          <p className="hours-situacao" role="status">
            {horas.situacao_label}
          </p>
        </div>
      ) : null}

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

function EmployeeFilter({
  employees,
  selectedId,
  onChange,
  disabled,
}: {
  employees: Funcionario[];
  selectedId: string | null;
  onChange: (employee: Funcionario | null) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const visible = useMemo(
    () => employees.filter((e) => textMatchesQuery(e.nome, search)),
    [employees, search]
  );
  const selected = employees.find((e) => e.id === selectedId) ?? null;
  const duplicateNames = useMemo(() => {
    const counts = new Map<string, number>();
    for (const e of employees) {
      const key = foldSearchText(e.nome);
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    return counts;
  }, [employees]);

  useEffect(() => {
    function onDocClick(ev: MouseEvent) {
      if (!rootRef.current?.contains(ev.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  useEffect(() => {
    if (open) requestAnimationFrame(() => searchRef.current?.focus());
  }, [open]);

  return (
    <div className={`product-filter${open ? " open" : ""}`} ref={rootRef}>
      <button
        type="button"
        className="product-filter-trigger"
        disabled={disabled || employees.length === 0}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="product-filter-label">Funcionário / Consultor</span>
        <span className="product-filter-value">{selected ? selected.nome : "Todos"}</span>
      </button>
      {open ? (
        <div className="product-filter-panel" role="listbox">
          <div className="product-filter-search">
            <input
              ref={searchRef}
              type="search"
              className="product-filter-search-input"
              placeholder="Pesquisar funcionário ou consultor..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label="Pesquisar funcionário ou consultor"
              autoComplete="off"
            />
          </div>
          <div className="product-filter-actions">
            <button
              type="button"
              className="linkish"
              onClick={() => {
                onChange(null);
                setOpen(false);
              }}
              disabled={!selectedId}
            >
              Todos
            </button>
            <button
              type="button"
              className="linkish"
              onClick={() => {
                onChange(null);
                setSearch("");
                setOpen(false);
              }}
              disabled={!selectedId}
            >
              Limpar
            </button>
          </div>
          <ul className="product-filter-list">
            <li>
              <button
                type="button"
                className={`product-option employee-option${!selectedId ? " active" : ""}`}
                onClick={() => {
                  onChange(null);
                  setOpen(false);
                }}
              >
                <span className="product-option-name">Todos</span>
              </button>
            </li>
            {visible.length === 0 ? (
              <li className="product-filter-empty">Nenhum funcionário encontrado para esta pesquisa.</li>
            ) : (
              visible.map((e) => {
                const ambiguous = (duplicateNames.get(foldSearchText(e.nome)) ?? 0) > 1;
                return (
                  <li key={e.id}>
                    <button
                      type="button"
                      className={`product-option employee-option${selectedId === e.id ? " active" : ""}`}
                      onClick={() => {
                        onChange(e);
                        setOpen(false);
                      }}
                    >
                      <span className="product-option-text">
                        <span className="product-option-name">{e.nome}</span>
                        {ambiguous ? (
                          <span className="product-option-count">Identificador interno distinto</span>
                        ) : null}
                      </span>
                    </button>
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
  const [consultantCards, setConsultantCards] = useState<ConsultantCard[]>([]);
  const [cardsSummary, setCardsSummary] = useState<ConsultantCardsSummary | null>(null);
  const [viewSegmentProductId, setViewSegmentProductId] = useState<string | null>(null);
  const [employeeCatalog, setEmployeeCatalog] = useState<Funcionario[]>([]);
  const [selectedEmployeeId, setSelectedEmployeeId] = useState<string | null>(null);
  const [products, setProducts] = useState<Produto[]>([]);
  const [groups, setGroups] = useState<GrupoServico[]>([]);
  const [selectedProductIds, setSelectedProductIds] = useState<string[]>([]);
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);
  const [defaultGroupIds, setDefaultGroupIds] = useState<string[]>([]);
  const [filtersReady, setFiltersReady] = useState(false);
  const [filterUiKey, setFilterUiKey] = useState(0);
  const [selectedFunc, setSelectedFunc] = useState<Funcionario | null>(null);
  const [empresas, setEmpresas] = useState<EmpresaCard[]>([]);
  const [todayIso, setTodayIso] = useState(() => todaySaoPauloIso());
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [unclassifiedCount, setUnclassifiedCount] = useState(0);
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

  /** IDs de projeto com atendimento nos grupos — nunca expande para o catálogo inteiro. */
  const productsForGroups = useCallback((groupIds: string[], groupCatalog: GrupoServico[]) => {
    const selected = new Set(groupIds);
    const fromGroups = new Set<string>();
    for (const g of groupCatalog) {
      if (!selected.has(g.id)) continue;
      for (const p of g.produtos ?? []) fromGroups.add(p.id);
    }
    return [...fromGroups];
  }, []);

  const loadFilters = useCallback(async (preferDefaults = false) => {
    const groupData = await fetchGrupos();
    setGroups(groupData.items);
    setUnclassifiedCount(groupData.atendimentos_nao_classificados ?? 0);

    const catalogDefaults =
      groupData.default_selected_ids.length > 0
        ? groupData.default_selected_ids
        : groupData.items.map((g) => g.id);
    setDefaultGroupIds(catalogDefaults);

    const resetSelection = !selectionBootstrapped.current || preferDefaults;
    const scopeGroups = resetSelection
      ? catalogDefaults
      : selectedGroupIds.filter((id) => groupData.items.some((g) => g.id === id));
    const resolvedGroups = scopeGroups.length > 0 ? scopeGroups : catalogDefaults;

    // Contagens no mesmo escopo elegível da listagem (união dos grupos).
    const prodData = await fetchProdutos(resolvedGroups);
    setProducts(prodData.items);
    setFiltersReady(true);

    const productInitial = productsForGroups(resolvedGroups, groupData.items);
    if (resetSelection) {
      setSelectedGroupIds(resolvedGroups);
      setSelectedProductIds(productInitial);
      selectionBootstrapped.current = true;
    } else {
      setSelectedGroupIds(resolvedGroups);
      setSelectedProductIds((prev) => {
        const allowed = new Set(productInitial);
        const kept = prev.filter((id) => allowed.has(id));
        return kept.length > 0 ? kept : productInitial;
      });
    }
    return {
      prodData,
      groupData,
      productInitial,
      groupInitial: resolvedGroups,
    };
  }, [productsForGroups, selectedGroupIds]);

  const refreshFuncionarios = useCallback(
    async (q?: string, productIds?: string[] | null, groupIds?: string[] | null) => {
      setBusy(true);
      setError(null);
      try {
        // Args explícitos sempre vencem; senão usa só IDs coerentes com o escopo.
        const gIds = groupIds !== undefined ? groupIds : selectedGroupIds;
        const rawProducts = productIds !== undefined ? productIds : selectedProductIds;
        const allowed =
          productIds !== undefined
            ? null
            : new Set(productsForGroups(gIds ?? selectedGroupIds, groups));
        const pIds =
          allowed == null
            ? rawProducts
            : (rawProducts ?? []).filter((id) => allowed.has(id));
        // Envia q ao backend (empresa/atendimento). Se a API antiga não achar
        // por acento, faz fallback: lista no escopo + fold local no nome.
        const needle = foldSearchText(q ?? "");
        let cardsLoaded = false;
        try {
          let cardData = await fetchConsultantCards(q, pIds, gIds);
          if (needle && cardData.items.length === 0) {
            cardData = await fetchConsultantCards(undefined, pIds, gIds);
            cardData = {
              ...cardData,
              items: cardData.items.filter((c) => textMatchesQuery(c.employee_nome, needle)),
            };
          }
          setConsultantCards(cardData.items);
          setCardsSummary(cardData.summary);
          setLoaded(cardData.loaded);
          setSourceKind(cardData.source_kind ?? null);
          setSyncedAt(cardData.synced_at ?? null);
          const byEmployee = new Map<string, Funcionario>();
          for (const card of cardData.items) {
            const prev = byEmployee.get(card.employee_id);
            const empresas = (prev?.empresas_count ?? 0) + card.empresas_count;
            byEmployee.set(card.employee_id, {
              id: card.employee_id,
              nome: card.employee_nome,
              empresas_count: empresas,
              sem_consultor: card.sem_consultor,
            });
          }
          setFuncionarios([...byEmployee.values()]);
          cardsLoaded = true;
        } catch {
          /* fallback abaixo */
        }
        if (!cardsLoaded) {
          let data = await fetchFuncionarios(q, pIds, gIds);
          let items = data.items;
          if (needle && items.length === 0) {
            data = await fetchFuncionarios(undefined, pIds, gIds);
            items = data.items.filter((e) => textMatchesQuery(e.nome, needle));
          }
          setLoaded(data.loaded);
          setSourceKind(data.source_kind ?? null);
          setSyncedAt(data.synced_at ?? null);
          setFuncionarios(items);
          setConsultantCards(
            items.map((f) => ({
              card_id: f.id,
              employee_id: f.id,
              employee_nome: f.nome,
              sem_consultor: f.sem_consultor,
              segment_type: "projeto",
              segment_id: null,
              segment_label: "Visão geral",
              segment_index: null,
              segment_total: null,
              atendimentos_count: 0,
              empresas_count: f.empresas_count,
              horas_apropriadas: null,
              horas_status: "unavailable",
              carga_diaria: null,
            }))
          );
          setCardsSummary(null);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Falha ao carregar funcionários.");
      } finally {
        setBusy(false);
      }
    },
    [selectedProductIds, selectedGroupIds, groups, productsForGroups]
  );

  const refreshCatalog = useCallback(async () => {
    try {
      let data: { items: Funcionario[] };
      try {
        data = await fetchFuncionariosCatalogo();
      } catch {
        // API anterior não expõe /catalogo; a listagem sem grupo/projeto é o mesmo conjunto.
        data = await fetchFuncionarios();
      }
      setEmployeeCatalog(data.items);
      setSelectedEmployeeId((current) => {
        if (current && !data.items.some((e) => e.id === current)) return null;
        return current;
      });
    } catch {
      /* catálogo é auxiliar; a listagem segue pelos filtros */
    }
  }, []);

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

  const selectedGroupIdSet = useMemo(() => new Set(selectedGroupIds), [selectedGroupIds]);
  const selectedProductIdSet = useMemo(() => new Set(selectedProductIds), [selectedProductIds]);
  const activeGroups = useMemo(
    () => groups.filter((g) => selectedGroupIdSet.has(g.id)),
    [groups, selectedGroupIdSet]
  );
  /**
   * `products` vem de /produtos?grupo=… com contagens do escopo elegível.
   * Fallback: une chips dos grupos ativos se o catálogo escopado ainda não chegou.
   */
  const productsInScope = useMemo(() => {
    if (products.length > 0) return products;
    const byId = new Map<string, Produto>();
    for (const g of activeGroups) {
      for (const p of g.produtos ?? []) {
        byId.set(p.id, {
          id: p.id,
          nome: p.nome,
          atendimentos_count: p.atendimentos_count,
          multi_grupo: p.multi_grupo,
          grupos: (p.grupo_ids ?? [])
            .map((gid) => {
              const gg = groups.find((x) => x.id === gid);
              return gg ? { id: gg.id, nome: gg.nome } : null;
            })
            .filter((x): x is { id: string; nome: string } => Boolean(x)),
        });
      }
    }
    return [...byId.values()];
  }, [products, activeGroups, groups]);
  const scopedProductIds = useMemo(
    () => selectedProductIds.filter((id) => productsInScope.some((p) => p.id === id)),
    [selectedProductIds, productsInScope]
  );
  const incompatibleProjectSelection =
    selectedProductIds.length > 0 &&
    scopedProductIds.length === 0 &&
    productsInScope.length > 0;
  /** Sem grupo explícito, o consultor escolhido vê a base elegível inteira. */
  const employeeViewScope = useMemo(() => {
    if (selectedEmployeeId && selectedGroupIds.length === 0) {
      return { productIds: null as string[] | null, groupIds: null as string[] | null };
    }
    return { productIds: scopedProductIds, groupIds: selectedGroupIds };
  }, [selectedEmployeeId, selectedGroupIds, scopedProductIds]);

  useEffect(() => {
    void (async () => {
      await refreshStatus();
      try {
        const boot = await loadFilters(true);
        if (boot.prodData.loaded) {
          await refreshCatalog();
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
    if (incompatibleProjectSelection) {
      // Repara seleção inválida (projeto fora dos grupos) em vez de listar vazio com contagem positiva.
      setSelectedProductIds(productsInScope.map((p) => p.id));
      return;
    }
    const t = window.setTimeout(() => {
      const unrestricted = Boolean(selectedEmployeeId) && selectedGroupIds.length === 0;
      void refreshFuncionarios(
        query.trim() || undefined,
        unrestricted ? null : scopedProductIds,
        unrestricted ? null : selectedGroupIds
      );
    }, 220);
    return () => window.clearTimeout(t);
  }, [
    query,
    scopedProductIds,
    selectedGroupIds,
    selectedEmployeeId,
    filtersReady,
    loaded,
    refreshFuncionarios,
    incompatibleProjectSelection,
    productsInScope,
  ]);

  useEffect(() => {
    if (screen !== "empresas" || !selectedFunc || !filtersReady) return;
    let cancelled = false;
    const t = window.setTimeout(() => {
      void (async () => {
        setBusy(true);
        try {
          const q = query.trim() || undefined;
          let productScope = employeeViewScope.productIds;
          if (viewSegmentProductId) {
            if (productScope == null) productScope = [viewSegmentProductId];
            else if (productScope.includes(viewSegmentProductId)) {
              productScope = [viewSegmentProductId];
            }
          }
          const data = await fetchEmpresas(
            selectedFunc.id,
            productScope,
            employeeViewScope.groupIds,
            q
          );
          let items = q ? filterEmpresasByQuery(data.items, q) : data.items;
          if (viewSegmentProductId) {
            items = items
              .map((company) => ({
                ...company,
                atendimentos: company.atendimentos.filter(
                  (a) => a.produto_id === viewSegmentProductId
                ),
              }))
              .filter((c) => c.atendimentos.length > 0);
          }
          if (!cancelled) {
            const today = todaySaoPauloIso();
            setEmpresas(sortCompaniesByIrregularity(items, today));
            setTodayIso(today);
          }
        } catch (err) {
          if (!cancelled) {
            setError(err instanceof Error ? err.message : "Falha ao carregar empresas.");
          }
        } finally {
          if (!cancelled) setBusy(false);
        }
      })();
    }, 220);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [screen, selectedFunc, employeeViewScope, filtersReady, query, viewSegmentProductId]);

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
      await refreshCatalog();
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
      await refreshCatalog();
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

  async function openFuncionario(f: Funcionario, segmentProductId?: string | null) {
    setBusy(true);
    setError(null);
    setSelectedEmployeeId(f.id);
    setSelectedFunc(f);
    const sliceProduct = segmentProductId ?? null;
    setViewSegmentProductId(sliceProduct);
    try {
      const q = query.trim() || undefined;
      const unrestricted = selectedGroupIds.length === 0;
      let productScope = unrestricted ? null : scopedProductIds;
      if (sliceProduct) {
        if (productScope == null) productScope = [sliceProduct];
        else if (productScope.includes(sliceProduct)) productScope = [sliceProduct];
      }
      const data = await fetchEmpresas(
        f.id,
        productScope,
        unrestricted ? null : selectedGroupIds,
        q
      );
      let items = q ? filterEmpresasByQuery(data.items, q) : data.items;
      if (sliceProduct) {
        items = items
          .map((company) => ({
            ...company,
            atendimentos: company.atendimentos.filter((a) => a.produto_id === sliceProduct),
          }))
          .filter((c) => c.atendimentos.length > 0);
      }
      const today = todaySaoPauloIso();
      setEmpresas(sortCompaniesByIrregularity(items, today));
      setTodayIso(today);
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
    setSelectedEmployeeId(null);
    setQuery("");
    setEmpresas([]);
    setViewSegmentProductId(null);
  }

  function clearEmployeeFilter() {
    setSelectedEmployeeId(null);
    setSelectedFunc(null);
    setEmpresas([]);
    setScreen("funcionarios");
  }

  async function onSelectEmployee(employee: Funcionario | null) {
    if (!employee) {
      clearEmployeeFilter();
      return;
    }
    await openFuncionario(employee);
  }

  function clearNameQuery() {
    setQuery("");
  }

  async function clearAllFilters() {
    // Restaura padrão local — sem sync SGT e sem limpar dados em memória.
    setError(null);
    setMessage(
      "Filtros restaurados ao padrão (grupos, projetos e consultor). Pesquisa limpa."
    );
    setQuery("");
    setSelectedEmployeeId(null);
    setScreen("funcionarios");
    setSelectedFunc(null);
    setEmpresas([]);
    setFilterUiKey((k) => k + 1);
    selectionBootstrapped.current = false;
    try {
      const boot = await loadFilters(true);
      await refreshFuncionarios(
        undefined,
        boot.productInitial ?? undefined,
        boot.groupInitial ?? undefined
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Falha ao restaurar filtros padrão.");
    }
  }

  const syncedLabel = formatSyncedAt(syncedAt);
  const sourceLabel =
    sourceKind === "sgt" ? "SGT" : sourceKind === "excel" ? "Excel" : null;
  const selectedEmployee =
    employeeCatalog.find((e) => e.id === selectedEmployeeId) ??
    funcionarios.find((e) => e.id === selectedEmployeeId) ??
    null;
  const listedCards = selectedEmployeeId
    ? consultantCards.filter((c) => c.employee_id === selectedEmployeeId)
    : consultantCards;
  const employeeMissingInScope = Boolean(selectedEmployeeId) && listedCards.length === 0;

  const selectedAttendanceEstimate = useMemo(
    () =>
      productsInScope
        .filter((p) => scopedProductIds.includes(p.id))
        .reduce((sum, p) => sum + (p.atendimentos_count || 0), 0),
    [productsInScope, scopedProductIds]
  );

  async function onGroupsChange(ids: string[]) {
    setSelectedGroupIds(ids);
    // Recarrega projetos com contagens do mesmo conjunto elegível da listagem.
    try {
      const prodData = await fetchProdutos(ids);
      setProducts(prodData.items);
      const nextProducts =
        prodData.items.length > 0
          ? prodData.items.map((p) => p.id)
          : productsForGroups(ids, groups);
      setSelectedProductIds(nextProducts);
    } catch {
      setSelectedProductIds(productsForGroups(ids, groups));
    }
  }

  function onProjectsChange(ids: string[]) {
    // MultiFilter opera só no escopo visível — substitui a seleção de projetos.
    setSelectedProductIds(ids);
  }

  /** Clique no chip isola o projeto (alinha contagem do chip à listagem). */
  function selectProjectChip(productId: string) {
    setSelectedProductIds([productId]);
  }

  const defaultProductIds = useMemo(
    () => productsForGroups(defaultGroupIds, groups),
    [defaultGroupIds, groups, productsForGroups]
  );
  const filtersAtDefault = useMemo(() => {
    if (defaultGroupIds.length === 0) return !query.trim();
    const groupsMatch =
      selectedGroupIds.length === defaultGroupIds.length &&
      defaultGroupIds.every((id) => selectedGroupIdSet.has(id));
    const productsMatch =
      scopedProductIds.length === defaultProductIds.length &&
      defaultProductIds.every((id) => selectedProductIdSet.has(id));
    return (
      groupsMatch &&
      productsMatch &&
      !query.trim() &&
      !selectedEmployeeId &&
      screen === "funcionarios"
    );
  }, [
    defaultGroupIds,
    defaultProductIds,
    selectedGroupIds,
    selectedGroupIdSet,
    scopedProductIds,
    selectedProductIdSet,
    query,
    selectedEmployeeId,
    screen,
  ]);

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
            {screen === "funcionarios" ? <h1>Consultores</h1> : null}
            {screen === "empresas" && selectedFunc ? (
              <p className="context">
                {selectedFunc.nome}
                {viewSegmentProductId ? (
                  <span className="context-note">
                    {" "}
                    ·{" "}
                    {productsInScope.find((p) => p.id === viewSegmentProductId)?.nome ??
                      "Projeto selecionado"}
                  </span>
                ) : null}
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
                key={`groups-${filterUiKey}`}
                label="Grupos"
                items={groups}
                selectedIds={selectedGroupIds}
                onChange={onGroupsChange}
                disabled={importing || syncing}
                emptySearchLabel="Nenhum grupo encontrado para esta pesquisa."
                searchPlaceholder="Pesquisar grupo de serviço..."
              />
              {productsInScope.length > 0 ? (
                <MultiFilter
                  key={`projects-${filterUiKey}`}
                  label="Projetos"
                  items={productsInScope}
                  selectedIds={scopedProductIds}
                  onChange={onProjectsChange}
                  disabled={importing || syncing}
                  emptySearchLabel="Nenhum projeto encontrado para esta pesquisa."
                  searchPlaceholder="Pesquisar projeto ou grupo..."
                  showProjectGroupLabels
                />
              ) : null}
              <EmployeeFilter
                key={`employee-${filterUiKey}`}
                employees={employeeCatalog}
                selectedId={selectedEmployeeId}
                onChange={(employee) => void onSelectEmployee(employee)}
                disabled={importing || syncing || !loaded}
              />
            </div>
            <div className="name-search-row">
              <input
                className="search name-search-input"
                type="search"
                placeholder="Pesquisar responsável, empresa ou atendimento..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                aria-label="Pesquisar por nome de responsável, empresa ou atendimento"
                disabled={importing || syncing}
              />
              <button
                type="button"
                className="btn-clear-search"
                onClick={clearNameQuery}
                disabled={!query.trim() || importing || syncing}
                title="Limpa apenas o texto da pesquisa"
              >
                Limpar pesquisa
              </button>
              <button
                type="button"
                className="btn-clear-filters"
                onClick={() => void clearAllFilters()}
                disabled={filtersAtDefault || importing || syncing}
                title="Restaura grupos e projetos padrão e limpa a pesquisa"
              >
                Limpar filtros
              </button>
            </div>
            <div className="manager-strip" aria-live="polite">
              <span>
                {activeGroups.length} {activeGroups.length === 1 ? "grupo" : "grupos"}
              </span>
              <span>
                {productsInScope.length}{" "}
                {productsInScope.length === 1 ? "projeto no escopo" : "projetos no escopo"}
              </span>
              <span>
                {selectedAttendanceEstimate}{" "}
                {selectedAttendanceEstimate === 1
                  ? "atendimento no filtro"
                  : "atendimentos no filtro"}
              </span>
              {unclassifiedCount > 0 ? (
                <span className="manager-strip-warn">
                  {unclassifiedCount} sem classificação nos 9 grupos
                </span>
              ) : (
                <span>0 sem classificação</span>
              )}
              {cardsSummary?.horas_apropriadas_total != null ? (
                <span className="manager-strip-hours">
                  {formatHorasApropriadas(cardsSummary.horas_apropriadas_total)} h no escopo
                  {cardsSummary.horas_status === "partial" ? " · parcial" : ""}
                </span>
              ) : (
                <span className="manager-strip-muted">
                  {horasStatusLabel(cardsSummary?.horas_status ?? "unavailable", sourceKind)}
                </span>
              )}
            </div>
            {activeGroups.length > 0 ? (
              <div className="group-project-map">
                {activeGroups.map((g) => (
                  <div key={g.id} className="group-project-block">
                    <div className="group-project-head">
                      <strong>{g.nome}</strong>
                      <span>
                        {g.atendimentos_count}{" "}
                        {g.atendimentos_count === 1 ? "atendimento" : "atendimentos"}
                        {g.papel === "guarda_chuva" ? " · guarda-chuva" : ""}
                        {g.parent_id ? " · sob CPP" : ""}
                      </span>
                    </div>
                    {(g.produtos ?? []).length === 0 ? (
                      <p className="group-project-empty">
                        Sem projetos com atendimento elegível neste grupo.
                      </p>
                    ) : (
                      <div className="project-chip-row">
                        {(g.produtos ?? []).map((p) => {
                          const active = selectedProductIdSet.has(p.id);
                          return (
                            <button
                              key={`${g.id}-${p.id}`}
                              type="button"
                              className={`project-chip${active ? " active" : ""}${
                                p.multi_grupo ? " multi" : ""
                              }`}
                              disabled={importing || syncing}
                              title={
                                p.multi_grupo
                                  ? "Projeto associado a mais de um grupo oficial"
                                  : undefined
                              }
                              onClick={() => selectProjectChip(p.id)}
                            >
                              <span className="project-chip-name">{p.nome}</span>
                              <span className="project-chip-count">{p.atendimentos_count}</span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : null}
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
                  <p className="count">
                    {listedCards.length}{" "}
                    {listedCards.length === 1 ? "card" : "cards"}
                    {query.trim() ? " · filtrados pela pesquisa" : ""}
                    {selectedEmployee ? ` · ${selectedEmployee.nome}` : ""}
                    {cardsSummary ? ` · ${cardsSummary.pessoas} consultores` : ""}
                  </p>
                </div>
                {listedCards.length === 0 ? (
                  <div className="empty">
                    <p>
                      {employeeMissingInScope
                        ? query.trim()
                          ? `Nenhum atendimento de ${selectedEmployee?.nome ?? "o funcionário selecionado"} corresponde à pesquisa no escopo atual. A seleção do consultor foi mantida.`
                          : `${selectedEmployee?.nome ?? "O funcionário selecionado"} não possui atendimentos Aceito/Em execução nos grupos e projetos atuais. A seleção foi mantida.`
                        : selectedGroupIds.length === 0
                        ? "Selecione ao menos um grupo de serviço para ver responsáveis, ou escolha um funcionário no filtro."
                        : scopedProductIds.length === 0
                          ? "Selecione ao menos um projeto do escopo dos grupos para ver responsáveis."
                          : incompatibleProjectSelection
                            ? "Os projetos selecionados não são compatíveis com os grupos atuais."
                            : query.trim()
                              ? "Nenhum responsável, empresa ou atendimento corresponde à pesquisa nos filtros atuais."
                              : "Nenhum funcionário encontrado com atendimentos Aceito/Em execução nos filtros selecionados."}
                    </p>
                  </div>
                ) : (
                  <div className="card-grid consultants">
                    {listedCards.map((card) => {
                      const hoursLabel =
                        card.horas_status === "calculated" || card.horas_status === "partial"
                          ? `${formatHorasApropriadas(card.horas_apropriadas)} h${
                              card.horas_status === "partial" ? " · parcial" : ""
                            }`
                          : null;
                      const showDaily =
                        card.carga_diaria &&
                        (card.carga_diaria.situacao === "atencao" ||
                          card.carga_diaria.situacao === "excesso");
                      const multiSegment = Boolean(
                        card.segment_total && card.segment_total > 1
                      );
                      return (
                        <button
                          key={card.card_id}
                          type="button"
                          className={`consultant-card${card.sem_consultor ? " consultant-unassigned" : ""}`}
                          onClick={() =>
                            void openFuncionario(
                              {
                                id: card.employee_id,
                                nome: card.employee_nome,
                                empresas_count: card.empresas_count,
                                sem_consultor: card.sem_consultor,
                              },
                              card.segment_id
                            )
                          }
                        >
                          <div className="consultant-card-top">
                            <span
                              className={`consultant-name${
                                card.nome_alerta === "vermelho"
                                  ? " name-alerta-vermelho"
                                  : card.nome_alerta === "amarelo"
                                    ? " name-alerta-amarelo"
                                    : ""
                              }`}
                            >
                              {card.employee_nome}
                            </span>
                            {multiSegment ? (
                              <span className="consultant-segment-hint">
                                Recorte {card.segment_index}/{card.segment_total}
                              </span>
                            ) : null}
                            {multiSegment ? (
                              <span className="consultant-project">{card.segment_label}</span>
                            ) : null}
                          </div>
                          <div className="consultant-metrics">
                            <span className="consultant-metric">
                              <strong>{card.atendimentos_count}</strong>
                              <span>
                                {card.atendimentos_count === 1 ? "atendimento" : "atendimentos"}
                              </span>
                            </span>
                            {hoursLabel ? (
                              <span
                                className="consultant-metric consultant-metric-hours"
                                title="Horas apropriadas no recorte (não é meta do atendimento)"
                              >
                                <strong>{hoursLabel}</strong>
                              </span>
                            ) : (
                              <span className="consultant-metric consultant-metric-muted">
                                {horasStatusLabel(card.horas_status, sourceKind)}
                              </span>
                            )}
                          </div>
                          {showDaily ? (
                            <p
                              className={`consultant-daily consultant-daily-${card.carga_diaria!.situacao}`}
                              role="status"
                            >
                              {card.carga_diaria!.label}
                            </p>
                          ) : null}
                        </button>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </section>
        ) : null}

        {screen === "empresas" ? (
          <section className="panel plain">
            <div className="toolbar">
              <p className="count">
                {empresas.length} {empresas.length === 1 ? "empresa" : "empresas"}
                {query.trim() ? " · filtradas pela pesquisa" : ""}
              </p>
            </div>
            {empresas.length === 0 ? (
              <div className="empty">
                <p>
                  {selectedEmployeeId && selectedGroupIds.length > 0 && scopedProductIds.length === 0
                    ? "Nenhum projeto selecionado. O consultor permanece selecionado, mas não há atendimentos nesse escopo."
                    : selectedEmployeeId && query.trim()
                      ? "Nenhuma empresa ou atendimento deste consultor corresponde à pesquisa. A seleção foi mantida."
                      : selectedEmployeeId && empresas.length === 0
                        ? "Este consultor não possui atendimentos Aceito/Em execução no escopo atual de grupos e projetos. A seleção foi mantida."
                        : selectedGroupIds.length === 0
                    ? "Selecione ao menos um grupo de serviço para ver empresas e atendimentos."
                    : scopedProductIds.length === 0
                      ? "Selecione ao menos um projeto do escopo dos grupos para ver empresas e atendimentos."
                      : query.trim()
                        ? "Nenhuma empresa ou atendimento corresponde à pesquisa nos filtros atuais."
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
                          a.grupos && a.grupos.length > 0
                            ? a.grupos.map((g) => g.nome)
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
