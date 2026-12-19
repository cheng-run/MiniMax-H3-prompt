"""生成会话的显式步骤机（D2 §4 / issue #216）。

它只回答「下一步该干什么」：现行八路线（#435 / ADR 0045）共用统一阶段 1 链；base 三档
与导演台四模式停两处主流检查点（``mainstream_shot_review``／``mainstream_prompt_review``），
再按路线收尾（主流直出／阶段 2 规划写段／素材循环→段循环）；ref 在阶段 1 节点内早退，
阶段 1 收尾仍停旧审查卡 ``stage1_review``。不提问、不画界面、不读写会话文件——那些是
调用方的事（今天是旧终端向导，D2 之后还有执行器）。

纯数据 + 纯函数：事实进、动作出。同一份声明接不同的执行器，这正是后续票能直接复用
它、而不必再抄一遍顺序的原因（``ui/wizard_base`` 就是今天那个执行器适配层）。

**legacy 口径（#445 可达性核查结论，下同）**：本模块保留的旧链词汇只作旧会话兼容读与
历史事件重放，不是现行八路线的分叉：

- ``ACTION_STAGE1_REVIEW``：现行唯一生产者是 ref 的阶段 1 收尾——``api.jobs`` 的
  ``_finish_succeeded`` 在 ``_mainstream_checkpoint_kind`` 返回 None 时落回这张卡，而
  现行八路线里只有 ref 走该分支（ref 的阶段 1 审查与设计级修订仍用这张卡，不是 legacy）；
  base 三档与导演台四模式都由 ``_mainstream_checkpoint_kind`` 挂两张主流检查点。
- ``ACTION_FRAME_SUBMISSION``：现行八路线**无生产者**，纯 legacy。唯一挂出点是
  ``api.jobs._decide`` 的 ``stage1_review`` 批准分支（``needs_frame_submission_for_brief``
  为真时）；现行只 ref 持 ``stage1_review``，创建口把 ref 的 variant 固定成 T2VA
  （``api.routes.sessions.REF_VARIANT``），该判据为假，且 ref 批准先转素材循环。旧 base
  帧链会话里已挂的 ``frame_submission`` 待办仍由 ``_decide`` 的 ``frame_submission``
  分支决议，保留为旧会话兼容读。
- ``next_action``：生产调用方只剩旧终端向导适配层 ``ui.wizard_base.drive``；工作台的
  续跑判据住在 ``api.jobs._resume_step``，不经这里。
- ``resolve``：生产代码无调用方，只有 ``tests/test_step_machine.py`` 直接调用钉旧链转移
  形状；不要在新生产路径上接这条转移。
- ``LONG_FORM_MIN_SECONDS``／``is_long_form``：旧链 base「>10 秒进分段」阈值。现行
  ``api.jobs._needs_segment_loop`` 对 mainstream brief 恒返回 False，末项 ``is_long_form``
  被 ``brief.is_ref`` 短路，生产路径已无实际消费者。
"""
from __future__ import annotations

from dataclasses import dataclass

from .brief_parser import (
    FRAME_VARIANTS,
    Brief,
    director_frame_variant,
    is_director_mode,
)
from .user_revisions import LAYER_FRAME, LAYER_SPECS

# ---------------------------------------------------------------------------
# 会话状态（D2 spec §4.1）
# ---------------------------------------------------------------------------
# 与 ``session_store.STATUS_*`` **不是一套**：那边是向导今天落盘的状态名
# （``awaiting_frames`` / ``stage1_running`` / …），这里是 spec 的会话状态词汇。
# 两者的映射只住在适配层（``ui/wizard_base``），步骤机不认识落盘格式。
STATUS_CREATED = "created"
STATUS_RUNNING = "running"
STATUS_AWAITING_HUMAN = "awaiting_human"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_INTERRUPTED = "interrupted"

STATUSES = (
    STATUS_CREATED,
    STATUS_RUNNING,
    STATUS_AWAITING_HUMAN,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_CANCELLED,
    STATUS_INTERRUPTED,
)

# 只有「已交付」是终态：失败/取消/中断都能再推进一次（spec §4.1 的「可 advance」列）。
TERMINAL_STATUSES = (STATUS_COMPLETED,)

# 可以起推进的状态。``running``（有 job 在跑）与 ``awaiting_human``（须先 resolve）
# 不在其中——这是 spec 里那条 409 的出处。
ADVANCEABLE_STATUSES = (
    STATUS_CREATED,
    STATUS_FAILED,
    STATUS_CANCELLED,
    STATUS_INTERRUPTED,
)

