"""节点清单只读端点：``GET /api/v1/pipeline-nodes``（#415 / spec #414 共享章）。

**为什么是独立路径而不是会话子资源**：进度条的节点标签是全局常量（链定义），与具体
会话无关；挂到会话下会让「刷新页面还没拉到会话」时标签先空一拍。与
``canvas-presets`` / ``clarification-questions`` 同一形态：只读、不建会话。

**为什么只投影不复制表**：清单的唯一真源是 ``node_manifest.build_node_manifest()``
（链常量＋标签表只住在那里一处）。这里再抄一份节点名或标签，就是给「前端手抄标签」
换个地方重演——改链时两处漂移，界面又会出现英文原名。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..problems import AUTH_ERROR_RESPONSES, COMMON_ERROR_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["pipeline"], responses=AUTH_ERROR_RESPONSES)

_RESPONSES = COMMON_ERROR_RESPONSES


class PipelineNodeOut(BaseModel):
    """一个进度节点（``node_manifest.NodeSpec`` 的投影）。

    ``per_segment`` 为真时 ``label`` 是带 ``{n}`` 占位的模板（进度事件里的节点名带
    两位段号，如 ``segment_write-02``）；前端按段号展开，不在两边各写一份正则。
    """

    code: str
    label: str
    modes: list[str]
    chain: str
    children: list[str]
    skip_when: str
    per_segment: bool
    # 导演台生成模式的可见性细分（#437 retro）：空＝四种导演台模式都列出；非空＝
    # 只在这些生成模式下出现（r2v 看不见首帧词/尾帧词，i2v/fl2v 看不见素材循环）。
    director_modes: list[str]


class PipelineNodesOut(BaseModel):
    """节点清单：链定义导出的全部节点（顺序即进度条的展示顺序）。"""

    nodes: list[PipelineNodeOut]


@router.get(
    "/pipeline-nodes",
    response_model=PipelineNodesOut,
    responses=_RESPONSES,
)
def list_pipeline_nodes() -> PipelineNodesOut:
    """节点清单（只读：现取链常量与标签表，不建会话、不落盘）。"""
    from ...node_manifest import build_node_manifest

    return PipelineNodesOut(
        nodes=[
            PipelineNodeOut(
                code=spec.code,
                label=spec.label,
                modes=list(spec.modes),
                chain=spec.chain,
                children=list(spec.children),
                skip_when=spec.skip_when,
                per_segment=spec.per_segment,
                director_modes=list(spec.director_modes),
            )
            for spec in build_node_manifest()
        ],
    )
