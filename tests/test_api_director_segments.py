"""D8-4（#264）：导演台段循环——按需词、段视频回交与数帧判定（spec #253 §8.3 / §8.4 / §10）。

四层判据：

1. **产物登记**：``director/firstframe-NN.md`` / ``director/tailframe-NN.md`` 各是一种
   kind，产物分区按 kind 读得到；
2. **判据边界**：两种导出形态都认；有引导段的容差边界；容差改 0 必须变红；
3. **段循环**：打包完成后自动进 ``segmenting``；切镜段先产首帧词并挂
   ``director_segment_image``，收图后写尾帧词并挂 ``segment_video``；``ending`` 有
   全片尾帧时跳过尾帧词；
4. **回交判定**：读不出 → 422 ``video_unreadable``；帧数判不过 → 422
   ``frame_mismatch`` 并点名「请确认贴的是本段成片」；通过后追加账本行、段进 passed、
   下一段待办自动挂上；被拒的段绝不落成 passed。
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from minimax_h3_prompt import model_factory, workbench_store
from minimax_h3_prompt.api import fake_pipeline
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director import companion, ledger
from minimax_h3_prompt.director.frames import (
    DirectorPlan,
    DirectorSegment,
    give_images_for,
    is_guided,
)
from minimax_h3_prompt.director.pack import DirectorPackSettings
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.workbench_store import EVENT_TYPES
from workbench_client import workbench_client

ENV = "MINIMAX_FAKE_PIPELINE"
RUNTIME_TOLERANCE = 5


# ---------------------------------------------------------------------------
# 段表：fl2v 三段（开场 / 切镜 / 收尾），帧全部落在 17k+5 网格上
# ---------------------------------------------------------------------------

def _segment(index: int, segment_type: str, start: int, declared: int,
             export: int | None = None) -> DirectorSegment:
    guided = is_guided(segment_type)
    export = export if export is not None else declared
    return DirectorSegment(
        index=index, type=segment_type, guided=guided,
        start_frame=start, end_frame=start + export,
        declared_frames=declared, export_frames=export,
        summary=f"第 {index} 段（桩）", end_hook=f"第 {index} 段落定画面（桩）",
        give_images=tuple(give_images_for(segment_type, "fl2v")),
    )


# 107 = 17×6+5；有引导段（ending）的导出帧必须是 17 的倍数（119 = 17×7，声明 107）。
# 切镜是硬切、不开段间引导，所以它就是 107（无引导段导出＝声明）。累计 107+107+119=333。
PLAN = DirectorPlan(mode="fl2v", total_frames=333, segments=(
    _segment(1, "opening", 0, 107),
    _segment(2, "camera_cut", 107, 107),
    _segment(3, "ending", 214, 107, export=119),
))


def _runtime(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0,
        director_settings=lambda: DirectorPackSettings(
            width=736, height=1280, ref_max_size=864, ref_image_size="match"),
        director_comfy_output_root=lambda: tmp_path / "comfy-output",
        director_frame_tolerance=lambda: RUNTIME_TOLERANCE,
    )


def _png(size: tuple[int, int] = (736, 1280)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (40, 60, 100)).save(buffer, format="PNG")
    return buffer.getvalue()


def _mp4(tmp_path: Path, frames: int, tag: str) -> bytes:
    """桩造一条精确帧数的 mp4：走与真实回交同一条上传/嗅探路径。"""
    path = tmp_path / f"{tag}.mp4"
    fake_pipeline.write_director_segment_video(path, frames)
    return path.read_bytes()


def _upload(client, session_id: str, name: str, payload: bytes,
            media: str) -> str:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (name, payload, media)})
    assert resp.status_code == 201, resp.text
    return resp.json()["asset_id"]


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


def _detail(client, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _segment_row(detail: dict, index: int) -> dict:
    return next(row for row in detail["segments"] if row["index"] == index)


def _resolve(client, session_id: str, item_id: str, body: dict):
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve", json=body)


@pytest.fixture
def director_app(tmp_path, monkeypatch):
    """桩管线 + 固定三段表（开场/切镜/收尾）；真实模型一调就抛。"""
    app, root = _build_app(tmp_path, monkeypatch, _runtime(tmp_path))
    return app, root, tmp_path


def _build_app(tmp_path: Path, monkeypatch, runtime):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))
    monkeypatch.setattr(fake_pipeline, "director_plan",
                        lambda mode, total_s: PLAN)
    root = tmp_path / "sessions"
    return create_app(sessions_root=root, runtime_config=runtime), root


def _create(client, mode: str = "fl2v", duration: float = 14.375) -> str:
    response = client.post("/api/v1/sessions", json={
        "mode": "director", "plot": "雨夜街口的追逐", "duration": duration,
        "director_mode": mode, "director_node_id": "node-42", "canvases": {},
    })
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def _run_to_first_todo(client, session_id: str, *,
                       end_asset: bool = False) -> dict:
    """阶段 1 → 审查通过 → 开场首帧 → 规划/写段 → 打包 → 第 1 段待办。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    review = _pending(_detail(client, session_id), "stage1_review")[0]
    approved = _resolve(client, session_id, review["item_id"], {"decision": "approve"})
    assert approved.status_code == 202, approved.text
    # 导演台 fl2v 通过审查只挂待办，不起任务（闸门分支）。
    assert approved.json() is None

    start_todo = _pending(_detail(client, session_id), "director_start_image")[0]
    start_asset = _upload(client, session_id, "start.png", _png(), "image/png")
    body = {
        "decision": "submit_start_image", "start_asset_id": start_asset}
    if end_asset:
        body["end_asset_id"] = _upload(
            client, session_id, "film-end.png", _png(), "image/png")
    submitted = _resolve(client, session_id, start_todo["item_id"], body)
    assert submitted.status_code == 202, submitted.text
    assert _wait_job(
        client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
    detail = _wait_idle(client, session_id)
    # 打包完成后段循环自动跑第一件，停在等视频。
    assert _pending(detail, "segment_video"), detail["action_items"]
    return detail


def _submit_video(client, session_id: str, payload: bytes, name: str):
    detail = _detail(client, session_id)
    todo = _pending(detail, "segment_video")[0]
    asset = _upload(client, session_id, name, payload, "video/mp4")
    return _resolve(client, session_id, todo["item_id"], {"video_asset_id": asset})


def _pass_segment(client, session_id: str, payload: bytes, name: str) -> dict:
    submitted = _submit_video(client, session_id, payload, name)
    assert submitted.status_code == 202, submitted.text
    assert _wait_job(
        client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
    return _wait_idle(client, session_id)


# ---------------------------------------------------------------------------
# 1. 产物登记（纯登记表）：两种按需词各是一种 kind
# ---------------------------------------------------------------------------

def test_director_prompt_artifacts_are_registered_as_text():
    first = workbench_store.artifact_spec("director/firstframe-02.md")
    assert first is not None
    assert first.kind == "director_first_frame_prompt"
    assert first.media_type is None

    tail = workbench_store.artifact_spec("director/tailframe-03.md")
    assert tail is not None
    assert tail.kind == "director_tailframe_prompt"
    assert tail.media_type is None

    # 段词与简报的登记不受影响（同一个 director/ 目录，按文件名分支）。
    assert workbench_store.artifact_spec("director/segment-01.md").kind == (
        "director_segment_prompt")
    assert workbench_store.artifact_spec("director/briefing-01.md").kind == (
        "director_briefing")


# ---------------------------------------------------------------------------
# 2. 判据边界（纯函数）：两种导出形态、容差边界、容差改 0 变红
# ---------------------------------------------------------------------------

def test_judge_accepts_single_and_merged_export_forms():
    cut = PLAN.segments[1]
    # 单段导出：本段 export_frames。
    single = companion.judge_video_evidence(
        cut, actual_frames=cut.export_frames, plan=PLAN,
        tolerance=RUNTIME_TOLERANCE)
    assert single.passed and single.code == companion.CODE_FRAME_OK
    # 前 2 段合并导出：总帧 = 第 2 段 end_frame。
    merged = companion.judge_video_evidence(
        cut, actual_frames=PLAN.segments[1].end_frame, plan=PLAN,
        tolerance=RUNTIME_TOLERANCE)
    assert merged.passed
    # 整片合并导出：总帧 = 末段 end_frame。
    whole = companion.judge_video_evidence(
        cut, actual_frames=PLAN.total_frames, plan=PLAN,
        tolerance=RUNTIME_TOLERANCE)
    assert whole.passed


def test_judge_tolerance_boundary_and_zero_tolerance_turns_red():
    ending = PLAN.segments[2]
    short = ending.export_frames - RUNTIME_TOLERANCE
    assert companion.judge_video_evidence(
        ending, actual_frames=short, plan=PLAN,
        tolerance=RUNTIME_TOLERANCE).passed
    assert not companion.judge_video_evidence(
        ending, actual_frames=short, plan=PLAN, tolerance=0).passed
    # 超一位也不行：超出容差就是报红，不是「差不多」。
    assert not companion.judge_video_evidence(
        ending, actual_frames=ending.export_frames - RUNTIME_TOLERANCE - 1,
        plan=PLAN, tolerance=RUNTIME_TOLERANCE).passed


def test_default_tolerance_comes_from_the_constant():
    """容差从模块常量派生：把常量改成 0 时这条必须变红（变异守卫）。

    少 1 帧是相位对齐的合法形态（#112 现场），默认容差必须放行它；不显式传
    ``tolerance``，判据才会真去读 ``DIRECTOR_FRAME_TOLERANCE``。
    """
    ending = PLAN.segments[2]
    assert companion.judge_video_evidence(
        ending, actual_frames=ending.export_frames - 1, plan=PLAN).passed


def test_judge_rejects_videos_that_are_not_this_segment():
    cut = PLAN.segments[1]
    verdict = companion.judge_video_evidence(
        cut, actual_frames=PLAN.total_frames + 500, plan=PLAN,
        tolerance=RUNTIME_TOLERANCE)
    assert not verdict.passed
    assert "请确认贴的是本段成片" in verdict.message


# ---------------------------------------------------------------------------
# 3. 段循环：按需词、段首图待办、账本与段状态
# ---------------------------------------------------------------------------

def test_director_segment_loop_runs_all_three_segments(director_app):
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        detail = _run_to_first_todo(client, session_id)
        directory = root / Path(session_id)

        # 第 1 段（开场）只要视频，没有按需词。
        opening = _segment_row(detail, 1)
        assert opening["status"] == "waiting_video"
        assert opening["declared_frames"] == 107
        assert opening["export_frames"] == 107
        assert not (directory / "director" / "firstframe-01.md").exists()

        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 107, "opening"), "opening.mp4")
        assert _segment_row(detail, 1)["status"] == "passed"

        # 第 2 段（切镜）：首帧词自动产出，等用户挂这一段的图。
        assert (directory / "director" / "firstframe-02.md").is_file()
        image_todo = _pending(detail, "director_segment_image")
        assert len(image_todo) == 1 and image_todo[0]["segment_index"] == 2
        assert _segment_row(detail, 2)["status"] == "pending"

        image_asset = _upload(client, session_id, "cut.png", _png(), "image/png")
        submitted = _resolve(client, session_id, image_todo[0]["item_id"], {
            "decision": "submit_segment_image", "asset_id": image_asset})
        assert submitted.status_code == 202, submitted.text
        assert _wait_job(
            client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        # 收图后自动写尾帧词，再挂本段视频待办。
        assert (directory / "director" / "tailframe-02.md").is_file()
        assert _segment_row(detail, 2)["status"] == "waiting_video"
        assert _pending(detail, "segment_video")

        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 214, "cut"), "cut-merged.mp4")
        assert _segment_row(detail, 2)["status"] == "passed"

        # 第 3 段（收尾）：尾帧词以第 2 段成片末帧为起点，自动产出。
        assert (directory / "director" / "tailframe-03.md").is_file()
        assert _segment_row(detail, 3)["status"] == "waiting_video"
        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 119, "ending"), "ending.mp4")
        assert _segment_row(detail, 3)["status"] == "passed"
        assert detail["status"] == "awaiting_human"

        # 段产出账与 CLI 同一本：三段各一行 output，实际帧数对得上。
        rows = ledger.read_director_rows(directory)
        outputs = [row for row in rows if row["event"] == "output"]
        assert [row["segment"] for row in outputs] == [1, 2, 3]
        assert [row["actual_frames"] for row in outputs] == [107, 214, 119]
        assert all(row["video_sha256"] for row in outputs)

        # 两种按需词都登记成产物，按 kind 读得到。
        kinds = {item["kind"] for item in detail["artifacts"]}
        assert "director_first_frame_prompt" in kinds
        assert "director_tailframe_prompt" in kinds

        # 十种事件类型闭集不变。
        events = [
            json.loads(line)
            for line in (directory / "events.jsonl").read_text(
                encoding="utf-8").splitlines() if line.strip()]
        assert len(EVENT_TYPES) == 10
        assert {event["type"] for event in events} <= set(EVENT_TYPES)


