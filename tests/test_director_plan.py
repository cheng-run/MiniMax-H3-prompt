"""导演台段规划（issue #102）：帧为真源、段类型与总帧落位。

口径按 ADR 0025（2026-10-29 用户裁定）：**每段声明帧都落在 17k+5 网格上**，总长取
「与 目标×24 最接近的合法落位」——30 秒 / 5 段里 720 ≡ 6 (mod 17) 不可达，最近是 719。

只断言外部可观察行为：纯函数的返回值、``plan.json`` 的内容与严格读回的报错、规划
出站清单的文本、向导接线后的落盘与出站。不断言私有函数的调用顺序。
"""
from __future__ import annotations

import json
import re

import pytest

from minimax_h3_prompt.director.frames import (
    SEGMENT_TYPE_LABELS,
    SEGMENT_TYPES,
    align_frames,
    declared_frames_for_export,
    duration_sec_for_declared,
    export_frames_for_declared,
    give_images_for,
    is_guided,
    is_on_grid,
    land_exports,
    optional_images_for,
    validate_segment_types,
)
from minimax_h3_prompt.director.planning import (
    DIRECTOR_PLANNER_ROLE,
    EndHookPlacementError,
    is_placement_end_hook,
    parse_director_plan,
    plan_director_segments,
    plan_path,
    read_plan_json,
    render_plan_listing,
    write_plan_json,
)


# ---------------------------------------------------------------------------
# 17k 网格与声明帧/导出帧换算（ADR 0024 / ADR 0025）
# ---------------------------------------------------------------------------

def test_align_frames_is_17k_plus_5_and_only_rounds_up():
    """插件对齐函数 ``17k+5`` 只向上取整（``frame_align.py:8``）。

    变异检验：把取整方向改成向下，``(108, 124)`` 与 ``(142, 158)`` 立刻变红。
    """
    cases = {0: 5, 1: 5, 5: 5, 6: 22, 21: 22, 22: 22, 23: 39,
             107: 107, 108: 124, 141: 141, 142: 158, 204: 209}
    for raw, expected in cases.items():
        assert align_frames(raw) == expected, f"align_frames({raw}) != {expected}"
    with pytest.raises(ValueError):
        align_frames(-1)


def test_guided_export_is_17_multiple_and_declared_is_12_less():
    """有引导段：导出帧恒为 17 的倍数，声明帧 = 导出帧 − 12（ADR 0024）。

    ADR 0025 的样例：声明 141 → 导出 153；声明 107（无引导）→ 导出 107。
    变异检验：把 ``KEEP_TAIL_FRAMES`` 改成 0，``141`` 那条断言立刻变红。
    """
    assert declared_frames_for_export(153, guided=True) == 141
    assert declared_frames_for_export(204, guided=True) == 192
    assert export_frames_for_declared(141, guided=True) == 153
    assert export_frames_for_declared(declared_frames_for_export(153, guided=True),
                                      guided=True) == 153
    for bad in (16, 17 * 4 + 1):
        with pytest.raises(ValueError):
            declared_frames_for_export(bad, guided=True)


def test_unguided_export_equals_declared_and_must_be_on_grid():
    """无引导段：声明帧 = 导出帧（ADR 0024）；但**声明帧必须在 17k+5 上**（ADR 0025）。

    ADR 0024 的 108 帧算例在 ADR 0025 里被推翻：后端与 UI 都按 ``durationSec`` 吸附，
    108 会被改写成 124。``is_on_grid`` 是这条新约束的唯一判据。
    """
    assert export_frames_for_declared(107, guided=False) == 107
    assert declared_frames_for_export(107, guided=False) == 107
    assert is_on_grid(107) and is_on_grid(141) and is_on_grid(5)
    for off_grid in (0, 4, 6, 108, 140):
        assert not is_on_grid(off_grid), f"{off_grid} 不该被判为网格值"


