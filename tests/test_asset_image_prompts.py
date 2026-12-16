"""资产图生图提示词：N 资产 × Z-Image 单版（issue #40）。

issue #36 把三个资产图节点接进阶段 1 链；本票（#40，prefactor）把「固定 3 资产 × 2 模型」
泛化为「按剧本设计动态 N 资产 × 1 模型」——**Flux.2 版全链取消**（含测试口径：3×2 断言改
N×1），每个资产一版 Z-Image 提示词、带**语义名**（下游素材台账／注入卡要靠它对号）。

五层，都只断言**外部行为**（链上真跑了什么、请求里真有什么、下游真取到了什么）：

1. **链上**：真图跑一遍阶段 1，三个节点各跑一次、请求里带的是**上游产物**（设计／美术统筹）；
2. **N×1**：每资产一条提示词、带语义名；多角色资产按资产数出条数，不按模型数翻倍；
3. **不回退**：下游 ``image_prompt_variants`` 取到的是生图提示词本身，不是设计正文；
4. **请求**：三个节点发出的真实请求带【画布】块（生图词表的指针指着它）；
5. **折叠清单**：``_FOLDED_NODES``／组合节点声明／链三者一致（注释不再说反话）。

issue #78 起路线决定产物集（父 spec #77）：**只有多参路线**跑这三个节点、只有多参
路线的产物出口带三份资产图提示词。所以本文件的**正向断言全部跑 ref 路线**（它们钉的是
多参闭环，路线改成 base 就什么也证不了）；base 路线另有守卫用例钉「不发请求、
不写状态」「不构造、不渲染、不落盘」，且旧 generation.json 里残留的三键也不许再渲染。
"""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import image_config, model_factory
from minimax_h3_prompt.agents import image_prompt_agent_key
from minimax_h3_prompt.asset_manifest import MANIFEST_FENCE
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.generation import (
    IMAGE_PROFILE_DEFAULTS,
    image_prompt_variants,
    render_asset_rows,
    render_generation,
    result_from_state,
)
from minimax_h3_prompt.graph import nodes, pipeline
from minimax_h3_prompt.topic_generation import save_generation

TOPIC = "秋日庭院里的橘猫"

# 节点请求的开头（``nodes._make_image_prompt_node`` 里那句要求）。用它把资产图节点与
# 关键帧节点、设计节点区分开——本文件考的是「请求真的发出去了」，不是角色提示词。
_ASSET_HEAD = "各生成一条可直接复制的生图提示词"


def _image_agents() -> dict:
    """三个模型档的占位 agent（issue #87）：节点按 ``config/image.yaml`` 取其中一档。

    本文件不关心取到哪一档——纪律分支由 ``tests/test_image_model_discipline*.py`` 钉。
    这里按 ``IMAGE_MODEL_KEYS`` 现建，配置默认值改了也不会让夹具失配。
    """
    return {image_prompt_agent_key(key): object() for key in image_config.IMAGE_MODEL_KEYS}

# 三类资产：节点名 → (请求里的资产名, 上游设计 state 键, 上游设计正文, 产物 state 键, 资产清单)
# 资产清单 = ((语义名, 正向提示词), ...)。人物给两条（多角色），道具／场景各一条（固定 3 资产场景）。
_ASSETS = (
    ("image_prompt_character", "人物", "character_design", "人物设计正文", "character_image_prompts",
     (("红裙女孩", "人物·红裙女孩专属生图提示词"), ("蓝衫少年", "人物·蓝衫少年专属生图提示词"))),
    ("image_prompt_prop", "道具", "prop_design", "道具设计正文", "prop_image_prompts",
     (("青铜钥匙", "道具·青铜钥匙专属生图提示词"),)),
    ("image_prompt_scene", "场景", "background_design", "背景设计正文", "scene_image_prompts",
     (("秋日庭院", "场景·秋日庭院专属生图提示词"),)),
)
# 产物标记：每个资产要认出**自己那条标记**，才能证明各资产路径没有互相串（都写进同一个键、
# 或各键写同一份产物，在「只断言产非空」的测试下都是绿的）。
_MARK = "专属生图提示词"


def _brief() -> Brief:
    return Brief(mode="base", variant="I2VA", duration=5.0, style="写实", plot=TOPIC)


def _ref_brief() -> Brief:
    """多参路线的 brief：资产图提示词只属于这条路线（issue #78）。"""
    return Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC)


def _manifest_block(names) -> str:
    """设计端回复合约：末尾附 ```asset-manifest``` 清单块（issue #173 / spec #166 D）。

    出词节点只按这份清单产出并校验名字集合；夹具不给块，设计节点会重问一次后报错。
    """
    return "\n```" + MANIFEST_FENCE + "\n" + json.dumps(
        {"assets": list(names)}, ensure_ascii=False) + "\n```\n"


def _assets_json(assets: tuple[tuple[str, str], ...]) -> str:
    """资产图节点的假回复：JSON **数组**，每个资产一项（issue #40 单版形态）。

    每项**故意带一个多余键**（``zimage``）：节点要把它归一成四键结构
    （name / positive_prompt / negative_prompt / locked_features），
    多余的键不许进 state——夹具干净就咬不住「归一没做」的回归（变异检验实测过：
    不带脏键时放开归一照样绿）。

    锁死清单取语义名——它**逐字出现在提示词正文里**（夹具的提示词都以语义名起头），
    节点侧那条「条目必须是正文原文片段」的不变式因此成立（issue #53）。
    """
    return json.dumps([
        {"name": name, "positive_prompt": prompt, "locked_features": [name],
         "zimage": {"positive_prompt": "模型键残余不该进 state"}}
        for name, prompt in assets
    ])


