#########################
# KEGG Service - 版本信息、分页查询、详情和条目关系
# 说明:
#   - 只读查询独立参考库（RefdbSessionDep），数据由 tools/refdb_sync.py 导入
#   - 语义对齐 https://www.kegg.jp/kegg/rest/keggapi.html：
#       关键词用 + 连接表示同时满足（双引号内为一个整体），匹配 ID 与名称类字段；
#       formula 为元素顺序无关的部分匹配（按组分比对，口径已用官方接口实测核对）；
#       exact_mass / mol_weight 按查询的小数位四舍五入，a-b 为闭区间
#   - 解析函数只抛 ValueError（便于单测），在这里统一转成 400；查询全部用方言无关的写法
#########################
from __future__ import annotations

import os
import re
from collections import defaultdict
from decimal import Decimal
from logging import getLogger
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from api_services.refdb_file_service import build_data_file_path, stat_data_file
from database.refdb import refdb_data_root
from models.kegg_models import (
    KeggBriteEntry,
    KeggBriteInDB,
    KeggBriteNodeInDB,
    KeggBritePath,
    KeggCompoundBriteInDB,
    KeggCompoundEntry,
    KeggCompoundInDB,
    KeggCompoundPathwayInDB,
    KeggCompoundReactionInDB,
    KeggFindItem,
    KeggEntry,
    KeggInfo,
    KeggLink,
    KeggLinkResponse,
    KeggPage,
    KeggPathwayEntry,
    KeggPathwayImage,
    KeggPathwayImageInDB,
    KeggPathwayInDB,
    KeggReactionEntry,
    KeggReactionInDB,
    KeggReactionPathwayInDB,
    KeggRef,
    KeggReleaseInDB,
)

logger = getLogger(__name__)

KEGG_DATASET = "kegg"  # 版本目录前缀：{refdb.data_root}/kegg-<版本>/

# 库名与官方缩写
DATABASES = {
    "compound": "compound",
    "cpd": "compound",
    "reaction": "reaction",
    "rn": "reaction",
    "pathway": "pathway",
    "path": "pathway",
    "brite": "brite",
    "br": "brite",
}
MASS_OPTIONS = ("exact_mass", "mol_weight")
MAX_BRITE_DEPTH = 64  # 回溯 BRITE 父节点的上限（实际最深 24 层），防御环
IMAGE_ROOT = "raw"  # 通路图在版本目录的 raw/ 下

# 条目 ID 规则：(库名, 正则, 规范前缀)；大小写不敏感，输出统一成官方写法
_ENTRY_RULES = (
    ("compound", re.compile(r"[Cc]([0-9]{5})"), "C"),
    ("reaction", re.compile(r"[Rr]([0-9]{5})"), "R"),
    ("pathway", re.compile(r"[Mm][Aa][Pp]([0-9]{5})"), "map"),
    ("brite", re.compile(r"[Bb][Rr]([0-9]{5})"), "br"),
)
_ELEMENT = re.compile(r"([A-Z][a-z]?)([0-9]*)")
# 分子式的组分边界："." 分隔盐 / 水合物的各部分，括号里是聚合物的重复单元等
_FORMULA_COMPONENT_SEPARATORS = re.compile(r"[.()]")
_MASS_QUERY = re.compile(r"([0-9]+(?:\.[0-9]+)?)(?:-([0-9]+(?:\.[0-9]+)?))?")


#########################
# 解析（纯函数，只抛 ValueError）
#########################
def database_of(name: str) -> str | None:
    """库名或官方缩写 → 规范库名；不认识返回 None"""
    return DATABASES.get(name.strip().lower())


