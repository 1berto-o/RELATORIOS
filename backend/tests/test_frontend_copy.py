"""Garante remoção dos textos redundantes especificados na UI."""

from __future__ import annotations

from pathlib import Path


def test_app_tsx_without_redundant_copy():
    app = Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.tsx"
    content = app.read_text(encoding="utf-8")

    assert "Acompanhamento operacional de prazos" not in content
    assert "Planilha:" not in content
    assert "Ver empresas em execução" not in content
    assert "Nenhuma planilha carregada — importe o Excel para consultar." not in content

    assert "Hierarquia gerencial: grupos oficiais" not in content
    assert "Limpar filtros" in content
    assert "restaura grupos e projetos iniciais" not in content
    assert "Listagem e contagens usam o mesmo conjunto elegível" not in content
    assert "Grupos: todos (união)" not in content
    assert "consultant-card" in content
    assert "Consultores" in content
    assert "group-project-map" in content
    assert "project-chip" in content
    assert 'Empresas em execução"' not in content
    assert ">Empresas em execução<" not in content
    # Operações administrativas saíram da interface pública (ferramenta administrativa local).
    assert "Importar planilha Excel" not in content
    assert "Sincronizar SGT" not in content
    assert "importExcel" not in content and "syncSgt" not in content
    assert "Após reinícios do servidor" not in content
    assert "empresas_count" in content
    assert "horas_responsavel" in content and "horas_participante" in content
    assert "formatCnpj" in content
    assert "company-cnpj" in content
    assert 'label="Projetos"' in content
    assert "showProjectGroupLabels" in content
    assert "Pesquisar projeto ou CR..." in content
    assert 'className="meta-label">Projeto<' in content or ">Projeto<" in content
    assert "product-option-groups" in content
    assert "a.grupos" in content
    assert "nao_classificado" in content
    assert "selectProjectChip" in content
    assert "scopedProductIds" in content
    assert "incompatibleProjectSelection" in content
    assert "atendimento-hours" in content
    assert "Meta (atendimento)" in content
    assert "consultant-metrics" in content
    assert "Horas apropriadas no filtro atual" in content
    assert "Recorte {" not in content
    assert "consultant-segment-hint" not in content
    assert "hoursSituacaoClass" in content
    assert "card-grid consultants" in content
    assert "sortCompaniesByIrregularity" in content
    assert "name-alerta-vermelho" in content
    assert "name-alerta-amarelo" in content
    irreg = (
        Path(__file__).resolve().parents[2] / "frontend" / "src" / "irregularity.ts"
    ).read_text(encoding="utf-8")
    assert "attendanceRemainingDays" in irreg
    assert "sortAttendancesByDeliveryOrder" in irreg
    assert "sb.ratio !== sa.ratio" not in irreg
    assert "Math.min" in irreg
    # goBack limpa seleção e pesquisa, preservando grupos/projetos.
    assert "function goBack()" in content
    go_back = content.split("function goBack()", 1)[1].split("function ", 1)[0]
    assert "setSelectedEmployeeId(null)" in go_back
    assert 'setQuery("")' in go_back
    assert "setSelectedGroupIds" not in go_back
    assert "setSelectedProductIds" not in go_back


def test_frontend_limpeza_e_nomenclatura_cr_consultor():
    src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    app = (src / "App.tsx").read_text(encoding="utf-8")
    indicators = (src / "Indicators.tsx").read_text(encoding="utf-8")
    both = app + indicators

    # Textos removidos a pedido do cliente (inclusive variações com a mesma finalidade).
    assert "Responsável estimado" not in both
    assert "responsável estimado" not in both
    assert "manager-strip" not in app
    assert "projetos no escopo" not in app
    assert "atendimentos no filtro" not in app
    assert "sem classificação" not in app
    assert "h no escopo" not in app
    assert "sob CPP" not in app
    assert "guarda-chuva" not in app

    # Nomenclatura dos filtros.
    assert 'label="CR"' in app
    assert 'label="Grupos"' not in app
    assert ">Consultor<" in app
    assert "Funcionário / Consultor" not in both
    assert '"Funcionários"' not in indicators


def test_indicadores_sem_grafico_de_evolucao_e_textos_redundantes():
    src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    indicators = (src / "Indicators.tsx").read_text(encoding="utf-8")
    css = (src / "styles.css").read_text(encoding="utf-8")

    # Gráfico "Evolução das horas apropriadas" / "Horas por período" removido da interface.
    assert "Evolução das horas apropriadas" not in indicators
    assert "Horas por período" not in indicators
    assert "EvolutionChart" not in indicators
    assert "LineChart" not in indicators
    assert ".ind-trend" not in css
    assert ".ind-chart-mini" not in css

    # Textos redundantes nos cards da visão geral.
    assert "sem consultor identificado" not in indicators
    assert "com apropriação`" not in indicators
    assert "Horas e participação no total" not in indicators


def test_area_financeiro_separa_conceitos_sem_valores_inexistentes():
    src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    app = (src / "App.tsx").read_text(encoding="utf-8")
    fin = (src / "Financeiro.tsx").read_text(encoding="utf-8")

    assert 'lazy(() => import("./Financeiro"))' in app
    assert 'setView("financeiro")' in app
    assert "Receita registrada no período" in fin
    assert "Receita estimada" in fin
    # Recebimentos/pendências não são fornecidos pela API: só aparecem como limitação.
    assert 'label="Recebido' not in fin and 'label="Valor pendente' not in fin
    assert "não são estimados" in fin


def test_mobile_css_single_consultant_column():
    css = (
        Path(__file__).resolve().parents[2] / "frontend" / "src" / "styles.css"
    ).read_text(encoding="utf-8")
    assert "@media (max-width: 767px)" in css
    mobile = css.split("@media (max-width: 767px)", 1)[1].split("@media (min-width: 768px)", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr)" in mobile
    assert ".card-grid.consultants" in mobile
    # Desktop multi-col preservado a partir de 768px (sem regra 2-col em 480px).
    assert "@media (min-width: 768px)" in css
    assert "@media (min-width: 1100px)" in css
    desktop_768 = css.split("@media (min-width: 768px)", 1)[1].split(
        "@media (min-width: 1100px)", 1
    )[0]
    assert "repeat(3, minmax(0, 1fr))" in desktop_768
    assert "@media (min-width: 480px)" not in css