def _run_stage1(tmp_path, monkeypatch, brief: Brief | None = None
                ) -> tuple[dict, list[str], list[str]]:
    """真图跑一遍阶段 1（模型与圆桌都打桩），返回 ``(state, 全部出站请求, 调用角色)``。

    默认走**多参**路线：本文件的正向断言钉的是多参闭环（每资产一条提示词）。
    角色清单供源头守卫用例断言「首尾帧阶段 1 不碰资产图角色」——把 ``build_role_agents``
    的产物换成带角色名的占位对象，``run_agent`` 桩就能记下**是谁在调模型**，而不是从
    请求文本反推（请求措辞一改，反推就会静默失效）。
    """
    requests: list[str] = []
    roles: list[str] = []
    brief = brief or _ref_brief()
    real_build = pipeline.build_role_agents

    def spy_build(model, refs, mode, duration, variant):
        return {role: SimpleNamespace(role=role)
                for role in real_build(model, refs, mode, duration, variant)}

    # 各节点的假回复：按**请求正文**辨认调用方（本文件考的是请求，不是角色提示词）。
    # 设计／美术这两层回可辨认的正文，好让下游请求里能逐字认出「读到了谁」。
    design_replies = {
        "请完成人物形象设计": "人物设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[0][5]]),
        "请完成背景设计": "背景设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[2][5]]),
        "请完成道具设计": "道具设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[1][5]]),
        "请统筹并裁决最终美术设计": "美术统筹正文",
    }

    def fake_run_agent(agent, message):
        requests.append(message)
        roles.append(getattr(agent, "role", "?"))
        if "请给出镜头表" in message:
            return ("[Shot 1] At 00:00.000, an orange cat walks across the autumn yard.\n"
                    "[Shot 2] At 00:02.000, it sits beside the stone lantern.")
        if "请为第" in message and "逐镜全量描述提示词" in message:
            return "integrated_multimodal_description:\n逐镜产物正文"
        if "请对下面每一镜" in message:
            return "{}"
        for _node, kind, _design_field, _design, _out, assets in _ASSETS:
            if _ASSET_HEAD in message and f"请为{kind}" in message:
                return _assets_json(assets)
        if "请为这一段" in message or "请只生成首帧" in message or "请只生成尾帧" in message:
            return json.dumps({
                "scene_anchor": "秋日庭院",
                "first": {"zimage": {"positive_prompt": "首帧画面"}},
                "continuity_constraints": ["保持同一只橘猫"],
            })
        for head, reply in design_replies.items():
            if message.startswith(head):
                return reply
        return "上游产物正文"

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    # 生图档位钉死（issue #146）：仓库那份 config/image.yaml 是用户会改的部署事实，
    # 断言产物 profile 不能跟着它漂。取值与仓库默认一致，行为对既有用例不变。
    image_path = tmp_path / "image.yaml"
    image_path.write_text(
        "character: qwen\nprop: z_image\nscene: z_image\nframe: qwen\n",
        encoding="utf-8")
    monkeypatch.setattr(image_config, "IMAGE_CONFIG_PATH", image_path)
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: object())
    # 节点落盘目录不在本票题目里：别往仓库的 output/ 里写东西
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    # 角色名只在桩里用：真 agents 是 langchain 对象，挂不上标记
    monkeypatch.setattr(pipeline, "build_role_agents", spy_build)

    state, _, _ = pipeline.run_stage1(
        brief,
        SimpleNamespace(roundtable_max_rounds=1, common_sense_qa=False),
    )
    return state, requests, roles


# ---------------------------------------------------------------------------
# 1. 链上真的跑到这三个节点
# ---------------------------------------------------------------------------

def test_the_three_asset_prompt_nodes_run_on_the_stage1_chain(tmp_path, monkeypatch):
    """多参路线上三个资产图节点各发一次请求，且**请求里带的是上游产物**。

    只断言「state 里有产物」不够：键可以由链条之外的任何东西写进去。这里断言的是
    **请求文本里含人物设计／道具设计／背景设计／美术统筹的正文**——那是「它跑在设计师与
    美术指导之后、读到的是它们这一轮的产出」这件事的物证（组合节点若排在美术指导之前，
    美术统筹那一块就是空的）。
    """
    state, requests, _roles = _run_stage1(tmp_path, monkeypatch)

    for node_name, kind, _design_field, design_text, out_field, assets in _ASSETS:
        sent = [r for r in requests if _ASSET_HEAD in r and f"请为{kind}" in r]
        assert len(sent) == 1, f"{node_name} 没有（或不止一次）发出请求：{len(sent)} 次"
        request = sent[0]
        assert design_text in request, f"{node_name} 的请求里没有对应设计正文（读空了）"
        assert "美术统筹正文" in request, f"{node_name} 的请求里没有美术统筹（跑在美术指导之前了）"
        stored = state.get(out_field)
        assert isinstance(stored, list), f"{node_name} 没有把资产列表写回 {out_field}"
        assert [item["name"] for item in stored] == [name for name, _prompt in assets], \
            f"{node_name} 写回的资产名与设计不符：{[item.get('name') for item in stored]}"


def test_base_stage1_sends_no_asset_prompt_request(tmp_path, monkeypatch, capsys):
    """源头守卫（issue #78 / spec #77）：首尾帧阶段 1 不碰资产图角色。

    首尾帧把人物、道具、场景**融合**成一张关键帧，没有「每件资产单独出图」这一步；
    三个节点此前无条件在链上，每次白付 3 次调用，锁死清单不合规还会让整条阶段 1 失败。
    判据打在三处外部行为上：**调用角色清单**（不是请求措辞反推）、请求条数、state 键。

    变异检验：把 ``_make_image_prompt_node`` 开头的路线早退删掉，本用例必须红。
    """
    state, requests, roles = _run_stage1(tmp_path, monkeypatch, brief=_brief())

    # #435 统一链：主干镜头表/逐镜词/QC 语义自评也在这条唯一链上。用集合断言是因为
    # 设计两组与逐镜写词并发跑，追加顺序不保证；调用清单钉角色级形态。
    # base I2VA 逐镜化后逐镜首帧词与逐镜写词都按镜头并发：假镜头表两镜各调一次，
    # 所以比逐镜化前（逐镜写词两镜 + 整片首帧一次 = 13）多一次 frame_prompt_engineer 调用。
    assert len(roles) == 14, f"首尾帧阶段 1 的模型调用数不是 14：{sorted(roles)}"
    assert set(roles) == {
        "producer", "director", "screenwriter",
        "character_designer", "background_designer", "prop_designer",
        "art_director", "storyboard", "cinematographer",
        "frame_prompt_engineer", "per_shot_writer", "qa",
    }, f"首尾帧阶段 1 的调用清单变了：{sorted(set(roles))}"
    assert "image_prompt_engineer" not in roles, "首尾帧阶段 1 仍在校资产图提示词"
    assert not any(_ASSET_HEAD in request for request in requests), \
        "首尾帧阶段 1 仍发出了资产图提示词请求"
    for field in ("character_image_prompts", "prop_image_prompts", "scene_image_prompts"):
        assert field not in state, f"首尾帧阶段 1 仍写回了多参产物键 {field}"
    # 多参纪律警告（issue #68 / ADR 0018）也不许出现：它由资产图节点在出词后打印，
    # 首尾帧路线连那道检查都不该走到——出现即说明节点没早退（issue #77 复审 E）。
    out = capsys.readouterr().out
    assert "生图提示词：" not in out, \
        f"首尾帧阶段 1 打印了多参纪律警告：{[line for line in out.splitlines() if '生图提示词：' in line]}"


