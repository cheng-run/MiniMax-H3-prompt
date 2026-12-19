"""FL2VA 单帧定向重出合并与帧词意见拦截纯逻辑（#422）。

判据只走公开行为：
1. ``merge_single_frame_rerun`` 只换点名一侧的帧元组、另一侧元组对象引用不变（结构保证
   「另一帧逐字不动」，不是拷贝后比对）；构造校验照常运行，新侧锚点对不上时由
   ``validate_fl2va_bundle`` 判出（合并函数不吞）。
2. 单帧变体（I2VA 仅首帧／L2VA 仅尾帧）只认自己那一帧（#452 放宽自只认 FL2VA：
   导演台 i2v 的根首帧词、base L2VA 的根尾帧词走同一合并口）；点名该变体不存在的帧
   与未知/非帧变体在合并口拒绝，文案点名「单帧」。
3. ``classify_frame_redo`` 是点名归属的唯一判据（续段执行与前端提示都从这里取）：
   「重出/重掷/重做」类动词 + 单一帧名（中文标签或 first/last、英文大小写不敏感）才
   返回帧名；只点名帧不带重出动词、两帧同现、空文本一律 ``None``。
"""
from __future__ import annotations

import pytest

from minimax_h3_prompt.generation import (
    FL2VAFramePrompt,
    FL2VAPromptBundle,
    merge_single_frame_rerun,
    validate_fl2va_bundle,
)
from minimax_h3_prompt.user_revisions import (
    FRAME_REDO_TARGETS,
    classify_frame_redo,
)


def _row(
    frame: str,
    prompt: str = "Three adventurers inside a medieval tavern interior.",
) -> FL2VAFramePrompt:
    return FL2VAFramePrompt(
        frame=frame, model_family="z_image", positive_prompt=prompt,
        scene_anchor="medieval tavern interior",
        time_seconds=5.0 if frame == "last" else 0.0)


def _bundle(variant: str = "FL2VA", first=("first",), last=("last",)) -> FL2VAPromptBundle:
    return FL2VAPromptBundle(
        scene_anchor="medieval tavern interior",
        first=tuple(_row("first") for _ in first),
        last=tuple(_row("last") for _ in last),
        continuity_constraints=("Keep the same characters.",),
        variant=variant,
    )


# ---------------------------------------------------------------------------
# 1. merge_single_frame_rerun：只换一侧、另一侧元组对象引用不变
# ---------------------------------------------------------------------------


def test_merge_replaces_only_first_and_keeps_last_object():
    """只换 first：last 元组是 bundle 的同一对象（引用都没换）、first 已换且新包能过 validate。"""
    bundle = _bundle()
    fresh = _bundle()
    # 让 fresh 的首帧在正文上可辨认（锚点不变，否则 validate 会判出锚点不一致——那是另一条路）。
    fresh_first = (_row("first", "Three adventurers raise mugs inside a medieval tavern interior."),)
    fresh = FL2VAPromptBundle(
        scene_anchor="medieval tavern interior", first=fresh_first, last=fresh.last,
        continuity_constraints=("Keep the same characters.",), variant="FL2VA")
    result = merge_single_frame_rerun(bundle, "first", fresh)
    assert result.last is bundle.last
    assert result.first is fresh.first
    assert result is not bundle
    assert validate_fl2va_bundle(result, duration=5) == []


def test_merge_replaces_only_last_and_keeps_first_object():
    """只换 last 同理：first 元组引用不变、last 已换。"""
    bundle = _bundle()
    fresh = _bundle()
    fresh_last = (_row("last", "Three adventurers raise mugs inside a medieval tavern interior."),)
    fresh = FL2VAPromptBundle(
        scene_anchor="medieval tavern interior", first=fresh.first, last=fresh_last,
        continuity_constraints=("Keep the same characters.",), variant="FL2VA")
    result = merge_single_frame_rerun(bundle, "last", fresh)
    assert result.first is bundle.first
    assert result.last is fresh.last
    assert validate_fl2va_bundle(result, duration=5) == []


def test_merge_i2va_replaces_first_and_refuses_last():
    """#452：I2VA 单帧变体只认首帧——首帧可合并、尾帧点名在合并口拒。"""
    bundle = _bundle("I2VA", first=("first",), last=())
    fresh = _bundle("I2VA", first=("first",), last=())
    fresh_first = (_row("first", "Three adventurers raise mugs inside a medieval tavern interior."),)
    fresh = FL2VAPromptBundle(
        scene_anchor="medieval tavern interior", first=fresh_first, last=(),
        continuity_constraints=("Keep the same characters.",), variant="I2VA")
    result = merge_single_frame_rerun(bundle, "first", fresh)
    assert result.first is fresh.first
    assert result.last == ()
    assert result.variant == "I2VA"
    with pytest.raises(ValueError, match="单帧"):
        merge_single_frame_rerun(bundle, "last", fresh)


def test_merge_l2va_replaces_last_and_refuses_first():
    """#452：L2VA 单帧变体只认尾帧——上次可合并、首帧点名在合并口拒。"""
    bundle = _bundle("L2VA", first=(), last=("last",))
    fresh_last = (
        _row("last", "Three adventurers raise mugs inside a medieval tavern interior."),)
    fresh = FL2VAPromptBundle(
        scene_anchor="medieval tavern interior", first=(), last=fresh_last,
        continuity_constraints=("Keep the same characters.",), variant="L2VA")
    result = merge_single_frame_rerun(bundle, "last", fresh)
    assert result.last is fresh.last
    assert result.first == ()
    assert result.variant == "L2VA"
    with pytest.raises(ValueError, match="单帧"):
        merge_single_frame_rerun(bundle, "first", fresh)


def test_merge_refuses_bad_frame_name():
    """frame_name 不在 first/last 两档 → 在合并口拒，不等构造才炸。"""
    bundle = _bundle()
    fresh = _bundle()
    with pytest.raises(ValueError, match="单帧"):
        merge_single_frame_rerun(bundle, "middle", fresh)


# ---------------------------------------------------------------------------
# 2. classify_frame_redo：点名归属唯一判据
# ---------------------------------------------------------------------------


def test_classify_recognizes_chinese_frame_with_redo_verb():
    """「首帧重出」→ first、「尾帧重掷」→ last（重掷是同一动作的另一种说法）。"""
    assert classify_frame_redo("首帧重出一下") == "first"
    assert classify_frame_redo("尾帧重掷") == "last"


def test_classify_recognizes_english_frame_names_case_insensitively():
    """英文名 first/last 大小写不敏感，与中文标签同一指称。"""
    assert classify_frame_redo("重出 FIRST") == "first"
    assert classify_frame_redo("请重做 Last") == "last"


def test_classify_requires_redo_verb():
    """只点名帧不带重出动词（「首帧有问题」）→ None，那不是重出请求。"""
    assert classify_frame_redo("首帧有问题") is None


def test_classify_both_frames_means_whole_bundle():
    """两帧同现 → None：那是整包重出、不归单帧，不在这里挑一帧吞掉另一帧的意见。"""
    assert classify_frame_redo("首帧和尾帧都重出") is None


def test_classify_empty_text_is_none():
    """空文本 → None（无从分流时不臆测帧别）。"""
    assert classify_frame_redo("") is None
    assert classify_frame_redo("   ") is None


def test_redo_targets_derive_from_frame_labels():
    """FRAME_REDO_TARGETS 从 _FRAME_LABELS 派生（单一真源）：标签与键名与基线渲染同源。"""
    assert FRAME_REDO_TARGETS == {"first": "首帧", "last": "尾帧"}
