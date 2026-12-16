"""FL2VA 双帧校验收敛与交帧降级保全（#421 / spec #414 base 首尾帧章）。

判据只走公开行为：
1. 双帧齐备一处显式查：帧包构造必须自带有效变体（``variant`` 字段）——FL2VA 缺任一帧
   在构造处当场拒、显式 I2VA 带 last 帧在构造/读回处拒，不许再从帧存在性反推变体
   把缺帧吞成单帧变体（spec #414 US12）。``fl2va_bundle_from_dict`` 按有效变体建包、
   结果层（``GenerationResult``）按包上声明查——三处同一份显式口径。
2. 末段尾帧读图关闭：末段写段请求不再带尾帧读图描述文本，终态以段计划文本为准；
   承诺本体保留（末段落点句在），与 #419 关开场/桥接两处同族。
3. 交帧降级矩阵原样保留：``resolve_effective_variant`` 显式变体不因多余帧升级、
   缺帧降级、降级事实写回——本票只登记不改数值（矩阵用例在 test_api_frame_submission，
   这里钉纯函数面与「写回」字段面各一）。
4. 帧词不进 QC 三门：本票不碰 ``qc_gates``，帧包仍走现行帧包校验
   （``validate_fl2va_bundle``）——用例只钉 validate 对显式变体的口径，不引 QC。
"""
from __future__ import annotations

import pytest

from minimax_h3_prompt.generation import (
    FL2VAFramePrompt,
    FL2VAPromptBundle,
    GenerationResult,
    PromptArtifact,
    fl2va_bundle_from_dict,
    validate_fl2va_bundle,
)
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.ui.wizard import resolve_effective_variant


def _row(frame: str, prompt: str = "Three adventurers inside a medieval tavern interior.") -> FL2VAFramePrompt:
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
# 1. 双帧齐备一处显式查（构造处）
# ---------------------------------------------------------------------------

def test_fl2va_bundle_without_variant_is_refused_at_construction():
    """不带显式变体的帧包构造即拒——反推口不许留在构造校验里（#421 收敛）。"""
    with pytest.raises(ValueError, match="显式变体"):
        FL2VAPromptBundle(
            scene_anchor="medieval tavern interior",
            first=(_row("first"),), last=(_row("last"),),
            continuity_constraints=("c",),
        )


def test_fl2va_bundle_missing_a_frame_is_refused_at_construction():
    """FL2VA 只给一帧 → 构造处当场拒（缺帧不再被反推成 I2VA/L2VA 静默放行）。"""
    with pytest.raises(ValueError, match="必须同时包含首帧和尾帧"):
        _bundle("FL2VA", first=("first",), last=())
    with pytest.raises(ValueError, match="必须同时包含首帧和尾帧"):
        _bundle("FL2VA", first=(), last=("last",))


def test_explicit_i2va_bundle_with_last_frame_is_refused():
    """显式 I2VA 带多余 last 帧 → 构造处拒，不许因多余帧升级改口（#421）。"""
    with pytest.raises(ValueError, match="不含 last 帧"):
        _bundle("I2VA", first=("first",), last=("last",))
    with pytest.raises(ValueError, match="不含 first 帧"):
        _bundle("L2VA", first=("first",), last=("last",))


def test_bundle_from_dict_honours_explicit_variant_not_frame_presence():
    """读回按载荷里显式变体查：显式 I2VA 的多余 last 在读口被拒，不吞成 FL2VA。

    旧产物没有 ``variant`` 字段时才按帧存在性补一份显式值（兼容只停在读口）——
    本条钉显式优先：载荷声明 I2VA 却带 last，必须拒而不是归一成双帧。
    """
    payload = {
        "scene_anchor": "medieval tavern interior",
        "variant": "I2VA",
        "first": {"z_image": {"positive_prompt": "Three adventurers inside a medieval tavern interior."}},
        "last": {"z_image": {"positive_prompt": "Three adventurers raise mugs inside a medieval tavern interior."}},
        "continuity_constraints": ["Keep the same characters."],
    }
    with pytest.raises(ValueError, match="不含 last 帧"):
        FL2VAPromptBundle.from_dict(payload)


def test_bundle_from_dict_legacy_payload_gets_explicit_variant():
    """旧产物（无 variant 字段）读回补齐显式变体，validate 走同一份显式口径。"""
    payload = {
        "scene_anchor": "medieval tavern interior",
        "first": {"z_image": {"positive_prompt": "Three adventurers inside a medieval tavern interior."}},
        "continuity_constraints": ["Keep the same characters."],
    }
    bundle = FL2VAPromptBundle.from_dict(payload)
    assert bundle.variant == "I2VA"
    assert validate_fl2va_bundle(bundle, duration=5) == []


def test_fl2va_bundle_from_dict_checks_the_effective_variant():
    """建包链按有效变体显式查：FL2VA 请求只给一帧 → 在建包处拒（非读回反推放行）。"""
    payload = {
        "scene_anchor": "medieval tavern interior",
        "first": {"z_image": {"positive_prompt": "Three adventurers inside a medieval tavern interior."}},
        "continuity_constraints": ["Keep the same characters."],
    }
    brief = Brief(variant="FL2VA", duration=5, plot="中世纪酒馆室内")
    with pytest.raises(ValueError, match="必须同时包含首帧和尾帧"):
        fl2va_bundle_from_dict(payload, brief)