def test_finalize_retry_does_not_duplicate_the_ledger_row(director_app):
    """崩溃重试同段收尾：账本行不重复（追加式账不会自己去重），段仍能通过。"""
    from minimax_h3_prompt.session_store import SESSION_FILENAME

    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        directory = root / Path(session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        assert len(ledger.read_director_rows(directory)) == 1

        # 模拟「同步判帧已过、慢收尾前崩溃」：段停在 validating，会话可再 advance。
        session_file = directory / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["status"] = "interrupted"
        for row in raw["segments"]:
            if row["index"] == 1:
                row["status"] = "validating"
        session_file.write_text(
            json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        resumed = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert resumed.status_code == 202, resumed.text
        assert _wait_job(
            client, session_id, resumed.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)

        assert _segment_row(detail, 1)["status"] == "passed"
        outputs = [
            row for row in ledger.read_director_rows(directory)
            if row["event"] == "output"]
        assert [row["segment"] for row in outputs] == [1]


def test_ending_skips_tailframe_when_film_end_is_present(director_app):
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id, end_asset=True)
        directory = root / Path(session_id)

        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        detail = _detail(client, session_id)
        image_todo = _pending(detail, "director_segment_image")[0]
        image_asset = _upload(client, session_id, "cut.png", _png(), "image/png")
        submitted = _resolve(client, session_id, image_todo["item_id"], {
            "decision": "submit_segment_image", "asset_id": image_asset})
        assert submitted.status_code == 202, submitted.text
        assert _wait_job(
            client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, session_id)

        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 214, "c"), "c.mp4")
        assert _segment_row(detail, 3)["status"] == "waiting_video"
        # 作者给的全片尾帧存在时，ending 不写尾帧词、不花模型调用。
        assert not (directory / "director" / "tailframe-03.md").exists()
        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 119, "e"), "e.mp4")
        assert _segment_row(detail, 3)["status"] == "passed"