# ---------------------------------------------------------------------------
# 2. N×1：每资产一条 Z-Image 提示词、带语义名，不按模型数翻倍
# ---------------------------------------------------------------------------

def test_each_asset_gets_exactly_one_prompt_in_its_own_profile(tmp_path, monkeypatch):
    """下游取到的是 N 条（每资产一条），不是 N×2——Flux.2 版已全链取消。

    语义名必须原样到达：素材台账／注入卡靠它对号（issue #40 的 N 化不止是条数，
    还要认得出「这条是谁的」）。同时钉住归一结构**只有四键**——模型键（zimage/flux2）
    不许再混进 state 形状里。

    **每条的 profile 跟着这一条自己那一档**（issue #146）：夹具钉死人物 Qwen、
    道具/场景 Z-Image，产物就要给出 Qwen 工作流名与 Z-Image 节点号——全挂 Z-Image
    的牌子时用户会去 ComfyUI 打开错的工作流。期望值是字面量（票面给的现货）。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)

    # 预期是**字面量**（不从 _ASSETS 现算）：从夹具推导就与实现同构，形状错了也一起绿。
    expected = {
        ("character", "红裙女孩"), ("character", "蓝衫少年"),
        ("prop", "青铜钥匙"), ("scene", "秋日庭院"),
    }
    variants = image_prompt_variants(state)
    assert {(v.kind, v.name) for v in variants} == expected
    assert len(variants) == len(expected), "有资产出了多条（模型维度又回来了）"

    by_key = {(v.kind, v.name): v for v in variants}
    zh_to_kind = {"人物": "character", "道具": "prop", "场景": "scene"}
    profiles = {
        "character": ("Qwen-image2.1+空间折叠流之万法编辑", "605"),
        "prop": ("zimage_t2i_v1", "10"),
        "scene": ("zimage_t2i_v1", "10"),
    }
    for _node, zh, _d, _t, _out, assets in _ASSETS:
        for name, prompt in assets:
            item = by_key[(zh_to_kind[zh], name)]
            assert item.positive_prompt == prompt, f"{zh}/{name} 取到的不是本资产的提示词"
            assert (item.profile_id, item.prompt_node_id) == profiles[zh_to_kind[zh]], \
                f"{zh}/{name} 的 profile/节点不是它自己那一档"
    for _node, _k, _d, _t, out_field, _a in _ASSETS:
        for entry in state[out_field]:
            # issue #88 起条目多一键 ``image_model``（系统记的「这条词按哪一档的纪律
            # 写成」；issue #167 起其中又多了 ``evidence``＝命中的来源句）。**契约仍是
            # 四键**：多出来的只能是系统自己的这一个字段——模型键（zimage/flux2）与
            # 已删的 instructions 照旧不许混进来。
            assert set(entry) == {"name", "positive_prompt", "negative_prompt",
                                  "locked_features", "image_model"}, \
                f"{out_field} 的条目混入了契约之外的字段：{sorted(entry)}"
            assert set(entry["image_model"]) == {
                "model", "source", "keyword", "evidence"}, \
                f"{out_field} 的模型记录形状不对：{entry['image_model']!r}"


# ---------------------------------------------------------------------------
# 3. 不回退到设计正文；旧 dict 形状 state 仍可读（读旧会话）
# ---------------------------------------------------------------------------

def test_asset_prompts_are_not_the_design_text_anymore(tmp_path, monkeypatch):
    """下游取到的必须是生图提示词本身——回退到设计正文正是 issue #36 要消灭的形态。

    ``image_prompt_variants`` 里那句 ``positive_prompt or state.get(设计字段)``
    是给**旧会话**留的兼容降级：链上没这个节点时它是唯一出路，于是一路把设计说明喂进
    ComfyUI。接通之后新跑的会话永远取不到那条分支，这里钉的就是它。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)

    variants = image_prompt_variants(state)
    for v in variants:
        assert _MARK in v.positive_prompt, f"{v.kind}/{v.name} 取到的不是生图提示词：{v.positive_prompt!r}"
        assert "设计正文" not in v.positive_prompt, f"{v.kind}/{v.name} 又回退到设计正文了"


def test_legacy_dict_state_still_reads_one_prompt_per_kind(monkeypatch):
    """旧 session-state 的 dict 形状（``{zimage:…, flux2:…}``）仍可读，但**只出 Z-Image 一条**。

    Flux.2 版全链取消连旧数据也一并降级：读旧会话不再吐出 Flux.2 行（那是已取消的产物）。
    语义名在旧形状里不存在，退化为类型标签——旧会话拿不到的东西不硬造。
    """
    legacy = {
        "character_image_prompts": {
            "zimage": {"positive_prompt": "旧人物提示词"},
            "flux2": {"positive_prompt": "旧人物提示词（Flux.2 版）"},
        },
        "prop_image_prompts": {"zimage": {"positive_prompt": "旧道具提示词"}},
        "scene_image_prompts": {"zimage": {"positive_prompt": "旧场景提示词"}},
    }
    variants = image_prompt_variants(legacy)

    assert [(v.kind, v.name) for v in variants] == [
        ("character", "人物"), ("prop", "道具"), ("scene", "场景"),
    ]
    assert [v.positive_prompt for v in variants] == ["旧人物提示词", "旧道具提示词", "旧场景提示词"]
    assert all(v.profile_id == IMAGE_PROFILE_DEFAULTS["z_image"].profile_id for v in variants)


# ---------------------------------------------------------------------------
# 4. 请求里带【画布】块（生图词表的指针指着它）
# ---------------------------------------------------------------------------