def test_duration_sec_is_self_consistent_with_declared_frames():
    """包内 ``durationSec`` 与声明帧必须自洽（ADR 0025）：107↔4.0s、141↔5.8s。

    自洽判据就是插件的换算 ``align(round(sec×24)) == 声明帧``（半值向上，与 JS 同号）。
    变异检验：把「优先整秒」去掉，107 会变成 4.4；把取最大改成取最小，141 会变成 5.2。
    """
    assert duration_sec_for_declared(107) == 4.0
    assert duration_sec_for_declared(141) == 5.8
    for declared in (5, 22, 56, 90, 107, 124, 141, 158, 209):
        seconds = duration_sec_for_declared(declared)
        assert align_frames((int(round(seconds * 10)) * 24 + 5) // 10) == declared, \
            f"声明 {declared} 帧 ↔ {seconds}s 不自洽"
    with pytest.raises(ValueError):
        duration_sec_for_declared(108)  # 非网格值反演不出自洽秒数


# ---------------------------------------------------------------------------
# 段类型与给图清单（设计 §3.1 的一张表）
# ---------------------------------------------------------------------------

def test_segment_types_and_labels_are_six_and_derive_guidance():
    """六种段类型、中文显示与引导开关只在 frames.py 一处声明（#380 / ADR 0043）。

    ``hard_cut`` 是 i2v 多段的专属类型：段与段之间硬切，起点不在上一段终点、
    也没有段间引导，所以它和 ``opening`` 一样是**无引导**段。
    """
    assert SEGMENT_TYPES == (
        "opening", "hard_cut", "continue", "camera_same", "camera_cut", "ending")
    assert SEGMENT_TYPE_LABELS == {
        "opening": "开场", "hard_cut": "硬切", "continue": "续接",
        "camera_same": "运镜·同场景", "camera_cut": "运镜·切镜", "ending": "收尾定格",
    }
    assert is_guided("opening") is False
    assert is_guided("hard_cut") is False, "硬切段没有段间引导（ADR 0043）"
    assert is_guided("camera_cut") is False
    assert is_guided("continue") is True
    assert is_guided("camera_same") is True
    assert is_guided("ending") is True
    with pytest.raises(ValueError):
        is_guided("opennig")


def test_invalid_or_missing_type_is_loud_and_first_segment_must_open():
    """非法类型当场报错，不许静默回落（票面硬约束）。

    段 1 必须是 ``opening``：段间引导需要「上一段缓存」且段号 > 0 才生效（CONTEXT
    术语「段间引导」四个条件），首段写成引导型就是一句**做不到的声明**。

    ``mode`` 必填（ADR 0026 / ADR 0043）：同一张段表在不同模式下合法性不同。
    i2v 多段后只放行**第 1 段 opening、第 2 段起 hard_cut**——插件里 i2v 每段都要
    源图、有首帧就跳过引导，``continue`` 这类「起点接上一段终点」的段在 i2v 下是
    做不到的声明；``hard_cut`` 反过来只在 i2v 合法。
    """
    with pytest.raises(ValueError):
        validate_segment_types(["opening", "cut"], mode="t2v")
    with pytest.raises(ValueError):
        validate_segment_types([], mode="t2v")
    with pytest.raises(ValueError):
        validate_segment_types(["continue", "ending"], mode="t2v")
    validate_segment_types(["opening", "continue", "ending"], mode="t2v")
    # i2v 多段（ADR 0043）：开场 + 若干硬切段是唯一合法形态。
    validate_segment_types(["opening"], mode="i2v")
    validate_segment_types(["opening", "hard_cut"], mode="i2v")
    validate_segment_types(["opening", "hard_cut", "hard_cut"], mode="i2v")
    # 引导型 / 运镜 / 收尾段在 i2v 下是做不到的声明，按名字拒绝。
    for bad_type in ("continue", "camera_same", "camera_cut", "ending"):
        with pytest.raises(ValueError, match="i2v"):
            validate_segment_types(["opening", bad_type], mode="i2v")
    # opening 只能出现在第 1 段：第 2 段起必须是 hard_cut。
    with pytest.raises(ValueError, match="hard_cut"):
        validate_segment_types(["opening", "opening"], mode="i2v")
    # 硬切段也不能当首段（首段必须是开场）。
    with pytest.raises(ValueError, match="opening"):
        validate_segment_types(["hard_cut", "hard_cut"], mode="i2v")
    # hard_cut 只在 i2v 合法：别的模式按名字拒绝，而不是静默当开场/续接。
    for mode in ("t2v", "r2v", "fl2v"):
        with pytest.raises(ValueError, match="hard_cut"):
            validate_segment_types(["opening", "hard_cut"], mode=mode)


def test_give_images_follow_type_and_mode():
    """给图清单从段类型派生；开场段再按模式分派（设计 §3.1 表）。

    **t2v 在每种段类型下都给不出图**（#199／#200）：这个模式的语义就是纯文字，没有
    任何图槽；需要终点画面锚点应选 fl2v。**r2v 每段都给参考素材**（2026-11-01 用户
    裁定）：它是这个模式唯一的画面来源，运镜段与收尾段也不例外——首/尾帧是 fl2v 的
    槽位，r2v 没有。fl2v 的段类型分派保持原样（续接段什么都不给、只靠段间引导；
    误判会让该段静默丢弃首帧）。

    ``hard_cut``（#380 / ADR 0043）只在 i2v 下给本段首帧：i2v 多段之间没有段间
    引导，每一段都必须靠自己的首帧起跑；别的模式里它不在允许清单内，给图契约仍
    返回空清单——整型扫描会遍历全部段类型，不能凭空抛错。
    """
    for segment_type in SEGMENT_TYPES:
        assert give_images_for(segment_type, "t2v") == (), segment_type
        assert give_images_for(segment_type, "r2v") == ("assets",), segment_type
    assert optional_images_for("opening", "r2v") == (), "r2v 没有可选首帧"
    assert give_images_for("opening", "i2v") == ("first",)
    assert give_images_for("hard_cut", "i2v") == ("first",), \
        "i2v 的硬切段也要本段首帧（段间没有引导可借）"
    assert give_images_for("opening", "fl2v") == ("first",)
    # fl2v 的其余段类型逐项保留（t2v 归零不许把它们一起改掉）。
    assert give_images_for("continue", "fl2v") == ()
    assert give_images_for("camera_same", "fl2v") == ("end",)
    assert give_images_for("camera_cut", "fl2v") == ("first", "end")
    assert give_images_for("ending", "fl2v") == ("end",)
    assert give_images_for("hard_cut", "fl2v") == ()
    assert give_images_for("continue", "i2v") == ()
    assert give_images_for("opening", "r2v") == ("assets",)
    with pytest.raises(ValueError):
        give_images_for("opening", "v2v")   # 已取消的模式（#170）
    with pytest.raises(ValueError):
        give_images_for("opening", "t2vv")


def test_mode_has_image_slots_is_derived_from_the_image_contract():
    """模式级谓词恒等于「五种段类型里至少一种给了图」（#199 复审）。

    写段守卫与旧段表读回问的是同一件事：「这个模式有没有图槽」。三处各写一份
    ``mode == "t2v"``，加一个模式、或 t2v 哪天有了图槽，就会漏改一处（CONTEXT
    「模式差异只住 ``give_images_for`` 一处」）。
    """
    from minimax_h3_prompt.director.frames import PLAN_MODES, mode_has_image_slots

    for mode in PLAN_MODES:
        assert mode_has_image_slots(mode) == any(
            give_images_for(segment_type, mode) for segment_type in SEGMENT_TYPES), mode
    assert mode_has_image_slots("t2v") is False
    for mode in ("i2v", "fl2v", "r2v"):
        assert mode_has_image_slots(mode) is True, mode


def test_planner_give_image_column_matches_the_frames_contract():
    """规划师表里的「给图」列必须与 ``give_images_for`` 一致（#147 AC4、#203、#380）。

    判定规则以前只有一句「起点是上一段终点 → 引导开、只给尾帧」，把 ``continue``
    （实际不给任何图）也写成了有尾帧；规划师照着那句话判，续接段就会被当成有终点画面。
    这里按 token 反查每一行的字样：契约一改，静态表必须跟着改，否则本用例报红。

    **#203 起按模式各查一档，i2v 多段后扩成三档**（ADR 0043）：表里 i2v / fl2v / t2v
    并排，t2v 全部段类型都要写「无图」；i2v 的 ``opening`` 与 ``hard_cut`` 都只给首帧。
    断言取「给图」单元格而不是整行——三档并排后整行里另一档的字样会让断言假绿。
    """
    from minimax_h3_prompt.director.planning import load_instruction

    text = load_instruction()
    words = {"first": "首帧", "end": "尾帧", "assets": "参考素材"}
    for segment_type in SEGMENT_TYPES:
        row = next((line for line in text.splitlines()
                    if line.startswith(f"| `{segment_type}`")), None)
        assert row is not None, f"规划师表里没有 {segment_type} 这一行"
        cells = row.split("|")
        assert len(cells) >= 5, f"{segment_type} 这一行不是表格行：{row}"
        cell = cells[3]   # | type | 中文 | 给图（i2v / fl2v / t2v） | 用在什么时候 |
        slots = [part.strip() for part in cell.split("/")]
        assert len(slots) == 3, (
            f"{segment_type} 的给图格应写成「i2v / fl2v / t2v」三档：{cell}")
        for slot, mode in zip(slots, ("i2v", "fl2v", "t2v")):
            tokens = give_images_for(segment_type, mode)
            if not tokens:
                assert "无图" in slot, f"{segment_type} 的 {mode} 档应写「无图」：{slot}"
                continue
            for token in tokens:
                assert words[token] in slot, (
                    f"{segment_type} 的 {mode} 档缺给图字样 {words[token]}：{slot}")


# ---------------------------------------------------------------------------
# 总帧落位：最接近目标的可达总量（AC1/AC4，ADR 0025）
# ---------------------------------------------------------------------------

def test_landing_reproduces_the_adr_0025_example_as_719():
    """30 秒 / 5 段 / 每段提议 144 帧 → 107 + 153×4 = **719**（ADR 0025）。

    720 ≡ 6 (mod 17)，而 1 段无引导时可达总量恒 ≡ 5 (mod 17)：720 取不到，719 最近。
    出站说明必须写「目标 720、实际 719、差 1 帧」。
    """
    types = ["opening", "continue", "continue", "continue", "continue"]
    exports, note = land_exports(types, [144] * 5, 720, mode="t2v")
    assert exports == [107, 153, 153, 153, 153]
    assert sum(exports) == 719
    assert note is not None
    assert "目标 720" in note and "719" in note and "差 1 帧" in note


def test_landing_picks_the_nearest_reachable_total_not_a_naive_rounding():
    """29.17 秒（700 帧）/ 5 段：可达总量 ≡ 5 (mod 17)，最近是 702（差 2），不是 700。

    2026-11-02 #141 追加 4s 下限后，段1 不再落到 90 帧（3.75s）：它从有引导段
    各让一格 17 帧里拿回 17 帧，变成 107 帧（4.458s）；总量仍是 702。
    变异检验：把「余额吸附到最近网格」改成「截断到网格下界」，会落到 685（差 15）。
    """
    types = ["opening", "continue", "continue", "continue", "continue"]
    exports, note = land_exports(types, [140] * 5, 700, mode="t2v")
    assert sum(exports) == 702
    assert exports == [107, 136, 153, 153, 153], "4s 下限优先于「余额吸收者就近」"
    assert note is not None and "差 2 帧" in note


def test_landing_shrinks_segments_when_the_remainder_does_not_fit():
    """开场只给 0.83 秒时余额装不下：把代价最小的有引导段各退一格，仍取最近可达总量。

    这是「提议与目标挤不下」的真实形态；落位后每段仍必须在网格上、合计 719。
    """
    types = ["opening", "continue", "continue", "continue", "continue"]
    exports, note = land_exports(types, [20, 175, 175, 175, 175], 720, mode="t2v")
    assert sum(exports) == 719
    assert note is not None and "差 1 帧" in note
    assert all(export % 17 == 0 for export in exports[1:]), "有引导段导出必须是 17 的倍数"


def test_four_second_window_never_lands_below_four_seconds():
    """#141：20s/4 段、窗口全部 ≥4s，段1 曾被余额吸附压到 73 帧＝3.042s。

    判据不是「总长对」而是「合规窗口不得被落位压出下限」：旧实现先把三个引导段
    各自吸到 102/153/153，余额 72 帧全给段1、选最近网格 73；正确做法是在引导段
    之间各让一格 17 帧，把段1 抬到 4s 以上（仍是 17k+5，总量不变）。
    """
    types = ["opening", "continue", "camera_same", "ending"]
    exports, note = land_exports(types, [96, 96, 144, 144], 480, mode="fl2v")

    assert exports[0] >= 96, (
        f"4s 窗口的段1落到 {exports[0]} 帧＝{exports[0] / 24:.3f}s，"
        "低于 4s 下限")
    assert sum(exports) == 481
    assert note is not None and "差 1 帧" in note


def test_landing_without_unguided_segment_is_loud():
    """首段必须开场；即便强行全引导也凑不出任意总帧——一律报错，不产出畸形段表。"""
    with pytest.raises(ValueError):
        land_exports(["continue", "continue"], [360, 360], 720, mode="t2v")


def test_landing_rejects_targets_too_small_for_the_segment_count():
    with pytest.raises(ValueError):
        land_exports(["opening", "continue", "continue"], [1, 1, 1], 30, mode="t2v")


# ---------------------------------------------------------------------------
# LLM 提议 → 确定性层：段表（AC1/AC2/AC3）
# ---------------------------------------------------------------------------

# 30 秒五段、每段提议 6 秒；类型覆盖开场/续接/同场景运镜/切镜/收尾（2 段无引导）。
# 段尾一律写成动作在途中：#196 起摆位形态会被规划期回灌，夹具本身不该是坏样本。
_THIRTY_SECONDS = """```json
{"segments": [
  {"index": 0, "start_s": 0, "end_s": 6, "type": "opening",
   "summary": "雨夜门口", "end_hook": "她推开玻璃门，右手还搭在伞柄上"},
  {"index": 1, "start_s": 6, "end_s": 12, "type": "continue",
   "summary": "推门进店", "end_hook": "门在身后合上，她走向货架"},
  {"index": 2, "start_s": 12, "end_s": 18, "type": "camera_same",
   "summary": "环绕货架", "end_hook": "镜头绕到货架另一侧，她的侧脸停在灯下"},
  {"index": 3, "start_s": 18, "end_s": 24, "type": "camera_cut",
   "summary": "切到收银台", "end_hook": "收银台的暖灯亮着，店员抬头"},
  {"index": 4, "start_s": 24, "end_s": 30, "type": "ending",
   "summary": "定格", "end_hook": "她把手里的信封递到柜台上"}
]}
```"""

# ADR 0025 的样例形态：开场 + 四段有引导。
_ADR_SHAPE = """{"segments": [
  {"start_s": 0, "end_s": 6, "type": "opening", "summary": "a", "end_hook": "h1"},
  {"start_s": 6, "end_s": 12, "type": "continue", "summary": "b", "end_hook": "h2"},
  {"start_s": 12, "end_s": 18, "type": "continue", "summary": "c", "end_hook": "h3"},
  {"start_s": 18, "end_s": 24, "type": "continue", "summary": "d", "end_hook": "h4"},
  {"start_s": 24, "end_s": 30, "type": "continue", "summary": "e", "end_hook": "h5"}
]}"""


def test_thirty_seconds_plans_five_segments_landing_on_the_nearest_legal_total():
    """AC1/AC2：30 秒五段 → 段表；导出合计 = 计划总帧，且与 720 的差在可达范围内（≤8）。

    这一段有 2 个无引导段（开场 + 切镜），可达总量 ≡ 10 (mod 17) → 724；有引导段
    声明 = 导出 − 12，无引导段两者相等，**所有声明帧都在 17k+5 网格上**（ADR 0025）。
    """
    plan = parse_director_plan(_THIRTY_SECONDS, 30.0, mode="r2v")

    assert abs(plan.total_frames - 720) <= 8
    assert [segment.index for segment in plan.segments] == [1, 2, 3, 4, 5]
    assert sum(segment.export_frames for segment in plan.segments) == plan.total_frames
    assert [segment.type for segment in plan.segments] == [
        "opening", "continue", "camera_same", "camera_cut", "ending"]
    assert plan.segments[0].start_frame == 0
    assert plan.segments[-1].end_frame == plan.total_frames
    for previous, segment in zip(plan.segments, plan.segments[1:]):
        assert segment.start_frame == previous.end_frame, "段与段之间不许有缝"
    for segment in plan.segments:
        assert is_on_grid(segment.declared_frames), "声明帧必须在 17k+5 上"
        if segment.guided:
            assert segment.export_frames % 17 == 0
            assert segment.declared_frames == segment.export_frames - 12
        else:
            assert segment.export_frames == segment.declared_frames


def test_adr_0025_plan_lands_on_719_and_explains_the_gap():
    """ADR 0025 的样例逐字复现：107 + 4×153 = 719，说明写「目标 720、差 1 帧」。"""
    plan = parse_director_plan(_ADR_SHAPE, 30.0, mode="t2v")
    assert plan.total_frames == 719
    assert [segment.export_frames for segment in plan.segments] == [107, 153, 153, 153, 153]
    assert [segment.declared_frames for segment in plan.segments] == [107, 141, 141, 141, 141]
    assert plan.notes and "目标 720" in plan.notes[0] and "差 1 帧" in plan.notes[0]


def test_segments_carry_type_derived_giving_list():
    """AC3：每段带段类型与给图清单，且清单**从类型派生**（不信 LLM 直接给）。"""
    plan = parse_director_plan(_THIRTY_SECONDS, 30.0, mode="r2v")
    by_type = {segment.type: segment for segment in plan.segments}
    # r2v 的每一段都挂本段参考素材（2026-11-01 用户裁定）：首/尾帧不属于这个模式。
    for segment_type, segment in by_type.items():
        assert segment.give_images == ("assets",), segment_type


@pytest.mark.parametrize("reply, message", [
    # 类型缺失 / 拼错 / 首段不是开场：一律报错，不许静默回落
    ('{"segments": [{"start_s": 0, "end_s": 5, "summary": "a", "end_hook": "h"}]}',
     "段类型非法"),
    ('{"segments": [{"start_s": 0, "end_s": 5, "type": "intro", "end_hook": "h"}]}',
     "段类型非法"),
    ('{"segments": [{"start_s": 0, "end_s": 5, "type": "continue", "end_hook": "h"}]}',
     "必须是 opening"),
    # 边界不从 0 起 / 没覆盖到总时长 / 空 end_hook
    ('{"segments": [{"start_s": 2, "end_s": 30, "type": "opening", "end_hook": "h"}]}',
     "0"),
    ('{"segments": [{"start_s": 0, "end_s": 10, "type": "opening", "end_hook": "h"}]}',
     "30"),
    ('{"segments": [{"start_s": 0, "end_s": 10, "type": "opening", "end_hook": " "},'
     ' {"start_s": 10, "end_s": 25, "type": "continue", "end_hook": "h"}]}',
     "end_hook"),
    # 不是 JSON
    ("我建议这样分段：……", "JSON"),
])
def test_contract_violations_are_loud(reply, message):
    """规划回复的任何契约违规都当场报错——这一条路线没有机械回退可退。"""
    with pytest.raises(ValueError) as excinfo:
        parse_director_plan(reply, 30.0, mode="r2v")
    assert message in str(excinfo.value)


def test_planning_refuses_cancelled_modes():
    """只做四种模式的叙事规划；v2v/rv2v/mixed 已取消（#170），一律报模式无效。"""
    for mode in ("v2v", "rv2v", "mixed", "T2V"):
        with pytest.raises(ValueError):
            parse_director_plan(_THIRTY_SECONDS, 30.0, mode=mode)


# ---------------------------------------------------------------------------
# plan.json：落点（GENxxx/director/）、形态（设计 §3.2）与严格读回
# ---------------------------------------------------------------------------

def test_plan_json_lives_under_the_director_directory(tmp_path):
    """``GENxxx/director/plan.json``——**不写** ``segments/plan.json``（设计 §3.2）。

    共享读取口 ``tools/ledger.read_plan_segment_count`` 只认 JSON 数组；同路径放 dict
    会让它在导演台会话上静默返回 None。新形态住路线自己的目录，旧读取口零改动。
    """
    session_dir = tmp_path / "GEN001"
    assert plan_path(session_dir) == session_dir / "director" / "plan.json"


def test_plan_json_has_the_design_shape_and_round_trips(tmp_path):
    plan = parse_director_plan(_ADR_SHAPE, 30.0, mode="r2v")
    path = plan_path(tmp_path / "GEN001")
    write_plan_json(path, plan)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"route", "mode", "fps", "total_frames", "segments"}
    assert raw["route"] == "director" and raw["fps"] == 24 and raw["mode"] == "r2v"
    assert raw["total_frames"] == 719
    assert set(raw["segments"][0]) == {
        "index", "type", "guided", "start_frame", "end_frame",
        "declared_frames", "export_frames", "start_s", "end_s",
        "summary", "end_hook", "give_images"}

    assert read_plan_json(path).to_dict() == plan.to_dict()


