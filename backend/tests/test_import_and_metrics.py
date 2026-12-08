"""Testes legados de métricas/DB desativados na consulta simplificada."""

import pytest

pytestmark = pytest.mark.skip(reason="Fluxo simplificado em memória — ver test_simple_consulta.py")
