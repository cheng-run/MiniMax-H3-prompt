"""整片根帧词改词入口（#452）：导演台 i2v/fl2v 走终审卡单帧重出。

判据走真 LangGraph / 真落盘 / 真校验器（模型桩接在 ``model_factory`` 缝上）：
1. 路线矩阵 ``root_frame_redo_frames`` 是入口与前端提示的共同真源——base FL2VA 双帧、
   base L2VA 仅尾帧、base I2VA（逐镜首帧词）无根帧词、导演台 i2v 仅首帧、fl2v 双帧、
   t2v/r2v 与 ref 无根帧词。
2. director fl2v 词终审 revise「尾帧重出：…」：只换根 ``last-frame-prompt.md``，
   根 ``first-frame-prompt.md`` 与逐镜词逐字节不变，重挂词终审卡，帧节点恰一次。
3. director i2v 词终审 revise「首帧重出：…」：只换根 ``first-frame-prompt.md``，
   无尾帧文件；误写「尾帧重出」在决议入口 422 点名当前可用帧。
4. 失败回滚：帧节点失败时 job failed、原根帧词与逐镜词逐字节保留，不写台账。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import jobs as jobs_module
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.brief_parser import Brief, root_frame_redo_frames
from minimax_h3_prompt.director.pack import DirectorPackSettings
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME, load_session
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=1,
    director_settings=lambda: DirectorPackSettings(
        width=736, height=1280, ref_max_size=864, ref_image_size="match"),
    director_comfy_output_root=lambda: Path("unused-comfy-output"),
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


def _director_body(director_mode: str) -> dict:
    return {
        "mode": "director",
        "plot": "雨夜街口的追逐",
        "duration": 4.0,
        "director_mode": director_mode,
        "director_node_id": "node-452",
        "canvases": {},
    }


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
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"会话没有在 {timeout}s 内停下：{session_id}")


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _resolve(client, session_id: str, kind: str, **payload):
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    pending = _pending(detail, kind)
    assert len(pending) == 1, detail
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{pending[0]['item_id']}/resolve",
        json=payload)


def _advance_to_prompt_review(client, session_id: str) -> None:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    job = _wait_job(client, session_id, started.json()["job_id"])
    assert job["status"] == "succeeded", job
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    assert len(_pending(detail, "mainstream_shot_review")) == 1, detail
    approved = _resolve(client, session_id, "mainstream_shot_review",
                        decision="approve")
    assert approved.status_code == 202, approved.text
    job2 = _wait_job(client, session_id, approved.json()["job_id"])
    assert job2["status"] == "succeeded", job2
    detail = _wait_idle(client, session_id)
    assert len(_pending(detail, "mainstream_prompt_review")) == 1, detail


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "frame_prompt_engineer": _frame_bundle_json("首帧首稿标记", "尾帧首稿标记"),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _create(client, director_mode: str) -> str:
    resp = client.post("/api/v1/sessions", json=_director_body(director_mode))
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _artifact(client, session_id: str, name: str) -> str:
    resp = client.get(f"/api/v1/artifacts/{session_id}/{name}/content")
    assert resp.status_code == 200, resp.text
    return resp.text


# ---------------------------------------------------------------------------
# 1. 路线矩阵（纯函数）：入口与前端提示的共同真源
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("brief", "expected"),
    [
        (Brief(mode="base", variant="FL2VA"), ("first", "last")),
        (Brief(mode="base", variant="L2VA"), ("last",)),
        # base I2VA 走逐镜首帧词（shots/firstframe-NN.md），根文件已退役，不给根帧重出。
        (Brief(mode="base", variant="I2VA"), ()),
        (Brief(mode="base", variant="T2VA"), ()),
        (Brief(mode="director", variant="T2VA", director_mode="fl2v"),
         ("first", "last")),
        (Brief(mode="director", variant="T2VA", director_mode="i2v"), ("first",)),
        (Brief(mode="director", variant="T2VA", director_mode="t2v"), ()),
        (Brief(mode="director", variant="T2VA", director_mode="r2v"), ()),
        # ref 不走整片根帧词路线。
        (Brief(mode="ref", variant="FL2VA"), ()),
    ],
)
def test_root_frame_redo_frames_matrix(brief, expected):
    assert root_frame_redo_frames(brief) == expected


def _frontend_root_frame_redo_matrix() -> dict:
    """读前端提示矩阵的唯一数据源（#437 复审：组件从这份 JSON 取，不再手抄）。"""
    path = (Path(__file__).resolve().parents[1]
            / "frontend/src/features/sessions/rootFrameRedoFrames.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _frontend_root_frame_redo_frames(raw: dict, variant: str, director_mode: str) -> tuple[str, ...]:
    """按前端 `rootFrameRedoFrames` 的分流规则复算，供跨端 parity 对照。"""
    mode = (director_mode or "").strip().lower()
    if mode in raw["director"]:
        return tuple(raw["director"][mode])
    normalized = (variant or "").strip().upper()
    return tuple(raw["base"].get(normalized, ()))


def test_frontend_root_frame_redo_matrix_matches_backend():
    """#437 复审：前端提示矩阵与后端判据必须逐项同值——改任一端都会红。"""
    raw = _frontend_root_frame_redo_matrix()
    cases = [
        ("FL2VA", "", Brief(mode="base", variant="FL2VA")),
        ("L2VA", "", Brief(mode="base", variant="L2VA")),
        ("I2VA", "", Brief(mode="base", variant="I2VA")),
        ("T2VA", "", Brief(mode="base", variant="T2VA")),
        ("T2VA", "fl2v", Brief(mode="director", variant="T2VA", director_mode="fl2v")),
        ("T2VA", "i2v", Brief(mode="director", variant="T2VA", director_mode="i2v")),
        ("T2VA", "t2v", Brief(mode="director", variant="T2VA", director_mode="t2v")),
        ("T2VA", "r2v", Brief(mode="director", variant="T2VA", director_mode="r2v")),
        # 导演台未知模式回落按变体判（前端原行为），T2VA 两边同为空。
        ("T2VA", "other", Brief(mode="director", variant="T2VA", director_mode="other")),
    ]
    for variant, director_mode, brief in cases:
        frontend = _frontend_root_frame_redo_frames(raw, variant, director_mode)
        backend = root_frame_redo_frames(brief)
        assert frontend == backend, (
            f"前端矩阵与后端不一致（variant={variant!r}, director_mode={director_mode!r}）："
            f"前端 {frontend} ≠ 后端 {backend}"
        )
    # 组件必须真的从这份 JSON 取矩阵：若改回内联字面量，parity 断言测的是死文件。
    vue = (Path(__file__).resolve().parents[1]
           / "frontend/src/features/sessions/MainstreamPromptReviewCard.vue").read_text(
               encoding="utf-8")
    assert "rootFrameRedoFrames.json" in vue
    assert "return ['first', 'last']" not in vue


# ---------------------------------------------------------------------------
# 2. 真实路径：导演台 fl2v 尾帧重出
# ---------------------------------------------------------------------------


def test_director_fl2v_tailframe_redo_replaces_only_last_root_prompt(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "fl2v")
        _advance_to_prompt_review(client, session_id)

        first_before = _artifact(client, session_id, "first-frame-prompt.md")
        last_before = _artifact(client, session_id, "last-frame-prompt.md")
        shot_before = _artifact(client, session_id, "shots/shot-01.md")
        assert "尾帧首稿标记" in last_before
        calls_before = list(model.calls)

        new_json = json.loads(_frame_bundle_json(
            "首帧重出稿不应落盘", "尾帧重出标记"))
        new_json["first"]["positive_prompt"] = (
            "雨夜老城街口，首帧重出稿不应落盘，中景，冷蓝霓虹侧逆光")
        model.replies["frame_prompt_engineer"] = json.dumps(
            new_json, ensure_ascii=False)

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：把结尾改成她在旧楼门前回望"}])
        assert revised.status_code == 202, revised.text
        job = _wait_job(client, session_id, revised.json()["job_id"])
        assert job["status"] == "succeeded", job

        first_after = _artifact(client, session_id, "first-frame-prompt.md")
        last_after = _artifact(client, session_id, "last-frame-prompt.md")
        shot_after = _artifact(client, session_id, "shots/shot-01.md")
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        frames_log = Path(root, session_id, "frame-rounds.jsonl")
        log_text = frames_log.read_text(encoding="utf-8") if frames_log.exists() else ""

    assert "尾帧重出标记" in last_after
    assert last_after != last_before
    assert first_after == first_before  # 另一帧逐字节不动（单帧合并口结构保证）
    assert "首帧重出稿不应落盘" not in first_after
    assert shot_after == shot_before  # 不重写任何逐镜词
    pending_kinds = [i["kind"] for i in detail["action_items"]
                     if i["status"] == "pending"]
    assert pending_kinds == ["mainstream_prompt_review"]
    new_calls = model.calls[len(calls_before):]
    assert new_calls.count("frame_prompt_engineer") == 1
    assert new_calls.count("per_shot_writer") == 0
    assert "尾帧重出" in log_text


# ---------------------------------------------------------------------------
# 3. 真实路径：导演台 i2v 首帧重出 + 尾帧拒绝
# ---------------------------------------------------------------------------


def test_director_i2v_firstframe_redo_replaces_only_root_first_prompt(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        _advance_to_prompt_review(client, session_id)

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        artifact_names = {a["name"] for a in detail["artifacts"]}
        assert "first-frame-prompt.md" in artifact_names
        assert "last-frame-prompt.md" not in artifact_names
        first_before = _artifact(client, session_id, "first-frame-prompt.md")
        shot_before = _artifact(client, session_id, "shots/shot-01.md")
        assert "首帧首稿标记" in first_before
        calls_before = list(model.calls)

        new_json = json.loads(_frame_bundle_json(
            "首帧重出标记", "尾帧重出稿不应落盘"))
        model.replies["frame_prompt_engineer"] = json.dumps(
            new_json, ensure_ascii=False)

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "首帧重出：把开场改成她站在旧楼门前"}])
        assert revised.status_code == 202, revised.text
        job = _wait_job(client, session_id, revised.json()["job_id"])
        assert job["status"] == "succeeded", job

        first_after = _artifact(client, session_id, "first-frame-prompt.md")
        shot_after = _artifact(client, session_id, "shots/shot-01.md")
        detail_after = client.get(f"/api/v1/sessions/{session_id}").json()

    assert "首帧重出标记" in first_after
    assert first_after != first_before
    assert "尾帧重出稿不应落盘" not in first_after
    assert shot_after == shot_before
    assert "last-frame-prompt.md" not in {
        a["name"] for a in detail_after["artifacts"]}
    pending_kinds = [i["kind"] for i in detail_after["action_items"]
                     if i["status"] == "pending"]
    assert pending_kinds == ["mainstream_prompt_review"]
    new_calls = model.calls[len(calls_before):]
    assert new_calls.count("frame_prompt_engineer") == 1
    assert new_calls.count("per_shot_writer") == 0


