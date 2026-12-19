"""ref 与 r2v 共用素材规则（issue #448 / spec #437）。

#448 把「每段选哪些参考素材」收成一份**跨路线唯一口径**，ref2va 写段期与导演台 r2v
的规划预算、写段预算校验、打包硬闸、提示词都从这里取值：

- **每段硬上限 4 张**：产品口径（#448 AC3）。官方单次请求上限 9 图仍然住在
  ``ref_capacity.MAX_PICTURES``，那是外部容量契约，**不改它**，也不再拿来当产品目标；
  配置可以往下收紧（例如每段 1 张），但 ``refs_per_segment`` 写多大都不能越过 4。
- **更低目标推荐** ``SEGMENT_PICTURE_RECOMMENDED``：提示词是给模型看的目标，不是
  校验闸；目标低于硬上限，让模型主动少挂图（少挂一张就少一份上下文与接线风险）。
- **选图优先级 人物 > 场景 > 道具**：超预算或超上限时**先舍道具、保留人物与场景**
  （#448 AC2）。人物和场景撑起段落的主体与空间，道具是叙事附属；先舍道具的判据
  挂在 ``ASSET_PRIORITY`` 末位，优先级一被扰动（比如把道具排到前面）测试就红。
- **道具资产按需立**（#448 AC1）写在道具设计师提示词与规划提示词里：只为动作/剧情
  必需立道具，非必要不新增。

本模块刻意只依赖标准库：``segment_refs``、``director.planning``、``director.prompts``、
``director.pack`` 与 ``generation`` 都 import 它，加依赖会把环重新引回来。
"""
from __future__ import annotations

from typing import Iterable, Mapping

# 每段参考素材硬上限（#448 AC3）。产品目标，不是外部容量契约——后者见
# ``ref_capacity.MAX_PICTURES``（官方 9 图），两者名字与用途都分开，防止再被混为一谈。
SEGMENT_PICTURE_HARD_LIMIT = 4

# 提示词里的更低目标推荐（#448 AC3）。必须严格小于硬上限：校验闸是底线，推荐才是
# 模型该照着做的目标。选 2 是因为一段 4-15 秒里真正「要出镜/要参照」的主体通常只有
# 一两个人或一处场景，挂满 4 张只是把无关素材塞进上下文（属规格未定值的取舍，见报告）。
SEGMENT_PICTURE_RECOMMENDED = 2

# 选图与取舍优先级（从高到低，#448 AC2）。顺序即规则本体：排序取这里的下标，
# 「先舍道具」取末位，所以扰动这个元组会让优先级与舍图判据一起发声。
ASSET_PRIORITY: tuple[str, ...] = ("character", "scene", "prop")

# 中文标签。键序与 ``image_config.IMAGE_KINDS`` 保持同一组（``generation.KIND_LABELS``
# 引用本表，``test_image_config`` 钉着 tuple(KIND_LABELS) 的键序）。
ASSET_KIND_LABELS: Mapping[str, str] = {
    "character": "人物",
    "prop": "道具",
    "scene": "场景",
}

# 把优先级写成给模型看的一句：``"人物 > 场景 > 道具"``。动态提示词与报错都取这里，
# 不许各处再手抄一遍「人物、场景、道具」的次序（改一处漏一处就是下一轮分歧源）。
ASSET_PRIORITY_TEXT = " > ".join(ASSET_KIND_LABELS[kind] for kind in ASSET_PRIORITY)

# 优先级名次表：高优先级 = 小下标。未知类别 / 空类别排最后（见 asset_rank）。
_PRIORITY_RANK: Mapping[str, int] = {
    kind: index for index, kind in enumerate(ASSET_PRIORITY)
}


def asset_rank(kind: object) -> int:
    """类别优先级名次：人物 0、场景 1、道具 2；未知/空类别排已知类别之后。

    旧台账与旧调用点不带类别（``""`` / ``None``）时全部同分，稳定排序保持原图号序，
    与改规则前逐字节一致——不能因为多了一张类别表就把历史会话的挂图顺序打乱。
    """
    return _PRIORITY_RANK.get(str(kind or ""), len(ASSET_PRIORITY))


def is_droppable_prop(kind: object) -> bool:
    """超限时是否属于「先舍」的那一类：只认优先级末位的类别（道具）。

    判据从 ``ASSET_PRIORITY`` 末位派生而不是写死 ``== "prop"``：顺序扰动（比如把道具
    排到人物前）时「保护谁、舍谁」必须同步翻转，写到字面量里就只剩排序会被扰动，
    超限测试仍然绿——那样规则就分成了两处口径。未知类别**不算**可舍：保守保留，
    交给原有报错路径点名，绝不在没类别信息时静默丢图（历史会话里没有类别）。
    """
    return str(kind or "") == ASSET_PRIORITY[-1]


def _kind_of(number: int, kinds: Mapping[int, str] | None) -> str:
    """从原号→类别表取一张图的类别；表键是原号（int）。"""
    if not kinds:
        return ""
    return str(kinds.get(number, "") or "")


