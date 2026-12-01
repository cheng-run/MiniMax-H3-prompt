"""生图模型路由接进资产图节点（issue #88 / 父 spec #84 D8）。

**接缝**：资产图节点的外部行为——**出站请求**（记录型桩模型抓 system 消息，与 issue #87
同一手法）与**写回 state 的条目**。断言的是「这张真的按 MOSS 的纪律重出了吗」「未命中
是不是照旧只发一次」「人选的模型有没有被自动规则冲掉」；纯判定的规格在
``tests/test_image_model_routing.py``，这里只钉接线。

两条路线里只有多参跑资产图节点（issue #78），故全部用例走 ref。
"""
from __future__ import annotations

import json
from typing import List

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from minimax_h3_prompt import image_config, image_routing
from minimax_h3_prompt.agents import build_role_agents, image_prompt_agent_key
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph import nodes
from minimax_h3_prompt.tools.image_prompt_discipline import DISCIPLINE_MODELS, discipline_text

TOPIC = "便利店冰柜里的橘子汽水"


class RoutingChatModel(BaseChatModel):
    """记录型桩模型：记下每次出站消息，按**请求是「多资产」还是「单条重出」**回不同的 JSON。"""

    assets: List[tuple[str, str]] = []
    seen: List[List[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "issue88-routing-stub"

    def _generate(self, messages: List[BaseMessage], stop=None,
                  run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        human = next((str(m.content) for m in messages
                      if getattr(m, "type", "") == "human"), "")
        # 单条重出（节点按路由结果补一次）：只回被点名的那一条；多资产请求回全部。
        picked = [(n, p) for n, p in self.assets if f"资产「{n}」" in human] or list(self.assets)
        reply = json.dumps([{
            "name": name,
            "positive_prompt": prompt,
            "negative_prompt": "",
            "locked_features": [name],
        } for name, prompt in picked], ensure_ascii=False)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])


def _configure(tmp_path, monkeypatch, **models) -> None:
    text = "".join(f"{kind}: {model}\n" for kind, model in models.items())
    path = tmp_path / "image.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(image_config, "IMAGE_CONFIG_PATH", path)


def _ref_brief() -> Brief:
    return Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC)


def _prop_node(model: RoutingChatModel, assets: list[tuple[str, str]]):
    model.assets = assets
    agents = build_role_agents(model, [], "ref", 5.0, "T2VA")
    return nodes._make_image_prompt_node(agents, "道具", "prop_design", "prop_image_prompts")


def _scene_node(model: RoutingChatModel, assets: list[tuple[str, str]]):
    model.assets = assets
    agents = build_role_agents(model, [], "ref", 5.0, "T2VA")
    return nodes._make_image_prompt_node(
        agents, "场景", "background_design", "scene_image_prompts")


def _character_node(model: RoutingChatModel, assets: list[tuple[str, str]]):
    model.assets = assets
    agents = build_role_agents(model, [], "ref", 5.0, "T2VA")
    return nodes._make_image_prompt_node(
        agents, "人物", "character_design", "character_image_prompts")


def _system_of(messages: List[BaseMessage]) -> str:
    return next((str(m.content) for m in messages
                 if getattr(m, "type", "") == "system"), "")


def _human_of(messages: List[BaseMessage]) -> str:
    return next((str(m.content) for m in messages
                 if getattr(m, "type", "") == "human"), "")


# ---------------------------------------------------------------------------
# 自动路由：命中关键词的那一张换 MOSS 重出
# ---------------------------------------------------------------------------

