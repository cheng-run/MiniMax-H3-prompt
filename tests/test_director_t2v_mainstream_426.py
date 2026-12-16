"""导演台文生 t2v 入链（#426 / spec #414 导演台文生章）。

判据走既有两条最高接缝（不新增平行接缝）：
- 记录型桩模型（``workbench_deterministic.DeterministicChatModel``）跑真实阶段 1
  图 + 导演台图外规划/写段，断言选链放行面、镜头表取数面与终审走向；
- 确定性桩管线（``MINIMAX_FAKE_PIPELINE``）跑同一闭环，断言盘面幂等两跳。

选链只放行 ``pipeline="mainstream"`` 的导演台 ``t2v`` 一格；``fl2v``/``r2v``
带开关仍在创建口 422（不静默跑旧链、也不静默切链）。``i2v`` 一格自 #428 起
同放行（图生章：逐段首帧词双门与读图两关）。规划与逐段写词保留图外步：
``director_plan``/``director_segment_write`` 不进阶段 1 主链图，只在节点清单呈现。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import jobs as jobs_module
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.director.planning import plan_path
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"

# 新链镜头表回复：带动作的镜行（PRE 门的动作缺失是阻断项，无动作的桩行会在
# 镜头审被拦——与 #406/#407 同一桩口径：构图行不能替观众想象动作）。
_BOARD_REPLY = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella "
    "crossing the rainy street.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)

_PER_SHOT_REPLY = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
    "crossing the rainy street.\n\n"
    "overall_soundscape:\n"
    "Rain taps on the pavement, footsteps in shallow water.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)


def _director_body(director_mode: str = "t2v", **extra) -> dict:
    """导演台创建体：t2v 必带 pipeline=mainstream 才走本票放行面。"""
    body = {
        "mode": "director",
        "variant": "T2VA",
        "duration": 4.0,
        "plot": "雨夜街口的追逐",
        "director_mode": director_mode,
        "director_node_id": "node-42",
        "pipeline": "mainstream",
        "canvases": {},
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


def _detail(client: TestClient, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES, "storyboard": _BOARD_REPLY,
        "per_shot_writer": _PER_SHOT_REPLY})
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    return root, model


def _approve(client: TestClient, session_id: str, kind: str) -> dict:
    """批准一张指定 kind 的检查点待办并等其 job 收尾，回当前详情。"""
    detail = _detail(client, session_id)
    pending = _pending(detail, kind)
    assert len(pending) == 1, detail
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{pending[0]['item_id']}/resolve",
        json={"decision": "approve"})
    assert resp.status_code == 202, resp.text
    _wait_job(client, session_id, resp.json()["job_id"])
    return _detail(client, session_id)


def _advance_to_gate(client: TestClient, session_id: str) -> dict:
    """首个 advance 应停在镜头审（mainstream 前两段）——t2v 入链的第一个检查点。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = _detail(client, session_id)
    assert detail["status"] == "awaiting_human", detail
    assert len(_pending(detail, "mainstream_shot_review")) == 1, detail
    return detail


# ---------------------------------------------------------------------------
# 选链放行面：只扩 t2v 一格（创建口 201 + 链常量现推 + 图外步不进主链图）
# ---------------------------------------------------------------------------

def test_create_t2v_with_mainstream_switch_is_accepted(workbench):
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post("/api/v1/sessions", json=_director_body("t2v"))
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("director_mode", [])
def test_create_other_director_modes_with_mainstream_switch_still_rejected(
        workbench, director_mode):
    """四格全入链（#430 fl2v、#432 r2v）后集外导演台模式不存在——
    本用例参数化为空（#430/#432 汇合）：带开关的集外导演台模式已无格可拒；
    拦截面只剩坏开关值与非导演台组合（#406/#432 各自用例钉）。留空参数化时
    pytest 仍收集本函数存在性，不静默删用例。"""
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post(
            "/api/v1/sessions", json=_director_body(director_mode))
    assert resp.status_code == 422, resp.text