def order_by_priority(numbers: Iterable[int], *,
                      kinds: Mapping[int, str] | None = None) -> tuple[int, ...]:
    """按「人物 > 场景 > 道具」排序，同类/无类别内部保持原顺序（稳定排序）。

    排序结果决定本段保留图的新编号顺序（ref 路线从 1 重编）与预算清单的展示顺序：
    优先级高的图排在前面，超限裁剪时保留下来的自然就是它们。
    """
    items = list(numbers)
    if not kinds:
        return tuple(items)
    # 用下标而不是 list.index 做稳定排序：原号重复时 index 会取到第一次出现的位置，
    # 同号条目会被错排；下标天然唯一且 O(n log n)。
    indexed = list(enumerate(items))
    indexed.sort(key=lambda pair: (asset_rank(_kind_of(pair[1], kinds)), pair[0]))
    return tuple(number for _, number in indexed)


def select_within_limit(
    numbers: Iterable[int],
    *,
    kinds: Mapping[int, str] | None = None,
    limit: int | None = None,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """在每段上限内按优先级选图：返回 ``(保留, 舍掉)``，两者都按优先级序。

    规则（#448 AC2/AC3）：先按人物 > 场景 > 道具排序；超限时**只舍道具**、人物与
    场景全部保留，道具按优先级内的原顺序取前几张填满余量。人物+场景本身已超限时
    **不静默丢它们**：保留原样返回（长度 > limit）且舍掉道具，由调用方拿这份结果
    点名报错或走回灌——自动丢人物/场景等于替用户改了叙事主体。

    未知类别（``""`` 等旧数据）不算道具也不自动舍：把缺少类别信息的图直接丢掉，
    历史会话就会悄悄少挂图而没有任何报错。
    """
    cap = SEGMENT_PICTURE_HARD_LIMIT if limit is None else int(limit)
    cap = max(cap, 0)
    ordered = order_by_priority(numbers, kinds=kinds)
    if len(ordered) <= cap:
        return ordered, ()
    protected = [n for n in ordered if not is_droppable_prop(_kind_of(n, kinds))]
    props = [n for n in ordered if is_droppable_prop(_kind_of(n, kinds))]
    room = max(cap - len(protected), 0)
    kept_props = props[:room]
    kept_set = set(protected) | set(kept_props)
    kept = tuple(n for n in ordered if n in kept_set)
    dropped = tuple(n for n in ordered if n not in kept_set)
    return kept, dropped


def kinds_by_picture(items: Iterable[object]) -> dict[int, str]:
    """把资产登记表收成「原号 → 类别」表（#448 / #437 复审唯一映射口）。

    调用方（API 的 ``_ref_asset_kinds``、向导的 ``director_asset_kinds``、CLI 规划与
    写段的内联表）此前各自手写一遍 ``{item.picture: item.kind for item in ... if
    item.kind}``：三处同形一旦漏掉 ``if item.kind``，旧会话的空类别就会把真类别盖成
    空串，优先级与先舍道具静默失效。统一到这里，空类别继续不进表（保守不自动舍）。
    """
    kinds: dict[int, str] = {}
    for item in items:
        kind = str(getattr(item, "kind", "") or "")
        if kind:
            kinds[int(getattr(item, "picture"))] = kind
    return kinds


def normalize_kind_map(kinds: Mapping[int, str] | None) -> dict[int, str]:
    """把调用方给的类别表归一成 ``int 原号 → 非空类别``（#437 复审）。

    规划清单、预算闭包与写段子集此前各写一份相同的推导式；空值项丢掉是规则的一部分
    ——缺类别的旧会话图不能被当成道具先舍，必须由原报错路径点名。
    """
    return {int(number): str(kind) for number, kind in (kinds or {}).items() if kind}


def kind_label_suffix(kind: object) -> str:
    """类别标签后缀（如 ``（人物）``）；未知/缺类别返回空串（清单与预算行共用）。"""
    label = ASSET_KIND_LABELS.get(str(kind or ""), "")
    return f"（{label}）" if label else ""


def material_rules_text() -> str:
    """给提示词用的规则句（动态文案唯一来源，数字与优先级全部从常量派生）。

    静态提示词 md 没法 import 常量，文案与常量的一致性由守卫测试按常量值比对；
    动态 f-string 提示词与报错必须调本函数或直接引用常量，不许手写「4 张」。
    """
    return (
        f"每段参考素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张，"
        f"按更低目标推荐控制在 {SEGMENT_PICTURE_RECOMMENDED} 张以内；"
        f"选图顺序遵循 {ASSET_PRIORITY_TEXT}；"
        "超预算或超上限时先舍道具、保留人物与场景。"
    )


__all__ = [
    "ASSET_KIND_LABELS",
    "ASSET_PRIORITY",
    "ASSET_PRIORITY_TEXT",
    "SEGMENT_PICTURE_HARD_LIMIT",
    "SEGMENT_PICTURE_RECOMMENDED",
    "asset_rank",
    "is_droppable_prop",
    "kind_label_suffix",
    "kinds_by_picture",
    "material_rules_text",
    "normalize_kind_map",
    "order_by_priority",
    "select_within_limit",
]
