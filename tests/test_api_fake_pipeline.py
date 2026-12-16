"""D4-1（#228）：确定性桩管线（D4-AC15 的前提）。

判据是**互斥**：开了桩就一个模型都不建；没开就走真实路径（确定性桩模型照常有调用）。
桩开关只认环境变量——契约里不许出现任何入口，否则它会变成生产可开的后门。
"""
from __future__ import annotations

import base64
import json
import logging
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

# 两张 1x1 PNG（内容不同，避免被素材去重成同一个）。
PNG_FIRST = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PNG_LAST = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _brief_body(variant: str = "FL2VA") -> dict:
    return {
        "mode": "base",
        "variant": variant,
        "duration": 4.0,
        "style": "写实",
        "language": "Chinese",
        "plot": "雨夜旧信",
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


def _wait_idle(client: TestClient, session_id: str, timeout: float = 60.0) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。

    两卡序下决议起 ``mainstream_continue`` job 异步挂下一卡——不等停稳
    取卡会抢空（与已落的 ``_approve_stage1_gates`` 同纪律）。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.1)
    raise AssertionError(f"会话没有在 {timeout}s 内停下：{session_id}")


def _approve_two_gates(client: TestClient, session_id: str) -> dict:
    """#435 翻面共用推进件：逐张批统一两卡（镜头审＋词终审）到停稳。

    旧单卡同步决议（返回 None）已删，现行两卡均异步起 job；批完第二卡
    base 直接 completed。推进件在「无 pending」返回终点详情。
    """
    for _gate_round in range(4):
        detail = _wait_idle(client, session_id)
        pending = [entry for entry in detail["action_items"]
                   if entry["status"] == "pending"
                   and entry["kind"] in ("mainstream_shot_review",
                                          "mainstream_prompt_review")]
        if not pending:
            return detail
        gate_item = pending[0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{gate_item['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        if resp.json() is not None:
            job = _wait_job(client, session_id, resp.json()["job_id"])
            assert job["status"] == "succeeded", job
        _wait_idle(client, session_id)
    raise AssertionError(
        f"统一链两卡四轮还没批完："
        f"{client.get(f'/api/v1/sessions/{session_id}').json()['action_items']}")


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies=dict(DEFAULT_REPLIES))
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    return root, model


def _openapi_mentions_fake(app) -> bool:
    return "fake" in json.dumps(app.openapi(), ensure_ascii=False).lower()


def test_fake_pipeline_is_off_by_default(workbench, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    root, model = workbench

    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    assert app.state.job_runner.fake_pipeline is False
    assert not _openapi_mentions_fake(app)


def test_fake_pipeline_runs_both_stages_without_building_any_model(
        workbench, monkeypatch):
    """开桩后 FL2VA 全闭环：阶段 1 出 4 个产物、两卡批完完成且零帧卡/零整片产物，全程不建模型。

    #435 翻面（本棒 #438）：帧卡随 ``stage1_review`` 单卡删除退役——旧形
    「批单卡同步挂帧卡（返回 None）→ 交帧」在统一链上不存在；改为两卡逐张批、
    终点 completed、零帧卡、``frame_images`` 不落键（与真实路径同口径墓碑面）。
    """
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench

    def _forbidden():
        raise AssertionError("桩管线不许建真实模型")

    monkeypatch.setattr(model_factory, "build_chat_model", _forbidden)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        session = client.post("/api/v1/sessions", json=_brief_body())
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])

        gate = client.get(f"/api/v1/sessions/{session_id}").json()
        assert gate["status"] == "awaiting_human"
        assert {item["name"] for item in gate["artifacts"]} == {
            "script.md", "shot-table.md",
            "first-frame-prompt.md", "last-frame-prompt.md",
        }
        item = [entry for entry in gate["action_items"]
                if entry["status"] == "pending"][0]
        assert item["kind"] == "mainstream_shot_review"

        # 两卡逐张批（#435）：不再同步挂帧卡；素材上传保留，只证终点不落帧账。
        for role, data in (("first", PNG_FIRST), ("last", PNG_LAST)):
            uploaded = client.post(
                f"/api/v1/sessions/{session_id}/assets",
                files={"file": (f"{role}.png", data, "image/png")})
            assert uploaded.status_code == 201, uploaded.text
        final = _approve_two_gates(client, session_id)

    assert final["status"] == "completed"
    # 整片三件套已随 #410 全删（#412 收口）：桩与真实同口径——完成且零整片
    # 产物，而不是「桩上仍成立」。只翻期望不断言缺席，会漏掉桩偷偷还产的回归。
    names = {item["name"] for item in final["artifacts"]}
    assert {"video-prompt.md", "summary-zh.md", "summary-zh.json"}.isdisjoint(names)
    assert {"script.md", "shot-table.md",
            "first-frame-prompt.md", "last-frame-prompt.md"} <= names
    # 帧卡退役墓碑（#435）：桩与真实同口径——零帧卡、``frame_images`` 不落键。
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])
    state = json.loads(
        (root / Path(session_id) / SESSION_FILENAME).read_text(encoding="utf-8"))
    assert "frame_images" not in state["stage_state"]
    assert "fl2va_frame_descriptions" not in state["stage_state"]


