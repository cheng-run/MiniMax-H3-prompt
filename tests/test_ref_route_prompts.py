"""多参（ref2va）路线贯通测试（issue #41，#410 翻面订正）：整片组装出口已删，编号登记住阶段 1。

接缝（spec #39 Testing Decisions 的既有缝，扩 mode=\"ref\"）：

1. **登记接缝**：打桩 LLM 跑阶段 1 → N 资产提示词 + 编号登记（语义名 + `<Picture N>` + 生图提示词），
   请求里带**编号登记**（语义名 + `<Picture N>` + 生图提示词）与指称纪律；
2. **校验层**：N 张 `<Picture N>` 覆盖式校验（``validate_ref``）对登记逐张判
   ``PICTURE_UNUSED``——缺一张就报得出；整片质检修复轮随 #410 出口一并删除
   （ADR 0045 决定 4），不再钉「触发修复轮」这条已删行为。

登记编号按**剧本出场顺序**（编号即叙事顺序）；画面描述以**生图提示词**为描述主体
（素材画面事实规则）。全部 LLM 调用打桩（历史教训：暗读真 key 的用例只在本机能过）。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.asset_manifest import MANIFEST_FENCE
from minimax_h3_prompt.brief_parser import Brief, RefItem
from minimax_h3_prompt.generation import REF_WORKFLOW_NAME, ref_asset_registry
from minimax_h3_prompt.graph import nodes, pipeline
from minimax_h3_prompt.tools.h3_validator import REF_SECTIONS, validate_ref
from minimax_h3_prompt.tools.ref_metadata import to_tuple


def errors_of(issues):
    return [i.code for i in issues if i.severity == "error"]

TOPIC = "红裙女孩走进秋日庭院，把青铜钥匙交给蓝衫少年。"

# 资产按「与出场顺序相反」的枚举次序交出：编号若按枚举顺序分配，断言就会红。
_ASSETS = (
    ("image_prompt_character", "人物", "character_image_prompts",
     (("蓝衫少年", "人物·蓝衫少年专属生图提示词"), ("红裙女孩", "人物·红裙女孩专属生图提示词"))),
    ("image_prompt_prop", "道具", "prop_image_prompts",
     (("青铜钥匙", "道具·青铜钥匙专属生图提示词"),)),
    ("image_prompt_scene", "场景", "scene_image_prompts",
     (("秋日庭院", "场景·秋日庭院专属生图提示词"),)),
)

# 剧本出场顺序：红裙女孩 → 秋日庭院 → 青铜钥匙 → 蓝衫少年
EXPECTED_NUMBERING = [
    (1, "红裙女孩"), (2, "秋日庭院"), (3, "青铜钥匙"), (4, "蓝衫少年"),
]

_DEFS_HEAD = "请给出 subject_definitions 与 retention_analysis 素材"

# 六段式正样本（校验器夹具新面，#410 翻面订正）：整片组装出口已删后这份底本
# 不再是某次模型回复，而是喂给 ``validate_ref`` 的固定文本——钉「登记四张全绿」
# 与「缺一张报 PICTURE_UNUSED」两条判据面，语义名主指称、<Picture N> 格式兜底。
def _six_section_prompt(include: tuple[int, ...] = (1, 2, 3, 4)) -> str:
    pics = set(include)
    definitions = {
        1: "<Subject 1> is 红裙女孩 (the girl in <Picture 1>), with long dark hair and a red dress.",
        2: "<Subject 2> is 秋日庭院 (the garden in <Picture 2>), with maple paths and stone lanterns.",
        3: "<Subject 3> is 青铜钥匙 (the key in <Picture 3>), with an old green patina.",
        4: "<Subject 4> is 蓝衫少年 (the boy in <Picture 4>), in a blue shirt.",
    }
    subjects = {1: "<Subject 1>", 2: "<Subject 2>", 3: "<Subject 3>", 4: "<Subject 4>"}
    defs = "\n".join(definitions[n] for n in sorted(pics))
    rets = "\n".join(
        f"{subjects[n]} (appears in [Shot 1]): fully_preserved - the reference look is retained."
        for n in sorted(pics)
    )
    named = {1: "红裙女孩 (the girl in the red dress)", 2: "秋日庭院 (the autumn garden)",
             3: "青铜钥匙 (the bronze key)", 4: "蓝衫少年 (the boy in the blue shirt)"}
    beat = f"[Shot 1] A medium shot frames {named[2]}. {named[1]} walks in and hands {named[3]} to {named[4]}."
    return (
        f"subject_definitions:\n{defs}\n\n"
        f"summary:\n[reference generation] The target video shows 红裙女孩 handing 青铜钥匙 to 蓝衫少年 in 秋日庭院.\n\n"
        f"retention_analysis:\n{rets}\n\n"
        f"detailed_description:\n"
        f"The target video is in a cinematic autumn style with warm soft lighting.\n"
        f"{beat}\n\n"
        f"overall_soundscape:\nSoft outdoor ambience with light footsteps continues throughout the scene.\n\n"
        f"non_diegetic_music:\nN/A"
    )


def _manifest_block(names) -> str:
    """设计端回复合约：末尾附 ```asset-manifest``` 清单块（issue #173 / spec #166 D）。

    出词节点只按这份清单产出并校验名字集合；夹具不给块，设计节点会重问一次后报错。
    """
    return "\n```" + MANIFEST_FENCE + "\n" + json.dumps(
        {"assets": list(names)}, ensure_ascii=False) + "\n```\n"


def _assets_json(assets) -> str:
    # locked_features（issue #53）取语义名——它逐字在提示词正文里（夹具正文都以语义名起头），
    # 节点侧「条目必须是正文原文片段」的不变式因此成立。
    return json.dumps([
        {"name": name, "positive_prompt": prompt,
         "locked_features": [name]}
        for name, prompt in assets
    ])


def _config():
    return SimpleNamespace(roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=2)


def _brief() -> Brief:
    return Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC)


def _run_stage1(tmp_path, monkeypatch, *, brief: Brief | None = None):
    """打桩跑阶段 1（#410 后整片阶段 2 已删，见文件头订正），返回 (state, 全部出站请求)。

    编号登记的两个现行面都从这条真链上长出来：``reference_consistency`` 节点的
    请求（``_DEFS_HEAD`` 起头）与 ``ref_asset_registry`` 对产出 state 的现算。
    用户显式登记（brief.refs）走同一条链——阶段 1 入口先把 ``brief.refs`` 封进
    ``ref_meta``，登记派生只认它、不按剧本出场顺序重排（缺口 4 的现行形态）。
    """
    brief = brief or _brief()
    requests: list[str] = []
    replies = {
        "请完成人物形象设计": "人物设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[0][3]]),
        "请完成背景设计": "背景设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[2][3]]),
        "请完成道具设计": "道具设计正文" + _manifest_block(
            [name for name, _prompt in _ASSETS[1][3]]),
        "请统筹并裁决最终美术设计": "美术统筹正文",
    }

    def fake_run_agent(agent, message):
        requests.append(message)
        for _node, kind, _out, assets in _ASSETS:
            if "各生成一条可直接复制的生图提示词" in message and f"请为{kind}" in message:
                return _assets_json(assets)
        if message.startswith(_DEFS_HEAD):
            return "subject_definitions 与 retention_analysis 素材草稿"
        if message.startswith("请写出分场剧本"):
            # 剧本要含资产语义名：登记编号按**剧本出场顺序**，剧本是空壳就无从排序。
            return TOPIC
        for head, reply in replies.items():
            if message.startswith(head):
                return reply
        return "上游产物正文"

    monkeypatch.setattr(nodes, "run_agent", fake_run_agent)
    monkeypatch.setattr(
        model_factory, "build_chat_model", lambda: object())
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")

    state, _model, _agents = pipeline.run_stage1(brief, _config())
    return state, requests


# ---------------------------------------------------------------------------
# 1. 请求接线：编号登记（剧本出场顺序）+ 素材画面事实（生图提示词为描述主体）
# ---------------------------------------------------------------------------

def test_stage1_defs_request_carries_numbered_registry(tmp_path, monkeypatch):
    """reference_consistency 的请求带**编号登记**——编号按剧本出场顺序，不按枚举顺序。"""
    _state, requests = _run_stage1(tmp_path, monkeypatch)
    defs_req = next(r for r in requests if r.startswith(_DEFS_HEAD))
    positions = [defs_req.find(f"<Picture {n}>：{name}") for n, name in EXPECTED_NUMBERING]
    assert all(p >= 0 for p in positions), f"请求缺少编号登记：\n{defs_req}"
    assert positions == sorted(positions), "登记条目未按剧本出场顺序排列"


def test_defs_request_carries_image_prompts_as_descriptions(tmp_path, monkeypatch):
    """画面描述以**生图提示词**为描述主体：登记条目带生图提示词正文与素材画面事实纪律。

    原断言扫的是整片组装请求（``prompt_engineer``，#410 已删）——登记渲染的唯一
    现行消费者是 ``reference_consistency`` 节点（``_ref_assets_block``），断言面
    改扫它的请求，纪律词与登记条目两层都钉住。
    """
    _state, requests = _run_stage1(tmp_path, monkeypatch)
    req = next(r for r in requests if r.startswith(_DEFS_HEAD))
    assert "人物·红裙女孩专属生图提示词" in req
    assert "场景·秋日庭院专属生图提示词" in req
    assert "生图提示词" in req
    assert "语义名" in req
    assert "剧本出场顺序" in req
    for n, name in EXPECTED_NUMBERING:
        assert f"<Picture {n}>：{name}" in req


# 身份一致性圆桌的用例随 #409 下线删除：其编号登记职责已由 test_stage1_defs_
# request_carries_numbered_registry（reference_consistency 节点）与组装器请求覆盖，
# 不再为已删节点保留一条「它也带登记」的影子断言。


# ---------------------------------------------------------------------------
# 2. 结构化产物出口：≤15 秒直出一份 ref 六段式，校验全绿
# ---------------------------------------------------------------------------

def test_six_section_prompt_is_green_against_stage1_registry(tmp_path, monkeypatch):
    """六段式底本对阶段 1 现算登记全绿：登记真源与校验器同口径（#410 翻面）。

    原断言走「阶段 2 直出一份六段式、零修复轮」——整片出口与质检精修环随
    #410 一并删除（ADR 0045 决定 4）后该行为不存在；底本改喂校验器直测，
    登记仍取阶段 1 真链现算的 ``ref_asset_registry``，两边任一边漂移本条即红。
    """
    state, _requests = _run_stage1(tmp_path, monkeypatch)
    registry = ref_asset_registry(state, _brief())
    assert [(r.picture, r.name) for r in registry] == EXPECTED_NUMBERING
    prompt = _six_section_prompt()
    for header in REF_SECTIONS:
        assert f"{header}:" in prompt
    issues = validate_ref(prompt, duration=5.0, ref_meta=to_tuple(registry))
    assert errors_of(issues) == [], [i.code for i in issues]


def test_missing_registry_picture_is_flagged_unused(tmp_path, monkeypatch):
    """缺一张登记图 → ``validate_ref`` 按 N 张登记报 PICTURE_UNUSED（#410 翻面）。

    原断言是「触发质检修复轮」——修复轮随整片出口删除，不复存在。这条现行面：
    登记 4 张而底本只定义 3 张时，校验器点名 ``<Picture 4>`` 未被引用；
    ref_meta 接空或判据被删时本条当场红，与原「接线断了就抓不住」同一守卫目的。
    """
    state, _requests = _run_stage1(tmp_path, monkeypatch)
    registry = ref_asset_registry(state, _brief())
    issues = validate_ref(
        _six_section_prompt(include=(1, 2, 3)), duration=5.0,
        ref_meta=to_tuple(registry))
    assert "PICTURE_UNUSED" in errors_of(issues)
    message = next(i.message for i in issues if i.code == "PICTURE_UNUSED")
    assert "<Picture 4>" in message


# ---------------------------------------------------------------------------
# 3. 登记名统一（AC6）：一个名字、「工作流 63」旧称清零
# ---------------------------------------------------------------------------

# 原先这里还有两条 ``ui/menu.py`` 的用例（菜单文案取登记名）。该模块在产线上不可达
# （``main()`` 只走向导或 ``_run_cli``，见记忆 ui-menu-unreachable-in-production），
# 2026-11-02 随死代码清理整文件删除；它守的「调用时取登记名」仍由
# ``workflow_config`` 的用例覆盖。


def test_legacy_workflow_63_name_is_gone_from_user_facing_files():
    """用户可见面（菜单/向导/README/brief 模板与示例）不再出现「工作流 63」，且登记名统一。"""
    root = Path(__file__).resolve().parents[1]
    user_facing = (
        "README.md",
        "examples/brief_template.md",
        "examples/brief_ref.md",
        "src/minimax_h3_prompt/ui/wizard.py",
    )
    for rel in user_facing:
        text = (root / rel).read_text(encoding="utf-8")
        assert "工作流 63" not in text and "工作流63" not in text, f"{rel} 还留着旧称「工作流 63」"
    # 文档钉登记名字面量；代码侧由 REF_WORKFLOW_NAME 常量单一来源（菜单渲染另有测试）。
    for rel in ("README.md", "examples/brief_template.md", "examples/brief_ref.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert REF_WORKFLOW_NAME in text, f"{rel} 未引用登记名 {REF_WORKFLOW_NAME}"


# ---------------------------------------------------------------------------
# 4. 复审修复的钉子（issue #41 复审 F2/F3、补扫与完整性批判的缺口）
# ---------------------------------------------------------------------------

def test_in_graph_tool_closure_carries_registry_ref_meta():
    """图内 agent 工具闭包吃 N 登记（复审 F2 的现行形态，#410 翻面）。

    原断言走「阶段 2 图内装配 + QA 轮装配各拿一份登记」——整片两段装配随
    #410 出口删除不复存在。现行真源只剩 ``agents._make_tools`` 一处：refs 进
    闭包后 ``list_reference_assets`` 渲染的清单与 ``validate_h3_prompt`` 的
    N 张覆盖判定都认它。断言面改直调该工厂的两支工具：清单逐条在、缺图
    报 ``PICTURE_UNUSED``——闭包接空时两条立红。
    """
    from minimax_h3_prompt.agents import _make_tools

    refs = [
        RefItem(picture=1, name="红裙女孩", description="人物·红裙女孩专属生图提示词"),
        RefItem(picture=2, name="秋日庭院", description="场景·秋日庭院专属生图提示词"),
        RefItem(picture=3, name="青铜钥匙", description="道具·青铜钥匙专属生图提示词"),
        RefItem(picture=4, name="蓝衫少年", description="人物·蓝衫少年专属生图提示词"),
    ]
    tools = {tool.name: tool for tool in _make_tools(refs, "ref", 5.0, "T2VA", "qa")}
    assert "list_reference_assets" in tools and "validate_h3_prompt" in tools

    listing = tools["list_reference_assets"].func()
    for n, name in EXPECTED_NUMBERING:
        assert f"<Picture {n}>：{name}" in listing

    reported = tools["validate_h3_prompt"].func(
        _six_section_prompt(include=(1, 2, 3)))
    assert "PICTURE_UNUSED" in reported


def test_user_registry_is_not_rewritten_by_occurrence_order(tmp_path, monkeypatch):
    """用户显式登记的编号/描述不被剧本出场顺序派生改写（缺口 4 的现行形态）。

    原断言读阶段 2 终态的 ``ref_meta``——整片终态随 #410 删除。现行面：
    ``ref_asset_registry`` 对带 ``brief.refs`` 的 brief 直接回用户登记（编号与
    描述原样，不按剧本出场序重排），且在阶段 1 真链上同样成立。
    """
    user_refs = [
        RefItem(picture=4, name="用户四号", description="用户写的四"),
        RefItem(picture=1, name="用户一号", description="用户写的一"),
        RefItem(picture=2, name="用户二号", description="用户写的二"),
        RefItem(picture=3, name="用户三号", description="用户写的三"),
    ]
    brief = Brief(mode="ref", variant="T2VA", duration=5.0, style="写实", plot=TOPIC,
                  refs=user_refs)
    state, _requests = _run_stage1(tmp_path, monkeypatch, brief=brief)
    expected = [
        (1, "用户一号", "用户写的一"), (2, "用户二号", "用户写的二"),
        (3, "用户三号", "用户写的三"), (4, "用户四号", "用户写的四"),
    ]
    assert [(r.picture, r.name, r.description)
            for r in ref_asset_registry(state, brief)] == expected
    # 阶段 1 入口把 brief.refs 原样（用户交出序）封进 state 的 ref_meta——
    # 派生登记排序是 registry 的事，入口封存不偷排序。
    assert [tuple(row) for row in state["ref_meta"]] == [
        (4, "用户四号", "用户写的四"), (1, "用户一号", "用户写的一"),
        (2, "用户二号", "用户写的二"), (3, "用户三号", "用户写的三"),
    ]


def test_stage2_checkpoint_surface_is_gone_since_410():
    """阶段 2 断点续跑面已随整片出口删除（#410）、存根与断点模块于 #436 删净。

    断点模块 ``stage2_checkpoint`` 已无任何活消费者（产线零调用、删除前仅
    两份自证用例在引用它），整片出口 ``run_stage2`` 亦已删净。将来若有人把
    整片续跑接回来，这条会先红，逼着先改 ADR 再动本条，而不是悄悄多回一条
    影子管线。
    """
    import importlib

    import pytest as _pytest

    assert not hasattr(pipeline, "run_stage2"), "run_stage2 存根复活（#436 已删净）"
    with _pytest.raises(ImportError, match="stage2_checkpoint"):
        importlib.import_module("minimax_h3_prompt.stage2_checkpoint")


def _main_module():
    """取 main.py 的真模块对象——包 __init__ 里有个同名 hello-world 函数会遮蔽子模块。"""
    import importlib

    return importlib.import_module("minimax_h3_prompt.main")


def test_cli_brief_path_honors_declared_ref_mode(tmp_path, monkeypatch, capsys):
    """--brief 快路径不再强制 base（复审 F3）：brief 声明 ref 就以 mode=ref 进管线，
    不套 FL2VA 帧变体默认；>15 秒落逐段提示词＋拼接顺序卡（issue #46，与向导同口径）。"""
    from minimax_h3_prompt import config as config_module
    from minimax_h3_prompt import model_factory

    main_module = _main_module()

    brief_file = tmp_path / "brief.md"
    brief_file.write_text("输入: 多参\n时长: 20\n## 剧情\n红裙女孩走进秋日庭院。", encoding="utf-8")
    captured: dict = {}

    def fake_run_pipeline(brief, cfg):
        captured["brief"] = brief
        return "final"

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: object())
    monkeypatch.setattr(config_module, "config",
                        SimpleNamespace(output_path=tmp_path / "out.md"))
    assert main_module.main(["--brief", str(brief_file)]) == 0
    assert captured["brief"].mode == "ref"
    assert captured["brief"].variant == "T2VA"
    out = capsys.readouterr().out
    assert "#46" not in out  # 占位提示已退役
    assert list((tmp_path / "segments").glob("segment-*.md")), "段提示词必须落盘"
    assert (tmp_path / "segments" / "order-card.md").is_file(), "拼接顺序卡必须落盘"


