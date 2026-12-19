"""混形状逐镜词 QC POST 身份破裂误报回归（#454，真实 director i2v 首轮现场数据）。

现场（output/verify-workbench/20261219-director-i2v/evidence）：
- 第 1 镜用 Markdown ``## `` 节头（无冒号），``resolve_entry_shape`` 判 ``shot``；
- 第 2/3 镜用冒号三字段节头（``integrated_multimodal_description:`` 等），判 ``base_segment``；
- ``entry_shape_inputs`` 取首个段形状 ``base_segment`` 套整组，于是
  ``_base_segment_lock_scope(shot1)`` 切不出正文节返回空串——明明字面就在第 1 镜描述正文里的
  锁定句「The film keeps one single adult orange tabby cat as its only animal subject.」被误报
  identity_break。

数据逐字取自现场（``tests/fixtures/mixed_shape_454/director_i2v_first_round.json``）；
``shot1_initial_raw`` 由修订前 aria 快照第 105/107/109 行段落拼装，UTF-8 恰 3341 字节，
与 ``wait-fac44328-r2.json`` 所记 ``shots/shot-01.md`` bytes=3341 吻合，不是另编简化夹具。

判据：
1. 混形状原样保留：首轮 shot1 仍是 ``shot``、整组派生仍是 ``base_segment``，时长取真实镜头表。
2. 修复前该误报句字面就在 shot1 里（现场钉子）；修复后第 1 镜的 identity_break 不得再点名
   任何字面在场的锁定句，只许点名真实缺失的句子——红线是「每镜仍须逐字含全量锁定句」，
   真缺的照拦，不能把查面放宽成整条蒙混。
3. 同形状混合的合法输入（把真缺的句子补进真实 shot1 正文）必须过门——混形状查面真的走通。
4. 反面：shot 形状缺句仍拦；base_segment 条目把锁定句移到声音节（只查描述节）仍拦——
   逐行按自身形状取查面，不是把段条目降格成整条。
"""
from __future__ import annotations

import json
from pathlib import Path

from minimax_h3_prompt import qc_gates

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mixed_shape_454" / (
    "director_i2v_first_round.json")


def _scene() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _prompts(scene: dict) -> list[dict]:
    return [
        {"number": 1, "prompt": scene["shot1_initial_raw"]},
        {"number": 2, "prompt": scene["shot2"]},
        {"number": 3, "prompt": scene["shot3"]},
    ]


def _post(scene: dict, prompts: list[dict]):
    shape, duration_s = qc_gates.entry_shape_inputs(
        prompts, scene["shot_table"], total_duration_s=9.4)
    return shape, duration_s, qc_gates.evaluate_post(
        scene["shot_table"], prompts,
        lock_clauses=tuple(scene["film_lock_appearance"]),
        entry_shape=shape, segment_duration_s=duration_s)


def test_real_first_round_mixed_shapes_no_false_identity_break_on_present_clause():
    """真实首轮混形状：第 1 镜不得再被报缺字面在场的锁定句；真缺的句子仍逐字拦。"""
    scene = _scene()
    appearance = scene["film_lock_appearance"]
    shot1 = scene["shot1_initial_raw"]
    # 现场事实钉子：该批数据确为混形状，且被误报的第一句确实字面在场。
    assert qc_gates.resolve_entry_shape(shot1) == "shot"
    assert qc_gates.resolve_entry_shape(scene["shot2"]) == "base_segment"
    assert qc_gates.resolve_entry_shape(scene["shot3"]) == "base_segment"
    first_clause = appearance[0]
    assert first_clause == (
        "The film keeps one single adult orange tabby cat as its only animal subject.")
    assert first_clause in shot1
    # 首轮 shot1 是真实模型漏句（后续 revise 补齐），记录真实缺失集供下面逐条核对。
    genuinely_missing = [clause for clause in appearance if clause not in shot1]
    assert len(genuinely_missing) == 8

    shape, duration_s, report = _post(scene, _prompts(scene))
    assert shape == "base_segment"  # 整组派生口仍按首个段形状走（接线面不改）
    assert duration_s == 9.4
    shot1_breaks = [
        issue for issue in report.issues
        if issue.code == "identity_break" and issue.shot == 1
    ]
    # 修复前：唯一 identity_break 点的就是第一句（字面在场 → 误报）→ 这里红。
    assert all(first_clause not in issue.message
               for issue in shot1_breaks), (
        "第 1 镜被报缺字面已在正文里的锁定句（混形状整组套用 base 查面的误报）")
    # 修复后：真缺的句子仍必须被拦截，且点名的正是首条真缺句（硬要求不放水）。
    assert len(shot1_breaks) == 1
    assert genuinely_missing[0] in shot1_breaks[0].message
    assert not [issue for issue in report.issues
                if issue.code == "identity_break" and issue.shot in (2, 3)]