# ---------------------------------------------------------------------------
# 人工待办与步骤（spec §4.3）
# ---------------------------------------------------------------------------
# legacy 口径（#445 核查）：旧链的阶段 1 审查卡。现行八路线下唯一生产者是 ref 的
# 阶段 1 收尾（``api.jobs._finish_succeeded`` 在 ``_mainstream_checkpoint_kind`` 返回
# None 时落到这张卡，而现行路线里只有 ref 走该分支）；base 三档与导演台四模式停
# ``mainstream_shot_review``／``mainstream_prompt_review`` 两张卡（见下）。
# 这张卡对 ref 仍是现行能力（审查与设计级修订），不是 legacy 别名；旧会话兼容读与
# 历史事件重放也认它（``workbench_store.ensure_asset_manifest_derived`` 等按它认阶段
# 1 完成事实）。真正 legacy 的是从它批准转出 ``frame_submission``／
# ``director_start_image`` 的旧分支（见下一条）。
ACTION_STAGE1_REVIEW = "stage1_review"
# 第二个人工待办（D4 spec §9）：旧链帧链「通过审查后先收关键帧」的待办。
# 它不是新事件类型——仍走既有的 ``action_item.created``（十种闭合不变）。
# legacy（#445 核查结论）：现行八路线**无生产者**。唯一挂出点在 ``api.jobs._decide``
# 的 ``stage1_review`` 批准分支（``needs_frame_submission_for_brief`` 为真时）；
# 现行只 ref 持 ``stage1_review``，创建口把 ref 的 variant 固定为 T2VA（``REF_VARIANT``），
# 该判据为假，且 ref 批准先转素材循环。保留给旧 base 帧链会话已挂的 pending 卡决议与
# 重放读法；新链帧路线收的是首帧词（``fl2va_frame_prompts`` 节点产词）而不是交图，
# 不要把这句当现行帧提交入口宣传。
ACTION_FRAME_SUBMISSION = "frame_submission"
# 第三个人工待办（D6 spec §8）：长片每段一次「交本段视频」。每段恰好一个，载荷带段号；
# 等待期间会话是 ``awaiting_human``。同样复用既有 ``action_item.created``。
ACTION_SEGMENT_VIDEO = "segment_video"
# 第四个人工待办（D7 spec §6.3 / D7 修订 #279 / #282）：素材循环里每件参考素材一次
# 「交这张生成的资产图」。两种载荷形态：交图（``asset_id``）与放弃这一件
# （``decision=abandon_asset``，不带图）。校对不通过时另有五档**显式决议值**
# （四选出路 + 恢复原文，见下面的 ``EXPLICIT_ASSET_DECISIONS``）——它们回答的是
# 「下一轮怎么来 / 这一件怎么定」，**都不是放行键**：没有「降低标准直接通过」这一档。
ACTION_ASSET_IMAGE = "asset_image"
# 第五个人工待办（D8 spec §5.6 / §7）：导演台 i2v/fl2v 在阶段 1 审查通过之后、规划之前
# 收开场首帧（必填）与全片尾帧（可选）。它不是 base 的 ``frame_submission``——串用会让
# 「哪条路线产什么」重新散落（ADR 0020）。载荷仍是 ``action_item.created``（十种闭合不变）。
ACTION_DIRECTOR_START_IMAGE = "director_start_image"
# 第六个人工待办（D8 §5.6 / #264）：切镜段的段首帧不是开场首帧——它按段产出，用户在
# 段循环里逐段挂。复用 ``asset_id`` 载荷与十种闭合事件，不新造第二种交图方式。
ACTION_DIRECTOR_SEGMENT_IMAGE = "director_segment_image"
# 第六个四分之一（#431 fl2v 换图第二档）：某段尾帧**图**的交回卡。它不是段首图卡
# （``director_segment_image`` 收的是切镜段首帧图，推进的是「词在、等图」）——它收的
# 是用户拿尾帧词生成的本段终点图、换掉上一版终点图时会选的动作。单独一个 kind 的
# 理由与段图同源：事件与待办回显必须能分清「交第 N 段首帧图」与「换第 N 段尾帧图」，
# 混用一个 kind 会让换图作废半径（本段＋紧邻下一引导段）在日志里找不到落点。
# 它不由步进机自动挂出——只在段已成片、用户明确要换尾帧图时由前端发起
# （新增入口动作，见 ``api.jobs`` 的 ``submit_segment_tailframe`` 裁定支）；步进机
# 只认它的决议事实（``DECISION_SUBMIT_SEGMENT_TAILFRAME``），不产这张卡。
ACTION_DIRECTOR_SEGMENT_TAILFRAME = "director_segment_tailframe"
# 第六个四分之二（#429 i2v 换图第二档）：某段首帧**图**的交回卡。它不是段图卡
# （``director_segment_image`` 收的是「先图后词」阶段第一次交图，推进的是「词在、
# 等图」）——它收的是段已成片、用户明确要换本段首帧图时选的动作。单独一个 kind
# 的理由与段尾帧卡（``director_segment_tailframe``，#431）同源：事件与待办回显必须
# 能分清「交第 N 段首帧图（第一次）」与「换第 N 段首帧图（作废本段）」，
# 混用一个 kind 会让换图作废半径（只本段，硬切不级联）在日志里找不到落点。
# 它不由步进机自动挂出——只在段已成片、用户明确要换首帧图时由前端发起
# （专用端点 ``director/image-swap`` 第二档，见 ``api.jobs.replace_director_image``）；
# 步进机只认它的决议事实（``DECISION_SUBMIT_SEGMENT_FIRSTFRAME``），不产这张卡。
ACTION_DIRECTOR_SEGMENT_FIRSTFRAME = "director_segment_firstframe"
# 第六个半（#386 / ADR 0043 的先图后词）：i2v 多段的段 2..N 首帧词**一次挂出**、按段
# 审批。它不是交图待办——approve 只把该段推进到 ``director_segment_image``；revise
# 带该段意见重出词。与段图分开一个 kind 才回答得了「这里有 N 段词等你审」。
ACTION_DIRECTOR_FIRSTFRAME_REVIEW = "director_firstframe_review"
# 第六个半之续（#430 fl2v）：有尾帧槽的段型（``camera_same``／``camera_cut``／``ending``）
# 的尾帧词同形审批。一段一待办、载荷与首帧词审批同形（段号＋approve/revise），
# 只认生成模式判据（主流 fl2v）才挂——它不是新审批状态机，只是同一种「文字裁定」
# 事实的第二档；事实读法与首帧词共用 ``api.jobs._director_frame_prompt_approved``。
ACTION_DIRECTOR_TAILFRAME_REVIEW = "director_tailframe_review"
# 第七个人工待办（D8 §12 / #266）：全部段通过后的交付归档。它是这条路线**唯一**的
# 交付闸门——成片与最终包都由用户在导演台导出、再作为本会话素材交回，项目不拼片。
# 载荷带两个必填素材 id（成片 mp4 与最终包 zip），同样是 ``action_item.created``。
ACTION_DIRECTOR_DELIVERY = "director_delivery"
# 第八个人工待办（#279 §补交口 / #284）：素材循环走完之后、阶段 2 之前，问一次
# 「要不要补交素材视频/音频」。它是**阻塞的**，但两条答案都能点下去——「没有，就这样」
# 也是一个明确决定。理由与终端向导那句「还要交回素材视频/音频吗？（默认否）」等价：
# 把「确实没有」变成可恢复的事实，而不是靠隐含的先后顺序跳过。
ACTION_ASSET_EXTRA = "asset_extra"
# 新主干（#407 / ADR 0045）的两处人工检查点。它不是 ``stage1_review`` 的别名：
# 旧链的审查是「整段阶段 1 产物一次审」，新链的停点是「镜头表定版后审规划」
# 与「逐镜词过 PRE/POST 门后终审语义项」——两个问题、两个出口，复用
# ``stage1_review`` 会让 ``_resume_step`` 的旧判据把新链带回阶段 2。
# 载荷仍复用既有 ``action_item.created``（十种闭合不变）。
ACTION_MAINSTREAM_SHOT_REVIEW = "mainstream_shot_review"
ACTION_MAINSTREAM_PROMPT_REVIEW = "mainstream_prompt_review"