def parse_entry(raw: str) -> tuple[str, str]:
    """单个条目 → (库名, 规范 ID)；允许官方前缀（cpd:C00031、path:map00010、rn:R00001、br:br08001）"""
    value = raw.strip()
    prefix_database = None
    if ":" in value:
        prefix, value = value.split(":", 1)
        prefix_database = database_of(prefix)
        if prefix_database is None:
            raise ValueError(f"unsupported entry prefix: {prefix!r}")
        value = value.strip()
    for database, pattern, canonical_prefix in _ENTRY_RULES:
        match = pattern.fullmatch(value)
        if match is None:
            continue
        if prefix_database is not None and prefix_database != database:
            raise ValueError(f"entry prefix does not match its ID: {raw!r}")
        return database, f"{canonical_prefix}{match.group(1)}"
    raise ValueError(f"unrecognized entry ID {raw!r} (supported: C00001, R00001, map00010, br08001)")


def parse_keywords(query: str) -> list[str]:
    """+ 分隔多个关键词（同时满足）；双引号内视为一个整体（其中的 + 与空格保留）"""
    terms: list[str] = []
    buffer: list[str] = []
    quoted = False
    for char in query:
        if char == '"':
            quoted = not quoted
        elif char == "+" and not quoted:
            terms.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
    terms.append("".join(buffer))
    return [term.strip() for term in terms if term.strip()]


def parse_formula_query(query: str) -> dict[str, int]:
    """查询分子式 → 元素计数；只允许"元素符号 + 个数"的串（如 C6H12O6、O5C7）"""
    counts: dict[str, int] = {}
    position = 0
    text = query.strip()
    for match in _ELEMENT.finditer(text):
        if match.start() != position:
            break
        number = int(match.group(2) or 1)
        if number == 0:
            raise ValueError(f"invalid formula {query!r}: element count must be positive")
        counts[match.group(1)] = counts.get(match.group(1), 0) + number
        position = match.end()
    if position != len(text) or not counts:
        raise ValueError(f"invalid formula {query!r} (expected element symbols with counts, e.g. C6H12O6)")
    return counts


def formula_components(formula: str) -> list[frozenset[tuple[str, int]]]:
    """化合物分子式 → 各组分的 (元素, 个数) 集合

    按 "." 与括号拆成组分（C2H4NO2R(C2H2NOR)n → C2H4NO2R、C2H2NOR；MgSO4. 7H2O → MgSO4、H2O），
    组分内逐个记录"元素 + 个数"，不跨组分累加；倍数、n、空格、电荷等非元素字符忽略
    """
    components: list[frozenset[tuple[str, int]]] = []
    for part in _FORMULA_COMPONENT_SEPARATORS.split(formula):
        tokens = frozenset((element, int(number or 1)) for element, number in _ELEMENT.findall(part))
        if tokens:
            components.append(tokens)
    return components


def formula_matches(components: list[frozenset[tuple[str, int]]], query: dict[str, int]) -> bool:
    """官方语义的"部分匹配"：某一个组分里，查询的每个元素都出现且个数相同（其它元素不限，顺序无关）

    与官方 find/compound/<formula>/formula 实测一致：C2H2NOR 命中 C2H4NO2R(C2H2NOR)n；
    C6H12O6 不命中 H2O(C6H10O5)n（元素分散在不同组分，累加凑出来的不算）
    """
    wanted = frozenset(query.items())
    return any(wanted <= component for component in components)


def formula_is_exact(components: list[frozenset[tuple[str, int]]], query: dict[str, int]) -> bool:
    """分子式与查询完全相同：只有一个组分，且元素与个数一一对应"""
    return components == [frozenset(query.items())]


def parse_mass_query(query: str) -> tuple[float, float, bool]:
    """质量查询 → (下限, 上限, 上限是否包含)。

    单值按查询的小数位四舍五入：174.05 → 174.045 ≤ x < 174.055；a-b 为闭区间：300 ≤ x ≤ 310
    """
    match = _MASS_QUERY.fullmatch(query.strip())
    if match is None:
        raise ValueError(f"invalid mass {query!r} (expected 174.05 or 300-310)")
    low_text, high_text = match.groups()
    if high_text is not None:
        low, high = Decimal(low_text), Decimal(high_text)
        if low > high:
            raise ValueError(f"invalid mass range {query!r}: lower bound exceeds upper bound")
        return float(low), float(high), True
    value = Decimal(low_text)
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)  # 正则保证了是有限小数
    half = Decimal(5).scaleb(exponent - 1)
    return float(value - half), float(value + half), False


