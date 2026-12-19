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
from minimax_h3_prompt.segment_planner import BASE_MAX_SEG_S, MAX_SEG_S, MIN_SEG_S
from minimax_h3_prompt.tools.h3_validator import (
    BASE_SECTIONS,
    REF_SECTIONS,
    validate_ref,
)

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
        "identity_break", "missing_action", "wrong_final_state", "rendered_text",
        # base I2VA 逐镜首帧路线：帧锚行缺/重复/错镜号/错模板与作者自述元行都是
        # 阻断项，必须与既有四码同级（排在表尾，不扰动前四码的顺序）。
        "frame_anchor")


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
    # 「standing still」在 #420 位姿扩表后命中 standing（姿态承担运动信号）：
    # 无动作夹具改用纯静态句（无任何动作/位姿词），否则验的不是阻断项而是词表。
    broken = _GOOD_SHOT_ONE.replace(
        "crossing the rainy street", "framed in a medium shot, portrait-like")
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


def test_post_accepts_negated_text_mentions_around_the_locked_sentence():
    """否定句不命中：锁定句 no visible text appears 与「没有可读的文字」都不是要求渲染文字。"""
    clean = (
        _GOOD_SHOT_ONE
        + "\nNo other animal, no human and no visible text appears anywhere in the film."
        + "\n画面里没有可读的文字，也没有字幕。"
    )
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": clean}, {"number": 2, "prompt": _GOOD_SHOT_TWO}],
    )
    assert "rendered_text" not in {i.code for i in report.issues if i.shot == 1}


def test_post_still_blocks_positive_text_request_next_to_a_negated_clause():
    """否定只按命中词所在分句就近判：同一镜别处的正向要求仍要拦。"""
    dirty = (
        _GOOD_SHOT_ONE
        + "\nNo other animal, no human and no visible text appears anywhere in the film."
        + " A sign reads OPEN above the door."
    )
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": dirty}, {"number": 2, "prompt": _GOOD_SHOT_TWO}],
    )
    assert report.verdict(1) == "blocked"
    assert "rendered_text" in {i.code for i in report.issues if i.shot == 1}


def test_post_accepts_negated_text_in_comma_list():
    """否定词跨逗号列举仍覆盖后面的 readable text（director-i2v 实跑暴露）。"""
    clean = (
        _GOOD_SHOT_ONE
        + "\nThe display contains only the graphics card and the low plinth,"
        " with no cables, packaging, price card, or readable text."
    )
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": clean}, {"number": 2, "prompt": _GOOD_SHOT_TWO}],
    )
    assert "rendered_text" not in {i.code for i in report.issues if i.shot == 1}


def test_post_blocks_positive_text_after_contrast_word_in_same_sentence():
    """同句转折词后的正向要求不继承前面的否定：no cables, but a sign reads OPEN 要拦。"""
    dirty = (
        _GOOD_SHOT_ONE
        + "\nThe card has no cables, but a sign reads OPEN above the door."
    )
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": dirty}, {"number": 2, "prompt": _GOOD_SHOT_TWO}],
    )
    assert report.verdict(1) == "blocked"
    assert "rendered_text" in {i.code for i in report.issues if i.shot == 1}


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


def test_post_does_not_treat_motion_continues_to_as_unfinished_ending():
    """最后一镜写「江面 continues to flow」是普通运动描写，不是未完待续。

    2026-12-16 真实验收实测：「continues to」在旧终态词表里按子串命中
    ``the river surface continues to flow from left to right``，把合法尾镜
    判成 wrong_final_state 并拦住「通过，交付」。终态判定只认明确的未完结
    标记，普通动作续写不得命中。
    """
    final_shot = _GOOD_SHOT_TWO.replace(
        "looks up at the window light.",
        "looks up at the window light while the river continues to flow.")
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE},
         {"number": 2, "prompt": final_shot}],
    )
    assert (2, "wrong_final_state") not in {
        (issue.shot, issue.code) for issue in report.issues}


def test_post_blocks_a_real_unfinished_ending_in_the_final_shot():
    """真的写「未完待续」式结尾仍要拦：收窄词表不能把终态守卫一并放掉。"""
    final_shot = _GOOD_SHOT_TWO.replace(
        "looks up at the window light.",
        "looks up at the window light; to be continued.")
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE},
         {"number": 2, "prompt": final_shot}],
    )
    assert (2, "wrong_final_state") in {
        (issue.shot, issue.code) for issue in report.issues}