STEP_STAGE1 = "stage1"
STEP_STAGE2 = "stage2"
# 导演台的打包步骤（D8 spec §5.2 / #263）：阶段 2 的规划＋写段之后、段循环之前。
# 它有独立产物（zip）、独立失败路径与独立 job kind（``pack``），且是唯一写二进制
# 产物的步骤——所以单独占一档阶段标签，不挤进 ``stage2``。
STEP_PACKING = "packing"
# 段循环的阶段标签（D6 spec §5.2）：现行用于 ref（素材循环后恒走分段，含 1 段直出）与
# 导演台打包后的段循环（#263 / #264）；base 三档已恒不进段循环（#408/#410）。只用于
# ``job.progress`` 与任务记录，**不是**会话状态——会话仍是既有七态里的
# ``running``/``awaiting_human``。
STEP_SEGMENTING = "segmenting"
# ref 在阶段 1 与阶段 2 之间的素材循环（D7 spec §5.2）：同样是阶段标签而不是会话状态。
# 注入卡不单独占一档（它是进阶段 2 前的最后一件产物）。
STEP_ASSET_LOOP = "asset_loop"
# 素材循环走完、阶段 2 开头之间的**补交档**（#279 §补交口 / #284）：一次阻塞的人工
# 决定（交完了 / 没有）。它与 ``asset_loop`` 分开占一档，是因为两者回答的问题不同——
# 前者在逐件定稿，后者在问「还要不要补视频/音频」；复用 ``asset_loop`` 会让进度条
# 在补交口仍显示「素材循环」，用户看不出循环已经走完。
STEP_ASSET_EXTRA = "asset_extra"

# 进度事件允许的 stage 取值从这份声明派生（``workbench_store._PROGRESS_STAGES``），
# 加阶段时不再改第二份表。顺序即导演台的实际执行顺序。
STEPS = (STEP_STAGE1, STEP_ASSET_LOOP, STEP_ASSET_EXTRA, STEP_STAGE2, STEP_PACKING,
         STEP_SEGMENTING)