# ---------------------------------------------------------------------------
# 4. 回交判定：读不出 / 帧数不符 / 被拒的段绝不落 passed
# ---------------------------------------------------------------------------

def test_unreadable_video_is_422_video_unreadable(director_app):
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        # 扩展名与嗅探都对得上 mp4，但内容不是可解码视频。
        bad = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        submitted = _submit_video(client, session_id, bad, "bad.mp4")
        assert submitted.status_code == 422, submitted.text
        assert submitted.json()["code"] == "video_unreadable"
        detail = _detail(client, session_id)
        assert _segment_row(detail, 1)["status"] == "waiting_video"
        assert not ledger.read_director_rows(root / Path(session_id))


# ---------------------------------------------------------------------------
# 5. 换一段（导演台级联，#265）
# ---------------------------------------------------------------------------

def _cache_directory(tmp_path: Path) -> Path:
    """本会话的插件段缓存目录：缓存名空、节点 id 固定 node-42（``_create``）。"""
    return tmp_path / "comfy-output" / "minimax_seg_cache" / "node-42"


def _plant_cache(directory: Path, segments: tuple[int, ...]) -> list[Path]:
    """按插件的 0 基文件名造段缓存（帧 + meta），返回造出来的路径。"""
    directory.mkdir(parents=True, exist_ok=True)
    planted: list[Path] = []
    for segment in segments:
        for suffix in (".frames.mkv", ".meta.json"):
            path = directory / f"seg_{segment - 1:04d}{suffix}"
            path.write_bytes(f"cache-{segment}".encode("utf-8"))
            planted.append(path)
    return planted