@pytest.mark.parametrize("mutate, message", [
    (lambda data: data["segments"][1].update(type="opennig"), "未知段类型"),
    (lambda data: data.update(fps=25), "fps"),
    (lambda data: data.update(mode="mixed"), "模式"),
    (lambda data: data.update(route="ref"), "route"),
    (lambda data: data["segments"][1].update(export_frames=139), "17 的倍数"),
    (lambda data: data["segments"][1].update(export_frames=136), "声明帧"),
    (lambda data: data["segments"][0].update(declared_frames=141), "声明帧"),
    (lambda data: data["segments"][0].update(
        export_frames=108, declared_frames=108), "网格"),
    (lambda data: data.update(total_frames=721), "导出合计"),
    (lambda data: data["segments"][0].update(guided=True), "guided"),
    (lambda data: data["segments"][0].update(give_images=["end"]), "给图"),
    (lambda data: data["segments"][0].update(index=2), "index"),
    (lambda data: data["segments"][4].update(end_frame=718), "总帧"),
])
def test_plan_json_readback_is_strict(tmp_path, mutate, message):
    """任何一处与帧契约不符都抛 ``ValueError``：续跑照错表读下去就是接错线。"""
    plan = parse_director_plan(_ADR_SHAPE, 30.0, mode="r2v")
    path = tmp_path / "plan.json"
    write_plan_json(path, plan)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        read_plan_json(path)
    assert message in str(excinfo.value)


