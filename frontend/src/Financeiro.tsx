import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fetchFinanceiro, type FinDistItem, type FinSeriePonto, type FinanceiroResp, type IndFiltro } from "./api";
import { todaySaoPauloIso } from "./countdown";

const COLOR = { bar: "#0b5f7a", grid: "#dbe5eb", axis: "#5b6b77" };
const AXIS_TICK = { fontSize: 11, fill: COLOR.axis };
const CURSOR = { fill: "rgba(11, 95, 122, 0.06)" };
const MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
/** Situações cujo valor estimado corresponde a atendimentos contratados e ainda não concluídos. */
const EM_EXECUCAO = /^aceito/i;
const RANK_LIMIT = 10;

type Preset = "12m" | "ano" | "ano_anterior" | "tudo" | "custom";

const PRESETS: Array<{ id: Preset; label: string }> = [
  { id: "12m", label: "Últimos 12 meses" },
  { id: "ano", label: "Ano atual" },
  { id: "ano_anterior", label: "Ano anterior" },
  { id: "tudo", label: "Todo o histórico" },
  { id: "custom", label: "Personalizado" },
];

function presetRange(preset: Preset, today: string): { inicio: string | null; fim: string | null } {
  const year = Number(today.slice(0, 4));
  switch (preset) {
    case "12m": {
      const month = Number(today.slice(5, 7));
      const startYear = month === 12 ? year : year - 1;
      const startMonth = month === 12 ? 1 : month + 1;
      return { inicio: `${startYear}-${String(startMonth).padStart(2, "0")}-01`, fim: today };
    }
    case "ano":
      return { inicio: `${year}-01-01`, fim: today };
    case "ano_anterior":
      return { inicio: `${year - 1}-01-01`, fim: `${year - 1}-12-31` };
    default:
      return { inicio: null, fim: null };
  }
}

const BRL = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL", maximumFractionDigits: 0 });
const BRL_CENTAVOS = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

function fmtBrl(value: number | null | undefined, centavos = false): string {
  if (value == null || Number.isNaN(value)) return "—";
  return (centavos ? BRL_CENTAVOS : BRL).format(value);
}

/** Rótulo de eixo em reais, sem o símbolo (indicado na nota do painel). */
function fmtEixo(value: number): string {
  const abs = Math.abs(value);
  const num = (v: number) => v.toLocaleString("pt-BR", { maximumFractionDigits: 1 });
  if (abs >= 1_000_000) return `${num(value / 1_000_000)} mi`;
  if (abs >= 1_000) return `${num(value / 1_000)} mil`;
  return num(value);
}

function fmtInt(value: number): string {
  return value.toLocaleString("pt-BR");
}

function plural(n: number, singular: string, pluralForm: string): string {
  return `${fmtInt(n)} ${n === 1 ? singular : pluralForm}`;
}

function fmtPct(part: number, total: number): string {
  if (total <= 0) return "—";
  return `${((part / total) * 100).toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;
}

function fmtMes(mes: string): string {
  const [y, m] = mes.split("-");
  return `${MESES[Number(m) - 1]}/${y.slice(2)}`;
}

function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}/${m}/${y}`;
}

/** Marcas de eixo regulares (1, 2, 2,5 ou 5 × 10ⁿ) com no máximo `maxIntervals` intervalos. */
function axisScale(max: number, maxIntervals = 4): { domain: [number, number]; ticks: number[] } {
  const top = max > 0 ? max : 1;
  let mag = 10 ** Math.floor(Math.log10(top / maxIntervals));
  for (let guard = 0; guard < 12; guard += 1) {
    for (const f of [1, 2, 2.5, 5]) {
      const step = f * mag;
      const n = Math.ceil(top / step - 1e-9);
      if (n <= maxIntervals) {
        const ticks = Array.from({ length: n + 1 }, (_, i) => Number((i * step).toFixed(6)));
        return { domain: [0, ticks[ticks.length - 1]], ticks };
      }
    }
    mag *= 10;
  }
  return { domain: [0, top], ticks: [0, top] };
}