def test_result_layer_checks_the_bundle_declared_variant():
    """结果层按包上声明查（#421）：结果变体 FL2VA 而包声明 I2VA → 构造拒。

    这条钉「结果层反推查删除」：旧口径靠包内帧存在性反推出变体与结果变体对撞
    才报错（或静默放行）；现在结果层直接读包的显式 ``variant`` 字段对撞。
    """
    i2va_bundle = _bundle("I2VA", first=("first",), last=())
    artifact = PromptArtifact(
        artifact_id="GEN001-video", kind="video",
        content="integrated_multimodal_description: x.",
        source_stage="final_prompt")
    with pytest.raises(ValueError, match="必须声明 FL2VA 变体"):
        GenerationResult(
            generation_id="GEN001", topic_id="topic", project_id="project",
            script="script", artifacts=(artifact,), mode="base",
            variant="FL2VA", duration=5, style="live-action realism",
            language="Chinese", fl2va_prompt_bundle=i2va_bundle)


def test_validate_reads_the_declared_variant_without_inference():
    """validate 不传 variant 时按包声明查：I2VA 包只校验首帧（#421 收敛）。"""
    bundle = _bundle("I2VA", first=("first",), last=())
    assert validate_fl2va_bundle(bundle, duration=5) == []
    # FL2VA 包缺尾帧构造已拒；validate 的显式口径下伪造声明也须报错而非反推放行：
    # 把声明改成 FL2VA 的包走 from_dict 文档面——构造处已挡，这里只钉 validate
    # 对无声明包的拒绝（兼容只在读口，不在 validate）。
    orphan = FL2VAPromptBundle.__new__(FL2VAPromptBundle)
    object.__setattr__(orphan, "scene_anchor", "medieval tavern interior")
    object.__setattr__(orphan, "first", (_row("first"),))
    object.__setattr__(orphan, "last", ())
    object.__setattr__(orphan, "continuity_constraints", ("c",))
    object.__setattr__(orphan, "variant", "")
    object.__setattr__(orphan, "profile_id", "")
    object.__setattr__(orphan, "prompt_node_id", "187")
    object.__setattr__(orphan, "prompt_input", "value")
    object.__setattr__(orphan, "first_frame_slot_id", "first_frame")
    object.__setattr__(orphan, "last_frame_slot_id", "last_frame")
    object.__setattr__(orphan, "required_scene_terms", ())
    object.__setattr__(orphan, "schema_version", "fl2va_prompt_bundle.v1")
    assert validate_fl2va_bundle(orphan, duration=5) == ["FL2VA_VARIANT_MISSING"]


# ---------------------------------------------------------------------------
# 2. 末段尾帧读图关闭（终态以段计划文本为准）
# ---------------------------------------------------------------------------

_LAST_DESC = "猫的侧脸贴住店员手背，店员指腹没入猫头顶软毛，暖光自侧后勾出绒边。"


def test_final_segment_request_carries_no_tail_frame_reading():
    """末段请求带落点承诺、不带尾帧读图描述文本（#421 关闭面，与 #419 同族）。"""
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = [
        SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                    summary="深夜便利店全景", end_hook="玻璃门刚被顶开窄缝"),
        SegmentPlan(index=1, start_s=4, end_s=10, shots_in_segment=(2,),
                    summary="橘猫进店跳上柜台", end_hook="猫前爪搭上柜台沿"),
    ]
    state = {
        "shot_table": "[Shot 1] 深夜空店……\n\n[Shot 2] At 00:04.500，橘猫顶开玻璃门……",
        "fl2va_frame_descriptions": [{"role": "last", "description": _LAST_DESC}],
    }
    request = build_segment_v2_request(plans[-1], plans, state)
    assert _LAST_DESC not in request, "尾帧读图描述又进末段请求了"
    # 承诺本体保留：末段仍声明必须落到尾帧图，终态以段计划文本为准。
    assert "最后一段" in request and "尾帧" in request
    assert "段计划" in request


def test_final_segment_promise_survives_without_any_reading():
    """没有读图结果时末段承诺照常发出——承诺不再由读图存在与否裁定（#421）。"""
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = [
        SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                    summary="深夜便利店全景", end_hook="玻璃门刚被顶开窄缝"),
        SegmentPlan(index=1, start_s=4, end_s=10, shots_in_segment=(2,),
                    summary="橘猫进店跳上柜台", end_hook="猫前爪搭上柜台沿"),
    ]
    request = build_segment_v2_request(plans[-1], plans, {"shot_table": "[Shot 2] 猫进店。"})
    assert "最后一段" in request and "尾帧" in request


# ---------------------------------------------------------------------------
# 3. 交帧降级矩阵原样保留（只登记，不改数值）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("requested", "have_first", "have_last", "expected"),
    [
        # 显式变体不因多余帧升级（#421 保全条）：I2VA/L2VA 纹丝不动。
        ("I2VA", True, True, "I2VA"),
        ("I2VA", True, False, "I2VA"),
        ("I2VA", False, True, "T2VA"),
        ("I2VA", False, False, "T2VA"),
        ("L2VA", True, True, "L2VA"),
        ("L2VA", False, True, "L2VA"),
        ("L2VA", True, False, "T2VA"),
        ("T2VA", True, True, "T2VA"),
        # FL2VA 按实际拥有帧降级；未知按 FL2VA 处理（兼容旧会话）。
        ("FL2VA", True, True, "FL2VA"),
        ("FL2VA", True, False, "I2VA"),
        ("FL2VA", False, True, "L2VA"),
        ("FL2VA", False, False, "T2VA"),
        ("UNKNOWN", True, True, "FL2VA"),
        ("UNKNOWN", True, False, "I2VA"),
    ],
)
def test_downgrade_matrix_is_unchanged(requested, have_first, have_last, expected):
    """降级矩阵逐格钉死（#421 原样保留）：显式不升级、缺帧降级、事实由调用方写回。

    矩阵的端到端面（variant_downgraded 写回会话）在 test_api_frame_submission；
    这里钉纯函数面——本票不改任何一格数值，改哪一格这里立刻红。
    """
    assert resolve_effective_variant(requested, have_first, have_last) == expected