def split_names(value: str) -> list[str]:
    """'; ' 连接的名称串 → 列表"""
    return [name.strip() for name in value.split(";") if name.strip()]


def first_name(value: str) -> str:
    names = split_names(value)
    return names[0] if names else ""


async def get_info(session: AsyncSession) -> KeggInfo:
    release = (
        await session.exec(select(KeggReleaseInDB).order_by(col(KeggReleaseInDB.imported_at).desc()).limit(1))
    ).first()
    if release is None:
        raise HTTPException(503, "KEGG database is not loaded")
    return KeggInfo(
        database="kegg",
        version=release.version,
        built_at=release.built_at,
        imported_at=release.imported_at,
        entries={key: int(value) for key, value in (release.counts or {}).items()},
        upstream_release=release.upstream_release,
    )


#########################
# List and search
#########################
def _compound_find_item(row: Any) -> KeggFindItem:
    return KeggFindItem(id=row[0], name=row[1], formula=row[2], exact_mass=row[3], mol_weight=row[4])


_COMPOUND_FIND_COLUMNS = (
    KeggCompoundInDB.id,
    KeggCompoundInDB.name,
    KeggCompoundInDB.formula,
    KeggCompoundInDB.exact_mass,
    KeggCompoundInDB.mol_weight,
)


async def _find_keywords(
    session: AsyncSession, database: str, terms: list[str], offset: int, limit: int
) -> list[KeggFindItem]:
    """每个关键词在 ID 或名称类字段里出现（不区分大小写，LIKE 通配符已转义），多个关键词同时满足"""

    def matches_all(fields: list[Any]) -> list[Any]:
        return [or_(*[col(field).contains(term, autoescape=True) for field in fields]) for term in terms]

    if database == "compound":
        stmt = (
            select(*_COMPOUND_FIND_COLUMNS)
            .where(*matches_all([KeggCompoundInDB.id, KeggCompoundInDB.synonyms]))
            .order_by(KeggCompoundInDB.id)
        )
        return [_compound_find_item(row) for row in (await session.exec(stmt.offset(offset).limit(limit))).all()]
    if database == "reaction":
        stmt = (
            select(KeggReactionInDB.id, KeggReactionInDB.name)
            .where(*matches_all([KeggReactionInDB.id, KeggReactionInDB.name, KeggReactionInDB.definition]))
            .order_by(KeggReactionInDB.id)
        )
        return [KeggFindItem(id=row[0], name=first_name(row[1])) for row in (await session.exec(stmt.offset(offset).limit(limit))).all()]
    if database == "pathway":
        stmt = (
            select(KeggPathwayInDB.id, KeggPathwayInDB.name)
            .where(*matches_all([KeggPathwayInDB.id, KeggPathwayInDB.name]))
            .order_by(KeggPathwayInDB.id)
        )
        return [KeggFindItem(id=row[0], name=row[1]) for row in (await session.exec(stmt.offset(offset).limit(limit))).all()]
    stmt = (
        select(KeggBriteInDB.id, KeggBriteInDB.name, KeggBriteInDB.title)
        .where(*matches_all([KeggBriteInDB.id, KeggBriteInDB.name, KeggBriteInDB.title]))
        .order_by(KeggBriteInDB.id)
    )
    return [KeggFindItem(id=row[0], name=row[1] or row[2]) for row in (await session.exec(stmt.offset(offset).limit(limit))).all()]