# 长片阈值（D6 spec §3 的历史口径：>10 秒）：**legacy（#445 核查）**——旧链「base
# 超过 10 秒才进机械拆段」的产品阈值，集中在这里一处判定。现行统一链下 base 三档恒
# 不进段循环（``api.jobs._needs_segment_loop`` 对 mainstream brief 返回 False），该函数
# 末尾只剩 ref 一支（``brief.is_ref or is_long_form(...)`` 中 ``is_long_form`` 被
# ``brief.is_ref`` 短路），本常量与 ``is_long_form`` 在生产路径上已无实际消费者；保留
# 只为 tests 回归钉与旧读法。前端 ``progress.ts`` 另有一份同值展示常量，不是这条阈值
# 的第二真源。确认无消费者后可单独删除本常量与谓词，不与注释修正混做。
LONG_FORM_MIN_SECONDS = 10.0

# 需要人工提交关键帧的变体。D4 spec §9 原本只有帧链（FL2VA）走第二道待办；#419 放行
# I2VA 后它入集（与 FL2VA 同样先收帧再进逐镜交付）；L2VA 已决定去除仍不在集内（它没有
# 创建档，收帧待办无从挂起）。集中在这里，落盘与判定不各写一份。现行统一链（#435）
# 下「通过审查先收帧」这张待办已退役——base 帧路线改收首帧词（``fl2va_frame_prompts``
# 节点），旧会话兼容见 ACTION_FRAME_SUBMISSION。
FRAME_CHAIN_VARIANTS = frozenset({"FL2VA", "I2VA"})

# 触发词：合法转移表的键。裸字符串会被打错字且无处对账，按本仓 ``STATUS_*`` 的口径走常量。
TRIGGER_ADVANCE = "advance"
TRIGGER_STAGE1_DONE = "stage1_done"
TRIGGER_STAGE2_DONE = "stage2_done"
TRIGGER_RESOLVE_APPROVE = "resolve_approve"
TRIGGER_RESOLVE_REVISE = "resolve_revise"
TRIGGER_FAIL = "fail"
TRIGGER_CANCEL = "cancel"
TRIGGER_INTERRUPT = "interrupt"
TRIGGER_RETRY = "retry"

TRIGGERS = (
    TRIGGER_ADVANCE,
    TRIGGER_STAGE1_DONE,
    TRIGGER_STAGE2_DONE,
    TRIGGER_RESOLVE_APPROVE,
    TRIGGER_RESOLVE_REVISE,
    TRIGGER_FAIL,
    TRIGGER_CANCEL,
    TRIGGER_INTERRUPT,
    TRIGGER_RETRY,
)

# 状态/闸门的**单一声明**：``(状态, 触发) → 状态``。没写的组合就是非法转移。
LEGAL_TRANSITIONS: dict[tuple[str, str], str] = {
    (STATUS_CREATED, TRIGGER_ADVANCE): STATUS_RUNNING,
    (STATUS_CREATED, TRIGGER_FAIL): STATUS_FAILED,
    (STATUS_CREATED, TRIGGER_CANCEL): STATUS_CANCELLED,
    (STATUS_RUNNING, TRIGGER_STAGE1_DONE): STATUS_AWAITING_HUMAN,
    (STATUS_RUNNING, TRIGGER_STAGE2_DONE): STATUS_COMPLETED,
    (STATUS_RUNNING, TRIGGER_FAIL): STATUS_FAILED,
    (STATUS_RUNNING, TRIGGER_CANCEL): STATUS_CANCELLED,
    (STATUS_RUNNING, TRIGGER_INTERRUPT): STATUS_INTERRUPTED,
    (STATUS_AWAITING_HUMAN, TRIGGER_RESOLVE_APPROVE): STATUS_RUNNING,
    (STATUS_AWAITING_HUMAN, TRIGGER_RESOLVE_REVISE): STATUS_RUNNING,
    (STATUS_FAILED, TRIGGER_RETRY): STATUS_RUNNING,
    (STATUS_CANCELLED, TRIGGER_RETRY): STATUS_RUNNING,
    (STATUS_INTERRUPTED, TRIGGER_RETRY): STATUS_RUNNING,
}

# 阶段 1 链上的首帧生图节点：画面级修订只重跑它（设定级从 ``LAYER_SPECS`` 的起点截断）。
# 写入这里而不是散在调用方，是因为它同时出现在「修订重跑起点」与「续跑落点」两处语义里。
FRAME_PROMPT_NODE = "fl2va_frame_prompts"

