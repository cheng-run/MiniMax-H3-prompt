"""导演台 fl2v 打包验收面、两档重出与换图三档（#431 / spec #414 导演台首尾帧章）。

判据走既有最高接缝（不新增平行接缝）：

- 打包验收面：假管线全程到打包停稳后查 zip——只带开场段双图（start 必带、
  end 仅段目录显式给时），多段尾帧槽包内为空（其余段无媒体），删开场图后
  打包当场点名报错（缺开场图才报错）；report 点名尾帧槽由用户在导演台 UI 挂。
- 两档重出：段首帧词 revise（#386 作业既有）与段尾帧词 revise（本票新接）各走
  一遍——记意见进按段账、专用作业重出、重挂审批卡，他段词文件逐字节不动，
  桩文带本段修订回显；真实 redo_tailframe_prompt 走 StubLLM 直调单测钉语义。
- 换图三档：专用端点 POST /sessions/{id}/director/image-swap 三档共用——
  半径双向钉（作废段新鲜 pending 审批卡＋段行非 passed＋作废账行，未动段逐字
  不变＋zip 挂新图字节），准入拒绝（同内容 422、非 fl2v 409、无尾帧槽 422）。
  终点链可达性只验到「链条动起来」一跳（seg2 补写＋尾帧重产停在审批卡），
  全片终点走通不在本票承诺内（见用例 docstring 的越权假设注记）。

真实模型与真实会话盘面归协调会话在主树跑（本文件只用假管线验到缓存/事件层）。
"""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import fake_pipeline
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director.firstframe import firstframe_path
from minimax_h3_prompt.director.pack import (
    DirectorPackSettings,
    end_still,
    film_end_still,
    prepare_director_pack,
    zip_path_for,
)
from minimax_h3_prompt.director.planning import plan_path, read_plan_json
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.director.tailframe import (
    tailframe_path,
    tailframe_revisions_for,
)
from minimax_h3_prompt.graph import pipeline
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


def _create(client, *, mainstream: bool = True, director_mode: str = "fl2v") -> str:
    body = {
        "mode": "director", "variant": "I2VA", "duration": 14.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜街口的首尾帧追逐",
        "director_mode": director_mode, "director_node_id": "node-fl2v",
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
    """阶段一通关后到阶段二停稳（口径与 #430 同：只按 pending 种类判等待序）。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    def _next_gate(detail: dict) -> bool:
        return bool(_pending(detail, "director_start_image")
                    or _pending(detail, "mainstream_shot_review")
                    or _pending(detail, "mainstream_prompt_review")
                    or _pending(detail, "stage1_review"))

    _stage2_cards = ("director_firstframe_review", "director_tailframe_review",
                     "director_segment_image", "segment_video")

    def _at_stage2(detail: dict) -> bool:
        return any(_pending(detail, kind) for kind in _stage2_cards)

    detail = _wait_until(client, session_id, _next_gate)
    for _round in range(6):
        if _at_stage2(detail):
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
        if _at_stage2(detail):
            return detail
        if _pending(detail, "director_start_image"):
            break
        detail = _wait_until(client, session_id, _next_gate)
    else:
        raise AssertionError(f"阶段一审了六轮还没停稳：{detail['action_items']}")

    if _at_stage2(detail):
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


def _submit_segment_video(client, session_id: str, directory: Path,
                          plan, number: int) -> dict:
    """交第 number 段成片（假 MP4＋video_asset_id 决议，口径与 #430 同源）。"""
    segment = next(s for s in plan.segments if s.index == number)
    video_path = directory.parent / f"seg{number}-video.mp4"
    fake_pipeline.write_director_segment_video(video_path, segment.export_frames)
    video = _upload(
        client, session_id, video_path.read_bytes(),
        f"seg{number}-video.mp4", media="video/mp4")
    detail = _wait_until(
        client, session_id,
        lambda body: any(item["segment_index"] == number
                         for item in _pending(body, "segment_video")))
    todo = next(item for item in _pending(detail, "segment_video")
                if item["segment_index"] == number)
    _resolve(client, session_id, todo["item_id"],
             {"video_asset_id": video["asset_id"]})
    return _wait_idle(client, session_id)


def _pass_seg2_firstframe(client, session_id: str, directory: Path,
                          plan) -> dict:
    """seg1 成片 → seg2 首帧审批准 → 交段图，停在 seg2 尾帧审卡上。"""
    detail = _submit_segment_video(client, session_id, directory, plan, 1)
    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "director_firstframe_review"))
    review = next(item for item in _pending(detail, "director_firstframe_review")
                  if item["segment_index"] == 2)
    _resolve(client, session_id, review["item_id"], {"decision": "approve"})
    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "director_segment_image"))
    image = next(item for item in _pending(detail, "director_segment_image")
                 if item["segment_index"] == 2)
    return _submit_segment_image(client, session_id, image["item_id"], seed=2)


