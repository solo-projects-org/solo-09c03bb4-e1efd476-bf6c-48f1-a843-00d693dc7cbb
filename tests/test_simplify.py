"""核心算法测试。"""

from __future__ import annotations

import pytest
from shapely.geometry import Point, Polygon

from app.simplify import SimplifyInputError, simplify

from .factories import doorplates, zigzag_blocks

TOL = {"L": 2.0, "R": 2.0}


def _rings(result: dict) -> dict[str, list[tuple[float, float]]]:
    out = {}
    for feat in result["geojson"]["features"]:
        bid = feat["properties"]["block_id"]
        out[bid] = [tuple(c) for c in feat["geometry"]["coordinates"][0][:-1]]
    return out


def _count(result: dict) -> int:
    return result["report"]["final_vertex_count"]


def test_ring_vertex_count_excludes_closing_point():
    blocks = zigzag_blocks()
    # L: 1 外角 + n+1 共边点 + 1 外角 = n+3；闭合点不重复计
    n_zig = 4
    result = simplify(blocks, None, TOL, None, vertex_budget=1000)
    assert result["report"]["initial_vertex_count"] == 2 * (n_zig + 3)
    assert _count(result) == result["report"]["initial_vertex_count"]


def test_shared_vertices_removed_both_sides_and_budget_achieved():
    blocks = zigzag_blocks(n_zig=4)
    # 每个锯齿三角面积 1.3125，容差 2.0 下贪心可删两个外侧锯齿，共边同步拉直
    result = simplify(blocks, None, TOL, None, vertex_budget=12)
    report = result["report"]
    assert report["status"] == "achieved"
    assert report["final_vertex_count"] <= 12
    rings = _rings(result)
    assert len(rings["L"]) == len(rings["R"])
    # 两侧共边完全一致（同步删点）：每块剩余的 x=0 共边点集合相同
    shared_l = {c for c in rings["L"] if c[0] == 0.0}
    shared_r = {c for c in rings["R"] if c[0] == 0.0}
    assert shared_l == shared_r
    # 外轮廓角点一个不少
    assert set(rings["L"]) >= {(-10.0, 0.0), (-10.0, 10.0), (0.0, 0.0), (0.0, 10.0)}
    assert set(rings["R"]) >= {(10.0, 0.0), (10.0, 10.0), (0.0, 0.0), (0.0, 10.0)}
    checks = report["checks"]
    assert checks["outer_boundary_segments_preserved"] is True
    assert checks["no_gap_or_overlap_footprint"] is True
    assert checks["no_overlap_between_blocks"] is True
    assert checks["shared_edges_preserved_both_sides"] is True


