"""多轮删点回归测试。

这些用例锁定“每轮按轮首面积与原并列顺序尝试删点、后续轮只更新受影响折点”
的调度语义：断言的删除顺序、精简 GeoJSON 与最终阻塞明细均与原实现逐字节一致。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.simplify import simplify

from .factories import doorplates, zigzag_blocks

GOLDEN = Path(__file__).with_name("golden_multi_round.json")


def _coord(r: dict) -> tuple[float, float]:
    return tuple(r["coord"])


def test_multi_round_removal_order_is_stable():
    """首轮删两个外侧锯齿，中间锯齿只有在其邻点改变后才于下一轮可删。"""
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    result = simplify(blocks, None, {"L": 2.0, "R": 2.0}, None, vertex_budget=8)
    report = result["report"]

    assert report["status"] == "achieved"
    assert report["initial_vertex_count"] == 14
    assert report["final_vertex_count"] == 8
    # 删除顺序：两个轮首最小面积点，随后是邻点改变后才变小的中间点
    assert [_coord(r) for r in report["removals"]] == [
        (0.35, 2.5),   # round 1
        (-0.35, 5.0),  # round 1
        (0.35, 7.5),   # round 2（首轮时面积 2.5 超容差，邻点改变后可删）
    ]
    assert [r["triangle_area_m2"] for r in report["removals"]] == [
        1.3125, 2.1875, 1.75,
    ]


def _three_blocks() -> dict:
    """L / M / R 三街坊：M 同时与 L（x=0）和 R（x=5）共边。"""
    ys = [0.0, 2.5, 5.0, 7.5, 10.0]

    def col(x0: float, amps: list[float]) -> list[tuple[float, float]]:
        return [(x0, ys[0])] + [(x0 + a, ys[k + 1]) for k, a in enumerate(amps)] + [
            (x0, ys[-1])]

    def ring(points: list[tuple[float, float]]) -> list[list[list[float]]]:
        return [[list(map(float, p)) for p in points + [points[0]]]]

    s0 = col(0.0, [0.4, -0.4, 0.4])
    s5 = col(5.0, [-0.4, 0.4, -0.4])
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"block_id": "L"},
             "geometry": {"type": "Polygon", "coordinates": ring(
                 [(-10.0, 0.0)] + s0 + [(-10.0, 10.0)])}},
            {"type": "Feature", "properties": {"block_id": "M"},
             "geometry": {"type": "Polygon", "coordinates": ring(
                 s0 + list(reversed(s5)))}},
            {"type": "Feature", "properties": {"block_id": "R"},
             "geometry": {"type": "Polygon", "coordinates": ring(
                 [(15.0, 0.0), (15.0, 10.0)] + list(reversed(s5)))}},
        ],
    }


def _golden_cases() -> dict[str, dict]:
    """与 tests/golden_multi_round.json 生成时完全一致的请求参数。"""
    return {
        "zig_multi_round": dict(
            blocks_fc=zigzag_blocks(n_zig=4, amp=0.35), doorplates_fc=None,
            area_tolerance={"L": 2.0, "R": 2.0}, default_tolerance=None,
            vertex_budget=8),
        "zig_doorplate_blocked": dict(
            blocks_fc=zigzag_blocks(n_zig=4, amp=0.35),
            doorplates_fc=doorplates(("D1", 0.05, 2.5, "L")),
            area_tolerance={"L": 10.0, "R": 10.0}, default_tolerance=None,
            vertex_budget=8),
        "three_cross_edge": dict(
            blocks_fc=_three_blocks(), doorplates_fc=None,
            area_tolerance={"L": 10.0, "M": 2.0, "R": 10.0},
            default_tolerance=None, vertex_budget=10),
        "three_junction": dict(
            blocks_fc=_three_blocks(), doorplates_fc=None,
            area_tolerance={b: 10.0 for b in ("L", "M", "R")},
            default_tolerance=None, vertex_budget=10),
    }


def test_responses_match_pre_change_golden_snapshot():
    """整份响应与优化前实现生成的快照逐字段一致（删除记录、GeoJSON、阻塞明细）。"""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(golden) == set(_golden_cases())
    for name, kwargs in _golden_cases().items():
        actual = simplify(**kwargs)
        assert json.loads(json.dumps(actual, sort_keys=True, default=float)) == golden[name], (
            f"response for {name} diverged from pre-change snapshot")


def test_multi_round_matches_reference_snapshot():
    """同一请求重复计算 bit-level 稳定，且共边两侧同步、无缝隙。"""
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    result = simplify(blocks, None, {"L": 2.0, "R": 2.0}, None, vertex_budget=8)
    snapshot = json.dumps(result, sort_keys=True, default=float)
    # 再次以相同请求重算，必须 bit-level 稳定（无集合遍历顺序等不确定性）
    again = simplify(blocks, None, {"L": 2.0, "R": 2.0}, None, vertex_budget=8)
    assert json.dumps(again, sort_keys=True, default=float) == snapshot
    report = result["report"]
    # 共边两侧同步删点：两块剩余 x=0 共边点集合相同
    rings = {
        f["properties"]["block_id"]: [tuple(c) for c in f["geometry"]["coordinates"][0][:-1]]
        for f in result["geojson"]["features"]
    }
    assert {c for c in rings["L"] if c[0] == 0.0} == {
        c for c in rings["R"] if c[0] == 0.0}
    assert report["checks"]["shared_edges_preserved_both_sides"] is True
    assert report["checks"]["no_gap_or_overlap_footprint"] is True


def test_blocked_candidate_reevaluated_next_round_with_doorplate():
    """门牌挡住的折点本轮跳过，另一条候选在本轮继续处理（多轮语义）。"""
    blocks = zigzag_blocks(n_zig=4, amp=0.35)
    pts = doorplates(("D1", 0.05, 2.5, "L"))
    result = simplify(blocks, pts, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    report = result["report"]

    assert report["status"] == "budget_not_reached"
    # 被门牌保护的锯齿点从未被删除，但其它锯齿点在后续轮次照常删除
    removed = {_coord(r) for r in report["removals"]}
    assert (0.35, 2.5) not in removed
    assert (-0.35, 5.0) in removed and (0.35, 7.5) in removed
    assert report["blockage"]["reason_summary"]["doorplate_inside_triangle"] == 1
    assert report["checks"]["all_doorplates_inside_original_block"] is True


def test_cross_edge_area_accounting_shared_middle_block():
    """中间街坊 M 的两条共边删点面积累计到同一预算，超过 M 的上限即停。

    M 同时与 L（x=0）和 R（x=5）共边；两侧各自删点的有向面积增量都累加进
    M 的同一个 delta2，因此最终面积差是两条边贡献之和，而非逐边独立比较。
    """
    blocks = _three_blocks()
    # M 上限恰为 2.0：两条共边上的删点面积算术累计，最终 M 面积差正好 2.0
    result = simplify(blocks, None, {"L": 10.0, "M": 2.0, "R": 10.0}, None,
                      vertex_budget=10)
    report = result["report"]
    info_m = next(b for b in report["per_block"] if b["block_id"] == "M")
    assert abs(info_m["abs_area_delta_m2"] - 2.0) < 1e-9
    assert info_m["within_tolerance"] is True
    # 删点同时落在 x=0 与 x=5 两条共边上（两侧贡献都计入 M 的同一预算）
    removed_x = {round(_coord(r)[0], 6) for r in report["removals"]}
    assert {0.4, -0.4, 4.6, 5.4} <= removed_x
    # 若每条共边各按 2.0 独立判定，M 最多只会偏向一侧；累计后仍不越界
    assert report["checks"]["all_areas_within_tolerance"] is True


def test_repeat_request_is_deterministic_multi_block():
    blocks = _three_blocks()
    tol = {b: 10.0 for b in ("L", "M", "R")}
    first = simplify(blocks, None, tol, None, vertex_budget=10)
    second = simplify(blocks, None, tol, None, vertex_budget=10)
    assert json.dumps(first, sort_keys=True, default=float) == json.dumps(
        second, sort_keys=True, default=float)
    report = first["report"]
    assert report["status"] == "budget_not_reached"
    # 多街坊交汇点受保护
    protected = {(0.0, 0.0), (0.0, 10.0), (5.0, 0.0), (5.0, 10.0)}
    removed = {_coord(r) for r in report["removals"]}
    assert not (removed & protected)
    assert report["checks"]["outer_boundary_segments_preserved"] is True