def _drive_seg2_to_video_card(client, session_id: str, directory: Path,
                              plan) -> dict:
    """停在 seg2 等视频（尾帧审已批准、段词已补写）——与 #430 全程同一条线。"""
    detail = _pass_seg2_firstframe(client, session_id, directory, plan)
    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "director_tailframe_review"))
    tail = next(item for item in _pending(detail, "director_tailframe_review")
                if item["segment_index"] == 2)
    _resolve(client, session_id, tail["item_id"], {"decision": "approve"})
    return _wait_until(
        client, session_id,
        lambda body: segment_path(directory, 2).is_file()
        and bool(_pending(body, "segment_video")))


def _pack_zip_members(directory: Path) -> dict[str, bytes]:
    zpath = zip_path_for(directory)
    assert zpath.is_file(), f"导演包 zip 不在：{zpath}"
    with zipfile.ZipFile(zpath) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _all_passed(client, session_id: str, directory: Path, plan) -> dict:
    """三段全 passed（交付卡挂出）——换图三档的起点盘面。"""
    detail = _submit_segment_video(client, session_id, directory, plan, 2)
    # seg3 是 ending：无全片终帧时段循环先产尾帧词再审（主流双批门第二道）。
    detail = _wait_until(
        client, session_id,
        lambda body: _pending(body, "director_tailframe_review")
        or _pending(body, "segment_video"))
    tail = _pending(detail, "director_tailframe_review")
    if tail:
        _resolve(client, session_id, tail[0]["item_id"], {"decision": "approve"})
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "segment_video"))
    detail = _submit_segment_video(client, session_id, directory, plan, 3)
    return _wait_until(
        client, session_id,
        lambda body: all(row["status"] == "passed" for row in body["segments"]))


def _image_swap(client, session_id: str, payload: dict, *, expect: int = 200):
    resp = client.post(
        f"/api/v1/sessions/{session_id}/director/image-swap", json=payload)
    assert resp.status_code == expect, resp.text
    return resp


# ---------------------------------------------------------------------------
# 交付面 1：fl2v 打包验收面（只带开场段双图、余槽为空、缺开场图才报错）
# ---------------------------------------------------------------------------

