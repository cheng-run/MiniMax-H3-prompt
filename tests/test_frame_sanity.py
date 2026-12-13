"""生图/视频提示词日常常识 QA 测试：JSON 解析/修复、阶段 1/2 重生成循环（全 mock，不打真实 API）。"""
import json
from types import SimpleNamespace


from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.graph import nodes as nodes_mod
from minimax_h3_prompt.tools import frame_sanity
from minimax_h3_prompt.tools.frame_sanity import (
    frame_common_sense_issues,
    prompt_common_sense_issues,
)
from minimax_h3_prompt.tools.h3_validator import ValidationIssue
from minimax_h3_prompt.user_revisions import render_baseline_block


def _brief():
    return Brief(variant="FL2VA", duration=5, plot="中国美女网红旅游 vlog")


def _agents():
    return {"qa": object()}


def test_frame_common_sense_parses_json(monkeypatch):
    monkeypatch.setattr(frame_sanity, "run_agent", lambda agent, msg: json.dumps({
        "issues": [{"severity": "error", "code": "SHOOTING_PERSPECTIVE", "message": "被拍人物手持相机"}],
    }))
    issues = frame_common_sense_issues({
        "scene_anchor": "beach",
        "first": [{"model_family": "zimage", "positive_prompt": "A woman holds a camera on a beach."}],
    }, _brief(), _agents())
    assert len(issues) == 1
    assert issues[0].severity == "error"
    assert issues[0].code == "SHOOTING_PERSPECTIVE"
    assert isinstance(issues[0], ValidationIssue)


def test_frame_common_sense_json_repair(monkeypatch):
    calls = {"n": 0}

    def fake_run_agent(agent, msg):
        calls["n"] += 1
        if calls["n"] == 1:
            return "该提示词违反常识，请修复"  # 非 JSON，无 { 可截取 → 走 repair
        return json.dumps({"issues": [{"severity": "error", "code": "X", "message": "m"}]})

    monkeypatch.setattr(frame_sanity, "run_agent", fake_run_agent)
    issues = frame_common_sense_issues({
        "first": [{"model_family": "zimage", "positive_prompt": "a person"}],
    }, _brief(), _agents())
    assert calls["n"] == 2  # 首次失败 → 修复一次
    assert len(issues) == 1
    assert issues[0].code == "X"


def test_prompt_common_sense_parses(monkeypatch):
    monkeypatch.setattr(frame_sanity, "run_agent", lambda agent, msg: json.dumps({
        "issues": [{"severity": "warning", "code": "PHYSICAL_IMPOSSIBLE", "message": "同一人物同时骑两辆车"}],
    }))
    issues = prompt_common_sense_issues("integrated_multimodal_description: [Shot 1] ...", _brief(), _agents())
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    # 空提示词不审核
    assert prompt_common_sense_issues("", _brief(), _agents()) == []
    assert prompt_common_sense_issues("  ", _brief(), _agents()) == []


# ---------------------------------------------------------------------------
# 上游登记产物是合法来源（#401 AC3）：导演阐述 + 全片锁定卡（创意锁定随圆桌下线，#409）
# ---------------------------------------------------------------------------

def test_common_sense_judge_sees_upstream_registered_products_as_legal_sources(monkeypatch):
    """已登记补全不被判「无中生有」：上游产物必须进判官请求并写成合法来源。

    短题面下编剧按导演阐述自补事件与动机；判官的「禁止无中生有」原先只认
    主题/澄清/剧本/镜头表/关键帧。少了这块，补全会被判成 UNSOURCED_DETAIL 删回流水账
    ——补全开关与删除开关同时开着（票面 AC3）。
    """
    seen: list[str] = []
    monkeypatch.setattr(frame_sanity, "run_agent",
                        lambda agent, msg: seen.append(msg) or json.dumps({"issues": []}))
    brief = Brief(variant="FL2VA", duration=5, plot="一个下午")

    issues = prompt_common_sense_issues(
        "integrated_multimodal_description: [Shot 1] ...", brief, _agents(),
        upstream_sources={"导演阐述": "导演补的雨夜", "全片锁定卡": "全片卡登记的母亲生病"})

    assert issues == []
    rules = seen[0].split("【待审内容】")[0]
    assert "导演补的雨夜" in rules and "全片卡登记的母亲生病" in rules, \
        "上游登记产物的正文没进判官请求 → 判官无法核实补全的来源"
    assert "上游登记产物" in rules and "导演阐述" in rules and "全片锁定卡" in rules, \
        "规则的合法来源清单里没有上游登记产物"
    assert "只打回无任何上游依据的私自新增" in rules, \
        "规则没区分「上游已登记补全」与「无依据私自新增」"


