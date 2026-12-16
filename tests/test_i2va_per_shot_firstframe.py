"""base I2VA 逐镜首帧词与帧锚行归一化（2026-12-16 验收缺陷修复）。

钉的是真实验收里暴露的缺陷形态：旧流程整片只有根目录一份首帧词，其余镜没有
各自首帧提示词；逐镜写词请求不知道本镜变体与本镜首帧词，真实会话 11 镜混出了
错镜号、无锚行、T2VA 自述等互斥形态。用例分四层：
1. 归一/检查纯函数（唯一注入点，I2VA 注入恰好一行、T2VA 全剥、meta 自述剔除）；
2. QC POST 以 ``frame_variant`` 接锚行检查并阻断坏形态；
3. 节点层：base I2VA 每镜一条首帧请求（带本镜/邻镜行与锁定卡）、失败点名镜号、
   逐镜写词请求带本镜变体与本镜首帧词且不含他镜行；
4. 工作台桩管线闭环：产物只有逐镜 ``shots/firstframe-NN.md``、POST 锚行过、镜头审
   可「第 N 镜首帧重出」只动目标镜、非法入口 422。
"""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import qc_gates
from minimax_h3_prompt.agents import build_role_agents
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.config import Config
from minimax_h3_prompt.graph import nodes as nodes_module
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.graph.nodes import make_nodes
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.shot_frame_anchor import (
    apply_shot_frame_anchor,
    shot_first_frame_prompt,
    shot_frame_anchor_issues,
)
from minimax_h3_prompt.tools.h3_validator import (
    ALIGN_TEMPLATES,
    EDGE_STABILITY_SENTENCE,
)
from minimax_h3_prompt.user_revisions import classify_shot_frame_redo
from minimax_h3_prompt.workbench_store import (
    SHOT_FIRST_FRAME_PROMPT_KIND,
    shot_first_frame_prompt_name,
)
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

ANCHOR = ALIGN_TEMPLATES["I2VA"]


def _brief(variant: str = "I2VA") -> Brief:
    return Brief(mode="base", variant=variant, duration=4.0, plot="雨夜旧信")


_FRAME_BUNDLE_JSON = (
    '{"prompt_node_id": "187", "scene_anchor": "雨夜老城街口", '
    '"continuity_constraints": ["服装一致"], '
    '"first": [{"frame": "first", "model_family": "z_image", '
    '"positive_prompt": "雨夜旧信，人物居中，中景，冷蓝霓虹侧逆光", '
    '"composition": "中景，人物居中", "lighting": "冷蓝霓虹侧逆光", '
    '"scene_anchor": "雨夜老城街口"}], "last": []}'
)

_TABLE = (
    "[Shot 1] At 00:00.000, 女子撑伞走过石阶。\n"
    "[Shot 2] At 00:02.000, 男子立在渡口回望。"
)


def _bundle_entry(number: int, prompt: str = "雨夜旧信，人物居中") -> dict:
    return {
        "number": number,
        "bundle": {
            "prompt_node_id": "187", "scene_anchor": "雨夜老城街口",
            "continuity_constraints": [],
            "first": [{
                "frame": "first", "model_family": "z_image",
                "positive_prompt": prompt, "composition": "中景",
                "lighting": "侧逆光", "scene_anchor": "雨夜老城街口",
            }],
            "last": [],
        },
    }


# ---------------------------------------------------------------------------
# 1. 纯函数：归一器与检查器单一真源
# ---------------------------------------------------------------------------