async def _find_formula(
    session: AsyncSession, query: dict[str, int], offset: int, limit: int
) -> list[KeggFindItem]:
    """分子式部分匹配：SQL 按"元素+个数"片段粗筛，再按组分逐条精确比对；完全相同的排在最前

    粗筛是必要条件（宁多勿漏）：命中的组分里每个 (元素, 个数) 都以 C6 / N 这样的片段原样出现在分子式串里；
    LIKE 不区分大小写、C6 也会匹配 C60，多出来的由精确比对剔除
    """
    stmt = select(*_COMPOUND_FIND_COLUMNS).where(col(KeggCompoundInDB.formula) != "")
    for element, number in query.items():
        token = element if number == 1 else f"{element}{number}"
        stmt = stmt.where(col(KeggCompoundInDB.formula).contains(token, autoescape=True))
    matched: list[tuple[bool, str, Any]] = []
    for row in (await session.exec(stmt)).all():
        components = formula_components(row[2])
        if formula_matches(components, query):
            matched.append((not formula_is_exact(components, query), row[0], row))
    matched.sort(key=lambda item: (item[0], item[1]))
    return [_compound_find_item(row) for _, _, row in matched[offset:offset + limit]]


async def _find_mass(
    session: AsyncSession, option: str, bounds: tuple[float, float, bool], offset: int, limit: int
) -> list[KeggFindItem]:
    low, high, inclusive = bounds
    column = col(KeggCompoundInDB.exact_mass) if option == "exact_mass" else col(KeggCompoundInDB.mol_weight)
    upper = column <= high if inclusive else column < high
    stmt = select(*_COMPOUND_FIND_COLUMNS).where(column >= low, upper).order_by(KeggCompoundInDB.id)
    return [_compound_find_item(row) for row in (await session.exec(stmt.offset(offset).limit(limit))).all()]


async def page_entries(
    session: AsyncSession, database: str, query: str | None, match: str | None, offset: int, limit: int
) -> KeggPage:
    if match is not None and database != "compound":
        raise HTTPException(400, f"match {match!r} applies to compounds only")
    terms = []
    try:
        if match == "formula":
            formula = parse_formula_query(query or "")
        elif match in MASS_OPTIONS:
            bounds = parse_mass_query(query or "")
        elif query is not None:
            terms = [query.strip()] if match == "nop" else parse_keywords(query)
            if not terms or not terms[0]:
                raise ValueError("empty query")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if match == "formula":
        items = await _find_formula(session, formula, offset, limit)
    elif match in MASS_OPTIONS:
        items = await _find_mass(session, match, bounds, offset, limit)
    else:
        items = await _find_keywords(session, database, terms, offset, limit)
    return KeggPage(entries=items, offset=offset, limit=limit)


#########################
# get
#########################
async def _refs(session: AsyncSession, left: Any, right: Any, target: Any, ids: list[str]) -> dict[str, list[KeggRef]]:
    """关联表 left IN ids → 目标表（id、name），按 left 分组、目标 ID 排序"""
    stmt = (
        select(left, target.id, target.name)
        .join(target, col(target.id) == col(right))
        .where(col(left).in_(ids))
        .order_by(left, target.id)
    )
    grouped: dict[str, list[KeggRef]] = defaultdict(list)
    for key, ref_id, ref_name in (await session.exec(stmt)).all():
        grouped[key].append(KeggRef(id=ref_id, name=ref_name))
    return grouped


async def _pairs(session: AsyncSession, left: Any, right: Any, ids: list[str]) -> dict[str, list[str]]:
    """关联表 left IN ids → right 的 ID 列表，按 left 分组、排序"""
    stmt = select(left, right).where(col(left).in_(ids)).order_by(left, right)
    grouped: dict[str, list[str]] = defaultdict(list)
    for key, value in (await session.exec(stmt)).all():
        grouped[key].append(value)
    return grouped


