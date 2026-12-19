"""单帧定向重出反馈进帧节点回归（#454，真实 base FL2VA 现场触发语句）。

现场（output/verify-workbench/20261219-base-fl2va/evidence）：
- 终审卡 revise 提交「首帧重出：把起幅改成清晨竹林石阶的远景，一只橘猫伏卧在石阶左侧等待晨光，
  薄雾更浓，整体色温更冷。」后，首帧提示词与上一轮 sha256 逐字节相同；
- 根因：``_execute_mainstream_continue`` 的 ``frame_redo`` 分支只把修订基线注入 ``updated_ms``，
  没把本轮 ``revisions`` 写进送给帧节点的 state；帧节点靠
  ``render_revision_block(pending_revisions(state))`` 取「用户修订」块——请求里根本没有用户的
  修改意见，模型只能照着基线重掷。
- 同时 ``_decide`` 对主流检查点有意不写整片 ``user_revisions`` 清单（#407：定向意见不得污染
  后续无关唤醒/段写段），所以 ``frame-rounds.jsonl`` 那轮 ``active_revisions`` 也记成了 ``[]``。

判据（走真 LangGraph / 真落盘 / 模型桩接在 model_factory 缝上）：
1. 帧节点出站请求必须逐字带本轮真实触发语句（修复前红）。
2. 硬要求：单帧重出只换点名那一帧——另一帧与逐镜词逐字节不动，逐镜写词零调用。
3. 定向台账 ``frame-rounds.jsonl`` 该轮 ``feedback_this_round`` 与 ``active_revisions`` 都记下本轮意见。
4. 意见只喂本轮节点、不落进持久化 ``stage_state["user_revisions"]``（#407 排除口径不破坏）。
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
    common_sense_qa=False, max_qa_iterations=0)

# 逐字取自真实现场 review-mainstream_prompt_review-revise-fac44328-r3.json / 决议事件 70。
TRIGGER_TEXT = (
    "首帧重出：把起幅改成清晨竹林石阶的远景，一只橘猫伏卧在石阶左侧等待晨光，"
    "薄雾更浓，整体色温更冷。")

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


def _frame_bundle_json(first_marker: str, last_marker: str) -> str:
    payload = {
        "prompt_node_id": "187",
        "scene_anchor": "雨夜老城街口，霓虹灯在积水里反光",
        "continuity_constraints": ["人物服装与道具在画面内保持一致"],
        "first": {
            "positive_prompt": (
                f"雨夜老城街口，撑黑伞的成年女性站在积水前（{first_marker}），"
                "中景，冷蓝霓虹侧逆光"),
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


def _brief_body() -> dict:
    return {
        "mode": "base", "variant": "FL2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    }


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


def _advance_to_prompt_review(client: TestClient, session_id: str) -> None:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    approved = _resolve(client, session_id, "mainstream_shot_review",
                        decision="approve")
    assert approved.status_code == 202, approved.text
    _wait_job(client, session_id, approved.json()["job_id"])


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "storyboard": _BOARD_CLEAN,
        "per_shot_writer": _SHOT_REPLY,
        "frame_prompt_engineer": _frame_bundle_json("首帧首稿标记", "尾帧首稿标记"),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    return tmp_path / "sessions", model


def test_first_frame_redo_feedback_reaches_frame_node_request(workbench):
    """真实触发语句必须进帧节点请求；只换首帧、台账记本轮、整片清单不落盘。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post("/api/v1/sessions", json=_brief_body())
        assert resp.status_code == 201, resp.text
        session_id = resp.json()["session_id"]
        _advance_to_prompt_review(client, session_id)

        first_before = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_before = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_before = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        assert "首帧首稿标记" in first_before
        calls_before = list(model.calls)
        requests_before = len(model.requests)

        new_json = json.loads(_frame_bundle_json("首帧重出标记", "尾帧重出稿不应落盘"))
        new_json["last"]["positive_prompt"] = (
            "雨夜老城街口，尾帧重出稿不应落盘，撑黑伞的女性走远，积水倒映霓虹")
        model.replies["frame_prompt_engineer"] = json.dumps(
            new_json, ensure_ascii=False)

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame", "text": TRIGGER_TEXT}])
        assert revised.status_code == 202, revised.text
        job = _wait_job(client, session_id, revised.json()["job_id"])
        assert job["status"] == "succeeded", job

        first_after = client.get(
            f"/api/v1/artifacts/{session_id}/first-frame-prompt.md/content").text
        last_after = client.get(
            f"/api/v1/artifacts/{session_id}/last-frame-prompt.md/content").text
        shot_after = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        disk = json.loads(
            Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8"))
        frames_log = Path(root, session_id, "frame-rounds.jsonl")
        log_text = frames_log.read_text(encoding="utf-8") if frames_log.exists() else ""

    new_calls = model.calls[len(calls_before):]
    new_requests = model.requests[requests_before:]
    frame_requests = [
        req for role, req in zip(new_calls, new_requests)
        if role == "frame_prompt_engineer"
    ]
    # 1. 反馈进帧节点：请求逐字含真实触发语句（修复前帧请求里没有这句 → 红）。
    assert len(frame_requests) == 1
    assert TRIGGER_TEXT in frame_requests[0]
    assert "以上为用户累积提出的修订" in frame_requests[0]
    # 2. 单帧硬要求：只换首帧；尾帧与逐镜词逐字节不动、逐镜写词零调用。
    assert "首帧重出标记" in first_after
    assert first_after != first_before
    assert last_after == last_before
    assert "尾帧重出稿不应落盘" not in last_after
    assert shot_after == shot_before
    assert new_calls.count("frame_prompt_engineer") == 1
    assert new_calls.count("per_shot_writer") == 0
    # 3. 定向台账：本轮反馈与活动修订都如实记下（修复前 active_revisions 为 []）。
    rows = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["feedback_this_round"] == TRIGGER_TEXT
    assert [item["text"] for item in rows[0]["active_revisions"]] == [TRIGGER_TEXT]
    assert rows[0]["active_revisions"][0]["layer"] == "frame"
    # 4. #407 排除口径不破：定向意见不落进持久化的整片 user_revisions 清单。
    assert "user_revisions" not in disk["stage_state"]
