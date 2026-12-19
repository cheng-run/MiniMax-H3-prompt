"""导演台阶段 2 是否漏读逐镜词（#451，spec #437 User Story 30）。

症状：导演台路线的阶段 2（规划、写段、打包）只吃 ``shot_table`` 等旧上下文，
终审卡（``mainstream_prompt_review``）里用户改写后的 ``per_shot_prompts`` 与
``shots/shot-NN.md`` 一个字节都不进写段请求、也不进导演包——「终审修订」在
导演台成了一条写完就丢的死链。

本用例走真实 API 接缝（``workbench_deterministic.DeterministicChatModel`` 跑真
阶段 1 图与图外阶段 2），只断言可观察的请求文本与盘面产物：
- 终审前两镜逐镜词分别带各自标记（首写标记 / 返工标记）；
- 返工只改被点名镜：第 1 镜逐字节不变、第 2 镜换成返工标记；
- 终审通过后阶段 2 写段请求必须看到经用户定稿的逐镜词（两镜标记都在）；
- 写段器在请求里看到标记时把它写进段词（桩只替「模型照请求写作」），
  导演段文件与导演包 ``timeline.json`` 必须带上。

改前实测：阶段 2 的规划/写段请求里没有任何逐镜词内容，包内 ``timeline.json``
的 prompt 也不带返工标记——本用例当场红；补齐投料后同一命令转绿，留作回归。
"""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import jobs as jobs_module
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.director.pack import DirectorPackSettings
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.graph import pipeline
from workbench_client import workbench_client
from workbench_deterministic import (
    DEFAULT_REPLIES,
    DeterministicChatModel,
    director_plan_reply,
    role_of,
)

# 桩管线设置与 #426 同形：打包会读 director_settings。
RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=0,
    director_settings=lambda: DirectorPackSettings(
        width=736, height=1280, ref_max_size=864, ref_image_size="match"),
    director_frame_tolerance=lambda: 5)

# 两镜镜头表：动作词齐备（PRE 净），时间窗覆盖 4 秒。
_BOARD_REPLY = (
    "分镜镜头表：\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella "
    "crossing the rainy street.\n"
    "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up."
)

# 逐镜词首写标记与返工标记：两个都不像普通英文词，不会碰巧出现在其它上下文里，
# 请求面/段词/包谁真带了它一眼可辨。
_INITIAL_MARKER = "INITIALSHOTMARK451"
_REVISION_MARKER = "REVISEDSHOTMARK451"
_SHOT_REPLY = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
    f"crossing the rainy street, {_INITIAL_MARKER}.\n\n"
    "overall_soundscape:\n"
    "Rain taps on the pavement and steady footsteps.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)
# 写段器基准回复：三字段外壳合格，时间戳在段窗口内；只有请求里出现返工标记时
# 才把它写进正文——「模型看得见才会用」这一跳由桩模拟，不是被断言的接线。
_DIRECTOR_SEGMENT_BASE = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a woman under a black umbrella walks through the "
    "rainy street, neon reflecting in the puddles.\n\n"
    "overall_soundscape:\n"
    "Rain on the pavement and steady footsteps.\n\n"
    "non_diegetic_music:\n"
    "Low sustained strings."
)


class _EchoModel(DeterministicChatModel):
    """按请求内容回话的确定性桩（只在逐镜词返工与写段两处）。

    为什么不在静态 ``replies`` 里写死：要断言的是「阶段 2 请求里有没有把定稿
    逐镜词交给写段器」，写段器只在自己看得见时才把它写进段词——静态回复会让
    请求面与产物面脱钩，测不出投料是否真的进了导演包。
    """

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        role = role_of(messages)
        body = "\n".join(str(message.content) for message in messages)
        self.requests.append(body)
        self.calls.append(role)
        if role == "per_shot_writer":
            if "【返工意见】" in body:
                reply = self.replies["per_shot_writer"].replace(
                    _INITIAL_MARKER, _REVISION_MARKER)
            else:
                reply = self.replies["per_shot_writer"]
        elif role == "director_planner":
            reply = director_plan_reply(body)
        elif role == "director_segment_writer":
            if _REVISION_MARKER in body:
                reply = _DIRECTOR_SEGMENT_BASE.replace(
                    "puddles.", f"puddles, {_REVISION_MARKER}.")
            else:
                reply = _DIRECTOR_SEGMENT_BASE
        else:
            reply = self.replies.get(role, f"{role} 的预置回复")
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=reply))])


def _director_body() -> dict:
    return {
        "mode": "director",
        "variant": "T2VA",
        "duration": 4.0,
        "plot": "雨夜街口的追逐",
        "director_mode": "t2v",
        "director_node_id": "node-451",
        "canvases": {},
    }


