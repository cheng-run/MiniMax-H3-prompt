"""LangGraph 节点工厂：把角色 agent 包装成节点，构造各节点所需的用户消息。"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from typing import Any, Callable, cast

from .. import image_config, image_routing
from ..agents import image_prompt_agent_key, run_agent
from ..asset_manifest import (
    MANIFEST_FENCE,
    ManifestProblem,
    ManifestSplit,
    name_set_mismatch,
    split_manifest_reply,
)
from ..brief_parser import Brief
# 路线事实唯一住户（#455/#456）：阶段 1 节点按描述符字段取判断，不再手写裸 mode 比较（#458）。
from ..route_capabilities import route_capabilities
from ..route_query import (
    DIRECTOR_STAGE2_FLOW,
    FRAME_VARIANT_I2VA,
    REF_ASSET_SEGMENT_FLOW,
    descriptor_is_director_t2v,
    is_base_descriptor,
)
from ..config import Config
from ..generation import (
    IMAGE_FAMILY_LABELS,
    KIND_LABELS,
    canvas_display,
    composition_hint,
    fl2va_bundle_from_dict,
    image_canvas_size,
    ref_asset_registry,
    strip_foreign_frames,
    variant_frame_names,
)
from ..observability import interactions
from ..tools.image_prompt_discipline import check_image_prompt, check_self_contained
from ..tools.ref_metadata import format_ref_meta
from ..tools.theme_guard import theme_requirements_text
from ..user_revisions import (
    FRAME_BASELINE_KEY,
    FRAME_REVOKED_KEY,
    LAYER_ART,
    LAYER_CHARACTER,
    LAYER_STORY,
    pending_revisions,
    render_revision_block,
    setting_revision_block,
)
from ..kinds import ASSET_KIND_FIELDS, ASSET_MANIFEST_FIELDS
from ..script_objections import render_objections, split_objections_reply
from .state import PipelineState


# 各节点的上下文标签一律写字面量（与既有的「原始剧情」「分镜表」同形，读起来就是请求本身）。
# 其中「起步澄清」这个标签**必须逐字等于** clarification.BLOCK_LABEL（CONTEXT.md 的术语）：
# 它与「用户修订」会在同一个请求里并排出现，两个名字指同一件事就会有后人把它们读成一件事。
# 两者同形由 test_wizard_clarification 的标题一致性用例钉住。
def _ctx(**kw: str) -> str:
    """把带标签的上下文拼成一段。空值跳过。"""
    parts = [f"【{k}】\n{v}" for k, v in kw.items() if v]
    return "\n\n".join(parts)


def _brief_block(brief: Brief) -> str:
    cap = route_capabilities(brief)
    refs = format_ref_meta(brief.refs) if brief.refs else "（无）"
    return _ctx(
        模式=brief.mode,
        # 只有精确 base 路线送占位变体（#459 复审恢复旧 ``mode == "base"``）：
        # 未知/非法模式回落行虽也归 base_complete 流，旧判据并不给变体槽。
        变体=brief.variant if is_base_descriptor(cap) else "",
        时长=f"{brief.duration}s",
        风格=brief.style,
        语言=brief.language,
        剧情=brief.plot,
        起步澄清=brief.clarifications,
        # 导演台路线的生成模式（issue #103）：方言分派与段规划都按它走，请求里不给就等于
        # 所有模式拿到同一份口径。base/ref 的 director_mode 恒为空，_ctx 跳过、请求逐字不变。
        导演台模式=brief.director_mode if cap.post_stage1_flow == DIRECTOR_STAGE2_FLOW else "",
        参考资产=refs if cap.uses_refs else "",
        草稿=brief.draft or "",
    )


def _ref_assets_block(state: PipelineState, brief: Brief) -> str:
    """渲染【参考资产】块：N 张素材的编号登记 + 指称纪律（issue #41）。

    登记由 ``ref_asset_registry`` **现算**（编号按剧本出场顺序）——它依赖资产图提示词，
    而那是链上 ``parallel_image_prompts`` 的产物，构造节点时还不存在；这正是三个消费者
    （reference_consistency／身份圆桌／提示词工程师）都从这里取、不再各自抄一份的原因。

    多参纪律只对**产资产图的路线**说（``route_emits_asset_prompts``：ref 与导演台
    r2v，复审 H6）：帧变体的 refs 是首/尾帧登记，套「素材语义名指称」
    会把两套指称体系搅在一起。判据原先读 ``brief.mode == "ref"``：导演台 r2v 的资产图
    提示词照常产出、素材登记却恒为空串，reference_consistency 与写段拿到的参考资产
    是「（无）」——指称与挂图对不上。多参纪律与角色提示词（prompt_engineer.md）互为
    表里：这里钉**数据侧**（哪些编号、哪些名字、描述取自哪），角色提示词钉写法。
    """
    cap = route_capabilities(brief)
    if cap.emits_asset_prompts:
        refs = ref_asset_registry(state, brief)
        if not refs:
            return ""
        return (
            "编号按剧本出场顺序分配（编号即叙事顺序，不得改号）。"
            "破折号后的描述就是该素材的**生图提示词**（素材画面事实：画面描述以它为描述主体）。"
            "素材指称以**语义名为主**，<Picture N> 官方标签在格式要求处兜底。\n"
            + format_ref_meta(refs)
        )
    # 帧路线的 refs 是首/尾帧登记（base 的 FL2VA/I2VA 等）：判据与改动前逐字相同，
    # 能力描述符对 base 恒不产资产词、对导演台 i2v/fl2v 也为假。
    if cap.uses_refs and brief.refs:
        return format_ref_meta(brief.refs)
    return ""


def _make_producer_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        return {"production_plan": run_agent(agents["producer"], f"请给出制作计划：\n{_brief_block(brief)}")}
    return node


def _make_director_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        msg = f"请给出导演阐述：\n{_ctx(原始剧情=brief.plot, 起步澄清=brief.clarifications, 制作计划=state.get('production_plan', ''))}"
        return {"director_brief": run_agent(agents["director"], msg)}
    return node


def _make_screenwriter_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        # 剧情层的设定级修订只在重跑出现；出现时把**上一版骨架异议清单**一并回灌，
        # 让编剧按异议逐条修订——这就是票面 AC2「可被下游消费」的读者（#401）。
        # 普通运行没有修订，这一块为空、请求一个字都不多（既有用例钉住普通重跑不注入）。
        story_revision = setting_revision_block(state, LAYER_STORY)
        msg = (
            "请写出分场剧本：\n"
            + _ctx(
                原始剧情=brief.plot,
                起步澄清=brief.clarifications,
                # 剧情层的设定级修订（issue #28）：层次不匹配时渲染成空串、被 _ctx 跳过
                设定级修订=story_revision,
                上一版骨架异议=(
                    str(state.get("script_objections") or "") if story_revision else ""),
                导演阐述=state.get("director_brief", ""),
            )
        )
        reply = run_agent(agents["screenwriter"], msg)
        # 异议块单独落字段、从剧本正文里摘掉：块是留痕（AC2），围栏与 JSON 漏进正文
        # 会被下游写段当设定读。块缺失/坏形不报错——留痕不能变成短题面补全的新闸口。
        body, objections = split_objections_reply(reply)
        return {"script": body, "script_objections": render_objections(objections)}
    return node


def _design_context(state: PipelineState, brief: Brief, layer: str) -> str:
    """为三类生图设计师提供同一份剧情约束，避免脱离故事自由发挥。

    ``layer`` 是**本节点负责的那一层**：设定级重跑时只有该层的节点能拿到本轮那条修订
    （``setting_revision_block`` 按层次过滤）。重跑起点是**节点组**——``parallel_designers``
    一次跑三个设计师——不过滤的话一条「汉服改成现代审美」会把背景与道具设计一起改写，
    用户没要求的产物被替换掉。
    """
    cap = route_capabilities(brief)
    refs = format_ref_meta(brief.refs) if brief.refs else "（无）"
    # 固定资产名提示只给「导演台流里产资产词」的路线（实为 r2v）：段提示词族为 ref
    # 且会登记资产词的导演台路线才按语义名取词；非法组合回落时 emits_asset 为假，
    # 与旧「is_director and director_mode == 'r2v'」判据同口径。
    if cap.uses_refs and brief.refs and (
            cap.post_stage1_flow == DIRECTOR_STAGE2_FLOW and cap.emits_asset_prompts):
        # 仅 CLI/brief 文件入口会给 r2v 传入已有 ``brief.refs``（工作台 r2v 与 ref
        # 同口径零素材起跑，阶段 1 不注入 refs，这里恒不触发）。传入时这些语义名是
        # 素材循环按名取词的唯一键，把命名锁死别让模型加后缀（2026-12-17 实跑：
        # 「虚构科技公司CEO」被改成「_综合母版」后 AssetPromptMissing）。
        refs += (
            "\n（以上用户上传参考素材的语义名是固定资产名：资产清单必须原样"
            "使用这些名字（属于本类的直接照抄，不得加后缀或另起别名），否则"
            "素材循环按语义名取不到词。）")
    return _ctx(
        原始剧情=brief.plot,
        起步澄清=brief.clarifications,
        设定级修订=setting_revision_block(state, layer),
        导演阐述=state.get("director_brief", ""),
        分场剧本=state.get("script", ""),
        风格=brief.style,
        参考资产=refs if cap.uses_refs else "",
    )


def _make_design_node(agents: dict, role: str, output_field: str, label: str,
                      layer: str) -> Callable:
    # 设计正文键 → 清单键（从 ``ASSET_KIND_FIELDS`` 的同一张表现推）：只有三类设计有
    # 资产清单，将来加第四类时这里与出词节点一起从常量派生，不会漏一处。
    manifest_field = ASSET_MANIFEST_FIELDS.get(
        _KIND_BY_DESIGN_FIELD.get(output_field, ""))

    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        msg = f"请完成{label}，必须严格契合视频剧情：\n{_design_context(state, brief, layer)}"
        # 只有产资产图的路线才切分清单（spec #166 D）：首尾帧、导演台 t2v 等路线把设计
        # 融合成关键帧，没有「逐张出母版」这回事——在这里要清单就是让模型产出没人读的块，
        # 缺块还会让整条阶段 1 失败。
        if manifest_field is None or not route_capabilities(brief).emits_asset_prompts:
            return {output_field: run_agent(agents[role], msg)}
        msg += _MANIFEST_REQUEST_NOTE
        raw = run_agent(agents[role], msg)
        parsed = split_manifest_reply(raw)
        if parsed.names is None:
            # 偶发的格式抖动多花一次调用即可，不必重跑整段阶段 1。重问要把原请求再带上：
            # 模型没有对话记忆，只说「补个块」它无从知道要补哪份设计的清单。
            raw = run_agent(agents[role], msg + _manifest_retry_note(parsed))
            parsed = split_manifest_reply(raw)
        names = parsed.names
        if names is None:
            raise ValueError(_manifest_failure_text(label, parsed))
        body = parsed.body
        # 不硬校验名字出现在正文里（spec D）：正文是给人读的叙述、清单是机器口径，
        # 两者不一致以块为准；但必须让不一致浮出来，否则「正文写了、清单漏了」无声无息。
        absent = [name for name in names if name not in body]
        if absent:
            print(f"[提示] {label}的资产清单里有名字没出现在设计正文里：{absent}")
        return {output_field: body, manifest_field: names}
    return node


# 设计正文键 → 资产类别。清单键取 ``ASSET_MANIFEST_FIELDS``，不另写一份字符串。
_KIND_BY_DESIGN_FIELD = {
    design_field: kind for kind, (_prompt_field, design_field) in ASSET_KIND_FIELDS.items()
}

# 清单块的要求写进**请求**而不是角色提示词：设计提示词在三条路线共用，写进 .md 就是
# 让首尾帧、导演台 t2v 这些不产资产的路线也照做一个没人读的块——块会留在设计正文里，
# 被下游帧提示词当成设定读。只有产资产图的路线才在请求末尾要这个块。
_MANIFEST_REQUEST_NOTE = (
    "\n\n【资产清单块】在回复最末尾另起一段，附上本类资产的母版清单（机器口径，"
    "下游出词端只认这个块）：\n"
    "```" + MANIFEST_FENCE + "\n"
    '{"assets": ["母版名", ...]}\n'
    "```\n"
    '粒度到「张」：一个人两张板就写两个名字，一张板一个名字；本类没有资产时写 '
    '{"assets": []}。'
)

# 清单块缺失/不可解析时的重问附言。**带上原请求**（见下面注释）；块形状逐字与
# ``asset_manifest.split_manifest_reply`` 的判据一致，改一边要改另一边。
# 重复名另有附言（``_manifest_retry_note``）——这一句是通用款，点名要按原因叠。
_MANIFEST_RETRY_NOTE = (
    "\n\n【补充要求】上一次回复末尾缺少机器可读的 ```" + MANIFEST_FENCE + "``` 块，"
    '或块内不是 {"assets": [...]} 形状。请完整重做上面的设计，并在回复最末尾另起一段附上：\n'
    "```" + MANIFEST_FENCE + "\n"
    '{"assets": ["母版名", ...]}\n'
    "```\n"
    '粒度到「张」：一个人两张板写两个名字；没有本类资产时写 {"assets": []}。'
)

# 不可解析原因的人读说法（issue #178）：重问附言与最终报错共用这一份，别再各写一句会漂移的话。
_MANIFEST_PROBLEM_TEXT = {
    ManifestProblem.BLOCK_MISSING: "回复里找不到清单块",
    ManifestProblem.NOT_JSON: "清单块里不是 JSON",
    ManifestProblem.SHAPE: '清单块不是 {"assets": [名字, ...]} 形状',
    ManifestProblem.EMPTY_NAME: "清单里有空名字",
    ManifestProblem.DUPLICATE_NAME: "清单里有重复的语义名",
}


def _manifest_duplicates_text(duplicates: tuple[str, ...]) -> str:
    """重复名的人读形态：名字本身常含「｜」，只用逗号标不出边界。"""
    return "、".join(f"「{name}」" for name in duplicates)


def _manifest_retry_note(parsed: ManifestSplit) -> str:
    """按失败原因拼重问附言；重复名必须点名（issue #178）。

    只说通用的「块形状不对」，模型多半会把同一份清单原样再写一遍——重问的那次调用
    白花，还得再报错一次给用户。这里只描述**哪里不对**，不重复原请求：调用方会把
    原请求拼在前面（模型没有对话记忆）。
    """
    if parsed.problem is not ManifestProblem.DUPLICATE_NAME:
        return _MANIFEST_RETRY_NOTE
    return _MANIFEST_RETRY_NOTE + (
        "\n另外：这一次清单里这些语义名出现了不止一次："
        + _manifest_duplicates_text(parsed.duplicates)
        + "。清单粒度到「张」，每张板必须是不同的名字，别把同一张写成两行。")


def _manifest_failure_text(label: str, parsed: ManifestSplit) -> str:
    """重问一次仍不可解析时的报错正文；重复名要点出具体名字（issue #178）。

    报错是用户唯一能看到的线索：只说「缺可解析的块」，用户会去查格式，而真正该改的
    可能是那两行同名清单。
    """
    problem = parsed.problem
    reason = _MANIFEST_PROBLEM_TEXT[problem] if problem is not None else "原因不明"
    text = (
        f"{label}的回复缺少可解析的 ```{MANIFEST_FENCE}``` 资产清单块"
        "（已自动重问一次，本次原因：" + reason + "）")
    if parsed.duplicates:
        text += (
            "：清单里这些语义名出现了不止一次："
            + _manifest_duplicates_text(parsed.duplicates)
            + "——清单是「张」的枚举，同一个名字说不出是几张，请给每张板写不同的名字")
    return text + "。出词节点只按这份清单产出，缺了它整类资产无从对号"


# 中文资产类（节点请求里说的话）→ 配置里的键（``image_config.IMAGE_KINDS``）。
# **逆映射自 ``generation.KIND_LABELS``**：那份是「键 → 中文」的唯一定义处，这里再抄一份
# 「人物=character」就是第二份会各自漂移的映射（改键名时漏一处，节点会去取不存在的档）。
_KIND_KEY_BY_LABEL = {label: key for key, label in KIND_LABELS.items()}


def _image_prompt_agent(agents: dict, model_key: str):
    """取该档模型的资产图提示词 agent；缺键就**点名缺哪个模型**，不回落。

    静默回落是这里最坏的失败形态：出的词按另一家的写法写（Z-Image 要中文短句、Qwen 要
    英文长文），产物照样生成、不报错，只是质量掉一档。所以键不在就直接响。
    """
    key = image_prompt_agent_key(model_key)
    if key not in agents:
        raise ValueError(
            f"没有为生图模型 {model_key!r} 装配资产图提示词 agent（缺键 {key!r}）——"
            "装配处应按 image_config.IMAGE_MODEL_KEYS 为每档各建一个")
    return agents[key]


# 两张「类别 → state 键」的视图，都从 ``graph/state.ASSET_KIND_FIELDS`` 的**唯一声明**
# 派生（issue #88 复审：nodes 里再立一张表就是同一契约的第二处口径，改一处漏一处）。
ASSET_DESIGN_FIELDS: dict[str, str] = {
    kind: design_field for kind, (_prompt_field, design_field) in ASSET_KIND_FIELDS.items()
}
# 路由读「上一次的条目」时按它取（人手动改过的模型记在那一条上）。
_IMAGE_PROMPTS_FIELD_BY_KIND: dict[str, str] = {
    kind: prompt_field for kind, (prompt_field, _design_field) in ASSET_KIND_FIELDS.items()
}


def _asset_prompt_request(kind: str, design_field: str, state: Mapping[str, Any], brief: Brief,
                          *, model: str, only: str = "",
                          names: Sequence[str] = ()) -> str:
    """资产图出词请求正文；``only`` 非空时只出**那一张**（issue #88 的单条重出）。

    点名资产用「资产「名字」」这个形式：它是模型手上唯一「只回这一条」的锚（请求里同时
    给了整类的设计正文，不点名就无从知道要回哪一条）。

    请求里的【画布】块**只列本档这一行**（issue #146）：这份出词是按 ``model`` 那一档的
    纪律写的，摆出别的档的画幅会让模型按错画幅安排构图。不再另外点名生图模型——模型由
    agent 的 system prompt（纪律块）决定，请求里再说一遍就成了两处口径（issue #87 的裁定），
    而画布行里的显示名已经说明了这一单是哪一档。
    """
    scope = (
        f"请为{kind}设计中的资产「{only}」生成一条可直接复制的生图提示词。"
        f"设计里有几个{kind}资产都不用管：只输出这 1 条。只输出 JSON 数组。\n"
        if only else
        f"请为{kind}设计中的每个资产各生成一条可直接复制的生图提示词。"
        f"设计里有几个{kind}资产就输出几条。只输出 JSON 数组。\n"
    )
    # 设计端声明的清单是**唯一的张数来源**（spec #166 D）：把名字逐条摆进来，模型才有
    # 东西可照抄。只写「按清单出词」而不给清单，模型只能回去猜设计正文里有几个资产——
    # 那正是「人物设计写『不新增母版』却拿场景建置图充数」的来路。
    if names:
        manifest = (
            f"【资产清单】设计端声明本类母版共 {len(names)} 张，名单如下；"
            "每个名字恰好一条，名字逐字照抄到 name，不得增删或改名：\n"
            + "".join(f"- {name}\n" for name in names)
        )
    elif only:
        # 单条重出同样要带名字锚（2026-12-17 r2v 实跑）：清单名带类别前缀（如
        # 「道具·褪色红绳」），设计正文小节标题却没有前缀；请求只剩点名句时模型按正文
        # 命名回裸名，`names != [only]` 严格相等校验炸穿整条阶段 1，且重试每次同红。
        # 措辞与整类出词共用「逐字照抄」，两处口径不分叉。
        manifest = (
            "【资产清单】本次只出这 1 张；名字逐字照抄到 name，不得增删或改名：\n"
            f"- {only}\n"
        )
    else:
        manifest = ""
    return scope + manifest + _ctx(
        原始剧情=brief.plot,
        起步澄清=brief.clarifications,
        分场剧本=state.get("script", ""),
        对应设计=state.get(design_field, ""),
        美术统筹=state.get("art_design", ""),
        视觉风格=brief.style,
        # 对白语言**不进图像请求**（issue #148）：它说的是人物说什么话，与画面提示词的
        # 语言是两件事。旧请求把 `语言=Chinese` 传给生图模型，模型把它读成「正文用中文」，
        # 把 Qwen／MOSS 的英文纪律整块盖掉（32 条已落盘资产条目 100% 中文的现场）。
        # 正文语言由纪律块决定（Z-Image 中文、Qwen／MOSS 英文），这里不再另立一份。
        # 画布是**本次请求的数据**（不住在系统提示词里）：构图那套词按画幅族分
        # 两套，而用户选定的画布形状各案不同。词表里写着「画布与尺寸一律以请求里的
        # 【画布】块为准」——不带这块，那条指针就没有落点（issue #33 在帧节点踩过
        # 同一个坑）。
        画布=_canvas_block(model, brief.canvases),
    )


def _generate_asset_entries(agent, kind: str, design_field: str, state: Mapping[str, Any], brief: Brief,
                            *, model: str, only: str = "",
                            names: Sequence[str] = ()) -> list[dict]:
    """跑一次资产图出词并归一成条目（多资产与单条重出共用这一条路）。

    ``only`` 非空时要求回复里**恰好是那一张**：模型回了别的名字就响——写进这张条目的
    词会属于另一张资产，而下游按语义名对号，串了也没人看得见（静默失败）。
    ``model`` 是这一单按哪一档出词（决定请求里【画布】块的那一行）。
    ``names`` 是设计端清单（多资产出词才带）：请求里逐条摆出，模型照名字出词。
    """
    raw = run_agent(
        agent, _asset_prompt_request(kind, design_field, state, brief, model=model,
                                     only=only, names=names))
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        # 纯格式转换，但它同样用这份系统提示词——词表里的【画布】指针照样得在场。
        repair = run_agent(
            agent,
            f"把以下内容转换为严格 JSON 数组，不要 markdown：\n"
            f"{_ctx(画布=_canvas_block(model, brief.canvases))}\n{raw}",
        )
        try:
            parsed = json.loads(repair)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{kind} 生图提示词不是有效 JSON") from exc
    # 清单层违约先修一次（issue #64）：条目是转述时下游的偏差判定会静默失效，
    # 但一次违约就停住整条阶段 1 的代价与这个模型的失败模式不匹配。
    violations = _locked_violations(parsed)
    if violations:
        patch = run_agent(
            agent,
            _build_locked_repair_request(kind, violations, _canvas_block(model, brief.canvases)),
        )
        merged = _apply_locked_repair(parsed, kind, patch, violations)
        try:
            entries = _normalize_asset_entries(merged, kind)
        except ValueError as exc:
            # 修复后仍不合规才停：给重跑的人留下「已试过一次修复」与逐条明细，
            # 一眼分清是模型固执还是可修（节点原始报错里没有这层信息）。
            raise ValueError(f"{kind} 锁死清单修复 1 次后仍不合规：{exc}") from exc
    else:
        entries = _normalize_asset_entries(parsed, kind)
    if only:
        names = [str(entry.get("name", "")) for entry in entries]
        if names != [only]:
            raise ValueError(
                f"单条重出返回的不是被点名的资产：期望 ['{only}']，实际 {names}")
    return entries


def _manifest_names(state: Mapping[str, Any], kind_key: str) -> list[str] | None:
    """读该类的设计端资产清单；**整键缺失**＝旧会话，返回 ``None``（不校验、按现状走）。

    空表是有效答案（本类不产母版），与「没有这个键」是两件事：前者是设计端的结论、
    后者是这次运行根本没走设计端的清单契约（旧会话/旧产物）。压成同一支就会让旧会话
    打印「清单为空」，把「没问过」说成「问了、答案是零」。
    """
    names = state.get(ASSET_MANIFEST_FIELDS[kind_key])
    if names is None:
        print("本会话无资产清单，未校验类别")
        return None
    return [str(name) for name in names]


def regenerate_asset_prompt(agents: dict, kind_key: str, name: str, state: Mapping[str, Any], brief: Brief,
                            *, model: str) -> dict:
    """按**指定模型**只重出一条资产图提示词（issue #88）。

    两个调用方：自动路由命中时给那一张换 MOSS 重出，以及素材循环里人手动改模型后的
    重出。走同一个函数的意义是「换模型＝换纪律块」这条#87 的裁量只有一处接线——
    另写一条路径，早晚会有一条漏掉纪律块，出的词按别家的写法写而不报错。

    ``kind_key`` 是英文档名（``character``/``prop``/``scene``）——本文件里中文的
    ``kind``（人物/道具/场景）只用于请求措辞，两者不混用一个名字。

    返回的是**单条条目**（四键），模型归属由调用方写进条目（``image_routing``）。
    """
    if kind_key not in ASSET_KIND_FIELDS:
        raise ValueError(f"未知资产类别：{kind_key!r}（只认 {', '.join(ASSET_KIND_FIELDS)}）")
    # 单条重出只接受清单内的名字（spec #166 D）：清单外的名字是错位，不是待办。
    # 旧会话没有清单时按现状放行——那边没有「清单」可依，硬拦等于让续跑全部失败。
    manifest = _manifest_names(state, kind_key)
    if manifest is not None and name not in manifest:
        raise ValueError(
            f"{KIND_LABELS[kind_key]}资产「{name}」不在设计端资产清单里：{manifest}")
    entries = _generate_asset_entries(
        _image_prompt_agent(agents, model), KIND_LABELS[kind_key],
        ASSET_DESIGN_FIELDS[kind_key], state, brief, model=model, only=name)
    return entries[0]


def _make_image_prompt_node(agents: dict, kind: str, design_field: str, output_field: str) -> Callable:
    """把模型无关设计资料翻译为 N 条生图提示词（每资产一条，issue #40）。

    这是**资产图**那条路（人物／道具／场景参考图，按剧本设计动态枚举 N 个资产），
    与关键帧那条路（``_make_fl2va_frame_prompt_node``）是两件事，但同属生图侧、
    用同一份词表切片。Flux.2 版已全链取消：单资产只出一版。

    出图模型按档取（``config/image.yaml``，issue #87）：人物／道具／场景可各用不同模型，
    对应 agent 的 system prompt 里带的是**该模型**的纪律块。请求正文只说「生图提示词」，
    不点名模型——点名会与另一档的纪律块打架（改配置不改请求就成了两处口径）。

    **issue #88 起按张路由**：先用该档配置的模型出词，再逐条判「文字类关键词命中／
    人手动指定」；与刚用过的模型不同的那几张，用**目标模型的 agent 重出这一条**。
    判定写进条目（``image_routing.ENTRY_KEY``），下游才可能知道「这条词是按哪一档的
    纪律写的」——改写（改词再掷／AI 改词）要按同一档的纪律改它。
    """
    kind_key = _KIND_KEY_BY_LABEL.get(kind)
    if kind_key is None:
        raise ValueError(
            f"未知资产类别：{kind!r}（只认 {', '.join(KIND_LABELS.values())}）")

    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        # 路线守卫（issue #78 / 父 spec #77，issue #103 换判据）：资产图提示词只属于
        # 「会用参考素材」的路线——ref，以及导演台的 r2v。首尾帧把人物、
        # 道具、场景**融合**进一张关键帧，没有「每件资产单独出图」这一步；导演台的
        # t2v/i2v/fl2v 同样没有参考素材。无条件跑就是白付 3 次调用，
        # 锁死清单不合规还会让整条阶段 1 失败。只早退、不改管线拓扑。
        if not route_capabilities(brief).emits_asset_prompts:
            return {}
        names = _manifest_names(state, kind_key)
        if names is not None and not names:
            # 空清单是**设计端的结论**（「本轮不新增人物母版」），不是缺数据：这时
            # 调用模型只会让它按设计正文凑条目——被拒的正是「拿场景建置图充数」。
            print(f"{kind}资产清单为空，本次不产母版")
            return {output_field: []}
        # 模型在**调用时**取：配置是环境事实（换机器换模型只改 yaml），每次出词都现读。
        model_key = image_config.image_model_for(kind_key)
        entries = _generate_asset_entries(
            _image_prompt_agent(agents, model_key), kind, design_field, state, brief,
            model=model_key, names=names or ())
        if names is not None:
            # 清单是权威（spec #166 D）：条目名集合必须与它**集合相等且无重复**。
            # 多、少、换名都当场停——错位的词进了 state 就会被素材循环照名字逐张取用，
            # 而错的是哪一张不会有第二个信号。
            mismatch = name_set_mismatch(
                names, [str(entry.get("name", "")) for entry in entries])
            if mismatch:
                raise ValueError(
                    f"{kind}资产图条目与设计端资产清单不一致：{mismatch}；"
                    f"清单为 {names}")
        entries = _route_asset_entries(
            agents, kind_key, entries, state, brief, default_model=model_key)
        # 纪律检查**排在归一与路由之后**：只有形状合规的条目才谈得上「正文写法」，
        # 也保证每条按**它自己那一档**的判据检查（四类只在 Z-Image 档成立，issue #87）。
        _warn_image_prompt_discipline(entries, kind, model_key)
        return {output_field: entries}
    return node


def _route_asset_entries(agents: dict, kind_key: str, entries: list[dict], state: Mapping[str, Any],
                         brief: Brief, *, default_model: str) -> list[dict]:
    """给每条资产定模型并按需重出（issue #88 / 父 spec #84 D8）。

    判据是「该类的设计正文 ＋ 这一条自己的提示词」；人手动改过的（``source=manual``，
    在条目上，经得住阶段 1 重跑）压过自动规则。重出只针对**模型与刚用过的那个不同**
    的那几张：未命中的照旧用第一次的产物，不白花调用。

    设计正文是**整类共用**的一段文字，故它命中的关键词会让这一类的每一张都切过去
    （提示词里命中的才只切那一张）。这是这条规则的粒度（拿不到「设计里的哪一句属于
    哪一张」），不是缺陷：人可以在素材循环里逐张改回来，而漏判（该切没切）在这个规则
    下不会发生。
    """
    design = str(state.get(ASSET_DESIGN_FIELDS[kind_key], ""))
    # 上一次的条目按类别键**直接取**（不用 .get 兜底）：未知类别在这里就该响——静默
    # 取空表会让人的手动选择在重跑后无声消失，而「按配置默认」看起来一切正常。
    previous = {
        str(entry.get("name", "")): entry
        for entry in (state.get(_IMAGE_PROMPTS_FIELD_BY_KIND[kind_key]) or [])
        if isinstance(entry, dict)
    }
    for index, entry in enumerate(entries):
        name = str(entry.get("name", ""))
        manual = image_routing.manual_model_of(previous[name]) if name in previous else None
        value = image_routing.assignment(
            kind_key,
            texts=(design, str(entry.get("positive_prompt", ""))),
            manual=manual,
        )
        if value["model"] != default_model:
            entry = regenerate_asset_prompt(agents, kind_key, name, state, brief,
                                            model=value["model"])
        image_routing.put_assignment(entry, value)
        entries[index] = entry
        # 只报「不是按配置默认」的那些：每张都打一行会把真正需要复核的判断淹在噪声里。
        if value["source"] != image_routing.SOURCE_CONFIG:
            print(f"[生图模型] {KIND_LABELS[kind_key]}「{name}」{image_routing.described(value)}")
    return entries


def print_image_prompt_warnings(prompt: str, model: str, prefix: str) -> None:
    """打印一条提示词的警告级纪律检查（节点与素材循环**共用这一处循环**）。

    两处各写一遍 ``for warning in check_image_prompt(...)`` 的代价是：将来加一档警告
    文案或改判据时只改到一处，另一条出词路径就静默不再报（本仓「规则在、接线不在」的
    典型形态）。前缀由调用方给——两边面向的位置不同（阶段 1 出词 / 菜单里的重出），
    消息体同源。
    """
    for warning in check_image_prompt(prompt, model=model):
        line = f"{prefix}{warning.message}"
        print(line)
        # 告警要能事后取证（#171）：写进交互日志的具名事件，不只是屏幕一滚而过。
        interactions.notice("image_prompt_discipline", line)


def _warn_image_prompt_discipline(entries: list[dict], kind: str, model: str) -> None:
    """出词后打印警告级纪律检查结果（issue #68 / ADR 0018 / issue #87）。

    **只打印、不改产物、不阻断**：Turbo 的失败模式是「细节没画出来」，不是
    「输出不合规」；做成 error 闸门会被合法写法误伤，把一份本来能出图的提示词停掉。
    警告打在节点里而不是展示口：真实运行都经过节点，且本文件已有同样的先例
    （关键帧节点剥帧的告警）。

    ``model`` 是**回落档**：issue #88 起同一类里可能逐张分属不同模型（命中文字类关键词
    的那张切到 MOSS），每条的判据按它自己记录的那一档跑；没有记录（旧会话）才用 ``model``。
    判据本身的依据（五类里四类只在 Z-Image 档成立）住在 ``check_image_prompt`` 一处。
    """
    for entry in entries:
        print_image_prompt_warnings(
            str(entry.get("positive_prompt", "")),
            image_routing.model_of(entry) or model,
            f"[警告] {kind}「{entry.get('name', '')}」生图提示词：",
        )


def _normalize_asset_entries(parsed: object, kind: str) -> list[dict]:
    """把资产图节点的 JSON 回复归一成四键资产条目列表（issue #40；锁死清单 issue #53）。

    只保留 ``name / positive_prompt / negative_prompt / locked_features``
    四键：多余的键（模型键 ``zimage``/``flux2``、已删的 ``instructions`` 等）不进 state——
    那是被取消的维度，
    放它进来会让下游再长出「按模型分叉」的读法。语义名必填：素材台账／注入卡靠它对号。

    **锁死清单**（issue #53）在这里连两道闸门一起把住：

    - 缺席／空表 → 响。清单是对照器判偏差的**唯一判据**，空表＝不收窄＝「8 张图 39 条
      偏差逐条三选」那场人裁灾难原样回来，而且没人看得出为什么（静默失败）；
    - 条目不是 ``positive_prompt`` 的**原文片段** → 响。读图逐字摘录的那句要落得到条目上，
      条目是转述的话命中判据恒不成立、偏差悄悄清空——同样是静默失败。这条不变式
      由角色提示词要求模型「逐字摘录正文」，这里把它钉成可证的检查。
    """
    if not isinstance(parsed, list):
        raise ValueError(f"{kind} 生图提示词 JSON 顶层必须是数组（每资产一项）")
    entries: list[dict] = []
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ValueError(f"{kind} 生图提示词第 {index + 1} 项不是对象")
        name = str(item.get("name", "")).strip()
        if not name:
            raise ValueError(f"{kind} 生图提示词第 {index + 1} 项缺少资产语义名 name")
        positive = str(item.get("positive_prompt", "")).strip()
        if not positive:
            raise ValueError(f"{kind} 资产「{name}」的 positive_prompt 为空")
        locked = _normalize_locked_features(item.get("locked_features"), name, positive, kind)
        entries.append({
            "name": name,
            "positive_prompt": positive,
            "negative_prompt": str(item.get("negative_prompt", "")),
            # 模型若仍按旧模板回了 instructions，这里直接丢掉（2026-10-24 删除该键）：
            # 产物没有「操作说明」出口，留着只会在 state 里多一份没人读的正文复制品。
            "locked_features": locked,
        })
    return entries


def _locked_problem(raw: object, positive: str) -> str | None:
    """返回锁死清单的违约描述；合规时返回 ``None``（issue #53 的不变式判据）。

    这是**唯一**一份清单判据：节点校验（``_normalize_locked_features``）与一次修复
    重试（``_locked_violations``）都从这里取口径。两处各写一份子串判断的话，改一处
    另一处就静默失效——本仓「同一契约两处口径」已经咬过两次（issue #56／#57）。

    返回值接在「{kind} 资产「{name}」：」之后读，所以每句都以自己的主语起头，不带前缀。
    """
    if raw is None:
        return ("缺 locked_features（锁死清单）——"
                "它是读图校对判偏差的唯一判据，缺席等于把整篇提示词当判据（人裁被淹）")
    if not isinstance(raw, list):
        return f"locked_features 不是数组：{raw!r}"
    locked = [str(x).strip() for x in raw]
    locked = [x for x in locked if x]
    if not locked:
        return "locked_features 是空表——至少要一条身份特征"
    bad = [x for x in locked if x not in positive]
    if bad:
        return (f"锁死清单条目 {bad[0]!r} 不是 positive_prompt 的原文片段"
                "——条目必须逐字摘自正文，否则读图摘录的引文落不到条目上、偏差判不出来")
    return None


def _normalize_locked_features(raw: object, name: str, positive: str, kind: str) -> list[str]:
    """归一一条资产的锁死清单（issue #53）；坏形状与不合不变式的条目都响。

    形状坏（不是数组）与条目坏（空、或不是正文原文片段）分开报错，是为了让重跑的人
    一眼看出是模型没交清单、还是交了一份转述——两者的修法不同（改角色提示词措辞 vs
    让人工看一眼那条到底想锁什么）。两类现在都先走一次补丁式修复（issue #64）；
    修复后仍不合规才到这里抛错。
    """
    problem = _locked_problem(raw, positive)
    if problem is not None:
        raise ValueError(f"{kind} 资产「{name}」：{problem}")
    if not isinstance(raw, list):  # 类型收窄：上面那句已经拦过一次，这里是给人看的兜底
        raise ValueError(f"{kind} 资产「{name}」：locked_features 不是数组")
    return [str(x).strip() for x in raw if str(x).strip()]


def _locked_violations(parsed: object) -> list[dict]:
    """收集**清单层**违约，供节点做一次补丁式修复（issue #64）。

    为什么需要修复而不是一次违约就停：条目转述时下游会**静默**把整条偏差降级成
    「理想描述出入」（``asset_proofread._locked_hit`` 双向子串必不命中），所以闸门
    必须响；但场景／道具的身份特征在设计资料里就是抽象描述，模型从资料概括而不是从
    正文摘的概率不低，一次违约就让整条阶段 1 停住、重跑还要重付已成功的那几路调用，
    代价与触发点不匹配。一次重交的成本是 1 次调用，且本仓已有同形先例（关键帧 bundle
    外层回灌错误重写一次）。

    结构性坏法（顶层不是数组、项不是对象、name／positive_prompt 缺）**不收**：修复
    请求的格式是 ``name → locked_features``，结构坏了补丁无处落，重交只会再撞同一道闸；
    它们仍由 ``_normalize_asset_entries`` 原样报错。
    """
    if not isinstance(parsed, list):
        return []
    violations = []
    for item in parsed:
        if not isinstance(item, dict):
            return []
        name = str(item.get("name", "")).strip()
        positive = str(item.get("positive_prompt", "")).strip()
        if not name or not positive:
            return []
        problem = _locked_problem(item.get("locked_features"), positive)
        if problem is not None:
            violations.append({
                "name": name,
                "positive_prompt": positive,
                "locked_features": item.get("locked_features"),
                "problem": problem,
            })
    return violations


def _build_locked_repair_request(kind: str, violations: list[dict], canvas_block: str) -> str:
    """拼一次补丁式修复请求：只收 ``name → locked_features``，正文冻结。

    为什么把 ``positive_prompt`` 全文交回去：模型要「逐字摘」，手里就得有那篇正文；
    只给条目名的话它只能再转述一次。为什么不许它改正文：图词已经设计定稿，允许改
    正文等于让修复顺手改产物，而且「条目在正文里」可以被改正文满足——唯一变量必须是
    清单，diff 才审得动。
    """
    lines = [
        f"以下{kind}资产的锁死清单不合规。请**只修正 locked_features**：",
        "每一条必须是该资产 positive_prompt 里**原样存在**的连续片段（逐字复制，不改写、"
        "不概括、不加「发色：」这类前缀），每条资产 2–5 条。",
        "不要改动 positive_prompt，也不要输出它或其它字段。",
        "只输出 JSON 数组，每项只含 name 与 locked_features 两个键。",
        canvas_block,
    ]
    for v in violations:
        lines.append(
            f"- name：{v['name']}\n"
            f"  positive_prompt：{v['positive_prompt']}\n"
            f"  不合格的清单：{v['locked_features']!r}\n"
            f"  问题：{v['problem']}")
    return "\n".join(lines)


def _apply_locked_repair(parsed: list, kind: str, raw: str, violations: list[dict]) -> list:
    """把修复补丁按 ``name`` 合并回原条目（正文与其余字段一字不动）。

    补丁缺资产就整次判失败：静默留下某个资产的坏清单，等于让下游的偏差判定继续悄悄
    失效——正是这道闸门要防的那件事。
    """
    try:
        patch = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{kind} 锁死清单的修复结果不是有效 JSON（已修复尝试 1 次）：{raw[:200]!r}") from exc
    if not isinstance(patch, list):
        raise ValueError(f"{kind} 锁死清单的修复结果顶层必须是数组（已修复尝试 1 次）")
    replacements: dict[str, object] = {}
    for item in patch:
        if not isinstance(item, dict) or "locked_features" not in item:
            raise ValueError(
                f"{kind} 锁死清单的修复结果每项只许有 name 与 locked_features（已修复尝试 1 次）：{item!r}")
        name = str(item.get("name", "")).strip()
        if not name:
            raise ValueError(f"{kind} 锁死清单的修复结果有一项缺 name（已修复尝试 1 次）")
        replacements[name] = item.get("locked_features")
    missing = [v["name"] for v in violations if v["name"] not in replacements]
    if missing:
        raise ValueError(f"{kind} 锁死清单的修复结果缺了这些资产：{missing}（已修复尝试 1 次）")
    merged = []
    for item in parsed:
        name = str(item.get("name", "")).strip()
        if name in replacements:
            # 只替换清单键；其余键（尤其 positive_prompt）原样保留——这是补丁式的全部意义。
            item = {**item, "locked_features": replacements[name]}
        merged.append(item)
    return merged


def _canvas_block(model: str, canvases: dict[str, tuple[int, int]] | None = None) -> str:
    """生图侧请求里的【画布】块：**只渲染本次出词模型那一行**（issue #146）。

    模型不知道自己在给哪个画幅写构图，就会按一种画幅的直觉安排主体位置。每行带三样：
    **用户选定的画布**（显示名+尺寸，与渲染层的画布行同取 ``canvas_display``）、
    **画幅形状**与**构图分套指示**（``composition_hint``）——分套绑画幅族不绑模型
    （Q21(c)），族外（横幅、极端比例）的指示明说「不用竖幅/正方任一套」，把
    「横幅画面配竖幅构图词」的说反话堵在请求这一层。

    为什么只列一行（issue #146；#375 加 krea2）：各档的工作流与画布各不相同，一张资产只按它自己的
    档出图；把别的档的画幅也摆出来，模型会挑错那一行安排构图。关键帧路径一直是这样
    做的（``_frame_canvas_line``），现在两条路同一口径。
    """
    width, height = image_canvas_size(model, canvases)
    return (f"- {IMAGE_FAMILY_LABELS[model]}（{model}）："
            f"{canvas_display(width, height)}；{composition_hint(width, height)}")


def _frame_model_line(model: str) -> str:
    """帧请求里「本次按哪一档出词」的一行。

    模型名必须出现在**请求**里：角色提示词的输出格式举例写的是 ``zimage`` 子键，
    而关键帧现在可以按 ``config/image.yaml`` 的 ``frame:`` 换成 Qwen/MOSS——不说，
    模型会照例交 ``zimage``，产物里就出现「按 Qwen 的纪律写的词、挂 Z-Image 的牌子」。
    """
    # ``IMAGE_FAMILY_LABELS`` 模块顶层已导入，函数内再导一次没有延迟效果（#333）。
    return (f"本次关键帧按 {IMAGE_FAMILY_LABELS[model]}（{model}）出图："
            f"JSON 里的模型子键用 `{model}`，不要用别的家族名。")


def _frame_discipline_block(model: str) -> str:
    """本档的生图写词纪律（``prompts/image_prompt_disciplines/<模型>.md`` 现取）。

    为什么放在**请求**里而不是角色系统提示词：``tests/test_base_prompt_bytes.py`` 钉着
    ``frame_prompt_engineer`` 的系统提示词逐字节不变（spec #84 D11），而模型选档是
    **本次请求的数据**（用户在 image.yaml 里改），本来就该随请求下发——与【画布】
    【场景词】同一形态。纪律文件缺失时 ``discipline_text`` 会大声报，不静默少一块。
    """
    # ``IMAGE_FAMILY_LABELS`` 模块顶层已导入（#333）；``discipline_text`` 只在这一处用。
    from ..tools.image_prompt_discipline import discipline_text

    return (f"以下为 {IMAGE_FAMILY_LABELS[model]} 的写词纪律；"
            f"与角色提示词里「正文语言／默认不写负向」等通用条款冲突时，以本节为准。\n\n"
            f"{discipline_text(model)}")


def _frame_canvas_line(model: str, canvases) -> str:
    """帧请求的【画布】块：只渲染**本次出图模型**那一行（与资产图共用 ``_canvas_block``）。

    两张 profile 表在 issue #146 合成了一张，这里就不再各写一份渲染：同一个画布行
    在两个请求里长得不一样，是「同一契约两处口径」的温床。
    """
    return _canvas_block(model, canvases)


def _scene_terms_block(brief: Brief) -> str:
    """渲染【场景词】块：主题要求的地点词组 ＋ 它们该落在哪儿。**恒为非空**。

    这是帧节点的三条请求（主 / 转 JSON / 改写）在讲地点约束时的唯一一处真相，别处只指回它。

    为什么必须明写：校验器（`generation.validate_fl2va_bundle`）做的是**字面子串**判定，
    而请求里从前只有一句「主题地点是硬约束」——模型无从知道要哪几个字面。实测该次运行
    两轮都没交出「室内」，改写重试那句「使其通过主题地点校验」在信息上**不可赢**
    （issue #37，物证见 output/issue37-evidence/）。词表与整片路径同源，不另抄一份。

    为什么落在「锚点或**确实处在该地点的那一帧**」而不是「每个正向提示词」：词表从**整条**
    主题抽取，而一张关键帧只画主题里的一个时刻——主题前半在天宫、后半在高楼室内时，
    硬要天宫那一帧含「室内」就是逼模型写假话。

    为什么无约束时也要有一段：角色提示词无条件写着「主题要求的地点词见输入里的【场景词】
    块」，空串会被 `_ctx` 跳过、指针就悬空了（复审实测 plot＝「深夜便利店一只橘猫…」）。
    同【画布】块——那块也是恒在的。
    """
    text = theme_requirements_text(
        brief.plot, target="scene_anchor 或画面确实在该地点的那一帧")
    if text:
        return text
    return ("主题未命中本仓的地点词表，本片无地点硬约束；仍不得写入主题里没有的地点，"
            "也不得改写成泛化的户外环境。")


def _parse_frame_bundle(raw: str, brief: Brief, frame_model: str, agent) -> dict:
    """把关键帧模型回复解析成合法 bundle dict（主路径与逐镜首帧重出共用一份）。"""
    # 有效变体从路线能力描述符取（issue #103/#458）：导演台的 brief.variant 是
    # T2VA 占位，照读它会按 T2VA 拼「必须保留哪些帧」，i2v/fl2v 的首帧词就被静默丢掉。
    variant = route_capabilities(brief).frame_variant
    # 「必须保留哪些帧」现拼（复审指出）：变体→帧那份知识住在 `variant_frame_names`，
    # 这里再抄一张表就是同一件事的两处真相——本仓「规则在、接线不在」的温床。
    required = "、".join(variant_frame_names(variant))
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        # 这条**不是**纯格式转换：它给出了一个要保留的**内容清单**，所以清单里的东西
        # 一样都不能少——`composition` / `lighting` 是角色提示词明文要求的字段
        # （issue #33），漏在清单外就等于这条路上没人要它们。
        # 【画布】块也必须带：角色提示词现在写着「画幅见输入里的【画布】块」，
        # 那次调用同样用这份系统提示词，不带就成了**悬空指针**。
        repair = run_agent(
            agent,
            f"把以下内容转换为严格 JSON，不要 markdown，必须保留 {required}、scene_anchor、"
            f"continuity_constraints，以及 composition 与 lighting 字段：\n"
            f"{_ctx(画布=_frame_canvas_line(frame_model, brief.canvases), 出图模型=_frame_model_line(frame_model), 场景词=_scene_terms_block(brief))}\n"
            f"原始内容：\n{raw}",
        )
        try:
            parsed = json.loads(repair)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{variant} 关键帧提示词不是有效 JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{variant} 关键帧提示词 JSON 顶层必须是对象")
    # 模型多返回的关键帧在这里**看得见地**剥掉（issue #38）：剥离本身是确定性的
    # （变体是用户的选择，见 `strip_foreign_frames`），但「模型产物被丢掉」这件事
    # 不能静默——本仓的「绝不静默失败」。告警打在这个节点就够：真实运行都经过它。
    # 随后的 `fl2va_bundle_from_dict` 里还会再剥一次，那一次是**不变量**（任何调用方
    # 都绕不过），此处这一剥只为拿到帧名好说话。
    parsed, dropped = strip_foreign_frames(parsed, variant)
    if dropped:
        print(f"[警告] {variant} 变体不含 {'、'.join(dropped)} 帧，"
              f"模型多返回的它已剥离，不会进入产物。")
    bundle = fl2va_bundle_from_dict(parsed, brief)
    # 模型子键与配置不符要看得见（2026-10-30）：角色提示词的 JSON 举例写的是
    # `zimage`，模型可能照例交它——那样产物挂着 Z-Image 的牌子、正文却是按 Qwen
    # 的英文口径写的，用户生成时两边都不对。
    families = {row.model_family for row in (*bundle.first, *bundle.last)}
    if families and frame_model not in families:
        print(f"[警告] 关键帧产物的模型键是 {'/'.join(sorted(families))}，"
              f"与配置的 {frame_model} 不一致：请检查模型是否照抄了提示词里的例子。")
    # 自包含检查（2026-10-30 实跑）：生图模型没有记忆，提示词里的「同一列／同样」
    # 到它手上是空话。警告打在**真实运行都经过**的这个节点，产物照常放行
    # （与 ADR 0018 同口径：警告级，不阻断出词）。
    for frame_name in variant_frame_names(variant):
        for row in getattr(bundle, frame_name):
            # 该档的生图纪律（质量套话等；Z-Image 档另有四类）走同一个打印口。
            print_image_prompt_warnings(
                row.positive_prompt, frame_model,
                f"[警告] {variant} {frame_name} 帧：")
            for warning in check_self_contained(row.positive_prompt):
                print(f"[警告] {variant} {frame_name} 帧：{warning.message}")
    return bundle.to_dict()


def _shot_first_frame_request(
    state: PipelineState, brief: Brief, frame_model: str, *,
    shot_number: int, row: str, prev_row: str, next_row: str,
    card, feedback: str = "",
) -> str:
    """单镜首帧生图词请求（base I2VA）：只写本镜 0.00s 静帧 + 邻镜与全片上下文。

    邻镜行只进这里（不进逐镜写词请求）：首帧词需要知道前后镜头的衔接事实，
    但逐镜写词请求必须保持「看不到他镜」的独立性。
    """
    from ..film_lock import render_readonly_block

    requirement = (
        f"请只生成首帧（first，第 {shot_number} 镜 0.00s 的开场静帧）："
        "只为这一镜写静态生图提示词，只写这一镜开头那一格，"
        "不写整片开场、不写其他镜头、不写后续动作过程。"
        "人物、道具和场景必须融合在同一画面中；"
        "主题要求的地点词以输入里的【场景词】块为准。"
        "必须给出 composition 与 lighting 两个字段"
        "（按画布写构图、按光线的方向/强度/质感写光）。只输出 JSON。"
    )
    # 基线默认是旧整片单份渲染的字符串；终端人机修改循环（逐镜版）会给
    # 「镜号 → 该镜上一版基线块」的字典，按本镜取，避免把别镜提示词喂给本镜模型。
    raw_baseline = state.get(FRAME_BASELINE_KEY)
    if isinstance(raw_baseline, dict):
        baseline = str(raw_baseline.get(shot_number)
                       or raw_baseline.get(str(shot_number)) or "")
    else:
        baseline = str(raw_baseline or "")
    context = _ctx(
        变体="I2VA",
        本镜号=str(shot_number),
        原始主题=brief.plot,
        本镜行=row,
        前镜行=prev_row,
        后镜行=next_row,
        场景词=_scene_terms_block(brief),
        起步澄清=brief.clarifications,
        时长=f"{brief.duration}s",
        视觉风格=brief.style,
        画布=_frame_canvas_line(frame_model, brief.canvases),
        出图模型=_frame_model_line(frame_model),
        生图纪律=_frame_discipline_block(frame_model),
        用户修订=render_revision_block(pending_revisions(state)),
        修订基线=baseline,
        本轮撤销=str(state.get(FRAME_REVOKED_KEY) or ""),
        分场剧本=state.get("script", ""),
        导演阐述=state.get("director_brief", ""),
        人物设计=state.get("character_design", ""),
        道具设计=state.get("prop_design", ""),
        背景设计=state.get("background_design", ""),
        美术统筹=state.get("art_design", ""),
        画面细化=state.get("visual_design", ""),
    )
    request = (requirement + "\n"
               + context + render_readonly_block(card, shot_number - 1))
    if str(feedback or "").strip():
        request += f"\n\n【返工意见】{str(feedback).strip()}"
    return request


def _generate_shot_first_frame_bundle(
    agent, *, state: PipelineState, brief: Brief, frame_model: str,
    shot_number: int, row: str, prev_row: str, next_row: str,
    card, feedback: str = "",
) -> dict:
    """生成单镜首帧 bundle；失败重试一次且错误点名镜号。

    首写节点并行调用它、镜头审的单镜首帧重出也调它——同一份请求拼装与解析，
    避免返工出口另抄一套请求而丢掉邻镜/锁定卡/画布上下文。
    """
    request = _shot_first_frame_request(
        state, brief, frame_model, shot_number=shot_number, row=row,
        prev_row=prev_row, next_row=next_row, card=card, feedback=feedback)
    raw = run_agent(agent, request)
    try:
        return _parse_frame_bundle(raw, brief, frame_model, agent)
    except ValueError as first_error:
        repair = (
            f"重写以下 I2VA 第 {shot_number} 镜首帧 JSON，"
            "使其通过主题地点校验。不要 markdown。\n"
            f"主题：{brief.plot}\n{request}"
            f"错误：{first_error}\n原始结果：{raw}")
        try:
            return _parse_frame_bundle(
                run_agent(agent, repair), brief, frame_model, agent)
        except ValueError as exc:
            # 失败点名镜号：并发运行下不知道哪一镜坏，用户无法定位重试。
            raise ValueError(
                f"第 {shot_number} 镜首帧提示词生成失败：{exc}") from exc


def _make_fl2va_frame_prompt_node(agents: dict) -> Callable:
    """把完整镜头上下文转换为对应变体的关键帧生图提示词（FL2VA 双帧 / I2VA 仅首帧 / L2VA 仅尾帧）。"""
    def parse_bundle(raw: str, brief: Brief, frame_model: str) -> dict:
        return _parse_frame_bundle(
            raw, brief, frame_model, agents["frame_prompt_engineer"])

    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        # 路线能力判据（issue #103）：base 按变体、导演台按生成模式（i2v/fl2v），
        # ref 恒不产帧图。判据统一从路线能力表描述符取（#458），不写 mode/variant 的裸比较。
        cap = route_capabilities(brief)
        if not cap.emits_frame_prompts:
            return {}
        variant = cap.frame_variant
        requirement = {
            # 连续性要求只用于**自检**：这句话曾经被模型当成可写进画面的措辞，
            # 于是首帧词以「同一列经典干线蒸汽机车」开头（2026-10-30 实跑）——
            # 生图模型没有记忆，「同一列」在它眼里是空话。措辞改了，要求本身不变。
            "FL2VA": "请为这一段 FL2VA 视频生成融合的首帧（first）和尾帧（last）静态生图提示词；"
                     "两帧的画面事实要连续（空间、人物、服装、关键道具、光线方向一致）。"
                     "这只是自检要求：不要把「同一……」「同样……」这类指代写进正文——"
                     "每张图的正文必须独立可读。",
            "I2VA": "请只生成首帧（first）静态生图提示词：视频 0.00s 的开场完整静态画面；"
                    "人物、道具和场景必须融合在同一画面中。",
            "L2VA": "请只生成尾帧（last）静态生图提示词：视频结束时的完整静态画面；"
                    "人物、道具和场景必须融合在同一画面中。",
        }[variant]
        repair_hint = {"FL2VA": "使其通过主题地点和首尾帧连续性校验",
                       "I2VA": "使其通过主题地点校验",
                       "L2VA": "使其通过主题地点校验"}[variant]
        scene_terms = _scene_terms_block(brief)
        # 关键帧用哪一档出图（2026-10-30：用户本地有 Z-Image / Qwen-Image 2.1 / MOSS
        # 各档（关键帧默认 Qwen；#375 起共四档）。写词纪律、画布、JSON 子键名三样都随它走。
        frame_model = image_config.load_frame_image_model()
        # base I2VA 逐镜首帧词（本轮真实缺陷修复）：旧实现整片只出一份开场词，
        # 其余镜没有各自首帧词，模型只能在逐镜词里猜锚行。这里每镜一条独立请求
        # 并行出词，输入带本镜行＋邻镜行（连续性）＋全片锁定卡与导演/美术上下文，
        # 但要求只写本镜 0.00s 开场静帧。没有可切镜头的旧/直调调用仍走旧根包路径
        # （保既有单测与旧会话兼容），真实链上分镜表必有 [Shot N]。
        if cap.emits_per_shot_first_frames:
            from ..film_lock import FilmLockCard
            from ..segment_prompts import shot_blocks

            _table = str(state.get("shot_table") or "")
            _blocks = shot_blocks(_table) if _table.strip() else []
            if _blocks:
                card = FilmLockCard.from_state(state)
                shot_agent = agents["frame_prompt_engineer"]

                def _one(index: int) -> dict[str, Any]:
                    number, _start, row = _blocks[index]
                    prev_row = _blocks[index - 1][2] if index > 0 else ""
                    next_row = (_blocks[index + 1][2]
                                if index + 1 < len(_blocks) else "")
                    bundle = _generate_shot_first_frame_bundle(
                        shot_agent, state=state, brief=brief,
                        frame_model=frame_model, shot_number=number, row=row,
                        prev_row=prev_row, next_row=next_row, card=card)
                    return {"number": number, "bundle": bundle}

                with ThreadPoolExecutor(max_workers=max(2, len(_blocks))) as ex:
                    results = list(ex.map(_one, range(len(_blocks))))
                return {"shot_first_frame_bundles": sorted(
                    results, key=lambda item: item["number"])}

        message = (
            requirement
            + "人物、道具和场景必须同时出现在每张关键帧中（不要拆成资产卡片）；"
              "主题要求的地点词以输入里的【场景词】块为准。"
            # 构图/光线两个字段（issue #33）：解析器一直支持读写，却无人写——实测仓库里
            # 9 份真实产物（5 个会话）的 18 行全是空串。字段名进请求是「有生产者」的第一步。
            + "必须给出 composition 与 lighting 两个字段"
              "（按画布写构图、按光线的方向/强度/质感写光）。"
            + "只输出 JSON。\n"
            + _ctx(
                # 送**有效变体**，不送 ``brief.variant``：导演台那是 T2VA 占位（ADR 0024），
                # 而上面那句要求已经让模型按 i2v/fl2v 出帧——两处口径相反，模型两边都能
                # 自圆其说（2026-10-30 实跑复审）。
                变体=variant,
                原始主题=brief.plot,
                # 词表是**本次请求的数据**、不在系统提示词里，故三条请求各自带一份。
                # 为什么、以及词该落在哪儿，见 `_scene_terms_block`。
                场景词=scene_terms,
                起步澄清=brief.clarifications,
                时长=f"{brief.duration}s",
                视觉风格=brief.style,
                # 对白语言不进图像请求（issue #148）：理由与资产请求那处同一份——
                # 它说的是人物说什么话，不是画面提示词的语言；正文语言跟【出图模型】。
                # 画布是**本次请求的数据**（不住在系统提示词里），所以主请求与下面的
                # 改写重试都要带：少了它，模型只能按自己的直觉重新安排构图。
                # 帧链只按一档出词，故只给该档那一行（见 `_frame_canvas_line`）。
                画布=_frame_canvas_line(frame_model, brief.canvases),
                出图模型=_frame_model_line(frame_model),
                生图纪律=_frame_discipline_block(frame_model),
                # 累积的用户修订：人机修改循环每轮重出都把它带进上下文（issue #23）。
                # 自动质检循环不设该键 → 空值被 _ctx 跳过，它的替换语义逐字不变。
                用户修订=render_revision_block(pending_revisions(state)),
                # 修订基线（issue #25）：上一轮**完整产物**渲染成的块，由人机修改循环经独立
                # 入参键传入——没有它，用户没提过的细节每轮都会跟着重掷一起漂走。
                修订基线=str(state.get(FRAME_BASELINE_KEY) or ""),
                # 本轮撤销（issue #24）：被撤的修订不再生效，其造成的画面改动要跟着撤回。
                # 不说给模型听的话，基线那句「未提到的部分原样保留」会把它们原样保住。
                本轮撤销=str(state.get(FRAME_REVOKED_KEY) or ""),
                分场剧本=state.get("script", ""),
                人物设计=state.get("character_design", ""),
                道具设计=state.get("prop_design", ""),
                背景设计=state.get("background_design", ""),
                美术统筹=state.get("art_design", ""),
                分镜表=state.get("shot_table", ""),
                画面细化=state.get("visual_design", ""),
                # state 里的值是动态的：先当 list 看（cast 只影响类型），
                # 再只收字符串条目——别让一处坏形状把 join 炸掉。
                质检问题="\n".join(
                    item for item in cast(list, state.get("frame_prompt_issues") or [])
                    if isinstance(item, str)),
            )
        )
        raw = run_agent(agents["frame_prompt_engineer"], message)
        try:
            bundle = parse_bundle(raw, brief, frame_model)
        except ValueError as first_error:
            # 这条改写请求**重写整份 JSON**，所以它必须带上主请求的全部要求：少了修订、
            # 基线或本轮撤销，这一轮就退回纯重掷（用户没提过的细节漂走）、把用户说过的
            # 意见丢掉，或把已经撤销的改动又写回来。
            # 它只在产物过不了校验时走，正常路径走不到——最容易只接主请求那一处（澄清
            # 当年就漏在这条路上，见 tests/test_wizard_clarification.py 的重试用例）。
            # 内层「转成 JSON」那条重试不管内容（原文随请求一并发给模型），故不在此列。
            rewrite = _ctx(
                # 画布是数据、不是系统提示词里的常量，所以这条重写请求必须自带一份。
                # 相对地，composition / lighting 的字段要求住在角色系统提示词里（每次调用
                # 都在场），不必在这里重复——同「起步澄清」与「内容规则」的分工。
                # 出图模型与纪律同理：少了它，重写会退回「按角色提示词的 zimage 举例写」。
                画布=_frame_canvas_line(frame_model, brief.canvases),
                出图模型=_frame_model_line(frame_model),
                生图纪律=_frame_discipline_block(frame_model),
                # 场景词同画布：数据、不在系统提示词里。少了它这条重写在信息上不可赢。
                场景词=scene_terms,
                起步澄清=brief.clarifications,
                用户修订=render_revision_block(pending_revisions(state)),
                修订基线=str(state.get(FRAME_BASELINE_KEY) or ""),
                本轮撤销=str(state.get(FRAME_REVOKED_KEY) or ""),
            )
            repair = run_agent(
                agents["frame_prompt_engineer"],
                f"重写以下 {variant} JSON，{repair_hint}。不要 markdown。\n"
                f"主题：{brief.plot}\n{rewrite}"
                f"错误：{first_error}\n原始结果：{raw}",
            )
            try:
                bundle = parse_bundle(repair, brief, frame_model)
            except ValueError as exc:
                raise ValueError(f"{variant} 关键帧提示词生成失败：{exc}") from exc
        return {"fl2va_prompt_bundle": bundle}

    return node


def _make_art_director_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        from ..film_lock import build_film_lock_card, split_lock_block

        brief: Brief = state["brief"]
        refs = format_ref_meta(brief.refs) if brief.refs else "（无）"
        msg = "请统筹并裁决最终美术设计：\n" + _ctx(
            原始剧情=brief.plot,
            起步澄清=brief.clarifications,
            导演阐述=state.get("director_brief", ""),
            分场剧本=state.get("script", ""),
            人物设计=state.get("character_design", ""),
            背景设计=state.get("background_design", ""),
            道具设计=state.get("prop_design", ""),
            参考资产=refs if route_capabilities(brief).uses_refs else "",
        )
        reply = run_agent(agents["art_director"], msg)
        # 全片锁定卡（#404）：四字段合并一处登记。造型锁定与缺陷词表取美术统筹回复末尾
        # 的 ```film-lock 机器可读块（英文，逐字注入）；音乐意图与排除清单取用户输入。
        # 块从 art_design 里摘掉——JSON 漏进设计正文会被下游当设计读（同章异议块的做法）。
        body, _block = split_lock_block(reply)
        card = build_film_lock_card(brief, reply)
        return {"art_design": body, "film_lock": card.to_dict()}
    return node


@dataclass
class ShotScale:
    """根据时长与内容复杂度推导的分镜规模建议。"""

    min_shots: int
    max_shots: int
    target_segment_seconds: float
    shot_seconds_ceiling: float = 10.0

    def describe(self) -> str:
        return (f"视频总时长按情节节拍分配，不按固定比例平分；预期 {self.min_shots}-{self.max_shots} 个镜头，"
                f"建议平均镜头时长 ~{self.target_segment_seconds:.0f}s（单镜头上限 {self.shot_seconds_ceiling:.0f}s，"
                f"超过的部分会由生产管线自动拆成连续执行段，无需在分镜中缩短镜头）。")


def derive_shot_scale(duration: float) -> ShotScale:
    """根据时长和粗略内容复杂度推导镜头数与镜头时长区间。

    设定依据（H3 官方 base-en 案例 + ComfyUI H3 时长选项 4-10s 整数档）：
    - ≤10s：短影片，1-3 镜，单镜即执行窗口（4-10s 整数）。
    - 11-30s：中片，4-6 镜，镜头按情节节拍 5-7s，不硬限。
    - >30s：长片（本项目产能目标），8-12 镜，单镜需求被 H3 执行窗口约束，
      超过 shot_seconds_ceiling 的镜头由管线自动拆分。
    """
    if duration <= 10:
        return ShotScale(min_shots=1, max_shots=3, target_segment_seconds=7.0)
    if duration <= 30:
        return ShotScale(min_shots=4, max_shots=6, target_segment_seconds=6.0)
    return ShotScale(min_shots=8, max_shots=12, target_segment_seconds=min(6.0, 60.0 / 12))


def _shot_durations_from_table(shot_table: str, total_duration: float) -> list[float]:
    """从分镜表的 [Shot N] 块与时间戳推各镜头时长（用于均分检测）。"""
    from ..segment_prompts import shot_blocks

    blocks = shot_blocks(shot_table)
    if len(blocks) < 2:
        return []
    durations = [
        round(blocks[index + 1][1] - blocks[index][1], 3)
        for index in range(len(blocks) - 1)
    ]
    durations.append(round(max(total_duration - blocks[-1][1], 0.0), 3))
    return durations


def _make_mainstream_shots_node(agents: dict) -> Callable:
    """统一链镜头表节点（#406 新主干定版；#435 收编旧 storyboard 节点）。

    旧 storyboard 节点随旧链删除后，这里是唯一镜头表写者：写 ``shot_table``，
    资产台账、帧词、分段规划与逐镜写词全读同一个键。保留旧节点的均分重试与
    设定级修订输入，并加入全片锁定只读块（ADR 0045：镜头表在写任何逐镜提示词
    之前定版，锁定是不变式）。
    """

    def node(state: PipelineState) -> dict:
        from ..film_lock import FilmLockCard, render_card_text
        from ..segment_prompts import is_degenerate_durations

        brief: Brief = state["brief"]
        scale = derive_shot_scale(brief.duration)
        card_text = render_card_text(FilmLockCard.from_state(state))
        msg = (
            "请给出镜头表（视频总时长 "
            + f"{brief.duration}s，{scale.describe()}）：\n"
            + _ctx(原始剧情=brief.plot, 起步澄清=brief.clarifications,
                   分场剧本=state.get("script", ""), 美术设计=state.get("art_design", ""),
                   全片锁定卡=card_text,
                   # 旧 storyboard 的设定级修订输入（#435 统一链收编）：分镜表
                   # 是剧情/分镜层的产物，修订（如「镜头再碎一些」）必须到得了它。
                   设定级修订=setting_revision_block(state, LAYER_STORY),
                   人物设计=state.get("character_design", ""),
                   背景设计=state.get("background_design", ""),
                   道具设计=state.get("prop_design", ""))
        )
        shot_table = run_agent(agents["storyboard"], msg)
        durations = _shot_durations_from_table(shot_table, brief.duration)
        if is_degenerate_durations(durations):
            retry_msg = msg + (
                "\n\n[质检退回] 上轮所有镜头时长完全相同（"
                + f"{durations[0]:.1f}s × {len(durations)}），属于均分偷懒。"
                "请按情节节拍重新分配镜头时长（可以长短不一），并以相同格式重出镜头表。"
            )
            shot_table = run_agent(agents["storyboard"], retry_msg)
            durations = _shot_durations_from_table(shot_table, brief.duration)
            if is_degenerate_durations(durations):
                print(f"[警告] SHOT_DURATIONS_UNIFORM: 重试后分镜时长仍是均分（"
                      f"{durations[0]:.1f}s × {len(durations)}），请人工检查节奏", flush=True)
        return {"shot_table": shot_table}
    return node


def _per_shot_request(state: PipelineState, brief: Brief, *,
                      shot_number: int, row_text: str) -> str:
    """一镜一次请求的拼装（#406）：本镜行 + 锁定只读块 + 导演阐述，逐镜独立。

    锁定块走 ``render_readonly_block`` 同一条口径（与三条写段路径同源）——
    逐镜词只许逐字引用锁定句，不另立第二份身份设定（ADR 0045 设计分两层）。
    缺陷按镜轮转分配（``segment_index`` 以镜号-1 计），与段轮转同纪律。

    声音事实取自**分场剧本**（#408 写词口径切换，取数链本票不动）：独立声音节点
    已下线（#409），环境声/对白事实只能从编剧的分场剧本里取——把取数挂在不存在的
    键上，声音描述就会静默消失（#406 实现在已退役键上恒空，就是这一形态）。逐镜
    声音写进该镜词，配乐意图只进全片锁定。
    """
    from ..film_lock import FilmLockCard, render_readonly_block
    from ..shot_frame_anchor import shot_first_frame_prompt

    card = FilmLockCard.from_state(state)
    variant = route_capabilities(brief).shot_prompt_frame_variant
    # 逐镜写词必须显式知道自己这一镜的帧变体与本镜首帧提示词：I2VA 下缺前者模型
    # 只能猜锚行（真实会混出错镜号/无锚行/T2VA 三态），缺后者逐镜词与首帧图各写各的。
    # T2VA 不传首帧词；请求仍不带任何他镜行（邻镜行只进首帧词生成请求）。
    first_frame = (shot_first_frame_prompt(state, shot_number)
                   if variant == FRAME_VARIANT_I2VA else "")
    return (
        f"请为第 {shot_number} 镜写一条自包含的逐镜全量描述提示词。\n"
        + _ctx(
            用户原始主题=brief.plot,
            起步澄清=brief.clarifications,
            导演阐述=state.get("director_brief", ""),
            本镜变体=variant,
            本镜首帧词=first_frame,
            本镜行=row_text,
            本镜声音事实=str(state.get("script") or ""),
        )
        + render_readonly_block(card, shot_number - 1)
    )


def _qc_semantic_scores(agents: dict, state: PipelineState) -> tuple[dict[int, float], tuple[int, ...]]:
    """逐镜词的语义自评（#407）：一次 qa 调用，产出每镜分数与语义阻断镜号。

    语义项走 LLM 自评＋人终审（ADR 0045 决定 6）——这一侧只把自评收回来，
    **不裁定**：分数进 POST 报告给人终审（检查点）看，语义报上来的阻断镜号
    才按阻断项口径拦截。解析失败就当「没有自评」：确定性项照常判、分数记
    空，绝不因为一句解析不了的话整条链失败（自评是增强通道，不是硬依赖，
    与锁定卡同一纪律）。
    """
    import json as _json
    import re as _re

    prompts = state.get("per_shot_prompts") or []
    if not prompts:
        return {}, ()
    agent = agents.get("qa")
    if agent is None:
        return {}, ()
    brief: Brief = state["brief"]
    body = "\n\n".join(
        f"[Shot {int(row['number'])}]\n{str(row.get('prompt') or '')}"
        for row in prompts if isinstance(row, dict))
    request = (
        "请对下面每一镜的逐镜全量描述词做语义自评。只输出一个 JSON 对象："
        "键为镜号（字符串），值为 0 到 1 的分数（1 表示语义完全达意）；"
        "另报一个键 \"blocking\"，值为语义上判定为身份破裂/动作缺失/终态不对/"
        "渲染文字的镜号数组。不要输出任何其他文字。\n"
        + _ctx(原始剧情=brief.plot, 镜头表=str(state.get("shot_table") or ""),
               逐镜词=body))
    try:
        reply = run_agent(agent, request)
    except Exception:  # noqa: BLE001 - 自评不可用时确定性项照常，用户在检查点终审
        return {}, ()
    scores: dict[int, float] = {}
    blocking: list[int] = []
    match = _re.search(r"\{.*\}", reply or "", _re.DOTALL)
    parsed: object = None
    if match:
        try:
            parsed = _json.loads(match.group(0))
        except (TypeError, ValueError):
            parsed = None
    if isinstance(parsed, dict):
        for key, value in parsed.items():
            if str(key).lower() == "blocking":
                if isinstance(value, (list, tuple)):
                    blocking = [int(v) for v in value
                                if str(v).strip().lstrip("-").isdigit()]
                continue
            try:
                number = int(str(key))
                scores[number] = max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                continue
    else:
        for hit in _re.finditer(r"(?m)^\s*(\d+)\s*[:：]\s*(0?\.\d+|1(?:\.0+)?)\s*$",
                                reply or ""):
            scores[int(hit.group(1))] = float(hit.group(2))
    return scores, tuple(blocking)


def _make_qc_pre_node(agents: dict) -> Callable:
    """PRE 门节点（#407）：镜头表定版后、逐镜写词前查（ADR 0045 三门第一道）。

    判据全在 ``qc_gates.evaluate_pre``，这里只做适配：喂状态里的镜头表、
    收报告写回 ``qc_reports``。结论不抛异常——拦截发生在检查点裁定入口
    （``api.jobs``），图内抛错会把整条阶段 1 打成 failed，人就没有在界面上
    看到「哪一镜、哪一项」的机会了。
    """

    def node(state: PipelineState) -> dict:
        # ref 不走主干逐镜词与 QC 检查点（#435 统一链收编后补早退）：返回空更新，
        # 进度按跳过处理，保持其分段循环/素材台账路径不被 QC 产物污染。
        # 判据从能力描述符的阶段 1 后流取（#458），不再读 brief.mode 裸比较。
        if route_capabilities(state["brief"]).post_stage1_flow == REF_ASSET_SEGMENT_FLOW:
            return {}
        from ..qc_gates import evaluate_pre

        report = evaluate_pre(str(state.get("shot_table") or ""))
        reports = dict(state.get("qc_reports") or {})
        reports[report.gate] = report.to_dict()
        return {"qc_reports": reports}
    return node


def _make_qc_post_node(agents: dict) -> Callable:
    """POST 门节点（#407）：逐镜词写完后查（ADR 0045 三门第二道）。

    确定性项（缺镜/动作/渲染文字/锁定句逐字）走 ``qc_gates.evaluate_post``；
    语义项走一次 qa 自评（``_qc_semantic_scores``），分数与语义阻断只作入参，
    裁定仍在确定性层与检查点人终审。
    """

    def node(state: PipelineState) -> dict:
        # ref 早退判据与 QC 其余两门同源：能力描述符的阶段 1 后流（#458）。
        if route_capabilities(state["brief"]).post_stage1_flow == REF_ASSET_SEGMENT_FLOW:
            return {}
        from ..film_lock import FilmLockCard
        from ..qc_gates import entry_shape_inputs, evaluate_post

        card = FilmLockCard.from_state(state)
        scores, blocking = _qc_semantic_scores(agents, state)
        # 条目形状与段时长由判定层统一派生（#420）：图节点只负责喂状态事实
        # （条目集＋镜头表＋总时长），认哪种官方形态、按哪档判长度全在
        # ``entry_shape_inputs`` 一处——节点按 mode 各自拼入参就是第二份口径，
        # 也正是 #424 判定层入参无人传的缺口形态。
        table_text = str(state.get("shot_table") or "")
        brief = state.get("brief")
        cap = route_capabilities(brief) if brief is not None else None
        total_s = float(brief.duration) if brief is not None else None
        # 文生事实（#427）：导演台 t2v 主干会话的条目集同为三段式文本、与 base
        # 首帧条目文本同形，分流靠 brief 事实（#435 删开关后不再读 pipeline）。
        # #459 复审：旧节点判据是「导演台流 + 严格 t2v」，不把非法 variant 的回落
        # selectable 当成分流条件；描述符仍通过节点模块查询以保留来源扰动面。
        director_t2v = bool(
            brief is not None and cap is not None
            and descriptor_is_director_t2v(cap)
        )
        shape, duration_s = entry_shape_inputs(
            list(state.get("per_shot_prompts") or []), table_text,
            total_duration_s=total_s, director_t2v=director_t2v)
        report = evaluate_post(
            table_text,
            list(state.get("per_shot_prompts") or []),
            lock_clauses=tuple(card.appearance),
            semantic_scores=scores,
            semantic_blocking=blocking,
            entry_shape=shape,
            segment_duration_s=duration_s,
            frame_variant=(cap.shot_prompt_frame_variant if cap is not None else ""),
        )
        reports = dict(state.get("qc_reports") or {})
        reports[report.gate] = report.to_dict()
        return {"qc_reports": reports}
    return node


def _make_qc_sequence_node(agents: dict) -> Callable:
    """SEQUENCE 门节点（#407）：拼装前序列检查（ADR 0045 三门第三道）。"""

    def node(state: PipelineState) -> dict:
        # ref 早退判据从能力描述符的阶段 1 后流取（#458）。
        if route_capabilities(state["brief"]).post_stage1_flow == REF_ASSET_SEGMENT_FLOW:
            return {}
        from ..qc_gates import evaluate_sequence

        report = evaluate_sequence(
            str(state.get("shot_table") or ""),
            list(state.get("per_shot_prompts") or []),
        )
        reports = dict(state.get("qc_reports") or {})
        reports[report.gate] = report.to_dict()
        return {"qc_reports": reports}
    return node


