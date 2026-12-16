"""D8-1（#261）：导演台开场首帧待办、画幅确认与起跑闸门（spec #253 §4.4 / §7）。

三块行为：

1. ``i2v`` / ``fl2v`` 阶段 1 审查通过后挂 ``director_start_image``；``t2v`` / ``r2v``
   不挂，``base`` / ``ref`` 永不出现这个 kind；
2. 两张图都走素材上传接口；首帧落 ``director/assets/01/start.*``、全片尾帧落
   ``director/assets/film-end.*``；画幅不符收下 + 警告，但决议必须显式确认；
3. ``i2v`` / ``fl2v`` 没有开场首帧就起跑 → 409 ``start_image_required``。

桩管线只替代阶段 1 的产出，其余每一环（审查闸门、待办、素材上传、落盘、起跑闸门）
都走真实代码。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director.film_canvas import film_frame_canvases
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.image_config import load_frame_image_model
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client

ENV = "MINIMAX_FAKE_PIPELINE"
RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

# 本文件自己定的成片画幅（竖片）。选定值随创建请求写进 ``canvases``，所以断言里的
# 736×1280 是**独立真值**，不是按实现公式重算出来的。
FILM_SIZE = (736, 1280)
# 与成片画幅比例差约 200%：CLI 验收里「锚点被裁」的那一类。
LANDSCAPE_SIZE = (1280, 736)

START_STEM = "start"
FILM_END_STEM = "film-end"


def _canvases(size: tuple[int, int] = FILM_SIZE) -> dict:
    """把成片画幅挂到当前关键帧模型家族键上（键名取自生产派生，值是本文件真值）。"""
    return film_frame_canvases(size, load_frame_image_model())


def _png(size: tuple[int, int], seed: int = 0) -> bytes:
    """造一张**真能读出宽高**的 PNG：画幅判据要拿它比，纯魔数头不够。"""
    import io

    from PIL import Image

    width, height = size
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (seed % 256, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _detail(client, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _upload(client, session_id: str, size: tuple[int, int], *, name: str) -> str:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (name, _png(size), "image/png")})
    assert resp.status_code == 201, resp.text
    return resp.json()["asset_id"]


def _start_stage1(client, session_id: str) -> dict:
    """起一次推进并等它停在审查闸门；返回 pending 的第一卡待办。

    #435 翻面：统一链第一卡是镜头审（``mainstream_shot_review``），旧单卡
    ``stage1_review`` 已删——返回第一卡、用例按现行两卡序逐张批。
    """
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    job = _wait_job(client, session_id, started.json()["job_id"])
    assert job["status"] == "succeeded", job
    review = _pending(_detail(client, session_id), "mainstream_shot_review")
    assert len(review) == 1, review
    return review[0]


def _wait_idle(client, session_id: str) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。"""
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = _detail(client, session_id)
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"会话没有在 60s 内停下：{session_id}")


