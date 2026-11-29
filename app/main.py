"""FastAPI 入口：离线可用的街坊底图精简服务。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .models import HealthResponse, SimplifyRequest
from .simplify import SimplifyInputError, simplify

app = FastAPI(
    title="街坊底图精简服务",
    description=(
        "在保持外轮廓与共边关系、无裂缝无重叠的前提下，仅从共边上同步删点，"
        "保证门牌校核点留在原街坊内部、各街坊面积误差不超限。"
    ),
    version="1.0.0",
)


@app.get("/health", response_model=HealthResponse, tags=["service"])
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="block-simplifier")


@app.post("/simplify", tags=["simplify"])
def simplify_endpoint(req: SimplifyRequest) -> JSONResponse:
    try:
        result = simplify(
            blocks_fc=req.blocks,
            doorplates_fc=req.doorplates,
            area_tolerance=req.area_tolerance_by_block,
            default_tolerance=req.default_area_tolerance,
            vertex_budget=req.vertex_budget,
            block_id_field=req.block_id_field,
            point_id_field=req.point_id_field,
            point_block_id_field=req.point_block_id_field,
        )
    except SimplifyInputError as exc:
        return JSONResponse(status_code=422, content={"error": str(exc)})

    status_code = 200 if result["report"]["status"] == "achieved" else 409
    return JSONResponse(status_code=status_code, content=result)
