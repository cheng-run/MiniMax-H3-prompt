"""新主干 QC 三门检查点（#407）：停顿、裁定入口与定向返工的工作台闭环。

走既有两条最高接缝（不新增接缝）：
- 记录型桩模型（``workbench_deterministic.DeterministicChatModel``）跑真实阶段 1
  图——分镜回复可换，造型锁定可经美术统筹回复的 ``film-lock`` 块注入；
- 确定性桩管线（``MINIMAX_FAKE_PIPELINE``）跑工作台闭环、断言盘面逐镜文件。

钉的是 AC 三条的真路径：① 三门真实拦截（镜头审 approve 撞 PRE 阻断 422
``qc_blocked``、词终审 approve 撞 POST 阻断同样 422）；② 脸部风险在检查点
待办 ``reason`` 呈现；③ 两处停顿与返工——镜头审 approve 只续写词、挂词终审
卡；词终审 revise 只动被点名镜（第 1 镜逐字节不变、第 2 镜带返工标记、请求
面只多一镜的镜头行）；词终审 approve 落 ``completed``。
"""
# 分档清单按文件二选一维护，两份定向用例留全量统一跑）。
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"

# 干净分镜：两镜都有动作（PRE 不拦）；第 1 镜带 close-up/face 信号（脸部风险列）。
_BOARD_CLEAN = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a close-up on her face as she walks through the "
    "puddle with a black umbrella.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)
# 第 1 镜丢了动作：PRE 阻断项（missing_action）。
_BOARD_NO_ACTION = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)
# 双主体分镜（2026-12-16 真实双人叙事回归面）：第 1 镜表写女子、第 2 镜表写男子。
# 桩逐镜写词两镜回同一份女子词，第 2 镜就与镜头表预期的男子对不上——SEQUENCE
# 报告应有 sequence_drift，且终审卡 reason 必须在点「通过」之前就把它显示出来。
_BOARD_TWO_SUBJECTS = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a close-up on her face as the woman walks through "
    "the puddle with a black umbrella.\n"
    "[Shot 2] At 00:02.000, the man walks along the ferry bank at dawn."
)
# 逐镜词：两镜自包含、带动作、主体一致（POST/SEQUENCE 净）。
_SHOT_ONE = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a close-up on her face as she walks through the "
    "puddle with a black umbrella.\n\n"
    "overall_soundscape:\n"
    "Rain taps on the pavement.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)