async def _compound_brite_paths(session: AsyncSession, ids: list[str]) -> dict[str, list[KeggBritePath]]:
    """化合物所在的 BRITE 叶子 → 逐层回溯父节点 → 从根到叶子的名称路径"""
    node = KeggBriteNodeInDB
    leaves = (
        await session.exec(
            select(KeggCompoundBriteInDB.compound_id, node.id, node.brite_id)
            .join(node, col(node.id) == col(KeggCompoundBriteInDB.node_id))
            .where(col(KeggCompoundBriteInDB.compound_id).in_(ids))
            .order_by(KeggCompoundBriteInDB.compound_id, node.brite_id, node.id)
        )
    ).all()
    if not leaves:
        return {}

    nodes: dict[int, tuple[int | None, str]] = {}
    pending = {leaf_id for _, leaf_id, _ in leaves}
    for _ in range(MAX_BRITE_DEPTH):
        if not pending:
            break
        parents: set[int] = set()
        rows = (await session.exec(select(node.id, node.parent_id, node.name).where(col(node.id).in_(pending)))).all()
        for node_id, parent_id, name in rows:
            nodes[node_id] = (parent_id, name)
            if parent_id is not None:
                parents.add(parent_id)
        pending = parents - nodes.keys()

    brite_ids = sorted({brite_id for _, _, brite_id in leaves})
    brite_names = {
        brite_id: name or title
        for brite_id, name, title in (
            await session.exec(
                select(KeggBriteInDB.id, KeggBriteInDB.name, KeggBriteInDB.title).where(col(KeggBriteInDB.id).in_(brite_ids))
            )
        ).all()
    }

    result: dict[str, list[KeggBritePath]] = defaultdict(list)
    for compound_id, leaf_id, brite_id in leaves:
        path: list[str] = []
        current: int | None = leaf_id
        for _ in range(MAX_BRITE_DEPTH):
            if current is None or current not in nodes:
                break
            current, name = nodes[current][0], nodes[current][1]
            path.append(name)
        path.reverse()
        result[compound_id].append(KeggBritePath(id=brite_id, name=brite_names.get(brite_id, ""), path=path))
    return result


async def _compound_entries(session: AsyncSession, ids: list[str]) -> list[KeggCompoundEntry]:
    rows = (await session.exec(select(KeggCompoundInDB).where(col(KeggCompoundInDB.id).in_(ids)))).all()
    if not rows:
        return []
    found = [row.id for row in rows]
    pathways = await _refs(session, KeggCompoundPathwayInDB.compound_id, KeggCompoundPathwayInDB.pathway_id, KeggPathwayInDB, found)
    reactions = await _pairs(session, KeggCompoundReactionInDB.compound_id, KeggCompoundReactionInDB.reaction_id, found)
    brite = await _compound_brite_paths(session, found)
    return [
        KeggCompoundEntry(
            id=row.id,
            name=row.name,
            names=split_names(row.synonyms),
            formula=row.formula,
            exact_mass=row.exact_mass,
            mol_weight=row.mol_weight,
            comment=row.comment,
            pathways=pathways.get(row.id, []),
            reactions=reactions.get(row.id, []),
            brite=brite.get(row.id, []),
        )
        for row in rows
    ]


async def _reaction_entries(session: AsyncSession, ids: list[str]) -> list[KeggReactionEntry]:
    rows = (await session.exec(select(KeggReactionInDB).where(col(KeggReactionInDB.id).in_(ids)))).all()
    if not rows:
        return []
    found = [row.id for row in rows]
    compounds = await _refs(session, KeggCompoundReactionInDB.reaction_id, KeggCompoundReactionInDB.compound_id, KeggCompoundInDB, found)
    pathways = await _refs(session, KeggReactionPathwayInDB.reaction_id, KeggReactionPathwayInDB.pathway_id, KeggPathwayInDB, found)
    return [
        KeggReactionEntry(
            id=row.id,
            name=first_name(row.name),
            names=split_names(row.name),
            definition=row.definition,
            equation=row.equation,
            remark=row.remark,
            comment=row.comment,
            compounds=compounds.get(row.id, []),
            pathways=pathways.get(row.id, []),
        )
        for row in rows
    ]


