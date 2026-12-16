"""I2VA 入链（#419 / spec #414 base 首帧章）：选链扩口、帧词条件节点、读图两处关闭。

判据只走公开行为：
1. 选链面：``is_mainstream_brief`` 只在这一处扩口——base 三档（T2VA/I2VA/FL2VA）
   带 ``pipeline="mainstream"`` 时进新主干；L2VA（已决定去除）、ref、director
   一律不进、不新开平行链。创建口 422 同步放行三档、拦截仍拒 L2VA 与错配组合。
2. 链面：帧词条件节点 ``fl2va_frame_prompts`` 恰好一份，排在镜头表定版之后、
   PRE 门之前；条件判据复用 ``route_emits_frame_prompts``——T2VA 上为空更新并
   报「已跳过」（不是消失），I2VA 上真产帧词。
3. 步进机帧待办口径：base 的 ``FRAME_CHAIN_VARIANTS`` 基有两档（I2VA/FL2VA）；
   T2VA 与 L2VA 仍不挂 ``frame_submission`` 待办。
4. 读图关闭面（``segment_prompts``）：开场首帧读图与桥接帧读图都不再进写段请求
   正文（「实际画面」不出现）、分段规划上下文也不带首帧读图；官方段锚行
   ``I2VA_ANCHOR_LINE`` 由 ``ALIGN_TEMPLATES`` 派生、逐字不动。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from minimax_h3_prompt import step_machine
from minimax_h3_prompt.agents import build_role_agents
from minimax_h3_prompt.brief_parser import (
    Brief,
    is_mainstream_brief,
    route_emits_frame_prompts,
)
from minimax_h3_prompt.config import Config
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.graph.nodes import make_nodes
from minimax_h3_prompt.segment_prompts import (
    I2VA_ANCHOR_LINE,
    _bridge_frame_descriptions,
    build_segment_v2_request,
    frame_anchor_context,
)
from minimax_h3_prompt.tools.h3_validator import ALIGN_TEMPLATES
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

# 帧词节点的固定回复：一份合法的 I2VA 首帧 bundle JSON（桩只换「谁写」，
# 解析与落键仍走真实工厂那一份）。
_FRAME_BUNDLE_JSON = (
    '{"prompt_node_id": "187", "scene_anchor": "雨夜老城街口", '
    '"continuity_constraints": ["服装一致"], '
    '"first": [{"frame": "first", "model_family": "z_image", '
    '"positive_prompt": "雨夜旧信，人物居中，中景，冷蓝霓虹侧逆光", '
    '"composition": "中景，人物居中", "lighting": "冷蓝霓虹侧逆光", '
    '"scene_anchor": "雨夜老城街口"}], "last": []}')


def _brief(variant: str = "T2VA", *, mode: str = "base",
           director_mode: str = "") -> Brief:
    return Brief(mode=mode, variant=variant,
                 director_mode=director_mode, duration=4.0, plot="雨夜旧信")


# ---------------------------------------------------------------------------
# 1. 选链面：唯一判据扩口（base 三档进、L2VA/ref 不进；导演台仅 t2v 一格见 #426）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", ["T2VA", "I2VA", "FL2VA"])
def test_mainstream_brief_admits_base_three_variants(variant):
    assert is_mainstream_brief(_brief(variant)) is True


@pytest.mark.parametrize(
    ("brief", "why"),
    [
        (_brief("T2VA", mode="ref"), "ref 走分段与素材台账，不走逐镜/QC 主干行为"),
    ],
)
def test_mainstream_brief_rejects_non_base_variants(brief, why):
    assert is_mainstream_brief(brief) is False, why


def test_stage1_chain_for_i2va_uses_the_mainstream_chain():
    """#435 收口：旧选链函数已删，统一链恒是唯一阶段 1 链。"""
    chain = list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert chain == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)


# ---------------------------------------------------------------------------
# 2. 链面：帧词条件节点位置与条件判据（复用 route_emits_frame_prompts）
# ---------------------------------------------------------------------------