def test_director_reopen_cascades_and_deletes_only_the_downstream_cache(
        director_app):
    """换第 2 段：第 2、3 段作废并删缓存，第 1 段一行不动、一个文件不动。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        _run_to_first_todo(client, session_id)
        planted = _plant_cache(cache_directory, (1, 2, 3))
        keeper = cache_directory / "notes.txt"
        keeper.write_text("不是段缓存，谁也别碰", encoding="utf-8")
        # 从第 1、2 段依次通过（缓存文件已就位，通过行会照记缓存路径）。
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        _submit_cut_image(client, session_id)
        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 214, "c"), "c.mp4")
        assert _segment_row(detail, 2)["status"] == "passed"
        assert _segment_row(detail, 3)["status"] == "waiting_video"
        first_video = _segment_row(detail, 1)["video_asset_id"]
        assert (root / Path(session_id) / "director" / "tailframe-03.md").is_file()

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/2/reopen")
        assert response.status_code == 200, response.text
        # 导演台换段没有「立刻可返回的待办」：按需词由随后的段 job 产出。
        assert response.json() is None

        settled = _wait_idle(client, session_id)
        rows = {row["index"]: row for row in settled["segments"]}
        assert rows[1]["status"] == "passed"
        assert rows[1]["video_asset_id"] == first_video
        assert rows[2]["status"] == "waiting_video"
        assert rows[2]["video_asset_id"] == ""
        assert rows[3]["status"] == "pending"
        assert rows[3]["video_asset_id"] == ""
        # 第 1 段的缓存与账一行不动；第 2、3 段的缓存按 seg_XXXX.* 形态删除。
        deleted = {path for path in planted if not path.exists()}
        assert {path.name for path in deleted} == {
            "seg_0001.frames.mkv", "seg_0001.meta.json",
            "seg_0002.frames.mkv", "seg_0002.meta.json"}
        assert keeper.is_file() and cache_directory.is_dir()
        # 账只追加：两者的旧 output 行原样保留，第 2 段追加一条 invalidate。
        # 第 3 段本来就没通过（等视频），没有通过行可作废——账是证据，不是日志。
        ledger_rows = ledger.read_director_rows(root / Path(session_id))
        assert [row["segment"] for row in ledger_rows
                if row["event"] == "output"] == [1, 2]
        invalidated = [row for row in ledger_rows if row["event"] == "invalidate"]
        assert [row["segment"] for row in invalidated] == [2]
        assert all("用户换第 2 段" in row["reason"] for row in invalidated)
        assert sorted(ledger.passed_director_rows(root / Path(session_id))) == [1]
        # 第 2 段的按需词被级联删掉后重新生成，段 job 停在等本段视频。
        assert (root / Path(session_id) / "director" / "tailframe-02.md").is_file()
        # 第 3 段的尾帧词属于更下游：还没走到，不重写。
        assert not (root / Path(session_id) / "director" / "tailframe-03.md").exists()
        assert [item["segment_index"] for item in _pending(settled, "segment_video")] == [2]


def _pass_first_segment(client, session_id: str, tmp_path: Path) -> dict:
    """走到「第 1 段通过、第 2 段等图/等视频」——换第 1 段的最小现场。"""
    _run_to_first_todo(client, session_id)
    return _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")


def test_cache_directory_outside_the_configured_root_is_rejected_by_itself():
    """目录级判据是独立的一道：符号链接造不出来的机器上也照样咬得住。

    逐文件校验的基准就是这个目录——目录被链接到根外时它跟着一起跑出去，
    所以必须在调用 ``cascade_rerun`` 之前单独判一次。
    """
    from minimax_h3_prompt.api.jobs import _require_cache_inside_root
    from minimax_h3_prompt.workbench_store import CacheOutOfRoot

    root = Path("D:/comfy-output")
    _require_cache_inside_root(root, root / "minimax_seg_cache" / "node-42")
    with pytest.raises(CacheOutOfRoot) as caught:
        _require_cache_inside_root(root, root.parent / "elsewhere" / "node-42")
    assert "不在配置根内" in str(caught.value)


def test_cli_rewrite_cache_delete_refuses_a_cache_directory_linked_outside_the_root(
        tmp_path):
    """CLI 改词删缓存也补目录级判据（#394 复审 B1）：目录被链到根外时零删除。

    工作台的受保护口一直有这一道，CLI 的 ``delete_rewritten_segment_cache`` 此前
    直调删除件——``delete_segment_cache`` 的逐文件校验以该目录为基准，目录本身是
    链接时跟着跑出去，等于没校验。行为保持现行「返回未能删文案、不抛」（改词已
    生效不拖成失败），但**一个文件都不删**必须成立。
    """
    from types import SimpleNamespace

    from minimax_h3_prompt.ui.wizard_director import delete_rewritten_segment_cache

    root = tmp_path / "comfy-output"
    cache_directory = root / "minimax_seg_cache" / "node-42"
    cache_directory.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-cache"
    outside.mkdir()
    victim = outside / "seg_0000.frames.mkv"
    victim.write_bytes(b"outside-segment-cache")
    try:
        cache_directory.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"本机建不了符号链接：{exc}")

    note = delete_rewritten_segment_cache(
        config=SimpleNamespace(director_comfy_output_root=lambda: root),
        brief=SimpleNamespace(director_cache_name="", director_node_id="node-42"),
        segment_index=1)
    assert "未能删本段旧缓存" in note
    assert victim.read_bytes() == b"outside-segment-cache"


def test_reopen_refuses_a_cache_file_symlinked_outside_the_root(director_app):
    """段文件被链接到根外：400 且**一个文件都不删**，快照与账也不动。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        detail = _pass_first_segment(client, session_id, tmp_path)
        assert _segment_row(detail, 1)["status"] == "passed"
        planted = _plant_cache(cache_directory, (1, 2, 3))
        outside = tmp_path / "precious.mkv"
        outside.write_bytes(b"must-not-be-touched")
        link = cache_directory / "seg_0000.frames.mkv"
        link.unlink()
        try:
            link.symlink_to(outside)
        except OSError as exc:  # 没开开发者模式的 Windows：跳过并写明原因
            pytest.skip(f"本机建不了符号链接：{exc}")

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "cache_out_of_root"
        assert outside.read_bytes() == b"must-not-be-touched"
        # 一个都不删：同批里排在链接后面的段缓存也还在。
        assert all(path.is_file() for path in planted if path != link)
        # 快照与账原样：失败发生在落盘之前。
        after = _detail(client, session_id)
        assert _segment_row(after, 1)["status"] == "passed"
        assert not [row for row in ledger.read_director_rows(root / Path(session_id))
                    if row["event"] == "invalidate"]