def test_sequence_checks_each_shot_against_its_shot_table_row():
    """双人交替叙事：逐镜表核对不报漂移；表里写男子而词里写女子才报。

    2026-12-16 真实验收会话（base 首帧 11 镜）是江头女子与江尾男子交替
    出现的双人叙事，旧实现拿相邻两镜的性别词求交集，把每一次正常切人
    都判成 sequence_drift。新判据以镜头表逐镜写明的预期主体为准：镜头表
    中文「女子/男子」与逐镜词英文 woman/man（及人称代词）走同一份归并。
    """
    table = (
        "[Shot 1] At 00:00.000, 女子在江头石阶上行走。\n"
        "[Shot 2] At 00:03.000, 男子在江尾渡口行走。\n"
        "[Shot 3] At 00:06.000, 女子在灯下坐着。\n"
    )
    two_people_alternating = [
        {"number": 1, "prompt": "[Shot 1] At 00:00.000, the woman walks down the steps."},
        {"number": 2, "prompt": "[Shot 2] At 00:03.000, the man walks on the ferry landing."},
        {"number": 3, "prompt": "[Shot 3] At 00:06.000, the woman sits by the lamp."},
    ]
    report = qc_gates.evaluate_sequence(table, two_people_alternating)
    assert report.issues == ()

    renamed_wrongly = [
        {"number": 1, "prompt": "[Shot 1] At 00:00.000, the woman walks down the steps."},
        # 镜头表第 2 镜写明是男子，词里却写成女子：这才是人称漂移。
        {"number": 2, "prompt": "[Shot 2] At 00:03.000, the woman walks on the ferry landing."},
        {"number": 3, "prompt": "[Shot 3] At 00:06.000, the woman sits by the lamp."},
    ]
    bad_report = qc_gates.evaluate_sequence(table, renamed_wrongly)
    assert (2, "sequence_drift") in {
        (issue.shot, issue.code) for issue in bad_report.issues}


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


def test_pre_ignores_inline_shot_tag_mentions_in_body_text():
    """正文里提到的 `[Shot 1]` 不是第二个镜头块——2026-12-17 director-r2v 实跑。

    镜头表第 1 镜正文写了「`[Shot 1]` 不写时间戳」，旧切行把它算成第 1 镜出现
    两次，QC PRE 误拦；生产侧与判据层共用 shot_block_matches（行首前缀才认块首）。
    """
    from minimax_h3_prompt.segment_prompts import split_shots_from_prompt

    table = (
        "**[Shot 1]**\n"
        "- **动作**：the woman walks toward the closed door.\n"
        "- **时长与切点**：`[Shot 1]` 不写时间戳。\n"
    )
    report = qc_gates.evaluate_pre(table)
    assert report.blocked is False
    assert not any("出现了两次" in issue.message for issue in report.issues)
    shots = split_shots_from_prompt(table)
    assert [shot.shot_number for shot in shots] == [1], \
        f"正文内联的 [Shot 1] 被生产侧切成第二个镜头：{[s.shot_number for s in shots]}"


def test_default_thresholds_are_the_413_calibrated_values():
    """阈值默认值是 #413 实跑校准定版的那三个数（2026-12-13，样本会话
    GEN002：语义分 0.88–0.97、逐镜词 3932–6015 字）——改这里的期望就等于
    改定版结论，须同步 #405 修订评论，不许静默漂。"""
    thresholds = qc_gates.DEFAULT_THRESHOLDS
    assert thresholds.min_semantic_score == 0.8
    assert thresholds.min_prompt_chars == 200
    assert thresholds.min_shots == 1


# ---------------------------------------------------------------------------
# #424 ref 章：六段式段条目三门语义项——长度按段档、锁定句只查定义节；
# Picture 双向对账仍走现行校验器（validate_ref），不进三门。
# ---------------------------------------------------------------------------

# 六段式段条目夹具：定义节带oven动作词 "walking"（否则 POST 会连报
# missing_action，掩盖长度/锁定句的单独结论），正文带 [Shot 1] 动作句以
# 对齐 evaluate_post 的条目编号口径（number=1 ↔ [Shot 1]）。
_REF_TABLE = "[Shot 1] At 00:00.000, the woman walks to the garden.\n"
_REF_LOCK = "<Picture 1> walking to the garden gate"
_REF_DEF_BODY = (
    "subject_definitions:\n"
    "<Subject 1> is the woman in <Picture 1> walking to the garden gate.\n\n"
    "summary:\n[reference generation] A woman walks to the garden gate.\n\n"
    "retention_analysis:\n<Subject 1>: fully_preserved.\n\n"
    "detailed_description:\n[Shot 1] The woman walks slowly toward the gate.\n\n"
    "overall_soundscape: N/A\n\nnon_diegetic_music: N/A"
)


