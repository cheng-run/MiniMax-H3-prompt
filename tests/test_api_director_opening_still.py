"""#324：工作台三处调用点把开场首帧图的画面事实带进规划与写段请求。

判据分五层：

1. **规划**：``_plan_director_project`` 的规划请求里出现起点画面块（planning 口径）；
2. **当轮构造点**：同一次规划后的首写请求也带同一份描述（写段口径）；
3. **续跑重建**：删段后续写，出站请求里的描述与首写那次逐字相同（sidecar 命中、
   不重读）；
4. **不串话**：A 规划 → B 规划 → A 续写，A 的请求只含 A 的描述。runner 是进程级
   单实例，这条用例就是用来证伪「把描述挂到 runner 实例属性上」的：那样 A 会读到
   B 的残留值；
5. **失败与无槽**：读图失败时 job 明确失败、病因点名是哪张图；无图或模式无首帧槽
   （t2v／r2v）时请求与不给描述时逐字节相同。

#428/#435 翻面（本棒 #438 分类修复）：统一链 i2v 的规划/写段/续跑三处读图
注入已关闭（``jobs.py`` 三处 ``is_mainstream_brief`` 支恒给空描述、不调读图），
起点画面改以本段首帧词文本为准。故本文件端到端四条（1–4）的断言翻面为
「主流 i2v 不读图、请求不带起点块、读图失败不拦 job」，强度不放宽：每条都
同时钉「零读图调用 + 零起点块 + 阶段 2 照常落盘」三面。旧链读图口
（``prepare_director_still_facts``）本身仍由
``test_failed_image_names_which_picture`` 与组装口直调用例钉住，不因本翻面
失去覆盖。

视觉调用一律桩在 ``reference_auditor.describe_image`` 上：接线变更曾让旧用例真发
网络请求（#56 实测），这里的默认桩是一调用就报红，用例想读图必须显式给桩。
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
from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
from minimax_h3_prompt.director.pack import DirectorPackSettings, START_STEM
from minimax_h3_prompt.director.planning import plan_path
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.tools import reference_auditor
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=1,
    director_settings=lambda: DirectorPackSettings(
        width=736, height=1280, ref_max_size=864, ref_image_size="match"),
    director_comfy_output_root=lambda: Path("unused-comfy-output"),
)

# 规划与写段共用的块标题（``director.opening_still.OPENING_STILL_BLOCK_HEAD``）：
# 断言用字面量，改措辞时这条会跟着报红，不会静默变成「块还在、只是没人看」。
BLOCK_HEAD = "【本段起点画面（用户提供的开场首帧图）】"
PLANNER_MARK = "Segment Planner（导演台分段规划师）"
WRITER_MARK = "本段编号：Segment "

# i2v／fl2v 的阶段 1 要出关键帧词：交完整两帧 bundle，i2v 侧由节点剥掉多余的尾帧。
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
    """临时会话根 + 确定性桩模型；视觉调用默认一调就报红（不许出网）。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setattr(
        reference_auditor, "describe_image",
        lambda path: (_ for _ in ()).throw(
            AssertionError(f"读图没有被桩住，真的要出网了：{path}")))
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "frame_prompt_engineer": json.dumps(FL2VA_BUNDLE, ensure_ascii=False),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _png(size: tuple[int, int] = (736, 1280)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _create(client, mode: str = "i2v", plot: str = "雨夜街口的追逐") -> str:
    resp = client.post("/api/v1/sessions", json={
        "mode": "director", "plot": plot, "duration": 4.0,
        "director_mode": mode, "director_node_id": "node-42", "canvases": {},
    })
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _detail(client, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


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
        detail = _detail(client, session_id)
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"会话没有在 {timeout}s 内停下：{session_id}")


def _run_to_review(client, session_id: str) -> dict:
    """起阶段 1 并停在第一张审查卡；#435 后第一卡是镜头审（旧单卡已删）。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    job = _wait_job(client, session_id, started.json()["job_id"])
    assert job["status"] == "succeeded", job
    review = _pending(_detail(client, session_id), "mainstream_shot_review")
    assert len(review) == 1
    return review[0]


def _approve_gates(client, session_id: str, first: dict) -> object:
    """两卡逐张批准，停在交图前置（#435 翻面共用推进件，与 start_image 同形）。

    第一卡已由 ``_run_to_review`` 取到；批完落词终审卡，批完第二卡后按模式
    分流（i2v/fl2v 只挂交图卡，t2v 起续段）——等 job 停稳再取卡，防异步抢空。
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
    if resp2.json() is not None:
        job2 = _wait_job(client, session_id, resp2.json()["job_id"])
        assert job2["status"] == "succeeded", job2
        _wait_idle(client, session_id)
    return resp2


def _upload(client, session_id: str, name: str = "start.png", *,
            end: bool = False) -> dict:
    ids = {}
    for kind, filename in (("start", name), ("end", f"end-{name}")):
        if kind == "end" and not end:
            continue
        resp = client.post(
            f"/api/v1/sessions/{session_id}/assets",
            files={"file": (filename, _png(), "image/png")})
        assert resp.status_code == 201, resp.text
        ids[kind] = resp.json()["asset_id"]
    return ids


def _submit_start_image(client, session_id: str, *, end: bool = False) -> dict:
    """跑到「交开场首帧」这一步并交图，等阶段 2 与自动打包停稳。

    #435 翻面：两卡逐张批后落交图卡（旧单卡同步决议面已删）；第二卡起
    ``mainstream_continue`` job 转交图前置，须等停稳才取卡。
    """
    review = _run_to_review(client, session_id)
    _approve_gates(client, session_id, review)
    item = _pending(_detail(client, session_id), "director_start_image")[0]
    assets = _upload(client, session_id, end=end)
    body = {"decision": "submit_start_image", "start_asset_id": assets["start"]}
    if "end" in assets:
        body["end_asset_id"] = assets["end"]
    accepted = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
        json=body)
    assert accepted.status_code == 202, accepted.text
    job = _wait_job(client, session_id, accepted.json()["job_id"])
    if job["status"] == "succeeded":
        _wait_idle(client, session_id)
    return job