# ---------------------------------------------------------------------------
# 旧 t2v 段表续跑：给图清单按派生值归一（#202）
# ---------------------------------------------------------------------------

def _legacy_t2v_plan_on_disk(tmp_path):
    """按旧口径落一条 t2v 段表：运镜段写 ``end`` / ``first,end``、收尾写 ``end``。

    这是 #199 实测会话（GEN001）的形态：旧契约把 fl2v 的给图规则套到 t2v 上，段表
    于是记下了这个模式根本没有的图槽。空清单（续接段）一并原样保留。
    """
    plan = parse_director_plan(_THIRTY_SECONDS, 30.0, mode="t2v")
    path = tmp_path / "plan.json"
    write_plan_json(path, plan)
    data = json.loads(path.read_text(encoding="utf-8"))
    for index, legacy in ((3, ["end"]), (4, ["first", "end"]), (5, ["end"])):
        data["segments"][index - 1]["give_images"] = legacy
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path, plan


def test_legacy_t2v_plan_reads_back_with_empty_giving_lists(tmp_path, capsys):
    """#202 AC1：含 ``end`` / ``first,end`` / 空清单的旧 t2v 表都读得回，清单为空。"""
    path, plan = _legacy_t2v_plan_on_disk(tmp_path)
    reread = read_plan_json(path)
    assert [segment.give_images for segment in reread.segments] == [()] * len(plan.segments)
    assert reread.to_dict()["mode"] == "t2v"


def test_legacy_t2v_plan_normalization_prints_one_line_per_segment(tmp_path, capsys):
    """#202 AC2：每段打印一行提示，点名段号与旧值——用户要知道这是旧口径被归一。"""
    path, _ = _legacy_t2v_plan_on_disk(tmp_path)
    read_plan_json(path)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 3, "只有清单不符的段该出提示，空清单段不打扰用户"
    assert "第 3 段" in lines[0] and "['end']" in lines[0]
    assert "第 4 段" in lines[1] and "['first', 'end']" in lines[1]
    assert "第 5 段" in lines[2] and "['end']" in lines[2]
    for line in lines:
        assert "归一" in line and "不回写" in line


def test_legacy_t2v_readback_leaves_the_file_byte_for_byte(tmp_path, capsys):
    """#202 AC3：盘上的段表是「曾按错口径产出」的证据，读回一个字节都不许改。"""
    path, _ = _legacy_t2v_plan_on_disk(tmp_path)
    before = path.read_bytes()
    read_plan_json(path)
    capsys.readouterr()
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode, reply, total_s, position, legacy", [
    ("r2v", _THIRTY_SECONDS, 30.0, 1, ["end"]),
    ("fl2v", _THIRTY_SECONDS, 30.0, 1, ["first"]),
    # i2v 是单段模式（整片上限 15 秒，ADR 0026），所以另造一条 6 秒开场。
    ("i2v", '{"segments": [{"start_s": 0, "end_s": 6, "type": "opening",'
            ' "summary": "a", "end_hook": "h1"}]}', 6.0, 0, ["end"]),
])
def test_other_modes_still_reject_hand_written_giving_lists(
        tmp_path, capsys, mode, reply, total_s, position, legacy):
    """#202 AC4：归一只对 t2v 生效，其它模式的报错文案与改动前逐字一致。"""
    plan = parse_director_plan(reply, total_s, mode=mode)
    path = tmp_path / "plan.json"
    write_plan_json(path, plan)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["segments"][position]["give_images"] = legacy
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="给图清单不接受手写"):
        read_plan_json(path)