def test_asset_prompt_request_carries_only_its_own_model_canvas(tmp_path, monkeypatch):
    """节点级：三个节点发出的请求都带【画布】块，且**只列本档当前模型那一行**。

    生图词表里写着「哪个模型是哪种画幅、尺寸是多少，一律以请求里的【画布】块为准」——
    角色提示词被加载到这些调用上，不带这块那条指针就是**悬空**的（#33 在帧节点踩过
    同一个坑）。issue #146 起不列整表：一张资产只按**它自己的档**出图，把别的档的
    画布也摆出来，模型会按错画幅安排构图（同一支片子里三档尺寸各不相同）。

    档位用临时 image.yaml 钉死（不读仓库那份）：仓库配置是用户会改的部署事实，
    断言它的取值会让「用户合法地改了配置」变成基线红。
    """
    path = tmp_path / "image.yaml"
    path.write_text("character: qwen\nprop: moss\nscene: z_image\nframe: qwen\n",
                    encoding="utf-8")
    monkeypatch.setattr(image_config, "IMAGE_CONFIG_PATH", path)
    cases = (
        ("人物", "character_design", "character_image_prompts",
         "Qwen-Image 2.1", "1920 × 1088", ("MOSS-Image", "Z-Image")),
        ("道具", "prop_design", "prop_image_prompts",
         "MOSS-Image", "1920 × 1088", ("Qwen-Image 2.1", "Z-Image")),
        ("场景", "background_design", "scene_image_prompts",
         "Z-Image", "640 × 1280", ("Qwen-Image 2.1", "MOSS-Image")),
    )
    for kind, design_field, out_field, label, size, others in cases:
        request = _canvas_request(monkeypatch, {}, kind=kind,
                                  design_field=design_field, out_field=out_field)
        assert "【画布】" in request, f"{kind} 的请求里没有【画布】块"
        assert label in request, f"{kind} 的【画布】块没写当前模型 {label}"
        assert size in request, f"{kind} 的【画布】块没写 {label} 的画布 {size}"
        for other in others:
            assert other not in request, \
                f"{kind} 的【画布】块列出了别的档 {other}——模型会按错的画幅构图"


def _canvas_request(monkeypatch, canvases: dict, *,
                   kind: str = "人物", design_field: str = "character_design",
                   out_field: str = "character_image_prompts") -> str:
    """跑一次资产图节点，返回它真正发出去的请求串（请求是生图侧的缝，断言打在串上）。"""
    captured: list[str] = []

    def fake_run_agent(agent, message):
        captured.append(message)
        return _assets_json((("甲", "甲的提示词"),))

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    # 节点只在多参路线出词（issue #78 源头守卫）：这里考的是请求里的【画布】块
    brief = Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC,
                  canvases=canvases)
    agents = _image_agents()
    nodes._make_image_prompt_node(agents, kind, design_field, out_field)(
        {"brief": brief, design_field: "设计正文"})
    assert captured, "节点没有发出请求"
    return captured[0]


def test_asset_request_does_not_pass_dialogue_language_as_prompt_language(monkeypatch):
    """图像请求不把对白语言当画面提示词语言（issue #148 AC1）。

    旧请求带 ``【语言】\\nChinese``：模型会把它读成「正文用中文」，把 Qwen/MOSS 的
    英文纪律整块盖掉（32 条已落盘资产条目 100% 中文的现场）。对白语言与画面提示词
    语言是两件事，图像请求不该出现这一块。
    """
    request = _canvas_request(monkeypatch, {})

    assert "【语言】" not in request, "资产请求还在把对白语言当画面提示词语言"
    assert "Chinese" not in request, "资产请求里出现了对白语言的值"


def test_canvas_block_carries_the_user_selected_canvas(monkeypatch):
    """选定值进请求【画布】块（AC1）：显示名与尺寸逐字同取 ``canvas_display``，分套指示随行。

    期望串是**字面量**（700×1300 约分为 7:13）：从实现函数现算就与实现同构，格式错了
    也一起绿。系统默认的 640 × 1280 不许再出现——「取代系统钦定的推荐尺寸」的可证面。
    Flux.2 已全链退役（issue #48 AC3）：【画布】块只渲染现存家族，请求里不得再有
    Flux.2 行——变异检验：把 flux2 行放回家族表，这条会红（已实测）。

    三档都给同一尺寸：#144 D 起画布只认**本档**的选定值，不再继承 Z-Image 那张；
    本用例考的是「选定值进请求」，不是继承。
    """
    canvases = {"zimage": (700, 1300), "qwen": (700, 1300), "moss": (700, 1300)}
    request = _canvas_request(monkeypatch, canvases)

    assert "7:13 · 700 × 1300（近竖）" in request, "请求【画布】块没带本档的选定画布"
    assert "构图用竖幅套" in request, "本档画布行没有构图分套指示"
    assert "Flux.2" not in request and "flux2" not in request, \
        "Flux.2 已退役，请求【画布】块不得再渲染 Flux.2 行"
    assert "640 × 1280" not in request, "选定了画布却还带着系统钦定的推荐尺寸"


def test_canvas_block_maps_composition_set_by_aspect_family_not_model(monkeypatch):
    """Q21(c)：构图分套绑**画幅族**、不绑模型——给 Z-Image 选近方形比例，它就用正方套。

    这是起草裁定原话的可证面（「你给 Z-Image 选近方形比例时仍用正方套」）：分套潜规则
    曾是「zimage=竖幅」的模型旧形状，用户换比例后就说反话。族外（此处 9:21 极端竖）
    必须降通用构图词，且**明说不用两套**——只写「通用」两个字模型仍可能硬套竖幅措辞。
    两次请求、同一模型：分套只看选定画布的画幅族（issue #48 后单模型，靠换比例翻族验证）。
    三档都给同一尺寸：#144 D 起画布只认本档的选定值。
    """
    square = _canvas_request(monkeypatch, {"zimage": (1024, 1024), "qwen": (1024, 1024),
                                           "moss": (1024, 1024)})

    assert "构图用正方套" in square, "选了 1:1，构图却没落到正方套（还绑着模型旧形状）"
    assert "构图用竖幅套" not in square, "没人选竖幅族画布，请求里不该出现竖幅套"

    extreme = _canvas_request(monkeypatch, {"zimage": (540, 1260), "qwen": (540, 1260),
                                            "moss": (540, 1260)})

    assert "通用构图词" in extreme, "9:21 极端比例没降通用构图词"
    assert "不用竖幅/正方任一套" in extreme, "族外降级没说清「不硬塞任一套」，模型会硬套"
    assert "构图用竖幅套" not in extreme and "构图用正方套" not in extreme, \
        "族外画布不许硬塞任一专用词套"