def test_stage1_chain_for_t2v_mainstream_is_new_trunk_without_director_out_steps():
    """选链现推认新主干链；导演台图外步（规划/写段）不进主链图。

    图外步不进链是本票的硬约束：``director_plan`` 与 ``director_segment_write``
    若被塞进 ``_stage1_chain_for`` 的返回，进度分母与阶段 1 截断语义会一起错位
    （#416 的发射点现推口径要求链外步不入链）。后者的代码名取 ``api.jobs`` 常量，
    与真实发射点同源——手抄字面量会在常量改名时静默指向旧名。
    """
    from minimax_h3_prompt.api.jobs import DIRECTOR_PLAN_NODE, DIRECTOR_WRITE_NODE

    t2v = Brief(mode="director", variant="T2VA", director_mode="t2v",
                duration=4.0, plot="雨夜街口的追逐", pipeline="mainstream")
    chain = pipeline._stage1_chain_for(t2v)
    assert chain == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert DIRECTOR_PLAN_NODE not in chain
    assert DIRECTOR_WRITE_NODE not in chain

    # i2v 一格自 #428 起同走新链（选链判据同一份，图外步仍不进主链）。
    i2v = Brief(mode="director", variant="T2VA", director_mode="i2v",
                duration=4.0, plot="雨夜街口的追逐", pipeline="mainstream")
    assert pipeline._stage1_chain_for(i2v) == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)

    # fl2v 一格自 #430 起同走新链（选链判据同一份，图外步仍不进主链）。
    fl2v = Brief(mode="director", variant="T2VA", director_mode="fl2v",
                 duration=4.0, plot="雨夜街口的追逐", pipeline="mainstream")
    assert pipeline._stage1_chain_for(fl2v) == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)

    # r2v 一格自 #432 起同走新链（选链判据同一份，素材格仍是图外步不进主链）。
    r2v = Brief(mode="director", variant="T2VA", director_mode="r2v",
                duration=4.0, plot="雨夜街口的追逐", pipeline="mainstream")
    assert pipeline._stage1_chain_for(r2v) == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)

    # 四格全入链后同一开关带到任何导演台模式都走新链（创建口拦截面只剩坏值）。
    for mode in ():
        other = Brief(mode="director", variant="T2VA", director_mode=mode,
                      duration=4.0, plot="雨夜街口的追逐",
                      pipeline="mainstream")
        assert pipeline._stage1_chain_for(other) == list(pipeline._STAGE1_CHAIN), mode


def test_node_manifest_director_t2v_entries_stay_off_main_chain():
    """节点清单：新主干链条目 modes 含 director（t2v 会话的进度格在同一清单）；
    导演台图外步条目 chain 仍为 ``director``、不冒充阶段 1 链条目。

    清单是前端进度条的唯一数据源（#415）；t2v 入链后主链格的 modes 不含
    director，进度条按 modes 过滤时会把整条新主干链格全数藏掉——这条钉的是
    清单与选链的同源面，不是标签搬运。
    """
    from minimax_h3_prompt.node_manifest import build_node_manifest

    manifest = {spec.code: spec for spec in build_node_manifest()}
    mainstream_stage1 = [
        spec for spec in manifest.values()
        if spec.chain == "stage1_mainstream"]
    assert mainstream_stage1, "新主干链条目不该为空"
    for spec in mainstream_stage1:
        assert "director" in spec.modes, spec.code

    from minimax_h3_prompt.api.jobs import DIRECTOR_PLAN_NODE, DIRECTOR_WRITE_NODE

    for code in (DIRECTOR_PLAN_NODE, DIRECTOR_WRITE_NODE):
        spec = manifest[code]
        assert spec.chain == "director", code
        assert spec.modes == ("director",), code


# ---------------------------------------------------------------------------
# 真实接缝：t2v+mainstream 经两处检查点后进图外规划/写段，终审不落 completed
# ---------------------------------------------------------------------------

def test_director_t2v_mainstream_runs_stage1_then_off_graph_stage2(workbench):
    """真实接缝全程：阶段 1 新主干链（镜头审→词终审）→ 图外规划+写段 → 打包。

    规划师吃的镜头表必须来自新链的 ``mainstream_shot_table``（本票接缝 #2）：
    阶段 2 执行器原本只读旧链键 ``shot_table``，新链会话两键同给时规划师会
    悄悄吃旧表（两份表同名同形、内容分叉时才露馅）。本条在假管线桩上无法
    区分（桩两键同文），故走真实记录型桩断言模型确实被规划师调用过、且盘面
    落了段表与段词。
    """
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json=_director_body("t2v"))
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]

        _advance_to_gate(client, session_id)
        detail = _approve(client, session_id, "mainstream_shot_review")
        assert len(_pending(detail, "mainstream_prompt_review")) == 1, detail

        # 词终审通过：导演台 brief 不走 base 的 completed 短路，应继续图外阶段 2。
        detail = _approve(client, session_id, "mainstream_prompt_review")

        directory = root / Path(session_id)
        assert plan_path(directory).is_file(), "导演台段表应由图外规划落盘"
        from minimax_h3_prompt.director.planning import read_plan_json

        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "t2v"
        assert segment_path(directory, 1).is_file(), "段词应由图外写段落盘"

    assert "director_planner" in model.calls
    assert "director_segment_writer" in model.calls
    # 终审通过后会话停在段循环入口（打包已完成、等段视频），不得落 completed。
    assert detail["status"] != "completed", detail


# ---------------------------------------------------------------------------
# 桩管线：盘面幂等两跳（计划已落不重规划、段词已落不重写）
# ---------------------------------------------------------------------------