def test_common_sense_judge_keeps_flagging_ungrounded_additions(monkeypatch):
    """反向判据（AC3 后半）：无任何上游依据的私自新增仍判 error，不被放行吞掉。"""
    seen: list[str] = []
    monkeypatch.setattr(frame_sanity, "run_agent", lambda agent, msg: seen.append(msg) or json.dumps({
        "issues": [{"severity": "error", "code": "UNSOURCED_DETAIL",
                    "message": "私自加了主题与上游都没有的雨伞"}],
    }))
    brief = Brief(variant="FL2VA", duration=5, plot="一个下午")

    issues = prompt_common_sense_issues(
        "integrated_multimodal_description: [Shot 1] ...", brief, _agents(),
        upstream_sources={"导演阐述": "无雨", "全片锁定卡": "无雨"})

    assert len(issues) == 1
    assert issues[0].code == "UNSOURCED_DETAIL" and issues[0].severity == "error", \
        "无依据私自新增被降级或吞掉了"
    rules = seen[0].split("【待审内容】")[0]
    assert "只打回无任何上游依据的私自新增" in rules


def test_stage1_qa_loop_hands_upstream_products_to_the_judge(monkeypatch):
    """接线（防「规则在、接线不在」）：阶段 1 质检循环真的把上游产物递给判官。"""
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=1)
    state = {
        "fl2va_prompt_bundle": {"scene_anchor": "beach", "first": [], "last": []},
        "director_brief": "导演补的雨夜",
        "film_lock": {"appearance": ["圆桌锁定母亲生病"]},
    }
    captured: dict = {}

    def fake_issues(bundle_dict, brief, agents, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(frame_sanity, "frame_common_sense_issues", fake_issues)

    pipeline._stage1_frame_qa_loop(state, _brief(), _agents(), model=None, config=config)

    upstream = captured.get("upstream_sources") or {}
    assert upstream.get("导演阐述") == "导演补的雨夜"
    assert "创意锁定" not in upstream, "已下线的创意锁定不许再当合法来源（#409）"
    assert upstream.get("全片锁定卡") == "造型锁定：\n- 圆桌锁定母亲生病"


def test_stage2_qa_loop_hands_upstream_products_to_the_judge(monkeypatch):
    """接线同前，阶段 2 的正文质检也要看到上游登记产物。"""
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=1)

    class FakeGraph:
        def stream(self, *a, **k):
            return iter([])

    monkeypatch.setattr(pipeline, "build_pipeline_graph",
                        lambda *a, **k: (FakeGraph(), {"qa": object(), "prompt_engineer": object()}))
    monkeypatch.setattr(pipeline, "validate_prompt", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "theme_fidelity_issues", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "assemble_and_repair", lambda p, m: ("fixed prompt", "report"))
    monkeypatch.setattr(pipeline, "stage_saver", SimpleNamespace(save=lambda *a, **k: None))
    captured: dict = {}

    def fake_cs(prompt, brief, agents, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(frame_sanity, "prompt_common_sense_issues", fake_cs)

    pipeline.run_stage2(
        {"script": "s", "director_brief": "导演补的雨夜",
         "film_lock": {"appearance": ["圆桌锁定母亲生病"]}},
        _brief(), config, model=object())

    upstream = captured.get("upstream_sources") or {}
    assert upstream.get("导演阐述") == "导演补的雨夜"
    assert "创意锁定" not in upstream, "已下线的创意锁定不许再当合法来源（#409）"
    assert upstream.get("全片锁定卡") == "造型锁定：\n- 圆桌锁定母亲生病"



def test_stage1_frame_qa_loop_regenerates(monkeypatch):
    """阶段 1 生图 QA：首次发现 error → 注入 frame_prompt_issues 重生成 → 二次通过停止。"""
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=2)
    brief = _brief()
    state = {"fl2va_prompt_bundle": {"scene_anchor": "beach", "first": [], "last": []}, "script": "s"}
    agents = _agents()
    calls = {"issues": 0}

    def fake_issues(bundle_dict, brief, agents, **kwargs):
        calls["issues"] += 1
        if calls["issues"] == 1:
            return [ValidationIssue("error", "SHOOTING_PERSPECTIVE", "被拍人物手持相机")]
        return []

    monkeypatch.setattr(frame_sanity, "frame_common_sense_issues", fake_issues)
    regenerated = {"fl2va_prompt_bundle": {"scene_anchor": "beach",
                                           "first": [{"model_family": "zimage", "positive_prompt": "fixed"}]}}
    fake_nodes = {"fl2va_frame_prompts": lambda s: regenerated}
    monkeypatch.setattr(nodes_mod, "make_nodes", lambda *a, **k: fake_nodes)

    out = pipeline._stage1_frame_qa_loop(state, brief, agents, model=None, config=config)

    assert calls["issues"] == 2
    assert out["fl2va_prompt_bundle"]["first"][0]["positive_prompt"] == "fixed"
    assert "frame_prompt_issues" not in out


