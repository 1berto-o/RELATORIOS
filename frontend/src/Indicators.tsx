import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  fetchIndicadores,
  fetchIndicadoresFuncionario,
  fetchStatus,
  type IndAgg,
  type IndAtendimento,
  type IndEvolucao,
  type IndEvolucaoPonto,
  type IndFiltro,
  type IndFuncionario,
  type IndFuncionarioDetalhe,
  type IndicadoresResp,
  type IndMeta,
  type IndPrazo,
  type StatusResp,
} from "./api";
import { todaySaoPauloIso } from "./countdown";

const COLOR = {
  hours: "#0b5f7a",
  part: "#8fbdd0",
  ok: "#2f8a5b",
  warn: "#c9a227",
  late: "#b04040",
  neutral: "#b7c4cd",
  line: "#14212b",
  grid: "#dbe5eb",
  axis: "#5b6b77",
};

const AXIS_TICK = { fontSize: 11, fill: COLOR.axis };
const CURSOR = { fill: "rgba(11, 95, 122, 0.06)" };

type Tab = "geral" | "setores" | "funcionarios";
type Preset = "30d" | "90d" | "12m" | "ano" | "tudo" | "custom";

const PRESETS: Array<{ id: Preset; label: string }> = [
  { id: "30d", label: "Últimos 30 dias" },
  { id: "90d", label: "Últimos 90 dias" },
  { id: "12m", label: "Últimos 12 meses" },
  { id: "ano", label: "Ano atual" },
  { id: "tudo", label: "Todo o histórico" },
  { id: "custom", label: "Personalizado" },
];

const GRANULARIDADE: Record<string, string> = { dia: "por dia", semana: "por semana", mes: "por mês" };
const UNIDADE: Record<string, string> = { dia: "dia", semana: "semana", mes: "mês" };
const ULTIMO_COMPLETO: Record<string, string> = {
  dia: "Último dia completo",
  semana: "Última semana completa",
  mes: "Último mês completo",
};

