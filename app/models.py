"""请求/响应模型。GeoJSON 以通用字典接收，业务校验在核心模块完成。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SimplifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blocks: dict[str, Any] = Field(
        ..., description="街坊 FeatureCollection（无洞 Polygon，米制坐标，共边顶点已对齐）"
    )
    doorplates: dict[str, Any] | None = Field(
        default=None,
        description="门牌校核点 FeatureCollection（Point，properties 中带所属街坊标识）",
    )
    area_tolerance_by_block: dict[str, float] | None = Field(
        default=None,
        description="各街坊面积误差上限（平方米），key 为街坊标识（按字符串匹配）",
    )
    default_area_tolerance: float | None = Field(
        default=None,
        description="未在逐街坊字典中给出时使用的默认面积误差上限（平方米）",
    )
    vertex_budget: int = Field(..., gt=0, description="整图顶点预算（按环计数，闭合点只算一次）")
    block_id_field: str = Field(
        default="block_id", description="街坊 properties 中的标识字段名"
    )
    point_block_id_field: str = Field(
        default="block_id", description="门牌 properties 中引用街坊标识的字段名"
    )
    point_id_field: str = Field(
        default="point_id", description="门牌 properties 中的门牌标识字段名"
    )


class HealthResponse(BaseModel):
    status: str
    service: str