type Ponto = { chave: string; rotulo: string; valor: number; registros: number };

/** Mais de 36 meses: soma por ano (mesma fonte, apenas outra granularidade). */
function agruparSerie(serie: FinSeriePonto[]): { pontos: Ponto[]; granularidade: "mês" | "ano" } {
  if (serie.length <= 36) {
    return {
      pontos: serie.map((p) => ({ chave: p.mes, rotulo: fmtMes(p.mes), valor: p.valor, registros: p.registros })),
      granularidade: "mês",
    };
  }
  const anos = new Map<string, Ponto>();
  for (const p of serie) {
    const ano = p.mes.slice(0, 4);
    const atual = anos.get(ano) ?? { chave: ano, rotulo: ano, valor: 0, registros: 0 };
    atual.valor += p.valor;
    atual.registros += p.registros;
    anos.set(ano, atual);
  }
  return { pontos: [...anos.values()], granularidade: "ano" };
}

function useNarrow(query = "(max-width: 767px)"): boolean {
  const [narrow, setNarrow] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const mq = window.matchMedia(query);
    const onChange = () => setNarrow(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [query]);
  return narrow;
}

function Kpi({ label, value, detail }: { label: string; value: string; detail?: ReactNode }) {
  return (
    <div className="ind-kpi">
      <span className="ind-kpi-label">{label}</span>
      <strong className="ind-kpi-value">{value}</strong>
      {detail ? <span className="ind-kpi-detail">{detail}</span> : null}
    </div>
  );
}

function Panel({ title, note, actions, children }: { title: string; note?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="ind-panel">
      <header className="ind-panel-head">
        <div>
          <h2>{title}</h2>
          {note ? <p className="ind-note">{note}</p> : null}
        </div>
        {actions}
      </header>
      {children}
    </section>
  );
}

function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: Array<[T, string]>; onChange: (v: T) => void; label: string }) {
  return (
    <div className="ind-segmented small" role="tablist" aria-label={label}>
      {options.map(([id, text]) => (
        <button key={id} type="button" role="tab" aria-selected={value === id} className={value === id ? "active" : ""} onClick={() => onChange(id)}>
          {text}
        </button>
      ))}
    </div>
  );
}

/** Ranking em barras horizontais: rótulo completo, valor e participação no total exibido. */
function RankBars({ items, total }: { items: FinDistItem[]; total: number }) {
  const max = Math.max(0, ...items.map((i) => i.valor));
  return (
    <ol className="fin-rank">
      {items.map((item) => (
        <li key={item.id}>
          <div className="fin-rank-head">
            <span className="fin-rank-name" title={item.nome}>
              {item.nome}
            </span>
            <strong>{fmtBrl(item.valor)}</strong>
          </div>
          <div className="fin-rank-track" aria-hidden="true">
            <span style={{ width: `${max > 0 ? Math.max(1.5, (item.valor / max) * 100) : 0}%` }} />
          </div>
          <span className="fin-rank-meta">
            {fmtPct(item.valor, total)} · {plural(item.atendimentos, "atendimento", "atendimentos")}
          </span>
        </li>
      ))}
    </ol>
  );
}

