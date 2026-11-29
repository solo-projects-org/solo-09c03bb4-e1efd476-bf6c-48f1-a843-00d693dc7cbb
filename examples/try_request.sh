#!/usr/bin/env bash
# 直接试跑：启动服务后执行本脚本
#   docker compose up -d --build
#   ./examples/try_request.sh
set -euo pipefail

BASE="${BASE_URL:-http://127.0.0.1:8000}"

echo "== 1) 健康检查 =="
curl -sS "${BASE}/health"
echo

echo "== 2) 精简请求（达标返回 200）=="
curl -sS -X POST "${BASE}/simplify" \
  -H "Content-Type: application/json" \
  --data-binary @examples/request.json | python3 -m json.tool

echo
echo "== 2b) 多轮删点请求（首轮删两点，次轮再删一点，返回 200）=="
# 预算 8 时单个轮首无法达标：需第一轮删完后邻点改变，第二轮才能删掉中间锯齿点
python3 - <<'PY'
import json, os, sys, urllib.request, urllib.error

base = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
with open("examples/request_multi_round.json", encoding="utf-8") as fh:
    payload = json.load(fh)
req = urllib.request.Request(
    base + "/simplify",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req) as resp:
        status, body = resp.status, json.loads(resp.read().decode("utf-8"))
except urllib.error.HTTPError as e:  # 预期 200；若为 409 也打印报告便于排查
    status, body = e.code, json.loads(e.read().decode("utf-8"))
report = body["report"]
print("HTTP", status, "status =", report["status"])
print("初始/最终点数 =", report["initial_vertex_count"], "/", report["final_vertex_count"])
print("删除顺序 =", [r["coord"] for r in report["removals"]])
print("面积容差内 =", report["checks"]["all_areas_within_tolerance"])
sys.exit(0 if status == 200 else 1)
PY

echo
echo "== 3) 收紧面积上限与预算，触发 409 未达标报告 =="
python3 - <<'PY'
import json, os, urllib.request, urllib.error
base = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
payload = json.load(open("examples/request.json", encoding="utf-8"))
payload["vertex_budget"] = 10
# 面积上限收到 0.5 m^2：锯齿点删除会超限，全部被 area_limit 卡住
payload["area_tolerance_by_block"] = {"L": 0.5, "R": 0.5}
req = urllib.request.Request(
    base + "/simplify",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    urllib.request.urlopen(req)
except urllib.error.HTTPError as e:
    body = json.loads(e.read().decode("utf-8"))
    print("HTTP", e.code, "status =", body["report"]["status"])
    print("当前点数 =", body["report"]["blockage"]["current_vertex_count"])
    print("卡住原因 =", body["report"]["blockage"]["reason_summary"])
PY
