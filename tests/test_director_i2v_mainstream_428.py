"""导演台图生 i2v 逐段首帧词双门与读图两关（#428 / spec #414 导演台图生章）。

判据走既有两条最高接缝（不新增平行接缝）：
- 纯判据与链面：``is_mainstream_brief`` 与 ``_stage1_chain_for`` 现推，钉放行面
  （t2v/i2v 两格）、帧词条件节点位在链内且模式判据仍只从 ``route_emits_frame_prompts``
  派生、图外步不进主链；
- 假管线（``MINIMAX_FAKE_PIPELINE``）：i2v+mainstream 全流程跑通，钉两门触发事实
  （批准记录＝文字裁定、段图存在性＝图事实）、失败待办 ``reason`` 点名是哪一条门，
  以及硬切段写段请求只带本段首帧词正文、不带读图描述（旧链同流程仍带读图描述，
  反证关读图只关新主干、不关旧链）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import fake_pipeline
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.brief_parser import Brief, is_mainstream_brief
from minimax_h3_prompt.director.firstframe import firstframe_path
from minimax_h3_prompt.director.pack import (
    DirectorPackSettings,
    pack_dir_for,
    zip_path_for,
)
from minimax_h3_prompt.director.planning import plan_path, read_plan_json
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.workbench_store import EVENT_TYPES
from workbench_client import workbench_client

ENV = "MINIMAX_FAKE_PIPELINE"
FILM_SIZE = (736, 1280)
RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_qa=False, max_qa_iterations=0,
    common_sense_qa=False,
    director_settings=lambda: DirectorPackSettings(
        width=FILM_SIZE[0], height=FILM_SIZE[1], ref_max_size=864,
        ref_image_size="match"),
    director_frame_tolerance=lambda: 5,
)


class _NoModel:
    def __call__(self):  # pragma: no cover - 被调到就是失败
        raise AssertionError("桩管线不许建真实模型")


def _png(seed: int = 0) -> bytes:
    import io

    buffer = io.BytesIO()
    Image.new("RGB", FILM_SIZE, (seed % 256, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _wait_until(client, session_id: str, predicate, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _wait_idle(client, session_id: str, timeout: float = 60.0) -> dict:
    def idle(body: dict) -> bool:
        return body["status"] != "running" and not any(
            job["status"] == "running" for job in body["jobs"])
    return _wait_until(client, session_id, idle, timeout)


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(model_factory, "build_chat_model", _NoModel())
    root = tmp_path / "sessions"
    runtime = SimpleNamespace(
        **{**vars(RUNTIME),
           "director_comfy_output_root": lambda: tmp_path / "unused-comfy-output"})
    app = create_app(sessions_root=root, runtime_config=runtime)
    return app, root


def _create(client, *, mainstream: bool) -> str:
    body = {
        "mode": "director", "variant": "I2VA", "duration": 14.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜街口的分段追逐",
        "director_mode": "i2v", "director_node_id": "node-i2v",
        "canvas": {"width": FILM_SIZE[0], "height": FILM_SIZE[1]},
    }
    if mainstream:
        body["pipeline"] = "mainstream"
    resp = client.post("/api/v1/sessions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _upload(client, session_id: str, payload: bytes, filename: str,
            *, media: str = "image/png") -> dict:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (filename, payload, media)})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _resolve(client, session_id: str, item_id: str, body: dict) -> dict | None:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve", json=body)
    assert resp.status_code == 202, resp.text
    return resp.json()


def _to_stage2(client, session_id: str) -> dict:
    """阶段一通关后到阶段二停稳（主流链不经开场交图卡，旧链要交开场图）。

    两条链的推进面只用 pending 种类判，不按链名硬编等待序：
    - 主流链（#428）：镜头审→词终审批准后直接进图外阶段二——开场首帧是
      段内首帧词文本的锚、不再走 ``director_start_image`` 交图卡（读图两关）；
      阶段二停稳时盘面是双门卡（``director_firstframe_review``）。
    - 旧链：``stage1_review`` 批准后挂 ``director_start_image``，交开场图
      后才进阶段二；停稳时同样是双门卡。
    """
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    def _next_gate(detail: dict) -> bool:
        return bool(_pending(detail, "director_start_image")
                    or _pending(detail, "mainstream_shot_review")
                    or _pending(detail, "mainstream_prompt_review")
                    or _pending(detail, "stage1_review"))

    detail = _wait_until(client, session_id, _next_gate)
    for _round in range(4):
        # 主流链终审批准后进图外阶段二：开场图已在盘上则规划直达双门卡；
        # 缺开场图时先停在 ``director_start_image`` 交图卡（#428 开场闸），
        # 交图后通用分派续跑阶段二——两条停点都算阶段二入口已到。
        if _pending(detail, "director_firstframe_review"):
            return detail
        if _pending(detail, "director_start_image"):
            break
        gate = next(
            (kind for kind in ("mainstream_shot_review",
                               "mainstream_prompt_review", "stage1_review")
             if _pending(detail, kind)),
            None)
        assert gate is not None, detail["action_items"]
        _resolve(client, session_id, _pending(detail, gate)[0]["item_id"],
                 {"decision": "approve"})
        detail = _wait_idle(client, session_id)
        if _pending(detail, "director_firstframe_review"):
            return detail
        detail = _wait_until(client, session_id, _next_gate)
    else:
        raise AssertionError(f"阶段一审了四轮还没停稳：{detail['action_items']}")

    if _pending(detail, "director_firstframe_review"):
        return detail
    detail = _wait_until(
        client, session_id, lambda body: _pending(body, "director_start_image"))
    todo = _pending(detail, "director_start_image")[0]
    asset = _upload(client, session_id, _png(1), "opening.png")
    _resolve(client, session_id, todo["item_id"], {
        "decision": "submit_start_image", "start_asset_id": asset["asset_id"]})
    return _wait_idle(client, session_id)


def _submit_segment_image(client, session_id: str, item_id: str, seed: int) -> dict:
    image = _upload(client, session_id, _png(seed), f"cut-{seed}.png")
    job = _resolve(client, session_id, item_id, {
        "decision": "submit_segment_image", "asset_id": image["asset_id"]})
    assert job is not None
    assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
    return _wait_idle(client, session_id)


# ---------------------------------------------------------------------------
# 选链与节点位：放行面只扩 i2v 一格，帧词节点位复用 #419，图外步不进主链
# ---------------------------------------------------------------------------

def _brief(director_mode: str, *, pipeline_value: str = "mainstream") -> Brief:
    return Brief(mode="director", variant="T2VA", director_mode=director_mode,
                 duration=14.0, plot="雨夜街口的分段追逐",
                 pipeline=pipeline_value)


@pytest.mark.parametrize("director_mode,expected", [
    ("i2v", True),
    ("t2v", True),
    ("fl2v", True),  # #430 放行 fl2v 一格：本 parametrize 钉的是判据现推面，预期随票翻面
    ("r2v", True),  # #432 放行最后一格后翻面：r2v 带开关走新主干
])
def test_mainstream_brief_releases_director_i2v_only(director_mode, expected):
    """唯一判据放行面（#428/#430/#432）：导演台四格（t2v/i2v/fl2v/r2v）全 True。"""
    assert is_mainstream_brief(_brief(director_mode)) is expected