def _ref_segment_text() -> str:
    """六段式段条目正文：定义节含锁定句、正文含动作，长于一切段档下限。"""
    return _REF_DEF_BODY


def test_ref_segment_tiers_derive_from_planner_bounds():
    """段档边界从规划真源派生（#424）：改规划档时 QC 档表自动跟随——这里钉
    「边界等于 MIN/BASE_MAX/MAX 三个规划常量」的等式本身，而不是某组数字；
    常量被改时本断言随常量一起变，漂的窗口只剩「哪个档对应哪个下界数值」
    这一份 QC 校准口（下界数值随实跑只改 qc_gates 一处）。"""
    tiers = qc_gates._REF_SEG_TIERS
    assert [max_s for max_s, _floor in tiers] == [
        float(MIN_SEG_S), float(BASE_MAX_SEG_S), float(MAX_SEG_S)]
    # 下界单调递增：段越长、残句线越高——反转任意两档下界本断言当场红。
    floors = [floor for _max_s, floor in tiers]
    assert floors == sorted(floors) and len(set(floors)) == len(floors)


def test_ref_segment_lock_scope_section_is_the_validator_detail_section():
    """查面节名从校验器六节表派生（#424 立样板、验收后修正）：组装器注入口节
    detailed_description 在 REF_SECTIONS 内，QC 常量等于它——校验器挪节序时
    本断言随之红；按首项 subject_definitions 定义的旧期望已被真实落点推翻，
    按协调要求改面（见 #420 修正说明）。"""
    assert qc_gates.REF_LOCK_SCOPE_SECTION == "detailed_description"
    assert qc_gates.REF_LOCK_SCOPE_SECTION in REF_SECTIONS


def test_ref_segment_lock_clause_must_be_in_detail_section():
    """六段式段条目锁定句只查正文节（#424 立样板→验收修正）：锁定句在
    detailed_description→过（组装器合法落点）；只在定义节、正文无→身份破裂。
    反面保留「锁句只在定义节、正文无」仍红，钉死查面收窄不放水——正对照
    同传一份只差落点的条目，排除「查面错挂整条」这一类假绿。"""
    body_text = _ref_segment_text().replace(
        "[Shot 1] The woman walks slowly toward the gate.",
        f"[Shot 1] The woman in {_REF_LOCK} walks slowly toward the gate.")
    in_body = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": body_text}],
        lock_clauses=(_REF_LOCK,), entry_shape="ref_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert "identity_break" not in {i.code for i in in_body.issues}

    def_only = _ref_segment_text().replace(
        "[Shot 1] The woman walks slowly toward the gate.",
        "[Shot 1] The woman walks slowly toward the garden gate.")
    in_def_only = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": def_only}],
        lock_clauses=(_REF_LOCK,), entry_shape="ref_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert (1, "identity_break") in {(i.shot, i.code) for i in in_def_only.issues}
    assert in_def_only.verdict(1) == "blocked"


def test_ref_segment_assembled_by_film_lock_passes_qc_post():
    """真实落点路径（#420 修正复现例）：段词经组装器
    ``apply_film_lock(route="ref")`` 把锁句插进 detailed_description 首句，
    再经 ``entry_shape_inputs`` 派生喂 ``evaluate_post``，不报身份破裂。
    夹具锁句不在定义节——旧查面「只查定义节」必红本例（协调实测复现）。"""
    from minimax_h3_prompt.film_lock import FilmLockCard, apply_film_lock

    card = FilmLockCard(appearance=(_REF_LOCK,))
    # 原始段词不带锁句（组装器「已逐字在场则不动」的短路要求夹具从无锁句起步）：
    # 用定义节无锁句的六段骨架经真实组装器落盘，锁句只应出现在正文首句。
    raw = _REF_DEF_BODY.replace(
        "<Subject 1> is the woman in <Picture 1> walking to the garden gate.",
        "<Subject 1> is the woman in the garden.")
    assert _REF_LOCK not in raw
    assembled = apply_film_lock(raw, card, route="ref")
    assert _REF_LOCK in assembled
    shape, duration_s = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": assembled}], _REF_TABLE,
        total_duration_s=float(BASE_MAX_SEG_S))
    assert shape == "ref_segment"
    report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": assembled}],
        lock_clauses=(_REF_LOCK,), entry_shape=shape,
        segment_duration_s=duration_s)
    assert "identity_break" not in {i.code for i in report.issues}


