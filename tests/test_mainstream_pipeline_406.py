"""新主干平行接入（#406 / spec #405 / ADR 0045）：T2VA 的 expand 骨架。

判据只走既有两条最高接缝（不新增接缝）：
- 记录型桩模型（``workbench_deterministic.DeterministicChatModel``）跑真实阶段 1
  图、断言出站请求不含已删节点的 system 口径、且逐镜节点逐镜发请求；
- 确定性桩管线（``MINIMAX_FAKE_PIPELINE``）跑工作台闭环、断言盘面逐镜文件独立成份。

新链只在 ``brief.variant == "T2VA"`` **且请求显式带** ``pipeline="mainstream"``
时启用；不带开关的 T2VA 会话走旧链（expand 不断链）。旧链圆桌/独立声音/整片组装
在本票**全部保留**——删除与出口切换是 #407/#408 的事。

#407 起新链加了检查点停顿：首次 advance 只跑到 PRE 门，挂 ``mainstream_shot_review``
待办；逐镜文件要在镜头审 approve 的续段后才出现。故本文件原「一次 advance 直达逐镜
文件」的口径改为经镜头审通过（见 ``_approve_shot_review``）——停顿本身的拒绝面在
``test_mainstream_qc_checkpoints_407`` 钉。
"""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.graph.nodes import make_nodes
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"

# 新链逐镜写词的固定回复：两镜两份自包含正文（桩只换「谁写」，落盘仍走真实路径）。
# 分镜回复要带动作：PRE 门的动作缺失是阻断项（#407），无动作的镜头行
# 会在镜头审被拦——桩的构图行不能替观众想象动作（与 _GOOD_SHOT_TWO 同类口径）。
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


def _brief_body(variant: str = "T2VA", **extra) -> dict:
    body = {
        "mode": "base",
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


def _advance_to_gate(client: TestClient, session_id: str) -> dict:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    assert detail["status"] == "awaiting_human", detail
    return detail


def _approve_shot_review(client: TestClient, session_id: str) -> dict:
    """镜头审 approve（#407 续段）：等续段 job 收尾，回当前详情。

    镜头审通过后会话重新停在词终审卡（``mainstream_prompt_review``）上——
    #406 的产物断言走的是「词已写出」，词终审本身不在本文件范围。
    """
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    pending = [i for i in detail["action_items"]
               if i["kind"] == "mainstream_shot_review" and i["status"] == "pending"]
    assert len(pending) == 1, detail
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{pending[0]['item_id']}/resolve",
        json={"decision": "approve"})
    assert resp.status_code == 202, resp.text
    _wait_job(client, session_id, resp.json()["job_id"])
    return client.get(f"/api/v1/sessions/{session_id}").json()


# ---------------------------------------------------------------------------
# 接线：链序与节点可达（规则在、接线不在是本仓最高频的事故形态）
# ---------------------------------------------------------------------------

def test_mainstream_chain_order_is_the_adr0045_order():
    # #407 在 #406 骨架上插入三门（PRE 在镜头表后、POST/SEQUENCE 在逐镜词后），
    # 链序断言随票更新；骨架的相对次序（制片→…→镜头表→逐镜词）一字不变，
    # 钉合三门的精确位置由 #407 的 checkpoints 用例负责。
    # #419 在镜头表与 PRE 之间插入帧词条件节点（fl2va_frame_prompts）——单主干
    # 不新开平行链，断言随票更新为新链序。
    chain = pipeline._MAIN_STREAM_STAGE1_CHAIN
    assert chain == (
        "producer", "director", "screenwriter",
        "parallel_designers", "art_director",
        "mainstream_shots", "fl2va_frame_prompts", "qc_pre", "per_shot_prompts",
        "qc_post", "qc_sequence",
    )
    # #409 全删裁定：旧链的圆桌/独立声音链位一并摘除（共用主干只有一份实现）。
    # #410 翻转（expand 期纪律「执行时翻转」）：整片组装（prompt_engineer）留 #410
    # 的占位断言已按裁定翻转为「不在链上」——全删不许旧链留第二份口径（#410 证据）。
    for name in ("creative_rt", "parallel_decisions", "parallel_sound"):
        assert name not in pipeline._LINEAR_CHAIN
    assert "prompt_engineer" not in pipeline._LINEAR_CHAIN, (
        "整片组装链位随 #410 全删——断言翻转为不在链上（expand 期占位）"
    )