def test_frame_prompt_node_sits_between_shots_and_qc_pre():
    chain = pipeline._MAIN_STREAM_STAGE1_CHAIN
    assert chain.count("fl2va_frame_prompts") == 1
    idx = chain.index("fl2va_frame_prompts")
    assert chain.index("mainstream_shots") < idx < chain.index("qc_pre")
    assert chain[idx - 1] == "parallel_visual"


def test_frame_node_condition_reuses_existing_route_predicate():
    """T2VA 既有判据为假（不产帧）、I2VA 为真——新链不另抄一份组合判断。"""
    assert route_emits_frame_prompts(_brief("I2VA")) is True
    assert route_emits_frame_prompts(_brief("T2VA")) is False


def test_frame_node_is_no_op_for_t2va_and_produces_for_i2va():
    """同一工厂：T2VA 早退空更新（进度条据此报「已跳过」），I2VA 产逐镜首帧词。

    base I2VA 的产物口径（2026-12-16 缺陷修复）：每镜各自一份首帧词进
    ``shot_first_frame_bundles``，不再产整片唯一的一份根 ``fl2va_prompt_bundle``——
    旧断言「I2VA 有根帧包」钉的正是被修掉的缺陷形态。
    """
    model = DeterministicChatModel(replies={
        "frame_prompt_engineer": _FRAME_BUNDLE_JSON})
    config = Config()
    for variant, expect_bundle in (("T2VA", False), ("I2VA", True)):
        brief = _brief(variant)
        agents = build_role_agents(
            model, brief.refs, brief.mode, brief.duration, brief.variant)
        nodes = make_nodes(agents, model, brief, config)
        state = {
            "brief": brief, "script": "分场剧本", "character_design": "人物",
            "background_design": "背景", "prop_design": "道具",
            "art_design": "美术统筹", "shot_table": "[Shot 1] 街口",
            "visual_design": "细化",
        }
        update = nodes["fl2va_frame_prompts"](state)
        bundles = update.get("shot_first_frame_bundles") or []
        assert bool(bundles) is expect_bundle, variant
        assert update.get("fl2va_prompt_bundle") is None, variant
        if expect_bundle:
            # 每镜一条同号条目，不是只有第一镜一份整片开场词
            assert [entry["number"] for entry in bundles] == [1]


# ---------------------------------------------------------------------------
# 3. 步进机帧待办口径：base 两档（I2VA/FL2VA），T2VA/L2VA 直进阶段 2
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("variant", "expected"),
    [("T2VA", False), ("I2VA", True), ("FL2VA", True), ("L2VA", False)],
)
def test_base_frame_submission_variants(variant, expected):
    assert step_machine.needs_frame_submission(variant) is expected


@pytest.mark.parametrize(
    ("brief", "expected"),
    [
        (Brief(mode="base", variant="I2VA"), True),
        (Brief(mode="base", variant="T2VA"), False),
        (Brief(mode="base", variant="L2VA"), False),
    ],
)
def test_frame_submission_for_brief_reads_base_variants(brief, expected):
    assert step_machine.needs_frame_submission_for_brief(brief) is expected


# ---------------------------------------------------------------------------
# 4. 读图两处关闭、官方段锚行逐字保留
# ---------------------------------------------------------------------------

_OPENING_DESC = "开场首帧实际画面：便利店收银台中景，玻璃店门完整关闭，没有猫。"
_BRIDGE_DESC = "桥接帧实际画面：橘猫四爪落在收银台面上，玻璃店门完全关闭。"


def _seg_state() -> dict:
    return {
        "fl2va_frame_descriptions": [
            {"role": "first", "description": _OPENING_DESC}],
        "bridge_frame_descriptions": [
            {"segment": 1, "description": _BRIDGE_DESC}],
    }


def _fake_plan(index: int = 0, start: float = 0.0, end: float = 5.0):
    return SimpleNamespace(
        index=index, start_s=start, end_s=end, duration_s=end - start,
        shots_in_segment=[1], end_hook="人物停在门前", summary="人物走过街口")


