"""长片阶段 2 之后的分段规划口径（D6-1 #244；#435 旧链删除后翻面）。

#435 删除旧链后 base 也走统一链（镜头审＋词终审两卡、逐镜词即最终产物），原 D6
自动规划绑定的 ``stage1_review``→阶段 2 旧链路径不再存在；ADR 0045 决定 1 的
「逐镜产物即最终」同时排除机械拆段循环。因此原「长片自动规划」用例翻面为守卫：
长片 base 通关两卡后直接 completed，不产生 segments/plan.json/segmenting 事件；
老的可复用规划与失败重试用例对应旧链 stage2 接线，随旧链一并退役（分段规划纯函数
与向导切点接线仍由 ``test_segment_planner.py`` / ``test_wizard_segment_cuts.py`` 覆盖）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=1)

ENV = "MINIMAX_FAKE_PIPELINE"


def _brief_body(duration: float, variant: str = "T2VA") -> dict:
    return {
        "mode": "base",
        "variant": variant,
        "duration": duration,
        "style": "写实",
        "language": "Chinese",
        "plot": "雨夜旧信",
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
    """轮询详情直到条件成立（自动接续的规划任务没有 POST 返回值可等）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    return root, model


def _run_to_stage2(client, session_id: str) -> None:
    """T2VA：#435 后统一链两卡（镜头审→词终审）逐张批准到终态。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    for _ in range(4):
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "awaiting_human":
            break
        pending = [entry for entry in detail["action_items"]
                   if entry["status"] == "pending"
                   and entry["kind"] in ("mainstream_shot_review",
                                         "mainstream_prompt_review")]
        if not pending:
            break
        approved = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])


def _read_session(root: Path, session_id: str) -> dict:
    return json.loads(
        (root / Path(session_id) / SESSION_FILENAME).read_text(encoding="utf-8"))


def _read_events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _fake_workbench(monkeypatch, root: Path) -> None:
    """桩管线：不建任何模型，规划也走确定性桩（与 D4 的桩口径一致）。"""
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))


def test_long_form_unified_chain_skips_old_segment_planning(workbench, monkeypatch):
    """#435 翻面：长片 base 统一链通关直接 completed，不进旧链机械拆段规划。"""
    root, _model = workbench
    _fake_workbench(monkeypatch, root)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        session = client.post("/api/v1/sessions", json=_brief_body(12.0)).json()
        session_id = session["session_id"]
        _run_to_stage2(client, session_id)
        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert detail["status"] == "completed"
    assert detail["segments"] == []
    assert not (root / Path(session_id) / "segments" / "plan.json").exists()
    progress = [event["payload"] for event in _read_events(root, session_id)
                if event["type"] == "job.progress"]
    assert not any(payload["stage"] == "segmenting" for payload in progress)
    assert not any(job["kind"] == "segment" for job in detail["jobs"])


def test_short_form_is_untouched(workbench, monkeypatch):
    root, _model = workbench
    _fake_workbench(monkeypatch, root)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        session = client.post("/api/v1/sessions", json=_brief_body(8.0)).json()
        session_id = session["session_id"]
        _run_to_stage2(client, session_id)
        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert detail["status"] == "completed"
    assert detail["segments"] == []
    assert all(job["kind"] != "segment" for job in detail["jobs"])
    assert not (root / Path(session_id) / "segments" / "plan.json").exists()
    stages = {event["payload"]["stage"] for event in _read_events(root, session_id)
              if event["type"] == "job.progress"}
    assert "segmenting" not in stages