def _make_per_shot_prompts_node(agents: dict) -> Callable:
    """逐镜写词节点（#406）：镜头表定版后逐镜各发一次请求，产出逐镜独立文件。

    每镜一条请求、互不等待（与 ``make_parallel`` 同一线程池形态）——「任意一镜
    可单独返工」的前提就是写词时各镜不共享上下文：请求里只带本镜行，另一镜的
    正文进不来，改一镜不会牵连他镜。镜头行从 ``shot_table`` 按
    ``shot_blocks`` 切（与分镜表同源解析），时间戳归零由请求明示（单镜视频
    从 0 秒起，与 ``split_shots_from_prompt`` 的单镜口径同源）。
    """

    def node(state: PipelineState) -> dict:
        from ..segment_prompts import shot_blocks

        brief: Brief = state["brief"]
        cap = route_capabilities(brief)
        if cap.post_stage1_flow == REF_ASSET_SEGMENT_FLOW:
            # ref 用分段循环写多参六段式词，不产逐镜全量词（#435）。
            return {}
        table = str(state.get("shot_table") or "")
        blocks = shot_blocks(table) if table.strip() else []
        if not blocks:
            raise ValueError(
                "逐镜写词前镜头表没有可切的镜头行（shot_table 为空或无 "
                "[Shot N] 标记）——先修镜头表，不要拿空表硬写。")
        agent = agents["per_shot_writer"]

        def write_one(block: tuple[int, float, str]) -> dict[str, Any]:
            number, _start, text = block
            request = _per_shot_request(
                state, brief, shot_number=number, row_text=text)
            raw = run_agent(agent, request).strip()
            # 锁定句确定性注入（#408）：身份句逐字一致不能靠模型复读碰运气——
            # 与三条写段路径同一条口径（``apply_film_lock``），组装器在产出后
            # 把锁定卡逐字注入官方字段。哪一镜的注入就落在哪一镜的文件里，
            # 改一镜的锁定引用不会牵动他镜（各自一份、各自可返工）。
            from ..film_lock import FilmLockCard, apply_film_lock
            from ..shot_frame_anchor import apply_shot_frame_anchor

            card = FilmLockCard.from_state(state)
            prompt = apply_film_lock(
                raw, card, route="base", segment_index=number - 1)
            # 锚行归一化排在锁定注入之后：先由程序锁死官方 I2VA 首行与 T2VA 禁用
            # 口径，锁句只改 integrated_multimodal_description 内部，不会顶掉首行。
            prompt = apply_shot_frame_anchor(
                prompt, cap.shot_prompt_frame_variant)
            return {"number": number, "prompt": prompt}

        with ThreadPoolExecutor(max_workers=max(2, len(blocks))) as ex:
            results = list(ex.map(write_one, blocks))
        prompts = [
            {"number": item["number"], "prompt": item["prompt"]}
            for item in sorted(results, key=lambda entry: entry["number"])
            if item["prompt"]
        ]
        if not prompts:
            raise ValueError("逐镜写词没有任何一镜产出，拒绝落一份空产物。")
        return {"per_shot_prompts": prompts}
    return node