# ---------------------------------------------------------------------------
# 5. 出站交付：向导展示 + 产物落盘两处都拿得到全部资产提示词（issue #40 AC2）
# ---------------------------------------------------------------------------

def test_fl2va_result_does_not_carry_ref_asset_prompts(tmp_path, monkeypatch):
    """首尾帧链的产物不许出现**多参路线的资产图提示词**（#41 AC1「首尾帧路线不受影响」）。

    资产图提示词是**多参（ref2va）素材循环**的产物：给用户拿去生素材图、逐张交回、再进
    注入卡接线。首尾帧链走的是关键帧图（首帧／尾帧）＋桥接帧，资产提示词对它没有落点。

    issue #40 曾在 FL2VA 分支无条件塞进 ``image_prompts``，并在渲染层追加
    character/prop/scene 三键——现场表现成「首帧路线也变成了多参」。本用例钉住回滚：
    帧变体回到 #40 之前的空元组，渲染结果里也没有这三键。
    """
    # 阶段 1 跑的是多参路线：state 里**故意带着**资产三键，用来证明首尾帧出口不看变体、
    # 也不看「state 里有没有资产」，只看路线（issue #78）。
    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    # result_from_state 要求 script/video 齐全——阶段 1 只产到设计层，这里补上阶段 2 的产物。
    state["final_prompt"] = "最终视频提示词"
    state["fl2va_prompt_bundle"] = {
        "scene_anchor": "秋日庭院",
        "first": {"zimage": {"positive_prompt": "首帧：橘猫蹲在青石上"}},
        "last": {"zimage": {"positive_prompt": "尾帧：橘猫抬头看红枫"}},
        "continuity_constraints": ["保持同一只橘猫"],
    }
    brief = Brief(mode="base", variant="FL2VA", duration=5.0, style="写实", plot=TOPIC)

    result = result_from_state(
        state, brief, generation_id="GEN001", topic_id="t", project_id="p")
    assert result.image_prompts == (), "FL2VA 分支又带上了多参的资产图提示词"

    rendered = render_generation(result)
    for key in ("character", "prop", "scene"):
        assert key not in rendered, f"FL2VA 渲染多出了多参产物键 {key}"
    # 帧链自己的产物一样不能少（回滚别把该有的也切掉）
    for key in ("script", "video", "fl2va", "first-frame", "last-frame"):
        assert key in rendered, f"FL2VA 渲染缺自己的产物键 {key}"


def test_base_result_and_render_drop_asset_prompts_even_with_stale_state(tmp_path, monkeypatch):
    """出口守卫（issue #78）：首尾帧结果对象与渲染都不含三份资产图提示词。

    「无首尾帧 bundle」支路（T2VA/I2VA 这类非 FL2VA 的 base）此前会原样渲染三份 md——
    旧会话续跑、库路径读回都走它。state 故意带着多参残留：若出口拿「state 里有没有资产」
    当路线判据，这里就会漏；唯一判据是 ``Brief.mode``（父 spec #77）。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)  # 多参路线产出的 state（带三键）
    state["final_prompt"] = "最终视频提示词"

    result = result_from_state(
        state, _brief(), generation_id="GEN001", topic_id="t", project_id="p")
    assert result.image_prompts == (), "首尾帧结果对象又带上了多参的资产图提示词"
    assert set(render_generation(result)) == {"script", "video"}, \
        f"首尾帧渲染多出了产物键：{sorted(render_generation(result))}"

    # 落盘口是同一份键表（save_generation 遍历 render_generation），顺带钉住三份 md 不落盘。
    directory = save_generation(result, tmp_path / "GEN_base")
    for filename in ("character-prompt.md", "prop-prompt.md", "scene-prompt.md"):
        assert not (directory / filename).exists(), f"首尾帧路线仍落盘了 {filename}"


def test_old_base_generation_json_cannot_bring_asset_prompts_back(tmp_path, monkeypatch):
    """旧 generation.json 已带着三份资产提示词时，渲染仍按**路线**丢弃（issue #78）。

    本用例是「按产物空不空判路线」的杀手：旧 base 结果的 ``image_prompts`` 非空，
    只看空表就会把三份 md 重新渲染出来。判据取 ``result.mode``——它记的就是 ``Brief.mode``。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    state["final_prompt"] = "最终视频提示词"
    fresh = result_from_state(
        state, _brief(), generation_id="GEN001", topic_id="t", project_id="p")
    stale_prompts = image_prompt_variants(state)  # 修复前写进 base 产物的那批行
    assert stale_prompts, "夹具没造出残留资产行，断言会落空"
    old = replace(fresh, image_prompts=stale_prompts)

    assert set(render_generation(old)) == {"script", "video"}, \
        "旧 base 结果里的残留资产行被渲染成了三份 md"