def test_fl2v_pack_carries_only_opening_media(fake_app, tmp_path):
    """打包验收面（#431 交付面1）：只带开场段双图，多段尾帧槽包内为空。

    桩规划三段（opening/camera_cut/ending），开场交图时只给 start、不给 end：
    zip 里只有 asset_groups/01/start.png 一件媒体，其余段无媒体；report
    点名尾帧槽由用户在导演台 UI 挂。删开场图后 prepare_director_pack 当场
    点名报错——「缺开场图才报错」的反面（有图不多带）与正面（缺图必红）双向钉。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        assert [s.type for s in plan.segments] == [
            "opening", "camera_cut", "ending"]

        # 验收面要用真打包口：无 zip 时 prepare_director_pack 现场拼包
        # （假管线下段 2 运动词未写——打包器要求每段都有段词，先把 seg2 补上
        # 桩文再打：验收面问的是「包里带什么图」，不是双批门）。
        seg2 = segment_path(directory, 2)
        if not seg2.is_file():
            seg2.write_text(
                fake_pipeline.director_segment_prompt(
                    plan, plan.segments[1]) + "\n",
                encoding="utf-8")
        settings = DirectorPackSettings(
            width=FILM_SIZE[0], height=FILM_SIZE[1], ref_max_size=864,
            ref_image_size="match")
        job, report = prepare_director_pack(
            directory, plan, settings=settings)
        members = _pack_zip_members(directory)
        media_members = sorted(
            name for name in members
            if name.startswith("asset_groups/")
            and name.rsplit(".", 1)[-1].lower() in ("png", "jpg", "jpeg", "webp"))
        assert media_members == ["asset_groups/01/start.png"], media_members
        # 包内媒体字节是开场原图（_png(1)），没有第二张图冒充进来。
        assert members["asset_groups/01/start.png"] == _png(1)
        assert "导演台 UI" in report, "report 没点名尾帧槽由用户在导演台 UI 挂"
        for packed in job.segments:
            if packed.index == 1:
                assert packed.start_image is not None
            else:
                assert packed.start_image is None and packed.end_image is None, \
                    f"第 {packed.index} 段不该带媒体（验收面只带开场段）"

        # 反面：删开场图后打包当场点名报错（缺开场图才报错这半也咬住）。
        opening_start = directory / "director" / "assets" / "01" / "start.png"
        assert opening_start.is_file()
        opening_start.unlink()
        with pytest.raises(ValueError, match="开场首帧"):
            prepare_director_pack(directory, plan, settings=settings)


# ---------------------------------------------------------------------------
# 交付面 2：两档按段重出（首帧既有作业补主流面、尾帧本票新建）
# ---------------------------------------------------------------------------

def test_fl2v_tailframe_redo_rewrites_only_owner_segment(fake_app, tmp_path):
    """尾帧词重出（#431 第 2 档）：revise 记账到专用作业重出到重挂审批卡。

    seg2 尾帧审卡上以 revise＋意见决议：意见进尾帧按段账（layer=frame），
    作业重出 seg2 尾帧词（桩文后附本段修订回显），收尾重挂一张新的
    director_tailframe_review pending；seg1/seg3 段词与 seg2 首帧词
    逐字节不动——重出只系本段一档词，这是「按段」的全部语义。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))

        detail = _pass_seg2_firstframe(client, session_id, directory, plan)
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_tailframe_review"))
        tail = next(item for item in _pending(detail, "director_tailframe_review")
                    if item["segment_index"] == 2)

        untouched = {
            "seg1": segment_path(directory, 1).read_bytes(),
            "seg3": segment_path(directory, 3).read_bytes(),
            "first2": firstframe_path(directory, 2).read_bytes(),
        }
        opinion = "终点画面改成回望镜头：人物转身幅度加大"
        _resolve(client, session_id, tail["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "frame", "text": opinion}],
        })
        # 重出收尾直接重挂尾帧审 pending（本票作业收尾形态）。
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_tailframe_review"))
        fresh = [item for item in _pending(detail, "director_tailframe_review")
                 if item["segment_index"] == 2]
        assert len(fresh) == 1, detail["action_items"]
        assert fresh[0]["item_id"] != tail["item_id"], "重出后应是新卡不是旧卡复活"
        assert "请再审" in fresh[0].get("reason", ""), \
            f"重出卡没点名请再审：{fresh[0]}"
        # 意见进账、桩文带回显、他段逐字未动。
        assert [r["text"] for r in tailframe_revisions_for(directory, 2)] == [opinion]
        assert opinion in tailframe_path(directory, 2).read_text(encoding="utf-8")
        for key, path in (("seg1", segment_path(directory, 1)),
                          ("seg3", segment_path(directory, 3)),
                          ("first2", firstframe_path(directory, 2))):
            assert path.read_bytes() == untouched[key], f"{key} 被重出波及"


def test_fl2v_firstframe_redo_rewrites_only_owner_segment(fake_app, tmp_path):
    """首帧词重出在主流 fl2v 的可达面（#431 补守卫）：revise到重出到重挂卡。

    #386 的首帧重出作业在主流 fl2v 没有端到端守卫（#430 只验 approve 面）——
    本条钉：seg2 首帧审卡上 revise 记意见进首帧账，作业重出 seg2 首帧词
    （桩文带修订回显），收尾重挂首帧审 pending；seg1/seg3 段词不动。
    """
    from minimax_h3_prompt.director.firstframe import firstframe_revisions_for

    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        detail = _submit_segment_video(client, session_id, directory, plan, 1)
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_firstframe_review"))
        review = next(item for item in _pending(detail, "director_firstframe_review")
                      if item["segment_index"] == 2)

        untouched = {
            "seg1": segment_path(directory, 1).read_bytes(),
            "seg3": segment_path(directory, 3).read_bytes(),
        }
        opinion = "首帧画面改成雨幕分层：远景灯牌虚化"
        _resolve(client, session_id, review["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "frame", "text": opinion}],
        })
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_firstframe_review"))
        fresh = [item for item in _pending(detail, "director_firstframe_review")
                 if item["segment_index"] == 2]
        assert len(fresh) == 1, detail["action_items"]
        assert fresh[0]["item_id"] != review["item_id"]
        assert [r["text"] for r in firstframe_revisions_for(directory, 2)] == [opinion]
        assert opinion in firstframe_path(directory, 2).read_text(encoding="utf-8")
        for key, path in (("seg1", segment_path(directory, 1)),
                          ("seg3", segment_path(directory, 3))):
            assert path.read_bytes() == untouched[key], f"{key} 被重出波及"


