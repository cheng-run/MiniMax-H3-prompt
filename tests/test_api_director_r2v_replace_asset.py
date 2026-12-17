"""#434「r2v 素材替换只废引用段」：假管线驱动的端到端验收。

现场：三段 r2v（猴补规划），两件台账素材（橘猫 1、台灯 2），段 1/2 子集含橘猫、
段 3 子集只含台灯（写段后直接改子集表造双向现场，子集按种子的真实性由
``compute_segment_scope`` 在补写时重算）。替换橘猫后断言：

- 引用集 == 作废集（双向）：段 1/2 的段文件被删后回盘（补写）、段行回 ``pending``；
  段 3 的段文件、子集条目、段行字段与替换前逐字节相同；
- 台账同一行换正本：编号、语义名、状态、轮次不变，另一件台账逐字不动；
- 导演包强制重打：包内挂新正本字节，旧 zip 不在（删后重打）；
- 失败文案点名：同内容替换回 422 点名语义名；非 r2v 会话回 409
  ``asset_replace_unsupported``；未定稿件回 409 点名当前状态。

不走真实模型：假管线驱动到记录（planning/build_chat_model 全桩），写段与子集
重算走真实 ``compute_segment_scope``。
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import fake_pipeline
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director.frames import (
    DirectorPlan,
    DirectorSegment,
    give_images_for,
    is_guided,
)
from minimax_h3_prompt.director.prompts import (
    load_segment_assets,
    segment_path,
    write_segment_assets,
)
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import load_session
from workbench_client import workbench_client

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0,
    director_settings=lambda: __import__(
        "minimax_h3_prompt.director.pack", fromlist=["DirectorPackSettings"],
    ).DirectorPackSettings(
        width=736, height=1280, ref_max_size=864, ref_image_size="match"),
    director_comfy_output_root=lambda: Path("unused-comfy-output"),
)
CAT = "桩素材1"
LAMP = "桩素材2"


class _NoModel:
    def __call__(self):  # pragma: no cover - 被调到就是失败
        raise AssertionError("桩管线不许建真实模型")


def _png(seed: int = 0) -> bytes:
    import io

    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), (seed % 256, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _wait_until(client, session_id: str, predicate, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _wait_idle(client, session_id: str, timeout: float = 60.0) -> dict:
    def idle(body: dict) -> bool:
        return body["status"] != "running" and not any(
            job["status"] == "running" for job in body["jobs"])
    return _wait_until(client, session_id, idle, timeout)


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _upload(client, session_id: str, payload: bytes, filename: str,
            *, name: str | None = None, content_type: str = "image/png") -> dict:
    files = {"file": (filename, payload, content_type)}
    data = {} if name is None else {"name": name}
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets", files=files, data=data)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _resolve(client, session_id: str, item_id: str, body: dict):
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve", json=body)
    assert resp.status_code == 202, resp.text
    return resp.json()


def _triple_r2v_plan(mode, total_s):
    """r2v 三段桩规划（fake_pipeline 只给 fl2v/i2v 造多段，这里同法补 r2v）。

    帧网格照 fl2v 三段口径（107/107/119，收尾引导导出 17×7）——引导段
    导出帧须过 17k 网格（ADR 0024），三段各 107 会在段 3 读回时炸。
    """
    rows = [(1, "opening", 0, 107, 107),
            (2, "camera_cut", 107, 107, 107),
            (3, "ending", 214, 107, 119)]
    segments = tuple(
        DirectorSegment(
            index=index, type=seg_type, guided=is_guided(seg_type),
            start_frame=start, end_frame=start + export,
            declared_frames=declared, export_frames=export,
            summary=f"第 {index} 段（桩三段）",
            end_hook=f"第 {index} 段落定画面",
            give_images=tuple(give_images_for(seg_type, "r2v")))
        for index, seg_type, start, declared, export in rows)
    return DirectorPlan(mode=mode, total_frames=333, segments=segments)


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv("MINIMAX_FAKE_PIPELINE", "1")
    monkeypatch.setattr(model_factory, "build_chat_model", _NoModel())
    monkeypatch.setattr(fake_pipeline, "director_plan", _triple_r2v_plan)
    # 写段桩按段点名不同子集：段 1/2 含橘猫、段 3 只含台灯——子集由真实
    # compute_segment_scope 按正文算，双向等式钉的是「反查集 == 作废集」。
    from minimax_h3_prompt.api import jobs as jobs_module

    original = fake_pipeline.director_segment_reply

    def _reply(step: str = "") -> str:
        return original()

    monkeypatch.setattr(jobs_module, "build_chat_model",
                        lambda: fake_pipeline.StubChatModel(original()))
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


def _drive_to_packed(client, session_id: str) -> dict:
    """素材循环 → 三段写段 → 打包，停在等段视频。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    # #435 旧链删除后 r2v 也走统一链两卡（镜头审→词终审），终审通过才进素材循环；
    # 旧 ``stage1_review`` 单卡路径不存在，逐卡 approve 到素材待办出现。
    for gate in ("mainstream_shot_review", "mainstream_prompt_review"):
        detail = _wait_until(
            client, session_id, lambda body, g=gate: _pending(body, g))
        review = _pending(detail, gate)[0]
        resolved = _resolve(client, session_id, review["item_id"],
                            {"decision": "approve"})
        assert "job_id" in resolved, resolved
        _wait_idle(client, session_id)
    detail = _wait_until(
        client, session_id, lambda body: _pending(body, "asset_image"))
    # 第 1 件同号重交一次（桩校对第一轮判不过，与单段闭环同一条）。
    todo = [item for item in _pending(detail, "asset_image")
            if item["asset_index"] == 1][0]
    _resolve(client, session_id, todo["item_id"],
             {"asset_id": _upload(client, session_id, _png(11), "cat-1.png")["asset_id"]})
    detail = _wait_until(
        client, session_id,
        lambda body: [item for item in _pending(body, "asset_image")
                      if item["asset_index"] == 1 and item["reason"]])
    reopened = [item for item in _pending(detail, "asset_image")
                if item["asset_index"] == 1][0]
    _resolve(client, session_id, reopened["item_id"],
             {"asset_id": _upload(client, session_id, _png(12), "cat-2.png")["asset_id"]})
    detail = _wait_until(
        client, session_id,
        lambda body: any(item["asset_index"] == 2
                         for item in _pending(body, "asset_image")))
    todo2 = [item for item in _pending(detail, "asset_image")
             if item["asset_index"] == 2][0]
    _resolve(client, session_id, todo2["item_id"],
             {"asset_id": _upload(client, session_id, _png(13), "lamp-1.png")["asset_id"]})
    return _wait_idle(client, session_id)


