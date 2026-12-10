# fast-tier: excluded — 端到端桩用例带 ffmpeg 造件与多段后台 job，不属于秒级结构守卫
"""#386：i2v 多段的工作台全流程——先只写第 1 段、段首帧词审批/改、交图读图、再写后段。

判据全在 HTTP 面与盘上产物（ADR 0043「先图后词」）：

1. 阶段 2 只写第 1 段；段 2..N 的段首帧词**一次挂出**成待办，N=1 走原路径（直接把
   第 1 段送进视频待办）；
2. 段首帧词可逐段 approve（挂段图待办）或 revise（按段重出后再审）；
3. 交图复用 ``director_segment_image``，图落 ``director/assets/NN/start.*`` 并读图，
   全部段图齐了才写第 2..N 段词、才打包；
4. 段视频待办/判帧/续跑沿用原段循环；i2v 重跑第 1 段**只作废本段**，第 2 段仍算通过；
5. 打包出的 ``timeline.json`` 每段 ``genImage`` 指向自己的段首帧图（#387 的端到端补钉）。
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
from minimax_h3_prompt.director.firstframe import (
    firstframe_path,
    firstframe_revisions_path,
)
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
    director_comfy_output_root=lambda: Path("unused-comfy-output"),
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


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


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


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(model_factory, "build_chat_model", _NoModel())
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


def _create(client, *, duration: float) -> str:
    response = client.post("/api/v1/sessions", json={
        "mode": "director", "variant": "I2VA", "duration": duration,
        "style": "写实", "language": "Chinese", "plot": "雨夜街口的分段追逐",
        "director_mode": "i2v", "director_node_id": "node-i2v",
        "canvas": {"width": FILM_SIZE[0], "height": FILM_SIZE[1]},
    })
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def _to_stage2(client, session_id: str, *, start_image: bytes) -> dict:
    """阶段 1 → 审查通过 → 开场首帧交图 → 等阶段 2 停稳。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    detail = _wait_until(
        client, session_id, lambda body: _pending(body, "stage1_review"))
    review = _pending(detail, "stage1_review")[0]
    assert _resolve(client, session_id, review["item_id"], {"decision": "approve"}) is None

    detail = _wait_until(
        client, session_id, lambda body: _pending(body, "director_start_image"))
    todo = _pending(detail, "director_start_image")[0]
    asset = _upload(client, session_id, start_image, "opening.png")
    _resolve(client, session_id, todo["item_id"], {
        "decision": "submit_start_image", "start_asset_id": asset["asset_id"]})
    return _wait_idle(client, session_id)


def _submit_video(
    client, session_id: str, frames: int, name: str, tmp_path: Path,
) -> dict:
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    todo = _pending(detail, "segment_video")[0]
    path = tmp_path / f"{name}.mp4"
    fake_pipeline.write_director_segment_video(path, frames)
    asset = _upload(client, session_id, path.read_bytes(), path.name, media="video/mp4")
    _resolve(client, session_id, todo["item_id"], {"video_asset_id": asset["asset_id"]})
    return _wait_idle(client, session_id)


def _segment(detail: dict, index: int) -> dict:
    return next(row for row in detail["segments"] if row["index"] == index)


