import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  fetchIndicadores,
  fetchIndicadoresFuncionario,
  type IndAgg,
  type IndAtendimento,
  type IndEvolucao,
  type IndFiltro,
  type IndFuncionario,
  type IndFuncionarioDetalhe,
  type IndicadoresResp,
  type IndMeta,
  type IndPrazo,
} from "./api";
import { todaySaoPauloIso } from "./countdown";

const COLOR = {
  resp: "#0b5f7a",
  part: "#8fbdd0",
  ok: "#2f8a5b",
  warn: "#c9a227",
  late: "#b04040",
  neutral: "#b7c4cd",
  line: "#14212b",
};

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

function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}/${m}/${y}`;
}

function shortName(nome: string, max = 22): string {
  return nome.length > max ? `${nome.slice(0, max - 1)}…` : nome;
}

function tooltipHoras(value: unknown): string {
  return `${fmtNum(Number(value))} h`;
}

function Kpi({ label, value, detail, tone }: { label: string; value: string; detail?: string; tone?: "ok" | "warn" | "late" }) {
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
          .map((s) => (
            <span
              key={s.key}
              style={{ width: `${(s.value / total) * 100}%`, background: s.color }}
              title={`${s.label}: ${s.value}`}
            />
          ))}
      </div>
      {!compact ? (
        <ul className="ind-legend">
          {segments.map((s) => (
            <li key={s.key}>
              <i style={{ background: s.color }} />
              {s.label}: <strong>{s.value}</strong>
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

function Panel({ title, note, children, actions }: { title: string; note?: string; children: ReactNode; actions?: ReactNode }) {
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

function EvolutionChart({ evolucao, hoursAvailable }: { evolucao: IndEvolucao; hoursAvailable: boolean }) {
  if (!hoursAvailable) return <p className="ind-muted">Horas apropriadas indisponíveis nesta fonte de dados.</p>;
  if (evolucao.serie.length === 0) return <p className="ind-muted">Sem apropriações no período selecionado.</p>;
  const partial = evolucao.serie.filter((p) => p.parcial).map((p) => p.rotulo);
  return (
    <>
    <div className="ind-chart">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={evolucao.serie} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#dbe5eb" />
          <XAxis dataKey="rotulo" tick={{ fontSize: 11 }} minTickGap={12} />
          <YAxis yAxisId="h" tick={{ fontSize: 11 }} width={44} />
          <YAxis yAxisId="a" orientation="right" tick={{ fontSize: 11 }} width={32} allowDecimals={false} />
          <Tooltip
            formatter={(value, name) =>
              name === "Atendimentos com apropriação" ? [fmtNum(Number(value), 0), name] : [tooltipHoras(value), name]
            }
          />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Bar yAxisId="h" dataKey="horas_responsavel" name="Horas como responsável" stackId="h" fill={COLOR.resp} />
          <Bar yAxisId="h" dataKey="horas_participante" name="Horas como participante" stackId="h" fill={COLOR.part} />
          <Line
            yAxisId="a"
            type="monotone"
            dataKey="atendimentos_com_apropriacao"
            name="Atendimentos com apropriação"
            stroke={COLOR.line}
            strokeWidth={1.5}
            dot={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
    {partial.length > 0 ? (
      <p className="ind-note">Período incompleto pelo recorte selecionado: {partial.join(", ")}.</p>
    ) : null}
    </>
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
  if (rows.length === 0) return <p className="ind-muted">Nenhum atendimento nesta situação.</p>;
  return (
    <ul className="ind-list">
      {rows.map((row) => (
        <li key={row.atendimento_id}>
          <button type="button" className="ind-link" onClick={() => onOpen(row)} disabled={!row.responsavel_id}>
            <span className="ind-list-main">
              <strong>{row.empresa}</strong>
              <span className="ind-muted">
                Atendimento {row.atendimento_id} · {row.produto_nome ?? "Projeto não identificado"}
              </span>
              <span className="ind-muted">{row.responsavel_nome ?? "Sem consultor identificado"}</span>
            </span>
            {kind === "prazo" ? (
              <span className="badge badge-late">{Math.abs(row.dias_restantes ?? 0)} dias de atraso</span>
            ) : (
              <span className="badge badge-late">
                {fmtNum(row.horas_consumidas)} / {fmtNum(row.horas_previstas, 0)} h
              </span>
            )}
          </button>
        </li>
      ))}
    </ul>
  );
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
  return (
    <>
      <div className="ind-kpis">
        <Kpi
          label="Horas apropriadas no período"
          value={fmtHoras(g.horas_periodo)}
          detail={
            hours
              ? `Responsável ${fmtNum(g.horas_responsavel)} h · participante ${fmtNum(g.horas_participante)} h`
              : undefined
          }
        />
        <Kpi
          label="Atendimentos em execução"
          value={fmtNum(g.atendimentos, 0)}
          detail={`${g.empresas} empresas · ${g.sem_consultor} sem consultor identificado`}
        />
        <Kpi
          label="Dentro do prazo"
          value={fmtPct(g.prazo.pct_dentro_prazo)}
          detail={`${g.prazo.atrasado} atrasados · ${g.prazo.proximo} próximos do vencimento`}
          tone={g.prazo.atrasado > 0 ? "late" : "ok"}
        />
        <Kpi
          label="Dentro da meta de horas"
          value={hours ? fmtPct(g.meta.pct_dentro_meta) : "Indisponível"}
          detail={hours ? `${g.meta.excedido} excederam · base ${g.meta.avaliaveis} com apropriação` : undefined}
          tone={g.meta.excedido > 0 ? "warn" : undefined}
        />
        <Kpi
          label="Dias com carga acima de 10 h"
          value={hours ? fmtNum(g.dias_excesso, 0) : "Indisponível"}
          detail={hours ? `${g.dias_atencao} dias entre 8 h e 10 h (atenção)` : undefined}
          tone={g.dias_excesso > 0 ? "late" : undefined}
        />
      </div>

      <Panel
        title="Evolução das horas apropriadas"
        note={data.evolucao.granularidade ? `Agrupado ${GRANULARIDADE[data.evolucao.granularidade]}` : undefined}
      >
        <EvolutionChart evolucao={data.evolucao} hoursAvailable={hours} />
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
        <Panel title={`Atendimentos atrasados (${data.atencao.atrasados_total})`} note="Maiores atrasos">
          <AttendanceList rows={data.atencao.atrasados} kind="prazo" onOpen={onOpenAttendance} />
        </Panel>
        <Panel title={`Metas de horas excedidas (${data.atencao.metas_excedidas_total})`} note="Maior consumo relativo">
          <AttendanceList rows={data.atencao.metas_excedidas} kind="meta" onOpen={onOpenAttendance} />
        </Panel>
        <Panel title={`Dias com excesso de carga (${data.atencao.excesso_carga_total})`} note="Acima de 10 h no dia (todos os grupos)">
          {data.atencao.excesso_carga.length === 0 ? (
            <p className="ind-muted">Nenhum dia acima de 10 h no período.</p>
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

function Sectors({
  data,
  onFilterGroup,
  onFilterProject,
}: {
  data: IndicadoresResp;
  onFilterGroup: (id: string) => void;
  onFilterProject: (id: string) => void;
}) {
  const [level, setLevel] = useState<"grupos" | "projetos">("grupos");
  const [showAll, setShowAll] = useState(false);
  const hours = data.disponibilidade.horas;
  const rows: SectorRow[] = useMemo(
    () =>
      level === "grupos"
        ? data.grupos.map((r) => ({ ...r, key: r.id }))
        : data.projetos.map((r) => ({ ...r, key: r.id ?? "sem-projeto" })),
    [data, level]
  );
  const sorted = useMemo(() => [...rows].sort((a, b) => b.atendimentos - a.atendimentos), [rows]);
  const chartRows = showAll ? sorted : sorted.slice(0, 12);
  const chartData = chartRows.map((r) => ({
    nome: shortName(r.nome, 30),
    nomeCompleto: r.nome,
    no_prazo: r.prazo.no_prazo,
    proximo: r.prazo.proximo,
    atrasado: r.prazo.atrasado,
    sem_prazo: r.prazo.sem_data + r.prazo.porte_pendente,
    horas: r.horas_periodo ?? 0,
  }));
  const height = Math.max(160, chartRows.length * 34 + 48);
  const highlights = sectorHighlights(rows);

  if (rows.length === 0) return <div className="empty">Nenhum atendimento no filtro selecionado.</div>;

  return (
    <>
      <div className="ind-segmented" role="tablist" aria-label="Nível de análise">
        <button type="button" role="tab" aria-selected={level === "grupos"} className={level === "grupos" ? "active" : ""} onClick={() => setLevel("grupos")}>
          Grupos
        </button>
        <button type="button" role="tab" aria-selected={level === "projetos"} className={level === "projetos" ? "active" : ""} onClick={() => setLevel("projetos")}>
          Projetos
        </button>
      </div>

      {level === "grupos" && rows.length === 1 ? (
        <p className="ind-note">Selecione mais grupos no filtro “Grupos” para comparar setores, ou use o nível Projetos.</p>
      ) : null}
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
          title={`Atendimentos por ${level === "grupos" ? "grupo" : "projeto"} e situação de prazo`}
          note={level === "grupos" ? "Grupos se sobrepõem (ex.: CPP abrange B+P e Construção); a soma das linhas pode superar o total." : undefined}
          actions={
            sorted.length > 12 ? (
              <button type="button" className="ind-btn" onClick={() => setShowAll((v) => !v)}>
                {showAll ? "Mostrar 12 maiores" : `Mostrar todos (${sorted.length})`}
              </button>
            ) : undefined
          }
        >
          <div style={{ height }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} layout="vertical" margin={{ top: 4, right: 12, bottom: 0, left: 4 }}>
                <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#dbe5eb" />
                <XAxis type="number" tick={{ fontSize: 11 }} allowDecimals={false} />
                <YAxis type="category" dataKey="nome" width={150} tick={{ fontSize: 11 }} interval={0} />
                <Tooltip labelFormatter={(_, p) => (p?.[0]?.payload as { nomeCompleto?: string })?.nomeCompleto ?? ""} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="no_prazo" name="No prazo" stackId="p" fill={COLOR.ok} />
                <Bar dataKey="proximo" name="Próximo do vencimento" stackId="p" fill={COLOR.warn} />
                <Bar dataKey="atrasado" name="Atrasado" stackId="p" fill={COLOR.late} />
                <Bar dataKey="sem_prazo" name="Sem prazo calculável" stackId="p" fill={COLOR.neutral} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
        <Panel title="Horas apropriadas no período" note="Todas as horas lançadas nos atendimentos do recorte">
          {hours ? (
            <div style={{ height }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData} layout="vertical" margin={{ top: 4, right: 12, bottom: 0, left: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#dbe5eb" />
                  <XAxis type="number" tick={{ fontSize: 11 }} />
                  <YAxis type="category" dataKey="nome" width={150} tick={{ fontSize: 11 }} interval={0} />
                  <Tooltip
                    formatter={(value) => [tooltipHoras(value), "Horas"]}
                    labelFormatter={(_, p) => (p?.[0]?.payload as { nomeCompleto?: string })?.nomeCompleto ?? ""}
                  />
                  <Bar dataKey="horas" name="Horas" fill={COLOR.resp} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <p className="ind-muted">Indisponível nesta fonte.</p>
          )}
        </Panel>
      </div>

      <Panel title={level === "grupos" ? "Comparativo entre grupos" : "Comparativo entre projetos"}>
        <div className="ind-table-wrap">
          <table className="ind-table">
            <thead>
              <tr>
                <th>{level === "grupos" ? "Grupo" : "Projeto"}</th>
                <th className="num">Atendimentos</th>
                <th className="num">Empresas</th>
                <th className="num">Horas no período</th>
                <th>Prazo</th>
                <th className="num">% atraso</th>
                <th className="num">% dentro da meta</th>
                <th className="num">Metas excedidas</th>
                <th aria-label="Ações" />
              </tr>
            </thead>
            <tbody>
              {sorted.map((r) => (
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
  return (
    <span className="ind-carga">
      {fmtNum(c.media_dia_com_apropriacao)} h · máx {fmtNum(c.max_dia?.horas)} h
      {c.dias_excesso > 0 ? <span className="badge badge-late">{c.dias_excesso} &gt;10 h</span> : null}
      {c.dias_atencao > 0 ? <span className="badge badge-warn">{c.dias_atencao} 8–10 h</span> : null}
    </span>
  );
}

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
        <Kpi label="Horas no período" value={fmtHoras(detail.horas_total)} detail={hours ? `Resp. ${fmtNum(detail.horas_responsavel)} h · part. ${fmtNum(detail.horas_participante)} h` : undefined} />
        <Kpi label="Atendimentos como responsável" value={fmtNum(detail.atendimentos_responsavel, 0)} detail={`${detail.prazo.atrasado} atrasados · ${detail.prazo.proximo} próximos`} tone={detail.prazo.atrasado > 0 ? "late" : undefined} />
        <Kpi label="Dentro da meta de horas" value={hours ? fmtPct(detail.meta.pct_dentro_meta) : "Indisponível"} detail={hours ? `${detail.meta.excedido} excederam` : undefined} />
        {detail.carga.disponivel ? (
          <Kpi
            label="Carga diária (todos os grupos)"
            value={`${fmtNum(detail.carga.media_dia_com_apropriacao)} h/dia`}
            detail={`Média nos dias com apropriação · máx ${fmtNum(detail.carga.max_dia?.horas)} h`}
            tone={detail.carga.dias_excesso > 0 ? "late" : undefined}
          />
        ) : null}
      </div>

      {hours ? (
        <div className="ind-grid-2">
          <div>
            <h3 className="ind-subtitle">Carga diária</h3>
            {carga.length === 0 ? (
              <p className="ind-muted">Sem apropriações no período.</p>
            ) : (
              <div className="ind-chart">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={carga} margin={{ top: 8, right: 8, bottom: 0, left: -8 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#dbe5eb" />
                    <XAxis dataKey="rotulo" tick={{ fontSize: 11 }} minTickGap={10} />
                    <YAxis tick={{ fontSize: 11 }} width={40} />
                    <Tooltip formatter={(value) => [tooltipHoras(value), "Horas no dia"]} labelFormatter={(_, p) => fmtDate((p?.[0]?.payload as { data?: string })?.data)} />
                    <ReferenceLine y={8} stroke={COLOR.warn} strokeDasharray="4 4" />
                    <ReferenceLine y={10} stroke={COLOR.late} strokeDasharray="4 4" />
                    <Bar dataKey="horas" name="Horas no dia">
                      {carga.map((r) => (
                        <Cell key={r.data} fill={r.situacao === "excesso" ? COLOR.late : r.situacao === "atencao" ? COLOR.warn : COLOR.resp} />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
            {detail.disponibilidade.carga_diaria_desde ? (
              <p className="ind-note">Carga completa a partir de {fmtDate(detail.disponibilidade.carga_diaria_desde)}.</p>
            ) : null}
          </div>
          <div>
            <h3 className="ind-subtitle">Horas no recorte por período</h3>
            <EvolutionChart evolucao={detail.evolucao} hoursAvailable={hours} />
          </div>
        </div>
      ) : null}

      <h3 className="ind-subtitle">
        Atendimentos sob responsabilidade ({detail.atendimentos_total})
      </h3>
      {detail.atendimentos.length === 0 ? (
        <p className="ind-muted">Nenhum atendimento sob responsabilidade estimada no filtro.</p>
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

function Employees({
  data,
  selectedId,
  onSelect,
}: {
  data: IndicadoresResp;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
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
  const chartRows = (showAll ? data.funcionarios : data.funcionarios.slice(0, 15)).map((f) => ({
    nome: shortName(f.nome),
    nomeCompleto: f.nome,
    id: f.employee_id,
    responsavel: f.horas_responsavel ?? 0,
    participante: f.horas_participante ?? 0,
  }));
  const height = Math.max(160, chartRows.length * 30 + 48);
  return (
    <>
      {hours ? (
        <Panel
          title="Horas apropriadas por funcionário"
          note="Responsável e participante separados; o total não duplica lançamentos. Horas medem esforço registrado, não produtividade."
          actions={
            data.funcionarios.length > 15 ? (
              <button type="button" className="ind-btn" onClick={() => setShowAll((v) => !v)}>
                {showAll ? "Mostrar 15 maiores" : `Mostrar todos (${data.funcionarios.length})`}
              </button>
            ) : undefined
          }
        >
          <div style={{ height }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={chartRows}
                layout="vertical"
                margin={{ top: 4, right: 12, bottom: 0, left: 4 }}
                onClick={(state) => {
                  const idx = state?.activeTooltipIndex;
                  if (idx != null && chartRows[Number(idx)]) onSelect(chartRows[Number(idx)].id);
                }}
              >
                <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#dbe5eb" />
                <XAxis type="number" tick={{ fontSize: 11 }} />
                <YAxis type="category" dataKey="nome" width={140} tick={{ fontSize: 11 }} interval={0} />
                <Tooltip
                  formatter={(value, name) => [tooltipHoras(value), name]}
                  labelFormatter={(_, p) => (p?.[0]?.payload as { nomeCompleto?: string })?.nomeCompleto ?? ""}
                />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="responsavel" name="Como responsável" stackId="h" fill={COLOR.resp} cursor="pointer" />
                <Bar dataKey="participante" name="Como participante" stackId="h" fill={COLOR.part} cursor="pointer" />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      ) : null}

      <Panel
        title="Comparativo entre funcionários"
        note="Atendimentos pela responsabilidade estimada. Carga diária considera todos os grupos, projetos e status."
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
                <th className="num">Resp.</th>
                <th className="num">Part.</th>
                <th className="num">Total</th>
                <th className="num">Atendimentos</th>
                <th>Prazo</th>
                <th className="num">Metas excedidas</th>
                <th>Carga diária (média · máx)</th>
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
                  <td className="num">{hours ? fmtNum(f.horas_responsavel) : "—"}</td>
                  <td className="num">{hours ? fmtNum(f.horas_participante) : "—"}</td>
                  <td className="num">
                    <strong>{hours ? fmtNum(f.horas_total) : "—"}</strong>
                  </td>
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
};

export default function Indicators({ groupIds, productIds, onFilterGroup, onFilterProject, onOpenEmployee }: IndicatorsProps) {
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
  }, [filtro, customInvalid]);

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
  }, [employeeId, filtro, customInvalid]);

  const currentDetail = detail && detail.employee_id === employeeId ? detail : null;

  function selectEmployee(id: string) {
    setEmployeeId(id);
    setTab("funcionarios");
  }

  function openAttendance(row: IndAtendimento) {
    if (row.responsavel_id) onOpenEmployee(row.responsavel_id, row.responsavel_nome ?? row.responsavel_id, row.atendimento_id);
  }

  const periodLabel =
    range.inicio && range.fim ? `${fmtDate(range.inicio)} a ${fmtDate(range.fim)}` : "todo o histórico disponível";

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
      <p className="ind-note">
        Horas apropriadas em {periodLabel} (America/Sao_Paulo). Atendimentos, prazos e metas refletem a posição atual.
      </p>

      {customInvalid ? <div className="banner err">A data inicial deve ser anterior ou igual à final.</div> : null}
      {error ? <div className="banner err">{error}</div> : null}
      {loading && !data ? <div className="banner info">Carregando indicadores…</div> : null}

      {data && !data.loaded ? (
        <div className="empty">
          <p>Ainda não há dados disponíveis para os indicadores.</p>
          <p>Os gráficos são exibidos após a carga de dados pela operação administrativa.</p>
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