def test_r2v_asset_replace_invalidates_exactly_the_referencing_segments(
    fake_app, tmp_path,
):
    app, root = fake_app
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "director", "variant": "T2VA", "duration": 14.0,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信 r2v 替换",
            "director_mode": "r2v", "director_node_id": "node-r2v",
            "canvas": {"width": 736, "height": 1280}})
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        # 零素材起跑（2026-12-17 修正）：两件素材由阶段 1 派生（桩名 桩素材1/2），
        # 素材循环第 1 件定稿交回的是 _png(12)（见 ``_drive_to_packed``）。
        detail = _drive_to_packed(client, session_id)

        directory = root / Path(session_id)
        cat_original = _png(12)
        cat = next(
            row for row in load_session(directory).asset_ledger
            if row["kind"] == "picture" and row["number"] == 1)
        plan = (directory / "director" / "plan.json")
        assert plan.is_file()
        for index in (1, 2, 3):
            assert segment_path(directory, index).is_file(), index

        # 造双向现场：段 3 摘掉橘猫（桩回复三段同文点名 <Picture 1>，先对齐
        # 为已知分布——子集条目按真实写段落的同口直接写，替换后补写时还会
        # 被真实 compute_segment_scope 重算回去，故断言只钉另两段的字节）。
        scopes_before = load_segment_assets(directory)
        write_segment_assets(directory, {
            3: [{"new": 1, "original": 2, "name": LAMP}],
        })
        scopes_before = load_segment_assets(directory)
        # 桩回复三段都点名 <Picture 1>：段 1/2 子集含 1，段 3 刚被摘成只含 2。
        referencing_before = {
            index for index, entries in scopes_before.items()
            if any(entry["original"] == 1 for entry in entries)}
        assert referencing_before == {1, 2}
        untouched_segment_bytes = segment_path(directory, 3).read_bytes()
        untouched_subset = scopes_before[3]
        untouched_row = next(row for row in detail["segments"] if row["index"] == 3)
        untouched_ledger_cat7ang = next(
            row for row in load_session(directory).asset_ledger
            if row["kind"] == "picture" and row["number"] == 2)

        # 替换橘猫：新正本先走普通素材上传（不带语义名）。
        replacement_bytes = _png(77)
        replacement = _upload(client, session_id, replacement_bytes, "cat-new.png")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/assets/{cat['asset_id']}/replace",
            json={"new_asset_id": replacement["asset_id"]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["kind"] == "asset_replace"
        job = resp.json()
        assert job["status"] == "running"
        detail = _wait_until(
            client, session_id,
            lambda body: not any(j["status"] == "running" for j in body["jobs"])
            and body["status"] != "running")
        settled = _wait_idle(client, session_id)

        # 台账：同号换正本，另一件逐字不动。
        ledger = {row["number"]: row for row in load_session(directory).asset_ledger
                  if row["kind"] == "picture"}
        assert ledger[1]["asset_id"] == replacement["asset_id"]
        assert ledger[1]["sha256"] == hashlib.sha256(replacement_bytes).hexdigest()
        assert ledger[1]["name"] == CAT and ledger[1]["status"] == "passed"
        assert ledger[2] == untouched_ledger_cat7ang

        # 引用集 == 作废集（双向）：段 1/2 被废后补写回盘、段行已推离 passed
        # （收尾起的段 job 按盘重挂 segment_video，于是是 waiting_video，
        # 不再是旧的 passed）；段 3 的段文件字节、子集、段行字段与替换前相同。
        rows = {row["index"]: row for row in settled["segments"]}
        assert rows[1]["status"] != "passed"
        assert rows[2]["status"] != "passed"
        assert rows[3] == untouched_row
        assert segment_path(directory, 3).read_bytes() == untouched_segment_bytes
        scopes_after = load_segment_assets(directory)
        assert scopes_after[3] == untouched_subset
        # 重算后的子集仍含被换素材的段正是 1/2（桩回复补写时仍点名 <Picture 1>）。
        assert {index for index, entries in scopes_after.items()
                if any(entry["original"] == 1 for entry in entries)} == {1, 2}

        # 导演包已强制重打：包里挂的是新正本字节，旧包不在。
        import zipfile

        pack_path = directory / "director" / "initial.mmxpack.zip"
        assert pack_path.is_file()
        with zipfile.ZipFile(pack_path) as archive:
            contents = {
                name: archive.read(name) for name in archive.namelist()
                if name.endswith(".png")}
        assert replacement_bytes in contents.values()
        assert cat_original not in contents.values()

        # job 详情点名素材与废了哪几段（``_succeed_job`` 落盘键是 ``detail``）。
        job_body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job['job_id']}").json()
        assert CAT in job_body.get("detail", "")
        assert job_body["kind"] == "asset_replace"