def test_reopen_refuses_a_cache_directory_linked_outside_the_root(director_app):
    """缓存目录本身是链接（目录联接同形）：目录级判据先拦，逐文件校验根本轮不到。

    步骤次序被 #396 改过（按「改变报错时点＝改变测试契约」同步）：段缓存核验插在
    打包成功之后，链接若在打包前就位会先把 **pack job** 打红、本用例测不到 reopen。
    所以先 ``_run_to_first_todo``（此时缓存目录尚不存在、核验零删除）再建链接——
    测的仍是 #265 那条目录级守卫，只是把报错时点留在换段。
    """
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        outside = tmp_path / "outside-cache"
        outside.mkdir()
        victim = outside / "seg_0000.frames.mkv"
        victim.write_bytes(b"outside-segment-cache")
        cache_directory = _cache_directory(tmp_path)
        # #396 起打包时会核验段缓存：缓存目录一旦被链到根外，打包 job 会在定位口就判
        # ``cache_out_of_root`` 失败（一个文件不删）。本用例要测的是**换段**那条目录级
        # 判据，所以先让打包在缓存目录尚不存在时正常完成（此时核验零删除），再建链接、
        # 过第 1 段，最后换段——报错时点提前不会掩盖 reopen 自己的守卫。
        _run_to_first_todo(client, session_id)
        cache_directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            cache_directory.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"本机建不了符号链接：{exc}")
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "cache_out_of_root"
        assert victim.read_bytes() == b"outside-segment-cache"