def test_cli_brief_path_frame_route_unchanged(tmp_path, monkeypatch):
    """--brief 的首尾帧路线行为不变：仍强制 base 且缺省 FL2VA（AC1 后半句）。"""
    from minimax_h3_prompt import config as config_module

    main_module = _main_module()

    brief_file = tmp_path / "brief.md"
    brief_file.write_text("输入: 首尾帧\n时长: 5\n## 剧情\n雨夜公交站。", encoding="utf-8")
    captured: dict = {}

    def fake_run_pipeline(brief, cfg):
        captured["brief"] = brief
        return "final"

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(config_module, "config",
                        SimpleNamespace(output_path=tmp_path / "out.md"))
    assert main_module.main(["--brief", str(brief_file)]) == 0
    assert captured["brief"].mode == "base"
    assert captured["brief"].variant == "FL2VA"


def test_cli_brief_path_declares_ledger_boundary(tmp_path, monkeypatch, capsys):
    """--brief 快路径不建素材台账，但必须**声明**边界（issue #43，绝不静默）：

    该路径只产提示词文本、没有生成目录，台账/正本没有落点——带路径 refs 走它时
    要点名「不建台账」并指路 generate-prompts/向导；没有路径（还没交回）就不噪声。
    """
    from minimax_h3_prompt import config as config_module

    main_module = _main_module()
    monkeypatch.setattr(pipeline, "run_pipeline", lambda brief, cfg: "final")
    monkeypatch.setattr(config_module, "config",
                        SimpleNamespace(output_path=tmp_path / "out.md"))

    brief_file = tmp_path / "brief.md"
    brief_file.write_text(
        "输入: 多参\n时长: 5\n## 剧情\n红裙女孩走进秋日庭院。\n"
        "## 角色与参考图\n- Picture 1: 红裙女孩 — 红裙 (girl.png)\n",
        encoding="utf-8")
    assert main_module.main(["--brief", str(brief_file)]) == 0
    out = capsys.readouterr().out
    assert "不建素材台账" in out and "generate-prompts" in out

    brief_file.write_text(
        "输入: 多参\n时长: 5\n## 剧情\n红裙女孩走进秋日庭院。\n"
        "## 角色与参考图\n- Picture 1: 红裙女孩 — 红裙\n",
        encoding="utf-8")
    assert main_module.main(["--brief", str(brief_file)]) == 0
    assert "不建素材台账" not in capsys.readouterr().out  # 没路径＝尚无台账可建，不噪声