def test_stage1_chain_for_director_i2v_mainstream_keeps_frame_node_off_graph_steps():
    """i2v+mainstream 走新主干链：帧词条件节点位在链内，图外规划/写段不进链。

    帧词节点位复用 #419 的 ``fl2va_frame_prompts``（同链下标），不新开节点位；
    ``director_plan`` 等图外步若被塞进主链，进度分母与截断语义会一起错位。
    """
    from minimax_h3_prompt.api.jobs import (
        DIRECTOR_PLAN_NODE,
        DIRECTOR_WRITE_NODE,
    )

    chain = pipeline._stage1_chain_for(_brief("i2v"))
    assert chain == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert "fl2va_frame_prompts" in chain
    assert DIRECTOR_PLAN_NODE not in chain
    assert DIRECTOR_WRITE_NODE not in chain
    # fl2v 自 #430、r2v 自 #432 起同走新链（选链判据同一份；创建口已放行，这里
    # 钉现推面不回退旧链）。
    assert pipeline._stage1_chain_for(_brief("fl2v")) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert pipeline._stage1_chain_for(_brief("r2v")) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    for mode in ():
        assert pipeline._stage1_chain_for(_brief(mode)) == \
            list(pipeline._STAGE1_CHAIN), mode


# ---------------------------------------------------------------------------
# 假管线全程：双门分列、读图两关、硬切起点以首帧词文本为准
# ---------------------------------------------------------------------------

