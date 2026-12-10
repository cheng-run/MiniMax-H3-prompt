"""P7：4–15 秒段长闸（2026-11-02 验收问题汇总）。

之前这段契约只写在规划师提示词里，代码不校验：#137 首轮拿到 39 帧＝1.625s 的段，
打包与陪跑全盘接受。两条缝：

1. ``parse_director_plan`` 对**规划窗口**报错（不合格的规划直接作废）；
2. 窗口合格但 ``17k+5`` 吸附把落位压出带外时，只写进出站说明（不报错——
   报错会让 4s 档永远规划不出来）。
"""
from __future__ import annotations

import json

import pytest


def _reply(segments):
    return json.dumps({"segments": segments}, ensure_ascii=False)


def _seg(index, start, end, segment_type, summary="剧情", hook="落定画面"):
    return {"index": index, "start_s": start, "end_s": end,
            "type": segment_type, "summary": summary, "end_hook": hook}


def test_rejects_a_window_shorter_than_four_seconds():
    from minimax_h3_prompt.director.planning import parse_director_plan

    text = _reply([
        _seg(1, 0, 1.625, "opening"),
        _seg(2, 1.625, 6.0, "continue"),
        _seg(3, 6.0, 20.0, "ending"),
    ])
    with pytest.raises(ValueError, match="4–15 秒"):
        parse_director_plan(text, 20.0, mode="fl2v")


def test_rejects_a_window_longer_than_fifteen_seconds():
    from minimax_h3_prompt.director.planning import parse_director_plan

    text = _reply([
        _seg(1, 0, 16.0, "opening"),
        _seg(2, 16.0, 20.0, "continue"),
    ])
    with pytest.raises(ValueError, match="4–15 秒"):
        parse_director_plan(text, 20.0, mode="fl2v")


def test_a_four_second_window_lands_at_least_four_seconds():
    """#141：窗口合格还不够——落位也必须守住 4s 下限。

    旧实现把这条交给「出站说明」兜底（见上一条测试）；#141 裁定改成落位层直接
    守住：4s 窗口的段不得低于 96 帧。这里走 ``parse_director_plan`` 的真实路径。
    """
    from minimax_h3_prompt.director.planning import parse_director_plan

    text = _reply([
        _seg(1, 0, 4.0, "opening"),
        _seg(2, 4.0, 8.0, "continue"),
        _seg(3, 8.0, 14.0, "camera_same"),
        _seg(4, 14.0, 20.0, "ending"),
    ])
    plan = parse_director_plan(text, 20.0, mode="fl2v")

    first = plan.segments[0]
    assert first.export_frames >= 96, (
        f"第 1 段窗口 0–4s，落位却只有 {first.export_frames} 帧"
        f"＝{first.export_frames / 24:.3f}s")


def test_legal_windows_build_a_plan_and_note_grid_snapping():
    """窗口 0–4/4–8/8–14/14–20 全合格；吸附若把某段压出带外，说明里必须点名。"""
    from minimax_h3_prompt.director.planning import parse_director_plan, render_plan_listing

    text = _reply([
        _seg(1, 0, 4.0, "opening"),
        _seg(2, 4.0, 8.0, "continue"),
        _seg(3, 8.0, 14.0, "camera_same"),
        _seg(4, 14.0, 20.0, "ending"),
    ])
    plan = parse_director_plan(text, 20.0, mode="fl2v")

    assert len(plan.segments) == 4
    for segment in plan.segments:
        seconds = segment.export_frames / 24.0
        if seconds < 4.0 - 1e-3 or seconds > 15.0 + 1e-3:
            assert any("网格吸附" in note and f"第 {segment.index} 段" in note
                       for note in plan.notes), \
                f"第 {segment.index} 段落位 {seconds:.3f}s 越界却没有出站说明"
    listing = render_plan_listing(plan)
    assert "合计导出" in listing


# ---------------------------------------------------------------------------
# #380 / ADR 0043：i2v 多段后整片不限，但**每段**仍是 4–15 秒
# ---------------------------------------------------------------------------