function shiftIso(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function presetRange(preset: Preset, today: string): { inicio: string | null; fim: string | null } {
  switch (preset) {
    case "30d":
      return { inicio: shiftIso(today, -29), fim: today };
    case "90d":
      return { inicio: shiftIso(today, -89), fim: today };
    case "12m":
      return { inicio: shiftIso(today, -364), fim: today };
    case "ano":
      return { inicio: `${today.slice(0, 4)}-01-01`, fim: today };
    default:
      return { inicio: null, fim: null };
  }
}

function fmtNum(value: number | null | undefined, digits = 1): string {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString("pt-BR", { maximumFractionDigits: digits });
}

function fmtHoras(value: number | null | undefined): string {
  return value == null ? "Indisponível" : `${fmtNum(value)} h`;
}

function fmtPct(value: number | null | undefined): string {
  return value == null ? "—" : `${fmtNum(value)}%`;
}

function fmtAxis(value: number): string {
  return Math.abs(value) >= 1000 ? `${fmtNum(value / 1000, 1)} mil` : fmtNum(value, 0);
}

function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}/${m}/${y}`;
}

function fmtDateTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString("pt-BR", {
    timeZone: "America/Sao_Paulo",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function fmtWeekday(iso: string): string {
  return new Date(`${iso.slice(0, 10)}T12:00:00Z`).toLocaleDateString("pt-BR", { weekday: "long", timeZone: "UTC" });
}

function periodTitle(gran: IndEvolucao["granularidade"], iso: string): string {
  if (gran === "semana") return `Semana iniciada em ${fmtDate(iso)}`;
  if (gran === "mes") {
    const label = new Date(`${iso.slice(0, 10)}T12:00:00Z`).toLocaleDateString("pt-BR", { month: "long", year: "numeric", timeZone: "UTC" });
    return label.charAt(0).toUpperCase() + label.slice(1);
  }
  return `${fmtDate(iso)} · ${fmtWeekday(iso)}`;
}

const PARTICULAS = new Set(["DE", "DA", "DO", "DAS", "DOS", "E"]);

/** Nome de pessoa em uma linha: abrevia nomes do meio antes de truncar. */
function shortPerson(nome: string, max = 22): string {
  const clean = nome.trim().replace(/\s+/g, " ");
  if (clean.length <= max) return clean;
  const parts = clean.split(" ");
  if (parts.length > 2) {
    const first = parts[0];
    const last = parts[parts.length - 1];
    const middle = parts
      .slice(1, -1)
      .filter((p) => !PARTICULAS.has(p.toUpperCase()))
      .map((p) => `${p.charAt(0)}.`);
    for (const option of [[first, ...middle, last].join(" "), `${first} ${last}`, `${first} ${last.charAt(0)}.`]) {
      if (option.length <= max) return option;
    }
  }
  return `${clean.slice(0, max - 1)}…`;
}

/** Marcas de eixo regulares (passos 1, 2, 2,5 ou 5 × 10ⁿ) com no máximo `maxIntervals` intervalos. */
function niceTicks(max: number, maxIntervals = 5, integer = true): number[] {
  const top = max > 0 ? max : 1;
  let mag = 10 ** Math.floor(Math.log10(top / maxIntervals));
  for (let guard = 0; guard < 12; guard += 1) {
    for (const f of [1, 2, 2.5, 5]) {
      const step = f * mag;
      if (integer && !Number.isInteger(step)) continue;
      const n = Math.ceil(top / step - 1e-9);
      if (n <= maxIntervals) return Array.from({ length: n + 1 }, (_, i) => Number((i * step).toFixed(6)));
    }
    mag *= 10;
  }
  return [0, top];
}

function axisScale(max: number, maxIntervals = 5): { domain: [number, number]; ticks: number[] } {
  const ticks = niceTicks(max, maxIntervals);
  return { domain: [0, ticks[ticks.length - 1]], ticks };
}

/** Quebra por palavras em até `maxLines` linhas; o excedente vira reticências. */
function wrapLabel(text: string, perLine: number, maxLines = 2): string[] {
  const lines: string[] = [];
  let current = "";
  for (const word of text.trim().split(/\s+/)) {
    const next = current ? `${current} ${word}` : word;
    if (next.length <= perLine) {
      current = next;
      continue;
    }
    if (current) lines.push(current);
    current = word;
  }
  if (current) lines.push(current);
  const kept = lines.slice(0, maxLines).map((l) => (l.length > perLine ? `${l.slice(0, perLine - 1)}…` : l));
  if (lines.length > maxLines) {
    const last = kept[maxLines - 1];
    kept[maxLines - 1] = last.length >= perLine ? `${last.slice(0, perLine - 1)}…` : `${last}…`;
  }
  return kept;
}

function CategoryTick({
  x,
  y,
  payload,
  perLine,
}: {
  x?: number | string;
  y?: number | string;
  payload?: { value?: unknown };
  perLine: number;
}) {
  const full = String(payload?.value ?? "");
  const lines = wrapLabel(full, perLine);
  return (
    <g transform={`translate(${Number(x ?? 0)},${Number(y ?? 0)})`}>
      <title>{full}</title>
      <text x={-6} y={0} textAnchor="end" fontSize={AXIS_TICK.fontSize} fill={AXIS_TICK.fill}>
        {lines.map((line, i) => (
          <tspan key={`${i}-${line}`} x={-6} dy={i === 0 ? `${0.35 - (lines.length - 1) * 0.55}em` : "1.1em"}>
            {line}
          </tspan>
        ))}
      </text>
    </g>
  );
}

function plural(n: number, singular: string, pluralForm: string): string {
  return `${fmtNum(n, 0)} ${n === 1 ? singular : pluralForm}`;
}

function pctOf(part: number, total: number): string {
  return total > 0 ? fmtPct((part / total) * 100) : "—";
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

function TipBox({ title, rows, foot }: { title: ReactNode; rows: Array<[string, ReactNode, string?]>; foot?: ReactNode }) {
  return (
    <div className="ind-tip">
      <strong className="ind-tip-title">{title}</strong>
      <dl>
        {rows.map(([label, value, color]) => (
          <div key={label}>
            <dt>
              {color ? <i style={{ background: color }} /> : null}
              {label}
            </dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {foot ? <p className="ind-tip-foot">{foot}</p> : null}
    </div>
  );
}

function Kpi({ label, value, detail, tone }: { label: string; value: string; detail?: ReactNode; tone?: "ok" | "warn" | "late" }) {
  return (
    <div className={`ind-kpi${tone ? ` tone-${tone}` : ""}`}>
      <span className="ind-kpi-label">{label}</span>
      <strong className="ind-kpi-value">{value}</strong>
      {detail ? <span className="ind-kpi-detail">{detail}</span> : null}
    </div>
  );
}

type Segment = { key: string; label: string; value: number; color: string };

function DistBar({ segments, compact = false }: { segments: Segment[]; compact?: boolean }) {
  const total = segments.reduce((s, x) => s + x.value, 0);
  if (total === 0) return <span className="ind-muted">Sem dados</span>;
  return (
    <div className={`ind-dist${compact ? " compact" : ""}`}>
      <div className="ind-dist-bar" role="img" aria-label={segments.map((s) => `${s.label}: ${s.value}`).join(", ")}>
        {segments
          .filter((s) => s.value > 0)
          .map((s) => {
            const share = s.value / total;
            return (
              <span
                key={s.key}
                style={{ width: `${share * 100}%`, background: s.color }}
                title={`${s.label}: ${s.value} (${pctOf(s.value, total)})`}
              >
                {!compact && share >= 0.08 ? s.value : null}
              </span>
            );
          })}
      </div>
      {!compact ? (
        <ul className="ind-legend">
          {segments.map((s) => (
            <li key={s.key} className={s.value === 0 ? "is-zero" : undefined}>
              <i style={{ background: s.color }} />
              <span>{s.label}</span>
              <strong>{s.value}</strong>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function prazoSegments(p: IndPrazo): Segment[] {
  return [
    { key: "ok", label: "No prazo", value: p.no_prazo, color: COLOR.ok },
    { key: "warn", label: "Próximo do vencimento (0–4 dias)", value: p.proximo, color: COLOR.warn },
    { key: "late", label: "Atrasado", value: p.atrasado, color: COLOR.late },
    { key: "none", label: "Sem prazo calculável", value: p.sem_data + p.porte_pendente, color: COLOR.neutral },
  ];
}

function metaSegments(m: IndMeta): Segment[] {
  return [
    { key: "ok", label: "Dentro da meta", value: m.dentro + m.na_meta, color: COLOR.ok },
    { key: "warn", label: "Próximo do limite (≥ 85%)", value: m.proximo, color: COLOR.warn },
    { key: "late", label: "Excedeu a meta", value: m.excedido, color: COLOR.late },
    {
      key: "none",
      label: "Sem apropriação / porte pendente",
      value: m.sem_apropriacao + m.porte_pendente + m.indisponivel,
      color: COLOR.neutral,
    },
  ];
}

function Panel({ title, note, children, actions }: { title: string; note?: ReactNode; children: ReactNode; actions?: ReactNode }) {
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

function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
  small = false,
}: {
  value: T;
  options: Array<[T, string]>;
  onChange: (value: T) => void;
  label: string;
  small?: boolean;
}) {
  return (
    <div className={`ind-segmented${small ? " small" : ""}`} role="tablist" aria-label={label}>
      {options.map(([id, text]) => (
        <button key={id} type="button" role="tab" aria-selected={value === id} className={value === id ? "active" : ""} onClick={() => onChange(id)}>
          {text}
        </button>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------- evolução

type Trend = {
  media: number | null;
  pico: IndEvolucaoPonto | null;
  ultimo: IndEvolucaoPonto | null;
  variacao: number | null;
};

function trendStats(serie: IndEvolucaoPonto[]): Trend {
  const complete = serie.filter((p) => !p.parcial);
  const media = complete.length >= 3 ? complete.reduce((s, p) => s + p.horas, 0) / complete.length : null;
  const pico = serie.reduce<IndEvolucaoPonto | null>((best, p) => (p.horas > (best?.horas ?? 0) ? p : best), null);
  const ultimo = complete.length >= 2 ? complete[complete.length - 1] : null;
  const anterior = complete.length >= 2 ? complete[complete.length - 2] : null;
  const variacao = ultimo && anterior && anterior.horas > 0 ? ((ultimo.horas - anterior.horas) / anterior.horas) * 100 : null;
  return { media, pico, ultimo, variacao };
}

function EvolutionChart({
  evolucao,
  hoursAvailable,
  split = false,
  syncId,
}: {
  evolucao: IndEvolucao;
  hoursAvailable: boolean;
  split?: boolean;
  syncId: string;
}) {
  if (!hoursAvailable) return <p className="ind-muted">Horas apropriadas indisponíveis nesta fonte de dados.</p>;
  const serie = evolucao.serie;
  const total = serie.reduce((s, p) => s + p.horas, 0);
  if (serie.length === 0 || total === 0) return <p className="ind-empty-inline">Sem apropriações no período selecionado.</p>;
  const unidade = UNIDADE[evolucao.granularidade ?? ""] ?? "período";
  const trend = trendStats(serie);
  const partial = serie.filter((p) => p.parcial).map((p) => p.rotulo);
  const fewPoints = serie.length < 3;
  const yHoras = axisScale(Math.max(...serie.map((p) => p.horas)));
  const yAtend = axisScale(Math.max(...serie.map((p) => p.atendimentos_com_apropriacao)), 3);
  // Períodos incompletos ficam fora da linha contínua (tracejado), para não parecerem queda.
  const linha = serie.map((p, i) => ({
    ...p,
    atend_completo: p.parcial ? null : p.atendimentos_com_apropriacao,
    atend_parcial: p.parcial || serie[i - 1]?.parcial || serie[i + 1]?.parcial ? p.atendimentos_com_apropriacao : null,
  }));
  const showDots = serie.length <= 16;
  const partialDot = (props: { cx?: number; cy?: number; index?: number; payload?: IndEvolucaoPonto }) =>
    props.payload?.parcial && props.cx != null && props.cy != null ? (
      <circle key={`pd-${props.index}`} cx={props.cx} cy={props.cy} r={2.6} fill="#fff" stroke={COLOR.line} strokeWidth={1.2} />
    ) : (
      <g key={`pd-${props.index}`} />
    );

  return (
    <div className="ind-evolution">
      {!fewPoints ? (
        <ul className="ind-trend">
          {trend.media != null ? (
            <li>
              <span>Média por {unidade}</span>
              <strong>{fmtNum(trend.media)} h</strong>
            </li>
          ) : null}
          {trend.pico ? (
            <li>
              <span>Maior volume</span>
              <strong>
                {fmtNum(trend.pico.horas)} h <small>({trend.pico.rotulo})</small>
              </strong>
            </li>
          ) : null}
          {trend.ultimo ? (
            <li>
              <span>{ULTIMO_COMPLETO[evolucao.granularidade ?? ""] ?? "Último período completo"}</span>
              <strong>
                {fmtNum(trend.ultimo.horas)} h{" "}
                {trend.variacao != null ? (
                  <small className={trend.variacao >= 0 ? "up" : "down"}>
                    {trend.variacao >= 0 ? "+" : "−"}
                    {fmtNum(Math.abs(trend.variacao), 0)}% vs anterior
                  </small>
                ) : null}
              </strong>
            </li>
          ) : null}
        </ul>
      ) : null}

      <div className="ind-chart">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={serie} syncId={syncId} margin={{ top: 12, right: 8, bottom: 0, left: -6 }} barCategoryGap="18%">
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke={COLOR.grid} />
            <XAxis dataKey="rotulo" hide />
            <YAxis tick={AXIS_TICK} width={48} tickFormatter={fmtAxis} axisLine={false} tickLine={false} domain={yHoras.domain} ticks={yHoras.ticks} />
            <Tooltip
              cursor={CURSOR}
              content={({ active, payload }) => {
                const p = active ? (payload?.[0]?.payload as IndEvolucaoPonto | undefined) : undefined;
                if (!p) return null;
                const rows: Array<[string, ReactNode, string?]> = [["Horas apropriadas", `${fmtNum(p.horas)} h`, COLOR.hours]];
                if (split) {
                  rows.push(["Como responsável", `${fmtNum(p.horas_responsavel)} h`]);
                  rows.push(["Como participante", `${fmtNum(p.horas_participante)} h`, COLOR.part]);
                }
                rows.push(["Lançamentos", fmtNum(p.lancamentos, 0)]);
                rows.push(["Atendimentos com apropriação", fmtNum(p.atendimentos_com_apropriacao, 0)]);
                return (
                  <TipBox
                    title={periodTitle(evolucao.granularidade, p.periodo)}
                    rows={rows}
                    foot={p.parcial ? "Período incompleto pelo recorte selecionado." : undefined}
                  />
                );
              }}
            />
            {trend.media != null ? (
              <ReferenceLine
                y={trend.media}
                stroke={COLOR.line}
                strokeDasharray="4 4"
                strokeOpacity={0.55}
                label={{ value: "média", position: "insideTopRight", fontSize: 10, fill: COLOR.axis }}
              />
            ) : null}
            {split ? (
              <>
                <Bar dataKey="horas_responsavel" name="Como responsável" stackId="h" fill={COLOR.hours} maxBarSize={48}>
                  {serie.map((p) => (
                    <Cell key={p.periodo} fillOpacity={p.parcial ? 0.45 : 1} />
                  ))}
                </Bar>
                <Bar dataKey="horas_participante" name="Como participante" stackId="h" fill={COLOR.part} maxBarSize={48} radius={[3, 3, 0, 0]}>
                  {serie.map((p) => (
                    <Cell key={p.periodo} fillOpacity={p.parcial ? 0.45 : 1} />
                  ))}
                </Bar>
              </>
            ) : (
              <Bar dataKey="horas" name="Horas apropriadas" fill={COLOR.hours} maxBarSize={48} radius={[3, 3, 0, 0]}>
                {serie.map((p) => (
                  <Cell key={p.periodo} fillOpacity={p.parcial ? 0.45 : 1} />
                ))}
              </Bar>
            )}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <p className="ind-mini-label">Atendimentos com apropriação</p>
      <div className="ind-chart-mini">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={linha} syncId={syncId} margin={{ top: 6, right: 8, bottom: 0, left: -6 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke={COLOR.grid} />
            <XAxis dataKey="rotulo" tick={AXIS_TICK} minTickGap={14} tickLine={false} />
            <YAxis tick={AXIS_TICK} width={48} axisLine={false} tickLine={false} domain={yAtend.domain} ticks={yAtend.ticks} interval={0} />
            <Tooltip cursor={{ stroke: COLOR.grid }} content={() => null} />
            <Line
              type="linear"
              dataKey="atend_parcial"
              stroke={COLOR.line}
              strokeOpacity={0.5}
              strokeWidth={1.4}
              strokeDasharray="3 3"
              dot={showDots ? partialDot : false}
              activeDot={false}
              isAnimationActive={false}
            />
            <Line
              type="linear"
              dataKey="atend_completo"
              stroke={COLOR.line}
              strokeWidth={1.6}
              dot={showDots ? { r: 2 } : false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div className="ind-chart-legend">
        <span>
          <i style={{ background: COLOR.hours }} />
          {split ? "Como responsável" : `Horas apropriadas ${GRANULARIDADE[evolucao.granularidade ?? ""] ?? ""}`}
        </span>
        {split ? (
          <span>
            <i style={{ background: COLOR.part }} />
            Como participante
          </span>
        ) : null}
        {partial.length > 0 ? (
          <span>
            <i style={{ background: COLOR.hours, opacity: 0.45 }} />
            Período incompleto ({partial.join(", ")})
          </span>
        ) : null}
      </div>
      {fewPoints ? <p className="ind-note">Poucos períodos no recorte para avaliar tendência.</p> : null}
    </div>
  );
}

function AttendanceList({
  rows,
  kind,
  onOpen,
}: {
  rows: IndAtendimento[];
  kind: "prazo" | "meta";
  onOpen: (row: IndAtendimento) => void;
}) {
  if (rows.length === 0) return <p className="ind-empty-inline">Nenhum atendimento nesta situação.</p>;
  return (
    <ul className="ind-list">
      {rows.map((row) => (
        <li key={row.atendimento_id}>
          <button type="button" className="ind-link" onClick={() => onOpen(row)} disabled={!row.responsavel_id}>
            <span className="ind-list-main" title={row.empresa}>
              <strong>{row.empresa}</strong>
              <span className="ind-muted">
                Atendimento {row.atendimento_id} · {row.produto_nome ?? "Projeto não identificado"}
              </span>
              <span className="ind-muted">{row.responsavel_nome ?? "Sem consultor identificado"}</span>
            </span>
            {kind === "prazo" ? (
              <span className="badge badge-late">{Math.abs(row.dias_restantes ?? 0)} dias de atraso</span>
            ) : (
              <span className="badge badge-late" title={row.percentual_consumido != null ? `${fmtPct(row.percentual_consumido)} da meta` : undefined}>
                {fmtNum(row.horas_consumidas)} / {fmtNum(row.horas_previstas, 0)} h
              </span>
            )}
          </button>
        </li>
      ))}
    </ul>
  );
}

function shownOf(shown: number, total: number, label: string): string {
  return total > shown ? `${shown} de ${total} · ${label}` : label;
}

function coverageNote(disp: IndicadoresResp["disponibilidade"]): string | null {
  const since = disp.carga_diaria_desde;
  if (!since) return null;
  return `Dados de carga diária disponíveis a partir de ${fmtDate(since)}.`;
}

// ------------------------------------------------------------------ visão geral

function Overview({
  data,
  onOpenAttendance,
  onOpenEmployee,
}: {
  data: IndicadoresResp;
  onOpenAttendance: (row: IndAtendimento) => void;
  onOpenEmployee: (id: string) => void;
}) {
  const g = data.geral;
  const hours = data.disponibilidade.horas;
  const coverage = coverageNote(data.disponibilidade);
  return (
    <>
      <div className="ind-kpis">
        <Kpi
          label="Horas apropriadas no período"
          value={fmtHoras(g.horas_periodo)}
          detail={hours ? `${plural(g.lancamentos, "lançamento", "lançamentos")} · ${plural(g.funcionarios, "funcionário", "funcionários")}` : undefined}
        />
        <Kpi
          label="Atendimentos em execução"
          value={fmtNum(g.atendimentos, 0)}
          detail={`${plural(g.empresas, "empresa", "empresas")} · ${g.sem_consultor} sem consultor identificado`}
        />
        <Kpi
          label="Dentro do prazo"
          value={fmtPct(g.prazo.pct_dentro_prazo)}
          detail={`${plural(g.prazo.atrasado, "atrasado", "atrasados")} · ${plural(g.prazo.proximo, "próximo", "próximos")} do vencimento`}
          tone={g.prazo.atrasado > 0 ? "late" : "ok"}
        />
        <Kpi
          label="Dentro da meta de horas"
          value={hours ? fmtPct(g.meta.pct_dentro_meta) : "Indisponível"}
          detail={hours ? `${plural(g.meta.excedido, "excedeu", "excederam")} · base ${g.meta.avaliaveis} com apropriação` : undefined}
          tone={g.meta.excedido > 0 ? "warn" : undefined}
        />
        <Kpi
          label="Dias com carga acima de 10 h"
          value={hours ? fmtNum(g.dias_excesso, 0) : "Indisponível"}
          detail={
            hours
              ? `${plural(g.dias_atencao, "dia", "dias")} entre 8 h e 10 h${data.disponibilidade.carga_diaria_desde ? ` · desde ${fmtDate(data.disponibilidade.carga_diaria_desde)}` : ""}`
              : undefined
          }
          tone={g.dias_excesso > 0 ? "late" : undefined}
        />
      </div>

      <Panel title="Evolução das horas apropriadas" note="Volume de horas e de atendimentos com apropriação ao longo do período">
        <EvolutionChart evolucao={data.evolucao} hoursAvailable={hours} syncId="ind-geral" />
      </Panel>

      <div className="ind-grid-2">
        <Panel title="Prazo dos atendimentos" note="Posição atual · prazo de 75/90/120 dias a partir da execução">
          <DistBar segments={prazoSegments(g.prazo)} />
        </Panel>
        <Panel title="Cumprimento da meta de horas" note="Consumo acumulado × meta de 76/96/120 h por porte">
          {hours ? <DistBar segments={metaSegments(g.meta)} /> : <p className="ind-muted">Indisponível nesta fonte.</p>}
        </Panel>
      </div>

      <div className="ind-grid-3">
        <Panel
          title={`Atendimentos atrasados (${data.atencao.atrasados_total})`}
          note={shownOf(data.atencao.atrasados.length, data.atencao.atrasados_total, "maiores atrasos")}
        >
          <AttendanceList rows={data.atencao.atrasados} kind="prazo" onOpen={onOpenAttendance} />
        </Panel>
        <Panel
          title={`Metas de horas excedidas (${data.atencao.metas_excedidas_total})`}
          note={shownOf(data.atencao.metas_excedidas.length, data.atencao.metas_excedidas_total, "maior consumo relativo")}
        >
          <AttendanceList rows={data.atencao.metas_excedidas} kind="meta" onOpen={onOpenAttendance} />
        </Panel>
        <Panel
          title={`Dias com excesso de carga (${data.atencao.excesso_carga_total})`}
          note={coverage ?? shownOf(data.atencao.excesso_carga.length, data.atencao.excesso_carga_total, "acima de 10 h no dia, todos os grupos")}
        >
          {data.atencao.excesso_carga.length === 0 ? (
            <p className="ind-empty-inline">Nenhum dia acima de 10 h no período.</p>
          ) : (
            <ul className="ind-list">
              {data.atencao.excesso_carga.map((row) => (
                <li key={`${row.employee_id}-${row.data}`}>
                  <button type="button" className="ind-link" onClick={() => onOpenEmployee(row.employee_id)}>
                    <span className="ind-list-main">
                      <strong>{row.nome}</strong>
                      <span className="ind-muted">{fmtDate(row.data)}</span>
                    </span>
                    <span className="badge badge-late">{fmtNum(row.horas)} h</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </>
  );
}

// --------------------------------------------------------------------- setores

type SectorRow = IndAgg & { key: string; id: string | null; nome: string; papel?: string };
type SectorSort = "atendimentos" | "horas" | "atraso" | "meta" | "excedidas";

function sectorHighlights(all: SectorRow[]): Array<{ label: string; value: string }> {
  // Guarda-chuva agrega os subgrupos; não concorre com eles nos destaques.
  const specific = all.filter((r) => r.papel !== "guarda_chuva");
  const rows = specific.length > 0 ? specific : all;
  if (rows.length < 2) return [];
  const byVolume = [...rows].sort((a, b) => b.atendimentos - a.atendimentos)[0];
  const withDeadline = rows.filter((r) => r.prazo.calculaveis >= 3);
  const byDelay = [...withDeadline].sort((a, b) => (b.prazo.pct_atrasado ?? 0) - (a.prazo.pct_atrasado ?? 0))[0];
  const byHours = [...rows].sort((a, b) => (b.horas_periodo ?? 0) - (a.horas_periodo ?? 0))[0];
  const out = [{ label: "Maior volume", value: `${byVolume.nome} (${byVolume.atendimentos} atendimentos)` }];
  if (byDelay && (byDelay.prazo.pct_atrasado ?? 0) > 0) {
    out.push({ label: "Maior proporção de atrasos", value: `${byDelay.nome} (${fmtPct(byDelay.prazo.pct_atrasado)})` });
  }
  if (byHours && (byHours.horas_periodo ?? 0) > 0) {
    out.push({ label: "Maior concentração de horas", value: `${byHours.nome} (${fmtNum(byHours.horas_periodo)} h)` });
  }
  return out;
}

function sortSectors(rows: SectorRow[], key: SectorSort): SectorRow[] {
  const value = (r: SectorRow): number => {
    switch (key) {
      case "horas":
        return r.horas_periodo ?? -1;
      case "atraso":
        return r.prazo.pct_atrasado ?? -1;
      case "meta":
        return r.meta.pct_dentro_meta == null ? Number.POSITIVE_INFINITY : -r.meta.pct_dentro_meta;
      case "excedidas":
        return r.meta.excedido;
      default:
        return r.atendimentos;
    }
  };
  return [...rows].sort((a, b) => {
    const diff = key === "meta" ? value(a) - value(b) : value(b) - value(a);
    return diff || b.atendimentos - a.atendimentos || a.nome.localeCompare(b.nome, "pt-BR");
  });
}

function SortTh({
  id,
  current,
  onSort,
  children,
  title,
}: {
  id: SectorSort;
  current: SectorSort;
  onSort: (id: SectorSort) => void;
  children: ReactNode;
  title?: string;
}) {
  return (
    <th className="num" aria-sort={current === id ? "descending" : undefined}>
      <button type="button" className={`ind-sort${current === id ? " active" : ""}`} onClick={() => onSort(id)} title={title}>
        {children}
      </button>
    </th>
  );
}

type SectorChartRow = {
  nomeCompleto: string;
  rotuloComBase: string;
  no_prazo: number;
  proximo: number;
  atrasado: number;
  sem_prazo: number;
  atendimentos: number;
  pct_atrasado: number | null;
  pct_dentro_prazo: number | null;
  horas: number;
  horas_rotulo: string;
  participacao: number | null;
  horas_acumuladas: number | null;
  horas_previstas: number;
  pct_meta: number | null;
};

function Sectors({
  data,
  onFilterGroup,
  onFilterProject,
}: {
  data: IndicadoresResp;
  onFilterGroup: (id: string) => void;
  onFilterProject: (id: string) => void;
}) {
  const narrow = useNarrow();
  const [levelChoice, setLevelChoice] = useState<"grupos" | "projetos" | null>(null);
  const [mode, setMode] = useState<"quantidade" | "proporcao">("quantidade");
  const [sortKey, setSortKey] = useState<SectorSort>("atendimentos");
  const [showAll, setShowAll] = useState(false);
  const hours = data.disponibilidade.horas;
  // Com um único grupo no filtro, a comparação útil é entre os projetos dele.
  const level = levelChoice ?? (data.grupos.length <= 1 ? "projetos" : "grupos");
  const rows: SectorRow[] = useMemo(
    () =>
      level === "grupos"
        ? data.grupos.map((r) => ({ ...r, key: r.id }))
        : data.projetos.map((r) => ({ ...r, key: r.id ?? "sem-projeto" })),
    [data, level]
  );
  const byVolume = useMemo(() => sortSectors(rows, "atendimentos"), [rows]);
  const tableRows = useMemo(() => sortSectors(rows, sortKey), [rows, sortKey]);
  const limit = 12;
  const chartRows = showAll ? byVolume : byVolume.slice(0, limit);
  const totalHoras = data.geral.horas_periodo ?? 0;
  const chartData: SectorChartRow[] = chartRows.map((r) => {
    const horas = r.horas_periodo ?? 0;
    const participacao = totalHoras > 0 ? (horas / totalHoras) * 100 : null;
    return {
      nomeCompleto: r.nome,
      rotuloComBase: `${r.nome} (${r.atendimentos})`,
      no_prazo: r.prazo.no_prazo,
      proximo: r.prazo.proximo,
      atrasado: r.prazo.atrasado,
      sem_prazo: r.prazo.sem_data + r.prazo.porte_pendente,
      atendimentos: r.atendimentos,
      pct_atrasado: r.prazo.pct_atrasado,
      pct_dentro_prazo: r.prazo.pct_dentro_prazo,
      horas,
      horas_rotulo: horas > 0 ? `${fmtNum(horas, 0)} h · ${fmtNum(participacao, 0)}%` : "0 h",
      participacao,
      horas_acumuladas: r.horas_acumuladas,
      horas_previstas: r.horas_previstas,
      pct_meta: r.meta.pct_dentro_meta,
    };
  });
  const height = Math.max(150, chartRows.length * (narrow ? 32 : 34) + 40);
  const yWidth = narrow ? 104 : 168;
  const perLine = narrow ? 15 : 24;
  const categoryTick = (props: { x?: number | string; y?: number | string; payload?: { value?: unknown } }) => (
    <CategoryTick {...props} perLine={perLine} />
  );
  const xQtd = axisScale(Math.max(0, ...chartData.map((r) => r.no_prazo + r.proximo + r.atrasado + r.sem_prazo)), narrow ? 3 : 5);
  const xHoras = axisScale(Math.max(0, ...chartData.map((r) => r.horas)), narrow ? 2 : 4);
  const highlights = sectorHighlights(rows);
  const nivel = level === "grupos" ? "grupo" : "projeto";

  if (rows.length === 0) return <div className="empty">Nenhum atendimento no filtro selecionado.</div>;

  const tooltipTitle = (p: SectorChartRow) => p.nomeCompleto;

  return (
    <>
      <div className="ind-sector-bar">
        <Segmented
          label="Nível de análise"
          value={level}
          options={[
            ["grupos", "Grupos"],
            ["projetos", "Projetos"],
          ]}
          onChange={(v) => {
            setLevelChoice(v);
            setShowAll(false);
          }}
        />
        {level === "grupos" && rows.length === 1 ? (
          <p className="ind-note">Selecione mais grupos no filtro “Grupos” para comparar setores.</p>
        ) : null}
      </div>

      {highlights.length > 0 ? (
        <div className="ind-highlights">
          {highlights.map((h) => (
            <div key={h.label}>
              <span>{h.label}</span>
              <strong>{h.value}</strong>
            </div>
          ))}
        </div>
      ) : null}

      <div className="ind-grid-2">
        <Panel
          title={`Situação de prazo por ${nivel}`}
          note={
            mode === "proporcao"
              ? "Proporção por linha · entre parênteses, o total de atendimentos"
              : level === "grupos"
                ? "Atendimentos · grupos se sobrepõem (ex.: CPP abrange B+P e Construção)"
                : "Atendimentos · posição atual"
          }
          actions={
            <Segmented
              small
              label="Escala"
              value={mode}
              options={[
                ["quantidade", "Quantidade"],
                ["proporcao", "Proporção"],
              ]}
              onChange={setMode}
            />
          }
        >
          <div style={{ height }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={chartData}
                layout="vertical"
                stackOffset={mode === "proporcao" ? "expand" : undefined}
                margin={{ top: 4, right: 12, bottom: 0, left: 0 }}
                barCategoryGap="22%"
              >
                <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke={COLOR.grid} />
                {mode === "proporcao" ? (
                  <XAxis
                    type="number"
                    tick={AXIS_TICK}
                    domain={[0, 1]}
                    ticks={[0, 0.25, 0.5, 0.75, 1]}
                    tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
                  />
                ) : (
                  <XAxis type="number" tick={AXIS_TICK} tickFormatter={fmtAxis} domain={xQtd.domain} ticks={xQtd.ticks} />
                )}
                <YAxis
                  type="category"
                  dataKey={mode === "proporcao" ? "rotuloComBase" : "nomeCompleto"}
                  width={yWidth}
                  tick={categoryTick}
                  interval={0}
                  tickLine={false}
                />
                <Tooltip
                  cursor={CURSOR}
                  content={({ active, payload }) => {
                    const p = active ? (payload?.[0]?.payload as SectorChartRow | undefined) : undefined;
                    if (!p) return null;
                    return (
                      <TipBox
                        title={tooltipTitle(p)}
                        rows={[
                          ["No prazo", `${p.no_prazo} (${pctOf(p.no_prazo, p.atendimentos)})`, COLOR.ok],
                          ["Próximo do vencimento", `${p.proximo} (${pctOf(p.proximo, p.atendimentos)})`, COLOR.warn],
                          ["Atrasado", `${p.atrasado} (${pctOf(p.atrasado, p.atendimentos)})`, COLOR.late],
                          ["Sem prazo calculável", `${p.sem_prazo}`, COLOR.neutral],
                          ["Total de atendimentos", `${p.atendimentos}`],
                        ]}
                        foot={`Dentro do prazo: ${fmtPct(p.pct_dentro_prazo)} da base com prazo calculável.`}
                      />
                    );
                  }}
                />
                <Bar dataKey="no_prazo" name="No prazo" stackId="p" fill={COLOR.ok} maxBarSize={22} />
                <Bar dataKey="proximo" name="Próximo do vencimento" stackId="p" fill={COLOR.warn} maxBarSize={22} />
                <Bar dataKey="atrasado" name="Atrasado" stackId="p" fill={COLOR.late} maxBarSize={22} />
                <Bar dataKey="sem_prazo" name="Sem prazo calculável" stackId="p" fill={COLOR.neutral} maxBarSize={22} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <div className="ind-chart-legend">
            {prazoSegments(data.geral.prazo).map((s) => (
              <span key={s.key}>
                <i style={{ background: s.color }} />
                {s.label}
              </span>
            ))}
          </div>
        </Panel>
        <Panel
          title={`Concentração de horas por ${nivel}`}
          note={
            level === "grupos"
              ? "Horas no período e participação no total do recorte · grupos se sobrepõem"
              : "Horas no período e participação no total do recorte"
          }
        >
          {hours ? (
            totalHoras > 0 ? (
              <div style={{ height }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} layout="vertical" margin={{ top: 4, right: narrow ? 76 : 96, bottom: 0, left: 0 }} barCategoryGap="22%">
                    <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke={COLOR.grid} />
                    <XAxis type="number" tick={AXIS_TICK} tickFormatter={fmtAxis} domain={xHoras.domain} ticks={xHoras.ticks} />
                    <YAxis type="category" dataKey="nomeCompleto" width={yWidth} tick={categoryTick} interval={0} tickLine={false} />
                    <Tooltip
                      cursor={CURSOR}
                      content={({ active, payload }) => {
                        const p = active ? (payload?.[0]?.payload as SectorChartRow | undefined) : undefined;
                        if (!p) return null;
                        return (
                          <TipBox
                            title={tooltipTitle(p)}
                            rows={[
                              ["Horas no período", `${fmtNum(p.horas)} h`, COLOR.hours],
                              ["Participação no recorte", fmtPct(p.participacao)],
                              ["Consumo acumulado", p.horas_acumuladas == null ? "—" : `${fmtNum(p.horas_acumuladas)} h`],
                              ["Meta somada dos atendimentos", `${fmtNum(p.horas_previstas, 0)} h`],
                              ["Dentro da meta", fmtPct(p.pct_meta)],
                            ]}
                          />
                        );
                      }}
                    />
                    <Bar dataKey="horas" name="Horas no período" fill={COLOR.hours} maxBarSize={22} radius={[0, 3, 3, 0]}>
                      <LabelList dataKey="horas_rotulo" position="right" style={{ fontSize: 11, fill: COLOR.axis }} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <p className="ind-empty-inline">Sem horas apropriadas no período selecionado.</p>
            )
          ) : (
            <p className="ind-muted">Indisponível nesta fonte.</p>
          )}
        </Panel>
      </div>
      {byVolume.length > limit ? (
        <div className="ind-more">
          <button type="button" className="ind-btn" onClick={() => setShowAll((v) => !v)}>
            {showAll ? `Mostrar os ${limit} maiores` : `Mostrar todos nos gráficos (${byVolume.length})`}
          </button>
        </div>
      ) : null}

      <Panel
        title={level === "grupos" ? "Comparativo entre grupos" : "Comparativo entre projetos"}
        note="Clique no título de uma coluna para ordenar"
      >
        <div className="ind-table-wrap">
          <table className="ind-table">
            <thead>
              <tr>
                <th>{level === "grupos" ? "Grupo" : "Projeto"}</th>
                <SortTh id="atendimentos" current={sortKey} onSort={setSortKey}>
                  Atendimentos
                </SortTh>
                <th className="num">Empresas</th>
                <SortTh id="horas" current={sortKey} onSort={setSortKey}>
                  Horas no período
                </SortTh>
                <th>Prazo</th>
                <SortTh id="atraso" current={sortKey} onSort={setSortKey} title="Atrasados sobre a base com prazo calculável">
                  % atraso
                </SortTh>
                <SortTh id="meta" current={sortKey} onSort={setSortKey} title="Ordena do menor para o maior cumprimento">
                  % dentro da meta
                </SortTh>
                <SortTh id="excedidas" current={sortKey} onSort={setSortKey}>
                  Metas excedidas
                </SortTh>
                <th aria-label="Ações" />
              </tr>
            </thead>
            <tbody>
              {tableRows.map((r) => (
                <tr key={r.key}>
                  <td>{r.nome}</td>
                  <td className="num">{r.atendimentos}</td>
                  <td className="num">{r.empresas}</td>
                  <td className="num">{hours ? fmtNum(r.horas_periodo) : "—"}</td>
                  <td className="ind-cell-dist">
                    <DistBar segments={prazoSegments(r.prazo)} compact />
                  </td>
                  <td className={`num${(r.prazo.pct_atrasado ?? 0) > 0 ? " ind-late" : ""}`}>{fmtPct(r.prazo.pct_atrasado)}</td>
                  <td className="num">{hours ? fmtPct(r.meta.pct_dentro_meta) : "—"}</td>
                  <td className={`num${r.meta.excedido > 0 ? " ind-late" : ""}`}>{hours ? r.meta.excedido : "—"}</td>
                  <td>
                    {r.id ? (
                      <button
                        type="button"
                        className="ind-btn"
                        onClick={() => (level === "grupos" ? onFilterGroup(r.id as string) : onFilterProject(r.id as string))}
                      >
                        Filtrar
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

// ---------------------------------------------------------------- funcionários

function CargaCell({ f }: { f: IndFuncionario }) {
  if (!f.carga.disponivel) return <span className="ind-muted">—</span>;
  const c = f.carga;
  if (c.dias_com_apropriacao === 0) return <span className="ind-muted">Sem dias no período</span>;
  return (
    <span className="ind-carga">
      <DistBar
        compact
        segments={[
          { key: "normal", label: "Dias até 8 h", value: c.dias_normal, color: COLOR.ok },
          { key: "atencao", label: "Dias entre 8 h e 10 h", value: c.dias_atencao, color: COLOR.warn },
          { key: "excesso", label: "Dias acima de 10 h", value: c.dias_excesso, color: COLOR.late },
        ]}
      />
      <span className="ind-carga-text">
        média {fmtNum(c.media_dia_com_apropriacao)} h · máx {fmtNum(c.max_dia?.horas)} h
      </span>
    </span>
  );
}

const SITUACAO_CARGA: Record<string, string> = { normal: "Normal (até 8 h)", atencao: "Atenção (8 h a 10 h)", excesso: "Excesso (acima de 10 h)" };

function EmployeeDetail({
  detail,
  loading,
  onClose,
  onOpenConsulta,
  onOpenAttendance,
}: {
  detail: IndFuncionarioDetalhe | null;
  loading: boolean;
  onClose: () => void;
  onOpenConsulta: () => void;
  onOpenAttendance: (row: IndAtendimento) => void;
}) {
  if (!detail) return <Panel title="Funcionário">{loading ? <p className="ind-muted">Carregando…</p> : null}</Panel>;
  const hours = detail.disponibilidade.horas;
  const carga = detail.carga_serie.map((r) => ({ ...r, rotulo: fmtDate(r.data).slice(0, 5) }));
  const c = detail.carga.disponivel ? detail.carga : null;
  const yCarga = axisScale(Math.max(12, ...carga.map((r) => r.horas ?? 0)), 4);
  return (
    <Panel
      title={detail.nome}
      note="Responsabilidade estimada pelo lançamento mais recente (não é vínculo oficial do SGT)."
      actions={
        <div className="ind-actions">
          <button type="button" className="ind-btn" onClick={onOpenConsulta}>
            Abrir empresas e atendimentos
          </button>
          <button type="button" className="ind-btn" onClick={onClose}>
            Fechar
          </button>
        </div>
      }
    >
      <div className="ind-kpis compact">
        <Kpi
          label="Horas no período"
          value={fmtHoras(detail.horas_total)}
          detail={hours ? plural(detail.lancamentos, "lançamento", "lançamentos") : undefined}
        />
        <Kpi
          label="Atendimentos como responsável"
          value={fmtNum(detail.atendimentos_responsavel, 0)}
          detail={`${plural(detail.prazo.atrasado, "atrasado", "atrasados")} · ${plural(detail.prazo.proximo, "próximo", "próximos")} do vencimento`}
          tone={detail.prazo.atrasado > 0 ? "late" : undefined}
        />
        <Kpi
          label="Dentro da meta de horas"
          value={hours ? fmtPct(detail.meta.pct_dentro_meta) : "Indisponível"}
          detail={hours ? plural(detail.meta.excedido, "excedeu", "excederam") : undefined}
          tone={detail.meta.excedido > 0 ? "warn" : undefined}
        />
        {c ? (
          <Kpi
            label="Carga diária (todos os grupos)"
            value={c.dias_com_apropriacao > 0 ? `${fmtNum(c.media_dia_com_apropriacao)} h/dia` : "—"}
            detail={c.dias_com_apropriacao > 0 ? `Média nos dias com apropriação · máx ${fmtNum(c.max_dia?.horas)} h` : "Sem dias com apropriação no período"}
            tone={c.dias_excesso > 0 ? "late" : c.dias_atencao > 0 ? "warn" : undefined}
          />
        ) : null}
      </div>

      {hours && carga.length === 0 ? (
        <div className="ind-detail-block">
          <h3 className="ind-subtitle">Horas por período no recorte</h3>
          <EvolutionChart evolucao={detail.evolucao} hoursAvailable={hours} split syncId="ind-funcionario" />
          <p className="ind-note">
            Carga diária: sem dias com apropriação no período
            {detail.disponibilidade.carga_diaria_desde
              ? ` (dados de carga disponíveis a partir de ${fmtDate(detail.disponibilidade.carga_diaria_desde)})`
              : ""}
            .
          </p>
        </div>
      ) : null}

      {hours && carga.length > 0 ? (
        <div className="ind-grid-2">
          <div className="ind-detail-block">
            <h3 className="ind-subtitle">Carga diária</h3>
            {c && c.dias_com_apropriacao > 0 ? (
              <ul className="ind-chips">
                <li className="ok">{plural(c.dias_normal, "dia", "dias")} até 8 h</li>
                <li className="warn">{plural(c.dias_atencao, "dia", "dias")} entre 8 h e 10 h</li>
                <li className="late">{plural(c.dias_excesso, "dia", "dias")} acima de 10 h</li>
              </ul>
            ) : null}
            <div className="ind-chart">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={carga} margin={{ top: 12, right: 8, bottom: 0, left: -10 }} barCategoryGap="12%">
                  <CartesianGrid strokeDasharray="3 3" vertical={false} stroke={COLOR.grid} />
                  <XAxis dataKey="rotulo" tick={AXIS_TICK} minTickGap={12} tickLine={false} />
                  <YAxis tick={AXIS_TICK} width={40} axisLine={false} tickLine={false} domain={yCarga.domain} ticks={yCarga.ticks} />
                  <Tooltip
                    cursor={CURSOR}
                    content={({ active, payload }) => {
                      const p = active ? (payload?.[0]?.payload as (typeof carga)[number] | undefined) : undefined;
                      if (!p) return null;
                      return (
                        <TipBox
                          title={`${fmtDate(p.data)} · ${fmtWeekday(p.data)}`}
                          rows={[
                            ["Horas no dia", `${fmtNum(p.horas)} h`],
                            ["Como responsável", `${fmtNum(p.horas_responsavel)} h`],
                            ["Como participante", `${fmtNum(p.horas_participante)} h`],
                          ]}
                          foot={SITUACAO_CARGA[p.situacao]}
                        />
                      );
                    }}
                  />
                  <ReferenceLine y={8} stroke={COLOR.warn} strokeDasharray="4 4" label={{ value: "8 h", position: "insideTopLeft", fontSize: 10, fill: COLOR.axis }} />
                  <ReferenceLine y={10} stroke={COLOR.late} strokeDasharray="4 4" label={{ value: "10 h", position: "insideTopLeft", fontSize: 10, fill: COLOR.axis }} />
                  <Bar dataKey="horas" name="Horas no dia" maxBarSize={22} radius={[2, 2, 0, 0]}>
                    {carga.map((r) => (
                      <Cell key={r.data} fill={r.situacao === "excesso" ? COLOR.late : r.situacao === "atencao" ? COLOR.warn : COLOR.hours} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
            {detail.disponibilidade.carga_diaria_desde ? (
              <p className="ind-note">Dados de carga disponíveis a partir de {fmtDate(detail.disponibilidade.carga_diaria_desde)}.</p>
            ) : null}
          </div>
          <div className="ind-detail-block">
            <h3 className="ind-subtitle">Horas por período no recorte</h3>
            <EvolutionChart evolucao={detail.evolucao} hoursAvailable={hours} split syncId="ind-funcionario" />
          </div>
        </div>
      ) : null}

      <h3 className="ind-subtitle">Atendimentos sob responsabilidade ({detail.atendimentos_total})</h3>
      {detail.atendimentos.length === 0 ? (
        <p className="ind-empty-inline">Nenhum atendimento sob responsabilidade estimada no filtro.</p>
      ) : (
        <div className="ind-table-wrap">
          <table className="ind-table">
            <thead>
              <tr>
                <th>Empresa / atendimento</th>
                <th>Projeto</th>
                <th>Prazo</th>
                <th className="num">Horas consumidas / meta</th>
              </tr>
            </thead>
            <tbody>
              {detail.atendimentos.map((a) => (
                <tr key={a.atendimento_id} className="ind-row-click" onClick={() => onOpenAttendance(a)}>
                  <td>
                    <strong>{a.empresa}</strong>
                    <div className="ind-muted">Atendimento {a.atendimento_id}</div>
                  </td>
                  <td>{a.produto_nome ?? "—"}</td>
                  <td>
                    <PrazoBadge row={a} />
                  </td>
                  <td className={`num${a.meta_situacao === "excedido" ? " ind-late" : ""}`}>
                    {hours ? `${fmtNum(a.horas_consumidas)} / ${fmtNum(a.horas_previstas, 0)} h` : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

function PrazoBadge({ row }: { row: IndAtendimento }) {
  const d = row.dias_restantes;
  switch (row.prazo_situacao) {
    case "atrasado":
      return <span className="badge badge-late">{Math.abs(d ?? 0)} dias de atraso</span>;
    case "proximo":
      return <span className="badge badge-warn">{d === 0 ? "Vence hoje" : `${d} dias restantes`}</span>;
    case "no_prazo":
      return <span className="badge badge-ok">{d} dias restantes</span>;
    case "sem_data":
      return <span className="badge badge-none">Não iniciada</span>;
    default:
      return <span className="badge badge-none">Porte não identificado</span>;
  }
}

type EmployeeChartRow = {
  nome: string;
  nomeCompleto: string;
  id: string;
  responsavel: number;
  participante: number;
  total: number;
  total_rotulo: string;
  atendimentos: number;
  atrasados: number;
};

function Employees({
  data,
  selectedId,
  onSelect,
}: {
  data: IndicadoresResp;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const narrow = useNarrow();
  const [showAll, setShowAll] = useState(false);
  const [order, setOrder] = useState<"horas" | "atrasos" | "carga">("horas");
  const hours = data.disponibilidade.horas;
  const rows = useMemo(() => {
    const list = [...data.funcionarios];
    if (order === "atrasos") list.sort((a, b) => b.prazo.atrasado - a.prazo.atrasado || b.atendimentos_responsavel - a.atendimentos_responsavel);
    if (order === "carga")
      list.sort((a, b) => {
        const ea = a.carga.disponivel ? a.carga.dias_excesso * 1000 + a.carga.dias_atencao : 0;
        const eb = b.carga.disponivel ? b.carga.dias_excesso * 1000 + b.carga.dias_atencao : 0;
        return eb - ea;
      });
    return list;
  }, [data, order]);
  if (rows.length === 0) return <div className="empty">Nenhum funcionário com atendimentos ou horas no filtro.</div>;
  const limit = 15;
  const withHours = data.funcionarios.filter((f) => (f.horas_total ?? 0) > 0);
  const chartRows: EmployeeChartRow[] = (showAll ? withHours : withHours.slice(0, limit)).map((f) => {
    const total = f.horas_total ?? 0;
    return {
      nome: shortPerson(f.nome, narrow ? 13 : 20),
      nomeCompleto: f.nome,
      id: f.employee_id,
      responsavel: f.horas_responsavel ?? 0,
      participante: f.horas_participante ?? 0,
      total,
      total_rotulo: `${fmtNum(total, 0)} h`,
      atendimentos: f.atendimentos_responsavel,
      atrasados: f.prazo.atrasado,
    };
  });
  const height = Math.max(150, chartRows.length * (narrow ? 28 : 30) + 40);
  const xHoras = axisScale(Math.max(0, ...chartRows.map((r) => r.total)), narrow ? 3 : 5);
  // Nomes já abreviados por shortPerson: uma linha, sem a quebra automática do Recharts.
  const personTick = (props: { x?: number | string; y?: number | string; payload?: { value?: unknown } }) => (
    <CategoryTick {...props} perLine={40} />
  );
  // O rótulo do total fica no fim da barra empilhada: no segmento "participante" quando
  // existir, senão no segmento "responsável".
  const totalLabel =
    (segment: "responsavel" | "participante") =>
    (props: { x?: number | string; y?: number | string; width?: number | string; height?: number | string; index?: number }) => {
      const row = props.index != null ? chartRows[props.index] : undefined;
      if (!row || row.total <= 0) return null;
      if ((segment === "participante") !== row.participante > 0) return null;
      const x = Number(props.x ?? 0) + Number(props.width ?? 0) + 6;
      const y = Number(props.y ?? 0) + Number(props.height ?? 0) / 2;
      return (
        <text x={x} y={y} dominantBaseline="central" fontSize={11} fill={COLOR.axis}>
          {row.total_rotulo}
        </text>
      );
    };
  const coverage = coverageNote(data.disponibilidade);
  const dimmed = (id: string) => (selectedId && selectedId !== id ? 0.35 : 1);
  return (
    <>
      {hours ? (
        <Panel
          title="Horas apropriadas por funcionário"
          note="Total no período, separado em horas como responsável e como participante, sem duplicar lançamentos. Horas medem esforço registrado, não produtividade."
          actions={
            withHours.length > limit ? (
              <button type="button" className="ind-btn" onClick={() => setShowAll((v) => !v)}>
                {showAll ? `Mostrar os ${limit} maiores` : `Mostrar todos (${withHours.length})`}
              </button>
            ) : undefined
          }
        >
          {chartRows.length === 0 ? (
            <p className="ind-empty-inline">Sem horas apropriadas no período selecionado.</p>
          ) : (
            <>
              <div style={{ height }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={chartRows}
                    layout="vertical"
                    margin={{ top: 4, right: 56, bottom: 0, left: 0 }}
                    barCategoryGap="20%"
                    onClick={(state) => {
                      const idx = state?.activeTooltipIndex;
                      if (idx != null && chartRows[Number(idx)]) onSelect(chartRows[Number(idx)].id);
                    }}
                  >
                    <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke={COLOR.grid} />
                    <XAxis type="number" tick={AXIS_TICK} tickFormatter={fmtAxis} domain={xHoras.domain} ticks={xHoras.ticks} />
                    <YAxis type="category" dataKey="nome" width={narrow ? 104 : 168} tick={personTick} interval={0} tickLine={false} />
                    <Tooltip
                      cursor={CURSOR}
                      content={({ active, payload }) => {
                        const p = active ? (payload?.[0]?.payload as EmployeeChartRow | undefined) : undefined;
                        if (!p) return null;
                        return (
                          <TipBox
                            title={p.nomeCompleto}
                            rows={[
                              ["Total no período", `${fmtNum(p.total)} h`],
                              ["Como responsável", `${fmtNum(p.responsavel)} h`, COLOR.hours],
                              ["Como participante", `${fmtNum(p.participante)} h`, COLOR.part],
                              ["Atendimentos como responsável", `${p.atendimentos}`],
                              ["Atrasados", `${p.atrasados}`],
                            ]}
                            foot="Clique para ver o detalhe."
                          />
                        );
                      }}
                    />
                    <Bar dataKey="responsavel" name="Como responsável" stackId="h" fill={COLOR.hours} cursor="pointer" maxBarSize={20}>
                      {chartRows.map((r) => (
                        <Cell key={r.id} fillOpacity={dimmed(r.id)} />
                      ))}
                      <LabelList dataKey="total_rotulo" content={totalLabel("responsavel")} />
                    </Bar>
                    <Bar dataKey="participante" name="Como participante" stackId="h" fill={COLOR.part} cursor="pointer" maxBarSize={20}>
                      {chartRows.map((r) => (
                        <Cell key={r.id} fillOpacity={dimmed(r.id)} />
                      ))}
                      <LabelList dataKey="total_rotulo" content={totalLabel("participante")} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <div className="ind-chart-legend">
                <span>
                  <i style={{ background: COLOR.hours }} />
                  Como responsável
                </span>
                <span>
                  <i style={{ background: COLOR.part }} />
                  Como participante
                </span>
              </div>
            </>
          )}
        </Panel>
      ) : null}

      <Panel
        title="Comparativo entre funcionários"
        note={
          <>
            Atendimentos pela responsabilidade estimada. Carga diária considera todos os grupos, projetos e status.
            {coverage ? ` ${coverage}` : null}
          </>
        }
        actions={
          <label className="ind-inline">
            Ordenar por{" "}
            <select value={order} onChange={(e) => setOrder(e.target.value as typeof order)}>
              <option value="horas">Horas no período</option>
              <option value="atrasos">Atendimentos atrasados</option>
              <option value="carga">Excesso de carga</option>
            </select>
          </label>
        }
      >
        <div className="ind-table-wrap">
          <table className="ind-table">
            <thead>
              <tr>
                <th>Funcionário</th>
                <th className="num">Total (h)</th>
                <th className="num">Como responsável (h)</th>
                <th className="num">Como participante (h)</th>
                <th className="num">Atendimentos</th>
                <th>Prazo</th>
                <th className="num">Metas excedidas</th>
                <th>Carga diária (dias por faixa)</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((f) => (
                <tr
                  key={f.employee_id}
                  className={`ind-row-click${selectedId === f.employee_id ? " selected" : ""}`}
                  onClick={() => onSelect(f.employee_id)}
                >
                  <td>
                    <button type="button" className="ind-link-inline">
                      {f.nome}
                    </button>
                  </td>
                  <td className="num">
                    <strong>{hours ? fmtNum(f.horas_total) : "—"}</strong>
                  </td>
                  <td className="num">{hours ? fmtNum(f.horas_responsavel) : "—"}</td>
                  <td className="num">{hours ? fmtNum(f.horas_participante) : "—"}</td>
                  <td className="num">{f.atendimentos_responsavel}</td>
                  <td className="ind-cell-dist">
                    {f.atendimentos_responsavel > 0 ? <DistBar segments={prazoSegments(f.prazo)} compact /> : <span className="ind-muted">—</span>}
                  </td>
                  <td className={`num${f.meta.excedido > 0 ? " ind-late" : ""}`}>{hours ? f.meta.excedido : "—"}</td>
                  <td>
                    <CargaCell f={f} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

// ---------------------------------------------------------------------- raiz

export type IndicatorsProps = {
  groupIds: string[];
  productIds: string[];
  onFilterGroup: (id: string) => void;
  onFilterProject: (id: string) => void;
  onOpenEmployee: (id: string, nome: string, atendimentoId?: string) => void;
  onSyncedAt?: (iso: string | null) => void;
};

type SyncState = Pick<StatusResp, "sync_running" | "sync_last_error" | "synced_at"> & { checked_at: number };

/** Duas execuções programadas (a cada 6 h) sem sucesso, com folga para atrasos do agendador. */
const STALE_AFTER_MS = 13 * 60 * 60 * 1000;
const SYNC_POLL_MS = 30_000;

function SyncLine({ data, sync, refreshing }: { data: IndicadoresResp; sync: SyncState | null; refreshing: boolean }) {
  const label = fmtDateTime(data.synced_at);
  const running = Boolean(sync?.sync_running);
  const age = data.synced_at && sync ? sync.checked_at - new Date(data.synced_at).getTime() : null;
  const stale = !running && age != null && age > STALE_AFTER_MS;
  return (
    <p className="ind-sync" aria-live="polite">
      {data.source_kind === "sgt" ? (
        <span>
          Última sincronização com o SGT: <strong>{label ?? "—"}</strong>
        </span>
      ) : (
        <span>Dados de planilha importada (sem sincronização automática).</span>
      )}
      {running ? <span className="ind-sync-run">Sincronização em andamento; os indicadores serão atualizados ao concluir.</span> : null}
      {!running && sync?.sync_last_error ? (
        <span className="ind-sync-warn">A última tentativa de sincronização não foi concluída; os dados exibidos são os da sincronização acima.</span>
      ) : null}
      {stale ? <span className="ind-sync-warn">Dados sincronizados há mais de 13 horas.</span> : null}
      {refreshing ? <span>Atualizando a tela…</span> : null}
    </p>
  );
}

export default function Indicators({ groupIds, productIds, onFilterGroup, onFilterProject, onOpenEmployee, onSyncedAt }: IndicatorsProps) {
  const [tab, setTab] = useState<Tab>("geral");
  const [preset, setPreset] = useState<Preset>("90d");
  const [today] = useState(() => todaySaoPauloIso());
  const [custom, setCustom] = useState(() => presetRange("90d", todaySaoPauloIso()));
  const [data, setData] = useState<IndicadoresResp | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [employeeId, setEmployeeId] = useState<string | null>(null);
  const [detail, setDetail] = useState<IndFuncionarioDetalhe | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [sync, setSync] = useState<SyncState | null>(null);
  // Snapshot exibido: undefined = nada carregado ainda; null = carregado sem sincronização.
  const shownSyncRef = useRef<string | null | undefined>(undefined);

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
      fetchIndicadores(filtro, { signal: ctrl.signal })
        .then((resp) => setData(resp))
        .catch((err: unknown) => {
          if (ctrl.signal.aborted) return;
          setError(err instanceof Error ? err.message : "Falha ao carregar indicadores.");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false);
        });
    }, 250);
    return () => {
      ctrl.abort();
      window.clearTimeout(t);
    };
  }, [filtro, customInvalid, refreshKey]);

  useEffect(() => {
    if (!data) return;
    shownSyncRef.current = data.synced_at ?? null;
    onSyncedAt?.(data.synced_at ?? null);
  }, [data, onSyncedAt]);

  // Consulta leve ao /status: ao abrir, ao voltar à aba do navegador e, só enquanto houver
  // sincronização em andamento, a cada 30 s. Um snapshot novo recarrega os indicadores.
  const checkStatus = useCallback(async () => {
    try {
      const st = await fetchStatus();
      setSync({ sync_running: st.sync_running, sync_last_error: st.sync_last_error, synced_at: st.synced_at, checked_at: Date.now() });
      const shown = shownSyncRef.current;
      if (shown !== undefined && (st.synced_at ?? null) !== shown) setRefreshKey((k) => k + 1);
    } catch {
      /* estado da sincronização é informativo; falhas não bloqueiam os indicadores */
    }
  }, []);

  useEffect(() => {
    const t = window.setTimeout(() => void checkStatus(), 0);
    const onVisible = () => {
      if (document.visibilityState === "visible") void checkStatus();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(t);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [checkStatus]);

  useEffect(() => {
    if (!sync?.sync_running) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") void checkStatus();
    }, SYNC_POLL_MS);
    return () => window.clearInterval(id);
  }, [sync?.sync_running, checkStatus]);

  useEffect(() => {
    if (!employeeId || customInvalid) return;
    const ctrl = new AbortController();
    const t = window.setTimeout(() => {
      setDetailLoading(true);
      fetchIndicadoresFuncionario(employeeId, filtro, { signal: ctrl.signal })
        .then((resp) => setDetail(resp))
        .catch((err: unknown) => {
          if (ctrl.signal.aborted) return;
          setDetail(null);
          setError(err instanceof Error ? err.message : "Falha ao carregar o funcionário.");
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setDetailLoading(false);
        });
    }, 150);
    return () => {
      ctrl.abort();
      window.clearTimeout(t);
    };
  }, [employeeId, filtro, customInvalid, refreshKey]);

  const currentDetail = detail && detail.employee_id === employeeId ? detail : null;

  function selectEmployee(id: string) {
    setEmployeeId(id);
    setTab("funcionarios");
  }

  function openAttendance(row: IndAtendimento) {
    if (row.responsavel_id) onOpenEmployee(row.responsavel_id, row.responsavel_nome ?? row.responsavel_id, row.atendimento_id);
  }

  return (
    <div className="ind-root">
      <div className="ind-toolbar">
        <div className="ind-tabs" role="tablist" aria-label="Seções de indicadores">
          {(
            [
              ["geral", "Visão geral"],
              ["setores", "Setores"],
              ["funcionarios", "Funcionários"],
            ] as Array<[Tab, string]>
          ).map(([id, label]) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </div>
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

      {data && data.loaded ? <SyncLine data={data} sync={sync} refreshing={loading} /> : null}
      {customInvalid ? <div className="banner err">A data inicial deve ser anterior ou igual à final.</div> : null}
      {error ? <div className="banner err">{error}</div> : null}
      {loading && !data ? <div className="banner info">Carregando indicadores…</div> : null}

      {data && !data.loaded ? (
        <div className="empty">
          <p>Ainda não há dados disponíveis para os indicadores.</p>
          <p>
            {sync?.sync_running
              ? "Sincronização com o SGT em andamento; os indicadores serão exibidos ao concluir."
              : "Os gráficos são exibidos após a carga de dados pela operação administrativa."}
          </p>
        </div>
      ) : null}

      {data && data.loaded ? (
        <div className={loading ? "ind-body is-loading" : "ind-body"} aria-busy={loading}>
          {data.geral.atendimentos === 0 && data.funcionarios.length === 0 ? (
            <div className="empty">Nenhum atendimento no filtro selecionado.</div>
          ) : (
            <>
              {tab === "geral" ? <Overview data={data} onOpenAttendance={openAttendance} onOpenEmployee={selectEmployee} /> : null}
              {tab === "setores" ? <Sectors data={data} onFilterGroup={onFilterGroup} onFilterProject={onFilterProject} /> : null}
              {tab === "funcionarios" ? (
                <>
                  {employeeId ? (
                    <EmployeeDetail
                      detail={currentDetail}
                      loading={detailLoading}
                      onClose={() => setEmployeeId(null)}
                      onOpenConsulta={() => currentDetail && onOpenEmployee(currentDetail.employee_id, currentDetail.nome)}
                      onOpenAttendance={openAttendance}
                    />
                  ) : null}
                  <Employees data={data} selectedId={employeeId} onSelect={selectEmployee} />
                </>
              ) : null}
            </>
          )}
          <details className="ind-notes">
            <summary>Regras de cálculo e limitações dos dados</summary>
            <ul>
              <li>Meta de horas por atendimento: microempresa 76 h, pequena 96 h, demais portes 120 h. “Dentro da meta” = consumo ≤ meta; a base exclui atendimentos sem apropriação ou com porte não identificado.</li>
              <li>Prazo: 75/90/120 dias a partir da execução. “Dentro do prazo” inclui os próximos do vencimento (0–4 dias); a base exclui atendimentos não iniciados ou sem porte.</li>
              <li>Carga diária: até 8 h normal; acima de 8 h até 10 h atenção; acima de 10 h excesso. Considera todos os grupos, projetos e status.</li>
              {data.observacoes.map((o) => (
                <li key={o}>{o}</li>
              ))}
              {data.disponibilidade.status_carregados.length > 0 ? (
                <li>
                  Status carregados:{" "}
                  {data.disponibilidade.status_carregados.map((s) => `${s.status} (${s.atendimentos})`).join(", ")}.
                </li>
              ) : null}
            </ul>
          </details>
        </div>
      ) : null}
    </div>
  );
}