def test_generate_prompts_threads_mode_and_refs(tmp_path, monkeypatch):
    """generate-prompts --brief 同样放行 ref，且 brief.refs 随调用传下去（完整性批判缺口 1）。"""
    from minimax_h3_prompt import config as config_module
    from minimax_h3_prompt import topic_generation

    main_module = _main_module()

    brief_file = tmp_path / "brief.md"
    brief_file.write_text(
        "输入: 多参\n时长: 5\n## 剧情\n红裙女孩走进秋日庭院。\n"
        "## 角色与参考图\n- Picture 1: 红裙女孩 — 红裙、黑发\n",
        encoding="utf-8")
    captured: dict = {}

    def fake_create(topic, cfg, **kwargs):
        captured.update(kwargs)
        return object(), tmp_path

    monkeypatch.setattr(topic_generation, "create_video_from_topic", fake_create)
    monkeypatch.setattr(main_module, "_print_generation_result", lambda *a, **k: None)
    monkeypatch.setattr(config_module, "config", SimpleNamespace(output_path=tmp_path / "out.md"))
    assert main_module.main(["generate-prompts", "--brief", str(brief_file)]) == 0
    assert captured["mode"] == "ref"
    assert [(r.picture, r.name) for r in captured["refs"]] == [(1, "红裙女孩")]