@pytest.mark.parametrize("mutate, message", [
    (lambda data: data["segments"][0].update(export_frames=108, declared_frames=108),
     "网格"),
    (lambda data: data.update(total_frames=721), "导出合计"),
    (lambda data: data["segments"][1].update(type="opennig"), "未知段类型"),
    (lambda data: data["segments"][0].update(guided=True), "guided"),
    # 改成引导型开场并让帧数自洽，才能把「首段必须是开场」这一条单独逼出来。
    (lambda data: data["segments"][0].update(
        type="camera_same", guided=True, export_frames=153), "必须是 opening"),
])
def test_t2v_normalization_does_not_loosen_hard_contracts(tmp_path, capsys, mutate, message):
    """#202 AC5：给图清单是派生字段才可归一；帧数与段类型仍是硬契约，照旧报错。"""
    plan = parse_director_plan(_THIRTY_SECONDS, 30.0, mode="t2v")
    path = tmp_path / "plan.json"
    write_plan_json(path, plan)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        read_plan_json(path)


# ---------------------------------------------------------------------------
# 出站清单：逐段展示段号 / 类型 / 声明帧 / 导出帧 / 给图清单（AC3）
# ---------------------------------------------------------------------------

def test_listing_shows_every_segment_with_type_frames_and_images():
    plan = parse_director_plan(_THIRTY_SECONDS, 30.0, mode="r2v")
    text = render_plan_listing(plan)

    for segment in plan.segments:
        assert f"段{segment.index}" in text
        assert segment.label in text
        assert str(segment.declared_frames) in text
        assert str(segment.export_frames) in text
    assert "给图：参考素材（本段 ≤9 张）" in text
    assert "首帧" not in text and "尾帧" not in text,         "r2v 没有首/尾帧槽位：清单里出现它们，用户会去导演台找一个不存在的字段"
    assert "720" in text, "目标总帧必须出现在清单里（与可达总量的差要一起看）"


def test_listing_prints_the_target_vs_actual_gap():
    """AC4：落位与目标不等时，清单里写明「目标 / 实际 / 差几帧」（ADR 0025）。"""
    plan = parse_director_plan(_ADR_SHAPE, 30.0, mode="t2v")
    text = render_plan_listing(plan)
    assert "目标 720" in text and "719" in text and "差 1 帧" in text


# ---------------------------------------------------------------------------
# 规划调用：直调看门狗 + 导演台自己的角色名（成本表要分得清钱花在哪）
# ---------------------------------------------------------------------------

class _FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.last_request = ""

    def invoke(self, request, config=None):
        self.last_request = request
        return self.reply


def test_plan_director_segments_calls_llm_with_the_director_instruction():
    llm = _FakeLLM(_ADR_SHAPE)
    plan = plan_director_segments(
        "分镜表：[Shot 1] 雨夜便利店……", 30.0, llm, mode="r2v").plan

    assert plan.total_frames == 719
    request = llm.last_request
    assert "导演台" in request, "规划指令必须是导演台那一份，不是 base/ref 的"
    assert "17 的倍数" in request or "17k" in request, "指令要让规划师知道帧网格"
    assert "720" in request, "目标总帧要显式给出，规划师不必自己算"
    assert "雨夜便利店" in request


def test_r2v_planning_request_states_reference_only_images():
    """r2v 每段只给参考素材（#154）：没有首/尾帧槽，段类型不决定给图。

    规划师的静态表按 fl2v 口径写（首帧/尾帧）。r2v 只靠那张表，``continue``/``camera_cut``
    就会被判成首尾帧段——程序派生给图仍然是 assets，但段边界与起点会被判错。
    """
    from minimax_h3_prompt.director.frames import SEGMENT_TYPES, give_images_for

    llm = _FakeLLM(_THIRTY_SECONDS)
    plan = plan_director_segments(
        "分镜表：[Shot 1] 雨夜便利店……", 30.0, llm, mode="r2v").plan

    request = llm.last_request
    assert "参考素材" in request, "r2v 请求没写每段给什么"
    assert "没有首帧/尾帧槽" in request, "r2v 请求没排除首/尾帧槽"
    assert "不决定给图" in request, "r2v 请求没说段类型不决定给图"
    for segment_type in SEGMENT_TYPES:
        assert give_images_for(segment_type, "r2v") == ("assets",), segment_type
    assert [segment.give_images for segment in plan.segments] == [("assets",)] * 5


def test_planner_table_declares_its_giving_column_per_mode():
    """静态给图表按模式表述（#154、#203、#380）：r2v 仍以请求开头的模式说明为准。"""
    from minimax_h3_prompt.director.planning import load_instruction

    text = load_instruction()
    assert "给图（i2v / fl2v / t2v）" in text, "静态给图表没按三个模式标注"
    assert "t2v 在全部段类型下都不给图" in text, "没写 t2v 的无图口径"
    assert "需要终点画面锚点请选 fl2v" in text, "没写「要终点锚点请选 fl2v」的理由"
    assert "r2v 每段只给参考素材" in text, "没写 r2v 的参考素材口径"
    assert "i2v 的每一段" in text and "首帧" in text, "没写 i2v 每段只给本段首帧"


def test_planner_instruction_describes_i2v_hard_cut_segments():
    """#380 / ADR 0043：规划师提示词必须把 i2v 从「恒 1 段」改成按切点分段。

    旧句「i2v 恒为 1 段」与新契约直接冲突：模型照旧句会永远只给一段，多段能力
    等于没接线。切点分段、短镜并入、段内可切、>15 秒告警建议 fl2v 四条是 ADR 0043
    的可执行面，缺一条模型就会用别的策略凑（硬切长镜头 / 为 2 秒镜头单开一段）。
    """
    from minimax_h3_prompt.director.planning import load_instruction

    text = load_instruction()
    assert "i2v 恒为 1 段" not in text, "旧的「i2v 恒为 1 段」还在"
    assert "hard_cut" in text and "硬切" in text, "没写硬切段类型"
    assert "切点" in text and "并入" in text, "没写按切点分段、短镜并入"
    assert "段内" in text, "没写一段内可以包含镜头切点"
    assert "一镜到底" in text and "fl2v" in text, "没写长连续镜头的 fl2v 出路"
    # 体裁档与 4–15 秒仍是硬约束（ADR 0043 明确保留）。
    assert "短叙事" in text and "2–6 段" in text and "兜底" in text
    assert "4–15 秒" in text


def test_plan_director_segments_uses_its_own_role_for_cost_accounting():
    """角色名单独取：与 ``role_segment_planner`` 混在一处就分不清钱花在哪条路线上。"""
    from minimax_h3_prompt.observability import reporter

    got: list[dict] = []
    reporter.subscribe(got.append)
    try:
        plan_director_segments("分镜表：[Shot 1] 雨夜……", 30.0, _FakeLLM(_ADR_SHAPE),
                               mode="r2v")
    finally:
        reporter.unsubscribe(got.append)

    starts = [event for event in got if event.get("type") == "agent_start"]
    assert starts and all(event["role"] == DIRECTOR_PLANNER_ROLE for event in starts)
    assert DIRECTOR_PLANNER_ROLE != "role_segment_planner"


# ---------------------------------------------------------------------------
# 向导接线（AC3 要产线可达）：规划 → 写 director/plan.json → 出站段表
# ---------------------------------------------------------------------------

