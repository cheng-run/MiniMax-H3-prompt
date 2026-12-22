"""路线能力表（RouteCapability）：路线事实的唯一住户（#455 / #456）。

为什么单独成深 module 而不是继续散在 ``brief_parser``：
- 一条路线到底走哪条阶段 1 后流、要不要开场静帧、产不产资产图提示词、帧变体怎么算，
  原先分散在 ``brief_parser`` 的十余个函数和 ``generation`` 的帧名表里；调用方按需拼
  判据，改一处就容易漏另一处（#435 收口后多个旧分支已不可达，仍被旧函数带着走）。
- 这里把八条现行路线（base T2VA/I2VA/FL2VA、ref、导演台 t2v/i2v/fl2v/r2v）与一行
  旧兼容 base L2VA 收成一张声明式九行表，每条路线一行 ``RouteCapability``；查询只走
  ``route_capabilities(brief)`` 与 ``all_route_capabilities()`` 两个口。
- 本模块**不导入** ``brief_parser`` 或 ``generation``：它是最底层的词汇与事实表，
  不能反向依赖任何调用方；也不做模型调用或磁盘 IO，保证导入轻、行为确定。
- 行为严格等价首版：未知或非法组合不抛错，按迁移前旧判据的逐字段返回值回落
  （``selectable=False``），不顺手修正恒真判据或不可达分支（#456 范围约束）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

# 路线词汇常量：唯一住户。brief_parser 保留同名导入以兼容既有调用方。
# 顺序即菜单/老路线优先：base 是默认值。
ROUTE_MODES = ("base", "ref", "director")
# 导演台四种生成模式（#170 收口：v2v/rv2v/mixed 已取消，旧值由「模式无效」兜底）。
DIRECTOR_MODES = ("t2v", "i2v", "fl2v", "r2v")
# 导演台里产资产图提示词的生成模式：只剩 r2v（其余模式无参考素材）。
DIRECTOR_ASSET_MODES = ("r2v",)
# 帧锚点变体：首帧 / 首尾帧 / 尾帧。
FRAME_VARIANTS = ("I2VA", "FL2VA", "L2VA")
# 导演台生成模式到首尾帧链帧变体的唯一映射。导演台的 Brief.variant 恒为 T2VA 占位
# （ADR 0024），照读占位会让 i2v/fl2v 静默不产帧词。
_DIRECTOR_FRAME_VARIANTS = {"i2v": "I2VA", "fl2v": "FL2VA"}
# 帧变体 → 根帧词帧名（first/last 顺序）。与 ``generation.variant_frame_names`` 同值；
# 本模块不导入 generation（generation 顶层依赖 brief_parser，会成环），故在此保留
# 不可变映射，并由 `test_route_matrix.py` 的九行等价测试钉住同值。
_ROOT_FRAME_NAMES_BY_VARIANT = {
    "FL2VA": ("first", "last"),
    "I2VA": ("first",),
    "L2VA": ("last",),
}


class _BriefLike(Protocol):
    """查询口只读这三个字段；不导入 Brief 以免反向依赖 brief_parser。"""

    mode: str
    variant: str
    director_mode: str


@dataclass(frozen=True)
class RouteCapability:
    """一条路线的冻结能力描述符（票面三组共 17 字段）。

    身份组说明「这是谁」；流与阶段组说明「阶段 1 之后去哪、术语口是什么」；
    产物与帧组说明「会产什么词、要几张参考图」。冻结避免调用方顺手改表。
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
    root_frame_redo_frames: tuple[str, ...]
    shot_prompt_frame_variant: str
    uses_refs: bool
    min_refs: int


