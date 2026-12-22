"""路线描述符的内部查询适配与共享常量（#455 复审收口）。

为什么单开这个内部模块而不是往 ``route_capabilities`` 加查询口：``#456`` 冻结的对外
接口只有「描述符 ``RouteCapability`` + 两个查询口（按 brief 查、列全表）」；这里只做
调用方适配（合成只读查询、兼容缺字段的旧夹具、从全表派生共享流/帧常量、身份谓词
与主流面×帧变体复合谓词），不扩大能力表的公共 API，也不把路线事实再抄成第二份
字面量表（复合谓词自 #466 起收进这里，调用点不再各写一份合取）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .route_capabilities import (
    FRAME_VARIANTS,
    RouteCapability,
    all_route_capabilities,
    route_capabilities,
)


@dataclass
class RouteQuery:
    """只带路线三字段的最小查询形状（#460 复审收口唯一副本）。

    不 import ``Brief``：组装器、校验器与分段规划不该被 brief 解析/磁盘依赖拖住，
    能力表也只读这三个属性。非冻结是为了与 ``_BriefLike`` 的可写协议成员相容。
    """
    mode: str
    variant: str = "T2VA"
    director_mode: str = ""


def lookup_route(
    mode: str, variant: str = "T2VA", director_mode: str = "",
) -> RouteCapability:
    """按三字段查能力描述符；所有合成查询都经这一处，避免各自拼 Brief 形状。"""
    return route_capabilities(RouteQuery(
        mode=mode, variant=variant, director_mode=director_mode))


def brief_descriptor(brief: Any) -> RouteCapability:
    """宽松读取旧夹具/测试里的部分 brief 形状，缺字段时回落默认占位。

    #457 前的旧函数大多只摸 ``brief.mode``（例如 ``_is_director_t2v`` 对缺
    ``director_mode`` 的命名空间也容错）；这里用 ``getattr`` 补默认再查表，
    与真实 ``Brief`` 的合法路线结果完全相同，不拖回属性访问异常。
    """
    return route_capabilities(RouteQuery(
        mode=getattr(brief, "mode", ""),
        variant=getattr(brief, "variant", "T2VA"),
        director_mode=str(getattr(brief, "director_mode", "") or ""),
    ))


def director_mode_capability(mode: Any) -> RouteCapability:
    """合成导演台模式描述符（#457）：未知/None 也走表内同一份保守回落。"""
    return lookup_route("director", director_mode=str(mode or ""))


# 以下规范描述符全部从唯一能力表按结构字段筛出，不重抄行、不按路线词字面量比较。
_TABLE = all_route_capabilities()

CANONICAL_BASE_CAPABILITY = next(
    row for row in _TABLE
    if row.post_stage1_flow == "base_complete"
    and row.variant == "T2VA"
    and row.selectable
)
CANONICAL_REF_CAPABILITY = next(
    row for row in _TABLE
    if row.post_stage1_flow == "ref_asset_segment"
)
CANONICAL_DIRECTOR_T2V_CAPABILITY = next(
    row for row in _TABLE
    if row.post_stage1_flow == "director_stage2_pack"
    and row.variant == "T2VA"
    and row.selectable
    and not row.emits_frame_prompts
    and not row.emits_asset_prompts
    and not row.uses_refs
)

# 阶段 1 后流与帧变体常量的唯一派生点（#455 复审意见 4）：值取自能力表规范行，
# 调用方比较时不再逐处手写字符串；表值漂移时这些常量跟着走，测试另有 parity 守卫。
BASE_COMPLETE_FLOW = CANONICAL_BASE_CAPABILITY.post_stage1_flow
REF_ASSET_SEGMENT_FLOW = CANONICAL_REF_CAPABILITY.post_stage1_flow
DIRECTOR_STAGE2_FLOW = CANONICAL_DIRECTOR_T2V_CAPABILITY.post_stage1_flow

CANONICAL_I2VA_CAPABILITY = next(
    row for row in _TABLE
    if row.post_stage1_flow == BASE_COMPLETE_FLOW
    and row.variant == "I2VA"
    and row.frame_variant == "I2VA"
    and row.selectable
)
CANONICAL_FL2VA_CAPABILITY = next(
    row for row in _TABLE
    if row.post_stage1_flow == BASE_COMPLETE_FLOW
    and row.variant == "FL2VA"
    and row.frame_variant == "FL2VA"
    and row.selectable
)
FRAME_VARIANT_I2VA = CANONICAL_I2VA_CAPABILITY.frame_variant
FRAME_VARIANT_FL2VA = CANONICAL_FL2VA_CAPABILITY.frame_variant

# 可换图的导演台模式描述符集（i2v/fl2v）：身份取自表，准入谓词只查此集合。
DIRECTOR_SWAP_CAPABILITIES = frozenset(
    row for row in _TABLE
    if row.post_stage1_flow == DIRECTOR_STAGE2_FLOW
    and row.requires_opening_still
)