def test_design_keyword_reroutes_that_asset_to_moss(tmp_path, monkeypatch, capsys):
    """设计正文提到「包装」：这一张按 MOSS 的纪律**重出**，并在终端说明命中词。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水，白底")])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：玻璃汽水瓶，瓶身包装印着品牌色块"})

    entry = out["prop_image_prompts"][0]
    # #177 起逗号不切句：证据是整句（含它自己的开头），用户才对得上正文。
    assert image_routing.assignment_of(entry) == {
        "model": "moss", "source": "auto", "keyword": "包装",
        "evidence": "道具设计：玻璃汽水瓶，瓶身包装印着品牌色块"}

    # 出站两次：先按配置档（Z-Image）出词，命中后按 MOSS 重出这一条。
    assert len(model.seen) == 2, f"期望「先出词、再按 MOSS 重出」，实际调用 {len(model.seen)} 次"
    assert discipline_text("z_image") in _system_of(model.seen[0])
    assert discipline_text("moss") in _system_of(model.seen[1])
    assert discipline_text("z_image") not in _system_of(model.seen[1]), \
        "重出用的是 MOSS 档，请求里却还带着 Z-Image 的纪律"
    # 重出请求只点名这一条资产（不许顺手把整类重出，那会冲掉别张的词与成本）
    assert "橘子汽水" in _human_of(model.seen[1])
    assert "命中『包装』" in capsys.readouterr().out


def test_prompt_keyword_alone_also_reroutes(tmp_path, monkeypatch):
    """设计正文没提，但**该资产提示词**里有英文针（``label``）→ 同样切 MOSS。

    这条钉的是「该资产提示词」也是判据：只扫设计正文时，第一轮就已经写进英文
    「label」的资产会被漏掉，而它恰恰是最需要文字能力的那一类。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：A glass bottle with a printed label on the body")])

    out = node({"brief": _ref_brief(), "prop_design": "道具设计：玻璃汽水瓶"})

    entry = out["prop_image_prompts"][0]
    assert image_routing.assignment_of(entry)["keyword"] == "标签"
    assert image_routing.model_of(entry) == "moss"


def test_untouched_asset_keeps_the_configured_model(tmp_path, monkeypatch):
    """未命中的照旧：只发一次请求，模型是配置里那一档（不白花第二次调用）。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("青铜钥匙", "青铜钥匙：一把纯色背景的旧钥匙")])

    out = node({"brief": _ref_brief(), "prop_design": "道具设计：一把旧钥匙"})

    entry = out["prop_image_prompts"][0]
    assert image_routing.assignment_of(entry) == {
        "model": "z_image", "source": "config", "keyword": "", "evidence": ""}
    assert len(model.seen) == 1, "未命中的资产不该再发一次请求"


def test_only_the_hit_asset_is_rerouted_inside_one_kind(tmp_path, monkeypatch):
    """同一类里只切命中的那一张：出站顺序与条目各自对号，不整类连坐。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [
        ("橘子汽水", "橘子汽水：A glass bottle with a printed label on the body"),
        ("青铜钥匙", "青铜钥匙：一把纯色背景的旧钥匙"),
    ])

    out = node({"brief": _ref_brief(), "prop_design": "道具设计：两件小道具"})

    by_name = {entry["name"]: entry for entry in out["prop_image_prompts"]}
    assert image_routing.model_of(by_name["橘子汽水"]) == "moss"
    assert image_routing.model_of(by_name["青铜钥匙"]) == "z_image"
    regenerated = [m for m in model.seen if "资产「橘子汽水」" in _human_of(m)]
    assert len(regenerated) == 1, "命中的那张应当只被重出一次"
    assert not any("资产「青铜钥匙」" in _human_of(m) for m in model.seen)


# ---------------------------------------------------------------------------
# 否定句不误切档与命中证据（issue #167 / spec #169 C）
# ---------------------------------------------------------------------------

def test_a_negated_design_sentence_does_not_reroute_the_kind(tmp_path, monkeypatch, capsys):
    """设计正文里的禁令不切档：整类照配置档出一次词，不多花重出调用（#167 AC1）。

    样本用 #177 的真实形态（顿号枚举）：命中词「标签」在顿号之后，否定仍覆盖整句。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [
        ("橘子汽水", "橘子汽水：一瓶橘色汽水"),
        ("牛皮纸袋", "牛皮纸袋：一只素色纸袋"),
    ])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：玻璃汽水瓶与纸袋，瓶身不出现现代塑料包装、标签"})

    assert {entry["name"]: image_routing.model_of(entry)
            for entry in out["prop_image_prompts"]} == {
        "橘子汽水": "z_image", "牛皮纸袋": "z_image"}
    assert len(model.seen) == 1, "否定句不该触发重出（整类一次出词就够）"
    assert "命中" not in capsys.readouterr().out


def test_a_real_text_demand_in_the_same_paragraph_still_reroutes(tmp_path, monkeypatch):
    """同一段里真有文字需求（标签）→ 照旧切 MOSS（#167 AC2，否定不连坐整段）。

    两句之间必须是**句末标点**：#177 起逗号/分号不再切句，同句里的肯定诉求会被
    否定一起吃掉（票面写明的取舍：宁可漏切）。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水")])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：不得出现塑料包装。瓶身贴一张手写标签"})

    entry = out["prop_image_prompts"][0]
    assert image_routing.model_of(entry) == "moss"
    assert image_routing.assignment_of(entry)["evidence"] == "瓶身贴一张手写标签"