# 人工决定（spec §7 的 resolve 载荷）。
DECISION_APPROVE = "approve"
DECISION_REVISE = "revise"
# 帧提交不是接口上的 ``decision`` 取值（请求体里靠 ``frames`` 分型），但决议事件与
# 待办回显需要一个词说明「这条待办是被交帧决议掉的」——落成同一套内部词汇。
DECISION_SUBMIT_FRAMES = "submit_frames"
# 段视频回交同理：请求体里靠 ``video_asset_id`` 分型，决议事件用这个词说明「这段视频
# 是被交上来的」。它只进内部事件与待办回显，不是接口上的 decision 取值。
DECISION_SUBMIT_VIDEO = "submit_video"
# 资产图交回同理：请求体里靠 ``asset_id`` 分型。校对不通过时的出口是下面的四选
# （重掷两档、定稿两档），每条都让这一件往前走——没有一条叫「就这样吧」。
DECISION_SUBMIT_IMAGE = "submit_image"
# 素材循环的第二种决议（#279 §循环的边界动作 / #282）：**放弃这一件**。
# 「没有放行键」不等于「没有出口」：某一件模型怎么都画不出来时，卡片本身会变成死锁。
# 它是循环内的动作，代价（分镜表与段词里的指称变成无图指称）当场讲清，已定稿的文本
# 一个字都不改——放弃的是图，不是那些文字。
DECISION_ABANDON_ASSET = "abandon_asset"
# 校对不通过后的两条出路（#288，spec #286「四选出路」的前两选）。它们都是**重掷**：
# 台账退回未交图（``pending``），同一件号的交图卡重开。
# ``reword_reroll`` 是默认出路——它按结构化偏差清单让模型做**加法**改写，把没画出来的
# 细节写显式；它是独立作业（``asset_reword``），不在决议请求里同步跑。
# ``reroll`` 是「原词再掷」：生图词与描述一个字都不动，只重开卡片。
DECISION_REWORD_REROLL = "reword_reroll"
DECISION_REROLL = "reroll"
# 校对不通过后的另外两条出路（#289，spec #286「四选出路」的后两选）。它们都是**定稿**：
# 台账记 ``passed``，补漏在**这一刻**并入素材画面事实，**生图词逐字不动**
# （词是指令，图是既成事实；按图改的是描述，不是设计）。
# ``accept_image_facts``：按图改文案——偏差处定点替换成图中实见，再把补漏并入；
# ``keep_description``：明知故犯保留原描述——只有补漏并入，其余一个字不改。
DECISION_ACCEPT_IMAGE_FACTS = "accept_image_facts"
DECISION_KEEP_DESCRIPTION = "keep_description"
# 把被旧逻辑改坏的词救回来（#291 / spec #286「恢复动作」）：以**阶段 1 原文**覆盖写回
# 生图词。它只在「未定稿 ＋ 盘上词与原文不一致 ＋ 轮次账里没有这一件的记录」时出现——
# 有账＝用户自己认可的合法改写，一键抹掉它就是在删历史。所以它不是校对四选之一：
# 四选回答「下一轮怎么来」，它回答「这一版词本来就不该被改」。
DECISION_RESTORE_PROMPT = "restore_prompt"
# 上面这五档（校对四选 + 恢复原文）是 ``asset_image`` 待办的**显式决议值**：请求里
# 原样给出那个词，不靠载荷分型。这一份声明是唯一的一份——事件构造与锁内落盘两处
# 都从它派生。曾经事件侧只抄了三条（漏掉两条定稿出路），事件流与重放把真实决议记成
# ``submit_image``，而快照里的值是对的：同一件事两处口径，从那一刻分家（#286 复审）。
EXPLICIT_ASSET_DECISIONS: tuple[str, ...] = (
    DECISION_REWORD_REROLL,
    DECISION_REROLL,
    DECISION_ACCEPT_IMAGE_FACTS,
    DECISION_KEEP_DESCRIPTION,
    DECISION_RESTORE_PROMPT,
)
# 补交口的两种决议（#279 §补交口 / #284）。``submit_extras`` 只说明「我交完了」，
# 具体交了哪些视频/音频看台账——那一次上传已经带语义名登记进去了，决议不重抄一份；
# ``no_extras`` 就是卡片上那个「没有，就这样」，它必须是能点下去的答案，否则补交口
# 会把「这片确实不需要素材视频」的用户困在同一张卡上。
# 新主干两处检查点（#407）的决议集：只有「放行」与「点名返工」两条路——不交图、
# 不进素材循环。放行时还要复核已落盘 QC 报告的阻断项（jobs 裁定入口），这里只声明
# 词汇表，判据不在这一份里。声明成具名常量是因为 jobs.py 在表达式里内联了
# ``(APPROVE, REVISE)`` 元组，撞 #286 那条「决议白名单只能是具名常量」守卫——
# 同一份白名单只许一处声明（test_decision_whitelists）。
MAINSTREAM_CHECKPOINT_DECISIONS: tuple[str, ...] = (
    DECISION_APPROVE,
    DECISION_REVISE,
)
DECISION_SUBMIT_EXTRAS = "submit_extras"
DECISION_NO_EXTRAS = "no_extras"
# 导演台开场首帧（D8 §5.6）：与 ``submit_start_image`` 同名，是本票**唯一**在接口上
# 显式声明的 decision 取值（其余交图类靠字段分型）。两张图分别是开场首帧与全片尾帧。
DECISION_SUBMIT_START_IMAGE = "submit_start_image"
# 切镜段的段首图交回（D8 §5.6 / #264）：与开场首帧同一个显式 decision 形状，但它是
# **逐段**的图槽。单独一个词是为了让决议事件与待办回显能区分「全片第一张」和
# 「第 N 段那张」。
DECISION_SUBMIT_SEGMENT_IMAGE = "submit_segment_image"
# 段尾帧图交回（#431）：与 ``submit_segment_image`` 同形（显式 decision + ``asset_id``），
# 但语义是「换掉本段尾帧图」而不是「交本段首帧图」——决议落盘后服务端按帧槽半径
# 作废本段（并连带紧邻下一引导段）的段词与尾帧词（``director/cascade.fl2v_image_swap_*``）。
DECISION_SUBMIT_SEGMENT_TAILFRAME = "submit_segment_tailframe"
# 段首帧图交回（#429）：与尾帧图交回同形（显式 decision + ``asset_id``），但语义是
# 「换掉本段首帧图」而不是「第一次交本段首帧图」——决议落盘后服务端按帧槽半径
# 只作废本段的段词与首帧词（硬切互不引用，不级联，``director/cascade.i2v_image_swap_*``）。
DECISION_SUBMIT_SEGMENT_FIRSTFRAME = "submit_segment_firstframe"
# 交付归档（D8 §12 / #266）：与开场首帧同形——显式 decision + 两个素材槽。不复用
# ``submit_video``：那一个只收一段视频、由服务端按段号核对，语义不同，混用会让
# 「交的是第几段」与「交的是整片」在日志里分不开。
DECISION_SUBMIT_DELIVERY = "submit_delivery"