def test_stage1_qa_loop_never_uses_a_revision_baseline(monkeypatch):
    """自动质检循环对**当前产物**重算（替换语义），不得被修订基线染色（issue #25 / ADR 0005）。

    真实链路里这个键到不了这里（人机循环每轮跑完就摘），但它是「人的累积」那条循环的
    入参：万一旧 state 或续接把它递进来，循环当场摘掉——替换语义逐字不变。
    """
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=1)
    brief = _brief()
    state = {
        "brief": brief,  # 真实链路里 run_stage1 把 brief 放进 state，真节点要读它
        "fl2va_prompt_bundle": {"scene_anchor": "beach", "first": [], "last": []},
        "script": "s",
        nodes_mod.FRAME_BASELINE_KEY: render_baseline_block({
            "scene_anchor": "上一版的沙滩与礁石",
            "first": [{"model_family": "zimage", "positive_prompt": "首帧：沙滩上的女郎"}],
        }),
    }
    monkeypatch.setattr(frame_sanity, "frame_common_sense_issues",
                        lambda bundle, brief, agents, **kwargs: [
                            ValidationIssue("error", "SHOOTING_PERSPECTIVE", "被拍人物手持相机")])
    monkeypatch.setattr(pipeline, "stage_saver", SimpleNamespace(save=lambda *a, **k: None))
    captured = {}

    def fake_run_agent(agent, message):
        captured["message"] = message
        return json.dumps({
            "scene_anchor": "a beach at sunset",
            "first": {"zimage": {"positive_prompt": "A woman stands on a beach at sunset."}},
            "last": {"zimage": {"positive_prompt": "The same woman walks away along the beach."}},
            "continuity_constraints": ["Keep the same woman, clothing, and beach location."],
        })

    monkeypatch.setattr(nodes_mod, "run_agent", fake_run_agent)

    pipeline._stage1_frame_qa_loop(state, brief, {"frame_prompt_engineer": object()},
                                   model=None, config=config)

    assert "质检问题" in captured["message"], "循环没走重生成路径，这条断言就成了空转"
    assert "修订基线" not in captured["message"], "自动质检循环吃到了修订基线——替换语义被染色"
    assert "上一版的沙滩与礁石" not in captured["message"]


