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
echo "== 3) 故意压低预算触发 409 未达标报告 =="
python3 - <<'PY'
import json, urllib.request, urllib.error
payload = json.load(open("examples/request.json", encoding="utf-8"))
payload["vertex_budget"] = 4  # 低于任何可行点数
req = urllib.request.Request(
    "http://127.0.0.1:8000/simplify",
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