def test_director_i2v_rejects_tailframe_redo_and_keeps_card_pending(workbench):
    app, model, _root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        _advance_to_prompt_review(client, session_id)

        resp = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：改成她走出画面"}])

        assert resp.status_code == 422, resp.text
        detail_text = resp.json().get("detail") or ""
        assert "尾帧" in detail_text
        assert "首帧" in detail_text
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert len(_pending(detail, "mainstream_prompt_review")) == 1


# ---------------------------------------------------------------------------
# 3b. 桩路径：导演台 fl2v 根帧词改词与真实同源（#452 修桩 bundle 变体口径）
# ---------------------------------------------------------------------------


def test_fake_director_fl2v_root_frame_redo_replaces_only_last(workbench, monkeypatch):
    monkeypatch.setenv("MINIMAX_FAKE_PIPELINE", "1")
    _app, _model, root = workbench
    # 桩路径不建模型；用同一数据根重建 app 让 JobRunner 读到桩开关。
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create(client, "fl2v")
        _advance_to_prompt_review(client, session_id)

        first_before = _artifact(client, session_id, "first-frame-prompt.md")
        last_before = _artifact(client, session_id, "last-frame-prompt.md")
        shot_before = _artifact(client, session_id, "shots/shot-01.md")
        assert "第 1 稿" in last_before

        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "尾帧重出：结尾停在旧楼门前回望"}])
        assert revised.status_code == 202, revised.text
        job = _wait_job(client, session_id, revised.json()["job_id"])
        assert job["status"] == "succeeded", job

        first_after = _artifact(client, session_id, "first-frame-prompt.md")
        last_after = _artifact(client, session_id, "last-frame-prompt.md")
        shot_after = _artifact(client, session_id, "shots/shot-01.md")
        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert last_after != last_before
    assert "第 2 稿" in last_after
    assert first_after == first_before  # 合并只换点名帧
    assert shot_after == shot_before
    pending_kinds = [i["kind"] for i in detail["action_items"]
                     if i["status"] == "pending"]
    assert pending_kinds == ["mainstream_prompt_review"]


