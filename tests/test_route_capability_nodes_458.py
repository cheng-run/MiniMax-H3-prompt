"""路线能力表迁移的节点/管线/角色工具等价回归（#458）。

为什么要有这些用例：把阶段 1 图节点、管线与角色工具装配里按 ``mode``/``director_mode``
手写的路线判断迁到 ``route_capabilities(brief)`` 描述符时，表面行为必须逐字不变——尤其导演台 r2v
的参考资产键、资产提示词、帧提示词与逐镜首帧分支。这里分两层钉：

1. **等价**：合法路线的外部可见行为（请求块、节点产物、早退）与迁移前一致；
2. **来源**：扰动能力描述符字段时节点行为必须跟着变——证明判断真的从描述符取，
   而不是另抄了一份常量（迁移前这组用例在替换口上就会红）。
"""
# fast-tier: excluded — 本票定向等价回归（描述符扰动需按模块定向跑），不挤进秒级结构守卫批。

from __future__ import annotations

from dataclasses import replace

import pytest

from minimax_h3_prompt.brief_parser import Brief, RefItem
from minimax_h3_prompt.graph import nodes
from minimax_h3_prompt.route_capabilities import (
    route_capabilities as query_capability,
)

_FRAME_BUNDLE_JSON = (
    '{"prompt_node_id": "187", "scene_anchor": "雨夜老城街口", '
    '"continuity_constraints": ["服装一致"], '
    '"first": [{"frame": "first", "model_family": "z_image", '
    '"positive_prompt": "雨夜旧信，人物居中，中景，冷蓝霓虹侧逆光", '
    '"composition": "中景，人物居中", "lighting": "冷蓝霓虹侧逆光", '
    '"scene_anchor": "雨夜老城街口"}], "last": []}'
)

_FL2VA_BUNDLE_JSON = (
    '{"prompt_node_id": "187", "scene_anchor": "雨夜老城街口", '
    '"continuity_constraints": ["服装一致"], '
    '"first": [{"frame": "first", "model_family": "z_image", '
    '"positive_prompt": "雨夜旧信，人物居中，中景，冷蓝霓虹侧逆光", '
    '"composition": "中景，人物居中", "lighting": "冷蓝霓虹侧逆光", '
    '"scene_anchor": "雨夜老城街口"}], '
    '"last": [{"frame": "last", "model_family": "z_image", '
    '"positive_prompt": "雨夜旧信，人物转身，中景，冷蓝霓虹侧逆光", '
    '"composition": "中景，人物居中", "lighting": "冷蓝霓虹侧逆光", '
    '"scene_anchor": "雨夜老城街口"}]}'
)


def _reply_for(message: str) -> str:
    """FL2VA 要求首尾两帧，其余变体只给首帧合法 JSON。"""
    return _FL2VA_BUNDLE_JSON if "FL2VA 视频" in message else _FRAME_BUNDLE_JSON

_TABLE = (
    "[Shot 1] At 00:00.000, 女子撑伞走过石阶。\n"
    "[Shot 2] At 00:02.000, 男子立在渡口回望。"
)


def _perturb(module, monkeypatch, match, **changes):
    """把 ``module.route_capabilities`` 换成「命中 match 的 brief 返回改字段描述符」。

    ``query_capability`` 直接从能力表模块取，不经过被替换的模块属性，避免自递归。
    """
    def fake(brief):
        cap = query_capability(brief)
        if match(brief, cap):
            return replace(cap, **changes)
        return cap

    monkeypatch.setattr(module, "route_capabilities", fake)


def _r2v_with_refs() -> Brief:
    return Brief(
        mode="director", variant="T2VA", director_mode="r2v", plot="雨夜旧信",
        refs=[RefItem(picture=1, name="虚构科技公司CEO", description="", path="")],
    )


def _asset_state() -> dict:
    return {
        "brief": Brief(mode="director", director_mode="r2v", plot="雨夜旧信"),
        "script": "林小满推开门",
        "character_image_prompts": [
            {"name": "林小满", "positive_prompt": "a young woman in a grey coat"}
        ],
    }