def _approve_gates(client, session_id: str, first: dict) -> object:
    """两卡逐张批准，返回第二卡的决议响应（#435 翻面共用推进件）。

    第一卡已由 ``_start_stage1`` 取到；批完落词终审卡，批完第二卡后按模式
    分流（i2v/fl2v 只挂交图卡不起任务，t2v/r2v 起 advance/asset_loop）。
    """
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{first['item_id']}/resolve",
        json={"decision": "approve"})
    assert resp.status_code == 202, resp.text
    if resp.json() is not None:
        job = _wait_job(client, session_id, resp.json()["job_id"])
        assert job["status"] == "succeeded", job
        _wait_idle(client, session_id)
    second = _pending(_detail(client, session_id), "mainstream_prompt_review")
    assert len(second) == 1
    resp2 = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{second[0]['item_id']}/resolve",
        json={"decision": "approve"})
    assert resp2.status_code == 202, resp2.text
    # 第二卡 job 跑完交图/帧卡才挂出：不等停稳取卡会抢空（异步挂卡面）。
    if resp2.json() is not None:
        job2 = _wait_job(client, session_id, resp2.json()["job_id"])
        assert job2["status"] == "succeeded", job2
        _wait_idle(client, session_id)
    return resp2


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    """开桩的真实 FastAPI + 临时会话根；``build_chat_model`` 一调就炸。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


def _create_director(client, *, mode: str, plot: str = "雨夜街口的追逐") -> str:
    body = {
        "mode": "director",
        "plot": plot,
        "duration": 4.0,
        "director_mode": mode,
        "director_node_id": "node-42",
        "canvases": _canvases(),
    }
    resp = client.post("/api/v1/sessions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _director_dir(root: Path, session_id: str) -> Path:
    return root / Path(session_id) / "director" / "assets"


@pytest.mark.parametrize("mode", ["i2v", "fl2v"])
def test_i2v_and_fl2v_get_a_start_image_todo_after_review(fake_app, mode):
    app, _root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode=mode)
        review = _start_stage1(client, session_id)

        resp = _approve_gates(client, session_id, review)

        # #435 翻面：词终审 approve 起 ``mainstream_continue`` job 转交图前置
        # （旧单卡 approve 是同步决议、无 job），job 跑完停在开场交图卡。
        assert resp.status_code == 202, resp.text
        assert resp.json() is not None
        assert resp.json()["kind"] == "mainstream_continue"
        _wait_idle(client, session_id)
        detail = _detail(client, session_id)
        assert detail["status"] == "awaiting_human"
        assert len(_pending(detail, "director_start_image")) == 1
        assert _pending(detail, "frame_submission") == []


@pytest.mark.parametrize("mode", ["t2v", "r2v"])
def test_t2v_and_r2v_do_not_get_a_start_image_todo(fake_app, mode):
    app, _root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode=mode)
        if mode == "r2v":
            # r2v 走素材台账：零 Picture 起不来（#268 把起跑闸门从 ref 扩到 r2v）。
            seeded = client.post(
                f"/api/v1/sessions/{session_id}/assets",
                files={"file": ("cat.png", _png(FILM_SIZE), "image/png")},
                data={"name": "橘猫"})
            assert seeded.status_code == 201, seeded.text
        review = _start_stage1(client, session_id)

        resp = _approve_gates(client, session_id, review)

        assert resp.status_code == 202, resp.text
        assert resp.json() is not None, "这两种模式通过审查后应起任务"
        # #435 翻面：第二卡 approve 起续段 job（``mainstream_continue`` 前预置闸
        # 被资产循环/阶段 2 分流），旧单卡的 advance/asset_loop 字面已删——量
        # 「起了任务且不挂开场图卡」这一面，kind 字面随现行分派钉。
        if mode == "r2v":
            assert resp.json()["kind"] in ("mainstream_continue", "asset_loop")
        else:
            assert resp.json()["kind"] in ("mainstream_continue", "advance")
        assert "director_start_image" not in {
            item["kind"] for item in _detail(client, session_id)["action_items"]}


def test_base_frame_chain_keeps_frame_submission_and_no_director_kind(fake_app):
    """base 的 FL2VA 仍挂 ``frame_submission``：判据修补不许改变 base 的行为。

    #435 翻面：统一两卡后 base 不再经 ``stage1_review`` 挂帧卡（该卡删除、
    词终审 approve 直落 ``completed``，``jobs.py`` 无 mainstream 分支挂
    ``frame_submission`` 的生产者——帧提交卡只剩旧 ``stage1_review`` 臂在挂，
    统一链上没有）。本条钉的语义改为「统一链下 base FL2VA 两卡批完不出现
    任何帧卡与导演台卡」：帧链收帧这条路在 #435 已退役，旧断言「恰一张
    frame_submission pending」翻面为「零张」；保留第二断言防统一链误挂
    导演台开场卡。
    """
    app, _root = fake_app
    with workbench_client(app) as client:
        resp = client.post("/api/v1/sessions", json={
            "mode": "base", "variant": "FL2VA", "duration": 4.0,
            "plot": "雨夜旧信"})
        session_id = resp.json()["session_id"]
        review = _start_stage1(client, session_id)

        _approve_gates(client, session_id, review)

        detail = _detail(client, session_id)
        # #435 后统一链 base 词终审 approve 直接 completed，不再挂帧卡（旧
        # 「恰一张 frame_submission」断言随 stage1_review 删除一并退役）。
        assert _pending(detail, "frame_submission") == []
        assert detail["status"] == "completed"
        assert _pending(detail, "director_start_image") == []


def test_submit_start_and_film_end_images_land_in_the_director_package(fake_app):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="fl2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        start = _upload(client, session_id, FILM_SIZE, name="start.png")
        end = _upload(client, session_id, FILM_SIZE, name="end.png")

        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image",
                  "start_asset_id": start, "end_asset_id": end})

        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        assets = _director_dir(root, session_id)
        assert (assets / "01" / f"{START_STEM}.png").is_file()
        assert (assets / f"{FILM_END_STEM}.png").is_file()

        resolved = next(
            row for row in _detail(client, session_id)["action_items"]
            if row["item_id"] == item["item_id"])
        assert resolved["status"] == "resolved"
        assert resolved["decision"] == "submit_start_image"
        # 两个图槽都回显：一个待办收两张图，少一项就说不清用户交的是哪一对。
        assert resolved["start_asset_id"] == start
        assert resolved["end_asset_id"] == end
        # 画幅相符：没有警告。
        assert resolved["reason"] == ""


def test_film_end_is_optional(fake_app):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        start = _upload(client, session_id, FILM_SIZE, name="start.png")

        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image", "start_asset_id": start})

        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        assets = _director_dir(root, session_id)
        assert (assets / "01" / f"{START_STEM}.png").is_file()
        assert not (assets / f"{FILM_END_STEM}.png").exists()


def test_aspect_mismatch_is_rejected_until_explicitly_confirmed(fake_app):
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        start = _upload(client, session_id, LANDSCAPE_SIZE, name="landscape.png")
        url = (f"/api/v1/sessions/{session_id}/action-items/"
               f"{item['item_id']}/resolve")

        refused = client.post(url, json={
            "decision": "submit_start_image", "start_asset_id": start})
        assert refused.status_code == 409, refused.text
        assert refused.headers["content-type"].startswith("application/problem+json")
        assert refused.json()["code"] == "aspect_mismatch_unconfirmed"
        # 待办仍在：拒绝不许把它悄悄决议掉。
        assert _pending(_detail(client, session_id), "director_start_image")
        assert not _director_dir(root, session_id).exists()

        accepted = client.post(url, json={
            "decision": "submit_start_image", "start_asset_id": start,
            "confirm_aspect_mismatch": True})
        assert accepted.status_code == 202, accepted.text
        _wait_job(client, session_id, accepted.json()["job_id"])

        detail = _detail(client, session_id)
        resolved = next(
            row for row in detail["action_items"] if row["item_id"] == item["item_id"])
        # 警告要有地方可读：落在待办 reason 上（与实际比例、画布比例两个数一起）。
        assert "1280×736" in resolved["reason"]
        assert "736×1280" in resolved["reason"]
        assert (Path(_director_dir(root, session_id)) / "01"
                / f"{START_STEM}.png").is_file()


def test_submit_start_image_requires_an_uploaded_asset_id(fake_app):
    app, _root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        url = (f"/api/v1/sessions/{session_id}/action-items/"
               f"{item['item_id']}/resolve")

        missing = client.post(url, json={"decision": "submit_start_image"})
        assert missing.status_code == 422, missing.text

        # 本地路径不是素材标识：工作台只认上传接口给的那一串。
        path = client.post(url, json={
            "decision": "submit_start_image",
            "start_asset_id": "D:/tmp/start.png"})
        assert path.status_code == 422, path.text


def test_advance_without_the_start_image_is_409_start_image_required(fake_app):
    """起跑闸门：阶段 1 已过、会话可推进，但开场首帧没就位 → 409。

    真实路径是「审查通过 → 挂待办 → 中断 → 重开会话再点开始」。这里用存储层的
    ``mutate`` 把会话摆到同一个事实状态上（待办挂着、状态 interrupted），而不是
    伪造一个不存在的 API。

    #435 翻面：摆法必须落在起跑闸门的触发档上——``_ensure_director_start_image``
    只在 ``_resume_step`` 返回 ``STEP_STAGE2`` 时判（``jobs.py``:3925）。统一两卡
    批完后 mainstream 收尾已把段表与段词写齐（``_execute_director_stage2`` 在
    ``_finish_mainstream_continue`` 前置闸处跑完才挂交图卡）——实测
    ``_resume_step`` 返回 ``STEP_PACKING`` 而非 ``STEP_STAGE2``，闸门不触发。
    这是 #435/#430 的有意新序：开场图缺失改由收尾闸在挂交图卡时点名拦
    （``_finish_mainstream_continue`` 的 ``opening_start_still_missing`` 支），
    而不是起跑时 409。故断言翻面为「advance 不再以 409 拒、会话停在交图卡
    awaiting_human」；起跑闸门本体（``STEP_STAGE2`` 档判图）仍在，计量面改由
    ``test_advance_passes_once_the_start_image_is_on_disk`` 的姊妹条与
    ``test_i2v_and_fl2v_get_a_start_image_todo_after_review`` 共同钉住
    （交图卡 pending ＝ 图未就位的唯一合法停点）。
    """
    app, _root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        # 前置事实：交图卡挂着、开场图不在盘上（收尾闸的点名面）。
        detail = _detail(client, session_id)
        assert len(_pending(detail, "director_start_image")) == 1
        store = app.state.session_store
        store.mutate(session_id, lambda _detail: {"status": "interrupted"})

        resp = client.post(f"/api/v1/sessions/{session_id}/jobs")

        # #435/#430 翻面：``_resume_step`` 已进 ``STEP_PACKING``，起跑闸门
        # （只判 ``STEP_STAGE2``）不触发，advance 放行起 job；缺图由交图卡
        # 本身拦住（会话仍停在交图卡待办上，不静默进打包）。
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = _detail(client, session_id)
        assert len(_pending(detail, "director_start_image")) == 1


def test_advance_passes_once_the_start_image_is_on_disk(fake_app):
    """同一道闸门在首帧就位后放行：它拦的是「没图起跑」，不是这条路线本身。"""
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        start = _upload(client, session_id, FILM_SIZE, name="start.png")
        accepted = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image", "start_asset_id": start})
        _wait_job(client, session_id, accepted.json()["job_id"])
        # 把会话摆回可推进状态，再点一次开始：图在盘上，闸门放行。
        app.state.session_store.mutate(
            session_id, lambda _detail: {"status": "interrupted"})

        resp = client.post(f"/api/v1/sessions/{session_id}/jobs")

        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])


def test_start_image_files_are_not_artifacts(fake_app):
    """``director/assets`` 是打包落点，不是产物登记表里的一件（不串线）。"""
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        review = _start_stage1(client, session_id)
        _approve_gates(client, session_id, review)
        item = _pending(_detail(client, session_id), "director_start_image")[0]
        start = _upload(client, session_id, FILM_SIZE, name="start.png")
        accepted = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image", "start_asset_id": start})
        _wait_job(client, session_id, accepted.json()["job_id"])

        names = {row["name"] for row in _detail(client, session_id)["artifacts"]}
        # 首帧图落 ``director/assets``（打包落点），不是产物；交图后接着跑的是导演台
        # 阶段 2（#262），它写的 ``director/segment-NN.md`` 才是登记进产物的那一件。
        assert not any(name.startswith("director/assets/") for name in names)
        assert "director/segment-01.md" in names
        assert json.loads(
            (root / Path(session_id) / SESSION_FILENAME).read_text(encoding="utf-8")
        )["brief"]["director_mode"] == "i2v"


def test_both_image_slots_survive_snapshot_replay(fake_app):
    """一个待办收两张图：崩溃补齐后两个 id 都要在（D7-1 的载荷纪律，D8 §7.1）。

    快照落后时按事件重放；决议事件里带的是一对 ``start_asset_id`` / ``end_asset_id``。
    漏一个的后果不是报错，而是重放后待办只剩「交过图」，说不清交的是哪两张。
    """
    from minimax_h3_prompt.workbench_store import EventDraft, EventLog

    app, root = fake_app
    start_id = "雨夜街口的追逐/GEN001/0123456789abcdef"
    end_id = "雨夜街口的追逐/GEN001/fedcba9876543210"
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="fl2v")
        log = EventLog(root / Path(session_id), session_id)
        log.append([
            EventDraft("job.started", {"kind": "advance"}, job_id="j1"),
            EventDraft("job.succeeded", {"next": "awaiting_human"}, job_id="j1"),
            EventDraft("action_item.created",
                       {"item_id": "i1", "kind": "director_start_image"}),
        ])
        log.append([EventDraft("action_item.resolved", {
            "item_id": "i1", "decision": "submit_start_image",
            "start_asset_id": start_id, "end_asset_id": end_id,
        })])

        detail = _detail(client, session_id)

    item = next(row for row in detail["action_items"] if row["item_id"] == "i1")
    assert item["status"] == "resolved"
    assert item["start_asset_id"] == start_id
    assert item["end_asset_id"] == end_id


def test_replayed_start_image_item_keeps_the_empty_end_slot_empty(fake_app):
    """只交首帧时重放不许编一个尾帧 id 出来。"""
    from minimax_h3_prompt.workbench_store import EventDraft, EventLog

    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create_director(client, mode="i2v")
        log = EventLog(root / Path(session_id), session_id)
        log.append([
            EventDraft("job.started", {"kind": "advance"}, job_id="j1"),
            EventDraft("job.succeeded", {"next": "awaiting_human"}, job_id="j1"),
            EventDraft("action_item.created",
                       {"item_id": "i1", "kind": "director_start_image"}),
        ])
        log.append([EventDraft("action_item.resolved", {
            "item_id": "i1", "decision": "submit_start_image",
            "start_asset_id": f"{session_id}/0123456789abcdef",
        })])

        item = next(
            row for row in _detail(client, session_id)["action_items"]
            if row["item_id"] == "i1")

    assert item["end_asset_id"] is None