def rewrite_one_shot_prompt(agents: dict, state: PipelineState, brief: Brief, *,
                            shot_number: int, feedback: str = "") -> dict[str, Any]:
    """按意见重写单镜词（#407 返工定向）：只发这一镜的请求，其余镜的正文
    不进上下文——「返工只动被点名镜头」在请求面上成立，不是口头承诺。

    与首写同走 ``_per_shot_request`` 同一条拼装（本镜行 + 锁定只读块），
    另加一段「返工意见」；意见空时就是原样重掷（镜头审 revise 且未点名任何
    镜时整表重写由调用方逐镜调用本函数完成）。
    """
    from ..segment_prompts import shot_blocks

    table = str(state.get("shot_table") or "")
    blocks = shot_blocks(table) if table.strip() else []
    row_text = next((text for number, _s, text in blocks
                     if number == shot_number), "")
    if not row_text:
        raise ValueError(
            f"镜头表里找不到第 {shot_number} 镜——返工无从谈起，先修镜头表。")
    request = _per_shot_request(
        state, brief, shot_number=shot_number, row_text=row_text)
    if feedback.strip():
        request += f"\n\n【返工意见】{feedback.strip()}"
    raw = run_agent(agents["per_shot_writer"], request).strip()
    # 返工词同样走锁定注入（#408）：首写在逐镜节点产出后注入，返工是同一条
    # 出口的第二份产出——漏注入会让「返工后锁定句消失」伪装成模型写偏了，
    # POST 的身份破裂判定看的也必须是注入后的正文（协调会话冲突面 c）。
    from ..film_lock import FilmLockCard, apply_film_lock
    from ..shot_frame_anchor import apply_shot_frame_anchor

    card = FilmLockCard.from_state(state)
    prompt = apply_film_lock(
        raw, card, route="base", segment_index=shot_number - 1)
    # 返工与首写同走一处锚行归一：漏走会让返工词退回模型自猜锚行、被 POST 门
    # 以 frame_anchor 阻断，而用户看不出是返工出口漏了清洗。
    prompt = apply_shot_frame_anchor(
        prompt, route_capabilities(brief).shot_prompt_frame_variant)
    return {"number": shot_number, "prompt": prompt}


