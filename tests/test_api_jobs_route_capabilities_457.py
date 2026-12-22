"""任务编排按路线能力表分流的等价回归（#457）。

为什么直调少量既有接缝而不是只靠端到端：本票是迁移分支来源、对外行为保持
逐项不变——端到端在迁移前就全绿，抓不住「函数仍偷看 brief.mode」这一形态。
这里用描述符字段扰动测试证明分支真的从 ``route_capabilities(brief)`` 取值，
再用独立字面量矩阵钉九条路线（八条现行＋旧 base L2VA）的等价结果。
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.route_capabilities import route_capabilities

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import route_mode_guard as route_mode_guard  # noqa: E402

CASES = (
    ("base-t2va", Brief(mode="base", variant="T2VA"), False),
    ("base-i2va", Brief(mode="base", variant="I2VA"), False),
    ("base-fl2va", Brief(mode="base", variant="FL2VA"), False),
    ("base-l2va", Brief(mode="base", variant="L2VA"), False),
    ("ref", Brief(mode="ref", variant="T2VA"), True),
    ("director-t2v", Brief(mode="director", director_mode="t2v"), False),
    ("director-i2v", Brief(mode="director", director_mode="i2v"), False),
    ("director-fl2v", Brief(mode="director", director_mode="fl2v"), False),
    ("director-r2v", Brief(mode="director", director_mode="r2v"), False),
)
_IDS = [row[0] for row in CASES]


_DIRECTOR_T2V_CASES = (
    ("director-t2v", Brief(mode="director", director_mode="t2v"), True),
    ("director-nonstandard-variant-t2v",
     Brief(mode="director", variant="FL2VA", director_mode="t2v"), True),
    ("base-stray-t2v", Brief(mode="base", variant="T2VA", director_mode="t2v"), True),
    ("unknown-stray-t2v", Brief(mode="mystery", variant="T2VA", director_mode="t2v"), True),
    ("ref-stray-t2v", Brief(mode="ref", variant="T2VA", director_mode="t2v"), False),
    ("director-i2v", Brief(mode="director", director_mode="i2v"), False),
    ("director-uppercase-t2v",
     Brief(mode="director", director_mode="T2V"), False),
    ("director-missing-mode",
     SimpleNamespace(mode="director", variant="T2VA"), False),
)


@pytest.mark.parametrize(
    ("label", "brief", "expected"), _DIRECTOR_T2V_CASES,
    ids=[row[0] for row in _DIRECTOR_T2V_CASES])
def test_jobs_director_t2v_gate_matches_legacy_matrix(label, brief, expected):
    """任务编排的 t2v 闸与旧公式同值：主流面看 brief.mode，模式串仍严格小写 t2v。

    #466 删掉 jobs 模块级 ``_is_director_t2v`` 包装后，矩阵期望原样保留，只把
    读口改为直接读导自 ``route_query`` 的共享实现 ``legacy_director_t2v_gate``。
    """
    from minimax_h3_prompt.api import jobs

    assert jobs.legacy_director_t2v_gate(brief) is expected


@pytest.mark.parametrize(("name", "brief", "expected"), CASES, ids=_IDS)
def test_segment_loop_decision_matches_route_matrix(name, brief, expected):
    """只有 ref 路线进阶段 2 后的段循环；其余八条路线恒不进。"""
    from minimax_h3_prompt.api.jobs import JobRunner

    assert JobRunner._needs_segment_loop(brief) is expected


def test_segment_loop_decision_reads_post_stage1_flow_descriptor(monkeypatch):
    """把 base 路线的描述符改成 ref 的流派时判据必须翻转，证明读数来自描述符。"""
    from minimax_h3_prompt.api import jobs

    brief = Brief(mode="base", variant="T2VA")
    descriptor = replace(
        route_capabilities(brief), post_stage1_flow="ref_asset_segment")
    monkeypatch.setattr(
        jobs, "route_capabilities", lambda _brief: descriptor, raising=False)

    assert jobs.JobRunner._needs_segment_loop(brief) is True


@pytest.mark.parametrize(
    ("brief", "expected"),
    [
        (Brief(mode="base", variant="T2VA"), ()),
        (Brief(mode="base", variant="I2VA"), ()),
        (Brief(mode="base", variant="FL2VA"), ("first", "last")),
        (Brief(mode="base", variant="L2VA"), ("last",)),
        (Brief(mode="ref", variant="T2VA"), ()),
        (Brief(mode="director", director_mode="t2v"), ()),
        (Brief(mode="director", director_mode="i2v"), ("first",)),
        (Brief(mode="director", director_mode="fl2v"), ("first", "last")),
        (Brief(mode="director", director_mode="r2v"), ()),
    ],
    ids=_IDS,
)
def test_root_frame_redo_matrix_through_jobs_delegate(brief, expected):
    """根帧可重出帧走 jobs 的兼容委托，九条路线逐项保持旧矩阵。"""
    from minimax_h3_prompt.api import jobs

    assert jobs.root_frame_redo_frames(brief) == expected


def _start_image_runner(tmp_path, brief, monkeypatch):
    """构造只挂会话与续跑步骤桩的 JobRunner，避免起整个应用跑开场闸。"""
    from minimax_h3_prompt import step_machine
    from minimax_h3_prompt.api import jobs
    from minimax_h3_prompt.session_store import save_session

    directory = tmp_path / "session"
    directory.mkdir(exist_ok=True)
    save_session(directory, brief, {})
    runner = object.__new__(jobs.JobRunner)
    runner.store = SimpleNamespace(session_directory=lambda _sid: directory)
    monkeypatch.setattr(
        jobs.JobRunner, "_resume_step",
        lambda self, _sid: step_machine.STEP_STAGE2)
    calls = []
    monkeypatch.setattr(
        "minimax_h3_prompt.director.pack.opening_start_still_missing",
        lambda _directory, mode: calls.append(mode) or Path("missing.png"))
    return jobs, runner, calls


@pytest.mark.parametrize("brief", [row[1] for row in CASES], ids=_IDS)
def test_opening_start_gate_matches_route_matrix(tmp_path, monkeypatch, brief):
    """九条路线里只有导演台 i2v/fl2v 需要开场首帧，缺图即停；其余不查盘。"""
    from minimax_h3_prompt.api.jobs import StartImageRequired

    jobs, runner, calls = _start_image_runner(tmp_path, brief, monkeypatch)
    needs_start = brief.mode == "director" and brief.director_mode in ("i2v", "fl2v")
    if needs_start:
        with pytest.raises(StartImageRequired):
            runner._ensure_director_start_image("session-1")
        assert calls == [brief.director_mode]
    else:
        runner._ensure_director_start_image("session-1")
        assert calls == []


def test_opening_start_gate_reads_requires_opening_still_descriptor(tmp_path, monkeypatch):
    """关掉 i2v 描述符的开场帧要求就不拦，打开 base 描述符的要求就会拦。"""
    from minimax_h3_prompt.api.jobs import StartImageRequired

    jobs, runner, calls = _start_image_runner(
        tmp_path, Brief(mode="director", director_mode="i2v"), monkeypatch)
    monkeypatch.setattr(
        jobs, "route_capabilities",
        lambda brief: replace(
            route_capabilities(brief), requires_opening_still=False),
        raising=False)
    runner._ensure_director_start_image("session-1")
    assert calls == []

    base = Brief(mode="base", variant="T2VA")
    jobs_base, base_runner, base_calls = _start_image_runner(
        tmp_path, base, monkeypatch)
    monkeypatch.setattr(
        jobs_base, "route_capabilities",
        lambda brief: replace(
            route_capabilities(brief), requires_opening_still=True),
        raising=False)
    with pytest.raises(StartImageRequired):
        base_runner._ensure_director_start_image("session-1")
    assert base_calls == [""]


def _approval_runner(tmp_path, brief):
    from minimax_h3_prompt.api import jobs
    from minimax_h3_prompt.session_store import save_session

    directory = tmp_path / "approval"
    directory.mkdir(exist_ok=True)
    save_session(directory, brief, {})
    runner = object.__new__(jobs.JobRunner)
    runner.store = SimpleNamespace(session_directory=lambda _sid: directory)
    calls: list[str] = []
    runner._hang_director_frame_review = (
        lambda _sid, _jid, _number, kind, _reason: calls.append(kind) or "review")
    runner._hang_director_todo = (
        lambda _sid, _jid, _number, kind: calls.append(kind) or "todo")
    return jobs, runner, calls


@pytest.mark.parametrize("brief", [row[1] for row in CASES], ids=_IDS)
def test_director_frame_approval_branches_match_route_matrix(tmp_path, brief):
    """首/尾帧词写完挂哪种待办：只有导演台 fl2v 先挂帧词审批，其余挂交图/交片。"""
    from minimax_h3_prompt import step_machine

    jobs, first_runner, first_calls = _approval_runner(tmp_path, brief)
    jobs.JobRunner._finish_director_firstframe(
        first_runner, "sid", "jid", {"number": 2})
    is_fl2v = brief.mode == "director" and brief.director_mode == "fl2v"
    assert first_calls == [
        step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW
        if is_fl2v else step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE]

    jobs_tail, tail_runner, tail_calls = _approval_runner(tmp_path, brief)
    jobs_tail.JobRunner._finish_director_tailframe(
        tail_runner, "sid", "jid", {"number": 2})
    assert tail_calls == [
        step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW
        if is_fl2v else step_machine.ACTION_SEGMENT_VIDEO]

    _jobs_skip, skip_runner, skip_calls = _approval_runner(tmp_path, brief)
    jobs.JobRunner._finish_director_tailframe(
        skip_runner, "sid", "jid", {"number": 2, "skipped": True})
    assert skip_calls == [step_machine.ACTION_SEGMENT_VIDEO]


@pytest.mark.parametrize("brief", [row[1] for row in CASES], ids=_IDS)
def test_final_film_delivery_gate_passes_route_mode_through(
        monkeypatch, brief):
    """交付闸仍把会话模式交给统一成片判据；拒绝时拦住归档并保留原文案。"""
    from minimax_h3_prompt.api import jobs
    from minimax_h3_prompt.director import aspect_flow

    seen: list[str] = []

    def fake_verdict(**kwargs):
        seen.append(kwargs["mode"])
        return False, "画幅不符"

    monkeypatch.setattr(aspect_flow, "final_film_verdict", fake_verdict)
    current = SimpleNamespace(
        brief=brief, created_at="2026-11-14T00:00:00+00:00",
        stage_state_snapshot=lambda: {})
    runner = object.__new__(jobs.JobRunner)
    with pytest.raises(jobs.FinalFilmMismatch, match="画幅不符"):
        runner._validate_final_film(current, Path("film.mp4"))
    assert seen == [str(brief.director_mode)]


def test_jobs_api_has_no_bare_route_mode_comparisons():
    """AC5 静态守卫：任务编排不再用裸 mode/director_mode 比较决定路线分支。

    为什么用 AST 而不是复查清单：行为等价测试在迁移前也能全绿，抓不住日后
    新增一条 ``mode == "r2v"``；判据统一复用唯一 AST 守卫扫描器
    ``scripts/route_mode_guard.py``（#464 复审收口，不在这里维护第二份副本）。
    """
    source_path = (
        ROOT / "src" / "minimax_h3_prompt" / "api" / "jobs.py")
    hits = route_mode_guard.bare_route_mode_comparisons(
        source_path.read_text(encoding="utf-8"))
    offenders = [
        f"jobs.py:{lineno}: {expr}" for lineno, expr in hits
    ]
    assert offenders == []