def test_redo_tailframe_prompt_keeps_baseline_and_history(tmp_path):
    """真实 redo_tailframe_prompt 语义（#431）：底稿带入、轮次推进、留痕齐。

    桩路径（假管线）只验「作业接线动了哪一段」；本条直调真实函数钉账本语义：
    底稿＝盘上现行尾帧词（上一版正确部分保留）、修订块每条必现、sidecar 历史
    保留上一版 sha256（替换不丢证）。扰动面：把修订块或底稿块摘掉任一，用例即红。
    """
    from langchain_core.messages import AIMessage

    from minimax_h3_prompt.director import tailframe as tf
    from minimax_h3_prompt.director.frame_meta import (
        read_frame_meta,
        write_frame_meta,
    )
    from minimax_h3_prompt.director.frames import (
        DirectorPlan, DirectorSegment, give_images_for, is_guided,
    )

    def _seg(index: int, stype: str):
        return DirectorSegment(
            index=index, type=stype, guided=is_guided(stype),
            start_frame=0, end_frame=107, declared_frames=107,
            export_frames=107, summary="段剧情", end_hook="落定画面：转身",
            give_images=give_images_for(stype, "fl2v"))

    plan = DirectorPlan(mode="fl2v", total_frames=107,
                        segments=(_seg(2, "camera_cut"),))
    segment = plan.segments[0]
    session_dir = tmp_path / "GEN431"
    session_dir.mkdir(parents=True)
    # 盘上现行尾帧词（底稿）＋上一版 sidecar（sha256 历史的来源）。
    baseline = (
        "### 变换指令\n以这张输入图为参考：镜头落在平视中景，人物由正面转为背面站立。"
        "起点地标现在在身后，人物脚下是积水地面，玻璃门在正前方。\n"
        "\n### 保留项声明\n保持灰色风衣与雨夜街道不变。\n"
        "\n### 锁死清单\n- 灰色风衣\n")
    tf.tailframe_path(session_dir, 2).parent.mkdir(parents=True, exist_ok=True)
    tf.tailframe_path(session_dir, 2).write_text(baseline, encoding="utf-8")
    write_frame_meta(
        tf.tailframe_path(session_dir, 2),
        {"prompt_sha256": "0" * 64, "model": "old-model",
         "revision_round": 0})

    tf.add_tailframe_revision(session_dir, 2, "终点改成回望镜头")
    tf.add_tailframe_revision(session_dir, 2, "雨幕再密一层")

    class _StubLLM:
        def __init__(self): self.requests = []

        def invoke(self, request, config=None):
            self.requests.append(str(request))
            return AIMessage(content=(
                "### 变换指令\n以这张输入图为参考：镜头落在平视中景，人物由正面转为回望姿态。"
                "人物面朝镜头方向转身，脚下是积水地面，玻璃门在正前方。\n"
                "\n### 保留项声明\n保持灰色风衣与雨夜街道不变。\n"
                "\n### 锁死清单\n- 灰色风衣\n"))

    llm = _StubLLM()
    written = tf.redo_tailframe_prompt(
        segment, mode="fl2v", llm=llm, session_dir=session_dir,
        start_frame_description="已批首帧词文本：雨夜老城街口，撑黑伞的成年女性。",
        segment_prompt="integrated_multimodal_description: 段词桩文")
    assert written, "真实重出应写出新尾帧词"
    request = llm.requests[0]
    assert "当前尾帧词底稿" in request, "请求没带底稿块（上一版正确部分丢了）"
    assert "终点改成回望镜头" in request
    assert "雨幕再密一层" in request
    assert "已批首帧词文本" in request
    meta = read_frame_meta(tf.tailframe_path(session_dir, 2)) or {}
    history = meta.get("history") or []
    assert any(h.get("model") == "old-model" for h in history), \
        f"上一版 sidecar 没进 history（替换丢证）：{meta}"
    assert meta.get("model") != "old-model", "新 sidecar 应是重出这一版的模型标记"
    rounds = [
        json.loads(line)
        for line in (session_dir / "director" / "tailframe-rounds.jsonl")
        .read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rounds and str(rounds[-1].get("segment")) == "2", rounds


# ---------------------------------------------------------------------------
# 交付面 3：换图三档（专用端点、半径双向钉、旧批 supersede）
# ---------------------------------------------------------------------------

def test_fl2v_image_swap_segment_tail_invalidates_owner_and_guided_next(
        fake_app, tmp_path):
    """换某段尾帧图（#431 第二档）：只废本段并连带紧邻下一引导段（双向钉）。

    桩规划三段（opening/camera_cut/ending）：换 seg2（camera_cut，有尾帧槽）
    尾帧图——半径 ＝ {2, 3}（seg3 ending 是引导段）。断言：

    - seg2/seg3 新鲜 pending 审批卡挂出（尾帧审各一张；seg3 无首帧槽不挂首帧审）、
      段行非 passed、作废账有行；
    - seg2/seg3 段词文件被删（步进机将按盘重产）；seg1 段词逐字节不动；
    - assets/02/end.png 落新图字节；zip 已删（待重打，不是冒充已重打）。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _drive_seg2_to_video_card(client, session_id, directory, plan)
        _all_passed(client, session_id, directory, plan)

        seg1_before = segment_path(directory, 1).read_bytes()
        new_tail = _png(42)
        asset = _upload(client, session_id, new_tail, "seg2-tail-new.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_tail", "segment": 2,
            "asset_id": asset["asset_id"]})
        assert resp.json()["kind"] == "asset_replace"
        job_id = resp.json()["job_id"]
        assert _wait_job(client, session_id, job_id)["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 半径双向：废段挂新鲜审批卡、段行回 pending、词文件已删。
        for number in (2, 3):
            tail_reviews = [i for i in _pending(
                detail, "director_tailframe_review") if i["segment_index"] == number]
            assert len(tail_reviews) == 1, (number, detail["action_items"])
            assert "换图后" in tail_reviews[0].get("reason", ""), \
                f"第 {number} 段的新鲜审批卡没点名换图后重审：{tail_reviews[0]}"
            row = next(r for r in detail["segments"] if r["index"] == number)
            assert row["status"] != "passed", f"第 {number} 段还顶着 passed"
            assert not segment_path(directory, number).exists(), \
                f"第 {number} 段段词没删（作废落空）"
        # seg3 无首帧槽：不挂首帧审（半径里没有这一档的事实）。
        assert not [i for i in _pending(detail, "director_firstframe_review")
                    if i["segment_index"] == 3]
        # seg1 一字未动＋新图已落盘＋旧 zip 已删（待重打）。
        assert segment_path(directory, 1).read_bytes() == seg1_before
        assert end_still(directory, 2) is not None
        assert end_still(directory, 2).read_bytes() == new_tail
        assert not zip_path_for(directory).exists(), \
            "旧 zip 还在＝拿旧包冒充新图（换图必须删旧包待重打）"
        # 作废账有行（账是证据不是日志：passed 段被废必须留痕）。
        from minimax_h3_prompt.director import ledger as _ledger

        passed = _ledger.passed_director_rows(directory)
        assert 2 not in passed and 3 not in passed, passed


def test_fl2v_image_swap_opening_invalidates_only_opening(fake_app, tmp_path):
    """换开场图（#431 第一档）：只废开场段词，开场新图落盘，余段一字不动。

    开场无独立首帧词文件（开场画事实在交开场图时已收）——文件级实际只废
    seg1 段词；seg2/seg3 的段词、首帧词、尾帧词与段行逐字节不动，且不挂任何
    新鲜审批卡（第 1 段豁免首帧审与收尾闸同线）。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _drive_seg2_to_video_card(client, session_id, directory, plan)
        _all_passed(client, session_id, directory, plan)

        before = {
            n: segment_path(directory, n).read_bytes() for n in (2, 3)}
        first2_before = firstframe_path(directory, 2).read_bytes()
        new_opening = _png(43)
        asset = _upload(client, session_id, new_opening, "opening-new.png")
        resp = _image_swap(client, session_id, {
            "slot": "opening", "asset_id": asset["asset_id"]})
        job_id = resp.json()["job_id"]
        assert _wait_job(client, session_id, job_id)["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        assert not segment_path(directory, 1).exists(), "开场段词没删（作废落空）"
        row1 = next(r for r in detail["segments"] if r["index"] == 1)
        assert row1["status"] != "passed"
        for n in (2, 3):
            assert segment_path(directory, n).read_bytes() == before[n], \
                f"第 {n} 段段词被开场换图波及（半径越界）"
        assert firstframe_path(directory, 2).read_bytes() == first2_before
        # 开场新图落盘（替换原开场图 _png(1)）。
        opening_still = directory / "director" / "assets" / "01" / "start.png"
        assert opening_still.read_bytes() == new_opening
        # 不挂新鲜审批卡：开场段首帧审豁免（与收尾闸、跳过集同一条线）。
        assert not [i for i in detail["action_items"]
                    if i["kind"] in ("director_firstframe_review",
                                     "director_tailframe_review")
                    and i["status"] == "pending"]
        assert not zip_path_for(directory).exists()


def test_fl2v_image_swap_film_end_invalidates_last_segment(fake_app, tmp_path):
    """换全片终帧图（#431 第三档）：只废末段承诺终点画面的部分。

    多段落点在 assets/film-end.*——新终帧图落该格；末段（ending）段词被删、
    段行推离 passed；seg1/seg2 词文件逐字不动。
    （越权假设：末段承诺终点画面的部分按文件级整段词＋尾帧词作废——段词内
    终点句无定位手段，整段重写是唯一可达口径，见报告越权假设清单。）
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _drive_seg2_to_video_card(client, session_id, directory, plan)
        _all_passed(client, session_id, directory, plan)

        before = {
            n: segment_path(directory, n).read_bytes() for n in (1, 2)}
        new_end = _png(44)
        asset = _upload(client, session_id, new_end, "film-end-new.png")
        resp = _image_swap(client, session_id, {
            "slot": "film_end", "asset_id": asset["asset_id"]})
        job_id = resp.json()["job_id"]
        assert _wait_job(client, session_id, job_id)["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        still = film_end_still(directory)
        assert still is not None and still.read_bytes() == new_end
        assert not segment_path(directory, 3).exists(), "末段段词没删（作废落空）"
        row3 = next(r for r in detail["segments"] if r["index"] == 3)
        assert row3["status"] != "passed"
        for n in (1, 2):
            assert segment_path(directory, n).read_bytes() == before[n], \
                f"第 {n} 段段词被终帧换图波及（半径越界）"
        assert not zip_path_for(directory).exists()


def test_fl2v_image_swap_rejections(fake_app, tmp_path):
    """换图准入拒绝（#431）：同内容 422、非 fl2v 409、无尾帧槽 422（点名依据）。

    - 同内容：开场槽现行图字节与新图相同 → 422 asset_image_invalid 点名槽位；
    - 非 fl2v：工作台 t2v 会话换图 → 409 image_swap_unsupported；
    - 无尾帧槽：seg1（opening 在 fl2v 无尾帧槽）走 segment_tail → 422
      frame_invalid 点名「没有尾帧图槽」。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)

        # 同内容：开场现行图是 _png(1)（交图时上传的那张）。
        same = _upload(client, session_id, _png(1), "opening-same.png")
        resp = _image_swap(client, session_id, {
            "slot": "opening", "asset_id": same["asset_id"]}, expect=422)
        body = resp.json()
        assert body.get("code") == "asset_image_invalid", body
        assert "opening" in body.get("detail", ""), body

        # 无尾帧槽：seg1 opening 在 fl2v 给图只有 first，没有 end 槽。
        tail = _upload(client, session_id, _png(45), "seg1-tail.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_tail", "segment": 1,
            "asset_id": tail["asset_id"]}, expect=422)
        body = resp.json()
        assert "没有尾帧图槽" in body.get("detail", ""), body

        # 非 fl2v 路线：t2v 会话没有帧槽可换。
        t2v_id = _create(client, mainstream=False, director_mode="t2v")
        pic = _upload(client, t2v_id, _png(46), "t2v-pic.png")
        resp = _image_swap(client, t2v_id, {
            "slot": "opening", "asset_id": pic["asset_id"]}, expect=409)
        body = resp.json()
        assert body.get("code") == "image_swap_unsupported", body