function SerieChart({ serie }: { serie: FinSeriePonto[] }) {
  const narrow = useNarrow();
  const { pontos, granularidade } = agruparSerie(serie);
  const y = axisScale(Math.max(0, ...pontos.map((p) => p.valor)), narrow ? 3 : 4);
  return (
    <>
      <div className="ind-chart">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={pontos} margin={{ top: 12, right: 8, bottom: 0, left: 0 }} barCategoryGap="18%">
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke={COLOR.grid} />
            <XAxis dataKey="rotulo" tick={AXIS_TICK} minTickGap={narrow ? 6 : 10} tickLine={false} />
            <YAxis
              tick={AXIS_TICK}
              width={64}
              axisLine={false}
              tickLine={false}
              domain={y.domain}
              ticks={y.ticks}
              tickFormatter={fmtEixo}
            />
            <Tooltip
              cursor={CURSOR}
              content={({ active, payload }) => {
                const p = active ? (payload?.[0]?.payload as Ponto | undefined) : undefined;
                if (!p) return null;
                return (
                  <div className="ind-tip">
                    <strong className="ind-tip-title">{granularidade === "ano" ? p.rotulo : fmtMes(p.chave)}</strong>
                    <dl>
                      <div>
                        <dt>Receita registrada</dt>
                        <dd>{fmtBrl(p.valor, true)}</dd>
                      </div>
                      <div>
                        <dt>Registros</dt>
                        <dd>{fmtInt(p.registros)}</dd>
                      </div>
                    </dl>
                  </div>
                );
              }}
            />
            <Bar dataKey="valor" name="Receita registrada" fill={COLOR.bar} maxBarSize={36} radius={[3, 3, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </div>
      {granularidade === "ano" ? <p className="ind-note">Totais por ano (período superior a 36 meses).</p> : null}
    </>
  );
}

function fonteMensagem(estado: string | null | undefined): string | null {
  switch (estado) {
    case "ok":
      return null;
    case "parcial":
      return "Coleta parcial na última sincronização (tempo esgotado); os valores podem estar incompletos.";
    case "sem_permissao":
      return "A credencial de integração não tem acesso à receita/faturamento do SGT.";
    case "sem_escopo":
      return "Nenhum projeto dos CRs com receita/faturamento a consultar.";
    default:
      return "Receita/faturamento indisponível na última sincronização.";
  }
}

type FinanceiroProps = {
  groupIds: string[] | null;
  productIds: string[] | null;
  onSyncedAt?: (value: string | null) => void;
};

export default function Financeiro({ groupIds, productIds, onSyncedAt }: FinanceiroProps) {
  const [preset, setPreset] = useState<Preset>("12m");
  const [today] = useState(() => todaySaoPauloIso());
  const [custom, setCustom] = useState(() => presetRange("12m", todaySaoPauloIso()));
  const [nivel, setNivel] = useState<"grupos" | "projetos" | null>(null);
  const [data, setData] = useState<FinanceiroResp | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const range = preset === "custom" ? custom : presetRange(preset, today);
  const customInvalid = preset === "custom" && Boolean(range.inicio && range.fim && range.inicio > range.fim);
  const filtro: IndFiltro = useMemo(
    () => ({ groupIds, productIds, inicio: range.inicio, fim: range.fim }),
    [groupIds, productIds, range.inicio, range.fim]
  );

  useEffect(() => {
    if (customInvalid) return;
    const ctrl = new AbortController();
    const t = window.setTimeout(() => {
      setLoading(true);
      setError(null);
      fetchFinanceiro(filtro, { signal: ctrl.signal })
        .then((resp) => setData(resp))
        .catch((err: unknown) => {
          if (ctrl.signal.aborted) return;
          setError(err instanceof Error ? err.message : "Falha ao carregar os dados financeiros.");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false);
        });
    }, 250);
    return () => {
      ctrl.abort();
      window.clearTimeout(t);
    };
  }, [filtro, customInvalid]);

  useEffect(() => {
    if (data) onSyncedAt?.(data.atualizado_em ?? null);
  }, [data, onSyncedAt]);

  const receita = data?.receita ?? null;
  const valores = data?.valor_atendimentos ?? null;
  const fonteAviso = receita ? fonteMensagem(receita.fonte) : null;
  const receitaOk = Boolean(receita && (receita.fonte === "ok" || receita.fonte === "parcial"));
  const comReceita = Boolean(receitaOk && receita && receita.total > 0);
  const temEstimada = Boolean(valores && valores.com_estimada > 0);
  const execucao = useMemo(() => {
    const linhas = (valores?.por_status ?? []).filter((s) => EM_EXECUCAO.test(s.status));
    return {
      valor: linhas.reduce((s, l) => s + l.receita_estimada, 0),
      atendimentos: linhas.reduce((s, l) => s + l.atendimentos, 0),
    };
  }, [valores]);
  const nivelAtual = nivel ?? ((receita?.por_grupo.length ?? 0) <= 1 ? "projetos" : "grupos");
  const ranking = receita ? (nivelAtual === "grupos" ? receita.por_grupo : receita.por_projeto) : [];
  const diag = valores?.estimada_diagnostico;
  const semDados = Boolean(data?.disponivel && valores && valores.atendimentos === 0);

  return (
    <div className="ind-root">
      <div className="ind-toolbar">
        <div className="ind-period">
          <label className="ind-inline">
            Período{" "}
            <select value={preset} onChange={(e) => setPreset(e.target.value as Preset)}>
              {PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          {preset === "custom" ? (
            <>
              <input
                type="date"
                aria-label="Início do período"
                value={custom.inicio ?? ""}
                max={today}
                onChange={(e) => setCustom((c) => ({ ...c, inicio: e.target.value || null }))}
              />
              <input
                type="date"
                aria-label="Fim do período"
                value={custom.fim ?? ""}
                onChange={(e) => setCustom((c) => ({ ...c, fim: e.target.value || null }))}
              />
            </>
          ) : null}
        </div>
      </div>

      {data?.sync_running ? (
        <p className="ind-sync" aria-live="polite">
          <span className="ind-sync-run">Sincronização em andamento; os valores serão atualizados ao concluir.</span>
        </p>
      ) : null}
      {customInvalid ? <div className="banner err">A data inicial deve ser anterior ou igual à final.</div> : null}
      {error ? <div className="banner err">{error}</div> : null}
      {loading && !data ? <div className="banner info">Carregando dados financeiros…</div> : null}

      {data && !data.disponivel ? (
        <div className="empty">
          <p>Dados financeiros ainda não disponíveis.</p>
          <p>Os valores são exibidos após a próxima sincronização com o SGT.</p>
        </div>
      ) : null}

      {semDados ? <div className="empty">Nenhum atendimento no filtro selecionado.</div> : null}

      {data && data.disponivel && !semDados ? (
        <div className={loading ? "ind-body is-loading" : "ind-body"} aria-busy={loading}>
          {fonteAviso ? <div className="banner info">{fonteAviso}</div> : null}

          <div className="ind-kpis fin-kpis">
            {receitaOk && receita ? (
              <>
                <Kpi
                  label="Receita registrada no período"
                  value={fmtBrl(receita.total)}
                  detail={`${plural(receita.registros, "registro", "registros")} · ${plural(receita.atendimentos, "atendimento", "atendimentos")}`}
                />
                <Kpi
                  label="Empresas com receita no período"
                  value={fmtInt(receita.empresas)}
                  detail={receita.empresas > 0 ? `Média de ${fmtBrl(receita.total / receita.empresas)} por empresa` : undefined}
                />
              </>
            ) : null}
            {temEstimada && valores ? (
              <>
                <Kpi
                  label="Receita estimada dos aceites no período"
                  value={fmtBrl(valores.aceitos_no_periodo.receita_estimada)}
                  detail={plural(valores.aceitos_no_periodo.atendimentos, "atendimento aceito", "atendimentos aceitos")}
                />
                <Kpi
                  label="Receita estimada em execução"
                  value={fmtBrl(execucao.valor)}
                  detail={`${plural(execucao.atendimentos, "atendimento", "atendimentos")} · posição atual`}
                />
              </>
            ) : null}
          </div>

          {receitaOk && receita ? (
            <Panel title="Receita registrada por mês" note="Em reais, pela data do registro de receita/faturamento no SGT">
              {comReceita ? (
                <SerieChart serie={receita.serie} />
              ) : (
                <p className="ind-empty-inline">Sem receita registrada no período selecionado.</p>
              )}
            </Panel>
          ) : null}

          {comReceita || temEstimada ? (
            <div className="ind-grid-2">
              {comReceita && receita ? (
                <Panel
                  title={nivelAtual === "grupos" ? "Receita por CR" : "Receita por projeto"}
                  note={
                    nivelAtual === "grupos" && receita.por_grupo.length > 1
                      ? "CRs se sobrepõem (ex.: CPP abrange B+P e Construção); os valores não se somam."
                      : ranking.length > RANK_LIMIT
                        ? `${RANK_LIMIT} maiores de ${ranking.length}`
                        : undefined
                  }
                  actions={
                    receita.por_grupo.length > 1 ? (
                      <Segmented
                        label="Nível de análise"
                        value={nivelAtual}
                        options={[
                          ["grupos", "CRs"],
                          ["projetos", "Projetos"],
                        ]}
                        onChange={setNivel}
                      />
                    ) : undefined
                  }
                >
                  <RankBars items={ranking.slice(0, RANK_LIMIT)} total={receita.total} />
                </Panel>
              ) : null}
              {temEstimada && valores ? (
                <Panel title="Receita estimada por situação do atendimento" note="Posição atual, independente do período">
                  <div className="ind-table-wrap">
                    <table className="ind-table">
                      <thead>
                        <tr>
                          <th>Situação</th>
                          <th className="num">Atendimentos</th>
                          <th className="num">Receita estimada</th>
                        </tr>
                      </thead>
                      <tbody>
                        {valores.por_status.map((s) => (
                          <tr key={s.status}>
                            <td>{s.status}</td>
                            <td className="num">{fmtInt(s.atendimentos)}</td>
                            <td className="num">{fmtBrl(s.receita_estimada)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Panel>
              ) : null}
            </div>
          ) : null}

          {comReceita && receita ? (
            <div className="ind-grid-2">
              <Panel
                title="Empresas com maior receita"
                note={
                  receita.empresas_total > RANK_LIMIT
                    ? `${Math.min(RANK_LIMIT, receita.por_empresa.length)} maiores de ${fmtInt(receita.empresas_total)}`
                    : undefined
                }
              >
                <RankBars items={receita.por_empresa.slice(0, RANK_LIMIT)} total={receita.total} />
              </Panel>
              <Panel title="Atendimentos com maior receita no período">
                <ul className="fin-list">
                  {receita.maiores_atendimentos.map((a) => (
                    <li key={a.atendimento_id}>
                      <span className="ind-list-main">
                        <strong title={a.empresa ?? undefined}>{a.empresa ?? "Empresa não identificada"}</strong>
                        <span className="ind-muted">
                          Atendimento {a.atendimento_id} · {a.projeto ?? "Projeto não identificado"}
                        </span>
                        <span className="ind-muted">
                          {a.status ?? "Situação não informada"} · último registro em {fmtDate(a.ultima_data)}
                        </span>
                      </span>
                      <span className="fin-value">{fmtBrl(a.valor)}</span>
                    </li>
                  ))}
                </ul>
              </Panel>
            </div>
          ) : null}

          <details className="ind-notes">
            <summary>Fontes e definições</summary>
            <ul>
              <li>
                Receita registrada: lançamentos de receita/faturamento do SGT, pela data do lançamento, dos atendimentos dos CRs e projetos
                filtrados (todas as situações).
              </li>
              <li>
                Receita estimada: valor informado no próprio atendimento do SGT, na situação atual.
                {diag && diag.comparados > 0
                  ? ` Nos atendimentos já faturados deste filtro, coincide com a receita registrada em ${fmtPct(diag.igual_registrada, diag.comparados)} dos casos.`
                  : null}
              </li>
              <li>
                Recebimentos, valores pendentes de pagamento e valores de proposta ou contrato separados não são fornecidos pela API de
                integração do SGT e não são estimados.
              </li>
            </ul>
          </details>
        </div>
      ) : null}
    </div>
  );
}