def test_the_terminal_names_the_sentence_that_switched_the_model(tmp_path, monkeypatch, capsys):
    """终端要回答「凭什么切的这一档」：念出命中的来源句，用户才能当场判断对不对。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水")])

    node({"brief": _ref_brief(),
          "prop_design": "道具设计：玻璃汽水瓶，瓶身包装印着品牌色块"})

    # #177 起逗号不切句：证据是整句（含它自己的开头），用户才对得上正文。
    assert "（来源：道具设计：玻璃汽水瓶，瓶身包装印着品牌色块）" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 人物类：不参与自动关键词路由，手动选择照旧（L6-12 / 2026-11-01 裁定）
# ---------------------------------------------------------------------------

def test_character_is_not_auto_rerouted_by_keywords(tmp_path, monkeypatch, capsys):
    """人物身份板上的校名/臂章文字不触发自动切档：仍按配置档出**一次**词。

    身份板命中「文字」就整张切到 MOSS 是本票要治的现场（``moss.md:11`` 明写四格身份板
    不是本档强项）。判据落在条目的三键与出站次数上：号称为「按配置默认」却多花一次
    调用，等于自动规则仍在背后生效。
    """
    _configure(tmp_path, monkeypatch, character="qwen")
    model = RoutingChatModel()
    node = _character_node(
        model, [("红裙女孩", "红裙女孩：横向三分式身份板，校服胸前有校名")])

    out = node({"brief": _ref_brief(),
                "character_design": "人物设计：校服上印着校名，臂章有文字与 logo"})

    entry = out["character_image_prompts"][0]
    assert image_routing.assignment_of(entry) == {
        "model": "qwen", "source": "config", "keyword": "", "evidence": ""}
    assert len(model.seen) == 1, "人物不该为自动路由多花一次重出调用"
    assert "命中" not in capsys.readouterr().out


def test_manual_moss_on_a_character_still_regenerates_with_moss(
        tmp_path, monkeypatch, capsys):
    """手动给人物选 MOSS 仍生效：豁免只挡自动规则，人选的档要照做（含重出纪律块）。"""
    _configure(tmp_path, monkeypatch, character="qwen")
    model = RoutingChatModel()
    node = _character_node(model, [("红裙女孩", "红裙女孩：身份板")])
    previous = [{
        "name": "红裙女孩", "positive_prompt": "旧词", "negative_prompt": "",
        "locked_features": ["红裙女孩"],
        "image_model": {"model": "moss", "source": "manual", "keyword": ""},
    }]

    out = node({"brief": _ref_brief(), "character_design": "人物设计：红裙女孩",
                "character_image_prompts": previous})

    entry = out["character_image_prompts"][0]
    assert image_routing.assignment_of(entry) == {
        "model": "moss", "source": "manual", "keyword": "", "evidence": ""}
    assert len(model.seen) == 2, "人选的 MOSS 与配置档不同，应当重出这一条"
    assert discipline_text("moss") in _system_of(model.seen[-1])
    assert "手动指定" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 手动选择：优先于自动规则，且经得起阶段 1 重跑
# ---------------------------------------------------------------------------

def test_manual_choice_beats_the_keyword_rule(tmp_path, monkeypatch, capsys):
    """人选的模型压过自动规则：命中「包装」也照人选出词，终端说清是手动指定。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水")])
    previous = [{
        "name": "橘子汽水", "positive_prompt": "旧词", "negative_prompt": "",
        "locked_features": ["橘子汽水"],
        "image_model": {"model": "qwen", "source": "manual", "keyword": ""},
    }]

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：瓶身包装印着品牌色块",
                "prop_image_prompts": previous})

    entry = out["prop_image_prompts"][0]
    assert image_routing.assignment_of(entry) == {
        "model": "qwen", "source": "manual", "keyword": "", "evidence": ""}
    # 重出用的是人选的 Qwen 档（而不是配置档、也不是自动规则给的 MOSS）
    assert discipline_text("qwen") in _system_of(model.seen[-1])
    assert "手动指定" in capsys.readouterr().out


