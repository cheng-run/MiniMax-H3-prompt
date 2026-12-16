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
    # 缓存根故意不在这里写：它必须按用例 ``tmp_path`` 锚成绝对路径，由 ``fake_app``
    # fixture 逐用例注入（复审 S3，相对路径会在主树/仓库根留残留）。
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


def _png_landscape() -> bytes:
    """与成片画幅（竖 736×1280）比例不符的横图：拿来触发段首帧图的画幅核对。"""
    import io

    buffer = io.BytesIO()
    Image.new("RGB", (FILM_SIZE[1], FILM_SIZE[0]), (90, 40, 40)).save(
        buffer, format="PNG")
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
    # 缓存根锚到本用例 tmp_path 的绝对路径（复审 S3）：用模块级 RUNTIME 的相对路径
    # ``unused-comfy-output`` 会让造件与级联删除都落在主树/仓库根，跑完留残留。
    runtime = SimpleNamespace(
        **{**vars(RUNTIME),
           "director_comfy_output_root": lambda: tmp_path / "unused-comfy-output"})
    app = create_app(sessions_root=root, runtime_config=runtime)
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
    """阶段 1 → 审查通过 → 开场首帧交图 → 等阶段 2 停稳。

    #435 翻面（本棒 #438）：导演台 i2v 阶段 1 闸门改统一两卡（镜头审→词终审），
    旧 ``stage1_review`` 单卡同步决议（返回 None）已删——两卡逐张批（异步
    ``mainstream_continue`` job），批完第二卡才转阶段 2 并挂开场交图卡。
    """
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "mainstream_shot_review"))
    review = _pending(detail, "mainstream_shot_review")[0]
    assert _resolve(client, session_id, review["item_id"],
                    {"decision": "approve"}) is not None
    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "mainstream_prompt_review"))
    review2 = _pending(detail, "mainstream_prompt_review")[0]
    assert _resolve(client, session_id, review2["item_id"],
                    {"decision": "approve"}) is not None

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
    fake_app, tmp_path, monkeypatch,
):
    app, root = fake_app
    # #379 复审 B：i2v 多段的完整写段走真实 ``write_director_segments`` + StubChatModel。
    # 截获桩实例才能读到「请求进模型那一刻」的正文，断言第 2 段的写段请求带了本段
    # 读图描述与累积修订。
    created_models: list = []
    real_stub = fake_pipeline.StubChatModel

    def _spy(reply: str):
        model = real_stub(reply)
        created_models.append(model)
        return model

    monkeypatch.setattr(fake_pipeline, "StubChatModel", _spy)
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
        #    先把一条阶段 1 累积修订写进会话（白名单键 ``user_revisions``）——第 2 段
        #    的写段请求必须带上它（ADR 0043 决定 5 / 父 spec US14）。
        from minimax_h3_prompt.session_store import load_session

        reloaded = load_session(directory)
        reloaded.stage_state["user_revisions"] = [
            {"round": 1, "layer": "frame", "text": "把窗外的雨改成雪"}]
        reloaded.save()

        image = _upload(client, session_id, _png(2), "cut.png")
        job = _resolve(client, session_id, images[0]["item_id"], {
            "decision": "submit_segment_image", "asset_id": image["asset_id"]})
        assert job is not None
        assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        # 画幅相符（736×1280 对成片 736×1280）：待办上不该有超差警告（spec #379 US18）。
        resolved_image = next(
            row for row in detail["action_items"]
            if row["item_id"] == images[0]["item_id"])
        assert resolved_image["reason"] == "", "画幅相符却写了警告"
        # #428 翻面（本棒 #438）：统一链 i2v 读图已关，硬切段起点文本以本段
        # 已批准的首帧词正文为准（不再是段首帧图的读图描述）；累积修订仍同在。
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
            "主流链读图已关：写段请求不该再注入段首帧图读图描述"
        assert "把窗外的雨改成雪" in seg2_request, \
            "第 2 段写段请求没带阶段 1 累积修订"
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