def test_shot_entry_lock_clause_still_checks_whole_text():
    """单镜条目（shot）行为一字不变（#424 分流只对 ref_segment 生效）：锁定
    句出现在正文里对 shot 仍算引用——分流把 shot 的查面收窄到定义节会当场红。"""
    report = qc_gates.evaluate_post(
        _GOOD_TABLE,
        [{"number": 1, "prompt": _GOOD_SHOT_ONE + "\n她穿着米色风衣，手持黑色长柄伞。"},
         {"number": 2, "prompt": _GOOD_SHOT_TWO}],
        lock_clauses=("她穿着米色风衣，手持黑色长柄伞。",))
    assert report.verdict(1) != "blocked"


def test_ref_segment_length_floor_rises_with_segment_tier():
    """长度按段档（#424）：同一条偏短条目在最短档放行、在最高档报残句——
    判据只认「下限随段档抬升」，不钉魔法数（下界数值随实跑校准）。

    为什么不直接拿六段式正文当条目：六个节头本身就逾百字（实测最短合法形
    约 141 字），最高档下界（120）之下没有能塞进六节骨架的合法条目——用
    合法六段式当样本，两档都会放行、断言变条件假绿。POST 门按条目编号对齐
    文本、并不验六节齐全（六节齐全是校验器的活），故此处用一段短正文直接
    钉「下限随段档抬升」这一行为差：它验的正是解析口选档，不是六节语法。"""
    # 长度落在中间档下界与最高档下界之间（80 < len < 120）：最短档（40）与
    # 中间档（80）都放行、最高档（120）报残句。若解析口退回固定下限或选错档，
    # 任何一面的断言当场红——下界数值是 QC 校准口、随实跑只改 qc_gates 一处，
    # 本用例的长度取样跟着「中间档下界 + 1」派生，不抄第二份魔法数。
    mid_floor = qc_gates._REF_SEG_TIERS[1][1]
    probe_len = mid_floor + 1
    short = ("[Shot 1] The woman walks " + "x" * 200)[:probe_len]
    assert len(short.strip()) == probe_len
    short_report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="ref_segment", segment_duration_s=float(MIN_SEG_S))
    long_report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="ref_segment", segment_duration_s=float(MAX_SEG_S))
    # 最短档下限最低：同一条目在最短档不因长度报残句
    assert "missing_prompt" not in {i.code for i in short_report.issues}
    # 最高档下限最高：同一条目在最高档必报残句（无条件断言，不留假绿侧门）
    assert (1, "missing_prompt") in {(i.shot, i.code) for i in long_report.issues}


def test_ref_segment_requires_segment_duration():
    """段条目缺时长大声报错（#424）：没有段时长的六段式没法按段档判长度，
    静默当单镜条目放行等于把分流架空。"""
    with pytest.raises(qc_gates.QCError):
        qc_gates.evaluate_post(
            _REF_TABLE, [{"number": 1, "prompt": _ref_segment_text()}],
            entry_shape="ref_segment")


def test_picture_reconciliation_stays_in_validator_not_qc():
    """Picture 双向对账仍走现行校验器、不进三门（#424 / spec #414 ref 章）：
    引用未定义图 → validate_ref 报 PICTURE_NO_DEFINITION + PICTURE_UNDEFINED，
    而同一条目喂三门 POST 不产任何 picture 代码——对账若被搬进三门，
    本断言后半当场红（断言面是「三门不报对账码」这件边界本身）。"""
    bad = _REF_DEF_BODY.replace(
        "[Shot 1] The woman walks slowly toward the gate.",
        "[Shot 1] The woman walks toward <Picture 2> slowly.")
    issues = validate_ref(bad, ref_meta=[(1, "woman", "red dress")])
    codes = {i.code for i in issues if i.severity == "error"}
    assert "PICTURE_NO_DEFINITION" in codes
    assert "PICTURE_UNDEFINED" in codes

    report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": bad}],
        entry_shape="ref_segment", segment_duration_s=float(BASE_MAX_SEG_S))
    assert not [i for i in report.issues if "picture" in i.code.lower()]


# ---------------------------------------------------------------------------
# 导演台文生段条目（#427 / spec #414 t2v 章）：与 ref 同族分流、查面换画面描述节
# ---------------------------------------------------------------------------

_T2V_LOCK = "她穿着米色风衣，手持黑色长柄伞。"
_T2V_TABLE = "[Shot 1] At 00:00.000, a woman walks across the rainy street.\n"


