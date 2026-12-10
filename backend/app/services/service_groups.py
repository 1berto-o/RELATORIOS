"""Nove grupos de serviços confirmados pelo cliente (GESTOR B+P).

Fonte: classificação analítica em auditoria-sgt-dados/LATEST_CLASSIFICACAO
(classificacao-9-grupos-servicos.xlsx / RELATORIO-CLASSIFICACAO-GRUPOS.md).

Regras:
- Grupos são filtros independentes; sobreposições são intencionais.
- União ao selecionar vários grupos (sem duplicar o mesmo atendimento).
- Interseção com o filtro complementar de produtos.
- Critérios textuais são restritivos (sem falsos positivos genéricos).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable

from app.services.product_catalog import ProductInfo
from app.services.simple_store import AttendanceDetail, CompanyCard

# --- IDs provenientes da classificação validada (auditoria 2026-12-10) ---

CONSTRUCAO_PRODUCT_IDS = frozenset({"10", "15", "16", "903"})

CPP_PRODUCT_IDS = frozenset(
    {
        "10",
        "11",
        "12",
        "13",
        "14",
        "15",
        "16",
        "17",
        "18",
        "19",
        "20",
        "21",
        "22",
        "23",
        "24",
        "25",
        "26",
        "27",
        "28",
        "29",
        "31",
        "139",
        "158",
        "159",
        "160",
        "161",
        "162",
        "163",
        "164",
        "165",
        "167",
        "170",
        "171",
        "192",
        "193",
        "196",
        "203",
        "205",
        "207",
        "210",
        "211",
        "212",
        "213",
        "214",
        "215",
        "217",
        "219",
        "222",
        "223",
        "224",
        "437",
        "649",
        "867",
        "868",
        "869",
        "870",
        "871",
        "872",
        "875",
        "876",
        "879",
        "886",
        "891",
        "892",
        "893",
        "894",
        "895",
        "896",
        "897",
        "898",
        "900",
        "903",
        "904",
        "908",
        "909",
        "910",
        "911",
    }
)

BP_PRODUCT_IDS = frozenset(
    {
        "193",
        "196",
        "207",
        "210",
        "211",
        "212",
        "215",
        "867",
        "868",
        "869",
        "870",
        "871",
        "872",
        "875",
        "876",
        "891",
        "892",
        "893",
        "897",
        "898",
    }
)

POTENCIALIZEE_PRODUCT_IDS = frozenset({"900", "904"})
ENSAIOS_PRODUCT_IDS = frozenset({"55"})
LEGIS_PRODUCT_IDS = frozenset(
    {
        "30",
        "32",
        "33",
        "34",
        "35",
        "37",
        "38",
        "39",
        "40",
        "41",
        "42",
        "43",
        "44",
        "45",
        "46",
        "47",
        "48",
        "149",
        "168",
        "169",
        "172",
        "176",
        "177",
        "178",
        "179",
        "180",
        "181",
        "182",
        "183",
        "208",
        "209",
        "225",
        "227",
        "648",
        "656",
        "899",
        "902",
    }
)
SMART_FACTORY_PRODUCT_IDS = frozenset({"873", "874"})

CPP_CATEGORY = "CONSULTORIA EM PROCESSOS PRODUTIVOS"
LEGIS_CATEGORY_NEEDLE = "legislações, normas e regulamentos"

# B+P por nomenclatura (Excel / catálogo parcial), excluindo Smart Factory.
_BP_NAME_RE = re.compile(
    r"(?:\bB\s*\+\s*P\b|\bBRASIL\s+MAIS\s+PRODUTIVO\b|\bNOVO\s+B\s*\+\s*P\b)",
    re.IGNORECASE,
)
_SMART_NAME_RE = re.compile(r"SMART\s*FACTORY", re.IGNORECASE)
_POTENCIALIZEE_NAME_RE = re.compile(r"POTENCIALIZE?E", re.IGNORECASE)
_ALIANCA_TITLE_RE = re.compile(r"ALIAN[CÇ]A\s+EDUCACIONAL", re.IGNORECASE)
_NEO_TITLE_PARTNER_RE = re.compile(r"(?:NEOENERGIA|CIMATEC)", re.IGNORECASE)
_NEO_TITLE_EE_RE = re.compile(
    r"(?:EFICI[EÊ]NCIA\s+ENERG[EÉ]TICA|EFICIENCIA\s+ENERGETICA)",
    re.IGNORECASE,
)
_ENSAIOS_NAME_RE = re.compile(r"ENSAIOS\s+MEC[AÂ]NICOS", re.IGNORECASE)
_CONSTRUCAO_NAME_RE = re.compile(
    r"(?:CONSTRU[CÇ][AÃ]O\s+ENXUTA|CONSTRU[CÇ][AÃ]O\s+SUSTENT[AÁ]VEL|\bBIM\b)",
    re.IGNORECASE,
)
_EE_PRODUCT_NAME_RE = re.compile(
    r"^EFICI[EÊ]NCIA\s+ENERG[EÉ]TICA$",
    re.IGNORECASE,
)


def _fold(text: str | None) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).casefold()


@dataclass(frozen=True)
class ServiceGroupDef:
    id: str
    nome: str
    product_ids: frozenset[str]
    confianca: str
    criterio: str


SERVICE_GROUPS: tuple[ServiceGroupDef, ...] = (
    ServiceGroupDef(
        id="construcao",
        nome="Construção (Cons. Processo Produtivo)",
        product_ids=CONSTRUCAO_PRODUCT_IDS,
        confianca="provavel",
        criterio="Produtos 15/16 (exatos) e 10/903 BIM, conforme classificação validada.",
    ),
    ServiceGroupDef(
        id="cpp",
        nome="Consultoria em processo produtivos",
        product_ids=CPP_PRODUCT_IDS,
        confianca="provavel",
        criterio=(
            "Categoria SGT «CONSULTORIA EM PROCESSOS PRODUTIVOS» "
            f"({len(CPP_PRODUCT_IDS)} produtos). Sobreposições com outros grupos são intencionais."
        ),
    ),
    ServiceGroupDef(
        id="bp",
        nome="B+P (Cons. Processo Produtivo)",
        product_ids=BP_PRODUCT_IDS,
        confianca="exata",
        criterio="Produtos B+P / Brasil Mais Produtivo (exclui Smart Factory).",
    ),
    ServiceGroupDef(
        id="potencializee",
        nome="Proj. Potencializee",
        product_ids=POTENCIALIZEE_PRODUCT_IDS,
        confianca="exata",
        criterio="Produtos 900 e 904 (POTENCIALIZEE).",
    ),
    ServiceGroupDef(
        id="neoenergia_cimatec",
        nome="Proj. Eficien. Energ. Cimatec Neoenergia",
        product_ids=frozenset({"31"}),
        confianca="provavel",
        criterio=(
            "Produto 31 (EFICIÊNCIA ENERGÉTICA) e título com "
            "(Neoenergia|Cimatec) + eficiência energética. "
            "Não classifica menções isoladas a Cimatec/Neoenergia."
        ),
    ),
    ServiceGroupDef(
        id="ensaios",
        nome="Construção Civil (Ensaios)",
        product_ids=ENSAIOS_PRODUCT_IDS,
        confianca="provavel",
        criterio="Produto 55 ENSAIOS MECÂNICOS.",
    ),
    ServiceGroupDef(
        id="alianca_educacional",
        nome="Aliança Educacional (PD&I em Produtos)",
        product_ids=frozenset({"119"}),
        confianca="provavel",
        criterio="Título contendo «ALIANÇA EDUCACIONAL» (produto observado: 119).",
    ),
    ServiceGroupDef(
        id="legis_normas",
        nome="Consultoria atend. Legis. Normas Reg.",
        product_ids=LEGIS_PRODUCT_IDS,
        confianca="exata",
        criterio="Categoria de consultoria a legislações, normas e regulamentos técnicos.",
    ),
    ServiceGroupDef(
        id="smart_factory",
        nome="Smart Factory (PD&I em Produtos)",
        product_ids=SMART_FACTORY_PRODUCT_IDS,
        confianca="exata",
        criterio="Produtos 873 e 874 (NOVO B+P SMART FACTORY).",
    ),
)

GROUPS_BY_ID: dict[str, ServiceGroupDef] = {g.id: g for g in SERVICE_GROUPS}
DEFAULT_SELECTED_GROUP_IDS: tuple[str, ...] = ("bp",)

# Hierarquia gerencial declarativa (não altera a álgebra de filtros).
# CPP é guarda-chuva de B+P, Construção, Potencializee e Neoenergia/Cimatec.
GROUP_PARENT_ID: dict[str, str | None] = {
    "construcao": "cpp",
    "cpp": None,
    "bp": "cpp",
    "potencializee": "cpp",
    "neoenergia_cimatec": "cpp",
    "ensaios": None,
    "alianca_educacional": None,
    "legis_normas": None,
    "smart_factory": None,
}
GROUP_ROLE: dict[str, str] = {
    "construcao": "especifico",
    "cpp": "guarda_chuva",
    "bp": "especifico",
    "potencializee": "especifico",
    "neoenergia_cimatec": "especifico",
    "ensaios": "especifico",
    "alianca_educacional": "especifico",
    "legis_normas": "especifico",
    "smart_factory": "especifico",
}


def known_group_ids() -> set[str]:
    return set(GROUPS_BY_ID)


def default_selected_group_ids() -> list[str]:
    return list(DEFAULT_SELECTED_GROUP_IDS)


def _product_in_category(product: ProductInfo | None, category_fold: str) -> bool:
    if not product or not product.categoria:
        return False
    return category_fold in _fold(product.categoria)


def attendance_matches_group(
    attendance: AttendanceDetail,
    group: ServiceGroupDef,
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> bool:
    """Avalia se um atendimento pertence ao grupo (critérios reproduzíveis)."""
    pid = attendance.produto_id
    nome = attendance.produto_nacional or ""
    titulo = attendance.titulo or ""
    product = (products_by_id or {}).get(pid) if pid else None

    if group.id == "neoenergia_cimatec":
        if pid != "31" and not _EE_PRODUCT_NAME_RE.match(nome.strip()):
            return False
        return bool(_NEO_TITLE_PARTNER_RE.search(titulo) and _NEO_TITLE_EE_RE.search(titulo))

    if group.id == "alianca_educacional":
        return bool(_ALIANCA_TITLE_RE.search(titulo))

    if group.id == "bp":
        if pid and pid in BP_PRODUCT_IDS:
            return True
        if _SMART_NAME_RE.search(nome):
            return False
        return bool(_BP_NAME_RE.search(nome))

    if group.id == "smart_factory":
        if pid and pid in SMART_FACTORY_PRODUCT_IDS:
            return True
        return bool(_SMART_NAME_RE.search(nome))

    if group.id == "potencializee":
        if pid and pid in POTENCIALIZEE_PRODUCT_IDS:
            return True
        return bool(_POTENCIALIZEE_NAME_RE.search(nome))

    if group.id == "ensaios":
        if pid and pid in ENSAIOS_PRODUCT_IDS:
            return True
        return bool(_ENSAIOS_NAME_RE.search(nome))

    if group.id == "construcao":
        if pid and pid in CONSTRUCAO_PRODUCT_IDS:
            return True
        return bool(_CONSTRUCAO_NAME_RE.search(nome))

    if group.id == "cpp":
        if pid and pid in CPP_PRODUCT_IDS:
            return True
        if _product_in_category(product, _fold(CPP_CATEGORY)):
            return True
        # Excel / catálogo parcial: produtos B+P, Potencializee e Construção são CPP.
        if attendance_matches_group(
            attendance,
            GROUPS_BY_ID["bp"],
            products_by_id=products_by_id,
        ):
            return True
        if attendance_matches_group(
            attendance,
            GROUPS_BY_ID["potencializee"],
            products_by_id=products_by_id,
        ):
            return True
        if attendance_matches_group(
            attendance,
            GROUPS_BY_ID["construcao"],
            products_by_id=products_by_id,
        ):
            return True
        if _EE_PRODUCT_NAME_RE.match(nome.strip()):
            return True
        return False

    if group.id == "legis_normas":
        if pid and pid in LEGIS_PRODUCT_IDS:
            return True
        return _product_in_category(product, _fold(LEGIS_CATEGORY_NEEDLE))

    if pid and pid in group.product_ids:
        return True
    return False


def attendance_matches_any_group(
    attendance: AttendanceDetail,
    group_ids: Iterable[str],
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> bool:
    for gid in group_ids:
        group = GROUPS_BY_ID.get(gid)
        if group and attendance_matches_group(
            attendance, group, products_by_id=products_by_id
        ):
            return True
    return False


def attendance_is_eligible(
    attendance: AttendanceDetail,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> bool:
    """Única regra de elegibilidade compartilhada por contagem e listagem.

    - selected_* is None → sem filtro naquele eixo
    - selected_* is empty set → nenhum atendimento elegível
    - grupos: união (OR); produtos: interseção (AND) com o eixo de grupos
    """
    if selected_group_ids is not None and len(selected_group_ids) == 0:
        return False
    if selected_product_ids is not None and len(selected_product_ids) == 0:
        return False
    if selected_group_ids is not None:
        if not attendance_matches_any_group(
            attendance, selected_group_ids, products_by_id=products_by_id
        ):
            return False
    if selected_product_ids is not None:
        if attendance.produto_id is None or attendance.produto_id not in selected_product_ids:
            return False
    return True


def iter_eligible_attendances(
    companies_by_employee: dict[str, list[CompanyCard]],
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> Iterable[AttendanceDetail]:
    """Atendimentos únicos que a listagem exibiria com os mesmos filtros."""
    if selected_group_ids is not None and len(selected_group_ids) == 0:
        return
    if selected_product_ids is not None and len(selected_product_ids) == 0:
        return
    seen: set[str] = set()
    for attendance in iter_unique_attendances(companies_by_employee):
        if attendance.atendimento_id in seen:
            continue
        if not attendance_is_eligible(
            attendance,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id,
        ):
            continue
        seen.add(attendance.atendimento_id)
        yield attendance


def count_eligible_attendances(
    companies_by_employee: dict[str, list[CompanyCard]],
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None = None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> int:
    return sum(
        1
        for _ in iter_eligible_attendances(
            companies_by_employee,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id,
        )
    )


def product_counts_for_scope(
    companies_by_employee: dict[str, list[CompanyCard]],
    *,
    selected_group_ids: set[str] | None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> dict[str, int]:
    """Contagem por produto_id no mesmo conjunto elegível da listagem (sem filtro de produto)."""
    counts: dict[str, int] = {}
    for attendance in iter_eligible_attendances(
        companies_by_employee,
        selected_group_ids=selected_group_ids,
        selected_product_ids=None,
        products_by_id=products_by_id,
    ):
        pid = attendance.produto_id
        if not pid:
            continue
        counts[pid] = counts.get(pid, 0) + 1
    return counts


def filter_companies_by_groups_and_products(
    companies: list[CompanyCard],
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> list[CompanyCard]:
    """Aplica união de grupos e interseção com produtos (mesma regra de contagem)."""
    if selected_group_ids is not None and len(selected_group_ids) == 0:
        return []
    if selected_product_ids is not None and len(selected_product_ids) == 0:
        return []

    result: list[CompanyCard] = []
    for company in companies:
        kept: list[AttendanceDetail] = []
        seen: set[str] = set()
        for a in company.atendimentos:
            if a.atendimento_id in seen:
                continue
            if not attendance_is_eligible(
                a,
                selected_group_ids=selected_group_ids,
                selected_product_ids=selected_product_ids,
                products_by_id=products_by_id,
            ):
                continue
            seen.add(a.atendimento_id)
            kept.append(a)
        if not kept:
            continue
        result.append(
            CompanyCard(
                company_key=company.company_key,
                nome=company.nome,
                porte=company.porte,
                shared=company.shared,
                atendimentos=list(kept),
                cnpj=company.cnpj,
                cliente_id=company.cliente_id,
            )
        )
    return result


def count_attendances_for_group(
    companies_by_employee: dict[str, list[CompanyCard]],
    group_id: str,
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> int:
    """Contagem única de atendimentos do grupo (= listagem com só esse grupo)."""
    if group_id not in GROUPS_BY_ID:
        return 0
    return count_eligible_attendances(
        companies_by_employee,
        selected_group_ids={group_id},
        selected_product_ids=None,
        products_by_id=products_by_id,
    )


def groups_for_product(product: ProductInfo) -> list[ServiceGroupDef]:
    """Associa um produto do catálogo aos grupos oficiais.

    Usa os mesmos critérios documentados. Para grupos que dependem do título do
    atendimento (Neoenergia/Cimatec e Aliança Educacional), a associação no
    catálogo segue apenas os product_ids da classificação validada — a filtragem
    de atendimentos continua exigindo o título.
    """
    probe = AttendanceDetail(
        atendimento_id="_catalog",
        porte=None,
        data_execucao=None,
        produto_nacional=product.nome,
        produto_id=product.id,
        titulo="",
    )
    products_by_id = {product.id: product}
    matched: list[ServiceGroupDef] = []
    for group in SERVICE_GROUPS:
        if group.id in {"neoenergia_cimatec", "alianca_educacional"}:
            if product.id in group.product_ids:
                matched.append(group)
            continue
        if attendance_matches_group(probe, group, products_by_id=products_by_id):
            matched.append(group)
    return matched


def groups_for_attendance(
    attendance: AttendanceDetail,
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> list[ServiceGroupDef]:
    """Grupos oficiais do atendimento (critérios completos, inclusive título)."""
    return [
        group
        for group in SERVICE_GROUPS
        if attendance_matches_group(attendance, group, products_by_id=products_by_id)
    ]


def iter_unique_attendances(
    companies_by_employee: dict[str, list[CompanyCard]],
) -> Iterable[AttendanceDetail]:
    seen: set[str] = set()
    for companies in companies_by_employee.values():
        for company in companies:
            for attendance in company.atendimentos:
                if attendance.atendimento_id in seen:
                    continue
                seen.add(attendance.atendimento_id)
                yield attendance


def count_unclassified_attendances(
    companies_by_employee: dict[str, list[CompanyCard]],
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> int:
    """Atendimentos elegíveis que não caem em nenhum dos nove grupos."""
    total = 0
    for attendance in iter_unique_attendances(companies_by_employee):
        if not groups_for_attendance(attendance, products_by_id=products_by_id):
            total += 1
    return total


def products_for_group(
    group_id: str,
    products: list[ProductInfo],
    companies_by_employee: dict[str, list[CompanyCard]],
    *,
    products_by_id: dict[str, ProductInfo] | None = None,
    include_zero: bool = False,
) -> list[dict]:
    """Projetos com atendimentos no grupo (mesma elegibilidade da listagem)."""
    group = GROUPS_BY_ID.get(group_id)
    if not group:
        return []
    by_id = products_by_id or {p.id: p for p in products}
    counts = product_counts_for_scope(
        companies_by_employee,
        selected_group_ids={group_id},
        products_by_id=by_id,
    )

    catalog = {p.id: p for p in products}
    items: list[dict] = []
    candidate_ids = set(counts)
    if include_zero:
        for product in products:
            if group.id in {"neoenergia_cimatec", "alianca_educacional"}:
                if product.id in group.product_ids:
                    candidate_ids.add(product.id)
            elif group in groups_for_product(product):
                candidate_ids.add(product.id)

    for pid in candidate_ids:
        product = catalog.get(pid) or by_id.get(pid)
        if product is None:
            items.append(
                {
                    "id": pid,
                    "nome": f"Produto {pid}",
                    "atendimentos_count": counts.get(pid, 0),
                    "multi_grupo": False,
                    "grupo_ids": [group_id],
                }
            )
            continue
        count = counts.get(pid, 0)
        if count <= 0 and not include_zero:
            continue
        group_defs = groups_for_product(product)
        items.append(
            {
                "id": product.id,
                "nome": product.nome,
                "atendimentos_count": count,
                "multi_grupo": len(group_defs) > 1,
                "grupo_ids": [g.id for g in group_defs],
            }
        )
    items.sort(key=lambda x: (-int(x["atendimentos_count"]), str(x["nome"])))
    return items


def group_to_dict(
    group: ServiceGroupDef,
    *,
    atendimentos_count: int = 0,
    produtos: list[dict] | None = None,
) -> dict:
    payload = {
        "id": group.id,
        "nome": group.nome,
        "product_ids": sorted(group.product_ids, key=lambda x: int(x) if x.isdigit() else x),
        "confianca": group.confianca,
        "criterio": group.criterio,
        "atendimentos_count": atendimentos_count,
        "parent_id": GROUP_PARENT_ID.get(group.id),
        "papel": GROUP_ROLE.get(group.id, "especifico"),
    }
    if produtos is not None:
        payload["produtos"] = produtos
        payload["produtos_count"] = len(produtos)
    return payload


def product_with_groups_dict(product: ProductInfo) -> dict:
    """Serializa o produto preservando o nome original e anexando os grupos."""
    groups = groups_for_product(product)
    payload = {
        "id": product.id,
        "nome": product.nome,
        "isativo": product.isativo,
        "isbasenacional": product.isbasenacional,
        "codigodn": product.codigodn,
        "categoria": product.categoria,
        "atendimentos_count": product.atendimentos_count,
        "source": product.source,
        "grupos": [{"id": g.id, "nome": g.nome} for g in groups],
        "multi_grupo": len(groups) > 1,
    }
    return payload