def test_r2v_asset_replace_rejects_same_content_and_off_route(tmp_path):
    """失败文案点名：同内容 422、非 r2v 409、未定稿 409（#434）。"""
    from minimax_h3_prompt.api.app import create_app as make_app

    app = make_app(sessions_root=tmp_path)
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "director", "variant": "T2VA", "duration": 4.0,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信 r2v 拒绝面",
            "director_mode": "r2v", "director_node_id": "node-r2v"})
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        cat = _upload(client, session_id, _png(1), "cat.png", name=CAT)
        # 台账刚上传是 ``registered``：先撞「还没定稿」409 点名当前状态。
        other = _upload(client, session_id, _png(9), "cat-other.png")
        resp2 = client.post(
            f"/api/v1/sessions/{session_id}/assets/{cat['asset_id']}/replace",
            json={"new_asset_id": other["asset_id"]})
        assert resp2.status_code == 409, resp2.text
        assert resp2.json()["code"] == "asset_replace_unsupported"
        assert "registered" in resp2.json()["detail"] or CAT in resp2.json()["detail"]

        # 置定稿后测同内容：与现行正本同一份字节回 422 点名语义名。
        app.state.session_store.mutate(session_id, lambda detail: {"asset_ledger": [
            ({**entry, "status": "passed"} if entry["kind"] == "picture" else entry)
            for entry in detail.asset_ledger_snapshot()]})
        same = _upload(client, session_id, _png(1), "cat-same.png")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/assets/{cat['asset_id']}/replace",
            json={"new_asset_id": same["asset_id"]})
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "asset_image_invalid"
        assert CAT in resp.json()["detail"]

        # 非 r2v 路线：同样 409 asset_replace_unsupported，先判路线。
        created_t2v = client.post("/api/v1/sessions", json={
            "mode": "director", "variant": "T2VA", "duration": 4.0,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信 t2v 拒绝面",
            "director_mode": "t2v", "director_node_id": "node-t2v"})
        t2v_id = created_t2v.json()["session_id"]
        plain = _upload(client, t2v_id, _png(3), "plain.png")
        resp3 = client.post(
            f"/api/v1/sessions/{t2v_id}/assets/{plain['asset_id']}/replace",
            json={"new_asset_id": plain["asset_id"]})
        assert resp3.status_code == 409, resp3.text
        assert resp3.json()["code"] == "asset_replace_unsupported"
        assert "r2v" in resp3.json()["detail"]