def rewrite_one_shot_table_row(
    agents: dict, state: PipelineState, brief: Brief, *,
    shot_number: int, table: str | None = None, feedback: str = "",
) -> str:
    """只重写镜头表里被点名的一镜（#450）：返回新条目块（带 ``[Shot N]`` 标记）。

    为什么不重跑整表 ``mainstream_shots`` 节点（#450 根因）：普通 revise 在
    镜头表审卡上的语义是「点名哪镜改哪镜」，整表重出会让模型顺带改动没点名
    的镜头，用户的意见会被摊成整表漂移。这里每次只发被点名镜一条请求，
    拼回原表交给 ``splice_shot_table_row``——未点名镜逐字节不动是结构保证，
    不是口头承诺（与 ``rewrite_one_shot_prompt`` 的定向返工同一纪律）。
    """
    from ..film_lock import FilmLockCard, render_card_text
    from ..text_patterns import shot_block_line_spans

    table_text = str(state.get("shot_table") if table is None else table or "")
    spans = shot_block_line_spans(table_text)
    numbers = [number for number, _start, _end in spans]
    if shot_number not in numbers:
        raise ValueError(
            f"镜头表里找不到第 {shot_number} 镜——返工无从谈起，先修镜头表。"
            f"（现有镜号：{numbers}）")
    position = numbers.index(shot_number)
    row_start, row_end = spans[position][1], spans[position][2]
    row_text = table_text[row_start:row_end].strip()
    prev_row = (
        table_text[spans[position - 1][1]:spans[position - 1][2]].strip()
        if position > 0 else "")
    next_row = (
        table_text[spans[position + 1][1]:spans[position + 1][2]].strip()
        if position + 1 < len(spans) else "")
    msg = (
        f"请只重写镜头表第 {shot_number} 镜的条目。\n"
        f"保留 `[Shot {shot_number}]` 标记与该镜原有的 `At MM:SS.mmm` 切点时间戳"
        "（原文有就原样保留）；只输出这一镜的镜头表条目，不要输出其他镜头，"
        "不要解释，不要整张表。\n"
        + _ctx(
            原始剧情=brief.plot,
            起步澄清=brief.clarifications,
            分场剧本=state.get("script", ""),
            美术设计=state.get("art_design", ""),
            导演阐述=state.get("director_brief", ""),
            全片锁定卡=render_card_text(FilmLockCard.from_state(state)),
            人物设计=state.get("character_design", ""),
            背景设计=state.get("background_design", ""),
            道具设计=state.get("prop_design", ""),
            本镜原文=row_text,
            上一镜=prev_row,
            下一镜=next_row,
        )
    )
    if str(feedback or "").strip():
        msg += f"\n\n【返工意见】{str(feedback).strip()}"
    raw = run_agent(agents["storyboard"], msg).strip()
    extracted = _extract_shot_table_row(raw, shot_number)
    if not extracted:
        raise ValueError(
            f"第 {shot_number} 镜镜头表重写没有产出带 [Shot {shot_number}] 的条目，"
            f"拒绝落盘：{raw[:160]!r}")
    return extracted