def test_pack_refuses_a_cache_directory_linked_outside_the_root(director_app):
    """打包核验时缓存目录被链到根外：定位口判 ``cache_out_of_root``，job 失败、一个文件不删（#396 AC）。

    与上一条 reopen 用例同守一条纪律（``_director_cache_directory`` 的目录级判据），
    区别只在**报错时点**：#396 把核验插在打包成功之后、写简报之前，所以链接在打包前
    就位时整个 pack job 失败。根外文件逐字节不变——越界零删除是删除件的硬前提。
    """
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        outside = tmp_path / "outside-cache"
        outside.mkdir()
        victim = outside / "seg_0000.frames.mkv"
        victim.write_bytes(b"outside-segment-cache")
        cache_directory = _cache_directory(tmp_path)
        cache_directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            cache_directory.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"本机建不了符号链接：{exc}")
        # 阶段 1 → 审查批准 → 交开场首帧：阶段 2 成功后接打包链，打包里的核验立刻越界。
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        assert _wait_job(
            client, session_id, started.json()["job_id"])["status"] == "succeeded"
        review = _pending(_detail(client, session_id), "stage1_review")[0]
        approved = _resolve(
            client, session_id, review["item_id"], {"decision": "approve"})
        assert approved.status_code == 202, approved.text
        start_todo = _pending(_detail(client, session_id), "director_start_image")[0]
        start_asset = _upload(client, session_id, "start.png", _png(), "image/png")
        submitted = _resolve(
            client, session_id, start_todo["item_id"],
            {"decision": "submit_start_image", "start_asset_id": start_asset})
        assert submitted.status_code == 202, submitted.text
        assert _wait_job(
            client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
        detail = _wait_idle(client, session_id)
        pack_jobs = [job for job in detail["jobs"] if job["kind"] == "pack"]
        assert pack_jobs, detail["jobs"]
        assert pack_jobs[0]["status"] == "failed", pack_jobs[0]
        assert pack_jobs[0]["error_code"] == "cache_out_of_root"
        assert "不在配置根内" in pack_jobs[0]["detail"]
        # 越界零删除：根外的文件原样留在盘上。
        assert victim.read_bytes() == b"outside-segment-cache"


def test_reopen_succeeds_when_the_cache_directory_does_not_exist(director_app):
    """缓存根不存在只是「没东西可删」：作废照走，不阻断。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        assert not _cache_directory(tmp_path).exists()

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert response.status_code == 200, response.text
        settled = _wait_idle(client, session_id)
        assert _segment_row(settled, 1)["status"] == "waiting_video"
        assert [row["segment"] for row in
                ledger.read_director_rows(root / Path(session_id))
                if row["event"] == "invalidate"] == [1]


def test_reopen_succeeds_when_the_cache_root_cannot_be_located(
        tmp_path, monkeypatch):
    """配置读不到缓存根（ConfigError）：跳过删缓存，作废照走（缓存只用于定位）。"""
    from minimax_h3_prompt.errors import ConfigError

    runtime = _runtime(tmp_path)

    def _unreadable() -> Path:
        raise ConfigError("director.comfy_output_root 读不到")

    runtime.director_comfy_output_root = _unreadable
    app, root = _build_app(tmp_path, monkeypatch, runtime)
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert response.status_code == 200, response.text
        settled = _wait_idle(client, session_id)
        assert _segment_row(settled, 1)["status"] == "waiting_video"
        assert [row["segment"] for row in
                ledger.read_director_rows(root / Path(session_id))
                if row["event"] == "invalidate"] == [1]


def test_reopen_drops_pending_todos_of_later_segments(director_app):
    """换第 1 段后，第 2 段的图片待办是旧锚点算的：必须收掉，不能让两段表单并存。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        assert [item["segment_index"]
                for item in _pending(_detail(client, session_id),
                                     "director_segment_image")] == [2]

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert response.status_code == 200, response.text
        settled = _wait_idle(client, session_id)
        assert not _pending(settled, "director_segment_image")
        assert [item["segment_index"]
                for item in _pending(settled, "segment_video")] == [1]


def _submit_cut_image(client, session_id: str) -> dict:
    """给切镜段交首帧图并等任务收尾；返回等停后的详情。"""
    detail = _detail(client, session_id)
    image_todo = _pending(detail, "director_segment_image")[0]
    image_asset = _upload(client, session_id, "cut.png", _png(), "image/png")
    submitted = _resolve(client, session_id, image_todo["item_id"], {
        "decision": "submit_segment_image", "asset_id": image_asset})
    assert submitted.status_code == 202, submitted.text
    assert _wait_job(
        client, session_id, submitted.json()["job_id"])["status"] == "succeeded"
    return _wait_idle(client, session_id)


def test_director_reopen_invalidates_passed_rows_from_that_segment_down(
        director_app):
    """三段全通过后换第 2 段：第 2、3 段的通过行各追加一条 invalidate，第 1 段不动。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
        _submit_cut_image(client, session_id)
        _pass_segment(client, session_id, _mp4(tmp_path, 214, "c"), "c.mp4")
        detail = _wait_idle(client, session_id)
        assert _segment_row(detail, 3)["status"] == "waiting_video"
        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 119, "e"), "e.mp4")
        assert [row["status"] for row in detail["segments"]] == ["passed"] * 3
        directory = root / Path(session_id)

        response = client.post(
            f"/api/v1/sessions/{session_id}/segments/2/reopen")
        assert response.status_code == 200, response.text
        assert response.json() is None
        settled = _wait_idle(client, session_id)

        rows = {row["index"]: row for row in settled["segments"]}
        assert rows[1]["status"] == "passed"
        assert rows[2]["status"] == "waiting_video"
        assert rows[3]["status"] == "pending"
        ledger_rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in ledger_rows
                if row["event"] == "output"] == [1, 2, 3]
        assert [row["segment"] for row in ledger_rows
                if row["event"] == "invalidate"] == [2, 3]
        assert sorted(ledger.passed_director_rows(directory)) == [1]
        # 事件类型闭集不变：换段只用到既有的 job.started。
        events = [
            json.loads(line)
            for line in (directory / "events.jsonl").read_text(
                encoding="utf-8").splitlines() if line.strip()]
        assert len(EVENT_TYPES) == 10
        assert {event["type"] for event in events} <= set(EVENT_TYPES)


def test_reopen_pending_director_segment_is_conflict_or_not_found(director_app):
    """导演台同一套前置判据：没通过的段 409、段号不存在 404。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)

        pending = client.post(
            f"/api/v1/sessions/{session_id}/segments/1/reopen")
        assert pending.status_code == 409, pending.text
        assert pending.json()["code"] == "segment_not_passed"
        missing = client.post(
            f"/api/v1/sessions/{session_id}/segments/99/reopen")
        assert missing.status_code == 404, missing.text
        assert missing.json()["code"] == "segment_not_found"