def _t2v_segment_text(lock_in_desc: bool) -> str:
    """三字段段条目：锁定句落画面描述节或落声音节，其余节骨架不变。

    条目要能让长度下界放行（最短档 40 字之上），故画面描述节带足量正文；
    锁定句只差落点——正对照排除「查面错挂整条」这一类假绿。
    """
    desc = "[Shot 1] The woman walks slowly toward the gate in the rain. " + "x" * 120
    if lock_in_desc:
        desc = f"{_T2V_LOCK} {desc}"
    sound = "Rain taps on the pavement."
    if not lock_in_desc:
        sound = f"{_T2V_LOCK} Rain taps on the pavement."
    return (
        "integrated_multimodal_description:\n"
        f"{desc}\n\n"
        "overall_soundscape:\n"
        f"{sound}\n\n"
        "non_diegetic_music:\n"
        "N/A"
    )


# ---------------------------------------------------------------------------

_BASE_LOCK = "她穿着米色风衣，手持黑色长柄伞。"
_BASE_SEG_BODY = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, the woman stands facing the window holding an "
    "umbrella.\n\n"
    "overall_soundscape:\n"
    "雨声与脚步声。\n\n"
    "non_diegetic_music:\n"
    "低频弦乐铺底。"
)


def _base_segment_text(lock_in_desc: bool = True) -> str:
    """base 三段式段条目：锁句要么在描述节、要么只在声音节（查面分流夹具）。"""
    text = _BASE_SEG_BODY
    if lock_in_desc:
        text = text.replace(
            "holding an umbrella.",
            f"holding an umbrella. {_BASE_LOCK}")
    else:
        text = text.replace("雨声与脚步声。", f"雨声与脚步声。{_BASE_LOCK}")
    return text


def test_base_segment_lock_scope_section_is_the_validator_description_section():
    """查面节名从校验器 base 节表派生（#420）：描述节是 BASE_SECTIONS 首项，
    QC 常量等于它——抄第二份节名字面量时本断言随校验器漂红。"""
    assert qc_gates.BASE_LOCK_SCOPE_SECTION == BASE_SECTIONS[0]


def test_base_segment_lock_clause_must_be_in_description_section():
    """base 段条目锁定句只查描述节（#420）：锁句在描述节→过；在声音节→
    身份破裂阻断。查面退回整条会让声音节那份蒙混过关、本断言后半当场红。"""
    in_desc = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": _base_segment_text(True)}],
        lock_clauses=(_BASE_LOCK,), entry_shape="base_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert "identity_break" not in {i.code for i in in_desc.issues}

    in_audio = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": _base_segment_text(False)}],
        lock_clauses=(_BASE_LOCK,), entry_shape="base_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert (1, "identity_break") in {(i.shot, i.code) for i in in_audio.issues}
    assert in_audio.verdict(1) == "blocked"


def test_base_segment_length_floor_rises_with_segment_tier():
    """base 段条目长度同样按段档（#420）：同一条偏短条目最短档放行、最高档
    报残句。解析口若只认 ref_segment 形状，base 短条目会落回固定下限 200
    被误杀或（传错时长时）静默放行——两面断言缺一即假绿。"""
    mid_floor = qc_gates._REF_SEG_TIERS[1][1]
    probe_len = mid_floor + 1
    short = ("[Shot 1] The woman stands facing the window " + "x" * 200)[:probe_len]
    assert len(short.strip()) == probe_len
    short_report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="base_segment", segment_duration_s=float(MIN_SEG_S))
    long_report = qc_gates.evaluate_post(
        _REF_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="base_segment", segment_duration_s=float(MAX_SEG_S))
    assert "missing_prompt" not in {i.code for i in short_report.issues}
    assert (1, "missing_prompt") in {(i.shot, i.code) for i in long_report.issues}


def test_base_segment_requires_segment_duration():
    """base 段条目缺时长大声报错（#420）：解析口认集合而非具体形状名——
    只对 ref_segment 报错会让 base 段条目静默落固定下限。"""
    with pytest.raises(qc_gates.QCError):
        qc_gates.evaluate_post(
            _REF_TABLE, [{"number": 1, "prompt": _base_segment_text(True)}],
            entry_shape="base_segment")