def _extract_shot_table_row(reply: str, shot_number: int) -> str:
    """从镜头表重写回复里取目标镜块（#450）。

    回复可能是整张表（桩模型/模型不听话）也可能只有一行：用共享块首判据只取
    目标镜那一块，其余镜头即使出现在回复里也不会进替换面——「其余镜字节不变」
    不能寄望模型自觉。
    """
    from ..text_patterns import shot_block_line_spans

    raw = str(reply or "")
    for number, start, end in shot_block_line_spans(raw):
        if number == shot_number:
            return raw[start:end].strip()
    return ""


def splice_shot_table_row(table: str, shot_number: int, new_row: str) -> str:
    """把重写后的单镜条目拼回原表（#450）：只替换目标块，其余字节原样保留。"""
    from ..text_patterns import shot_block_line_spans

    raw_table = str(table or "")
    block = str(new_row or "").strip()
    if not block:
        raise ValueError(f"第 {shot_number} 镜的新镜头表条目为空，拒绝落盘。")
    # 校验走共享块首判据而不是子串匹配：块体里可能顺带提到「2」这类数字，
    # 必须真有目标镜的 `[Shot N]` 块首才算数（#450）。
    if shot_number not in [number for number, _s, _e in shot_block_line_spans(block)]:
        raise ValueError(
            f"第 {shot_number} 镜的新镜头表条目缺 [Shot {shot_number}] 标记，拒绝落盘："
            f"{block[:120]!r}")
    hits = [(start, end) for number, start, end in shot_block_line_spans(raw_table)
            if number == shot_number]
    if len(hits) != 1:
        raise ValueError(
            f"镜头表里第 {shot_number} 镜出现 {len(hits)} 次，无法定位唯一待改条目。")
    start, end = hits[0]
    original = raw_table[start:end]
    # 块尾的换行（与下一镜/表尾的分隔）原样保留，只换条目正文。
    trailing = original[len(original.rstrip()):]
    return raw_table[:start] + block + trailing + raw_table[end:]


