"""圆桌与声音节点下线（#409 / 父 spec #405 / ADR 0045 删除清单）。

越权裁定（第 4 条接缝）：**全删**——三场圆桌（含 #402 判据门）与独立声音‖配乐
从两条链一并摘除，理由是主干共用面只有一份实现，两处各留一份口径就是「同一语义
两处口径」；旧链保留的是其余模式步（资产图、关键帧、整片组装），不在本票删除面。
机检钉住：两条链无圆桌/声音节点、全部会话类型盘面无其字段、出站零残留。

#412 工作台收口的接缝：本票删后端链面与 state 字段、桩假产物与前端节点标签；
工作台产物分区本身没有圆桌/声音专属分区（阶段 1 只落剧本/镜头表/帧词），
分区文案与阶段展示的整体切换留 #412。后续七步（base 首帧起）按 ADR 0045 逐模式
切新主干时，本票删掉的共用面不再回长。

判据只走既有两条最高接缝（铁律：不新增接缝）：
- 记录型桩模型跑真实阶段 1 图：新链会话盘面 state 与请求面均无已删面；
- 确定性桩管线：新主干 brief 不得为桩写入已退役字段（桩与真实图同源）。

旧链零回归的证据不在本文件伪造：#406 的 ``test_old_chain_t2va_without_switch_
still_runs_old_chain`` 继续钉，协调收尾以四份定向全绿为准。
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

# 已退役字段（#409）：新主干会话 state 出现任一即「删了但还有人写」。
RETIRED_STATE_FIELDS = (
    "creative_lock", "shot_review_lock", "identity_lock",
    "sound_design", "music",
)
# 已退役节点的 system 口径标记（与 #406 同源口径，不另抄一份判据表）。
RETIRED_SYSTEM_MARKERS = (
    "圆桌主持人", "你正参与圆桌讨论",
    "# 声音设计师", "# 配乐师",
)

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


def _approve_all_cards(client: TestClient, session_id: str) -> dict:
    """逐卡 approve 到收尾（#407 两卡口），回最终详情。"""
    for _ in range(6):
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "awaiting_human":
            return detail
        pending = [i for i in detail["action_items"]
                   if i["kind"] in ("mainstream_shot_review",
                                    "mainstream_prompt_review")
                   and i["status"] == "pending"]
        assert len(pending) == 1, detail
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{pending[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
    raise AssertionError("两卡 approve 后会话仍未收尾")


def _stage_state(root: Path, session_id: str) -> dict:
    """读落盘会话的 ``stage_state``（白名单过滤后的持久化面）。

    判据对象选它而不是整份文件：文件顶层带 ``brief`` 等非 state 键，按顶层断言
    「字段不在」会把 brief 子字段误当 state 键（#409 首跑实测：``film_lock`` 在
    ``stage_state`` 里、顶层没有，断言对象选错而非被测面缺失）。
    """
    payload = json.loads(
        Path(root, session_id, SESSION_FILENAME).read_text(encoding="utf-8"))
    return payload["stage_state"]


def _run_mainstream_to_completion(client: TestClient, session_id: str) -> dict:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return _approve_all_cards(client, session_id)


# ---------------------------------------------------------------------------
# 链序：新链无圆桌与独立声音节点（结构面，扰动即红）
# ---------------------------------------------------------------------------

def test_mainstream_chain_has_no_roundtable_or_sound_nodes():
    chain = pipeline._MAIN_STREAM_STAGE1_CHAIN
    for name in ("creative_rt", "parallel_decisions", "parallel_sound",
                 "sound_designer", "composer"):
        assert name not in chain, f"新主干链混入已下线节点：{name}"
    assert "prompt_engineer" not in chain, "整片组装不在本票删除面，但不得混进新链（#410 的事）"
    # 装配面同删（复审补）：链面摘节点不等于角色不装配——ROLE_KEYS 还留着
    # sound_designer/composer 时 build_role_agents 每会话白构建两个没人调的 agent。
    from minimax_h3_prompt.agents import ROLE_KEYS

    for role in ("sound_designer", "composer"):
        assert role not in ROLE_KEYS, f"已下线声音角色还在装配清单里：{role}"
    # 旧链全删（#409 裁定，见文件头）：链位、折叠组、节点产物标签三处都不许再有圆桌与声音面。
    for name in chain:
        assert "roundtable" not in name and "_rt" not in name
    for name in ("creative_rt", "parallel_decisions", "parallel_sound"):
        assert name not in pipeline._STAGE1_CHAIN, f"旧链链位未摘除：{name}"
    assert "parallel_sound" not in pipeline._PARALLEL_GROUPS
    assert "sound_designer" not in pipeline._FOLDED_NODES
    assert "composer" not in pipeline._FOLDED_NODES
    for name in ("creative_rt", "parallel_decisions", "parallel_sound"):
        assert name not in pipeline._NODE_ARTIFACTS, f"重跑计划标签表残留已删节点：{name}"


# ---------------------------------------------------------------------------
# 真实路径：记录型桩模型跑真实图
# ---------------------------------------------------------------------------

def test_mainstream_session_state_carries_no_retired_fields(workbench, tmp_path):
    """新主干会话从头跑到收尾：落盘 state 不含圆桌/锁/声音字段。

    state 键在 ``PipelineState`` 里有声明（LangGraph 只搬声明键），故「字段不在
    盘上」断的是真实写者没有任何一个写过它们，而不是盘面猜测。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream"))
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        _run_mainstream_to_completion(client, session_id)

    state = _stage_state(root, session_id)
    for field in RETIRED_STATE_FIELDS:
        assert field not in state, f"新主干会话 state 混入已退役字段：{field}"
    assert "film_lock" in state, "全片锁定登记是新主干保留面，不得顺手删掉"


def test_mainstream_outbound_requests_carry_no_retired_system(workbench):
    """出站面：每条请求全文不含圆桌主持人与声音/配乐角色口径。

    判定单位是**整条请求**（system+user 拼接后）——只查 system 段会放过
    「节点删了但请求正文里还拼着已删产物原文」的形态。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream")).json()
        _run_mainstream_to_completion(client, session["session_id"])

    assert model.requests, "桩模型一条请求都没记到（夹具坏了，不许空断言蒙混）"
    for body in model.requests:
        for marker in RETIRED_SYSTEM_MARKERS:
            assert marker not in body, f"新链出站请求混入已删节点口径（{marker}）"


# ---------------------------------------------------------------------------
# 确定性桩：桩与真实图同源，新主干 brief 不得写入退役字段
# ---------------------------------------------------------------------------

def test_fake_pipeline_mainstream_state_has_no_retired_fields(workbench, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post(
            "/api/v1/sessions",
            json=_brief_body("T2VA", pipeline="mainstream"))
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        _run_mainstream_to_completion(client, session_id)

    state = _stage_state(root, session_id)
    for field in RETIRED_STATE_FIELDS:
        assert field not in state, \
            f"桩管线给新主干会话写入已退役字段：{field}（桩与真实图必须同源）"
    assert "per_shot_prompts" in state, "逐镜产物是新主干保留面，摘错了层"