def test_i2va_anchor_is_injected_once_and_meta_lines_are_stripped():
    dirty = (
        "**帧变体：I2VA（首帧参考）。**\n"
        "[Shot 1] At 00:00.000, a medium shot of the woman.\n"
        f"integrated_multimodal_description: {ANCHOR} At 00:00.000, ...\n"
        "（本镜为 T2VA：未给参考帧，故不写帧对齐行）\n"
        f"{EDGE_STABILITY_SENTENCE}\n"
    )
    cleaned = apply_shot_frame_anchor(dirty, "I2VA")
    lines = cleaned.splitlines()
    assert lines[0] == ANCHOR
    assert lines[1] == ""
    body = "\n".join(lines[2:])
    assert "a medium shot of the woman" in body
    assert EDGE_STABILITY_SENTENCE in body
    assert sum(1 for line in lines if "For the target video" in line) == 1
    assert "帧变体：" not in cleaned and "本镜为 T2VA" not in cleaned
    # 幂等：再归一一次逐字节不变
    assert apply_shot_frame_anchor(cleaned, "I2VA") == cleaned


def test_i2va_anchor_uses_this_shots_number_and_keeps_official_template():
    cleaned = apply_shot_frame_anchor(
        "For the target video, at 0.00 seconds into the target video, "
        "<Picture 1> (from [Shot 9]) is fully referenced.\n"
        "A busy street.\n",
        "I2VA")
    # 模型自写错镜号被剥，程序按模板给出正确镜号（请求请求第 2 镜时由外传号定）
    assert cleaned.startswith(ANCHOR + "\n\n")
    assert ALIGN_TEMPLATES["I2VA"] in cleaned
    assert "[Shot 9]" not in cleaned
    assert "A busy street." in cleaned


def test_t2va_strips_every_align_line_and_i2va_meta():
    dirty = (
        f"{ANCHOR}\n\n"
        "[Shot 1] At 00:00.000, a street.\n"
        f"{EDGE_STABILITY_SENTENCE}\n"
        "How the reference pictures align with the target video:\n"
        "（本镜为 T2VA：未给参考帧，故不写帧对齐行；…）\n"
        "【官方逐字符原文】\n" + EDGE_STABILITY_SENTENCE + "\n"
    )
    cleaned = apply_shot_frame_anchor(dirty, "T2VA")
    assert "For the target video" not in cleaned
    assert "How the reference pictures align" not in cleaned
    assert "本镜为 T2VA" not in cleaned
    assert "官方逐字符原文" not in cleaned
    assert "a street." in cleaned
    assert EDGE_STABILITY_SENTENCE in cleaned


def test_anchor_issue_checker_reds_on_each_forbidden_shape():
    good_i2va = f"{ANCHOR}\n\n[Shot 1] At 00:00.000, a street.\n"
    assert shot_frame_anchor_issues(good_i2va, "I2VA") == []

    assert shot_frame_anchor_issues("[Shot 1] At 00:00.000, a street.", "I2VA")
    wrong_num = good_i2va.replace("(from [Shot 1])", "(from [Shot 2])")
    assert any("镜号错误" in issue for issue in
               shot_frame_anchor_issues(wrong_num, "I2VA"))
    no_blank = ANCHOR + "\n[Shot 1] At 00:00.000, a street.\n"
    assert shot_frame_anchor_issues(no_blank, "I2VA")
    duplicated = good_i2va + "\n" + ANCHOR
    assert any("多行" in issue or "重复" in issue for issue in
               shot_frame_anchor_issues(duplicated, "I2VA"))
    with_meta = good_i2va + "\n帧变体：I2VA（首帧参考）。\n"
    assert shot_frame_anchor_issues(with_meta, "I2VA")

    good_t2va = "[Shot 1] At 00:00.000, a street.\n"
    assert shot_frame_anchor_issues(good_t2va, "T2VA") == []
    assert shot_frame_anchor_issues(good_t2va + ANCHOR, "T2VA")


