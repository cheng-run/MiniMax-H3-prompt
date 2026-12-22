"""两阶段生产流的会话持久化：阶段 1 产物落盘，阶段 2 断点续接。

阶段 1 结束后用户要离开终端去 ComfyUI 生图（几十分钟到数小时），因此完整 state
必须可序列化落盘；重启后 load 回来即可直接跑阶段 2，不需要重跑任何角色 agent。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .brief_parser import (
    Brief,
    RefItem,
    validate_director_mode,
    validate_route_mode,
)
from .kinds import ASSET_MANIFEST_KEYS, ASSET_PROMPT_KEYS
from .observability import COST_TABLE_KEY, token_meter
from .route_capabilities import route_capabilities
from .route_query import DIRECTOR_STAGE2_FLOW, lookup_route

SESSION_FILENAME = "session-state.json"
# Windows 上 ``os.replace`` 遇到「读者还开着目标文件」会短暂 WinError 5；重试窗口
# 取 10 × 20ms：远大于一次 ``read_text``，又短到不会让长任务落盘明显变慢。
_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_SECONDS = 0.02
# D2（#215）起新会话文件是 workbench.v1；旧的 wizard_session.v1 只读兼容、不迁移。
WORKBENCH_SCHEMA_VERSION = "workbench.v1"
LEGACY_SCHEMA_VERSION = "wizard_session.v1"

# status: awaiting_frames = 阶段 1 完成、等待用户交回产出物——首尾帧路线是关键帧图，
#   多参路线是参考素材（素材交回，issue #43：缺项可停在这续接补交）。同一个「等交回」
#   语义、两种交回物，不另开状态：续接/扫描口径只认「未完成」一种分叉（issue #17 教训）；
#   completed = 视频提示词已产出
# stage1_running = 阶段 1 跑到一半中断（每个节点完成时增量落盘），重启后可以从断点继续
# segmented_running = 长视频分段陪跑进行中（阶段 2 已产出整条提示词，逐段人工生成中）。
#   这一态必须存在：阶段 2 结束时写 completed 会让「陪跑中断 → 重跑向导」另开新 GEN，
#   阶段 1/2 重做且 segments/progress.json 永远读不到（issue #17，GEN005 实测）。
# ref_segments_running = 多参逐段陪跑进行中（issue #58）。与 segmented_running 是**同一条
#   教训的第二次**（多参陪跑同样在 save_session 之后才跑），但**不能复用那个值**：两种
#   陪跑的续接路径完全不同——base 的落回 `_run_long_form`（写 shot-NN.md、剥桥接帧），
#   多参的落回段产出账（segment-NN.md、无桥接帧）。同一个值会让多参会话被 base 的流程
#   续接，等于拿另一条路线的步骤去走它（2026-10-20 #55 复核已标记该风险）。
STATUS_AWAITING_FRAMES = "awaiting_frames"
STATUS_COMPLETED = "completed"
STATUS_STAGE1_RUNNING = "stage1_running"
STATUS_SEGMENTED_RUNNING = "segmented_running"
STATUS_REF_SEGMENTS_RUNNING = "ref_segments_running"
# director_segments_running = 导演台逐段陪跑进行中（issue #105）。与上面两个陪跑态是
# **同一条教训的第三次**，但**不能复用任何既有值**：导演台的续接路径既不走 base 的
# ``_run_long_form``（写 shot-NN.md、剥桥接帧），也不走多参的段产出账语义层（读首末帧、
# 五档出路），它读的是**段缓存的帧数**。同一个值会让导演台会话被别的路线续接，等于拿
# 另一条路线的步骤去走它（2026-10-20 #55 复核已标记该风险）。
STATUS_DIRECTOR_SEGMENTS_RUNNING = "director_segments_running"

# 向导可以续接的状态清单：**唯一一份**。``find_awaiting_sessions`` 与
# ``ui/wizard._session_dir`` 都从这里取，谁再抄一份字面量，新增状态时就会漏一处
# （``segmented_running`` 曾长期只存在于 docstring 里，issue #17）。
# API 建的 workbench 状态（created/running/awaiting_human/...）**故意不在**这里：
# 向导只续接向导自己的会话，按「非 completed 就复用」判会整份覆盖 API 会话。
RESUMABLE_STATUSES = (
    STATUS_AWAITING_FRAMES,
    STATUS_STAGE1_RUNNING,
    STATUS_SEGMENTED_RUNNING,
    STATUS_REF_SEGMENTS_RUNNING,
    STATUS_DIRECTOR_SEGMENTS_RUNNING,
)

# state 中允许持久化的键；brief 对象单独序列化。`_progress` 是阶段 1 断点的元数据（哪个节点跑完了）。
# `fl2va_frame_descriptions` 是用户提交帧图的读图结果——阶段 2 分段流程的唯一画面事实源，
# 续跑丢掉它，分段提示词就会退回照分镜表写（2026-09-22 首帧不锚定缺陷）。
# `user_revisions` 是累积的用户修订（唯一真源）——丢掉等于用户要说的话得再说一遍；
# `frame_round` 是它的轮次计数器（只增不减，撤条也不能回退，否则台账行号会重复）。
# `asset_proofreads` 是读图校对记录（issue #44）——丢掉等于三选裁决白做、换版后
# 旧裁决还冒充新版的裁决。
# `asset_loop` 是素材循环的队列进度（issue #50）——released 记「已出过词」的语义名
# （逐张出站的落盘节奏靠它续）、abandoned 记显式放弃的语义名；丢掉会让续接把
# 已放弃的资产重新排进待办、把出过的词再出一遍。
# `resume_answers` 是问答答案账（issue #51 续跑点）——某道题答过就记一条，续接不再
# 重问（目前只有素材交回路径：`asset_path:<语义名>`）；`asset_proofread_progress` 是
# 读图校对的**中途**进度（读图结果 + 已裁决条目 + 补漏回答）。两者都是「问到哪了」的
# 账、不是产物：产物（素材台账、`asset_proofreads` 记录）一落定就把对应条目作废。
# 关键帧路径**不走答案账**：它由 `frame_images`（入库记录）本身承担，没有第二本账。
# 丢掉这两本的代价正是 issue #47 实测的两次中断——半程路径问答与已裁决条目全部重来。
# **故意不在**这里的：`frame_revision_baseline`（修订基线，issue #25）与
# `setting_revision`（本轮那条设定级修订，issue #28）。两个都是人机修改循环**某一轮的
# 入参**而不是产物：前者每轮由当时那一版产物现渲染，持久化它等于把一份陈旧的基线喂给
# 续接后的自动质检循环（那是对当前产物重算的替换语义）；后者只在这一次截断重跑里有效，
# 留下来会让续接后任何一次重跑都重新回灌同一条设定要求。两者都跑完即摘。

# 帧提交在「决议」与「阶段 2 任务」之间的交接键（D4 §9）。它必须**持久化**：
# 决议落盘后进程如果崩在任务起跑之前，续跑要靠它知道用户交了哪一对素材，而不是
# 静默降级成纯文字。任务把帧记录写进 ``frame_images`` 后即从 state 里摘掉。
FRAME_SUBMISSION_KEY = "_frame_submission"

# 带意见改词的交接键（#397）：换一段请求与改词 job 之间的意见传递。它必须**持久化**：
# 请求受理后进程若崩在改词起跑之前，续跑要靠它知道用户那句原话，而不是静默降级成
# 空意见换一段（原词重掷，与用户意图完全相反）。改词 job 起跑时读走并在收尾摘掉，
# 长期留着会让下一次无关唤醒把旧意见当新意见再改一轮。键名字面量在本模块
# ``DIRECTOR_REWRITE_FEEDBACK_KEY`` 一处声明，``api.jobs`` 引用同一常量。
DIRECTOR_REWRITE_FEEDBACK_KEY = "_director_rewrite_feedback"
# ref 带意见改词交接键（#425）：与导演台键同形态、另立一把——复用同一键会让一条
# 路线的意见被另一条路线的收尾误摘（带意见的失败文案会点错是哪一段的意见没了）。
REF_REWRITE_FEEDBACK_KEY = "_ref_rewrite_feedback"

_STATE_KEYS = (
    "production_plan", "director_brief", "script",
    # 编剧「骨架异议清单」留痕（#401）：剧情层重跑要拿它逐条修订（``graph.nodes`` 的
    # ``_make_screenwriter_node`` 读）。不在白名单 → 中断续跑后异议静默消失，重跑只能
    # 凭空再编一份，与上一轮补全的口径对不上。
    "script_objections",
    "character_design", "background_design", "prop_design", "art_design",
    # 资产三键从 graph/state.py 的**唯一声明**展开（issue #77 复审 B）：这里再抄一遍
    # 键名字面，加第四类资产时白名单会静默漏掉它、保存即丢。
    *ASSET_PROMPT_KEYS,
    # 设计端资产清单三键（issue #173 / spec #166 D）同理从常量展开。丢掉它等于续跑后
    # 出词节点退回「本会话无资产清单」，清单校验整条静默失效。
    *ASSET_MANIFEST_KEYS,
    "shot_table", "visual_design",
    "fl2va_prompt_bundle", "fl2va_frame_descriptions", "subject_defs",
    # `frame_images` 是关键帧入库记录（role → 用户原路径/正本副本/SHA256）。阶段 2 的
    # 「续跑不再问帧图路径、不重付读图」全靠它（issue #51）：漏登记则组装窗口一断，
    # 用户要重填路径、视觉模型要把同一张图再读一遍。
    "frame_images",
    # `bridge_frame_descriptions` 是各段桥接帧（上一段末帧）的读图结果，按 0-based 段号
    # 取用（issue #12）。**不在这份白名单里就等于没有**（issue #94 复审实测，2026-10-27）：
    # 续跑时账上已通过的那段不再过闸门、不再剥帧读图，锚只能从这条键读回；save 时静默
    # 丢掉它，下一段的写段请求就退回「图片是唯一事实源」——桥接链在中断处断掉且不报错。
    "bridge_frame_descriptions",
    "final_prompt", "_progress",
    # 全片锁定卡（#404）：四字段的整片级产物。不在白名单 → 中断续跑后写段组装器读到
    # 空卡、段词退回逐段重写漂移（裙长/花位/朝向三处实测形态复现），且不报错。
    "film_lock",
    # 主干逐镜产物（#406 / #435 统一链）：镜头表已与 ``shot_table`` 同键（上面已列），
    # 逐镜词不在白名单会让续跑后静默消失、逐镜写词退回空表硬失败。
    "per_shot_prompts",
    # 逐镜首帧提示词（base I2VA）：不在白名单 → 中断续跑后逐镜写词读不到本镜首帧词，
    # 请求里静默缺项、锚行又退回模型临场猜（与 per_shot_prompts 同一事故形态）。
    "shot_first_frame_bundles",
    # QC 三门报告（#407）：三门节点写 ``qc_reports``，检查点裁定入口读它判阻断。
    # 不在白名单 → 中断续跑后报告静默消失，检查点没有报告可依、按「没查过」放行
    # （与 ``per_shot_prompts`` 同一事故形态，键的声明在 ``graph.state``）。
    "qc_reports",
    "user_revisions", "frame_round", "asset_proofreads", "asset_loop",
    "resume_answers", "asset_proofread_progress",
    # 尺寸差一档的确认记录（#176）：向导侧键、不进图。键名住在
    # `director/aspect_flow.py` 的 `FILM_SIZE_CONFIRM_KEY`，这里逐字同步；
    # 不同步的后果是保存时静默丢掉它，续跑后同一件事反复问。
    "film_size_confirm",
    # 帧提交交接键（D4 §9）：决议写入、阶段 2 任务读后即摘。
    FRAME_SUBMISSION_KEY,
    # 带意见改词交接键（#397）：换一段受理写入、改词 job 读后即摘（理由见上方常量处）。
    DIRECTOR_REWRITE_FEEDBACK_KEY,
    # ref 带意见改词交接键（#425）：同形态、各自摘——受理写 ref 键、ref 改词 job
    # 读后即摘；导演台收尾只摘导演台键（理由见上方常量处）。
    REF_REWRITE_FEEDBACK_KEY,
    # **故意不在**这里的：`director_mode`（导演台选定的生成模式，issue #101）。它是
    # ``mode``/``variant`` 的同族——路线级选择只住 brief 一份，`run_stage1` 每次从 brief
    # 现取进图 state。落一份进白名单就等于同一契约两处口径：brief 与 stage_state 一旦
    # 不一致（外人改写、旧代码写脏），节点读 state、向导读 brief，两边各说各话且不报错。
)

# 状态契约的第二半（体检 §4.2 / P3）：`PipelineState` 里**故意不持久化**的键，
# 以及**持久化但不在** `PipelineState` 里的键。两张表都带理由——理由不是注释而是
# 数据，因为 ``tests/test_state_contract.py`` 用它做双向核对：
#
# - schema 里有、两张表都没有 → 红（新键没说清要不要持久化）；
# - 表里列了、schema 里没有（或反之） → 红（表过期了，删除时忘了同步）；
# - 白名单里的键既不在 schema、也不在 ``OUTSIDE_GRAPH`` → 红（漏声明）。
#
# 这就是「光看 schema 或 grep 都拼不出完整状态契约」的机读版本。
#
# 理由一律指向 ``模块.符号``，**不写行号**（#334）：行号会随重构漂移而没有任何检查会
# 报错——2026-11-18 核过一遍，全表 8 个行号没有一个指得到它声称的那行。符号名不会漂；
# ``tests/test_state_contract.py`` 里有一条用例把这些指针逐个 import/反射核对，写错或
# 重命名会红。
PERSISTENCE_EXCLUSIONS: dict[str, str] = {
    # brief 对象单独序列化（``SessionState.brief``），路线级选择只住 brief 一份。
    "brief": "单独序列化为 SessionState.brief",
    "mode": "由 brief 承载（同上）",
    "variant": "由 brief 承载（同上）",
    "duration": "由 brief 承载（同上）",
    "ref_meta": "由 brief.refs 现算（graph.pipeline.run_stage1 装配）",
    "director_mode": (
        "由 brief 承载；落一份进 stage_state 就是同一契约两处口径（issue #101）"),
    "setting_revision": (
        "本轮那条设定级修订（user_revisions.SETTING_REVISION_KEY），只在这一次截断重跑里"
        "有效，留下来会让续接后的每次重跑都回灌同一条要求"),
    "iterations": "单次运行的质检轮计数，续跑重新计",
}

# 持久化、但**不进 LangGraph 图**的键：它们由向导侧读写（续跑书签、循环进度），
# 不参与 ``StateGraph`` 搬运，故不需要在 ``PipelineState`` 里声明。
#
# 指针一律写 ``模块.符号``（#334），坐标见上一条注释。
PERSISTED_OUTSIDE_GRAPH: dict[str, str] = {
    "_progress": (
        "阶段 1 断点书签：ui.wizard._progress_saver 写、ui.wizard._resume_stage1 读"),
    "frame_round": "画面级修订轮次：user_revisions.begin_round 写、user_revisions.next_round 读",
    "asset_loop": "素材循环进度：asset_loop.ASSET_LOOP_KEY",
    "resume_answers": "续跑问答答案账：resume_point.ANSWERS_KEY",
    "asset_proofread_progress": "读图校对中途进度：asset_proofread.PROGRESS_KEY",
    "bridge_frame_descriptions": (
        "各段桥接帧读图结果：ui.wizard._anchor_state 写、"
        "segment_prompts._bridge_frame_descriptions 读（分段陪跑走向导侧，不进图）"),
    "film_size_confirm": (
        "尺寸差一档的确认：director.aspect_flow.FILM_SIZE_CONFIRM_KEY"
        "（逐段贴回与最终交付共用；任一边数值变化即作废重问）"),
    FRAME_SUBMISSION_KEY: (
        "帧提交交接键：api.jobs.JobRunner.resolve 写入、"
        "api.jobs.JobRunner._execute_stage2 读后摘掉"
        "（只在两次落盘之间有效，不参与 StateGraph 搬运）"),
    DIRECTOR_REWRITE_FEEDBACK_KEY: (
        "带意见改词交接键：api.jobs.JobRunner.reopen_segment 写入、"
        "api.jobs.JobRunner._execute_director_rewrite 读走，收尾（成功/失败/取消）摘掉"
        "（只在请求与后台 job 两次落盘之间有效，不参与 StateGraph 搬运；#397）"),
    REF_REWRITE_FEEDBACK_KEY: (
        "ref 带意见改词交接键：api.jobs.JobRunner.reopen_segment 写入、"
        "api.jobs.JobRunner._execute_ref_rewrite 读走，收尾（成功/失败/取消）摘掉"
        "（只换 detailed_description 画面正文、保留面逐字断言；#425）"),
}

# 资产图提示词三键（父 spec #77 / issue #80）：只属于多参路线。键名从 `graph/state.py`
# 的 `ASSET_PROMPT_KEYS` **派生、不重抄**；上面 `_STATE_KEYS` 白名单由同一个常量展开。
# 三键仍留在白名单里——旧的首尾帧会话文件里还有这三个键，得先读得回来、再按路线丢掉；
# 删掉声明或白名单会连旧的多参会话一起丢素材。
_ASSET_PROMPT_KEYS = ASSET_PROMPT_KEYS


def _route_filtered_state(raw_state: Any, brief: Brief) -> dict[str, Any]:
    """按路线过滤读回的 stage_state（issue #80 / 父 spec #77）。

    **这是路线过滤，不是容错洗数据**：这里丢的是「这条路线根本不该有」的产物——修复
    之前（2026-09-27 起）首尾帧阶段 1 无条件跑三个资产图节点，三键被写进会话；续跑时
    原样读回，多参产物就会从内存和之后的每一次保存里复现（2026-10-23 用户现场把它看成
    「首帧路线变成了多参」）。字段**损坏**仍按既有纪律大声报错（`_canvases_from_dict`、
    `_video_output_from_dict`、以及本函数 `dict(...)` 的形状要求都不动），两者不许混为
    一谈：坏数据要响，错路线的数据要静默但确定地丢掉。

    判据只认路线能力描述符的 ``emits_asset_prompts`` 字段（issue #103 起走
    ``brief_parser.route_emits_asset_prompts``，issue #459 迁到
    ``route_capabilities(brief)``，两者同一真源）：多参恒真，导演台按生成模式
    （r2v 真、t2v/i2v/fl2v 假），base 恒假。
    **禁止**改用「变体是不是 FL2VA」或「有没有首尾帧 bundle」——多参的变体是 T2VA、
    没有 bundle，这两条正是父 spec 逐字点名的错判据。也别写成「``is_ref`` 或
    ``is_director``」：导演台 t2v 没有资产图，留下三键就是给续跑喂错产物。

    多参会话**原样保留**（含读图校对记录 `asset_proofreads`）：三键是素材台账与素材
    循环的输入，读回丢键等于中断续跑后素材全丢。

    只过滤内存副本、不在这里改写文件：`find_awaiting_sessions` 的扫描走同一个读入口，
    读一次就回写会让恢复扫描动用户目录里的每一个会话；文件侧的收敛靠续跑后那次
    ``save``——过滤后的 state 落盘，三键自然不在了。
    """
    stage_state = dict(raw_state)
    # #459：路线级判定统一读能力描述符，避免与兼容委托各存一份路线口径。
    if route_capabilities(brief).emits_asset_prompts:
        return stage_state
    for key in _ASSET_PROMPT_KEYS:
        stage_state.pop(key, None)
    # 设计端清单键跟着资产键一起丢（issue #173）：它们与三键是同一批产物的两头——
    # 留下清单而没有条目，或反过来，都是「这条路线根本不该有」的残留。
    for key in ASSET_MANIFEST_KEYS:
        stage_state.pop(key, None)
    return stage_state


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_text(target: Path, text: str) -> None:
    """写临时文件再 ``os.replace``：中途被杀只留旧文件，不留半截快照。

    会话文件是崩溃恢复的唯一真源（D2-AC2）；裸 ``write_text`` 会先截断旧文件，
    写入途中失败就同时失去新旧两份。临时文件与目标同目录，``os.replace`` 才是
    同一文件系统内的原子替换。

    为什么 Windows 上要重试（D2 / #217）：读者（查询接口、列表扫描）可能正打开着
    目标文件，而 Windows 的 ``MoveFileEx`` 需要目标可删除，读者只要占着句柄就会
    ``PermissionError: WinError 5``。这不是数据损坏，重试几百毫秒即可；不重试的话
    长任务推进期间一次普通查询就能把整次落盘打挂（2026-11-09 全量实测失败）。
    非 Windows 与重试耗尽仍按原样抛出——不吞真正的权限错误。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(temp_path, target)
                break
            except PermissionError:
                if os.name != "nt" or attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_SECONDS)
    except BaseException:
        # 替换失败时旧文件仍在；临时文件必须清掉，否则每次失败都在会话目录留垃圾。
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _non_negative_int(raw: dict[str, Any], key: str, default: int) -> int:
    """读回整数字段；错形大声报错（会话文件是系统自己写的，错形只可能是损坏）。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"会话文件的 {key} 必须是非负整数：{value!r}")
    return value


def _dict_tuple(raw: dict[str, Any], key: str) -> tuple[dict[str, Any], ...]:
    """读回 job / 待办摘要列表；元素必须是对象，错形大声报错。"""
    value = raw.get(key, [])
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"会话文件的 {key} 必须是对象数组：{value!r}")
    return tuple(dict(item) for item in value)


def _brief_to_dict(brief: Brief) -> dict[str, Any]:
    return {
        "mode": brief.mode,
        "variant": brief.variant,
        # 导演台路线选定的生成模式（issue #101）。brief 的字段逐个显式列出，漏登记就是
        # 静默丢——重启后按模式分派（#102 段规划、#103 提示词方言）会拿不到用户选过的值。
        "director_mode": brief.director_mode,
        # 导演台打包参数（issue #104）：节点 id / 缓存名 / 引导模式。同上一句——漏登记
        # 就是静默丢，重启续接后 #105 找不到段缓存目录、包里也没有引导模式。
        "director_node_id": brief.director_node_id,
        "director_cache_name": brief.director_cache_name,
        "director_continuity_mode": brief.director_continuity_mode,
        "duration": brief.duration,
        "style": brief.style,
        "language": brief.language,
        "plot": brief.plot,
        # 起步前置澄清的结论（issue #29）。brief 的字段是逐个显式列出的，新字段不加进
        # 这里就是静默丢弃——用户重启后要重新答一遍澄清。
        "clarifications": brief.clarifications,
        # 用户选定的画布（issue #42）：同上，漏登记就静默回落默认表。元组转列表
        # 是 JSON 的口径，读回时再转回元组。
        "canvases": {family: [width, height] for family, (width, height) in brief.canvases.items()},
        # 视频输出三元组（issue #45）：定案后（推导/声明，issue #49）回写进 brief，
        # 漏登记同样静默丢——
        # 重启续接后注入卡会按默认重出，与用户选定对不上账。
        "video_output": (
            {"ratio": brief.video_output.ratio,
             "megapixels": brief.video_output.megapixels,
             "multiple": brief.video_output.multiple}
            if brief.video_output else None
        ),
        "refs": [
            {"picture": r.picture, "name": r.name, "description": r.description, "path": r.path}
            for r in brief.refs
        ],
        "draft": brief.draft,
    }


def _canvases_from_dict(raw: Any) -> dict[str, tuple[int, int]]:
    """读回用户选定画布；错形**大声报错**（issue #42 复审）。

    静默过滤错形（旧实现的 `isinstance` 过滤）＝画布悄悄回落默认表——会话文件是我们
    自己写的，错形只可能是损坏或外人改写，吞掉它就再也对不上账；与 `parse_canvas_size`
    「画布是精确数据不是自由文本」同一口径。逐条口径（复审实测补严）：

    - 键缺失 / JSON null → 空表（旧会话没有这个键，回落默认表是既定兜底）；
    - 整字段是别的形状（[]、""、0、false、标量）→ 报错——falsy 错形不许被
      ``or {}`` 悄悄洗成空表，那正是「整表丢失、回落默认」的静默危害；
    - 条目值必须是**整数对**：``["700","1300"]`` 不许静默强转、``[700.9,…]``
      不许静默截断——数据被改而不报错比丢弃更糟。
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"会话文件的画布字段错形：{raw!r}（应为 家族→[宽, 高] 的对象）")
    result: dict[str, tuple[int, int]] = {}
    for family, size in raw.items():
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            raise ValueError(f"会话文件的画布条目错形：{family} = {size!r}（应为 [宽, 高]）")
        if any(type(value) is not int for value in size):
            raise ValueError(f"会话文件的画布条目非整数：{family} = {size!r}")
        result[str(family)] = (size[0], size[1])
    return result