def test_fl2v_image_swap_supersedes_stale_approval(fake_app, tmp_path):
    """旧批残留钉死（#431）：删词后旧 resolved approve 不得放行新词。

    seg2 尾帧词曾批准（旧批）；换 seg2 尾帧图删词后步进机重产新尾帧词——
    若旧批仍是「最近裁定」，步进机会把新词当已批直接挂视频待办。本条断言：
    换图收尾挂的新鲜 pending 卡是该段最近一条待办，且新词产出后停在审批步
    （无 segment_video pending），批准后才放行——supersede 的整条链在此闭合。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _drive_seg2_to_video_card(client, session_id, directory, plan)
        _all_passed(client, session_id, directory, plan)

        asset = _upload(client, session_id, _png(47), "seg2-tail-swap.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_tail", "segment": 2,
            "asset_id": asset["asset_id"]})
        assert _wait_job(client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 最近一条 seg2 尾帧待办是新鲜 pending（不是旧 resolved approve）。
        seg2_tail_items = [
            item for item in detail["action_items"]
            if item["kind"] == "director_tailframe_review"
            and item.get("segment_index") == 2]
        latest = seg2_tail_items[-1]
        assert latest["status"] == "pending", seg2_tail_items
        assert "换图后" in latest.get("reason", ""), latest
        latest_id = latest["item_id"]

        # 步进机重产新尾帧词后停在审批步（且已批首帧审在前、段词已补写回盘）：
        # 无 seg2 视频待办（旧批没放行）。等条件只认「尾帧词文件在盘＋新鲜审批
        # pending」——段词补写步排在尾帧词生产之前（步进机顺序），等到它在盘时
        # 尾帧词必然已产；条件写全只会让「停在中间步」的现场更难分。
        # 链条可能先停在「首帧审 pending」（换图收尾同时挂了首帧审新鲜卡），
        # approve 它后段图已在、补写段词、产尾帧词、停尾帧审批——逐跳推进到
        # 尾帧词在盘＋尾帧审 pending 为止，不在这里写死中间轮次。
        # 每一跳先等 idle 再读盘：刚 approve 完 job 还在跑时读快照会读到旧卡位，
        # 把「正在推进」误判成「停在未知卡位」——这是等待序问题不是链条问题，
        # 等条件必须建立在静止盘面上。
        for _hop in range(6):
            detail = _wait_idle(client, session_id)
            if tailframe_path(directory, 2).is_file() and any(
                    i["kind"] == "director_tailframe_review"
                    and i["status"] == "pending"
                    and i.get("segment_index") == 2
                    for i in detail["action_items"]):
                break
            first_pending = [i for i in _pending(
                detail, "director_firstframe_review") if i["segment_index"] == 2]
            if first_pending:
                _resolve(client, session_id, first_pending[0]["item_id"],
                         {"decision": "approve"})
                continue
            seg_image = [i for i in _pending(
                detail, "director_segment_image") if i["segment_index"] == 2]
            assert seg_image, \
                f"换图链条停在未知卡位：{detail['action_items']}"
            # 段图卡是先图后词闸的第二跳：交回新段图（与首帧审批准后同一形态）。
            detail = _submit_segment_image(
                client, session_id, seg_image[0]["item_id"], seed=3)
        else:
            raise AssertionError(
                f"换图链条走了六跳还没到尾帧审批步：{detail['action_items']}")
        assert not [i for i in _pending(detail, "segment_video")
                    if i["segment_index"] == 2], \
            "新尾帧词未经批准就挂出了视频待办（旧批残留放行）"
        assert segment_path(directory, 2).is_file(), \
            "seg2 段词应在帧批后由补写步落盘（步进机顺序：补写在尾帧生产之前）"

        # 批准新鲜卡后才挂视频待办（supersede 链闭合的另一半）。
        fresh = next(i for i in _pending(detail, "director_tailframe_review")
                     if i["segment_index"] == 2)
        # 步进机产出新尾帧词时收尾会滤同 kind 同段 pending 后重挂（幂等不叠卡）：
        # 能批的是这张新卡，旧的新鲜卡已被它替换——这正是「每段每种至多一张
        # pending」的不变量，不要求 id 与换图收尾那张相同。
        assert fresh["item_id"] != latest_id
        _resolve(client, session_id, fresh["item_id"], {"decision": "approve"})
        _wait_until(
            client, session_id,
            lambda body: any(i["segment_index"] == 2
                             for i in _pending(body, "segment_video")))