def test_evaluate_post_frame_variant_blocks_bad_anchor_with_blocking_code():
    table = "[Shot 1] At 00:00.000, a medium shot of the woman walking.\n"
    base = (
        "integrated_multimodal_description:\n"
        "[Shot 1] At 00:00.000, a medium shot of the woman walking.\n\n"
        "overall_soundscape:\nRain.\n\n"
        "non_diegetic_music:\nN/A."
    )
    good_i2va = f"{ANCHOR}\n\n{base}"
    clean = qc_gates.evaluate_post(
        table, [{"number": 1, "prompt": good_i2va}],
        frame_variant="I2VA")
    assert not [i for i in clean.issues if i.code == qc_gates.CODE_FRAME_ANCHOR]

    missing = qc_gates.evaluate_post(
        table, [{"number": 1, "prompt": base}],
        frame_variant="I2VA")
    assert (1, qc_gates.CODE_FRAME_ANCHOR) in {
        (i.shot, i.code) for i in missing.issues if i.blocking is not None}
    assert missing.blocked is True

    t2va_dirty = qc_gates.evaluate_post(
        table, [{"number": 1, "prompt": good_i2va}],
        frame_variant="T2VA")
    assert (1, qc_gates.CODE_FRAME_ANCHOR) in {
        (i.shot, i.code) for i in t2va_dirty.issues}


# ---------------------------------------------------------------------------
# 2. 节点层：逐镜首帧词生成与逐镜写词输入
# ---------------------------------------------------------------------------

def test_i2va_frame_node_generates_one_first_frame_per_shot_with_context():
    model = DeterministicChatModel(
        replies={"frame_prompt_engineer": _FRAME_BUNDLE_JSON})
    brief = _brief("I2VA")
    agents = build_role_agents(
        model, brief.refs, brief.mode, brief.duration, brief.variant)
    nodes = make_nodes(agents, model, brief, Config())
    state = {
        "brief": brief, "script": "分场剧本", "character_design": "人物",
        "background_design": "背景", "prop_design": "道具",
        "art_design": "美术统筹", "visual_design": "细化",
        "shot_table": _TABLE,
        "film_lock": {"appearance": ["她穿米色风衣，手持黑色长柄伞"], "defects": []},
    }
    update = nodes["fl2va_frame_prompts"](state)
    bundles = update["shot_first_frame_bundles"]
    assert [entry["number"] for entry in bundles] == [1, 2]
    assert "fl2va_prompt_bundle" not in update
    assert len(model.requests) == 2
    reqs = model.requests
    # 两条并行请求各带本镜行，不互相合并；邻镜行只在首帧词请求里出现
    r1 = next(r for r in reqs if "第 1 镜" in r and "女子撑伞走过石阶" in r)
    r2 = next(r for r in reqs if "男子立在渡口回望" in r)
    assert "男子立在渡口回望" in r1      # 邻镜（后镜）行喂给第 1 镜
    assert "女子撑伞走过石阶" in r2      # 邻镜（前镜）行喂给第 2 镜
    assert "她穿米色风衣，手持黑色长柄伞" in r1
    assert "她穿米色风衣，手持黑色长柄伞" in r2


def test_i2va_frame_node_failure_names_the_shot_number():
    model = DeterministicChatModel(
        replies={"frame_prompt_engineer": "not json at all"})
    brief = _brief("I2VA")
    agents = build_role_agents(
        model, brief.refs, brief.mode, brief.duration, brief.variant)
    nodes = make_nodes(agents, model, brief, Config())
    state = {
        "brief": brief, "script": "分场剧本", "shot_table": "[Shot 1] 街口",
    }
    with pytest.raises(ValueError, match="第 1 镜首帧提示词生成失败"):
        nodes["fl2va_frame_prompts"](state)


def test_per_shot_request_carries_variant_and_own_first_frame_but_no_neighbor():
    brief = _brief("I2VA")
    state = {
        "director_brief": "导演阐述", "script": "声音事实",
        "shot_table": _TABLE,
        "shot_first_frame_bundles": [_bundle_entry(1, "第 1 镜开场画面锚点")],
    }
    state["brief"] = brief
    request = nodes_module._per_shot_request(
        state, brief, shot_number=1, row_text="[Shot 1] At 00:00.000, 女子。")
    assert "本镜变体" in request or "I2VA" in request
    assert "第 1 镜开场画面锚点" in request
    assert "男子立在渡口回望" not in request


