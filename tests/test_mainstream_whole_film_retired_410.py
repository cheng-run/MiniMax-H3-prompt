"""整片组装出口收缩（#410 / 父 spec #405 / ADR 0045）：先写再拆旧路径删除。

裁定（越权假设，见 #410 证据评论）：**全删（选项 b）**——``prompt_engineer``
整片组装角色与阶段 2 链（``_STAGE2_CHAIN``：组装＋终检）、QA 精修环、
机械拆段旧口径，在新主干与旧链（base 首尾帧／ref／director）共用的全部
消费面一并删除；终检收尾只剩确定性拼装交付，逐镜产物即最终产物。
依据：ADR 0045 决定 1「``prompt_engineer`` 整片先写再拆的出口删除」与
决定 4「阶段 1 文本 QA 环由 QC 三门取代后删除」都是全称删除，没有
「旧路线保留整片」的例外款；#409 已选两条链同步删的路线，本票是同一
删除清单的下一项，留旧链整片出口就是第二份口径。

判据只走既有两条最高接缝（不新增接缝）：
- 记录型桩模型（``workbench_deterministic.DeterministicChatModel``）跑真实
  阶段 1 图与工作台收尾：新主干与旧链会话出站均不见整片组装 system 口径、
  盘面无 ``video-prompt.md``、无 ``segments/`` 机械拆段目录；
- 确定性桩管线（``MINIMAX_FAKE_PIPELINE``）：新主干与旧链收尾同样不产
  整片词与段目录（桩与真实图同源，``fake_pipeline.stage2_state`` 已随
  本票删除，断言对象是盘面集合而不是桩内部实现）。

替代判据点名（删 QA 精修环的依据）：逐镜质量由 QC 三门（#407，
``qc_gates`` 确定性项＋语义自评＋人终审）把关；旧链各模式步的确定性
校验保留在各段写词路径内部（段词落盘前校验、交付闸门），不靠整片级
「校验→qa 建议→整片重写」环兜底。
"""
from __future__ import annotations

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

_BOARD_REPLY = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella "
    "crossing the rainy street.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)
_PER_SHOT_REPLIES = {
    "per_shot_writer": (
        "integrated_multimodal_description:\n"
        "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
        "crossing the rainy street.\n\n"
        "overall_soundscape:\n"
        "Rain taps on the pavement, footsteps in shallow water.\n\n"
        "non_diegetic_music:\n"
        "Low sustained strings."
    ),
}

# 整片组装角色的 system 首行（prompts/prompt_engineer.md 的标题）：
# 它出现在任一出站请求里，就说明整片先写再拆的写者又被接回了链上。
_ASSEMBLY_MARKER = "# 提示词工程师"


def _brief_body(variant: str = "T2VA", mode: str = "base", **extra) -> dict:
    body = {
        "mode": mode,
        "variant": variant,
        "duration": 4.0,
        "style": "写实",
        "language": "Chinese",
        "plot": "雨夜旧信",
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


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES, "storyboard": _BOARD_REPLY, **_PER_SHOT_REPLIES})
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    return root, model


def _approve_all(client: TestClient, session_id: str) -> dict:
    """逐张待办卡 approve 到收尾（新主干两卡口、旧链一卡口同形走完）。"""
    for _ in range(6):
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] == "completed":
            return detail
        pending = [row for row in detail["action_items"]
                   if row["status"] == "pending"]
        assert pending, detail
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
    raise AssertionError("逐卡 approve 后会话仍未收尾")


def _run_to_completion(client: TestClient, body: dict) -> tuple[str, dict]:
    session = client.post("/api/v1/sessions", json=body)
    assert session.status_code == 201, session.text
    session_id = session.json()["session_id"]
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = _approve_all(client, session_id)
    return session_id, detail


def _assert_no_whole_film(model: DeterministicChatModel, detail: dict) -> None:
    """盘面与出站双面：无整片词文件、无机械拆段目录、无整片组装口径。"""
    names = {item["name"] for item in detail["artifacts"]}
    assert "video-prompt.md" not in names, "整片组装出口已删，盘面不许再长整片词"
    assert not any(name.startswith("segments/") for name in names), (
        "机械拆段旧口径目录长出来了（拆段必须从已定版镜头表走，不从整片词切）")
    assert not any(name.startswith("summary-zh") for name in names), (
        "中文摘要是整片词的派生物，整片出口删除后不许再产")
    assert model.requests, "桩模型一条请求都没记到（夹具坏了，不许空断言蒙混）"
    for body in model.requests:
        assert _ASSEMBLY_MARKER not in body, (
            "出站请求混入整片组装角色口径＝先写再拆的写者被接回了链上")


# ---------------------------------------------------------------------------
# 链面：整片组装与终检链位全删（结构面，扰动即红）
# ---------------------------------------------------------------------------

def test_stage2_chain_and_assembly_role_are_gone():
    """``prompt_engineer`` 与 ``_STAGE2_CHAIN`` 不在任何链上，角色装配里也没有它。"""
    assert not hasattr(pipeline, "_STAGE2_CHAIN"), "_STAGE2_CHAIN 还在（旧路径残留）"
    assert "prompt_engineer" not in pipeline._LINEAR_CHAIN
    assert "finalize" not in pipeline._LINEAR_CHAIN, "终检链位随整片出口一并删除"
    assert "prompt_engineer" not in pipeline._MAIN_STREAM_STAGE1_CHAIN
    from minimax_h3_prompt.agents import ROLE_KEYS

    assert "prompt_engineer" not in ROLE_KEYS, "整片组装角色还在装配清单里"


# ---------------------------------------------------------------------------
# 真实路径：新主干与旧链收尾都不进整片组装
# ---------------------------------------------------------------------------

def test_mainstream_finish_leaves_no_whole_film(workbench):
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        _session_id, detail = _run_to_completion(
            client, _brief_body(pipeline="mainstream"))

    _assert_no_whole_film(model, detail)
    names = {item["name"] for item in detail["artifacts"]}
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names, (
        "逐镜产物即最终产物——删整片出口不许顺手删掉逐镜交付面")


def test_old_chain_finish_leaves_no_whole_film(workbench):
    """旧链（不带开关的 T2VA）同样不产整片词——全删裁定不许旧链留第二份口径。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        _session_id, detail = _run_to_completion(client, _brief_body())

    _assert_no_whole_film(model, detail)
    names = {item["name"] for item in detail["artifacts"]}
    assert {"script.md", "shot-table.md"} <= names, (
        "旧链阶段 1 的既有产物面（剧本／分镜表）不因删整片出口消失")


# ---------------------------------------------------------------------------
# 桩管线：同一条最高接缝的另一半（桩与真实图同源，盘面断言同口径）
# ---------------------------------------------------------------------------

def test_fake_pipeline_mainstream_leaves_no_whole_film(workbench, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id, detail = _run_to_completion(
            client, _brief_body(pipeline="mainstream"))
        state = Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8")

    names = {item["name"] for item in detail["artifacts"]}
    assert "video-prompt.md" not in names
    assert not any(name.startswith("segments/") for name in names)
    assert "per_shot_prompts" in state, "桩的新主干逐镜路径不得被整片删除误伤"


def test_fake_pipeline_old_chain_leaves_no_whole_film(workbench, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        _session_id, detail = _run_to_completion(client, _brief_body())

    names = {item["name"] for item in detail["artifacts"]}
    assert "video-prompt.md" not in names, (
        "桩管线旧链收尾仍产整片词＝fake_pipeline.stage2_state 还在写整片出口")
    assert not any(name.startswith("segments/") for name in names)