def test_stage2_qa_includes_common_sense(monkeypatch):
    """阶段 2 QA 循环纳入常识审核：常识 error 触发重生成路径。"""
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=1)
    brief = _brief()

    class FakeGraph:
        def stream(self, *a, **k):
            return iter([])

    monkeypatch.setattr(pipeline, "build_pipeline_graph",
                        lambda *a, **k: (FakeGraph(), {"qa": object(), "prompt_engineer": object()}))
    monkeypatch.setattr(pipeline, "validate_prompt", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "theme_fidelity_issues", lambda *a, **k: [])
    calls = {"cs": 0}

    def fake_cs(prompt, brief, agents, **kwargs):
        calls["cs"] += 1
        return [ValidationIssue("error", "SHOOTING_PERSPECTIVE", "被拍人物手持相机")]

    monkeypatch.setattr(frame_sanity, "prompt_common_sense_issues", fake_cs)
    monkeypatch.setattr(pipeline, "run_agent", lambda agent, msg: "fixed prompt")
    monkeypatch.setattr(pipeline, "assemble_and_repair", lambda p, m: ("fixed prompt", "report"))
    monkeypatch.setattr(pipeline, "format_issues", lambda issues: "issues")
    monkeypatch.setattr(pipeline, "_theme_repair_injection", lambda s, b: "rewire")
    monkeypatch.setattr(pipeline, "stage_saver", SimpleNamespace(save=lambda *a, **k: None))

    merged, prompt = pipeline.run_stage2({"script": "s"}, brief, config, model=object())

    assert calls["cs"] >= 1
    assert prompt == "fixed prompt"
    assert merged["final_prompt"] == "fixed prompt"


def test_stage2_repair_loop_carries_upstream_sources_and_new_rule():
    """阶段 2 修复环与判官环共用同一份合法来源（#400 复审）。

    修复环是在 ``run_stage2`` 里真正改最终提示词的 qa+prompt_engineer 轮。它的
    「禁止无中生有」曾停在旧清单（只有主题/澄清/剧本/镜头表/关键帧），短题面下
    编剧按导演阐述/全片锁定卡补全的事件会被这个环当成无源删回。
    本条钉三件事：规则原文与 ``frame_sanity`` 同源、登记正文递进修复消息、
    空登记时消息不多一个字。
    """
    brief = _brief()
    state = {
        "fl2va_prompt_bundle": {},
        "director_brief": "导演阐述登记的补全事件XYZ",
        "film_lock": {"appearance": ["创意锁定登记的动机ABC", "The skirt stays knee-length."], "exclusions": ["No subtitles"]},
    }
    injection = pipeline._theme_repair_injection(state, brief)

    assert frame_sanity.unsourced_rule(), "真源里找不到「禁止无中生有」规则原文"
    assert frame_sanity.unsourced_rule() in injection, \
        "修复环的规则原文与 frame_sanity 分叉——同一语义两处口径（#400 复审）"
    assert "上游登记产物" in injection.split("【禁止无中生有】")[1], \
        "修复环的来源清单没认上游登记产物"
    assert "导演阐述登记的补全事件XYZ" in injection
    assert "创意锁定登记的动机ABC" in injection
    assert "The skirt stays knee-length." in injection
    assert "No subtitles" in injection

    empty = pipeline._theme_repair_injection({"fl2va_prompt_bundle": {}}, brief)
    assert "【上游登记产物（合法来源）】" not in empty, \
        "空登记还多出一截空块＝普通运行的修复消息凭空变样"


def test_stage2_repair_fails_loudly_when_the_rule_source_is_broken(monkeypatch):
    """真源缺「禁止无中生有」条时显式失败，不静默退回第二份旧清单（#400 复审）。

    合法来源清单只许一处口径：真源被删/改名时，修复环若悄悄拼一份自己写的
    清单顶上，两处口径就此分叉且没人报错。本条钉死失败方式——抛错且点名真源，
    绝不产出一条自编来源清单的消息。
    """
    import pytest

    monkeypatch.setattr(frame_sanity, "unsourced_rule", lambda: "")
    # ``pipeline`` 在函数内现导入 ``unsourced_rule``，打桩点是真源模块本身。
    with pytest.raises(RuntimeError, match="唯一真源被改坏"):
        pipeline._theme_repair_injection({"fl2va_prompt_bundle": {}}, _brief())


# ---------------------------------------------------------------------------
# 步骤横幅（issue #67 / ADR 0019 决定 3；复审 S2）
# ---------------------------------------------------------------------------