def test_t2va_per_shot_request_has_no_first_frame_prompt():
    brief = _brief("T2VA")
    state = {
        "director_brief": "导演阐述", "script": "声音事实",
        "shot_table": _TABLE,
    }
    state["brief"] = brief
    request = nodes_module._per_shot_request(
        state, brief, shot_number=1, row_text="[Shot 1] At 00:00.000, 女子。")
    assert "第 1 镜开场画面锚点" not in request


def test_shot_first_frame_prompt_missing_raises_with_shot_number():
    with pytest.raises(ValueError, match="第 2 镜"):
        shot_first_frame_prompt(
            {"shot_first_frame_bundles": [_bundle_entry(1)]}, 2)


def test_new_state_key_is_declared_and_persisted_and_route_gate_is_narrow():
    """新 state 键必须在 LangGraph schema 与续跑白名单里同时在场，路线门只开 base I2VA。"""
    from minimax_h3_prompt.brief_parser import route_emits_per_shot_first_frames
    from minimax_h3_prompt.graph.state import PipelineState
    from minimax_h3_prompt.session_store import _STATE_KEYS

    assert "shot_first_frame_bundles" in PipelineState.__annotations__
    assert "shot_first_frame_bundles" in _STATE_KEYS
    assert route_emits_per_shot_first_frames(_brief("I2VA")) is True
    assert route_emits_per_shot_first_frames(_brief("T2VA")) is False
    assert route_emits_per_shot_first_frames(_brief("FL2VA")) is False
    ref_i2va = Brief(mode="ref", variant="I2VA", duration=4.0, plot="雨夜旧信")
    assert route_emits_per_shot_first_frames(ref_i2va) is False


# ---------------------------------------------------------------------------
# 3. 返工文本分类与工作台闭环（桩管线）
# ---------------------------------------------------------------------------

def test_classify_shot_frame_redo_only_accepts_single_shot_first_frame():
    assert classify_shot_frame_redo("第 2 镜首帧重出：光线暖一点") == 2
    assert classify_shot_frame_redo("第 1 镜首帧重掷") == 1
    assert classify_shot_frame_redo("第 2 镜尾帧重出") is None
    assert classify_shot_frame_redo("第 1 镜和第 2 镜首帧重出") is None
    assert classify_shot_frame_redo("第 2 镜：伞收慢一点") is None
    assert classify_shot_frame_redo("首帧重出") is None


RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"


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


def _advance(client: TestClient, session_id: str) -> dict:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _resolve(client: TestClient, session_id: str, kind: str, **payload):
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    pending = [i for i in detail["action_items"]
               if i["kind"] == kind and i["status"] == "pending"]
    assert len(pending) == 1, detail
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{pending[0]['item_id']}/resolve",
        json=payload)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    return tmp_path / "sessions"