def _make_cinematographer_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        msg = "请细化每个镜头的画面描述：\n" + _ctx(
            原始剧情=brief.plot,
            起步澄清=brief.clarifications,
            镜头表=state.get("shot_table", ""),
        )
        return {"visual_design": run_agent(agents["cinematographer"], msg)}
    return node


def _make_reference_consistency_node(agents: dict) -> Callable:
    def node(state: PipelineState) -> dict:
        brief: Brief = state["brief"]
        # 路线能力判据（issue #103）：subject_definitions/retention_analysis 是参考素材的
        # 定义块，住在「会用参考素材」的路线（ref、导演台 r2v）。base 与导演台的
        # t2v/i2v/fl2v 没有它，跳过而不是产一份没人用的定义。
        if not route_capabilities(brief).emits_asset_prompts:
            return {"subject_defs": ""}
        # 登记现算（issue #41）：本节点跑在 parallel_image_prompts 之后，拿得到 N 资产；
        # brief.refs 为空的向导多参路线正是靠它才有 <Picture N> 映射可锁。
        refs = _ref_assets_block(state, brief) or "（无）"
        msg = "请给出 subject_definitions 与 retention_analysis 素材：\n" + _ctx(
            参考资产=refs, 美术设计=state.get("art_design", ""),
            人物设计=state.get("character_design", ""),
            背景设计=state.get("background_design", ""),
            道具设计=state.get("prop_design", ""),
        )
        return {"subject_defs": run_agent(agents["reference_consistency"], msg)}
    return node