# ---------------------------------------------------------------------------
# 1. 导演台 r2v：参考资产键、资产词、帧词与逐镜首帧的迁移前行为等价
# ---------------------------------------------------------------------------

def test_director_r2v_reference_asset_key_and_prompts_unchanged(monkeypatch):
    """r2v 的参考资产键与登记纪律在请求面逐处保留（#432 实跑修复不得被迁移改写）。"""
    r2v = _r2v_with_refs()
    brief_text = nodes._brief_block(r2v)
    assert "参考资产" in brief_text and "虚构科技公司CEO" in brief_text

    design_text = nodes._design_context({}, r2v, layer="character")
    assert "虚构科技公司CEO" in design_text
    assert "固定资产名" in design_text

    state = _asset_state()
    block = nodes._ref_assets_block(state, state["brief"])
    assert "<Picture 1>：林小满" in block
    assert "编号按剧本出场顺序" in block
    assert "生图提示词" in block

    captured: dict = {}

    def fake_run_agent(agent, message):
        captured["request"] = message
        return "草稿"

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_reference_consistency_node({"reference_consistency": object()})
    assert node(state) == {"subject_defs": "草稿"}
    assert "<Picture 1>：林小满" in captured["request"]
    # 其余导演台模式不产资产词：同一节点必须早退，不碰模型。
    for mode in ("t2v", "i2v", "fl2v"):
        other = Brief(mode="director", director_mode=mode, plot="雨夜旧信")
        captured.clear()
        assert node({"brief": other}) == {"subject_defs": ""}
        assert captured == {}

    # 资产图提示词节点：r2v 与 ref 继续进入，导演台其余模式与 base 早退。
    # 空资产清单让后续取词短路成空产物：既证明没有早退，又不碰模型调用。
    image_node = nodes._make_image_prompt_node(
        {}, "人物", "character_design", "character_image_prompts")
    assert image_node({"brief": Brief(mode="director", director_mode="i2v")}) == {}
    assert image_node({"brief": Brief(mode="base", variant="FL2VA")}) == {}
    empty_manifest_state = {"character_asset_manifest": []}
    for brief in (Brief(mode="ref", variant="T2VA"), state["brief"]):
        assert image_node({"brief": brief, **empty_manifest_state}) == {
            "character_image_prompts": []}


def test_director_r2v_frame_node_is_skipped_while_i2v_fl2v_emit_frame_prompts(monkeypatch):
    """r2v 不产帧词（早退零调用）；导演台 i2v/fl2v 仍按各自有效变体出根帧词。"""
    calls: list[str] = []

    def fake_run_agent(agent, message):
        calls.append(message)
        return _reply_for(message)

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_fl2va_frame_prompt_node({"frame_prompt_engineer": object()})

    for brief in (
        Brief(mode="director", director_mode="r2v", plot="雨夜旧信"),
        Brief(mode="director", director_mode="t2v", plot="雨夜旧信"),
        Brief(mode="ref", variant="T2VA", plot="雨夜旧信"),
        Brief(mode="base", variant="T2VA", plot="雨夜旧信"),
    ):
        calls.clear()
        assert node({"brief": brief}) == {}
        assert calls == []

    for director_mode, variant in (("i2v", "I2VA"), ("fl2v", "FL2VA")):
        calls.clear()
        brief = Brief(mode="director", director_mode=director_mode, plot="雨夜旧信")
        update = node({"brief": brief})
        assert "fl2va_prompt_bundle" in update
        assert len(calls) == 1
        assert f"【变体】\n{variant}" in calls[0]