def test_fake_i2v_multi_feedback_rewrite_only_invalidates_this_segment(
    fake_app, tmp_path, monkeypatch,
):
    """#397：i2v 带意见改词只废本段——下游通过行与缓存不动（与空意见同源级联）。

    改词走 ``api.jobs.build_chat_model`` 接缝换桩模型（合格正文，过真实校验器与
    真实打包器）；级联断言走盘上缓存与账本，不测内部调用顺序。
    """
    from minimax_h3_prompt.api import jobs as jobs_module
    from minimax_h3_prompt.director import ledger as director_ledger
    from minimax_h3_prompt.ref_segments import (
        SEGMENT_EVENT_REWRITE,
        read_segment_ledger,
    )

    app, root = fake_app
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))
    with workbench_client(app) as client:
        session_id = _create(client, duration=14.0)
        detail = _to_stage2(client, session_id, start_image=_png(11))
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        review = _pending(detail, "director_firstframe_review")[0]
        assert _resolve(
            client, session_id, review["item_id"], {"decision": "approve"}) is None
        detail = _wait_idle(client, session_id)
        image_item = _pending(detail, "director_segment_image")[0]
        image = _upload(client, session_id, _png(12), "cut.png")
        job = _resolve(client, session_id, image_item["item_id"], {
            "decision": "submit_segment_image", "asset_id": image["asset_id"]})
        assert job is not None
        assert _wait_job(client, session_id, job["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        assert zip_path_for(directory).is_file()

        # 两段都通过（ i2v 两段各 107 帧）。
        detail = _submit_video(
            client, session_id, plan.segments[0].export_frames, "rw-01", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        detail = _submit_video(
            client, session_id, plan.segments[1].export_frames, "rw-02", tmp_path)
        assert _segment(detail, 2)["status"] == "passed"

        # 造两段缓存：第 1 段改词后应删、第 2 段（下游）必须留。
        # 缓存根走运行时同一配置口拼：与删除件定位的目录同源，不另编一处路径；
        # 根锚到 tmp_path 绝对路径，与 ``fake_app`` 注入的 runtime 逐字一致（复审 S3）。
        from minimax_h3_prompt.director import cache as director_cache

        cache_root = director_cache.cache_dir(
            tmp_path / "unused-comfy-output", "", "node-i2v")
        cache_root.mkdir(parents=True, exist_ok=True)
        planted = {}
        for segment in (1, 2):
            files = []
            for suffix in (".frames.mkv", ".meta.json"):
                path = cache_root / f"seg_{segment - 1:04d}{suffix}"
                path.write_bytes(f"cache-{segment}".encode("utf-8"))
                files.append(path)
            planted[segment] = files
        before_seg2 = segment_path(directory, 2).read_bytes()

        resp = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen",
            json={"feedback": "画面太糊，雨丝细节看不出来"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["kind"] == "director_rewrite"
        assert _wait_job(
            client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # i2v 只废本段：第 1 段回 pending→等视频，第 2 段仍 passed、缓存与段词不动。
        assert _segment(detail, 1)["status"] == "waiting_video"
        assert _segment(detail, 2)["status"] == "passed"
        assert all(not path.exists() for path in planted[1])
        assert all(path.is_file() for path in planted[2])
        assert segment_path(directory, 2).read_bytes() == before_seg2
        rows = director_ledger.read_director_rows(directory)
        assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [1]
        assert sorted(director_ledger.passed_director_rows(directory)) == [2]
        rewrites = read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE)
        assert len(rewrites) == 1 and rewrites[0]["segment"] == 1
        assert rewrites[0]["feedback"] == "画面太糊，雨丝细节看不出来"
        assert "grey trench coat" in segment_path(
            directory, 1).read_text(encoding="utf-8")

        # #394 真实验收补挂：改词时第 2 段已在 waiting_video（有 pending 待办）—
        # 收尾 ``_drop`` 按 >= 改词段滤掉它的待办、段行却不回 pending 时，入口会
        # 永久消失。本用例续跑到第 1 段交回新视频通过后，步进机须给第 2 段补挂
        # （当前段 waiting_video 且无其 pending 待办 → WAIT_VIDEO 补挂分支）。
        # 真实形态是三段表：第 1 段已交视频通过、第 2 段正等视频时改第 1 段——
        # 本用例盘面上第 2 段已 passed，待办本就不存在，故此处仅断言续跑后第 2 段
        # 仍 passed、不被误挂待办（级联口径不回退）。
        detail = _submit_video(
            client, session_id, plan.segments[0].declared_frames, "rw-01b", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        detail = _wait_idle(client, session_id)
        assert _segment(detail, 2)["status"] == "passed"
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == []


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


def _approve_firstframe_review(client, session_id: str) -> dict:
    """`_to_stage2` 之后（两段 i2v）审批第 2 段首帧词，拿到段图待办后的会话详情。"""
    detail = _wait_until(
        client, session_id, lambda body: _pending(body, "director_firstframe_review"))
    review = _pending(detail, "director_firstframe_review")[0]
    assert review["segment_index"] == 2
    assert _resolve(client, session_id, review["item_id"], {"decision": "approve"}) is None
    detail = _wait_idle(client, session_id)
    assert _pending(detail, "director_segment_image")
    return detail


def test_fake_i2v_segment_image_aspect_mismatch_needs_explicit_confirmation(
    fake_app, tmp_path,
):
    """段首帧图的画幅核对（spec #379 US18）：比例超差先 409，确认后才收下。

    与开场首帧同口径：上传时 200 不拦（用户可能有意用这个比例），只在**决议**这一步
    要求显式的 ``confirm_aspect_mismatch``；拒绝时待办仍 pending、盘上不落图。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=14.0)
        _to_stage2(client, session_id, start_image=_png(7))
        detail = _approve_firstframe_review(client, session_id)
        item = _pending(detail, "director_segment_image")[0]
        directory = root / Path(session_id)

        landscape = _upload(client, session_id, _png_landscape(), "wide.png")
        url = (f"/api/v1/sessions/{session_id}/action-items/"
               f"{item['item_id']}/resolve")

        refused = client.post(url, json={
            "decision": "submit_segment_image", "asset_id": landscape["asset_id"]})
        assert refused.status_code == 409, refused.text
        assert refused.headers["content-type"].startswith("application/problem+json")
        assert refused.json()["code"] == "aspect_mismatch_unconfirmed"
        assert "第 2 段" in refused.json()["detail"]
        # 拒绝不许把待办悄悄决议掉，也不许把这张图落到 assets/02。
        assert _pending(
            client.get(f"/api/v1/sessions/{session_id}").json(),
            "director_segment_image")
        assert not (directory / "director" / "assets" / "02" / "start.png").exists()

        accepted = client.post(url, json={
            "decision": "submit_segment_image", "asset_id": landscape["asset_id"],
            "confirm_aspect_mismatch": True})
        assert accepted.status_code == 202, accepted.text
        assert _wait_job(
            client, session_id, accepted.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        resolved = next(
            row for row in detail["action_items"] if row["item_id"] == item["item_id"])
        # 警告要有地方可读：落待办 reason，并点名段号与两边数值。
        assert "第 2 段" in resolved["reason"]
        assert "736×1280" in resolved["reason"]
        assert (directory / "director" / "assets" / "02" / "start.png").is_file()



def test_fake_i2v_rewrite_rehangs_downstream_waiting_video_todo(
    fake_app, tmp_path, monkeypatch,
):
    """#394 真实验收：第 1 段已通过、第 2 段正等视频时改第 1 段——改完第 2 段的
    视频待办必须补挂回来（收尾 ``_drop`` 按 ``>= 改词段`` 滤掉下游未决待办，
    段行却仍 waiting_video；步进机 WAIT_VIDEO 补挂分支据此重挂）。

    桩管线三段表（duration=30）走「先图后词」全链到第 1 段通过、第 2 段等视频。
    """
    from minimax_h3_prompt.api import jobs as jobs_module

    app, root = fake_app
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))
    with workbench_client(app) as client:
        session_id = _create(client, duration=30.0)
        detail = _to_stage2(client, session_id, start_image=_png(21))
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        assert len(plan.segments) == 3

        # 审批第 2、3 段首帧词并交图（打包后段循环停在第 1 段等视频）。
        for seg_index in (2, 3):
            detail = _wait_until(
                client, session_id,
                lambda body, si=seg_index: [
                    item for item in _pending(body, "director_firstframe_review")
                    if item["segment_index"] == si])
            review = _pending(detail, "director_firstframe_review")[0]
            assert _resolve(
                client, session_id, review["item_id"], {"decision": "approve"}) is None
            detail = _wait_idle(client, session_id)
            image_item = next(
                item for item in _pending(detail, "director_segment_image")
                if item["segment_index"] == seg_index)
            image = _upload(client, session_id, _png(20 + seg_index), f"cut-{seg_index}.png")
            job = _resolve(client, session_id, image_item["item_id"], {
                "decision": "submit_segment_image", "asset_id": image["asset_id"]})
            assert job is not None
            assert _wait_job(
                client, session_id, job["job_id"])["status"] == "succeeded"
            detail = _wait_idle(client, session_id)

        # 第 1 段交视频通过；第 2 段进 waiting_video、待办在位——改词现场。
        detail = _submit_video(
            client, session_id, plan.segments[0].export_frames, "rh-01", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        assert _segment(detail, 2)["status"] == "waiting_video"
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == [2]

        # 改第 1 段：i2v 只废本段；第 2 段行不变、待办被收尾滤掉后须补挂回来。
        resp = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen",
            json={"feedback": "画面太糊，雨丝细节看不出来"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["kind"] == "director_rewrite"
        assert _wait_job(
            client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        assert _segment(detail, 1)["status"] == "waiting_video"
        # 第 2 段段行不变（i2v 只废本段），它的视频待办已被收尾滤掉——盘面即
        # #394 真实验收当场（waiting_video 无待办）；补挂发生在第 1 段通过后的
        # 下一次段任务步进里。
        assert _segment(detail, 2)["status"] == "waiting_video"
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == [1]

        # 第 1 段交回新视频通过后，第 2 段补挂待办必须在位（入口不丢）。
        detail = _submit_video(
            client, session_id, plan.segments[0].declared_frames, "rh-01b", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        detail = _wait_idle(client, session_id)
        assert _segment(detail, 2)["status"] == "waiting_video"
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == [2]


def test_fake_i2v_startup_reconcile_rehangs_stranded_waiting_video_todo(
    fake_app, tmp_path, monkeypatch,
):
    """#394 真实验收死局：改词收尾滤掉下游待办后、段 job 已跑完，会话停在
    ``awaiting_human`` 无 pending 待办——进程重启时启动对账按步进判定补挂回来。

    段 job 步进补挂（上一条用例）只在后续段 job 跑起来时触发；真实现场第 5 段
    交回通过后段 job 已空收尾（事件 176），第 6 段待办永不长回来。启动对账是
    这种盘面唯一的合法唤醒点：只对无 pending 待办的等待态动作，有待办时不动。

    桩链三段表走到「第 1 段通过、第 2 段等视频待办在位」，再经存储层 mutate
    手工摘掉第 2 段待办复刻死局盘面，关客户端重起同根 app（lifespan 跑对账）。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, duration=30.0)
        detail = _to_stage2(client, session_id, start_image=_png(21))
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        assert len(plan.segments) == 3

        for seg_index in (2, 3):
            detail = _wait_until(
                client, session_id,
                lambda body, si=seg_index: [
                    item for item in _pending(body, "director_firstframe_review")
                    if item["segment_index"] == si])
            review = _pending(detail, "director_firstframe_review")[0]
            assert _resolve(
                client, session_id, review["item_id"], {"decision": "approve"}) is None
            detail = _wait_idle(client, session_id)
            image_item = next(
                item for item in _pending(detail, "director_segment_image")
                if item["segment_index"] == seg_index)
            image = _upload(client, session_id, _png(20 + seg_index), f"cut-{seg_index}.png")
            job = _resolve(client, session_id, image_item["item_id"], {
                "decision": "submit_segment_image", "asset_id": image["asset_id"]})
            assert job is not None
            assert _wait_job(
                client, session_id, job["job_id"])["status"] == "succeeded"
            detail = _wait_idle(client, session_id)

        detail = _submit_video(
            client, session_id, plan.segments[0].export_frames, "rh2-01", tmp_path)
        assert _segment(detail, 1)["status"] == "passed"
        assert _segment(detail, 2)["status"] == "waiting_video"
        stranded = _pending(detail, "segment_video")
        assert [item["segment_index"] for item in stranded] == [2]

        # 复刻死局：把第 2 段待办摘掉（resolve 成 cancelled），会话保持
        # awaiting_human——与真实现场「改词收尾滤掉 + 段 job 空收尾后停稳」同盘面。
        from minimax_h3_prompt.workbench_store import WorkbenchSessionStore

        store = WorkbenchSessionStore(root)

        def _strand(current) -> dict:
            items = []
            for item in current.action_items:
                row = item.model_dump(mode="json")
                if row["item_id"] == stranded[0]["item_id"]:
                    row["status"] = "cancelled"
                items.append(row)
            return {"action_items": items}

        store.mutate(session_id, _strand)
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["status"] == "awaiting_human"
        assert _pending(detail, "segment_video") == []

    # 重起进程：lifespan 对账应把第 2 段待办补挂回来（入口恢复）。
    restarted = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(restarted) as client:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert _segment(detail, 2)["status"] == "waiting_video"
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == [2]
        events = (root / Path(session_id) / "events.jsonl").read_text(
            encoding="utf-8").splitlines()
        created = [json.loads(line) for line in events
                   if json.loads(line).get("type") == "action_item.created"]
        last = created[-1]
        assert last["payload"]["kind"] == "segment_video"
        assert last["payload"]["segment_index"] == 2
        assert last.get("job_id") is None
