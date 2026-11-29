"""复杂拓扑测试：闭合共边环、三街坊交汇点、多共边链。"""

from __future__ import annotations

from shapely.geometry import Point, Polygon

from app.simplify import simplify

from .factories import doorplates


def _ring(points: list[tuple[float, float]]) -> list[list[float]]:
    closed = points + [points[0]]
    return [list(map(list, closed))]


def _fc(features: list[tuple[str, list[tuple[float, float]]]]) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"block_id": bid},
                "geometry": {"type": "Polygon", "coordinates": _ring(ring)},
            }
            for bid, ring in features
        ],
    }


def test_three_block_junction_vertices_are_protected():
    # 三个矩形街坊 L / M / R：L-M 共边 x=0，M-R 共边 x=5，两条共边都带锯齿，
    # (0,*) 与 (5,*) 的端点是多街坊交汇点，必须保留
    def shared_col(x0: float, amp: float = 0.2) -> list[tuple[float, float]]:
        return [(x0, 0.0), (x0 + amp, 2.5), (x0 - amp, 5.0), (x0 + amp, 7.5), (x0, 10.0)]

    s0 = shared_col(0.0)
    s5 = shared_col(5.0)
    left = [(-10.0, 0.0)] + s0 + [(-10.0, 10.0)]
    # M 沿 CCW：从 (0,0) 沿 s0 上行到 (0,10)，再到 (5,10)，沿 s5 反向回到 (5,0)
    mid = s0 + list(reversed(s5))
    right = [(15.0, 0.0), (15.0, 10.0)] + list(reversed(s5))

    blocks = _fc([("L", left), ("M", mid), ("R", right)])
    tol = {b: 10.0 for b in ("L", "M", "R")}
    result = simplify(blocks, None, tol, None, vertex_budget=8)
    report = result["report"]

    rings = {
        f["properties"]["block_id"]: [tuple(c) for c in f["geometry"]["coordinates"][0][:-1]]
        for f in result["geojson"]["features"]
    }
    # 交汇点 (0,0)/(0,10)/(5,0)/(5,10) 必须全部保留
    for pt in ((0.0, 0.0), (0.0, 10.0), (5.0, 0.0), (5.0, 10.0)):
        assert any(pt in ring for ring in rings.values())
    # 内部锯齿可以删，最终点数应显著下降
    assert report["final_vertex_count"] < report["initial_vertex_count"]
    checks = report["checks"]
    assert checks["outer_boundary_segments_preserved"] is True
    assert checks["no_overlap_between_blocks"] is True
    assert checks["no_gap_or_overlap_footprint"] is True
    assert checks["shared_edges_preserved_both_sides"] is True
    assert checks["all_areas_within_tolerance"] is True


def test_two_independent_shared_chains_both_simplified():
    # L-M 和 M-R 两条独立共边链，各自的删点互不阻塞
    def col(x0: float) -> list[tuple[float, float]]:
        return [(x0, 0.0), (x0 + 0.2, 3.3), (x0 - 0.2, 6.6), (x0, 10.0)]

    s0, s5 = col(0.0), col(5.0)
    blocks = _fc([
        ("L", [(-10.0, 0.0)] + s0 + [(-10.0, 10.0)]),
        ("M", s0 + list(reversed(s5))),
        ("R", [(15.0, 0.0), (15.0, 10.0)] + list(reversed(s5))),
    ])
    tol = {b: 10.0 for b in ("L", "M", "R")}
    result = simplify(blocks, None, tol, None, vertex_budget=12)
    report = result["report"]
    assert report["status"] == "achieved"
    # 两条链上各有 2 个内部点，全部删除 => 每块回到矩形，三块各 4 点共 12 点
    assert report["removed_vertex_count"] == 8  # 4 个共边点 × 两侧
    assert report["final_vertex_count"] == 12
    assert report["checks"]["no_gap_or_overlap_footprint"] is True


def test_doorplate_in_middle_block_survives_multichain():
    def col(x0: float) -> list[tuple[float, float]]:
        return [(x0, 0.0), (x0 + 0.2, 3.3), (x0 - 0.2, 6.6), (x0, 10.0)]

    s0, s5 = col(0.0), col(5.0)
    blocks = _fc([
        ("L", [(-10.0, 0.0)] + s0 + [(-10.0, 10.0)]),
        ("M", s0 + list(reversed(s5))),
        ("R", [(15.0, 0.0), (15.0, 10.0)] + list(reversed(s5))),
    ])
    pts = doorplates(("D1", 2.5, 5.0, "M"))
    tol = {b: 10.0 for b in ("L", "M", "R")}
    result = simplify(blocks, pts, tol, None, vertex_budget=10)
    assert result["report"]["checks"]["all_doorplates_inside_original_block"] is True
    # 门牌在 M 中部，远离两条共边删除三角形，不应阻塞
    rings_m = [tuple(c) for c in next(
        f for f in result["geojson"]["features"]
        if f["properties"]["block_id"] == "M"
    )["geometry"]["coordinates"][0][:-1]]
    assert Polygon(rings_m).contains(Point(2.5, 5.0))


def test_output_rings_remain_closed_and_simple():
    def col(x0: float) -> list[tuple[float, float]]:
        return [(x0, 0.0), (x0 + 0.2, 3.3), (x0 - 0.2, 6.6), (x0, 10.0)]

    s0 = col(0.0)
    blocks = _fc([
        ("L", [(-10.0, 0.0)] + s0 + [(-10.0, 10.0)]),
        ("R", [(10.0, 0.0), (10.0, 10.0)] + list(reversed(s0))),
    ])
    result = simplify(blocks, None, {"L": 10.0, "R": 10.0}, None, vertex_budget=8)
    for feat in result["geojson"]["features"]:
        coords = feat["geometry"]["coordinates"][0]
        assert coords[0] == coords[-1]  # 规范闭合
        poly = Polygon(coords)
        assert poly.is_valid and poly.area > 0