def test_base_i2va_emits_per_shot_first_frames_while_fl2va_keeps_root_bundle(monkeypatch):
    """逐镜首帧分支等价：base I2VA 走逐镜产物，base FL2VA 走根包，其余早退。"""
    calls: list[str] = []

    def fake_run_agent(agent, message):
        calls.append(message)
        return _reply_for(message)

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_fl2va_frame_prompt_node({"frame_prompt_engineer": object()})
    state_base = {"script": "分场剧本", "shot_table": _TABLE}

    i2va = Brief(mode="base", variant="I2VA", plot="雨夜旧信")
    calls.clear()
    update = node({"brief": i2va, **state_base})
    assert [e["number"] for e in update["shot_first_frame_bundles"]] == [1, 2]
    assert "fl2va_prompt_bundle" not in update
    assert len(calls) == 2

    fl2va = Brief(mode="base", variant="FL2VA", plot="雨夜旧信")
    calls.clear()
    update = node({"brief": fl2va, **state_base})
    assert "fl2va_prompt_bundle" in update
    assert "shot_first_frame_bundles" not in update
    assert len(calls) == 1
    assert "FL2VA" in calls[0]

    calls.clear()
    assert node({"brief": Brief(mode="base", variant="T2VA", plot="雨夜旧信"),
                 **state_base}) == {}
    assert calls == []


# ---------------------------------------------------------------------------
# 2. 判断来源：描述符字段变化时节点行为必须跟着变（迁移前替换口不存在即红）
# ---------------------------------------------------------------------------

def test_r2v_stage1_judgments_follow_capability_descriptor(monkeypatch):
    """r2v 的资产词/参考资产判断来自描述符：关掉字段后登记纪律与提示词键一起消失。"""
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.director_mode) == ("director", "r2v"),
        emits_asset_prompts=False, uses_refs=False,
    )
    r2v = _r2v_with_refs()
    assert "参考资产" not in nodes._brief_block(r2v)
    design_text = nodes._design_context({}, r2v, layer="character")
    assert "参考资产" not in design_text
    assert "虚构科技公司CEO" not in design_text
    assert nodes._ref_assets_block(_asset_state(), _asset_state()["brief"]) == ""

    node = nodes._make_reference_consistency_node({"reference_consistency": object()})
    assert node({"brief": _asset_state()["brief"]}) == {"subject_defs": ""}
    image_node = nodes._make_image_prompt_node(
        {}, "人物", "character_design", "character_image_prompts")
    assert image_node({"brief": _asset_state()["brief"]}) == {}


def test_frame_node_branches_follow_capability_descriptor(monkeypatch):
    """帧节点早退/变体/逐镜首帧分支都随描述符字段走（#458 AC5 的迁移接缝）。"""
    # 情形一：base I2VA 描述符关掉逐镜首帧 → 走根包、只发一条请求。
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.director_mode, cap.variant) == ("base", "", "I2VA"),
        emits_per_shot_first_frames=False,
    )
    calls: list[str] = []

    def fake_run_agent(agent, message):
        calls.append(message)
        return _FRAME_BUNDLE_JSON

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_fl2va_frame_prompt_node({"frame_prompt_engineer": object()})
    i2va = Brief(mode="base", variant="I2VA", plot="雨夜旧信")
    update = node({"brief": i2va, "script": "分场剧本", "shot_table": _TABLE})
    assert "fl2va_prompt_bundle" in update
    assert "shot_first_frame_bundles" not in update
    assert len(calls) == 1


def test_frame_node_emits_and_variant_flags_follow_descriptor(monkeypatch):
    """描述符关掉产帧开关→早退；改写帧变体字段→请求带新变体、根包按新变体裁剪。"""
    calls: list[str] = []

    def fake_run_agent(agent, message):
        calls.append(message)
        return _FRAME_BUNDLE_JSON

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_fl2va_frame_prompt_node({"frame_prompt_engineer": object()})
    fl2va = Brief(mode="base", variant="FL2VA", plot="雨夜旧信")

    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "FL2VA"),
        emits_frame_prompts=False,
    )
    assert node({"brief": fl2va}) == {}
    assert calls == []

    # 下游建包口在真实系统与节点共享同一描述符；这里只替换节点侧查询口，
    # 故用轻量桩旁路跨模块建包，单测节点侧的请求变体来源。
    class _FakeBundle:
        first = ()
        last = ()

        def to_dict(self):
            return {"first": [], "last": []}

    monkeypatch.setattr(
        nodes, "fl2va_bundle_from_dict", lambda parsed, brief: _FakeBundle())
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "FL2VA"),
        frame_variant="I2VA",
    )
    update = node({"brief": fl2va})
    assert "fl2va_prompt_bundle" in update
    assert len(calls) == 1
    assert "【变体】\nI2VA" in calls[0]
    assert "【变体】\nFL2VA" not in calls[0]
    assert "请只生成首帧" in calls[0]