_SHOT_TWO = (
    "integrated_multimodal_description:\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up.\n\n"
    "overall_soundscape:\n"
    "Rain fades.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)
_LOCK_CLAUSE = "她穿着米色风衣，手持黑色长柄伞。"


def _brief_body(**extra) -> dict:
    body = {
        "mode": "base", "variant": "T2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    }
    body.update(extra)
    return body


def _wait_job(client: TestClient, session_id: str, job_id: str,
              timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _resolve(client: TestClient, session_id: str, kind: str, **payload):
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    pending = [i for i in detail["action_items"]
               if i["kind"] == kind and i["status"] == "pending"]
    assert len(pending) == 1, detail
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{pending[0]['item_id']}/resolve",
        json=payload)


def _advance(client: TestClient, session_id: str) -> dict:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending_reasons(detail: dict, kind: str) -> list[str]:
    return [i.get("reason") or "" for i in detail["action_items"]
            if i["kind"] == kind and i["status"] == "pending"]


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "storyboard": _BOARD_CLEAN,
        "per_shot_writer": _SHOT_ONE,
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    return tmp_path / "sessions", model


def _create(client: TestClient) -> str:
    resp = client.post("/api/v1/sessions", json=_brief_body())
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


# ---------------------------------------------------------------------------
# 停点与风险列呈现（AC1/AC2 的第一跳）
# ---------------------------------------------------------------------------

def test_first_advance_stops_at_shot_review_with_face_risk_presented(workbench):
    """首次 advance 停在镜头审：无逐镜产物、PRE 报告在、reason 呈现脸部风险。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        detail = _advance(client, session_id)

        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]
        names = {item["name"] for item in detail["artifacts"]}
        state = Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8")

    assert kinds == ["mainstream_shot_review"]
    # 停顿时逐镜词绝不能先发生：产物面与状态面都没有。
    assert not any(name.startswith("shots/") for name in names)
    assert "per_shot_prompts" not in state
    assert "qc_reports" in state and '"pre"' in state
    # 请求面：停点之前不得有逐镜写词请求。
    assert not [r for r in model.requests
                if "请为第" in r and "逐镜全量描述提示词" in r]
    # 风险列呈现：reason 里点名第 1 镜脸部风险、第 2 镜无（ADR 0045 只标不拦）。
    reason = _pending_reasons(detail, "mainstream_shot_review")[0]
    assert "第 1 镜：脸部风险" in reason
    assert "第 2 镜：无脸部风险" in reason


def test_shot_review_approve_with_pre_blocking_is_rejected(workbench):
    """阻断项不论分数：PRE 有阻断时镜头审 approve 被 422 拦下并逐条点名。"""
    root, model = workbench
    model.replies["storyboard"] = _BOARD_NO_ACTION
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        resp = _resolve(client, session_id, "mainstream_shot_review",
                        decision="approve")

    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "qc_blocked"
    assert "第 1 镜" in body["detail"] and "missing_action" in body["detail"]


# ---------------------------------------------------------------------------
# 终审拦截与定向返工（AC1/AC3）
# ---------------------------------------------------------------------------

def test_prompt_review_approve_with_post_blocking_is_rejected(workbench):
    """逐镜词撞渲染文字阻断：词终审 approve 同样 422，不论语义自评分数。"""
    root, model = workbench
    model.replies["per_shot_writer"] = _SHOT_TWO + "\n画面里出现清晰可读的店招文字。"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        resp = _resolve(client, session_id, "mainstream_prompt_review",
                        decision="approve")

    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "qc_blocked"
    assert "rendered_text" in body["detail"]


def test_prompt_review_reason_shows_sequence_gate_before_approve(workbench):
    """终审卡点「通过」之前就要看见 SEQUENCE 门的阻断项（2026-12-16 实跑）。

    真实验收里 POST 报告在卡上、SEQUENCE 报告算了却没进 reason；用户点
    「通过，交付」才从 422 文案里第一次看到 sequence_drift。reason 必须把
    两门报告都呈现——先看见再裁定，而不是裁定撞墙才知道。
    """
    root, model = workbench
    model.replies["storyboard"] = _BOARD_TWO_SUBJECTS
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    reason = _pending_reasons(detail, "mainstream_prompt_review")[0]
    assert "QC POST" in reason
    assert "QC SEQUENCE" in reason
    assert "sequence_drift" in reason


def test_prompt_review_approve_recomputes_stale_qc_report(workbench):
    """旧会话盘面上的过期 QC 误报不再拦人：批准时按当前词面重算两门。

    2026-12-16 真实会话在旧规则下落盘了 wrong_final_state / sequence_drift
    误报；代码修好后，会话文件里的 qc_reports 仍是旧快照。若批准时只读旧
    报告，这份已修好的会话永远过不去。这里把盘面报告改回旧误报，批准必须
    重算并放行（不被历史快照拦死）。
    """
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        state_path = Path(root, session_id, SESSION_FILENAME)
        data = json.loads(state_path.read_text(encoding="utf-8"))
        reports = data["stage_state"]["qc_reports"]
        reports["post"]["issues"] = [{
            "code": "wrong_final_state", "shot": 2,
            "message": "旧终态词表误报", "blocking": True}]
        reports["post"]["blocked"] = True
        reports["sequence"]["issues"] = [{
            "code": "sequence_drift", "shot": 2,
            "message": "旧相邻性别词误报", "blocking": False}]
        reports["sequence"]["blocked"] = True
        state_path.write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")

        resp = _resolve(client, session_id, "mainstream_prompt_review",
                        decision="approve")
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        done = client.get(f"/api/v1/sessions/{session_id}").json()

    assert done["status"] == "completed"


def test_shot_review_approve_recomputes_stale_pre_qc_report(workbench):
    """镜头审批准也按当前镜头表现算 PRE（2026-12-19 实跑复发后补）。

    动作判据重做前落盘的旧会话，qc_reports.pre 里留着旧规则报的
    missing_action；若镜头审 approve 只读旧快照，代码修好后这份会话仍被
    过期误报拦死。这里把盘面 PRE 改回旧误报，批准必须重算并放行。
    """
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        state_path = Path(root, session_id, SESSION_FILENAME)
        data = json.loads(state_path.read_text(encoding="utf-8"))
        reports = data["stage_state"]["qc_reports"]
        reports["pre"]["issues"] = [{
            "code": "missing_action", "shot": 1,
            "message": "旧动作词表误报", "blocking": True}]
        reports["pre"]["blocked"] = True
        state_path.write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")

        resp = _resolve(client, session_id, "mainstream_shot_review",
                        decision="approve")
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    kinds = [i["kind"] for i in detail["action_items"]
             if i["status"] == "pending"]
    assert kinds == ["mainstream_prompt_review"]


def test_prompt_revise_rewrites_only_the_named_shot(workbench):
    """返工只动被点名镜：意见点名第 2 镜；第 1 镜逐字节不变，第 2 镜按意见重掷。

    证据三层（缺一层都是「看起来只动了一镜」）：产物字节级对比、请求面只有
    一次第 2 镜的写词请求（且带返工意见）、最终 approve 落 completed。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        before_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        requests_before = len(model.requests)

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "第 2 镜：伞收得慢一点，抬头看灯的动作再停留半秒"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        after_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        # 返工后重新挂同一张词终审卡（返工过一轮、终审还没完）。
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]
        rewrite_requests = [
            r for r in model.requests[requests_before:]
            if "请为第" in r and "逐镜全量描述提示词" in r]
        final = _resolve(client, session_id, "mainstream_prompt_review",
                         decision="approve")
        assert final.status_code == 202, final.text
        _wait_job(client, session_id, final.json()["job_id"])
        done = client.get(f"/api/v1/sessions/{session_id}").json()

    assert before_one == after_one  # 第 1 镜一字未动
    assert len(rewrite_requests) == 1  # 只多了一次写词请求，且只为第 2 镜
    assert "请为第 2 镜" in rewrite_requests[0]
    assert "返工意见" in rewrite_requests[0] and "伞收得慢一点" in rewrite_requests[0]
    assert kinds == ["mainstream_prompt_review"]
    assert done["status"] == "completed"


def test_prompt_revise_semantic_self_eval_sees_rewritten_prompt(
        workbench, monkeypatch):
    """返工后的语义自评必须读新词（#455）：graph_state 是改词前的快照，
    不刷新就会按旧词重报同一阻断，被点名镜改了也过不了终审。"""
    from minimax_h3_prompt.graph import nodes as nodes_module

    root, model = workbench
    seen: list[dict[int, str]] = []

    def _spy(_agents, state):
        seen.append({int(row["number"]): str(row.get("prompt") or "")
                     for row in (state.get("per_shot_prompts") or [])
                     if isinstance(row, dict) and row.get("number")})
        return {}, ()

    monkeypatch.setattr(nodes_module, "_qc_semantic_scores", _spy)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        model.replies["per_shot_writer"] = _SHOT_TWO
        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "第 2 镜：收伞后抬头看灯停留半秒"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
    assert seen, "返工后应调用一次语义自评"
    assert "lowers the umbrella" in seen[-1][2], (
        "语义自评读到的第 2 镜仍是返工前旧词：graph_state 未刷新")


def test_lock_clause_rewrite_is_identity_break_at_prompt_gate(workbench, monkeypatch):
    """身份破裂→终审 422 的入口映射（判定层细节在 test_qc_gates_407 直钉）。

    #408 后真实写词经 ``apply_film_lock`` 确定性注入，正常正文逐字带锁句——
    身份破裂只可能出现在注入之外的正文里。用桩管线驱动（桩正文不走注入）：
    stage1_state 的 POST 按会话文件里的 film_lock appearance 取锁句，往文件
    里放一份带锁句的卡，两镜正文都没有它，终审 approve 必被
    identity_break 422 拦下。注入本身的逐字由 #408 用例钉，这里不重复。

    #455 后复算入口会对存量逐镜词重走 ``apply_film_lock``，正常三节头会被补齐
    锁句而不该再拦；这里把描述节头改成非官方行，造出组装器无法定位注入点的
    真不可自愈缺口，专门钉「仍有阻断项时终审门确实返回 422 qc_blocked」。
    """
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        state_path = Path(root, session_id, SESSION_FILENAME)
        disk = state_path.read_text(encoding="utf-8")
        assert _LOCK_CLAUSE not in disk
        card_json = (
            '{"appearance": ["' + _LOCK_CLAUSE + '"], "defects": [],'
            ' "exclusions": [], "music_intent": ""}'
        )
        needle = '"stage_state": {'
        assert disk.count(needle) >= 1
        disk = disk.replace(needle, '"stage_state": {"film_lock": ' + card_json + ", ", 1)
        state_path.write_text(disk, encoding="utf-8")
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        after = json.loads(state_path.read_text(encoding="utf-8"))
        for row in after["stage_state"]["per_shot_prompts"]:
            row["prompt"] = row["prompt"].replace(
                "integrated_multimodal_description:", "visual description:")
        state_path.write_text(
            json.dumps(after, ensure_ascii=False), encoding="utf-8")
        resp = _resolve(client, session_id, "mainstream_prompt_review",
                        decision="approve")

    assert resp.status_code == 422, resp.text
    assert "identity_break" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# 桩管线同形（最高接缝的另一半）
# ---------------------------------------------------------------------------

def test_fake_pipeline_stops_then_rewrites_only_named_shot(workbench, monkeypatch):
    """桩路径同形可达：首次 advance 停在镜头审；approve 后两镜落盘；revise
    点名第 2 镜时第 1 镜文件逐字节不变、第 2 镜带返工标记。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        detail = _advance(client, session_id)
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]
        names_at_stop = {item["name"] for item in detail["artifacts"]}

        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        names_after = {item["name"] for item in client.get(
            f"/api/v1/sessions/{session_id}").json()["artifacts"]}
        before_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        before_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜：伞收慢一点"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        after_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        after_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text

    assert kinds == ["mainstream_shot_review"]
    assert not any(name.startswith("shots/") for name in names_at_stop)
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names_after
    assert before_one == after_one
    assert after_two != before_two and "伞收慢一点" in after_two


# ---------------------------------------------------------------------------
# #420 单段重跑两档：带意见改词（本段换词）与原词重掷（无意见重写），
# 下游失效半径（本段之后全部段回待写词状态、词文本不级联改动）。
# ---------------------------------------------------------------------------

def test_single_segment_rerun_with_feedback_invalidates_downstream_only(
        workbench, monkeypatch):
    """带意见改词：点名第 1 镜——第 1 镜按意见重写、第 2 镜词文本逐字不变，
    第 2 镜的 POST 结论回到待写词（revise）。半径若扩到删词文本或漏回状态，
    两面断言缺一即红（#420 失效半径验收面）。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        before_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame", "text": "第 1 镜：开场先给空镜再切入人物"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        after_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        after_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        state_path = Path(root, session_id, SESSION_FILENAME)
        disk = state_path.read_text(encoding="utf-8")

    assert "开场先给空镜" in after_one  # 带意见档：本段词面真换
    assert after_two == before_two  # 半径外文本零改动（不得级联改他段词）
    # 下游段结论回到待写词状态（盘面 POST 报告行 verdict=revise）
    assert '"number": 2' in disk and '"verdict": "revise"' in disk
    kinds = [i["kind"] for i in detail["action_items"] if i["status"] == "pending"]
    assert kinds == ["mainstream_prompt_review"]


def test_single_segment_rerun_without_feedback_redraws_only_named(
        workbench, monkeypatch):
    """原词重掷档：revise 只点名第 2 镜、不带任何改词意见——意见为空不等于
    整表重写，只重掷被点名镜（#420 两档分界：带意见改词 vs 原词重掷同走
    定向口，区别只在意见文本是否进请求）。

    点名口径沿用既有 #407（意见文本里的「第 N 镜」认领段号，不新造 shots
    字段）：文本只点名、无具体意见时桩标记为「按意见重掷」字样。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        before_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        after_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        after_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text

    assert after_one == before_one
    # 无具体意见时桩只落「返工：」点名标记（不带改词正文）——带意见档的
    # 「开场先给空镜」在此不存在，两档以意见文本是否进词面分界。
    assert "（返工：第 2 镜）" in after_two


# ---------------------------------------------------------------------------
# 镜头表审普通 revise（#450）：只改 shot-table.md、重算 PRE 门、仍挂镜头表审；
# 逐镜词与终审卡不得提前出现，逐镜写词仍等 approve 后发生。
# ---------------------------------------------------------------------------

def test_shot_review_revise_rewrites_shot_table_only_and_stays(workbench):
    """普通 revise 改镜头表而不是提前写逐镜词：只改被点名镜，仍挂镜头表审。

    证据三层（与逐镜词定向返工 #394 同一条纪律）：盘面 shot-table.md 第 2 镜
    真变、第 1 镜逐字不变；无 shots/shot-NN.md、无终审卡、状态里没有
    per_shot_prompts；请求面只多一次镜头表请求（storyboard），没有逐镜写词
    请求；approve 之后才写逐镜词，且逐镜请求读得到修订后的第 2 镜行。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        before_table = client.get(
            f"/api/v1/artifacts/{session_id}/shot-table.md/content").text
        before_item = next(
            i["item_id"] for i in client.get(
                f"/api/v1/sessions/{session_id}").json()["action_items"]
            if i["kind"] == "mainstream_shot_review"
            and i["status"] == "pending")
        # 新稿只改第 2 镜的正文（带动作词，PRE 不拦）；第 1 镜原样保留。
        model.replies["storyboard"] = (
            "分镜镜头表：\n"
            "[Shot 1] At 00:00.000, a close-up on her face as she walks through "
            "the puddle with a black umbrella.\n"
            "[Shot 2] At 00:02.000, a close-up as she slowly lifts her head and "
            "looks up at the light."
        )
        calls_before = len(model.calls)
        requests_before = len(model.requests)

        revised = _resolve(
            client, session_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame",
                        "text": "第 2 镜：推近一点，抬头看灯的动作再停留半秒"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        after_table = client.get(
            f"/api/v1/artifacts/{session_id}/shot-table.md/content").text
        names = {item["name"] for item in detail["artifacts"]}
        disk = json.loads(
            Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8"))
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]
        new_item = next(
            i["item_id"] for i in detail["action_items"]
            if i["kind"] == "mainstream_shot_review"
            and i["status"] == "pending")
        new_calls = model.calls[calls_before:]
        new_requests = model.requests[requests_before:]

        # 通过后才逐镜写词：此后每个逐镜请求都读得到修订后的镜头表行。
        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        detail_prompt = client.get(f"/api/v1/sessions/{session_id}").json()
        prompt_kinds = [i["kind"] for i in detail_prompt["action_items"]
                        if i["status"] == "pending"]
        request_after = model.requests[requests_before + len(new_requests):]

    assert before_table != after_table
    assert "slowly lifts her head" in after_table
    assert before_table.splitlines()[0] == after_table.splitlines()[0]
    assert (
        "[Shot 1] At 00:00.000, a close-up on her face as she walks through "
        "the puddle with a black umbrella." in after_table)
    assert kinds == ["mainstream_shot_review"]
    assert new_item != before_item  # 原地重写镜头表后重挂一张新待办
    assert not any(name.startswith("shots/") for name in names)
    assert "per_shot_prompts" not in disk["stage_state"]
    # 复算的 PRE 报告在；POST/SEQUENCE 尚未发生。
    assert "pre" in disk["stage_state"]["qc_reports"]
    assert "post" not in disk["stage_state"]["qc_reports"]
    assert "storyboard" in new_calls and "per_shot_writer" not in new_calls
    assert not [r for r in new_requests
                if "逐镜全量描述提示词" in r]
    # approve 后才写逐镜词、挂终审卡；逐镜写词请求用的是修订后的第 2 镜行。
    assert prompt_kinds == ["mainstream_prompt_review"]
    assert "shots/shot-01.md" in {
        item["name"] for item in detail_prompt["artifacts"]}
    assert [r for r in request_after
            if "slowly lifts her head" in r and "逐镜全量描述提示词" in r]


def test_shot_review_revise_recomputes_pre_qc_and_blocks_approve(workbench):
    """重算 PRE 门：修订把第 2 镜改成无动作词的静态描述 → 新卡 reason 点名
    missing_action，立刻 approve 被 422 qc_blocked 拦下。

    只改的若是旧报告（不复算），PRE 仍会是首轮「通过」的旧结论，approve
    会被放行——这条直接钉住「重算」这一半。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        model.replies["storyboard"] = (
            "分镜镜头表：\n"
            "[Shot 1] At 00:00.000, a close-up on her face as she walks through "
            "the puddle with a black umbrella.\n"
            "[Shot 2] At 00:02.000, a medium shot of the woman under a black "
            "umbrella."
        )
        revised = _resolve(
            client, session_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜：改成静态肖像"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        reason = _pending_reasons(detail, "mainstream_shot_review")[0]
        blocked = _resolve(client, session_id, "mainstream_shot_review",
                           decision="approve")

        assert "missing_action" in reason
        assert "第 2 镜" in reason
        assert blocked.status_code == 422, blocked.text
        assert blocked.json()["code"] == "qc_blocked"


def test_fake_shot_review_revise_rewrites_shot_table_and_stays(
        workbench, monkeypatch):
    """桩路径同形：镜头表审普通 revise 只改 shot-table.md（点名镜带返工标记、
    其余镜不变）、仍挂镜头表审；approve 后修订结果不被原稿覆盖。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance(client, session_id)
        before_table = client.get(
            f"/api/v1/artifacts/{session_id}/shot-table.md/content").text
        revised = _resolve(
            client, session_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜：把收伞改成回头"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        after_table = client.get(
            f"/api/v1/artifacts/{session_id}/shot-table.md/content").text
        names = {item["name"] for item in detail["artifacts"]}
        disk = json.loads(
            Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8"))
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]

        approved = _resolve(client, session_id, "mainstream_shot_review",
                            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        detail_prompt = client.get(f"/api/v1/sessions/{session_id}").json()
        table_after_approve = client.get(
            f"/api/v1/artifacts/{session_id}/shot-table.md/content").text

    before_shot1 = next(
        line for line in before_table.splitlines() if line.startswith("[Shot 1]"))
    assert before_table != after_table
    assert before_shot1 in after_table
    assert "（返工：第 2 镜：把收伞改成回头）" in after_table
    assert kinds == ["mainstream_shot_review"]
    assert not any(name.startswith("shots/") for name in names)
    assert "per_shot_prompts" not in disk["stage_state"]
    assert "pre" in disk["stage_state"]["qc_reports"]
    assert any(i["kind"] == "mainstream_prompt_review"
               and i["status"] == "pending"
               for i in detail_prompt["action_items"])
    # approve 后修订后的镜头表必须原样留在盘上与状态里，不得被桩重算覆盖回原稿。
    assert table_after_approve == after_table