def _create_session(client: TestClient, variant: str) -> str:
    resp = client.post("/api/v1/sessions", json={
        "mode": "base", "variant": variant, "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    })
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def test_fake_i2va_first_frame_per_shot_to_anchor_post_and_targeted_redo(workbench):
    app = create_app(sessions_root=workbench, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create_session(client, "I2VA")
        detail = _advance(client, session_id)
        names = {item["name"]: item["kind"] for item in detail["artifacts"]}
        assert names.get(shot_first_frame_prompt_name(1)) == (
            SHOT_FIRST_FRAME_PROMPT_KIND)
        assert names.get(shot_first_frame_prompt_name(2)) == (
            SHOT_FIRST_FRAME_PROMPT_KIND)
        # 根首帧文件不再写：旧单份入口与新逐镜入口同时在场会互相矛盾
        assert "first-frame-prompt.md" not in names
        ff1 = client.get(
            f"/api/v1/artifacts/{session_id}/shots/firstframe-01.md/content").text
        ff2 = client.get(
            f"/api/v1/artifacts/{session_id}/shots/firstframe-02.md/content").text
        assert "第 1 镜" in ff1 and "第 2 镜" in ff2
        assert "第 2 镜" not in ff1 and "第 1 镜" not in ff2

        # 镜头审通过 → 逐镜词落盘且首行是官方 I2VA 锚行，POST 不报 frame_anchor
        approved = _resolve(
            client, session_id, "mainstream_shot_review", decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        shot1 = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text
        shot2 = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-02.md/content").text
        assert shot1.splitlines()[0] == ANCHOR
        assert shot2.splitlines()[0] == ANCHOR
        assert shot1.splitlines()[1] == ""
        assert shot2.splitlines()[1] == ""
        detail_after = client.get(f"/api/v1/sessions/{session_id}").json()
        assert any(i["kind"] == "mainstream_prompt_review"
                   and i["status"] == "pending" for i in detail_after["action_items"])
        state_path = Path(workbench, session_id, SESSION_FILENAME)
        disk = state_path.read_text(encoding="utf-8")
        assert "frame_anchor" not in disk

        # 回到镜头审前的场景：删掉已落逐镜词后重测「镜头审里第 2 镜首帧重出」。
        # 真实业务流程里用户是在镜头审卡上点修订（approve 前）；这里直接走
        # 既有入口前先验证非法场景 422，再做合法重出。
    # 非法场景：词终审后（post 门）提「第 2 镜首帧重出」必须 422
    with workbench_client(app) as client:
        resp = _resolve(
            client, session_id, "mainstream_prompt_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜首帧重出：把光调暖"}])
        assert resp.status_code == 422, resp.text
        assert "镜头审" in resp.json()["detail"]

    # 重新建一个 I2VA 会话验合法镜头审重出，避免受上一个会话状态影响
    with workbench_client(app) as client:
        redo_id = _create_session(client, "I2VA")
        _advance(client, redo_id)
        before_one = client.get(
            f"/api/v1/artifacts/{redo_id}/shots/firstframe-01.md/content").text
        before_two = client.get(
            f"/api/v1/artifacts/{redo_id}/shots/firstframe-02.md/content").text
        # 多镜同轮 422
        multi = _resolve(
            client, redo_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame",
                        "text": "第 1 镜首帧重出：换构图；第 2 镜首帧重出：换光"}])
        assert multi.status_code == 422, multi.text
        # 混轮 422
        mixed = _resolve(
            client, redo_id, "mainstream_shot_review", decision="revise",
            revisions=[
                {"layer": "frame", "text": "第 2 镜首帧重出：把光调暖"},
                {"layer": "frame", "text": "第 1 镜：伞收慢一点"},
            ])
        assert mixed.status_code == 422, mixed.text
        # 合法：只重出第 2 镜首帧词，第 1 镜逐字节不变，仍停镜头审
        ok = _resolve(
            client, redo_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜首帧重出：把光调暖"}])
        assert ok.status_code == 202, ok.text
        _wait_job(client, redo_id, ok.json()["job_id"])
        after_one = client.get(
            f"/api/v1/artifacts/{redo_id}/shots/firstframe-01.md/content").text
        after_two = client.get(
            f"/api/v1/artifacts/{redo_id}/shots/firstframe-02.md/content").text
        detail_redo = client.get(f"/api/v1/sessions/{redo_id}").json()
        pending = [i["kind"] for i in detail_redo["action_items"]
                   if i["status"] == "pending"]
        assert after_one == before_one
        assert after_two != before_two and "把光调暖" in after_two
        assert pending == ["mainstream_shot_review"]


def test_fake_t2va_rejects_shot_first_frame_redo_at_shot_review(workbench):
    app = create_app(sessions_root=workbench, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create_session(client, "T2VA")
        _advance(client, session_id)
        resp = _resolve(
            client, session_id, "mainstream_shot_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜首帧重出：把光调暖"}])
        assert resp.status_code == 422, resp.text
        assert "I2VA" in resp.json()["detail"]