def test_ref_result_and_render_keep_asset_prompts_and_selected_canvas(tmp_path, monkeypatch):
    """多参正向（成对断言，issue #78）：结果、渲染、画布透传一样不少。

    反转上一对用例：同样「state 带三键」，换成多参 brief 就必须全部出现，且产物行尺寸
    取用户选定画布（``asset_prompts_for`` 必须透传 ``brief.canvases``——漏传就静默回落默认）。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    state["final_prompt"] = "最终视频提示词"
    # 三档都选同一尺寸（#144 D 起画布只认本档的选定值，不再继承 Z-Image 那张）：
    # 这条考的是「选定值有没有透传到每一条产物」，不是跨档继承。
    brief = Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC,
                  canvases={"zimage": (700, 1300), "qwen": (700, 1300),
                            "moss": (700, 1300)})

    result = result_from_state(
        state, brief, generation_id="GEN001", topic_id="t", project_id="p")
    assert {(v.kind, v.name) for v in result.image_prompts} == {
        ("character", "红裙女孩"), ("character", "蓝衫少年"),
        ("prop", "青铜钥匙"), ("scene", "秋日庭院"),
    }, "多参路线的资产图提示词被出口守卫误伤了"
    assert all((v.width, v.height) == (700, 1300) for v in result.image_prompts), \
        "产物行没拿到用户选定画布（asset_prompts_for 漏传 canvases）"

    rendered = render_generation(result)
    assert set(rendered) == {"script", "video", "character", "prop", "scene"}, \
        f"多参渲染缺产物键：{sorted(rendered)}"
    assert "红裙女孩" in rendered["character"]
    assert "人物·红裙女孩专属生图提示词" in rendered["character"]
    assert "秋日庭院" in rendered["scene"]


def test_base_route_does_not_deliver_asset_prompts_to_the_wizard(tmp_path, monkeypatch, capsys):
    """首帧路线的人机修改循环不许展示或落盘资产图提示词（#41 AC1）。

    修改循环是**首尾帧链专用**（多参在 ``_phase1_new`` 就分流走了，不进这里）。issue #40
    在循环顶端无条件调 ``_show_asset_prompts``，于是首帧路线跑一次就会打印并落盘
    character-prompt.md / prop-prompt.md / scene-prompt.md —— 用户看到的就是「首帧路线
    变成多参了」。

    判据打在两处**用户可观察的出口**：哨兵函数没被调用（不打印），目录里没有三份多参文件。
    """
    from minimax_h3_prompt.ui import wizard

    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    generation_dir = tmp_path / "GEN001"
    generation_dir.mkdir()
    # 立刻走完循环：_confirm 读 _prompt，空输入＝回车＝默认 False（没有意见，退出）
    monkeypatch.setattr(wizard, "_prompt", lambda *a, **k: "")

    wizard._user_revision_loop(state, generation_dir, _brief(),
                               SimpleNamespace())

    # 判据按**内容**而不是按「某函数有没有被调用」：批量出站函数已经删了，但将来若
    # 换个名字把它加回来，用户看到的症状是一样的（终端打印 + 三份文件落盘）。
    out = capsys.readouterr().out
    for _node, _zh, _d, _t, _out, assets in _ASSETS:
        for name, prompt in assets:
            assert prompt not in out, f"首帧路线仍在打印多参资产「{name}」的提示词"
    for filename in ("character-prompt.md", "prop-prompt.md", "scene-prompt.md"):
        assert not (generation_dir / filename).exists(), \
            f"首帧路线仍落盘了多参产物 {filename}"


def test_base_stage2_intake_does_not_deliver_asset_prompts(tmp_path, monkeypatch, capsys):
    """阶段 2 入口（首尾帧链专用）同样不许展示或落盘资产图提示词（#41 AC1）。

    这里是 issue #40 的第二处渗入点：提交关键帧图之前先打了一遍资产图提示词。
    判据仍是两个用户可观察的出口（不打印、不落盘），不按源码字面断言。
    """
    from minimax_h3_prompt.ui import wizard

    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    generation_dir = tmp_path / "GEN001"
    generation_dir.mkdir()
    session = SimpleNamespace(brief=_brief(), stage_state=state, directory=generation_dir)
    # 帧图提交这一关节外：路径不存在 → 打印错误后问「重新提交？」，答否即返回 1。
    monkeypatch.setattr(wizard, "_collect_frame_paths", lambda variant: ("缺失帧.png", ""))
    monkeypatch.setattr(wizard, "_resolve_frame_file",
                        lambda raw, role: (_ for _ in ()).throw(FileNotFoundError(raw)))
    monkeypatch.setattr(wizard, "_confirm", lambda *a, **k: False)

    assert wizard._phase2_collect_and_finish(SimpleNamespace(), session) == 1
    out = capsys.readouterr().out
    for _node, _zh, _d, _t, _out, assets in _ASSETS:
        for name, prompt in assets:
            assert prompt not in out, f"阶段 2 入口仍在打印多参资产「{name}」的提示词"
    for filename in ("character-prompt.md", "prop-prompt.md", "scene-prompt.md"):
        assert not (generation_dir / filename).exists(), \
            f"阶段 2 入口仍落盘了多参产物 {filename}"


# ---------------------------------------------------------------------------
# 6. 折叠节点清单与实际折叠一致
# ---------------------------------------------------------------------------

def test_folded_node_list_matches_the_real_folding():
    """折叠清单不许再说反话：**声明了折叠的组必须真的在链上跑**。

    这张清单曾经把三个资产图节点列为「已折叠」而没有任何组合节点跑它们（issue #36）。
    现在「折叠」只声明在 ``_PARALLEL_GROUPS`` 一处、``_FOLDED_NODES`` 由它现推，
    所以「清单 == 声明」是**定义**而不是待验证的性质（断言它等于把自己算一遍）；
    要盯的是声明与**链**的关系：

    - 每个声明了组合的组都得在链上——不在链上就是「声明了却没人跑」，与 #36 之前的
      形态同型（说折叠了、实际没接）；
    - 被折叠的子节点不许再作为独立图节点出现在链上——两处都跑等于同一个角色跑两遍。
    """
    for group, subs in pipeline._PARALLEL_GROUPS.items():
        assert group in pipeline._MAIN_STREAM_STAGE1_CHAIN, f"{group} 没接进阶段 1 链——它折叠的节点没人跑"
        for sub in subs:
            assert sub not in pipeline._MAIN_STREAM_STAGE1_CHAIN, f"{sub} 既在组合里又独立成节点（会跑两遍）"

    # 本链上的那三个：组合声明的就是这三个节点，且组合排在美术指导之后
    # （它要读美术统筹这一轮的产出）——「真的跑到」由上面那条真图用例另证。
    assert pipeline._PARALLEL_GROUPS["parallel_image_prompts"] == tuple(
        node_name for node_name, *_ in _ASSETS)
    assert pipeline._MAIN_STREAM_STAGE1_CHAIN.index("parallel_image_prompts") > \
        pipeline._MAIN_STREAM_STAGE1_CHAIN.index("art_director"), \
        "资产图提示词跑在美术指导之前——它要读美术统筹这一轮的产出"


# ---------------------------------------------------------------------------
# 7. 产物画布行：选定值写进产物，显示串与请求同取（issue #42 AC1/AC3）
# ---------------------------------------------------------------------------

def test_products_show_the_user_selected_canvas(tmp_path, monkeypatch):
    """产物的画布行展示**用户选定**画布，显示串取 ``canvas_display``（与请求同源）。

    「推荐尺寸」措辞随本票退役（CONTEXT.md 画布词条的 Avoid 词：那是系统钦定时代
    的渲染层措辞）：改动前两处排版各写一份——请求块画「640 × 1280（竖幅）」、
    产物写「推荐尺寸：640 × 1280」——正是 AC3 点名的两个来源。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)

    variants = image_prompt_variants(
        state, {"zimage": (700, 1300), "qwen": (700, 1300), "moss": (700, 1300)})
    assert variants, "资产产物是空的"
    for v in variants:
        assert (v.width, v.height) == (700, 1300), f"{v.name} 的产物尺寸不是选定值"

    rendered = render_asset_rows(list(variants), variants[0].kind)
    assert "画布：`7:13 · 700 × 1300（近竖）`" in rendered, "产物没有画布行（或显示串不是单一来源那份）"
    assert "推荐尺寸" not in rendered, "「推荐尺寸」措辞还活着——系统钦定时代的旧标签"