def test_fake_pipeline_revise_refreshes_the_artifacts(workbench, monkeypatch):
    """桩上的修订回路也要能把「新一稿」落到审查面（E2E 要跑 revise 一轮）。

    #435 翻面（本棒 #438）：桩镜头审 revise 同样走真实分流——未点名镜号时
    整表逐镜重写后重挂镜头审卡（同卡重审，不直落词终审），不重跑剧本节点，
    script.md 停第 1 稿；再批新镜头审卡才落词终审卡（探针实测：
    ``pend: [(mainstream_shot_review, resolved), (mainstream_shot_review, pending)]``）。
    与真实路径条（``test_revise_rerun_refreshes_the_review_artifacts``）探针面不同：
    真实链 revise 直落词终审卡，桩链因续段分流差异停镜头审卡——两条各钉一面，
    不可互抄。轮次不推进成因：``stage1_state`` 取 ``user_revisions`` 条数，
    统一链 revise 走定向台账不写该键。
    """
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions", json=_brief_body("T2VA")).json()
        session_id = session["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        _wait_job(client, session_id, started.json()["job_id"])
        before = (root / Path(session_id) / "script.md").read_text(encoding="utf-8")
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        item = [entry for entry in detail["action_items"]
                if entry["status"] == "pending"][0]

        resolved = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "revise",
                  "revisions": [{"layer": "剧情", "text": "把雨改成雨停后的清晨"}]})
        assert resolved.status_code == 202, resolved.text
        _wait_job(client, session_id, resolved.json()["job_id"])

        after = (root / Path(session_id) / "script.md").read_text(encoding="utf-8")
        final = client.get(f"/api/v1/sessions/{session_id}").json()

        # 现行面：剧本 artifact 未刷新（设定层截断退役），会话重挂镜头审卡待重审。
        assert after == before
        assert "第 2 稿" not in after
        assert final["status"] == "awaiting_human"
        assert [entry["kind"] for entry in final["action_items"]
                if entry["status"] == "pending"] == ["mainstream_shot_review"]
        # 再批新镜头审卡才落词终审卡（区分桩链与真实链停点）。
        shot_item = [entry for entry in final["action_items"]
                     if entry["status"] == "pending"][0]
        resolved2 = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{shot_item['item_id']}/resolve",
            json={"decision": "approve"})
        assert resolved2.status_code == 202, resolved2.text
        settled = _wait_idle(client, session_id)
        assert [entry["kind"] for entry in settled["action_items"]
                if entry["status"] == "pending"] == ["mainstream_prompt_review"]


def test_environment_off_keeps_the_real_pipeline(workbench, monkeypatch):
    """互斥的另一半：没开桩时，真实阶段 1 照旧调用模型（不是悄悄走桩）。"""
    monkeypatch.delenv(ENV, raising=False)
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions", json=_brief_body("T2VA")).json()
        started = client.post(f"/api/v1/sessions/{session['session_id']}/jobs")
        _wait_job(client, session["session_id"], started.json()["job_id"])

    assert model.calls, "真实路径没有调用任何模型"


def test_startup_log_announces_the_switch(workbench, monkeypatch, caplog):
    root, _model = workbench
    monkeypatch.setenv(ENV, "1")
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with caplog.at_level(logging.WARNING):
        # 日志在 lifespan 启动时打（uvicorn 的日志配置到 serve 才生效）。
        with workbench_client(app):
            pass
    assert any(ENV in record.getMessage() for record in caplog.records)


def test_fake_pipeline_answers_clarifications_without_building_a_model(
        workbench, monkeypatch):
    """桩管线覆盖起步澄清端点（#339 / spec #332 E1）。

    为什么属于「桩管线不建任何模型」那条判据：澄清端点（#338）自己调
    ``build_chat_model``，而 E2E 的创建流程现在**每次提交前都会先问一次**。桩下若
    它还去建真模型，CI（无密钥）当场 502、本机（有密钥）则真调网关——「桩管线跑完
    整个闭环不建任何模型」这条不变量就被这条新接线打破了。
    """
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench

    def _forbidden():
        raise AssertionError("桩管线不许建真实模型")

    monkeypatch.setattr(model_factory, "build_chat_model", _forbidden)
    app = create_app(sessions_root=root, runtime_config=RUNTIME)

    with workbench_client(app) as client:
        # 上限显式给：缺省要读运行期配置的 ``max_clarification_rounds``，而本文件的
        # RUNTIME 只带阶段 1/2 用到的几项（路由刻意不在缺键时回落，见 #338）。
        resp = client.get("/api/v1/clarification-questions",
                          params={"topic": "雨夜旧信", "limit": 3})

    assert resp.status_code == 200, resp.text
    questions = resp.json()
    assert questions, "桩下澄清端点返回空列表＝前端永远不展开问答面板"
    assert all("？" in question for question in questions)