def test_pose_words_count_as_action_in_pre_and_post():
    """位姿类双语词进动作表才算有动作（#420）：纯姿态条目（无位移动词）过
    PRE/POST；表里删掉位姿词（变异面）两门同时误杀、本断言当场红。裸泛词
    （颗粒/style/film/人物）单独出现仍判无动作——泛词入表会让静态描述蒙混。"""
    pose_table = (
        "[Shot 1] At 00:00.000, 她端坐窗前，面朝雨夜的街道，手持黑伞静止。\n"
        "[Shot 2] At 00:05.000, she stands facing the window, holding an "
        "umbrella still.\n"
    )
    assert qc_gates.evaluate_pre(pose_table).blocked is False
    pose_prompts = [
        {"number": 1, "prompt": (
            "integrated_multimodal_description:\n"
            "[Shot 1] At 00:00.000, 她端坐窗前，面朝雨夜的街道，手持黑伞静止。"
            + "窗玻璃上凝着细密的水珠，远处霓虹在积水里晃动。\n\n"
            "overall_soundscape:\n雨声。\n\nnon_diegetic_music:\nN/A")},
        {"number": 2, "prompt": (
            "integrated_multimodal_description:\n"
            "[Shot 2] At 00:00.000, she stands facing the window, holding an "
            "umbrella still. Raindrops cling to the glass.\n\n"
            "overall_soundscape:\nRain.\n\nnon_diegetic_music:\nN/A")},
    ]
    post = qc_gates.evaluate_post(pose_table, pose_prompts)
    assert "missing_action" not in {i.code for i in post.issues}

    generic = "画面带颗粒质感，style 是电影感 film，人物居中，382字背景虚化。" + "景"*220
    assert qc_gates.has_action_text(generic) is False
    pose_only = "她端坐窗前，面朝街道，手持黑伞。"
    assert qc_gates.has_action_text(pose_only) is True


def test_camera_motion_counts_as_action_and_static_compounds_do_not():
    """2026-12-19 实跑误报回归：运镜词算「这一镜在动什么」，静态合成词不算动作。

    卜算子第 4 镜只有「机位以 Pan Right…摇向江尾阔水…进入画面」一项运动，
    旧裸子串词表漏掉全部运镜词、把它判成静态阻断；反过来「机位保持 Static
    Shot」里的「持」被单字词表命中，真静态句反被当成有动作。两条都要钉死，
    另一头——真静态无动态句仍要判 False，防止运镜/动态词表放宽成永真。
    """
    # 真实第 4 镜行（现场原文）：Pan Right + 摇向/进入画面，必须放行。
    shot4 = (
        "[Shot 4] 远景（wide shot），构图：leading lines + negative space；"
        "长江尾阔水浓雾，水面宽、水色更沉，远岸一扇暗木格窗，中远水面一至两片"
        "低对比远帆，近岸浅水缺口；岸边一个深青长衫、深青布巾裹髻的远影，"
        "脸不可辨；晨雾最重，水面灰白，冷青灰，无暖色；声音：低沉江声，"
        "女声旁白「君住长江尾」。揭示：两人不共时空，只共用同一条水。\n"
        "**机位运动**：机位以 Pan Right 大幅慢速从无岸水面延展摇向江尾阔水，"
        "远帆、暗窗与远影依次进入画面。\n"
        "**时长与切点**：At 00:13.000，5s（至 00:18.000）\n"
    )
    assert qc_gates.evaluate_pre(shot4).blocked is False
    assert qc_gates.has_action_text("The camera pushes in with small amplitude.") is True
    assert qc_gates.has_action_text("The camera pans right, revealing the doorway.") is True
    assert qc_gates.has_action_text("机位以 Push In 小幅慢速向她的脸靠近。") is True
    # 官方白名单派生（真源表行）：Static Shot / POV 是静止口径与视角，不算运动。
    assert "Pan Right" in qc_gates.CAMERA_MOTION_TERMS
    assert "Static Shot" not in qc_gates.CAMERA_MOTION_TERMS
    assert "POV" not in qc_gates.CAMERA_MOTION_TERMS
    # 反例一：静态机位且无任何画面内动态——「保持」不能把「持」算成动作。
    assert qc_gates.has_action_text(
        "机位保持 Static Shot，画面构图对称，青灰冷色。") is False
    # 反例二：静态机位但有画面内动态（水纹/雾缓慢移动）——这是合法写法。
    assert qc_gates.has_action_text(
        "机位保持 Static Shot，画面内只有水纹与雾层缓慢移动。") is True


def test_storyboard_prompt_states_shot_motion_requirement():
    """产出端必须知道动作判据（2026-12-19）：分镜提示词没写「每镜写清在动什么」，
    模型只写静态陈设就被 QC 反复拦下。判据与产出端同一口径，缺这条当场红。"""
    from pathlib import Path

    import minimax_h3_prompt

    prompt = (Path(minimax_h3_prompt.__file__).parent
              / "prompts" / "storyboard.md").read_text(encoding="utf-8")
    assert "每镜必须写清「这一镜在动什么」" in prompt
    assert "Static Shot" in prompt