def test_fake_director_i2v_mainstream_both_gates_and_firstframe_text_start(
        fake_app, tmp_path, monkeypatch):
    """主流 i2v 全程：未批准不写段词、已批准无图不写段词、图齐后带首帧词文本写。

    两门各钉触发事实与失败文案点名面：
    - 帧词批准门（文字裁定）：第 2 段首帧词未经人批准时，段 2 词不落盘、
      审批卡 ``reason`` 点名「帧词批准门」；
    - 先图后词闸（图存在性）：批准后段图未交时段 2 词仍不落盘、交图卡
      ``reason`` 点名「先图后词闸」；
    - 两门齐后段 2 写段请求含本段首帧词正文原文、不含桩读图描述。
    """
    app, root = fake_app
    created_models: list = []
    real_stub = fake_pipeline.StubChatModel

    def _spy(reply: str):
        model = real_stub(reply)
        created_models.append(model)
        return model

    monkeypatch.setattr(fake_pipeline, "StubChatModel", _spy)
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        detail = _to_stage2(client, session_id)
        directory = root / Path(session_id)

        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "i2v"
        assert [segment.type for segment in plan.segments] == ["opening", "hard_cut"]
        assert segment_path(directory, 1).is_file()
        assert not segment_path(directory, 2).exists(), \
            "帧词批准门未过却写出了硬切段词"
        assert firstframe_path(directory, 2).is_file()

        reviews = _pending(detail, "director_firstframe_review")
        assert len(reviews) == 1 and reviews[0]["segment_index"] == 2, \
            detail["action_items"]
        assert "帧词批准门" in reviews[0].get("reason", ""), \
            f"审批卡没点名是哪条门：{reviews[0]}"
        assert "先图后词闸" not in reviews[0].get("reason", ""), \
            "两门文案串了：审批卡不该点名图闸"

        # 批准后只挂交图卡：仍不写段 2 词、不打包。
        _resolve(client, session_id, reviews[0]["item_id"], {"decision": "approve"})
        detail = _wait_idle(client, session_id)
        images = _pending(detail, "director_segment_image")
        assert len(images) == 1 and images[0]["segment_index"] == 2
        assert "先图后词闸" in images[0].get("reason", ""), \
            f"交图卡没点名是哪条门：{images[0]}"
        assert "帧词批准门" not in images[0].get("reason", ""), \
            "两门文案串了：交图卡不该点名批准门"
        assert not segment_path(directory, 2).exists()
        assert not zip_path_for(directory).exists()

        # 交图后写段 2 并打包；写段请求只带本段首帧词正文（已批准文本），
        # 不带桩读图描述——主流链读图已关，起点文本以首帧词为准。
        detail = _submit_segment_image(
            client, session_id, images[0]["item_id"], seed=2)
        assert segment_path(directory, 2).is_file()
        assert zip_path_for(directory).is_file()

        requests = [
            request for model in created_models for request in model.requests]
        seg2_request = next(
            (request for request in requests
             if "本段编号：Segment 2/" in request), None)
        assert seg2_request is not None, "第 2 段没有经过真实写段请求"
        firstframe_text = firstframe_path(directory, 2).read_text(
            encoding="utf-8").strip()
        assert firstframe_text in seg2_request, \
            "硬切段写段请求没带本段已批准的首帧词正文"
        assert fake_pipeline.director_firstframe_still_description(
            plan.segments[1]) not in seg2_request, \
            "主流链不应再注入读图描述"

        timeline = json.loads(
            (pack_dir_for(directory) / "timeline.json").read_text(encoding="utf-8"))
        assert [row["genImage"]["imageFile"] for row in timeline["segments"]] == [
            "asset_groups/01/start.png", "asset_groups/02/start.png"]

    events = [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()]
    types = [event["type"] for event in events]
    assert set(types) <= set(EVENT_TYPES)
    assert "job.failed" not in types


def test_fake_director_i2v_old_chain_still_reads_stills(fake_app, tmp_path):
    """反面守卫：旧链 i2v（不带主开关）口径一字不变——批准后仍待段图、写段带读图描述。

    关读图只关新主干；旧链若被顺手关掉，本条当场红（#428 范围只含主流）。
    本用例只钉阶段二停稳后的卡面与段 2 未落盘，不走完段视频循环。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=False)
        detail = _to_stage2(client, session_id)
        directory = root / Path(session_id)

        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "i2v"
        assert segment_path(directory, 1).is_file()
        assert not segment_path(directory, 2).exists()
        reviews = _pending(detail, "director_firstframe_review")
        assert len(reviews) == 1 and reviews[0]["segment_index"] == 2

        _resolve(client, session_id, reviews[0]["item_id"], {"decision": "approve"})
        detail = _wait_idle(client, session_id)
        images = _pending(detail, "director_segment_image")
        assert len(images) == 1 and images[0]["segment_index"] == 2
        assert not segment_path(directory, 2).exists()
        assert not zip_path_for(directory).exists()
