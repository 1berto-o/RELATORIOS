"""Catálogo e filtro de produtos nacionais (SGT + Excel)."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import asdict, dataclass
from typing import Any


# Seleção inicial histórica (Manufatura Enxuta + Eficiência Energética).
DEFAULT_PRODUCT_IDS = {869, 870}
DEFAULT_PRODUCT_NAMES = (
    "NOVO B+P MANUFATURA ENXUTA",
    "NOVO B+P EFICIÊNCIA ENERGÉTICA",
)


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == ""


def _text(v: Any) -> str | None:
    if _blank(v):
        return None
    text = str(v).strip()
    return text or None


def norm_product(v: Any) -> str | None:
    """Normaliza nome de produto: trim, colapsa espaços e casefold."""
    text = _text(v)
    if not text:
        return None
    text = re.sub(r"\s+", " ", text).strip()
    return text.casefold() or None


@dataclass(frozen=True)
class ProductInfo:
    id: str
    nome: str
    isativo: bool | None = None
    isbasenacional: bool | None = None
    codigodn: str | None = None
    categoria: str | None = None
    atendimentos_count: int = 0
    source: str = "sgt"  # sgt | excel | attendance


def product_id_str(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(int(value))
    except (TypeError, ValueError):
        text = str(value).strip()
        return text or None


def excel_product_id(nome: str) -> str:
    """ID estável quando a planilha não traz id numérico de produto."""
    norm = norm_product(nome)
    if not norm:
        raise ValueError("Nome de produto vazio.")
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    slug = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")[:48] or "produto"
    return f"xlsx:{slug}-{digest}"


def parse_produto_nacional_row(row: dict[str, Any]) -> ProductInfo | None:
    """Normaliza um registo de GET /integracao-produto-nacional."""
    pid = product_id_str(row.get("id"))
    if not pid:
        return None
    nome = None
    for key in ("descricao", "nome"):
        raw = row.get(key)
        if raw is not None and str(raw).strip():
            nome = re.sub(r"\s+", " ", str(raw).strip())
            break
    if not nome:
        return None

    def _bool(v: Any) -> bool | None:
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return bool(v)
        text = str(v).strip().casefold()
        if text in {"true", "1", "sim", "yes"}:
            return True
        if text in {"false", "0", "nao", "não", "no"}:
            return False
        return None

    codigodn = row.get("codigodn")
    categoria = None
    cat_obj = row.get("produtocategoria")
    if isinstance(cat_obj, dict):
        raw_cat = cat_obj.get("descricao") or cat_obj.get("nome")
        if raw_cat is not None and str(raw_cat).strip():
            categoria = re.sub(r"\s+", " ", str(raw_cat).strip())
    return ProductInfo(
        id=pid,
        nome=nome,
        isativo=_bool(row.get("isativo")),
        isbasenacional=_bool(row.get("isbasenacional")),
        codigodn=str(codigodn).strip() if codigodn is not None and str(codigodn).strip() else None,
        categoria=categoria,
        source="sgt",
    )


def default_selected_ids(products: list[ProductInfo]) -> list[str]:
    by_id = {p.id for p in products}
    selected = [str(i) for i in sorted(DEFAULT_PRODUCT_IDS) if str(i) in by_id]
    if selected:
        return selected
    # Fallback por nome (Excel / catálogo parcial).
    norms = {norm_product(n) for n in DEFAULT_PRODUCT_NAMES}
    return [p.id for p in products if norm_product(p.nome) in norms]


def product_to_dict(p: ProductInfo) -> dict[str, Any]:
    return asdict(p)
