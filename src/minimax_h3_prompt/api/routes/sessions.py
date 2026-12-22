"""工作台会话 API：建、列、详情；执行任务的起、查、取消；事件流 SSE（D2 §7、§8）。

本票之前的 501 占位已被真正的执行入口替换（#217）；事件流归 #218，待办决议与产物
内容分别归 #219/#220。路由顺序是契约的一部分：``{session_id:path}`` 会吞掉斜杠，
所以 ``/jobs``、``/jobs/{job_id}`` 与 ``/events`` 必须注册在
``GET /sessions/{session_id:path}`` **之前**，否则详情路由会把它们当会话标识。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from ...brief_parser import Brief
from ...route_capabilities import RouteCapability, route_capabilities
# flow 字面量只在 route_query 从能力表派生一处（#455 复审意见 4）：创建口、
# 画布分流与 variant 固定口径共享同一组常量，避免改表后逐处漏改。
from ...route_query import (
    BASE_COMPLETE_FLOW,
    DIRECTOR_STAGE2_FLOW,
    REF_ASSET_SEGMENT_FLOW,
)
from ...injection_card import VideoOutputParams
from ...user_revisions import (
    LAYER_ART,
    LAYER_CHARACTER,
    LAYER_FRAME,
    LAYER_STORY,
)
from ...workbench_store import (
    ARTIFACT_MEDIA_TYPES,
    ActionItemOut,
    ArtifactInfo,
    AssetImageInvalid,
    EventLog,
    FrameInvalid,
    JobSummary,
    SegmentVideoInvalid,
    SessionDetail,
    SessionPage,
    WorkbenchSessionStore,
)
from ..media import (
    MEDIA_RESPONSE_HEADERS,
    RANGE_RESPONSE_HEADERS,
    binary_content,
    build_media_response,
)
from ..problems import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    ProblemDetail,
    ProblemError,
)

# 401/403 来自最外层的访问控制（api/auth.py），对所有会话路由都成立；豁免的健康检查
# 与引导端点不在此路由器下，所以它们不会在契约里多出这两个分支。
router = APIRouter(prefix="/api/v1", tags=["sessions"], responses=AUTH_ERROR_RESPONSES)

# 心跳间隔是 spec §8 的 15 秒。写成模块常量而不是字面量 sleep(15)，用例才能把它
# 调小去验证「空闲时真的会发心跳」——否则那条断言要么等 15 秒，要么只能删掉。
SSE_HEARTBEAT_SECONDS = 15.0
# 轮询事件文件的间隔；循环里还会按心跳把它进一步拆细（见 ``_event_stream``）。
SSE_POLL_SECONDS = 0.5

# 409/501 只在会话路由上有意义；仍然让契约声明 problem+json（D2-AC13）。
_SESSION_ERROR_RESPONSES = {
    **COMMON_ERROR_RESPONSES,
    409: {"model": ProblemDetail, "description": "会话状态冲突（problem+json）"},
}


class VideoOutputIn(BaseModel):
    ratio: str
    megapixels: float
    multiple: int


# D6 起时长放开到 4–60 秒（D6-AC1），表单与校验共用同一个上界；旧链「越过 10 秒
# 走长片分段陪跑」已随 #410/#435 退役——现行 base 三档恒不进段循环，ref 恒走分段
# （含 1 段直出），两者都与时长无关（legacy #445 核查，数值常量沿用不变）。范围写
# 在常量里而不是塞进 ``Field(ge=, le=)``：pydantic 的校验失败
# 走通用 422（没有 ``code``），前端只能靠解析文案分支；这个范围是一条**产品规则**，
# 要有自己的稳定错误码。
DURATION_MIN_SECONDS = 4.0
DURATION_MAX_SECONDS = 60.0

# ref 与 director 都不走帧链（ADR 0011 / ADR 0024）：variant 是帧形态，两条路线的
# 服务端固定落这一个占位值，DTO 里因此不出现「有时没有这个字段」。
REF_VARIANT = "T2VA"


class DurationOutOfScope(ProblemError):
    """时长越界：文案给出当前支持的范围，不指向别的票。"""

    status_code = 422
    code = "duration_out_of_scope"


class DirectorModeInvalid(ProblemError):
    """路线或导演台模式不在声明表里（D8 §14）。

    包含已取消的 ``v2v`` / ``rv2v`` / ``mixed``：它们在 #170 被收口掉，旧客户端带
    这些值进来要被**点名拒绝**，而不是静默当成 base 跑下去。
    """

    status_code = 422
    code = "director_mode_invalid"


class DirectorParamMissing(ProblemError):
    """director 路线缺必需参数，或非 director 路线带了导演台参数（D8 §14）。"""

    status_code = 422
    code = "director_param_missing"


class DirectorContinuityInvalid(ProblemError):
    """段间引导模式非法（D8 §4.2）。

    单独一码而不是折进 ``director_mode_invalid``：它对应的是包内 ``continuityMode``，
    前端的出路是「换一个引导模式」，与「选错生成方式」不是同一件事。
    """

    status_code = 422
    code = "director_continuity_invalid"


class ClarificationConflict(ProblemError):
    """自由文本 ``clarifications`` 与结构化问答对同时提交（#338 / spec #332 E1）。

    系统不猜哪个优先：两种形态都落进 ``Brief.clarifications``，靠猜就会让用户答过的
    那一条静默消失。空串按「没提供」处理，只有**两边都有内容**才算冲突。
    """

    status_code = 422
    code = "clarification_conflict"


class CanvasConflict(ProblemError):
    """高层 ``canvas`` 与低层逐档 ``canvases`` 同时提交（#364 / spec #363）。

    同 ``ClarificationConflict`` 的口径：两者都写进 ``Brief.canvases``，系统不猜哪个
    优先——猜错就会让用户选的那一格静默变成另一格。空表与省略同义。
    """

    status_code = 422
    code = "canvas_conflict"


def _validate_duration(duration: float) -> None:
    if DURATION_MIN_SECONDS <= duration <= DURATION_MAX_SECONDS:
        return
    raise DurationOutOfScope(
        f"V1 支持 {DURATION_MIN_SECONDS:g}–{DURATION_MAX_SECONDS:g} 秒；"
        f"收到的 duration={duration:g}。")


# 导演台专属的四个字段：非 director 路线带任何一个都要响（D8 §14）。
_DIRECTOR_FIELDS = (
    "director_mode", "director_node_id", "director_cache_name",
    "director_continuity_mode",
)


def _director_field_is_set(payload: SessionCreate, name: str) -> bool:
    value = getattr(payload, name)
    return bool(str(value or "").strip())


def _route_capability(payload: SessionCreate) -> RouteCapability:
    """把创建请求映射为路线能力描述符（#459）：分流判据只住能力表一处。

    为什么不拿 ``payload`` 直接查表：``SessionCreate.director_mode`` 是可空字段
    （``None`` 表示没给），而能力表身份键要求三字段都是精确字符串；这里按落库
    口径把 ``None`` 归一成空串再查同一张表。构造 ``Brief`` 不跑任何校验或 IO，只是
    给查询口一个三字段载体，未知/非法组合由表内兜底行给出保守默认（不抛错）。
    """
    return route_capabilities(Brief(
        mode=payload.mode,
        variant=payload.variant,
        director_mode=str(payload.director_mode or ""),
    ))


def _validate_route_parameters(payload: SessionCreate) -> None:
    """三条路线的创建参数校验（D7 §4.1 / D8 §4.1–§4.2）。

    - 路线值只认 ``base`` / ``ref`` / ``director`` 三个精确小写值；
    - ``ref`` 不接受帧链变体（ADR 0011）；
    - ``director`` 必须给生成模式（四选一）与节点 id；引导模式缺省 ``guide``；
    - 其它路线带导演台参数 → ``director_param_missing``。

    错的是**请求体字段**，不是会话状态冲突，所以全部落 422 而不是 409。
    路线分支读能力描述符的 ``post_stage1_flow``，不在这里再写一遍 ``mode == ...``
    裸比较（#459：同一份路线事实只允许住在能力表）。
    """
    from ...brief_parser import (
        validate_director_mode,
        validate_route_mode,
    )
    from ...director.pack import CONTINUITY_DEFAULT, validate_continuity_mode
    from ...errors import UserInputError

    try:
        mode = validate_route_mode(payload.mode)
    except UserInputError as exc:
        # 未知路线（含已取消的 v2v/rv2v/mixed）：用导演台错误码而不是 pydantic 的
        # 通用 422——前端要能靠 code 把「选错路线」与「剧情为空」分开。
        raise DirectorModeInvalid(str(exc)) from exc

    capability = _route_capability(payload)
    if capability.post_stage1_flow != DIRECTOR_STAGE2_FLOW:
        extra = [name for name in _DIRECTOR_FIELDS
                 if _director_field_is_set(payload, name)]
        if extra:
            raise DirectorParamMissing(
                f"{mode} 路线不接受导演台参数：{'、'.join(extra)}。")
        if (capability.post_stage1_flow == REF_ASSET_SEGMENT_FLOW
                and payload.variant != REF_VARIANT):
            raise HTTPException(
                422,
                f"ref 路线不走帧链（ADR 0011）：variant 只能是 {REF_VARIANT}，"
                f"收到 {payload.variant!r}。")
        return

    try:
        validate_director_mode(str(payload.director_mode or ""))
    except UserInputError as exc:
        raise DirectorModeInvalid(str(exc)) from exc
    if not str(payload.director_node_id or "").strip():
        raise DirectorParamMissing(
            "director 路线缺导演台节点 id：段缓存目录名由 <缓存名>_<节点id> 决定。")
    try:
        validate_continuity_mode(
            str(payload.director_continuity_mode or CONTINUITY_DEFAULT))
    except ValueError as exc:
        raise DirectorContinuityInvalid(str(exc)) from exc


class ClarificationPair(BaseModel):
    """一条澄清问答对（#338 / spec #332 E1）：问题原样回传、回答由用户填。

    结构化成对提交而不是让前端拼 ``1. Q → A`` 文本：渲染只在后端
    （``clarification.render_clarification_block``），CLI 与工作台因此逐字同形。
    """

    question: str
    answer: str


class CanvasIn(BaseModel):
    """创建口的高层画布（#364 / spec #363）：一组宽高，**按路线解释**。

    同一个字段在 ``ref`` 上落生图侧画布、在 ``director`` 上落成片画幅（对齐到插件
    网格）；解释发生在 ``_canvases_from_payload``，这里只做形状校验。宽高必须是
    正整数——0/负数不是「一个小画布」，而是漏填，让 pydantic 的通用 422 拦下。
    """

    width: int = Field(gt=0)
    height: int = Field(gt=0)


class SessionCreate(BaseModel):
    """建会话的 brief 一次性给全（spec §7；D7 §4.1 放开 ``ref``，D8 放开 ``director``）。

    ``mode`` 只作普通字符串：三路线的合法性由 ``_validate_route_parameters`` 判，
    这样未知路线能拿到稳定的 ``director_mode_invalid``，而不是 pydantic 那份没有
    ``code`` 的通用 422。``ref`` 的参考素材与 ``director`` 的开场首帧**都不进创建
    表单**：前者是会话内资产（建好后上传），后者要等阶段 1 才有画幅可比。

    导演台三个打包参数（节点 id / 段缓存名 / 段间引导模式）在创建时问齐，与 CLI
    「会话开头问一次」是同一时点（``wizard_director.ask_pack_settings``）。``director_mode``
    与 ``director_continuity_mode`` 用 ``None`` 表示「没给」：空串与省略在这两个字段
    上必须分开——引导模式省略要落默认 ``guide``，而不是落一个空串。
    """

    mode: str = "base"
    variant: str = "T2VA"
    # 范围校验在 ``_validate_duration`` 里做（为的是拿到专用错误码）；这里不再写
    # ``gt=0``——pydantic 先拒会把 0/负数拦成没有 code 的通用 422。
    duration: float = 4.0
    style: str = "Cinematic"
    language: str = "Chinese"
    plot: str = Field(min_length=1)
    clarifications: str = ""
    # 结构化澄清问答对（#338）：与 ``clarifications`` 二选一，同时给内容回 422
    # ``clarification_conflict``。空表与省略同义（没提供）。
    clarification_pairs: list[ClarificationPair] = Field(default_factory=list)
    draft: str = ""
    # 低层入口：逐档直填的画布（家族 → 宽高）。与高层 ``canvas`` 二选一，见
    # ``_canvases_from_payload``；空表与省略同义。
    canvases: dict[str, tuple[int, int]] = Field(default_factory=dict)
    # 高层入口（#364）：一组宽高，服务端按路线解释。省略＝「没选」，落空表。
    canvas: CanvasIn | None = None
    video_output: VideoOutputIn | None = None
    director_mode: str | None = None
    director_node_id: str | None = None
    director_cache_name: str | None = None
    director_continuity_mode: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_refs(cls, data: Any) -> Any:
        """``refs`` 已经不在契约里：带它的请求要响，不能静默忽略。

        pydantic 默认忽略未知字段；旧客户端把一串本地路径塞进 ``refs`` 时会以为
        素材登记成功了。这里点名拒绝，让它立刻改成上传接口。
        """
        if isinstance(data, dict) and "refs" in data:
            raise ValueError(
                "创建表单不再接受 refs：参考素材只能建会话后走上传接口。")
        if isinstance(data, dict) and "pipeline" in data:
            # 管线开关已随 #435 删除：显式拒旧客户端，避免静默忽略后
            # 用户以为选链仍生效（pydantic 默认忽略未知字段）。
            raise ValueError(
                "创建表单不再接受 pipeline：旧链已删除，阶段 1 只剩一条统一链。")
        return data


class RevisionIn(BaseModel):
    layer: str = Field(min_length=1)
    text: str = Field(min_length=1)


class FrameSelection(BaseModel):
    """帧槽选择（D4 spec §9）：首/尾各绑本会话一个 D3 素材，都可留空。

    两个字段都是 ``asset_id``（``<会话标识>/<16 位内容哈希>``），不是路径；服务端
    负责归属与存在性校验。首尾都空＝显式跳过（降级为纯文字），不是「没带载荷」。
    """

    first: str | None = None
    last: str | None = None


class ActionItemResolve(BaseModel):
    """决议载荷（spec §7 / D4 §9 / D6 §8 / D7 §6.3 / D8 §7.1）。

    各类人工待办各收一种载荷（现行八路线与旧会话兼容读共用同一个入口）：
    - ``stage1_review`` 收 ``decision``（approve/revise，revise 带 ``revisions``）：
      现行只剩 ref 的阶段 1 审查与设计级修订；旧会话兼容读（legacy #445 核查）；
    - ``mainstream_shot_review`` / ``mainstream_prompt_review``（#407）收
      ``decision``（approve/revise，revise 带 ``revisions``）：现行主流路线
      （base 三档与导演台四模式）的阶段 1 两张检查点；approve 先复核已落盘 QC
      报告，有阻断项回 422 ``qc_blocked``；
    - ``frame_submission`` 收 ``frames``：legacy（#445 核查）——现行八路线无生产者，
      只服务旧 base 帧链会话已挂的 pending 卡；
    - ``segment_video`` 收 ``video_asset_id``（本段视频素材）；
    - ``asset_image`` 收 ``asset_id``（这一件资产图的生成结果，普通素材上传得到），
      或 ``decision="abandon_asset"`` 放弃这一件（#282：模型怎么都画不出来时的出口），
      或 ``decision="reword_reroll"`` / ``"reroll"``（#288 校对不通过的两条出路：前者是
      默认的加法改词——独立作业跑；后者是原词再掷，只重开卡片），
      或 ``decision="accept_image_facts"`` / ``"keep_description"``（#289 四选的另外
      两条：按图改文案只改素材画面事实、生图词不动，本件定稿；明知故犯保留原描述
      只并入补漏，本件定稿），
      或 ``decision="restore_prompt"``（#291：把被旧逻辑改坏的词恢复成阶段 1 原文，
      只在「无轮次账记录的差异」上被接受）；
    - ``asset_extra`` 收 ``decision="submit_extras"`` 与 ``asset_id``（补交的
      视频/音频里最后认可的那一件；文件本身走上传端点、带用户起的语义名登记），
      或 ``decision="no_extras"`` 明确「没有，就这样」（#284）；
    - ``director_start_image`` 收 ``decision="submit_start_image"`` 与
      ``start_asset_id``（必填）/``end_asset_id``（可选）/``confirm_aspect_mismatch``；
    - ``director_segment_tailframe``（#431）收 ``decision="submit_segment_tailframe"``
      与 ``asset_id``（该段新尾帧图，须为本会话已上传图片素材）／
      ``confirm_aspect_mismatch``（画幅超差时）——段尾帧图不在打包面里（包内由
      用户在导演台 UI 挂），项目侧收下的只是「换了哪一段的尾帧图」这一事实，
      服务端据此作废本段（并连带紧邻下一引导段）的段词与尾帧词。

    kind 与载荷的错配由服务端判成 422（``frame_invalid`` / ``segment_video_invalid`` /
    ``asset_image_invalid``，不是 pydantic 的通用 422）。
    """

    decision: Literal[
        "approve", "revise", "submit_start_image", "submit_segment_image",
        "submit_segment_tailframe", "submit_delivery", "abandon_asset",
        "submit_extras", "no_extras", "reword_reroll", "reroll",
        "accept_image_facts", "keep_description", "restore_prompt"] | None = None
    revisions: list[RevisionIn] = Field(default_factory=list)
    frames: FrameSelection | None = None
    # 段视频待办（D6 §8）：本会话已上传的 mp4 素材 id。`Decision` 载荷互斥由路由先拦。
    video_asset_id: str | None = None
    # 素材图待办（D7 §6.3）：本会话已上传的图片素材 id（上传时不带语义名——它是
    # 用户生成的产物图，不是参考素材，不进台账）。
    asset_id: str | None = None
    # 导演台开场首帧与全片尾帧（D8 §7.1）：本会话已上传的图片素材 id。首帧必填，
    # 尾帧可选；两张都不接受本地路径（工作台的素材只能走上传接口）。
    start_asset_id: str | None = None
    end_asset_id: str | None = None
    # 交付归档的最终包（D8 §12 / #266）：本会话已上传的 zip 素材 id。与
    # ``video_asset_id``（成片 mp4）一起、在 ``decision=submit_delivery`` 下提交。
    pack_asset_id: str | None = None
    # 画幅不符时用户必须显式确认（D8 §7.2）：缺这一项回 409 ``aspect_mismatch_unconfirmed``。
    # 用 ``None`` 表示「没给」：``False`` 会让这个**新增可选字段**在契约里变成必填，
    # 存量客户端的 approve/交图请求会整批类型报错。
    confirm_aspect_mismatch: bool | None = None


# 层次归一表（spec §7 的中文别名 + 向导屏幕标签 → 内部四档）。内部取值只住
# ``user_revisions.LAYER_*``，这里不重抄——重抄一份，改档位名时路由会静默收下旧词。
_LAYER_ALIASES: dict[str, str] = {
    "frame": LAYER_FRAME,
    "画面": LAYER_FRAME,
    "只改画面": LAYER_FRAME,
    "character": LAYER_CHARACTER,
    "人物": LAYER_CHARACTER,
    "人物设定": LAYER_CHARACTER,
    "art": LAYER_ART,
    "美术": LAYER_ART,
    "美术场景": LAYER_ART,
    "美术场景道具": LAYER_ART,
    "story": LAYER_STORY,
    "剧情": LAYER_STORY,
    "剧情分镜": LAYER_STORY,
    # spec §7 把最上游那一档写作「全部」；它重跑整条设定链（从编剧起），
    # 内部就是 story 层。两个词都收，不新增第五档。
    "全部": LAYER_STORY,
}


def _normalize_layer(raw: str) -> str:
    key = raw.strip()
    value = _LAYER_ALIASES.get(key) or _LAYER_ALIASES.get(key.lower())
    if value is None:
        raise HTTPException(422, f"不认识的修订层次：{raw!r}；"
                                 "可用：画面 / 人物设定 / 美术场景 / 全部（或内部四档名）。")
    return value


def _store(request: Request) -> WorkbenchSessionStore:
    return request.app.state.session_store


def _runner(request: Request):
    return request.app.state.job_runner


def _clarification_text(payload: SessionCreate) -> str:
    """把创建请求里的两种澄清形态落成 ``Brief.clarifications`` 的正文（#338）。

    自由文本与问答对只认一种：两边都有内容即 422，不猜哪个优先。问答对走
    ``clarification.render_clarification_block``——那是 CLI 与渲染的唯一实现
    （编号 + ``问题 → 回答`` + 效力说明），这里绝不自己拼一份，否则同一格式会有
    两处口径。构造 ``pairs`` 时这里先用 ``if item.answer.strip()`` 滤一遍空白回答：
    它是 422 判据的一部分（空白回答不算「提供了问答对」，不会与自由文本冲突）；
    渲染函数内部还会再滤一次空回答——两道是同一条「空回答＝没澄清」判据的幂等重复
    （先滤只为拿到准确的 422 判据），不是两处口径。
    """
    free_text = payload.clarifications.strip()
    pairs = [
        (item.question, item.answer)
        for item in payload.clarification_pairs
        if item.answer.strip()
    ]
    if free_text and pairs:
        raise ClarificationConflict(
            "clarifications（自由文本）与 clarification_pairs（问答对）不能同时提交："
            "两者都写进会话的澄清块，请二选一。")
    if not pairs:
        return payload.clarifications
    from ...clarification import render_clarification_block

    return render_clarification_block(pairs)


def _canvases_from_payload(payload: SessionCreate) -> dict[str, tuple[int, int]]:
    """把创建请求的两种画布写法归一成落库的 ``Brief.canvases``（#364 / spec #363）。

    高层 ``canvas`` **按路线解释**，复用向导已有的那一对函数、不新写一套：

    - ``ref``：落生图侧画布家族（``CANVAS_CHOICE_FAMILIES``，今天只有 Z-Image）——
      它决定道具与场景参考图的尺寸，不影响成片尺寸（#144 D 的「不许跨档继承」仍成立：
      只写这一档，别的档各自回落 profile 默认）；
    - ``director``：落成片画幅，先对齐到插件网格（``snap_film_size``）、再按当前
      关键帧模型家族展开（``film_frame_canvases``）——与 CLI 的成片画幅问答同源；
    - ``base``：当前零消费者（spec「Out of Scope」），按普通省略处理、**不报错**——
      表单不显示这一格，旧客户端带了也不该被拒。

    低层 ``canvases`` 与高层 ``canvas`` 同时给**内容**回 422：两者都写同一个落库字段，
    系统不猜哪个优先（空表与省略同义，同 ``clarification_pairs`` 的口径）。
    """
    from ...generation import CANVAS_CHOICE_FAMILIES

    if payload.canvas is not None and payload.canvases:
        raise CanvasConflict(
            "canvas（按路线解释的一组宽高）与 canvases（逐档直填）不能同时提交："
            "两者都写进会话的画布表，请二选一。")
    if payload.canvases:
        return dict(payload.canvases)
    if payload.canvas is None:
        return {}
    size = (payload.canvas.width, payload.canvas.height)
    # 路线分流读能力描述符（#459）：ref 与导演台由表内路线能力给出，不在入口
    # 再留一份 ``is_ref_mode``/``is_director_mode`` 调用；未知路线已在
    # ``_validate_route_parameters`` 里被拒，兜底行回落 base 分支（返回空表）。
    capability = _route_capability(payload)
    if capability.post_stage1_flow == REF_ASSET_SEGMENT_FLOW:
        return {family: size for family in CANVAS_CHOICE_FAMILIES}
    if capability.post_stage1_flow == DIRECTOR_STAGE2_FLOW:
        from ...director.film_canvas import film_frame_canvases, snap_film_size
        from ...image_config import load_frame_image_model

        return film_frame_canvases(snap_film_size(*size), load_frame_image_model())
    return {}


def _brief_from_payload(payload: SessionCreate) -> Brief:
    video_output = None
    if payload.video_output is not None:
        try:
            video_output = VideoOutputParams(
                ratio=payload.video_output.ratio,
                megapixels=payload.video_output.megapixels,
                multiple=payload.video_output.multiple,
            )
        except ValueError as exc:
            # 三元组有独立的节点契约校验（比例档/面积/对齐）；越界是请求错误，
            # 不是服务端故障，统一落 422 problem+json。
            raise HTTPException(422, str(exc)) from exc
    from ...director.pack import CONTINUITY_DEFAULT

    capability = _route_capability(payload)
    # 导演台判据与 variant 固定口径同取能力描述符（#459）：flow 只有三条
    # （base_complete / ref_asset_segment / director_stage2_pack），非 base 的两条
    # 正是旧 ``mode in ("ref", "director")`` 覆盖的路线。非法组合由兜底行回落
    # 保守默认，入口已先由 ``_validate_route_parameters`` 拦截。
    is_director = capability.post_stage1_flow == DIRECTOR_STAGE2_FLOW
    return Brief(
        mode=payload.mode,
        # ref 与 director 的 variant 都由服务端固定（见 ``REF_VARIANT``）：ref 不走
        # 帧链（ADR 0011），导演台的 variant 是 T2VA 占位（ADR 0024）。校验已在
        # ``_validate_route_parameters`` 里做过，这里只负责落库口径。
        variant=(REF_VARIANT if capability.post_stage1_flow != BASE_COMPLETE_FLOW
                 else payload.variant),
        director_mode=payload.director_mode or "",
        director_node_id=str(payload.director_node_id or "").strip(),
        director_cache_name=str(payload.director_cache_name or "").strip(),
        # 非 director 的四个字段已在上面被拒（空串与省略都算「没带」），这里一律
        # 落空；director 的引导模式省略时落默认 guide，与 CLI 的同一条默认同源。
        director_continuity_mode=(
            str(payload.director_continuity_mode or CONTINUITY_DEFAULT)
            if is_director else ""),
        duration=payload.duration,
        style=payload.style,
        language=payload.language,
        plot=payload.plot,
        clarifications=_clarification_text(payload),
        draft=payload.draft,
        canvases=_canvases_from_payload(payload),
        video_output=video_output,
    )


def _fingerprint(payload: SessionCreate) -> str:
    """幂等键绑定的请求体摘要；省略字段与显式默认值算同一份请求。"""
    canonical = json.dumps(
        payload.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
        separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@router.post(
    "/sessions",
    status_code=201,
    response_model=SessionDetail,
    responses={
        200: {
            "model": SessionDetail,
            "description": "幂等重放：返回第一次的结果",
            "headers": {
                "Idempotency-Replayed": {
                    "description": "重放标记；首次创建不返回该头",
                    "schema": {"type": "string"},
                },
            },
        },
        **_SESSION_ERROR_RESPONSES,
    },
)
def create_session(
    payload: SessionCreate,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SessionDetail:
    _validate_duration(payload.duration)
    _validate_route_parameters(payload)
    detail, replayed = _store(request).create(
        _brief_from_payload(payload),
        idempotency_key=idempotency_key or None,
        fingerprint=_fingerprint(payload),
    )
    if replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return detail


@router.get(
    "/sessions",
    response_model=SessionPage,
    responses=_SESSION_ERROR_RESPONSES,
)
def list_sessions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
) -> SessionPage:
    try:
        return _store(request).list_sessions(limit=limit, cursor=cursor)
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, "cursor 无效：无法解析分页游标。") from exc


_JOB_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    404: {"model": ProblemDetail, "description": "任务不存在（problem+json）"},
    409: {"model": ProblemDetail, "description": "会话/任务状态冲突（problem+json）"},
}


class JobStartIn(BaseModel):
    """起任务请求体（#417）：可选的「从此节点重试」落点。

    不带 body、带空 body 与带 ``retry_from`` 三种形态并存：前两种与既有
    ``advance`` 逐字同形（旧客户端不带 body 照常工作），第三种才是本票新增。
    落点只给阶段 1 的链上节点名；链外由执行入口点名拒绝（409
    ``retry_node_not_in_chain``），不在这里先判一遍——两处判据会在并发下各说
    各话，这里只做归一。
    """

    retry_from: str = ""


@router.post(
    "/sessions/{session_id:path}/jobs",
    status_code=202,
    response_model=JobSummary,
    responses={
        202: {
            "model": JobSummary,
            "description": "任务已受理（异步执行）",
            "headers": {
                "Idempotency-Replayed": {
                    "description": "重放标记；首次起任务不返回该头",
                    "schema": {"type": "string"},
                },
            },
        },
        **_JOB_RESPONSES,
    },
)
async def start_job(
    session_id: str,
    request: Request,
    response: Response,
    payload: JobStartIn | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobSummary:
    """起一次 ``advance``：202 返回任务对象，执行在后台任务里。

    闸门与单写入者判定在 ``JobRunner.advance`` 的会话临界区里完成；这里不再判一遍，
    否则「先查后写」的两处判据会在并发下各说各话（D2-AC3）。

    带 ``retry_from``（#417）即「从此节点重试」：已完成节点不重跑，落点不在
    所选链上回 409 ``retry_node_not_in_chain`` 而不产生任务。不带 body 与带
    空 body 都是普通推进，行为与本票之前逐字一致。
    """
    retry_from = str(payload.retry_from).strip() if payload is not None else ""
    job, replayed = await _runner(request).advance(
        session_id, idempotency_key=idempotency_key or None,
        retry_from=retry_from or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return job


@router.get(
    "/sessions/{session_id:path}/jobs/{job_id}",
    response_model=JobSummary,
    responses=_JOB_RESPONSES,
)
def get_job(session_id: str, job_id: str, request: Request) -> JobSummary:
    return _runner(request).get_job(session_id, job_id)


@router.post(
    "/sessions/{session_id:path}/jobs/{job_id}/cancel",
    status_code=202,
    response_model=JobSummary,
    responses=_JOB_RESPONSES,
)
async def cancel_job(session_id: str, job_id: str, request: Request) -> JobSummary:
    """请求取消：只打标记，任务在当前节点跑完后才停（**不承诺立即停止**）。"""
    return await _runner(request).cancel(session_id, job_id)


_EVENTS_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    422: {"model": ProblemDetail, "description": "Last-Event-ID 不是事件序号（problem+json）"},
}


def _parse_cursor(header_value: str | None, query_value: str | None) -> int:
    """补发起点：头优先，查询参数兜底（浏览器 ``EventSource`` 不能自定义请求头）。"""
    raw = header_value if header_value not in (None, "") else query_value
    if raw in (None, ""):
        return 0
    try:
        cursor = int(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Last-Event-ID 必须是事件序号（非负整数）。") from exc
    if cursor < 0:
        raise HTTPException(422, "Last-Event-ID 必须是事件序号（非负整数）。")
    return cursor


async def _event_stream(log: EventLog, cursor: int, tail: int) -> AsyncIterator[str]:
    """从 ``cursor`` 之后补发，然后持续跟读；空闲时发心跳注释行。

    补发分两步（#271）：先发 ``seq > cursor`` 的事件，再发 ``cursor`` 之前最近一条
    ``job.progress``——刷新后快照序号就是游标，节点只在旧事件里，不回放它就只剩
    「等待进度…」。旧事件的 ``id`` 小于游标，客户端的 ``lastEventId`` 只升不降。

    读文件走 ``asyncio.to_thread``：长任务本身也在线程池里跑，事件循环必须一直是空的，
    否则详情查询与别的订阅会被拖着（spec §6）。
    """
    resync = cursor > tail
    if resync:
        # 缺口补不上（事件文件被清掉、换了机器）：注释行给人看，
        # ``X-Resync-Required`` 响应头给程序看——注释行浏览器拿不到，光有它等于没信号。
        # 此时一切旧事件都不可信，连「游标那一刻的节点」也不补。
        yield ": resync required：事件序号超出事件流尾号，请重新 GET 详情拿快照\n\n"
    last = cursor
    events = await asyncio.to_thread(log.read, after_seq=last)
    for event in events:
        yield event.sse_frame()
        last = event.seq
    if not resync:
        previous = await asyncio.to_thread(
            log.latest_of_type, "job.progress", up_to_seq=cursor)
        if previous is not None:
            yield previous.sse_frame()
    last_ping = time.monotonic()
    while True:
        events = await asyncio.to_thread(log.read, after_seq=last)
        for event in events:
            yield event.sse_frame()
            last = event.seq
        now = time.monotonic()
        if events:
            last_ping = now
            continue
        heartbeat = SSE_HEARTBEAT_SECONDS
        if now - last_ping >= heartbeat:
            yield ": heartbeat\n\n"
            last_ping = now
        # 睡眠不超过半个心跳：否则心跳会被一次长轮询推后，最坏晚一整个轮询间隔。
        await asyncio.sleep(max(0.01, min(SSE_POLL_SECONDS, heartbeat / 2)))


@router.get(
    "/sessions/{session_id:path}/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": (
                "事件流（SSE）。快照优先：先 GET 详情拿快照，再订阅本流；断线重连带 "
                "Last-Event-ID（或 ?last_event_id=）时先补发序号更大的事件，再补发一条 "
                "游标之前最近的 job.progress（刷新后仍能显示当前节点）；序号超出事件流"
                "尾号时响应头带 X-Resync-Required: true，要求客户端重取快照。"
                "每 15 秒一条心跳注释行；同一会话允许多条并发订阅。"),
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
            "headers": {
                "X-Resync-Required": {
                    "description": "缺口补不上，需要重新 GET 详情拿快照",
                    "schema": {"type": "string"},
                },
            },
        },
        **_EVENTS_RESPONSES,
    },
)
async def stream_events(
    session_id: str,
    request: Request,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    last_event_id: str | None = Query(default=None),
) -> StreamingResponse:
    """订阅会话事件流。

    **快照优先**（spec §8）：先 ``GET /api/v1/sessions/{session_id}`` 拿快照，再订阅
    本流；补不上缺口时按响应头的 ``X-Resync-Required`` 重取快照。
    """
    cursor = _parse_cursor(last_event_id_header, last_event_id)
    store = _store(request)
    # 顺带取详情：会话不存在要在这里就 404——流一旦开始，状态码已经发出去了。
    detail = await asyncio.to_thread(store.get_session, session_id)
    log = EventLog(store.session_directory(session_id), detail.session_id)
    tail = await asyncio.to_thread(log.last_seq)
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    if cursor > tail:
        headers["X-Resync-Required"] = "true"
    return StreamingResponse(
        _event_stream(log, cursor, tail),
        media_type="text/event-stream",
        headers=headers,
    )


_ACTION_ITEM_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    404: {"model": ProblemDetail, "description": "待办不存在（problem+json）"},
    409: {"model": ProblemDetail, "description": "会话/待办状态冲突（problem+json）"},
}


@router.get(
    "/sessions/{session_id:path}/artifacts",
    response_model=list[ArtifactInfo],
    responses=_SESSION_ERROR_RESPONSES,
)
def list_artifacts(session_id: str, request: Request) -> list[ArtifactInfo]:
    """会话的产物清单：与详情里的 ``artifacts`` 同一份来源（目录现扫）。"""
    return _store(request).get_session(session_id).artifacts


_ARTIFACT_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    404: {"model": ProblemDetail,
          "description": "产物不存在、标识越界，或该名字不在登记范围内（problem+json）"},
    413: {"model": ProblemDetail, "description": "文本产物超过 1 MiB（problem+json）"},
    416: {"model": ProblemDetail,
          "description": "媒体产物的 Range 越界、语法非法或多段（problem+json）；"
                         "带 Content-Range: bytes */<len>"},
}

# 契约里的 200 形态同样由登记表派生（#222 §7）：文本表给 text/plain，媒体表给各自的
# Content-Type。端点里只按形态分支，不在这里另抄一份「哪些名字能读」。
_ARTIFACT_CONTENT = {
    "text/plain": {"schema": {"type": "string"}},
    **binary_content(ARTIFACT_MEDIA_TYPES.values()),
}

# GET 与 HEAD 的差别只在**成功**响应有没有体（HEAD 按定义没有）；错误两条路径同形，
# 都是 problem+json，所以共用 ``_ARTIFACT_RESPONSES``。
_ARTIFACT_GET_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "文本产物全文（UTF-8，1 MiB 上限）或媒体产物的整份字节。",
        "content": _ARTIFACT_CONTENT,
        "headers": MEDIA_RESPONSE_HEADERS,
    },
    206: {
        "description": "媒体产物的单段字节范围（Range: bytes=…）。",
        "content": binary_content(ARTIFACT_MEDIA_TYPES.values()),
        "headers": RANGE_RESPONSE_HEADERS,
    },
    **_ARTIFACT_RESPONSES,
}
_ARTIFACT_HEAD_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "与 GET 同头、无体。", "headers": MEDIA_RESPONSE_HEADERS},
    206: {"description": "媒体产物的字节范围，与 GET 同头、无体。",
          "headers": RANGE_RESPONSE_HEADERS},
    **_ARTIFACT_RESPONSES,
}


def _artifact_content_response(artifact_id: str, request: Request) -> Response:
    """按登记形态回产物字节；文本与媒体共用同一个入口，HEAD 由调用方声明。"""
    store = _store(request)
    head = request.method == "HEAD"
    if not store.is_media_artifact(artifact_id):
        _info, text = store.read_artifact_text(artifact_id)
        if head:
            # HEAD 与 GET 同头、无体：长度按 GET 会给的 UTF-8 字节数报。
            return Response(
                status_code=200,
                headers={
                    "Content-Type": "text/plain; charset=utf-8",
                    "Content-Length": str(len(text.encode("utf-8"))),
                },
            )
        return PlainTextResponse(text, media_type="text/plain; charset=utf-8")
    return build_media_response(
        store.resolve_artifact_media(artifact_id),
        request.headers.get("range"),
        request_path=request.url.path,
        head=head,
    )


@router.get(
    "/artifacts/{artifact_id:path}/content",
    response_class=Response,
    responses=_ARTIFACT_GET_RESPONSES,
)
def get_artifact_content(artifact_id: str, request: Request) -> Response:
    """按登记形态读产物（spec §10、#222 §7）。

    文本产物回纯文本（1 MiB 上限），媒体产物回字节并支持单段 Range——形态来自
    ``workbench_store`` 的登记表，这里不认文件名。``artifact_id`` 是
    ``<session_id>/<产物名>``：两边都可能含斜杠（``<主题>/GEN00N`` +
    ``segments/shot-01.md``），切分按登记表的最长合法后缀走，``:path`` 沿用会话
    路由的口径。越界与不存在一律 404 ``artifact_not_found``。
    """
    return _artifact_content_response(artifact_id, request)


@router.head(
    "/artifacts/{artifact_id:path}/content",
    response_class=Response,
    responses=_ARTIFACT_HEAD_RESPONSES,
)
def head_artifact_content(artifact_id: str, request: Request) -> Response:
    """探测产物：与 GET 同头、无体（#222 §6.2 的 HEAD 一格同样适用于成片）。"""
    return _artifact_content_response(artifact_id, request)


