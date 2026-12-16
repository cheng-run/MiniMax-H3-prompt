"""D6（#246/#270）：长片段循环的对外面——第三个人工待办与语义提示。

钉住四件事：
1. 规划完自动写第 1 段 → 挂出唯一的 ``segment_video`` 待办（载荷带段号），会话 await。
2. resolve 只收 ``video_asset_id``；错配/外会话素材/非 mp4/技术档不合格一律 422
   ``segment_video_invalid``，会话仍可重传。
3. 语义检查**只提示、不阻断**（#270 / ADR 0039）：有差异或读图不可用时段照样 ``passed``
   并带 ``semantic_warning``，照常写下一段，不重建待办、不发新的段待办事件。
4. 剥尾帧失败是系统故障：落 ``failed``，重试重跑同一次校验、**不要求重交素材**。

模型桩走 ``workbench_deterministic``；写段与语义判据分别打桩在 ``segment_prompts`` 与
``segment_validation`` 同一函数上（不另开一条路）。

#435 翻面（本棒 #438 分类修复，D 类停手后按协调裁定改判）：base 长片的机械拆段
段循环已于 #408/#410 停用——``is_mainstream_brief`` 收口后 base 全走主干逐镜词、
``_needs_segment_loop`` 对 base 恒假，两卡批完直接 ``completed``、永不到
``segment_video`` 停点（探针实测：两卡后零段行、零写段调用）。
本文件九条全部翻为墓碑面：「两卡批完 completed + 零段行 + 零段待办 +
``segments/`` 不落盘」，强度不放宽（每条钉终点与缺席面，防机械拆段悄悄复活）。
段循环执行面本体在 ref 路仍活（``test_api_segment_ref_loop.py`` 16 条全绿，
其推进件已落 #435 旧单卡口径——ref 仍挂 ``stage1_review`` 不受两卡影响），
故纯函数面（语义合成/尾帧失败/载荷闸门）不在此重钉。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory, segment_planner, segment_prompts
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.segment_planner import SegmentPlan
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

PLANS = (
    SegmentPlan(index=0, start_s=0, end_s=6, shots_in_segment=(1,),
                summary="开场", end_hook="人物停在门口"),
    SegmentPlan(index=1, start_s=6, end_s=12, shots_in_segment=(2,),
                summary="收束", end_hook="灯亮起"),
)


def _brief_body(duration: float = 12.0, variant: str = "T2VA",
                plot: str = "雨夜旧信") -> dict:
    return {
        "mode": "base", "variant": variant, "duration": duration,
        "style": "写实", "language": "Chinese", "plot": plot,
    }


def _wait_job(client, session_id: str, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _wait_until(client, session_id: str, predicate, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _pending_segment_todos(detail: dict) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"]


def _upload(client, session_id: str, path: Path, media: str = "video/mp4") -> str:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (path.name, path.read_bytes(), media)})
    assert resp.status_code == 201, resp.text
    return resp.json()["asset_id"]


def _resolve(client, session_id: str, item_id: str, body: dict):
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve", json=body)


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _segment_todo_events(events: list[dict], number: int) -> list[dict]:
    """某一 (segment_video, 段号) 的 ``action_item.created`` 事件列表。"""
    return [event for event in events
            if event["type"] == "action_item.created"
            and event["payload"].get("kind") == "segment_video"
            and event["payload"].get("segment_index") == number]


@pytest.fixture
def loop_app(tmp_path, monkeypatch):
    """临时会话根 + 确定性模型；规划/写段打桩到返回固定段表与固定段正文。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    captured: dict[int, dict] = {}

    monkeypatch.setattr(segment_planner, "plan_segments", lambda *a, **k: list(PLANS))

    def fake_write(plan, all_plans, state, llm):
        # 用**真实**请求装配器产出请求，证明尾帧锚真的进了写段请求（不靠人工看）。
        captured[plan.index] = {
            "request": segment_prompts.build_segment_v2_request(plan, all_plans, state),
            "state": dict(state),
        }
        return f"[Shot 1] At 00:00.000, segment {plan.index + 1} stub prompt.\n"

    monkeypatch.setattr(segment_prompts, "write_segment_v2", fake_write)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root, captured