def is_base_descriptor(cap: RouteCapability) -> bool:
    """是否精确的 base 路线（#459 复审）：非法/未知 mode 回落流虽同 base_complete，
    旧判据 ``mode == "base"`` 并不把它们当 base，变体槽与边界规则都不能放行。"""
    return cap.mode == CANONICAL_BASE_CAPABILITY.mode


def is_director_t2v_mode(value: Any) -> bool:
    """导演台模式字符串是否规范 t2v（严格小写；旧公式完整能力身份比较）。"""
    return director_mode_capability(value) == CANONICAL_DIRECTOR_T2V_CAPABILITY


def descriptor_is_director_t2v(cap: RouteCapability) -> bool:
    """已查描述符是否导演台 t2v 流（#458/#459）：只看流派与模式字段。

    为什么不再要求 selectable/不产帧词/不用参考图全堆成凑数条件：非法组合
    ``director + FL2VA + t2v`` 旧判据按主流面 + t2v 为真，表回落行虽然
    ``selectable=False``，导演台流与模式字段仍在；节点闸要恢复旧矩阵等价。
    """
    return (
        cap.post_stage1_flow == DIRECTOR_STAGE2_FLOW
        and cap.director_mode == CANONICAL_DIRECTOR_T2V_CAPABILITY.director_mode
    )


def brief_mainstream_surface(brief: Any) -> bool:
    """旧 ``is_mainstream_brief`` 的宽松等价面（只依赖 brief.mode 的旧动词）。"""
    return brief_descriptor(brief).stage1_mainstream_surface


def legacy_director_t2v_gate(brief: Any) -> bool:
    """旧 t2v 闸的唯一共享实现（fake_pipeline / jobs / nodes 对照基线）。

    ``#427`` 旧公式是「非 ref 主流面 + director_mode 严格串 t2v」；不要求
    路线组合可选中或 variant 规范，故非法组合（base/未知 mode/非标准 variant
    夹带 t2v）与基线逐值等价。
    """
    if brief is None:
        return False
    return bool(
        brief_mainstream_surface(brief)
        and is_director_t2v_mode(getattr(brief, "director_mode", "") or "")
    )


def is_mainstream_fl2va(cap: RouteCapability) -> bool:
    """主流面×FL2VA 帧变体复合谓词（#466 / #465 spec）。

    为什么只收单个已查冻结描述符：编排侧原表达式的帧变体来源有三种（会话简报的
    导演台模式、局部模式变量、计划对象模式），主流面另看会话简报；收成具名谓词后
    两条件只读同一描述符的两个字段，改口径只改一处。未知导演台模式经
    ``director_mode_capability`` 保守回落后帧变体为空，谓词为假；base FL2VA 走该口
    时导演台模式为空同样为假（与 #457 迁移后的旧复合条件等价）。
    """
    return (
        cap.stage1_mainstream_surface
        and cap.frame_variant == FRAME_VARIANT_FL2VA
    )


def is_mainstream_i2va(cap: RouteCapability) -> bool:
    """主流面×I2VA 帧变体复合谓词（#466 / #465 spec）：段步进两处的唯一口径。

    判定与 ``is_mainstream_fl2va`` 同形：先看主流面再看帧变体字段——ref 配
    FL2VA/I2VA 变体时主流面为假即短路，不把非主流面路线误当成主流 I2VA。
    """
    return (
        cap.stage1_mainstream_surface
        and cap.frame_variant == FRAME_VARIANT_I2VA
    )


def is_director_swap_mode(value: Any) -> bool:
    """导演台模式是否属于可换图规范模式（i2v/fl2v），不读取非法 variant。"""
    return director_mode_capability(value) in DIRECTOR_SWAP_CAPABILITIES


def director_swap_slot_supported(
    descriptor: RouteCapability, slot: str, *, allowed: bool,
) -> bool:
    """换图槽位由合成模式描述符决定（#457 复审）：不套用非法 variant 的回落帧变体。"""
    if not allowed:
        return True
    if slot == "opening":
        return descriptor.requires_opening_still
    if slot in ("segment_tail", "film_end"):
        return descriptor.frame_variant == FRAME_VARIANT_FL2VA
    if slot == "segment_first":
        return descriptor.frame_variant == FRAME_VARIANT_I2VA
    return True


def uses_reference_tools(cap: RouteCapability, variant: str) -> bool:
    """参考资产工具旧判据 : ``uses_refs`` 描述符或帧变体元组。

    为什么保留第二项：纯字符串装配口 ``_make_tools`` 对 ``director + I2VA/FL2VA``
    旧判据是 ``variant in FRAME_VARIANTS`` 为真，而导演台占位 Brief 查表回落
    ``uses_refs=False``；合法路线并列时仍由描述符的 ``uses_refs`` 决定来源。
    """
    return cap.uses_refs or variant in FRAME_VARIANTS