def test_asset_product_no_longer_renders_operator_notes():
    """资产产物不再渲染「操作说明」小节（旧会话条目带 instructions 也不渲染）。

    同帧产物：那本是双模型时代的「粘到哪个节点」搬运说明，现在抬头已经印了节点号；
    模型还会把正文抄进去（2026-10-23 实测），于是产物里出现整段提示词的复制品。
    """
    state = {
        "character_image_prompts": [
            {"name": "红裙女孩", "positive_prompt": "红裙女孩站在秋日庭院石阶前",
             "negative_prompt": "", "instructions": ["红裙女孩站在秋日庭院石阶前"]},
        ],
    }
    variants = image_prompt_variants(state)

    text = render_asset_rows(list(variants), "character")

    assert "操作说明" not in text, "资产产物还在输出「操作说明」小节"
    assert text.count("红裙女孩站在秋日庭院石阶前") == 1, \
        "正文被 instructions 重复渲染了一次"


def test_asset_role_prompt_no_longer_asks_for_operator_notes():
    """资产角色提示词同样不再要求 instructions（生产端与渲染端一起收口）。"""
    from minimax_h3_prompt.agents import load_role_prompt

    prompt = load_role_prompt("image_prompt_engineer")

    assert '"instructions"' not in prompt, "image_prompt_engineer.md 还在要求 instructions 字段"


def test_master_count_and_dedup_priority_are_not_in_conflict():
    """张数照清单、板内视图才去冗余；配角设计与出词两端都是 1–2（#155）。

    两句以前互相矛盾：「不得增删母版」与「去冗余删掉」并列时，模型读到哪句都算遵守。
    优先级必须写成一条：删的是**板内视图**，不是清单里的整张板。
    """
    from minimax_h3_prompt.agents import load_role_prompt

    designer = load_role_prompt("character_designer")
    assert "配角" in designer and ("1–2" in designer or "1-2" in designer), \
        "设计端配角张数没写成 1–2"

    engine = load_role_prompt("image_prompt_engineer")
    assert ("板数照设计端的母版清单" in engine
            or "张数照设计端的母版清单" in engine
            or "张数照清单" in engine), "出词端没把母版清单当张数来源"
    assert "去冗余" in engine, "出词端没写去冗余"
    assert "板内视图" in engine and "整张板" in engine, \
        "没写清「去冗余只删板内视图、不删整张板」"


def test_character_board_is_one_comprehensive_sheet():
    """人物默认一张综合板：3 全身 + 3 脸 + 3 表情，删掉细节矩阵类内容（#151）。

    设计端与写词端必须说同一件事：设计端定张数（一张综合板），写词端按它出词。
    三张母版（身份／表情／服装）只作记忆里的备份，不在这里出现。
    """
    from minimax_h3_prompt.agents import load_role_prompt

    designer = load_role_prompt("character_designer")
    engine = load_role_prompt("image_prompt_engineer")

    for text, side in ((designer, "设计端"), (engine, "写词端")):
        assert "综合板" in text, f"{side}没写综合板"
        assert "3 全身" in text and "3 脸" in text and "3 表情" in text, \
            f"{side}的综合板没写满三类视图"
        assert "板数照清单" in text, f"{side}没写「板数照清单」"
        assert "板内视图" in text and "去冗余" in text, f"{side}没写板内去冗余"

    assert "配角" in engine and ("1–2" in engine or "1-2" in engine), "写词端配角不是 1–2"
    # 删掉的元素必须点名：不写「不画什么」，模型会按旧习惯把它们塞回综合板。
    for removed in ("色卡", "固定要点", "细节矩阵", "皮肤", "发丝", "手部"):
        assert removed in engine, f"综合板没写明删掉 {removed}"
    # 旧的三张母版方案不得残留在提示词里（备份只在记忆）。
    assert "转身板" not in engine and "大脸板" not in engine
    assert "身份、表情、服装各一张" not in designer