def _fl2va_frame_context(state: PipelineState) -> str:
    """渲染首尾帧锚定上下文：真实图片描述优先，生图提示词降级为补充。

    - state["fl2va_frame_descriptions"] 非空 → 用 qwen3.7-plus 读出的真实画面描述
      作为主锚定（「视频第一帧实际画面是……」），并附生图提示词作对照；
    - 否则回退到 fl2va_prompt_bundle 里的首尾帧生图提示词（阶段 1 计划画面）。
    """
    lines: list[str] = []
    raw = state.get("fl2va_prompt_bundle")
    bundle = raw if isinstance(raw, dict) else {}
    if str(bundle.get("scene_anchor", "")).strip():
        lines.append(f"场景锚点（视频全程不得离开）：{str(bundle['scene_anchor']).strip()}")

    def _planned_prompt(frame_key: str) -> str:
        rows = bundle.get(frame_key)
        if not isinstance(rows, list):
            return ""
        row = next((r for r in rows if isinstance(r, dict) and r.get("model_family") == "zimage"), None)
        if row is None:
            row = next((r for r in rows if isinstance(r, dict)), None)
        return str(row.get("positive_prompt", "")).strip() if row else ""

    audits = state.get("fl2va_frame_descriptions") or []
    role_labels = {"first": "视频第一帧实际画面", "last": "视频最后一帧实际画面"}
    real_by_role = {a.get("role"): a for a in audits if isinstance(a, dict)}
    has_real = bool(real_by_role)

    if has_real:
        for role in ("first", "last"):
            audit = real_by_role.get(role)
            planned = _planned_prompt(role)
            if audit and str(audit.get("description", "")).strip():
                lines.append(f"{role_labels[role]}：{str(audit['description']).strip()}")
            elif planned:
                lines.append(f"{'视频第一帧' if role == 'first' else '视频最后一帧'}计划画面（未提供实际图片，以此为准）：{planned}")
        if lines:
            lines.insert(1, "【注意】以下为关键帧图片的实际画面描述，正文锚定以它为准；生图提示词仅作对照参考。"
                         if any(_planned_prompt(r) for r in ("first", "last")) else
                         "【注意】以下为关键帧图片的实际画面描述，正文锚定以它为准。")
        return "\n".join(lines)

    # 回退：无真实图片描述，用阶段 1 生图提示词作为计划锚定
    for frame_key, label in (("first", "首帧（视频 0.00s 的画面，正文必须以此为开场状态）"),
                             ("last", "尾帧（视频结束时的画面，正文必须落到此状态）")):
        planned = _planned_prompt(frame_key)
        if planned:
            lines.append(f"{label}：{planned}")
    return "\n".join(lines)