def test_frame_mismatch_is_422_and_segment_never_passes(director_app):
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        _run_to_first_todo(client, session_id)
        submitted = _submit_video(
            client, session_id, _mp4(tmp_path, 50, "wrong"), "wrong.mp4")
        assert submitted.status_code == 422, submitted.text
        problem = submitted.json()
        assert problem["code"] == "frame_mismatch"
        assert "请确认贴的是本段成片" in problem["detail"]
        detail = _detail(client, session_id)
        assert _segment_row(detail, 1)["status"] == "waiting_video"
        # 同一待办仍在：用户可直接换一条视频重交。
        assert _pending(detail, "segment_video")[0]["segment_index"] == 1
        assert not ledger.read_director_rows(root / Path(session_id))
        # 重交一条正确帧数的视频，这一段仍能通过。
        detail = _pass_segment(
            client, session_id, _mp4(tmp_path, 107, "ok"), "ok.mp4")
        assert _segment_row(detail, 1)["status"] == "passed"


# ---------------------------------------------------------------------------
# 6. 打包时段缓存核验接线（#396）：真实打包链上三字段对不上整套删 + 三处留痕点名
# ---------------------------------------------------------------------------

def _plant_foreign_meta(cache_directory: Path, segment: int, *,
                        prompt: str, start: int, end: int) -> Path:
    """按插件 0 基文件名造一份异片 meta（字段与本片期望错位），返回 meta 路径。"""
    cache_directory.mkdir(parents=True, exist_ok=True)
    path = cache_directory / f"seg_{segment - 1:04d}.meta.json"
    path.write_text(json.dumps(
        {"index": segment - 1, "start": start, "end": end, "prompt": prompt},
        ensure_ascii=False), encoding="utf-8")
    return path


