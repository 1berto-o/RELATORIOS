import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchEmpresas,
  fetchFuncionarios,
  fetchStatus,
  importExcel,
  syncSgt,
  waitForSgtSync,
  type AtendimentoPrazo,
  type EmpresaCard,
  type Funcionario,
} from "./api";
import {
  countdownLabel,
  daysRemaining,
  msUntilNextSaoPauloMidnight,
  statusFromRemaining,
  todaySaoPauloIso,
} from "./countdown";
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
}: {
  a: AtendimentoPrazo;
  showIndex: boolean;
  index: number;
  todayIso: string;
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
            <span className="meta-label">Produto</span>
            <span className="meta-value">{a.produto_nacional}</span>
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

export default function App() {
  const [screen, setScreen] = useState<Screen>("funcionarios");
  const [loaded, setLoaded] = useState(false);
  const [sgtConfigured, setSgtConfigured] = useState(false);
  const [sourceKind, setSourceKind] = useState<string | null>(null);
  const [syncedAt, setSyncedAt] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [funcionarios, setFuncionarios] = useState<Funcionario[]>([]);
  const [selectedFunc, setSelectedFunc] = useState<Funcionario | null>(null);
  const [empresas, setEmpresas] = useState<EmpresaCard[]>([]);
  const [todayIso, setTodayIso] = useState(() => todaySaoPauloIso());
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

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

  const refreshFuncionarios = useCallback(async (q?: string) => {
    setBusy(true);
    setError(null);
    try {
      const data = await fetchFuncionarios(q);
      setLoaded(data.loaded);
      setSourceKind(data.source_kind ?? null);
      setSyncedAt(data.synced_at ?? null);
      setFuncionarios(data.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Falha ao carregar funcionários.");
    } finally {
      setBusy(false);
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

  useEffect(() => {
    void refreshStatus();
    void refreshFuncionarios();
  }, [refreshFuncionarios, refreshStatus]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      void refreshFuncionarios(query.trim() || undefined);
    }, 220);
    return () => window.clearTimeout(t);
  }, [query, refreshFuncionarios]);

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
      await refreshFuncionarios();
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
      await refreshFuncionarios();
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
      const data = await fetchEmpresas(f.id);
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
                  colaboradores que registraram horas aparecem nos atendimentos.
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
                    <p>Nenhum funcionário encontrado com atendimentos Aceito/Em execução.</p>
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
                <p>Este funcionário não possui empresas com atendimento Aceito/Em execução.</p>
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