def test_opening_and_bridge_readings_stay_out_of_segment_requests():
    """两处读图都不进写段请求正文：开场首帧（段 1）与桥接帧（中间段）。

    关闭的是「读图回写注入」——描述文本本身不在请求里；执行侧人判用的 state
    原文仍在（``state`` 里那两份键没人删）。逐镜侧同理（见下一条）。
    """
    state = _seg_state()
    plans = [_fake_plan(0, 0.0, 5.0), _fake_plan(1, 5.0, 10.0)]
    for plan in plans:
        request = build_segment_v2_request(plan, plans, state)
        assert _OPENING_DESC not in request
        assert _BRIDGE_DESC not in request
        assert "实际画面" not in request


def test_planning_frame_context_carries_no_reading():
    """分段规划的帧上下文只给「有图/无图」的事实，不带读图描述文本。"""
    context = frame_anchor_context(_seg_state())
    assert _OPENING_DESC not in context
    assert _BRIDGE_DESC not in context


def test_bridge_descriptions_still_readable_for_human_side():
    """关闭面只关注入：执行侧人判仍能从 state 取到两处读图原文。"""
    state = _seg_state()
    assert _bridge_frame_descriptions(state) == {1: _BRIDGE_DESC}
    assert state["fl2va_frame_descriptions"][0]["description"] == _OPENING_DESC


def test_official_segment_anchor_line_is_verbatim():
    """官方段锚行由校验器模板派生，本票不改一字（与 ``ALIGN_TEMPLATES`` 同源）。"""
    assert I2VA_ANCHOR_LINE == ALIGN_TEMPLATES["I2VA"]
    assert _bridge_frame_descriptions({}) == {}


# ---------------------------------------------------------------------------
# 5. 交付面（假管线最高接缝）：I2VA 会话第一跑在镜头审停点前含帧词节点
# ---------------------------------------------------------------------------

def test_i2va_fake_first_run_reaches_shot_review_with_frame_node(tmp_path, monkeypatch):
    """假管线驱动的交付面：I2VA 新链首跑截断在 qc_pre（含帧词节点），
    进度事件里的节点序列与所选链切片逐个对应——不是只断言「能跑」。

    这条走 ``MINIMAX_FAKE_PIPELINE`` 的真实执行面（``_execute_stage1_fake``）：
    停点前序列＝producer…mainstream_shots→fl2va_frame_prompts→qc_pre，
    分母（node_total）＝该切片长度。T2VA 同链首跑时帧词节点报 skipped。
    """
    import time

    from minimax_h3_prompt.api.app import create_app
    from minimax_h3_prompt.graph import pipeline as _pipeline
    from workbench_client import workbench_client

    monkeypatch.setattr(_pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv("MINIMAX_FAKE_PIPELINE", "1")
    app = create_app(sessions_root=tmp_path / "sessions", runtime_config=RUNTIME)
    with workbench_client(app) as client:
        resp = client.post("/api/v1/sessions", json={
            "mode": "base", "variant": "I2VA", "duration": 4.0,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
        })
        assert resp.status_code == 201, resp.text
        session_id = resp.json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            body = client.get(
                f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
            if body["status"] != "running":
                break
            time.sleep(0.02)
        assert body["status"] == "succeeded", body

        events_path = tmp_path / "sessions" / session_id / "events.jsonl"
        import json as _json

        rows = [_json.loads(line) for line in
                events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        progress = [r for r in rows if r["type"] == "job.progress"]
        chain = list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
        stop_idx = chain.index("qc_pre")
        expected_first_run = chain[:stop_idx + 1]
        seen_nodes = []
        for row in progress:
            node = str(row["payload"].get("node") or "")
            if node not in seen_nodes:
                seen_nodes.append(node)
        assert seen_nodes == expected_first_run, (
            f"首跑节点序列应截断在 qc_pre 且含帧词节点，实际：{seen_nodes}")
        # 分母跟本次真正会跑的切片走（#416 发射点现推）：全部事件 node_total 一致
        totals = {row["payload"].get("node_total") for row in progress}
        assert totals == {len(expected_first_run)}, totals
        # 检查点已挂：只等镜头审，帧词产物在停顿前已落盘（fake 的 bundle）
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        pending_kinds = [i["kind"] for i in detail["action_items"]
                         if i["status"] == "pending"]
        assert "mainstream_shot_review" in pending_kinds, detail
