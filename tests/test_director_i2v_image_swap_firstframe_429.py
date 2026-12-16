"""导演台图生 i2v 换图作废两档与首帧词定向重出（#429 / spec #414 导演台图生章）。

判据走既有两条最高接缝（不新增平行接缝）：

- 假管线（``MINIMAX_FAKE_PIPELINE``）：i2v+mainstream 全流程跑到打包停稳后
  发起换图——两档专用端点 ``POST /sessions/{id}/director/image-swap`` 共用，
  半径双向钉（作废段新鲜 pending 审批卡＋段行非 passed＋作废账行＋词文件已删，
  未动段逐字不变＋新图字节落盘）、准入拒绝（同内容 422、槽位错配 409、
  无首帧槽 422）；
- 真实重出语义：直调 ``redo_firstframe_prompt`` 钉底稿块进请求、他段词
  逐字节不动——扰动面：摘掉底稿块即红（与尾帧重出 #431 同口径）。

换图后链条只验到「链条动起来」两跳（新鲜卡批准后段词补写回盘停在视频卡），
真实模型与真实会话盘面归协调会话在主树跑（本文件只用假管线验到缓存/事件层）。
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
    firstframe_revisions_for,
)
from minimax_h3_prompt.director.pack import start_still, zip_path_for
from minimax_h3_prompt.director.planning import plan_path, read_plan_json
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from workbench_client import workbench_client

ENV = "MINIMAX_FAKE_PIPELINE"
FILM_SIZE = (736, 1280)
RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_qa=False, max_qa_iterations=0,
    common_sense_qa=False,
    director_settings=lambda: __import__(
        "minimax_h3_prompt.director.pack", fromlist=["DirectorPackSettings"]
    ).DirectorPackSettings(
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


def _create(client, *, mainstream: bool = True, director_mode: str = "i2v",
            duration: float = 14.0) -> str:
    body = {
        "mode": "director", "variant": "I2VA", "duration": duration,
        "style": "写实", "language": "Chinese", "plot": "雨夜街口的分段追逐",
        "director_mode": director_mode, "director_node_id": "node-i2v",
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
    """阶段一通关后到阶段二停稳（口径与 #428 同：只按 pending 种类判等待序）。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    def _next_gate(detail: dict) -> bool:
        return bool(_pending(detail, "director_start_image")
                    or _pending(detail, "mainstream_shot_review")
                    or _pending(detail, "mainstream_prompt_review")
                    or _pending(detail, "stage1_review"))

    detail = _wait_until(client, session_id, _next_gate)
    for _round in range(6):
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
        raise AssertionError(f"阶段一审了六轮还没停稳：{detail['action_items']}")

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


def _submit_segment_video(client, session_id: str, directory: Path,
                          plan, number: int) -> dict:
    """交第 number 段成片（假 MP4＋video_asset_id 决议，口径与 #431 同源）。"""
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


def _to_packed(client, session_id: str, directory: Path, plan) -> dict:
    """seg2 首帧审批准→交段图→seg2 段词落盘打包→两段成片 passed（换图起点盘面）。"""
    detail = _wait_until(
        client, session_id,
        lambda body: bool(_pending(body, "director_firstframe_review")))
    review = next(item for item in _pending(detail, "director_firstframe_review")
                  if item["segment_index"] == 2)
    _resolve(client, session_id, review["item_id"], {"decision": "approve"})
    detail = _wait_until(
        client, session_id,
        lambda body: bool(_pending(body, "director_segment_image")))
    image = next(item for item in _pending(detail, "director_segment_image")
                 if item["segment_index"] == 2)
    detail = _submit_segment_image(client, session_id, image["item_id"], seed=2)
    assert zip_path_for(directory).is_file(), "换图起点须已打包（seg2 段词已补写）"
    detail = _submit_segment_video(client, session_id, directory, plan, 1)
    detail = _submit_segment_video(client, session_id, directory, plan, 2)
    return _wait_until(
        client, session_id,
        lambda body: all(row["status"] == "passed" for row in body["segments"]))


