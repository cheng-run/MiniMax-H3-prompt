"""节点清单：工作台进度条节点名、中文标签、所属模式、并行子项与条件跳过判据的唯一真源。

为什么要有（#415 / spec #414 共享章）：进度条的节点中文名原先前端手抄一份
（``frontend/src/features/sessions/status.ts`` 的 ``NODE_LABELS``）。两份真相必然漂移——
改词节点 ``director_rewrite-01`` 一直显示英文原名，就是因为新节点只加了后端、没回填
手抄表。本模块把清单收敛到**链定义**：链上与并行组合节点从
``graph.pipeline._MAIN_STREAM_STAGE1_CHAIN`` / ``_PARALLEL_GROUPS``
现推，图外步（分段循环、素材循环、导演台规划/写段/打包/交付）的代码名直接取
``api.jobs`` 的节点常量；标签只在这一个文件里写一次，经 ``GET /api/v1/pipeline-nodes``
下发进契约，前端只渲染。

字段口径：
- ``code``：进度事件里 ``job.progress.node`` 的代码名（带段号的步骤只写前缀）；
- ``label``：中文标签；``per_segment`` 为真时用 ``{n}`` 占位段号（前端按事件里的
  两位段号展开，去掉前导零）；
- ``modes``：可能发出该节点的 ``SessionDetail.mode``（base/ref/director）——路线级的
  可见性，变体/生成模式的细分留给 ``skip_when`` 与运行期事件（#416/#417）；
- ``chain``：该节点属于哪条链（``stage1_mainstream`` /
  ``segment`` / ``asset`` / ``director``）——#435 收口后阶段 1 只剩统一链
  一条（单链 ``stage1_mainstream``，base/ref/director 共走，ref 的逐镜/QC
  节点在节点内早退），消费方按 ``chain`` 取集合即可，不再有第二套阶段 1 节点供选；
- ``children``：并行组合节点折叠的子节点代码（从 ``_PARALLEL_GROUPS`` 现推）；
- ``skip_when``：条件跳过判据的人读说明（机器判据仍住 ``brief_parser`` 的路线函数）；
- ``director_modes``：导演台路线内部的生成模式细分（空＝四种导演台模式都列出）——
  r2v 不该看见首帧词/尾帧词，i2v/fl2v 不该看见 r2v 的素材循环节点（#437 retro）。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .graph.pipeline import (
    _MAIN_STREAM_STAGE1_CHAIN,
    _PARALLEL_GROUPS,
)

# 路线模式词表：与 ``SessionDetail.mode`` 同源（base/ref/director）。
# ``MODES_BASE`` 含 director（#426/#428/#432）：新主干链从此有 base 与导演台 t2v/i2v/r2v
# 三格会话共走（选链判据住 ``is_mainstream_brief`` 一份），三格的进度格必须同在清单
# 里——modes 不含 director 时前端进度条按 modes 过滤会把整条新主干链格全数藏掉。
# 这是模式的呈现面，不是选链面：放行哪一格仍只由 ``is_mainstream_brief`` 说了算，
# 清单这边只声明「这些模式下可能发出该节点」，与 #415 既有 modes 口径同源。
MODES_BASE = ("base", "director")
# 统一链（#435）：base/ref/director 共用同一条链，公共步骤三种路线都能看见；
# ref 的逐镜/QC 节点在节点内早退，进度按跳过不计。
MODES_CHAIN = ("base", "ref", "director")
MODES_DIRECTOR = ("director",)
# 分段循环现行只有 ref（恒走分段，含 1 段直出）；导演台有自己的段循环节点。
# #437 retro 修正：旧值含 base 是链切换遗留，base 三档已恒不进段循环（#408/#410/#435），
# 继续列着会让 base 会话的节点面板永远挂四格「未开始」的分段节点（用户 2026-12-19 实测
# 报「节点面板乱套」的同族形态）——「哪些路线真会走这条链」只认现行事实。
MODES_SEGMENT = ("ref",)
# 素材循环只在素材台账路线（ref 与导演台 r2v）里发生。
MODES_ASSET = ("ref", "director")
# ref 带意见改词只在 ref 路线出现（#425）：标签与导演台改词同模板、码单列。
MODES_REF = ("ref",)

# 导演台生成模式的可见性细分（#437 retro）：``modes`` 只到路线级（base/ref/director），
# 导演台四种生成模式（t2v/i2v/fl2v/r2v）共用 director 一格，r2v 的节点面板于是也列出
# 首帧词/尾帧词这些它永远不跑的格，全显示「未开始」——用户 2026-12-19 实跑当场指出
# 「导演台 r2v 要什么首帧词」。空元组＝不限导演台模式；非空＝只在这些模式出现。
# 判据与 ``director/frames.give_images_for``、``tailframe.tailframe_segment_types``
# 同一来源（段有没有首/尾帧槽），这里只是把「哪些模式可能有槽」登记成清单字段。
DIRECTOR_MODES_R2V = ("r2v",)
DIRECTOR_MODES_FRAMES = ("i2v", "fl2v")
DIRECTOR_MODES_TAILFRAME = ("fl2v",)

# 统一阶段 1 链上、只在导演台某些生成模式出现的节点（其余链节点四模式共用）。
# 资产图提示词组与参考一致性只在产出资产图的 r2v 执行（``_SKIP_WHEN`` 同口径）；
# 首尾帧词只在有帧链槽的 i2v/fl2v 执行。
_DIRECTOR_MODES_BY_CODE: dict[str, tuple[str, ...]] = {
    "parallel_image_prompts": DIRECTOR_MODES_R2V,
    "image_prompt_character": DIRECTOR_MODES_R2V,
    "image_prompt_prop": DIRECTOR_MODES_R2V,
    "image_prompt_scene": DIRECTOR_MODES_R2V,
    "reference_consistency": DIRECTOR_MODES_R2V,
    "fl2va_frame_prompts": DIRECTOR_MODES_FRAMES,
}


@dataclass(frozen=True)
class NodeSpec:
    """一条节点清单条目（契约 ``PipelineNodeOut`` 的投影源）。"""

    code: str
    label: str
    modes: tuple[str, ...]
    chain: str
    children: tuple[str, ...] = ()
    skip_when: str = ""
    per_segment: bool = False
    # 导演台路线内部的生成模式细分：空＝四种导演台模式都列出；非空＝只在这些模式列出
    # （见文件头 ``DIRECTOR_MODES_*`` 常量）。其他路线不看这个字段。
    director_modes: tuple[str, ...] = ()


# 标签的唯一住处。加节点（链上或图外步）必须在这里补一行——``tests/test_node_manifest.py``
# 会反查 ``api/jobs.py`` 真正发出的节点名，漏补即红（不再靠人记着同步前端）。
_LABELS: dict[str, str] = {
    # 统一阶段 1 链（#435 旧链删除后唯一链；镜头表节点取代旧 storyboard）
    "producer": "制片",
    "director": "导演",
    "screenwriter": "编剧",
    "parallel_designers": "人物与场景设计",
    "character_designer": "人物设计",
    "background_designer": "背景设计",
    "prop_designer": "道具设计",
    "art_director": "美术指导",
    "parallel_image_prompts": "资产图提示词",
    "image_prompt_character": "人物资产图提示词",
    "image_prompt_prop": "道具资产图提示词",
    "image_prompt_scene": "场景资产图提示词",
    "parallel_visual": "视听设计",
    "cinematographer": "摄影指导",
    "reference_consistency": "参考一致性",
    "fl2va_frame_prompts": "首尾帧提示词",
    # 新主干链（#406/#407）：镜头表定版 → QC 三门 → 逐镜写词
    "mainstream_shots": "镜头表定版",
    "qc_pre": "QC 前检",
    "per_shot_prompts": "逐镜写词",
    "qc_post": "QC 词检",
    "qc_sequence": "QC 序列检",
    # 新主干检查点之后的续段（写镜 / 收尾；#407）
    "mainstream_continue": "续段执行",
    # 分段循环（现行只有 ref；``MODES_SEGMENT`` 仍含 base 是旧链遗留 #445）
    "segment_plan": "分段规划",
    "segment_write": "第 {n} 段写词",
    "segment_validate": "第 {n} 段校验",
    "segment_assemble": "拼接",
    # 素材循环（ref / 导演台 r2v）
    "asset_write": "素材出词",
    "asset_proofread": "素材校对",
    "asset_reword": "素材改词",
    "asset_restore": "恢复原文",
    "asset_replace": "素材替换",
    # 导演台阶段 2 与段循环、交付
    "director_opening_frame": "开场帧",
    "director_plan": "段规划",
    "director_segment_write": "第 {n} 段运动词",
    "director_firstframe_batch": "批量段首帧词",
    "director_firstframe": "第 {n} 段首帧词",
    "director_tailframe": "第 {n} 段尾帧词",
    "director_finalize": "第 {n} 段收尾",
    "director_rewrite": "第 {n} 段改词",
    # ref 带意见改词（#425）：与导演台改词同是「第 N 段改词」但标签不许重名
    # （进度条两格长得一样用户分不清卡在哪，test_node_manifest 钉着）——用
    # 「正文改词」点明它只换画面正文，与导演台整段改词在文案上可区分。
    "ref_rewrite": "第 {n} 段正文改词",
    "director_pack": "打包",
    "director_delivery": "交付归档",
}

# 条件跳过判据（人读；机器判据住 ``brief_parser`` 的路线函数）。没列的节点按链恒跑。
_SKIP_WHEN: dict[str, str] = {
    "parallel_image_prompts":
        "仅产资产图提示词的路线（ref 与导演台 r2v）执行；base 与导演台 t2v/i2v/fl2v 早退",
    "image_prompt_character":
        "随资产图提示词组合节点条件产出：仅 ref 与导演台 r2v",
    "image_prompt_prop":
        "随资产图提示词组合节点条件产出：仅 ref 与导演台 r2v",
    "image_prompt_scene":
        "随资产图提示词组合节点条件产出：仅 ref 与导演台 r2v",
    "reference_consistency":
        "仅产资产图提示词的路线（ref 与导演台 r2v）执行；其余路线返回空串",
    "fl2va_frame_prompts":
        "仅要关键帧的路线执行（base 帧链变体、导演台 i2v/fl2v）；ref 与 T2VA 跳过",
    "mainstream_continue":
        "仅新主干会话在镜头表审/词终审决议后续跑时出现（写镜或收尾）",
    "segment_plan":
        "仅走分段循环的路线出现（现行只有 ref，恒走分段、含 1 段直出）；"
        "base 三档恒不进（旧链 >10 秒阈值已退役，legacy #445 核查）",
    "segment_write":
        "仅分段循环出现（现行只有 ref，恒走分段、含 1 段直出；base 三档恒不进）",
    "segment_validate":
        "仅分段循环出现（现行只有 ref，恒走分段、含 1 段直出；base 三档恒不进）",
    "segment_assemble":
        "仅分段循环收尾出现（现行只有 ref，恒走分段、含 1 段直出；base 三档恒不进）",
    "asset_write":
        "仅素材台账路线（ref 与导演台 r2v）执行",
    "asset_proofread":
        "仅素材台账路线（ref 与导演台 r2v）执行",
    "asset_reword":
        "仅素材台账路线（ref 与导演台 r2v）且用户选择改词再掷时出现",
    "asset_restore":
        "仅素材台账路线（ref 与导演台 r2v）且用户选择恢复原文时出现",
    # #427 汇合集成分支尖端（#434）时两项登记撞同一位置：两格是并列的图外/导演台步，
    # 各保留一份人读说明，不互覆盖（同一语义只许一处口径，但两格语义不同、各写各的）。
    "director_opening_frame":
        "恒列（#427）：i2v/fl2v 经开场首帧待办收图；t2v/r2v 报已跳过、不消失",
    "asset_replace":
        "仅导演台 r2v 素材循环走完后、用户替换已定稿参考素材时出现（#434）",
    "director_firstframe_batch":
        "仅导演台 i2v 多段的硬切段（段 2..N）需要批量段首帧词",
    "director_firstframe":
        "仅带首帧槽的段（i2v 硬切段、fl2v 切镜段）产出",
    "director_tailframe":
        "仅带尾帧槽的段（运镜/收尾段）；fl2v 的 ending 有作者全片尾帧时跳过",
    "director_finalize":
        "段视频收下且同步判帧通过后才跑（段循环内部收尾）",
    "director_rewrite":
        "仅用户按意见改已通过段词时出现",
    "ref_rewrite":
        "仅 ref 用户按意见改已通过段画面正文时出现（#425）",
}


def _spec(
    code: str,
    modes: tuple[str, ...],
    chain: str,
    *,
    children: tuple[str, ...] = (),
    per_segment: bool = False,
    director_modes: tuple[str, ...] = (),
) -> NodeSpec:
    """按代码名拼条目；标签缺失是编码错误（``_LABELS`` 就是唯一真源）。"""
    return NodeSpec(
        code=code,
        label=_LABELS[code],
        modes=tuple(modes),
        chain=chain,
        children=tuple(children),
        skip_when=_SKIP_WHEN.get(code, ""),
        per_segment=per_segment,
        director_modes=tuple(director_modes),
    )


def build_node_manifest() -> tuple[NodeSpec, ...]:
    """按链定义现推节点清单（每次调用现取，链常量增删自动跟随）。

    顺序即进度条的展示顺序：统一阶段 1 链（#435 后无旧链并列）→ 分段循环 →
    素材循环 → 导演台图外步。
    """
    # 图外步的代码名直接取 ``api.jobs`` 的常量：那是真正拼进 ``job.progress.node``
    # 的值，清单再抄一份字面量就会在改常量时静默指向旧名。延迟导入避免 graph ↔ api
    # 的模块级环（jobs 只在真正取清单时才加载）。
    from .api import jobs

    specs: list[NodeSpec] = []
    seen: set[str] = set()

    def add(spec: NodeSpec) -> None:
        if spec.code in seen:
            return
        seen.add(spec.code)
        specs.append(spec)

    def add_chain(chain: Sequence[str], modes: tuple[str, ...], name: str) -> None:
        for code in chain:
            children = _PARALLEL_GROUPS.get(code, ())
            add(_spec(code, modes, name, children=children,
                      director_modes=_DIRECTOR_MODES_BY_CODE.get(code, ())))
            for child in children:
                # 子项与组合节点同链、同模式；进度条展开子项时读的就是这些条目。
                # director_modes 也按子项各自的代码取（``reference_consistency`` 与
                # 同组 ``cinematographer`` 的适用模式不同：前者只跟资产图路线）。
                add(_spec(child, modes, name,
                          director_modes=_DIRECTOR_MODES_BY_CODE.get(child, ())))

    add_chain(_MAIN_STREAM_STAGE1_CHAIN, MODES_CHAIN, "stage1_mainstream")
    # 新主干检查点决议后的续段 job（写镜或收尾）：名字不在链常量里，但同样发进度。
    add(_spec(jobs.MAINSTREAM_CONTINUE_NODE, MODES_BASE, "stage1_mainstream"))
    # 分段循环（现行只有 ref，见 ``MODES_SEGMENT``）。代码名带段号的前缀
    # 在 jobs 里用常量拼，这里标 per_segment，前端按事件里的两位段号展开模板。
    add(_spec(jobs.SEGMENT_PLAN_NODE, MODES_SEGMENT, "segment"))
    add(_spec(jobs.SEGMENT_WRITE_NODE, MODES_SEGMENT, "segment", per_segment=True))
    add(_spec(jobs.SEGMENT_VALIDATE_NODE, MODES_SEGMENT, "segment", per_segment=True))
    add(_spec(jobs.SEGMENT_ASSEMBLE_NODE, MODES_SEGMENT, "segment"))
    # ref 带意见改词（#425）：图外步、按段展开——码取 jobs 常量，与进度事件同源。
    add(_spec(jobs.REF_REWRITE_NODE, MODES_REF, "segment", per_segment=True))

    # 素材循环（ref / 导演台 r2v）
    add(_spec(jobs.ASSET_WRITE_NODE, MODES_ASSET, "asset",
              director_modes=DIRECTOR_MODES_R2V))
    add(_spec(jobs.ASSET_PROOFREAD_NODE, MODES_ASSET, "asset",
              director_modes=DIRECTOR_MODES_R2V))
    add(_spec(jobs.ASSET_REWORD_NODE, MODES_ASSET, "asset",
              director_modes=DIRECTOR_MODES_R2V))
    add(_spec(jobs.ASSET_RESTORE_NODE, MODES_ASSET, "asset",
              director_modes=DIRECTOR_MODES_R2V))
    # 素材替换（#434）：不在链上、只对导演台 r2v（循环外的粗动作与循环 step 分开）。
    add(_spec(jobs.ASSET_REPLACE_NODE, MODES_DIRECTOR, "asset",
              director_modes=DIRECTOR_MODES_R2V))

    # 导演台阶段 2、段循环、打包与交付
    add(_spec(jobs.DIRECTOR_OPENING_NODE, MODES_DIRECTOR, "director"))
    add(_spec(jobs.DIRECTOR_PLAN_NODE, MODES_DIRECTOR, "director"))
    # 写段节点同一个代码名服务两处（#430）：阶段 2 整表写（代码无段号后缀）与
    # 段循环补写缺席运动词（代码带 NN 后缀）；清单按带段号形态标 per_segment，
    # 前端展开模板对两种事件都成立（无后缀事件保持原名展示，不回归）。
    add(_spec(jobs.DIRECTOR_WRITE_NODE, MODES_DIRECTOR, "director", per_segment=True))
    add(_spec(jobs.DIRECTOR_FIRSTFRAME_BATCH_NODE, MODES_DIRECTOR, "director",
              director_modes=DIRECTOR_MODES_FRAMES))
    add(_spec(jobs.DIRECTOR_STEP_FIRSTFRAME, MODES_DIRECTOR, "director",
              per_segment=True, director_modes=DIRECTOR_MODES_FRAMES))
    add(_spec(jobs.DIRECTOR_STEP_TAILFRAME, MODES_DIRECTOR, "director",
              per_segment=True, director_modes=DIRECTOR_MODES_TAILFRAME))
    add(_spec(jobs.DIRECTOR_STEP_FINALIZE, MODES_DIRECTOR, "director", per_segment=True))
    add(_spec(jobs.DIRECTOR_REWRITE_NODE, MODES_DIRECTOR, "director", per_segment=True))
    add(_spec(jobs.DIRECTOR_PACK_NODE, MODES_DIRECTOR, "director"))
    add(_spec(jobs.DIRECTOR_DELIVERY_NODE, MODES_DIRECTOR, "director"))

    return tuple(specs)