def test_per_shot_request_variant_follows_descriptor(monkeypatch):
    """逐镜写词请求的本镜变体与首帧词门跟随描述符的 shot_prompt_frame_variant。"""
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: "正文")
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "I2VA"),
        shot_prompt_frame_variant="T2VA",
    )
    i2va = Brief(mode="base", variant="I2VA", plot="雨夜旧信")
    state = {
        "brief": i2va,
        "shot_table": _TABLE,
        "shot_first_frame_bundles": [{
            "number": 1,
            "bundle": {
                "prompt_node_id": "187", "scene_anchor": "雨夜老城街口",
                "continuity_constraints": [],
                "first": [{
                    "frame": "first", "model_family": "z_image",
                    "positive_prompt": "第 1 镜首帧词", "composition": "中景",
                    "lighting": "侧逆光", "scene_anchor": "雨夜老城街口",
                }],
                "last": [],
            },
        }],
    }
    request = nodes._per_shot_request(
        state, i2va, shot_number=1, row_text="[Shot 1] At 00:00.000, 女子。")
    assert "【本镜变体】\nT2VA" in request
    assert "第 1 镜首帧词" not in request

    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "I2VA"),
        shot_prompt_frame_variant="I2VA",
    )
    request = nodes._per_shot_request(
        state, i2va, shot_number=1, row_text="[Shot 1] At 00:00.000, 女子。")
    assert "【本镜变体】\nI2VA" in request
    assert "第 1 镜首帧词" in request


def test_qc_and_per_shot_nodes_route_gates_follow_descriptor(monkeypatch):
    """QC 三门与逐镜写词节点的 ref 早退、导演台 t2v 事实、帧变体入参都读描述符。"""
    from minimax_h3_prompt import qc_gates

    captured: dict = {}

    class _Report:
        gate = "post"

        def to_dict(self):
            return {"gate": "post"}

    def fake_entry_shape(prompts, table, *, total_duration_s=None, director_t2v=False):
        captured["director_t2v"] = director_t2v
        captured["total_s"] = total_duration_s
        return "base_segment", 4.0

    def fake_evaluate_post(*args, **kwargs):
        captured["frame_variant"] = kwargs.get("frame_variant")
        return _Report()

    monkeypatch.setattr(qc_gates, "entry_shape_inputs", fake_entry_shape)
    monkeypatch.setattr(qc_gates, "evaluate_post", fake_evaluate_post)
    monkeypatch.setattr(nodes, "_qc_semantic_scores", lambda agents, state: ({}, ()))

    post_node = nodes._make_qc_post_node({"qa": object()})
    # 等价面：ref 早退；导演台 t2v 的事实为真、i2v 为假；base I2VA 带 I2VA 帧变体。
    ref = Brief(mode="ref", variant="T2VA", plot="雨夜旧信")
    assert post_node({"brief": ref}) == {}
    for brief, expected_t2v, expected_variant in (
        (Brief(mode="director", director_mode="t2v", duration=4.0), True, ""),
        (Brief(mode="director", director_mode="i2v", duration=4.0), False, ""),
        (Brief(mode="base", variant="I2VA", duration=4.0), False, "I2VA"),
        (Brief(mode="director", director_mode="r2v", duration=4.0), False, ""),
        # 非法组合回归（#464）：旧节点只看 is_director_mode(mode) 与精确 t2v；
        # 非标准 variant 的导演台仍算 t2v，base 夹带 t2v 不算。
        (Brief(mode="director", variant="FL2VA", director_mode="t2v",
               duration=4.0), True, ""),
        (Brief(mode="base", variant="T2VA", director_mode="t2v",
               duration=4.0), False, "T2VA"),
    ):
        captured.clear()
        post_node({"brief": brief, "shot_table": _TABLE})
        assert captured["director_t2v"] is expected_t2v
        assert captured["frame_variant"] == expected_variant

    # 来源面：改写 t2v 描述符的 director_mode 字段，事实应随之变假；改帧变体字段，入参随变。
    # （旧断言翻开产帧开关——那是首版「全字段凑数」公式的副作用，不是旧语义。）
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.director_mode) == ("director", "t2v"),
        director_mode="i2v",
    )
    captured.clear()
    post_node({"brief": Brief(mode="director", director_mode="t2v", duration=4.0),
               "shot_table": _TABLE})
    assert captured["director_t2v"] is False
    monkeypatch.setattr(nodes, "route_capabilities", query_capability)

    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "I2VA"),
        shot_prompt_frame_variant="FL2VA",
    )
    captured.clear()
    post_node({"brief": Brief(mode="base", variant="I2VA", duration=4.0),
               "shot_table": _TABLE})
    assert captured["frame_variant"] == "FL2VA"

    # ref 早退改读描述符流字段：把 ref 描述符的流字段改走 base 流后节点不再早退。
    class _PreReport:
        gate = "pre"

        def to_dict(self):
            return {"gate": "pre"}

    monkeypatch.setattr(qc_gates, "evaluate_pre", lambda table: _PreReport())
    _perturb(
        nodes, monkeypatch,
        lambda brief, cap: cap.mode == "ref",
        post_stage1_flow="base_complete",
    )
    assert nodes._make_qc_pre_node({})({"brief": ref}) == {"qc_reports": {"pre": {"gate": "pre"}}}

    # 逐镜写词节点：同一描述符下 base 流不再早退，跑出逐镜词。
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: "正文")
    per_shot = nodes._make_per_shot_prompts_node({"per_shot_writer": object()})
    update = per_shot({"brief": ref, "shot_table": _TABLE})
    assert [entry["number"] for entry in update["per_shot_prompts"]] == [1, 2]

    # 正常描述符下 ref 仍早退（等价面）。
    monkeypatch.setattr(nodes, "route_capabilities", query_capability)
    assert per_shot({"brief": ref, "shot_table": _TABLE}) == {}