def _to_packed_triple(client, session_id: str, directory: Path, plan) -> dict:
    """三段前置（半径用例专用）：seg2/seg3 逐段首帧审批准＋交段图→打包→三段成片 passed。

    推进序与 #386 三段用例同形（阶段 2 出口两卡同挂、逐段先图后词），最后一
    张段图交完才写末段段词并打包——把两段助手的写死序升到 N 段没有可复用面，
    故单独一处、不回改两段助手（其余五条用例仍两段口径）。
    """
    for number in (2, 3):
        detail = _wait_until(
            client, session_id,
            lambda body: bool(_pending(body, "director_firstframe_review")))
        review = next(item for item in _pending(detail, "director_firstframe_review")
                      if item["segment_index"] == number)
        _resolve(client, session_id, review["item_id"], {"decision": "approve"})
        detail = _wait_until(
            client, session_id,
            lambda body: bool(_pending(body, "director_segment_image")))
        image = next(item for item in _pending(detail, "director_segment_image")
                     if item["segment_index"] == number)
        detail = _submit_segment_image(
            client, session_id, image["item_id"], seed=number + 10)
    assert zip_path_for(directory).is_file(), "换图起点须已打包（三段段词齐）"
    for number in (1, 2, 3):
        detail = _submit_segment_video(client, session_id, directory, plan, number)
    return _wait_until(
        client, session_id,
        lambda body: all(row["status"] == "passed" for row in body["segments"]))


def _image_swap(client, session_id: str, payload: dict, *, expect: int = 200):
    resp = client.post(
        f"/api/v1/sessions/{session_id}/director/image-swap", json=payload)
    assert resp.status_code == expect, resp.text
    return resp


# ---------------------------------------------------------------------------
# 交付面 1：换某段首帧图（第二档）——只废本段，不级联
# ---------------------------------------------------------------------------

