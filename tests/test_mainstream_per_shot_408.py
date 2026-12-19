"""文生写词口径切换（#408 / 父 spec #405 / ADR 0045）：逐镜词成唯一出口。

判据只走既有两条最高接缝（不新增接缝）：
- 记录型桩模型（``workbench_deterministic.DeterministicChatModel``）跑真实
  阶段 1 图，并 approve 走真实收尾，断言逐镜词含锁定条目逐字句、出站请求
  带声音事实且两镜互不串味、全程不见整片组装角色口径；
- 确定性桩管线（``MINIMAX_FAKE_PIPELINE``）跑同一闭环，断言盘面集合。

口径要点（#408）：
- 逐镜节点产出后按全片锁定卡**确定性注入**（``film_lock.apply_film_lock``）：
  身份句逐字进逐镜词，逐镜层不另立第二份身份设定——机检断言每个锁定条目
  原样出现在每镜正文里，且请求只带本镜声音事实、不带他镜正文；
- 声音描述进逐镜词：新链无独立声音节点，声音事实取自编剧分场剧本（旧链
  ``parallel_sound`` 的对应事实），随本镜请求送达；
- 整片组装出口停用（不删代码，删除归 #410）：新主干会话 approve 后不产整片
  视频提示词、不进机械拆段循环，阶段 1 的逐镜文件即最终产物；
- 旧链（不带开关的 T2VA）：#410 翻转——approve 不再产整片词（整片组装全删，
  与新主干同一份「无 video-prompt.md」盘面口径）。

#407 合入后新链 approve 分两次：镜头审（``mainstream_shot_review``）通过才
写词，词终审（``mainstream_prompt_review``）通过才收尾——``_approve`` 随票
改为逐卡 approve 到 completed（两卡中间态是新语义本身，不得绕过）。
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
ENV = "MINIMAX_FAKE_PIPELINE"

# 美术统筹回复末尾的 film-lock 块：一件造型锁定句（机检的逐字判据就钉它）。
_LOCK_SENTENCE = "The woman wears a beige trench coat over a dark sweater."
_LOCK_BLOCK = (
    "美术统筹正文：冷蓝主调，霓虹点缀。\n\n```film-lock\n"
    + json.dumps({"appearance": [_LOCK_SENTENCE]}, ensure_ascii=False)
    + "\n```"
)
# 编剧回复里的声音事实：新链无独立声音节点，逐镜请求的声音事实只能取自这里。
_SOUND_FACT = "雨声打在伞面，远处传来电车铃声。"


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
        **DEFAULT_REPLIES,
        # 分镜行带动作：PRE 的动作缺失是阻断项（#407），无动作的镜头行会在
        # 镜头审被拦——桩构图行不能替观众想象动作（与 #406 同类修正）。
        "storyboard": (
            "分镜镜头表：\n"
            "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella "
            "crossing the rainy street.\n"
            "[Shot 2] At 00:02.000, a closer shot as she walks through the puddle."
        ),
        "art_director": _LOCK_BLOCK,
        "screenwriter": (
            "分场剧本：雨夜街口，人物撑伞走过积水。\n"
            f"声音设计事实：{_SOUND_FACT}"
        ),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    return root, model


def _run_mainstream_to_gate(client: TestClient, duration: float = 4.0) -> str:
    session = client.post(
        "/api/v1/sessions", json=_brief_body(duration=duration))
    assert session.status_code == 201, session.text
    session_id = session.json()["session_id"]
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    assert detail["status"] == "awaiting_human", detail
    return session_id


def _approve(client: TestClient, session_id: str) -> dict:
    """逐张 pending 卡 approve 到没有下一张为止（#407 两卡口径）。

    旧链只有一张审查卡、一次到 completed；新链是镜头审→（续写词）→词终审
    →completed，两段都要人点头。按 pending 循环走完，中间任何一张拦下都
    直接红——「绕过检查点」在这里不是捷径，是回归。
    """
    while True:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] == "completed":
            jobs = [j for j in detail["jobs"] if j["status"] == "succeeded"]
            return jobs[-1] if jobs else {"status": "succeeded"}
        pending = [row for row in detail["action_items"]
                   if row["status"] == "pending"]
        assert pending, detail
        item = pending[0]
        started = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "approve"})
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])


def _artifacts(client: TestClient, session_id: str) -> dict[str, dict]:
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    return {item["name"]: item for item in detail["artifacts"]}, detail


def _content(client: TestClient, session_id: str, name: str) -> str:
    # 产物端点的地址口径是 artifact_id（会话标识/产物名），不是会话标识/产物名
    # 拼接：会话标识本身带斜杠时拼出来的地址会被路由误切（#406 用例同形）。
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    item = {row["name"]: row for row in detail["artifacts"]}[name]
    resp = client.get(
        f"/api/v1/artifacts/{item['artifact_id']}/content")
    assert resp.status_code == 200, resp.text
    return resp.text


# ---------------------------------------------------------------------------
# 锁定句逐字注入 + 请求面（真实图）：身份句机检与声音进逐镜
# ---------------------------------------------------------------------------

def test_per_shot_prompts_carry_lock_sentence_verbatim(workbench):
    """每镜正文含锁定条目原文（逐字），且只在本镜文件里——机检钉口径。"""
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _run_mainstream_to_gate(client)
        # 必须在词终审前查：#455 起词终审复算会自动补齐存量锁句，等两卡
        # 批完再断言，节点跳过注入的变异会被终审自愈兜掉、守卫变摆设。
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        item = [row for row in detail["action_items"]
                if row["status"] == "pending"][0]
        started = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "approve"})
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])
        one = _content(client, session_id, "shots/shot-01.md")
        two = _content(client, session_id, "shots/shot-02.md")
        assert _LOCK_SENTENCE in one
        assert _LOCK_SENTENCE in two
        _approve(client, session_id)
        by_name, final = _artifacts(client, session_id)

    assert _LOCK_SENTENCE in one
    assert _LOCK_SENTENCE in two


def test_per_shot_requests_carry_sound_fact_and_no_other_shot(workbench):
    """声音进逐镜词的请求面：每镜请求带声音事实、带本镜行、不带他镜镜头行。"""
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _run_mainstream_to_gate(client)
        _approve(client, session_id)

    shot_requests = [r for r in model.requests
                     if "请为第" in r and "逐镜全量描述提示词" in r]
    assert len(shot_requests) == 2
    for request in shot_requests:
        assert _SOUND_FACT in request, "声音事实没进逐镜请求＝声音描述进了别处"
    # 逐镜独立性在请求面：第 1 镜的请求只带第 1 镜的镜头行，不带第 2 镜的。
    assert "a medium shot of the woman under a black umbrella" in shot_requests[0]
    assert "as she walks through the puddle" not in shot_requests[0]
    assert "as she walks through the puddle" in shot_requests[1]
    assert "a medium shot of the woman under a black umbrella" not in shot_requests[1]


# ---------------------------------------------------------------------------
# 整片组装停用（#408）→ 全删（#410 翻转）：新旧链 approve 都不产整片词
# ---------------------------------------------------------------------------

def test_mainstream_approve_finishes_without_whole_film_assembly(workbench):
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _run_mainstream_to_gate(client)
        done = _approve(client, session_id)
        by_name, final = _artifacts(client, session_id)

    assert done["status"] == "succeeded"
    assert final["status"] == "completed"
    names = set(by_name)
    # 逐镜文件即最终产物：整片视频提示词与摘要三件套都不产（那是整片组装的口径）。
    assert "video-prompt.md" not in names
    assert not any(name.startswith("summary-zh") for name in names)
    # 也没有机械拆段的段词目录长出来。
    assert not any(name.startswith("segments/") for name in names)
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names
    # 出站请求全程不见整片组装角色（# 提示词工程师）——停用是「不再被调用」，
    # 不是把代码删了；角色口径一旦出现在请求里就说明链又接回去了。
    for body in model.requests:
        assert "# 提示词工程师" not in body


def test_mainstream_long_form_finishes_without_segment_loop(workbench):
    """长片新主干同样逐镜即交付、不进机械拆段（#411 新守卫，变异锚在排除款）。

    判据落在收尾的真实后果上：approve 两卡后会话 **completed**、盘面有逐镜
    文件且无 ``segments/``。注意这条走的是 HTTP 闭环行为面，**不是**
    ``mainstream_stage2_finish_bypassed`` 变异的目标用例——新主干两卡
    approve 走续段收尾直落 completed，排除款的存活与否在这条路上看不见
    （#411 三次存活实测）；变异目标是下面那条直调判据的纯函数用例。
    """
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _run_mainstream_to_gate(client, duration=30.0)
        done = _approve(client, session_id)
        by_name, final = _artifacts(client, session_id)

    assert done["status"] == "succeeded"
    assert final["status"] == "completed", final
    names = set(by_name)
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names
    assert not any(name.startswith("segments/") for name in names), (
        "长片新主干落进机械拆段规划了——逐镜即交付被破（#411 变异面）")


def test_mainstream_long_form_needs_no_segment_loop():
    """段循环排除款的纯函数钉（#411）：长片新主干为假、长片旧链为真。

    为什么直调而不是走 HTTP 闭环：新主干两卡 approve 走
    ``_finish_mainstream_continue`` 直落 completed，这条路上
    ``_needs_segment_loop`` 的排除款根本不被问到——HTTP 闭环上删掉排除款
    照样全绿（#411 三次存活实测）。排除款的真实可达面是旧链收尾分叉
    （``_finish_stage2`` 长片挂段规划）与续跑步判定，共用这一份判据；
    直调真函数是这条判据唯一咬得住的接缝，双向断言防「恒假化」蒙混。
    """
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.api.jobs import JobRunner

    long_mainstream = Brief(mode="base", variant="T2VA", duration=30.0,
                            plot="雨夜旧信")
    long_ref = Brief(mode="ref", variant="T2VA", duration=30.0,
                     plot="雨夜旧信")
    assert JobRunner._needs_segment_loop(long_mainstream) is False
    assert JobRunner._needs_segment_loop(long_ref) is True


def test_old_chain_approve_still_assembles_whole_film(workbench):
    """#410 翻转（expand 期纪律「执行时翻转」）：旧链 approve 不再产整片词。

    原断言是 expand 期占位（#408 时整片出口只停用不删）。#410 全删后旧链收尾
    与新主干同一份确定性口径——``video-prompt.md`` 不许再长，与
    ``test_mainstream_whole_film_retired_410`` 的盘面断言对位（同一条接缝）。
    """
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session = client.post("/api/v1/sessions", json=_brief_body())
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        _wait_job(client, session_id, started.json()["job_id"])
        done = _approve(client, session_id)
        by_name, final = _artifacts(client, session_id)

    assert done["status"] == "succeeded"
    assert final["status"] == "completed"
    assert "video-prompt.md" not in by_name, (
        "整片组装已于 #410 全删——旧链 approve 不许再产整片词（expand 期断言翻转）"
    )


# ---------------------------------------------------------------------------
# 桩管线：同一条最高接缝的另一半（确定性桩不建模型）
# ---------------------------------------------------------------------------

def test_fake_pipeline_mainstream_finishes_without_whole_film(workbench, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _run_mainstream_to_gate(client)
        done = _approve(client, session_id)
        by_name, final = _artifacts(client, session_id)
        state = Path(root, session_id, SESSION_FILENAME).read_text(
            encoding="utf-8")

    assert done["status"] == "succeeded"
    assert final["status"] == "completed"
    names = set(by_name)
    assert "video-prompt.md" not in names
    assert {"shots/shot-01.md", "shots/shot-02.md"} <= names
    assert not any(name.startswith("segments/") for name in names)
    assert "per_shot_prompts" in state
