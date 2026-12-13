"""新主干 QC 三门文本判据（#407）：纯函数层的外部行为。

本文件是 #407 定向用例的判据层部分——只从 ``qc_gates`` 的公开接口读结论，
不碰节点/图内部。工作台闭环（检查点停顿、裁定入口、逐镜返工）走既有两条
最高接缝，住在 ``test_mainstream_qc_checkpoints_407.py``，不在这里重复。

判据的来源是 ADR 0045 决定 6 与父 spec #405：三门骨架（PRE 前检查 →
POST 写完 → SEQUENCE 拼装前）、格式结构项确定性程序校验、语义项 LLM 自评
加人终审、阻断项不论分数拦截；数值阈值不在票面写死（留 #413 实跑校准），
所以这里断言的是「阈值是唯一的数值口、改数值就换结论」，不是某个魔法数。
"""
# （FAST_TESTS）是按文件级二选一维护的，本票两份定向用例（本文件 +
# checkpoints）同档同命，留全量统一跑比改清单更省一次维护。
from __future__ import annotations

import dataclasses

import pytest

from minimax_h3_prompt import qc_gates

_GOOD_TABLE = (
    "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
    "crossing the rainy street, close-up on her face.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella "
    "and looks up at the window light.\n"
)

_GOOD_SHOT_ONE = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
    "crossing the rainy street, close-up on her face.\n\n"
    "overall_soundscape:\n"
    "Rain taps on the pavement, footsteps in shallow water.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)
_GOOD_SHOT_TWO = (
    "integrated_multimodal_description:\n"
    "[Shot 2] At 00:00.000, a closer shot as she lowers the umbrella "
    "and looks up at the window light.\n\n"
    "overall_soundscape:\n"
    "Rain fades, water dripping from the umbrella.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)


def test_gate_names_and_blocking_codes_are_the_declared_skeleton():
    """三门的顺序与阻断项代码是这票定死的那件东西（ADR 0045 决定 6 的形状）。"""
    assert qc_gates.GATE_ORDER == ("pre", "post", "sequence")
    assert qc_gates.BLOCKING_CODES == (
        "identity_break", "missing_action", "wrong_final_state", "rendered_text")


def test_pre_passes_on_a_complete_shot_table_and_reads_face_risks():
    report = qc_gates.evaluate_pre(_GOOD_TABLE)
    assert report.gate == "pre"
    assert report.blocking == ()
    assert report.rows[0].face_risk is True  # 第 1 镜有 face 特写，风险列要点名
    assert report.rows[1].face_risk is False


def test_pre_blocks_when_a_shot_loses_its_action():
    table = ("[Shot 1] At 00:00.000, a medium shot of the woman with a black "
             "umbrella.\n")
    report = qc_gates.evaluate_pre(table)
    shot_codes = {issue.code for issue in report.issues if issue.shot == 1}
    assert "missing_action" in shot_codes
    assert report.blocked is True


def test_blocking_item_overrides_a_high_semantic_score():
    """阻断项不论分数：语义满分也拦不住被确定性项点名的那一镜。"""
    broken = _GOOD_SHOT_ONE.replace("crossing the rainy street", "standing still")
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": broken},
         {"number": 2, "prompt": _GOOD_SHOT_TWO}],
        semantic_scores={1: 1.0, 2: 1.0},
        semantic_blocking=(),
    )
    issue = next(i for i in report.issues if i.shot == 1)
    assert issue.code == "missing_action"
    assert report.blocked is True
    assert report.verdict(1) == "blocked"


def test_thresholds_are_data_not_code_paths():
    """阈值只改数值就换结论：把最低语义分抬到 1.0 之上，满分也过不了。"""
    rows = [{"number": 1, "prompt": _GOOD_SHOT_ONE},
            {"number": 2, "prompt": _GOOD_SHOT_TWO}]
    scores = {1: 1.0, 2: 1.0}
    default_report = qc_gates.evaluate_post(
        _GOOD_TABLE, rows, semantic_scores=scores)
    strict = dataclasses.replace(
        qc_gates.DEFAULT_THRESHOLDS, min_semantic_score=1.1)
    strict_report = qc_gates.evaluate_post(
        _GOOD_TABLE, rows, semantic_scores=scores, thresholds=strict)
    assert default_report.blocked is False
    assert strict_report.blocked is True
    assert {i.code for i in strict_report.issues} == {"low_semantic_score"}


def test_post_blocks_rendered_text_anywhere_in_a_shot():
    dirty = _GOOD_SHOT_TWO + "\n画面里出现清晰可读的店招文字「雨夜旧信」。"
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE},
         {"number": 2, "prompt": dirty}],
    )
    assert report.verdict(2) == "blocked"
    assert "rendered_text" in {i.code for i in report.issues if i.shot == 2}