def _wait_idle(client, session_id: str, timeout: float = 30.0) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。

    两卡序下决议起 ``mainstream_continue`` job 异步挂下一卡——不等停稳
    取卡会抢空（与已落的 director_segments ``_approve_stage1_gates`` 同纪律）。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"会话没有在 {timeout}s 内停下：{session_id}")


def _approve_first_gate(client, session_id: str) -> dict:
    """#435 翻面共用推进件：逐张批统一两卡，直到段待办出现或四轮耗尽。

    ``stage1_review`` 一卡已删，闸门是镜头审＋词终审两张卡；旧「批第一张
    pending 即到段待办」在单卡口径下成立，两卡口径下只批第一张会永远等不到
    段待办（本文件搬迁前实测栈面即 ``_wait_until`` 30s 超时）。
    形态与 director_segments 文件 ``_approve_stage1_gates`` 同口径。

    #435 后段（本文件改判后）：base 两卡批完直接 ``completed``、没有段待办停点——
    本推进件走到「无 pending 且无段待办」即返回终点详情，四轮判据保留只为
    防「两卡序被改短/拉长」时当场点名（耗尽抛错带盘面待办全表）。
    """
    for _gate_round in range(4):
        detail = _wait_idle(client, session_id)
        if _pending_segment_todos(detail):
            return detail
        gate = next(
            (kind for kind in ("mainstream_shot_review", "mainstream_prompt_review")
             if any(item["kind"] == kind and item["status"] == "pending"
                    for item in detail["action_items"])),
            None)
        if gate is None:
            # #435 后段终点：两卡已 resolved、零 pending——base 不进段循环
            # 直接 completed（见文件头编注），推进件在此返回终点详情。
            if detail["status"] == "completed":
                return detail
            raise AssertionError(detail["action_items"])
        gate_item = next(
            item for item in detail["action_items"]
            if item["kind"] == gate and item["status"] == "pending")
        approved = _resolve(
            client, session_id, gate_item["item_id"], {"decision": "approve"})
        assert approved.status_code == 202, approved.text
        _wait_idle(client, session_id)
    raise AssertionError(
        f"统一链两卡四轮还没到 segment_video："
        f"{client.get(f'/api/v1/sessions/{session_id}').json()['action_items']}")


def _to_first_segment_todo(client, session_id: str) -> dict:
    """跑完阶段 1 → 两卡批完 → 终点详情（#435 后 base 无段停点，见文件头编注）。

    #435 翻面：审查卡由旧单卡 ``stage1_review`` 改统一两卡（镜头审＋词终审）——
    只批第一张 pending 不再是终点，改走 ``_approve_first_gate`` 逐张批到停稳；
    返回终点详情供墓碑断言取数（旧「停在第一段待办」在 base 已不可达）。
    """
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return _approve_first_gate(client, session_id)


# ---------------------------------------------------------------------------
# 墓碑面（#435 翻面）：base 长片两卡批完 completed、零段行、零段待办
# ---------------------------------------------------------------------------

def _assert_base_mechanical_segments_retired(root: Path, session_id: str, final: dict,
                                               captured: dict) -> None:
    """墓碑面共用断言（#435）：base 长片不进机械拆段循环。

    三面同钉：终点 ``completed``、快照零段行且零 ``segment_video`` 待办、
    写段桩零调用且 ``segments/`` 目录不落盘——任一面被悄悄复活即红。
    """
    assert final["status"] == "completed", final
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not (final.get("segments") or [])
    assert not _pending_segment_todos(final)
    assert not captured, "base 长片写段桩被调用了——机械拆段悄悄复活（#435 面）"
    assert not (root / Path(session_id) / "segments").exists()