def test_resolve_entry_shape_derives_from_official_headers():
    """形状从条目文本派生（#420）：六节齐→ref_segment、三节齐→base_segment、
    都缺→shot。主流逐镜词本就是官方三段式（``_GOOD_SHOT_ONE``）——派生出
    base_segment 是正形态而非误认，旧 ``shot`` 只兜裸正文条目。派生口若退回
    按 mode 字符串，调用点三份声明即刻分家——本断言钉的是「文本形态即形状」
    这一唯一口径。"""
    assert qc_gates.resolve_entry_shape(_ref_segment_text()) == "ref_segment"
    assert qc_gates.resolve_entry_shape(_BASE_SEG_BODY) == "base_segment"
    assert qc_gates.resolve_entry_shape(_GOOD_SHOT_ONE) == "base_segment"
    assert qc_gates.resolve_entry_shape("[Shot 1] At 00:00.000, a woman walks.") == "shot"
    assert qc_gates.resolve_entry_shape("") == "shot"


def test_entry_shape_inputs_derives_segment_shape_and_min_duration():
    """接线派生口（#420）：段条目集→(段形状, 最短镜时长)；裸条目集→(shot, None)。
    时长取最短镜从严——调用点若各取最长镜兜底，短镜残句蒙混过关的窗口重开。"""
    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": _BASE_SEG_BODY}],
        "[Shot 1] At 00:00.000, x.\n[Shot 2] At 00:06.000, y.\n",
        total_duration_s=10.0)
    assert shape == "base_segment"
    assert dur == 4.0  # 末镜 10-6=4 < 首镜 6：取最短

    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": _ref_segment_text()}],
        "[Shot 1] At 00:00.000, x.\n", total_duration_s=8.0)
    assert shape == "ref_segment"
    assert dur == 8.0

    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": "[Shot 1] a woman walks."}],
        "[Shot 1] At 00:00.000, x.\n")
    assert shape == "shot"
    assert dur is None


def test_entry_shape_inputs_director_t2v_fact_routes_three_section_to_t2v():
    """文生支（#427 接线）：三段式文本分不出 base 与文生——同一条三段条目，
    不传事实→base_segment（#420 文本支一字不变）；传 director_t2v=True→
    t2v_segment。事实是调用方已派生的布尔（判定层不读 mode 字符串），派生口
    只认形状：ref 六节文本先认走（事实不盖过六节形态）、裸正文不冒充段条目
    （事实在 shot 上不生效）。这条钉的是「文生分流只经这一份派生口」——四处
    生产调用点各拼一份 mode 口径时本断言后半当场红。"""
    body = _base_segment_text(True)
    table = "[Shot 1] At 00:00.000, x.\n"
    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": body}], table, total_duration_s=8.0)
    assert shape == "base_segment"
    assert dur == 8.0

    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": body}], table, total_duration_s=8.0,
        director_t2v=True)
    assert shape == "t2v_segment"
    assert dur == 8.0

    # ref 六节文本恒六节形态：文生事实不盖过文本支（两形态不可能同表共存）。
    shape, _dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": _ref_segment_text()}], table,
        total_duration_s=8.0, director_t2v=True)
    assert shape == "ref_segment"

    # 裸正文不是段条目：事实不把它抬成 t2v（shot 恒查整条老形态）。
    shape, dur = qc_gates.entry_shape_inputs(
        [{"number": 1, "prompt": "[Shot 1] a woman walks."}], table,
        director_t2v=True)
    assert shape == "shot"
    assert dur is None
# ---------------------------------------------------------------------------
# 导演台文生段条目（#427 / spec #414 t2v 章，移植自 ticket-427 同名文件）：
# 与 ref 同族分流、查面认画面描述节。汇合后 t2v 与 base 共用同一查面实现
# （``_LOCK_SCOPE_BY_SHAPE`` 一份映射），断言语义与 #427 原例一致。
def test_t2v_lock_scope_section_is_the_validator_first_section():
    """画面描述节名从三字段外壳表派生（#427）：QC 常量等于 BASE_SECTIONS 首项
    ——外壳挪首节时查面随之红，不许静默漂成第二份节名。汇合后与 base 共用
    同一节常量（``DIRECTOR_T2V_LOCK_SCOPE_SECTION is BASE_LOCK_SCOPE_SECTION``），
    两名同指一节，不各留一份声明。"""
    assert qc_gates.DIRECTOR_T2V_LOCK_SCOPE_SECTION == BASE_SECTIONS[0]
    assert qc_gates.DIRECTOR_T2V_LOCK_SCOPE_SECTION == qc_gates.BASE_LOCK_SCOPE_SECTION
    assert "t2v_segment" in qc_gates.ENTRY_SHAPES
    assert "t2v_segment" in qc_gates.SEGMENT_ENTRY_SHAPES