# 声明式九行能力表：八条现行路线 + 一行旧兼容 base L2VA。
# 每行字段值取自迁移前旧函数的逐值实测（#456 表驱动等价比对），不要从实现反算。
_ROUTE_CAPABILITIES: tuple[RouteCapability, ...] = (
    # base T2VA：纯文字，无帧无参考。
    RouteCapability(
        mode="base", variant="T2VA", director_mode="", selectable=True,
        post_stage1_flow="base_complete", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="base",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="T2VA",
        emits_frame_prompts=False, emits_per_shot_first_frames=False,
        root_frame_redo_frames=(), shot_prompt_frame_variant="T2VA",
        uses_refs=False, min_refs=0,
    ),
    # base I2VA：仅首帧，首帧词走逐镜首帧词（根帧文件已退役）。
    RouteCapability(
        mode="base", variant="I2VA", director_mode="", selectable=True,
        post_stage1_flow="base_complete", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="base",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="I2VA",
        emits_frame_prompts=True, emits_per_shot_first_frames=True,
        root_frame_redo_frames=(), shot_prompt_frame_variant="I2VA",
        uses_refs=True, min_refs=1,
    ),
    # base FL2VA：首尾帧，根帧词有首尾两份。
    RouteCapability(
        mode="base", variant="FL2VA", director_mode="", selectable=True,
        post_stage1_flow="base_complete", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="base",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="FL2VA",
        emits_frame_prompts=True, emits_per_shot_first_frames=False,
        root_frame_redo_frames=("first", "last"),
        shot_prompt_frame_variant="FL2VA",
        uses_refs=True, min_refs=2,
    ),
    # ref：多参六段式，走素材循环与段循环，不走阶段 1 主流面。
    RouteCapability(
        mode="ref", variant="T2VA", director_mode="", selectable=True,
        post_stage1_flow="ref_asset_segment", stage1_mainstream_surface=False,
        requires_opening_still=False, segment_prompt_family="ref",
        emits_asset_prompts=True, uses_asset_ledger=True, frame_variant="T2VA",
        emits_frame_prompts=False, emits_per_shot_first_frames=False,
        root_frame_redo_frames=(), shot_prompt_frame_variant="T2VA",
        uses_refs=True, min_refs=1,
    ),
    # 导演台 t2v：无参考、无帧词。
    RouteCapability(
        mode="director", variant="T2VA", director_mode="t2v", selectable=True,
        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="director",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="",
        emits_frame_prompts=False, emits_per_shot_first_frames=False,
        root_frame_redo_frames=(), shot_prompt_frame_variant="",
        uses_refs=False, min_refs=0,
    ),
    # 导演台 i2v：默认需要开场静帧；根首帧词可单帧重出。
    RouteCapability(
        mode="director", variant="T2VA", director_mode="i2v", selectable=True,
        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,
        requires_opening_still=True, segment_prompt_family="director",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="I2VA",
        emits_frame_prompts=True, emits_per_shot_first_frames=False,
        root_frame_redo_frames=("first",), shot_prompt_frame_variant="",
        uses_refs=False, min_refs=0,
    ),
    # 导演台 fl2v：默认需要开场静帧；根首尾帧词可单帧重出。
    RouteCapability(
        mode="director", variant="T2VA", director_mode="fl2v", selectable=True,
        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,
        requires_opening_still=True, segment_prompt_family="director",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="FL2VA",
        emits_frame_prompts=True, emits_per_shot_first_frames=False,
        root_frame_redo_frames=("first", "last"), shot_prompt_frame_variant="",
        uses_refs=False, min_refs=0,
    ),
    # 导演台 r2v：参考图路线，产资产词并登记素材台账，段提示词仍用 ref 家族。
    RouteCapability(
        mode="director", variant="T2VA", director_mode="r2v", selectable=True,
        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="ref",
        emits_asset_prompts=True, uses_asset_ledger=True, frame_variant="",
        emits_frame_prompts=False, emits_per_shot_first_frames=False,
        root_frame_redo_frames=(), shot_prompt_frame_variant="",
        uses_refs=True, min_refs=0,
    ),
    # base L2VA：旧兼容行，仍可被旧会话读入，但新向导不提供（selectable=False）。
    RouteCapability(
        mode="base", variant="L2VA", director_mode="", selectable=False,
        post_stage1_flow="base_complete", stage1_mainstream_surface=True,
        requires_opening_still=False, segment_prompt_family="base",
        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="L2VA",
        emits_frame_prompts=True, emits_per_shot_first_frames=False,
        root_frame_redo_frames=("last",), shot_prompt_frame_variant="L2VA",
        uses_refs=True, min_refs=1,
    ),
)

# 按身份三元组精确匹配；大小写拼错不进表，统一走保守默认。
_CAPABILITY_BY_IDENTITY = {
    (capability.mode, capability.variant, capability.director_mode): capability
    for capability in _ROUTE_CAPABILITIES
}


