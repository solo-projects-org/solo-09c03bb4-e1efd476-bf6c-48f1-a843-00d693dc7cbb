"""FastAPI 接口测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

from .factories import doorplates, zigzag_blocks

client = TestClient(app)


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_simplify_achieved_returns_200_geojson():
    payload = {
        "blocks": zigzag_blocks(),
        "area_tolerance_by_block": {"L": 10.0, "R": 10.0},
        "vertex_budget": 10,
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["report"]["status"] == "achieved"
    fc = body["geojson"]
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == 2
    for feat in fc["features"]:
        coords = feat["geometry"]["coordinates"][0]
        assert coords[0] == coords[-1]  # 输出仍规范闭合
        # 闭合点只算一次：报告里的计数 == 去重后点数
        bid = feat["properties"]["block_id"]
        info = next(b for b in body["report"]["per_block"] if b["block_id"] == bid)
        assert info["vertex_count"] == len(coords) - 1


def test_simplify_blocked_returns_409_with_report():
    payload = {
        "blocks": zigzag_blocks(),
        "area_tolerance_by_block": {"L": 1e-9, "R": 1e-9},
        "vertex_budget": 8,
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 409
    body = resp.json()
    assert body["report"]["status"] == "budget_not_reached"
    assert body["report"]["blockage"]["current_vertex_count"] > 8
    assert body["report"]["blockage"]["reason_summary"]
    # 未达标也返回当前最优 GeoJSON，便于人工核查
    assert body["geojson"]["type"] == "FeatureCollection"


def test_simplify_input_error_returns_422():
    payload = {"blocks": zigzag_blocks(), "vertex_budget": 10}  # 缺面积上限
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 422
    assert "error" in resp.json()


def test_simplify_with_doorplates():
    payload = {
        "blocks": zigzag_blocks(),
        "doorplates": doorplates(("D1", 9.0, 5.0, "R"), ("D2", -9.0, 5.0, "L")),
        "default_area_tolerance": 10.0,
        "vertex_budget": 8,
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 200
    assert resp.json()["report"]["checks"][
        "all_doorplates_inside_original_block"
    ] is True


def test_unknown_field_rejected():
    payload = {
        "blocks": zigzag_blocks(),
        "default_area_tolerance": 2.0,
        "vertex_budget": 10,
        "bogus": 1,
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 422


def test_custom_id_field_names_are_used():
    # 使用与默认值不同的字段名，验证端到端透传
    blocks = zigzag_blocks()
    for feat in blocks["features"]:
        feat["properties"]["jie_id"] = feat["properties"].pop("block_id")
    door = doorplates(("DP1", 9.0, 5.0, "R"))
    for feat in door["features"]:
        feat["properties"]["menpai_id"] = feat["properties"].pop("point_id")
        feat["properties"]["suoshu_jie"] = feat["properties"].pop("block_id")
    payload = {
        "blocks": blocks,
        "doorplates": door,
        "default_area_tolerance": 10.0,
        "vertex_budget": 10,
        "block_id_field": "jie_id",
        "point_id_field": "menpai_id",
        "point_block_id_field": "suoshu_jie",
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 200
    assert resp.json()["report"]["checks"][
        "all_doorplates_inside_original_block"
    ] is True


def test_doorplate_referencing_missing_block_is_422():
    bad = doorplates(("DP1", 9.0, 5.0, "GHOST"))
    payload = {
        "blocks": zigzag_blocks(),
        "doorplates": bad,
        "default_area_tolerance": 10.0,
        "vertex_budget": 10,
    }
    resp = client.post("/simplify", json=payload)
    assert resp.status_code == 422
    assert "GHOST" in resp.json()["error"]
