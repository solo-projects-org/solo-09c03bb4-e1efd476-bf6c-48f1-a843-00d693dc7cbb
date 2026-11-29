"""构造测试数据：两个共边街坊，共边上带若干可删的小折点。"""

from __future__ import annotations

from shapely.geometry import Point


def zigzag_blocks(n_zig: int = 4, amp: float = 0.35) -> dict:
    """左右两个矩形街坊，中间共边为带锯齿的折线。

    每个锯齿顶点都是共边内部点；x=0 为名义分界线，锯齿振幅 amp。
    相邻锯齿方向交替，面积误差部分相互抵消，便于在小容差下删点。
    左街坊占 x∈[-10, 0]，右街坊占 x∈[0, 10]，y∈[0, 10]。
    """
    ys = [i * (10.0 / n_zig) for i in range(n_zig + 1)]
    # 共边顶点（含两端点），交替左右摆动
    shared: list[tuple[float, float]] = [(0.0, 0.0)]
    for k in range(1, n_zig):
        x = amp if k % 2 else -amp
        shared.append((x, ys[k]))
    shared.append((0.0, 10.0))

    left_ring = [(-10.0, 0.0)] + list(shared) + [(-10.0, 10.0)]
    left_ring.append(left_ring[0])
    right_ring = [(10.0, 0.0), (10.0, 10.0)] + list(reversed(shared))
    right_ring.append(right_ring[0])

    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"block_id": "L", "name": "左街坊"},
                "geometry": {"type": "Polygon", "coordinates": [list(map(list, left_ring))]},
            },
            {
                "type": "Feature",
                "properties": {"block_id": "R", "name": "右街坊"},
                "geometry": {"type": "Polygon", "coordinates": [list(map(list, right_ring))]},
            },
        ],
    }


def doorplate(point_id: str, x: float, y: float, block_id: str) -> dict:
    return {
        "type": "Feature",
        "properties": {"point_id": point_id, "block_id": block_id},
        "geometry": {"type": "Point", "coordinates": [x, y]},
    }


def doorplates(*items: tuple[str, float, float, str]) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [doorplate(pid, x, y, bid) for pid, x, y, bid in items],
    }


def point_in(pt: tuple[float, float], block_ring: list[tuple[float, float]]) -> bool:
    from shapely.geometry import Polygon

    return Polygon(block_ring).contains(Point(pt))
