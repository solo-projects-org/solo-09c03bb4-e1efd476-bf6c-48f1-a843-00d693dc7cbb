"""街坊底图共边精简核心算法。

约束（与需求逐条对应）：

* 只在街坊之间的共边上删点，共边两侧同步删除；外轮廓边从不修改。
* 门牌校核点必须始终位于原街坊内部（落入被删三角形即不可删）。
* 每个街坊删点后的面积与原图之差不得超过给定上限（平方米）。
* 顶点按环计数，闭合点只算一次；总点数达到整图顶点预算即停止。
* 一条共边（候选点）删不掉时记录原因并继续尝试其它候选，不中断整体流程。
* 删点后重建拓扑并自检：外轮廓不变、无孔洞缝隙、无重叠、门牌仍在原街坊内。

输入假设（题面保证，代码中仍做校验）：米制坐标、Polygon 无洞、共边顶点精确对齐。
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

# 浮点自检容差（相对值），用于面积/拓扑的最终复核
_REL_EPS = 1e-9


class SimplifyInputError(ValueError):
    """输入数据不满足算法前置条件，对应 HTTP 422。"""


class Node:
    """环上的一个顶点（双向循环链表）。"""

    __slots__ = ("coord", "prev", "next", "active", "block_id")

    def __init__(self, coord: tuple[float, float], block_id: str) -> None:
        self.coord = coord
        self.block_id = block_id
        self.prev: "Node | None" = None
        self.next: "Node | None" = None
        self.active = True


@dataclass
class BlockRecord:
    block_id: str
    rings: list[list[tuple[float, float]]]  # 外环（不含重复闭合点）
    nodes: list[Node]
    orig_polygon: Polygon
    orig_area: float
    # 有向面积增量的 2 倍累计量（单位 m^2 的 2 倍），删点 p 时累加 -T
    delta2: float = 0.0
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class DoorPoint:
    point_id: str
    x: float
    y: float
    block_id: str

    @property
    def geom(self) -> Point:
        return Point(self.x, self.y)


@dataclass
class Chain:
    """一条共边链（两个街坊共享的折线）。

    pairs 中每个元素是 (街坊A节点, 街坊B节点)，坐标完全相同。
    closed=True 表示共边链自身闭合（环路），此时每个顶点理论上都可作为内部候选。
    """

    chain_id: int
    owner_a: str
    owner_b: str
    pairs: list[tuple[Node, Node]]
    closed: bool
    active: list[bool]  # 与 pairs 等长，标记该链顶点是否仍存活
    # 两侧各自“仍存活共边顶点坐标”的集合，随 active 增量维护；
    # 等价于每次现算 {pairs[k][side].coord | active[k]}，但避免 O(n) 重复扫描。
    alive_coords_a: set[tuple[float, float]] = field(default_factory=set)
    alive_coords_b: set[tuple[float, float]] = field(default_factory=set)

    def side_nodes(self, side: int, i: int) -> tuple[Node, Node, Node]:
        """返回 (前驱节点, 当前节点, 后继节点)，按该侧街坊自身的环方向。

        直接以双向链表的实际 prev/next 为准（删点后链表自动跳位），
        再校验这两个邻点仍是本共边链上的存活点；否则该点已退化为链端点，不可删。
        """
        node = self.pairs[i][side]
        prev_node, next_node = node.prev, node.next
        chain_coords = self.alive_coords_a if side == 0 else self.alive_coords_b
        if prev_node is None or next_node is None or prev_node is next_node:
            raise SimplifyInputError("环已退化，不能继续删点")
        if prev_node.coord not in chain_coords or next_node.coord not in chain_coords:
            raise SimplifyInputError("该点已退化为共边链端点，不可删除")
        return prev_node, node, next_node

    def deactivate(self, i: int) -> None:
        """标记链上第 i 个顶点已删除（两侧同步），同步维护存活坐标集合。"""
        if not self.active[i]:
            return
        self.active[i] = False
        self.alive_coords_a.discard(self.pairs[i][0].coord)
        self.alive_coords_b.discard(self.pairs[i][1].coord)


# --------------------------------------------------------------------------- #
# 输入解析
# --------------------------------------------------------------------------- #

def _clean_coord(coord: Any, context: str) -> tuple[float, float]:
    if not isinstance(coord, (list, tuple)) or len(coord) < 2:
        raise SimplifyInputError(f"{context} 坐标格式错误，应为至少两个数值的数组")
    try:
        x, y = float(coord[0]), float(coord[1])
    except (TypeError, ValueError) as exc:
        raise SimplifyInputError(f"{context} 坐标不是数值") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise SimplifyInputError(f"{context} 坐标包含非有限数值")
    return x, y


def parse_blocks(fc: dict, block_id_field: str) -> list[BlockRecord]:
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        raise SimplifyInputError("blocks 必须是 GeoJSON FeatureCollection")
    features = fc.get("features")
    if not isinstance(features, list) or not features:
        raise SimplifyInputError("blocks.features 不能为空")

    records: list[BlockRecord] = []
    seen_ids: set[str] = set()
    for fi, feat in enumerate(features):
        if not isinstance(feat, dict) or feat.get("type") != "Feature":
            raise SimplifyInputError(f"第 {fi} 个要素不是 GeoJSON Feature")
        props = feat.get("properties") or {}
        block_id = str(props.get(block_id_field, fi))
        if block_id in seen_ids:
            raise SimplifyInputError(f"街坊标识重复：{block_id}")
        seen_ids.add(block_id)

        geom = feat.get("geometry")
        if not isinstance(geom, dict):
            raise SimplifyInputError(f"街坊 {block_id} 缺少 geometry")
        gtype = geom.get("type")
        if gtype != "Polygon":
            raise SimplifyInputError(
                f"街坊 {block_id} 几何类型为 {gtype}，本服务仅支持无洞 Polygon"
            )
        raw_rings = geom.get("coordinates")
        if not isinstance(raw_rings, list) or not raw_rings:
            raise SimplifyInputError(f"街坊 {block_id} 坐标为空")
        if len(raw_rings) != 1:
            raise SimplifyInputError(f"街坊 {block_id} 含洞或多环，本服务仅支持无洞 Polygon")

        ring = [_clean_coord(c, f"街坊 {block_id}") for c in raw_rings[0]]
        if len(ring) < 4:
            raise SimplifyInputError(f"街坊 {block_id} 环顶点不足，无法构成面")
        if ring[0] != ring[-1]:
            raise SimplifyInputError(f"街坊 {block_id} 环未闭合（首尾点不一致）")
        ring = ring[:-1]  # 去掉重复闭合点；闭合点只算一次
        if len(set(ring)) != len(ring):
            raise SimplifyInputError(f"街坊 {block_id} 环内存在重复顶点")

        nodes = [Node(c, block_id) for c in ring]
        for idx, nd in enumerate(nodes):
            nd.prev = nodes[idx - 1]
            nd.next = nodes[(idx + 1) % len(nodes)]

        poly = Polygon(ring)
        if not poly.is_valid:
            raise SimplifyInputError(f"街坊 {block_id} 原始多边形无效（自交等）")

        records.append(
            BlockRecord(
                block_id=block_id,
                rings=[ring],
                nodes=nodes,
                orig_polygon=poly,
                orig_area=poly.area,
                properties=props,
            )
        )
    return records


def parse_doorplates(
    fc: dict | None,
    point_id_field: str,
    block_id_field: str,
    blocks: dict[str, BlockRecord],
) -> list[DoorPoint]:
    if fc is None:
        return []
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        raise SimplifyInputError("doorplates 必须是 GeoJSON FeatureCollection")
    points: list[DoorPoint] = []
    for pi, feat in enumerate(fc.get("features") or []):
        if not isinstance(feat, dict) or feat.get("type") != "Feature":
            raise SimplifyInputError(f"门牌第 {pi} 个要素不是 Feature")
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            raise SimplifyInputError(f"门牌第 {pi} 个要素不是 Point")
        x, y = _clean_coord((geom.get("coordinates") or [])[:2], f"门牌第 {pi} 个")
        props = feat.get("properties") or {}
        point_id = str(props.get(point_id_field, pi))
        block_id = str(props.get(block_id_field, ""))
        if block_id not in blocks:
            raise SimplifyInputError(f"门牌 {point_id} 引用了不存在的街坊 {block_id}")
        pt = Point(x, y)
        poly = blocks[block_id].orig_polygon
        if not poly.covers(pt) or poly.boundary.contains(pt):
            raise SimplifyInputError(
                f"门牌 {point_id} 不在街坊 {block_id} 的内部（须严格位于面内）"
            )
        points.append(DoorPoint(point_id, x, y, block_id))
    return points


def resolve_tolerances(
    records: list[BlockRecord],
    per_block: dict[str, float] | None,
    default: float | None,
) -> dict[str, float]:
    tol: dict[str, float] = {}
    per_block = per_block or {}
    for rec in records:
        if rec.block_id in per_block:
            value = per_block[rec.block_id]
        elif default is not None:
            value = default
        else:
            raise SimplifyInputError(f"街坊 {rec.block_id} 缺少面积误差上限")
        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise SimplifyInputError(f"街坊 {rec.block_id} 面积误差上限不是数值") from exc
        if not math.isfinite(value) or value < 0:
            raise SimplifyInputError(f"街坊 {rec.block_id} 面积误差上限必须是非负有限数")
        tol[rec.block_id] = value
    return tol


# --------------------------------------------------------------------------- #
# 共边链构建
# --------------------------------------------------------------------------- #

def build_shared_chains(records: list[BlockRecord]) -> list[Chain]:
    """从全部环段中识别共边并合并成极大共边链。"""
    # seg_key -> 该有向段所属记录（同一无向段最多出现两次）
    seg_owners: dict[tuple[tuple[float, float], tuple[float, float]],
                     list[tuple[str, tuple[float, float], tuple[float, float]]]] = {}
    for rec in records:
        ring = rec.rings[0]
        n = len(ring)
        for i in range(n):
            a, b = ring[i], ring[(i + 1) % n]
            key = (a, b) if a < b else (b, a)
            seg_owners.setdefault(key, []).append((rec.block_id, a, b))

    shared_edges: set[tuple[tuple[float, float], tuple[float, float]]] = set()
    edge_owners: dict[tuple[tuple[float, float], tuple[float, float]], tuple[str, str]] = {}
    adjacency: dict[tuple[float, float], set[tuple[float, float]]] = {}
    for key, owners in seg_owners.items():
        if len(owners) > 2:
            raise SimplifyInputError(
                f"段 {key} 被 {len(owners)} 个街坊共享，共边关系异常（应恰为两侧各一）"
            )
        if len(owners) == 2:
            b1, b2 = owners[0][0], owners[1][0]
            if b1 == b2:
                raise SimplifyInputError(f"段 {key} 在同一街坊 {b1} 内重复出现")
            shared_edges.add(key)
            edge_owners[key] = (b1, b2)
            a, b = key
            adjacency.setdefault(a, set()).add(b)
            adjacency.setdefault(b, set()).add(a)

    # 共边点在共边子图中的度数；>=3 为多街坊交汇点，链在此终止（该点不可删）
    degree = {p: len(neigh) for p, neigh in adjacency.items()}
    for p, d in degree.items():
        if d == 0:
            raise SimplifyInputError("共边子图出现孤立点，输入拓扑异常")

    chains: list[Chain] = []
    consumed: set[tuple[tuple[float, float], tuple[float, float]]] = set()

    def walk_open(start: tuple[float, float],
                  first: tuple[float, float]) -> list[tuple[float, float]]:
        """从端点 start（度 1）沿未消费的共边走到另一端点或交汇点。"""
        path = [start, first]
        prev_pt, cur = start, first
        while degree.get(cur, 0) == 2:
            options = [q for q in adjacency[cur]
                       if q != prev_pt and _edge_key(cur, q) not in consumed]
            if len(options) != 1:
                raise SimplifyInputError("共边链分叉，输入拓扑异常")
            nxt = options[0]
            consumed.add(_edge_key(cur, nxt))
            path.append(nxt)
            prev_pt, cur = cur, nxt
        return path

    def walk_closed(start: tuple[float, float],
                    first: tuple[float, float]) -> list[tuple[float, float]]:
        """沿闭合共边环走一圈回到 start，返回不含重复闭合点的路径。"""
        path = [start, first]
        prev_pt, cur = start, first
        while cur != start:
            options = [q for q in adjacency[cur]
                       if q != prev_pt and _edge_key(cur, q) not in consumed]
            if len(options) != 1:
                raise SimplifyInputError("闭合共边环出现分叉，输入拓扑异常")
            nxt = options[0]
            consumed.add(_edge_key(cur, nxt))
            if nxt == start:
                break
            path.append(nxt)
            prev_pt, cur = cur, nxt
        return path

    # 1) 从端点（度 1）出发的开链
    for pt, d in degree.items():
        if d != 1:
            continue
        for q in list(adjacency[pt]):
            key = _edge_key(pt, q)
            if key in consumed:
                continue
            consumed.add(key)
            path = walk_open(pt, q)
            chains.append(_make_chain(len(chains), path, edge_owners, records))

    # 2) 从交汇点（度 >=3）出发、终止于交汇点的开链
    for pt, d in degree.items():
        if d < 3:
            continue
        for q in list(adjacency[pt]):
            key = _edge_key(pt, q)
            if key in consumed:
                continue
            consumed.add(key)
            path = walk_open(pt, q)
            chains.append(_make_chain(len(chains), path, edge_owners, records))

    # 3) 剩余的闭合共边环（所有顶点度 2）
    for key in list(shared_edges):
        if key in consumed:
            continue
        start = key[0]
        first = key[1] if key[0] == start else key[0]
        consumed.add(key)
        path = walk_closed(start, first)
        chains.append(_make_chain(len(chains), path, edge_owners, records, closed=True))

    # 校验所有共边都已归入某条链
    if consumed != shared_edges:
        raise SimplifyInputError("共边链构建失败，存在未归类的共边段")
    return chains


def _edge_key(a: tuple[float, float], b: tuple[float, float]) -> tuple[
        tuple[float, float], tuple[float, float]]:
    return (a, b) if a < b else (b, a)


def _make_chain(
    chain_id: int,
    path: list[tuple[float, float]],
    edge_owners: dict[tuple[tuple[float, float], tuple[float, float]], tuple[str, str]],
    records: list[BlockRecord],
    closed: bool = False,
) -> Chain:
    if len(path) < 2:
        raise SimplifyInputError("共边链顶点数异常")
    owners: set[str] = set()
    for i in range(len(path) - 1):
        owners.update(edge_owners[_edge_key(path[i], path[i + 1])])
    if closed:
        owners.update(edge_owners[_edge_key(path[-1], path[0])])
    if len(owners) != 2:
        raise SimplifyInputError(f"共边链 {chain_id} 涉及 {len(owners)} 个街坊，拓扑异常")
    owner_a, owner_b = sorted(owners)
    rec_a = next(r for r in records if r.block_id == owner_a)
    rec_b = next(r for r in records if r.block_id == owner_b)
    node_map_a = {nd.coord: nd for nd in rec_a.nodes}
    node_map_b = {nd.coord: nd for nd in rec_b.nodes}
    pairs: list[tuple[Node, Node]] = []
    for coord in path:
        if coord not in node_map_a or coord not in node_map_b:
            raise SimplifyInputError(f"共边链 {chain_id} 顶点 {coord} 未在两侧街坊环上同时出现")
        pairs.append((node_map_a[coord], node_map_b[coord]))

    # 注：输入环允许顺/逆时针混合朝向，因此不做“两侧环方向相反”的假设；
    # 两面不重叠的拓扑不变量在 simplify() 入口统一用 Shapely 校验。

    return Chain(
        chain_id=chain_id,
        owner_a=owner_a,
        owner_b=owner_b,
        pairs=pairs,
        closed=closed,
        active=[True] * len(pairs),
        alive_coords_a={p[0].coord for p in pairs},
        alive_coords_b={p[1].coord for p in pairs},
    )


# --------------------------------------------------------------------------- #
# 删点可行性与主循环
# --------------------------------------------------------------------------- #

def _cross_double(prev: tuple[float, float], p: tuple[float, float],
                  nxt: tuple[float, float]) -> float:
    """三角形 (prev, p, nxt) 有向面积的 2 倍。"""
    return (p[0] - prev[0]) * (nxt[1] - prev[1]) - (p[1] - prev[1]) * (nxt[0] - prev[0])


@dataclass
class CandidateEval:
    feasible: bool
    reasons: list[str]
    triangle_area: float  # 无单位绝对值 m^2
    detail: dict[str, Any]


def evaluate_candidate(
    chain: Chain,
    i: int,
    blocks: dict[str, BlockRecord],
    tol: dict[str, float],
    door_index: dict[str, list[DoorPoint]],
) -> CandidateEval:
    reasons: list[str] = []
    detail: dict[str, Any] = {"chain_id": chain.chain_id, "vertex_index": i}
    if not chain.active[i]:
        return CandidateEval(False, ["already_removed"], 0.0, detail)
    if chain.closed:
        if len([a for a in chain.active if a]) < 4:
            return CandidateEval(False, ["ring_too_small"], 0.0, detail)
    elif i <= 0 or i >= len(chain.pairs) - 1:
        return CandidateEval(False, ["chain_endpoint"], 0.0, detail)

    # 按各街坊自身环方向取 (前驱, 当前, 后继)；链表邻点必须仍在共边链上
    try:
        prev_a, node_a, next_a = chain.side_nodes(0, i)
        prev_b, node_b, next_b = chain.side_nodes(1, i)
    except SimplifyInputError as exc:
        code = "ring_too_small" if "退化" in str(exc) else "chain_endpoint"
        return CandidateEval(False, [code], 0.0, detail)

    # 环不能被压塌成 2 点
    ring_ok = prev_a is not next_a and prev_b is not next_b
    if not ring_ok:
        reasons.append("ring_too_small")

    t_a = _cross_double(prev_a.coord, node_a.coord, next_a.coord)
    t_b = _cross_double(prev_b.coord, node_b.coord, next_b.coord)
    tri_area = abs(t_a) / 2.0
    if abs(abs(t_b) - abs(t_a)) > _REL_EPS * max(1.0, abs(t_a)):
        raise SimplifyInputError(
            f"共边链 {chain.chain_id} 两侧三角形面积不一致，顶点未对齐"
        )
    detail["triangle_area_m2"] = tri_area

    # 面积约束：删除后累计有向面积增量（2 倍量）不得超过 2 * 上限
    area_blockers: list[dict[str, Any]] = []
    for rec, t in ((blocks[chain.owner_a], t_a), (blocks[chain.owner_b], t_b)):
        new_delta2 = rec.delta2 - t
        new_abs_delta = abs(new_delta2) / 2.0
        block_info = {
            "block_id": rec.block_id,
            "current_area_delta_m2": abs(rec.delta2) / 2.0,
            "delta_if_removed_m2": new_abs_delta,
            "area_tolerance_m2": tol[rec.block_id],
        }
        detail.setdefault("area", []).append(block_info)
        if new_abs_delta > tol[rec.block_id] + _REL_EPS * max(1.0, rec.orig_area):
            area_blockers.append(block_info)
    if area_blockers:
        reasons.append("area_limit")
        detail["area_blockers"] = area_blockers

    # 门牌约束：落入被删三角形的任一侧门牌都会被挤出原街坊
    tri_poly = Polygon([prev_a.coord, node_a.coord, next_a.coord])
    hit_points: list[str] = []
    for owner in (chain.owner_a, chain.owner_b):
        for dp in door_index.get(owner, ()):
            if tri_poly.covers(dp.geom):
                hit_points.append(dp.point_id)
    if hit_points:
        reasons.append("doorplate_inside_triangle")
        detail["blocked_doorplate_ids"] = sorted(set(hit_points))

    return CandidateEval(not reasons and ring_ok, reasons, tri_area, detail)


def _validate_no_overlap(records: list[BlockRecord]) -> None:
    """入口拓扑校验：任意两街坊不得有面积重叠（允许共边、共点）。"""
    for x in range(len(records)):
        for y in range(x + 1, len(records)):
            a, b = records[x], records[y]
            inter = a.orig_polygon.intersection(b.orig_polygon)
            limit = _REL_EPS * max(1.0, a.orig_area, b.orig_area)
            if inter.area > limit:
                raise SimplifyInputError(
                    f"街坊 {a.block_id} 与 {b.block_id} 存在面积重叠，"
                    "本服务要求输入为无缝且不重叠的街坊划分"
                )


def simplify(
    blocks_fc: dict,
    doorplates_fc: dict | None,
    area_tolerance: dict[str, float] | None,
    default_tolerance: float | None,
    vertex_budget: int,
    block_id_field: str = "block_id",
    point_id_field: str = "point_id",
    point_block_id_field: str = "block_id",
) -> dict[str, Any]:
    if not isinstance(vertex_budget, int) or vertex_budget <= 0:
        raise SimplifyInputError("vertex_budget 必须是正整数")

    records = parse_blocks(blocks_fc, block_id_field)
    block_map = {r.block_id: r for r in records}
    _validate_no_overlap(records)
    tol = resolve_tolerances(records, area_tolerance, default_tolerance)
    doorpoints = parse_doorplates(
        doorplates_fc, point_id_field, point_block_id_field, block_map
    )
    door_index: dict[str, list[DoorPoint]] = {}
    for dp in doorpoints:
        door_index.setdefault(dp.block_id, []).append(dp)

    chains = build_shared_chains(records)
    initial_count = sum(len(r.nodes) for r in records)
    total = initial_count

    def candidate_indices(ch: Chain) -> range:
        """本链上可参与删点的下标范围：开路链去掉两端受保护端点。"""
        n = len(ch.pairs)
        return range(n) if ch.closed else range(1, n - 1)

    def priority_of(ch: Chain, i: int) -> float:
        """候选优先级 = 当前邻点构成的删除三角形面积（不做可行性与门牌校验）。

        仅用于排序；能否删除在出堆时再按当时邻点、门牌、累计面积判定。
        退化情形返回 0.0，与 evaluate_candidate 的 triangle_area 一致。
        """
        if not ch.active[i]:
            return 0.0
        if ch.closed:
            if sum(ch.active) < 4:
                return 0.0
        elif i <= 0 or i >= len(ch.pairs) - 1:
            return 0.0
        try:
            prev_a, node_a, next_a = ch.side_nodes(0, i)
            prev_b, node_b, next_b = ch.side_nodes(1, i)
        except SimplifyInputError:
            return 0.0
        t_a = _cross_double(prev_a.coord, node_a.coord, next_a.coord)
        t_b = _cross_double(prev_b.coord, node_b.coord, next_b.coord)
        if abs(abs(t_b) - abs(t_a)) > _REL_EPS * max(1.0, abs(t_a)):
            raise SimplifyInputError(
                f"共边链 {ch.chain_id} 两侧三角形面积不一致，顶点未对齐"
            )
        return abs(t_a) / 2.0

    # 固定并列序：链顺序 + 链内下标顺序。首轮排定后不变，是排序的最终决胜键。
    tie_order: dict[tuple[int, int], int] = {}
    seq = 0
    for ch in chains:
        for i in candidate_indices(ch):
            tie_order[(ch.chain_id, i)] = seq
            seq += 1

    # 每条链“顶点坐标 -> 链内下标”，删点后由存活邻点坐标反查其候选下标。
    coord_index = {
        ch.chain_id: {ch.pairs[k][0].coord: k for k in range(len(ch.pairs))}
        for ch in chains
    }

    # 排序记录（优先队列）：entry = (面积, 并列序, chain_id, 下标)。
    # 首轮一次性建好；后续轮次只移除已删折点，并为邻点改变的折点重算面积。
    heap: list[tuple[float, int, int, int]] = [
        (priority_of(ch, i), tie_order[(ch.chain_id, i)], ch.chain_id, i)
        for ch in chains for i in candidate_indices(ch) if ch.active[i]
    ]
    heapq.heapify(heap)

    removals: list[dict[str, Any]] = []
    while total > vertex_budget:
        # 一轮：按轮首已排定的顺序逐个尝试。轮内不更新排序，
        # 因此同轮内邻点改变不会改变后续折点的处理顺序（轮首面积/并列序）。
        removed_in_round = False
        deferred: list[tuple[float, int, int, int]] = []  # 本轮删不掉，下轮再试
        changed: set[tuple[int, int]] = set()  # 邻点改变，下轮需重算面积
        while heap and total > vertex_budget:
            area, order_v, cid, idx = heapq.heappop(heap)
            ch = chains[cid]
            if not ch.active[idx]:
                continue  # 该折点本轮更早已被删除，从排序中移除即可

            ev = evaluate_candidate(ch, idx, block_map, tol, door_index)
            if not ev.feasible:
                # 本轮不再重试；下轮按当时邻点/门牌/累计面积重新判定
                deferred.append((area, order_v, cid, idx))
                continue

            # 执行两侧同步删点
            prev_a, node_a, next_a = ch.side_nodes(0, idx)
            prev_b, node_b, next_b = ch.side_nodes(1, idx)
            rec_a = block_map[ch.owner_a]
            rec_b = block_map[ch.owner_b]
            t_a = _cross_double(prev_a.coord, node_a.coord, next_a.coord)
            t_b = _cross_double(prev_b.coord, node_b.coord, next_b.coord)

            prev_a.next, next_a.prev = next_a, prev_a
            prev_b.next, next_b.prev = next_b, prev_b
            node_a.active = node_b.active = False
            ch.deactivate(idx)
            rec_a.delta2 += -t_a
            rec_b.delta2 += -t_b
            # 共边两侧各删一个顶点，按环计数应减 2
            total -= 2
            removed_in_round = True
            removals.append({
                "chain_id": cid,
                "coord": node_a.coord,
                "triangle_area_m2": ev.triangle_area,
            })

            # 两侧链表跳位后，只有新的直接邻点三角形面积会变化
            for node in (prev_a, next_a, prev_b, next_b):
                j = coord_index[cid].get(node.coord)
                if j is not None and ch.active[j] and (
                        ch.closed or 0 < j < len(ch.pairs) - 1):
                    changed.add((cid, j))

        # 预算达标；或整轮一个点都删不动 -> 在当前约束下确实卡死
        if total <= vertex_budget or not removed_in_round:
            break

        # 进入下一轮：把本轮删不掉的折点放回排序。
        # 邻点已改变的折点用新面积重排；其余沿用轮首面积，保持原并列顺序。
        # 本轮堆已清空，故未进 deferred 的存活候选不存在——无需额外补入。
        for area, order_v, cid, idx in deferred:
            key = (cid, idx)
            if not chains[cid].active[idx]:
                continue
            if key in changed:
                area = priority_of(chains[cid], idx)
                changed.discard(key)
            heapq.heappush(heap, (area, order_v, cid, idx))

    achieved = total <= vertex_budget

    # 重建几何并自检
    rebuilt = _rebuild_and_verify(records, block_map, tol, doorpoints, chains)
    blockage = _build_blockage_report(chains, block_map, tol, door_index, total, vertex_budget)

    report = {
        "status": "achieved" if achieved else "budget_not_reached",
        "target_vertex_budget": vertex_budget,
        "initial_vertex_count": initial_count,
        "final_vertex_count": total,
        "removed_vertex_count": initial_count - total,
        "removals": removals,
        "per_block": rebuilt["per_block"],
        "blockage": blockage,
        "checks": rebuilt["checks"],
    }
    return {
        "geojson": rebuilt["feature_collection"],
        "report": report,
    }


# --------------------------------------------------------------------------- #
# 重建与自检
# --------------------------------------------------------------------------- #

def _rebuild_ring(rec: BlockRecord) -> list[tuple[float, float]]:
    start = next(nd for nd in rec.nodes if nd.active)
    out = [start.coord]
    cur = start.next
    while cur is not start:
        out.append(cur.coord)
        cur = cur.next
    return out


def _rebuild_and_verify(
    records: list[BlockRecord],
    block_map: dict[str, BlockRecord],
    tol: dict[str, float],
    doorpoints: list[DoorPoint],
    chains: list[Chain],
) -> dict[str, Any]:
    new_polys: dict[str, Polygon] = {}
    per_block: list[dict[str, Any]] = []
    rings_valid = True
    area_ok = True

    for rec in records:
        ring = _rebuild_ring(rec)
        if len(ring) < 3:
            raise SimplifyInputError(f"街坊 {rec.block_id} 精简后顶点不足，无法构面")
        poly = Polygon(ring)
        if not poly.is_valid:
            rings_valid = False
        new_polys[rec.block_id] = poly
        delta = abs(poly.area - rec.orig_area)
        within = delta <= tol[rec.block_id] + _REL_EPS * max(1.0, rec.orig_area)
        area_ok = area_ok and within
        per_block.append({
            "block_id": rec.block_id,
            "original_area_m2": rec.orig_area,
            "simplified_area_m2": poly.area,
            "area_delta_m2": poly.area - rec.orig_area,
            "abs_area_delta_m2": delta,
            "area_tolerance_m2": tol[rec.block_id],
            "within_tolerance": bool(within),
            "vertex_count": len(ring),
        })

    # 门牌复核：必须仍在原街坊内部（边界上也算失败，输入时即要求严格内部）
    doors_ok = True
    door_violations: list[str] = []
    for dp in doorpoints:
        poly = new_polys[dp.block_id]
        if not poly.contains(dp.geom):
            doors_ok = False
            door_violations.append(dp.point_id)

    # 重叠复核：任意两街坊交集面积必须为 0
    overlap_ok = True
    overlap_pairs: list[tuple[str, str]] = []
    ids = list(new_polys)
    for x in range(len(ids)):
        for y in range(x + 1, len(ids)):
            inter = new_polys[ids[x]].intersection(new_polys[ids[y]])
            if inter.area > _REL_EPS * max(1.0, new_polys[ids[x]].area, new_polys[ids[y]].area):
                overlap_ok = False
                overlap_pairs.append((ids[x], ids[y]))

    # 外轮廓/缝隙复核：新旧整图并集的对称差面积应近似为 0
    orig_union = unary_union([r.orig_polygon for r in records])
    new_union = unary_union(list(new_polys.values()))
    sym_diff_area = orig_union.symmetric_difference(new_union).area
    footprint_area = max(orig_union.area, 1.0)
    no_gap_or_overlap = sym_diff_area <= _REL_EPS * footprint_area

    # 外轮廓段精确复核：新旧“仅出现一次（非共边）”的段集合必须完全一致
    outer_seg_orig = _outer_segments(records)
    counts: dict[tuple[tuple[float, float], tuple[float, float]], int] = {}
    for rec in records:
        ring = list(new_polys[rec.block_id].exterior.coords)[:-1]
        for i in range(len(ring)):
            a, b = ring[i], ring[(i + 1) % len(ring)]
            key = (a, b) if a < b else (b, a)
            counts[key] = counts.get(key, 0) + 1
    outer_seg_new = {k for k, c in counts.items() if c == 1}
    outer_preserved = outer_seg_orig == outer_seg_new

    # 共边关系复核：删点后链上相邻存活点形成的新段，仍必须被两个街坊各持有一次
    shared_ok = True
    shared_violations: list[str] = []
    for ch in chains:
        coords = [p[0].coord for p in ch.pairs]
        seq = [i for i, active in enumerate(ch.active) if active]
        for si in range(len(seq) - 1):
            a, b = coords[seq[si]], coords[seq[si + 1]]
            key = (a, b) if a < b else (b, a)
            if counts.get(key, 0) != 2:
                shared_ok = False
                shared_violations.append(f"chain {ch.chain_id} segment {key} lost sharing")
        if ch.closed and len(seq) >= 2:
            a, b = coords[seq[-1]], coords[seq[0]]
            key = (a, b) if a < b else (b, a)
            if counts.get(key, 0) != 2:
                shared_ok = False
                shared_violations.append(f"chain {ch.chain_id} closing segment lost sharing")

    features = []
    for rec in records:
        ring = list(new_polys[rec.block_id].exterior.coords)
        features.append({
            "type": "Feature",
            "properties": dict(rec.properties),
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        })
    fc: dict[str, Any] = {"type": "FeatureCollection", "features": features}

    checks = {
        "rings_valid": rings_valid,
        "all_areas_within_tolerance": area_ok,
        "all_doorplates_inside_original_block": doors_ok,
        "doorplate_violations": door_violations,
        "no_overlap_between_blocks": overlap_ok,
        "overlap_pairs": overlap_pairs,
        "no_gap_or_overlap_footprint": bool(no_gap_or_overlap),
        "symmetric_difference_area_m2": sym_diff_area,
        "outer_boundary_segments_preserved": bool(outer_preserved),
        "shared_edges_preserved_both_sides": bool(shared_ok),
        "shared_edge_violations": shared_violations,
    }
    return {
        "feature_collection": fc,
        "per_block": per_block,
        "checks": checks,
    }


def _outer_segments(records: list[BlockRecord]) -> set[
        tuple[tuple[float, float], tuple[float, float]]]:
    counts: dict[tuple[tuple[float, float], tuple[float, float]], int] = {}
    for rec in records:
        ring = rec.rings[0]
        for i in range(len(ring)):
            a, b = ring[i], ring[(i + 1) % len(ring)]
            key = (a, b) if a < b else (b, a)
            counts[key] = counts.get(key, 0) + 1
    return {k for k, c in counts.items() if c == 1}


def _build_blockage_report(
    chains: list[Chain],
    block_map: dict[str, BlockRecord],
    tol: dict[str, float],
    door_index: dict[str, list[DoorPoint]],
    current_total: int,
    budget: int,
) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    reason_summary: dict[str, int] = {}
    protected_endpoints: list[dict[str, Any]] = []
    feasible_left = 0
    for ch in chains:
        n = len(ch.pairs)
        if not ch.closed:
            for i in (0, n - 1):
                protected_endpoints.append({
                    "chain_id": ch.chain_id,
                    "coord": ch.pairs[i][0].coord,
                    "owners": [ch.owner_a, ch.owner_b],
                    "reason": "连接外轮廓或多街坊交汇点，受保护不可删",
                })
        rng = range(n) if ch.closed else range(1, n - 1)
        for i in rng:
            if not ch.active[i]:
                continue
            ev = evaluate_candidate(ch, i, block_map, tol, door_index)
            if ev.feasible:
                # 主循环结束后仍存在可删候选说明调度有缺陷，计数暴露而非静默
                feasible_left += 1
                continue
            for reason in ev.reasons:
                reason_summary[reason] = reason_summary.get(reason, 0) + 1
            candidates.append({
                "chain_id": ch.chain_id,
                "vertex_index": i,
                "coord": ch.pairs[i][0].coord,
                "owners": [ch.owner_a, ch.owner_b],
                "reasons": ev.reasons,
                "detail": ev.detail,
            })
    return {
        "current_vertex_count": current_total,
        "vertex_budget": budget,
        "excess_vertices": max(0, current_total - budget),
        "blocked_candidate_count": len(candidates),
        "feasible_candidate_left": feasible_left,
        "reason_summary": reason_summary,
        "protected_endpoints": protected_endpoints,
        "candidates": candidates,
        "note": "所有剩余共边内部候选点在当前约束下均不可删除；"
                "可放宽面积误差上限、调整门牌位置或提高顶点预算后重试。",
    }