def _interrupt_after_deleting_segment(root: Path, session_id: str) -> None:
    """制造「续写缺段」现场：删掉段词，把会话摆回可推进状态。"""
    directory = root / Path(session_id)
    segment_path(directory, 1).unlink()
    session_file = directory / SESSION_FILENAME
    raw = json.loads(session_file.read_text(encoding="utf-8"))
    raw["status"] = "interrupted"
    session_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")


def _requests(model, kind: str, start: int = 0) -> list[str]:
    """按角色从出站请求里挑：规划与写段是两条不同的直调，各看各的。"""
    mark = PLANNER_MARK if kind == "planner" else WRITER_MARK
    return [body for body in model.requests[start:] if mark in body]


def _description_line(request: str) -> str:
    return next(line for line in request.splitlines()
                if line.startswith("画面描述："))


# ---------------------------------------------------------------------------
# 1. 规划 + 当轮构造点：两处请求都带起点画面事实
# ---------------------------------------------------------------------------

def test_planner_and_first_write_receive_the_opening_still_fact(workbench, monkeypatch):
    """#428 翻面：统一链 i2v 规划/首写都不读开场图、不带起点块（旧「两处带描述」退役）。

    生产落点：``jobs.py`` 规划支 ``mainstream_i2v`` 恒给空描述且不调
    ``prepare_director_still_facts``；写段侧 ``_opening_still_block`` 描述为空
    即不出块。本条强度保留三面：零读图调用、规划与写段请求零起点块、
    段表与段词照常落盘（不是「读图关了就什么都不跑」）。
    """
    seen: list[Path] = []

    def fake_describe(image):
        seen.append(Path(image))
        return "不应被读到的描述"

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        job = _submit_start_image(client, session_id)
        assert job["status"] == "succeeded", job
        directory = root / Path(session_id)
        # 开场图真在盘上（交图落点不变），只是主流链不再读它。
        start_image = directory / "director" / "assets" / "01" / f"{START_STEM}.png"
        assert start_image.is_file()
        assert seen == [], "统一链 i2v 不应再读开场首帧图"

        planners = _requests(model, "planner")
        writers = _requests(model, "writer")
        assert planners and writers
        assert all(BLOCK_HEAD not in body for body in planners)
        assert all(BLOCK_HEAD not in body for body in writers)
        # 阶段 2 照常落盘：读图关不等于规划/写段被跳过。
        assert plan_path(directory).is_file()
        assert segment_path(directory, 1).is_file()


# ---------------------------------------------------------------------------
# 2. 续跑重建：续写看到的描述与首写逐字相同（且不重读）
# ---------------------------------------------------------------------------