def test_post_requires_one_prompt_per_table_shot():
    report = qc_gates.evaluate_post(
        _GOOD_TABLE, [{"number": 1, "prompt": _GOOD_SHOT_ONE}])
    assert report.verdict(2) == "blocked"
    kinds = {(i.shot, i.code) for i in report.issues}
    assert (2, "missing_prompt") in kinds


def test_post_blocks_a_shot_whose_identity_clause_was_rewritten():
    """身份破裂的确定性形态：锁定句逐字不在词里（写词另立第二份设定）。"""
    lock_clause = "她穿着米色风衣，手持黑色长柄伞。"
    good = _GOOD_SHOT_ONE + f"\n{lock_clause}"
    rewritten = _GOOD_SHOT_ONE + "\n她穿着红色外套，手里拿着一把伞。"
    good_report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": good}, {"number": 2, "prompt": _GOOD_SHOT_TWO}],
        lock_clauses=(lock_clause,))
    bad_report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": rewritten},
         {"number": 2, "prompt": _GOOD_SHOT_TWO}],
        lock_clauses=(lock_clause,))
    assert good_report.verdict(1) != "blocked"
    assert bad_report.verdict(1) == "blocked"
    assert (1, "identity_break") in {(i.shot, i.code) for i in bad_report.issues}


def test_sequence_blocks_cross_shot_identity_drift():
    """拼装前序列检查：相邻镜对同一主体的描述漂成了两个人。"""
    drifted_two = _GOOD_SHOT_TWO.replace(
        "she lowers the umbrella", "the man in a suit lowers his umbrella")
    report = qc_gates.evaluate_sequence(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE},
         {"number": 2, "prompt": drifted_two}],
    )
    assert report.blocked is True
    assert (2, "sequence_drift") in {(i.shot, i.code) for i in report.issues}


def test_sequence_passes_on_consistent_shots_and_counts_faces():
    report = qc_gates.evaluate_sequence(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE},
         {"number": 2, "prompt": _GOOD_SHOT_TWO}],
    )
    assert report.blocked is False
    assert [row.face_risk for row in report.rows] == [True, False]


def test_report_renders_blocking_items_and_risk_rows_for_humans():
    report = qc_gates.evaluate_pre("[Shot 1] At 00:00.000, a close-up of her face.\n")
    text = qc_gates.render_report(report)
    assert "PRE" in text
    assert "①" in text or "第 1 镜" in text
    assert "脸部风险" in text  # 检查点要呈现的风险列（#407 AC2）


def test_face_risk_words_derive_from_one_lexicon():
    """脸部风险词表只有一份真源：扩词表就扩风险列，不在三门里各写一份近义词。"""
    assert qc_gates.FACE_RISK_WORDS
    assert all(word.strip() for word in qc_gates.FACE_RISK_WORDS)
    assert qc_gates.face_risk_in("特写镜头给到她的面部表情") is True
    assert qc_gates.face_risk_in("a wide shot of the rainy street") is False


def test_evaluate_rejects_an_unknown_gate():
    with pytest.raises(qc_gates.QCError):
        qc_gates.evaluate("bogus", _GOOD_TABLE, [])


def test_pre_reads_bold_list_markers_like_the_real_storyboard_reply():
    """分镜师提示词定的就是列表粗体形（prompts/storyboard.md），行首裸标记
    只是夹具里的假想形状——切行只认后者会让真实镜头表整份切不到：
    动作全缺、脸部风险全假阴性（#413 实跑实测，三镜全 blocked）。
    夹具第 1 镜的动作取「停下」与真实表第 1 镜同源：它靠英文行
    walking 蒙混过关，纯中文「行进/停稳/驻足」不在词表——那是词表
    覆盖缺口，校准结论里点名，不在本用例里替词表扩词。"""
    table = (
        "- **[Shot 1]**：全景；她持黑伞沿湿石板缓慢行进，双脚在积水边停下驻足。\n"
        "- **[Shot 2]**：近景；面部与米白旧信居中，她低头站稳轻压纸面阅读。\n"
        "- **[Shot 3]**：中景；她仍低头望向手中旧信，头部抬起，视线停在巷口。\n"
    )
    report = qc_gates.evaluate_pre(table)
    assert report.blocked is False
    assert [row.face_risk for row in report.rows] == [False, True, False]


def test_default_thresholds_are_the_413_calibrated_values():
    """阈值默认值是 #413 实跑校准定版的那三个数（2026-12-13，样本会话
    GEN002：语义分 0.88–0.97、逐镜词 3932–6015 字）——改这里的期望就等于
    改定版结论，须同步 #405 修订评论，不许静默漂。"""
    thresholds = qc_gates.DEFAULT_THRESHOLDS
    assert thresholds.min_semantic_score == 0.8
    assert thresholds.min_prompt_chars == 200
    assert thresholds.min_shots == 1