@router.get(
    "/sessions/{session_id:path}/action-items",
    response_model=list[ActionItemOut],
    responses=_SESSION_ERROR_RESPONSES,
)
def list_action_items(session_id: str, request: Request) -> list[ActionItemOut]:
    """会话的全部待办（含已决议的）：创建与决议成对可查，前端不必自己攒。"""
    return _store(request).get_session(session_id).action_items


@router.post(
    "/sessions/{session_id:path}/action-items/{item_id}/resolve",
    status_code=202,
    response_model=JobSummary | None,
    responses={
        202: {
            # 202 的响应体形状由返回类型注解派生（``JobSummary | None``）；这里只补
            # 语义说明与幂等头，别再写一份 ``model``——两份会拼出重复的 anyOf。
            "description": (
                "决议已受理，需要重跑的决议在后台执行（异步），响应体为任务摘要；"
                "只挂待办的闸门不启动任务，此时响应体为 null。现行闸门是导演台"
                "段首帧词／段尾帧词审批的 approve；旧链帧链通过审查等闸门为 "
                "legacy 兼容（#445）。"),
            "headers": {
                "Idempotency-Replayed": {
                    "description": "重放标记；首次决议不返回该头",
                    "schema": {"type": "string"},
                },
            },
        },
        **_ACTION_ITEM_RESPONSES,
    },
)
async def resolve_action_item(
    session_id: str,
    item_id: str,
    payload: ActionItemResolve,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobSummary | None:
    """提交人工决定：主流路线（base 三档与导演台四模式）的阶段 1 检查点
    （``mainstream_shot_review``／``mainstream_prompt_review``）``approve`` 续段、
    ``revise`` 按点名镜定向返工或单帧重出；ref 的 ``stage1_review`` ``approve``
    转素材循环、``revise`` 从声明层次重跑阶段 1（旧会话 ``stage1_review`` 批准走
    阶段 2 是 legacy 兼容 #445）。

    其余人工待办复用同一个端点、靠 body 分型（D4 §9）：带 ``frames`` 即帧提交
    （legacy #445：现行八路线无生产者，只服务旧 base 帧链会话已挂的 pending 卡）；
    段视频（``video_asset_id``，D6 §8）、素材图（``asset_id``，D7 §6.3）与导演台
    开场首帧（``decision=submit_start_image`` + ``start_asset_id``，D8 §7.1）同理。
    kind 与载荷错配一律 422（``frame_invalid`` / ``segment_video_invalid`` /
    ``asset_image_invalid``）。

    状态判定与「决议 + 起任务」的原子性都在 ``JobRunner.resolve`` 的会话临界区里，
    这里只把请求体归一成内部词汇，不先查一遍状态（两处判据会在并发下各说各话）。
    """
    revisions: list[dict[str, str]] = []
    if payload.decision == "approve":
        if payload.revisions:
            raise HTTPException(422, "approve 不接受 revisions：通过就是通过。")
    elif payload.decision == "revise":
        if not payload.revisions:
            raise HTTPException(422, "revise 至少要给一条修订。")
    elif payload.decision == "submit_start_image" and payload.revisions:
        raise FrameInvalid("director_start_image 待办不接受 revisions。")
    # 归一化并带上：revise 要走修订回路；「没带 decision 却带 revisions + 素材载荷」
    # 也要带过去，由锁内 kind 判据给对应错误码（这里不抢先判，否则错误码会被
    # 帧提交专用的 frame_invalid 抢先）。
    if (payload.decision == "revise"
            or (payload.decision is None
                and (payload.video_asset_id is not None
                     or payload.asset_id is not None))):
        for revision in payload.revisions:
            text = revision.text.strip()
            if not text:
                raise HTTPException(422, "修订内容不能为空。")
            revisions.append(
                {"layer": _normalize_layer(revision.layer), "text": text})
    if (payload.decision is None and payload.revisions
            and payload.video_asset_id is None and payload.asset_id is None):
        # 帧提交没有修订语义；没有 decision 时若不点名拦下，这条会被静默忽略。
        raise FrameInvalid("帧提交不接受 revisions。")
    # 四套载荷互斥（D4 §9 / D6 §8 / D7 §6.3）：decision 属于审查待办，frames 属于帧
    # 提交待办，video_asset_id 属于段视频待办，asset_id 属于素材图待办。这一层先拦
    # 「同时给了多套」——哪个待办都不接受。
    if payload.decision is not None and payload.frames is not None:
        raise FrameInvalid(
            "decision 与 frames 不能同时提交：审查待办不帧提交，帧待办不 approve/revise。")
    if payload.video_asset_id is not None and (
            (payload.decision is not None
             and payload.decision != "submit_delivery")
            or payload.frames is not None
            or payload.asset_id is not None):
        raise SegmentVideoInvalid(
            "video_asset_id 不能与 decision/frames/asset_id 同时提交：段视频待办只收视频素材"
            "（交付归档除外：它用 decision=submit_delivery 一次交成片与最终包）。")
    if payload.pack_asset_id is not None and payload.decision != "submit_delivery":
        raise FrameInvalid(
            "pack_asset_id 只用于 director_delivery 待办：请带 "
            "decision=submit_delivery，并与 video_asset_id 一起提交。")
    if payload.asset_id is not None and (
            payload.decision is not None
            and payload.decision not in (
                "submit_segment_image", "submit_extras",
                "submit_segment_tailframe")
            or payload.frames is not None):
        raise AssetImageInvalid(
            "asset_id 只能单独提交（asset_image 待办）、与 "
            "decision=submit_segment_image 一起提交（director_segment_image 待办）、"
            "与 decision=submit_segment_tailframe 一起提交"
            "（director_segment_tailframe 待办，#431），"
            "或与 decision=submit_extras 一起提交（asset_extra 待办）。")
    # 导演台首帧的两个字段只服务 ``submit_start_image``：带它们却不带那个 decision，
    # 一定是发错了（D8 §7.1）。空串按「没带」处理，与其他载荷同一条口径。
    start_given = bool(str(payload.start_asset_id or "").strip())
    end_given = bool(str(payload.end_asset_id or "").strip())
    if (start_given or end_given) and payload.decision != "submit_start_image":
        raise FrameInvalid(
            "start_asset_id / end_asset_id 只用于 director_start_image 待办："
            "请带 decision=submit_start_image。")
    # ``confirm_aspect_mismatch`` 同时服务开场首帧（submit_start_image）与 i2v 逐段
    # 首帧图（submit_segment_image，#379 US18）：两者比例超差都要显式确认。
    if payload.confirm_aspect_mismatch and payload.decision not in (
            "submit_start_image", "submit_segment_image",
            "submit_segment_tailframe"):
        raise FrameInvalid(
            "confirm_aspect_mismatch 只用于 director_start_image / "
            "director_segment_image 待办：请带 decision=submit_start_image 或 "
            "submit_segment_image。")
    if (payload.decision is None and payload.frames is None
            and payload.video_asset_id is None and payload.asset_id is None):
        raise HTTPException(
            422,
            "resolve 需要 decision（approve / revise / submit_start_image）、frames、"
            "video_asset_id 或 asset_id。")
    frames: dict[str, str] | None = None
    if payload.frames is not None:
        # 空串与省略同义（前端清空槽位时两种形态都可能出现）；双空字典保留下来，
        # 它是「显式跳过」的载荷，不是「没带载荷」。
        frames = {
            role: value.strip()
            for role, value in (("first", payload.frames.first),
                                ("last", payload.frames.last))
            if value is not None
        }
    video_asset_id = (
        None if payload.video_asset_id is None else payload.video_asset_id.strip())
    asset_id = None if payload.asset_id is None else payload.asset_id.strip()
    start_asset_id = (
        None if payload.start_asset_id is None else payload.start_asset_id.strip())
    end_asset_id = (
        None if payload.end_asset_id is None else payload.end_asset_id.strip())
    pack_asset_id = (
        None if payload.pack_asset_id is None else payload.pack_asset_id.strip())
    job, replayed = await _runner(request).resolve(
        session_id, item_id, decision=payload.decision, revisions=revisions,
        frames=frames, video_asset_id=video_asset_id, asset_id=asset_id,
        start_asset_id=start_asset_id, end_asset_id=end_asset_id,
        pack_asset_id=pack_asset_id,
        confirm_aspect_mismatch=bool(payload.confirm_aspect_mismatch),
        idempotency_key=idempotency_key or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return job


class SegmentReopenIn(BaseModel):
    """换一段载荷（#397 导演台／#425 ref）：``feedback`` 是用户对本段成片的原话意见。

    空/缺省＝换一段：ref 清本段 ``video_asset_id``、重挂 ``segment_video`` 待办，
    段词与段内参考素材子集不动（#265）；导演台级联作废第 N..末段（i2v 只本段 #384）
    并删缓存。非空＝带意见改词（后台任务：#397 导演台按「改词→重打包→记账→作废→
    删缓存」走；#425 ref 起 ``ref_rewrite`` 任务，只换段词 ``detailed_description``，
    其余保留面经 ``assert_ref_rewrite_preserved`` 强制断言，成功后才只废本段视频并
    挂新 ``segment_video`` 待办、不级联）。base 会话两档都不开，回 409
    ``segment_resubmit_unsupported``（中间段换掉会断开下一段帧锚，ADR 0023）。
    """

    feedback: str = ""


_REOPEN_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    200: {
        "description": "段已打回（或改词已受理）：ref 空 feedback 返回新挂出的 "
                       "segment_video 待办；带 feedback（#397 导演台／#425 ref）"
                       "返回改词 job 摘要；导演台空 feedback 级联后没有立刻可返回"
                       "的待办，响应体为 null",
        "headers": {
            "Idempotency-Replayed": {
                "description": "重放标记；首次换段不返回该头",
                "schema": {"type": "string"},
            },
        },
    },
    400: {"model": ProblemDetail,
          "description": "级联要删的路径越出配置根，一个文件都没删（problem+json）"},
    404: {"model": ProblemDetail, "description": "会话或段不存在（problem+json）"},
    409: {"model": ProblemDetail, "description": "会话/段状态冲突（problem+json）"},
}


@router.post(
    "/sessions/{session_id:path}/segments/{index}/reopen",
    response_model=ActionItemOut | JobSummary | None,
    responses=_REOPEN_RESPONSES,
)
async def reopen_segment(
    session_id: str,
    index: int,
    request: Request,
    response: Response,
    payload: SegmentReopenIn | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ActionItemOut | JobSummary | None:
    """把一条**已通过**的段打回，重建下一步（D7 §5.5 / #258；D8 §11 / #265）。

    spec §12 原本写「不新增端点」，用户 2026-11-13 裁定新增这条段级端点。两条新路线
    语义不同构：ref 空 ``feedback`` 只换本段视频（段词与段内参考素材子集不动，重交后
    重过双闸门）；导演台空 ``feedback`` 是**级联**——第 N..末段的通过行作废（i2v 只
    回滚本段，#384）、插件段缓存与旧末帧派生件一并删除，段状态回到 ``pending``，按需
    词由随后起的段 job 重生成，所以这次没有待办可返回（``null``）。base 会话两档都
    回 409 ``segment_resubmit_unsupported``（中间段换掉会断掉下一段的帧锚，ADR 0023）；
    未通过的段回 409 ``segment_not_passed``；级联路径越界回 400
    ``cache_out_of_root`` 且一个文件都没删。

    带意见（``feedback`` 非空）是同一端点的第二条走法，对导演台（#397）与 ref
    （#425）开放：响应体是改词 job 的摘要（同步起 job 不等改词跑完）。导演台按
    「改词→重打包→记账→作废→删缓存」走；ref 起 ``ref_rewrite`` 任务，只换段词画面
    正文（``detailed_description``，其余保留面经 ``assert_ref_rewrite_preserved``
    强制断言），成功后才只废本段视频并挂新 ``segment_video`` 待办（不级联）。改词
    job 失败时段仍 ``passed``（ref 段词保持原样），失败原因在 job 详情里，可重新提交
    意见——请求本身仍是 200，因为「已受理」与「改词成功」是两件事，混成一个码会让
    前端把受理失败和改词失败画成同一个状态。

    状态判定与落盘在 ``JobRunner.reopen_segment`` 的会话临界区里完成，这里不先查
    一遍状态——两处判据会在并发下各说各话。
    """
    feedback = str(payload.feedback or "").strip() if payload is not None else ""
    item, replayed = await _runner(request).reopen_segment(
        session_id, index, feedback=feedback,
        idempotency_key=idempotency_key or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return item


_ASSET_REOPEN_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    200: {
        "description": "已打回：返回按这一件重挂出的 asset_image 待办",
        "headers": {
            "Idempotency-Replayed": {
                "description": "重放标记；首次换图不返回该头",
                "schema": {"type": "string"},
            },
        },
    },
    404: {"model": ProblemDetail,
          "description": "会话不存在，或这一件不在本会话的素材台账里（problem+json）"},
    409: {"model": ProblemDetail,
          "description": "路线不是 ref、素材循环已结束、这一件已放弃/还没定稿，"
                         "或会话有任务在跑（problem+json）"},
}


@router.post(
    "/sessions/{session_id:path}/assets/{asset_id:path}/reopen",
    response_model=ActionItemOut,
    responses=_ASSET_REOPEN_RESPONSES,
)
async def reopen_asset(
    session_id: str,
    asset_id: str,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ActionItemOut:
    """把一件已定稿的参考素材打回：退回未定稿、按这一件重挂待办（#282）。

    #279 只说「换一张图限定在循环内（同一件重开、该行退回未定稿）」，没给触发形状；
    与上面的换段端点同构。**循环结束之后不开这个口**：注入卡与段内子集都在下游用掉了
    那份台账快照，改它属于另一个粗动作（spec「Out of Scope」）。只对 ref——导演台
    r2v 的循环外换图走 #434 的素材替换端点，不走这里的打回重交。

    状态判定与落盘在 ``JobRunner.reopen_asset`` 的会话临界区里完成，这里不先查一遍
    状态——两处判据会在并发下各说各话。
    """
    item, replayed = await _runner(request).reopen_asset(
        session_id, asset_id, idempotency_key=idempotency_key or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return item


class AssetReplaceIn(BaseModel):
    """素材替换载荷（#434）：``new_asset_id`` 是刚按普通素材上传的新正本标识。

    先在上传端点拿新正本（不带语义名、普通素材），再带着它的 ``asset_id``
    走替换端点；``sha256`` 不由客户端带——服务端按盘上正本算 sha16 定位文件，
    台账里记的完整哈希取新正本边车／台账另一行，两种都只认盘上事实，不认请求体。
    """

    new_asset_id: str


class ImageSwapIn(BaseModel):
    """换图载荷（#431 fl2v 三档／#429 i2v 两档）：``slot`` 选哪一档，``asset_id``
    是新图（本会话已上传图片素材）。

    ``segment`` 只在 ``slot="segment_tail"``／``slot="segment_first"`` 时必填
    （换哪一段的尾帧图／首帧图）；开场／全片终帧两档的段号由段表现推（开场恒
    第 1 段、终帧恒末段），带了就只能与那个段号一致——另写一份段号口径会让
    「换终帧却点名中间段」这种错配带着明确段号蒙混过关。``sha256`` 不由客户端
    带，服务端按盘上文件算（与同内容判据同一口径）。
    """

    slot: str
    asset_id: str
    segment: int | None = None
    confirm_aspect_mismatch: bool = False


_IMAGE_SWAP_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    200: {
        "description": "已受理换图：返回替换作业的摘要（后台删词＋强制重打）",
        "headers": {
            "Idempotency-Replayed": {
                "description": "重放标记；首次换图不返回该头",
                "schema": {"type": "string"},
            },
        },
    },
    400: {"model": ProblemDetail,
          "description": "段缓存目录越界，未删除任何文件（problem+json）"},
    404: {"model": ProblemDetail,
          "description": "会话不存在，或新图不在本会话的素材里（problem+json）"},
    409: {"model": ProblemDetail,
          "description": "路线不是导演台 fl2v／i2v（或槽位与路线不配）、"
                         "或会话有任务在跑"
                         "（image_swap_unsupported / session_busy，problem+json）"},
    422: {"model": ProblemDetail,
          "description": "槽位不存在（该段没有对应帧槽）、新图非图片、"
                         "或与现行图同内容（problem+json）"},
}


_ASSET_REPLACE_RESPONSES = {
    **_SESSION_ERROR_RESPONSES,
    200: {
        "description": "已受理替换：返回替换作业的摘要（后台补写废段＋强制重打）",
        "headers": {
            "Idempotency-Replayed": {
                "description": "重放标记；首次替换不返回该头",
                "schema": {"type": "string"},
            },
        },
    },
    400: {"model": ProblemDetail,
          "description": "段缓存目录越界，未删除任何文件（problem+json）"},
    404: {"model": ProblemDetail,
          "description": "会话不存在，或这一件不在本会话的素材台账里（problem+json）"},
    409: {"model": ProblemDetail,
          "description": "路线不是导演台 r2v、素材循环未走完、这一件还没定稿，"
                         "或会话有任务在跑（problem+json）"},
    422: {"model": ProblemDetail,
          "description": "新正本不是图片、不属于本会话，或与现行正本同内容（problem+json）"},
}


@router.post(
    "/sessions/{session_id:path}/assets/{asset_id:path}/replace",
    response_model=JobSummary,
    responses=_ASSET_REPLACE_RESPONSES,
)
async def replace_director_asset(
    session_id: str,
    asset_id: str,
    request: Request,
    response: Response,
    payload: AssetReplaceIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobSummary:
    """把一件已定稿的 r2v 参考素材换成新正本，只废引用它的段（#434）。

    与上面的 ``reopen``（循环内换图，#282）分码、分入口：替换是循环**之外**
    的粗动作——改台账正本、按子集反查废引用段、强制重打导演包；混进一个
    端点会让前端分不清「重交一张图」与「换了正本、废了几段」。响应体是替换
    作业的摘要；替换失败的原因在 job 详情里（已落台账的新正本不回滚，废段
    可由下一次推进补写）。

    准入判据与落盘顺序在 ``JobRunner.replace_director_asset`` 的锁内判定，
    这里不先查一遍状态——两处判据会在并发下各说各话。
    """
    job, replayed = await _runner(request).replace_director_asset(
        session_id, asset_id, new_asset_id=payload.new_asset_id.strip(),
        idempotency_key=idempotency_key or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return job


@router.post(
    "/sessions/{session_id:path}/director/image-swap",
    response_model=JobSummary,
    responses=_IMAGE_SWAP_RESPONSES,
)
async def replace_director_image(
    session_id: str,
    request: Request,
    response: Response,
    payload: ImageSwapIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobSummary:
    """把 fl2v 或 i2v 的某个帧槽换成新图，按对应档半径作废词文件（#431／#429）。

    与上面的素材替换（``/assets/{id}/replace``）分码、分入口：素材替换改台账正本
    并废引用段，这里改帧槽图片并按帧槽半径废段词——混进一个端点会让前端分不清
    「换了正本」与「换了帧槽画面」。五档共用一个端点、一个 ``slot`` 参数：半径判据
    （``cascade.fl2v_image_swap_*``／``cascade.i2v_image_swap_*``）与执行体
    （``_execute_image_swap``）都只住一处，开五个端点就是同一条纪律的五份副本。
    响应体是替换作业的摘要；替换失败的原因在 job 详情里（已落盘的新图不回滚，
    废段可由下一次推进补写）。

    准入判据与落盘顺序在 ``JobRunner.replace_director_image`` 的锁内判定，这里
    不先查一遍状态——两处判据会在并发下各说各话。
    """
    job, replayed = await _runner(request).replace_director_image(
        session_id, slot=payload.slot.strip(),
        asset_id=payload.asset_id.strip(), segment=payload.segment,
        confirm_aspect_mismatch=bool(payload.confirm_aspect_mismatch),
        idempotency_key=idempotency_key or None)
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return job


@router.get(
    "/sessions/{session_id:path}",
    response_model=SessionDetail,
    responses=_SESSION_ERROR_RESPONSES,
)
def get_session(session_id: str, request: Request) -> SessionDetail:
    return _store(request).get_session(session_id)


# 与素材删除端点（assets.py 的 _DELETE_RESPONSES）同形：204 空体，错误走 problem+json。
_DELETE_SESSION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_SESSION_ERROR_RESPONSES,
    404: {"model": ProblemDetail,
          "description": "会话不存在，或标识越界/不是会话目录（problem+json）"},
    409: {"model": ProblemDetail,
          "description": "会话有任务在跑（session_busy，problem+json）"},
}


@router.delete(
    "/sessions/{session_id:path}",
    status_code=204,
    responses=_DELETE_SESSION_RESPONSES,
)
def delete_session(session_id: str, request: Request) -> Response:
    """删掉整个会话目录（#389 / spec #388 会话删除）。

    注册在详情 GET 之后、与详情同路径：``{session_id:path}`` 同样吞斜杠，但方法
    不同（DELETE），且 ``/jobs`` 等子路由只注册了 POST/GET，不会被本端点吞掉。
    同步端点（普通 ``def``）走 FastAPI 线程池，可直接拿存储层线程锁——删除的
    「查状态 + 删目录」与 ``advance`` 写 running 在同一把会话锁内，任一边先动手
    另一边必失败，不另造路由器层锁（#389 并发 AC）。成功 204 空体；不写事件、
    不留登记（spec 明示），鉴权继承中间件、不进豁免面。
    """
    _store(request).delete_session(session_id)
    return Response(status_code=204)