def test_mainstream_graph_builds_and_routes_only_t2va():
    """构建图不炸、且只有 base 三档变体＋显式开关才走新链；其余组合一律回退旧链。

    #419 扩口后 FL2VA 也进新链（选链面放行，帧词条件节点产出首尾帧）；
    拒面改为 L2VA（已决定去除，不在 ``MAINSTREAM_VARIANTS`` 集内）。
    """
    from minimax_h3_prompt.config import Config

    config = Config()
    model = DeterministicChatModel()
    base = Brief(mode="base", variant="T2VA", duration=4.0, plot="雨夜旧信")
    new_brief = Brief(mode="base", variant="T2VA", duration=4.0,
                      plot="雨夜旧信", pipeline="mainstream")
    nodes = make_nodes({}, model, new_brief, config)
    assert "mainstream_shots" in nodes and "per_shot_prompts" in nodes
    assert pipeline._stage1_chain_for(new_brief) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert pipeline._stage1_chain_for(base) == list(pipeline._STAGE1_CHAIN)
    frame_brief = Brief(mode="base", variant="I2VA", duration=4.0,
                        plot="雨夜旧信", pipeline="mainstream")
    assert pipeline._stage1_chain_for(frame_brief) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN), \
        "I2VA 带开关必须进新链（#419 扩口）——回退旧链就是静默错链"
    l2va_brief = Brief(mode="base", variant="L2VA", duration=4.0,
                       plot="雨夜旧信", pipeline="mainstream")
    assert pipeline._stage1_chain_for(l2va_brief) == \
        list(pipeline._STAGE1_CHAIN), "L2VA 不在新主干变体集内，带开关回退旧链"
    ref_brief = Brief(mode="ref", variant="T2VA", duration=4.0,
                      plot="雨夜旧信", pipeline="mainstream")
    assert pipeline._stage1_chain_for(ref_brief) == list(pipeline._STAGE1_CHAIN)


# ---------------------------------------------------------------------------
# 真实路径：记录型桩模型跑真实图
# ---------------------------------------------------------------------------

def test_mainstream_t2va_real_graph_produces_per_shot_files(workbench):
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream"))
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        _advance_to_gate(client, session_id)
        detail = _approve_shot_review(client, session_id)

        by_name = {item["name"]: item for item in detail["artifacts"]}
        shot_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content")
        shot_two = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content")

    names = set(by_name)
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names
    assert by_name["shots/shot-01.md"]["kind"] == "per_shot_prompt"
    assert shot_one.status_code == 200 and "Shot 1" in shot_one.text
    # 第 2 镜的固定回复与第 1 镜同文（桩模型按角色给同一份回复）——独立性断言的是
    # 「两份文件互不引用」，不是正文不同；真正的独立性证据在下一条的请求面。
    assert shot_two.status_code == 200 and "Shot 1" in shot_two.text
    # 逐镜独立性：两份文件互不引用（同一份固定回复时正文可同文，但每份文件
    # 只含自己那一镜的产物——不存在「整片文件里切出两段」的形态）。
    assert shot_one.text == shot_two.text
    # 旧展示不变：剧本与分镜表仍在（阶段 1 的既有两件不因新链消失）。
    assert {"script.md", "shot-table.md"} <= names


def test_mainstream_requests_carry_no_deleted_role_system_prompts(workbench):
    """出站 system 口径：新链跑完，记录型桩不得见过圆桌/声音/整片组装的角色口径。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream")).json()
        _advance_to_gate(client, session["session_id"])
        _approve_shot_review(client, session["session_id"])

    deleted_markers = (
        "圆桌主持人", "你正参与圆桌讨论",
        "# 声音设计师", "# 配乐师", "# 提示词工程师",
    )
    for body in model.requests:
        for marker in deleted_markers:
            assert marker not in body, f"新链出站请求混入已删节点口径（{marker}）"
    # 逐镜写词确实逐镜发请求：两镜各一次、请求各带自己那一镜的镜头行
    # （按节点请求头「请为第 N 镜写一条自包含的逐镜全量描述提示词」认角色——
    # 与逐镜写词工程师的系统提示词首行认角色同一条纪律，措辞改了就该报红）。
    shot_requests = [r for r in model.requests
                     if "请为第" in r and "逐镜全量描述提示词" in r]
    assert len(shot_requests) == 2
    assert "雨夜旧信" in shot_requests[0]


def test_old_chain_t2va_without_switch_still_runs_old_chain(workbench):
    """expand 不断链（#409 修订）：不带开关的 T2VA 会话仍走旧链产物面（无逐镜文件），
    但圆桌口径已随 #409 全删下线——不断的是模式步链面，不是已删节点。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post("/api/v1/sessions", json=_brief_body("T2VA")).json()
        detail = _advance_to_gate(client, session["session_id"])

    names = {item["name"] for item in detail["artifacts"]}
    assert {"script.md", "shot-table.md"} <= names
    assert not any(name.startswith("shots/") for name in names), \
        "旧链会话不许长出逐镜文件（那是新链的产物形态，混在一起就是两套口径）"
    assert not any("圆桌主持人" in body for body in model.requests), \
        "旧链出站仍混圆桌口径＝#409 全删没落到旧链（两套口径）"


def test_switch_on_non_t2va_variant_is_rejected(workbench):
    # #419 扩口后拒面换成 L2VA（已决定去除、不在 MAINSTREAM_VARIANTS 集内）；
    # FL2VA/I2VA 带开关已放行（见 test_mainstream_graph_builds_and_routes_only_t2va）。
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post(
            "/api/v1/sessions",
            json=_brief_body("L2VA", pipeline="mainstream"))
    assert resp.status_code == 422, resp.text


def test_unknown_pipeline_value_is_rejected(workbench):
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="bogus"))
    assert resp.status_code == 422, resp.text


# ---------------------------------------------------------------------------
# 桩管线：同一条最高接缝的另一半（确定性桩不建模型）
# ---------------------------------------------------------------------------

def test_fake_pipeline_mainstream_produces_per_shot_files(workbench, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream"))
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        _advance_to_gate(client, session_id)
        detail = _approve_shot_review(client, session_id)
        state = Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8")

    names = {item["name"] for item in detail["artifacts"]}
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names
    assert "per_shot_prompts" in state