class InvalidTransition(ValueError):
    """非法转移：状态 / 触发组合不在声明表里。"""


@dataclass(frozen=True)
class ResumeAction:
    """阶段 1 从哪一格续跑。

    ``reason`` 用常量而不是布尔：调用方要为不同原因说不同的话（「没有断点」与
    「断点不在链上」对用户是两件事），布尔会把它们压成一句。
    """

    reason: str
    node: str = ""


RESUME_NO_CHECKPOINT = "no_checkpoint"
RESUME_UNKNOWN_NODE = "unknown_node"
RESUME_EXHAUSTED = "exhausted"
RESUME_FROM_NODE = "from_node"


def stage1_resume(chain: tuple[str, ...] | list[str], last_completed_node: str) -> ResumeAction:
    """阶段 1 的续跑起点判定（唯一一份）。

    输入是**事实**（链与最后完成节点），不是会话对象：向导、执行器、测试都拿同一份
    判定，才不会各算一次、慢慢算出不同的落点。
    """
    if not last_completed_node:
        return ResumeAction(RESUME_NO_CHECKPOINT)
    if last_completed_node not in chain:
        return ResumeAction(RESUME_UNKNOWN_NODE)
    next_index = chain.index(last_completed_node) + 1
    if next_index >= len(chain):
        # 链上已无下一节点：只差收尾（常见于最后一个节点之后还有常识质检循环）。
        return ResumeAction(RESUME_EXHAUSTED)
    return ResumeAction(RESUME_FROM_NODE, chain[next_index])


@dataclass(frozen=True)
class Facts:
    """步骤机要的全部输入事实。没有会话对象、没有路径、没有文件。"""

    status: str
    last_completed_node: str = ""
    gate_resolved: bool = False
    stage1_chain: tuple[str, ...] = ()


@dataclass(frozen=True)
class Action:
    """「下一步」：执行某个步骤，或停在某个人工闸门，或已到终态。"""

    status: str
    step: str | None = None
    gate: str | None = None
    terminal: bool = False
    resume: ResumeAction | None = None


def can_advance(status: str) -> bool:
    return status in ADVANCEABLE_STATUSES


def is_long_form(duration: float) -> bool:
    """legacy（#445 核查）：旧链长片阈值谓词（>10 秒，D6 spec §3）。

    现行统一链下 base 三档恒不进段循环（``api.jobs._needs_segment_loop`` 对 mainstream
    返回 False）；该函数末项 ``is_long_form`` 被 ``brief.is_ref`` 短路，生产路径已无
    调用方——保留只为 ``tests/test_step_machine.py`` 钉旧判据形状，不是现行分叉。
    """
    return float(duration) > LONG_FORM_MIN_SECONDS


def needs_frame_submission(variant: str) -> bool:
    """legacy（#445 核查）：变体层面的旧判据——该变体是否属于帧链（D4 spec §9）。

    现行生产路径上只有 ``needs_frame_submission_for_brief`` 的非导演台分支间接调它
    （现行走到那里的只有 ref 的 ``stage1_review`` 批准；ref variant 固定 T2VA，恒为
    False）。未知变体按非帧链处理：拼写错误默默当成帧链会让一个笔误多出一道待办。
    """
    return str(variant).upper() in FRAME_CHAIN_VARIANTS