async def _pathway_entries(session: AsyncSession, ids: list[str]) -> list[KeggPathwayEntry]:
    rows = (await session.exec(select(KeggPathwayInDB).where(col(KeggPathwayInDB.id).in_(ids)))).all()
    if not rows:
        return []
    found = [row.id for row in rows]
    images = {
        image.pathway_id: image
        for image in (
            await session.exec(select(KeggPathwayImageInDB).where(col(KeggPathwayImageInDB.pathway_id).in_(found)))
        ).all()
    }
    compounds = await _refs(session, KeggCompoundPathwayInDB.pathway_id, KeggCompoundPathwayInDB.compound_id, KeggCompoundInDB, found)
    reactions = await _pairs(session, KeggReactionPathwayInDB.pathway_id, KeggReactionPathwayInDB.reaction_id, found)

    def image_of(pathway_id: str) -> KeggPathwayImage | None:
        image = images.get(pathway_id)
        if image is None:
            return None
        return KeggPathwayImage(
            url=f"/kegg/pathways/{pathway_id}/image", width=image.width, height=image.height, bytes=image.bytes
        )

    return [
        KeggPathwayEntry(
            id=row.id,
            name=row.name,
            pathway_class=row.pathway_class,
            description=row.description,
            image=image_of(row.id),
            compounds=compounds.get(row.id, []),
            reactions=reactions.get(row.id, []),
        )
        for row in rows
    ]


async def _brite_entries(session: AsyncSession, ids: list[str]) -> list[KeggBriteEntry]:
    rows = (await session.exec(select(KeggBriteInDB).where(col(KeggBriteInDB.id).in_(ids)))).all()
    if not rows:
        return []
    node_counts = {
        brite_id: int(count)
        for brite_id, count in (
            await session.exec(
                select(KeggBriteNodeInDB.brite_id, func.count())  # pylint: disable=not-callable
                .where(col(KeggBriteNodeInDB.brite_id).in_([row.id for row in rows]))
                .group_by(KeggBriteNodeInDB.brite_id)
            )
        ).all()
    }
    return [
        KeggBriteEntry(id=row.id, name=row.name, title=row.title, category=row.category, node_count=node_counts.get(row.id, 0))
        for row in rows
    ]


_ENTRY_BUILDERS = {
    "compound": _compound_entries,
    "reaction": _reaction_entries,
    "pathway": _pathway_entries,
    "brite": _brite_entries,
}