def _director_session(tmp_path, shot_table: str = "分镜表：[Shot 1] 雨夜便利店……"):
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.session_store import SessionState

    return SessionState(
        directory=tmp_path / "GEN001",
        brief=Brief(mode="director", variant="T2VA", director_mode="r2v",
                    duration=30.0, plot="雨夜旧信",
                    # #104 起进导演台流程会先问打包参数；本文件测的是**段表**，
                    # 把三个答案预先填好即可跳过那三问（问一次的逻辑在
                    # ``tests/test_director_pack.py`` 里覆盖）。
                    director_node_id="42", director_continuity_mode="guide"),
        stage_state={"shot_table": shot_table} if shot_table is not None else {},
        status="awaiting_frames",
    )


def test_wizard_director_flow_writes_plan_and_prints_listing(tmp_path, monkeypatch, capsys):
    """真实向导路径上 AC3 可验：段表落 ``director/plan.json``，出站逐段展示。

    写段（#103）在本用例里打桩：本票的接缝是**段表**，逐段方言与落盘由
    ``tests/test_director_prompts.py`` 的向导用例覆盖（那里的假模型会真的回段正文）。
    """
    from minimax_h3_prompt import model_factory
    from minimax_h3_prompt.director import prompts
    from minimax_h3_prompt.ui import wizard

    monkeypatch.setattr(model_factory, "build_chat_model", lambda: _FakeLLM(_ADR_SHAPE))

    def _write_segments(plan, **kwargs):
        # #186：预算必须在**写段之前**落盘，否则写段期拿不到本段上限。
        assert (tmp_path / "GEN001" / "director" / "asset-budget.json").is_file(), \
            "写段开始时还没有 asset-budget.json"
        return []

    monkeypatch.setattr(prompts, "write_director_segments", _write_segments)
    # r2v 的定义块（2026-11-01 起写段前的一次调用）同样打桩：本票接缝是**段表**，
    # 定义块的生成/校验由 ``tests/test_director_r2v_refdefs.py`` 覆盖。
    from minimax_h3_prompt.director import refdefs

    monkeypatch.setattr(
        refdefs, "build_ref_sections",
        lambda **kwargs: refdefs.RefSections(
            "subject_definitions:\n<Picture 1> is the girl.",
            "retention_analysis:\n<Picture 1>: fully_preserved."))
    # 打包（#104）在本用例里打桩：本票的接缝是**段表**，包的布局与八条约束由
    # ``tests/test_director_pack.py`` 覆盖（r2v 打包还需要素材台账，与本票无关）。
    from types import SimpleNamespace

    from minimax_h3_prompt.director import pack as pack_module

    monkeypatch.setattr(
        pack_module, "prepare_director_pack",
        lambda *args, **kwargs: (SimpleNamespace(), "导演包已构建（本用例打桩）"))
    # #105 起打包之后接逐段陪跑（要用户回导演台跑再回车）：本用例只测段表，输入 q 停下。
    monkeypatch.setattr(wizard, "_prompt", lambda text: "q")
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    assert wizard._run_director_flow(_director_session(tmp_path)) == 0

    plan_file = tmp_path / "GEN001" / "director" / "plan.json"
    assert plan_file.is_file(), "段表必须落 GENxxx/director/plan.json"
    data = json.loads(plan_file.read_text(encoding="utf-8"))
    assert data["total_frames"] == 719

    # #186：r2v 的素材预算与段表同目录、按段号对齐；这次回复没挑任何图，
    # 每段都落一条空预算（不是缺键），清单上逐段点名「未挑图」。
    budget_file = tmp_path / "GEN001" / "director" / "asset-budget.json"
    budget_raw = json.loads(budget_file.read_text(encoding="utf-8"))
    assert set(budget_raw) == {"1", "2", "3", "4", "5"}
    assert all(entry == {"pictures": [], "anchors": []} for entry in budget_raw.values())

    out = capsys.readouterr().out
    assert "段1" in out and "开场" in out and "续接" in out
    assert "719" in out and "目标 720" in out and "差 1 帧" in out
    assert out.count("未挑图") == 5, "清单要逐段点名「未挑图」"
    assert "导演包" in out


def test_wizard_director_flow_without_shot_table_stops_loudly(tmp_path, capsys):
    """没有分镜表就没有可规划的叙事单元：报错退出，不写半张表、不进阶段 2。"""
    from minimax_h3_prompt.ui import wizard

    assert wizard._run_director_flow(_director_session(tmp_path, shot_table=None)) == 1
    assert "分镜表" in capsys.readouterr().out
    assert not (tmp_path / "GEN001" / "director" / "plan.json").exists()


# ---------------------------------------------------------------------------
# r2v 复用多参素材循环（2026-10-29 用户裁定；复审 S2）
# ---------------------------------------------------------------------------

_ASSET_STATE = {
    "script": "林小满推开门，把旧信放在便利店柜台上。",
    "character_image_prompts": [
        {"name": "林小满", "positive_prompt": "人物·林小满专属生图提示词"},
    ],
    "scene_image_prompts": [
        {"name": "便利店", "positive_prompt": "场景·便利店专属生图提示词"},
    ],
}


class _FlowLLM:
    """规划请求回段表 JSON；回灌请求原词回吐（提示词不动，省一次解析失败）。

    回灌请求靠 ``asset_loop.SETTLED_FACTS_HEAD`` 认出来——那是块标题的唯一真源
    （ADR 0008 裁定二），本文件不另抄一份字面量。
    """

    def __init__(self, planning_reply: str) -> None:
        self.planning_reply = planning_reply
        self.requests: list[str] = []

    def invoke(self, request, config=None):
        from minimax_h3_prompt.asset_loop import CURRENT_PROMPT_HEAD, SETTLED_FACTS_HEAD

        text = str(request)
        self.requests.append(text)
        for callback in (config or {}).get("callbacks") or []:
            callback.on_llm_new_token("…")
        if SETTLED_FACTS_HEAD in text:
            # 回灌：原词回吐，保证 locked_features / 正文逐字不变。
            return text.split(f"{CURRENT_PROMPT_HEAD}\n", 1)[-1].split(
                f"\n\n{SETTLED_FACTS_HEAD}", 1)[0].strip()
        return self.planning_reply


def _stub_director_heavy_steps(monkeypatch, llm) -> None:
    """打桩写段、打包与视觉读图：本组用例的接缝是**流程顺序**，不是产物内容。"""
    from types import SimpleNamespace

    from minimax_h3_prompt import model_factory
    from minimax_h3_prompt.director import pack as pack_module
    from minimax_h3_prompt.director import prompts as prompts_module
    from minimax_h3_prompt.director import refdefs
    from minimax_h3_prompt.tools import reference_auditor

    monkeypatch.setattr(model_factory, "build_chat_model", lambda: llm)
    monkeypatch.setattr(reference_auditor, "describe_image",
                        lambda path, instruction=None: '{"claims": []}')
    monkeypatch.setattr(prompts_module, "write_director_segments", lambda plan, **kw: [])
    # r2v 定义块（2026-11-01 起写段前的一次调用）：本组用例接缝是流程顺序，
    # 定义块的生成与校验由 ``tests/test_director_r2v_refdefs.py`` 覆盖。
    monkeypatch.setattr(
        refdefs, "build_ref_sections",
        lambda **kwargs: refdefs.RefSections(
            "subject_definitions:\n<Picture 1> is the girl.",
            "retention_analysis:\n<Picture 1>: fully_preserved."))
    monkeypatch.setattr(
        pack_module, "prepare_director_pack",
        lambda *args, **kwargs: (SimpleNamespace(), "导演包已构建（本用例打桩）"))