# ---------------------------------------------------------------------------
# 3. 阶段 1 管线：资产清单守卫与重跑产物跳过判断
# ---------------------------------------------------------------------------

def test_pipeline_stage1_route_judgments_follow_capability_descriptor(monkeypatch):
    """pipeline 的资产清单守卫与重跑产物集跟着描述符的产物/帧字段走。"""
    from minimax_h3_prompt.graph import pipeline
    from minimax_h3_prompt.user_revisions import LAYER_CHARACTER

    base_t2va = Brief(mode="base", variant="T2VA", duration=4.0, plot="雨夜旧信")
    fl2va = Brief(mode="base", variant="FL2VA", duration=4.0, plot="雨夜旧信")
    i2va = Brief(mode="base", variant="I2VA", duration=4.0, plot="雨夜旧信")
    keyframe_label = "关键帧生图提示词（首/尾帧）"
    per_shot_label = "逐镜首帧生图提示词"

    # 等价面：base T2VA 不产帧词；FL2VA 产根首尾帧词；I2VA 只产逐镜首帧词。
    assert keyframe_label not in pipeline.stage1_rerun_plan(
        LAYER_CHARACTER, brief=base_t2va).artifacts
    assert per_shot_label not in pipeline.stage1_rerun_plan(
        LAYER_CHARACTER, brief=base_t2va).artifacts
    fl2va_artifacts = pipeline.stage1_rerun_plan(LAYER_CHARACTER, brief=fl2va).artifacts
    assert keyframe_label in fl2va_artifacts and per_shot_label not in fl2va_artifacts
    i2va_artifacts = pipeline.stage1_rerun_plan(LAYER_CHARACTER, brief=i2va).artifacts
    assert per_shot_label in i2va_artifacts and keyframe_label not in i2va_artifacts

    # 纯字符串兼容委托（签名不变）：ref 路线无静默节点，base 的资产图组仍在静默集。
    assert pipeline.rerun_silent_nodes("ref") == frozenset()
    assert "parallel_image_prompts" in pipeline.rerun_silent_nodes("base")

    # 来源面一：资产清单守卫按描述符 emits_asset_prompts 决定挂不挂。
    def inner(state):
        return {"character_asset_manifest": [], "prop_asset_manifest": []}

    assert pipeline._guard_asset_manifests(inner, base_t2va) is inner
    _perturb(
        pipeline, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "T2VA"),
        emits_asset_prompts=True,
    )
    wrapped = pipeline._guard_asset_manifests(inner, base_t2va)
    assert wrapped is not inner

    def duplicate_inner(state):
        return {"character_asset_manifest": ["甲"], "prop_asset_manifest": ["甲"]}

    with pytest.raises(ValueError, match="甲"):
        pipeline._guard_asset_manifests(duplicate_inner, base_t2va)({})

    # 来源面二：产帧开关打开时，T2VA 的重跑产物集开始带根帧词标签。
    _perturb(
        pipeline, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "T2VA"),
        emits_frame_prompts=True,
    )
    assert keyframe_label in pipeline.stage1_rerun_plan(
        LAYER_CHARACTER, brief=base_t2va).artifacts

    # 来源面三：逐镜首帧开关打开时，FL2VA 的产物面从根帧词切到逐镜首帧词。
    _perturb(
        pipeline, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "FL2VA"),
        emits_per_shot_first_frames=True,
    )
    switched = pipeline.stage1_rerun_plan(LAYER_CHARACTER, brief=fl2va).artifacts
    assert per_shot_label in switched and keyframe_label not in switched