def test_mixed_shape_with_all_clauses_completed_passes_post():
    """混形状合法输入：shot1 补齐真实缺失句后过门，而 base 条目仍按描述节查。"""
    scene = _scene()
    appearance = scene["film_lock_appearance"]
    shot1 = scene["shot1_initial_raw"]
    missing = [clause for clause in appearance if clause not in shot1]
    # 把真实缺失的锁定句补进 shot1 的描述正文（仍在 overall_soundscape 节之前），
    # 保留原 Markdown ``## `` 节头——形状仍是 shot，混形状不变。
    marker = "\n\n## overall_soundscape"
    head, sep, tail = shot1.partition(marker)
    assert sep, "真实 shot1 的节结构变了，夹具需重新取证"
    completed = head + " " + " ".join(missing) + sep + tail
    assert qc_gates.resolve_entry_shape(completed) == "shot"
    prompts = [
        {"number": 1, "prompt": completed},
        {"number": 2, "prompt": scene["shot2"]},
        {"number": 3, "prompt": scene["shot3"]},
    ]
    shape, _duration, report = _post(scene, prompts)
    assert shape == "base_segment"
    assert not [issue for issue in report.issues if issue.code == "identity_break"]


def test_shot_row_missing_clause_is_still_blocked():
    """hard requirement 反面：shot 形状缺任何一句锁定句仍被逐字拦住。"""
    scene = _scene()
    clause = scene["film_lock_appearance"][0]
    shot1 = scene["shot1_initial_raw"]
    assert clause in shot1
    broken = shot1.replace(clause, "", 1)
    prompts = [
        {"number": 1, "prompt": broken},
        {"number": 2, "prompt": scene["shot2"]},
        {"number": 3, "prompt": scene["shot3"]},
    ]
    _shape, _duration, report = _post(scene, prompts)
    breaks = [(issue.shot, issue.message) for issue in report.issues
              if issue.code == "identity_break"]
    assert len(breaks) == 1 and breaks[0][0] == 1
    assert clause in breaks[0][1]


def test_base_segment_clause_outside_description_section_is_still_blocked():
    """反面：base 段条目按自身形状只查描述节——声音节里的复读不算引用。"""
    scene = _scene()
    clause = scene["film_lock_appearance"][0]
    shot2 = scene["shot2"]
    assert shot2.count(clause) == 1, "真实 shot2 的锁定句出现次数变了，夹具需复查"
    # 从描述正文摘掉、只放回末尾（落在 non_diegetic_music 节之后，不在描述节）。
    moved = shot2.replace(clause, "", 1) + "\n" + clause
    prompts = [
        {"number": 1, "prompt": scene["shot1_initial_raw"]},
        {"number": 2, "prompt": moved},
        {"number": 3, "prompt": scene["shot3"]},
    ]
    shape, _duration, report = _post(scene, prompts)
    assert shape == "base_segment"
    shot2_breaks = [issue for issue in report.issues
                    if issue.code == "identity_break" and issue.shot == 2]
    assert len(shot2_breaks) == 1
    assert clause in shot2_breaks[0].message