def _video_output_from_dict(raw: Any):
    """读回视频输出三元组；None ＝ 未定案（消费方按画布自动推导，issue #49）。

    错形**大声报错**（画布同款口径）：会话文件是我们自己写的，错形只可能是损坏或
    外人改写——吞掉它就「用户明明选了、续接后按默认重出」。值**不预强转**、原样
    交给 ``VideoOutputParams`` 校验门（``"1.0"`` 强转、``32.9`` 截断都是静默改数据，
    画布条目「不许静默强转/截断」同款纪律），函数级导入防环。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"会话文件的视频输出字段错形：{raw!r}"
                         "（应为 {ratio, megapixels, multiple} 对象）")
    from .injection_card import VideoOutputParams

    return VideoOutputParams(
        ratio=raw.get("ratio", ""),
        megapixels=raw.get("megapixels", 0),
        multiple=raw.get("multiple", 0),
    )


def _mode_is_director(mode: str) -> bool:
    """只按路线值判是不是导演台；改读能力描述符，避免第二份路线分流口径（#459）。

    为什么用 ``post_stage1_flow`` 而不再直接比 ``mode == "director"``：活跃路由判定
    只许从 ``route_capabilities`` 派生，本文件由 AST 守卫盯着不许留裸路线比较；
    导演台在表里（及未知组合兜底行）对应 ``director_stage2_pack``，base/ref 对应
    另外两档，判出来的集合与旧 ``is_director_mode`` 完全相同。
    """
    return lookup_route(mode).post_stage1_flow == DIRECTOR_STAGE2_FLOW


def _director_mode_from_dict(raw: dict[str, Any], mode: str) -> str:
    """读回导演台模式；缺值/脏值**大声报错**（issue #101）。

    后续步骤按模式分派（#102 段规划、#103 提示词方言）：空模式等于没有方言可选，
    静默回落任何一档都是拿用户没选过的口径出词。

    与 ``_route_filtered_state`` 的「静默丢跨路线数据」不冲突：那边丢的是**产物级**
    键（旧会话里合法残留的资产图提示词），丢掉不会让谁读错路线；这里是一个**单值
    字段**，值不对只可能是文件损坏或外人改写——吞掉它等于让分派拿错口径。
    """
    value = raw.get("director_mode", "")
    if not isinstance(value, str):
        raise ValueError(f"director_mode 必须是字符串：{value!r}")
    # #459：导演台识别走能力描述符；入口仍先由 validate_route_mode 拦截非法路线。
    if _mode_is_director(mode):
        return validate_director_mode(value)
    if value:
        raise ValueError(f"路线 {mode!r} 不该带 director_mode：{value!r}")
    return ""


def _director_pack_settings_from_dict(raw: dict[str, Any], mode: str) -> tuple[str, str, str]:
    """读回导演台打包参数（节点 id / 缓存名 / 引导模式），返回三元组。

    严格口径与 ``_director_mode_from_dict`` 同一套（issue #104，设计 §4）：

    - 非导演台路线带任一非空值 → 报错（否则一条 base 会话会带着「节点 42」被续接，
      而它根本不会打包，这个值只会在下一次误读时冒出来）；
    - 导演台路线的引导模式非空时必须合法——它是插件的 ``continuityMode``，写错等于
      让插件按默认猜；空串保留给 #102/#103 期间的旧会话（进打包前会再问一次）。
    """
    values = {
        "director_node_id": raw.get("director_node_id", ""),
        "director_cache_name": raw.get("director_cache_name", ""),
        "director_continuity_mode": raw.get("director_continuity_mode", ""),
    }
    for key, value in values.items():
        if not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串：{value!r}")
    if not _mode_is_director(mode):
        for key, value in values.items():
            if value:
                raise ValueError(f"路线 {mode!r} 不该带 {key}：{value!r}")
        return "", "", ""
    continuity = values["director_continuity_mode"]
    if continuity:
        # 延迟导入：``director.pack`` 会拉起素材台账与帧数学，会话读回不该为它付入口成本。
        from .director.pack import validate_continuity_mode

        validate_continuity_mode(continuity)
    return values["director_node_id"], values["director_cache_name"], continuity


def _brief_from_dict(raw: dict[str, Any]) -> Brief:
    # 路线值先过校验（issue #101 AC3）：判据对拼错值一律返回 False，单看判据会把
    # ``Director`` 静默当成 base——用户以为在跑导演台、实际在跑首尾帧链。
    mode = validate_route_mode(str(raw.get("mode", "base")))
    director_node_id, director_cache_name, director_continuity = \
        _director_pack_settings_from_dict(raw, mode)
    # 旧会话文件里的 ``pipeline`` 开关键随 #435 收口忽略：统一链无选链面，
    # 读回时不它理它（也不写回），既有会话仍可续跑。
    brief = Brief(
        mode=mode,
        variant=str(raw.get("variant", "T2VA")),
        director_mode=_director_mode_from_dict(raw, mode),
        director_node_id=director_node_id,
        director_cache_name=director_cache_name,
        director_continuity_mode=director_continuity,
        duration=float(raw.get("duration", 5.0)),
        style=str(raw.get("style", "")),
        language=str(raw.get("language", "Chinese")),
        plot=str(raw.get("plot", "")),
        clarifications=str(raw.get("clarifications", "")),
        canvases=_canvases_from_dict(raw.get("canvases")),
        video_output=_video_output_from_dict(raw.get("video_output")),
        draft=str(raw.get("draft", "")),
    )
    for item in raw.get("refs", []):
        brief.refs.append(RefItem(
            picture=int(item.get("picture", 1)),
            name=str(item.get("name", "")),
            description=str(item.get("description", "")),
            path=str(item.get("path", "")),
        ))
    return brief


@dataclass(frozen=True)
class SessionState:
    """一个 generation 的两阶段会话。"""

    directory: Path
    brief: Brief
    stage_state: dict[str, Any]
    status: str
    variant_downgraded: str = ""
    frame_images: tuple[dict[str, Any], ...] = ()
    created_at: str = ""
    updated_at: str = ""
    # 以下五键自 workbench.v1 起存在（#215）。向导直接保存时 session_id 为空——
    # 那种会话没有工作台身份，API 侧按 legacy 处理；#216 接步骤机后由步骤机填。
    schema_version: str = WORKBENCH_SCHEMA_VERSION
    session_id: str = ""
    revision: int = 0
    last_event_seq: int = 0
    jobs: tuple[dict[str, Any], ...] = ()
    action_items: tuple[dict[str, Any], ...] = ()
    # 长片的段列表（D6 spec §10）：每段的状态/产物/视频标识都在这里，是「哪一段过了」
    # 的唯一快照事实。事件重放不补它（与 jobs/action_items 不同），靠每次落盘保证。
    segments: tuple[dict[str, Any], ...] = ()
    # 素材台账（D7 spec §6.4 / #255）：参考素材的语义名、类型、编号、内容哈希与轮次。
    # **住会话状态而不是另写 asset-ledger.json**：会话文件是唯一真源（ADR 0032），
    # 另开一份文件就会出现「台账与快照各说各话」的两处口径。旧会话没有这个键 → 空表。
    asset_ledger: tuple[dict[str, Any], ...] = ()
    # 「资产清单已派生」（D7 修订 spec #279 / CONTEXT.md 同名词条）：本片的资产清单已按
    # 阶段 1 的结果落齐，件数就以台账为准（零件也算落齐）。**它分开的是「台账是空的」
    # 与「清单还没派生」**——两种情形台账都空，靠台账本身分不出来（漏落一次盘就会静默
    # 跳过整条素材循环）。它不是台账的字段：台账答「有哪几件、各走到哪一步」，这个标记
    # 答「这份清单算不算数」，塞一行占位就是拿同一个问题问两遍。
    asset_manifest_derived: bool = False
    # 进度完成态集合（#416 / spec #414 共享章）：`[{"code": 节点名, "state": 六态之一}]`，
    # 按首次出现的次序排列。**跨 job 累计**（#437 retro 修正：原先 `job.started` 清零，
    # 续段 job 一开就把阶段 1 的完成态抹成「未开始」）；同一节点重跑时新状态覆盖旧状态。
    # **住快照而不是只在事件流里**：刷新页面时事件补发只给「最近一条进度」，靠它猜完成态
    # 就会把跑过的节点全丢掉；快照是持久真源，前端只渲染。`progress_total` 是最近一次
    # 带 `node_total` 事件的应跑总数（阶段 1 计划现推）。
    progress_nodes: tuple[dict[str, Any], ...] = ()
    progress_total: int = 0

    @property
    def awaiting_frames(self) -> bool:
        return self.status == STATUS_AWAITING_FRAMES

    def save(self) -> Path:
        stage_state = {k: self.stage_state[k] for k in _STATE_KEYS if k in self.stage_state}
        # 成本表每次保存都取计量表**此刻**的全量账（issue #52）：续跑点＝落盘时机，
        # 所以它不必进白名单、也不该由各条保存路径自己记得写——手写就会漏，漏的那条
        # 路径上「跑完的成本」照旧蒸发（本仓「规则在、接线不在」的老形态）。
        # 取活账而不是照抄 state 里的那份：续跑窗口里 LLM/读图还在花钱，state 里带的
        # 是上一次保存时的旧数，照抄它就是把这段时间的成本抹掉。
        stage_state[COST_TABLE_KEY] = token_meter.snapshot()
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "status": self.status,
            "brief": _brief_to_dict(self.brief),
            "stage_state": stage_state,
            "variant_downgraded": self.variant_downgraded,
            "frame_images": [dict(item) for item in self.frame_images],
            "created_at": self.created_at or _now(),
            "updated_at": _now(),
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / SESSION_FILENAME
        previous_revision = 0
        if target.exists():
            try:
                old = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                old = {}
            if not self.created_at:
                payload["created_at"] = str(old.get("created_at") or payload["created_at"])
            previous_revision = _non_negative_int(old, "revision", 0)
        if self.schema_version == WORKBENCH_SCHEMA_VERSION:
            # revision 以文件里的数为准再 +1：调用方每次新建 SessionState（向导就是），
            # 只看内存字段会永远写 1，等于没有版本号。
            payload["session_id"] = self.session_id
            payload["revision"] = max(self.revision, previous_revision) + 1
            payload["last_event_seq"] = self.last_event_seq
            payload["jobs"] = [dict(item) for item in self.jobs]
            payload["action_items"] = [dict(item) for item in self.action_items]
            payload["segments"] = [dict(item) for item in self.segments]
            payload["asset_ledger"] = [dict(item) for item in self.asset_ledger]
            payload["asset_manifest_derived"] = bool(self.asset_manifest_derived)
            payload["progress_nodes"] = [dict(item) for item in self.progress_nodes]
            payload["progress_total"] = int(self.progress_total)
        atomic_write_text(
            target, json.dumps(payload, ensure_ascii=False, indent=2))
        return target


def save_session(directory: str | Path, brief: Brief, stage_state: dict[str, Any], *,
                 status: str = STATUS_AWAITING_FRAMES,
                 session_id: str = "",
                 schema_version: str = WORKBENCH_SCHEMA_VERSION,
                 revision: int = 0,
                 last_event_seq: int = 0,
                 jobs: tuple[dict[str, Any], ...] = (),
                 action_items: tuple[dict[str, Any], ...] = (),
                 asset_ledger: tuple[dict[str, Any], ...] = (),
                 asset_manifest_derived: bool = False,
                 progress_nodes: tuple[dict[str, Any], ...] = (),
                 progress_total: int = 0) -> Path:
    """保存或更新会话；directory 为 generation 目录。"""
    session = SessionState(
        Path(directory), brief, stage_state, status,
        session_id=session_id,
        schema_version=schema_version,
        revision=revision,
        last_event_seq=last_event_seq,
        jobs=tuple(jobs),
        action_items=tuple(action_items),
        asset_ledger=tuple(asset_ledger),
        asset_manifest_derived=bool(asset_manifest_derived),
        progress_nodes=tuple(progress_nodes),
        progress_total=int(progress_total),
    )
    return session.save()


def update_session_file(directory: str | Path, **fields: Any) -> Path | None:
    """原子地补写会话文件的若干顶层字段；workbench.v1 顺带把 ``revision`` +1。

    给「不经过 SessionState 的小改写」用（向导的变体降级补记）：重新序列化整份
    state 会丢掉不在白名单里的键，裸 ``write_text`` 又会破坏原子性。读不到或写不进
    时返回 None，调用方按既有「补记失败不阻断主流程」处理。
    """
    target = Path(directory) / SESSION_FILENAME
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        raw.update(fields)
        if raw.get("schema_version") == WORKBENCH_SCHEMA_VERSION:
            raw["revision"] = _non_negative_int(raw, "revision", 0) + 1
        atomic_write_text(target, json.dumps(raw, ensure_ascii=False, indent=2))
    except (OSError, ValueError):
        return None
    return target
def load_session(directory: str | Path) -> SessionState | None:
    """加载会话；文件不存在或 JSON 损坏返回 None（调用方决定回退到新建流程）。

    **字段内容损坏**（如画布条目错形）不走 None、抛 ValueError——那类损坏若也吞成
    None，就是「画布悄悄回落默认表」的静默危害（issue #42 复审）；精确数据坏了要响。

    读回时按**路线**过滤 stage_state（issue #80）：非多参会话丢掉资产图提示词三键，
    详见 ``_route_filtered_state``。这是路线过滤、不是容错——字段损坏照旧报错。
    """
    target = Path(directory) / SESSION_FILENAME
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    schema_version = str(raw.get("schema_version", ""))
    if schema_version not in (WORKBENCH_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION):
        return None
    session_id = raw.get("session_id", "")
    if not isinstance(session_id, str):
        raise ValueError(f"会话文件的 session_id 必须是字符串：{session_id!r}")
    # brief 先解出来：路线判据走能力描述符（#459），stage_state 的过滤要按它走（issue #80）。
    brief = _brief_from_dict(raw.get("brief", {}))
    return SessionState(
        directory=Path(directory),
        brief=brief,
        stage_state=_route_filtered_state(raw.get("stage_state", {}), brief),
        status=str(raw.get("status", STATUS_AWAITING_FRAMES)),
        variant_downgraded=str(raw.get("variant_downgraded", "")),
        frame_images=tuple(dict(x) for x in raw.get("frame_images", [])),
        created_at=str(raw.get("created_at", "")),
        updated_at=str(raw.get("updated_at", "")),
        schema_version=schema_version,
        session_id=session_id,
        revision=_non_negative_int(raw, "revision", 0),
        last_event_seq=_non_negative_int(raw, "last_event_seq", 0),
        jobs=_dict_tuple(raw, "jobs"),
        action_items=_dict_tuple(raw, "action_items"),
        segments=_dict_tuple(raw, "segments"),
        asset_ledger=_dict_tuple(raw, "asset_ledger"),
        # 旧会话没有这个键 → False（＝「没派生过」）。绝不能读成 True：那会把「阶段 1
        # 还没走完」当成「本片确实没有素材」，整条素材循环被静默跳过。
        asset_manifest_derived=bool(raw.get("asset_manifest_derived", False)),
        # 旧会话没有进度完成态（#416）：空表＋总数 0 是合法值——前端按「未开始」渲染。
        progress_nodes=_dict_tuple(raw, "progress_nodes"),
        progress_total=_non_negative_int(raw, "progress_total", 0),
    )


def find_awaiting_sessions(root_dir: str | Path) -> list[SessionState]:
    """扫描会话根目录下所有可续接的会话（阶段 1 中断的 + 等帧图的 + 三种陪跑中的）。

    只读，不猜测内容归属。三个陪跑中的态都必须在列表里：分段陪跑的中断（硬阻断、
    Ctrl-C、机器重启）代价原本是阶段 2 重做 + 已完成的所有段重来（issue #17）；多参
    逐段陪跑（issue #58）与导演台逐段陪跑（issue #105）是同一条教训的后两次，漏了
    对应值，向导就不会把中断的会话端出来——用户只能重开 GEN，也就是重做阶段 1/2。
    """
    root = Path(root_dir)
    results: list[SessionState] = []
    if not root.is_dir():
        return results
    for session_file in sorted(root.glob("**/" + SESSION_FILENAME)):
        try:
            session = load_session(session_file.parent)
        except ValueError as exc:
            # 单文件字段损坏（如画布错形）不许炸掉整个恢复扫描——但它也不许静默消失：
            # 打印出来跳过，用户看得到哪个会话坏了（issue #42 复审：严格读回的连带面）。
            print(f"[警告] 会话文件损坏，已跳过：{session_file}（{exc}）")
            continue
        if session is not None and session.status in RESUMABLE_STATUSES:
            results.append(session)
    return results


__all__ = [
    "SessionState", "SESSION_FILENAME", "STATUS_AWAITING_FRAMES", "STATUS_COMPLETED",
    "STATUS_STAGE1_RUNNING", "STATUS_SEGMENTED_RUNNING", "STATUS_REF_SEGMENTS_RUNNING",
    "STATUS_DIRECTOR_SEGMENTS_RUNNING", "RESUMABLE_STATUSES",
    "WORKBENCH_SCHEMA_VERSION", "LEGACY_SCHEMA_VERSION", "atomic_write_text",
    "update_session_file", "save_session", "load_session", "find_awaiting_sessions",
]