def needs_frame_submission_for_brief(brief: "Brief") -> bool:
    """该 brief 是否需要帧向人工卡（D8 §6.4 的一行判据）。

    为什么不能直接读 ``brief.variant``：导演台的 variant 恒为 T2VA 占位（ADR 0024），
    帧形态住在 ``director_mode`` 里。照读 variant 会让 i2v/fl2v **静默不出帧待办**，
    用户要等到导入导演包才发现段里没图。非导演台路线的返回值与
    ``needs_frame_submission(brief.variant)`` 逐位相同。

    导演台这一支的集合是 ``FRAME_VARIANTS``（三种帧变体全收）而不是
    ``FRAME_CHAIN_VARIANTS``。判据仍只从 ``director_frame_variant`` 派生，不另写
    一份模式名单。

    **可达性核查（#445）**：生产调用点三处——
    1. ``api.jobs._execute_director_stage2`` 的开场首帧步恒列判定（现行：为真时
       i2v/fl2v 不报跳过，为假时 t2v/r2v 报已跳过）；
    2. ``api.jobs._resolve_branch`` 与 ``api.jobs._decide`` 的 ``stage1_review`` 批准
       分支（legacy：现行八路线里 ``stage1_review`` 只由 ref 收尾产出，ref 判为假且先转
       素材循环；只有旧 base 帧链／旧导演台会话才会经这里挂 ``frame_submission``／
       ``director_start_image``）。
    不要把这条判据当成「base 帧链通过审查先收帧」的现行分叉来扩写。
    """
    if is_director_mode(brief.mode):
        return director_frame_variant(brief) in FRAME_VARIANTS
    return needs_frame_submission(brief.variant)


def next_status(status: str, trigger: str) -> str:
    """按声明表取下一个状态；组合不在表里就报错，绝不默认放行。"""
    try:
        return LEGAL_TRANSITIONS[(status, trigger)]
    except KeyError:
        raise InvalidTransition(f"非法转移：{status!r} --{trigger}--> ?") from None


def next_action(facts: Facts) -> Action:
    """回答「下一步该干什么」（旧链闸门词汇）。

    ``running`` 不在处理范围内：那个状态的含义是「有 job 正持有会话」，调用方不该在
    那时来问（spec §4.1 的 409）。其余状态各有一条明确的去路。

    **legacy（#445 核查）**：生产路径上唯一调用方是旧终端向导的适配层
    （``ui.wizard_base.drive``，旧向导只作历史兼容入口）；工作台续跑判据住在
    ``api.jobs`` 的 ``_resume_step``，不经这里，也不经下面 ``awaiting_human`` 未决时
    回旧审查卡 gate 的分支（现行主流/ref 的人工待办由 ``resolve`` 与路线分支处理）。
    """
    status = facts.status
    if status == STATUS_COMPLETED:
        return Action(status=status, terminal=True)
    if status == STATUS_CREATED:
        return Action(status=status, step=STEP_STAGE1,
                      resume=ResumeAction(RESUME_NO_CHECKPOINT))
    if status == STATUS_AWAITING_HUMAN:
        if not facts.gate_resolved:
            return Action(status=status, gate=ACTION_STAGE1_REVIEW)
        return Action(status=status, step=STEP_STAGE2)
    if status in (STATUS_INTERRUPTED, STATUS_FAILED, STATUS_CANCELLED):
        return Action(status=status, step=STEP_STAGE1,
                      resume=stage1_resume(facts.stage1_chain, facts.last_completed_node))
    raise ValueError(f"步骤机不接受的状态：{status!r}")


@dataclass(frozen=True)
class Decision:
    """resolve 之后要执行的动作。

    ``revise`` 不是「回到阶段 1 重来」：起点由用户声明的层次决定（画面级只重出首帧
    节点，设定级从该层起点截断到链尾），跑完再回到**同一个人工闸门**——所以
    ``gate`` 在这里显式写出来，而不是让调用方自己记得再停一次。
    """

    status: str
    step: str
    rerun_from: str = ""
    gate: str = ""
    layer: str = ""


def revision_rerun_from(layer: str) -> str:
    """用户声明的层次 → 阶段 1 的重跑起点（旧链 ``resolve`` 的配套纯函数）。

    起点只有一张表（``user_revisions.LAYER_SPECS``）：这里不另写一份节点名，否则
    链一变就有两处不同步，且不会报错。现行工作台的修订重跑由
    ``api.jobs._execute_revise`` 直接读同一张 ``LAYER_SPECS`` 表，不经本函数（#445
    核查：生产代码无调用方，仅 ``tests/test_step_machine.py`` 经 ``resolve`` 调用）。
    """
    if not layer or layer == LAYER_FRAME:
        return FRAME_PROMPT_NODE
    spec = LAYER_SPECS.get(layer)
    if spec is None:
        raise ValueError(f"不是可重跑的修订层次：{layer!r}")
    return spec.resume_from