def test_three_master_backup_is_not_referenced_by_code():
    """三张母版备份只留在用户记忆里，代码与提示词都不接入（#151 AC4）。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src"
    hits: list[str] = []
    for path in root.rglob("*"):
        if path.suffix not in {".py", ".md", ".json"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "character-board-three-master" in text or "三张母版" in text:
            hits.append(str(path.relative_to(root)))
    assert hits == [], f"三张母版备份被接进代码/提示词：{hits}"


# ---------------------------------------------------------------------------
# 8. 锁死清单：进条目、进产物、进请求（issue #53 AC1）
# ---------------------------------------------------------------------------

def test_asset_prompt_product_lists_the_locked_features(tmp_path, monkeypatch):
    """AC1：生图提示词产物含**显式锁死清单段**。

    清单是读图校对判偏差的唯一判据（issue #53），所以它必须出现在**产物**里——产物
    既是用户拿去生图的那份，也是校对对照的那份。只活在 state 里的清单，用户看不到，
    也就无从判断「系统凭什么说这条是偏差」。
    """
    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    girl = next(v for v in image_prompt_variants(state) if v.name == "红裙女孩")
    assert girl.locked_features == ("红裙女孩",), "条目没带上锁死清单"

    text = render_asset_rows([girl], "character")
    assert "锁死清单" in text, "产物没有锁死清单段"
    for entry in girl.locked_features:
        assert entry in text, f"锁死清单条目 {entry!r} 没进产物"


def test_node_refuses_a_reply_without_a_locked_list(monkeypatch):
    """条目缺锁死清单 → 节点**响**（不是静默给空清单）。

    清单缺席＝对照器不收窄（旧口径）＝「8 张图 39 条偏差逐条三选」那场人裁灾难原样
    回来，而且没人看得出为什么。变异检验：删掉节点里那段校验，这条必须红。
    """
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: json.dumps(
        [{"name": "甲", "positive_prompt": "甲的提示词"}]))
    with pytest.raises(ValueError, match="锁死清单"):
        # 节点只在多参路线出词（issue #78）：路线守卫的用例另有一条，这里直接走 ref。
        nodes._make_image_prompt_node(
            _image_agents(), "人物", "character_design",
            "character_image_prompts")({"brief": _ref_brief(), "character_design": "设计正文"})


def test_node_refuses_a_locked_entry_that_is_not_verbatim_in_the_prompt(monkeypatch):
    """条目必须是提示词正文的**原文片段**（节点侧钉住的不变式）。

    条目不是正文原文，读图逐字摘录的那句就落不到条目上——对照器的命中判据恒不命中、
    偏差清单悄悄清空（静默失败）。这里把不变式摆在最靠前的一道闸门上，坏数据不进 state。
    """
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: json.dumps(
        [{"name": "甲", "positive_prompt": "甲的提示词", "locked_features": ["发色：银白"]}]))
    with pytest.raises(ValueError, match="原文"):
        nodes._make_image_prompt_node(
            _image_agents(), "人物", "character_design",
            "character_image_prompts")({"brief": _ref_brief(), "character_design": "设计正文"})


def _run_image_node(monkeypatch, replies: list[str]):
    """按调用顺序返回假回复，跑一次人物生图提示词节点。

    返回 ``(run, calls)``：``run()`` 触发节点执行（可能抛错），``calls`` 收集全部出站
    请求。按顺序取回复是为了区分「主请求」与「修复请求」——修复重试的题眼就是**第二次**
    调用收到了什么、以及它到底有没有发生。
    """
    calls: list[str] = []

    def fake_run_agent(agent, message):
        calls.append(message)
        return replies[min(len(calls) - 1, len(replies) - 1)]

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    node = nodes._make_image_prompt_node(
        _image_agents(), "人物", "character_design",
        "character_image_prompts")

    def run():
        return node({"brief": _ref_brief(), "character_design": "设计正文"})

    return run, calls


def test_node_repairs_a_paraphrased_locked_entry_once(monkeypatch):
    """条目是转述时先修复一次，而不是一次违约就让整条阶段 1 停住。

    场景／道具的身份特征在设计资料里就是抽象描述，模型很容易从资料概括出条目而不是
    从自己刚写的正文里摘。修复请求的价值在两点：把**正文**交回去（模型才有东西可逐字
    摘），且只收 name → locked_features 的补丁（正文冻结，产物不会被顺手改写）。
    """
    positive = "甲站在庭院里，穿红裙，银白长发垂到腰际"
    bad = json.dumps([{"name": "甲", "positive_prompt": positive,
                       "locked_features": ["红裙女孩"]}])
    patch = json.dumps([{"name": "甲", "locked_features": ["银白长发"]}])

    run, calls = _run_image_node(monkeypatch, [bad, patch])
    entry = run()["character_image_prompts"][0]

    assert entry["locked_features"] == ["银白长发"], "修复后的清单没生效"
    assert entry["positive_prompt"] == positive, "修复把正文改掉了（正文必须冻结）"
    assert len(calls) == 2, "违约应当恰好修一次"
    assert positive in calls[1], "修复请求没带正文，模型无从逐字摘"


def test_node_refuses_when_the_repair_still_paraphrases(monkeypatch):
    """修复一次后仍是转述 → 停，且错误里写明「已修复尝试」。

    「宁可停，不要静默回落到不收窄」是 issue #53 的裁定；本次只把「一次违约即停」
    放宽成「一次违约可修，修不好仍停」。缺少这条用例，重试很容易被改成无限重试。
    """
    bad = json.dumps([{"name": "甲", "positive_prompt": "甲的提示词：红裙",
                       "locked_features": ["红裙女孩"]}])

    run, calls = _run_image_node(monkeypatch, [bad])
    with pytest.raises(ValueError, match="修复 1 次后仍不合规"):
        run()
    assert len(calls) == 2, "修复只许一次"


def test_node_does_not_repair_a_structurally_broken_reply(monkeypatch):
    """结构性坏法不进修复：补丁格式是 name → 清单，结构坏了补丁无处落。

    若这里退化成「也修一次」，模型整体跑偏时等于白多付一次调用，而且错误会被包上
    「修复后仍不合规」的外壳，把真正的病因（顶层格式）埋到第二层。
    """
    run, calls = _run_image_node(monkeypatch, [json.dumps({"name": "甲"})])
    with pytest.raises(ValueError, match="顶层必须是数组"):
        run()
    assert len(calls) == 1, "结构性错误不该触发修复调用"


def test_node_refuses_an_empty_locked_list_even_after_repair(monkeypatch):
    """空清单（issue #53 三道闸之一）此前没有任何用例钉住。

    空表＝不收窄＝「8 张图 39 条偏差逐条三选」那场人裁灾难原样回来；它也是清单层
    违约，所以走同一条修复路径，修不好仍要停。
    """
    empty = json.dumps([{"name": "甲", "positive_prompt": "甲的提示词", "locked_features": []}])

    run, calls = _run_image_node(monkeypatch, [empty])
    with pytest.raises(ValueError, match="空表"):
        run()
    assert len(calls) == 2, "空表也应当先走一次修复"


def test_entry_width_height_cannot_beat_the_selected_canvas(tmp_path, monkeypatch):
    """资产条目里混进的 width/height（四键契约外残留）压不过选定画布（issue #42 复审）。"""
    state, _, _ = _run_stage1(tmp_path, monkeypatch)
    for entry in state["character_image_prompts"]:
        entry["width"] = 111
        entry["height"] = 222

    variants = image_prompt_variants(
        state, {"zimage": (700, 1300), "qwen": (700, 1300), "moss": (700, 1300)})
    assert all((v.width, v.height) == (700, 1300) for v in variants), \
        "条目残留的尺寸赢了用户选定"