# ---------------------------------------------------------------------------
# 4. 失败回滚：帧节点失败保留原根帧词与逐镜词
# ---------------------------------------------------------------------------


def test_director_fl2v_frame_redo_failure_keeps_original_root_prompts(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "fl2v")
        _advance_to_prompt_review(client, session_id)

        first_before = _artifact(client, session_id, "first-frame-prompt.md")
        last_before = _artifact(client, session_id, "last-frame-prompt.md")
        shot_before = _artifact(client, session_id, "shots/shot-01.md")
        session_file = Path(root, session_id, SESSION_FILENAME)
        disk_before = json.loads(session_file.read_text(encoding="utf-8"))

        # 帧节点回复非法 JSON → 重试也失败 → 续段 job 失败。
        model.replies["frame_prompt_engineer"] = "这不是 JSON，也不是帧包"
        revised = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="revise",
            revisions=[{"layer": "frame",
                        "text": "首帧重出：把开场改成她站在旧楼门前"}])
        assert revised.status_code == 202, revised.text
        job = _wait_job(client, session_id, revised.json()["job_id"])
        detail_after = client.get(f"/api/v1/sessions/{session_id}").json()

        first_after = _artifact(client, session_id, "first-frame-prompt.md")
        last_after = _artifact(client, session_id, "last-frame-prompt.md")
        shot_after = _artifact(client, session_id, "shots/shot-01.md")
        disk_after = json.loads(session_file.read_text(encoding="utf-8"))
        frames_log = Path(root, session_id, "frame-rounds.jsonl")

    assert job["status"] == "failed"
    assert "单帧定向重出" in str(job.get("detail") or "")
    assert detail_after["status"] == "failed"
    assert first_after == first_before
    assert last_after == last_before
    assert shot_after == shot_before
    assert load_session(Path(root, session_id)) is not None
    # 失败不写盘：帧包与报告沿用上一轮快照，不记帧轮次台账。
    assert disk_after["stage_state"]["fl2va_prompt_bundle"] == \
        disk_before["stage_state"]["fl2va_prompt_bundle"]
    assert disk_after["stage_state"].get("qc_reports") == \
        disk_before["stage_state"].get("qc_reports")
    assert not frames_log.exists()