def _asset_image(tmp_path, name: str):
    path = tmp_path / "returned" / f"{name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(name.encode("utf-8"))
    return path


def test_wizard_director_r2v_runs_the_asset_loop_before_planning(
        tmp_path, monkeypatch, capsys):
    """r2v 先走素材循环，循环结束才做段规划并落 ``director/plan.json``（S2）。

    不接这一处：`pack._picture_sources` 只认素材台账里已登记的正本 → r2v 端到端
    不可用（打包必然报「台账是空的」）。t2v 的对照在下一个用例。
    """
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    session.stage_state.update({key: value for key, value in _ASSET_STATE.items()})
    image = _asset_image(tmp_path, "林小满")
    plan_file = session.directory / "director" / "plan.json"

    llm = _FlowLLM(_ADR_SHAPE)
    _stub_director_heavy_steps(monkeypatch, llm)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    seen = {"plan_exists_inside_loop": None}

    def fake_prompt(text: str) -> str:
        if "[审查·" in text:
            # 素材循环还没跑完：段表必须**还不存在**（顺序反了就是「先规划后收素材」）。
            seen["plan_exists_inside_loop"] = plan_file.exists()
            return "1"
        if "素材图路径" in text:
            return str(image)
        if "下一个出谁" in text:
            return ""            # 两张：第一张走默认队首
        if "有要重跑的段吗" in text:
            return "q"           # 段表已出，停在陪跑开始前
        if "成片视频路径" in text:
            return "q"           # #112：全新开跑直接进第 1 段的贴视频一问，按 q 停下
        raise AssertionError(f"意外的问题：{text}")

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)
    assert wizard._run_director_flow(session) == 0

    out = capsys.readouterr().out
    assert seen["plan_exists_inside_loop"] is False, "素材循环没跑完就规划了"
    assert "[素材循环]" in out and "林小满" in out
    assert plan_file.is_file(), "素材循环跑完后必须接着做段规划并落盘"


def test_wizard_director_t2v_skips_the_asset_loop(tmp_path, monkeypatch, capsys):
    """t2v 不产资产图：一步都不进素材循环（与 #104 的行为逐字相同）。"""
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    session.brief.director_mode = "t2v"
    _stub_director_heavy_steps(monkeypatch, _FlowLLM(_ADR_SHAPE))
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(wizard, "_prompt", lambda text: "q")

    def _boom(*args, **kwargs):
        raise AssertionError("t2v 走进了素材循环")

    # 判据接在共用入口的下游：入口被判错时才咬得住（只打桩入口本身挡不住接线错误）。
    monkeypatch.setattr(wizard, "_asset_loop", _boom)

    assert wizard._run_director_flow(session) == 0
    out = capsys.readouterr().out
    assert "[素材循环]" not in out
    assert (session.directory / "director" / "plan.json").is_file()


def test_wizard_director_r2v_asset_loop_pause_resumes_at_the_same_asset(
        tmp_path, monkeypatch, capsys):
    """循环中途「先到这里」：停在同一阶段，重跑回到素材循环，不重付已出过的词（S2）。

    续接的判据是**当前待办已落盘**（``asset_loop`` 的 ``current``）：重跑直接回到
    第二张的审查，不再问「下一个出谁」；已落账的那张也不重新出词（出词是纯渲染，
    但回灌会花一次 LLM——本用例按模型调用次数钉住「没有重复花钱」）。
    """
    from minimax_h3_prompt.session_store import load_session
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    session.stage_state.update({key: value for key, value in _ASSET_STATE.items()})
    image = _asset_image(tmp_path, "林小满")
    plan_file = session.directory / "director" / "plan.json"

    llm = _FlowLLM(_ADR_SHAPE)
    _stub_director_heavy_steps(monkeypatch, llm)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    def first_run_prompt(text: str) -> str:
        if "[审查·" in text:
            return "q" if "便利店" in text else "1"   # 第二张停在审查＝先到这里
        if "素材图路径" in text:
            return str(image)
        if "下一个出谁" in text:
            return ""
        raise AssertionError(f"意外的问题：{text}")

    monkeypatch.setattr(wizard, "_prompt", first_run_prompt)
    assert wizard._run_director_flow(session) == 0
    assert not plan_file.exists(), "循环没清空就不许规划"
    assert "已保留进度" in capsys.readouterr().out

    resumed = load_session(session.directory)
    assert resumed is not None
    calls_before = len(llm.requests)
    asked: list[str] = []

    def second_run_prompt(text: str) -> str:
        asked.append(text)
        if "[审查·" in text:
            assert "便利店" in text, "续跑没有回到同一张待办"
            return "1"
        if "素材图路径" in text:
            return str(image)
        if "下一个出谁" in text:
            raise AssertionError("续跑不该再问「下一个出谁」")
        if "有要重跑的段吗" in text:
            return "q"
        if "成片视频路径" in text:
            return "q"           # #112：全新开跑不再先问首问，停在贴视频一问
        if "改素材画面事实" in text:
            return ""            # #174：已裁决项的新菜单，回车＝跳过（不改存量描述）
        raise AssertionError(f"意外的问题：{text}")

    monkeypatch.setattr(wizard, "_prompt", second_run_prompt)
    assert wizard._run_director_flow(resumed) == 0

    out = capsys.readouterr().out
    assert "[素材循环] 当前待办：便利店" in out
    assert plan_file.is_file(), "续接跑完循环后必须接着规划"
    # 第二段里唯一的模型调用是段规划本身：回灌（如果重做）会多一次。
    assert len(llm.requests) == calls_before + 1


def test_planner_instruction_example_numbers_segments_from_one():
    """H10：规划指令里的示例 ``index`` 必须是 1 起——与段号、出站「段1」同口径。

    示例写 0 起时模型会照抄 0 号段，而 ``read_plan_json`` 的读回判据是
    ``index == position``（1 起）：一次往返就报错，且报的是「第 1 段 index 是 0」。
    """
    from minimax_h3_prompt.director.planning import load_instruction

    text = load_instruction()
    assert '"index": 0' not in text
    assert '"index": 1' in text and '"index": 2' in text


def test_planner_end_hook_is_the_cut_frame_not_a_held_pose():
    """#193：`end_hook` 是本段**切开的那一帧**（谁在哪、正在做什么），不要求摆好姿势站定。

    规划期写成「终点构图／造型」，写段期再怎么改也只是在追一个静态目标；同一件事
    两个口径会互相抵消（本仓「同一契约两处口径」已咬过两次）。「动作完整」「收尾落定」
    两条拆分原则也必须跟着改口，否则同一份提示词自己跟自己说反话。
    """
    from minimax_h3_prompt.director.planning import load_instruction

    text = load_instruction()
    assert "姿态" not in text, "规划师提示词还留着「姿态」——摆造型暗示"
    assert "切开的那一帧" in text, "end_hook 没被写成「切开的那一帧」"
    assert "正在做什么" in text, "end_hook 没要求写动作在途中"

    for old in ("不允许切在动作进行中", "不要停在一半的动作上", "可以停住"):
        assert old not in text, f"规划师提示词还留着「{old}」——与切点语义相反"


