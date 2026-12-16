"""参考素材容量数字只读端点：``GET /api/v1/ref-capacity``（#423 / spec #414）。

**为什么独立路径**：容量条在素材分区渲染前就要知道上限，与节点清单（#415）、
画布档（#364）同一形态——独立段避开 ``{session_id:path}`` 吞斜杠，会话还没
标识时也能读。

**为什么只投影不复制**：四档数字的唯一真源是 ``ref_capacity`` 的
``MAX_PICTURES / MAX_VIDEOS / MAX_AUDIOS / MAX_FILES``（官方外部契约）。前端
``refCapacity.ts`` 原先按原值镜像一份，改那边这里不跟——投影成端点后，前端只
渲染下发数，容量两层判据（整片层与逐段层）的判定点本票不改，只登记验收面。

只读、不建会话、不落盘。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..problems import AUTH_ERROR_RESPONSES, COMMON_ERROR_RESPONSES

router = APIRouter(prefix="/api/v1", tags=["ref-capacity"], responses=AUTH_ERROR_RESPONSES)

_RESPONSES = COMMON_ERROR_RESPONSES


class RefCapacityOut(BaseModel):
    """参考素材官方容量四档（``ref_capacity`` 常量的投影）。

    ``files`` 是**独立**上限不是三型之和（9+3+3=15 > 12）：前端按这四个数各自
    判红，不相加、不推算（#423 前前端曾镜像这份数，现只读契约）。
    """

    picture: int
    video: int
    audio: int
    files: int


@router.get(
    "/ref-capacity",
    response_model=RefCapacityOut,
    responses=_RESPONSES,
)
def get_ref_capacity() -> RefCapacityOut:
    """容量四档（只读：现取 ``ref_capacity`` 常量，不建会话、不落盘）。"""
    from ...ref_capacity import MAX_AUDIOS, MAX_FILES, MAX_PICTURES, MAX_VIDEOS

    return RefCapacityOut(
        picture=MAX_PICTURES,
        video=MAX_VIDEOS,
        audio=MAX_AUDIOS,
        files=MAX_FILES,
    )