def _banner_rounds(out: str) -> list[int]:
    """从 stdout 里按出现顺序取「第 N/M 轮」的 N（只认 qa 精修的横幅行）。"""
    import re

    return [int(n) for n in re.findall(r"▶ 正在质检精修（第 (\d+)/\d+ 轮）", out)]


def test_stage1_qa_loop_prints_a_step_banner_each_round(monkeypatch, capsys):
    """生图提示词 qa 精修是多轮长步骤：每轮开头必须说「在干什么、第几轮」。

    ADR 0019 决定 3 原句把「qa 复审」列进横幅清单；复审 S2 发现阶段 1 这个循环
    只在事件总线上有动静，但没人订阅——用户看到的是一段没有任何输出的长等待。
    变异检验：删掉 ``_stage1_frame_qa_loop`` 里的横幅打印，本条红。
    """
    config = SimpleNamespace(common_sense_qa=True, max_qa_iterations=2)
    brief = _brief()
    state = {"fl2va_prompt_bundle": {"scene_anchor": "beach", "first": [], "last": []}}
    # 两轮都判出 error → 循环跑满 2 轮，横幅应出现两次且递增
    monkeypatch.setattr(frame_sanity, "frame_common_sense_issues",
                        lambda bundle, b, agents, **kwargs: [
                            ValidationIssue("error", "SHOOTING_PERSPECTIVE", "被拍人物手持相机")])
    regenerated = {"fl2va_prompt_bundle": {"scene_anchor": "beach", "first": [
        {"model_family": "zimage", "positive_prompt": "fixed"}]}}
    monkeypatch.setattr(nodes_mod, "make_nodes",
                        lambda *a, **k: {"fl2va_frame_prompts": lambda s: regenerated})
    monkeypatch.setattr(pipeline, "stage_saver", SimpleNamespace(save=lambda *a, **k: None))

    pipeline._stage1_frame_qa_loop(state, brief, _agents(), model=None, config=config)

    out = capsys.readouterr().out
    assert _banner_rounds(out) == [1, 2], f"阶段 1 精修横幅缺失或轮次不对：\n{out}"


def test_stage2_refine_loop_and_assembly_print_step_banners(monkeypatch, capsys):
    """阶段 2 的组装与精修同样要说「在干什么、第几轮」（ADR 0019 决定 3，复审 S2）。

    组装只发生一次（横幅 1/1），精修按 ``max_qa_iterations`` 逐轮递增；先组装后精修，
    顺序就是执行顺序。变异检验：删掉任一处横幅，本条红。
    """
    config = SimpleNamespace(common_sense_qa=False, max_qa_iterations=2)
    brief = _brief()

    class FakeGraph:
        def stream(self, *a, **k):
            return iter([])

    monkeypatch.setattr(pipeline, "build_pipeline_graph",
                        lambda *a, **k: (FakeGraph(), {"qa": object(), "prompt_engineer": object()}))
    # 两轮都判出 error：循环必须真的跑满两轮，横幅才是两行
    monkeypatch.setattr(pipeline, "validate_prompt",
                        lambda *a, **k: [ValidationIssue("error", "X", "问题")])
    monkeypatch.setattr(pipeline, "theme_fidelity_issues", lambda *a, **k: [])
    monkeypatch.setattr(pipeline, "run_agent", lambda agent, msg: "fixed prompt")
    monkeypatch.setattr(pipeline, "assemble_and_repair",
                        lambda p, m: ("fixed prompt", "report"))
    monkeypatch.setattr(pipeline, "format_issues", lambda issues: "issues")
    monkeypatch.setattr(pipeline, "_theme_repair_injection", lambda s, b: "rewire")
    monkeypatch.setattr(pipeline, "stage_saver", SimpleNamespace(save=lambda *a, **k: None))

    pipeline.run_stage2({"script": "s"}, brief, config, model=object())

    out = capsys.readouterr().out
    assert "▶ 正在组装视频提示词（第 1/1 轮）……" in out, f"组装没打横幅：\n{out}"
    assert _banner_rounds(out) == [1, 2], f"阶段 2 精修横幅缺失或轮次不对：\n{out}"
    assert out.index("正在组装视频提示词") < out.index("正在质检精修"), "横幅顺序与执行顺序不符"