# ---------------------------------------------------------------------------
# 4. 角色工具装配：参考资产工具闭包按能力描述符组装
# ---------------------------------------------------------------------------

def test_role_reference_tools_follow_capability_descriptor(monkeypatch):
    """参考资产工具装不装由描述符 uses_refs 决定；迁移前的合法路线口径不变。"""
    from minimax_h3_prompt import agents as agents_module

    refs = [RefItem(picture=1, name="红裙女孩", description="红裙")]
    tool_names = lambda mode, variant, role="qa", given=refs: {
        tool.name for tool in agents_module._make_tools(
            given, mode, 5.0, variant, role)
    }

    # 等价面：ref 与 base 帧变体装资产工具；base T2VA、导演台占位补 (director, T2VA)
    # 不装（导演台 r2v 经这个纯字符串装配口传入的正是这组占位事实）；空 refs 不装。
    for mode, variant in (
        ("ref", "T2VA"),
        ("base", "I2VA"),
        ("base", "FL2VA"),
        ("base", "L2VA"),
        # #464 复审链路兜底：导演台占位变体照旧 `variant in FRAME_VARIANTS` 放行；
        # 大小写拼错仍按旧元组成员口径拒装，不把 fallback 的宽松值带进来。
        ("director", "I2VA"),
        ("director", "FL2VA"),
    ):
        assert "list_reference_assets" in tool_names(mode, variant)
    for mode, variant in (
        ("base", "T2VA"), ("director", "T2VA"),
        ("base", "i2va"), ("DIRECTOR", "T2VA"),
    ):
        names = tool_names(mode, variant)
        assert "list_reference_assets" not in names
        assert "validate_h3_prompt" in names
    assert "list_reference_assets" not in tool_names("ref", "T2VA", given=[])

    # 来源面：按描述符 uses_refs 翻转——ref 关掉后不装；base T2VA 打开后装；
    # 导演台字符串口打开后也装。
    _perturb(
        agents_module, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("ref", "T2VA"),
        uses_refs=False,
    )
    assert "list_reference_assets" not in tool_names("ref", "T2VA")

    _perturb(
        agents_module, monkeypatch,
        lambda brief, cap: (cap.mode, cap.variant) == ("base", "T2VA"),
        uses_refs=True,
    )
    assert "list_reference_assets" in tool_names("base", "T2VA")

    _perturb(
        agents_module, monkeypatch,
        lambda brief, cap: (
            cap.mode, cap.variant, cap.director_mode) == ("director", "T2VA", ""),
        uses_refs=True,
    )
    assert "list_reference_assets" in tool_names("director", "T2VA")
