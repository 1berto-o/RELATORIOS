import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchEmpresas,
  fetchFuncionarios,
  fetchStatus,
  importExcel,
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
    <div className={`atendimento-row status-${status}`}>
      {showIndex ? (
        <p className="atd-label">
          Atendimento {index + 1}
          <span>ID {a.atendimento_id}</span>
        </p>
      ) : null}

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
      </div>
    </div>
  );
}

export default function App() {
  const [screen, setScreen] = useState<Screen>("funcionarios");
  const [loaded, setLoaded] = useState(false);
  const [sourceName, setSourceName] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [funcionarios, setFuncionarios] = useState<Funcionario[]>([]);
  const [selectedFunc, setSelectedFunc] = useState<Funcionario | null>(null);
  const [empresas, setEmpresas] = useState<EmpresaCard[]>([]);
  const [todayIso, setTodayIso] = useState(() => todaySaoPauloIso());
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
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
      setSourceName(data.source_filename);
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
      setSourceName(st.source_filename);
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
        "Já existe uma planilha carregada. A nova importação substituirá todos os dados atuais. Continuar?"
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
      setSourceName(result.source_filename);
      setLoaded(true);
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

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-block">
          <p className="brand">GESTOR B+P</p>
          <p className="subtitle">Acompanhamento operacional de prazos</p>
        </div>
        <div className="import-block">
          <input
            ref={fileRef}
            type="file"
            accept=".xlsx"
            className="file-input"
            onChange={(e) => void onPickFile(e.target.files?.[0])}
          />
          <button
            type="button"
            className="btn-import"
            disabled={importing}
            onClick={() => fileRef.current?.click()}
          >
            {importing ? "Importando…" : "Importar planilha Excel"}
          </button>
          {sourceName ? (
            <p className="source-line">Planilha: {sourceName}</p>
          ) : (
            <p className="source-line muted">Nenhuma planilha carregada — importe o Excel para consultar.</p>
          )}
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
            <h1>{screen === "funcionarios" ? "Funcionários" : "Empresas em execução"}</h1>
            {screen === "empresas" && selectedFunc ? (
              <p className="context">{selectedFunc.nome}</p>
            ) : null}
          </div>
        </div>

        {message ? <div className="banner ok">{message}</div> : null}
        {error ? <div className="banner err">{error}</div> : null}
        {busy && !importing ? <div className="banner info">Carregando…</div> : null}

        {screen === "funcionarios" ? (
          <section className="panel plain">
            {!loaded ? (
              <div className="empty">
                <p>Não há planilha carregada na memória da API.</p>
                <p>Importe o arquivo Excel (.xlsx) para consultar os funcionários e empresas em execução.</p>
                <p className="empty-note">
                  Após reinícios do servidor, a planilha precisa ser importada novamente.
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
                        className="person-card"
                        onClick={() => void openFuncionario(f)}
                      >
                        <span className="person-name">{f.nome}</span>
                        <span className="person-action">Ver empresas em execução</span>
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
                    </header>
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