def test_i2v_multi_segment_plan_is_not_capped_by_whole_film_duration():
    """30 秒 i2v（开场 + 硬切段）能过规划：整片上限随 ADR 0043 撤除。

    旧闸 ``_require_mode_duration`` 会在调模型之前就拒掉任何 >15 秒的 i2v 请求；
    现在只剩每段 4–15 秒的窗口校验。这条用例走真实解析路径，不是只查常量。
    """
    from minimax_h3_prompt.director.planning import parse_director_plan

    text = _reply([
        _seg(1, 0, 6.0, "opening"),
        _seg(2, 6.0, 12.0, "hard_cut"),
        _seg(3, 12.0, 18.0, "hard_cut"),
        _seg(4, 18.0, 24.0, "hard_cut"),
        _seg(5, 24.0, 30.0, "hard_cut"),
    ])
    plan = parse_director_plan(text, 30.0, mode="i2v")

    assert len(plan.segments) == 5
    assert abs(plan.total_frames - 720) <= 8


def test_i2v_still_enforces_the_per_segment_window():
    """整片解禁不等于段长解禁：i2v 的某一镜短于 4 秒 / 长于 15 秒照样拒。"""
    from minimax_h3_prompt.director.planning import parse_director_plan

    too_long = _reply([
        _seg(1, 0, 14.0, "opening"),
        _seg(2, 14.0, 30.0, "hard_cut"),       # 16 秒
    ])
    with pytest.raises(ValueError, match="4–15 秒"):
        parse_director_plan(too_long, 30.0, mode="i2v")

    too_short = _reply([
        _seg(1, 0, 2.0, "opening"),            # 2 秒
        _seg(2, 2.0, 20.0, "hard_cut"),
    ])
    with pytest.raises(ValueError, match="4–15 秒"):
        parse_director_plan(too_short, 20.0, mode="i2v")


# ---------------------------------------------------------------------------
# #380：一镜到底 / 单次连续镜头 >15 秒的纯检测函数（本票不接线）
# ---------------------------------------------------------------------------

def _shots(*starts_and_texts):
    """按 ``[Shot N] At MM:SS.mmm, 正文`` 拼分镜表（N 从 1 起）。"""
    lines = []
    for number, (seconds, body) in enumerate(starts_and_texts, 1):
        lines.append(
            f"[Shot {number}] At 00:{seconds:02d}.000, {body}")
    return "\n".join(lines)


def test_one_take_longer_than_fifteen_seconds_warns_and_suggests_fl2v():
    """整片一镜到底且 >15 秒：i2v 多段在切点处拆不开，必须给出 fl2v 出路。"""
    from minimax_h3_prompt.director.planning import long_continuous_shot_warning

    warning = long_continuous_shot_warning(_shots((0, "人物穿过三个房间")), 20.0)

    assert warning is not None
    assert "一镜到底" in warning
    assert "20" in warning, "告警要点名这段连续了多久"
    assert "fl2v" in warning, "只说不做不行：要给出 fl2v（首尾帧）这条出路"


def test_one_shot_within_fifteen_seconds_is_legal_and_silent():
    """≤15 秒的单镜头正是合法的 N=1 i2v，不许误报。"""
    from minimax_h3_prompt.director.planning import long_continuous_shot_warning

    assert long_continuous_shot_warning(_shots((0, "一个短镜头")), 12.0) is None
    # 边界：恰好 15 秒不算「超过」。
    assert long_continuous_shot_warning(
        _shots((0, "第一镜"), (15, "第二镜")), 30.0) is None


def test_a_long_shot_among_short_ones_names_the_shot_and_its_span():
    """短镜头之间夹着一个 20 秒长镜头：告警要点名第几个镜头与区间。"""
    from minimax_h3_prompt.director.planning import long_continuous_shot_warning

    warning = long_continuous_shot_warning(
        _shots((0, "短一"), (5, "长二十秒"), (25, "短二")), 30.0)

    assert warning is not None
    assert "第 2 个镜头" in warning
    assert "5–25" in warning and "20" in warning
    assert "fl2v" in warning


def test_all_shots_within_the_window_are_silent():
    """全部镜头 ≤15 秒：没有告警（多段 i2v 的正常形态）。"""
    from minimax_h3_prompt.director.planning import long_continuous_shot_warning

    table = _shots((0, "a"), (5, "b"), (10, "c"), (15, "d"), (20, "e"))
    assert long_continuous_shot_warning(table, 25.0) is None


def test_unparsable_shot_table_is_silent_instead_of_guessing():
    """分镜表里一个 ``[Shot N]`` 都认不出时无从判定：返回 None，不编造告警。"""
    from minimax_h3_prompt.director.planning import long_continuous_shot_warning

    assert long_continuous_shot_warning("分镜表：雨夜便利店，人物推门而入。", 30.0) is None
    assert long_continuous_shot_warning("", 30.0) is None