def _entry_id(raw: str, database: str) -> str:
    try:
        actual_database, entry_id = parse_entry(raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if actual_database != database:
        raise HTTPException(400, f"entry must belong to {database}")
    return entry_id


async def get_entry(session: AsyncSession, database: str, raw: str) -> KeggEntry:
    entry_id = _entry_id(raw, database)
    entries = await _ENTRY_BUILDERS[database](session, [entry_id])
    if not entries:
        raise HTTPException(404, "KEGG entry not found")
    return entries[0]


async def resolve_pathway_image(session: AsyncSession, raw: str) -> tuple[str, Path, os.stat_result]:
    """通路图：返回 (通路 ID, 磁盘路径, stat)，文件交给 FileResponse 流式发送

    失败口径同 HMDB：根目录未配置 / 未导入 → 503；没有该通路图 → 404；记录在、文件不在 → 404 + ERROR 日志；
    路径不安全 / 其它 IO 错误 → 500
    """
    pathway_id = _entry_id(raw, "pathway")
    root = refdb_data_root()
    if root is None:
        raise HTTPException(503, "Reference data root is not configured")

    # 版本号与图片记录一条语句取出（release LEFT JOIN 主键点查）：一次往返，原子切换前后不会读到"新记录 + 旧版本号"
    row = (
        await session.exec(
            select(KeggReleaseInDB.version, KeggPathwayImageInDB.rel_path)
            .select_from(KeggReleaseInDB)
            .outerjoin(KeggPathwayImageInDB, col(KeggPathwayImageInDB.pathway_id) == pathway_id)
            .order_by(col(KeggReleaseInDB.imported_at).desc())  # pylint: disable=no-member
            .limit(1)
        )
    ).first()
    if row is None:
        raise HTTPException(503, "KEGG database is not loaded")
    version, rel_path = row[0], row[1]
    if rel_path is None:
        raise HTTPException(404, "KEGG entry not found")

    try:
        path = build_data_file_path(root, KEGG_DATASET, version, f"{IMAGE_ROOT}/{rel_path}", f"{pathway_id}.png")
    except ValueError as exc:
        logger.error("kegg image path rejected pathway=%s: %s", pathway_id, exc)
        raise HTTPException(500, "Invalid reference file path") from exc

    return pathway_id, path, await stat_data_file(path, "KEGG pathway image missing")


async def get_brite_tree(session: AsyncSession, raw: str) -> dict[str, Any]:
    """BRITE 树：整棵 BRITE 树，结构同官方 JSON（name / children），叶子带 entry_id / entry_type"""
    brite_id = _entry_id(raw, "brite")
    brite = (await session.exec(select(KeggBriteInDB).where(col(KeggBriteInDB.id) == brite_id))).first()
    if brite is None:
        raise HTTPException(404, "KEGG entry not found")

    node = KeggBriteNodeInDB
    rows = (
        await session.exec(
            select(node.id, node.parent_id, node.name, node.entry_id, node.entry_type)
            .where(col(node.brite_id) == brite_id)
            .order_by(node.ord, node.id)
        )
    ).all()
    children: dict[int | None, list[Any]] = defaultdict(list)
    for row in rows:
        children[row[1]].append(row)

    def build(parent_id: int | None, depth: int) -> list[dict[str, Any]]:
        if depth > MAX_BRITE_DEPTH:
            return []
        nodes: list[dict[str, Any]] = []
        for node_id, _, name, entry_id, entry_type in children.get(parent_id, []):
            item: dict[str, Any] = {"name": name}
            if entry_id:
                item["entry_id"] = entry_id
                item["entry_type"] = entry_type
            sub = build(node_id, depth + 1)
            if sub:
                item["children"] = sub
            nodes.append(item)
        return nodes

    return {"name": brite.id, "title": brite.title or brite.name, "children": build(None, 0)}


#########################
# link
#########################
_LINK_COLUMNS = {
    ("compound", "pathway"): (KeggCompoundPathwayInDB.compound_id, KeggCompoundPathwayInDB.pathway_id),
    ("pathway", "compound"): (KeggCompoundPathwayInDB.pathway_id, KeggCompoundPathwayInDB.compound_id),
    ("compound", "reaction"): (KeggCompoundReactionInDB.compound_id, KeggCompoundReactionInDB.reaction_id),
    ("reaction", "compound"): (KeggCompoundReactionInDB.reaction_id, KeggCompoundReactionInDB.compound_id),
    ("reaction", "pathway"): (KeggReactionPathwayInDB.reaction_id, KeggReactionPathwayInDB.pathway_id),
    ("pathway", "reaction"): (KeggReactionPathwayInDB.pathway_id, KeggReactionPathwayInDB.reaction_id),
}


async def _link_pairs(session: AsyncSession, source: str, target: str, entry_id: str) -> list[tuple[str, str]]:
    """查询单个条目到目标库的关联对。"""
    if source == target:
        raise HTTPException(400, f"cannot link {source} to itself")
    if {source, target} == {"compound", "brite"}:
        # 化合物 ↔ BRITE：经叶子节点归到所在的层级（去重）
        compound_column = col(KeggCompoundBriteInDB.compound_id)
        brite_column = col(KeggBriteNodeInDB.brite_id)
        left, right = (compound_column, brite_column) if source == "compound" else (brite_column, compound_column)
        stmt = (
            select(left, right)
            .select_from(KeggCompoundBriteInDB)
            .join(KeggBriteNodeInDB, col(KeggBriteNodeInDB.id) == col(KeggCompoundBriteInDB.node_id))
            .distinct()
        )
    else:
        columns = _LINK_COLUMNS.get((source, target))
        if columns is None:
            raise HTTPException(400, f"no links between {source} and {target}")
        left, right = col(columns[0]), col(columns[1])
        stmt = select(left, right)
    rows = (await session.exec(stmt.where(left == entry_id).order_by(right))).all()
    return [(row[0], row[1]) for row in rows]


async def link_entry(session: AsyncSession, source: str, raw: str, target: str) -> KeggLinkResponse:
    pairs = await _link_pairs(session, source, target, _entry_id(raw, source))
    return KeggLinkResponse(links=[KeggLink(source=left, target=right) for left, right in pairs])