def test_generous_tolerance_straightens_shared_edge_fully():
    blocks = zigzag_blocks(n_zig=4)
    result = simplify(blocks, None, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    report = result["report"]
    # 共边 3 个内部锯齿点全部可删（每删一点两侧共减 2）；
    # 两端点连接外轮廓必须保留，最终每块 4 点、按环计数 8
    assert report["status"] == "achieved"
    assert report["final_vertex_count"] == 8
    rings = _rings(result)
    assert len(rings["L"]) == 4 and len(rings["R"]) == 4
    shared_l = sorted(c for c in rings["L"] if c[0] == 0.0)
    shared_r = sorted(c for c in rings["R"] if c[0] == 0.0)
    assert shared_l == shared_r == [(0.0, 0.0), (0.0, 10.0)]
    assert report["checks"]["outer_boundary_segments_preserved"] is True
    assert report["checks"]["no_gap_or_overlap_footprint"] is True


def test_area_tolerance_blocks_removal():
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    # 极小容忍度：任何锯齿点都删不掉
    tight = {"L": 1e-9, "R": 1e-9}
    result = simplify(blocks, None, tight, None, vertex_budget=8)
    report = result["report"]
    assert report["status"] == "budget_not_reached"
    assert report["final_vertex_count"] == report["initial_vertex_count"]
    assert report["blockage"]["excess_vertices"] > 0
    assert "area_limit" in report["blockage"]["reason_summary"]
    # 每个街坊面积差都在容忍内（没删点则差为 0）
    for info in report["per_block"]:
        assert info["within_tolerance"] is True


def test_doorplate_blocks_specific_vertex_only():
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    # 选在 (0.35,2.5) 最终删除三角形内部、且确实属于 L 的门牌，稳定挡住该点
    pts = doorplates(("D1", 0.05, 2.5, "L"))
    result = simplify(blocks, pts, {"L": 10.0, "R": 10.0}, None, vertex_budget=10)
    report = result["report"]
    blocked = report["blockage"]
    # 无论预算是否达标，门牌都必须仍在原街坊内，且阻塞原因包含门牌约束
    assert report["checks"]["all_doorplates_inside_original_block"] is True
    if report["status"] == "budget_not_reached":
        assert "doorplate_inside_triangle" in blocked["reason_summary"]
        hit = [c for c in blocked["candidates"]
               if "doorplate_inside_triangle" in c["reasons"]]
        assert hit and any("D1" in d for c in hit for d in c["detail"].get(
            "blocked_doorplate_ids", []))

    # 用极低预算强制确认门牌约束最终生效且点仍在面内
    result2 = simplify(blocks, pts, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    poly_l = Polygon(_rings(result2)["L"])
    assert poly_l.contains(Point(0.05, 2.5))
    assert result2["report"]["status"] == "budget_not_reached"
    assert "doorplate_inside_triangle" in result2["report"]["blockage"]["reason_summary"]
    # 被门牌保护的锯齿点仍在输出几何中
    assert (0.35, 2.5) in _rings(result2)["L"]


def test_other_edges_continue_when_one_edge_blocked():
    """一条共边候选点删不掉时，其它候选继续尝试（不中断整体流程）。"""
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    pts = doorplates(("D1", 0.05, 2.5, "L"))
    result = simplify(blocks, pts, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    report = result["report"]
    # 第一个锯齿被门牌挡住，但另外两个锯齿仍被删除
    removed_coords = {r["coord"] for r in report["removals"]}
    assert (0.35, 2.5) not in removed_coords
    assert {(-0.35, 5.0), (0.35, 7.5)} <= removed_coords
    assert len(report["removals"]) == 2
    # 门牌始终在原街坊内
    assert report["checks"]["all_doorplates_inside_original_block"] is True


def test_doorplate_far_away_does_not_block():
    blocks = zigzag_blocks(n_zig=4)
    pts = doorplates(("D1", 9.0, 5.0, "R"), ("D2", -9.0, 5.0, "L"))
    result = simplify(blocks, pts, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    assert result["report"]["status"] == "achieved"
    rings = _rings(result)
    assert Polygon(rings["R"]).contains(Point(9.0, 5.0))
    assert Polygon(rings["L"]).contains(Point(-9.0, 5.0))


def test_budget_already_satisfied_returns_original_geometry():
    blocks = zigzag_blocks()
    initial = 14
    result = simplify(blocks, None, TOL, None, vertex_budget=initial)
    assert result["report"]["status"] == "achieved"
    assert result["report"]["removed_vertex_count"] == 0
    rings_before = {f["properties"]["block_id"]:
                    [tuple(c) for c in f["geometry"]["coordinates"][0]]
                    for f in blocks["features"]}
    rings_after = {f["properties"]["block_id"]:
                   [tuple(c) for c in f["geometry"]["coordinates"][0]]
                   for f in result["geojson"]["features"]}
    assert rings_before == rings_after


def test_default_tolerance_fallback():
    blocks = zigzag_blocks()
    result = simplify(blocks, None, None, 2.0, vertex_budget=12)
    assert result["report"]["status"] == "achieved"

def test_missing_tolerance_rejected():
    with pytest.raises(SimplifyInputError):
        simplify(zigzag_blocks(), None, None, None, vertex_budget=12)


def test_doorplate_outside_original_block_rejected():
    blocks = zigzag_blocks()
    pts = doorplates(("D1", -9.0, 5.0, "R"))  # 实际在左街坊，却挂在右街坊
    with pytest.raises(SimplifyInputError):
        simplify(blocks, pts, TOL, None, vertex_budget=12)


def test_hole_rejected():
    blocks = zigzag_blocks()
    ring = blocks["features"][0]["geometry"]["coordinates"][0]
    hole = [[(-9.0, 1.0), (-8.0, 1.0), (-8.0, 2.0), (-9.0, 2.0), (-9.0, 1.0)]]
    blocks["features"][0]["geometry"]["coordinates"] = [ring] + hole
    with pytest.raises(SimplifyInputError):
        simplify(blocks, None, TOL, None, vertex_budget=12)


def test_non_polygon_rejected():
    blocks = zigzag_blocks()
    blocks["features"][0]["geometry"] = {"type": "MultiPolygon", "coordinates": []}
    with pytest.raises(SimplifyInputError):
        simplify(blocks, None, TOL, None, vertex_budget=12)


def test_three_way_shared_segment_rejected():
    blocks = zigzag_blocks()
    # 复制一个与左街坊共边段相同的几何，制造三段共边
    dup = {
        "type": "Feature",
        "properties": {"block_id": "L2"},
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [[-10.0, 0.0], [0.0, 0.0], [0.0, 10.0], [-10.0, 10.0], [-10.0, 0.0]]
            ],
        },
    }
    blocks["features"].append(dup)
    with pytest.raises(SimplifyInputError):
        simplify(blocks, None, {"L": 2.0, "R": 2.0, "L2": 2.0}, None, vertex_budget=12)


def test_invalid_budget_rejected():
    with pytest.raises(SimplifyInputError):
        simplify(zigzag_blocks(), None, TOL, None, vertex_budget=0)


def test_partial_tolerance_one_block_stuck_other_continues():
    """一条边因一侧面积上限删不掉时，其它边继续尝试。"""
    blocks = zigzag_blocks(n_zig=6, amp=0.35)
    # L 给极小容忍、R 给宽松容忍：共边删点对两侧同时生效，L 卡住则所有共边点都保留
    tol = {"L": 1e-9, "R": 5.0}
    result = simplify(blocks, None, tol, None, vertex_budget=8)
    assert result["report"]["status"] == "budget_not_reached"
    assert result["report"]["final_vertex_count"] == result["report"]["initial_vertex_count"]
    # 但外轮廓、拓扑自检仍然全部通过
    checks = result["report"]["checks"]
    assert checks["outer_boundary_segments_preserved"] is True
    assert checks["no_gap_or_overlap_footprint"] is True


def test_greedy_removes_cheapest_first_and_respects_budget_exact():
    blocks = zigzag_blocks(n_zig=4)
    # 初始 14 点，共边每删一点两侧共减 2；预算 12 恰好只允许删一个候选
    result = simplify(blocks, None, TOL, None, vertex_budget=12)
    report = result["report"]
    assert report["status"] == "achieved"
    assert report["final_vertex_count"] == 12
    assert len(report["removals"]) == 1
    # 删掉的必须是当前最小面积候选（两个外侧锯齿同为 1.3125，中间为 1.75）
    assert report["removals"][0]["triangle_area_m2"] == pytest.approx(1.3125)