def test_fake_i2v_multi_firstframe_gate_images_pack_and_rerun_only_this_segment(
    fake_app, tmp_path,
):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=14.0)
        detail = _to_stage2(client, session_id, start_image=_png(1))
        directory = root / Path(session_id)

        # 1) 阶段 2 只写第 1 段；段 2 的首帧词已批量产出，挂的是一条审批待办。
        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "i2v"
        assert [segment.type for segment in plan.segments] == ["opening", "hard_cut"]
        assert segment_path(directory, 1).is_file()
        assert not segment_path(directory, 2).exists()
        assert firstframe_path(directory, 2).is_file()
        reviews = _pending(detail, "director_firstframe_review")
        assert len(reviews) == 1, detail["action_items"]
        assert reviews[0]["segment_index"] == 2
        assert not _pending(detail, "segment_video")
        assert not zip_path_for(directory).exists()
        assert detail["status"] == "awaiting_human"

        # 2) 审批通过只挂段图待办，不起任务、不写段 2、不打包。
        assert _resolve(
            client, session_id, reviews[0]["item_id"], {"decision": "approve"}) is None
        detail = _wait_idle(client, session_id)
        images = _pending(detail, "director_segment_image")
        assert len(images) == 1 and images[0]["segment_index"] == 2
        assert not segment_path(directory, 2).exists()
        assert not zip_path_for(directory).exists()

        # 3) 交段 2 首帧图：图落 assets/02/start，读图后才写段 2 并打包。
        image = _upload(client, session_id, _png(2), "cut.png")
        job = _resolve(client, session_id, images[0]["item_id"], {
            "decision": "submit_segment_image", "asset_id": image["asset_id"]})
        assert job is not None
        assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        assert (directory / "director" / "assets" / "02" / "start.png").is_file()
        assert segment_path(directory, 2).is_file()
        assert zip_path_for(directory).is_file()
        assert any(item["kind"] == "director_pack" for item in detail["artifacts"])
        # #387：端到端环里再钉一次「每段 genImage 指向自己的图」。两张上传图内容
        # 不同（_png(1) / _png(2)），第 2 段若挂到第 1 张上，插件会从错误的起点
        # 跑完整段——单元层已有断言，这里证明工作台真实打包路径没绕过它。
        timeline = json.loads(
            (pack_dir_for(directory) / "timeline.json").read_text(encoding="utf-8"))
        assert [row["genImage"]["imageFile"] for row in timeline["segments"]] == [
            "asset_groups/01/start.png", "asset_groups/02/start.png"]
        assert [row["imageFile"] for row in timeline["segments"]] == [
            "asset_groups/01/start.png", "asset_groups/02/start.png"]
        assert [row["continuityFromPrev"] for row in timeline["segments"]] == [
            False, False], "i2v 段间硬切：每段都关段间引导"
        assert (pack_dir_for(directory) / "asset_groups" / "01" / "start.png"
                ).read_bytes() == _png(1)
        assert (pack_dir_for(directory) / "asset_groups" / "02" / "start.png"
                ).read_bytes() == _png(2)
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 1

        # 4) 两段视频按声明帧数回交，段循环与单段路径同一套判据。
        detail = _submit_video(
            client, session_id, plan.segments[0].export_frames, "seg-01", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 2
        detail = _submit_video(
            client, session_id, plan.segments[1].export_frames, "seg-02", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        assert _segment(detail, 2)["status"] == "passed"
        assert _pending(detail, "director_delivery")

        # 5) 重跑第 1 段：i2v 段间零依赖，只作废本段；第 2 段仍是 passed。
        resp = client.post(f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert resp.status_code == 200, resp.text
        detail = _wait_idle(client, session_id)
        assert _segment(detail, 1)["status"] != "passed"
        assert _segment(detail, 2)["status"] == "passed"
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 1
        assert not _pending(detail, "director_delivery")

    events = [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()]
    types = [event["type"] for event in events]
    assert set(types) <= set(EVENT_TYPES)
    assert len(EVENT_TYPES) == 10
    assert "job.failed" not in types


def test_fake_i2v_multi_revising_one_firstframe_reopens_its_review(
    fake_app, tmp_path,
):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=14.0)
        detail = _to_stage2(client, session_id, start_image=_png(3))
        directory = root / Path(session_id)
        review = _pending(detail, "director_firstframe_review")[0]

        job = _resolve(client, session_id, review["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "frame", "text": "把黑伞换成红伞"}]})
        assert job is not None
        assert job["kind"] == "director_firstframe"
        assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        reviews = _pending(detail, "director_firstframe_review")
        assert len(reviews) == 1 and reviews[0]["segment_index"] == 2
        assert firstframe_revisions_path(directory).is_file()
        revised = firstframe_path(directory, 2).read_text(encoding="utf-8")
        assert "红伞" in revised
        # 只改第 2 段的词，段 2 的段词与打包都还没发生。
        assert not segment_path(directory, 2).exists()
        assert not zip_path_for(directory).exists()


def test_fake_i2v_three_segments_keep_other_reviews_when_one_image_returns(
    fake_app, tmp_path,
):
    """N≥3：给第 2 段交图触发阶段 2 续跑时，第 3 段**未审完的审批卡不能消失**。

    这正是一次「阶段 2 收尾挂待办」的幂等性：闸门只替换这次要重挂的段，其余段
    可能还在等用户审——`_finish_director_stage2_gate` 若整批清掉 pending 审批，
    第 3 段就会停在一个没有入口的 awaiting_human 上。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=30.0)
        detail = _to_stage2(client, session_id, start_image=_png(5))
        directory = root / Path(session_id)

        reviews = _pending(detail, "director_firstframe_review")
        assert [item["segment_index"] for item in reviews] == [2, 3]
        first = next(item for item in reviews if item["segment_index"] == 2)
        assert _resolve(
            client, session_id, first["item_id"], {"decision": "approve"}) is None
        detail = _wait_idle(client, session_id)
        image_item = next(
            item for item in _pending(detail, "director_segment_image")
            if item["segment_index"] == 2)

        image = _upload(client, session_id, _png(6), "cut-02.png")
        job = _resolve(client, session_id, image_item["item_id"], {
            "decision": "submit_segment_image", "asset_id": image["asset_id"]})
        assert job is not None
        assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 第 2 段已审批且已交图；第 3 段仍在等审——它的卡必须还在。
        reviews = _pending(detail, "director_firstframe_review")
        assert [item["segment_index"] for item in reviews] == [3], detail["action_items"]
        assert detail["status"] == "awaiting_human"
        # 第 3 段的图还没交：整片不打包、也不该写第 3 段词。
        assert not zip_path_for(directory).exists()
        assert not segment_path(directory, 3).exists()


def test_fake_i2v_single_segment_keeps_original_stage2_path(fake_app, tmp_path):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=4.0)
        detail = _to_stage2(client, session_id, start_image=_png(4))
        directory = root / Path(session_id)

        plan = read_plan_json(plan_path(directory))
        assert len(plan.segments) == 1
        assert segment_path(directory, 1).is_file()
        assert not _pending(detail, "director_firstframe_review")
        assert not _pending(detail, "director_segment_image")
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 1
        assert zip_path_for(directory).is_file()
