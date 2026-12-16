"""导演台首尾帧 fl2v 选链放行、双批准门与读图三关（#430 / spec #414 导演台首尾帧章）。

判据走既有两条最高接缝（不新增平行接缝）：
- 纯判据与链面：``is_mainstream_brief``／``_stage1_chain_for`` 现推，钉三格放行面
  （t2v/i2v/fl2v）、帧词条件节点位在链内、图外步不进主链；
- 假管线（``MINIMAX_FAKE_PIPELINE``）：主流 fl2v 全程经双批准门——段首帧词
  批准门（段图交回前）、段尾帧词批准门（交视频前）各以文字裁定事实把守，
  两门触发事实与失败待办 ``reason`` 点名面分列；主流下尾帧词生产的起点画面
  以帧词文本为准、不读图（桩读图描述不出现）；旧链 fl2v 仍走原口径
  （首帧词写完直接挂段图待办，与本票立门前同形）。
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
from minimax_h3_prompt.brief_parser import Brief, is_mainstream_brief
from minimax_h3_prompt.director.firstframe import firstframe_path
from minimax_h3_prompt.director.pack import DirectorPackSettings
from minimax_h3_prompt.director.planning import plan_path, read_plan_json
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.director.tailframe import tailframe_path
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


def _create(client, *, mainstream: bool) -> str:
    body = {
        "mode": "director", "variant": "I2VA", "duration": 14.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜街口的首尾帧追逐",
        "director_mode": "fl2v", "director_node_id": "node-fl2v",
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
    """阶段一通关后到阶段二停稳（口径与 #428 同：只按 pending 种类判等待序）。

    主流链：镜头审／词终审批准后经开场交图卡进规划；旧链：stage1_review
    批准后经开场交图卡进规划。停稳即阶段二刚落盘（段词在盘上、段循环未动）。
    """
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    assert _wait_job(client, session_id, started.json()["job_id"])["status"] == "succeeded"

    def _next_gate(detail: dict) -> bool:
        return bool(_pending(detail, "director_start_image")
                    or _pending(detail, "mainstream_shot_review")
                    or _pending(detail, "mainstream_prompt_review")
                    or _pending(detail, "stage1_review"))

    # 停点判据与 #428 同形：见任一双门卡即到；缺开场图时先停交图卡、交图后续跑。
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


# ---------------------------------------------------------------------------
# 选链与链面：放行面扩到四格（#430 扩 fl2v，尖端 #432 同步扩 r2v）
# ---------------------------------------------------------------------------

def _brief(director_mode: str, *, pipeline_value: str = "mainstream") -> Brief:
    return Brief(mode="director", variant="T2VA", director_mode=director_mode,
                 duration=14.0, plot="雨夜街口的首尾帧追逐",
                 pipeline=pipeline_value)


@pytest.mark.parametrize("director_mode,expected", [
    ("fl2v", True),
    ("t2v", True),
    ("i2v", True),
    ("r2v", True),
])
def test_mainstream_brief_releases_director_fl2v(director_mode, expected):
    """唯一判据放行面（#430 起四格全放）：导演台四格（t2v/i2v/fl2v/r2v）全 True。

    r2v 一格由集成分支尖端 #432 放行（汇合时并集保留）；本票只点名 fl2v 翻面，
    四格同源一份声明（``DIRECTOR_MAINSTREAM_MODES``），不许两处各写一份名单。
    """
    assert is_mainstream_brief(_brief(director_mode)) is expected


def test_stage1_chain_for_director_fl2v_mainstream_keeps_frame_node_off_graph_steps():
    """fl2v+mainstream 走新主干链：帧词条件节点位在链内，图外规划/写段不进链。"""
    from minimax_h3_prompt.api.jobs import (
        DIRECTOR_PLAN_NODE,
        DIRECTOR_WRITE_NODE,
    )

    chain = pipeline._stage1_chain_for(_brief("fl2v"))
    assert chain == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert "fl2va_frame_prompts" in chain
    assert DIRECTOR_PLAN_NODE not in chain
    assert DIRECTOR_WRITE_NODE not in chain
    # r2v 一格已由尖端 #432 放行：同样走新主干链（四格同源一份声明，
    # 汇合后旧链兜底面为空；此处点名防回退）。
    assert pipeline._stage1_chain_for(_brief("r2v")) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN)


# ---------------------------------------------------------------------------
# 假管线全程：双批准门分列、读图三关
# ---------------------------------------------------------------------------

def test_fake_director_fl2v_mainstream_both_frame_approvals_gate(
        fake_app, tmp_path, monkeypatch):
    """主流 fl2v 全程：段首帧词批准门与段尾帧词批准门各拦一道，文案分列点名。

    桩规划三段（opening / camera_cut / ending）：seg2 是切镜段（有首帧槽＋尾帧槽），
    seg3 是收尾段（有尾帧槽）。本条走 seg2 的先图后词＋尾帧词批准两步：
    - 段首帧词未经人批准时：seg2 运动词不落盘、seg2 尾帧词不落盘，审批卡
      ``reason`` 点名「段首帧词批准门」；
    - 批准后未交段图时：seg2 运动词仍不落盘，交图卡是先图后词口径；
    - 交图后段循环写尾帧词：尾帧词未经人批准时不挂 ``segment_video``，
      审批卡 ``reason`` 点名「段尾帧词批准门」；
    - 批准尾帧词后才挂 ``segment_video``——批准事实由快照待办现判。
    """
    app, root = fake_app
    created_models: list = []
    real_stub = fake_pipeline.StubChatModel

    def _spy(reply: str):
        model = real_stub(reply)
        created_models.append(model)
        return model

    monkeypatch.setattr(fake_pipeline, "StubChatModel", _spy)
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=True)
        detail = _to_stage2(client, session_id)
        directory = root / Path(session_id)

        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "fl2v"
        assert [segment.type for segment in plan.segments] == [
            "opening", "camera_cut", "ending"]

        # 阶段二出口（槽位感知跳过集，#430）：seg2 有首帧槽且首帧词未批 →
        # 运动词被挡未落盘；第 1 段 opening 在 fl2v 同样有首帧槽，但它压根
        # 没有段首帧词审批要过（开场画事实在交开场图时已收），豁免不进跳过集
        # → 运动词已落盘；seg3（ending）无首帧槽、不被挡 → 已落盘（尾帧批在
        # 段循环里挡成片，不进阶段二出口判据）。
        assert segment_path(directory, 1).is_file()
        assert not segment_path(directory, 2).exists(), \
            "段首帧词批准门未过却写出了切镜段运动词"
        assert segment_path(directory, 3).is_file()
        assert not tailframe_path(directory, 2).exists(), \
            "段首帧词没交图就产出了尾帧词"

        # 阶段二出口停点是 seg1 的成片待办（段循环从第 1 段起步）：先交
        # seg1 成片，段状态 passed 后步进机才走到 seg2 帧词批准判据。
        # 交成片口径与 #428 用例同源：假 MP4 上传 + video_asset_id 决议。
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "segment_video"))
        seg1_video = _pending(detail, "segment_video")[0]
        assert seg1_video["segment_index"] == 1
        video_path = tmp_path / "seg1-video.mp4"
        fake_pipeline.write_director_segment_video(
            video_path, plan.segments[0].export_frames)
        video = _upload(
            client, session_id, video_path.read_bytes(),
            "seg1-video.mp4", media="video/mp4")
        _resolve(client, session_id, seg1_video["item_id"],
                 {"video_asset_id": video["asset_id"]})
        detail = _wait_idle(client, session_id)

        # 阶段二收尾闸已挂卡（#430 实测盘面）：写段首帧词后挂段首帧词审批卡
        # （不是段图卡），会话停 awaiting_human、不接打包——这是段循环第一步
        # 的真实停点（旧版指望段循环里再产词，盘面证明阶段二出口已先挂卡，
        # 同一张卡走步进机续算时不会叠第二张）。
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_firstframe_review"))
        reviews = _pending(detail, "director_firstframe_review")
        assert len(reviews) == 1 and reviews[0]["segment_index"] == 2, \
            detail["action_items"]
        assert "段首帧词批准门" in reviews[0].get("reason", ""), \
            f"审批卡没点名是哪条门：{reviews[0]}"
        assert "段尾帧词批准门" not in reviews[0].get("reason", ""), \
            "两门文案串了：段首帧词审批卡不该点名尾帧词门"
        assert not segment_path(directory, 2).exists(), \
            "帧词批准门未过却写出了切镜段运动词"

        # 批准后只挂交图卡：仍不写 seg2 运动词（先图后词闸是第二条事实）。
        # 段首帧词由阶段二出口批量补产（见 ``_write_director_firstframe_batch``
        # 的 fl2v 支）后才挂卡——决议面要求词文件存在，卡指向真文件。
        # 批准后运动词仍未落盘、尾帧词未产出。
        _resolve(client, session_id, reviews[0]["item_id"], {"decision": "approve"})
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_segment_image"))
        images = _pending(detail, "director_segment_image")
        assert len(images) == 1 and images[0]["segment_index"] == 2
        assert firstframe_path(directory, 2).is_file(), \
            "批准卡指向的首帧词文件必须在盘上（决议面要求词文件存在）"
        assert not segment_path(directory, 2).exists()
        assert not tailframe_path(directory, 2).exists()

        # 交图后段循环写尾帧词：词在盘上但没批准时不挂视频待办，挂尾帧词审批卡。
        detail = _submit_segment_image(
            client, session_id, images[0]["item_id"], seed=2)
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "director_tailframe_review"))
        tail_reviews = _pending(detail, "director_tailframe_review")
        assert len(tail_reviews) == 1 and tail_reviews[0]["segment_index"] == 2, \
            detail["action_items"]
        assert "段尾帧词批准门" in tail_reviews[0].get("reason", ""), \
            f"尾帧词审批卡没点名是哪条门：{tail_reviews[0]}"
        assert "段首帧词批准门" not in tail_reviews[0].get("reason", ""), \
            "两门文案串了：尾帧词审批卡不该点名首帧词门"
        assert tailframe_path(directory, 2).is_file()
        assert not _pending(detail, "segment_video"), \
            "尾帧词没批准就挂出了交视频待办"

        # 批准尾帧词后才挂交视频待办（segment_video），且 seg2 运动词已落盘：
        # 批准决议只记裁定事实，步进机下一判认「运动词缺席」先补写再挂视频
        # 待办——补写执行完才轮到 ``segment_video`` 出现。两条事实连起来看：
        # 尾帧批下去 ≠ 运动词立刻在盘；补写完成后视频待办才挂出。
        _resolve(client, session_id, tail_reviews[0]["item_id"],
                 {"decision": "approve"})
        detail = _wait_until(
            client, session_id,
            lambda body: segment_path(directory, 2).is_file()
            and bool(_pending(body, "segment_video")))
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 2, \
            detail["action_items"]

        # 尾帧词生产的起点画面以帧词文本为准：真实写尾帧请求不含桩读图描述。
        # （桩路径不经真实模型；此处断言尾帧词落盘且不含读图占位行——读图三关的
        # 真实路径断言在 test_director_tailframe 的显式描述用例与本文件
        # test_mainstream_tailframe_start_uses_frame_prompt_text。）
        tail_text = tailframe_path(directory, 2).read_text(encoding="utf-8")
        assert tail_text.strip(), "seg2 尾帧词应该是非空文档"

    events = [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()]
    types = [event["type"] for event in events]
    assert set(types) <= set(EVENT_TYPES)
    assert "job.failed" not in types


def test_mainstream_tailframe_start_uses_frame_prompt_text(tmp_path, monkeypatch):
    """读图第三关（#430）：给了已备描述就不再直调读图，起点以帧词文本为准。

    扰动面：把 ``start_descriptions`` 映射摘掉（传 None）时批量口照旧读图；
    给映射时 ``describe_image`` 一次都不调——两条口径在同一条用例里对照，
    摘映射即红（守卫能红）。
    """
    from minimax_h3_prompt.director import tailframe

    image = tmp_path / "start.png"
    image.write_bytes(_png(7))
    session = tmp_path / "GEN001"
    session.mkdir(parents=True)
    from minimax_h3_prompt.director.frames import (
        DirectorPlan, DirectorSegment, give_images_for, is_guided)

    def _seg(index, stype):
        return DirectorSegment(
            index=index, type=stype, guided=is_guided(stype),
            start_frame=0, end_frame=107, declared_frames=107,
            export_frames=107, summary="段剧情", end_hook="落定画面：转身",
            give_images=give_images_for(stype, "fl2v"))

    plan = DirectorPlan(mode="fl2v", total_frames=107,
                        segments=(_seg(2, "camera_cut"),))

    described: list[str] = []

    def fake_describe(path, instruction=None):
        described.append(str(path))
        return "桩读图描述：画面里的人物站着。"

    monkeypatch.setattr(tailframe, "describe_image", fake_describe)

    class _StubLLM:
        def __init__(self): self.requests = []
        def invoke(self, request, config=None):
            from langchain_core.messages import AIMessage

            self.requests.append(str(request))
            return AIMessage(content=tailframe_probe_text())

    def tailframe_probe_text() -> str:
        return (
            "### 变换指令\n"
            "以这张输入图为参考：镜头落在平视中景，人物由正面转为背面站立。"
            "起点地标现在在身后，人物脚下是积水地面，玻璃门在正前方。"
            "\n\n### 保留项声明\n保持灰色风衣与雨夜街道不变。"
            "\n\n### 锁死清单\n- 灰色风衣\n")

    llm = _StubLLM()
    written = tailframe.write_tailframe_prompts(
        plan, llm=llm, session_dir=session, start_image=image,
        start_descriptions={2: "已批首帧词文本：雨夜老城街口，撑黑伞的成年女性。"})
    assert len(written) == 1
    assert described == [], "给了已备描述还直调了读图（读图第三关没关）"
    assert "已批首帧词文本" in llm.requests[0], \
        "写尾帧请求没带已批首帧词文本作起点描述"
    assert "桩读图描述" not in llm.requests[0]


def test_fake_director_fl2v_old_chain_keeps_legacy_opening(fake_app, tmp_path):
    """反面守卫：旧链 fl2v 口径不变——段首帧词写完直接挂段图待办，不立批准门。

    关批准门只关主流；旧链若被顺手立门，本条当场红（#430 范围只含主流）。
    本用例只钉阶段二停稳后段循环第一步的卡面，不走完段视频循环。
    """
    app, root = fake_app
    with workbench_client(app) as client:
        session_id = _create(client, mainstream=False)
        detail = _to_stage2(client, session_id)
        directory = root / Path(session_id)

        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "fl2v"
        # 旧链阶段二一次写齐三段运动词（立门前口径）。
        assert segment_path(directory, 1).is_file()
        assert segment_path(directory, 2).is_file()
        assert segment_path(directory, 3).is_file()

        # 段循环第一步（#430 实测旧链盘面）：旧链第 1 段（opening）先挂
        # ``segment_video``——opening 无首帧槽、无尾帧槽，步进机直接走到等
        # 视频；段图待办要等第 1 段成片交回后才轮到第 2 段。旧版指望一进段
        # 循环就是 seg2 段图卡，盘面证明第 1 段视频先行。真守卫面是反面：
        # 全程没有任何一张帧词审批卡（批准门只关主流）——旧链若被顺手立门，
        # 本条当场红。
        detail = _wait_idle(client, session_id)
        videos = _pending(detail, "segment_video")
        assert len(videos) == 1 and videos[0]["segment_index"] == 1, \
            detail["action_items"]
        assert not _pending(detail, "director_firstframe_review"), \
            "旧链不该有段首帧词审批卡（批准门只关主流）"
        assert not _pending(detail, "director_tailframe_review"), \
            "旧链不该有段尾帧词审批卡（批准门只关主流）"