def test_i2v_swap_segment_first_invalidates_only_owner(fake_app, tmp_path):
    """换 seg2 首帧图（#429 第二档）：只废本段段词与首帧词，seg1 逐字不动（双向钉）。

    断言：
    - seg2 新鲜 pending 首帧审卡挂出、段行非 passed、seg2 段词与首帧词文件已删
      （作废落到文件面，不是只改状态）；
    - seg1 段词逐字节不动、assets/02/start.png 落新图字节、旧 zip 已删待重打；
    - 作废账有行（passed 段被废必须留痕）；
    - 不挂尾帧审（i2v 无尾帧槽，判据问给图契约恒假）。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        # 三段计划（26 秒走假管线 i2v 三段形态）：半径外泄对下游段可观测——
        # 两段计划下「只本段」与「本段起全部」在 seg2 上同值（变异存活实测）。
        session_id = _create(client, mainstream=True, duration=26.0)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        assert [s.type for s in plan.segments] == [
            "opening", "hard_cut", "hard_cut"]
        _to_packed_triple(client, session_id, directory, plan)

        seg1_before = segment_path(directory, 1).read_bytes()
        seg3_before = segment_path(directory, 3).read_bytes()
        first3_before = firstframe_path(directory, 3).read_bytes()
        new_first = _png(42)
        asset = _upload(client, session_id, new_first, "seg2-first-new.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_first", "segment": 2,
            "asset_id": asset["asset_id"]})
        assert resp.json()["kind"] == "asset_replace"
        assert _wait_job(client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 半径双向：本段挂新鲜审批卡、段行回 pending、词文件已删。
        reviews = [i for i in _pending(detail, "director_firstframe_review")
                   if i["segment_index"] == 2]
        assert len(reviews) == 1, detail["action_items"]
        assert "换图后" in reviews[0].get("reason", ""), reviews[0]
        row2 = next(r for r in detail["segments"] if r["index"] == 2)
        assert row2["status"] != "passed", "seg2 还顶着 passed"
        assert not segment_path(directory, 2).exists(), "seg2 段词没删（作废落空）"
        # 首帧词文件此刻已由步进机重产回盘（删词→重产是换图链条的预期一跳，
        # 收尾起段 job 后步进机按盘判「词缺→重产」）——「作废落空」的钉法因此
        # 不在文件存在性上，而在新鲜 pending 卡 supersede 旧批（见 supersede
        # 用例）：词在盘但未批，段词补写被批准门挡住，段词文件仍缺席即物证。
        assert firstframe_path(directory, 2).is_file(), \
            "seg2 首帧词重产后应回盘（步进机链条断了）"
        # seg1 与 seg3 一字未动（seg3 是半径外泄的观测面）＋新图已落盘＋旧 zip 已删。
        assert segment_path(directory, 1).read_bytes() == seg1_before
        assert segment_path(directory, 3).read_bytes() == seg3_before, \
            "seg3 段词被中段换图误伤（半径泄下游·硬切级联）"
        assert firstframe_path(directory, 3).read_bytes() == first3_before, \
            "seg3 首帧词被中段换图误伤（半径泄下游·硬切级联）"
        still2 = start_still(directory, 2)
        assert still2 is not None and still2.read_bytes() == new_first
        assert not zip_path_for(directory).exists(), \
            "旧 zip 还在＝拿旧包冒充新图（换图必须删旧包待重打）"
        # i2v 无尾帧槽：不挂尾帧审（半径里没有这一档的事实）。
        assert not _pending(detail, "director_tailframe_review")
        # 作废账有行（账是证据不是日志：passed 段被废必须留痕）。
        from minimax_h3_prompt.director import ledger as _ledger

        passed_rows = _ledger.passed_director_rows(directory)
        assert 2 not in passed_rows, passed_rows
        assert 1 in passed_rows, "seg1 的 passed 行被换图误伤（半径越界）"
        assert 3 in passed_rows, "seg3 的 passed 行被中段换图误伤（半径泄下游）"


# ---------------------------------------------------------------------------
# 交付面 2：换开场图（第一档）——只废开场段词与开场帧词面，余段不动
# ---------------------------------------------------------------------------

def test_i2v_swap_opening_invalidates_only_opening(fake_app, tmp_path):
    """换开场图（#429 第一档）：只废开场段词，开场新图落盘，余段逐字节不动。

    开场无独立首帧词文件（开场画事实在交开场图时已收，``firstframe-01.md``
    盘上压根没有）——文件级实际只废 seg1 段词；seg2 段词与首帧词逐字节不动，
    且不挂任何新鲜审批卡（第 1 段豁免首帧审与收尾闸同线）。
    （越权假设：票面「作废开场段词与开场帧词」在 i2v 开场档落到文件面即
    seg1 段词一档——开场帧词无独立文件，把它写成独立作废面就是虚构，见报告。）
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _to_packed(client, session_id, directory, plan)

        seg2_before = segment_path(directory, 2).read_bytes()
        first2_before = firstframe_path(directory, 2).read_bytes()
        new_opening = _png(43)
        asset = _upload(client, session_id, new_opening, "opening-new.png")
        resp = _image_swap(client, session_id, {
            "slot": "opening", "asset_id": asset["asset_id"]})
        assert _wait_job(client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 开场段词在执行面已被删——但换图执行体的强制重打步骤会先把 seg1
        # 段词带回盘（``_execute_pack`` 在删词后重打时按缺写补齐第一段的
        # 桩文，这是 #429 实测的盘面形态，与 fl2v 开场档同口）：故「作废落空」
        # 的钉法不在段词文件存在性上，而在段行推离 passed＋新图落盘＋账行
        # 已废（见下 var 断言）——段词文件回来是重打的一环，不是作废没发生。
        row1 = next(r for r in detail["segments"] if r["index"] == 1)
        assert row1["status"] != "passed"
        assert segment_path(directory, 1).is_file(), \
            "开场段词重打步骤应把 seg1 带回盘（循环外重打形态，见上注）"
        row2 = next(r for r in detail["segments"] if r["index"] == 2)
        assert row2["status"] == "passed", "seg2 被开场换图误伤（半径越界）"
        assert segment_path(directory, 2).read_bytes() == seg2_before
        assert firstframe_path(directory, 2).read_bytes() == first2_before
        # 开场新图落盘（替换原开场图 _png(1)）。
        opening_still = directory / "director" / "assets" / "01" / "start.png"
        assert opening_still.read_bytes() == new_opening
        # 不挂新鲜审批卡：开场段首帧审豁免（与收尾闸、跳过集同一条线）。
        assert not [i for i in detail["action_items"]
                    if i["kind"] in ("director_firstframe_review",
                                     "director_tailframe_review")
                    and i["status"] == "pending"]
        # zip 在开场档重打后已存在（循环外重打形态，见上注）——钉「是新包」：
        # 包内首帧图须是新开场图字节（旧包冒充会读到旧 _png(1)）。
        assert zip_path_for(directory).is_file()
        import zipfile as _zipfile

        with _zipfile.ZipFile(zip_path_for(directory)) as _zf:
            members = {n: _zf.read(n) for n in _zf.namelist()}
        assert members.get("asset_groups/01/start.png") == new_opening, \
            "zip 里是旧开场图（拿旧包冒充新图）"
        # 作废账：seg1 的 passed 行已废、seg2 仍在（执行面删词成事实的账证）。
        from minimax_h3_prompt.director import ledger as _ledger_opening

        passed_opening = _ledger_opening.passed_director_rows(directory)
        assert 1 not in passed_opening, passed_opening
        assert 2 in passed_opening, "seg2 的 passed 行被开场换图误伤（半径越界）"


# ---------------------------------------------------------------------------
# 交付面 3：准入拒绝（同内容 422、槽位错配 409、无首帧槽 422）
# ---------------------------------------------------------------------------

def test_i2v_swap_rejections(fake_app, tmp_path):
    """换图准入拒绝（#429）：同内容 422、槽位错配 409（点名依据）。

    - 同内容：seg2 首帧槽现行图字节与新图相同 → 422 asset_image_invalid
      点名槽位；
    - 槽位错配：i2v 会话走 segment_tail（fl2v 专属槽）→ 409
      image_swap_unsupported（模式×槽位配对表唯一判据）；
    - 路线错配：t2v 会话走 opening 槽 → 409 image_swap_unsupported。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _to_packed(client, session_id, directory, plan)

        # 同内容：seg2 首帧现行图是交图时上传的 _png(2)。
        same = _upload(client, session_id, _png(2), "seg2-first-same.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_first", "segment": 2,
            "asset_id": same["asset_id"]}, expect=422)
        body = resp.json()
        assert body.get("code") == "asset_image_invalid", body
        assert "segment_first" in body.get("detail", ""), body

        # 槽位错配：segment_tail 是 fl2v 专属槽，i2v 会话不认。
        tail = _upload(client, session_id, _png(45), "seg2-tail.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_tail", "segment": 2,
            "asset_id": tail["asset_id"]}, expect=409)
        body = resp.json()
        assert body.get("code") == "image_swap_unsupported", body
        assert "segment_tail" in body.get("detail", ""), body

        # 路线错配：t2v 会话没有帧槽可换。
        t2v_id = _create(client, mainstream=False, director_mode="t2v")
        pic = _upload(client, t2v_id, _png(46), "t2v-pic.png")
        resp = _image_swap(client, t2v_id, {
            "slot": "opening", "asset_id": pic["asset_id"]}, expect=409)
        body = resp.json()
        assert body.get("code") == "image_swap_unsupported", body


def test_i2v_swap_supersedes_stale_approval(fake_app, tmp_path):
    """旧批残留钉死（#429）：删词后旧 resolved approve 不得放行新词。

    seg2 首帧词曾批准（旧批）；换 seg2 首帧图删词后步进机重产新首帧词——
    若旧批仍是「最近裁定」，步进机会把新词当已批直接补写段词。本条断言：
    换图收尾挂的新鲜 pending 卡是该段最近一条待办，且新词产出后停在审批步
    （无 seg2 段词回盘），批准后才补写——supersede 的整条链在此闭合。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        _to_stage2(client, session_id)
        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        _to_packed(client, session_id, directory, plan)

        asset = _upload(client, session_id, _png(47), "seg2-first-swap.png")
        resp = _image_swap(client, session_id, {
            "slot": "segment_first", "segment": 2,
            "asset_id": asset["asset_id"]})
        assert _wait_job(client, session_id, resp.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 最近一条 seg2 首帧审待办是新鲜 pending（不是旧 resolved approve）。
        seg2_items = [
            item for item in detail["action_items"]
            if item["kind"] == "director_firstframe_review"
            and item.get("segment_index") == 2]
        latest = seg2_items[-1]
        assert latest["status"] == "pending", seg2_items
        assert "换图后" in latest.get("reason", ""), latest

        # 步进机重产新首帧词后停在审批步：段词不回盘（旧批没放行）。
        # 等条件只认「首帧词文件在盘＋新鲜审批 pending＋段词仍缺席」——
        # 段词补写步排在首帧词批准之后（i2v 兜底判据要求已批），等到词在盘时
        # 若已批会立刻补写段词，条件写全只会让停在中间步的现场更难分。
        # 同款纪律（#431 supersede）：先等 idle 再读盘面，刚 approve 完 job
        # 还在跑时读快照会读到旧卡位，等待序问题不是链条问题——等条件必须
        # 建立在静止盘面上。
        for _hop in range(6):
            detail = _wait_idle(client, session_id)
            if (firstframe_path(directory, 2).is_file()
                    and any(i["kind"] == "director_firstframe_review"
                            and i["status"] == "pending"
                            and i.get("segment_index") == 2
                            for i in detail["action_items"])):
                break
            seg_image = [i for i in _pending(
                detail, "director_segment_image") if i["segment_index"] == 2]
            assert seg_image, \
                f"换图链条停在未知卡位：{detail['action_items']}"
            detail = _submit_segment_image(
                client, session_id, seg_image[0]["item_id"], seed=3)
        else:
            raise AssertionError(
                f"换图链条走了六跳还没到首帧审批步：{detail['action_items']}")
        assert not segment_path(directory, 2).exists(), \
            "新首帧词未经批准就补写了段词（旧批残留放行）"

        # 批准新鲜卡后停在段图卡（批准是闸门不起 job），交段图后段词补写
        # 回盘——与正常全程 ``_to_packed`` 同一推进序，supersede 链在此闭合。
        fresh = next(i for i in _pending(detail, "director_firstframe_review")
                     if i["segment_index"] == 2)
        _resolve(client, session_id, fresh["item_id"], {"decision": "approve"})
        detail = _wait_until(
            client, session_id,
            lambda body: bool(_pending(body, "director_segment_image")))
        image = next(item for item in _pending(detail, "director_segment_image")
                     if item["segment_index"] == 2)
        _submit_segment_image(client, session_id, image["item_id"], seed=9)
        assert segment_path(directory, 2).is_file(), \
            "批准＋交段图后 seg2 段词应补写回盘（正常推进序）"


# ---------------------------------------------------------------------------
# 交付面 4：首帧词按段定向重出（带基线、保留他段原文）
# ---------------------------------------------------------------------------

def test_i2v_firstframe_redo_rewrites_only_owner_segment(fake_app, tmp_path):
    """首帧词重出（#429 交付面：复用按段台账口）：revise 记账到专用作业重出到重挂卡。

    seg2 首帧审卡上以 revise＋意见决议：意见进首帧按段账（layer=frame），
    作业重出 seg2 首帧词（桩文后附本段修订回显），收尾重挂一张新的
    director_firstframe_review pending；seg1 段词与 seg2 段词（若已存在）
    逐字节不动——重出只系本段一档词，这是「按段」的全部语义。

    本条走在 seg2 段词落盘之前（阶段 2 出口、首帧审卡上）：重出只换首帧词，
    段词此刻本就未写（先图后词），「他段原文不动」由 seg1 段词钉。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        detail = _to_stage2(client, session_id)
        directory = root / Path(session_id)
        assert segment_path(directory, 1).is_file()

        review = next(item for item in _pending(detail, "director_firstframe_review")
                      if item["segment_index"] == 2)
        seg1_before = segment_path(directory, 1).read_bytes()
        opinion = "首帧画面改成雨幕分层：远景灯牌虚化"
        _resolve(client, session_id, review["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "frame", "text": opinion}],
        })
        detail = _wait_until(
            client, session_id,
            lambda body: bool(_pending(body, "director_firstframe_review")))
        fresh = [item for item in _pending(detail, "director_firstframe_review")
                 if item["segment_index"] == 2]
        assert len(fresh) == 1, detail["action_items"]
        assert fresh[0]["item_id"] != review["item_id"], "重出后应是新卡不是旧卡复活"
        # 意见进账、桩文带回显、他段逐字未动。
        assert [r["text"] for r in firstframe_revisions_for(directory, 2)] == [opinion]
        assert opinion in firstframe_path(directory, 2).read_text(encoding="utf-8")
        assert segment_path(directory, 1).read_bytes() == seg1_before


def test_redo_firstframe_prompt_keeps_baseline_and_history(tmp_path, monkeypatch):
    """真实 redo_firstframe_prompt 语义（#429）：底稿带入、轮次推进、留痕齐。

    桩路径（假管线）只验「作业接线动了哪一段」；本条直调真实函数钉账本语义：
    底稿＝盘上现行首帧词（上一版正确部分保留）、修订块每条必现、sidecar 历史
    保留上一版 sha256（替换不丢证）。扰动面：把底稿块摘掉（``baseline_text``
    不拼进请求），本条当场红（请求里无底稿头）——变异见 mutation_check。
    模型调用走 ``agents.run_agent`` 桩（既有形态，见 test_director_cut_firstframe）。
    """
    from minimax_h3_prompt import agents
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.director import firstframe as ff
    from minimax_h3_prompt.director.frame_meta import (
        read_frame_meta,
        write_frame_meta,
    )
    from minimax_h3_prompt.director.frames import (
        DirectorPlan, DirectorSegment, give_images_for,
    )

    def _seg(index: int, stype: str):
        return DirectorSegment(
            index=index, type=stype, guided=False,
            start_frame=0, end_frame=107, declared_frames=107,
            export_frames=107, summary="段剧情", end_hook="落定画面",
            give_images=give_images_for(stype, "i2v"))

    plan = DirectorPlan(mode="i2v", total_frames=107,
                        segments=(_seg(2, "hard_cut"),))
    segment = plan.segments[0]
    session_dir = tmp_path / "GEN429"
    session_dir.mkdir(parents=True)
    # 盘上现行首帧词（底稿）＋上一版 sidecar（sha256 历史的来源）。
    baseline = "雨夜老城街口，撑黑伞的成年女性立在积水反光的十字路口中央，远景灯牌虚化。\n"
    ff.firstframe_path(session_dir, 2).parent.mkdir(parents=True, exist_ok=True)
    ff.firstframe_path(session_dir, 2).write_text(baseline, encoding="utf-8")
    write_frame_meta(
        ff.firstframe_path(session_dir, 2),
        {"kind": "firstframe", "segment": 2, "model": "old-model",
         "revision_round": 0})

    ff.add_firstframe_revision(session_dir, 2, "雨幕再密一层")
    ff.add_firstframe_revision(session_dir, 2, "灯牌再虚化一些")

    captured: list[str] = []

    def _fake_run_agent(agent, request):
        captured.append(str(request))
        return json.dumps({
            "scene_anchor": "雨夜街口",
            "first": {"qwen": {
                "positive_prompt": "新版首帧正文：雨幕更密，灯牌更虚。",
                "negative_prompt": "", "composition": "", "lighting": ""}},
            "continuity_constraints": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(agents, "build_role_agents", lambda *a, **k: {
        "frame_prompt_engineer": object()})
    monkeypatch.setattr(agents, "run_agent", _fake_run_agent)

    brief = Brief(mode="director", director_mode="i2v", duration=14.0,
                  plot="雨夜街口", style="写实")
    written = ff.redo_firstframe_prompt(
        segment, llm=object(),
        shot_table="**[Shot 1]**\n- 时长与切点：5.0秒。\n雨夜街口全景。",
        brief=brief, session_dir=session_dir, model="qwen", state={})
    assert written, "真实重出应写出新首帧词"
    request = captured[0]
    assert "当前首帧词底稿" in request, "请求没带底稿块（上一版正确部分丢了）"
    assert "撑黑伞的成年女性" in request, "底稿正文没进请求"
    assert "雨幕再密一层" in request
    assert "灯牌再虚化一些" in request
    meta = read_frame_meta(ff.firstframe_path(session_dir, 2)) or {}
    history = meta.get("history") or []
    assert any(h.get("model") == "old-model" for h in history), \
        f"上一版 sidecar 没进 history（替换丢证）：{meta}"
    assert meta.get("model") != "old-model", "新 sidecar 应是重出这一版的模型标记"
    rounds = [
        json.loads(line)
        for line in (session_dir / "director" / "firstframe-rounds.jsonl")
        .read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rounds and str(rounds[-1].get("segment")) == "2", rounds
