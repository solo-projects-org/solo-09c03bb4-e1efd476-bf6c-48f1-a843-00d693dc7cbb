# 街坊底图离线精简服务（FastAPI + Shapely）

普查队用的离线精简底图工具：在**只删共边点、两侧同步、外轮廓和共边关系不变、无缝无重叠**
的前提下压缩顶点数，并保证：

- 门牌校核点始终留在**原街坊内部**；
- 每个街坊精简后面积与原图之差不超过给定上限（平方米）；
- 顶点按环计数，闭合点只算一次；
- 达到整图顶点预算即返回精简 GeoJSON；达不到则返回 HTTP 409，
  报告当前点数、超出预算数和每个剩余候选被卡住的具体限制。

服务无状态、无外部依赖，镜像构建完成后可完全离线运行。

## 目录结构

```
app/
  main.py        FastAPI 入口（/health、/simplify）
  models.py      请求模型（Pydantic）
  simplify.py    核心算法：共边链构建、贪心删点、约束校验、拓扑自检
tests/           pytest 测试（35 个用例，含多轮删点回归与优化前快照）
examples/
  request.json        可直接试跑的请求样例
  request_multi_round.json  多轮删点样例（首轮删两点、次轮再删一点）
  try_request.sh      curl 试跑脚本（含 200 达标、多轮删点与 409 未达标三种情况）
Dockerfile
docker-compose.yml
requirements.txt
```

## 启动

```bash
docker compose up -d --build
# 文档（离线可用 Swagger UI）
open http://127.0.0.1:8000/docs
```

不用 Docker 时：

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 试跑

```bash
./examples/try_request.sh
# 或手动：
curl -sS -X POST http://127.0.0.1:8000/simplify \
  -H "Content-Type: application/json" \
  --data-binary @examples/request.json | python3 -m json.tool
```

## 请求字段

| 字段 | 说明 |
| --- | --- |
| `blocks` | 街坊 FeatureCollection，米制坐标，无洞 Polygon，共边顶点精确对齐 |
| `doorplates` | 可选，门牌 Point FeatureCollection，properties 中带所属街坊标识 |
| `area_tolerance_by_block` | 各街坊面积误差上限（m²），key 为街坊标识字符串 |
| `default_area_tolerance` | 逐街坊字典缺省时的默认上限；两者至少提供一个 |
| `vertex_budget` | 正整数，整图顶点预算（按环计、闭合点只算一次） |
| `block_id_field` / `point_id_field` / `point_block_id_field` | 标识字段名，默认均为 `block_id` / `point_id` / `block_id` |

## 响应

- `200`：`status="achieved"`，返回 `geojson`（精简后 FeatureCollection）与 `report`；
- `409`：`status="budget_not_reached"`，同样返回当前最优 `geojson`，
  并在 `report.blockage` 中给出 `excess_vertices`、按原因汇总的 `reason_summary`、
  每个候选的阻塞明细，以及受外轮廓/交汇点保护的 `protected_endpoints`；
- `422`：输入不满足前置条件（含洞、非 Polygon、面重叠、门牌不在原街坊内、缺容差等）。

阻塞原因码：`area_limit`（面积误差超限）、`doorplate_inside_triangle`
（门牌落在删除三角形内）、`chain_endpoint`（共边链端点，接外轮廓/交汇点，受保护）、
`ring_too_small`（再删环就退化）。

## 算法要点

1. **共边链构建**：按无向段统计出现次数，出现两次的段为共边；在共边子图中按顶点度数
   拆成极大折线链，度 ≥3 的多街坊交汇点和度 1 的链端点都不可删。
2. **双向循环链表**：每个街坊环一个链表，共边链的每个顶点持有两侧各一个节点；
   删点时两侧链表同步断链，因此永远不会产生缝或重叠。
3. **增量排序的多轮贪心**：候选代价为删除三角形面积（面积扰动最小优先），
   同面积按“链顺序 + 链内下标”的首轮并列序决胜。排序记录（优先队列）只在首轮
   完整建立；后续各轮仅从排序中移除已删折点，并为**邻点发生改变**的折点重算优先级，
   其余折点沿用已有排序记录，不再每轮全量重建。每轮严格按**轮首**的面积与并列序
   依次尝试；轮到某折点时，再按当时的邻点、门牌与两侧街坊累计面积变化判定能否删除。
   删点后两侧链表跳位，被影响的只有新的直接邻点，故只刷新它们。
   一个候选本轮删不掉不影响其它候选继续尝试，整轮无删点才判定卡死。
4. **三重可行性闸**：① 面积——用有向面积两倍量增量精确累计，两侧各自不超限，
   且累计量计入该街坊在**另一条共边**上的删点；② 门牌——删除三角形覆盖到任一侧
   门牌即拒绝；③ 拓扑——链端点/交汇点/环退化保护。
5. **输出前 Shapely 自检**：环有效、面积逐街坊达标、门牌严格在原街坊内、
   两两无面积重叠、新旧整图并集对称差近似 0（无缝）、外轮廓段集合逐段相等、
   共边新段仍被两侧各持有一次。任一不过都会在 `report.checks` 中暴露。

## 测试

```bash
pip install pytest httpx
pytest -q
```

覆盖：共边两侧同步删点、预算精确达标/未达标、面积容差阻塞、门牌单点阻塞与
“其它边继续尝试”、外轮廓段保持、无缝无重叠自检、三街坊交汇点保护、
两条独立共边链、混合环朝向、422/409/200 接口语义，以及多轮删点的删除顺序、
结果确定性与最终阻塞明细（`tests/test_multi_round.py`）。

## 已知边界

- 仅接受无洞 Polygon（题面前提）；MultiPolygon、带洞几何在入口被拒绝。
- 共边顶点需精确对齐（题面前提）；不对齐会在链构建或面积一致性校验时报 422。
- 闭合共边环在“无洞简单多边形”划分下拓扑上不出现，代码保留该分支但无对应输入形态。
