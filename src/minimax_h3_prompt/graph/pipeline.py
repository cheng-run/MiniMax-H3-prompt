"""LangGraph 主管线：线性 DAG（含 3 个有界圆桌）+ Python 层有界质检精修。

v0.1 采用线性执行：并行 fan-in 深度不对齐时 LangGraph 会重复触发 fan-in 节点，
图内循环 + 并行会放大执行次数（已实测确认）。质检精修移到 Python 层：
确定性校验驱动，qa 角色给建议、prompt_engineer 修正，最多 max_qa_iterations 轮。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from ..agents import build_role_agents, run_agent
from ..asset_manifest import duplicate_asset_names
from ..brief_parser import FRAME_VARIANTS, Brief, is_ref_mode, route_emits_asset_prompts
from ..clarification import as_block
from ..config import Config
from ..errors import error_code
from ..film_lock import FilmLockCard, render_card_text
from ..generation import KIND_LABELS
from ..kinds import ASSET_MANIFEST_FIELDS
from ..observability import (
    default_run_log_path, format_step_banner, run_log, run_log_enabled,
    stage_saver, token_meter,
)
from ..output.assembler import assemble_and_repair
from ..tools.h3_validator import format_issues, validate_prompt
from ..tools.ref_metadata import to_tuple
from ..tools.theme_guard import theme_fidelity_issues, theme_requirements_text
from ..user_revisions import FRAME_BASELINE_KEY, LAYER_SPECS, LayerSpec
from .nodes import (
    make_creative_rt_node,
    make_identity_rt_node,
    make_nodes,
    make_parallel,
    make_shot_rt_node,
)
from .roundtable import build_roundtable
from .state import PipelineState


def _upstream_source_lines(state: dict) -> list[str]:
    """上游登记产物正文行（#401/#404）：导演阐述 / 创意锁定 / 全片锁定卡。

    键名与形状与常识质检共用 ``_qa_upstream_sources`` 这一处——修复环与判官环
    看到的合法来源必须同源，短题面下编剧按它们补的事件才不会在动手改最终
    提示词的那一环被按旧口径删回（#400 复审）。空产物不渲染行（普通运行不多
    一个字）；形状走 ``_upstream_line`` 同款「空值跳过」口径。
    """
    return [f"【{label}】\n{text}"
            for label, text in _qa_upstream_sources(state).items()
            if str(text or "").strip()]


def _theme_repair_injection(state: dict, brief: Brief) -> str:
    """把主题约束与关键帧锚定渲染成 QA/修复消息里的回锚指令；无约束时返回空。"""
    from ..tools.frame_sanity import unsourced_rule

    bundle = state.get("fl2va_prompt_bundle")
    extra = tuple(
        tuple(str(term) for term in group)
        for group in (bundle or {}).get("required_scene_terms", [])
        if group
    )
    req = theme_requirements_text(brief.plot, extra)
    anchor = str((bundle or {}).get("scene_anchor", "")).strip()
    variant = str(brief.variant).upper()
    lines = ["【主题忠实度要求】正文必须完全忠于用户原始主题，人物/地点/动作不得偏离。"]
    if req:
        lines.append(req)
    if anchor and variant in FRAME_VARIANTS:
        lines.append(f"{variant} 场景锚点（正文全程不得离开）：{anchor}")
    # 起步澄清与主题并列，是**合法来源**：少了这条，质检精修会把澄清产出的细节当成
    # 「无中生有」删掉——用户说出口的要求被机器的修复轮静默撤回（issue #29）。
    clarify = as_block(brief.clarifications)
    if clarify:
        lines.append(clarify)
    # 上游登记产物正文与「禁止无中生有」原文同源（#400 复审）：合法来源清单只有一个
    # 家（``frame_sanity``），这里复用同一句原文并把登记正文递进来——短题面下编剧
    # 按导演阐述/创意锁定/全片锁定卡补的事件不许被修复环按旧清单删回。取不到规则
    # 原文是真源被改坏（规则条删/改名），必须显式失败：静默退回第二份旧清单等于
    # 在两处各养一份来源口径，正是本轮要堵的「同一语义只许一处口径」分叉形态。
    rule = unsourced_rule()
    if not rule:
        raise RuntimeError(
            "真源（tools.frame_sanity._SANITY_RULES）里找不到「禁止无中生有」"
            "规则原文——合法来源清单的唯一真源被改坏，阶段 2 修复环拒绝按"
            "第二份自编清单行事（#400 复审）")
    lines.append(f"【禁止无中生有】{rule}")
    upstream = _upstream_source_lines(state)
    if upstream:
        lines.append("【上游登记产物（合法来源）】\n" + "\n\n".join(upstream))
    return "\n".join(lines)


def _qa_upstream_sources(state: dict) -> dict[str, str]:
    """常识质检的「上游已登记产物」合法来源（#401 AC3）：导演阐述 + 创意锁定。

    短题面下编剧按这两份自补事件与动机；判官看不到它们，补全就会被判成
    ``UNSOURCED_DETAIL`` 删回流水账——补全开关与删除开关同时开着。两个键名与
    ``graph.nodes`` 请求里的标签同源（导演阐述 / 创意锁定），别另起名字。
    """
    return {
        "导演阐述": str(state.get("director_brief") or ""),
        "创意锁定": str(state.get("creative_lock") or ""),
        # 全片锁定卡（#404 / spec #400 Q19）：造型锁定、排除清单与缺陷分配也是上游登记
        # 产物——短题面下编剧/美术按它补全的细节同样不该被判「无中生有」。卡片为空时
        # 这一项渲染成空串、在 ``frame_sanity._upstream_line`` 里被跳过，请求不多一个字。
        "全片锁定卡": render_card_text(FilmLockCard.from_state(state)),
    }

# 线性执行顺序（独立子任务在组合节点内并发，整图保持线性、每个节点恰好一次）
# 阶段 1：创意 → 设计 → 分镜 → 首尾帧生图提示词 + 声音；阶段 2：组装视频正文 + 终检
_STAGE1_CHAIN = [
    "producer",
    "director",
    "creative_rt",
    "screenwriter",
    "parallel_designers",  # character ‖ background ‖ prop designers
    "art_director",
    "parallel_image_prompts",  # 人物 ‖ 道具 ‖ 场景 资产图生图提示词（issue #36）
    "storyboard",
    "parallel_decisions",  # shot_rt ‖ identity_rt
    "parallel_visual",     # cinematographer ‖ reference_consistency
    "fl2va_frame_prompts",  # FL2VA 首帧/尾帧融合生图提示词
    "parallel_sound",      # sound_designer ‖ composer
]
_STAGE2_CHAIN = [
    "prompt_engineer",
    "finalize",
]
_LINEAR_CHAIN = _STAGE1_CHAIN + _STAGE2_CHAIN

# 新主干平行链（#406 / ADR 0045）：制片→导演→编剧→设计→美术统筹（含全片锁定登记，
# 旧链的 ``art_director`` 节点同时登记 film_lock）→镜头表定版→逐镜全量词。
# **expand 平行接入**：这条链与旧 ``_STAGE1_CHAIN`` 并列存在，只有
# ``is_mainstream_brief`` 为真（开关＋base+T2VA）时阶段 1 才走它；旧链的圆桌、
# 独立声音‖配乐、整片组装（``prompt_engineer``）全部保留不动——删除是 #409/#410
# 的事，出口切换是 #408 的事（与本票并行）。新链没有阶段 2 节点：逐镜产物即最终产物。
#
# QC 三门（#407）：PRE 在镜头表后、逐镜写词前；POST 在逐镜词写完后；SEQUENCE
# 随后（拼装发生在 #408 的整片组装停用之后，这里先把序列检查放在链尾——拼装
# 出口的最终位置等 #408 定版，本票只保证三门在新链上真实执行并落盘报告）。
_MAIN_STREAM_STAGE1_CHAIN = (
    "producer",
    "director",
    "screenwriter",
    "parallel_designers",  # 全局身份设计：人物‖背景‖道具（产一次、跨镜复用）
    "art_director",        # 美术统筹＋全片锁定登记（同一节点，ADR 0045 设计分两层）
    "mainstream_shots",    # 镜头表定版（在写任何逐镜提示词之前）
    "qc_pre",              # PRE 门：镜头表检查（风险列在此落盘）
    "per_shot_prompts",    # 逐镜全量词：每镜一条自包含提示词
    "qc_post",             # POST 门：逐镜词写完后的确定性项＋语义自评
    "qc_sequence",         # SEQUENCE 门：拼装前序列检查
)


def _stage1_chain_for(brief: Brief) -> list[str]:
    """按 brief 选阶段 1 链（#406）：新主干开关只认 ``is_mainstream_brief`` 一处。

    返回新列表（调用方会切片截断，改元组会抛错）。其余组合一律旧链——包括
    帧变体带开关的旧会话文件（创建口已 422 拒掉，这里只兜住读回后的回退）。
    """
    from ..brief_parser import is_mainstream_brief

    if is_mainstream_brief(brief):
        return list(_MAIN_STREAM_STAGE1_CHAIN)
    return list(_STAGE1_CHAIN)

# 组合节点 → 它折叠的子节点名（``make_nodes`` 里的键）。**折叠这件事只声明在这里一处**：
# ``_combined_node`` 据此组装并行组合、``_FOLDED_NODES`` 由它现推。理由是这张清单曾经**说谎**：
# 三个资产图节点写在 ``_FOLDED_NODES`` 里、注释声称「已折叠进并行组合节点」，而没有任何组合
# 节点返回它们——清单与注释都是手写的第二份真相，谁也没跟着谁改（issue #36，本仓「规则在、
# 接线不在」的第 8 次）。现推之后，「清单说折叠了」与「真的有组合节点跑它」不可能再分家。
#
# ``parallel_decisions`` 不在表里：它折的是**两场圆桌**（``make_shot_rt_node`` /
# ``make_identity_rt_node``），不是 ``nodes`` 表里的角色节点，故它在 ``_combined_node`` 里单列。
_PARALLEL_GROUPS: dict[str, tuple[str, ...]] = {
    "parallel_designers": ("character_designer", "background_designer", "prop_designer"),
    "parallel_image_prompts": ("image_prompt_character", "image_prompt_prop", "image_prompt_scene"),
    "parallel_visual": ("cinematographer", "reference_consistency"),
    "parallel_sound": ("sound_designer", "composer"),
}

# 已折叠进并行组合节点、不再作为独立图节点的角色节点（由上面那张表现推）。
_FOLDED_NODES = frozenset(
    name for group in _PARALLEL_GROUPS.values() for name in group
)

def build_pipeline_graph(model, brief: Brief, config: Config, *, stage: int = 0,
                         chain: list[str] | None = None,
                         refs: list | None = None):
    """构建并编译主管线。stage=0 全图；1 仅阶段 1；2 仅阶段 2。
    chain：可选显式指定节点列表（用于 resume_from_node 截断链）；不传则按 stage 推导。
    refs：可选参考素材登记（issue #41 复审 F2）——图内 agent 的 ``validate_h3_prompt``
    工具在装配期把 ref_meta 封进闭包，向导多参路线 brief.refs 为空时必须由调用方把
    N 资产登记传进来，否则工具层的 N 张覆盖式校验在装配期全盲（外层 QA 轮才查得出）。
    不传则沿用 brief.refs（帧路线与 brief 文件流程的既有行为）。
    返回 (编译图, agents)。"""
    agents = build_role_agents(
        model, brief.refs if refs is None else refs,
        brief.mode, brief.duration, brief.variant,
    )
    nodes = make_nodes(agents, model, brief, config)

    # 只有创意圆桌开判据核对（#402）：镜头评审/身份圆桌评的是可生成性与映射，
    # 套剧情判据清单会让主持人去核与议题无关的项。开关的消费在 roundtable.moderate。
    creative_rt = build_roundtable(
        model, ["producer", "director", "screenwriter"],
        config.roundtable_max_rounds, quality_gate=True)
    shot_rt = build_roundtable(model, ["storyboard", "cinematographer", "feasibility_reviewer"], config.roundtable_max_rounds)
    identity_rt = build_roundtable(model, ["art_director", "reference_consistency"], config.roundtable_max_rounds)

    if chain is None:
        if stage == 1:
            # 阶段 1 按 brief 选链（#406）：新主干会话走新链，其余走旧链。
            chain = _stage1_chain_for(brief)
        elif stage == 2:
            chain = _STAGE2_CHAIN
        else:
            chain = _LINEAR_CHAIN

    g = StateGraph(PipelineState)
    for name in chain:
        fn = _combined_node(name, nodes, shot_rt, identity_rt, creative_rt, model, brief)
        g.add_node(name, fn)
    g.add_edge(START, chain[0])
    for a, b in zip(chain, chain[1:]):
        g.add_edge(a, b)
    g.add_edge(chain[-1], END)
    return g.compile(), agents


def _duplicate_manifest_text(
    duplicates: list[tuple[str, tuple[str, ...]]]) -> str:
    """把**跨类**重名清单拼成人读的报错正文（措辞见 spec #165 E）。

    只处理跨类：类内重复在解析器拿到单份清单时就报并点名了（#178 定案），
    到不了合并处。这里若再留一条「类内重复」分支，它在生产路径上永不执行
    （「永不为红＝没有」）。
    """
    return "；".join(
        f"语义名 {name!r} 同时出现在 {' 与 '.join(categories)}"
        for name, categories in duplicates
    )


def _guard_asset_manifests(inner, brief: Brief):
    """并行组合节点的外层清单重名守卫（issue #175 / spec #165 E）。

    为什么挂在**合并之后、美术统筹之前**：跨类重名只有三份清单合并后才看得见；等到
    用户交回第一张图时台账入库才报，用户已经为这张图付过生成成本，报错点也离撞名处
    太远。这里当场失败并点名两个类别与那个名字。

    为什么套在每个并行组外层而不是点名设计师那一组：要判的东西从
    ``ASSET_MANIFEST_FIELDS`` 现推——只有 patch 里出现清单键时才检查，别的组合节点
    不会写这些键，于是「哪一组是设计师」不必另立一份会漂移的清单（同 #173 从常量
    派生 state 键的理由）。路线判定只住 ``route_emits_asset_prompts`` 一处。
    """
    if not route_emits_asset_prompts(brief):
        return inner

    def node(state):
        patch = inner(state)
        manifests = {
            KIND_LABELS[kind]: [str(name) for name in patch[key]]
            for kind, key in ASSET_MANIFEST_FIELDS.items()
            if key in patch
        }
        duplicates = duplicate_asset_names(manifests)
        if duplicates:
            raise ValueError(
                "设计端资产清单有语义名冲突，停在设计合并处（交图前就该改）："
                + _duplicate_manifest_text(duplicates))
        return patch

    return node


def _combined_node(name, nodes, shot_rt, identity_rt, creative_rt, model, brief):
    """按链位名字返回对应节点实现；组合节点与全图构建共用。

    并行组合按 ``_PARALLEL_GROUPS`` 现推（折叠声明只有那一处）；只有圆桌组合与普通节点
    在这里单列。链位名写错（比如漏了某组的键）会在构建时就取不到实现，不会静默少跑一个
    节点——这正是本仓「规则在、接线不在」要防的形态。
    """
    if name == "creative_rt":
        return make_creative_rt_node(creative_rt, model, brief)
    if name == "parallel_decisions":
        return make_parallel(
            make_shot_rt_node(shot_rt, model, brief),
            make_identity_rt_node(identity_rt, model, brief),
        )
    group = _PARALLEL_GROUPS.get(name)
    if group is not None:
        return _guard_asset_manifests(
            make_parallel(*(nodes[sub] for sub in group)), brief)
    return nodes[name]


@dataclass(frozen=True)
class Stage1RerunPlan:
    """设定级重跑的落点：哪一层的、从哪个节点截断、将重跑几步、哪些产物会被替换。

    确认门照它念（issue #28）：「将重跑 N 步 ＋ 下列产物会被替换」——被替换的是**用户
    已经看过**的产物，且 LLM 生成不可复现同一版本，所以这份清单是用户判断值不值得跑的
    唯一依据。

    带上 ``spec`` 而不是只带它的字符串值：屏幕上要念的层次名（``spec.label``）与「回灌什么」
    都在那份描述里，调用方手上就不必再并排多拿一个同源的参数。
    """

    spec: LayerSpec
    start: str
    nodes: tuple[str, ...]
    artifacts: tuple[str, ...]


# 链上节点产出的产物（人读标签）。**只列可能出现在重跑计划里的节点**：最早的设定级起点是
# 编剧，之前的制作人/导演/创意圆桌永远不在截断链里，给它们编标签就又是一条没人读的接线。
# 有测试核对「重跑计划能碰到的节点」与这张表逐一对应——链上加了节点而表没加，确认门会
# **少报**一件被替换的产物，而用户是凭这份清单决定要不要跑的。
_NODE_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "screenwriter": ("分场剧本",),
    "parallel_designers": ("人物形象设计", "背景设计", "道具设计"),
    "art_director": ("美术统筹", "全片锁定卡"),
    # 三类**资产图**的生图提示词（人物/道具/场景），与「关键帧生图提示词」是两件事：
    # 前者是拿去生成资产参考图的，后者是视频首尾帧（人物/道具/场景已融合在一张里）。
    "parallel_image_prompts": ("人物资产图提示词", "道具资产图提示词", "场景资产图提示词"),
    "storyboard": ("分镜表",),
    "parallel_decisions": ("镜头评审锁定", "身份一致性锁定"),
    "parallel_visual": ("画面细化", "参考一致性素材"),
    "fl2va_frame_prompts": ("关键帧生图提示词（首/尾帧）",),
    "parallel_sound": ("对白与环境声", "配乐"),
    # 新主干两节点（#406）：不在任何设定级重跑计划的起点切片里（重跑计划只对旧链
    # 的节点面成立，见 ``stage1_rerun_plan`` 的链上现推）——但标签表与链面必须
    # 对齐：新链加了节点而这里没加，确认门念的替换清单就会少报（同上条纪律）。
    "mainstream_shots": ("镜头表",),
    "per_shot_prompts": ("逐镜全量描述词",),
    # QC 三门（#407）：报告是检查点要看的件，与逐镜词同批被整段重跑替换——
    # 标签表漏登记会让确认门少报一件被替换的产物（同上条纪律）。
    "qc_pre": ("PRE 门报告",),
    "qc_post": ("POST 门报告",),
    "qc_sequence": ("SEQUENCE 门报告",),
}

# base 模式下这些产物根本不产出：身份评审与参考一致性节点直接返回空串
# （nodes.make_identity_rt_node / _make_reference_consistency_node）；三件资产图提示词
# 是同一形态的路线专属产物——首尾帧把人物/道具/场景**融合**进一张关键帧，没有「每件资产
# 单独出图」这一步，资产图节点直接早退（issue #78 / 父 spec #77）。把它们列进
# 「会被替换」就是对用户说谎——那是不存在、也就无所谓被替换的产物。
_REF_ONLY_ARTIFACTS = frozenset({
    "身份一致性锁定", "参考一致性素材",
    "人物资产图提示词", "道具资产图提示词", "场景资产图提示词",
})


def rerun_silent_nodes(mode: str = "base") -> frozenset[str]:
    """该路线下不会产出任何产物的环节：产物标签**全都**落在「仅多参」集合里。

    确认门用它扣掉「将重跑 N 步」与环节名（issue #81）：资产图节点在首尾帧路线早退、
    返回空更新，``run_stage1`` 只在 update 非空时回调，所以进度行不出现；确认门若照
    ``plan.nodes`` 全切片念，就比用户实际看到的环节多一步，而这句话正是他判断代价的依据。

    从 ``_NODE_ARTIFACTS`` 现推、调用时现算：链上增删节点或调整「仅多参」集合时自动跟随。
    另手写一份节点名清单就会像本仓既往那样——链条变了它不报错，只是悄悄说错。
    """
    if is_ref_mode(mode):
        return frozenset()
    return frozenset(
        name
        for name, labels in _NODE_ARTIFACTS.items()
        if labels and all(label in _REF_ONLY_ARTIFACTS for label in labels)
    )


def stage1_rerun_plan(layer: str, *, mode: str = "base") -> Stage1RerunPlan:
    """设定级层次 → 截断重跑计划（起点、步数、会被替换的产物）。

    起点取自 ``user_revisions.LAYER_SPECS``（层次＝重跑起点，只有一张表）；「跑几步」与
    「替换哪些产物」都从链上现推，不另手写——手写的清单在链变了之后不报错，只会让确认门
    少报一件产物。
    """
    spec = LAYER_SPECS.get(str(layer))
    if spec is None:
        raise ValueError(f"不是设定级层次：{layer!r}")
    if spec.resume_from not in _STAGE1_CHAIN:
        raise ValueError(f"层次的起点不在阶段 1 链上：{spec.resume_from}")
    nodes = tuple(_STAGE1_CHAIN[_STAGE1_CHAIN.index(spec.resume_from):])
    artifacts = tuple(
        label
        for name in nodes
        for label in _NODE_ARTIFACTS.get(name, ())
        if is_ref_mode(mode) or label not in _REF_ONLY_ARTIFACTS
    )
    return Stage1RerunPlan(spec=spec, start=spec.resume_from, nodes=nodes, artifacts=artifacts)


def _run_stage1(brief: Brief, config: Config, *, on_node=None,
                resume_from_node: str | None = None,
                stop_after_node: str | None = None,
                initial_state: dict | None = None,
                on_step_done=None) -> tuple[dict, object, object]:
    """阶段 1：创意/设计/分镜/首尾帧生图提示词/声音。返回 (state, model, agents)。

    on_node：可选回调，每个图节点跑完（有产出）时以节点名调用，供 UI 报进度。
    resume_from_node：从某个节点继续阶段 1（之前的产物由 initial_state 传入），用于中断续跑。
    initial_state：续跑时预填的 state（通常是上次中断时已落盘的 stage_state）。
    on_step_done：可选回调，每次节点完成后立刻以 (node_name, current_state) 调用，
    供调用方增量落盘（防中断丢进度）。
    不组装视频正文；state 可经 session_store 落盘后中断，由 run_stage2 续跑。
    """
    from ..model_factory import build_chat_model

    model = build_chat_model()
    ref_meta = to_tuple(brief.refs)

    # 确定从哪个节点开始跑；中断续跑时跳过已完成节点。链按 brief 选（#406）：
    # 新主干会话走新链，旧链会话走旧链——``resume_from_node`` 的合法性也按所选
    # 链判（在别条链上的节点名进来必须报错，不静默当成从头跑）。
    chain = _stage1_chain_for(brief)
    if resume_from_node:
        if resume_from_node not in chain:
            raise ValueError(f"resume_from_node 不在阶段 1 链中：{resume_from_node}")
        chain = chain[chain.index(resume_from_node):]

    base_state: dict = dict(initial_state or {})
    initial: PipelineState = {
        "brief": brief,
        "mode": brief.mode,
        "variant": brief.variant,
        # 导演台路线选定的模式随图下发（issue #101）：后续按模式分派的节点从 state
        # 读它，而不是各自再回 brief 里取——那份数据在续接 state 与图之间只该有一个来路。
        "director_mode": brief.director_mode,
        "duration": brief.duration,
        "ref_meta": ref_meta,
        "iterations": 0,
        **base_state,  # 续跑时的已有产物
    }
    # 这里曾初始化 ``qa_issues: []``（#334 删）：那个键没有写者，两处读者拿到的永远是
    # 空串——初始化一个永远为空的键只是让人以为「质检结论在这里」。
    # 这里**不清零**计量表（issue #52）：阶段入口清零＝进阶段 2 就把阶段 1 的成本抹掉，
    # 而「跑完的成本」正是指整条流程的累计。账的边界是**一份生成**（换新生成由向导开新账），
    # 不是阶段；续跑进程则先在续跑入口把上一次的成本表接回来（``TokenMeter.restore``）。
    stage_saver.base.mkdir(parents=True, exist_ok=True)
    graph, agents = build_pipeline_graph(model, brief, config, stage=1, chain=chain)
    state: dict = dict(initial)
    stopped_early = False
    for chunk in graph.stream(initial, stream_mode="updates"):
        for node_name, update in chunk.items():
            if update:
                state.update(update)
                stage_saver.save(node_name, update)
                if on_node is not None:
                    on_node(node_name)
                if on_step_done is not None:
                    on_step_done(node_name, dict(state))
            # 检查点停顿（#407）：指定节点跑完即停（不只是不产出——图必须在
            # 这一格截断，后续节点的模型调用绝不能先发生）。停点取自入参，
            # 不在节点里读 state 猜「该不该停」：同一个节点函数在别的链上
            # 还要正常跑完。
            if stop_after_node is not None and node_name == stop_after_node:
                stopped_early = True
                break
        if stopped_early:
            break
    if stop_after_node is not None and not stopped_early and chain:
        # 停点不在本次链上（链被 resume 截断错位）时宁可炸也不静默跑完全链——
        # 静默跑完等于检查点没有停，与没接线同形。
        raise ValueError(
            f"stop_after_node 不在本次阶段 1 链上：{stop_after_node!r}")
    if config.common_sense_qa and not stopped_early:
        state = _stage1_frame_qa_loop(state, brief, agents, model, config)
    # 成本表**不写进 state**（issue #52 复审按 ADR 0005 接线纪律核过）：它没有产品级
    # 读者——落盘由 `session_store.save` 取活账（那份 state 副本会被覆盖），于是写进来
    # 只是多一份没人读的真相。它的产出物是会话文件与阶段 2 断点，两处都直接取活账。
    return state, model, agents


@contextmanager
def _stage_log(stage: int, brief: Brief):
    """阶段的结构化日志边界（体检 §4.5 / P4）：开始/结束/失败三种记录。

    失败走 ``except`` 分支记一条 ``stage_end status=error``（带分类码）再原样抛出——
    日志不是容错层，只是把「这次运行怎么死的」落成盘上的一行。
    """
    path = None
    if run_log_enabled():
        path = run_log.start(default_run_log_path(stage_saver.base.parent, f"stage{stage}"))
    run_log.record("stage_start", stage=stage, mode=brief.mode,
                   variant=brief.variant, duration=brief.duration)
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - 记完原样抛
        run_log.record("stage_end", stage=stage, status="error",
                       error_code=error_code(exc), error=type(exc).__name__)
        raise
    else:
        run_log.record("stage_end", stage=stage, status="ok")
    finally:
        if path is not None:
            run_log.stop()


def run_stage1(brief: Brief, config: Config, **kwargs) -> tuple[dict, object, object]:
    """阶段 1 的入口（外层只管运行日志边界，细节见 ``_run_stage1``）。"""
    with _stage_log(1, brief):
        return _run_stage1(brief, config, **kwargs)


def _stage1_frame_qa_loop(state: dict, brief: Brief, agents, model, config: Config) -> dict:
    """生图提示词有界常识 QA：发现 error 级问题注入 frame_prompt_issues 重生成，最多 max_qa_iterations 轮。"""
    from ..tools.frame_sanity import frame_common_sense_issues
    from ..tools.h3_validator import format_issues
    from .nodes import make_nodes

    # 修订基线是**人的累积**那条循环的入参（ADR 0005 / issue #25）。本循环对当前产物重算，
    # 语义是**替换**：万一上游把它递进来（旧 state、手工改过的会话、续接），当场摘掉——
    # 替换语义不该因为 state 里多了一个键就滑成「以用户上一版为基线」。
    state.pop(FRAME_BASELINE_KEY, None)
    for i in range(config.max_qa_iterations):
        # 横幅回答「在干什么、第几轮」（ADR 0019 决定 3 / 复审 S2）：这个循环原先
        # 只在事件总线上有动静而没人订阅，终端上就是一段没有任何输出的长等待。
        print(format_step_banner("正在质检精修", round_no=i + 1,
                                 total_rounds=config.max_qa_iterations), flush=True)
        bundle_dict = state.get("fl2va_prompt_bundle")
        if not isinstance(bundle_dict, dict):
            break
        issues = frame_common_sense_issues(
            bundle_dict, brief, agents, upstream_sources=_qa_upstream_sources(state))
        errors = [it for it in issues if it.severity == "error"]
        if not errors:
            break
        state["frame_prompt_issues"] = [it.message for it in errors]
        nodes = make_nodes(agents, model, brief, config)
        update = nodes["fl2va_frame_prompts"](state)
        state.pop("frame_prompt_issues", None)
        if isinstance(update, dict):
            state.update(update)
        stage_saver.save(f"frame_qa_{i}", {
            "常识问题": format_issues(errors),
            "重出提示词": state.get("fl2va_prompt_bundle"),
        })
    return state


def run_stage2(state: dict, brief: Brief, config: Config, **kwargs) -> tuple[dict, str]:
    """阶段 2 的入口（外层只管运行日志边界，细节见 ``_run_stage2``）。"""
    with _stage_log(2, brief):
        return _run_stage2(state, brief, config, **kwargs)


def _run_stage2(state: dict, brief: Brief, config: Config, *, model=None, on_node=None, checkpoint_dir=None) -> tuple[dict, str]:
    """阶段 2：注入真实帧描述后组装视频正文 + 有界 QA/theme_guard 精修。返回 (state, 最终提示词)。

    on_node：可选回调，每个图节点跑完（有产出）时以节点名调用，供 UI 报进度。
    checkpoint_dir：可选断点目录。若已有装组初稿断点，跳过组装直接进 QA 精修；
    组装完成后立刻落盘，质检每轮也更新，保证中途崩溃只重跑当前质检轮。
    """
    from ..generation import ref_asset_registry
    from ..model_factory import build_chat_model
    from ..stage2_checkpoint import clear_checkpoint, load_checkpoint, save_checkpoint

    model = model or build_chat_model()
    # N 张素材登记（issue #41）：多参路线的 ref_meta 来自登记（编号按剧本出场顺序），
    # 不是 brief.refs——向导路线的 brief 没有参考图段，登记是链上资产图提示词的衍生物。
    # brief.refs 非空时登记以用户声明为准，行为与旧版逐字一致。
    registry = ref_asset_registry(state, brief)
    ref_meta = to_tuple(registry)
    # QA 精修循环需要 qa / prompt_engineer agent，即便是断点续跑也要先构建
    agents = build_role_agents(model, registry, brief.mode, brief.duration, brief.variant)

    checkpoint = load_checkpoint(checkpoint_dir) if checkpoint_dir else None
    if checkpoint is not None:
        # 值是动态 state 产物（str/dict/list），用 Any 如实表达；用 object 会让
        # 后续 ``merged.get(...)`` 全部变成 object，反而要到处 cast。
        # 只剔 ``final_prompt``：下面会用断点里的草稿重新过一遍组装，旧正文带进来就是
        # 两份口径。#334 起这里不再剔 ``final_report``——那个键已经删掉了（它没有读者）。
        merged: dict[str, Any] = {
            k: v for k, v in state.items() if k not in ("final_prompt",)}
        merged["ref_meta"] = ref_meta
        prompt = str(checkpoint["prompt_draft"])
        # 断点里带着组装那一刻的成本表（issue #52）：组装的钱花在上一个进程里，而它
        # 跑完只落这个断点——不接回来，跳过组装的那次续跑就永远少记这一笔。
        token_meter.restore(checkpoint.get("cost_table"))
        print("[续接] 检测到阶段 2 断点（组装已于此前完成），直接进入质检精修。", flush=True)
    else:
        # 「正在组装」也是 ADR 0019 决定 3 点名的长步骤（复审 S2）。只在实际组装
        # 分支打：断点续跑跳过组装，打出来就是一句假话。
        print(format_step_banner("正在组装视频提示词"), flush=True)
        graph, _ = build_pipeline_graph(model, brief, config, stage=2, refs=registry)
        initial: PipelineState = {
            "brief": brief,
            "mode": brief.mode,
            "variant": brief.variant,
            "duration": brief.duration,
            "ref_meta": ref_meta,
            "iterations": 0,
            # ref_meta 不从旧 state 继承：阶段 1 落下的那份是 brief.refs 的旧口径，
            # 放它覆盖新登记，N 张覆盖式校验就静默退回空清单（issue #41 的接线点）。
            **{k: v for k, v in state.items()
               if k not in ("final_prompt", "brief", "ref_meta")},
        }
        merged = dict(initial)
        for chunk in graph.stream(initial, stream_mode="updates"):
            for node_name, update in chunk.items():
                if update:
                    merged.update(update)
                    stage_saver.save(node_name, update)
                    if on_node is not None:
                        on_node(node_name)

        prompt = merged.get("final_prompt", "")
        prompt, _ = assemble_and_repair(prompt, brief.mode)
        if checkpoint_dir:
            save_checkpoint(checkpoint_dir, prompt_draft=prompt,
                            cost_table=token_meter.snapshot())

    # 有界质检精修：确定性校验 → 有 error 则 qa 给建议 + prompt_engineer 修正
    for i in range(config.max_qa_iterations):
        # 与阶段 1 的生图 qa 循环同一条横幅口径（ADR 0019 决定 3 / 复审 S2）。
        print(format_step_banner("正在质检精修", round_no=i + 1,
                                 total_rounds=config.max_qa_iterations), flush=True)
        issues = validate_prompt(prompt, brief.mode, duration=brief.duration,
                                 variant=brief.variant, ref_meta=ref_meta)
        theme_issues = theme_fidelity_issues(
            prompt,
            plot=brief.plot,
            mode=brief.mode,
            extra_groups=(merged.get("fl2va_prompt_bundle") or {}).get("required_scene_terms", []),
        )
        issues = issues + theme_issues
        if config.common_sense_qa:
            from ..tools.frame_sanity import prompt_common_sense_issues

            issues = issues + prompt_common_sense_issues(
                prompt, brief, agents, upstream_sources=_qa_upstream_sources(merged))
        errors = [i for i in issues if i.severity == "error"]
        if not errors:
            break
        rewire = _theme_repair_injection(merged, brief)
        review = run_agent(
            agents["qa"],
            f"质检以下 H3 提示词并给出修正建议：\n{prompt}\n\n{rewire}\n校验问题：\n{format_issues(issues)}",
        )
        prompt = run_agent(
            agents["prompt_engineer"],
            f"以下 H3 提示词有格式或主题忠实度问题，请修正后重新输出完整提示词。\n"
            f"【模式】{brief.mode} / 时长 {brief.duration}s / 变体 {brief.variant}\n"
            f"{rewire}\n"
            f"【当前提示词】\n{prompt}\n"
            f"【质检建议】\n{review}\n"
            f"【问题清单】\n{format_issues(issues)}",
        )
        prompt, _ = assemble_and_repair(prompt, brief.mode)
        stage_saver.save(f"qa_refine_{i}", {"质检建议": review, "重出提示词": prompt, "主题忠实度校验": format_issues(theme_issues)})
        if checkpoint_dir:
            save_checkpoint(checkpoint_dir, prompt_draft=prompt, status=f"qa_round_{i + 1}",
                            cost_table=token_meter.snapshot())

    prompt, _ = assemble_and_repair(prompt, brief.mode)
    merged["final_prompt"] = prompt
    if checkpoint_dir:
        clear_checkpoint(checkpoint_dir)
    return merged, prompt


def _execute_pipeline(brief: Brief, config: Config, *, frame_descriptions: list[dict] | None = None) -> tuple[dict, Brief]:
    """执行完整管线（阶段 1+2 连续拼接）并返回最终 state 与 brief。"""
    state, model, _agents = run_stage1(brief, config)
    if frame_descriptions:
        state["fl2va_frame_descriptions"] = list(frame_descriptions)
    state, prompt = run_stage2(state, brief, config, model=model)
    state["final_prompt"] = prompt
    return state, brief


def run_pipeline_structured(
    brief: Brief,
    config: Config,
    *,
    generation_id: str = "GEN001",
    topic_id: str = "",
    project_id: str = "",
    frame_descriptions: list[dict] | None = None,
):
    """运行管线并返回剧本、三类生图提示词和视频 H3 提示词。

    frame_descriptions：真实关键帧图片的读图描述（可选；由调用方先 audit_frame_images 得到）。
    """
    from ..generation import result_from_state

    state, brief = _execute_pipeline(brief, config, frame_descriptions=frame_descriptions)
    return result_from_state(
        state, brief, generation_id=generation_id,
        topic_id=topic_id, project_id=project_id,
    )


def run_pipeline(brief: Brief, config: Config) -> str:
    """端到端跑一遍，保持旧接口并只返回最终 H3 提示词。"""
    state, _ = _execute_pipeline(brief, config)
    return str(state.get("final_prompt", ""))
