"""重跑计划与节点截断恢复切链（#418 / spec #414 共享章）。

判据三面，各自钉一条会红的断言：

1. **计划面**：设定级重跑计划按「所选链」现推——旧链会话与现行行为逐字相同
   （无判据回退旧链、双链维护期保留）；新主干会话的起点之后是新链的下游
   （镜头表 → QC 三门 → 逐镜词），替换产物集也跟着新链走，不再承诺旧链的
   关键帧生图词。落所选链之外的层次**大声拒绝**，不静默回退旧链。
2. **续跑面**：``stage1_resume`` 对「完成节点不在所选链上」返回 ``unknown_node``
   （大声拒绝的事实层），而不是当成从头跑；与所选链一致的断点则照常给下一格。
3. **执行面**（最高接缝，假管线）：新主干会话的一次设定级修订重跑，应跑
   总数取**本次重跑计划切片**（所选链自起点到链尾），不是旧链长度、也不是
   整条链长度——分母的来源跟 #416 的「发射点现推」对上号。

只测公开行为（计划对象字段、步骤机判定、HTTP 事件流），不碰内部实现细节。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import step_machine
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph.pipeline import (
    _MAIN_STREAM_STAGE1_CHAIN,
    _STAGE1_CHAIN,
    stage1_rerun_plan,
)
from minimax_h3_prompt.user_revisions import LAYER_CHARACTER, LAYER_STORY
from minimax_h3_prompt.workbench_store import EventDraft
from workbench_client import workbench_client

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"


def _mainstream_brief() -> Brief:
    """走新主干平行链的那条 brief（开关 ＋ base ＋ T2VA，与选链判据同一份）。"""
    return Brief(pipeline="mainstream", mode="base", variant="T2VA",
                 duration=4.0, plot="雨夜旧信")


def _legacy_brief() -> Brief:
    """不带开关的旧链会话（回退口径必须一字不变）。"""
    return Brief(mode="base", variant="T2VA", duration=4.0, plot="雨夜旧信")


# ---------------------------------------------------------------------------
# 1. 计划面：所选链现推、无判据回退旧链、落链外大声拒绝
# ---------------------------------------------------------------------------

def test_setting_rerun_plan_follows_the_selected_mainstream_chain():
    """人物设定层在新主干上：自设计师截断到新链链尾，含镜头表与 QC 三门。"""
    plan = stage1_rerun_plan(LAYER_CHARACTER, brief=_mainstream_brief())

    assert plan.start == "parallel_designers"
    expected = _MAIN_STREAM_STAGE1_CHAIN[
        _MAIN_STREAM_STAGE1_CHAIN.index("parallel_designers"):]
    assert plan.nodes == expected
    # 替换产物集跟着所选链走：新链的镜头表/QC 报告在列。
    # #419 起帧词条件节点同在新链上，但 T2VA 不产帧——它的产物标签不进替换集
    # （条件判据复用 route_emits_frame_prompts，见 pipeline.stage1_rerun_plan）。
    assert "镜头表" in plan.artifacts
    assert "PRE 门报告" in plan.artifacts
    assert "逐镜全量描述词" in plan.artifacts
    assert "关键帧生图提示词（首/尾帧）" not in plan.artifacts


def test_setting_rerun_plan_without_criteria_falls_back_to_the_legacy_chain():
    """显式传旧链 brief 时回退旧链，与改动前逐字相同——双链维护期保留。

    不传 brief 时计划层无判据可取，按既有口径回退旧链（#419 后函数签名要求
    至少给一个判据来源，见调用方）；本条只钉有判据时的回退等价关系。
    """
    plan = stage1_rerun_plan(LAYER_CHARACTER, brief=_legacy_brief())

    assert plan.nodes == tuple(
        _STAGE1_CHAIN[_STAGE1_CHAIN.index("parallel_designers"):])
    assert "关键帧生图提示词（首/尾帧）" in plan.artifacts


def test_legacy_brief_rerun_plan_is_unchanged_from_the_old_chain():
    """显式传旧链 brief 的计划与旧链手算切片逐字相同：回退是显式口径，不是默认值蒙对。"""
    explicit = stage1_rerun_plan(LAYER_CHARACTER, brief=_legacy_brief())

    assert explicit.nodes == tuple(
        _STAGE1_CHAIN[_STAGE1_CHAIN.index("parallel_designers"):])
    assert "关键帧生图提示词（首/尾帧）" in explicit.artifacts


def test_rerun_plan_rejects_a_layer_outside_the_selected_chain():
    """层次起点不在所选链上必须大声拒绝，不许静默按旧链跑一遍。

    新主干链上没有 ``fl2va_frame_prompts``，但设定级三档的起点
    （``parallel_designers`` / ``screenwriter``）都在两条链上——
    用一条人工拼链验证拒绝口径：起点被人为排除时当场报错并点名。
    """
    broken = [name for name in _MAIN_STREAM_STAGE1_CHAIN
              if name != "screenwriter"]
    with pytest.raises(ValueError, match="screenwriter"):
        stage1_rerun_plan(LAYER_STORY, brief=_mainstream_brief(), chain=broken)


# ---------------------------------------------------------------------------
# 2. 续跑面：节点截断统一判定（所选链外大声拒绝、链内照常续）
# ---------------------------------------------------------------------------

def test_stage1_resume_accepts_a_checkpoint_on_the_selected_chain():
    """断点在所选链上：给下一格（新链的 qc_pre 之后是逐镜写词）。"""
    action = step_machine.stage1_resume(
        tuple(_MAIN_STREAM_STAGE1_CHAIN), "qc_pre")

    assert action.reason == step_machine.RESUME_FROM_NODE
    assert action.node == "per_shot_prompts"


def test_stage1_resume_rejects_a_node_outside_the_selected_chain():
    """断点节点不在所选链上：判定层返回 unknown_node（拒绝在调用方执行，
    见下一节两处执行调用方的拒绝用例)——判定只发信号、不替调用方报错。

    #419 后 ``fl2va_frame_prompts`` 已入新主干链，不再是链外样例；改用新链上没有的
    ``storyboard``（旧链分镜位）作链外点名。断言语义（unknown_node）不变。
    """
    action = step_machine.stage1_resume(
        tuple(_MAIN_STREAM_STAGE1_CHAIN), "storyboard")

    assert action.reason == step_machine.RESUME_UNKNOWN_NODE


# ---------------------------------------------------------------------------
# 2b. 续跑拒绝：unknown_node 在执行调用方必须大声拒绝，不许降级成从头跑
# ---------------------------------------------------------------------------

def test_execute_stage1_refuses_a_checkpoint_outside_the_selected_chain(
        tmp_path, monkeypatch):
    """工作台执行面：断点节点落在所选链外 → 任务失败并点名，不静默整链重付。

    桩按新主干会话造盘，把 ``_progress.last_completed_node`` 写成新链上没有的
    ``storyboard``（#419 后帧词节点已入新链，不再是链外样例），再驱动真实
    ``_execute_stage1``——判定层（``stage1_resume``）与执行裁定 ``_resume_step``
    都只发信号，拒绝必须在这里执行：抛错 → job.failed，detail 点名该节点。
    反面：空断点（no_checkpoint）仍从头跑，不许一并拦掉。
    """
    app, root = _open_app(tmp_path, monkeypatch, fake=False)
    with workbench_client(app) as client:
        session_id = _create_mainstream(client)
        runner = app.state.job_runner
        # 改盘走存储层 ``_load`` ＋ ``_state_with``：保留 session_id/revision，
        # 不经 ``save_session`` 整份重写（那会把身份清空、会话变 legacy，
        # 执行体在判定前就被拒，测不到拒绝本身）；``mutate`` 的回调拿不到
        # stage_state（DTO 不出 API），同样够不着。
        def _plant_off_chain():
            directory, session, derived, _legacy = runner.store._load(session_id)
            state = dict(session.stage_state)
            state["_progress"] = {"last_completed_node": "storyboard"}
            runner.store._state_with(
                directory, session, derived, stage_state=state).save()

        _plant_off_chain()

        with pytest.raises(ValueError, match="storyboard"):
            runner._execute_stage1(session_id, "job-418-refuse",
                                   threading.Event())

        # 反面：没有断点记录时从头跑仍是正当口径——只断言不是上面那条拒绝。
        def _clear_checkpoint():
            directory, session, derived, _legacy = runner.store._load(session_id)
            state = dict(session.stage_state)
            state.pop("_progress", None)
            runner.store._state_with(
                directory, session, derived, stage_state=state).save()
            return state

        clean_state = _clear_checkpoint()
        # 真实判定仍找不到断点 → 不抛 unknown，把进度交给图从头跑；
        # 图的模型调用不在本用例范围，打桩使它只走到判定与计划登记。
        import minimax_h3_prompt.graph.pipeline as pipeline_mod

        monkeypatch.setattr(
            pipeline_mod, "run_stage1",
            lambda *a, **k: (dict(clean_state), None, None))
        monkeypatch.setattr(
            runner, "_write_stage1_artifacts", lambda *a, **k: None)
        out = runner._execute_stage1(session_id, "job-418-clean",
                                     threading.Event())
        assert out == clean_state


def test_wizard_resume_refuses_a_checkpoint_outside_the_selected_chain(
        tmp_path, monkeypatch):
    """向导侧：``unknown_node`` 抛错点名，不许打印「从头开始」后整链重跑。

    判定层信号由 ``stage1_resume`` 发出（上一节已钉），拒绝语义住在向导这一
    处执行调用方：链外断点意味着会话文件与所选链对不上（手工改过／跨链
    恢复），静默从头重付正是本票要拦的形态。空断点（no_checkpoint）仍走
    ``_phase1_new``，那是「没跑过」不是「链外」。
    """
    from minimax_h3_prompt import session_store
    from minimax_h3_prompt.ui import wizard

    gen = tmp_path / "主题" / "GEN001"
    gen.mkdir(parents=True)
    brief = _mainstream_brief()
    session_store.save_session(
        gen, brief,
        {"_progress": {"last_completed_node": "storyboard"}},
        status=session_store.STATUS_STAGE1_RUNNING)
    session = session_store.load_session(gen)
    assert session is not None

    called = {"phase1_new": False}

    def _spy_phase1_new(config):
        called["phase1_new"] = True
        return session

    monkeypatch.setattr(wizard, "_phase1_new", _spy_phase1_new)
    with pytest.raises(ValueError, match="storyboard"):
        wizard._resume_stage1(SimpleNamespace(), session)
    assert called["phase1_new"] is False, (
        "链外断点被降级成从头跑（_phase1_new 被调用）——拒绝没有执行")

    # 反面：空断点仍走从头跑（no_checkpoint 与 unknown_node 不是一回事）。
    empty = tmp_path / "主题二" / "GEN001"
    empty.mkdir(parents=True)
    session_store.save_session(
        empty, brief, {},
        status=session_store.STATUS_STAGE1_RUNNING)
    empty_session = session_store.load_session(empty)
    assert empty_session is not None
    monkeypatch.setattr(wizard, "_phase1_new", lambda config: empty_session)
    assert wizard._resume_stage1(SimpleNamespace(), empty_session) is empty_session


# ---------------------------------------------------------------------------
# 3. 执行面（最高接缝）：修订重跑的应跑总数取重跑计划切片（所选链）
# ---------------------------------------------------------------------------

def _open_app(tmp_path: Path, monkeypatch, *, fake: bool = True):
    from minimax_h3_prompt.api.app import create_app
    from minimax_h3_prompt.graph import pipeline

    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    if fake:
        monkeypatch.setenv(ENV, "1")
    else:
        monkeypatch.delenv(ENV, raising=False)
    root = tmp_path / "sessions"
    return create_app(sessions_root=root, runtime_config=RUNTIME), root


def _create_mainstream(client) -> str:
    resp = client.post("/api/v1/sessions", json={
        "mode": "base", "variant": "T2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
        "pipeline": "mainstream",
    })
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def test_setting_revision_rerun_reports_the_selected_chain_slice(
        tmp_path, monkeypatch):
    """新主干会话的设定级重跑：进度分母＝重跑计划切片长度，不是旧链、不是全链。

    走真实 resolve → revise 入口（决议载荷带层次）分两段：前半段把会话推到
    「逐镜词已写」终态时，执行体分工用的是续段按镜重写的另一条路（#407），
    这条 HTTP 全程只钉行为面（检查点裁定能走完、不炸）。切片分母走第二段：
    直接调用 ``_execute_revise`` 的下游真实入口 ``_rerun_stage1``——它就是
    旧链审查门 revise 实际驱动的那条路（``jobs.py`` 的 ``_run_decision``），
    经生产接缝而不是 HTTP 入口，因为新主干的两个检查点待办按 #407 口径只开
    按镜返工、根本不进设定级截断重跑——拿 HTTP 入口验切片是够不着的假守卫
    （2026-12-14 ＃418 变异实测存活：桩路径与检查点路径都绕过这行）。

    事件流是唯一判据：人物设定层的切片应跑总数应当严格小于整条新链，
    且每个进度事件的 node_total 都等于这条切片长度。
    """
    import threading

    from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel
    from minimax_h3_prompt import model_factory

    # 默认桩回复的镜头表丢了动作词（PRE missing_action 阻断，镜头审放行不了）：
    # 借检查点用例同款干净回复（两镜都有动作、逐镜词自包含）过三门——换的是
    # 「谁写稿」，不是执行面；判定与分母仍走真实路径。
    board_clean = (
        "分镜镜头表：\n"
        "[Shot 1] At 00:00.000, a close-up on her face as she walks through the "
        "puddle with a black umbrella.\n"
        "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
    )
    shot_one = (
        "integrated_multimodal_description:\n"
        "[Shot 1] At 00:00.000, a close-up on her face as she walks through the "
        "puddle with a black umbrella.\n\n"
        "overall_soundscape:\n"
        "Rain taps on the pavement.\n\n"
        "non_diegetic_music:\n"
        "Low sustained strings."
    )
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "storyboard": board_clean,
        "per_shot_writer": shot_one,
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    app, root = _open_app(tmp_path, monkeypatch, fake=False)
    with workbench_client(app) as client:
        session_id = _create_mainstream(client)
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        first = _wait_job(client, session_id, started.json()["job_id"])
        assert first["status"] == "succeeded", first

        # 镜头审是新链唯一的检查点待办：放行（approve）走到逐镜词，
        # 再以设定级 revise 触发本票的那条重跑路径。
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        pending = [item for item in detail["action_items"]
                   if item["status"] == "pending"]
        assert pending, "阶段 1 跑完后应当有待裁的检查点待办"
        resolved = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert resolved.status_code == 202, resolved.text
        second = _wait_job(client, session_id, resolved.json()["job_id"])
        assert second["status"] == "succeeded", second

        # 逐镜终审待办再以 revise＋人物设定层处置：这正是本票的执行面。
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        pending = [item for item in detail["action_items"]
                   if item["status"] == "pending"]
        assert pending, "逐镜词写完后应当有终审待办可供 revise"
        revised = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "revise",
                  "revisions": [{"layer": LAYER_CHARACTER,
                                  "text": "第 1 镜：把人物改成短发"}]})
        assert revised.status_code == 202, revised.text
        third = _wait_job(client, session_id, revised.json()["job_id"])
        assert third["status"] == "succeeded", third

        # 第二段：直接驱动设定级截断重跑的真实执行入口（旧链审查门 revise 的
        # 同一条下游），切片分母钉在这里——上段的检查点路径走按镜重写，
        # 不经过 ``_rerun_stage1``，拿它验分母就是够不着的假守卫。
        runner = app.state.job_runner
        directory = root / Path(session_id)
        from minimax_h3_prompt.session_store import load_session

        session = load_session(directory)
        assert session is not None
        job_id = "rerun-slice-418"
        runner.store.record_events(session_id, [
            EventDraft("job.started", {"kind": "advance"}, job_id=job_id)])
        runner._rerun_stage1(
            session_id, job_id, threading.Event(),
            runner._stage1_brief(session),
            dict(session.stage_state), "parallel_designers")

        path = root / Path(session_id) / "events.jsonl"
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        progress = [row for row in rows if row["type"] == "job.progress"]
        slice_total = len(_MAIN_STREAM_STAGE1_CHAIN) - _MAIN_STREAM_STAGE1_CHAIN.index(
            "parallel_designers")
        assert slice_total != len(_STAGE1_CHAIN), (
            "判别失效：重跑切片长度恰好等于旧链长度时分不出钉死常量的写法")
        assert slice_total != len(_MAIN_STREAM_STAGE1_CHAIN), (
            "判别失效：切片与整链等长时分不出「没切」的写法")
        # 只看第二段（重跑执行入口）发出的那批：第一段检查点事件的总数字母碰巧
        # 也是 7（截到 qc_pre)，按「存在等于切片的行」会让第一段的事件替第二段
        # 挡枪——2026-12-14 变异实测第二段被改成 6 仍绿。按 job 尾段收窄：
        # 事件文件尾部连续的那批同属重跑段，节点名从切片起点开始。
        tail = progress[-slice_total * 2:]
        rerun_rows = [row for row in tail
                      if row["payload"].get("node") in (
                          "parallel_designers", "art_director")]
        assert rerun_rows, (
            "重跑执行入口没有发出预期节点事件："
            + repr([row["payload"] for row in progress][-8:]))
        assert all(row["payload"].get("node_total") == slice_total
                   for row in rerun_rows), (
            "重跑切片总数不是所选链切片长度（第二段被钉死旧链时会红）："
            + repr([(row["payload"].get("node"), row["payload"].get("node_total"))
                    for row in rerun_rows]))