def test_segment_todo_event_carries_the_segment_number(loop_app):
    """#435 翻面（墓碑）：段待办事件随 base 机械拆段停用退役。

    原断言钉「首挂段待办事件带段号」——base 两卡批完直接 completed、无
    段待办事件。改钉：事件流无 ``segment_video`` 的 ``created``、
    两卡决议事件在册、终点 completed（事件闭合面由既有守卫覆盖，不在此重钉）。
    """
    app, _model, root, captured = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)
    created = [event for event in _events(root, session_id)
               if event["type"] == "action_item.created"]
    assert created
    assert all(event["payload"].get("kind") != "segment_video"
               for event in created)
    resolved = [event for event in _events(root, session_id)
                if event["type"] == "action_item.resolved"]
    assert len(resolved) == 2


def test_pass_records_segment_and_writes_next_with_tail_anchor(
        loop_app):
    """#435 翻面（墓碑）：base 段 passed/尾帧锚写下一段面退役——无段 passed、
    写段桩零调用、``bridge_frame_descriptions`` 不落键（防锚链悄悄复活被误当
    现行口径）。尾帧锚写入面本身也随 base 段循环停用退役：``_finish_segment_validation``
    只在 description 非空时写锚，而唯一仍走该收尾的 ref 路 ``_validate_ref_segment``
    恒返空 description（``test_api_segment_ref_loop.py`` 的
    ``test_ref_segment_validation_skips_bridge_frame_and_vision`` 钉「不落键」）。
    """
    app, _model, root, captured = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)
    state_path = root / Path(session_id) / "session-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "bridge_frame_descriptions" not in state.get("stage_state", {})


def test_semantic_difference_passes_with_warning_and_writes_next(
        loop_app):
    """#435 翻面（墓碑）：语义差异提示面随 base 段循环退役——无段行、零写段
    调用、终点 completed。语义合成纯函数（``semantic_warning`` 文案三形态）
    在 ``test_segment_validation.py`` 钉住，不在此重走 HTTP 闭环。
    """
    app, _model, root, captured = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


def test_semantic_unavailable_passes_with_incomplete_notice(
        loop_app):
    """#435 翻面（墓碑）：读图不可用提示面随 base 段循环退役（同上条口径）。"""
    app, _model, root, captured = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


def test_tailframe_failure_marks_failed_and_retry_needs_no_resubmit(
        loop_app):
    """#435 翻面（墓碑）：剥尾帧失败落 failed 面随 base 段循环退役——
    base 长片两卡批完 completed，剥帧错误无从发生（零写段调用、零段行）。
    段校验失败/重试纯函数面不在此重钉。
    """
    app, _model, root, captured = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


# ---------------------------------------------------------------------------
# 载荷闸门退役面：无段待办即无可错配端点（#435 翻面）
# ---------------------------------------------------------------------------

def test_segment_video_rejects_other_payload_kinds(loop_app):
    """#435 翻面（墓碑）：错配载荷 422 面随段待办退役——没有段待办就没有
    可错配的端点。改钉「两卡终点 completed、零段待办」：载荷闸门纯函数面
    （``SegmentVideoInvalid`` 文案族）在段校验层另有守卫，不在此重钉。
    """
    app, _model, root, captured = loop_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


def test_segment_video_rejects_foreign_asset(loop_app):
    """#435 翻面（墓碑）：外会话素材拒绝面随段待办退役（同上条口径）。"""
    app, _model, root, captured = loop_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)
        # 外会话仍可建、素材仍可传（隔离面未变），只是本会话不再收段视频。
        other_id = client.post(
            "/api/v1/sessions", json=_brief_body(plot="另一个主题")).json()["session_id"]
        assert other_id != session_id

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


def test_segment_video_rejects_non_mp4(loop_app):
    """#435 翻面（墓碑）：非 mp4 拒绝面随段待办退役（同上条口径）。"""
    app, _model, root, captured = loop_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)


def test_segment_video_rejects_wrong_tier(loop_app):
    """#435 翻面（墓碑）：技术档拒绝面随段待办退役（同上条口径）。
    段时长错配纯函数面在 ``check_segment_video`` 层另有守卫，不在此重钉。
    """
    app, _model, root, captured = loop_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, captured)
