"""D8-2（#262）：导演台阶段 2 ＝ 规划 ＋ 写段（spec #253 §8.1 / §8.2）。

判据分四层：

1. **接线**：导演台会话通过审查（或交完开场首帧）后走导演台执行器，落
   ``director/plan.json`` 与逐段 ``director/segment-NN.md``；规划失败即 job 失败；
2. **段表进快照**：``SegmentOut`` 带可选帧字段，``start_s`` / ``end_s`` 由帧向下截断；
3. **严格读回**：续跑只认 ``read_plan_json``，坏表（未知类型/帧数不自洽）抛错，
   已在盘上的段词不重写、段表不重规划；
4. **只读子集**：r2v 的段内素材子集从 ``director/assets-in-segment.json`` 读回，
   重编号后的 Picture 号 + 语义名一起进快照，不做第二套模型。

模型桩接在 ``api.jobs.build_chat_model`` 缝上（导演台规划/写段）与
``model_factory.build_chat_model`` 上（阶段 1）；真实 LangGraph、真实落盘、
真实校验器都照跑。
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import jobs as jobs_module
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director.frames import FPS, DirectorPlan, DirectorSegment
from minimax_h3_prompt.director.pack import DirectorPackSettings
from minimax_h3_prompt.director.planning import plan_path, read_plan_json
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=1,
    # 阶段 2 成功会自动接上打包 job（#263）：执行器要能读导演台配置。
    director_settings=lambda: DirectorPackSettings(
        width=736, height=1280, ref_max_size=864, ref_image_size="match"),
    director_comfy_output_root=lambda: Path("unused-comfy-output"),
)

# i2v 的阶段 1 要出首帧词；I2VA 只收 first 一份。取 FL2VA 的同一份内容去掉尾帧，
# 形状与真实节点一致（``fl2va_bundle_from_dict`` 会校验字段齐全）。
FL2VA_BUNDLE = {
    "prompt_node_id": "187",
    "scene_anchor": "雨夜老城街口，霓虹灯在积水里反光",
    "continuity_constraints": ["人物服装与道具在画面内保持一致"],
    "first": {
        "positive_prompt": "雨夜老城街口，撑黑伞的成年女性站在积水前，中景，冷蓝霓虹侧逆光",
        "composition": "中景，人物居中偏左",
        "lighting": "冷蓝霓虹侧逆光",
    },
    "last": {
        "positive_prompt": "雨夜老城街口，撑黑伞的女性走远，积水倒映霓虹，远景，冷蓝主调",
        "composition": "远景，人物偏右",
        "lighting": "冷蓝霓虹顶光",
    },
}


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    """临时会话根 + 确定性桩模型（导演台两条直调也在同一份桩上认角色）。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    # i2v/fl2v 的阶段 1 要出关键帧词：交完整的两帧 bundle，i2v 侧由节点把多余的
    # 尾帧剥掉（``strip_foreign_frames``），两种变体共用一份桩回复。
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "frame_prompt_engineer": json.dumps(FL2VA_BUNDLE, ensure_ascii=False),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _director_body(mode: str = "t2v", duration: float = 4.0) -> dict:
    return {
        "mode": "director",
        "plot": "雨夜街口的追逐",
        "duration": duration,
        "director_mode": mode,
        "director_node_id": "node-42",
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
    """等到没有 running 任务：阶段 2 收尾会把打包 job 接在同一次落盘里（#263）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = _detail(client, session_id)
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


def _run_to_review(client, session_id: str) -> dict:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    job = _wait_job(client, session_id, started.json()["job_id"])
    assert job["status"] == "succeeded", job
    # #435 翻面：统一链第一卡是镜头审（旧单卡 stage1_review 已删）。
    review = _pending(_detail(client, session_id), "mainstream_shot_review")
    assert len(review) == 1
    return review[0]


def _create(client, mode: str = "t2v") -> str:
    resp = client.post("/api/v1/sessions", json=_director_body(mode))
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _plan_and_write(client, session_id: str, item: dict) -> dict:
    approved = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
        json={"decision": "approve"})
    assert approved.status_code == 202, approved.text
    job = approved.json()
    assert job is not None, "镜头审通过应起续段任务"
    body = _wait_job(client, session_id, job["job_id"])
    assert body["status"] == "succeeded", body
    # #435 翻面：词终审卡（第二卡）批完才转图外阶段 2 规划写段（导演台 t2v，
    # 见 ``_execute_mainstream_continue`` post approve 支），旧单卡「一卡直达
    # 阶段 2」已删。批完后阶段 2 收尾会自动接上打包 job（#263）：等停稳。
    _wait_idle(client, session_id)
    second = _pending(_detail(client, session_id), "mainstream_prompt_review")
    assert len(second) == 1
    approved2 = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{second[0]['item_id']}/resolve",
        json={"decision": "approve"})
    assert approved2.status_code == 202, approved2.text
    if approved2.json() is not None:
        body2 = _wait_job(client, session_id, approved2.json()["job_id"])
        assert body2["status"] == "succeeded", body2
    return _wait_idle(client, session_id)


def test_t2v_plans_and_writes_segments_with_frame_grid(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)
        _plan_and_write(client, session_id, review)

        directory = root / Path(session_id)
        plan_file = plan_path(directory)
        assert plan_file.is_file(), "导演台段表应落在 director/plan.json"
        plan = read_plan_json(plan_file)
        assert plan.mode == "t2v"
        assert sum(segment.export_frames for segment in plan.segments) == plan.total_frames
        assert segment_path(directory, 1).is_file()

        detail = _detail(client, session_id)
        # 过渡态：打包已在 #263 接上并完成，段循环是 #264——写完后停在 awaiting_human，
        # 不假装进 segmenting、不走 base 的拼接。
        assert detail["status"] == "awaiting_human"
        assert len(detail["segments"]) == 1
        segment = detail["segments"][0]
        assert segment["segment_type"] == "opening"
        assert segment["guided"] is False
        assert segment["give_images"] == []
        assert segment["start_frame"] == 0
        assert segment["end_frame"] == segment["declared_frames"]
        assert segment["export_frames"] == segment["declared_frames"]
        assert segment["start_s"] == 0
        assert segment["end_s"] == int(segment["end_frame"] / FPS)
        assert segment["prompt_artifact_id"].endswith("director/segment-01.md")

        # 段词进产物登记；plan.json 不是产物。
        assert any(item["kind"] == "director_segment_prompt"
                   for item in detail["artifacts"])
        assert not any(item["name"] == "director/plan.json"
                       for item in detail["artifacts"])
        content = client.get(
            f"/api/v1/artifacts/{segment['prompt_artifact_id']}/content")
        assert content.status_code == 200, content.text
        assert "integrated_multimodal_description:" in content.text

        notes = "".join(detail["director_notes"])
        assert "目标" in notes and "实际" in notes and "差" in notes

        assert "director_planner" in model.calls
        assert "director_segment_writer" in model.calls


def test_written_segments_are_not_replanned_or_rewritten_on_advance(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)
        _plan_and_write(client, session_id, review)

        directory = root / Path(session_id)
        segment_text = segment_path(directory, 1).read_text(encoding="utf-8")
        plan_text = plan_path(directory).read_text(encoding="utf-8")
        planned_calls = model.calls.count("director_planner")
        written_calls = model.calls.count("director_segment_writer")

        # 模拟「上一轮被中断」：把状态改成可 advance 的 interrupted，再推进一次。
        session_file = directory / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["status"] = "interrupted"
        session_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        resumed = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert resumed.status_code == 202, resumed.text
        body = _wait_job(client, session_id, resumed.json()["job_id"])
        assert body["status"] == "succeeded", body

        # 判据落磁盘事实：段表与段词都还在，模型一次都没有再被调用。
        assert model.calls.count("director_planner") == planned_calls
        assert model.calls.count("director_segment_writer") == written_calls
        assert plan_path(directory).read_text(encoding="utf-8") == plan_text
        assert segment_path(directory, 1).read_text(encoding="utf-8") == segment_text
        assert _detail(client, session_id)["segments"][0]["segment_type"] == "opening"


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        # 未知段类型 / 非法帧数 / Σ 导出 ≠ 总帧：三种坏表都必须停在读回那一层。
        (lambda plan: plan["segments"][0].update(type="not_a_segment_type"), "未知段类型"),
        (lambda plan: plan["segments"][0].update(declared_frames=0), "帧数非法"),
        (lambda plan: plan.update(total_frames=plan["total_frames"] + 17), "导出合计"),
    ],
)
def test_corrupt_plan_stops_the_resume_instead_of_reusing_a_wrong_table(
    workbench, mutate, expected,
):
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)
        _plan_and_write(client, session_id, review)

        directory = root / Path(session_id)
        bad = json.loads(plan_path(directory).read_text(encoding="utf-8"))
        mutate(bad)
        plan_path(directory).write_text(
            json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        session_file = directory / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["status"] = "interrupted"
        session_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        resumed = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert resumed.status_code == 202, resumed.text
        body = _wait_job(client, session_id, resumed.json()["job_id"])
        assert body["status"] == "failed"
        failures = [
            json.loads(line) for line in
            (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line and json.loads(line).get("type") == "job.failed"
        ]
        assert failures and expected in failures[-1]["payload"]["detail"]
        # 坏表没有被「归一」成一张能跑的表：段表原样留在盘上等人处理。
        assert json.loads(
            plan_path(directory).read_text(encoding="utf-8")
        ) == bad


def test_planner_failure_fails_the_job_and_names_the_reason(workbench):
    app, model, root = workbench
    # 规划回复不是 JSON：``parse_director_plan`` 抛 ValueError，job 必须失败并点名。
    model.replies["director_planner"] = "这不是 JSON，也没有段表"
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)
        approved = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})
        assert approved.status_code == 202, approved.text
        body = _wait_job(client, session_id, approved.json()["job_id"])
        assert body["status"] == "succeeded", body
        # #435 翻面：词终审批完才转图外规划，规划失败在该 job——量失败面须先批
        # 第二卡（旧单卡「一卡 approve 直达规划失败」已删）。
        _wait_idle(client, session_id)
        second = _pending(_detail(client, session_id), "mainstream_prompt_review")
        assert len(second) == 1
        approved2 = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{second[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert approved2.status_code == 202, approved2.text
        body2 = _wait_job(client, session_id, approved2.json()["job_id"])
        assert body2["status"] == "failed", body2

        directory = root / Path(session_id)
        failures = [
            json.loads(line) for line in
            (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line and json.loads(line).get("type") == "job.failed"
        ]
        assert failures and "JSON" in failures[-1]["payload"]["detail"]
        # 没有机械回退：规划失败不落段表，也不写段词。
        assert not plan_path(directory).is_file()
        assert not segment_path(directory, 1).is_file()


def _director_rows(plan: DirectorPlan, directory: Path,
                   existing: list[dict] | None = None) -> list[dict]:
    from minimax_h3_prompt.api.jobs import _director_segment_rows

    return _director_segment_rows("s/GEN001", plan, directory, existing or [])


def test_segment_rows_derive_seconds_from_frames_and_read_the_r2v_subset(tmp_path):
    plan = DirectorPlan(mode="r2v", total_frames=204, segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0, end_frame=204,
            declared_frames=192, export_frames=204,
            summary="开场", end_hook="人物入画", give_images=("assets",)),
    ))
    (tmp_path / "director").mkdir()
    (tmp_path / "director" / "assets-in-segment.json").write_text(
        json.dumps({"1": [
            {"new": 1, "original": 3, "name": "黑伞"},
            {"new": 2, "original": 5, "name": "旧信"},
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )

    rows = _director_rows(plan, tmp_path)
    row = rows[0]
    assert row["start_s"] == 0
    assert row["end_s"] == int(204 / FPS)
    assert row["segment_type"] == "opening"
    assert row["declared_frames"] == 192
    assert row["export_frames"] == 204
    assert row["give_images"] == ["assets"]
    assert [(asset["number"], asset["name"], asset["original_number"])
            for asset in row["assets"]] == [(1, "黑伞", 3), (2, "旧信", 5)]


def test_segment_rows_keep_existing_status_when_rebuilt(tmp_path):
    plan = DirectorPlan(mode="t2v", total_frames=192, segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0, end_frame=192,
            declared_frames=192, export_frames=192,
            summary="开场", end_hook="人物入画", give_images=()),
    ))
    existing = [{"index": 1, "status": "waiting_video",
                 "prompt_artifact_id": "s/director/segment-01.md",
                 "video_asset_id": "s/abc", "semantic_warning": "提示"}]
    row = _director_rows(plan, tmp_path, existing)[0]
    assert row["status"] == "waiting_video"
    assert row["prompt_artifact_id"] == "s/director/segment-01.md"
    assert row["video_asset_id"] == "s/abc"
    assert row["semantic_warning"] == "提示"
    assert row["end_frame"] == 192


def _png(size: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_start_image_submit_enters_planning_instead_of_revising_stage1(
        workbench, monkeypatch):
    from minimax_h3_prompt.tools import reference_auditor

    # #324：规划前会读开场首帧图；视觉调用必须桩住，否则用例真的出网（#56 同款）。
    monkeypatch.setattr(
        reference_auditor, "describe_image",
        lambda _path: "开场首帧画面：撑黑伞的女性站在积水前，窗在她身后")
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        review = _run_to_review(client, session_id)
        gate = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})
        # #435 翻面：镜头审 approve 后落词终审卡，两卡都批才出开场交图卡
        # （旧单卡「一审即交图」已删）；i2v 两卡批完只挂交图待办、不起任务。
        assert gate.status_code == 202, gate.text
        assert gate.json() is not None
        assert _wait_job(
            client, session_id, gate.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, session_id)
        second = _pending(_detail(client, session_id),
                          "mainstream_prompt_review")
        assert len(second) == 1
        gate2 = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{second[0]['item_id']}/resolve",
            json={"decision": "approve"})
        # 词终审 approve 起续段 job 转图外规划前置（交图卡在收尾闸挂出）：
        # 等 job 停稳再取交图卡，不假设同步决议（旧单卡 approve 是同步的）。
        assert gate2.status_code == 202, gate2.text
        assert gate2.json() is not None
        assert _wait_job(
            client, session_id, gate2.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, session_id)
        item = _pending(_detail(client, session_id), "director_start_image")[0]

        upload = client.post(
            f"/api/v1/sessions/{session_id}/assets",
            files={"file": ("start.png", _png((736, 1280)), "image/png")})
        assert upload.status_code == 201, upload.text
        start_asset = upload.json()["asset_id"]

        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image",
                  "start_asset_id": start_asset,
                  "confirm_aspect_mismatch": True})
        assert resp.status_code == 202, resp.text
        body = _wait_job(client, session_id, resp.json()["job_id"])
        assert body["status"] == "succeeded", body

        directory = root / Path(session_id)
        assert plan_path(directory).is_file()
        assert segment_path(directory, 1).is_file()
        # 阶段 2 之后自动接打包（#263）：等它停稳再看快照。
        detail = _wait_idle(client, session_id)
        # 交完首帧后没有新挂的审查待办：走的是导演台规划，不是修订重跑阶段 1。
        # #435 翻面：两卡都已决议（resolved），「无新审查待办」按现行卡名钉：
        # pending 的统一链卡为空、旧单卡名不存在。
        assert _pending(detail, "stage1_review") == []
        assert _pending(detail, "mainstream_shot_review") == []
        assert _pending(detail, "mainstream_prompt_review") == []
        assert detail["segments"][0]["give_images"] == ["first"]
        assert "director_planner" in model.calls


def test_only_missing_skips_existing_segment_files(tmp_path):
    """续跑只补缺的段：已在盘上的段词不重写，模型只为缺的那段付一次调用。"""
    from minimax_h3_prompt.director.prompts import write_director_segments

    plan = DirectorPlan(mode="t2v", total_frames=180, segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0, end_frame=90,
            declared_frames=90, export_frames=90,
            summary="开场", end_hook="人物走进门廊", give_images=()),
        DirectorSegment(
            index=2, type="opening", guided=False, start_frame=90, end_frame=180,
            declared_frames=90, export_frames=90,
            summary="收束", end_hook="门在身后合上", give_images=()),
    ))
    first = segment_path(tmp_path, 1)
    first.parent.mkdir(parents=True)
    first.write_text("EXISTING SEGMENT ONE\n", encoding="utf-8")

    model = DeterministicChatModel()
    written = write_director_segments(
        plan, llm=model, session_dir=tmp_path, shot_table="[Shot 1] ...",
        only_missing=True)

    assert [item.index for item in written] == [1, 2]
    assert first.read_text(encoding="utf-8") == "EXISTING SEGMENT ONE\n"
    assert segment_path(tmp_path, 2).is_file()
    assert model.calls == ["director_segment_writer"]


def test_film_end_description_does_not_leak_across_sessions(workbench, monkeypatch):
    """JobRunner 是进程级单实例：A 会话的尾帧描述不能被 B 的续写请求读走。"""
    from minimax_h3_prompt.tools import reference_auditor

    # #324 起开场首帧图也会被读：按文件名分流，尾帧描述只挂在尾帧图上——否则
    # 「B 的请求里不该出现隧道深处」会被 B 自己那张首帧图的描述误伤。
    monkeypatch.setattr(
        reference_auditor, "describe_image",
        lambda path: ("A 会话的终点画面：隧道深处，车灯由远及近"
                      if "film-end" in str(path).lower()
                      else "开场首帧画面：撑黑伞的女性站在积水前"))

    app, model, root = workbench
    with workbench_client(app) as client:
        # A：fl2v + 全片尾帧，正常规划与写段（会用到尾帧描述）。
        a = _create(client, "fl2v")
        review = _run_to_review(client, a)
        gate = client.post(
            f"/api/v1/sessions/{a}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})
        # #435 翻面：A、B 两会话都先批镜头审、再批词终审才出开场交图卡
        # （旧单卡「一审即交图」已删）；本条量的是跨会话不串扰，两卡序是必经面。
        assert gate.status_code == 202, gate.text
        assert gate.json() is not None
        assert _wait_job(client, a, gate.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, a)
        second_a = _pending(_detail(client, a), "mainstream_prompt_review")
        assert len(second_a) == 1
        gate_a2 = client.post(
            f"/api/v1/sessions/{a}/action-items/{second_a[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert gate_a2.status_code == 202, gate_a2.text
        assert gate_a2.json() is not None
        assert _wait_job(client, a, gate_a2.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, a)
        item = _pending(_detail(client, a), "director_start_image")[0]
        start = client.post(
            f"/api/v1/sessions/{a}/assets",
            files={"file": ("start.png", _png((736, 1280)), "image/png")}
        ).json()["asset_id"]
        end = client.post(
            f"/api/v1/sessions/{a}/assets",
            files={"file": ("end.png", _png((736, 1280)), "image/png")}
        ).json()["asset_id"]
        accepted = client.post(
            f"/api/v1/sessions/{a}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image", "start_asset_id": start,
                  "end_asset_id": end, "confirm_aspect_mismatch": True})
        assert accepted.status_code == 202, accepted.text
        assert _wait_job(client, a, accepted.json()["job_id"])["status"] == "succeeded"
        # 交图后的规划/写段会再派生子任务（#430/#455 全量实测）：只等 advance 收尾就
        # 往下走，后台子任务仍在跑并会在后面改写会话状态，故必须先等会话彻底停稳。
        _wait_idle(client, a)

        # B：i2v 没有尾帧，跑到写段完成后**删掉段词**，制造「续写缺段」。
        b = _create(client, "i2v")
        review = _run_to_review(client, b)
        gate_b = client.post(
            f"/api/v1/sessions/{b}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})
        assert gate_b.status_code == 202, gate_b.text
        assert gate_b.json() is not None
        assert _wait_job(client, b, gate_b.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, b)
        second_b = _pending(_detail(client, b), "mainstream_prompt_review")
        assert len(second_b) == 1
        gate_b2 = client.post(
            f"/api/v1/sessions/{b}/action-items/{second_b[0]['item_id']}/resolve",
            json={"decision": "approve"})
        assert gate_b2.status_code == 202, gate_b2.text
        assert gate_b2.json() is not None
        assert _wait_job(client, b, gate_b2.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, b)
        item = _pending(_detail(client, b), "director_start_image")[0]
        start = client.post(
            f"/api/v1/sessions/{b}/assets",
            files={"file": ("start.png", _png((736, 1280)), "image/png")}
        ).json()["asset_id"]
        accepted = client.post(
            f"/api/v1/sessions/{b}/action-items/{item['item_id']}/resolve",
            json={"decision": "submit_start_image", "start_asset_id": start,
                  "confirm_aspect_mismatch": True})
        assert _wait_job(client, b, accepted.json()["job_id"])["status"] == "succeeded"
        # 同上：不先等衍生子任务停稳就手动改盘上的 interrupted，后台任务收尾会把它
        # 覆写成 awaiting_human，续跑 POST 便偶发 409 action_item_pending（#455）。
        _wait_idle(client, b)

        directory = root / Path(b)
        segment_path(directory, 1).unlink()
        session_file = directory / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["status"] = "interrupted"
        session_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        before = len(model.requests)
        resumed = client.post(f"/api/v1/sessions/{b}/jobs")
        assert _wait_job(client, b, resumed.json()["job_id"])["status"] == "succeeded"

    writer_requests = [
        request for request in model.requests[before:]
        if "本段编号：Segment " in request
    ]
    assert writer_requests, "续写缺段应真的调用一次写段"
    # 旧实现会让 B 读到 A 留在 runner 上的尾帧标志与描述——i2v 写段请求里不该出现它。
    assert "【全片终点画面" not in writer_requests[-1]
    assert "隧道深处" not in writer_requests[-1]


def test_director_notes_uses_the_same_wording_as_the_planner(tmp_path):
    """详情页的总长说明与规划器 ``land_exports`` 的 note 必须逐字同源。"""
    from minimax_h3_prompt.director.frames import land_exports
    from minimax_h3_prompt.director.planning import write_plan_json
    from minimax_h3_prompt.workbench_store import _director_notes

    exports, note = land_exports(["opening"], [96], 96, mode="t2v")
    assert note is not None and "差" in note and "目标" in note
    plan = DirectorPlan(mode="t2v", total_frames=sum(exports), segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0,
            end_frame=sum(exports), declared_frames=exports[0],
            export_frames=exports[0], summary="", end_hook="人物走进门廊",
            give_images=()),
    ))
    write_plan_json(plan_path(tmp_path), plan)

    assert _director_notes(tmp_path, 4.0) == [note]


def test_target_frames_comes_from_a_single_helper(tmp_path, monkeypatch):
    """目标帧只住 ``frames.target_frames_for``：详情页与规划器都跟着它走（#253 复审）。

    把共用函数换成哨兵值：详情页说明与规划器的落位目标必须**同时**跟着变。任何一处
    退回 ``round(total_s * FPS)``，这条哨兵就咬不住——两处各算一份时，用户在页面上
    看到的目标会与规划时用的目标各说各话（「同一契约两处口径」）。
    """
    from minimax_h3_prompt.director import frames, planning
    from minimax_h3_prompt.director.planning import write_plan_json
    from minimax_h3_prompt.workbench_store import _director_notes

    seen: list[float] = []

    def sentinel(total_s: float) -> int:
        seen.append(float(total_s))
        return 999

    monkeypatch.setattr(frames, "target_frames_for", sentinel)
    monkeypatch.setattr(planning, "target_frames_for", sentinel)

    write_plan_json(plan_path(tmp_path), DirectorPlan(
        mode="t2v", total_frames=90, segments=(
            DirectorSegment(
                index=1, type="opening", guided=False, start_frame=0,
                end_frame=90, declared_frames=90, export_frames=90,
                summary="", end_hook="人物走进门廊", give_images=()),
        )))
    assert _director_notes(tmp_path, 4.0) == [frames.length_note(999, 90, 1)]
    assert seen == [4.0]

    seen.clear()
    reply = ('{"segments": [{"start_s": 0, "end_s": 4, "type": "opening", '
             '"summary": "门口", "end_hook": "她推门进来"}]}')
    parsed = planning.parse_director_plan(reply, 4.0, mode="t2v")
    assert seen == [4.0], "规划器没有向共用函数要目标帧"
    assert parsed.total_frames > 96, "哨兵目标 999 没有被规划器采用"


# ---------------------------------------------------------------------------
# #298 写段上下文的两个请求块槽位：两个构造点都填，续跑重建不读实例残留
# ---------------------------------------------------------------------------

def test_director_write_context_threads_the_two_request_blocks(tmp_path, monkeypatch):
    """#298 AC3：续跑补写这条出口从**自己的**上下文取值，不读别的执行。

    本票内两值恒为空串，所以用哨兵区分来源：当轮上下文与续跑重建上下文各给一个，
    写段出口收到的必须是各自那一份。漏传会拿到默认空串，串用残留会拿到另一个哨兵。
    """
    import threading

    from minimax_h3_prompt.api.jobs import JobRunner, _DirectorWriteContext

    # 数据类默认值就是本票的产线取值。
    assert _DirectorWriteContext().revision_context == ""
    assert _DirectorWriteContext().visual_decision == ""

    plan = DirectorPlan(mode="t2v", total_frames=90, segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0, end_frame=90,
            declared_frames=90, export_frames=90,
            summary="开场", end_hook="人物走进门廊", give_images=()),
    ))
    captured: dict = {}

    def fake_write(plan, **kwargs):
        captured.clear()
        captured.update(kwargs)
        return []

    from minimax_h3_prompt.director import prompts
    monkeypatch.setattr(prompts, "write_director_segments", fake_write)
    # 写段出口在建模型之后才调用：本用例只验参数穿递，模型换成不发请求的桩。
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: object())

    def call(context):
        runner = SimpleNamespace(
            fake_pipeline=False,
            _emit_progress=lambda *args, **kwargs: None,
            _write_active_job=lambda *args, **kwargs: None,
            # 续跑出口要按本会话重建上下文；这里换成一个带哨兵的版本，验证的是
            # 「出口从传入的上下文取值」，重建本身由下一条用例断言。
            _director_resume_context=lambda *args, **kwargs: _DirectorWriteContext(
                shot_table="[Shot 1] resumed",
                revision_context="REV-RESUME", visual_decision="VIS-RESUME"),
        )
        JobRunner._write_director_project(
            runner, "session", "job", threading.Event(), SimpleNamespace(), {},
            "t2v", tmp_path, plan, context)

    call(_DirectorWriteContext(shot_table="[Shot 1] planned",
                               revision_context="REV-PLAN",
                               visual_decision="VIS-PLAN"))
    assert captured["revision_context"] == "REV-PLAN"
    assert captured["visual_decision"] == "VIS-PLAN"

    call(None)
    assert captured["revision_context"] == "REV-RESUME", \
        "续跑补写没有从重建的上下文取修订块"
    assert captured["visual_decision"] == "VIS-RESUME", \
        "续跑补写没有从重建的上下文取画面决策块"


def test_director_resume_context_leaves_the_two_slots_empty_from_disk_facts(tmp_path):
    """#298：续跑重建的上下文两个槽位都显式填（本票为空串），不继承任何残留。"""
    from minimax_h3_prompt.api.jobs import JobRunner

    runner = SimpleNamespace(fake_pipeline=False, _director_ref_context=lambda *args, **kwargs: ((), None))
    # B 类桩面：续跑重建入口现读 ``session.brief`` 判主流（#435），桩会话补
    # brief 最小面（mode=director 走主流支），断言面（两槽位空串）不变。
    context = JobRunner._director_resume_context(
        runner, tmp_path,
        SimpleNamespace(stage_state={},
                        brief=SimpleNamespace(mode="director", duration=4.0)),
        "t2v", "[Shot 1] ...")

    assert context.shot_table == "[Shot 1] ..."
    assert context.revision_context == ""
    assert context.visual_decision == ""


def test_director_write_context_renders_visual_decision_from_this_sessions_state(tmp_path):
    """#299 S3/AC4：当轮规划与续跑重建两条出口都从**本会话 stage_state** 渲染画面决策块。

    两条出口必须渲染出逐字相同的块（同一份 state、同一份分镜表）：续跑若读了实例级
    残留或退回空串，同一张段表就会出现两套写作前提。断言取**渲染后的块**，不是
    「字段非空」——字段类型本身不保证内容对。
    """
    import threading
    from types import SimpleNamespace

    from minimax_h3_prompt.api.jobs import JobRunner
    from minimax_h3_prompt.segment_prompts import VISUAL_DECISION_HEADER

    shot_table = ("**[Shot 1]**\n- 时长与切点：2.0秒（首镜，无时间戳）\n\n"
                  "**[Shot 2]**\n- 时长与切点：2.0秒；切入 At 00:02.000。\n")
    state = {
        "shot_review_lock": "镜头评审锁定：全片 Static Shot。",
        "visual_design": "画面细化：她背对镜头，身后侧旧木格长窗。",
        "shot_table": shot_table,
    }
    # B 类桩面：规划与续跑入口现读 ``brief.mode`` 判主流（#435），桩 brief 补
    # mode 最小面，断言面（两出口渲染逐字相同）不变。
    session = SimpleNamespace(
        brief=SimpleNamespace(mode="director", duration=4.0), stage_state=state)
    runner = SimpleNamespace(
        fake_pipeline=True,
        _emit_progress=lambda *args, **kwargs: None,
        _write_active_job=lambda *args, **kwargs: None,
        _director_ref_context=lambda *args, **kwargs: ((), None),
    )

    plan, planned_context = JobRunner._plan_director_project(
        runner, "session", "job", threading.Event(), session, state,
        shot_table, "t2v", tmp_path)
    resume_context = JobRunner._director_resume_context(
        SimpleNamespace(fake_pipeline=False, _director_ref_context=lambda *args, **kwargs: ((), None)),
        tmp_path, session, "t2v", shot_table)

    segment = plan.segments[0]
    planned = planned_context.visual_decision(segment)
    resumed = resume_context.visual_decision(segment)

    assert VISUAL_DECISION_HEADER in planned, "当轮规划的写段上下文没带画面决策块"
    assert planned == resumed, "续跑重建的画面决策块与当轮规划不一致"
    assert "身后侧" in planned, "画面细化没有进请求（空块或错源）"


# ---------------------------------------------------------------------------
# #300 累积用户修订进写段请求：两个构造点都从本会话 stage_state 渲染
# ---------------------------------------------------------------------------

_REVISION_ENTRIES = [
    {"round": 1, "layer": "story", "text": "改到庭院：全片不要森林。",
     "applied": True},
    {"round": 2, "layer": "frame", "text": "别拿手机：她全程不碰手机。"},
]


def test_director_write_context_renders_revision_context_from_this_sessions_state(
        tmp_path):
    """#300 AC4：当轮规划与续跑重建两条出口都渲染出**逐字相同**的修订块。

    续跑若读了实例级残留或退回空串，同一张段表就会出现两套写作前提。断言取渲染后
    的块（与共享渲染器逐字相同），并核「只取待落地」——已落地的设定级修订不再叠加。
    """
    import threading

    from minimax_h3_prompt.api.jobs import JobRunner
    from minimax_h3_prompt.segment_prompts import (
        REVISION_CONTEXT_HEADER,
        render_revision_context,
    )

    shot_table = "[Shot 1] 雨夜便利店……"
    state = {"shot_table": shot_table, "user_revisions": list(_REVISION_ENTRIES)}
    # B 类桩面：同上，桩 brief 补 mode 最小面（#435 主流判据读它）。
    session = SimpleNamespace(
        brief=SimpleNamespace(mode="director", duration=4.0), stage_state=state)
    runner = SimpleNamespace(
        fake_pipeline=True,
        _emit_progress=lambda *args, **kwargs: None,
        _write_active_job=lambda *args, **kwargs: None,
        _director_ref_context=lambda *args, **kwargs: ((), None),
    )

    _plan, planned_context = JobRunner._plan_director_project(
        runner, "session", "job", threading.Event(), session, state,
        shot_table, "t2v", tmp_path)
    resume_context = JobRunner._director_resume_context(
        SimpleNamespace(fake_pipeline=False, _director_ref_context=lambda *args, **kwargs: ((), None)),
        tmp_path, session, "t2v", shot_table)

    expected = render_revision_context(state)
    assert REVISION_CONTEXT_HEADER in expected, "共享渲染器没有产出块标题"
    assert planned_context.revision_context == expected, \
        "当轮规划的写段上下文没带修订块（或来源不是本会话 stage_state）"
    assert resume_context.revision_context == expected, \
        "续跑重建的修订块与当轮规划不一致"
    assert "别拿手机" in planned_context.revision_context
    assert "改到庭院" not in planned_context.revision_context, \
        "已落地的设定级修订被重复注入"


def test_revision_block_reaches_the_writer_request_through_the_workbench(workbench):
    """#300 AC1（真实规划分支）：工作台跑一次导演台阶段 2，写段请求带修订块。

    修订在 review 通过之前写进会话状态（与「用户先提要求、再确认阶段 1」的真实次序
    一致），执行器从**盘上的本会话状态**渲染；断言模型实际收到的写段请求。
    """
    from minimax_h3_prompt.segment_prompts import REVISION_CONTEXT_HEADER

    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)

        session_file = root / Path(session_id) / SESSION_FILENAME
        raw = json.loads(session_file.read_text(encoding="utf-8"))
        raw["stage_state"]["user_revisions"] = [
            {"round": 1, "layer": "frame",
             "text": "别拿手机：她全程不碰手机。"}]
        session_file.write_text(
            json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        _plan_and_write(client, session_id, review)

        writes = [request for request in model.requests if "本段编号：" in request]
        assert writes, "本次执行没有发出写段请求"
        assert all(REVISION_CONTEXT_HEADER in request for request in writes), \
            "工作台真实规划分支没有把修订块传给写段请求"
        assert all("别拿手机" in request for request in writes)