def _wait_job(client: TestClient, session_id: str, job_id: str,
              timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _detail(client: TestClient, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _resolve(client: TestClient, session_id: str, kind: str, **payload):
    pending = _pending(_detail(client, session_id), kind)
    assert len(pending) == 1, pending
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/"
        f"{pending[0]['item_id']}/resolve", json=payload)


def _wait_jobs_settle(client: TestClient, session_id: str,
                      timeout: float = 60.0) -> dict:
    """等所有 jobs 停稳：阶段 2 之后自动接的打包 job 也要落完盘。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = _detail(client, session_id)
        if not any(job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError("打包/阶段 2 任务没有在限定时间内停稳")


def _artifact(client: TestClient, session_id: str, name: str) -> str:
    return client.get(
        f"/api/v1/artifacts/{session_id}/{name}/content").text


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = _EchoModel(replies={
        **DEFAULT_REPLIES,
        "storyboard": _BOARD_REPLY,
        "per_shot_writer": _SHOT_REPLY,
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    monkeypatch.setattr(jobs_module, "build_chat_model", lambda: model)
    return tmp_path / "sessions", model


def test_final_review_revision_reaches_director_stage2_and_pack(workbench):
    root, model = workbench
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json=_director_body())
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]

        # 1. 起跑停在镜头审；通过后逐镜写词并挂终审卡。
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])
        shot_review = _resolve(
            client, session_id, "mainstream_shot_review", decision="approve")
        assert shot_review.status_code == 202, shot_review.text
        _wait_job(client, session_id, shot_review.json()["job_id"])
        assert len(_pending(_detail(client, session_id),
                            "mainstream_prompt_review")) == 1

        before_one = _artifact(client, session_id, "shots/shot-01.md")
        before_two = _artifact(client, session_id, "shots/shot-02.md")
        assert _INITIAL_MARKER in before_one and _INITIAL_MARKER in before_two
        assert _REVISION_MARKER not in before_one

        # 2. 终审上点名第 2 镜返工：只有第 2 镜换成返工标记。
        revised = _resolve(
            client, session_id, "mainstream_prompt_review", decision="revise",
            revisions=[{"layer": "frame", "text": "第 2 镜：伞收得慢一点"}])
        assert revised.status_code == 202, revised.text
        _wait_job(client, session_id, revised.json()["job_id"])
        after_one = _artifact(client, session_id, "shots/shot-01.md")
        after_two = _artifact(client, session_id, "shots/shot-02.md")
        assert after_one == before_one, "返工不得改动未点名的第 1 镜"
        assert _REVISION_MARKER in after_two, "第 2 镜逐镜词应带返工标记"

        # 3. 终审通过 → 图外阶段 2 规划 + 写段 + 打包；记录此后的请求面。
        requests_before_stage2 = len(model.requests)
        approved = _resolve(
            client, session_id, "mainstream_prompt_review",
            decision="approve")
        assert approved.status_code == 202, approved.text
        _wait_job(client, session_id, approved.json()["job_id"])
        _wait_jobs_settle(client, session_id)

        directory = root / Path(session_id)
        segment_text = segment_path(directory, 1).read_text(encoding="utf-8")
        pack_zip = directory / "director" / "initial.mmxpack.zip"
        assert pack_zip.is_file(), "阶段 2 结束应打导演初始包"
        with zipfile.ZipFile(pack_zip) as archive:
            timeline = json.loads(archive.read("timeline.json"))
        timeline_prompt = json.dumps(timeline, ensure_ascii=False)

    stage2_requests = list(zip(
        model.calls[requests_before_stage2:],
        model.requests[requests_before_stage2:]))
    writer_requests = [
        body for role, body in stage2_requests
        if role == "director_segment_writer"]
    assert writer_requests, f"阶段 2 没有调写段器：{model.calls[-10:]}"
    joined = "\n".join(writer_requests)
    assert _INITIAL_MARKER in joined, (
        "第 1 镜定稿逐镜词没有进入阶段 2 写段请求（阶段 2 漏读 per_shot_prompts）")
    assert _REVISION_MARKER in joined, (
        "终审返工后的第 2 镜逐镜词没有进入阶段 2 写段请求（逐镜词修订被漏读）")
    assert _REVISION_MARKER in segment_text, (
        "定稿逐镜词没有进入导演段词，逐镜词终审修订到不了导演包")
    assert _REVISION_MARKER in timeline_prompt, (
        "定稿逐镜词没有进入导演包 timeline.json")


# ---------------------------------------------------------------------------
# 组装口纯函数面：窗口切片、空映射逐字节不变、四个写/改词出口同源透传
# ---------------------------------------------------------------------------

def _two_shot_plan(mode: str = "t2v"):
    """段 1 覆盖 0–4.458s、段 3 在 10.833s 之后，镜头表三镜分落两段窗口。"""
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment

    def seg(index, start, end, export, seg_type):
        return DirectorSegment(
            index=index, type=seg_type, guided=False,
            start_frame=start, end_frame=end,
            declared_frames=export, export_frames=export,
            summary=f"段 {index} 剧情", end_hook=f"段 {index} 落定画面",
            give_images=())
    segments = (
        seg(1, 0, 107, 107, "opening"),
        seg(2, 107, 260, 153, "continue"),
        seg(3, 260, 413, 153, "continue"),
    )
    return DirectorPlan(mode=mode, total_frames=413, segments=segments)


# 与 #301 同口径的镜头表形态：``window_shot_numbers`` 只认加粗块首与块内 At 时间戳。
_WINDOW_TABLE = (
    "**[Shot 1]** At 00:00.000, the woman opens the umbrella.\n"
    "**[Shot 2]** At 00:02.000, she walks into the rainy street.\n"
    "**[Shot 3]** At 00:08.000, she turns at the corner."
)


def test_per_shot_prompts_block_slices_by_segment_window():
    """本段请求只带本段窗口内镜头的逐镜词，窗口外逐镜词不泄漏（#301 同源）。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _two_shot_plan()
    prompts = {1: "PROMPT_ONE_451", 2: "PROMPT_TWO_451", 3: "PROMPT_THREE_451"}
    first = build_segment_request(
        plan, plan.segments[0], shot_table=_WINDOW_TABLE,
        per_shot_prompts=prompts)
    assert "PROMPT_ONE_451" in first and "PROMPT_TWO_451" in first
    assert "PROMPT_THREE_451" not in first, "段 1 请求混进了窗口外第 3 镜逐镜词"

    third = build_segment_request(
        plan, plan.segments[2], shot_table=_WINDOW_TABLE,
        per_shot_prompts=prompts)
    assert "PROMPT_THREE_451" in third
    assert "PROMPT_ONE_451" not in third and "PROMPT_TWO_451" not in third


def test_empty_per_shot_prompts_leaves_request_byte_identical():
    """未传/空映射不产生块、不多空行——既有默认路径逐字节不变（#382 基线同源）。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _two_shot_plan()
    default = build_segment_request(
        plan, plan.segments[0], shot_table=_WINDOW_TABLE)
    assert build_segment_request(
        plan, plan.segments[0], shot_table=_WINDOW_TABLE,
        per_shot_prompts=None) == default
    assert build_segment_request(
        plan, plan.segments[0], shot_table=_WINDOW_TABLE,
        per_shot_prompts={}) == default


def test_all_write_and_rewrite_entries_forward_per_shot_prompts(tmp_path):
    """四个写/改词出口（单段、批量、改词组装、改词执行）都接同一份定稿逐镜词。"""
    from minimax_h3_prompt.director import prompts
    from test_director_prompts import _DialectLLM, _single_reply

    plan = _two_shot_plan()
    segment = plan.segments[0]
    mapping = {1: "PROMPT_ONE_451", 2: "PROMPT_TWO_451"}

    single = _DialectLLM(lambda index: _single_reply(segment, plan))
    assert prompts.write_director_segment(
        plan, segment, llm=single, shot_table=_WINDOW_TABLE,
        per_shot_prompts=mapping) is not None
    assert "PROMPT_ONE_451" in single.requests[0], "单段首写漏传逐镜词"

    batch = _DialectLLM(lambda index: _single_reply(
        plan.segments[index - 1], plan))
    prompts.write_director_segments(
        plan, llm=batch, session_dir=tmp_path / "GEN451",
        shot_table=_WINDOW_TABLE, per_shot_prompts=mapping)
    first_batch_request = next(
        request for request in batch.requests if "Segment 1/" in request)
    assert "PROMPT_ONE_451" in first_batch_request, "批量写段漏传逐镜词"

    rewrite_request = prompts.build_rewrite_request(
        plan, segment, current_text="[Shot 1] old", shot_table=_WINDOW_TABLE,
        per_shot_prompts=mapping)
    assert "PROMPT_ONE_451" in rewrite_request, "改词请求组装漏传逐镜词"

    rewritten = _DialectLLM(lambda index: _single_reply(segment, plan))
    prompts.rewrite_director_segment(
        plan, segment, llm=rewritten, current_text="[Shot 1] old",
        shot_table=_WINDOW_TABLE, per_shot_prompts=mapping)
    assert "PROMPT_ONE_451" in rewritten.requests[0], "改词执行漏传逐镜词"
