"""FL2VA 检查点单帧定向重出端到端接线（#422）。

判据走工作台最高接缝（照 #407 文件的 fixture/辅助，不另造一套）：
1. 真实模型桩路径：主流 FL2VA 会话停在词终审卡，revise 带「尾帧重出」→ 只跑帧节点
   重出整包、经合并口只换尾帧；首帧文件与逐镜文件逐字节不变、qc_reports 未被改成
   revise（下游未失效）、帧节点请求恰一次、逐镜请求零增。
2. 桩管线路径：同一合并纯函数，盘面断言同形（桩只换「谁写」）。
3. 拒绝面：同一条意见「第 1 镜尾帧重出」→ 422，文案点名两档冲突。
"""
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
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"

_BOARD_CLEAN = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a close-up on her face as she walks through the "
    "puddle with a black umbrella.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)
_SHOT_REPLY = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
    "crossing the rainy street.\n\n"
    "overall_soundscape:\nRain taps on the pavement.\n\n"
    "non_diegetic_music:\nLow sustained strings."
)

# 帧节点合法双帧回复（照 #421/既有帧节点用例的形状：家族行铺在帧上）：
# 首稿与重出稿靠尾帧正文里的唯一标记可辨认，首帧正文两稿不同但合并后应保留首稿。
def _frame_bundle_json(last_marker: str) -> str:
    payload = {
        "prompt_node_id": "187",
        "scene_anchor": "雨夜老城街口，霓虹灯在积水里反光",
        "continuity_constraints": ["人物服装与道具在画面内保持一致"],
        "first": {
            "positive_prompt": "雨夜老城街口，撑黑伞的成年女性站在积水前，中景，冷蓝霓虹侧逆光",
            "composition": "中景，人物居中偏左",
            "lighting": "冷蓝霓虹侧逆光",
        },
        "last": {
            "positive_prompt": (
                f"雨夜老城街口，撑黑伞的女性走远（{last_marker}），"
                "积水倒映霓虹，远景，冷蓝主调"),
            "composition": "远景，人物偏右",
            "lighting": "冷蓝霓虹顶光",
        },
    }
    return json.dumps(payload, ensure_ascii=False)


def _brief_body(**extra) -> dict:
    body = {
        "mode": "base", "variant": "FL2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
        "pipeline": "mainstream",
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


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "storyboard": _BOARD_CLEAN,
        "per_shot_writer": _SHOT_REPLY,
        "frame_prompt_engineer": _frame_bundle_json("尾帧首稿标记"),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    return tmp_path / "sessions", model


def _create(client: TestClient) -> str:
    resp = client.post("/api/v1/sessions", json=_brief_body())
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _advance_to_prompt_review(client: TestClient, session_id: str) -> None:
    """首次 advance 停镜头审 → approve 写词到终审（照 #407 用例的两跳）。"""
    _advance(client, session_id)
    approved = _resolve(client, session_id, "mainstream_shot_review",
                        decision="approve")
    assert approved.status_code == 202, approved.text
    _wait_job(client, session_id, approved.json()["job_id"])


def test_prompt_review_single_frame_redo_replaces_only_last_frame(workbench):
    """真实路径：尾帧重出只换尾帧——首帧/逐镜逐字节不变、QC 未失效、帧请求恰一次。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance_to_prompt_review(client, session_id)

        first_before = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_before = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_before = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        assert "尾帧首稿标记" in last_before
        calls_before = list(model.calls)
        requests_before = len(model.requests)

        # 换上新尾帧回复：帧节点重出整包时尾帧正文带新标记，首帧正文也不同（应被丢弃）。
        new_json = json.loads(_frame_bundle_json("尾帧重出标记"))
        new_json["first"]["positive_prompt"] = (
            "雨夜老城街口，首帧重出稿不应落盘，中景，冷蓝霓虹侧逆光")
        model.replies["frame_prompt_engineer"] = json.dumps(new_json, ensure_ascii=False)

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：把结尾改成她在旧楼门前回望"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

        first_after = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_after = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_after = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]
        disk = Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8")
        frames_log = Path(root, session_id, "frame-rounds.jsonl")
        log_text = frames_log.read_text(encoding="utf-8") if frames_log.exists() else ""

    assert "尾帧重出标记" in last_after
    assert last_after != last_before
    assert first_after == first_before  # 另一帧逐字节不动（合并结构保证）
    assert "首帧重出稿不应落盘" not in first_after
    assert shot_after == shot_before  # 不重写任何逐镜词
    # 下游未失效：qc_reports 原样（没有 revise 行），重挂同一张词终审卡。
    assert '"post"' in disk and kinds == ["mainstream_prompt_review"]
    # 请求面：帧节点恰一次，逐镜写词零增（返工没有发任何逐镜请求）。
    new_calls = model.calls[len(calls_before):]
    assert new_calls.count("frame_prompt_engineer") == 1
    new_requests = model.requests[requests_before:]
    assert not [r for r in new_requests
                if "请为第" in r and "逐镜全量描述提示词" in r]
    # 台账记了一行单帧轮次（合并口落盘）。
    assert "尾帧重出" in log_text


def test_fake_pipeline_single_frame_redo_replaces_only_last_frame(
        workbench, monkeypatch):
    """桩路径同形：尾帧重出经同一合并纯函数，盘面断言同真实路径。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance_to_prompt_review(client, session_id)

        first_before = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_before = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_before = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：结尾停在旧楼门前"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

        first_after = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_after = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_after = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        kinds = [i["kind"] for i in detail["action_items"]
                 if i["status"] == "pending"]

    assert last_after != last_before  # 桩新稿尾帧已换（轮次推进使正文不同）
    assert first_after == first_before  # 合并只换一帧：首帧文件逐字节不变
    assert shot_after == shot_before  # 逐镜原样：单帧不触发返工面
    assert kinds == ["mainstream_prompt_review"]


def test_single_frame_redo_mixed_with_shot_name_is_rejected(workbench):
    """拒绝面：一条意见同时点名第 N 镜与单帧 → 422，文案点名两档冲突。"""
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance_to_prompt_review(client, session_id)
        resp = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame", "text": "第 1 镜尾帧重出：靠一下"}])

    assert resp.status_code == 422, resp.text
    detail_text = resp.json().get("detail") or ""
    assert "同一条意见不能同时点名第N镜与单帧重出" in detail_text


def test_final_segment_promise_after_single_frame_last_redo(workbench):
    """尾帧承诺面回归钉（#422 收口半句，措辞真源在 #421）：单帧重出尾帧之后，末段
    写段请求仍含落点承诺句形态（以段计划文本为准）、且不含尾帧读图描述文本。

    这条走真实盘面：先单帧重出尾帧，再读盘面 ``stage_state`` 的段计划文本现场组装
    末段请求——承诺句出现与否取决于 ``_frame_anchor_note`` 的 ``is_last`` 分支，
    读图文本则取重出后真实落盘形态。照 #421 两条纯函数用例的断言法（落点句在、
    读图描述不在），这里换成「重出之后」这一时点，防止单帧链把承诺面顺手关掉。
    """
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request
    from minimax_h3_prompt.session_store import load_session

    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client)
        _advance_to_prompt_review(client, session_id)
        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：结尾停在旧楼门前回望"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

    session = load_session(Path(root, session_id))
    assert session is not None
    state = dict(session.stage_state)
    # 段计划文本取盘面 state 的 ``segment_plan``（写段入口的同一来源；终审后尚未切段
    # 时该键可能还没落——那时用段计划文本的最小合法形状组装，承诺面本身与计划
    # 内容无关，只看末段分支是否发出。两种取法都必须得出同一句）。
    raw_plans = state.get("segment_plan") or state.get("segment_plans") or []
    if raw_plans:
        plans = [SegmentPlan(**item) for item in raw_plans]
    else:
        plans = [
            SegmentPlan(index=0, start_s=0, end_s=2, shots_in_segment=(1,),
                        summary="撑伞过街", end_hook="走到街口积水边"),
            SegmentPlan(index=1, start_s=2, end_s=4, shots_in_segment=(2,),
                        summary="收伞回望", end_hook="停在旧楼门前回望"),
        ]
        state.setdefault(
            "shot_table",
            "[Shot 1] At 00:00.000，撑伞走过积水。\n\n"
            "[Shot 2] At 00:02.000，收伞抬头回望。")
    request = build_segment_v2_request(plans[-1], plans, state)
    # 读图描述若已进 state（重出可能触发读图回写），其原文不得出现在末段请求里——
    # 尾帧承诺只认段计划文本，读图文本存在与否都不进请求（#421 关闭面原样）。
    for entry in state.get("fl2va_frame_descriptions") or []:
        desc = str((entry or {}).get("description") or "")
        if desc:
            assert desc not in request, "尾帧读图描述又进末段请求了"
    # 落点承诺本体保留：末段仍声明必须落到用户尾帧图，终态以段计划文本为准（#421）。
    assert "本段是最后一段" in request
    assert "必须落到用户提交的尾帧图" in request
    assert "段计划" in request