def test_planner_example_end_hooks_do_not_trip_the_placement_guard():
    """规划师提示词里的每个 ``end_hook`` 示例都必须过自家守卫（#196 复审）。

    模型会照抄提示词里的示例：示例本身是摆位形态时，一次合格的输出会因为模仿了
    提示词而被回灌。这里把示例逐条喂给 ``is_placement_end_hook``，以后谁写回
    「站在……定住」式的例句都会立刻红。
    """
    from minimax_h3_prompt.director.planning import load_instruction

    examples = re.findall(r'"end_hook":\s*"([^"]+)"', load_instruction())
    assert examples, "规划师提示词里没有任何 end_hook 示例可查"
    for example in examples:
        assert is_placement_end_hook(example) is False, (
            f"规划师示例被自家 #196 守卫判为摆位：{example}")


# ---------------------------------------------------------------------------
# 规划期 end_hook 摆位守卫（#196 / 父 spec #191 U3）
# ---------------------------------------------------------------------------

# 本片 10 段真实 end_hook（60 秒丧尸预告片）：逐条写明「该拦／该放」。
# 期望按**规格判据**（有静止谓词且无任何动作谓词）写死，不由实现反推。
_REAL_END_HOOKS = (
    ("琥珀色警示牌固定在画面右侧，远处曼哈顿天际线仍压在道路尽头，"
     "减速通勤车正驶出下方前景", False),
    ("儿子举着黑色手机站在右前方，父母分立其身后，三人的脸与电视、手机冷光同时亮起",
     False),
    ("窗帘垂到父亲肩部并遮住画面右侧，父子仍贴在左侧窗前，窗外通勤车列堵成一条线",
     False),
    ("感染者的牙齿咬在成年人上臂，三条传播与异变规则字幕完整压在电视画面下方", False),
    ("父亲握住唯一车钥匙，母亲背好灰褐斜挎包并拉紧拉链，深海军蓝旧书包落在儿子背后，"
     "三人齐齐转向屋门", False),
    ("父亲停在SUV左前驾驶门前，母亲扶住右前副驾驶门把手，儿子绕到车尾右侧", False),
    ("被咬男子的右上臂被感染者咬住衣袖，00:59倒计时悬在画面上方，"
     "一家三口从车内望向前方", False),
    ("男子立在停滞车旁，灰黄皮肤与浅灰眼膜被冷光照亮，身体前倾扑向家庭SUV", False),
    ("副驾车门已经闭合上锁，母亲坐回右前座、父亲回到左前驾驶位，儿子缩在中央后排，"
     "感染者的前臂被留在车外", True),
    ("冲击声落下后，冷白车灯、封路车辆与一家三口的轮廓全部消失，画面彻底转为纯黑",
     False),
)


@pytest.mark.parametrize(
    "end_hook, placement", _REAL_END_HOOKS,
    ids=[f"真实段尾-{position}" for position in range(1, len(_REAL_END_HOOKS) + 1)])
def test_real_end_hooks_are_judged_by_the_narrow_placement_criterion(end_hook, placement):
    """判据是窄的：只有「静止谓词且无动作谓词」才拦（#191 U3、用户故事 16）。"""
    assert is_placement_end_hook(end_hook) is placement, end_hook


def test_the_placement_form_named_by_the_spec_is_blocked():
    """规格点名的形态必须拦住——它是这条守卫存在的理由。"""
    assert is_placement_end_hook("三个人各自摆好位置站定、画面静止") is True


class _ScriptedLLM:
    """按序回放回复；回放完重复最后一条（「两次回灌后仍摆位」要同一份回复答三次）。"""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests: list[str] = []

    def invoke(self, request, config=None):
        self.requests.append(str(request))
        for callback in (config or {}).get("callbacks") or []:
            callback.on_llm_new_token("…")
        return self.replies[min(len(self.requests), len(self.replies)) - 1]


def _reply_with_end_hooks(hooks: dict[int, str],
                          assets: dict[int, list[int]] | None = None) -> str:
    """30 秒五段（与 ``_ADR_SHAPE`` 同形）；只替换点名的段尾与段内选图。"""
    windows = [("opening", 0, 6), ("continue", 6, 12), ("continue", 12, 18),
               ("continue", 18, 24), ("continue", 24, 30)]
    segments = []
    for index, (segment_type, start, end) in enumerate(windows, 1):
        item = {
            "start_s": start, "end_s": end, "type": segment_type,
            "summary": f"s{index}", "end_hook": hooks.get(index, f"h{index}"),
        }
        if assets and index in assets:
            item["assets"] = assets[index]
        segments.append(item)
    return json.dumps({"segments": segments}, ensure_ascii=False)


_PLACEMENT_HOOK = "三个人各自摆好位置站定、画面静止"
_ACTION_HOOK = "儿子举着黑色手机站在右前方，父母分立其身后，三人的脸与电视、手机冷光同时亮起"

_BIG_REGISTRY = tuple((number, f"素材{number}") for number in range(1, 12))


def test_placement_end_hook_is_fed_back_and_the_redrawn_plan_is_used():
    """摆位不是硬失败：回灌同一个规划师，按新回复重算段表（#196 AC2）。"""
    llm = _ScriptedLLM(
        _reply_with_end_hooks({3: _PLACEMENT_HOOK}),
        _reply_with_end_hooks({3: _ACTION_HOOK}),
    )
    result = plan_director_segments("分镜表：[Shot 1] ……", 30.0, llm, mode="t2v")

    assert len(llm.requests) == 2, "一次回灌就该收下合格回复"
    assert llm.requests[1].startswith(llm.requests[0]), "重问要带着原始请求（含分镜表）"
    feedback = llm.requests[1]
    assert "第 3 段" in feedback, "回灌要点名段号，模型才知道改哪一段"
    assert "动作在途中" in feedback, "回灌要给出具体指向：改成动作在途中"
    assert "完整段表 JSON" in feedback, "整份会被重新解析，只说改第 N 段会让其余段消失"
    # 用的是新回复，不是「就地删掉那一句」的自作主张。
    assert result.plan.segments[2].end_hook == _ACTION_HOOK


def test_two_requeues_then_a_named_error_for_a_still_placement():
    """两次重问后仍摆位：抛具名错误，消息点名段号与原文，走既有硬失败机制（AC3）。"""
    llm = _ScriptedLLM(_reply_with_end_hooks({2: _PLACEMENT_HOOK}))

    with pytest.raises(EndHookPlacementError) as excinfo:
        plan_director_segments("分镜表：[Shot 1] ……", 30.0, llm, mode="t2v")

    assert len(llm.requests) == 3, "首次 + 两次重问；不许有第二套重试机制"
    assert isinstance(excinfo.value, ValueError), "向导的 except (RuntimeError, ValueError) 要接得住"
    message = str(excinfo.value)
    assert "第 2 段" in message
    assert _PLACEMENT_HOOK in message, "报错要点名原文，用户才知道改哪一句"


def test_budget_and_placement_problems_share_one_requeue_and_both_are_fed_back():
    """两种问题同时出现：两块反馈都附上（不互相吞掉），但仍只花一次重问预算。"""
    llm = _ScriptedLLM(
        _reply_with_end_hooks({3: _PLACEMENT_HOOK}, assets={1: list(range(1, 12))}),
        _reply_with_end_hooks({3: _ACTION_HOOK}, assets={1: [1]}),
    )
    result = plan_director_segments(
        "分镜表：[Shot 1] ……", 30.0, llm, mode="r2v",
        registry=_BIG_REGISTRY, subject_definitions="")

    assert len(llm.requests) == 2, "两种问题共用同一条回灌路径与同一个重问预算"
    feedback = llm.requests[1]
    assert "素材预算超限" in feedback, "预算反馈被摆位反馈吞掉了"
    assert "第 3 段" in feedback and "动作在途中" in feedback, "摆位反馈被预算反馈吞掉了"
    assert result.budget.segments[1].slot_count == 1
