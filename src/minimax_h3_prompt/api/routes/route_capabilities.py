"""路线能力表只读端点：``GET /api/v1/route-capabilities``（#462 / spec #455）。

**为什么是独立路径而不是会话子资源**：路线能力是全局常量表，与具体会话无关；
与会话还没有标识时就要渲染路线选择器的前端表单同一形态（同 ``canvas-presets`` /
``pipeline-nodes`` / ``ref-capacity``）。独立段也避开 ``{session_id:path}`` 吞斜杠
那条路由顺序规矩。

**为什么只投影不复制表**：唯一真源是 ``route_capabilities.all_route_capabilities()``
的九行声明式能力表。端点只把每行 ``RouteCapability`` 逐字段投影出去（字段名与描述符
同形），不在这里另写一份路线规则或白名单——前端（#463）改消费这份数据后，改一行
能力表所有调用方自动跟随；端点自己再抄一份就会重演「两处口径各自绿」。

只读、不建会话、不落盘、不依赖请求状态。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..problems import AUTH_ERROR_RESPONSES, COMMON_ERROR_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["route-capabilities"], responses=AUTH_ERROR_RESPONSES)

_RESPONSES = COMMON_ERROR_RESPONSES


class RouteCapabilityOut(BaseModel):
    """一条路线的能力描述符（``route_capabilities.RouteCapability`` 的 JSON 投影）。

    字段名与描述符逐字同形，覆盖身份／流与阶段／产物与帧三组共 17 字段；
    ``root_frame_redo_frames`` 在描述符里是只读元组，JSON 投影为字符串数组。
    只做形状投影、不做任何默认值或推导——值全部现取自 ``RouteCapability`` 实例，
    确保端点不是第二张表。
    """

    # 身份组
    mode: str
    variant: str
    director_mode: str
    selectable: bool
    # 流与阶段组
    post_stage1_flow: str
    stage1_mainstream_surface: bool
    requires_opening_still: bool
    segment_prompt_family: str
    # 产物与帧组
    emits_asset_prompts: bool
    uses_asset_ledger: bool
    frame_variant: str
    emits_frame_prompts: bool
    emits_per_shot_first_frames: bool
    root_frame_redo_frames: list[str]
    shot_prompt_frame_variant: str
    uses_refs: bool
    min_refs: int


class RouteCapabilitiesOut(BaseModel):
    """九行路线能力表（``routes`` 顺序即 ``all_route_capabilities()`` 的声明顺序）。"""

    routes: list[RouteCapabilityOut]


@router.get(
    "/route-capabilities",
    response_model=RouteCapabilitiesOut,
    responses=_RESPONSES,
)
def list_route_capabilities() -> RouteCapabilitiesOut:
    """九行路线能力表（只读：现取 ``all_route_capabilities()``，不建会话、不落盘）。"""
    from ...route_capabilities import all_route_capabilities

    return RouteCapabilitiesOut(
        routes=[
            RouteCapabilityOut(
                mode=capability.mode,
                variant=capability.variant,
                director_mode=capability.director_mode,
                selectable=capability.selectable,
                post_stage1_flow=capability.post_stage1_flow,
                stage1_mainstream_surface=capability.stage1_mainstream_surface,
                requires_opening_still=capability.requires_opening_still,
                segment_prompt_family=capability.segment_prompt_family,
                emits_asset_prompts=capability.emits_asset_prompts,
                uses_asset_ledger=capability.uses_asset_ledger,
                frame_variant=capability.frame_variant,
                emits_frame_prompts=capability.emits_frame_prompts,
                emits_per_shot_first_frames=capability.emits_per_shot_first_frames,
                root_frame_redo_frames=list(capability.root_frame_redo_frames),
                shot_prompt_frame_variant=capability.shot_prompt_frame_variant,
                uses_refs=capability.uses_refs,
                min_refs=capability.min_refs,
            )
            for capability in all_route_capabilities()
        ],
    )