def test_manual_choice_survives_a_stage1_rerun(tmp_path, monkeypatch):
    """重跑节点时人的选择不许被冲掉——否则一次设定级重跑就把菜单里的选择还原成自动规则。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("青铜钥匙", "青铜钥匙：一把纯色背景的旧钥匙")])
    previous = [{
        "name": "青铜钥匙", "positive_prompt": "旧词", "negative_prompt": "",
        "locked_features": ["青铜钥匙"],
        "image_model": {"model": "moss", "source": "manual", "keyword": ""},
    }]

    out = node({"brief": _ref_brief(), "prop_design": "道具设计：一把旧钥匙",
                "prop_image_prompts": previous})

    assert image_routing.model_of(out["prop_image_prompts"][0]) == "moss"
    assert discipline_text("moss") in _system_of(model.seen[-1])


# ---------------------------------------------------------------------------
# 单条重出（素材循环的「改这张的模型」与自动路由共用这一条路）
# ---------------------------------------------------------------------------

def test_regenerate_asset_prompt_returns_only_the_named_asset(tmp_path, monkeypatch):
    """单条重出只回被点名的那一条：整类重出会冲掉同一类别的其它资产。"""
    model = RoutingChatModel()
    model.assets = [("橘子汽水", "橘子汽水：一瓶橘色汽水")]
    agents = build_role_agents(model, [], "ref", 5.0, "T2VA")

    entry = nodes.regenerate_asset_prompt(
        agents, "prop", "橘子汽水",
        {"prop_design": "道具设计：玻璃汽水瓶"}, _ref_brief(), model="moss")

    assert entry["name"] == "橘子汽水"
    assert discipline_text("moss") in _system_of(model.seen[0])
    assert "资产「橘子汽水」" in _human_of(model.seen[0])


def test_regenerate_asset_prompt_is_loud_when_the_name_comes_back_wrong():
    """模型回了别的资产 → 响：写进这张的模型记录会属于另一张词，静默接受就是串词。"""
    agents = {image_prompt_agent_key(key): object() for key in DISCIPLINE_MODELS}

    def fake_run_agent(agent, message):
        return json.dumps([{"name": "青铜钥匙", "positive_prompt": "钥匙",
                            "locked_features": ["钥匙"]}], ensure_ascii=False)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(nodes, "run_agent", fake_run_agent)
        with pytest.raises(ValueError, match="橘子汽水"):
            nodes.regenerate_asset_prompt(
                agents, "prop", "橘子汽水",
                {"prop_design": "道具设计"}, _ref_brief(), model="z_image")


# ---------------------------------------------------------------------------
# 变异检验：把路由来源拆掉，上面的断言必须红
# ---------------------------------------------------------------------------

def test_routing_assertions_depend_on_the_keyword_source(tmp_path, monkeypatch):
    """把关键词命中函数换成恒 None → 命中用例那一条就不再是 MOSS。

    永不为红的守卫等于没有守卫：这条证明上面的断言真的依赖词表与判定，而不是碰巧
    因为配置写成 moss 才绿。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    monkeypatch.setattr(image_routing, "text_capability_hit", lambda *a, **k: None)
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水")])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：瓶身包装印着品牌色块"})

    assert image_routing.model_of(out["prop_image_prompts"][0]) == "z_image"
    assert len(model.seen) == 1


def test_kind_to_state_field_mappings_stay_aligned():
    """两张「类别 → state 键」的映射必须对得上：路由按它读上一次的条目与设计正文。

    ``_IMAGE_PROMPTS_FIELD_BY_KIND`` 是 ``IMAGE_KINDS`` 与 ``ASSET_PROMPT_KEYS`` **按位置
    配对**出来的：任一侧改了顺序，配对就会静默错位——路由会去读另一类资产的旧条目，
    于是人的手动选择落在错的张上、或者干脆读不到（两者都不报错）。
    """
    assert nodes._IMAGE_PROMPTS_FIELD_BY_KIND == {
        "character": "character_image_prompts",
        "prop": "prop_image_prompts",
        "scene": "scene_image_prompts",
    }
    assert nodes.ASSET_DESIGN_FIELDS == {
        "character": "character_design",
        "prop": "prop_design",
        "scene": "background_design",
    }


def test_kind_level_design_hit_switches_every_asset_of_that_kind(tmp_path, monkeypatch):
    """设计正文是**整类共用**的一段文字：它命中时，这一类的每一张都切 MOSS。

    这条钉的是规则的**粒度**，不是它的意外（nodes 的注释与 config/image.yaml 都这么写）：
    拿不到「设计里的哪一句属于哪一张」，所以设计正文侧的命中按类生效；只有**提示词里**
    命中的那一张才单张切换（见 ``test_only_the_hit_asset_is_rerouted_inside_one_kind``）。
    粒度是真事实——把它写死，将来改判据时不会悄悄改掉用户看到的成本（每张多一次调用）。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [
        ("橘子汽水", "橘子汽水：一瓶橘色汽水"),
        ("青铜钥匙", "青铜钥匙：一把纯色背景的旧钥匙"),
    ])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：汽水瓶（瓶身包装印着色块）与一把旧钥匙"})

    assert {entry["name"]: image_routing.model_of(entry)
            for entry in out["prop_image_prompts"]} == {"橘子汽水": "moss", "青铜钥匙": "moss"}
    assert len(model.seen) == 3, "首轮一次 + 两张各重出一次"


def test_base_route_never_routes_or_calls(tmp_path, monkeypatch):
    """路线守卫（父 spec #77）：首尾帧路线连路由都不该走到——不出词、不写条目。"""
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "一瓶橘色汽水")])

    base_brief = Brief(mode="base", variant="I2VA", duration=5.0, style="写实", plot=TOPIC)
    out = node({"brief": base_brief, "prop_design": "道具设计：瓶身包装印着品牌色块"})

    assert out == {}
    assert model.seen == []