def test_pack_verifies_segment_cache_and_names_deletions(director_app):
    """打包时对不上的段整套删，简报 + 段卡 + 打包报告三处同源点名（#396 / spec #394）。

    前任的核验件单测只覆盖纯函数面；这条走真实打包链（阶段 1 → 审查 → 规划 →
    写段 → 打包 → 写简报 → 段循环），断言外部行为：异片 meta 的段缓存文件被删、
    本段简报含点名行、段行 cache_notice 含段号与原因、打包报告含删除句。
    文本（fl2v 三字段全核同口径，#396 合并裁定删模式豁免，见 cache_verify docstring），
    此处扰动起始帧一帧（期望声明起点 0 → 1）验帧字段。
    """
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        # 打包前先把异片残留种进本会话的缓存目录（共用节点的真实形态）。
        foreign_meta = _plant_foreign_meta(
            cache_directory, 1, prompt="异片残留词", start=1, end=107)
        foreign_frames = cache_module_frames_path(cache_directory, 1)
        foreign_frames.write_bytes(b"foreign-frames")

        detail = _run_to_first_todo(client, session_id)

        # 整套硬删：meta 与帧都不在（segment_cache_files 的终稿面）。
        assert not foreign_meta.exists()
        assert not foreign_frames.exists()
        # 段卡留痕：段行带点名（SegmentOut.cache_notice）。
        row = _segment_row(detail, 1)
        assert row["cache_notice"].startswith("第 1 段：打包时核验删除")
        assert "已整套删除" in row["cache_notice"]
        # 简报点名：director/briefing-01.md 含同一句原因。
        briefing = (root / Path(session_id) / "director" / "briefing-01.md")
        assert briefing.is_file()
        assert "第 1 段：打包时核验删除" in briefing.read_text(encoding="utf-8")
        # 打包报告点名：pack job 的 detail 含删除句。
        pack_jobs = [j for j in detail["jobs"] if j["kind"] == "pack"]
        assert pack_jobs and "打包时核验段缓存：第 1 段" in pack_jobs[0]["detail"]


def cache_module_frames_path(cache_directory: Path, segment: int) -> Path:
    """第 segment 段（1 起）的帧文件路径：0 基文件名与插件同形。"""
    return cache_directory / f"seg_{segment - 1:04d}.frames.mkv"


def test_pack_with_clean_cache_disk_names_no_deletion(director_app):
    """无残留的正常盘面：不删任何文件，简报与打包报告都不出现核验删除字样（#396）。"""
    app, root, tmp_path = director_app
    with workbench_client(app) as client:
        session_id = _create(client)
        detail = _run_to_first_todo(client, session_id)
        # 没有种任何 meta：核验零删除，段行留痕为空。
        assert _segment_row(detail, 1)["cache_notice"] == ""
        briefing = (root / Path(session_id) / "director" / "briefing-01.md")
        assert "核验删除" not in briefing.read_text(encoding="utf-8")
        pack_jobs = [j for j in detail["jobs"] if j["kind"] == "pack"]
        assert "核验删除" not in pack_jobs[0]["detail"]


def test_pack_with_unlocatable_cache_root_reports_unverified(director_app, monkeypatch):
    """定位不到缓存根：跳过不删、简报与打包报告明写「未能核验段缓存」（#396）。

    comfy 根配置缺失（reader 抛 ValueError）走 _director_cache_directory 的
    「定位不到返回 None」支——这是定位失败不是越界：核验整轮跳过并明写未核验，
    与越界的 cache_out_of_root 失败是两个不同事实，不许混成静默跳过。
    （根路径指向不存在目录不算定位不到——cache_dir 只拼路径不探存在，核验会说
    「已核验、零删除」；那是另一条 AC 的正常盘面，不在此断言。）
    """
    runtime = _runtime(director_app[2])

    def _no_root():
        raise ValueError("comfy 根未配置（测试桩）")

    runtime.director_comfy_output_root = _no_root
    app, root = _build_app(director_app[2], monkeypatch, runtime)
    with workbench_client(app) as client:
        session_id = _create(client)
        detail = _run_to_first_todo(client, session_id)
        pack_jobs = [j for j in detail["jobs"] if j["kind"] == "pack"]
        assert "未能核验段缓存" in pack_jobs[0]["detail"]
        briefing = (root / Path(session_id) / "director" / "briefing-01.md")
        assert "未能核验段缓存" in briefing.read_text(encoding="utf-8")
        assert _segment_row(detail, 1)["cache_notice"] == ""