def all_route_capabilities() -> tuple[RouteCapability, ...]:
    """返回九行声明式能力表（只读元组，不含未知组合兜底行）。"""
    return _ROUTE_CAPABILITIES


def route_capabilities(brief: _BriefLike) -> RouteCapability:
    """查询一条 brief 的能力描述符；未知/非法组合回落保守默认而不抛错。"""
    mode = brief.mode
    variant = brief.variant
    director_mode = brief.director_mode
    matched = _CAPABILITY_BY_IDENTITY.get((mode, variant, director_mode))
    if matched is not None:
        return matched
    return _fallback_capability(mode, variant, director_mode)


def _fallback_capability(mode: str, variant: str, director_mode: str) -> RouteCapability:
    """未知/非法组合的保守默认值，逐字段复刻迁移前旧函数的口径（#456）。

    为什么不抛错：旧调用方（会话读回、外部直接构造 Brief 等）在非法组合下仍靠旧判据
    给出确定行为；首版必须严格行为等价，不能把「静默回落」变成新的报错时点。字段值
    按旧 ``is_ref_mode``/``is_director_mode`` 的严格小写比较与其各能力函数逐条推导：
    - 模式判据只认精确 ``ref`` / ``director``，大写或未知值按 base 侧规则处理；
    - 非导演台的 ``frame_variant``/``shot_prompt_frame_variant`` 沿用旧函数的大小写归一；
    - ``min_refs`` 旧口径不看路线，只看 ``mode == "ref"`` 与变体字面量，故原样保留；
    - ``requires_opening_still`` 与 ``selectable`` 为保守 False（只有表内宣告的现行行
      才会打开；旧代码没有这个字段，不引入新语义）。
    """
    is_ref = mode == "ref"
    is_director = mode == "director"
    mainstream = not is_ref
    if is_ref:
        post_flow = "ref_asset_segment"
        segment_family = "ref"
    elif is_director:
        post_flow = "director_stage2_pack"
        segment_family = "ref" if director_mode == "r2v" else "director"
    else:
        post_flow = "base_complete"
        segment_family = "base"

    emits_asset = (director_mode in DIRECTOR_ASSET_MODES) if is_director else is_ref
    uses_ledger = (director_mode == "r2v") if is_director else is_ref
    if is_director:
        frame_variant = _DIRECTOR_FRAME_VARIANTS.get(director_mode, "")
        emits_frame = frame_variant in FRAME_VARIANTS
        shot_frame_variant = ""
        uses_refs = director_mode == "r2v"
    else:
        frame_variant = str(variant).upper()
        emits_frame = frame_variant in FRAME_VARIANTS
        shot_frame_variant = str(variant or "").upper()
        # 旧 brief_uses_refs 的变体支是大小写敏感的元组成员判断，不能拿归一后的
        # frame_variant 顶替：小写 "i2va" 在旧口径下 uses_refs=False。
        uses_refs = is_ref or variant in FRAME_VARIANTS
    emits_per_shot = (
        not is_ref
        and not is_director
        and str(variant or "").upper() == "I2VA"
    )
    if not mainstream or emits_per_shot:
        root_frames: tuple[str, ...] = ()
    else:
        # 旧 root_frame_redo_frames 延迟调 generation.variant_frame_names，查不到键
        # 返回空表；这里用本地同值映射并保留 KeyError 等价的空表回落。
        root_frames = _ROOT_FRAME_NAMES_BY_VARIANT.get(str(frame_variant).upper(), ())

    if mode == "ref":
        min_refs_value = 1
    elif variant == "FL2VA":
        min_refs_value = 2
    elif variant in ("I2VA", "L2VA"):
        min_refs_value = 1
    else:
        min_refs_value = 0

    return RouteCapability(
        mode=mode, variant=variant, director_mode=director_mode, selectable=False,
        post_stage1_flow=post_flow,
        stage1_mainstream_surface=mainstream,
        requires_opening_still=False,
        segment_prompt_family=segment_family,
        emits_asset_prompts=emits_asset,
        uses_asset_ledger=uses_ledger,
        frame_variant=frame_variant,
        emits_frame_prompts=emits_frame,
        emits_per_shot_first_frames=emits_per_shot,
        root_frame_redo_frames=root_frames,
        shot_prompt_frame_variant=shot_frame_variant,
        uses_refs=uses_refs,
        min_refs=min_refs_value,
    )