def resolve(status: str, decision: str, *, layer: str = "") -> Decision:
    """人工闸门上的两个决定（旧链词汇）：通过 → 阶段 2；修订 → 从声明层次重跑阶段 1 再回闸门。

    **legacy（#445 核查）**：生产代码无调用方——工作台决议走 ``api.jobs.JobRunner.resolve``
    与 ``_decide`` 分支表，不经这条纯函数转移。唯一调用方是
    ``tests/test_step_machine.py``（钉旧链转移形状的声明表回归）；不要在新生产路径上
    接这条转移——它回的旧审查卡 gate 在现行链上不存在。
    """
    if decision == DECISION_APPROVE:
        target = next_status(status, TRIGGER_RESOLVE_APPROVE)
        return Decision(status=target, step=STEP_STAGE2)
    if decision == DECISION_REVISE:
        target = next_status(status, TRIGGER_RESOLVE_REVISE)
        return Decision(status=target, step=STEP_STAGE1,
                        rerun_from=revision_rerun_from(layer),
                        gate=ACTION_STAGE1_REVIEW, layer=layer)
    raise ValueError(f"未知的人工决定：{decision!r}")


__all__ = [
    "ACTION_ASSET_EXTRA",
    "ACTION_MAINSTREAM_PROMPT_REVIEW",
    "ACTION_MAINSTREAM_SHOT_REVIEW",
    "ACTION_ASSET_IMAGE",
    "ACTION_DIRECTOR_DELIVERY",
    "ACTION_DIRECTOR_FIRSTFRAME_REVIEW",
    "ACTION_DIRECTOR_TAILFRAME_REVIEW",
    "ACTION_DIRECTOR_SEGMENT_IMAGE",
    "ACTION_DIRECTOR_SEGMENT_FIRSTFRAME",
    "ACTION_DIRECTOR_SEGMENT_TAILFRAME",
    "ACTION_DIRECTOR_START_IMAGE",
    "ACTION_FRAME_SUBMISSION",
    "ACTION_SEGMENT_VIDEO",
    "ACTION_STAGE1_REVIEW",
    "ADVANCEABLE_STATUSES",
    "Action",
    "DECISION_ABANDON_ASSET",
    "DECISION_ACCEPT_IMAGE_FACTS",
    "DECISION_APPROVE",
    "DECISION_KEEP_DESCRIPTION",
    "DECISION_NO_EXTRAS",
    "DECISION_REROLL",
    "DECISION_REVISE",
    "DECISION_RESTORE_PROMPT",
    "DECISION_REWORD_REROLL",
    "DECISION_SUBMIT_EXTRAS",
    "DECISION_SUBMIT_FRAMES",
    "DECISION_SUBMIT_IMAGE",
    "DECISION_SUBMIT_DELIVERY",
    "DECISION_SUBMIT_SEGMENT_IMAGE",
    "DECISION_SUBMIT_SEGMENT_FIRSTFRAME",
    "DECISION_SUBMIT_SEGMENT_TAILFRAME",
    "DECISION_SUBMIT_START_IMAGE",
    "DECISION_SUBMIT_VIDEO",
    "Decision",
    "FRAME_CHAIN_VARIANTS",
    "Facts",
    "FRAME_PROMPT_NODE",
    "InvalidTransition",
    "LEGAL_TRANSITIONS",
    "LONG_FORM_MIN_SECONDS",
    "RESUME_EXHAUSTED",
    "RESUME_FROM_NODE",
    "RESUME_NO_CHECKPOINT",
    "RESUME_UNKNOWN_NODE",
    "ResumeAction",
    "STATUSES",
    "STATUS_AWAITING_HUMAN",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_CREATED",
    "STATUS_FAILED",
    "STATUS_INTERRUPTED",
    "STATUS_RUNNING",
    "STEP_STAGE1",
    "STEP_ASSET_LOOP",
    "STEP_ASSET_EXTRA",
    "STEP_STAGE2",
    "STEP_SEGMENTING",
    "STEPS",
    "TERMINAL_STATUSES",
    "TRIGGER_ADVANCE",
    "TRIGGER_CANCEL",
    "TRIGGER_FAIL",
    "TRIGGER_INTERRUPT",
    "TRIGGER_RESOLVE_APPROVE",
    "TRIGGER_RESOLVE_REVISE",
    "TRIGGER_RETRY",
    "TRIGGER_STAGE1_DONE",
    "TRIGGER_STAGE2_DONE",
    "TRIGGERS",
    "can_advance",
    "is_long_form",
    "needs_frame_submission",
    "needs_frame_submission_for_brief",
    "next_action",
    "next_status",
    "resolve",
    "revision_rerun_from",
    "stage1_resume",
]