def test_resume_write_uses_the_same_description_as_the_first_write(
        workbench, monkeypatch):
    """#428 翻面：续跑同样不读图——「同一份描述」改为「首写与续写同样无块」。

    生产落点 ``_director_resume_context`` 的 mainstream 支描述恒空、不调
    ``prepare_director_still_facts``。断言三面：续写真调了一次写段、续写请求
    无起点块、两次都不读图（旧「sidecar 命中逐字相同」面随读图关退役；
    「不重读」在主流链上是更强的「永不读」）。
    """
    calls: list[Path] = []

    def fake_describe(image):
        calls.append(Path(image))
        return "不应被读到的描述"

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        assert _submit_start_image(client, session_id)["status"] == "succeeded"

        first_write = _requests(model, "writer")[-1]
        assert BLOCK_HEAD not in first_write
        _interrupt_after_deleting_segment(root, session_id)

        before = len(model.requests)
        resumed = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert resumed.status_code == 202, resumed.text
        assert _wait_job(
            client, session_id, resumed.json()["job_id"])["status"] == "succeeded"

    resumes = _requests(model, "writer", start=before)
    assert resumes, "续写缺段应真的调用一次写段"
    assert all(BLOCK_HEAD not in body for body in resumes)
    # 首写与续跑都不付视觉调用（主流链「永不读」强于旧「只读一次」）。
    assert calls == []


# ---------------------------------------------------------------------------
# 3. 不串话：A 规划 → B 规划 → A 续写，A 只看到自己的描述
# ---------------------------------------------------------------------------

def test_two_sessions_do_not_cross_contaminate(workbench, monkeypatch):
    """runner 是进程级单实例：A 续写不许读到 B 留下的描述。

    顺序就是这条用例的判据：A 先规划（若实现把描述挂到实例上，A 的值在此写入）、
    B 再规划（覆盖成 B 的值）、A 才续写缺段。正确实现按**本会话盘面**现算，A 拿到
    自己的那份；挂实例属性的实现会拿到 B 的残留值。

    #428 翻面：主流链三处都不读图，两会话的请求里都没有任何读图描述——
    「A 只看到自己那份描述」退化为更强的「谁都看不到读图描述」。断言：A/B
    首写与 A 续写请求零起点块、零读图调用（``fake_describe`` 根本没被调过，
    故其会话名返回串不可能出现在任何请求里）；同时三段写段都真发生了
    （防「什么都没跑、自然不串话」的空绿）。
    """
    calls: list[Path] = []

    def fake_describe(image):
        calls.append(Path(image))
        session_name = Path(image).parents[4].name
        return f"起点画面（{session_name}）：窗在人物身后的墙侧，窗帘半掩"

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)
    app, model, root = workbench
    with workbench_client(app) as client:
        # A：规划 + 写段，然后删段、摆回可推进，等 B 规划之后再续写。
        a = _create(client, "i2v", plot="甲会话雨夜街口")
        before_a = len(model.requests)
        assert _submit_start_image(client, a)["status"] == "succeeded"
        a_writes = [body for body in model.requests[before_a:]
                    if WRITER_MARK in body]
        _interrupt_after_deleting_segment(root, a)

        # B：另一个会话（同一张 runner）。
        b = _create(client, "i2v", plot="乙会话清晨车站")
        before_b = len(model.requests)
        assert _submit_start_image(client, b)["status"] == "succeeded"
        b_writes = [body for body in model.requests[before_b:]
                    if WRITER_MARK in body]

        a_name, b_name = Path(a).parts[0], Path(b).parts[0]
        assert a_writes and b_writes
        # #428：两会话首写都不带读图块，任一会话名都不可能以描述形态出现。
        assert all(BLOCK_HEAD not in body for body in a_writes)
        assert all(BLOCK_HEAD not in body for body in b_writes)
        assert all(a_name not in body and b_name not in body
                   for body in a_writes + b_writes)

        before = len(model.requests)
        resumed = client.post(f"/api/v1/sessions/{a}/jobs")
        assert resumed.status_code == 202, resumed.text
        assert _wait_job(
            client, a, resumed.json()["job_id"])["status"] == "succeeded"
        a_resume = _requests(model, "writer", start=before)

    assert a_resume, "A 的续写应真的调用一次写段"
    assert all(BLOCK_HEAD not in body for body in a_resume)
    assert all(a_name not in body and b_name not in body for body in a_resume)
    # 三轮写段零读图调用：串话的载体（读图描述）根本没产生。
    assert calls == []


# ---------------------------------------------------------------------------
# 4. 失败：job 明确失败、病因点名是哪张图
# ---------------------------------------------------------------------------