def test_old_chain_stage1_review_single_frame_redo_replaces_only_first(workbench):
    """旧链端到端（#422 缺口补）：stage1_review revise 带「首帧重出」→ 只换首帧。

    旧链（base FL2VA、非 mainstream）走 ``_rerun_frame_prompts`` 的单帧化分支：
    帧节点重出整包后经同一合并纯函数只换点名一帧。走法与 ``test_api_action_items``
    的 revise 回路同形（建会话 → advance 到闸门 → revise layer=frame），差别只在
    本文件桩多了主流的两个回复键、且变体是 FL2VA。新稿首帧带新标记、尾帧正文
    不同（应被丢弃），断言尾帧文件逐字节不变、帧节点恰一次。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post(
            "/api/v1/sessions",
            json={"mode": "base", "variant": "FL2VA", "duration": 4.0,
                  "style": "写实", "language": "Chinese", "plot": "雨夜旧信"})
        assert resp.status_code == 201, resp.text
        session_id = resp.json()["session_id"]
        _advance(client, session_id)
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        pending = [i for i in detail["action_items"]
                   if i["kind"] == "stage1_review" and i["status"] == "pending"]
        assert len(pending) == 1, detail

        first_before = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_before = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        assert "尾帧首稿标记" in last_before
        calls_before = list(model.calls)

        new_json = json.loads(_frame_bundle_json("尾帧重出稿不应落盘"))
        new_json["first"]["positive_prompt"] = (
            "雨夜老城街口，首帧重出标记，撑黑伞的女性站在积水前，中景")
        model.replies["frame_prompt_engineer"] = json.dumps(
            new_json, ensure_ascii=False)

        revised = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "revise",
                  "revisions": [{"layer": "frame",
                                 "text": "首帧重出：把开场改成她站在旧楼门前"}]})
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])

        first_after = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_after = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text

    assert "首帧重出标记" in first_after
    assert first_after != first_before
    assert last_after == last_before  # 另一帧逐字节不动（旧链单帧化合并口）
    assert "尾帧重出稿不应落盘" not in last_after
    new_calls = model.calls[len(calls_before):]
    assert new_calls.count("frame_prompt_engineer") == 1