def _fake_run_to_pack(client: TestClient, session_id: str) -> dict:
    """假管线下推进到图外阶段 2 完成（打包 job 已收尾）：会话停在等段视频。"""
    _advance_to_gate(client, session_id)
    detail = _approve(client, session_id, "mainstream_shot_review")
    assert len(_pending(detail, "mainstream_prompt_review")) == 1, detail
    detail = _approve(client, session_id, "mainstream_prompt_review")
    # 打包 job 在同一次落盘里接上（#263）：等它停稳才算走到段循环入口。
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = _detail(client, session_id)
        if not any(job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError("打包 job 没有在限定时间内停稳")


def test_fake_director_t2v_mainstream_idempotent_on_resume(workbench, monkeypatch):
    """幂等两跳：中断后 advance 补缺——段表不重规划、段词不重写（盘面事实为证）。

    与 ``test_written_segments_are_not_replanned_or_rewritten_on_advance`` 同形，
    但走假管线与 t2v+mainstream 的组合面：本票放行后这条组合的续跑口径必须
    与旧链 t2v 一字同源（图外步恢复口径同主链对齐，spec #414 共享章），不许
    每章自创恢复语义。
    """
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json=_director_body("t2v"))
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        _fake_run_to_pack(client, session_id)

        directory = root / Path(session_id)
        plan_text = plan_path(directory).read_text(encoding="utf-8")
        segment_text = segment_path(directory, 1).read_text(encoding="utf-8")

        session_file = directory / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["status"] = "interrupted"
        session_file.write_text(
            json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        resumed = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert resumed.status_code == 202, resumed.text
        body = _wait_job(client, session_id, resumed.json()["job_id"])
        assert body["status"] == "succeeded", body
        assert plan_path(directory).read_text(encoding="utf-8") == plan_text
        assert segment_path(directory, 1).read_text(encoding="utf-8") == segment_text


# ---------------------------------------------------------------------------
# 文生分流接线可达（#427）：导演台 t2v 真链条目集经同一派生口定为 t2v 段形状
# ---------------------------------------------------------------------------
# 文生分流接线可达（#427）：导演台 t2v 条目集经同一派生口定为 t2v 段形状
# ---------------------------------------------------------------------------

_T2V_QC_LOCK = "她穿着米色风衣，手持黑色长柄伞。"


def test_director_t2v_post_gate_uses_description_scope(workbench, monkeypatch):
    """真链可达（#427）：桩管线下导演台 t2v 会话的 stage1_state POST 经同一
    派生口把三段式条目集定为 t2v 段形状，查面只认画面描述节——锁句只留在声
    音节时词终审 approve 被 identity_break 422 拦下（手法与 #407 锁句用例同
    形：桩正文不走注入，往会话文件放带锁句的 film_lock 卡）。分流若没接线
    （形状回落整条查面），声音节里的锁句会蒙混过关、本断言当场红。形状本身
    由后半派生口直钉补：同一条目集同一镜头表，文生事实下定 t2v 段形状、
    不带事实回落文本支 base 段形状（t2v 与 base 拦截结果同形，分不出身）。"""
    monkeypatch.setenv(ENV, "1")
    root, _model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json=_director_body("t2v"))
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        _advance_to_gate(client, session_id)
        directory = root / Path(session_id)
        session_file = directory / SESSION_FILENAME
        disk = session_file.read_text(encoding="utf-8")
        assert _T2V_QC_LOCK not in disk
        card_json = (
            '{"appearance": ["' + _T2V_QC_LOCK + '"], "defects": [],'
            ' "exclusions": [], "music_intent": ""}'
        )
        needle = '"stage_state": {'
        assert disk.count(needle) >= 1
        disk = disk.replace(
            needle, '"stage_state": {"film_lock": ' + card_json + ", ", 1)
        session_file.write_text(disk, encoding="utf-8")
        detail = _approve(client, session_id, "mainstream_shot_review")
        assert len(_pending(detail, "mainstream_prompt_review")) == 1, detail
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{_pending(detail, 'mainstream_prompt_review')[0]['item_id']}/resolve",
            json={"decision": "approve"})
    assert resp.status_code == 422, resp.text
    assert "identity_break" in resp.json()["detail"]
    from minimax_h3_prompt.qc_gates import entry_shape_inputs
    prompts = [{"number": 1, "prompt": _PER_SHOT_REPLY}]
    table = "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella.\n"
    shape_t2v, _ = entry_shape_inputs(prompts, table, total_duration_s=4.0, director_t2v=True)
    shape_base, _ = entry_shape_inputs(prompts, table, total_duration_s=4.0)
    assert shape_t2v == "t2v_segment"
    assert shape_base == "base_segment"