# ---------------------------------------------------------------------------
# 强项能力表接线（#377 / 父 spec #374 A、B）：命中风格维度真的换到 Krea 2 重出
# ---------------------------------------------------------------------------

def test_style_hit_reroutes_that_asset_to_krea2(tmp_path, monkeypatch, capsys):
    """风格诉求命中 → 这一张按 Krea 2 的纪律**重出**，条文与终端都随之变（#377 AC）。

    判据落在两处外部行为：写回条目的四键（model=krea2、keyword 是命中的词），以及
    出站请求的 system 消息换成了 krea2 那份纪律——只有第一处的话，「记录了但没重出」
    也照样绿。
    """
    _configure(tmp_path, monkeypatch, scene="z_image")
    model = RoutingChatModel()
    node = _scene_node(model, [("秋日庭院", "秋日庭院：老宅前的空地，光线偏暖")])

    out = node({"brief": _ref_brief(),
                "background_design": "背景设计：整体要旧相纸的胶片颗粒质感"})

    entry = out["scene_image_prompts"][0]
    assert image_routing.assignment_of(entry) == {
        "model": "krea2", "source": "auto", "keyword": "胶片",
        "evidence": "背景设计：整体要旧相纸的胶片颗粒质感"}
    assert len(model.seen) == 2, f"期望「先出词、再按 Krea 2 重出」，实际调用 {len(model.seen)} 次"
    assert discipline_text("z_image") in _system_of(model.seen[0])
    assert discipline_text("krea2") in _system_of(model.seen[1])
    assert discipline_text("z_image") not in _system_of(model.seen[1]), \
        "重出用的是 Krea 2 档，请求里却还带着 Z-Image 的纪律"
    assert "命中『胶片』" in capsys.readouterr().out


def test_krea2_banner_in_the_terminal_carries_the_draft_warning(tmp_path, monkeypatch, capsys):
    """节点出词时终端那一行要带草稿档警示（#378 AC1 的真实接线路径）。

    ``tests/test_image_model_routing.py`` 只钉纯函数；这里钉「节点真的把 described 打出来」
    这一跳——警示加在 ``described()`` 里而节点换了另一个拼装口，纯函数那条照样绿。
    """
    _configure(tmp_path, monkeypatch, scene="z_image")
    model = RoutingChatModel()
    node = _scene_node(model, [("秋日庭院", "秋日庭院：老宅前的空地，光线偏暖")])

    node({"brief": _ref_brief(),
          "background_design": "背景设计：整体要旧相纸的胶片颗粒质感"})

    out = capsys.readouterr().out
    assert "→ Krea 2 Turbo（来源：背景设计：整体要旧相纸的胶片颗粒质感）（草稿档，终稿建议人工复核）" in out


def test_a_text_hit_beats_a_style_hit_on_the_same_asset(tmp_path, monkeypatch):
    """同一类里文字与风格都命中：文字优先切 MOSS（功能性 > 审美性，#377 判定顺序）。

    设计正文两句各命中一个维度时，切档取**文字**那一行；这条钉的是判定的优先级，
    不是命中词各自能不能命中（纯命中在 ``tests/test_image_model_routing.py``）。
    """
    _configure(tmp_path, monkeypatch, prop="z_image")
    model = RoutingChatModel()
    node = _prop_node(model, [("橘子汽水", "橘子汽水：一瓶橘色汽水")])

    out = node({"brief": _ref_brief(),
                "prop_design": "道具设计：瓶身贴着包装标签。整体是胶片颗粒质感"})

    entry = out["prop_image_prompts"][0]
    assert image_routing.model_of(entry) == "moss"
    assert image_routing.assignment_of(entry)["keyword"] == "包装"
    assert discipline_text("moss") in _system_of(model.seen[-1])