def test_read_failure_fails_the_job_and_names_the_opening_image(
        workbench, monkeypatch):
    """#428 翻面：主流链根本不读图，读图桩抛错也不拦 job（旧「读图失败即失败」退役）。

    生产落点：规划支 ``mainstream_i2v`` 恒空描述、续跑支同口——
    ``describe_image`` 不被调用，故视觉服务不可用时段规划与写段照常进行。
    断言三面：job 成功、段表与段词都落盘、零读图调用（抛错桩没被触发的
    物证）。旧链的「点名失败」面仍由 ``test_failed_image_names_which_picture``
    钉 ``prepare_director_still_facts`` 本体，不因本翻面失去覆盖。
    """
    calls: list = []

    def broken(image):
        calls.append(image)
        raise RuntimeError("视觉服务不可用")

    monkeypatch.setattr(reference_auditor, "describe_image", broken)
    app, _model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "i2v")
        job = _submit_start_image(client, session_id)

        assert job["status"] == "succeeded", job
        directory = root / Path(session_id)
        # 主流链不读图：段表与段词照常落盘，读图失败不再是拦截点。
        assert plan_path(directory).is_file()
        assert segment_path(directory, 1).is_file()
        assert calls == [], "主流链不应调用读图"


def test_failed_image_names_which_picture(tmp_path, monkeypatch):
    """``DirectorStillFacts.failed_image``（#324 加性字段）：分出「哪张图」失败。"""
    from minimax_h3_prompt.ui.wizard_director import prepare_director_still_facts

    monkeypatch.setattr(
        reference_auditor, "describe_image",
        lambda _path: (_ for _ in ()).throw(RuntimeError("视觉服务不可用")))
    assets = tmp_path / "director" / "assets"
    (assets / "01").mkdir(parents=True)
    (assets / "01" / f"{START_STEM}.png").write_bytes(b"start")
    (assets / "film-end.png").write_bytes(b"film-end")

    # 两张都在、两处都读不出来：按取数顺序先报全片尾帧（与改前行为一致）。
    facts = prepare_director_still_facts(tmp_path, "fl2v")
    assert facts.ok is False and facts.failed_image == "全片尾帧"
    assert "视觉服务不可用" in facts.failure_reason
    # 只有开场首帧时点名它。
    (assets / "film-end.png").unlink()
    facts = prepare_director_still_facts(tmp_path, "fl2v")
    assert facts.ok is False and facts.failed_image == "开场首帧"
    assert "视觉服务不可用" in facts.failure_reason


# ---------------------------------------------------------------------------
# 5. 无图 / 模式无首帧槽：请求与不给描述时逐字节相同
# ---------------------------------------------------------------------------

def test_t2v_flow_never_reads_or_mentions_a_start_image(workbench):
    """t2v 没有首帧槽：不读图、请求里不出现起点块。

    #435 翻面：t2v 统一链两卡批完起 ``mainstream_continue`` 转图外阶段 2
    （旧单卡同步决议 + advance 字面已删）——用 ``_approve_gates`` 等停稳后
    再看请求面，断言面（规划/写段请求都不带起点块）不变。
    """
    app, model, root = workbench
    with workbench_client(app) as client:
        session_id = _create(client, "t2v")
        review = _run_to_review(client, session_id)
        _approve_gates(client, session_id, review)
        _wait_idle(client, session_id)

    assert _requests(model, "planner") and _requests(model, "writer")
    assert all(BLOCK_HEAD not in body for body in model.requests)


def test_description_is_ignored_where_the_mode_has_no_start_slot():
    """规划与写段两条组装口：模式没有首帧槽时，带不带描述出站请求逐字节相同。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    model = DeterministicChatModel()
    from minimax_h3_prompt.director.planning import plan_director_segments

    plan_director_segments("[Shot 1] At 00:00.000，人物走进门廊", 4.0, model,
                           mode="t2v")
    baseline = model.requests[-1]
    plan_director_segments("[Shot 1] At 00:00.000，人物走进门廊", 4.0, model,
                           mode="t2v",
                           start_frame_description="起点画面：窗在人物身后")
    assert model.requests[-1] == baseline, "t2v 的规划请求被起点描述改动了"

    plan = DirectorPlan(mode="t2v", total_frames=96, segments=(
        DirectorSegment(
            index=1, type="opening", guided=False, start_frame=0, end_frame=96,
            declared_frames=96, export_frames=96,
            summary="开场", end_hook="人物走进门廊", give_images=()),
    ))
    segment = plan.segments[0]
    base_kwargs = {"shot_table": "[Shot 1] At 00:00.000，人物走进门廊"}
    baseline_request = build_segment_request(plan, segment, **base_kwargs)
    assert build_segment_request(
        plan, segment, **base_kwargs,
        start_frame=False, start_frame_description="") == baseline_request
    # 盘上有图、也有描述，但 t2v 的开场段没有首帧槽：判据问给图契约，不写模式字面量。
    assert build_segment_request(
        plan, segment, **base_kwargs,
        start_frame=True,
        start_frame_description="起点画面：窗在人物身后") == baseline_request