def make_nodes(agents: dict, model, brief: Brief, config: Config) -> dict[str, Callable]:
    """构造全部节点（圆桌子图已删，#435；不再有调用方注入的子图节点）。"""
    nodes = {
        "producer": _make_producer_node(agents),
        "director": _make_director_node(agents),
        "screenwriter": _make_screenwriter_node(agents),
        # 每个设计师只认自己那一层的设定级修订（层次见 user_revisions.SETTING_LAYERS）
        "character_designer": _make_design_node(
            agents, "character_designer", "character_design", "人物形象设计", LAYER_CHARACTER),
        "background_designer": _make_design_node(
            agents, "background_designer", "background_design", "背景设计", LAYER_ART),
        "prop_designer": _make_design_node(
            agents, "prop_designer", "prop_design", "道具设计", LAYER_ART),
        # 设计正文键走 ``ASSET_DESIGN_FIELDS``（同一份映射也被「单条重出」用）：
        # 这里手写一遍字符串，加第四类资产时路由就会去读错的设计正文。
        "image_prompt_character": _make_image_prompt_node(
            agents, "人物", ASSET_DESIGN_FIELDS["character"], "character_image_prompts"),
        "image_prompt_prop": _make_image_prompt_node(
            agents, "道具", ASSET_DESIGN_FIELDS["prop"], "prop_image_prompts"),
        "image_prompt_scene": _make_image_prompt_node(
            agents, "场景", ASSET_DESIGN_FIELDS["scene"], "scene_image_prompts"),
        "fl2va_frame_prompts": _make_fl2va_frame_prompt_node(agents),
        "art_director": _make_art_director_node(agents),
        "cinematographer": _make_cinematographer_node(agents),
        "reference_consistency": _make_reference_consistency_node(agents),
        # 新主干两节点（#406）：只在新链的链上出现，旧链不装——装进 ``make_nodes``
        # 全表是为了 ``_combined_node`` 按链位名取实现时两条链共用一张表；
        # 旧链的链上没有这两个名字，构造了也不会被调用（死构造的成本是一次
        # 工厂调用，不是一次模型调用）。
        "mainstream_shots": _make_mainstream_shots_node(agents),
        "per_shot_prompts": _make_per_shot_prompts_node(agents),
        # QC 三门节点（#407）：只在新链链上出现（见 ``graph.pipeline._MAIN_STREAM_STAGE1_CHAIN``），
        # 旧链不装。判据真源在 ``qc_gates``，这里只做状态适配与语义自评调用。
        "qc_pre": _make_qc_pre_node(agents),
        "qc_post": _make_qc_post_node(agents),
        "qc_sequence": _make_qc_sequence_node(agents),
        # qa 不在图里跑：质检精修在 pipeline.run_pipeline 的 Python 循环里用 qa agent
        # ``finalize``（整片终检链位）已于 #410 删除：确定性格式修复不在图节点里做，
        # 由 ``output.assembler.assemble_and_repair`` 在各写词路径的落盘点调用。
    }
    return nodes


def _same_value(left, right) -> bool:
    """比较两个 state 值：numpy 数组这类 ``==`` 返回数组的对象退回身份比较。"""
    try:
        return bool(left == right)
    except (TypeError, ValueError):
        return left is right


def make_parallel(*nodes: Callable[[PipelineState], dict]) -> Callable[[PipelineState], dict]:
    """把多个独立节点并行执行，合并输出。

    各子节点只读 state（互不写对方需要的字段），无读后写冲突；LLM 调用是 I/O 密集，
    线程并发能接近线性提速。整图仍保持线性链（每个组合节点恰好执行一次），避免
    并行 fan-in 深度不对齐导致节点被重复触发的问题。
    """
    def node(state: PipelineState) -> dict:
        with ThreadPoolExecutor(max_workers=max(2, len(nodes))) as ex:
            futs = [ex.submit(fn, state) for fn in nodes]
            merged: dict = {}
            sources: dict[str, int] = {}
            for position, f in enumerate(futs):
                patch = f.result()
                for key, value in patch.items():
                    # 共享键后写者赢，前写者**静默消失**（2026-10-25 探针实测）。各节点
                    # 本该只写自己的键；一旦有人加了共享表，这里要当场炸，而不是等某类
                    # 资产图提示词凭空少一半才发现。同值重复写（同一份 ref_meta）放行。
                    if key in merged and not _same_value(merged[key], value):
                        raise ValueError(
                            f"并行组第 {sources[key] + 1} 与第 {position + 1} 个节点"
                            f"都写了 {key!r} 且值不同：并行节点只能写各自的产物键，"
                            "共享键会被后一个静默覆盖（ADR 0005 接线纪律）")
                    merged[key] = value
                    sources.setdefault(key, position)
        return merged

    return node
