# fast-tier: excluded — 端到端用例要真造 FFV1 视频并跑整条向导流程（秒级之上），随本票定向用例跑
"""i2v 多段的终端向导全流程（#385，父 spec #379 / ADR 0043）。

缝（全部是**外部可观察行为**，逐条对应票面 AC）：

1. 菜单措辞是多段、选完 i2v 不再重问 15 秒上限（AC1）；
2. 一镜到底 / 单次连续镜头超 15 秒时先告警并让用户确认（AC2）——告警必须排在
   付费的段规划**之前**：这种剧本按 i2v 的 4–15 秒窗口根本规划不出来，等到规划
   再拒就是让用户先白付一轮；
3. 段 2..N 的段首帧词批量产出、逐段可提意见重出，交图后**当场读图并打印**（AC3）；
4. 每段词都在该段图读完**之后**才写，写序仍是 1..N（AC4）；
5. 重跑只作废本段（``follow_downstream=False``），续跑从最后一个通过段继续（AC5）；
6. 两段 i2v 的 fake 管线端到端（含一次重跑）（AC6）；
7. #387 在同一环上补钉：写段请求带阶段 1 累积修订、打包时间线每段挂自己的
   段首帧图（`genImage` 指向 `asset_groups/NN/start.png`）。

视觉调用、模型调用一律打桩；视频用 ``test_director_companion`` 的 FFV1 造法真造，
因为贴回判定走的就是那条解码路径。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.session_store import SessionState
from test_director_companion import _write_ffv1_mkv

# 两段、每段 6 秒：都落在每段 4–15 秒的窗口里，且整片 12 秒不会触发一镜到底告警。
_PLAN_JSON = """{"segments": [
  {"start_s": 0, "end_s": 6, "type": "opening",
   "summary": "男子站在便利店门口", "end_hook": "他抬头看向街对面"},
  {"start_s": 6, "end_s": 12, "type": "hard_cut",
   "summary": "街对面暖黄路灯下", "end_hook": "他迈步走向路灯"}
]}"""

# 带粗体的分镜表：段首帧词解析器只认 ``**[Shot N]**``（#381），这里两镜都有切点。
_SHOT_TABLE = """**[Shot 1]** At 00:00.000, 男子站在便利店门口。
**[Shot 2]** At 00:06.000, 他抬头看向街对面的暖黄路灯。"""

# 一镜到底：非粗体形态，让 ``shot_cut_starts`` 真抽到 0 秒起点（AC2 的告警输入）。
_LONG_ONE_TAKE = "[Shot 1] At 00:00.000, 男子从便利店门口一路走向街尾，镜头不切。"

_DURATION = 12.0


def _png(path: Path, *, width: int = 64, height: int = 32) -> Path:
    """写一张真 PNG：画幅核对要读它的宽高，字节假图会让锚图被判「不可用」。"""
    import cv2
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    assert cv2.imwrite(str(path), np.zeros((height, width, 3), np.uint8))
    return path


def _plan():
    """生产解析器给出的段表：视频帧数（累计前缀）从它取，不在测试里手抄网格算术。"""
    from minimax_h3_prompt.director.planning import parse_director_plan

    return parse_director_plan(_PLAN_JSON, _DURATION, mode="i2v")


def _session(tmp_path, *, duration: float = _DURATION) -> SessionState:
    """一条 i2v 会话：成片画幅 64×32（与测试视频同比例，避开画幅追问）。

    开场首帧图预先放在 ``assets/01/start.png``：收集步骤因此被跳过，本用例测的是
    段 2..N 的批量首帧词与逐段交图，不是开场收图（#323 已单独覆盖）。
    """
    from minimax_h3_prompt.director.film_canvas import film_frame_canvases
    from minimax_h3_prompt.image_config import load_frame_image_model

    directory = tmp_path / "GEN001"
    directory.mkdir(parents=True, exist_ok=True)
    brief = Brief(
        mode="director", variant="T2VA", director_mode="i2v",
        duration=duration, plot="雨夜旧信", language="Chinese",
        canvases=film_frame_canvases((64, 32), load_frame_image_model()),
        director_node_id="42", director_cache_name="",
        director_continuity_mode="guide",
    )
    # 阶段 1 累积的用户修订（ADR 0043 决定 5）：每段写段请求都必须带上它。
    # 文案刻意避开「路灯」——那是 `_patch_firstframe_agent` 用来切换重出稿的触发词，
    # 混进来会让「只改第 2 段首帧词」的断言读到错误的版本。
    state = {
        "shot_table": _SHOT_TABLE,
        "user_revisions": [
            {"round": 1, "layer": "frame", "text": "把窗外的雨改成雪"}],
        "frame_round": 1,
    }
    _png(directory / "director" / "assets" / "01" / "start.png")
    return SessionState(
        directory=directory, brief=brief, stage_state=state,
        status="awaiting_frames",
        # #179：本用例模拟画幅问答落地之后的新会话。
        created_at="2026-11-05T09:00:00+00:00")


def _reply(text: str) -> str:
    """段首帧角色的 JSON 回复；``first`` 下的子键与当前档不符时写词口会回落。"""
    return json.dumps({"first": {"qwen": {"positive_prompt": text}}},
                      ensure_ascii=False)


def _body(segment) -> str:
    """一版能过校验的段词正文（i2v 的写路口与 fl2v 共用同一份校验器）。"""
    from minimax_h3_prompt.director.prompts import render_timeline_note

    return (
        f"{render_timeline_note(_plan(), segment)}\n\n"
        "integrated_multimodal_description:\n"
        f"[Shot 1] Segment {segment.index} English body.\n\n"
        "overall_soundscape:\nRain on the street.\n\n"
        "non_diegetic_music:\nN/A\n"
    )


class _FlowLLM:
    """记录出站请求的桩模型：规划回段表、写段回合格正文。"""

    def __init__(self, events: list[str]):
        self.requests: list[str] = []
        self.events = events

    def invoke(self, request, config=None):
        text = str(request)
        self.requests.append(text)
        if "分段规划师" in text:
            self.events.append("plan")
            return _PLAN_JSON
        match = re.search(r"本段编号：Segment (\d+)/", text)
        assert match, f"意外的模型请求：{text[:160]}"
        index = int(match.group(1))
        self.events.append(f"write:{index}")
        return _body(_plan().segments[index - 1])


def _patch_firstframe_agent(monkeypatch) -> list[str]:
    """打桩角色栈；带「路灯」修订的重出回一版不同正文，供断言重出真的生效。"""
    from minimax_h3_prompt import agents

    requests: list[str] = []

    def fake_run(agent, request):
        requests.append(request)
        if "路灯" in request:
            return _reply("暖黄路灯下的街头，第 2 段首帧。")
        return _reply("雨夜街头，第 2 段首帧。")

    monkeypatch.setattr(agents, "build_role_agents",
                        lambda *a, **k: {"frame_prompt_engineer": object()})
    monkeypatch.setattr(agents, "run_agent", fake_run)
    return requests


def _patch_vision(monkeypatch, events: list[str]) -> None:
    """按图所在段目录回不同描述：开场首帧与第 2 段首帧各一份，便于断言注入对不对段。"""
    from minimax_h3_prompt.tools import reference_auditor

    def fake_describe(path, instruction=None):
        folder = Path(path).parent.name
        events.append(f"vision:{folder}")
        if folder == "01":
            return "开场首帧：雨夜便利店门口。"
        if folder == "02":
            return "第 2 段起点：暖黄路灯下的街头。"
        raise AssertionError(f"意外的读图路径：{path}")

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)


def _stub_flow_tail(monkeypatch, llm) -> None:
    """模型与 stdin：不给真实网关与终端留任何入口。"""
    from minimax_h3_prompt import model_factory
    from minimax_h3_prompt.ui import wizard

    monkeypatch.setattr(model_factory, "build_chat_model", lambda: llm)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)


# ---------------------------------------------------------------------------
# AC2：一镜到底的告警排在付费规划之前，用户 q 就干净停下
# ---------------------------------------------------------------------------

def test_long_continuous_shot_warning_stops_before_any_model_call(
        tmp_path, monkeypatch, capsys):
    """一镜到底超过 15 秒：告警 + 建议改走 fl2v；q 停下时一次模型都没调。"""
    from minimax_h3_prompt import model_factory
    from minimax_h3_prompt.ui import wizard

    session = _session(tmp_path, duration=20.0)
    session.stage_state["shot_table"] = _LONG_ONE_TAKE
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    def boom(*_a, **_k):
        raise AssertionError("告警还没确认就建了模型：这会先花掉一次规划调用")

    monkeypatch.setattr(model_factory, "build_chat_model", boom)
    asked: list[str] = []

    def fake_prompt(text: str) -> str:
        asked.append(text)
        assert "仍要用 i2v" in text, f"不该问到这里：{text}"
        return "q"

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._run_director_flow(session) == 0
    out = capsys.readouterr().out
    assert "一镜到底" in out and "15" in out, "告警要带可核对的理由"
    assert "fl2v" in out, "只说「不行」不给出路"
    assert not asked or all("仍要用 i2v" in text for text in asked)


# ---------------------------------------------------------------------------
# AC3/AC4/AC5/AC6：两段 i2v 端到端（批量首帧词 → 逐段修订 → 交图读图 →
#                    先图后词 → 陪跑数帧 → 重跑只作废本段）
# ---------------------------------------------------------------------------

def test_two_segment_i2v_flow_reads_images_then_writes_and_reruns_without_cascade(
        tmp_path, monkeypatch, capsys):
    from minimax_h3_prompt.director import cache, ledger
    from minimax_h3_prompt.director.firstframe import (
        FIRST_FRAME_IMAGE_FIELD, firstframe_path, firstframe_rounds_path,
    )
    from minimax_h3_prompt.director.frame_meta import read_frame_meta
    from minimax_h3_prompt.ui import wizard

    monkeypatch.setenv("H3_COMFY_OUTPUT_ROOT", str(tmp_path / "comfy"))
    session = _session(tmp_path)
    plan = _plan()
    first_end = plan.segments[0].end_frame
    second_end = plan.segments[1].end_frame
    film_one = _write_ffv1_mkv(tmp_path / "film-01.mkv", first_end, width=64, height=32)
    film_two = _write_ffv1_mkv(tmp_path / "film-02.mkv", second_end, width=64, height=32)
    second_still = _png(tmp_path / "seg2.png")
    # 两段各留一份段缓存：重跑第 1 段只该删第 1 段那份（AC5）。
    cache_root = cache.cache_dir(
        Path(tmp_path / "comfy"), session.brief.director_cache_name,
        session.brief.director_node_id)
    _write_ffv1_mkv(cache.frames_path(cache_root, 1), 5)
    _write_ffv1_mkv(cache.frames_path(cache_root, 2), 5)

    events: list[str] = []
    llm = _FlowLLM(events)
    _stub_flow_tail(monkeypatch, llm)
    _patch_firstframe_agent(monkeypatch)
    _patch_vision(monkeypatch, events)

    # 复用重跑只在第 1 段上发生；第 2 段只该被问一次。
    ff_rounds: dict[int, int] = {}
    tail_rounds = {"rerun": 0}
    video_asks: list[str] = []

    def fake_prompt(text: str) -> str:
        if "段首帧图路径" in text:
            return str(second_still)
        if "首帧词" in text:
            index = int(re.search(r"第 (\d+) 段首帧词", text).group(1))
            ff_rounds[index] = ff_rounds.get(index, 0) + 1
            return "把路灯改成暖黄" if ff_rounds[index] == 1 else ""
        if "成片视频路径" in text:
            video_asks.append(text)
            return str(film_one) if "第 1/2 段" in text else str(film_two)
        if "有要重跑的段吗" in text:
            return ""                       # 全新开跑（账里没有通过行）不会问，防御
        if "有要改哪一段重来吗" in text:
            tail_rounds["rerun"] += 1
            return "1" if tail_rounds["rerun"] == 1 else ""
        if "成片 mp4 路径" in text:
            return "q"                      # 交付本用例不管：陪跑落账后就停
        if "画幅" in text:
            return ""
        raise AssertionError(f"不该问到这里：{text}")

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._run_director_flow(session) == 0

    out = capsys.readouterr().out
    # 批量首帧词：段 1 不产词（沿用开场首帧），段 2 一次。
    assert firstframe_path(session.directory, 2).is_file()
    assert not firstframe_path(session.directory, 1).exists()
    # 逐段提意见重出真的写回，并留下按段台账。
    final_word = firstframe_path(session.directory, 2).read_text(encoding="utf-8")
    assert "暖黄路灯" in final_word
    rounds = [json.loads(line) for line in
              firstframe_rounds_path(session.directory).read_text(
                  encoding="utf-8").splitlines()]
    assert [row["segment"] for row in rounds] == [2]
    assert rounds[0]["revisions"] == ["把路灯改成暖黄"]
    # 交图：复制到 director/assets/02/start.*，并把路径记进首帧 sidecar。
    still = session.directory / "director" / "assets" / "02" / "start.png"
    assert still.is_file()
    meta = read_frame_meta(firstframe_path(session.directory, 2))
    assert meta[FIRST_FRAME_IMAGE_FIELD] == str(still)
    # 读图结果当场打印（用户交图那一刻就能判断要不要换一张）。
    assert "第 2 段起点：暖黄路灯下的街头。" in out
    # AC4 先图后词：读第 2 段图必须早于第 1 段的写段请求（写段按 1..N 顺序）。
    assert events.index("vision:02") < events.index("write:1")
    # 写序仍是 1..N（重跑第 1 段只贴视频，不重写任何段词）。
    writes = [event for event in events if event.startswith("write:")]
    assert writes == ["write:1", "write:2"]
    segment_requests = [request for request in llm.requests
                        if "本段编号：Segment" in request]
    assert len(segment_requests) == 2
    first_request, second_request = segment_requests
    assert "开场首帧：雨夜便利店门口。" in first_request
    assert "第 2 段起点：暖黄路灯下的街头。" not in first_request, \
        "第 1 段请求混进了第 2 段的起点画面"
    assert "第 2 段起点：暖黄路灯下的街头。" in second_request
    # #387：阶段 1 的累积修订要进**每一段**的写段请求（ADR 0043 决定 5）。
    assert "把窗外的雨改成雪" in first_request, "累积修订没有进第 1 段的写段请求"
    assert "把窗外的雨改成雪" in second_request, "累积修订没有进第 2 段的写段请求"
    # 打包出的时间线每段各挂自己的段首帧图（同一个工作目录里有图 01 与图 02，
    # 挂错会让插件从错误的起点跑第 2 段）。
    from minimax_h3_prompt.director.pack import pack_dir_for
    timeline = json.loads(
        (pack_dir_for(session.directory) / "timeline.json").read_text(encoding="utf-8"))
    assert [row["genImage"]["imageFile"] for row in timeline["segments"]] == [
        "asset_groups/01/start.png", "asset_groups/02/start.png"], \
        "i2v 每段必须挂自己那张段首帧图（ADR 0043）"
    # AC5 重跑只作废本段：只问第 1 段重贴视频，第 2 段被跳过、不被再次提问。
    assert sum("第 2/2 段" in question for question in video_asks) == 1
    assert "第 2/2 段已通过验收，跳过" in out
    invalidates = [row["segment"] for row in ledger.read_director_rows(
        session.directory) if row["event"] == "invalidate"]
    assert invalidates == [1], "i2v 硬切段互不依赖，重跑本段不该级联作废下游"
    assert "重跑本段不级联" in out
    # 段缓存也只删本段（第 2 段的缓存仍在）。
    cache_root = cache.cache_dir(
        Path(tmp_path / "comfy"), session.brief.director_cache_name,
        session.brief.director_node_id)
    assert not cache.frames_path(cache_root, 1).exists()
    assert cache.frames_path(cache_root, 2).is_file()
    # 两段最终都在账上。
    assert sorted(ledger.passed_director_rows(session.directory)) == [1, 2]


def test_resume_i2v_continues_from_the_last_passed_segment(
        tmp_path, monkeypatch, capsys):
    """续跑：账上第 1 段已通过 → 只问第 2 段，不重写首帧词、不建模型。"""
    from minimax_h3_prompt import model_factory
    from minimax_h3_prompt.config import config as app_config
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.director.firstframe import record_first_frame_image
    from minimax_h3_prompt.director.planning import plan_path, write_plan_json
    from minimax_h3_prompt.director.prompts import segment_path
    from minimax_h3_prompt.ui import wizard

    monkeypatch.setenv("H3_COMFY_OUTPUT_ROOT", str(tmp_path / "comfy"))
    session = _session(tmp_path)
    plan = _plan()
    write_plan_json(plan_path(session.directory), plan)
    for item in plan.segments:
        path = segment_path(session.directory, item.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"第 {item.index} 段提示词\n", encoding="utf-8")
    still = _png(session.directory / "director" / "assets" / "02" / "start.png")
    record_first_frame_image(session.directory, 2, still)
    film_one = tmp_path / "film-01.mkv"
    film_one.write_bytes(b"already-passed-segment-one")
    first = plan.segments[0]
    ledger.log_director_output(
        session.directory, segment=1, start_frame=first.start_frame,
        end_frame=first.end_frame, declared_frames=first.declared_frames,
        export_frames=first.export_frames, actual_frames=first.export_frames,
        video_path=film_one)
    film_two = _write_ffv1_mkv(tmp_path / "film-02.mkv",
                              plan.segments[1].end_frame, width=64, height=32)
    _patch_vision(monkeypatch, [])

    def boom(*_a, **_k):
        raise AssertionError("续跑不该再建模型：首帧词与段词都在盘上")

    monkeypatch.setattr(model_factory, "build_chat_model", boom)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    asked: list[str] = []

    def fake_prompt(text: str) -> str:
        asked.append(text)
        if "有要重跑的段吗" in text:
            return ""                       # 不额外重跑
        if "成片视频路径" in text:
            assert "第 2/2 段" in text, f"续跑问错了段：{text}"
            return str(film_two)
        if "有要改哪一段重来吗" in text:
            return ""
        if "成片 mp4 路径" in text:
            return "q"
        raise AssertionError(f"不该问到这里：{text}")

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._resume_director_handoff(app_config, session) == 0
    out = capsys.readouterr().out
    assert "第 1/2 段已通过验收，跳过" in out
    assert sum("成片视频路径" in text for text in asked) == 1, \
        "续跑只该问还没通过的第 2 段"
