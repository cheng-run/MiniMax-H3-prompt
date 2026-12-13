"""LangGraph 管线状态定义。

total=False：所有字段可缺省，节点按需返回部分字段。
"""
from __future__ import annotations

from typing import TypedDict

from ..brief_parser import Brief
from ..kinds import ASSET_KIND_FIELDS, ASSET_MANIFEST_KEYS, ASSET_PROMPT_KEYS

__all__ = ["ASSET_KIND_FIELDS", "ASSET_MANIFEST_KEYS", "ASSET_PROMPT_KEYS", "PipelineState"]


# ``ASSET_KIND_FIELDS`` / ``ASSET_PROMPT_KEYS`` 的唯一声明已迁到 ``kinds.py``
# （2026-11-02 体检 P0-5 断环）：``generation`` 与 ``session_store`` 直接依赖那份纯数据，
# 不再为了两个常量拉起整张图。这里再导出只为旧 import 不破。


class PipelineState(TypedDict, total=False):
    # 输入
    brief: Brief
    mode: str  # base | ref | director
    variant: str  # T2VA/I2VA/FL2VA/L2VA
    # 导演台路线选定的生成模式（issue #101）。**必须在这里声明**：LangGraph 只搬运
    # schema 里声明过的键，未声明的键传得进图、到节点手上却没了（静默，#28 实测）。
    # 七值与校验见 ``brief_parser.DIRECTOR_MODES`` / ``validate_director_mode``。
    director_mode: str
    duration: float
    ref_meta: list[tuple[int, str, str]]

    # 前期（串行）
    production_plan: str  # 制片
    director_brief: str  # 导演
    creative_lock: str  # 创意会（圆桌 1）锁定
    script: str  # 编剧
    # 编剧「骨架异议清单」留痕（#401）：短题面自补时编剧记下哪些骨架问题、缺口补了什么
    # 来源，供下一轮修订（剧情层重跑）消费。**必须在这里声明**：LangGraph 只搬运 schema
    # 里声明过的键，漏声明就是「节点写了、下游读不到」的静默断链。
    script_objections: str
    character_design: str  # 人物形象设计师
    background_design: str  # 背景设计师
    prop_design: str  # 道具设计师
    art_design: str  # 美术指导统筹结果
    # 三键必须逐个声明：LangGraph 只搬运 schema 里声明过的键；键名清单见
    # ``ASSET_PROMPT_KEYS``（上面），别在这里另立一份。
    character_image_prompts: list  # 人物资产生图提示词列表（每资产一条，issue #40 起）
    prop_image_prompts: list  # 道具资产生图提示词列表
    scene_image_prompts: list  # 场景资产生图提示词列表
    # 设计端资产清单三键（issue #173 / spec #166 D）：三位设计师回复末尾的
    # ```asset-manifest``` 块解析成「张」的名字列表，出词节点只按它产出并校验名字集合。
    # 名字的唯一声明在 ``kinds.ASSET_MANIFEST_FIELDS``；这里逐个写出来只是因为
    # TypedDict 用类体注解、无法从常量展开——``tests/test_state_contract.py`` 用那条
    # 常量反查这三个声明，漏一个就红。**必须同时**进 ``session_store`` 的持久化白名单，
    # 否则续跑时清单被静默丢弃，出词节点退回「无清单」而没人知道。
    character_asset_manifest: list  # 人物母版清单（粒度到张；空表＝本轮不产母版）
    prop_asset_manifest: list  # 道具母版清单
    scene_asset_manifest: list  # 场景母版清单
    identity_lock: str  # 一致性对齐会（圆桌 3）锁定

    # 视觉（分镜 → 并行决策 → 并行制作）
    shot_table: str  # 分镜
    # 这里曾声明 ``shot_duration_warning``（均分警告）。它只有写者没有读者，
    # 于 #334 删除：警告本来就会打控制台（``[警告] 分镜时长仍是均分``），写进 state
    # 的那一份只被 ``output/stages/*.txt`` 抄成一段给人读的文本——那条路走的是
    # ``StageSaver`` 对任意字符串字段的通用落盘，不需要 schema 里有这个键。
    shot_review_lock: str  # 镜头评审会（圆桌 2）锁定
    visual_design: str  # 摄影指导
    fl2va_prompt_bundle: dict  # FL2VA 融合首帧/尾帧提示词
    fl2va_frame_descriptions: list[dict]  # 真实首尾帧图片的 qwen3.7-plus 读图描述（阶段 2 注入）
    frame_images: list[dict]  # 已入库关键帧图片追溯记录（copy_frame_image 结果）
    subject_defs: str  # 参考资产与一致性（subject_definitions 素材）

    # 声音（并行）
    sound_design: str  # 对白表 + 环境声
    music: str  # 配乐
    # 全片锁定卡（#404，父 spec #400）：音乐意图/排除清单/造型锁定/介质缺陷分配四字段
    # 合并的一张整片级产物，由美术统筹节点登记、写段组装器逐字注入官方字段。**必须在这里
    # 声明**：LangGraph 只搬运 schema 里声明过的键，漏声明就是「美术统筹写了、写段读不到」
    # 的静默断链；同时要进 ``session_store`` 白名单，否则续跑后锁定卡静默消失、段词退回漂移。
    film_lock: dict

    # 新主干平行链（#406 / ADR 0045）。**必须在这里声明**：LangGraph 只搬运 schema
    # 声明过的键——逐镜节点写了这两个键、下游（产物落盘）读不到就是静默断链。
    # 镜头表用独立键而不是复用 ``shot_table``：复用会让旧链续跑分不清这条会话
    # 走的是哪条链（``_progress.last_completed_node`` 的续跑落点也认不出来）。
    mainstream_shot_table: str  # 新主干镜头表（定版后逐镜写词只读它）
    per_shot_prompts: list[dict]  # 逐镜全量词：[{"number": int, "prompt": str}, ...]
    # QC 三门报告（#407 / ADR 0045 决定 6）：``{gate: report.to_dict()}``，
    # 门名取 ``qc_gates.GATE_ORDER`` 那三份。**必须在这里声明**（同上条纪律）：
    # 三门节点写了、下游（检查点裁定入口）读不到就是静默断链——报告进不来，
    # 阻断项就拦不住任何东西。同时要进 ``session_store`` 白名单，否则续跑后
    # 报告静默消失、检查点按「没查过」放行。
    qc_reports: dict

    # 组装 / 质检
    final_prompt: str
    # 这两个键与 ``final_report``（同批）于 #334 删除，留一段说明免得后来者再发明一遍：
    # - ``qa_issues``：只有读者没有写者——自首个提交起就没人写过它，两处读者拿到的
    #   永远是空串；真正的质检问题走的是独立入参键 ``frame_prompt_issues`` 与循环里的
    #   局部变量。
    # - ``final_report``：只有写者没有读者——``finalize`` 把它写进 state，唯一「读」它
    #   的地方是阶段 2 的两处剔除集合（``pipeline`` 里 ``k not in (...)``），那只是
    #   别名集合，不构成读者。
    iterations: int

    # 人的累积修订与它的一轮入参。**必须在这里声明**：LangGraph 只搬运 schema 里声明过的
    # 键，未声明的键在图外传得进去、到节点手上却没了——静默、不报错。2026-09-25（issue #28）
    # 实测：把 setting_revision 放进 run_stage1 的 initial_state 就以为接线完成，三个设计师
    # 节点一个都没拿到它（打桩 run_stage1 的用例照样全绿，因为它们绕过了图）。
    # 画面级那条循环直接调节点，本来不受影响；声明它们是为了**设定级截断重跑**——那条路是
    # 走图跑的：重跑中的首帧节点要看得见累积修订，否则一次设定级重跑会把用户已经谈定的
    # 画面级要求悄悄丢干净（新解出的提示词里一条都不剩）。
    user_revisions: list[dict]  # 累积的用户修订（含已落地标记），真源见 user_revisions.py
    setting_revision: dict  # 本轮那条设定级修订 {layer, text}，只在一次重跑内有效

    # 读图校对记录（issue #44）：语义名 → {sha256, status, description, …}。
    # `description` 是合并后的素材画面事实，下游提示词写作经 ref_asset_registry 消费。
    # **必须在这里声明**：提示词工程师/参考一致性节点读它（经 ref_asset_registry），
    # LangGraph 只搬运声明过的键——漏声明就是「裁决结果到不了下游」的静默断链。
    asset_proofreads: dict