def test_t2v_segment_lock_clause_must_be_in_description_section():
    """文生段条目锁定句只查画面描述节（#427）：锁定句在画面描述节→过；在
    声音节→身份破裂阻断——声音节出现不算引用，画面描述被逐字变动才算破裂
    （spec「锁定句只查画面描述节」）。正面对照同传一份只差落点的条目，
    排除「查面错挂整条」这一类假绿。"""
    in_desc = qc_gates.evaluate_post(
        _T2V_TABLE, [{"number": 1, "prompt": _t2v_segment_text(lock_in_desc=True)}],
        lock_clauses=(_T2V_LOCK,), entry_shape="t2v_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert "identity_break" not in {i.code for i in in_desc.issues}

    in_sound = qc_gates.evaluate_post(
        _T2V_TABLE, [{"number": 1, "prompt": _t2v_segment_text(lock_in_desc=False)}],
        lock_clauses=(_T2V_LOCK,), entry_shape="t2v_segment",
        segment_duration_s=float(BASE_MAX_SEG_S))
    assert (1, "identity_break") in {(i.shot, i.code) for i in in_sound.issues}
    assert in_sound.verdict(1) == "blocked"


def test_t2v_segment_length_floor_uses_the_same_segment_tiers():
    """文生段条目长度按段档（#427）：与 ref 共用同一份档表对象——同一条偏短
    条目在最短档放行、在最高档报残句；且档表对象与 ref 是同一份（``is``），
    另立一份字面量副本就会让两形态下界分叉、改一处漏一处。"""
    assert qc_gates._SEGMENT_TIERS is qc_gates._REF_SEG_TIERS
    mid_floor = qc_gates._REF_SEG_TIERS[1][1]
    probe_len = mid_floor + 1
    short = ("[Shot 1] The woman walks " + "x" * 200)[:probe_len]
    assert len(short.strip()) == probe_len
    short_report = qc_gates.evaluate_post(
        _T2V_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="t2v_segment", segment_duration_s=float(MIN_SEG_S))
    long_report = qc_gates.evaluate_post(
        _T2V_TABLE, [{"number": 1, "prompt": short}],
        entry_shape="t2v_segment", segment_duration_s=float(MAX_SEG_S))
    assert "missing_prompt" not in {i.code for i in short_report.issues}
    assert (1, "missing_prompt") in {(i.shot, i.code) for i in long_report.issues}


def test_t2v_segment_requires_segment_duration():
    """文生段条目缺时长大声报错（#427）：没有段时长的段条目没法按段档判长度，
    静默当单镜条目放行等于把分流架空——与 ref 同一口径。"""
    with pytest.raises(qc_gates.QCError):
        qc_gates.evaluate_post(
            _T2V_TABLE, [{"number": 1, "prompt": _t2v_segment_text(lock_in_desc=True)}],
            entry_shape="t2v_segment")


def test_director_shell_contract_stays_out_of_qc_gates():
    """七条外壳契约不在三门链上（#427 登记面）：段级校验器对缺节段报
    DIRECTOR_SECTION_MISSING，而同一条目喂三门 POST 不产任何 section/shell
    代码——把外壳搬进三门，本断言后半当场红（断言面是「外壳不进三门」这件
    边界本身，与 #424 的 Picture 对账登记同形态）。"""
    from minimax_h3_prompt.director.frames import (
        FIRST_SEGMENT_TYPE,
        DirectorPlan,
        DirectorSegment,
        give_images_for,
        is_guided,
    )
    from minimax_h3_prompt.director.prompts import validate_director_segment

    text = _t2v_segment_text(lock_in_desc=True)
    # 故意删掉画面描述节段头（三字段外壳缺一节）：校验器必须报缺节。
    broken = text.replace("integrated_multimodal_description:\n", "", 1)
    assert "integrated_multimodal_description:" not in broken
    segment = DirectorSegment(
        index=1, type=FIRST_SEGMENT_TYPE, guided=is_guided(FIRST_SEGMENT_TYPE),
        start_frame=0, end_frame=240, declared_frames=240, export_frames=240,
        summary="段剧情概述", end_hook="落定画面",
        give_images=give_images_for(FIRST_SEGMENT_TYPE, "t2v"))
    plan = DirectorPlan(mode="t2v", total_frames=240, segments=(segment,))
    issues = validate_director_segment(broken, "t2v", plan=plan, segment=segment)
    assert "DIRECTOR_SECTION_MISSING" in {i.code for i in issues}

    report = qc_gates.evaluate_post(
        _T2V_TABLE, [{"number": 1, "prompt": broken}],
        entry_shape="t2v_segment", segment_duration_s=float(BASE_MAX_SEG_S))
    assert not [i for i in report.issues
                if "section" in i.code.lower() or "shell" in i.code.lower()]
