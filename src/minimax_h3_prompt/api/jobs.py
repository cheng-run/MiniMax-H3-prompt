"""执行任务：同进程 asyncio、单写入者、协作式取消、启动对账（D2 §6 / issue #217）。

为什么阻塞调用走 ``asyncio.to_thread``：``run_stage1`` 是同步的 LangGraph 流，一次模型
调用可能几十秒到几分钟；直接在事件循环里跑，健康检查、详情与取消请求全部被拖住。
线程池里跑图，事件循环只负责等它、并保持可响应（D2 §6 第一条）。

取消**不是立即的**：请求只置一个 ``threading.Event``，真正的停在节点边界
（``on_step_done`` 回调）——当前节点跑完、状态已落盘，才抛 ``JobCancelled``。
界面与文案都必须按「当前步骤结束后停止」表述，不许承诺即时停止。

快照的写入全部经 ``WorkbenchSessionStore.update``（原子写 + revision），执行器不直接
碰会话文件；唯一例外是 ``active-job.json``——它记录「谁在写这个会话」，崩溃后由
``reconcile`` 据此对账。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 只用于段级注入卡写入口的签名，运行时按鸭子类型调用
    from ..director.prompts import VisualDecisionSource
    from ..ref_segments import RefSegmentJob
    from ..ui.wizard_director import DirectorStillFacts

from .. import step_machine
from ..brief_parser import (
    is_director_mode,
    is_mainstream_brief,
    is_ref_mode,
    route_emits_per_shot_first_frames,
    root_frame_redo_frames,
    route_uses_asset_ledger,
    shot_prompt_frame_variant,
)
from ..errors import error_code
from ..route_capabilities import route_capabilities
from ..route_query import (
    DIRECTOR_STAGE2_FLOW,
    FRAME_VARIANT_FL2VA,
    FRAME_VARIANT_I2VA,
    REF_ASSET_SEGMENT_FLOW,
    brief_mainstream_surface,
    director_mode_capability,
    director_swap_slot_supported,
    is_director_swap_mode,
    is_mainstream_fl2va,
    is_mainstream_i2va,
    legacy_director_t2v_gate,
)
from ..film_lock import FilmLockCard
from ..kinds import KIND_AUDIO, KIND_PICTURE, KIND_VIDEO
from ..segment_validation import segment_submission_problems
from ..session_store import (
    DIRECTOR_REWRITE_FEEDBACK_KEY,
    FRAME_SUBMISSION_KEY,
    REF_REWRITE_FEEDBACK_KEY,
    atomic_write_text,
    load_session,
)
from ..workbench_store import (
    ARTIFACT_CONCAT_ORDER_CARD,
    ARTIFACT_DIRECTOR_FINAL_FILM,
    ARTIFACT_DIRECTOR_FINAL_PACK,
    ARTIFACT_DIRECTOR_PACK,
    ARTIFACT_FINAL_FILM,
    ARTIFACT_FIRST_FRAME_PROMPT,
    ARTIFACT_LAST_FRAME_PROMPT,
    ARTIFACT_REF_SHOT_TABLE,
    ARTIFACT_SCRIPT,
    ARTIFACT_SHOT_TABLE,
    ASSET_LEDGER_STATUS_ABANDONED,
    ASSET_LEDGER_STATUS_PASSED,
    ASSET_LEDGER_STATUS_PENDING,
    ASSET_LEDGER_STATUS_REGISTERED,
    ASSET_LEDGER_SOURCE_DERIVED,
    ASSET_PROOFREAD_KEY,
    SEGMENTS_DIRNAME,
    ActionItemNotFound,
    ActionItemOut,
    ActionItemPending,
    ActionItemResolved,
    AspectMismatchUnconfirmed,
    AssetImageInvalid,
    AssetExtraInvalid,
    AssetNotFound,
    AssetReplaceUnsupported,
    AssetNotReopenable,
    AssetReopenUnsupported,
    ArchiveInvalid,
    CacheOutOfRoot,
    EventDraft,
    FinalFilmMismatch,
    FrameInvalid,
    ImageSwapUnsupported,
    FrameMismatch,
    JobNotFound,
    JobNotRunning,
    JobSummary,
    QCBlocked,
    RetryNodeNotInChain,
    ProofreadConclusionOut,
    RevisionOut,
    RouteMismatch,
    SEGMENT_STATUS_PASSED,
    SEGMENT_STATUS_PENDING,
    SEGMENT_STATUS_VALIDATING,
    SEGMENT_STATUS_WAITING_VIDEO,
    SegmentNotFound,
    SegmentNotPassed,
    SegmentResubmitUnsupported,
    SegmentVideoInvalid,
    SessionBusy,
    StartImageRequired,
    VideoUnreadable,
    WorkbenchError,
    WorkbenchSessionStore,
    asset_extras_settled,
    asset_prompt_name,
    asset_restore_candidate,
    parse_asset_prompt,
    bridge_frame_name,
    derived_asset_rows,
    merge_derived_rows,
    unsettled_picture_entries,
    director_briefing_name,
    director_first_frame_prompt_name,
    director_segment_prompt_name,
    director_tailframe_prompt_name,
    semantic_warning_of,
)

logger = logging.getLogger(__name__)

ACTIVE_JOB_FILENAME = "active-job.json"
# 会话文件里保留的 job 摘要条数（spec §5.2：最近 N 条，完整历史在事件流里）。
JOB_HISTORY_LIMIT = 20
# 导演台阶段 2 的两件事（spec #253 §5.2 / §8.1-§8.2）：规划与逐段写词。它们仍是
# ``advance`` 的 job，不单独占 step；节点名只进 ``job.progress``。
DIRECTOR_PLAN_NODE = "director_plan"
DIRECTOR_WRITE_NODE = "director_segment_write"
# 开场帧步的进度节点名（#427 / spec #414 导演台文生章「开场帧步恒列」）：它恒列
# 进导演台进度清单，t2v 时以「已跳过」发出（见 ``_execute_director_stage2`` 开头），
# i2v/fl2v 则由既有 ``director_start_image`` 待办链承接真实收图——清单里这一格
# 两条路都存在，用户能分清「没跑」和「忘跑」。名字只在此一份声明，清单从这里取。
DIRECTOR_OPENING_NODE = "director_opening_frame"


def build_chat_model() -> Any:
    """导演台规划/写段的模型构造口（唯一一处；测试在这一层打桩）。

    为什么不像别处那样在函数里直接 ``from ..model_factory import build_chat_model``：
    这条路线要连建两次客户端（规划一次、写段一次），接缝放在模块上，用例才能用一个
    桩同时替掉两处而不碰真实网关。延迟导入的理由与大模型栈入口一致。
    """
    from ..model_factory import build_chat_model as factory

    return factory()


def _record_fresh_pre_report(state: dict[str, Any], table_text: str) -> None:
    """镜头表改动后复算 PRE 并写回 ``qc_reports``（#450 / #437 复审收口）。

    桩管线与真实路径的镜头表审普通 revise 都要走这一步，此前两处各写三行同样
    代码；抽到一处保证「复算 PRE 门」只有一份口径，改一边漏一边的旧形态不再回来。
    """
    from ..qc_gates import evaluate_pre

    reports = dict(state.get("qc_reports") or {})
    reports["pre"] = evaluate_pre(table_text).to_dict()
    state["qc_reports"] = reports


# 导演台 t2v 闸（#427/#457）自 #466 起直接读 ``route_query.legacy_director_t2v_gate``：
# 旧模块级包装只是多一层转发，删掉后编排侧三处调用与共享实现之间不再有中转站。
# ``legacy_director_t2v_gate`` 已在上方从 ``route_query`` 导入（唯一共享实现，不改名、
# 不改 ``route_query`` 侧行为）；本模块不保留同名别名。

# 长片分段循环的 job kind 与进度节点名（D6 spec §5.3）。进度事件的 stage 取
# ``step_machine.STEP_SEGMENTING``，与阶段标签同源。
JOB_KIND_SEGMENT = "segment"
SEGMENT_PLAN_NODE = "segment_plan"
SEGMENT_PLAN_FILENAME = "plan.json"

# ``segmenting`` 阶段里的三种子步骤（D6 #246）：一次 job 只做一件，落盘后再接下一件。
# 用「读持久化事实」决定跑哪一种（``_segment_step``），不把子步骤塞进 job 记录——
# job 记录会因 15 段 × 2 条挤爆 ``JOB_HISTORY_LIMIT``，段状态才是唯一事实源。
SEGMENT_STEP_PLANNING = "planning"
SEGMENT_STEP_WRITE = "write"
SEGMENT_STEP_VALIDATE = "validate"
# 全部段通过后的下一步（D6 §9）：拼成 final.mp4 并收成 completed。它同样由
# ``_segment_step`` 从**已落盘的段状态**判定，所以拼接失败后的重试不需要额外记账。
SEGMENT_STEP_ASSEMBLE = "assemble"
SEGMENT_STEP_DONE = "done"

# 导演台段循环的子步骤（D8 §5.5-§5.6 / §8.3 / #264）。它复用同一组段状态四态，
# 只是「pending 的下一步」比 base/ref 多：按需词、段首图、尾帧词都发生在等视频之前。
# 这些名字只进分派，不进 job 记录——判据依旧是**已落盘的段状态与词文件**。
DIRECTOR_STEP_FIRSTFRAME = "director_firstframe"
# 批量补齐段首帧词（#386）：它是一次独立 job 的进度节点名（不带段号），与上面
# 逐段的 ``director_firstframe-NN`` 分属两种呈现，别合并成一个常量。
DIRECTOR_FIRSTFRAME_BATCH_NODE = "director_firstframe_batch"
DIRECTOR_STEP_SEGMENT_IMAGE = "director_segment_image"
DIRECTOR_STEP_TAILFRAME = "director_tailframe"
# fl2v 双批准门的两个停点步（#430）：帧词在盘上但没经人批准时，步进机停在这里
# 只挂审批待办，不写该段运动词。命名沿 ``director_<slot>`` 的步进命名法：
# 一个管段首帧词（``director_firstframe_review`` 步）、一个管段尾帧词
# （``director_tailframe_review`` 步），与既有 ``director_firstframe`` /
# ``director_tailframe``（写词步）分开，避免「写词步」与「等批准」混成一件事。
DIRECTOR_STEP_FIRSTFRAME_REVIEW = "director_firstframe_review"
DIRECTOR_STEP_TAILFRAME_REVIEW = "director_tailframe_review"
# 主流 fl2v 批准后补写缺席运动词的执行步（#430）：与写词步（``director_firstframe`` /
# ``director_tailframe``）同区并列——步进机停在这里只跑一次补写，不挂帧词那两种
# 审批卡。执行体直接复用阶段 2 的 ``_write_director_project``（只含第 number 段的
# 缺段清单），不在段循环里另写一套写段器；收尾不直接挂 ``segment_video``——
# 尾帧词生产与尾帧词批准都在段循环里排在交视频之前，直接挂视频会把尾帧链
# 整条跳过去（#430 实测：seg2 运动词在盘、尾帧词却一份不产），收尾改为起下一
# 段作业续算，由步进机盘面重判尾帧链。
DIRECTOR_STEP_SEGMENT_WRITE = "director_segment_write"
DIRECTOR_STEP_WAIT_VIDEO = "director_wait_video"
DIRECTOR_STEP_FINALIZE = "director_finalize"
DIRECTOR_STEP_DONE = "director_done"
# 全部段通过之后的最后一步（D8 §12 / #266）：交付归档。它同样是「读盘判出来的」
# 子步骤——判据是快照里那条已决议、带两个素材 id 的 ``director_delivery`` 待办。
DIRECTOR_STEP_DELIVERY = "director_delivery"

# 段任务的进度节点名（带段号，前端据进度事件显示「正在写/校验第几段」）。
SEGMENT_WRITE_NODE = "segment_write"
SEGMENT_VALIDATE_NODE = "segment_validate"
SEGMENT_ASSEMBLE_NODE = "segment_assemble"

# 素材循环（D7 spec §5.3 / §6.2）：出词与校对是**两个独立 job**，都记这个 kind；
# 中间隔着持久化的 ``asset_image`` 待办（不是阻塞线程）。
JOB_KIND_ASSET_LOOP = "asset_loop"
# 校对不通过后的「改词再掷」（#288）：它是一次模型调用，必须异步。单独一个 kind 才
# 回答得了「任务列表里那条几十秒的是什么」——出词、校对都不花这么久。
JOB_KIND_ASSET_REWORD = "asset_reword"
# 导演台打包（D8 spec §5.4 / #263）：唯一会写二进制产物的 job，也是唯一可能长时间
# 占磁盘的一步。单独一个 kind 才回答得了「任务列表里跑了三分钟的那条是什么」。
JOB_KIND_PACK = "pack"
DIRECTOR_PACK_NODE = "director_pack"
# 段首帧词按段重出（#386）：一次模型调用，必须在后台作业里跑。单独一个 kind 才
# 回答得了「任务列表里那条几十秒的是什么」——审批本身不调模型，重出才调。
JOB_KIND_DIRECTOR_FIRSTFRAME = "director_firstframe"
# 段尾帧词按段重出（#431）：与段首帧词重出同形——一次模型调用，必须在后台作业里跑。
# 单独一个 kind 才回答得了「任务列表里那条几十秒的是什么」——它与首帧词重出是两档
# 不同的词（图生图三段式 vs 文生图一帧），任务列表混成一个 kind 会让排障分不清
# 「哪一档词在重出」。#430 的尾帧审批 revise 只记裁定，本票才接这个作业。
JOB_KIND_DIRECTOR_TAILFRAME = "director_tailframe"
# 已通过段带意见改词（#397）：一次模型调用 + 强制重打包 + 级联，分钟级，必须在后台
# 作业里跑。单独一个 kind 才回答得了「任务列表里那条几分钟的是什么、为什么段还
# 显示已通过」——作废时机在改词成功之后（见 ``reopen_segment``），kind 就是前端
# 「正在按你的意见改写本段提示词」呈现的前端状态来源（文案在 #398）。
JOB_KIND_DIRECTOR_REWRITE = "director_rewrite"
# 改词作业的进度节点名前缀（#397）：带段号，前端据 job.progress 显示改写中。
DIRECTOR_REWRITE_NODE = "director_rewrite"
# r2v 素材替换作业（#434）：一次台账同号换正本 + 只废引用段 + 强制重打。单独一个
# kind 才回答得了「这几分钟在干什么」——它不是改词（没有意见、没有 LLM 改写），
# 也不是换段（半径不是段号区间），混进 ``director_rewrite`` 会让人以为要等一段
# 改词的模型调用回来。分码理由与 ``asset_reopen_unsupported`` 同源：替换是循环外
# 的粗动作，前端要分得开「循环内换图」与「循环外替换」。
JOB_KIND_ASSET_REPLACE = "asset_replace"
ASSET_REPLACE_NODE = "asset_replace"
# ref 带意见改词（#425）：一次模型调用，只换 detailed_description 画面正文，
# 成功后只废本段（清视频引用挂新待办），与空意见「换一段」（只换视频、不动词）是
# 两档动作——kind 单列才分得清任务列表里那条「正在按意见改写」是在动词还是只等视频。
JOB_KIND_REF_REWRITE = "ref_rewrite"
REF_REWRITE_NODE = "ref_rewrite"
# 交付归档（D8 §12 / #266）：唯一会复制成片并现算包摘要的 job。单独一个 kind 才回答
# 得了「会话为什么在收尾阶段又跑了几十秒」——它是长 I/O，不是一次段校验。
JOB_KIND_DELIVERY = "delivery"
DIRECTOR_DELIVERY_NODE = "director_delivery"
# 一次 job 只做一件：子步骤按**已落盘的台账事实**决定（``_asset_step``），不另记账。
ASSET_STEP_WRITE = "write"
ASSET_STEP_PROOFREAD = "proofread"
ASSET_STEP_DONE = "done"
ASSET_WRITE_NODE = "asset_write"
ASSET_PROOFREAD_NODE = "asset_proofread"
# 改词作业的进度节点名（#288）：进度带据此显示「素材改词」，前端 status.ts 同一张映射。
ASSET_REWORD_NODE = "asset_reword"
# 恢复阶段 1 原文（#291）：单独一个 job kind，与改词分开——它一次模型都不调，只把
# 阶段 1 那份词覆盖写回；任务列表里混在 ``asset_reword`` 里会让人以为又花了一次钱。
JOB_KIND_ASSET_RESTORE = "asset_restore"
ASSET_RESTORE_NODE = "asset_restore"

# advance 没有请求体；幂等键绑定的「请求摘要」是一个常量，同 key 重发永远算同一份命令。
_JOB_FINGERPRINT = hashlib.sha256(b"advance").hexdigest()


def _retry_fingerprint(node: str) -> str:
    """带重试节点的 advance 摘要（#417）：节点名进摘要。

    摘要必须区分落点：同一个 Idempotency-Key 先从 A 节点重试、再从 B 节点重试，
    若摘要不含节点名就会重放第一份响应，用户以为改了落点、系统其实没换（与
    ``_reopen_fingerprint`` 把段号与意见都进摘要同一条纪律）。
    """
    return hashlib.sha256(f"advance:retry_from:{node}".encode("utf-8")).hexdigest()


def _reopen_fingerprint(index: int, feedback: str = "") -> str:
    """换段请求的摘要：段号与意见都进摘要（#397），同 key 换意见重发不能重放上一份响应。

    意见进摘要的理由与段号同一条：同一个 Idempotency-Key 先空意见再带意见，
    若摘要不含意见会重放「换一段已受理」的空响应，用户以为改词已起其实没起。
    """
    return hashlib.sha256(
        f"reopen:{int(index)}:{feedback}".encode("utf-8")).hexdigest()


def _reopen_asset_fingerprint(asset_id: str) -> str:
    """换图请求的摘要：素材标识进摘要，同 key 换一件重发不能重放上一件的响应。"""
    return hashlib.sha256(f"reopen-asset:{asset_id}".encode("utf-8")).hexdigest()


def _replace_asset_fingerprint(asset_id: str, new_sha256: str) -> str:
    """替换请求的摘要：目标素材与新件哈希都进摘要（#434）。

    两个量各防一种重放：同一幂等键配另一件素材不能冒充第一次的替换；同一件
    配另一份新字节也不能——后者是「替换件换了、响应还说旧的那次受理了」，与
    ``_reopen_fingerprint`` 把意见进摘要同一条纪律（#397）。
    """
    return hashlib.sha256(
        f"replace-asset:{asset_id}:{new_sha256}".encode("utf-8")).hexdigest()


def _image_swap_fingerprint(slot: str, number: int, asset_sha256: str) -> str:
    """换图请求的摘要：槽位、段号与新图哈希都进摘要（#431）。

    与 ``_replace_asset_fingerprint`` 同一条纪律：同一幂等键不能在换了槽位或换了
    新字节后冒充第一次的受理——重放回放的是第一次的 job 摘要，换图半径却已经
    变了，那是拿旧响应冒充新动作。
    """
    return hashlib.sha256(
        f"image-swap:{slot}:{number}:{asset_sha256}".encode("utf-8")).hexdigest()


def _require_cache_inside_root(root: Path, directory: Path) -> None:
    """段缓存目录解析后必须仍在配置根内（#265 路径安全的第一道）。

    第二道是 ``cache.assert_files_inside``（逐文件）——但它的基准就是**这个目录**：
    目录本身被符号链接指到根外时，逐文件校验也跟着跑出去，等于没校验。两道判据各管
    一层，缺一条就能把别人的文件删掉。

    判据本体在 ``director.cache.assert_directory_inside``（#394 复审 B1）：CLI 改词
    删缓存也曾直调删除件、缺这一道，两份判据一旦分家就会有一侧漏判——这里只翻成
    工作台的稳定错误码与文案，不另写一份检查。
    """
    from ..director.cache import assert_directory_inside

    try:
        assert_directory_inside(root, directory)
    except ValueError:
        raise CacheOutOfRoot(
            f"段缓存目录不在配置根内：{directory}（解析后不在 {root} 之下；"
            "目录可能被符号链接引到别处）") from None


def _resolve_fingerprint(item_id: str, decision: str | None,
                         revisions: list[dict[str, str]],
                         frames: dict[str, str] | None,
                         video_asset_id: str | None = None,
                         asset_id: str | None = None,
                         start_asset_id: str | None = None,
                         end_asset_id: str | None = None,
                         confirm_aspect_mismatch: bool = False,
                         pack_asset_id: str | None = None) -> str:
    """resolve 的请求摘要：待办、决定、修订内容、帧槽与素材标识都算进去。

    段视频素材（``video_asset_id``）必须进摘要：不进的话，同一个 Idempotency-Key 换一段
    视频重发会**重放第一次的响应**，用户以为重交了、系统其实没执行。素材循环的交图
    （``asset_id``）同理：换一张图重发不能重放上一张的结论。导演台的两张图与画幅确认
    同一条纪律：换图或改确认状态都不算同一份请求。
    """
    canonical = json.dumps(
        {"item_id": item_id, "decision": decision, "revisions": revisions,
         "frames": frames or {}, "video_asset_id": video_asset_id or "",
         "asset_id": asset_id or "", "start_asset_id": start_asset_id or "",
         "end_asset_id": end_asset_id or "",
         "confirm_aspect_mismatch": bool(confirm_aspect_mismatch),
         "pack_asset_id": pack_asset_id or ""},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# resolve 的四个去向。待办 kind 与 brief 建好后不再改写，所以先在锁外读一次决定
# 「要不要起任务」是安全的；「待办是否仍 pending」仍由 _decide 在存储层锁内判定。
# 帧选择在决议时落进 ``session_store.FRAME_SUBMISSION_KEY``（为什么要先落盘见那里）。
_BRANCH_REVIEW = "review"
# legacy（#445 核查）：旧 base 帧链通过审查后的帧闸门与帧提交去向。现行八路线
# 无生产者，只保留给旧会话已挂的 ``stage1_review``／``frame_submission`` 卡决议。
_BRANCH_FRAME_GATE = "frame_gate"
_BRANCH_FRAMES = "frames"
# 第三个待办（D6 §8）：交本段视频。与帧提交同形——不是 approve/revise，靠 video_asset_id
# 分型，resolve 之后起一个段校验 job。分支名就是待办 kind，不另抄一份字面量。
_BRANCH_SEGMENT_VIDEO = step_machine.ACTION_SEGMENT_VIDEO
# 第四个去向（D7 §5.3）：素材循环。它同时覆盖两个入口——ref 会话通过阶段 1 审查
# （先出第 1 件的词）与交回一张素材图（跑校对）。
_BRANCH_ASSET_LOOP = step_machine.ACTION_ASSET_IMAGE
# 补交口（#279 §补交口 / #284）：素材循环走完之后的阻塞决定点。分支名就是待办
# kind——「交完了」与「没有，就这样」都从这里放行，随后照常走通用推进。
_BRANCH_ASSET_EXTRA = step_machine.ACTION_ASSET_EXTRA
# 第五个去向（D8 §5.6）：导演台开场首帧。**两个入口共用同一个待办 kind、不同分支**：
# 审查通过后只挂待办（``_GATE``，不起任务，与 base 的帧闸门同形），交图之后才起阶段 2
# （``_BRANCH_DIRECTOR_START_IMAGE``）。合成一个分支会让「刚挂出的待办」也被当成
# 「要起任务的交图」，直接撞上「非闸门分支没有任务」的内部不一致。
# 其中 ``_BRANCH_DIRECTOR_START_GATE`` 是 legacy（#445 核查）：现行导演台走主流
# 检查点与开场首帧步（#427），不再从 ``stage1_review`` 批准转出这张闸门；保留给旧会话。
_BRANCH_DIRECTOR_START_GATE = "director_start_gate"
_BRANCH_DIRECTOR_START_IMAGE = step_machine.ACTION_DIRECTOR_START_IMAGE
# 第六个去向（D8 §5.6 / #264）：切镜段的段首图。与开场首帧同形——交图之后起 job
# 继续本段（写尾帧词或挂 segment_video），没有闸门入口（词先自动产出，再挂待办）。
_BRANCH_DIRECTOR_SEGMENT_IMAGE = step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE
# 第六个半去向（#386）：i2v 多段的段首帧词审批。approve 只挂段图待办（闸门），
# revise 走专用重出作业（``director_firstframe``）；与段图待办分家，理由见
# ``step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW``。
_BRANCH_DIRECTOR_FIRSTFRAME_REVIEW = (
    step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)
# 第六个半之续（#430）：fl2v 段尾帧词审批。approve 是闸门（不起任务、步进机续挂
# ``segment_video``）；revise 记意见进尾帧按段账并起专用重出作业（#431 接线，
# 与首帧词重出同一条线），作业失败时收尾门看「最近一次是 revise」再挂审批卡。
# 理由见 ``step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW``。
_BRANCH_DIRECTOR_TAILFRAME_REVIEW = (
    step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW)
# 第六个四分之二去向（#431 fl2v 换图第二档）：段尾帧图交回卡。卡只在段已成片、
# 用户明确要换图时由前端发起（没有步进机自动挂卡者）；裁定支在锁内 ``_decide``
# 落新图并按帧槽半径作废词文件，随后起专用换图作业强制重打导演包（与 r2v 素材
# 替换 #434 同形：同步删词、后台重打）。三档共用同一条执行面，新卡只是触发形态
# 之一，另一触发面是 ``replace_director_image`` 专用端点（见该方法）。
_BRANCH_DIRECTOR_SEGMENT_TAILFRAME = (
    step_machine.ACTION_DIRECTOR_SEGMENT_TAILFRAME)
# 第六个四分之三去向（#429 i2v 换图第二档）：段首帧图交回卡。与尾帧卡同形——
# 卡只在段已成片、用户明确要换图时由前端发起；裁定支在锁内 ``_decide`` 落新图并按
# 帧槽半径只作废本段，随后起同一条换图作业执行面（``_run_image_swap``，与专用端点
# 同一触发面形态）。两卡分 kind：事件与回显必须能分清「换首帧图」与「换尾帧图」。
_BRANCH_DIRECTOR_SEGMENT_FIRSTFRAME = (
    step_machine.ACTION_DIRECTOR_SEGMENT_FIRSTFRAME)
# 第七个去向（D8 §12 / #266）：交付归档。它有自己的同步校验（包段数/成片宽高），
# 过了才起 job；与其他交图分支不同，这一支的 job kind 是 ``delivery``。
_BRANCH_DIRECTOR_DELIVERY = step_machine.ACTION_DIRECTOR_DELIVERY
# 新主干两处检查点（#407）：镜头表审与逐镜词终审。approve 都要起专用续段 job
# （写词续段 / 终审收尾不需要模型时不起？——见 ``_run_mainstream_continue``）；
# revise 只重写被点名镜，同样走专用 job kind，不挤进通用 ``_run`` 的步进判据，
# 理由与改词作业同源（#288）：「返工哪一镜」是裁定的事实，不是盘上步进能
# 反推的——塞进 ``_resume_step`` 会让跨镜返工算错落点。
_BRANCH_MAINSTREAM_SHOT_REVIEW = step_machine.ACTION_MAINSTREAM_SHOT_REVIEW
_BRANCH_MAINSTREAM_PROMPT_REVIEW = step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW
_JOB_KIND_MAINSTREAM = "mainstream_continue"
# 新主干续段 job 的进度节点名（#407）：镜头表审/词终审决议后的写镜与收尾都跑它。
# 与 job kind 同值但用途不同（一个是任务账、一个是进度事件），别把两处合成一处。
MAINSTREAM_CONTINUE_NODE = "mainstream_continue"


def _asset_step_of(
    ledger: Sequence[Mapping[str, Any]],
) -> tuple[str, int]:
    """素材循环走到哪一步：**只看台账**（最大连续通过编号 + 1），不看 job 历史。

    严格串行意味着「第 1..N-1 件已定稿、当前是第 N 件」由编号本身就说得清；事件与
    job 记录只做通知，进程重启后不靠它们重建进度（D7 §6.4 / §14）。当前件上带着
    ``ASSET_PROOFREAD_KEY`` ＝ 用户已交图、还差校对；否则该件还欠出词。

    筛选跳过**已定稿**与**已放弃**两种行（#282）：放弃一件若仍算「当前」，循环就永远
    停在那件上——用户点了放弃反而更走不动，等于用另一种姿势再死锁一次。筛选住
    ``workbench_store.unsettled_picture_entries``，位置锁用的是同一份。
    """
    pictures = unsettled_picture_entries(ledger)
    if not pictures:
        return (ASSET_STEP_DONE, 0)
    entry = pictures[0]
    number = int(entry["number"])
    if str(entry.get(ASSET_PROOFREAD_KEY) or "").strip():
        return (ASSET_STEP_PROOFREAD, number)
    return (ASSET_STEP_WRITE, number)


def _settle_asset(
    ledger: Sequence[Mapping[str, Any]], number: int, passed: bool,
) -> list[dict[str, Any]]:
    """把第 ``number`` 件的校对结论写进台账：轮次 +1，通过即定稿，收回交图标识。

    这是「轮次 + 状态」的唯一转移规则：收尾写盘与「下一件是谁」的判定都调它，
    两处各写一遍就会在改状态名时静默分家。

    **已放弃的行一律不动**（#282）：放弃是在循环里当场做的决定，一份晚到的校对结论
    （交图后才放弃、job 已经排上）不许把它改回「交过没通过」再重开卡片——那样放弃
    键在慢任务面前就失效了。
    """
    updated: list[dict[str, Any]] = []
    for entry in ledger:
        row = dict(entry)
        if (str(row.get("kind")) == KIND_PICTURE
                and int(row.get("number", 0)) == int(number)):
            if row.get("status") == ASSET_LEDGER_STATUS_ABANDONED:
                updated.append(row)
                continue
            row["round"] = int(row.get("round", 0)) + 1
            # 通过 → 定稿；**不通过回 ``pending``**（#279 复审）：``registered`` 的定义是
            # 「交回了、还没校对过」，一份已被判不通过的图不该继续挂在那个状态上——
            # 否则「交过没过」与「还没来得及校对」在台账上长得一模一样。
            row["status"] = (ASSET_LEDGER_STATUS_PASSED if passed
                             else ASSET_LEDGER_STATUS_PENDING)
            # 交上去的那张已经判过：清掉它，下一轮重新交图才算数。
            row.pop(ASSET_PROOFREAD_KEY, None)
        updated.append(row)
    return updated


# 校对不通过后**定稿**的两条出路（#289）：只有它们会把补漏并进素材画面事实、把这一件
# 记成 ``passed``；重掷的两条一个字都不碰（spec #286「并入发生在定稿那一刻」）。
# 判据只有这一份：锁外的预演与锁内的落盘都读它，两处各写一份时改一处就会让
# 「重掷中途也并入」这种错误在另一边静默通过。
_SETTLING_ASSET_DECISIONS = frozenset({
    step_machine.DECISION_ACCEPT_IMAGE_FACTS,
    step_machine.DECISION_KEEP_DESCRIPTION,
})

# 每种待办认哪几个决议值，各自只有**一份声明**（retro 2026-11-15）：写在比较表达式
# 里的字面元组是同一张白名单的第二份副本，改一处、漏一处时不会报错——#286 复审抓到的
# 正是这种分家（事件侧只抄了三个决议值，漏了两条定稿出路）。结构守卫
# ``tests/test_decision_whitelists.py`` 咬住这条：白名单只能是具名常量。
_STAGE1_REVIEW_DECISIONS = frozenset({
    step_machine.DECISION_APPROVE,
    step_machine.DECISION_REVISE,
})
_ASSET_EXTRA_DECISIONS = frozenset({
    step_machine.DECISION_SUBMIT_EXTRAS,
    step_machine.DECISION_NO_EXTRAS,
})
# 决议后直接跑阶段 2 的那几个决议值（approve 与帧提交）：`_run_decision` 里「跑哪条
# 执行路径」与「收尾接哪条」两处判据共用这一份。
_STAGE2_DECISIONS = frozenset({
    step_machine.DECISION_APPROVE,
    step_machine.DECISION_SUBMIT_FRAMES,
})


@dataclass(frozen=True)
class _ImageFacts:
    """定稿那条出路的合并结果（#289）：写进素材画面事实的描述 + 本次落笔的清单。

    ``description`` 是唯一的正文产物（写进 ``state[PROOFREADS_KEY][语义名]``）；
    生图词**不在**这里——它逐字不动，压根没有「改写后的词」这个字段。
    """

    description: str
    adjudications: tuple[Any, ...]
    facts: tuple[str, ...]
    skipped: tuple[str, ...]


def _merge_image_facts(
    description: str,
    prompt_body: str,
    name: str,
    conclusion: Mapping[str, Any] | None,
    *,
    apply_deviations: bool,
) -> _ImageFacts:
    """按图改文案／保留原描述的合并（#289）：纯函数，全部落在**素材画面事实**上。

    ``apply_deviations`` 是两条出路的唯一差别：按图改文案做定点替换（引文那一处换成
    图中实见），保留原描述一个字都不动偏差。补漏两者都并入，且只在**定稿那一刻**
    做——重掷中途的图还没定下来，它的细节不该写进描述（spec #286「补漏的归宿」）。

    合并本身复用 ``merge_asset_description``（定点替换 + 尾部「；」追加），这里只做
    三件它不管的事：挑底本、补漏去重、失锚引文的留痕。**失锚不静默**：工作台的四选
    是按件一次（没有 CLI 那种逐条补锚的问答），那一处没落进描述就列进 ``skipped``，
    由卡片与任务详情说出来——猜一处改了算会改错地方，静默丢掉则偏差没纠。
    """
    from ..asset_proofread import (
        DECISION_REWRITE,
        Adjudication,
        Deviation,
        merge_asset_description,
    )

    base = str(description).strip() or str(prompt_body).strip()
    merged = base
    applied: list[Any] = []
    skipped: list[str] = []
    deviations = (conclusion or {}).get("deviations") or []
    for row in (deviations if apply_deviations else ()):
        if not isinstance(row, Mapping):
            continue
        adjudication = Adjudication(
            Deviation(str(row.get("aspect") or ""), str(row.get("prompt_quote") or ""),
                      str(row.get("observed") or "")),
            DECISION_REWRITE)
        try:
            merged = merge_asset_description(merged, [adjudication], [], name=name)
        except ValueError as exc:
            # 引文在这一版描述里已经不在了（上一轮已经按图改过）、或多处命中：
            # 那一条不落笔，但**说出来**。
            skipped.append(f"{adjudication.deviation.aspect or adjudication.deviation.prompt_quote}"
                           f"（{exc}）")
            continue
        applied.append(adjudication)
    facts: list[str] = []
    for row in (conclusion or {}).get("omissions") or []:
        fact = str((row or {}).get("fact") or "").strip() if isinstance(row, Mapping) else ""
        # 去重判据是**逐字**出现（spec #286「补漏的归宿与去重」）：同一件反复校对时
        # 同一句话不许并进第二遍。判据不猜语义——漏判只是少一条可见事实，
        # 错并一条冗余事实倒会污染描述主体。
        if not fact or fact in merged or fact in facts:
            continue
        facts.append(fact)
    if facts:
        # 尾部并入走**既有的纯函数**（spec #286「不新写合并逻辑」）：它只追加、不改写
        # 既有文字，与上面的定点替换共用同一份「；」分隔口径。去重仍是本函数的活——
        # 同一件反复校对时，同一句话不许并进第二遍。
        merged = merge_asset_description(merged, [], facts, name=name)
    return _ImageFacts(merged, tuple(applied), tuple(facts), tuple(skipped))


def _image_facts_note(result: _ImageFacts, *, apply_deviations: bool) -> str:
    """定稿出路的结果文案：卡片 ``reason`` 与任务 ``detail`` 共用这一句（#289）。

    卡片决议后就从界面上消失了，「已按图补入 N 条」没有第二处可展示——所以它必须
    落在**已决议的卡片**与**这次决议的任务**上（快照与事件都读得到）。
    """
    if apply_deviations:
        text = (f"已按图改文案：{len(result.adjudications)} 处偏差按图中实见改在"
                f"素材画面事实里；已按图补入 {len(result.facts)} 条。生图词逐字未改。")
    else:
        text = (f"已按明知故犯保留原描述：描述里的偏差一处未动；"
                f"已按图补入 {len(result.facts)} 条。生图词逐字未改。")
    if result.skipped:
        text += ("\n这几处没有落笔（引文在这一版描述里已找不到或多处命中）："
                 + "；".join(result.skipped))
    return text


def _apply_image_facts(
    stage_state: dict[str, Any], preview: Mapping[str, Any],
) -> dict[str, Any]:
    """把定稿出路的合并结果写进**素材画面事实**（#289）。

    落点只有这一处：``state[asset_proofreads][语义名]``——下游写视频提示词时
    （``generation._with_merged_descriptions`` → ``proofread_descriptions``）取的就是
    它。生图词产物一个字都不写：词是指令、描述才跟图。
    """
    from ..asset_proofread import PROOFREADS_KEY, STATUS_DONE, ProofreadRecord, proofread_rows

    result = preview["result"]
    name = str(preview["name"])
    records = proofread_rows(stage_state)
    records[name] = ProofreadRecord(
        name=name,
        sha256=str(preview["sha256"]),
        status=STATUS_DONE,
        description=result.description,
        adjudications=tuple(result.adjudications),
        omissions=tuple(result.facts),
    ).to_dict()
    stage_state[PROOFREADS_KEY] = records
    return stage_state


def _render_asset_prompt(number: int, name: str, prompt: str) -> str:
    """资产图词产物正文：头部写语义名/类型/编号，空行以下是可直接复制的词（D7 §7）。

    解析侧是 ``workbench_store.parse_asset_prompt``（详情读取也要用同一条规则），
    两份格式靠这个空行对齐。
    """
    return "\n".join([
        f"# 资产图提示词 · 第 {number} 件",
        f"- 语义名：{name}",
        "- 类型：Picture",
        f"- 编号：{number}",
        "",
        str(prompt).strip(),
        "",
    ])


def _proofread_payload(report: Any) -> dict[str, list[dict[str, str]]]:
    """把对照器结论翻成待办载荷里的结构化形态（#288）。

    两张清单与 ``ProofreadConclusionOut`` 同形：偏差 ``aspect/prompt_quote/observed``、
    补漏 ``aspect/fact``。改词作业只读这一份，**不从渲染后的 ``reason`` 反解析**——
    渲染文案是给人看的，措辞随时会改，反解析会在改文案那天静默读错。
    """
    return {
        "deviations": [
            {"aspect": str(item.aspect), "prompt_quote": str(item.prompt_quote),
             "observed": str(item.observed)}
            for item in report.deviations],
        "omissions": [
            {"aspect": str(item.aspect), "fact": str(item.fact)}
            for item in report.omissions],
    }


def _reword_feedback(deviations: Sequence[tuple[str, str, str]]) -> str:
    """轮次账里的「意见」：把偏差清单原样带上（#288）。

    ``asset-rounds.jsonl`` 的 ``feedback`` 是事后追查「这一轮为什么改」的唯一依据；
    只写「按 AI 改词」而不写改了什么，翻账时仍然得去猜。格式与 CLI 那句同源。
    """
    items = "；".join(
        f"{aspect}：描述「{quote}」→ 图中「{observed}」"
        for aspect, quote, observed in deviations)
    return f"校对裁决重生成：AI 按偏差改词（{items}）"


PROOFREAD_STEP_VISION = "视觉客户端不可用"
PROOFREAD_STEP_CALL = "读图调用失败"
PROOFREAD_STEP_PARSE = "结论解析失败"
PROOFREAD_INCOMPLETE = "校对未完成"


class ProofreadUnavailable(RuntimeError):
    """读图不可用的三种形态之一（#290）：带环节标签，收尾时这一件照常定稿。

    ``step`` 是给用户看的失败环节——三者的修法不同（改配置 / 查网关 / 查模型输出），
    混成一句会把人引向错误方向；``cause`` 是原始异常，进日志与卡片 reason 摘要。
    """

    def __init__(self, step: str, cause: BaseException) -> None:
        super().__init__(step)
        self.step = step
        self.cause = cause


def _error_summary(exc: BaseException, limit: int = 200) -> str:
    """异常的一句话摘要：折成单行并截断（完整现场留给日志）。

    reason 是给人读的卡片文案，几百字的排查提示会把「哪一步失败」淹掉；截断标记
    ``…`` 明说这里不是原文全文。
    """
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if len(text) <= limit else text[:limit] + "…"


def _unproofread_reason(exc: ProofreadUnavailable) -> str:
    """「校对未完成：哪一步——原始错误摘要」：点名环节，原文摘要留给排查（#290）。"""
    return (f"{PROOFREAD_INCOMPLETE}：{exc.step}"
            f"——{_error_summary(exc.cause)}。本件已定稿。")


def _read_image_for_proofread(path: Path, request: str) -> Any:
    """读图 + 结论解析，三种「不可用」各带环节标签抛 ``ProofreadUnavailable``（#290）。

    除了这三种，其余异常照旧往上冒（那是任务故障，不是「读图不可用」）：本函数
    只把「建客户端失败 / 调用失败 / 结论解析失败」翻译成可读的环节名。
    """
    from ..asset_proofread import parse_reading
    try:
        from ..tools.reference_auditor import (
            VisionClientUnavailable,
            describe_image,
        )
    except ImportError as exc:
        # 读图模块本身导不进来（依赖没装）也是「客户端不可用」，不是调用失败。
        raise ProofreadUnavailable(PROOFREAD_STEP_VISION, exc) from exc
    try:
        raw = describe_image(path, request)
    except (ImportError, VisionClientUnavailable) as exc:
        # ``describe_image`` 内部懒导入 agents 栈，缺依赖时同样是客户端不可用。
        raise ProofreadUnavailable(PROOFREAD_STEP_VISION, exc) from exc
    except Exception as exc:  # noqa: BLE001 - 读图失败的形态很多，统一按「调用失败」报
        raise ProofreadUnavailable(PROOFREAD_STEP_CALL, exc) from exc
    try:
        return parse_reading(raw)
    except Exception as exc:  # noqa: BLE001 - 模型输出不是约定的 JSON
        raise ProofreadUnavailable(PROOFREAD_STEP_PARSE, exc) from exc


def _vision_model_name() -> str:
    """本次读图用的视觉模型名（#292）；取不到就给空串，界面说「未知」。

    读图模块本身导不进来也是 #290 认的「客户端不可用」之一，那时模型名同样取不到——
    一个展示用的标签不该把校对判成任务故障（结论本身会写「校对未完成：原因」）。
    """
    try:
        from ..tools.reference_auditor import vision_model_name
        return vision_model_name()
    except Exception:  # noqa: BLE001 - 标签取不到不是快照损坏
        return ""


def _abandon_asset_note(name: str) -> str:
    """放弃一件的代价说明（#279 US10）：放弃的是图，**不是那些文字**。

    已定稿的分镜表与段词一个字都不改：它们写的是「这个角色在这一段做什么」，系统
    替用户删改等于悄悄改剧本。代价讲清楚，改不改由用户自己在修订里决定。
    """
    return (
        f"已放弃「{name}」这一件：分镜表与段词里对「{name}」的指称会变成无图指称"
        "（照抄接线时这一格没有参考图可填）。已经定稿的文本不会被自动改写。")


def _frame_canvas_hint(
    brief: Any, frame_paths: Mapping[str, Path],
) -> str:
    """交回的关键帧图逐张核一次尺寸，返回写进待办回执的提示（空串＝无提示）。

    判据与逐帧循环都只有一份：``segment_validation.frame_canvas_hints_for``（#363 复审
    A3 把 CLI 与工作台的同一段形状收进去，降级口径不再分家）；期望画布取
    ``director.aspect_flow.frame_canvas``（与段规划预检、回贴核对、CLI 同一份读法，
    按 ``Brief.canvases`` 的当前关键帧档算），不在这里另算。

    **只提示、不阻断**（#363 spec「尺寸核对」）：用户有时会有意用小尺寸图做快速试跑，
    不符与读不出都不许拦住交帧。所以取画布失败一律降级成「没有提示」，而不是把一次
    决议打成 500——提示是附言，不是闸门。
    """
    from ..director.aspect_flow import frame_canvas
    from ..segment_validation import frame_canvas_hints_for

    if not frame_paths:
        return ""
    try:
        expected: tuple[int, int] | None = frame_canvas(
            getattr(brief, "canvases", None))
    except Exception as exc:  # noqa: BLE001 - 画布读不出时没有可核的期望值
        logger.warning("交回帧图的期望画布取不到，跳过尺寸提示：%s", exc)
        return ""
    return frame_canvas_hints_for(frame_paths, expected)


class JobCancelled(Exception):
    """协作式取消在节点边界生效；``node`` 是停下时刚跑完的节点。"""

    def __init__(self, node: str) -> None:
        super().__init__(f"任务在当前节点结束后取消（{node or '未知'}）")
        self.node = node


class SegmentAssemblyRefused(RuntimeError):
    """拼接没有产出成片（缺段／段表对不上／ffmpeg 失败）。

    ``reason`` 逐字来自 ``assemble_film`` 的返回（**它已点名第几段**）——改写成一句
    「拼接失败」会让用户不知道该补哪一段，所以这里只做搬运，不做归纳。
    """

    code = "segment_assembly_refused"


class DirectorPackFailed(WorkbenchError):
    """导演包装配失败（D8 spec §9.1 / §15）：消息逐字来自打包器，已点名约束与段。

    打包器在**落盘之前**跑完全部装配约束；这里只把 ``ValueError`` 翻成稳定的
    ``pack_build_failed``，不改写它点名的那句话——用户要照着它去改画布/素材/段表。
    """

    status_code = 500
    code = "pack_build_failed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job_dict(job: JobSummary | dict[str, Any]) -> dict[str, Any]:
    return job.model_dump(mode="json") if isinstance(job, JobSummary) else dict(job)


def _job_id_of(job: JobSummary | dict[str, Any]) -> str:
    """摘要或已落盘的字典都认：长片收尾要把**两个**任务写进同一份 jobs 列表。"""
    if isinstance(job, JobSummary):
        return job.job_id
    return str(job.get("job_id", ""))


def _upsert_job(jobs: Any, job: dict[str, Any]) -> list[dict[str, Any]]:
    """按 job_id 覆盖或追加，并只保留最近 ``JOB_HISTORY_LIMIT`` 条。"""
    items = [_job_dict(item) for item in jobs if _job_id_of(item) != job["job_id"]]
    items.append(dict(job))
    return items[-JOB_HISTORY_LIMIT:]


def _find_job(jobs: Any, job_id: str) -> JobSummary | None:
    for item in jobs:
        if item.job_id == job_id:
            return item
    return None


def _invalidate_downstream_shots(
    reports: dict[str, Any], *, from_shot: int,
) -> dict[str, Any]:
    """单段重跑的下游失效半径（#420 / spec #414 base 首帧章）：本段之后
    全部段回待写词状态。

    「待写词状态」的盘面事实是 POST 报告里该段的行结论——``pass`` 表示
    已通过待终审。失效只把半径内段的结论回退到 ``revise``（待重写待裁定），
    **不删已落盘的逐镜词文本**：词文本是用户已看过的产物，静默删掉等于
    让「改词」变成「删词」，且与「不得级联改他段已落盘词文本」的硬要求
    相悖；状态回退后终审卡重新挂起，用户仍能看到旧词并决定重掷或保留。
    本段本身（from_shot）不在半径内——它刚被重写，结论随后由 POST 复算
    给出「revise」本就落在待裁定侧。
    """
    post = reports.get("post") if isinstance(reports, dict) else None
    if not isinstance(post, dict):
        return reports
    rows = post.get("rows")
    if not isinstance(rows, list):
        return reports
    new_rows = []
    for row in rows:
        if not isinstance(row, dict):
            new_rows.append(row)
            continue
        number = int(row.get("number") or 0)
        if number > from_shot:
            row = {**row, "verdict": "revise"}
        new_rows.append(row)
    return {**reports, "post": {**post, "rows": new_rows}}


def _stage_state_without_rewrite_feedback(detail: Any, number: int,
                                          *, key: str = DIRECTOR_REWRITE_FEEDBACK_KEY) -> dict[str, Any]:
    """摘掉某段改词意见后的 stage_state 快照（#397 / 复审 S1；#425 加路线键）。

    成功、失败、取消三条收尾都必须摘：本轮 job 认领的意见留到下一次无关唤醒，会被
    当成新意见再改一轮（原词重掷，与用户意图相反）。只摘本段——受理时一次只写一段
    （``reopen_segment`` 用 ``{str(index): feedback}`` 覆盖整键），但保留其余项的形态
    与成功路径一致，避免将来改成批量排队时两边口径分家。ref 的意见在另一把键上
    （#425）：摘错键会让导演台收尾把 ref 意见误摘、ref 意见永远改不完。
    """
    stage_state = dict(detail.stage_state_snapshot())
    pending = dict(stage_state.get(key) or {})
    pending.pop(str(number), None)
    if pending:
        stage_state[key] = pending
    else:
        stage_state.pop(key, None)
    return stage_state


def _pid_alive(pid: int) -> bool:
    """进程是否还活着。Windows 上不能用 ``os.kill(pid, 0)``——那会真的终止进程。"""
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - 平台分支
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


@dataclass(frozen=True)
class _DirectorWriteContext:
    """一次导演台阶段 2 里「规划 → 写段」之间要传的全部入参。

    为什么不用 ``JobRunner`` 的实例属性：runner 是**进程级单实例**、不同会话的 job
    并行跑，实例属性会把 A 会话的全片尾帧描述/定义块串给 B 会话的写段请求，续跑分支
    还会继承上一个会话的残留值。上下文只活在一次执行里，显式传参。
    """

    shot_table: str = ""
    # #451：阶段 1 终审定稿的逐镜词（镜号 → 正文）。此前阶段 2 上下文完全没带它，
    # 终审卡里改写的逐镜词到不了写段请求/导演包（诊断票实测）。与 shot_table 同
    # 一份显式传参，当轮规划、续跑重建与改词路径都按本会话盘上事实填。
    per_shot_prompts: Mapping[int, str] = field(default_factory=dict)
    # 全片英文定义块；其它模式为 None。
    sections: Any = None
    registry: tuple[tuple[int, str], ...] = ()
    # #448：原号 → 资产类别（character/scene/prop），规划预算、写段预算与改词共用
    # ``material_rules``（人物 > 场景 > 道具、超限先舍道具）。缺类别（旧会话）不进表，
    # 规则保守不自动舍；必须在规划/写段/改词同一份上下文里传递，续跑按本会话重算。
    kinds: Mapping[int, str] = field(default_factory=dict)
    # 全片尾帧（fl2v）与它的读图描述：与段表清单同一份判据，写段请求要带。
    film_end: bool = False
    film_end_description: str = ""
    # 开场首帧图（i2v／fl2v）与它的读图描述（#324）：与 ``film_end`` 并排、同样显式
    # 传参。``start_frame`` 是**盘上真有这张图**，描述是它被读懂成了什么——两者
    # 不同源时写段请求会指向空气。该不该注入由请求 provider 按给图契约判，这里只管
    # 把事实传到；绝不能挪到 runner 实例属性上（理由见类 docstring，#298 同一场事故）。
    start_frame: bool = False
    start_frame_description: str = ""
    # 只有**本轮真的做了规划**才有预算；续跑读到 plan.json 时预算文件是规划期的
    # 产物，不补写、也不从任何残留值补。
    budget: Any = None
    # 写段请求的两个上下文块（#298 的接缝）：调用方渲染好的整块文本；画面决策块
    # （#299）还可以是**按段**渲染的工厂——块首「本段只取 Shot N」的镜头号按段变化，
    # 一份整块文本写不对两段。修订块（#300）是**单份**字符串（``render_revision_context``
    # 的整块输出，只含待落地的修订，修订不分段）。两个构造点都必须显式填（当轮规划、
    # 续跑重建），续跑按本会话盘上事实现算，不读任何实例级残留。
    revision_context: str = ""
    # 别名取 ``director/prompts.VisualDecisionSource``（只用于注解，TYPE_CHECKING 导入）：
    # 「字符串或按段工厂」这套口径只有那一处真源，重写一遍 ``str | Callable[...]``
    # 就会退化成各写一份、迟早在一边放宽成 Any。
    visual_decision: VisualDecisionSource = ""


def _still_failure_reason(facts: DirectorStillFacts) -> str:
    """读图失败时给用户看的病因：点名哪张图，正常路径上原样带回视觉模型的报错。

    规划与续写两处失败分支原先各写一次 ``facts.failure_reason or …``：两处一旦
    漂开，同一场失败在两个 job 里会说成两种原因。``failed_image`` 只是兜底——
    正常路径必有病因原文（``prepare_director_still_facts`` 从异常里取）。
    """
    return facts.failure_reason or f"{facts.failed_image}读图失败"


def _director_segment_rows(
    session_id: str, plan: Any, directory: Path,
    existing: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """导演台段表 → 快照行（D8 §6.1）：帧字段直接来自 ``DirectorSegment``。

    ``start_s`` / ``end_s`` 仍是**向下截断**的整秒（既有类型契约不变），真正的执行
    契约是帧；两个数都给，读的人不必自己除 24。``guided`` / ``give_images`` **只认
    规划产物**（``DirectorSegment`` 由类型派生），模型回复里另带的同类字段在
    ``parse_director_plan`` 那层就已被忽略。

    既有行里的运行态（状态、段词产物、已交视频、语义提示）原样保留：重建快照不能
    把「这一段已经通过了」抹掉——判据是磁盘上的段表 + 快照里的进度两份事实。
    """
    from ..director.frames import FPS
    from ..director.prompts import load_segment_assets, segment_path

    prior = {
        int(row.get("index") or 0): row
        for row in existing or ()
        if isinstance(row, Mapping)
    }
    try:
        assets_by_segment = load_segment_assets(directory)
    except (OSError, ValueError):
        # 段内素材表坏了不该让整张段表看不见：段词与帧字段仍可展示，打包期会自己
        # 报出坏表（那里才是它的消费者）。这里只降级为空子集。
        assets_by_segment = {}
    rows: list[dict[str, Any]] = []
    for segment in plan.segments:
        previous = prior.get(segment.index, {})
        prompt_file = segment_path(directory, segment.index)
        rows.append({
            "index": segment.index,
            "start_s": int(segment.start_frame / FPS),
            "end_s": int(segment.end_frame / FPS),
            "shots_in_segment": [],
            "summary": segment.summary,
            "end_hook": segment.end_hook,
            "status": str(previous.get("status") or SEGMENT_STATUS_PENDING),
            "prompt_artifact_id": str(
                previous.get("prompt_artifact_id")
                or (f"{session_id}/{director_segment_prompt_name(segment.index)}"
                    if prompt_file.is_file() else "")),
            "video_asset_id": str(previous.get("video_asset_id") or ""),
            # 旧快照的被拒记录读成 semantic_warning（#270）：与 ``SegmentOut`` 同一份映射。
            "semantic_warning": semantic_warning_of(previous),
            "assets": [
                {
                    "number": int(entry.get("new", 0)),
                    "name": str(entry.get("name") or ""),
                    "original_number": int(entry.get("original", 0)),
                }
                for entry in assets_by_segment.get(segment.index, ())
            ],
            "start_frame": segment.start_frame,
            "end_frame": segment.end_frame,
            "declared_frames": segment.declared_frames,
            "export_frames": segment.export_frames,
            "segment_type": segment.type,
            "guided": bool(segment.guided),
            "give_images": list(segment.give_images),
        })
    return rows



class JobRunner:
    """一个进程一份；按 ``session_id`` 串行化命令，按 ``job_id`` 管取消标记。"""

    def __init__(self, store: WorkbenchSessionStore, config: Any = None, *,
                 fake_pipeline: bool = False) -> None:
        self.store = store
        self._config = config
        # 桩管线开关（D4 spec §11）：只由 ``create_app`` 从环境变量读出后传进来，
        # 没有任何请求能改它。为真时阶段 1/2 与修订都走 ``fake_pipeline`` 的固定产出，
        # 真实路径一行不碰。
        self.fake_pipeline = fake_pipeline
        self._locks: dict[str, asyncio.Lock] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._started_at: dict[str, str] = {}
        # 本次跑真正会执行的节点序列（#416）：由执行点用**它正在驱动的那个序列变量**
        # 登记（阶段 1 是选链后的 chain、重跑是切出来的 steps），发射时现推节点序号与
        # 应跑总数。不在这里另建节点序表——链常量一改，那份表就会静默说错数。
        self._run_plans: dict[str, tuple[str, ...]] = {}
        # 每个任务当前「已报开始、还没报完成」的节点：失败收尾靠它把失败钉在正确节点上
        # （``job.failed`` 事件本身不带节点名）。
        self._active_nodes: dict[str, str] = {}
        # 「从此节点重试」点名的落点（#417）：按 job_id 登记，随任务清理回收。
        # 只在内存里活这一轮——进程重启后重试落点无意义（会话已收成 interrupted，
        # 普通 advance 按断点事实续跑即可），把它落盘只会多一份可能过期的真相。
        self._retry_from: dict[str, str] = {}

    @property
    def config(self) -> Any:
        if self._config is None:
            # 延迟导入：API 启动不该为整份项目配置与管线付导入成本（同 app.py 的手法）。
            from ..config import config as project_config

            self._config = project_config
        return self._config

    # ------------------------------------------------------------------
    # 命令入口
    # ------------------------------------------------------------------

    async def advance(
        self, session_id: str, *, idempotency_key: str | None = None,
        retry_from: str | None = None,
    ) -> tuple[JobSummary, bool]:
        """起一次推进；返回 ``(job, 是否幂等重放)``。

        命令串行化由每会话一把 ``asyncio.Lock`` 保证（两个并发 advance 只放一个进
        临界区），「闸门判定 + 写成 running」再放进存储层的线程锁内，与执行器的
        取消/收尾写互斥——两道锁管的是两类并发，缺一都会丢更新或双跑。

        ``retry_from``（#417）：非空时本次推进从该节点截断续跑（已完成不重跑），
        落点合法性按**所选链**判、与执行器同一份判定（``_MAIN_STREAM_STAGE1_CHAIN``），
        链外大声拒绝（409 ``retry_node_not_in_chain``）——静默降级回普通续跑会
        悄悄改掉用户点名的落点。落点只对阶段 1 有效：非阶段 1 起点的会话拒绝
        不是本票范围，执行器仍会拒绝并落成任务失败（见 ``_execute_stage1``）。
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            retry_node = str(retry_from or "").strip()
            fingerprint = (
                _retry_fingerprint(retry_node) if retry_node else _JOB_FINGERPRINT)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key, fingerprint=fingerprint)
                if cached is not None:
                    return JobSummary.model_validate(cached), True

            # 落点合法性在写 running **之前**判（#417）：非法落点不产生任务、不改
            # 会话状态，用户只是选错了一格，前端据稳定错误码改选即可，不必等
            # 后台执行器炸一次。与执行器里 #418 的断点拒绝共用选链判据这一处。
            if retry_node:
                await asyncio.to_thread(
                    self._ensure_retry_node_in_chain, session_id, retry_node)

            # 闸门与「写成 running」必须在**存储层的会话锁内**一起完成：执行器的
            # 取消/收尾写在别的线程，先读后写会把刚落的终态覆盖回 running。
            job = JobSummary(
                job_id=uuid.uuid4().hex, kind="advance", status="running",
                started_at=_now())

            def _start(current: Any) -> dict[str, Any]:
                self.store.ensure_can_advance(current)
                # 导演台 i2v/fl2v 的开场首帧是规划前置（D8 §7.3）：起跑闸门放在写
                # running 之前，缺图时会话仍停在原状态、可续。
                self._ensure_director_start_image(session_id)
                return {
                    "status": "running",
                    "jobs": _upsert_job(current.jobs, _job_dict(job)),
                }

            await asyncio.to_thread(
                self.store.mutate, session_id, _start,
                events=[EventDraft("job.started", {"kind": job.kind},
                                   job_id=job.job_id)])
            # 落点登记在写 running 之后、起任务之前（#417）：任务一启动执行器
            # 就可能读它，登记晚了会漏掉截断。普通 advance 不写这张表。
            if retry_node:
                self._retry_from[job.job_id] = retry_node
            await self._launch(session_id, job)
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key,
                    fingerprint=fingerprint, response=_job_dict(job))
            return job, False

    def _ensure_retry_node_in_chain(self, session_id: str, node: str) -> None:
        """「从此节点重试」的落点合法性（#417）：阶段 1 链上且当前步进仍是阶段 1。

        两道判据缺一不可，任一不成立都在**起任务之前**点名拒绝（409
        ``retry_node_not_in_chain``），不产生任务：

        - 落点必须在会话所选阶段 1 链上（非阶段 1 节点如分段/素材/导演台节点
          一样在此被拒——它们没有截断续跑语义，前端也不渲染重试按钮）；
        - 当前步进（``_resume_step`` 的盘面事实）必须是阶段 1。已过阶段 1 的
          会话点名阶段 1 节点重试，执行器会走阶段 2/素材/分段等默认步进，
          落点被静默忽略——用户以为从指定节点重试，实际跑的是另一条步进；
          这条静默路径比直接拒绝更坏（余额与时间一起烧错地方）。

        判据只有 ``_MAIN_STREAM_STAGE1_CHAIN`` 与 ``_resume_step`` 两处既有真源——
        在这里另抄一份链名单或步进判据，链一变就会静默说错。读会话走正常
        加载口，会话不存在时由存储层抛 404，与普通 advance 同一条路。
        """
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN

        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        if node not in chain:
            raise RetryNodeNotInChain(
                f"节点 {node!r} 不在本次所选链上"
                f"（所选链：{' → '.join(chain)}）：从此节点重试不成立，"
                "请改选链上节点再试。")
        step = self._resume_step(session_id)
        if step != step_machine.STEP_STAGE1:
            raise RetryNodeNotInChain(
                f"会话当前步进是「{step}」、不在阶段 1：点名节点 {node!r} 的"
                "截断重试不适用，请用普通推进从当前步进续跑。")

    async def reopen_segment(
        self, session_id: str, index: int, *, feedback: str = "",
        idempotency_key: str | None = None,
    ) -> tuple[ActionItemOut | JobSummary | None, bool]:
        """把一条**已通过**的段打回，重建下一步（#258 ref / #265 导演台）。

        spec §5.5 要求 ref 的已通过段能「换一段」，§12 又写「不新增端点」——用户
        2026-11-13 裁定：**新增段级端点**。两条新路线的语义**不同构**：

        - ``ref``：只换本段视频——段词与段内参考素材子集原样不动，重交后重过双闸门；
        - ``director``：**级联**——第 N..末段的通过行作废、插件段缓存与旧末帧派生件
          一并删掉（``director.cascade.cascade_rerun``，与 CLI 同一份实现），段状态
          回到 ``pending``。按需词（``tailframe-NN.md`` 等）由随后起的段 job 按盘
          重生成——这里同步写模型词会让一次点击阻塞几分钟。

        base 两条边都不开：中间段换掉会断掉第 N+1 段的帧锚（ADR 0023）。

        **带意见改词是同一端点的第二条走法（#397 导演台；#425 ref）**，顺序是契约
        （与 CLI「按 e 改词」同源，``ui.wizard._rewrite_director_segment_round``）：
        改词 LLM → 新词写回段文件 → 强制重打导演包并刷新产物登记 → 打包成功后才记
        ``rewrite`` 账（``feedback``＝意见原文）→ 然后才作废通过行并删本段旧缓存 →
        段回 ``pending`` 并重挂简报。任一步失败整轮不成立：段文件回滚、账不落、段保持
        ``passed``、缓存不动、失败原因在 job 详情里可见可重提（AC 见 #394）。

        与空意见的关键差别是**作废时机**：空意见点下即删（现行级联，一字不变）；带
        意见要等改词与打包都成功才作废——代价是改词几分钟内段仍显示已通过，收益是
        失败零损失。

        ref 两档在同一端点上分清（#425）：空意见＝「换一段」只换视频（段词与子集
        不动、只清视频引用，点下即挂待办）；非空意见＝带意见改词，只换画面正文
        （``detailed_description``），定义块、摘要、两条音轨与锁死声明逐字保留并
        强制断言（``ref_segments.assert_ref_rewrite_preserved``，动了即拒并点名哪
        一块），成功后才只废本段（段词与子集不动、只清视频引用挂新待办，不级联）。
        两档触发面与失败文案可区分：空意见失败走 409 文案「换一段只换视频」，
        带意见失败落在改词 job 的 ``detail`` 里点名保留面节名。

        返回值：ref 空意见立刻挂出的 ``segment_video`` 待办；ref 带意见返回改词
        job 摘要；导演台空意见没有立刻可返回的待办（下一步是先产按需词），返回
        ``None``；导演台带意见返回改词 job 摘要。
        """
        feedback = str(feedback or "").strip()
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            payload = _reopen_fingerprint(index, feedback)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key, fingerprint=payload)
                if cached is not None:
                    # 空对象是导演台空意见的「无待办」重放结果；ref 记的是一份完整
                    # 待办（带 ``item_id``）；带意见记的是 job 摘要（带 ``job_id``）。
                    # 三种形态靠键分发，与首次返回逐字一致——分发规则只住这一处，
                    # 重放与首发不会各说各话。
                    if not cached:
                        return None, True
                    if "job_id" in cached:
                        return JobSummary.model_validate(cached), True
                    return ActionItemOut.model_validate(cached), True

            # 路线是会话属性、不会中途改：读一次用来决定「这次换段起不起任务」。
            # 权威判定仍在下面的 ``_apply`` 里（会话锁内），这里只选事件与返回形态。
            before = await asyncio.to_thread(self.store.get_session, session_id)
            director = is_director_mode(before.brief.mode)
            ref = is_ref_mode(before.brief.mode)

            item = ActionItemOut(
                item_id=uuid.uuid4().hex,
                kind=step_machine.ACTION_SEGMENT_VIDEO,
                status="pending", created_at=_now(), segment_index=index)
            # 带意见起改词 job、此刻不起段 job——段 job 要等改词成功、作废落盘之后
            # 才按盘重挂简报（#397）。ref 带意见同形态起 ref 改词 job（#425）：
            # kind 单列，前端任务列表能分清「在动词」还是「只等视频」。
            rewrite_job = (
                JobSummary(job_id=uuid.uuid4().hex, kind=JOB_KIND_DIRECTOR_REWRITE,
                           status="running", started_at=_now())
                if director and feedback else
                JobSummary(job_id=uuid.uuid4().hex, kind=JOB_KIND_REF_REWRITE,
                           status="running", started_at=_now())
                if ref and feedback else None)
            job = (
                JobSummary(job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
                           status="running", started_at=_now())
                if director and not feedback else None)

            def _apply(detail: Any) -> dict[str, Any]:
                mode = detail.brief.mode
                # 路线先判：base 会话压根不该有这个动作，回「段不存在」会把人带偏。
                if not (mode and (is_ref_mode(mode) or is_director_mode(mode))):
                    raise SegmentResubmitUnsupported(
                        "base 会话不能换段：中间段换掉会断掉下一段的帧锚（ADR 0023）。")
                if detail.status == step_machine.STATUS_RUNNING:
                    raise SessionBusy("会话有任务在跑，等它停下再换段。")
                rows = [row.model_dump() for row in detail.segments]
                target = next(
                    (row for row in rows if int(row["index"]) == int(index)), None)
                if target is None:
                    raise SegmentNotFound(f"会话里没有第 {index} 段。")
                if target["status"] != SEGMENT_STATUS_PASSED:
                    raise SegmentNotPassed(
                        f"第 {index} 段当前是 {target['status']}，只有已通过的段能换一段。")

                if is_ref_mode(mode):
                    if feedback:
                        # 带意见（#425）：此刻什么都不毁——段保持 passed、段词与子集
                        # 原样，只把意见落进 ref 交接键并起改词 job。只废本段排在改词
                        # 成功之后（``_finish_ref_rewrite``），失败时整轮不成立、段词
                        # 不动。意见先落盘再起 job 的理由与导演台同一条（崩溃不静默
                        # 降级成空意见换视频）。
                        assert rewrite_job is not None
                        session = load_session(self.store.session_directory(session_id))
                        if session is None:
                            raise RuntimeError(f"会话文件读不到：{session_id}")
                        stage_state = dict(session.stage_state)
                        stage_state[REF_REWRITE_FEEDBACK_KEY] = {
                            str(int(index)): feedback}
                        return {
                            "status": step_machine.STATUS_RUNNING,
                            "stage_state": stage_state,
                            "jobs": _upsert_job(
                                detail.jobs, _job_dict(rewrite_job)),
                        }
                    # 换段只换视频：段词与段内子集不动，所以只清素材引用与语义提示。
                    # 与带意见改词分档在失败文案上可区分（#425）：这一档点下即挂待办，
                    # 没有模型调用、没有保留面可动，失败只可能来自并发/段态。
                    target["status"] = SEGMENT_STATUS_WAITING_VIDEO
                    target["video_asset_id"] = ""
                    target["semantic_warning"] = ""
                    # 每段恰好一个待办：同类未决旧项先收掉再挂新的（与段收尾同一条纪律）。
                    items = [
                        existing.model_dump(mode="json")
                        for existing in detail.action_items
                        if not (existing.kind == step_machine.ACTION_SEGMENT_VIDEO
                                and existing.status == "pending")]
                    items.append(item.model_dump(mode="json"))
                    return {
                        "status": step_machine.STATUS_AWAITING_HUMAN,
                        "segments": rows,
                        "action_items": items,
                    }

                if feedback:
                    # 带意见（#397）：此刻什么都不毁——段保持 passed、通过行与缓存
                    # 原样，只把意见落进交接键并起改词 job。作废与删缓存排在改词
                    # 成功之后（``_finish_director_rewrite``），失败时整轮不成立。
                    # 意见先落盘再起 job：崩溃在两者之间时续跑仍知道用户原话，
                    # 不会静默降级成空意见换一段（原词重掏，与意图相反）。
                    assert rewrite_job is not None
                    session = load_session(self.store.session_directory(session_id))
                    if session is None:
                        raise RuntimeError(f"会话文件读不到：{session_id}")
                    stage_state = dict(session.stage_state)
                    stage_state[DIRECTOR_REWRITE_FEEDBACK_KEY] = {
                        str(int(index)): feedback}
                    return {
                        "status": step_machine.STATUS_RUNNING,
                        "stage_state": stage_state,
                        "jobs": _upsert_job(
                            detail.jobs, _job_dict(rewrite_job)),
                    }

                assert job is not None
                # 破坏性部分：作废账行 + 删缓存 + 删旧末帧派生件，与 CLI 同源。
                # 快照跟着 ``invalidated`` 走：i2v 只回滚本段（#384），fl2v/r2v 仍是
                # 第 N..末段。
                cascade_result = self._cascade_director_segments(
                    self.store.session_directory(session_id), detail.brief,
                    index, len(rows))
                # 快照要回滚的是**波及区间**，不是 ``invalidated``（那只是「账上真有
                # 通过行」的子集：第 N+1 段可能还在等视频／从没通过，账上没有它的行，
                # 但它同样是旧锚点算出来的，必须回到 pending）。区间问 ``cascade``
                # 的同一个纯函数，两个口径不会分家。
                from ..director import cascade

                affected = set(cascade.affected_segments(
                    index, len(rows),
                    follow_downstream=cascade_result.follow_downstream))
                for row in rows:
                    if int(row["index"]) not in affected:
                        continue
                    row["status"] = SEGMENT_STATUS_PENDING
                    row["video_asset_id"] = ""
                    row["semantic_warning"] = ""
                # 受影响段的待办是**旧锚点**算出来的：清掉，让段 job 从第 N 段
                # 重新判「缺哪份按需词 / 该挂哪种待办」。留着会让界面同时挂着两段的表单。
                # 交付待办（#266）一并收掉：它建立在「全部段通过」之上，段被打回后那个
                # 前提不成立了——留着的后果是重跑完最后一段又挂一个，界面出现两个交付入口。
                def _cascades(existing: Any) -> bool:
                    # 级联口径的区间下界（fl2v/r2v 的第 N..末段）。
                    return (existing.segment_index is not None
                            and int(existing.segment_index) >= int(index))

                def _drop(existing: Any) -> bool:
                    if existing.status != "pending":
                        return False
                    if existing.kind == step_machine.ACTION_DIRECTOR_DELIVERY:
                        return True
                    # 区间再与 ``affected`` 取交：i2v 只有本段（#384 不追随下游），
                    # fl2v/r2v 两者等价（affected 就是 >= index 的那一段）。
                    return (_cascades(existing)
                            and int(existing.segment_index) in affected)

                items = [
                    existing.model_dump(mode="json")
                    for existing in detail.action_items
                    if not _drop(existing)]
                return {
                    "status": step_machine.STATUS_RUNNING,
                    "segments": rows,
                    "action_items": items,
                    "jobs": _upsert_job(detail.jobs, _job_dict(job)),
                }

            events = (
                [EventDraft("job.started", {"kind": rewrite_job.kind},
                            job_id=rewrite_job.job_id)]
                if rewrite_job is not None else
                [EventDraft("job.started", {"kind": job.kind}, job_id=job.job_id)]
                if job is not None else
                [EventDraft(
                    "action_item.created",
                    {"item_id": item.item_id, "kind": item.kind,
                     "segment_index": index}, job_id=None)])
            await asyncio.to_thread(
                self.store.mutate, session_id, _apply, events=events)
            if rewrite_job is not None:
                # 改词 job 有自己的执行入口（同 ``director_firstframe`` 的先例，
                # #386）：不挤进 ``_run`` 的按盘阶段判据——那条判据回答「续跑到
                # 哪一档」，不回答「这条任务要对哪一段改词」。kind 在受理时已定，
                # 按 kind 分派到对应路线的执行体（#425：ref 与导演台两条改词路）。
                self._started_at[rewrite_job.job_id] = rewrite_job.started_at
                await asyncio.to_thread(
                    self._write_active_job, session_id, rewrite_job.job_id, "")
                event = threading.Event()
                self._cancel_events[rewrite_job.job_id] = event
                runner = (
                    self._run_ref_rewrite
                    if rewrite_job.kind == JOB_KIND_REF_REWRITE
                    else self._run_director_rewrite)
                self._tasks[rewrite_job.job_id] = asyncio.create_task(
                    runner(session_id, rewrite_job.job_id, event, int(index)))
            elif job is not None:
                # 段 job 走 #264 现成的按盘判据：首帧词→段首图待办→尾帧词→视频待办。
                await self._launch(session_id, job)
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key, fingerprint=payload,
                    # 三种首次返回各记一份可重放的响应：ref 记待办、导演台空意见
                    # 记空对象（重发仍返回 null）、带意见记改词 job 摘要。
                    response=(
                        _job_dict(rewrite_job) if rewrite_job is not None
                        else item.model_dump(mode="json") if job is None else {}))
            if rewrite_job is not None:
                return rewrite_job, False
            return (None if job is not None else item), False

    async def reopen_asset(
        self, session_id: str, asset_id: str, *, idempotency_key: str | None = None
    ) -> tuple[ActionItemOut, bool]:
        """把一件**已定稿**的参考素材退回未定稿，重新交图、重新校对（#282）。

        #279 只说「换一张图限定在循环内（同一件重开、该行退回未定稿）」，没给触发
        形状；这里与段级「换一段」同构，开一条同样形状的端点。

        三道时间/路线判据：只对 ref（导演台 r2v 的循环内换图走的是 #434 的素材替换
        端点，不走这里的打回重交）、只在素材循环没走完时、只对已经定稿的行。留下
        ``round``：它不是「第几轮交图」，是「这份词被打回改过几版」，重开不改写正文
        （``_execute_asset_write`` 见 round > 0 只重开卡片）。

        退回 ``pending`` 而不是 ``registered``：这一行此刻没有可信的图，用户重新交的
        那张要走完整的读图校对。
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            payload = _reopen_asset_fingerprint(asset_id)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key, fingerprint=payload)
                if cached is not None:
                    return ActionItemOut.model_validate(cached), True

            # 件号先只读预判一次，供待办与事件用；权威判定在下面的会话锁内。
            # 两处不会分叉：``brief.refs`` 就是台账的回显（``_brief_out`` 现造），而
            # 编号只在 ``created`` 期删除时重排——本端点要求已起跑，同一会话的换图
            # 又被上面那把 ``asyncio.Lock`` 串行化，所以锁内查到的 ``number`` 与这里
            # 读到的是同一行（事件载荷因此不必事后再改一次）。
            before = await asyncio.to_thread(self.store.get_session, session_id)
            preview = next(
                (int(ref.number) for ref in before.brief.refs
                 if ref.kind == KIND_PICTURE and ref.asset_id == asset_id), None)
            item = ActionItemOut(
                item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_IMAGE,
                status="pending", created_at=_now(), asset_index=preview)
            holder: dict[str, Any] = {}

            def _apply(detail: Any) -> dict[str, Any]:
                if not is_ref_mode(detail.brief.mode):
                    raise AssetReopenUnsupported(
                        "只有 ref 会话的素材循环能换图：导演台 r2v 的参考图连同"
                        "资产图词一起已经定下了这一件。")
                if detail.status == step_machine.STATUS_RUNNING:
                    raise SessionBusy("会话有任务在跑，等它停下再换图。")
                ledger = detail.asset_ledger_snapshot()
                target = next(
                    (entry for entry in ledger
                     if (str(entry.get("kind")) == KIND_PICTURE
                         and str(entry.get("asset_id")) == asset_id)), None)
                if target is None:
                    raise AssetNotFound(f"素材不存在：{asset_id}")
                number = int(target["number"])
                if str(target.get("status")) == ASSET_LEDGER_STATUS_ABANDONED:
                    raise AssetNotReopenable(
                        f"第 {number} 件已经放弃：放弃件没有图可换，"
                        "要么在修订里改词重跑，要么让它保持无图。")
                if str(target.get("status")) != ASSET_LEDGER_STATUS_PASSED:
                    raise AssetNotReopenable(
                        f"第 {number} 件还没定稿：它本来就在素材循环里，"
                        "直接交新图即可。")
                # 循环结束之后不开这个口（#279）：注入卡与段内子集都在下游用掉了
                # 那份快照，改台账会让它们与这份台账对不上——那是另一个粗动作。
                if _asset_step_of(ledger)[0] == ASSET_STEP_DONE:
                    raise AssetReopenUnsupported(
                        "素材循环已经结束：换图会让注入卡与段内子集和这份台账对不上，"
                        "那属于循环之外的动作。")
                target["status"] = ASSET_LEDGER_STATUS_PENDING
                target["asset_id"] = ""
                target["sha256"] = ""
                target.pop(ASSET_PROOFREAD_KEY, None)
                reopened = item.model_copy(update={"asset_index": number})
                holder["item"] = reopened
                # 每件同时最多一个未决待办：先把别的件的卡片收掉，再按重开的件号挂新的
                # （与「收旧挂新」同一条纪律）。``_asset_step_of`` 会因连续通过编号退回
                # 而自动指到这一件，所以不需要另记「在等哪一件」。
                items = [
                    existing.model_dump(mode="json")
                    for existing in detail.action_items
                    if not (existing.kind == step_machine.ACTION_ASSET_IMAGE
                            and existing.status == "pending")]
                items.append(reopened.model_dump(mode="json"))
                return {
                    "status": step_machine.STATUS_AWAITING_HUMAN,
                    "asset_ledger": ledger,
                    "action_items": items,
                }

            created_payload: dict[str, Any] = {
                "item_id": item.item_id, "kind": item.kind}
            if preview is not None:
                created_payload["asset_index"] = preview
            await asyncio.to_thread(
                self.store.mutate, session_id, _apply,
                events=[EventDraft("action_item.created", created_payload,
                                   job_id=None)])
            reopened_item = holder["item"]
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key, fingerprint=payload,
                    response=reopened_item.model_dump(mode="json"))
            return reopened_item, False

    async def replace_director_asset(
        self, session_id: str, asset_id: str, *,
        new_asset_id: str, idempotency_key: str | None = None,
    ) -> tuple[JobSummary, bool]:
        """把一件已定稿的 r2v 参考素材换成新正本，只废引用它的段（#434）。

        新正本先走普通素材上传（不带语义名），这里只收它的 ``asset_id``
        （``<会话标识>/<16 位内容哈希>``）：完整 ``sha256`` 不由客户端带，由
        服务端按盘上正本算——台账行记的哈希与文件哈希同一口径（``store_asset``
        落盘时算的完整摘要），两处各算一份迟早分家。

        这是循环**之外**的粗动作，与循环内的「换一张图」（``reopen_asset``，
        #282）分码、分入口：替换要改台账正本、作废引用段并强制重打导演包，
        混进一个端点会让前端分不清「改词／重交」与「换了正本」。触发面与作废面
        在这里分开写：触发面＝换台账正本（存储层 ``replace_asset`` 同号改一行）；
        作废面＝按子集表反查出的引用集（``cascade.referencing_segments``），
        没有引用段时台账照样换、只废零段（新正本对还没规划／还没写段的会话
        依然生效），但**此刻还没写完段词**的会话替换会让已写段的包与词分家，
        所以引用集里只要有还没写段词的段仍然换——它们补写时自然吃新正本；
        真的写词缺失（段词还没生成）不挡替换，只点名在失败文案与 job 详情里。

        准入判据（按序，失败文案全部点名这件素材与判定依据）：

        1. 只对导演台 r2v（``route_uses_asset_ledger`` 且导演台且 ``r2v``），
           其余路线回 ``asset_replace_unsupported``——与 ``asset_locked`` 分开，
           因为「这条路线压根没有素材替换」与「现在锁着」是两种出路；
        2. 会话已起跑且素材循环已走完（``_asset_step_of`` 不是 ``done`` 时
           指路去素材卡换图：循环内换图走 ``reopen_asset``，包与段词还没落盘，
           替换只会把后来的写段喂错正本）；
        3. 目标行存在、是 Picture 且已定稿（``passed``）。r2v 的派生行初始是
           ``pending``，素材循环交图校对走完后被 ``_settle_asset`` 置 ``passed``；
           未定稿回 ``asset_replace_unsupported`` 并点名当前状态；
        4. 同内容不是替换：新件哈希与现行 ``sha256`` 相同回 422 并点名语义名，
           因为「换了个一模一样的图」只会触发无谓的废段与重打。

        会话忙（有任务在跑）回 ``session_busy``：替换改台账正本并删段文件，
        与正在写的段词同写一个目录，并发下去会互相覆盖。

        落盘顺序是契约（照改词 #397 的「越界预判先行」）：① 缓存根只读预判
        （越界即 400 ``cache_out_of_root``，此刻一个字节都没动）→ ② 锁内反查
        引用集并判完准入 → ③ 同步落台账新正本＋删引用段段文件（段文件删了
        阶段 2 的 ``_write_director_project`` 只补缺，重算子集自然走写段路径，
        不在这里预做 #433 的改词重裁面）→ ④ 起专用 job 执行补写＋强制重打。
        同步段删段文件而不是等 job：段文件还在时用户看到的段词与包都对不上
        新正本，先删了至少「缺段」是明明白白的缺，不会拿旧词包冒充新图。
        幂等摘要含目标素材与新件哈希：同键重发回放第一次的 job 摘要，
        不重复废段（段文件删第二次是无事，但台账换第二次会把新正本又换成
        同一份，仍然只废同一批段——真正的重复代价是重打一遍包）。
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            # 台账与路线判据走盘面真值（``load_session`` 的 ``Brief``），与执行体
            # 同一取数口；``get_session`` 的展示面 brief 是 ``BriefOut``，喂给
            # ``route_uses_asset_ledger`` 会类型不合且判据读的是展示快照。
            directory = self.store.session_directory(session_id)
            loaded = load_session(directory)
            if loaded is None:
                raise RuntimeError(f"会话文件读不到：{session_id}")
            brief = loaded.brief
            capability = route_capabilities(brief)
            if not (capability.post_stage1_flow == DIRECTOR_STAGE2_FLOW
                    and capability.uses_asset_ledger):
                raise AssetReplaceUnsupported(
                    "素材替换只对导演台 r2v 开放：只有多参路线的参考素材"
                    "是通过段内子集挂进段词与导演包的。ref 的换图在素材"
                    "循环里用「换一张图」完成（循环结束之后请重新建会话）。")
            if loaded.status == step_machine.STATUS_RUNNING:
                raise SessionBusy("会话有任务在跑，等它停下再换素材。")
            ledger = [
                dict(row) for row in loaded.asset_ledger
                if str(row.get("kind")) == KIND_PICTURE]
            target = next(
                (entry for entry in ledger
                 if str(entry.get("asset_id")) == asset_id), None)
            if target is None:
                raise AssetNotFound(f"素材不存在：{asset_id}")
            number = int(target["number"])
            name = str(target.get("name") or "")
            if str(target.get("status")) != ASSET_LEDGER_STATUS_PASSED:
                raise AssetReplaceUnsupported(
                    f"「{name}」（第 {number} 件，编号 <Picture {number}>）"
                    f"当前是 {target.get('status')}，还没定稿：它本来就在"
                    "素材循环里，直接交新图即可，不用替换。")
            if _asset_step_of(
                    [dict(row) for row in loaded.asset_ledger]
            )[0] != ASSET_STEP_DONE:
                raise AssetReplaceUnsupported(
                    f"「{name}」（第 {number} 件）所在的素材循环还没走完："
                    "替换会让还没写出的段词吃错正本——循环内的换图请用"
                    "「换一张图」，等画完包再回来替换。")
            # 新正本归属与类型走存储层 ``resolve_image_asset`` 同一口（恰好在
            # 本会话、是图片）：归属错／不存在／非图片各自点名，不在这里另写
            # 一份判定。完整 sha256 由盘上文件算（与台账行同一口径）。
            new_path = await asyncio.to_thread(
                self.store.resolve_image_asset, session_id, new_asset_id)
            new_sha256 = hashlib.sha256(new_path.read_bytes()).hexdigest()
            if new_sha256 == str(target.get("sha256") or ""):
                from ..workbench_store import AssetImageInvalid

                raise AssetImageInvalid(
                    f"新正本与「{name}」现行正本是同一份内容"
                    f"（sha256 前 16 位 {new_sha256[:16]}）：没有可替换的"
                    "变化，引用段不会被废。")
            payload = _replace_asset_fingerprint(asset_id, new_sha256)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key,
                    fingerprint=payload)
                if cached is not None:
                    return JobSummary.model_validate(cached), True

            directory = self.store.session_directory(session_id)
            # ① 越界先行：缓存根目录级判据（#394 复审 B2 同一口径）。放在
            # 台账落盘与删段文件之前——越界此刻抛错，一个字节都没动。
            self._director_cache_directory(brief)
            from ..director import cascade
            from ..director.prompts import load_segment_assets, segment_path

            subsets = load_segment_assets(directory)
            referencing = set(cascade.referencing_segments(
                subsets, original=number))
            # 反查集只收段表内的段：子集表里若有段表外的段号（坏了的盘面），
            # 级联会抛 ValueError 点名；这里先交集，保「引用集 == 作废集」
            # 的等式只在合法段域里成立，坏盘面由执行体失败通道点名。
            plan_segments = {
                int(row["index"]) for row in loaded.segments
                if isinstance(row, Mapping)}
            affected = referencing & plan_segments
            # ② 同步落台账（同号改一行）：编号与语义名不动，子集与预算的
            # 对齐键不跟着改写——否则引用集会在替换之后对不上子集表。
            await asyncio.to_thread(
                self.store.replace_asset, session_id, asset_id,
                new_asset_id=new_asset_id, new_sha256=new_sha256)
            # ③ 删引用段段文件：阶段 2 只补缺路径据此只重写这几段，
            # 子集按新正文经 _scope_segment_text 现算落表（#434）。
            for index in sorted(affected):
                path = segment_path(directory, index)
                if path.is_file():
                    path.unlink()

            job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_ASSET_REPLACE,
                status="running", started_at=_now())

            def _apply(detail: Any) -> dict[str, Any]:
                return {
                    "status": step_machine.STATUS_RUNNING,
                    "jobs": _upsert_job(detail.jobs, _job_dict(job)),
                }

            await asyncio.to_thread(
                self.store.mutate, session_id, _apply, events=[
                    EventDraft("job.started", {"kind": job.kind},
                               job_id=job.job_id)])
            self._started_at[job.job_id] = job.started_at
            await asyncio.to_thread(
                self._write_active_job, session_id, job.job_id, "")
            event = threading.Event()
            self._cancel_events[job.job_id] = event
            self._tasks[job.job_id] = asyncio.create_task(
                self._run_asset_replace(
                    session_id, job.job_id, event,
                    int(number), tuple(sorted(affected))))
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key,
                    fingerprint=payload,
                    response=_job_dict(job))
            return job, False


    async def replace_director_image(
        self, session_id: str, *, slot: str, asset_id: str,
        segment: int | None = None, confirm_aspect_mismatch: bool = False,
        idempotency_key: str | None = None,
    ) -> tuple[JobSummary, bool]:
        """把 fl2v／i2v 的某个帧槽换成新图，按对应档半径作废词文件（#431 三档／#429 两档共用）。

        这是循环**之外**的粗动作，与循环内交图（开场图卡／段图卡）分码、分入口：
        作废面不在受理时反查，而是受理时按 ``cascade.fl2v_image_swap_*``／
        ``cascade.i2v_image_swap_*`` 纯函数现算半径（fl2v：开场→第 1 段、段尾帧
        →本段＋紧邻下一引导段、终帧→末段；i2v：开场→第 1 段、段首帧→只本段，
        硬切不级联），执行体当场删词（见 ``_execute_image_swap``）。触发面与作废
        面同理分开写：触发面＝锁内落新图（``store_director_still`` 写回同一落点）；
        作废面＝纯函数半径，执行体只照单删词。

        五档共用一个入口、一个 ``slot`` 枚举（``opening``／``segment_tail``／
        ``film_end``／``segment_first``），不另开五个端点：半径判据在 cascade
        一处、执行体一处，前端只多一个槽位参数；另开端点会让同一纪律出现多份
        副本（本仓「同一语义只许一处口径」）。模式错配（槽位与路线对不上）回
        ``image_swap_unsupported`` 点名路线——槽位存在性只问该路线自己的给图
        契约，不另抄模式字面量表。开场／终帧两档复用 ``_accept_director_start_image``
        的落盘口（画幅预检／落点词干同一份，不另写一份）；段尾帧档走
        ``store_director_still(..., END_STEM, segment=N)`` 自己这一格；段首帧档
        走 ``store_director_still(..., START_STEM, segment=N)`` 并记 sidecar。

        准入判据（按序，失败文案全部点名槽位与判定依据）：

        1. 只对导演台 fl2v（开场／段尾帧／全片终帧三档）与 i2v（开场／段首帧
           两档）、且已定稿（plan 在盘上）——主流与否不挡：旧链同样有帧槽，
           换图半径与（双）批门无关；模式外回 ``image_swap_unsupported``；
        2. 会话忙（有任务在跑）回 ``session_busy``：换图要删词文件，与正在写的
           段词同写一个目录，并发下去会互相覆盖（与 ``replace_director_asset``
           同一判据）；
        3. 槽存在性：段尾帧档要求该段有尾帧槽（``needs_tailframe``）、段首帧档
           要求该段有首帧槽（``needs_first_frame_image``），无槽回 422
           ``frame_invalid`` 点名段型——这是「图放错了位置」，不是路线错配；
           开场／终帧两档的槽由落盘口径现推（开场首帧总在第 1 段、终帧总在末段）；
        4. 同内容不是替换：新图字节与槽内现行图字节相同回 422
           ``asset_image_invalid`` 并点名槽位——「换了个一模一样的图」只会触发无谓
           的删词与重审。槽内还没有图时（终帧档首次提交）没有同内容可言，照常受理。

        幂等摘要含槽位、段号与新图哈希：同键重发回放第一次的 job 摘要，不重复
        删词（删词删第二次是无事，但重打一遍包、重起一轮重审是真代价）。

        落盘顺序是契约（照 ``replace_director_asset``）：① 缓存根越界预判
        （``_director_cache_directory``，越界即 400）→ ② 锁内判完准入并现算半径 →
        ③ 同步落新图（``store_director_still`` 无条件覆盖同词干）→ ④ 起专用 job
        执行删词＋强制重打。同步落图而不是等 job：词还在时用户看到的段词与新图
        对不上，先落图至少保证执行体第一步删词时「新图已在盘上」是事实。
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            directory = self.store.session_directory(session_id)
            loaded = load_session(directory)
            if loaded is None:
                raise RuntimeError(f"会话文件读不到：{session_id}")
            brief = loaded.brief
            capability = route_capabilities(brief)
            # 换图模式准入按合成导演台模式描述符判（#457 复审）：非法 variant
            # （如 director+FL2VA+i2v）在旧判据仍按 director_mode 放行，不能用
            # 回落行的 requires_opening_still/帧变体把合法模式误拒。
            director_descriptor = director_mode_capability(brief.director_mode)
            # 槽位与路线的配对从规范模式描述符派生：开场槽两模式共有、终帧与
            # 段尾帧要 FL2VA 帧、段首帧要 I2VA 帧——配错回 409 点名当前路线，不默默
            # 落到别的模式的半径上（拿 fl2v 半径套 i2v 段就是越界删词）。模式标签表
            # 只为错误文案复现旧措辞，不参与准入比较。
            _slot_modes = {
                "opening": ("fl2v", "i2v"),
                "segment_tail": ("fl2v",),
            }
            if slot == "film_end":
                _slot_modes[slot] = ("fl2v",)
            elif slot == "segment_first":
                _slot_modes[slot] = ("i2v",)
            if (
                capability.post_stage1_flow != DIRECTOR_STAGE2_FLOW
                or not is_director_swap_mode(brief.director_mode)
            ):
                raise ImageSwapUnsupported(
                    "换图只对导演台 fl2v（开场／段尾帧／全片终帧三档）与 i2v"
                    "（开场／段首帧两档）开放：开场首帧、段首帧图、段尾帧图与"
                    "全片终帧图是两条路线的帧槽（给图契约 ``give_images_for``），"
                    "其余模式没有可换的帧槽。"
                    f"当前是 {brief.mode}/{brief.director_mode}。")
            allowed_modes = _slot_modes.get(slot)
            if allowed_modes is not None and not director_swap_slot_supported(
                director_descriptor, slot, allowed=True
            ):
                raise ImageSwapUnsupported(
                    f"槽位 {slot} 只对导演台 {'/'.join(allowed_modes)} 开放："
                    f"当前是 {brief.mode}/{brief.director_mode}，该槽位在这一模式下"
                    "不存在（给图契约无此槽位），换图无从作废。")
            if loaded.status == step_machine.STATUS_RUNNING:
                raise SessionBusy("会话有任务在跑，等它停下再换图。")
            from ..director import cascade as _cascade
            from ..director.aspect import image_size
            from ..director.aspect_flow import segment_still_aspect_message
            from ..director.frames import needs_first_frame_image
            from ..director.pack import (
                END_STEM, START_STEM, end_still, film_end_still, start_still,
            )
            from ..director.planning import plan_path, read_plan_json
            from ..director.tailframe import needs_tailframe
            from ..ui.wizard_director import store_director_still

            try:
                plan = read_plan_json(plan_path(directory))
            except (OSError, ValueError) as exc:
                raise FrameInvalid(
                    f"导演台段表读不回来，无法换图：{exc}") from exc
            plan_mode = str(plan.mode)
            # 段表与会话必须同属一个导演模式（#457）：比较能力描述符全等，既保留
            # 旧严格字符串口径（未知/大小写变体仍不一致），又不靠裸模式字面量。
            if (director_mode_capability(plan_mode)
                    != director_mode_capability(brief.director_mode)):
                raise ImageSwapUnsupported(
                    f"段表模式是 {plan_mode}，与会话模式 "
                    f"{brief.director_mode or ''} 不一致："
                    "换图只对与会话同模式的段表开放（拿错表换图会把半径落到错段上）。")
            segment_types = {
                int(seg.index): str(seg.type) for seg in plan.segments}
            total = max(segment_types)
            if slot == "opening":
                if segment is not None and int(segment) != 1:
                    raise FrameInvalid(
                        "开场图槽位只对应第 1 段（segment 不必带，带了也只能是 1）。"
                        f"收到 segment={segment}。")
                number = 1
                # 开场半径两模式同一事实（只有第 1 段）：i2v 经 ``i2v_image_swap_opening``
                # 委托同一纯函数，不在这里分叉成两份返回——模式分流认描述符帧变体。
                if director_mode_capability(plan_mode).frame_variant == FRAME_VARIANT_I2VA:
                    affected = _cascade.i2v_image_swap_opening(
                        segment_types, mode=plan_mode)
                else:
                    affected = _cascade.fl2v_image_swap_opening(
                        segment_types, mode=plan_mode)
                current_still = start_still(directory, 1)
            elif slot == "segment_tail":
                if segment is None:
                    raise FrameInvalid(
                        "换某段尾帧图（segment_tail）必须带段号 segment。")
                number = int(segment)
                seg_type = segment_types.get(number)
                if seg_type is None:
                    raise FrameInvalid(f"会话里没有第 {number} 段。")
                if not needs_tailframe(seg_type, plan_mode):
                    raise FrameInvalid(
                        f"第 {number} 段（{seg_type or '未知类型'}）没有尾帧图槽："
                        "这类段在本模式下不以终点画面起跑，换图无从作废。")
                affected = _cascade.fl2v_image_swap_segment_tail(
                    segment_types, segment=number, mode=plan_mode)
                current_still = end_still(directory, number)
            elif slot == "segment_first":
                if segment is None:
                    raise FrameInvalid(
                        "换某段首帧图（segment_first）必须带段号 segment。")
                number = int(segment)
                seg_type = segment_types.get(number)
                if seg_type is None:
                    raise FrameInvalid(f"会话里没有第 {number} 段。")
                if not needs_first_frame_image(seg_type, plan_mode):
                    raise FrameInvalid(
                        f"第 {number} 段（{seg_type or '未知类型'}）没有首帧图槽："
                        "这类段在本模式下不起跑于本段首帧图，换图无从作废。")
                try:
                    affected = _cascade.i2v_image_swap_segment_first_frame(
                        segment_types, segment=number, mode=plan_mode)
                except ValueError as exc:
                    raise FrameInvalid(str(exc)) from exc
                current_still = start_still(directory, number)
            elif slot == "film_end":
                if segment is not None and int(segment) != total:
                    raise FrameInvalid(
                        f"全片终帧图槽位只对应末段（第 {total} 段）：收到 segment={segment}。")
                number = total
                affected = _cascade.fl2v_image_swap_film_end(
                    segment_types, mode=plan_mode)
                # 单段时全片终帧的真源在段 1 目录的 end 词干（打包单段口径），
                # 多段时在 assets/ 根目录的 film-end 词干——判据按段数分流，
                # 同内容核对永远读「这一档现在真认的那一格」。
                current_still = (
                    end_still(directory, 1) if total == 1
                    else film_end_still(directory))
            else:
                raise FrameInvalid(
                    f"不认识的换图槽位 slot={slot!r}：应为 opening / "
                    "segment_tail / segment_first / film_end 之一。")
            # 新图归属与类型走存储层 ``resolve_image_asset`` 同一口（与各交图卡
            # 同一取数路径），不在这里另写一份判定。
            image_path = await asyncio.to_thread(
                self.store.resolve_image_asset, session_id, asset_id)
            new_bytes = image_path.read_bytes()
            new_sha256 = hashlib.sha256(new_bytes).hexdigest()
            if current_still is not None and current_still.is_file():
                if hashlib.sha256(current_still.read_bytes()).hexdigest() == new_sha256:
                    from ..workbench_store import AssetImageInvalid

                    raise AssetImageInvalid(
                        f"槽位 {slot}（段 {number}）的新图与现行图是同一份内容"
                        f"（sha256 前 16 位 {new_sha256[:16]}）：没有可替换的"
                        "变化，段词不会被作废。")
            payload = _image_swap_fingerprint(slot, number, new_sha256)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key,
                    fingerprint=payload)
                if cached is not None:
                    return JobSummary.model_validate(cached), True
            # ① 越界先行：缓存根目录级判据，与 ``replace_director_asset`` 同一口径。
            self._director_cache_directory(brief)
            # ② 画幅核对与段首图同口径（#379 US18）：判据只有
            # ``segment_still_aspect_message`` → ``precheck_message`` 一份，
            # 成片画幅取 ``_director_film_size`` 与开场首帧同源。复制**之前**判：
            # 拒绝时盘上不落一张要被换掉的图。与 ``_decide`` 段尾帧支同一先例不同的是
            # 这里是同步受理、没有 ``holder`` 落 reason 的去处——画幅超差且未确认时
            # 409 拒，确认了照常受理（警告只进 job 详情一句，不另开字段）。
            mismatch_note = segment_still_aspect_message(
                str(plan.mode),
                actual_size=image_size(image_path),
                declared=self._director_film_size(brief))
            mismatch_detail = ""
            if mismatch_note:
                mismatch_note = (
                    f"第 {number} 段帧图（槽位 {slot}）的画幅与成片画幅不符："
                    f"{mismatch_note}")
                if not confirm_aspect_mismatch:
                    raise AspectMismatchUnconfirmed(mismatch_note)
                mismatch_detail = mismatch_note
            # ③ 同步落新图：开场／终帧走 ``_accept_director_start_image`` 同一落盘口
            # （画幅已在上面判过，这里传 confirm=True 不重复拒），段尾帧走段尾帧词干，
            # 段首帧走段首帧词干并记 sidecar（步进机的「图在不在」判据读 sidecar，
            # 与第一次交段图同一登记口；第 1 段没有首帧词 sidecar，不记）。
            if slot == "opening":
                self._accept_director_start_image(
                    session_id, loaded, image_path, None, confirm=True)
            elif slot == "segment_first":
                stored_first_image = store_director_still(
                    image_path, directory, START_STEM, segment=int(number))
                if int(number) > 1:
                    from ..director.firstframe import record_first_frame_image

                    record_first_frame_image(
                        directory, int(number), stored_first_image)
            elif slot == "film_end":
                if total == 1:
                    # 单段 fl2v：全片终帧就是开场段的终点画面，落点随打包口径
                    # 走段 1 目录的 ``end`` 词干（``_plan_media`` 单段挂这一格）；
                    # ``_accept_director_start_image`` 写 ``film-end`` 词干在
                    # 单段时会与包内挂载分家。落段 1 目录 end 后删掉根目录残留的
                    # film-end——同内容判据两格各读一处（单段走段目录、多段走根
                    # 目录），残留会让下一次判据读到旧图。
                    store_director_still(
                        image_path, directory, END_STEM, segment=1)
                    stale = film_end_still(directory)
                    if stale is not None:
                        stale.unlink(missing_ok=True)
                else:
                    self._accept_director_start_image(
                        session_id, loaded, image_path, None,
                        confirm=True, end_only=True)
            else:
                store_director_still(
                    image_path, directory, END_STEM, segment=int(number))
            job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_ASSET_REPLACE,
                status="running", started_at=_now(),
                detail=mismatch_detail)

            def _apply(detail: Any) -> dict[str, Any]:
                return {
                    "status": step_machine.STATUS_RUNNING,
                    "jobs": _upsert_job(detail.jobs, _job_dict(job)),
                }

            await asyncio.to_thread(
                self.store.mutate, session_id, _apply, events=[
                    EventDraft("job.started", {"kind": job.kind},
                               job_id=job.job_id)])
            self._started_at[job.job_id] = job.started_at
            await asyncio.to_thread(
                self._write_active_job, session_id, job.job_id, "")
            event = threading.Event()
            self._cancel_events[job.job_id] = event
            self._tasks[job.job_id] = asyncio.create_task(
                self._run_image_swap(
                    session_id, job.job_id, event,
                    int(number), tuple(sorted(affected)), slot))
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key,
                    fingerprint=payload,
                    response=_job_dict(job))
            return job, False


    async def _run_asset_replace(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
        referencing: tuple[int, ...],
    ) -> None:
        """素材替换的后台执行（#434）：自己的执行入口，不走 ``_run`` 的按盘判据。

        与改词（``_run_director_rewrite``）同形：段号口径由受理时的锁内判定
        传入，不挤进 ``_resume_step``——那条判据回答「续跑到哪一档」，不回答
        「这次替换废了哪几段」。失败照常落 ``job.failed``，但已落盘的台账新
        正本与已删的段文件留着：下一个 ``advance`` 的阶段 2 只补缺会把缺段
        写回来，用户重提或点推进即可恢复，不需要回滚正本（回滚会把「新正本
        已登记」这件事实悄悄改回旧图，与替换意图相反）。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_asset_replace,
                session_id, job_id, cancel_event, number, referencing)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("素材替换失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc),
                str(exc))
        else:
            next_job = await asyncio.to_thread(
                self._finish_asset_replace, session_id, job_id, result)
            if next_job is not None:
                await self._launch(session_id, next_job)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_asset_replace(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
        referencing: tuple[int, ...],
    ) -> dict[str, Any]:
        """一次替换的线程体（#434）：顺序照受理时落下的事实，不重新反查。

        ① ``_execute_director_stage2`` 只补缺写废段的段词（子集经写段路径按
        新正文重算落表——那是 #434「子集按种子重算」的真实含义，本票不另写
        一份重裁）；② 物化新台账后强制重打导演包（删旧 zip 再走
        ``_execute_pack``，绕开「zip 已在不重建」的续跑纪律——与改词强制重打
        同一条例外，见 ``_execute_pack`` docstring）；③ 只重写废段的简报
        （``force_segments``，与改词 B4 同口径：续跑只补缺不会刷新已看过的
        简报，段词换了就必须换新简报）。

        台账新正本受理时已落盘；这里再落一次 ``asset-ledger.json`` 是为了让
        打包器吃到新正本（``_materialize_director_asset_ledger`` 读快照现造，
        与打包路径同一个物化口）。
        """
        from ..director.pack import zip_path_for

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        self._emit_progress(
            session_id, job_id, ASSET_REPLACE_NODE, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, ASSET_REPLACE_NODE)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)

        # ① 只补缺写段：段表已在盘上就不重规划、已写段文件不重写（与阶段 2
        # 续跑同一判据），废段的段文件受理时已删，所以只重写这几段。
        stage2 = self._execute_director_stage2(
            session_id, job_id, cancel_event, session)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)
        # 段行运行态在收尾重建时按盘保留（``_director_segment_rows``）；废段
        # 此刻段文件已回盘，行里的 prompt_artifact_id 会被重建口按「文件在」
        # 给出路径——收尾再把状态推回 pending（见 ``_finish_asset_replace``）。

        # ② 强制重打：删旧 zip 后走打包执行体（它内部自己判「zip 已在」，
        # 删了就重建）。旧包删掉是这一步唯一的破坏面：打包失败时旧包已没、
        # 新包没成，推进一次即可重打，不留半新半旧的包冒充。
        zip_file = zip_path_for(directory)
        if zip_file.is_file():
            zip_file.unlink()
        pack_result = self._execute_pack(session_id, job_id, cancel_event)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)
        # ③ 简报只重写废段（正文换了，旧简报会把旧词再端给用户）。
        from ..director.planning import plan_path, read_plan_json

        plan = read_plan_json(plan_path(directory))
        try:
            self._write_director_briefings(
                session_id, job_id, plan, session, directory,
                verdict=pack_result.get("_cache_verdict"),
                only_segments=frozenset(referencing),
                force_segments=frozenset(referencing))
        except (OSError, ValueError) as exc:
            logger.warning("素材替换后重写简报失败：%s", exc)

        self._emit_progress(
            session_id, job_id, ASSET_REPLACE_NODE, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {
            "number": number,
            "referencing": list(referencing),
            "stage2": stage2,
            "pack": pack_result,
        }

    def _finish_asset_replace(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """替换成功收尾（#434）：废段回 ``pending``、滤掉波及待办、起段 job。

        阶段 2 收尾（``_finish_stage2``）已把新段表重建进快照并接上打包 job，
        但那条收尾不认识「哪几段被废过」——废段此刻段文件已回盘、运行态从旧
        快照保留（仍可能是 ``passed``），不清就会拿旧视频冒充重写后的段。
        这里按受理时的引用集把废段行推回 ``pending`` 并清视频与语义提示，
        与改词收尾（``_finish_director_rewrite``）同一形态，只是半径换成
        反查集而不是段号区间。出站文案点名语义名、废了哪几段与没动的段数，
        让用户一眼看出半径——与 #420「报告行结论回退、词文本保留」是两条
        口径：这里是真删段文件重写，报告行只是详情里的一句说明。
        """
        number = int(result["number"])
        referencing = {int(index) for index in result["referencing"]}
        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        from ..director.prompts import load_segment_assets

        teacher = next(
            (entry for entry in session.asset_ledger
             if str(entry.get("kind")) == KIND_PICTURE
             and int(entry.get("number") or 0) == number), {}) if session else {}
        name = str(teacher.get("name") or "")
        # 废后反查一次子集表：新子集里仍挂着这件素材的段就是引用集的实证
        # （重写后子集按新正文重算，仍引用这件就还在表里）。等式「引用集 ==
        # 作废集」在用例里双向钉，这里只把重算结果带进详情供人核对。
        subsets = load_segment_assets(directory)
        remaining = {
            index for index, entries in subsets.items()
            if any(isinstance(entry.get("original"), int)
                   and not isinstance(entry.get("original"), bool)
                   and entry.get("original") == number
                   for entry in entries)}
        detail_text = "\n".join([
            f"素材「{name}」已替换为新正本：作废引用它的第 "
            f"{'、'.join(str(index) for index in sorted(referencing)) or '（无）'} 段并"
            "重写子集，给替换后的新图解。",
            f"重写后的段内子集仍引用该素材的段：第 "
            f"{'、'.join(str(index) for index in sorted(remaining)) or '（无）'} 段。",
            "不引用它的段一字未动。导演包已强制重打。",
        ])

        next_job = JobSummary(
            job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
            status="running", started_at=_now())

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) in referencing:
                    row["status"] = SEGMENT_STATUS_PENDING
                    row["video_asset_id"] = ""
                    row["semantic_warning"] = ""
            affected = referencing

            def _drop(existing: Any) -> bool:
                if existing.status != "pending":
                    return False
                if existing.kind == step_machine.ACTION_DIRECTOR_DELIVERY:
                    return True
                return (existing.segment_index is not None
                        and int(existing.segment_index) in affected)

            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not _drop(existing)]
            jobs = self._succeed_job(detail, job_id, detail_text=detail_text)
            jobs = _upsert_job(jobs, _job_dict(next_job))
            return {
                "status": step_machine.STATUS_RUNNING,
                "segments": rows,
                "action_items": items,
                "jobs": jobs,
            }

        events = [
            EventDraft("job.succeeded", {"next": step_machine.STATUS_RUNNING},
                       job_id=job_id),
            EventDraft("job.started", {"kind": next_job.kind},
                       job_id=next_job.job_id),
        ]
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _director_cache_directory(self, brief: Any) -> Path | None:
        """段缓存目录；定位不到返回 ``None``（跳过删缓存，不阻断作废）。

        缓存只用于定位（#112 起证据是用户贴回的成片视频），配置缺失/路径非法不该让
        「这段通没通过」的判定失败。但**越界**是另一回事：目录解析后跑出配置根说明它
        可能被符号链接引到别处，删下去就是删别人的文件——那一条必须 400 而不是跳过。
        """
        from ..director import cache

        reader = getattr(self.config, "director_comfy_output_root", None)
        if reader is None:
            return None
        try:
            root = Path(reader())
            directory = cache.cache_dir(
                root, brief.director_cache_name, brief.director_node_id)
        except (OSError, ValueError):
            return None
        _require_cache_inside_root(root, directory)
        return directory

    def _cascade_director_segments(
        self, directory: Path, brief: Any, index: int, total: int,
    ) -> Any:
        """导演台换段的破坏性部分：与 CLI 同一份 ``cascade_rerun``（#265 / #384）。

        ``cascade_rerun`` 自己会先全量校验再删；这里只把路径越界翻成稳定错误码。
        段号已在快照里校验过（1..总数），所以剩下的 ``ValueError`` 只可能来自路径。

        ``i2v`` 传 ``follow_downstream=False``（#384 / ADR 0043 决定 3）：硬切段各自从
        自己的段首帧起跑、段间零依赖，重跑第 k 段不该让第 k+1..N 段重付。fl2v/r2v 仍
        走默认级联——它们的下游段锚在上一段末帧上，不追随就会拿旧锚点假绿。

        交回 ``CascadeResult``：快照里哪些行该回到 ``pending`` 必须与账本作废的区间
        同一个来源（``invalidated``），否则 i2v 会在账上只作废本段、界面上仍把下游
        抹回 pending（或者反过来）。
        """
        from ..director import cascade

        cache_directory = self._director_cache_directory(brief)
        follow_downstream = (
            director_mode_capability(brief.director_mode).frame_variant != FRAME_VARIANT_I2VA)
        try:
            return cascade.cascade_rerun(
                directory, from_segment=index, total_segments=total,
                cache_directory=cache_directory,
                reason=f"用户换第 {index} 段（工作台）",
                follow_downstream=follow_downstream)
        except ValueError as exc:
            raise CacheOutOfRoot(f"级联重跑被拒，没有删除任何文件：{exc}") from exc

    async def resolve(
        self, session_id: str, item_id: str, *, decision: str | None,
        revisions: list[dict[str, str]] | None = None,
        frames: dict[str, str] | None = None,
        video_asset_id: str | None = None,
        asset_id: str | None = None,
        start_asset_id: str | None = None,
        end_asset_id: str | None = None,
        pack_asset_id: str | None = None,
        confirm_aspect_mismatch: bool = False,
        idempotency_key: str | None = None,
    ) -> tuple[JobSummary | None, bool]:
        """在人工待办上提交决定；返回 ``(job, 是否幂等重放)``（#219 / D4 §9）。

        决定本身（待办转 resolved、修订进累积清单、帧选择与状态）在**存储层会话锁内**
        一次落盘，事件与快照不分家；真正的重跑在后台任务里。``revise`` 的修订也在这次
        落盘里写进 ``user_revisions``——先记下用户说过的话，再花几分钟重跑；中途崩了
        也只是「没落地」，不会变成「系统没听见」。

        不起任务的去向是各闸门（``gate_branch``）：现行是导演台段首帧词／段尾帧词审批的
        ``approve``（只把下一张待办准备好）；旧 base 帧闸门与旧导演台开场首帧闸门
        （``_BRANCH_FRAME_GATE``／``_BRANCH_DIRECTOR_START_GATE``，legacy #445）同形。
        它们只把人推进到下一道待办，返回 ``job=None``——这不是「没有发生任何事」：
        待办与事件都已落盘，只是没有可等待的执行。
        """
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            payload = _resolve_fingerprint(
                item_id, decision, list(revisions or []), frames, video_asset_id,
                asset_id, start_asset_id, end_asset_id, confirm_aspect_mismatch,
                pack_asset_id)
            registry = None
            if idempotency_key:
                registry = self.store.session_registry(session_id)
                cached = await asyncio.to_thread(
                    registry.replay, idempotency_key, fingerprint=payload)
                if cached is not None:
                    return (
                        JobSummary.model_validate(cached) if cached else None, True)

            branch = await asyncio.to_thread(
                self._resolve_branch, session_id, item_id, decision, frames)
            # 交帧的尺寸回执（#368）：提示既要进快照（锁内 ``_decide``），也要进决议
            # 事件——事件 payload 在 ``mutate`` **之前**就构造好了，锁内再算的值到不了
            # 那里。所以与 ``settle_preview`` 同形，锁外只读预演一次；权威的素材校验
            # 仍在锁内 ``_decide``（预演失败一律降级成无提示，不许在这里 422）。
            frame_hint = (
                await asyncio.to_thread(
                    self._frame_hint_preview, session_id, frames)
                if branch == _BRANCH_FRAMES and frames else "")
            # 只挂待办、不起任务的闸门：旧 base 帧闸门／旧导演台开场首帧闸门（legacy #445）
            # 与导演台段首帧词／段尾帧词审批（approve，现行）。它们都不产生可等待的执行，
            # 所以 job 为 None，会话停在 awaiting_human。#386 的审批只有 approve 是闸门；
            # revise 要调一次模型重出词，仍走后台作业。
            firstframe_review = (branch == _BRANCH_DIRECTOR_FIRSTFRAME_REVIEW)
            tailframe_review = (branch == _BRANCH_DIRECTOR_TAILFRAME_REVIEW)
            segment_tailframe = (
                branch == _BRANCH_DIRECTOR_SEGMENT_TAILFRAME)
            segment_firstframe = (
                branch == _BRANCH_DIRECTOR_SEGMENT_FIRSTFRAME)
            firstframe_redo = (firstframe_review
                               and decision == step_machine.DECISION_REVISE)
            # #431 补尾帧词重出：revise 不再只是「记裁定等步进机再挂卡」，而是与
            # 首帧词重出同形起专用作业重出本段尾帧词再重挂审批卡——只有 revise
            # 才起作业，approve 仍是闸门（gate_branch 里同判）。
            tailframe_redo = (tailframe_review
                              and decision == step_machine.DECISION_REVISE)
            # 审批通过挂的是**该段**的段图待办：事件在 mutate 之前就要构造，段号只能
            # 在这里只读预演一次（权威段号仍由锁内的 ``_decide`` 从待办上取）。
            review_segment = (
                await asyncio.to_thread(
                    self._action_item_segment_index, session_id, item_id)
                if (firstframe_review or tailframe_review) else None)
            gate_branch = (
                branch in (_BRANCH_FRAME_GATE, _BRANCH_DIRECTOR_START_GATE)
                or ((firstframe_review or tailframe_review)
                    and decision == step_machine.DECISION_APPROVE))
            # 放弃一件（#282）与交图走同一个分支，但**下一步**不同：交图要跑校对，
            # 放弃之后要接下一件、或者直接进阶段 2。两处都在这里先按磁盘快照预判，
            # 只为选任务 kind 与事件文案；权威落盘仍在锁内的 ``_decide``。
            abandon = (branch == _BRANCH_ASSET_LOOP
                       and decision == step_machine.DECISION_ABANDON_ASSET)
            # 改词再掷（#288）：一次模型调用，必须在后台作业里跑；原词再掷不调模型，
            # 沿用素材循环那条「按盘判步骤」的路（``round > 0`` 时它只重开卡片）。
            reword = (branch == _BRANCH_ASSET_LOOP
                      and decision == step_machine.DECISION_REWORD_REROLL)
            # 四选的后两条（#289）：**定稿**出路。它们要合并素材画面事实、把这一件
            # 记成 ``passed``，然后接下一件（或进补交口／阶段 2）。预演给出合并结果、
            # 结果文案与下一个任务的 kind——事件在 ``mutate`` 之前就要构造好，
            # 文案只能在这里算（锁内的 ``_decide`` 用同一份结果落盘）。
            settles_facts = (branch == _BRANCH_ASSET_LOOP
                             and decision in _SETTLING_ASSET_DECISIONS)
            settle_preview: dict[str, Any] = {}
            settle_kind = ""
            if settles_facts:
                settle_preview, settle_kind = await asyncio.to_thread(
                    self._settle_preview, session_id, item_id, str(decision))
            # 恢复阶段 1 原文（#291）：一次覆盖写盘，仍然走后台作业（与改词同形），
            # 因为「作业做了什么」要有一条可查的记录，而 job 的 detail 就是改前改后 diff。
            restore = (branch == _BRANCH_ASSET_LOOP
                       and decision == step_machine.DECISION_RESTORE_PROMPT)
            abandon_name, abandon_kind = (
                await asyncio.to_thread(self._abandon_preview, session_id, item_id)
                if abandon else ("", ""))
            if abandon:
                kind = abandon_kind
            elif reword:
                kind = JOB_KIND_ASSET_REWORD
            elif settles_facts:
                kind = settle_kind
            elif restore:
                kind = JOB_KIND_ASSET_RESTORE
            elif branch == _BRANCH_ASSET_LOOP:
                # 素材循环的两个 job 都记 ``asset_loop``（D7 §6.2）：前端/排障按 kind
                # 就能把「出词」「校对」与外层的推进任务分开。
                kind = JOB_KIND_ASSET_LOOP
            elif branch == _BRANCH_DIRECTOR_DELIVERY:
                kind = JOB_KIND_DELIVERY
            elif firstframe_redo:
                # #386：按段落意见重出段首帧词——一次模型调用，必须在后台跑。
                kind = JOB_KIND_DIRECTOR_FIRSTFRAME
            elif tailframe_redo:
                # #431：按段衬意见重出段尾帧词——一次模型调用，必须在后台跑。
                kind = JOB_KIND_DIRECTOR_TAILFRAME
            elif segment_tailframe:
                # #431：换某段尾帧图——锁内 ``_decide`` 只落新图，删词在后台
                # 作业执行体第一步（与专用端点同一执行面，见
                # ``_execute_image_swap``），镜像 r2v 素材替换（#434）的 kind。
                kind = JOB_KIND_ASSET_REPLACE
            elif segment_firstframe:
                # #429：换某段首帧图——与尾帧换图同一执行面、同一 kind（作废半径
                # 只差纯函数一处，执行不分叉）；锁内 ``_decide`` 只落新图，删词在
                # 后台作业执行体第一步（见 ``_execute_image_swap``）。
                kind = JOB_KIND_ASSET_REPLACE
            elif branch in (_BRANCH_MAINSTREAM_SHOT_REVIEW,
                            _BRANCH_MAINSTREAM_PROMPT_REVIEW):
                # 新主干续段（#407）：批准后续写词／返工定向重写，都是「局部」作业，
                # 单独一个 kind 才回答得了任务列表里那条是什么（不是整片 advance）。
                kind = _JOB_KIND_MAINSTREAM
            else:
                kind = "advance"
            # 闸门分支通过审查不产生任务；其余去向照旧。``job`` 为 None 时下面所有
            # 与任务相关的落盘都跳过——契约里那一段的 202 是「已受理、无执行」。
            job = None if gate_branch else JobSummary(
                job_id=uuid.uuid4().hex, kind=kind,
                status="running", started_at=_now(),
                # 定稿出路的结果落在任务详情里（#289）：卡片决议后从界面消失，
                # 「已按图补入 N 条」在任务列表上仍读得到。
                detail=str(settle_preview.get("note") or ""))
            # 新待办的 id 先生成：``action_item.created`` 事件要和决议在**同一次**
            # 落盘里写出，不能等 _decide 返回后再补一条事件。
            created_item_id = uuid.uuid4().hex
            # 记录下来的修订条目（带轮次）要立刻带给后台任务：稍后按它标「已落地」，
            # 重新按 (round, layer, text) 反查会把轮次对齐规则又抄一遍。
            entries: list[dict[str, Any]] = []
            # 决议时收到什么就原样留在待办上（D4 spec §7）：读详情的人要看的是
            # 「用户当时说了什么」，而不是事后由累积账反推的一份。事件也带同一份，
            # 快照落后时重放才能补回修订历史。
            recorded_revisions = [
                RevisionOut(layer=str(entry["layer"]), text=str(entry["text"]))
                for entry in revisions or []
            ]
            # 事件 payload 必须是纯 JSON（EventLog 直接 json.dumps）：模型对象留在这里，
            # 进事件的是一份扁平副本。
            event_revisions = [
                revision.model_dump(mode="json") for revision in recorded_revisions]

            holder: dict[str, Any] = {}

            def _decide(current: Any) -> dict[str, Any]:
                # 会话状态先判：不在闸门上时，任何待办 id 都不该被「决议」——先答
                # action_item_pending 才能让调用方知道该去等/去推进，而不是去翻待办表。
                if current.status != step_machine.STATUS_AWAITING_HUMAN:
                    raise ActionItemPending(
                        f"会话不在人工待办上（当前 {current.status}），不能提交决定。")
                target = next(
                    (item for item in current.action_items
                     if item.item_id == item_id), None)
                if target is None:
                    # 不属于该会话与不存在回同一码：不回不同答案以免泄漏他会话的 id。
                    raise ActionItemNotFound(f"待办不存在：{item_id}")
                if target.status != "pending":
                    raise ActionItemResolved(
                        f"待办已决议（{target.decision or target.status}），不能重复提交。")
                # 路线错配先于 kind 判据（D7 §13 / #258）：ref 不走帧链（ADR 0011），
                # frames 载荷与 frame_submission 都是 base 专属动作。只在**这一种
                # 待办**上答 409——素材待办收到 frames 仍按「载荷与 kind 错配」报
                # 422，那是用户发错了字段，不是路线问题，回路线错配会把人带偏。
                if is_ref_mode(current.brief.mode) and (
                        target.kind == step_machine.ACTION_FRAME_SUBMISSION
                        or (frames is not None
                            and target.kind == step_machine.ACTION_SEGMENT_VIDEO)):
                    raise RouteMismatch(
                        "ref 会话不走帧链：提交本段视频请用 video_asset_id。")
                now = _now()
                stage_state: dict[str, Any] | None = None
                new_item: ActionItemOut | None = None
                resolved_frames: dict[str, str] = {}
                if target.kind == step_machine.ACTION_STAGE1_REVIEW:
                    # kind 与载荷强校验（D4 §9）：审查待办只认 approve/revise，
                    # 带了 frames 就是发错了端点之外的语义。
                    # 可达性核查（#445）：``stage1_review`` 现行仍由 ref 的阶段 1 收尾
                    # 产出（ref 的审查与设计级修订走本分支，不是 legacy）；旧会话兼容读
                    # 与重放也认它。真正 legacy 的是下面 approve 挂第二张卡的转出分支。
                    if decision not in _STAGE1_REVIEW_DECISIONS:
                        raise FrameInvalid(
                            "stage1_review 待办需要 approve 或 revise。")
                    if frames is not None:
                        raise FrameInvalid(
                            "stage1_review 待办不接受 frames：帧槽只用于 frame_submission。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "stage1_review 待办不接受 video_asset_id：段视频只用于 segment_video。")
                    recorded_decision = decision
                    if (decision == step_machine.DECISION_APPROVE
                            and step_machine.needs_frame_submission_for_brief(
                                current.brief)):
                        # legacy（#445 核查）：旧链「帧链通过审查先收关键帧／导演台先收
                        # 开场首帧」的转出（同一判据、两种 kind）。现行八路线走不到这里：
                        # ``stage1_review`` 只由 ref 收尾产出，ref 的 variant 固定 T2VA
                        # （判据为假），且 ref 批准先转素材循环（``_resolve_branch``）。
                        # 保留给旧 base 帧链／旧导演台会话已挂的卡继续决议。
                        new_item = ActionItemOut(
                            item_id=created_item_id,
                            kind=(step_machine.ACTION_DIRECTOR_START_IMAGE
                                  if is_director_mode(current.brief.mode)
                                  else step_machine.ACTION_FRAME_SUBMISSION),
                            status="pending", created_at=now)
                elif target.kind == step_machine.ACTION_FRAME_SUBMISSION:
                    # legacy（#445 核查结论）：现行八路线无生产者——唯一挂出点是上面
                    # ``stage1_review`` 批准分支，那条分支对现行 ref 恒假。本分支只
                    # 服务旧 base 帧链会话里已挂的 pending ``frame_submission`` 卡，
                    # 保留为旧会话决议与历史重放读法，不要当现行帧提交入口扩写。
                    if decision is not None:
                        raise FrameInvalid(
                            "frame_submission 待办不接受 approve/revise；请提交 frames。")
                    if frames is None:
                        raise FrameInvalid(
                            "frame_submission 待办必须带 frames（首尾槽都空表示显式跳过）。")
                    if revisions:
                        raise FrameInvalid("帧提交不接受 revisions。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "frame_submission 待办不接受 video_asset_id；段视频请交到 segment_video。")
                    for role in ("first", "last"):
                        # 变量名与素材循环的 ``asset_id`` 分开：两处同名会让闭包里的
                        # 后者变成未绑定的局部变量（Python 的赋值即声明）。
                        frame_asset_id = str(frames.get(role) or "").strip()
                        if frame_asset_id:
                            # 归属、存在性、类型都在这里判；错误一律 422 frame_invalid。
                            resolved_frames[role] = str(
                                self.store.resolve_frame_asset(session_id, frame_asset_id))
                    holder["frames"] = resolved_frames
                    recorded_decision = step_machine.DECISION_SUBMIT_FRAMES
                    # 交回图的尺寸提示（#368 / spec #363）落在待办回执 ``reason`` 上——
                    # 与导演台开场首帧的画幅警告同一形态。只提示、不阻断：不符与读不出
                    # 都照样收下，阶段 2 照常推进（决议与 pass 判定都不读这句话）。
                    # 值与事件 payload 用的是同一次预演（``frame_hint_preview``）。
                    holder["reason"] = frame_hint
                    # 帧选择随决议一起落进 stage_state：慢速读图在任务里，崩溃在
                    # 两者之间时续跑仍知道用户交了哪一对素材（而不是静默降级）。
                    session = load_session(self.store.session_directory(session_id))
                    if session is None:
                        raise RuntimeError(f"会话文件读不到：{session_id}")
                    stage_state = dict(session.stage_state)
                    stage_state[FRAME_SUBMISSION_KEY] = dict(resolved_frames)
                elif target.kind == step_machine.ACTION_SEGMENT_VIDEO:
                    # kind 与载荷强校验（D6 §8）：段视频只收 video_asset_id，别的载荷一律
                    # 错配。判据放在锁内：并发决议下只有待办仍 pending 才走得到这里。
                    if decision is not None:
                        raise SegmentVideoInvalid(
                            "segment_video 待办不接受 approve/revise；请提交 video_asset_id。")
                    if revisions:
                        raise SegmentVideoInvalid(
                            "segment_video 待办不接受 revisions。")
                    if frames is not None:
                        raise SegmentVideoInvalid(
                            "segment_video 待办不接受 frames。")
                    submitted_video = str(video_asset_id or "").strip()
                    if not submitted_video:
                        raise SegmentVideoInvalid(
                            "segment_video 待办必须带 video_asset_id。")
                    number = target.segment_index
                    if number is None:
                        raise SegmentVideoInvalid(
                            "这条 segment_video 待办缺段号，无法核对。")
                    ordered = sorted(current.segments, key=lambda item: item.index)
                    current_seg = next(
                        (item for item in ordered
                         if item.status != SEGMENT_STATUS_PASSED), None)
                    if current_seg is None:
                        raise SegmentVideoInvalid(
                            "所有段都已通过，没有待交视频的段。")
                    # 归属与 mp4 容器：不属于本会话/非 mp4 一律 segment_video_invalid（422）。
                    resource = self.store.resolve_video_asset(
                        session_id, submitted_video)
                    if int(current_seg.index) != int(number):
                        raise SegmentVideoInvalid(
                            f"第 {number} 段不是当前段：段视频只能交给轮到的这一段。")
                    if is_director_mode(current.brief.mode):
                        # 导演台的判据是**帧**（17k+5 网格），而且合并导出常常比本段长：
                        # 技术档的「秒数」闸门（base/ref 用）会把它误判成不合格。
                        # 同步判帧在这里做——AC 要 422，不能等异步任务。
                        self._judge_director_segment_video(
                            session_id, int(number), resource.path)
                    else:
                        # 段号与当前段一致 + 技术档合格（复用 check_segment_video）。
                        problems = segment_submission_problems(
                            current_index=current_seg.index, number=int(number),
                            video_path=resource.path,
                            expected_seconds=float(
                                current_seg.end_s - current_seg.start_s))
                        if problems:
                            raise SegmentVideoInvalid("；".join(problems))
                    rows = [segment.model_dump() for segment in ordered]
                    for row in rows:
                        if int(row["index"]) == int(number):
                            # 交上视频 → 异步校验排队；落盘后由 job 判三档结局。
                            row["status"] = SEGMENT_STATUS_VALIDATING
                            row["video_asset_id"] = submitted_video
                            # 重新交回＝上一轮的语义提示不再适用（#270）。
                            row["semantic_warning"] = ""
                    holder["segments"] = rows
                    recorded_decision = step_machine.DECISION_SUBMIT_VIDEO
                elif target.kind == step_machine.ACTION_ASSET_IMAGE:
                    # kind 与载荷强校验（D7 §6.3 / #279 §循环的边界动作）：素材图待办
                    # 收两种决议——交图（``asset_id``）与**放弃这一件**。仍然没有
                    # 「就这样吧」的放行档（放行入口一旦存在，校对结论就只是建议）；
                    # 放弃是另一个动作：它不认这张图，认的是「这一件永远没有图」。
                    number = target.asset_index
                    if number is None:
                        raise AssetImageInvalid("这条 asset_image 待办缺件号，无法核对。")
                    if revisions:
                        raise AssetImageInvalid("asset_image 待办不接受 revisions。")
                    if frames is not None:
                        raise AssetImageInvalid("asset_image 待办不接受 frames。")
                    if video_asset_id is not None:
                        raise AssetImageInvalid(
                            "asset_image 待办不接受 video_asset_id；段视频请交到 "
                            "segment_video。")
                    ledger = current.asset_ledger_snapshot()
                    current_entry = next(
                        (entry for entry in ledger
                         if entry["kind"] == KIND_PICTURE
                         and int(entry["number"]) == int(number)), None)
                    if current_entry is None:
                        raise AssetImageInvalid(
                            f"素材台账里没有第 {number} 件参考素材。")
                    if decision == step_machine.DECISION_ABANDON_ASSET:
                        if asset_id is not None:
                            raise AssetImageInvalid(
                                "放弃这一件与交图不能同时提交：要么交一张图，"
                                "要么放弃。")
                        name = str(current_entry.get("name") or "")
                        current_entry["status"] = ASSET_LEDGER_STATUS_ABANDONED
                        # 只收走「待校对」标记：放弃之后那份慢任务不该再把结论结算进
                        # 这一行（``_settle_asset`` 另有一道同样的守卫）。已经交过的
                        # asset_id **不清**——「这一行最后试过哪张图」是事实，而且换图
                        # 端点就是按 asset_id 认行的，清掉之后「放弃又反悔」就没有入口。
                        current_entry.pop(ASSET_PROOFREAD_KEY, None)
                        holder["asset_ledger"] = ledger
                        # 后果当场讲清（#279 US10）：放弃的是图，**不是那些文字**。
                        holder["reason"] = _abandon_asset_note(name)
                        recorded_decision = step_machine.DECISION_ABANDON_ASSET
                    elif decision in step_machine.EXPLICIT_ASSET_DECISIONS:
                        # 显式决议值这一族（``EXPLICIT_ASSET_DECISIONS``，唯一一份）：
                        # 校对四选（#288 前两选 / #289 后两选）与恢复原文（#291）。
                        # 它们都**不带图**——用户是在选「下一轮怎么来」「这一件怎么定」
                        # 或「这一版词本来就不该被改」，不是又交了一张。
                        if asset_id is not None:
                            raise AssetImageInvalid(
                                "这些决议与交图不能同时提交：要么交一张图，"
                                "要么在四条出路／恢复原文里选一条。")
                        holder["number"] = int(number)
                        recorded_decision = decision
                        # 恢复原文（#291）到此为止：台账与轮次账都不动、一次模型都不调。
                        # 真正的三个判据在作业里按盘现算（与卡片上出现它的判据同一份
                        # ``asset_restore_candidate``）——盘上词可能已被别处改过，那时
                        # 宁可不写，也不许抹掉一次合法改写。
                        # 定稿的两条（#289）在这里多走一步：补漏在**这一刻**并入素材
                        # 画面事实。重掷的两条与恢复原文一个字都不碰——判据的唯一一份
                        # 是 ``_SETTLING_ASSET_DECISIONS``（预演与落盘都读它）。
                        if decision in _SETTLING_ASSET_DECISIONS:
                            if not settle_preview:
                                # 预演是这决议的输入之一（锁外算、锁内落盘）：
                                # 走到这里却没有它＝接线断了，不许静默定稿。
                                raise RuntimeError(
                                    "内部不一致：定稿出路没有预演结果")
                            # 详情快照不带 stage_state：素材画面事实的底本要从会话状态
                            # 读（与帧提交那一支同一处取法）。
                            settled_session = load_session(
                                self.store.session_directory(session_id))
                            if settled_session is None:
                                raise RuntimeError(
                                    f"会话文件读不到：{session_id}")
                            stage_state = _apply_image_facts(
                                dict(settled_session.stage_state), settle_preview)
                            holder["asset_ledger"] = _settle_asset(
                                ledger, number, True)
                            holder["reason"] = str(settle_preview.get("note") or "")
                    else:
                        if decision is not None:
                            raise AssetImageInvalid(
                                "asset_image 待办只接受 asset_id，或 decision 为 "
                                "abandon_asset／reword_reroll／reroll／"
                                "accept_image_facts／keep_description／restore_prompt 之一。")
                        submitted = str(asset_id or "").strip()
                        if not submitted:
                            raise AssetImageInvalid(
                                "asset_image 待办必须带 asset_id，或 "
                                "decision=abandon_asset 放弃这一件。")
                        # 归属与类型（不属于本会话 / 非图片）都在这里判，一律 422。
                        path = self.store.resolve_image_asset(session_id, submitted)
                        # **派生行**的正本来自这里（D7 修订 #279）：派生时 ``asset_id``
                        # 是空的，而段规划、注入卡要按编号取文件、还要核对 SHA256
                        # （CONTEXT.md「素材台账」记哈希的理由是文件名可变引用）。
                        # 非派生行（历史预上传行）**不动**：它已有用户给的原图正本；
                        # 派生行则把交回的正本写进 asset_id/sha256，打包据此挂参考图。
                        if (str(current_entry.get("source") or "")
                                == ASSET_LEDGER_SOURCE_DERIVED):
                            current_entry["asset_id"] = submitted
                            current_entry["sha256"] = hashlib.sha256(
                                path.read_bytes()).hexdigest()
                        # 先落盘再接校对：崩在两者之间时，恢复能重跑校对而不是要求重交
                        # （用户已经交过一次的图不该再交一遍）。
                        current_entry[ASSET_PROOFREAD_KEY] = submitted
                        # 交回即 ``registered``（spec #279「台账与进度」）：这个状态回答
                        # 「交回了、还没校对过」。校对没过会在 ``_settle_asset`` 里退回
                        # ``pending``，等用户按差异重交。
                        current_entry["status"] = ASSET_LEDGER_STATUS_REGISTERED
                        holder["asset_ledger"] = ledger
                        recorded_decision = step_machine.DECISION_SUBMIT_IMAGE
                elif target.kind == step_machine.ACTION_ASSET_EXTRA:
                    # 补交口（#279 §补交口 / #284）：两条答案都能点下去——「交完了」
                    # 与「没有，就这样」。文件本身不从这里交：上传端点带用户起的
                    # 语义名登记成台账行，这里只认一件已登记的视频/音频作为载荷，
                    # 免得「决议时才知道要交什么」变成又一条上传通路。
                    if decision not in _ASSET_EXTRA_DECISIONS:
                        raise AssetExtraInvalid(
                            "asset_extra 待办需要 decision=submit_extras 或 "
                            "decision=no_extras。")
                    if revisions:
                        raise AssetExtraInvalid(
                            "asset_extra 待办不接受 revisions。")
                    if frames is not None:
                        raise AssetExtraInvalid(
                            "asset_extra 待办不接受 frames。")
                    if video_asset_id is not None:
                        raise AssetExtraInvalid(
                            "asset_extra 待办不接受 video_asset_id：补交文件先走上传"
                            "端点（带语义名登记），这里只收 asset_id。")
                    if start_asset_id is not None or end_asset_id is not None:
                        raise AssetExtraInvalid(
                            "asset_extra 待办不接受 start_asset_id/end_asset_id。")
                    if pack_asset_id is not None:
                        raise AssetExtraInvalid(
                            "asset_extra 待办不接受 pack_asset_id。")
                    submitted_extra = str(asset_id or "").strip()
                    ledger = current.asset_ledger_snapshot()
                    if decision == step_machine.DECISION_SUBMIT_EXTRAS:
                        if not submitted_extra:
                            raise AssetExtraInvalid(
                                "submit_extras 必须带 asset_id：指认补交的视频/音频"
                                "（文件已经带语义名上传登记）。")
                        row = next(
                            (entry for entry in ledger
                             if str(entry.get("asset_id")) == submitted_extra), None)
                        if row is None or str(row.get("kind")) not in (
                                KIND_VIDEO, KIND_AUDIO):
                            raise AssetExtraInvalid(
                                "补交的素材必须是本会话已登记的视频/音频："
                                f"{submitted_extra}")
                    elif submitted_extra:
                        # 两条答案互斥：同时出现说明前端把「交完了」与「没有」绑进了
                        # 一次请求，照收会把「没有」变成一个假决定。
                        raise AssetExtraInvalid(
                            "decision=no_extras 不接受 asset_id：要么交完了，"
                            "要么明确没有。")
                    # 落定那一刻按当时台账**现算**一次容量（#279 §补交口）：注入卡与
                    # 段内子集此后都以这份快照为准，所以超限要在这里就点名哪一档。
                    # 已放弃的行不参与——它们没有正本、也不会被任何一次请求带上。
                    usable = [entry for entry in ledger
                              if str(entry.get("status"))
                              != ASSET_LEDGER_STATUS_ABANDONED]
                    self.store.ensure_ref_capacity(usable, where="补交素材")
                    recorded_decision = decision
                elif target.kind == step_machine.ACTION_DIRECTOR_START_IMAGE:
                    # 开场首帧与全片尾帧（D8 §7.1）：两张都必须是**本会话已上传的图片
                    # 素材**，不接受本地路径（spec §4.4 的不变式 6/10）。
                    if decision != step_machine.DECISION_SUBMIT_START_IMAGE:
                        raise FrameInvalid(
                            "director_start_image 待办需要 decision=submit_start_image。")
                    if revisions:
                        raise FrameInvalid(
                            "director_start_image 待办不接受 revisions。")
                    if frames is not None:
                        raise FrameInvalid(
                            "director_start_image 待办不接受 frames；请用 start_asset_id。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "director_start_image 待办不接受 video_asset_id。")
                    if asset_id is not None:
                        raise FrameInvalid(
                            "director_start_image 待办不接受 asset_id；请用 start_asset_id。")
                    submitted_start = str(start_asset_id or "").strip()
                    if not submitted_start:
                        raise FrameInvalid(
                            "director_start_image 待办必须带 start_asset_id。")
                    # 归属与图片类型都在 resolve_image_asset 里判（与素材循环同一个口）。
                    start_path = self.store.resolve_image_asset(
                        session_id, submitted_start)
                    submitted_end = str(end_asset_id or "").strip()
                    end_path = (
                        self.store.resolve_image_asset(session_id, submitted_end)
                        if submitted_end else None)
                    # 画幅预检、落盘与警告都在这一处：判据只有 ``precheck_message``。
                    holder["reason"] = self._accept_director_start_image(
                        session_id, current, start_path, end_path,
                        confirm=bool(confirm_aspect_mismatch))
                    # 两个图槽都记到待办上（D8 §7.1）：一个待办收两张图，少一项就
                    # 只剩「交过图」，说不清交的是哪一对。
                    holder["start_asset_id"] = submitted_start
                    if submitted_end:
                        holder["end_asset_id"] = submitted_end
                    recorded_decision = step_machine.DECISION_SUBMIT_START_IMAGE
                elif target.kind == step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE:
                    # 切镜段的段首图（D8 §5.6 / #264）：一个逐段图槽，只收 ``asset_id``。
                    if decision != step_machine.DECISION_SUBMIT_SEGMENT_IMAGE:
                        raise FrameInvalid(
                            "director_segment_image 待办需要 "
                            "decision=submit_segment_image。")
                    if revisions:
                        raise FrameInvalid(
                            "director_segment_image 待办不接受 revisions。")
                    if frames is not None:
                        raise FrameInvalid(
                            "director_segment_image 待办不接受 frames。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_image 待办不接受 video_asset_id。")
                    if start_asset_id is not None or end_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_image 待办只收 asset_id，"
                            "开场首帧/全片尾帧用 director_start_image。")
                    submitted_image = str(asset_id or "").strip()
                    if not submitted_image:
                        raise FrameInvalid(
                            "director_segment_image 待办必须带 asset_id。")
                    number = target.segment_index
                    if number is None:
                        raise FrameInvalid(
                            "这条 director_segment_image 待办缺段号，无法核对。")
                    if not is_director_mode(current.brief.mode):
                        raise RouteMismatch(
                            "只有导演台会话有逐段首帧图槽。")
                    ordered = sorted(current.segments, key=lambda item: item.index)
                    target_seg = next(
                        (item for item in ordered
                         if int(item.index) == int(number)), None)
                    if target_seg is None:
                        raise FrameInvalid(f"会话里没有第 {number} 段。")
                    from ..director.pack import START_STEM, zip_path_for

                    directory = self.store.session_directory(session_id)
                    packed = zip_path_for(directory).is_file()
                    if packed:
                        # 打包后的段循环仍是「轮到的这一段才给图」：每段恰好一个
                        # 段图待办，交错提交会把图挂到别的段上。
                        current_seg = next(
                            (item for item in ordered
                             if item.status != SEGMENT_STATUS_PASSED), None)
                        if (current_seg is None
                                or int(current_seg.index) != int(number)):
                            raise FrameInvalid(
                                f"第 {number} 段不是当前段：段首图只能交给轮到的这一段。")
                    elif str(target_seg.status) != SEGMENT_STATUS_PENDING:
                        # 打包前的先图后词阶段（#386）：段 2..N 的审批可以交错进行，
                        # 所以不要求「当前段」；但只给还没通过的 pending 段交图。
                        raise FrameInvalid(
                            f"第 {number} 段当前是 {target_seg.status}，不能再交段首图。")
                    from ..director.frames import (
                        FIRST_SEGMENT_TYPE, needs_first_frame_image)

                    segment_type = str(target_seg.segment_type or "")
                    if (not segment_type
                            or segment_type == FIRST_SEGMENT_TYPE
                            or not needs_first_frame_image(
                                segment_type, current.brief.director_mode)):
                        raise FrameInvalid(
                            f"第 {number} 段（{segment_type or '未知类型'}）没有段首图槽："
                            "开场首帧走 director_start_image，其余段按给图契约判。")
                    image_path = self.store.resolve_image_asset(
                        session_id, submitted_image)
                    # 画幅核对（spec #379 US18）：与开场首帧同口径——比例超差要显式
                    # ``confirm_aspect_mismatch``，否则 409 并点名段号；确认了就收下并
                    # 把警告落对待办 ``reason``。判据只有一份（``segment_still_aspect_message``
                    # → ``precheck_message``），成片画幅取 ``_director_film_size`` 与开场
                    # 首帧同源。在**复制之前**判：拒绝时盘上不落一张要被换掉的图。
                    from ..director.aspect import image_size
                    from ..director.aspect_flow import segment_still_aspect_message

                    mismatch_note = segment_still_aspect_message(
                        str(current.brief.director_mode),
                        actual_size=image_size(image_path),
                        declared=self._director_film_size(current.brief))
                    if mismatch_note:
                        mismatch_note = (
                            f"第 {number} 段首帧图的画幅与成片画幅不符：{mismatch_note}")
                        if not confirm_aspect_mismatch:
                            raise AspectMismatchUnconfirmed(mismatch_note)
                    # 图要落进导演包认的 ``assets/NN/start.*``：打包器 i2v 逐段只读
                    # 这个落点，只把路径记进 sidecar 会让「交过图」与「包里有图」
                    # 两件事分家（#383 / #386）。同一 stem 的其他扩展名由它清掉。
                    from ..director.firstframe import record_first_frame_image
                    from ..ui.wizard_director import store_director_still

                    stored = store_director_still(
                        image_path, directory, START_STEM, segment=int(number))
                    # 路径记进本段首帧词的 sidecar（#158）：尾帧词要拿它当参考，续跑
                    # 那一轮也要靠它知道这一段该是什么画幅。记**复制后的落点**——
                    # 读图（#381）与打包读的是同一张。
                    record_first_frame_image(
                        directory, int(number), stored)
                    if mismatch_note:
                        # 已确认的画幅超差要「有地方可读」：与开场首帧同口径落 reason。
                        holder["reason"] = mismatch_note
                    else:
                        # 画幅相符：清掉挂卡时的闸门点名文案（#428 先图后词闸
                        # reason 是「未通过」态的说明，交图后不再成立）——留着
                        # 会让已决议待办带着「未通过」字样误读成还有警告；
                        # 决议面无警告时默认 ``holder["reason"]`` 不动字段，
                        # 这里显式给空串走同一回写口清掉。
                        holder["reason"] = ""
                    recorded_decision = (
                        step_machine.DECISION_SUBMIT_SEGMENT_IMAGE)
                elif target.kind == step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW:
                    # fl2v 段尾帧词审批（#430）：与段首帧词审批同形——approve 是
                    # 闸门（步进机续挂 ``segment_video``，不在这里挂）；revise 把本段
                    # 意见记进尾帧按段账，由专用作业重出词后**重新挂本待办**再审
                    # （#431 第 2 档，与首帧词重出同一条线；作业失败时收尾门看
                    # 「最近一次是 revise」会再挂一张审批卡并写明「重出没有完成」）。
                    number = target.segment_index
                    if number is None:
                        raise FrameInvalid(
                            "这条 director_tailframe_review 待办缺段号，无法核对。")
                    if decision == step_machine.DECISION_APPROVE:
                        if revisions:
                            raise FrameInvalid(
                                "尾帧词通过不接受 revisions：要改请选 revise。")
                        if frames is not None or video_asset_id is not None:
                            raise FrameInvalid(
                                "尾帧词审批不接受 frames/video_asset_id。")
                        if (asset_id is not None or start_asset_id is not None
                                or end_asset_id is not None):
                            raise FrameInvalid(
                                "尾帧词审批不交图：approve 之后步进机会挂出本段视频待办。")
                        # 挂 ``segment_video`` 与段尾帧词写完收尾（旧链）同一形态：
                        # 批准门已过、只差成片事实——reason 点名段尾帧词批准门已过、
                        # 等成片，免得用户在卡上读到「未通过」字样误以为还没批。
                        new_item = ActionItemOut(
                            item_id=created_item_id,
                            kind=step_machine.ACTION_SEGMENT_VIDEO,
                            status="pending", created_at=now,
                            segment_index=int(number),
                            reason="段尾帧词已批准：交回本段成片后才算过。")
                        recorded_decision = step_machine.DECISION_APPROVE
                    elif decision == step_machine.DECISION_REVISE:
                        if not revisions:
                            raise FrameInvalid("尾帧词修订至少要给一条意见。")
                        if frames is not None or video_asset_id is not None:
                            raise FrameInvalid(
                                "尾帧词修订不接受 frames/video_asset_id。")
                        if (asset_id is not None or start_asset_id is not None
                                or end_asset_id is not None):
                            raise FrameInvalid(
                                "尾帧词修订不接受图片素材：先把词改对，再生成图。")
                        # 本段意见进尾帧按段账（#431 第 2 档，与首帧账同形）：
                        # 只开画面级，设定问题回阶段 1；作业按账重出本段尾帧词。
                        from ..director.tailframe import (
                            TAILFRAME_REVISION_LAYER,
                            add_tailframe_revision,
                            tailframe_path,
                        )

                        directory = self.store.session_directory(session_id)
                        if not tailframe_path(directory, int(number)).is_file():
                            raise FrameInvalid(
                                f"第 {number} 段的尾帧词文件不见了："
                                "先推进一次补齐，再审批。")
                        for revision in revisions:
                            if revision["layer"] != TAILFRAME_REVISION_LAYER:
                                raise FrameInvalid(
                                    "尾帧词只开画面级修订（layer=frame）："
                                    "设定问题请回阶段 1 重跑。")
                            add_tailframe_revision(
                                directory, int(number), revision["text"])
                        holder["number"] = int(number)
                        recorded_decision = step_machine.DECISION_REVISE
                    else:
                        raise FrameInvalid(
                            "director_tailframe_review 待办需要 decision=approve 或 revise。")
                elif target.kind == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW:
                    # i2v 多段的段首帧词审批（#386）。approve＝词通过，挂该段的
                    # ``director_segment_image``（不调模型）；revise＝把本段意见记进
                    # 按段台账，由专用作业重出词后**重新挂本待办**再审。
                    number = target.segment_index
                    if number is None:
                        raise FrameInvalid(
                            "这条 director_firstframe_review 待办缺段号，无法核对。")
                    from ..director.firstframe import (
                        FIRSTFRAME_REVISION_LAYER,
                        add_firstframe_revision,
                        firstframe_path,
                    )

                    directory = self.store.session_directory(session_id)
                    if not firstframe_path(directory, int(number)).is_file():
                        raise FrameInvalid(
                            f"第 {number} 段的段首帧词文件不见了："
                            "先推进一次补齐，再审批。")
                    if decision == step_machine.DECISION_APPROVE:
                        if revisions:
                            raise FrameInvalid(
                                "段首帧词通过不接受 revisions：要改请选 revise。")
                        if frames is not None or video_asset_id is not None:
                            raise FrameInvalid(
                                "段首帧词审批不接受 frames/video_asset_id。")
                        if (asset_id is not None or start_asset_id is not None
                                or end_asset_id is not None):
                            raise FrameInvalid(
                                "段首帧词审批不交图：approve 之后会挂出本段段图待办。")
                        # 交图卡 reason 点名先图后词闸（#428 两门分列）：批准门已过、
                        # 只差图存在性事实——与收尾门 ``_director_firstframe_gate``
                        # 同一句话，不在这里另写一份含糊文案。
                        new_item = ActionItemOut(
                            item_id=created_item_id,
                            kind=step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE,
                            status="pending", created_at=now,
                            segment_index=int(number),
                            reason="先图后词闸未通过：本段首帧图还没交回"
                                   "（图存在性事实），交图后才写该段运动词。")
                        recorded_decision = step_machine.DECISION_APPROVE
                    elif decision == step_machine.DECISION_REVISE:
                        if not revisions:
                            raise FrameInvalid("段首帧词修订至少要给一条意见。")
                        if frames is not None or video_asset_id is not None:
                            raise FrameInvalid(
                                "段首帧词修订不接受 frames/video_asset_id。")
                        if (asset_id is not None or start_asset_id is not None
                                or end_asset_id is not None):
                            raise FrameInvalid(
                                "段首帧词修订不接受图片素材：先把词改对，再生成图。")
                        for revision in revisions:
                            if revision["layer"] != FIRSTFRAME_REVISION_LAYER:
                                raise FrameInvalid(
                                    "段首帧词只开画面级修订（layer=frame）："
                                    "设定问题请回阶段 1 重跑。")
                            add_firstframe_revision(
                                directory, int(number), revision["text"])
                        holder["number"] = int(number)
                        recorded_decision = step_machine.DECISION_REVISE
                    else:
                        raise FrameInvalid(
                            "director_firstframe_review 待办需要 decision=approve 或 revise。")
                elif target.kind == step_machine.ACTION_DIRECTOR_SEGMENT_TAILFRAME:
                    # 换某段尾帧图（#431 第二档）：新尾帧图落 ``assets/NN/end.*``
                    # （段目录 ``end`` 词干，镜像包内终点槽 ``END_STEM``），随后按
                    # 帧槽半径作废词文件——本段段词＋尾帧词，连带紧邻下一引导段
                    # 的段词（它若有尾帧词也一并废，判定全在
                    # ``cascade.fl2v_image_swap_*`` 纯函数，这里不抄第二份）。
                    # 段行状态推回 pending 与删待办在替换作业收尾做（镜像
                    # ``_finish_asset_replace``）——这里只同步落图＋删词，
                    # 与 r2v 素材替换受理时「同步删段文件」同一条纪律：词还在
                    # 时用户看到的段词与新图对不上，先删了至少「缺词」是明明白白的缺。
                    if decision != step_machine.DECISION_SUBMIT_SEGMENT_TAILFRAME:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办需要 "
                            "decision=submit_segment_tailframe。")
                    if revisions:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办不接受 revisions。")
                    if frames is not None:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办不接受 frames。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办不接受 video_asset_id。")
                    if start_asset_id is not None or end_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办只收 asset_id，"
                            "开场首帧/全片尾帧走 director_start_image。")
                    submitted_tail = str(asset_id or "").strip()
                    if not submitted_tail:
                        raise FrameInvalid(
                            "director_segment_tailframe 待办必须带 asset_id。")
                    number = target.segment_index
                    if number is None:
                        raise FrameInvalid(
                            "这条 director_segment_tailframe 待办缺段号，无法核对。")
                    if not is_director_mode(current.brief.mode):
                        raise RouteMismatch(
                            "只有导演台会话有段尾帧图槽。")
                    from ..director import cascade as _cascade
                    from ..director.aspect import image_size
                    from ..director.aspect_flow import segment_still_aspect_message
                    from ..director.pack import END_STEM
                    from ..director.planning import plan_path, read_plan_json
                    from ..director.tailframe import needs_tailframe
                    from ..ui.wizard_director import store_director_still

                    directory = self.store.session_directory(session_id)
                    try:
                        _plan = read_plan_json(plan_path(directory))
                    except (OSError, ValueError) as exc:
                        raise FrameInvalid(
                            f"导演台段表读不回来，无法换尾帧图：{exc}") from exc
                    segment_types = {
                        int(seg.index): str(seg.type) for seg in _plan.segments}
                    seg_type = segment_types.get(int(number))
                    if seg_type is None:
                        raise FrameInvalid(f"会话里没有第 {number} 段。")
                    if not needs_tailframe(seg_type, _plan.mode):
                        raise FrameInvalid(
                            f"第 {number} 段（{seg_type or '未知类型'}）没有尾帧图槽："
                            "这类段在本模式下不以终点画面起跑，换图无从作废。")
                    mode = str(_plan.mode)
                    affected = _cascade.fl2v_image_swap_segment_tail(
                        segment_types, segment=int(number), mode=mode)
                    swapped_out = _cascade.fl2v_image_swap_derived(
                        directory, affected, segment_types=segment_types,
                        mode=mode)
                    # 画幅核对与段首图同口径（#379 US18）：超差要显式确认，
                    # 否则 409 点名段号；确认了把警告落 reason。判据同一份。
                    image_path = self.store.resolve_image_asset(
                        session_id, submitted_tail)
                    mismatch_note = segment_still_aspect_message(
                        mode,
                        actual_size=image_size(image_path),
                        declared=self._director_film_size(current.brief))
                    if mismatch_note:
                        mismatch_note = (
                            f"第 {number} 段尾帧图的画幅与成片画幅不符："
                            f"{mismatch_note}")
                        if not confirm_aspect_mismatch:
                            raise AspectMismatchUnconfirmed(mismatch_note)
                    # 先校验后删（``fl2v_image_swap_rerun`` 同一纪律）：目录越界
                    # 此刻抛错，一个词文件都没动。执行体不在锁里删——删除面与
                    # 行状态都在替换作业里一次做完（见 ``_execute_image_swap``）。
                    from ..director import cache as _cache

                    _cache.assert_files_inside(
                        directory, swapped_out, what="会话目录")
                    stored = store_director_still(
                        image_path, directory, END_STEM, segment=int(number))
                    holder["reason"] = mismatch_note or ""
                    holder["number"] = int(number)
                    holder["swap_segments"] = list(affected)
                    holder["swap_stored"] = str(stored)
                    recorded_decision = (
                        step_machine.DECISION_SUBMIT_SEGMENT_TAILFRAME)
                elif target.kind == step_machine.ACTION_DIRECTOR_SEGMENT_FIRSTFRAME:
                    # 换某段首帧图（#429 第二档）：新首帧图落 ``assets/NN/start.*``
                    # （段目录 ``start`` 词干，与第一次交段图同一落点——镜像包内
                    # 首帧槽 ``START_STEM``），随后按帧槽半径只作废本段段词与首帧词
                    # （硬切互不引用，不连带，判定全在 ``cascade.i2v_image_swap_*``
                    # 纯函数，这里不抄第二份）。第 1 段（opening）同样可走本支：
                    # 它的首帧槽在 i2v 给图契约里同样是 ``first``，半径仍是本段
                    # （与专用端点 opening 档同一事实，不在这里分叉）。
                    # 段行状态推回 pending 与删待办在替换作业收尾做——这里只同步
                    # 落图，与尾帧换图同一条纪律：词还在时用户看到的段词与新图对不上。
                    if decision != step_machine.DECISION_SUBMIT_SEGMENT_FIRSTFRAME:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办需要 "
                            "decision=submit_segment_firstframe。")
                    if revisions:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办不接受 revisions。")
                    if frames is not None:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办不接受 frames。")
                    if video_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办不接受 video_asset_id。")
                    if start_asset_id is not None or end_asset_id is not None:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办只收 asset_id，"
                            "开场首帧/全片尾帧走 director_start_image。")
                    submitted_first = str(asset_id or "").strip()
                    if not submitted_first:
                        raise FrameInvalid(
                            "director_segment_firstframe 待办必须带 asset_id。")
                    number = target.segment_index
                    if number is None:
                        raise FrameInvalid(
                            "这条 director_segment_firstframe 待办缺段号，无法核对。")
                    if not is_director_mode(current.brief.mode):
                        raise RouteMismatch(
                            "只有导演台会话有段首帧图槽。")
                    from ..director import cache as _cache
                    from ..director import cascade as _cascade_first
                    from ..director.aspect import image_size
                    from ..director.aspect_flow import segment_still_aspect_message
                    from ..director.firstframe import record_first_frame_image
                    from ..director.pack import START_STEM as _START_STEM_FIRST
                    from ..director.planning import plan_path as _plan_path_first
                    from ..director.planning import read_plan_json as _read_plan_first
                    from ..ui.wizard_director import store_director_still as _store_first

                    directory = self.store.session_directory(session_id)
                    try:
                        _plan_first = _read_plan_first(_plan_path_first(directory))
                    except (OSError, ValueError) as exc:
                        raise FrameInvalid(
                            f"导演台段表读不回来，无法换首帧图：{exc}") from exc
                    segment_types_first = {
                        int(seg.index): str(seg.type) for seg in _plan_first.segments}
                    seg_type_first = segment_types_first.get(int(number))
                    if seg_type_first is None:
                        raise FrameInvalid(f"会话里没有第 {number} 段。")
                    mode_first = str(_plan_first.mode)
                    try:
                        affected_first = _cascade_first.i2v_image_swap_segment_first_frame(
                            segment_types_first, segment=int(number), mode=mode_first)
                    except ValueError as exc:
                        raise FrameInvalid(str(exc)) from exc
                    swapped_first = _cascade_first.i2v_image_swap_derived(
                        directory, affected_first,
                        segment_types=segment_types_first, mode=mode_first)
                    # 画幅核对与段首图同口径（#379 US18）：超差要显式确认，
                    # 否则 409 点名段号；确认了把警告落 reason。判据同一份。
                    image_path_first = self.store.resolve_image_asset(
                        session_id, submitted_first)
                    mismatch_first = segment_still_aspect_message(
                        mode_first,
                        actual_size=image_size(image_path_first),
                        declared=self._director_film_size(current.brief))
                    if mismatch_first:
                        mismatch_first = (
                            f"第 {number} 段首帧图的画幅与成片画幅不符："
                            f"{mismatch_first}")
                        if not confirm_aspect_mismatch:
                            raise AspectMismatchUnconfirmed(mismatch_first)
                    # 先校验后删（``i2v_image_swap_rerun`` 同一纪律）：目录越界
                    # 此刻抛错，一个词文件都没动。删除面在替换作业里一次做完。
                    _cache.assert_files_inside(
                        directory, swapped_first, what="会话目录")
                    stored_first = _store_first(
                        image_path_first, directory, _START_STEM_FIRST,
                        segment=int(number))
                    # 路径记进本段首帧词 sidecar（#158）：步进机的「图在不在」判据
                    # 读这一字段（``_director_segment_step``），不记则换图后步进机
                    # 以为没图、重挂段图待办，与本支「已交图」这件事实自相矛盾。
                    # 第 1 段没有首帧词 sidecar（``record_first_frame_image`` 会为
                    # 它新写一份孤儿 sidecar）——按段写词工厂段号 >1 才记，见
                    # ``i2v_image_swap_derived`` 同一条段号线。
                    if int(number) > 1:
                        record_first_frame_image(
                            directory, int(number), stored_first)
                    holder["reason"] = mismatch_first or ""
                    holder["number"] = int(number)
                    holder["swap_segments"] = list(affected_first)
                    holder["swap_slot"] = (
                        "opening" if int(number) == 1 else "segment_first")
                    recorded_decision = (
                        step_machine.DECISION_SUBMIT_SEGMENT_FIRSTFRAME)
                elif target.kind in (
                        step_machine.ACTION_MAINSTREAM_SHOT_REVIEW,
                        step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW):
                    # 新主干检查点裁定（#407）。approve 时先复核已落盘的 QC 报告：
                    # 有阻断项即 422 QCBlocked——阻断项不论分数拦截（ADR 0045 决定
                    # 6），分数再高也过不了这一关。复核结果不写回报告（报告是事实，
                    # 裁定是事实的门卫，两件事一个字节都不共用）。
                    # revise 只重写被点名的镜：意见文本里点名镜号（第N镜），写入
                    # holder 交续段 job 按镜重写；没有点名则整表重写时须逐镜点名
                    # （空意见不许静默变成「全改」，那等于没返工）。镜头审
                    # （#450）与词终审共用这套点名解析，但执行面分两岔：镜头审
                    # 改 shot_table 行并复算 PRE、仍挂镜头表审；词终审才重写
                    # per_shot_prompts，两岔在续段线程体按 gate 分流。
                    kind_name = target.kind
                    if decision not in step_machine.MAINSTREAM_CHECKPOINT_DECISIONS:
                        raise FrameInvalid(
                            f"{kind_name} 待办需要 decision=approve 或 revise。")
                    if frames is not None or video_asset_id is not None:
                        raise FrameInvalid(
                            f"{kind_name} 待办不接受 frames/video_asset_id。")
                    if (asset_id is not None or start_asset_id is not None
                            or end_asset_id is not None):
                        raise FrameInvalid(
                            f"{kind_name} 待办不交图：这里只裁定文本。")
                    # 详情快照不带 stage_state（INV-1）：QC 报告只活在会话文件里，
                    # 锁内从会话状态读（与定稿出路读 settled_session 同一条路）。
                    _qc_session = load_session(
                        self.store.session_directory(session_id))
                    _qc_state = (
                        dict(_qc_session.stage_state) if _qc_session else {})
                    reports = dict(_qc_state.get("qc_reports") or {})
                    gate = ("pre" if target.kind
                            == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW
                            else "post")
                    report = reports.get(gate) or {}
                    if decision == step_machine.DECISION_APPROVE:
                        if revisions:
                            raise FrameInvalid(
                                "检查点通过不接受 revisions：要改请选 revise。")
                        # 镜头审与词终审同一口径（2026-12-19 重做动作判据后补）：
                        # 批准前按当前镜头表现算 PRE，不读落盘旧报告——判定代码
                        # 修好后，旧会话盘面仍存着旧规则报出的 missing_action，
                        # 只读旧报告等于让过期误报永久拦死已经合法的会话。
                        if (_qc_session is not None
                                and target.kind
                                == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW):
                            _record_fresh_pre_report(
                                _qc_state,
                                str(_qc_state.get("shot_table") or ""))
                            reports = dict(_qc_state.get("qc_reports") or {})
                            report = reports.get(gate) or {}
                        # 词终审判定按**当前**词面重算 POST/SEQUENCE，不读历史
                        # qc_reports 快照：判定代码修过（如 2026-12-16 终态/
                        # 序列误报收窄）后，旧会话盘面仍存着旧规则落下的阻断项；
                        # 只读旧报告等于让过期规则永久拦死已经合法的会话。
                        if (_qc_session is not None
                                and target.kind
                                == step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW):
                            _before_prompts = list(
                                _qc_state.get("per_shot_prompts") or [])
                            reports = self._fresh_prompt_review_reports(
                                _qc_session, _qc_state)
                            report = reports.get(gate) or {}
                            # 复算入口给存量逐镜词补锁句后，审批通过时必须把修复
                            # 结果随裁定同一笔写回 state，并在本函数外层补写
                            # shots/shot-NN.md；否则盘面仍是旧词、下次复算重复缺句
                            # （#455：第 9 镜 ``## `` 节头漏注入现场）。
                            if _qc_state.get(
                                    "per_shot_prompts") != _before_prompts:
                                stage_state = _qc_state
                                holder["prompt_locks_repaired"] = list(
                                    _qc_state.get("per_shot_prompts") or [])
                        blocking = [
                            i for i in (report.get("issues") or [])
                            if i.get("blocking")]
                        # 镜头审看 PRE 门，词终审必须 POST 与 SEQUENCE 两门都净：
                        # SEQUENCE 不净时拼装必然拼错，与阻断项同级拦截。
                        if target.kind == step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW:
                            seq = reports.get("sequence") or {}
                            blocking += [
                                i for i in (seq.get("issues") or [])
                                if i.get("code") == "sequence_drift"]
                        if blocking:
                            detail = "；".join(
                                f"第 {i.get('shot')} 镜（{i.get('code')}）："
                                f"{i.get('message')}" for i in blocking)
                            raise QCBlocked(
                                f"QC 阻断项未清，不能通过：{detail}"
                                "——先提修改意见返工被点名镜，阻断项不论分数。")
                        recorded_decision = step_machine.DECISION_APPROVE
                        holder["mainstream_gate"] = gate
                    else:
                        if not revisions:
                            raise FrameInvalid(
                                "检查点修订至少要给一条意见，点名要改的镜"
                                "（如「第 2 镜：…」），系统只重写被点名的镜。")
                        import re as _re_mainstream

                        from ..user_revisions import (
                            classify_frame_redo,
                            classify_shot_frame_redo,
                        )

                        named: list[int] = []
                        redo_targets: set[str] = set()
                        # 逐镜首帧重出（base I2VA，一轮只一镜）：单独一格，不与 FL2VA
                        # 整包单帧重出混走同一执行面，免得两套合并口互相猜。
                        shot_frame_redos: set[int] = set()
                        for revision in revisions:
                            text = str(revision.get("text") or "")
                            shot_redo = classify_shot_frame_redo(text)
                            if shot_redo is not None:
                                # 先分流：旧分类器会把「首帧」两字认成整包首帧重出，
                                # 随后撞上「点名＋单帧」混轮拦截，导致这一入口不可达。
                                shot_frame_redos.add(shot_redo)
                                continue
                            shot_hits = [
                                int(hit.group(1))
                                for hit in _re_mainstream.finditer(
                                    r"第\s*(\d+)\s*镜", text)]
                            named.extend(shot_hits)
                            redo = classify_frame_redo(text)
                            # 同一条意见两档同点（#422）：镜级点名走逐镜返工、单帧重出走
                            # 帧节点重出，是两个执行面——混在一条文本里时续段无从知道先走
                            # 哪边，静默挑一边等于吞掉另一边，所以大声拒绝让用户拆成两轮。
                            if redo and shot_hits:
                                raise FrameInvalid(
                                    "同一条意见不能同时点名第N镜与单帧重出"
                                    "（如「第 1 镜尾帧重出」）：请拆成两轮分别提交——"
                                    "点名镜走逐镜返工，单帧重出只写要重出的那一帧。")
                            if redo:
                                redo_targets.add(redo)
                        # 一轮多条分别命中首/尾（#422）：合并口只准换一帧，两帧都点名那是
                        # 整包重出的语义，在这里替用户挑一帧等于吞掉另一帧的意见。
                        if len(redo_targets) > 1:
                            raise FrameInvalid(
                                "一轮只能单帧定向重出其中一帧：本轮同时命中首帧与尾帧，"
                                "请拆成两轮各重出一帧（双帧整包重出请走画面层整包修订）。")
                        if redo_targets and named:
                            # 镜点名与帧重出分属不同文本（#422）：一轮续段只有一个执行面，
                            # 混着提交同样无法同走——与同条文本同口径拒绝，不静默丢任一边。
                            raise FrameInvalid(
                                "同一轮不能同时点名第N镜与单帧重出：本轮已混入点名镜的意见，"
                                "请只提交单帧重出意见，镜级返工下一轮再提。")
                        if redo_targets:
                            # 整片根帧词单帧重出（#422 / #452）：允许面按路线矩阵现取
                            # （base FL2VA/L2VA、导演台 i2v/fl2v），不再只认
                            # ``brief.variant == FL2VA``——导演台 variant 是 T2VA 占位，
                            # 照读会把 i2v/fl2v 的根帧词改词入口整条拒掉。决议入口同步
                            # 拒不合路线的帧，不等异步 job 才炸成一轮失败。
                            allowed_redo = root_frame_redo_frames(current.brief)
                            labels_redo = {"first": "首帧", "last": "尾帧"}
                            if not allowed_redo:
                                raise FrameInvalid(
                                    "单帧定向重出只对产整片根帧词的会话开放："
                                    f"当前路线/变体 {current.brief.mode}/"
                                    f"{current.brief.variant!r} 没有整片根帧词可重出。")
                            unsupported = sorted(redo_targets - set(allowed_redo))
                            if unsupported:
                                raise FrameInvalid(
                                    "本轮点名的帧不在当前会话的整片根帧词里："
                                    + "、".join(
                                        labels_redo.get(name, name)
                                        for name in unsupported)
                                    + "重出不可用；当前可单帧重出的帧是 "
                                    + "、".join(
                                        labels_redo.get(name, name)
                                        for name in allowed_redo)
                                    + "。")
                        if shot_frame_redos:
                            # 只对 base I2VA 的镜头审开放：其他变体没有逐镜首帧词，
                            # 放进来只会在续段里找不到目标镜才炸成一轮失败（422 要
                            # 在决议入口同步拒）。
                            if (target.kind
                                    != step_machine.ACTION_MAINSTREAM_SHOT_REVIEW
                                    or not route_emits_per_shot_first_frames(
                                        current.brief)):
                                raise FrameInvalid(
                                    "「第 N 镜首帧重出」只对 base I2VA 的镜头审"
                                    "（判定前）开放：当前待办或会话变体不支持逐镜"
                                    "首帧词重出。")
                            if len(shot_frame_redos) > 1:
                                raise FrameInvalid(
                                    "一轮只能重出一镜的首帧提示词：本轮点名了多镜"
                                    "（第 "
                                    + "、".join(str(n) for n in sorted(shot_frame_redos))
                                    + " 镜），请拆成多轮各重出一镜。")
                            if named or redo_targets:
                                raise FrameInvalid(
                                    "同一轮不能同时点名第N镜/单帧重出与「第N镜首帧"
                                    "重出」：本入口只重出目标镜首帧词，其余镜不动，"
                                    "请拆成多轮分别提交。")
                        holder["mainstream_shots"] = sorted(set(named))
                        if shot_frame_redos:
                            holder["mainstream_shot_frame_redos"] = sorted(
                                shot_frame_redos)
                        if redo_targets:
                            # 单帧档位经 holder 交续段执行（#422）：执行侧只读这一格，
                            # 不在线程体里重判一遍文本——判据两处各写一份迟早飘成两个口径。
                            holder["mainstream_frame_redo"] = next(iter(redo_targets))
                        holder["mainstream_gate"] = gate
                        holder["mainstream_revisions"] = list(revisions or [])
                        recorded_decision = step_machine.DECISION_REVISE
                elif target.kind == step_machine.ACTION_DIRECTOR_DELIVERY:
                    # 交付归档（D8 §12 / #266）：成片 mp4 + 最终包 zip，两个都必填。
                    # 两条校验在**这里**同步跑（AC 要 422，不能等异步 job）：包段数
                    # 与计划一致、成片宽高走 ``final_film_verdict``。``deliver`` 自己
                    # 只查成片存在与包段数，不查宽高——漏调那道判据就是静默放行。
                    if decision != step_machine.DECISION_SUBMIT_DELIVERY:
                        raise FrameInvalid(
                            "director_delivery 待办需要 decision=submit_delivery。")
                    if revisions:
                        raise FrameInvalid(
                            "director_delivery 待办不接受 revisions。")
                    if frames is not None or asset_id is not None:
                        raise FrameInvalid(
                            "director_delivery 待办不接受 frames/asset_id；"
                            "请用 video_asset_id 与 pack_asset_id。")
                    if start_asset_id is not None or end_asset_id is not None:
                        raise FrameInvalid(
                            "director_delivery 待办不接受 start_asset_id/"
                            "end_asset_id。")
                    submitted_video = str(video_asset_id or "").strip()
                    submitted_pack = str(pack_asset_id or "").strip()
                    if not submitted_video or not submitted_pack:
                        raise FrameInvalid(
                            "director_delivery 待办必须同时带 video_asset_id"
                            "（成片 mp4）与 pack_asset_id（最终包 zip）。")
                    video_resource = self.store.resolve_video_asset(
                        session_id, submitted_video)
                    pack_resource = self.store.resolve_pack_asset(
                        session_id, submitted_pack)
                    # 同步校验一：最终包能安全解、段数与计划一致（不归档）。
                    self._validate_delivery_pack(
                        session_id, pack_resource.path)
                    # 同步校验二：成片宽高。t2v 没有画布判据，直接放行。
                    self._validate_final_film(current, video_resource.path)
                    holder["video_asset_id"] = submitted_video
                    holder["pack_asset_id"] = submitted_pack
                    recorded_decision = step_machine.DECISION_SUBMIT_DELIVERY
                else:
                    raise FrameInvalid(f"不认识的人工待办类型：{target.kind}")
                holder["decision"] = recorded_decision

                resolved_update: dict[str, Any] = {
                    "status": "resolved", "decision": recorded_decision,
                    "resolved_at": now,
                    "revisions": recorded_revisions,
                }
                if "reason" in holder:
                    # 画幅警告落在待办上（D8 §7.2 的「有地方可读」）：决议响应是
                    # ``JobSummary``，不给它长一个只服务导演台的字段。键在≠值
                    # 非空：段图交回且画幅相符时 holder 给空串，作用是清掉挂卡
                    # 时「先图后词闸未通过」的点名文案（#428）——交图后该句已
                    # 不成立，留着会让已决议待办读起来像还有警告。无键时**不
                    # 动** reason，段被拒/校对差异那几类的历史文本原样保留。
                    resolved_update["reason"] = holder["reason"]
                for key in ("start_asset_id", "end_asset_id",
                            "video_asset_id", "pack_asset_id"):
                    # 图槽与交付槽标识与事件同一份来源：快照与重放读到的必须是这些 id。
                    if holder.get(key):
                        resolved_update[key] = holder[key]
                items = [
                    (item.model_copy(update=resolved_update).model_dump(mode="json")
                     if item.item_id == item_id
                     else item.model_dump(mode="json"))
                    for item in current.action_items
                ]
                if new_item is not None:
                    items.append(new_item.model_dump(mode="json"))
                changes: dict[str, Any] = {"action_items": items}
                if new_item is not None:
                    # 帧链通过审查：会话停在原地等第二道待办，不写成 running。
                    changes["status"] = step_machine.STATUS_AWAITING_HUMAN
                else:
                    changes["status"] = step_machine.STATUS_RUNNING
                    if job is None:
                        # 只有帧闸门分支不建任务，而它走的是上面那条 if。
                        raise RuntimeError("内部不一致：非帧闸门分支没有任务")
                    changes["jobs"] = _upsert_job(
                        current.jobs, _job_dict(job))
                if stage_state is not None:
                    changes["stage_state"] = stage_state
                if "segments" in holder:
                    # 段视频回交：段状态在这一笔里落到 validating（视频素材 id 一并记）。
                    changes["segments"] = holder["segments"]
                if "asset_ledger" in holder:
                    # 素材图回交：台账条目记下「刚交的那张待校对图」，与决议同一笔落盘。
                    changes["asset_ledger"] = holder["asset_ledger"]
                if (decision == step_machine.DECISION_REVISE
                        and not firstframe_review
                        and branch not in (_BRANCH_MAINSTREAM_SHOT_REVIEW,
                                           _BRANCH_MAINSTREAM_PROMPT_REVIEW)):
                    # 累积语义只住 user_revisions.py（begin_round + record_user_revision）；
                    # 这里不另造轮次号，也不改清单形状。段首帧词是**按段**台账（#381），
                    # 已经在上面的分支里写进 firstframe-revisions.json，不能再往阶段 1
                    # 的整片修订清单里塞一份（键不同、生命周期也不同）。新主干返工
                    # （#407）同样排除：意见是「改第 N 镜」的定向台账，不是整片修订
                    # 清单——塞进整片清单会让下一次无关唤醒把旧意见当新意见再改一轮。
                    from ..user_revisions import record_user_revision

                    if stage_state is None:
                        session = load_session(self.store.session_directory(session_id))
                        if session is None:
                            raise RuntimeError(f"会话文件读不到：{session_id}")
                        stage_state = dict(session.stage_state)
                    for revision in revisions or []:
                        entries.append(record_user_revision(
                            stage_state, layer=revision["layer"],
                            text=revision["text"]))
                    changes["stage_state"] = stage_state
                return changes

            resolved_payload: dict[str, Any] = {
                "item_id": item_id,
                # 事件在 mutate 之前就要构造好（先写事件、后写快照），所以这里只能按
                # 预判出的分支给 decision。导演台首帧不用单列：它是**显式**的 decision
                # 取值（``submit_start_image``），与审查待办的 approve/revise 一样
                # 直接取请求里的值；只有靠载荷分型的三种交图才要按分支改名。
                "decision": (
                    step_machine.DECISION_SUBMIT_FRAMES
                    if branch == _BRANCH_FRAMES
                    else step_machine.DECISION_SUBMIT_VIDEO
                    if branch == _BRANCH_SEGMENT_VIDEO
                    # 校对四选与恢复原文都是**显式** decision 取值（#288 / #289 / #291），
                    # 与交图/放弃不同，不靠载荷分型——事件里照抄请求里的那一个词。
                    # 白名单只有 ``EXPLICIT_ASSET_DECISIONS`` 一份：这里漏一条，事件流
                    # 与重放就会把定稿出路记成 ``submit_image``（快照仍是对的）。
                    else decision
                    if decision in step_machine.EXPLICIT_ASSET_DECISIONS
                    else step_machine.DECISION_ABANDON_ASSET
                    if abandon
                    else step_machine.DECISION_SUBMIT_IMAGE
                    if branch == _BRANCH_ASSET_LOOP
                    else decision),
                "revisions": event_revisions,
            }
            if abandon:
                # 放弃的代价要进事件（#279 US10）：事后翻事件流的人也得看得出
                # 「这一格为什么没有图」，不能只剩一个 ``abandoned`` 状态值。
                resolved_payload["reason"] = _abandon_asset_note(abandon_name)
            if settles_facts:
                # 定稿出路的结果也进事件（#289）：快照落后时重放要能把
                # 「已按图补入 N 条」补回已决议的卡片（事件类型仍是十种闭合集合）。
                resolved_payload["reason"] = str(settle_preview.get("note") or "")
            if branch == _BRANCH_FRAMES and frame_hint:
                # 交帧的尺寸回执也随事件走（#368）：快照落后时重放要能把它补回来，
                # 否则刷新一次提示就静默消失。空串不写——没提示就是没有这个事实。
                resolved_payload["reason"] = frame_hint
            if frames is not None:
                # 帧槽载荷是用户输入的一部分（D4 §9）：重放与排障要看出用户当时
                # 选了哪两个素材。审查待办没有这一项，就不写空对象进事件。
                resolved_payload["frames"] = dict(frames)
            if video_asset_id is not None:
                # 段视频素材也是用户输入：重放要看出当时交的是哪一条。
                resolved_payload["video_asset_id"] = video_asset_id
            if asset_id is not None:
                # 素材图同理：交回的是哪一张，重放要看得出来。
                resolved_payload["asset_id"] = asset_id
            if start_asset_id is not None:
                # 导演台开场首帧（D8 §7.1）：两张图都是用户输入，重放要看得出。
                resolved_payload["start_asset_id"] = start_asset_id
            if end_asset_id is not None:
                resolved_payload["end_asset_id"] = end_asset_id
            if pack_asset_id is not None:
                # 最终包素材（D8 §12 / #266）：与成片 id 一起进事件，重放才重建得出
                # 「当时交的是哪一份包」。
                resolved_payload["pack_asset_id"] = pack_asset_id
            if confirm_aspect_mismatch:
                resolved_payload["confirm_aspect_mismatch"] = True
            events = [
                EventDraft("action_item.resolved", resolved_payload,
                           job_id=job.job_id if job else None),
            ]
            if job is not None:
                events.insert(0, EventDraft(
                    "job.started", {"kind": job.kind}, job_id=job.job_id))
            if gate_branch:
                # 新待办的 kind 必须与实际创建的那条一致：三道闸门各挂不同的卡，
                # 事件里写错 kind 会让重放把一条段图待办补成开场首帧。主流 fl2v
                # 批尾帧词（#430）挂的是 ``segment_video``（不是段图）——事件按
                # ``_decide`` 里实际挂的 ``new_item.kind`` 取，不在这里猜。
                # ``holder`` 在锁内 ``_decide`` 时被写：事件构造点在 ``mutate`` 之前
                # 拿不到锁内挂的卡——尾帧批挂 segment_video 的 kind 只能在这里按
                # 分支判据取（与 ``_decide`` 的尾帧批臂同一条线）；新卡字段全在
                # ``_decide`` 的投影里落盘，事件只是给重放一张 kind 名片，段号
                # 一并预演在 ``review_segment``（见下）。
                created_kind = (
                    step_machine.ACTION_FRAME_SUBMISSION
                    if branch == _BRANCH_FRAME_GATE
                    else step_machine.ACTION_SEGMENT_VIDEO
                    if tailframe_review
                    else step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE
                    if firstframe_review
                    else step_machine.ACTION_DIRECTOR_START_IMAGE)
                created_payload: dict[str, Any] = {
                    "item_id": created_item_id, "kind": created_kind}
                if ((firstframe_review or tailframe_review)
                        and review_segment is not None):
                    # 重放要靠段号把卡片放回第 N 段；缺了它，快照落后时那条段图
                    # 待办会变成「当前轮到的段」，用户可能把图交给错的段。
                    created_payload["segment_index"] = int(review_segment)
                events.append(EventDraft(
                    "action_item.created", created_payload, job_id=None))

            await asyncio.to_thread(
                self.store.mutate, session_id, _decide, events=events)
            if job is None:
                if idempotency_key and registry is not None:
                    await asyncio.to_thread(
                        registry.record, idempotency_key,
                        fingerprint=payload, response={})
                return None, False
            if holder.get("prompt_locks_repaired"):
                # 与 state 落盘分两步的只有产物文件：锁内不写盘（mutate 持有
                # 会话锁），裁定生效后在锁外把修复后的逐镜词重写为产物（#455）。
                await asyncio.to_thread(
                    self._write_per_shot_artifacts, session_id, job.job_id,
                    {"per_shot_prompts": holder["prompt_locks_repaired"]})
            self._started_at[job.job_id] = job.started_at
            await asyncio.to_thread(self._write_active_job, session_id, job.job_id, "")
            event = threading.Event()
            self._cancel_events[job.job_id] = event
            if reword:
                # 改词作业有**自己的执行入口**（#288）：它按 job kind 分派，不挤进
                # ``_run`` 的 ``_resume_step`` 判据——那条判据回答的是「续跑到哪一档」，
                # 不代表「这条任务要做什么」，塞进去会让「跨件改词」变成一个盘上事实
                # 说不清的落点。件号由锁内的 ``_decide`` 写进 holder。
                coroutine = self._run_asset_reword(
                    session_id, job.job_id, event, int(holder["number"]))
            elif restore:
                # 恢复原文与改词同形：自己的执行入口、件号来自锁内 ``_decide``。
                coroutine = self._run_asset_restore(
                    session_id, job.job_id, event, int(holder["number"]))
            elif firstframe_redo:
                # 段首帧词按段重出（#386）：与改词同形——自己的执行入口，段号由锁内
                # ``_decide`` 写进 holder；不挤进 ``_resume_step`` 的按盘判据。
                coroutine = self._run_director_firstframe_redo(
                    session_id, job.job_id, event, int(holder["number"]))
            elif tailframe_redo:
                # 段尾帧词按段重出（#431）：与首帧词重出同形——自己的执行入口，
                # 段号由锁内 ``_decide`` 写进 holder；不挤进 ``_resume_step`` 的按盘判据。
                coroutine = self._run_director_tailframe_redo(
                    session_id, job.job_id, event, int(holder["number"]))
            elif segment_tailframe:
                # 换段尾帧图（#431）：与 r2v 素材替换同形——自己的执行入口，段号与
                # 作废集由锁内 ``_decide`` 写进 holder，不挤进 ``_resume_step`` 的按盘判据。
                coroutine = self._run_image_swap(
                    session_id, job.job_id, event,
                    int(holder.get("number") or 0),
                    tuple(int(s) for s in holder.get("swap_segments") or ()))
            elif segment_firstframe:
                # 换段首帧图（#429）：与尾帧换图共用同一执行面（``_run_image_swap``），
                # 段号与作废集（只本段）由锁内 ``_decide`` 写进 holder，槽位名随
                # holder 进收尾文案，不挤进 ``_resume_step`` 的按盘判据。
                coroutine = self._run_image_swap(
                    session_id, job.job_id, event,
                    int(holder.get("number") or 0),
                    tuple(int(s) for s in holder.get("swap_segments") or ()),
                    str(holder.get("swap_slot") or "segment_first"))
            elif branch in (_BRANCH_MAINSTREAM_SHOT_REVIEW,
                            _BRANCH_MAINSTREAM_PROMPT_REVIEW):
                # 新主干续段（#407）：与改词同形——门名与被点名镜号由锁内
                # ``_decide`` 写进 holder，续段 job 按它执行（写词续段 / 定向返工 /
                # 终审收尾），不挤进 ``_run`` 的步进判据。
                coroutine = self._run_mainstream_continue(
                    session_id, job.job_id, event,
                    str(holder.get("mainstream_gate") or ""),
                    str(holder.get("decision") or decision or ""),
                    list(holder.get("mainstream_shots") or []),
                    list(holder.get("mainstream_revisions") or []),
                    # 帧重出档位（#422）：与镜号同源从 holder 读，启动点是唯一的透传面。
                    str(holder.get("mainstream_frame_redo") or ""),
                    # 逐镜首帧重出镜号（base I2VA）：和镜号同源，只经 holder 交给续段。
                    list(holder.get("mainstream_shot_frame_redos") or []))
            elif branch in (_BRANCH_SEGMENT_VIDEO, _BRANCH_ASSET_LOOP,
                          _BRANCH_ASSET_EXTRA,
                          _BRANCH_DIRECTOR_START_IMAGE,
                          _BRANCH_DIRECTOR_SEGMENT_IMAGE,
                          _BRANCH_DIRECTOR_DELIVERY):
                # 段校验、素材循环与导演台开场首帧都走通用分派（``_run`` 按持久化
                # 事实决定跑哪一步）：交完首帧后的下一步是导演台阶段 2（规划 + 写段），
                # 不是修订重跑阶段 1。三处各写一份子步骤判定会长出两套口径。
                coroutine = self._run(session_id, job.job_id, event)
            else:
                coroutine = self._run_decision(
                    session_id, job.job_id, event, holder["decision"], entries)
            self._tasks[job.job_id] = asyncio.create_task(coroutine)
            if idempotency_key and registry is not None:
                await asyncio.to_thread(
                    registry.record, idempotency_key,
                    fingerprint=payload, response=_job_dict(job))
            return job, False

    def _resolve_branch(self, session_id: str, item_id: str,
                        decision: str | None,
                        frames: dict[str, str] | None) -> str:
        """这次 resolve 走向哪条分支（只读预判；真正的判定在 ``_decide`` 里）。

        预判只依赖两个**建好后不再改写**的事实：待办 kind 与会话变体。所以先在锁外
        读一次不会与并发决议打架；待办是否仍 pending 由锁内的 ``_decide`` 兜底。
        """
        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            return _BRANCH_REVIEW
        target = next(
            (item for item in session.action_items
             if str(item.get("item_id")) == item_id), None)
        if target is None:
            return _BRANCH_REVIEW
        kind = str(target.get("kind"))
        if kind == step_machine.ACTION_SEGMENT_VIDEO:
            return _BRANCH_SEGMENT_VIDEO
        if kind == step_machine.ACTION_FRAME_SUBMISSION:
            # legacy（#445 核查）：现行八路线无生产者（旧 base 帧链会话 pending 卡）。
            return _BRANCH_FRAMES
        if kind == step_machine.ACTION_ASSET_IMAGE:
            return _BRANCH_ASSET_LOOP
        if kind == step_machine.ACTION_ASSET_EXTRA:
            return _BRANCH_ASSET_EXTRA
        if kind == step_machine.ACTION_DIRECTOR_START_IMAGE:
            return _BRANCH_DIRECTOR_START_IMAGE
        if kind == step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE:
            return _BRANCH_DIRECTOR_SEGMENT_IMAGE
        if kind == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW:
            return _BRANCH_DIRECTOR_FIRSTFRAME_REVIEW
        if kind == step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW:
            return _BRANCH_DIRECTOR_TAILFRAME_REVIEW
        if kind == step_machine.ACTION_DIRECTOR_SEGMENT_TAILFRAME:
            return _BRANCH_DIRECTOR_SEGMENT_TAILFRAME
        if kind == step_machine.ACTION_DIRECTOR_SEGMENT_FIRSTFRAME:
            return _BRANCH_DIRECTOR_SEGMENT_FIRSTFRAME
        if kind == step_machine.ACTION_DIRECTOR_DELIVERY:
            return _BRANCH_DIRECTOR_DELIVERY
        if kind == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW:
            return _BRANCH_MAINSTREAM_SHOT_REVIEW
        if kind == step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW:
            return _BRANCH_MAINSTREAM_PROMPT_REVIEW
        if (kind == step_machine.ACTION_STAGE1_REVIEW
                and decision == step_machine.DECISION_APPROVE):
            # 走素材台账的路线通过审查先走素材循环（D7 §5.3 / #268）：ref 与导演台
            # r2v 的参考素材要逐件出词、交图、校对，跑完才轮到阶段 2（r2v 是规划）。
            # 现行八路线里 ``stage1_review`` 只由 ref 收尾产出——ref 在这里走上一支
            # 进素材循环，下面两行是旧链兼容（legacy #445）：旧 base 帧链与旧导演台
            # 会话的已挂 ``stage1_review`` 卡才按帧判据分去帧闸门／开场首帧闸门。
            if route_uses_asset_ledger(session.brief):
                return _BRANCH_ASSET_LOOP
            # 判据只有一份（D8 §6.4）：base 的旧帧链与导演台旧会话从这里分流，
            # 只是落到不同的待办 kind（现行帧词路线改在阶段 1 收首帧词）。
            if step_machine.needs_frame_submission_for_brief(session.brief):
                return (_BRANCH_DIRECTOR_START_GATE
                        if session.brief.is_director else _BRANCH_FRAME_GATE)
        return _BRANCH_REVIEW

    def _action_item_segment_index(
        self, session_id: str, item_id: str,
    ) -> int | None:
        """锁外只读预演：这条待办属于第几段（#386 的审批事件要带段号）。

        只用于**构造事件载荷**；权威段号仍由锁内的 ``_decide`` 从刚读到的那条待办上
        取。待办建好后 kind 与段号都不再改写，所以这里读到的一定是同一个值。
        读不到会话/待办返回 ``None``，事件就只带 kind（不让一次预演出错把决议打红）。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            return None
        target = next(
            (item for item in session.action_items
             if str(item.get("item_id")) == item_id), None)
        if target is None or target.get("segment_index") is None:
            return None
        return int(target["segment_index"])

    def _frame_hint_preview(
        self, session_id: str, frames: Mapping[str, str] | None,
    ) -> str:
        """交帧的尺寸回执，锁外只读预演（#368）。

        为什么要预演：决议事件在 ``mutate`` 之前就要构造好（先写事件、后写快照），
        而权威的素材校验在锁内 ``_decide`` 里；回执因此要在**这里**先算一次。两边用
        同一份 ``_frame_canvas_hint``，判据与文案不会分家。

        **预演绝不报错**：素材 id 归属校验、素材不存在、读图失败——任何一步出错都只是
        「这次没有提示」（返回空串）。提示是附言，不是闸门；锁内那份也只读已经校验
        通过的文件，所以真正的拒绝仍只发生在 ``_decide``。
        """
        if not frames:
            return ""
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            return ""
        paths: dict[str, Path] = {}
        for role in ("first", "last"):
            asset_id = str(frames.get(role) or "").strip()
            if not asset_id:
                continue
            try:
                paths[role] = self.store.resolve_frame_asset(session_id, asset_id)
            except WorkbenchError:
                # 归属/存在/类型不合格：让锁内 ``_decide`` 回那条 422，答案口径不在这里。
                continue
        return _frame_canvas_hint(session.brief, paths)

    def _abandon_preview(self, session_id: str, item_id: str) -> tuple[str, str]:
        """放弃一件的只读预判：``(这一件的语义名, 放弃之后那个任务的 kind)``。

        为什么要预判：任务对象在 ``_decide`` 跑起来之前就建好了（事件要用它的 id），
        而放弃之后可能是「出下一件的词」也可能是「进阶段 2」——记成 ``asset_loop``
        却实际跑阶段 2，任务列表里就是一条假记录。判据与 ``_finish_asset_proofread``
        同源（``_asset_step_of``），只在磁盘快照上先把这一件标掉。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            return ("", JOB_KIND_ASSET_LOOP)
        target = next(
            (item for item in session.action_items
             if str(item.get("item_id")) == item_id), None)
        number = target.get("asset_index") if target is not None else None
        ledger = [dict(entry) for entry in session.asset_ledger]
        name = ""
        for entry in ledger:
            if (str(entry.get("kind")) != KIND_PICTURE
                    or number is None or int(entry.get("number", 0)) != int(number)):
                continue
            name = str(entry.get("name") or "")
            entry["status"] = ASSET_LEDGER_STATUS_ABANDONED
        return (name, JOB_KIND_ASSET_LOOP
                if _asset_step_of(ledger)[0] != ASSET_STEP_DONE else "advance")

    def _image_facts_preview(self, session: Any, session_id: str, number: int,
                             conclusion: Mapping[str, Any] | None, *,
                             apply_deviations: bool) -> dict[str, Any]:
        """这一件定稿时素材画面事实会变成什么（#289）：合并结果 + sha256 + 语义名。

        生图词**不参与合并**：唯一会变的是素材画面事实，词只作为「没有既有描述时的
        底本」被读进来（``workbench_store.parse_asset_prompt`` 剥掉产物头部）。
        """
        from ..asset_proofread import proofread_rows

        entry = next(
            (row for row in session.asset_ledger
             if str(row.get("kind")) == KIND_PICTURE
             and int(row.get("number", 0)) == int(number)), None)
        if entry is None:
            raise AssetImageInvalid(f"素材台账里没有第 {number} 件参考素材。")
        submitted = str(entry.get(ASSET_PROOFREAD_KEY) or "").strip()
        # 校对不通过的这一轮已经把「待校对」标记收回去了（``_settle_asset``），台账上
        # 留下的是这一行最后试过的那张图（``asset_id``）：定稿的底本就是它。
        submitted = submitted or str(entry.get("asset_id") or "").strip()
        if not submitted:
            raise AssetImageInvalid(
                f"第 {number} 件还没有交过图，没有可以定稿的校对结论。")
        path = self.store.resolve_image_asset(session_id, submitted)
        name = str(entry.get("name") or "")
        text = (self.store.session_directory(session_id)
                / asset_prompt_name(number)).read_text(encoding="utf-8")
        records = proofread_rows(dict(session.stage_state))
        previous_row = records.get(name)
        previous = (str(previous_row.get("description") or "")
                    if isinstance(previous_row, Mapping) else "")
        return {
            "number": int(number), "name": name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "result": _merge_image_facts(
                previous, parse_asset_prompt(text), name, conclusion,
                apply_deviations=apply_deviations),
        }

    def _settle_preview(self, session_id: str, item_id: str,
                        decision: str) -> tuple[dict[str, Any], str]:
        """「按图改文案／保留原描述」的只读预演：合并结果 + 下一个任务的 kind（#289）。

        为什么在锁外先算一遍：事件要在 ``mutate`` 之前构造好，而定稿的去向（继续出
        下一件的词 / 直接进补交口或阶段 2）决定任务 kind 的记法。决议本身在锁内由
        同一份预览落盘：会话此刻停在人工待办上、没有别的写者，预演与实际落盘看到
        的是同一份盘面（``_abandon_preview`` 同一取舍）。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        target = next(
            (item for item in session.action_items
             if str(item.get("item_id")) == item_id), None)
        number = int((target or {}).get("asset_index") or 0)
        if not number:
            raise AssetImageInvalid(f"这条待办缺件号，无法定稿：{item_id}")
        raw = (target or {}).get("proofread")
        apply_deviations = decision == step_machine.DECISION_ACCEPT_IMAGE_FACTS
        payload = self._image_facts_preview(
            session, session_id, number,
            dict(raw) if isinstance(raw, Mapping) else None,
            apply_deviations=apply_deviations)
        payload["note"] = _image_facts_note(
            payload["result"], apply_deviations=apply_deviations)
        ledger = _settle_asset(
            [dict(row) for row in session.asset_ledger], number, True)
        return payload, (JOB_KIND_ASSET_LOOP
                         if _asset_step_of(ledger)[0] != ASSET_STEP_DONE else "advance")

    def _director_frame_tolerance(self) -> int | None:
        """配置里的帧容差；拿不到就交 ``None`` 给 companion 用代码默认值。

        容差是**用户旋钮**（``config/agent.yaml``），代码默认值住在 companion 一处；
        测试的 runtime 桩可能没有这一项，缺了不该让判帧整条挂掉。
        """
        getter = getattr(self.config, "director_frame_tolerance", None)
        if getter is None:
            return None
        try:
            return int(getter())
        except (TypeError, ValueError):
            return None

    def _judge_director_segment_video(
        self, session_id: str, number: int, video_path: Path,
    ) -> tuple[int, Any]:
        """同步判一段导演台成片视频（D8 §10 / #264）：**唯一判据**是 companion。

        返回 ``(实际帧数, verdict)``。读不出 → ``video_unreadable``（不判 0 帧）；
        帧数不合任何合法导出形态 → ``frame_mismatch``（AC 点名「请确认贴的是本段成片」）。
        合并导出（前 N 段/整片）与单段导出都由 ``judge_video_evidence`` 认。
        """
        from ..director import cache, companion
        from ..director.planning import plan_path, read_plan_json

        directory = self.store.session_directory(session_id)
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise SegmentVideoInvalid(
                f"导演台段表读不回来，无法判帧：{exc}") from exc
        segment = next(
            (item for item in plan.segments if item.index == int(number)), None)
        if segment is None:
            raise SegmentVideoInvalid(f"段表里找不到第 {number} 段。")
        try:
            actual = cache.actual_frames(video_path)
        except ValueError as exc:
            # 读不出与「不是这一段」是两种结论（``actual_frames`` 的同一取舍）。
            raise VideoUnreadable(str(exc)) from exc
        verdict = companion.judge_video_evidence(
            segment, actual_frames=actual, plan=plan,
            tolerance=self._director_frame_tolerance())
        if not verdict.passed:
            message = verdict.message
            # AC 要求文案点名这一句；judge 对「不是本段」的几支已经写了，帧数不等
            # 那一支没有——在这里补齐，不另写一份判据。
            if "请确认贴的是本段成片" not in message:
                message = f"{message} 请确认贴的是本段成片。"
            raise FrameMismatch(message)
        return actual, verdict

    def _accept_director_start_image(
        self, session_id: str, current: Any, start_path: Path,
        end_path: Path | None, *, confirm: bool,
        end_only: bool = False,
    ) -> str:
        """收下开场首帧与全片尾帧并落到导演包认的位置（D8 spec §7）。

        画幅判据只有 ``precheck_message`` 一份：比例超差时**收下并警告**，但决议必须
        带 ``confirm_aspect_mismatch=True``——spec §7.2 不选「上传即 422」，因为用户
        可能就是要有意用这个比例。返回给人看的警告文本（比例相符时为空串）。

        落点与 CLI 同一个词干、同一个函数（``store_director_still``）：首帧进
        ``director/assets/01/start.*``，全片尾帧进 ``director/assets/film-end.*``
        ——后者**不进第 1 段目录**，否则会被当成第 1 段的终点画面。
        """
        from ..director.aspect import image_size
        from ..director.aspect_flow import precheck_message
        from ..director.pack import FILM_END_STEM, START_STEM
        from ..ui.wizard_director import store_director_still

        warning = ""
        size = image_size(start_path)
        declared = self._director_film_size(current.brief)
        # 读不出宽高（损坏/非图片）按「元信息缺失」放行：上传时的嗅探已经验过类型，
        # 这里再拦一次只会把一张坏图说成「比例不符」（同 ``aspect.image_size`` 的口径）。
        if size is not None and declared is not None:
            message = precheck_message(
                str(current.brief.director_mode), frame_canvas=size,
                declared=declared)
            if message:
                if not confirm:
                    raise AspectMismatchUnconfirmed(message)
                warning = message
        directory = self.store.session_directory(session_id)
        # ``end_only``（#431 全片终帧图换图）：只落全片终帧、绝不重写开场首帧——
        # 终帧档的 ``start_path`` 是新终帧图本身，误走 START_STEM 会把开场首帧
        # 冲掉（半径从末段扩散到开场段）。判据只认这一个开关，不按槽位字符串分叉。
        if not end_only:
            store_director_still(start_path, directory, START_STEM)
        if end_only:
            store_director_still(start_path, directory, FILM_END_STEM, segment=None)
        if end_path is not None:
            store_director_still(end_path, directory, FILM_END_STEM, segment=None)
        return warning

    def _director_film_size(self, brief: Any) -> tuple[int, int] | None:
        """成片画幅（宽, 高）：优先会话里选定的那一档，旧会话回落 ``director`` 节。

        与 CLI 的 ``film_settings`` 同一条读法（#161 / ADR 0028）：``Brief.canvases``
        里挂着成片画幅时以它为准；没有（旧会话或没选）才读配置。配置对象拿不到
        ``director_settings`` 时返回 ``None``（预检不可判就跳过，不猜一个画幅）。
        """
        from ..director.film_canvas import film_size_for

        film = film_size_for(brief)
        if film is not None:
            return film
        settings_fn = getattr(self.config, "director_settings", None)
        if settings_fn is None:
            return None
        settings = settings_fn()
        return int(settings.width), int(settings.height)

    def _ensure_director_start_image(self, session_id: str) -> None:
        """导演台 i2v/fl2v 起跑前的开场首帧闸门（D8 spec §7.3 / §15；#457）。

        只在「下一次会进阶段 2」的会话上判：刚建的会话先跑阶段 1，那时还没有首帧
        可言。是否要开场首帧从路线描述符的 ``requires_opening_still`` 读表，不再在
        这里拼 ``is_director`` 与模式字面量；判据复用打包器的那一份
        （``opening_start_still_missing``），扩展名偏好与落点目录不会与打包分家。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            return
        capability = route_capabilities(session.brief)
        if not capability.requires_opening_still:
            return
        from ..director.pack import opening_start_still_missing

        mode = session.brief.director_mode
        if self._resume_step(session_id) != step_machine.STEP_STAGE2:
            return
        missing = opening_start_still_missing(
            self.store.session_directory(session_id), mode)
        if missing is not None:
            raise StartImageRequired(
                f"{mode} 会话没有开场首帧：应放在 {missing}"
                "（接受 png/jpg/jpeg/webp）。导入导演台的包缺这张图会被插件直接拒绝。")


    def _validate_delivery_pack(self, session_id: str, pack_path: Path) -> None:
        """同步核对最终包：能安全解、含 ``timeline.json``、段数与计划一致（#266）。

        用 #263 的 ``extract_archive_zip`` 在临时目录解包，而不是直接读 zip 里的成员：
        解包器的路径判据（绝对路径 / ``..`` / 符号链接）只差这一处复用，另写一份
        读取就会让「包安全」这件事有两条口径。段数比的是**计划**的段数——计划是这次
        打包的依据，成交包里多一段少一段都说明它不属于本次交付。
        """
        import tempfile

        from ..director.pack import TIMELINE_FILENAME
        from ..director.planning import plan_path, read_plan_json
        from ..workbench_store import extract_archive_zip

        directory = self.store.session_directory(session_id)
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise ArchiveInvalid(
                f"导演台段表读不回来，无法核对最终包：{exc}") from exc
        with tempfile.TemporaryDirectory() as temp_dir:
            extract_archive_zip(pack_path, temp_dir)
            timeline_file = Path(temp_dir) / TIMELINE_FILENAME
            if not timeline_file.is_file():
                raise ArchiveInvalid(
                    f"最终包缺 {TIMELINE_FILENAME}：{pack_path}"
                    "（不是导演台导出的包？）")
            try:
                data = json.loads(timeline_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ArchiveInvalid(
                    f"最终包的 {TIMELINE_FILENAME} 读不出：{exc}") from exc
        rows = data.get("segments") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            raise ArchiveInvalid(
                f"最终包的 {TIMELINE_FILENAME} 缺 segments 数组（或为空）")
        if len(rows) != len(plan.segments):
            raise ArchiveInvalid(
                f"最终包段数 {len(rows)} 与计划 {len(plan.segments)} 段不一致："
                "段数变了说明这不是本次交付的那份包，比对与归档都不做")

    def _validate_final_film(self, current: Any, video_path: Path) -> None:
        """同步核对成片宽高：判据只走 ``final_film_verdict``（#266 / spec §12.3）。

        ``deliver`` **不查宽高**——它只查成片存在、初始包段数、比对与归档。漏调这道
        判据不会报错，只会把一条画幅不符的片子归档成「已交付」。``ask=None``：工作台
        没有交互入口，尺寸差一档时也按停止处理（与 CLI 的「没有入口就停」同一条）。
        """
        from ..director.aspect_flow import final_film_verdict

        ok, note = final_film_verdict(
            mode=str(current.brief.director_mode), video=video_path,
            brief=current.brief, session_created_at=str(current.created_at or ""),
            stage_state=current.stage_state_snapshot(), ask=None)
        if not ok:
            raise FinalFilmMismatch(
                note or "成片宽高与画布不符：没有归档最终包（未通过画幅核对）。")

    def get_job(self, session_id: str, job_id: str) -> JobSummary:
        detail = self.store.get_session(session_id)
        job = _find_job(detail.jobs, job_id)
        if job is None:
            raise JobNotFound(f"任务不存在：{job_id}")
        return job

    async def cancel(self, session_id: str, job_id: str) -> JobSummary:
        return await asyncio.to_thread(self._request_cancel, session_id, job_id)

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------

    async def _launch(self, session_id: str, job: JobSummary) -> None:
        """登记在跑标记并起后台任务。

        显式 ``advance`` 与长片阶段 2 后自动接上的分段规划共用这一处：两条路都要
        「先写 active-job、再登记取消事件、最后起任务」，抄第二份会漏掉其中一步。
        """
        self._started_at[job.job_id] = job.started_at
        await asyncio.to_thread(self._write_active_job, session_id, job.job_id, "")
        event = threading.Event()
        self._cancel_events[job.job_id] = event
        self._tasks[job.job_id] = asyncio.create_task(
            self._run(session_id, job.job_id, event))

    async def _run(self, session_id: str, job_id: str,
                   cancel_event: threading.Event) -> None:
        # 续跑落点由**已完成到哪**决定，不能一律从阶段 1 重进：#221 真实跑在阶段 2
        # 被网关卡住后强杀，重启再 advance 若回到阶段 1，只会重新开一个人工闸门
        # （阶段 1 已跑完、链已耗尽），阶段 2 永远走不到。
        step = await asyncio.to_thread(self._resume_step, session_id)
        # 点名落点的总闸（#417 第二道拒绝）：带落点的任务只许走阶段 1 步进。
        # 入口已判过一次（``_ensure_retry_node_in_chain``），但入口与执行之间的
        # 窗口里会话步进可能被另一条路径改写——执行器再判一次，判据不合就让
        # 任务失败收尾并点名原因，而不是无视落点、按默认步进静默跑下去：
        # 「点了从此节点重试、实际跑的是另一档」比失败本身更坏（已完成不重跑
        # 的承诺被悄悄打破）。放在 try 之外让它走收尾通道：_finish_failed 会
        # 照常落 job.failed 与会话 failed，detail 里是这句话本身。
        retry_node = self._retry_from.get(job_id, "")
        if retry_node and step != step_machine.STEP_STAGE1:
            logger.error(
                "点名重试落点 %r 与当前步进 %s 不匹配，拒绝静默执行：%s / %s",
                retry_node, step, session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id,
                RetryNodeNotInChain.code,
                f"点名的重试节点 {retry_node!r} 不适用于当前步进「{step}」："
                "本步进不支持按节点截断重试，请用普通推进续跑。")
            return
        # 三档返回的形状不同（阶段 1/2 是 state 字典，分段步骤是各自的结果字典）：
        # 用 Any 承接，分派处按 step 决定怎么消费。
        result: Any
        # ``segmenting`` 内部有三种子步骤（规划/写词/校验），按**已落盘的事实**决定。
        seg_step: tuple[str, int] = (SEGMENT_STEP_DONE, 0)
        try:
            if step == step_machine.STEP_STAGE2:
                result = await asyncio.to_thread(
                    self._execute_stage2, session_id, job_id, cancel_event)
            elif step == step_machine.STEP_ASSET_LOOP:
                asset_step, number = await asyncio.to_thread(
                    self._asset_step, session_id)
                if asset_step == ASSET_STEP_PROOFREAD:
                    result = await asyncio.to_thread(
                        self._execute_asset_proofread,
                        session_id, job_id, cancel_event, number)
                elif asset_step == ASSET_STEP_WRITE:
                    result = await asyncio.to_thread(
                        self._execute_asset_write,
                        session_id, job_id, cancel_event, number)
                else:
                    # ``_resume_step`` 只在台账还有未定稿件时给 ``asset_loop``；走到
                    # DONE 说明两处判据分家了——宁可炸也不要静默跳过整个循环。
                    raise RuntimeError(
                        f"素材循环的落点与台账不一致：{session_id} / {asset_step}")
            elif step == step_machine.STEP_ASSET_EXTRA:
                # 补交档没有慢调用：这一档的任务只负责把 ``asset_extra`` 待办挂出来
                # （真正要交的视频/音频走上传端点，见 #284）。
                result = {"step": ASSET_STEP_DONE}
            elif step == step_machine.STEP_PACKING:
                result = await asyncio.to_thread(
                    self._execute_pack, session_id, job_id, cancel_event)
            elif step == step_machine.STEP_SEGMENTING:
                seg_step = await asyncio.to_thread(self._segment_step, session_id)
                kind, number = seg_step
                if kind == SEGMENT_STEP_PLANNING:
                    result = await asyncio.to_thread(
                        self._execute_segment_planning, session_id, job_id, cancel_event)
                elif kind == SEGMENT_STEP_WRITE:
                    result = await asyncio.to_thread(
                        self._execute_segment_write, session_id, job_id, cancel_event, number)
                elif kind == SEGMENT_STEP_VALIDATE:
                    result = await asyncio.to_thread(
                        self._execute_segment_validation,
                        session_id, job_id, cancel_event, number)
                elif kind == SEGMENT_STEP_ASSEMBLE:
                    result = await asyncio.to_thread(
                        self._execute_segment_assemble, session_id, job_id, cancel_event)
                elif kind == DIRECTOR_STEP_FIRSTFRAME:
                    result = await asyncio.to_thread(
                        self._execute_director_firstframe,
                        session_id, job_id, cancel_event, number)
                elif kind == DIRECTOR_STEP_TAILFRAME:
                    result = await asyncio.to_thread(
                        self._execute_director_tailframe,
                        session_id, job_id, cancel_event, number)
                elif kind == DIRECTOR_STEP_SEGMENT_WRITE:
                    result = await asyncio.to_thread(
                        self._execute_director_segment_write,
                        session_id, job_id, cancel_event, number)
                elif kind == DIRECTOR_STEP_FINALIZE:
                    result = await asyncio.to_thread(
                        self._execute_director_finalize,
                        session_id, job_id, cancel_event, number)
                elif kind == DIRECTOR_STEP_DELIVERY:
                    result = await asyncio.to_thread(
                        self._execute_director_delivery,
                        session_id, job_id, cancel_event)
                elif kind in (DIRECTOR_STEP_SEGMENT_IMAGE,
                              DIRECTOR_STEP_WAIT_VIDEO,
                              DIRECTOR_STEP_FIRSTFRAME_REVIEW,
                              DIRECTOR_STEP_TAILFRAME_REVIEW):
                    result = {"number": number, "todo_kind": kind}
                else:
                    result = None
            else:
                result = await asyncio.to_thread(
                    self._execute_stage1, session_id, job_id, cancel_event)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态，不能让后台任务静默死掉
            logger.exception("执行任务失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            if step == step_machine.STEP_STAGE2:
                next_job = await asyncio.to_thread(
                    self._finish_stage2, session_id, job_id, result)
            elif step == step_machine.STEP_ASSET_EXTRA:
                await asyncio.to_thread(
                    self._finish_asset_extra_gate, session_id, job_id)
                next_job = None
            elif step == step_machine.STEP_ASSET_LOOP:
                if result["step"] == ASSET_STEP_PROOFREAD:
                    next_job = await asyncio.to_thread(
                        self._finish_asset_proofread, session_id, job_id, result)
                else:
                    await asyncio.to_thread(
                        self._finish_asset_write, session_id, job_id, result)
                    next_job = None
            elif step == step_machine.STEP_PACKING:
                # 打包成功：导演台立刻接段循环的第一件（按需词/挂待办），与阶段 2
                # 接打包同形——新任务的 ``job.started`` 与旧任务的 ``succeeded``
                # 在同一次落盘里写出（#264）。
                next_job = await asyncio.to_thread(
                    self._finish_pack, session_id, job_id, result)
            elif step == step_machine.STEP_SEGMENTING:
                kind = seg_step[0]
                if kind == SEGMENT_STEP_PLANNING:
                    next_job = await asyncio.to_thread(
                        self._finish_segment_planning, session_id, job_id, result)
                elif kind == SEGMENT_STEP_WRITE:
                    next_job = await asyncio.to_thread(
                        self._finish_segment_write, session_id, job_id, result)
                elif kind == SEGMENT_STEP_VALIDATE:
                    next_job = await asyncio.to_thread(
                        self._finish_segment_validation, session_id, job_id, result)
                elif kind == SEGMENT_STEP_ASSEMBLE:
                    next_job = await asyncio.to_thread(
                        self._finish_segment_assembly, session_id, job_id, result)
                elif kind == DIRECTOR_STEP_FIRSTFRAME:
                    next_job = await asyncio.to_thread(
                        self._finish_director_firstframe,
                        session_id, job_id, result)
                elif kind == DIRECTOR_STEP_TAILFRAME:
                    next_job = await asyncio.to_thread(
                        self._finish_director_tailframe,
                        session_id, job_id, result)
                elif kind == DIRECTOR_STEP_SEGMENT_WRITE:
                    next_job = await asyncio.to_thread(
                        self._finish_director_segment_write,
                        session_id, job_id, result)
                elif kind == DIRECTOR_STEP_FINALIZE:
                    next_job = await asyncio.to_thread(
                        self._finish_director_finalize,
                        session_id, job_id, result)
                elif kind == DIRECTOR_STEP_DELIVERY:
                    next_job = await asyncio.to_thread(
                        self._finish_director_delivery,
                        session_id, job_id, result)
                elif kind in (DIRECTOR_STEP_SEGMENT_IMAGE,
                              DIRECTOR_STEP_WAIT_VIDEO,
                              DIRECTOR_STEP_FIRSTFRAME_REVIEW,
                              DIRECTOR_STEP_TAILFRAME_REVIEW):
                    next_job = await asyncio.to_thread(
                        self._finish_director_todo,
                        session_id, job_id, result)
                else:
                    next_job = await asyncio.to_thread(
                        self._finish_segment_done, session_id, job_id)
            else:
                await asyncio.to_thread(
                    self._finish_succeeded, session_id, job_id, result)
                next_job = None
            # 长片：收尾时已把下一个任务写进快照，这里起它的执行线程。
            if next_job is not None:
                await self._launch(session_id, next_job)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _resume_step(self, session_id: str) -> str:
        """下次 advance 该跑阶段 1、阶段 2、素材循环/补交还是分段：看**已落盘的事实**，不看内存。

        阶段 1 是否过闸：主流路线（base 三档与导演台四模式）看两张主流检查点
        （``mainstream_shot_review``／``mainstream_prompt_review``）是否都出现、都 approve
        且无 pending；ref 与旧会话看 ``stage1_review`` 待办出现并 approve、无 pending
        （ref 的阶段 1 审查至今仍用这张旧卡）。过闸后按路线分流：走台账的路线先素材
        循环（未定稿件）→ 补交口；导演台按盘判打包或段循环；``_needs_segment_loop``
        为真的会话（现行只有 ref；以及阶段 2 收尾已成功、有段表或收尾记录的旧 base
        长片）进 ``segmenting``；其余落阶段 2。base 三档当前恒不进段循环。
        """
        directory = self.store.session_directory(session_id)
        # 续跑/恢复都在这里：阶段 1 已收尾却还没派生清单的会话，先把台账补齐再看进度
        # （#279「任何入口看到阶段 1 已完成但未派生就补齐」）。漏掉它，空台账会被
        # ``_asset_step_of`` 读成「全部定稿」，整条素材循环被静默跳过。
        self.store.ensure_asset_manifest_derived(session_id)
        session = load_session(directory)
        if session is None:
            return step_machine.STEP_STAGE1
        pending = any(
            str(item.get("kind")) == step_machine.ACTION_STAGE1_REVIEW
            and str(item.get("status")) == "pending"
            for item in session.action_items)
        # 「阶段 1 已完成」看**待办存在**，不看 `_progress`：阶段 1 收尾时会用最终
        # state 覆写快照，而最终 state 里没有 `_progress`（那是续跑元数据）——拿它判
        # 会得出「没跑过」，把一个阶段 2 中断的会话重新拖回阶段 1 从头跑。
        reviewed = any(
            str(item.get("kind")) == step_machine.ACTION_STAGE1_REVIEW
            for item in session.action_items)
        approved = any(
            str(item.get("kind")) == step_machine.ACTION_STAGE1_REVIEW
            and str(item.get("status")) == "resolved"
            and str(item.get("decision")) == step_machine.DECISION_APPROVE
            for item in session.action_items)
        # #435 旧链删除后统一链是唯一阶段 1 链：主流 brief（base 三档与导演台）的
        # 阶段 1 闸门一律是镜头审＋词终审两张卡，不再有 ``stage1_review`` 一卡（ref
        # 仍走 stage1_review，见上面 reviewed/approved 的兼容读）。两卡都已批准且无
        # pending 即阶段 1 完成——续跑据此进入素材循环（r2v）或阶段 2，不因旧卡判据
        # 不存在而跌回重跑。
        if is_mainstream_brief(session.brief):
            mainstream_review_kinds = (
                step_machine.ACTION_MAINSTREAM_SHOT_REVIEW,
                step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW,
            )
            mainstream_review_pending = any(
                str(item.get("kind")) in mainstream_review_kinds
                and str(item.get("status")) == "pending"
                for item in session.action_items)
            mainstream_review_seen = {
                str(item.get("kind")) for item in session.action_items
                if str(item.get("kind")) in mainstream_review_kinds}
            mainstream_review_approved = all(
                any(str(item.get("kind")) == kind
                    and str(item.get("status")) == "resolved"
                    and str(item.get("decision"))
                    == step_machine.DECISION_APPROVE
                    for item in session.action_items)
                for kind in mainstream_review_kinds)
            if (mainstream_review_seen == set(mainstream_review_kinds)
                    and mainstream_review_approved
                    and not mainstream_review_pending):
                reviewed = True
                approved = True
                pending = False
        if reviewed and approved and not pending:
            # 素材循环（D7 §5.3 / §14）：走台账的路线在阶段 1 与阶段 2 之间多一档。
            # 判据只读台账——重启后照样能重建「在等第几件」，不依赖 job 历史。
            # 导演台 r2v 也走这一档（#268）：它的阶段 2 是规划，规划要吃全片的英文
            # 定义块，而定义块的素材来自素材循环（顺序不能倒）。t2v/i2v/fl2v 没有
            # 台账，`_asset_step_of` 对空台账恒 DONE，不会给它们凭空多开一档。
            if (route_uses_asset_ledger(session.brief)
                    and _asset_step_of(session.asset_ledger)[0] != ASSET_STEP_DONE):
                return step_machine.STEP_ASSET_LOOP
            # 补交口（#279 §补交口 / #284）：ref 的循环走完不等于可以进阶段 2——还有
            # 一次「要不要补交视频/音频」的决定。它单独占 ``STEP_ASSET_EXTRA`` 一档
            # （不是复用的 ``asset_loop``）：进度条要能看出「循环已走完、正在问补交」。
            # 这条判据也兜住「待办还没挂出来就崩了」的会话：重启后照样停在补交口。
            if (session.brief.is_ref
                    and not asset_extras_settled(session.action_items)):
                return step_machine.STEP_ASSET_EXTRA
            # 导演台的阶段 2 只做规划 + 写段；写完就该打包（#263）。zip 已落盘
            # 之后进入段循环（#264）——判据全在磁盘（段表 + 每段段词 + zip），
            # 重启后照样知道「该打包还是该跑段」。
            if session.brief.is_director:
                # 主流 fl2v（#430）：段词分两批写的过渡期**不**由「段词齐否」
                # 判步——该判据只服务「阶段 2 写齐→打包」的旧形。缺运动词
                # 期间会话停在帧词审批（收尾闸 ``_director_firstframe_gate``
                # 已挂卡），步进机是续算的唯一入口：无条件走段循环，步进机
                # 按盘逐段续算（产词/审批/等图/补写/等视频各就其位）。旧版把
                # 这条支写成「任一审批 pending 才放行」，段图交回后审批卡已
                # 决议、仍缺该段运动词——判据落空回阶段 2 重跑出口，又被收尾
                # 闸（已批）放行接打包，最后步进机拿第 1 段 pending 当当前段
                # 挂起视频待办（#430 全链探针实测：交图后起 pack 并挂
                # segment_video(1)，seg2 永远轮不到）。判据只看主流 fl2v
                # 这一份；四格汇合后主流面含 r2v，但门只对主流 fl2v 开——判据走
                # ``is_mainstream_fl2va`` 谓词一份（#466：补写/跳过集与闸三处同一
                # 谓词，不各写一份）。描述符仍由会话简报的导演台模式经
                # ``director_mode_capability`` 取得，base FL2VA 导演台模式为空走
                # 保守回落、谓词为假；单源描述符不再读 brief 主流面，而导演台四行
                # ``stage1_mainstream_surface`` 恒真，故只在合法会话内与原复合条件
                # 等价——非法组合（如 mode="ref" 却带 director_mode="fl2va"）不等价
                # （#465/#466）。
                if (is_mainstream_fl2va(
                        director_mode_capability(session.brief.director_mode))
                        and not self._director_segments_ready(directory)):
                    return step_machine.STEP_SEGMENTING
                if not self._director_segments_ready(directory):
                    return step_machine.STEP_STAGE2
                from ..director.pack import zip_path_for

                if (zip_path_for(directory).is_file()
                        and self._director_briefings_ready(directory)):
                    return step_machine.STEP_SEGMENTING
                return step_machine.STEP_PACKING
            # 长片的两段接缝都属于 ``segmenting``：① 收尾已成功但还没段表——重试要
            # 重跑**规划**；② 段循环已开始（有段表）——重试要重跑当前那一段的写词或
            # 校验。两者都不能把收尾再跑一遍（D6 spec §5.3）。整片词锚点（原
            # ``final_prompt`` 非空判据）随 #410 整片出口删除退役，改判注入卡落盘
            # 这一既有事实——同一条接缝、同一份盘面事实当判据。
            # legacy（#445 核查）：``_needs_segment_loop`` 现行只剩 ref（恒真）；下面
            # 的 base 长片断点重试口径只服务旧 base 会话，base 三档不再进此支。
            if self._needs_segment_loop(session.brief):
                if session.segments:
                    return step_machine.STEP_SEGMENTING
                # 收尾已发生过的确定性事实（#410）：原 ``final_prompt`` 非空锚点随
                # 整片出口删除退役。原判据「读注入卡已落盘」只对 ref 成立（注入卡
                # 只在 ref 台账定稿时写，base 长片收尾从不写它）——长片 base 在断点
                # 重试时会误判没收尾、重跑收尾。改判台账里既有产物自洽：
                # ``shot_table`` 已落（阶段 1 定版）且 ``final_prompt`` 不在里头（410
                # 删的是写者不删这个键名判据——它现在恒空，留作反向哨兵）。
                # 真判据：stage_state 已含 shot_table 且无 final_prompt 键——收尾
                # 跑完必满足；没跑完（阶段 1 刚定版、approve 未到）也含 shot_table，
                # 还差一步：收尾后会话任务里有 succeeded 的阶段 2 job。
                if self._stage2_job_succeeded(session):
                    return step_machine.STEP_SEGMENTING
            return step_machine.STEP_STAGE2
        return step_machine.STEP_STAGE1

    @staticmethod
    def _director_segments_ready(directory: Path) -> bool:
        """导演台阶段 2 是否已把段表与每段段词写齐（读盘，不读 job 记录）。

        ``plan.json`` 在这里只**宽松**数段数：坏表（未知类型/帧数不自洽）由打包器
        严格读回时点名失败，续跑判定不该先替它下结论、也不该在 resume 阶段抛。
        """
        from ..director.planning import plan_path
        from ..director.prompts import segment_path

        plan_file = plan_path(directory)
        if not plan_file.is_file():
            return False
        try:
            data = json.loads(plan_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        raw = data.get("segments") if isinstance(data, dict) else None
        if not isinstance(raw, list) or not raw:
            return False
        return all(segment_path(directory, position).is_file()
                   for position in range(1, len(raw) + 1))

    @staticmethod
    def _director_briefings_ready(directory: Path) -> bool:
        """打包步骤是否收尾完整：每段一份简报都在，才算打包真的做完（#263 / #264）。

        zip 早于简报落盘：崩在两者之间时，续跑要回到 ``packing`` 只补简报——直接
        进段循环会把「用户该照抄的清单」永久漏掉。
        """
        from ..director.planning import plan_path

        try:
            data = json.loads(plan_path(directory).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        raw = data.get("segments") if isinstance(data, dict) else None
        if not isinstance(raw, list) or not raw:
            return False
        return all(
            (directory / director_briefing_name(position)).is_file()
            for position in range(1, len(raw) + 1))

    @staticmethod
    def _stage2_job_succeeded(session: Any) -> bool:
        """续跑判据（#410）：本会话有过成功的阶段 2 收尾 job（读 job 记录，不读整片词）。

        为什么不用盘面文件：收尾的确定性产物（注入卡只对 ref 写、取材文本不落盘）
        没有一件对两条路线都成立——拿它当判据，旧 base 长片断点重试会误判没收尾。
        job 记录是收尾发生过的同一份事实：``_finish_stage2`` 成功时同一次落盘写
        ``succeeded``。整片 ``final_prompt`` 键已随 #410 恒空，不再当锚点。
        """
        jobs = list(getattr(session, "jobs", None) or [])
        for index, job in enumerate(jobs):
            if not (str(job.get("kind")) == "advance"
                    and str(job.get("status")) == "succeeded"):
                continue
            # 阶段 1 的 advance 也会 succeeded——单凭 kind 分不开。收尾的 advance
            # 是最后一个 advance（阶段 1 的那次落在其后挂出 stage1_review 待办
            # 之前，收尾的这次在其后已无新 advance）；且收尾成功同一次落盘会挂出
            # 下一段 segment job——用「此 advance 之后存在 segment job」作区分。
            # 续跑判定走到这里时会话已过闸门（approved 且无 pending），阶段 1 的
            # advance 早已被收尾 advance 覆盖为最后一个——仍以 segment job 为凭。
            if any(str(later.get("kind")) == JOB_KIND_SEGMENT for later in jobs[index + 1:]):
                return True
        return False

    @staticmethod
    def _needs_segment_loop(brief: Any) -> bool:
        """阶段 2 之后接不接段循环：只由路线描述符的流派事实派生（D7 §5.4；#457）。

        - 主流 brief（base 三档与导演台）与导演台都不在这里：它们的流派不是
          ``ref_asset_segment``，返回 False 只表示「不归这个函数管」——导演台阶段 2
          只做规划 + 写段，打包与段循环是后面的独立步骤；
        - ref 一律进——≤ 单次生成上限的会话走「1 段」直出，它仍是同一个段循环
          （同一套待办、双闸门与拼接），不是长片；
        - 旧实现里 ``is_director`` / ``is_mainstream_brief`` / ``is_ref`` 与末尾恒不被
          调用的 ``is_long_form`` 是拼出来的三份判据（#445 核查），现统一从
          ``post_stage1_flow`` 读表，避免改路线表时漏掉这里的某一支。
        """
        return route_capabilities(brief).post_stage1_flow == REF_ASSET_SEGMENT_FLOW

    def _cleanup(self, session_id: str, job_id: str) -> None:
        self._cancel_events.pop(job_id, None)
        self._tasks.pop(job_id, None)
        self._started_at.pop(job_id, None)
        # 本次跑的进度上下文随任务收尾一并释放（#416）：不回收会让两张表按任务数增长。
        self._run_plans.pop(job_id, None)
        self._active_nodes.pop(job_id, None)
        # 重试落点同样随任务回收（#417）：漏掉会让这张表按重试次数增长。
        self._retry_from.pop(job_id, None)
        try:
            self._remove_active_job(session_id, job_id)
        except Exception:  # noqa: BLE001 - 清理失败不该盖掉任务终态
            logger.warning("清理在跑标记失败：%s / %s", session_id, job_id)

    async def _run_decision(self, session_id: str, job_id: str,
                            cancel_event: threading.Event, decision: str,
                            entries: list[dict[str, Any]]) -> None:
        """决议的后台执行（旧链 approve／交帧 → 阶段 2；revise → 重跑阶段 1）。

        现行生产路径上只剩 ref 的 ``stage1_review`` revise（分支 ``_BRANCH_REVIEW`` →
        重跑阶段 1）；approve／交帧进阶段 2 是旧链去向（旧 ``stage1_review`` 批准、
        旧 base 帧链交帧，legacy #445）——现行八路线的批准走各自续段：主流检查点走
        ``_run_mainstream_continue``、ref 批准转素材循环（``_BRANCH_ASSET_LOOP``）、
        导演台开场首帧之后走通用 ``_run``，都不经这里。帧链通过审查的旧闸门没有任务，
        也走不到这里（见 ``resolve`` 的 ``gate_branch``）。
        """
        try:
            if decision in _STAGE2_DECISIONS:
                result = await asyncio.to_thread(
                    self._execute_stage2, session_id, job_id, cancel_event)
            else:
                result = await asyncio.to_thread(
                    self._execute_revise, session_id, job_id, cancel_event, entries)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("执行决议失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            if decision in _STAGE2_DECISIONS:
                next_job = await asyncio.to_thread(
                    self._finish_stage2, session_id, job_id, result)
                if next_job is not None:
                    await self._launch(session_id, next_job)
            else:
                # 修订跑完回到**同一个人工闸门**：新待办、状态 awaiting_human。
                await asyncio.to_thread(
                    self._finish_succeeded, session_id, job_id, result["state"])
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _ref_brief(self, session: Any) -> Any:
        """执行器交给管线的 Brief：走台账的会话的 ``refs`` 从**素材台账**现造（D7 §5.3 / §10）。

        工作台的参考素材不在 brief 文件里——创建口不收 refs，台账才是唯一真源
        （D7 §4.1）。阶段 1 的分镜表 Subject 标签与资产图提示词命名都要按台账语义名
        对齐，所以每个「把 brief 交给管线或写词」的执行点都必须走这里；漏一处，
        真实会话就会在出词那一步对不上号。

        路线判据是 ``route_uses_asset_ledger``：``ref`` 与导演台 ``r2v`` 都有台账；
        后者没有开场首帧待办，开场图同样只能来自台账（#268）。t2v/i2v/fl2v 与 base
        原样返回。

        只收 Picture：``RefItem.picture`` 是 ``<Picture N>`` 槽位，视频/音频没有这个
        编号（它们的段内子集是 #258 的事）。``path`` 留空——本地路径既不进 DTO 也不进
        管线输入。用 ``replace`` 而不是就地改：``_finish_stage2`` 会把 brief 写回会话
        文件，就地加就是给台账造一份会变旧的副本。

        只收**已定稿**（``status == passed``）的行（D7 修订 #279）：台账里还有 ``pending``
        （刚派生、没交回）与 ``abandoned``（已放弃）两种没有正本的行，把它们塞进 refs
        会让段内子集算出一格没有图的槽——而下游看不出那一格本来就该是空的。
        **已放弃的行也一律不收**（#282）：它是循环里当场做出的「这一件没有图」的决定，
        与「还没交」不是一回事——重跑阶段 1 也不该把死掉的件重新塞回 refs。
        """
        if not route_uses_asset_ledger(session.brief):
            return session.brief
        pictures = sorted(
            (entry for entry in session.asset_ledger
             if (str(entry.get("kind")) == KIND_PICTURE
                 and entry.get("status") == ASSET_LEDGER_STATUS_PASSED)),
            key=lambda entry: int(entry["number"]))
        from ..brief_parser import RefItem

        return replace(session.brief, refs=[
            RefItem(picture=int(entry["number"]), name=str(entry["name"]),
                    description="", path="")
            for entry in pictures])

    def _ref_asset_kinds(self, session: Any) -> dict[int, str]:
        """台账编号 → 资产类别（character/scene/prop；#448）。

        类别不在台账行里（台账只存官方三型 picture/video/audio），唯一来源是阶段 1
        的资产图提示词（``ref_asset_registry`` 按语义名回填到 ``RefItem.kind``）。
        ref 段规划与导演台 r2v 的预算/写段/改词都要这份映射来执行「人物 > 场景 >
        道具、超限先舍道具」；两处各算一遍就会有一边拿到空表、规则静默失效。
        取不到类别（旧会话没写资产图提示词）的空项不进表，规则保守不自动舍。
        """
        from ..generation import ref_asset_registry
        from ..material_rules import kinds_by_picture

        return kinds_by_picture(
            ref_asset_registry(session.stage_state, self._ref_brief(session)))

    def _stage1_brief(self, session: Any) -> Any:
        """阶段 1 交给管线的 Brief：**任何路线都不注入台账 refs**。

        为什么：``generation.ref_asset_registry`` 有一条「``brief.refs`` 非空就以用户登记
        为准」的支路，而它排在 ``route_emits_asset_prompts`` 守卫**之前**。阶段 1 一旦
        拿到注入的 refs，编号、名字、顺序就全由台账决定、设计师清单被彻底绕过——素材
        集合又回到「用户预置」，正是 #279 要拆的那个死锁。导演台 r2v 与 ref 同口径
        （2026-12-17 修正，废弃起跑前预上传）：零素材起跑，资产清单由阶段 1 自己派生，
        所以 r2v 阶段 1 也不得吃回台账 refs。四个阶段 1 执行点（真实/桩 × 首跑/修订
        重跑）都必须走这里：漏掉修订那两处，「审查后改一句」会重新吃回注入 refs，而
        首跑路径的用例全绿。
        """
        return session.brief

    def _execute_stage1(self, session_id: str, job_id: str,
                        cancel_event: threading.Event) -> dict[str, Any]:
        """线程里跑的阶段 1；节点边界同时是取消检查点与增量落盘点。

        「从此节点重试」的落点（#417）从内存表取：非空时**覆盖**断点续跑起点，
        已完成节点不重跑；落点的合法性在 ``advance`` 入口已判过，这里再遇链外
        （如节点在起任务后被改名）仍然大声拒绝，不静默当成从头跑。
        """
        if self.fake_pipeline:
            return self._execute_stage1_fake(session_id, job_id, cancel_event)
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN, run_stage1

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        # 链按 brief 选（#406）：续跑落点、进度节拍与真实图必须认同一条链。
        # 这份链还被 ``_resume_step`` 的事实判定复用（同一函数、同一份数据），
        # 只在执行点选链会让进度条认旧链、图认新链（两套口径）。
        full_chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        retry_node = self._retry_from.get(job_id, "")
        if retry_node and retry_node not in full_chain:
            raise ValueError(
                f"重试落点节点 {retry_node!r} 不在所选链上"
                f"（所选链：{' → '.join(full_chain)}）：拒绝静默从头重跑。")
        state = dict(session.stage_state)
        last_completed = str((state.get("_progress") or {}).get("last_completed_node", ""))
        planned = step_machine.stage1_resume(tuple(full_chain), last_completed)
        # 链外断点必须大声拒绝（#418）：判定层只发 unknown_node 信号，静默从头跑
        # 会把整条链的 LLM 调用重付一遍（US10「已完成不重跑」），且没有任何错误
        # 留痕——断点与所选链对不上只能是会话文件被改过／跨链恢复，当场点名。
        # 空断点（no_checkpoint）是「还没跑过」，仍从头跑，不在此拦截。
        if planned.reason == step_machine.RESUME_UNKNOWN_NODE:
            raise ValueError(
                f"阶段 1 断点节点 {last_completed!r} 不在所选链上"
                f"（所选链：{' → '.join(full_chain)}）：拒绝从头重付整条链"
                "——会话文件与所选链对不上，请先核对会话状态。")
        resume_from = (
            planned.node if planned.reason == step_machine.RESUME_FROM_NODE else None)
        # 点名落点优先于盘上断点（#417）：用户在失败节点点的「从此节点重试」就是
        # 要从那一格重跑，断点事实（最后一个已完成节点）只是普通续跑的落点——
        # 两者同时存在时听点名的，听断点的等于按钮没接上。链耗尽时同样不许因为
        # resume_from 让节点一个不跑：落点非空就清掉 skip。
        if retry_node:
            resume_from = retry_node
        # 链上已跑完且没有常识质检要补：没有剩下的事可做，别再整条重跑（D2-AC9）。
        # 但点名了落点时是用户明说要从那格重跑，「没有剩下的事」正是他选的落点
        # 之后那些节点（链耗尽＝落点在链尾之后时除外，仍按无事可做收尾）。
        skip = (planned.reason == step_machine.RESUME_EXHAUSTED
                and not getattr(self.config, "common_sense_qa", False)
                and not retry_node)

        # 本次真正会跑的节点：续跑时从断点之后开始，起点与 ``run_stage1`` 的算法同源。
        chain = list(full_chain)
        if resume_from is not None:
            chain = chain[chain.index(resume_from):]
        # 检查点停顿（#407）：新链首次跑到镜头表审时在 qc_pre 后截断——后续
        # 节点（逐镜写词）绝不能先发生。镜头审已决议（approve 或 revise 走完）
        # 则不截断。待办状态是唯一事实：崩在截断点后账已落盘，重启重跑仍停
        # 在同一处，不靠 job 历史。
        stop_after: str | None = None
        from ..brief_parser import is_mainstream_brief

        if is_mainstream_brief(session.brief):
            shot_review = [
                i for i in session.action_items
                if str(i.get("kind")) == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW]
            decided_shot = any(
                str(i.get("status")) != "pending" for i in shot_review)
            # 逐镜词已写出＝停顿已过（批准后的续段已跑完），不再截断。已经决议过
            # 一次（approve 的续段崩过、或 revise 后二次停顿又崩过）时，重启续跑
            # 要能从盘上事实继续走完——用「有已决议待办」这条事实判，不靠 job 历史。
            if not (state.get("per_shot_prompts") or []
                    ) and "qc_pre" in chain and not decided_shot:
                stop_after = "qc_pre"
        # 本次跑真正会执行的节点序列（#416）：续跑已从断点切片，检查点截断也在这里
        # 落定——它就是「应跑总数」的分母来源；别处不再抄一份链常量。
        plan = chain
        if stop_after is not None and stop_after in chain:
            plan = chain[:chain.index(stop_after) + 1]
        self._set_run_plan(job_id, plan)
        # 进度事件的节拍器：节点开始时发 started、完成时发 done。起点取自链而不是
        # 「上一个回调的节点名」：基础路线的 ``parallel_image_prompts`` 不产出资产图
        # 提示词，``graph.stream`` 里那一格是空的、回调根本不会来——只看回调会让
        # started/done 错位，所以「图前进」本身也算上一个节点跑完的证据。
        cursor = {"next": 0}
        open_node: dict[str, Any] = {
            "index": None, "started_at": 0.0, "callback_seen": False}
        stop_index = (
            chain.index(stop_after)
            if stop_after is not None and stop_after in chain else None)

        def _close_open_node() -> None:
            index = open_node["index"]
            if index is None:
                return
            open_node["index"] = None
            # 没有回调证明这一格真跑过（本路线早退、``graph.stream`` 里那一格是空的）：
            # 报「已跳过」而不是 done。原先把「图往前走」当跑完的证据，界面会把
            # 条件跳过的节点说成已完成（#416 要分清「没跑」和「忘跑」）。
            status = "done" if open_node["callback_seen"] else "skipped"
            self._emit_progress(session_id, job_id, chain[index], status)

        def _emit_node_started(index: int) -> None:
            if index >= len(chain):
                return
            _close_open_node()
            # 连 started 都没来得及报就被跨过的节点同样是「已跳过」：它们没有回调、
            # 也不会再有事件，不报就会从进度条里消失。
            for skipped_index in range(cursor["next"], index):
                self._emit_progress(
                    session_id, job_id, chain[skipped_index], "skipped")
            open_node.update(
                index=index, started_at=time.monotonic(), callback_seen=False)
            cursor["next"] = index + 1
            self._emit_progress(session_id, job_id, chain[index], "started")

        def on_step_done(node_name: str, current_state: dict) -> None:
            node_index = chain.index(node_name) if node_name in chain else None
            if node_index is not None and open_node["index"] != node_index:
                # 回调跳到了后面的节点：前面那个（以及中间那些）没有产出，已跳过。
                _close_open_node()
                _emit_node_started(node_index)
            if node_index is not None and open_node["index"] == node_index:
                # 这个回调就是该节点的成品证据：收尾时按 done 报。
                open_node["callback_seen"] = True
            elapsed_ms = (
                int((time.monotonic() - open_node["started_at"]) * 1000)
                if open_node["index"] is not None else None)
            open_node["index"] = None
            progress_state = dict(current_state)
            progress_state["_progress"] = {"last_completed_node": node_name}
            self._save_progress(session_id, job_id, progress_state, node_name,
                                elapsed_ms=elapsed_ms)
            # 先看取消再报下一节点开始：取消后那个节点根本不会跑，先发 started
            # 会让界面显示一个从未执行过的节点（文案必须诚实）。
            if cancel_event.is_set():
                raise JobCancelled(node_name)
            # 检查点停点之后不再启动下一个节点：后续节点归续段任务，界面显示
            # 「未开始」才诚实（报 started 会留下一条永远不结束的假事件）。
            if stop_index is not None and node_index is not None \
                    and node_index >= stop_index:
                return
            _emit_node_started(
                node_index + 1 if node_index is not None else cursor["next"])

        if skip:
            final_state = state
        else:
            _emit_node_started(0)
            final_state = dict(run_stage1(
                self._stage1_brief(session), self.config, initial_state=state,
                resume_from_node=resume_from, stop_after_node=stop_after,
                on_step_done=on_step_done)[0])
            _close_open_node()
            if stop_after is not None and stop_after in chain:
                # 检查点停顿：最后那个节点是「跑完了、在等人裁定」，与普通 done 分开
                # 报，进度条才知道停在这里是在等谁（#416）。
                self._emit_progress(
                    session_id, job_id, stop_after, "waiting_checkpoint")

        # 最后一个节点跑完到收尾之间到达的取消请求也在这里生效。
        if cancel_event.is_set():
            raise JobCancelled(str(
                (final_state.get("_progress") or {}).get("last_completed_node", "")))
        self._write_stage1_artifacts(session_id, job_id, final_state)
        return final_state

    def _execute_stage1_fake(self, session_id: str, job_id: str,
                             cancel_event: threading.Event) -> dict[str, Any]:
        """桩阶段 1：按真实链的节点名发进度事件，状态由 ``fake_pipeline`` 固定给出。

        进度事件照真实路径成对发（started/done）——浏览器 E2E 要验证「当前节点」
        真的在动；节点名取自所选链（#406 新链会话报新链名），不另写一份名字清单。
        """
        from ..brief_parser import is_mainstream_brief
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN
        from .fake_pipeline import stage1_state

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        # 检查点停顿与真实路径同形（#407）：首次跑到 qc_pre 即停（进度发到该节点
        # 为止），逐镜词与 POST/SEQUENCE 报告等镜头审通过后的续段再产。
        shot_review = [
            i for i in session.action_items
            if str(i.get("kind")) == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW]
        decided_shot = any(
            str(i.get("status")) != "pending" for i in shot_review)
        stop_at_pre = (
            is_mainstream_brief(session.brief)
            and not decided_shot
            and not (session.stage_state.get("per_shot_prompts") or []))
        chain_names = list(_MAIN_STREAM_STAGE1_CHAIN)
        # 「从此节点重试」在桩上同样截断（#417）：桩与真实只许「怎么跑」不同，
        # 「从哪一格跑」必须同源——桩不截断的话，E2E 验到的就是一条假续跑。
        # 落点在截断之前先判：链外的名字在桩上同样大声拒绝，不靠入口那一层兜。
        retry_node = self._retry_from.get(job_id, "")
        if retry_node:
            if retry_node not in chain_names:
                raise ValueError(
                    f"重试落点节点 {retry_node!r} 不在所选链上"
                    f"（所选链：{' → '.join(chain_names)}）：拒绝静默从头重跑。")
            chain_names = chain_names[chain_names.index(retry_node):]
        if stop_at_pre and "qc_pre" in chain_names:
            chain_names = chain_names[:chain_names.index("qc_pre") + 1]
        # 桩与真实同源：应跑总数取本次真正会发的这条链（截断后），不抄链常量（#416）。
        self._set_run_plan(job_id, chain_names)
        for name in chain_names:
            self._emit_progress(session_id, job_id, name, "started")
            if cancel_event.is_set():
                raise JobCancelled(name)
            self._emit_progress(session_id, job_id, name, "done")
        if stop_at_pre and chain_names:
            # 停在检查点：与真实路径同形地发 waiting_checkpoint（#416/#407）。
            self._emit_progress(
                session_id, job_id, chain_names[-1], "waiting_checkpoint")
        final_state = stage1_state(
            # 桩与真实两路只在「怎么跑」上不同，「交给管线的 brief 从哪来」必须同源；
            # 阶段 1 的路线分叉（ref 不注入 refs）也走同一个入口，否则桩上永远测不到它。
            self._stage1_brief(session), dict(session.stage_state))
        if stop_at_pre:
            # 停顿时不落逐镜词（真实节点还没跑到），QC 报告只留 PRE 一门。
            final_state.pop("per_shot_prompts", None)
            reports = final_state.get("qc_reports") or {}
            if isinstance(reports, dict):
                final_state["qc_reports"] = {
                    k: v for k, v in reports.items() if k == "pre"}
        self._write_stage1_artifacts(session_id, job_id, final_state)
        return final_state

    def _write_stage1_artifacts(self, session_id: str, job_id: str,
                                state: dict[str, Any]) -> None:
        """把阶段 1 的中间产物落成可看可复制的产物（D4 spec §7）。

        只写非空正文：空文件既不是「能审的东西」，还会让清单里多一条点开是空白的
        产物。帧词按 bundle 里**真有的行**写（渲染器对空帧返回空串），所以 T2VA 是
        两件、帧链会话才有首/尾帧词；不做 variant 白名单的第二次判定——bundle 自己
        就是那份事实。

        写盘与登记统一走 ``store.write_text_artifact``：先落盘再发 ``artifact.created``，
        订阅者拿到标识时文件已经在。
        """
        for name, key in ((ARTIFACT_SCRIPT, "script"),
                          (ARTIFACT_SHOT_TABLE, "shot_table")):
            text = str(state.get(key) or "")
            if text.strip():
                self.store.write_text_artifact(session_id, name, text, job_id=job_id)
        # #435：镜头表统一住 ``shot_table`` 一键（上面的循环已写），逐镜词按镜
        # 各落一份；旧双键镜像写入已删，避免同一产物重复登记。
        self._write_per_shot_artifacts(session_id, job_id, state)
        self._write_shot_first_frame_artifacts(session_id, job_id, state)
        bundle = state.get("fl2va_prompt_bundle")
        if not isinstance(bundle, dict):
            return
        # 新 base I2VA 只落逐镜首帧文件（``shots/firstframe-NN.md``），根目录旧的
        # 单份首帧词不再写——否则用户会以为整片仍只有开场一帧，两份入口互相矛盾。
        if state.get("shot_first_frame_bundles"):
            return
        from ..generation import FL2VAPromptBundle
        from ..ui.wizard import render_fl2va_frame_markdown_from_bundle

        parsed = FL2VAPromptBundle.from_dict(bundle)
        for frame, name in (("first", ARTIFACT_FIRST_FRAME_PROMPT),
                            ("last", ARTIFACT_LAST_FRAME_PROMPT)):
            rendered = render_fl2va_frame_markdown_from_bundle(parsed, frame)
            if rendered.strip():
                self.store.write_text_artifact(
                    session_id, name, rendered, job_id=job_id)

    def _write_shot_first_frame_artifacts(self, session_id: str, job_id: str,
                                          state: dict[str, Any]) -> None:
        """逐镜首帧词落盘为每镜独立文件（base I2VA）：``shots/firstframe-NN.md``。

        只认 state 的 ``shot_first_frame_bundles``；旧会话没有这一键时整批跳过，
        旧根产物集合不变。坏条目直接报错点名镜号：少一份＝那一镜没有可用的开场图词，
        静默跳过会让用户跑到视频阶段才发现缺帧。
        """
        rows = state.get("shot_first_frame_bundles") or []
        if not rows:
            return
        from ..generation import FL2VAPromptBundle
        from ..ui.wizard import render_fl2va_frame_markdown_from_bundle
        from ..workbench_store import shot_first_frame_prompt_name

        for entry in rows:
            number = int(entry.get("number", 0)) if isinstance(entry, dict) else 0
            raw_bundle = entry.get("bundle") if isinstance(entry, dict) else None
            if number < 1 or not isinstance(raw_bundle, dict):
                raise RuntimeError(
                    f"逐镜首帧词条目坏了（第 {number} 镜缺帧包或镜号非法）：{entry!r}")
            parsed = FL2VAPromptBundle.from_dict(raw_bundle)
            rendered = render_fl2va_frame_markdown_from_bundle(
                parsed, "first", shot_number=number)
            if not rendered.strip():
                raise RuntimeError(
                    f"逐镜首帧词条目坏了（第 {number} 镜没有首帧行）：{entry!r}")
            self.store.write_text_artifact(
                session_id, shot_first_frame_prompt_name(number),
                rendered.rstrip() + "\n", job_id=job_id)

    def _write_per_shot_artifacts(self, session_id: str, job_id: str,
                                  state: dict[str, Any]) -> None:
        """逐镜词落盘为逐镜独立文件（#406）：每镜一份 ``shots/shot-NN.md``。

        只认 state 里的 ``per_shot_prompts`` 条目——旧链会话没有这一键（或为空
        列表），这里整批跳过，旧链产物集合一字不变。每条要求镜号为正整数且正文
        非空；坏条目直接报错而不是静默少落一份（少一份逐镜文件＝那一镜从盘上
        消失，用户复制时拿不到，无人报错就是静默丢镜头）。
        """
        rows = state.get("per_shot_prompts") or []
        if not rows:
            return
        from ..workbench_store import per_shot_prompt_name

        for row in rows:
            number = int(row.get("number", 0)) if isinstance(row, dict) else 0
            text = str(row.get("prompt") or "") if isinstance(row, dict) else ""
            if number < 1 or not text.strip():
                raise RuntimeError(
                    f"逐镜词条目坏了（第 {number} 镜正文为空或镜号非法）：{row!r}")
            self.store.write_text_artifact(
                session_id, per_shot_prompt_name(number), text.strip() + "\n",
                job_id=job_id)

    def _stage2_frame_paths(self, state: dict[str, Any]) -> dict[str, str]:
        """阶段 2 要用哪两张帧图：先看本次提交的交接键，再看已入库的帧记录。

        两条来源读同一个形状（``role → 文件路径``）：交接键是「用户刚交的」，
        ``frame_images`` 是「已经落盘、续跑时沿用的」。文件不在了就当作没交——
        读图会显式报错的地方已经由审计自己处理，这里只负责给路径。
        """
        pending = state.get(FRAME_SUBMISSION_KEY)
        if isinstance(pending, dict):
            return {str(role): str(path) for role, path in pending.items()
                    if str(path or "").strip()}
        paths: dict[str, str] = {}
        for row in state.get("frame_images") or []:
            if not isinstance(row, dict):
                continue
            role = str(row.get("role") or "")
            if role not in ("first", "last"):
                continue
            for key in ("target", "source"):
                raw = str(row.get(key) or "")
                if raw and Path(raw).is_file():
                    paths[role] = raw
                    break
        return paths

    @staticmethod
    def _frame_records(paths: dict[str, str]) -> list[dict[str, Any]]:
        """与向导 ``_store_frame`` 同形的帧记录——只是 ``target`` 就是素材正本。

        D4 §9 明确「帧直接引用素材文件、不复制第二份」，所以 source/target 指向同
        一个 ``assets/`` 下的文件；sha256 仍现算，续跑判「同一张图」时口径不变。
        """
        records: list[dict[str, Any]] = []
        for role, raw in paths.items():
            path = Path(raw)
            records.append({
                "role": role,
                "source": str(path),
                "target": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            })
        return records

    def _write_segment_injection_card(self, session_id: str, position: int,
                                      ref_job: "RefSegmentJob", *,
                                      job_id: str | None = None) -> Any:
        """段级注入卡的**唯一写入口**（D7 §9 / #257）：落盘并登记产物。

        文本取自 ``RefSegmentJob.segment_asset_card``——与终端打印的是同一份，不
        另渲染一遍（两处渲染就是「卡上写 A、屏上打 B」）。**接线在 #258**：写段词
        成功时由段循环调用它，本票只把入口做成可调用、有单测的形状。
        段循环还没跑到该段时这个方法根本不会被调用——页面按「产物在不在」显示，
        不做空卡。旧 plan（无段内子集映射）返回空串，那一路接线看整片卡。
        """
        from ..workbench_store import segment_injection_card_name

        text = ref_job.segment_asset_card(position)
        if not text:
            return None
        return self.store.write_text_artifact(
            session_id, segment_injection_card_name(position), text, job_id=job_id)

    def _write_film_injection_card(self, session_id: str, job_id: str) -> None:
        """素材循环全部定稿之后、阶段 2 开始之前写整片注入卡（D7 §9 / #257）。

        只在「ref 会话 + 台账全部定稿」时产出：阶段 1 通过也会走到阶段 2 的入口，
        那时素材循环还没跑，卡上的台账会是空的。写盘很快，同步做即可——它是进
        阶段 2 前的最后一件产物，但**不单独占一个 step**（spec §5.2）。写失败就让
        这个 job 失败并点名，绝不静默漏卡。

        卡面**只读**：工作台没有手改入口，所以重跑直接覆盖；CLI 的
        ``write_injection_card`` 相反（已存在不覆盖），那边的手改才是出口。
        卡的内容绝不进 state / brief / 提示词——它是给人照抄的，不是可执行载荷。
        """
        from ..asset_ledger import AssetLedger
        from ..injection_card import render_injection_card, resolve_video_output
        from ..workbench_store import ARTIFACT_INJECTION_CARD

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        if not session.brief.is_ref:
            return
        if _asset_step_of(session.asset_ledger)[0] != ASSET_STEP_DONE:
            return
        derivation = resolve_video_output(
            session.brief.video_output, session.brief.canvases)
        ledger = AssetLedger(entries=tuple(
            self._card_record(entry, directory)
            # 只取已定稿的 Picture 行（#279「下游只取已定稿」）：注入卡是给人照抄的接线
            # 清单，一张被放弃或还没交的图写进去，抄下来就是一个填不上的槽。视频/音频
            # 没有这件语义（它们在循环之后补交），原样保留。
            for entry in session.asset_ledger
            if (str(entry.get("kind")) != KIND_PICTURE
                or entry.get("status") == ASSET_LEDGER_STATUS_PASSED)))
        text = render_injection_card(
            ledger, derivation.params, notes=derivation.notes,
            session_dir=directory)
        self.store.write_text_artifact(
            session_id, ARTIFACT_INJECTION_CARD, text, job_id=job_id)

    def _card_record(self, entry: Mapping[str, Any], directory: Path) -> Any:
        """会话台账条目 → 注入卡的 ``AssetRecord``：``path`` 取盘上正本的相对路径。

        会话台账只记 ``asset_id``（``<会话标识>/<16 位哈希>``、无扩展名），卡上却要
        写「照抄就能找到的文件」。扩展名从盘上的实际文件解析（走素材读取的同一个
        解析口），不按嗅探规则另编一个——文件名就是内容哈希，编错就指向不存在的文件。
        """
        from ..asset_ledger import AssetRecord

        asset_id = str(entry.get("asset_id") or "")
        number = int(entry["number"])
        name = str(entry.get("name") or "")
        try:
            resource = self.store.resolve_asset_media(asset_id)
            relative = resource.path.resolve().relative_to(
                directory.resolve()).as_posix()
        except Exception as exc:  # noqa: BLE001 - 台账与盘上事实对不上，点名这一件
            raise RuntimeError(
                f"注入卡找不到第 {number} 件素材（{name}）的正本：{asset_id}") from exc
        return AssetRecord(
            name=name, kind=str(entry["kind"]), number=number,
            path=relative, sha256=str(entry["sha256"]))

    def _materialize_director_asset_ledger(
        self, session: Any, directory: Path,
    ) -> None:
        """r2v 打包前把会话台账落成 ``asset-ledger.json``（与 CLI 同形的产物）。

        ``director/pack.py`` 的 ``_picture_sources`` 只认这份文件：它按编号与语义名
        找每张参考图的正本。工作台的登记住在会话状态里（``session.asset_ledger``），
        不落这一份，r2v 打包会当场报「台账是空的」——而且只在真正打包时才炸。

        条目形状走 ``_card_record``：注入卡与打包共用同一份「台账条目 → 盘上正本」
        解析口，两处各拼一次路径就是「换布局时必有一处漏改」的老形态。
        """
        from ..asset_ledger import AssetLedger, save_asset_ledger

        entries = tuple(
            self._card_record(entry, directory) for entry in session.asset_ledger)
        if not entries:
            return
        save_asset_ledger(directory, AssetLedger(entries=entries))

    def _execute_pack(self, session_id: str, job_id: str,
                      cancel_event: threading.Event) -> dict[str, Any]:
        """导演台打包 job（D8 §9.1 / #263）：段表 + 段词 → ``director/pack/`` + zip。

        **顺序是契约**：``prepare_director_pack`` 自己先读齐输入、内存装配、跑完全部
        装配约束，最后才落盘。这里不先建目录再校验——半份包会被用户直接拿去导入，插件
        不会替我们拒绝它（它只会「成功了但少几张图」）。

        zip 已在时**不重建**（续跑不重打包：初始包是计划，续跑只补缺简报），但仍要补
        缺失的简报：续跑只补缺，不把用户已经看过的清单换一版。改词路径是例外，
        强制重打包（#397，见 ``_execute_director_rewrite``）——同一个「zip 已在就
        跳过」的判据只服务续跑，改词走它会拿旧词包冒充新词（文案与实现同步收窄为
        「续跑不重打包、改词必重打包」，#394 US20）。

        打包成功后、写简报前跑一次段缓存三字段核验（#396）：对不上的段整套硬删，
        删除留痕进打包报告、本轮新写简报的点名行。定位不到根明写未核验、越界整轮
        失败零删除——判据与删除件在 ``director/cache_verify``，这里只编排顺序。
        """
        from ..director.film_canvas import film_settings, node_setup_lines
        from ..director.pack import (
            CONTINUITY_DEFAULT,
            prepare_director_pack,
            validate_continuity_mode,
            zip_path_for,
        )
        from ..director.planning import plan_path, read_plan_json

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        if cancel_event.is_set():
            raise JobCancelled(DIRECTOR_PACK_NODE)
        self._emit_progress(session_id, job_id, DIRECTOR_PACK_NODE, "started",
                            stage=step_machine.STEP_PACKING)
        self._write_active_job(session_id, job_id, DIRECTOR_PACK_NODE)
        zip_file = zip_path_for(directory)
        try:
            plan = read_plan_json(plan_path(directory))
            settings = film_settings(self.config.director_settings(), session.brief)
            continuity_mode = validate_continuity_mode(
                str(session.brief.director_continuity_mode or CONTINUITY_DEFAULT))
            if zip_file.is_file():
                report = "\n".join([
                    f"导演包已存在，跳过重建：{zip_file}",
                    "续跑不重打包；改词必重打包（#397）。本次只补缺失的简报。",
                ])
                skipped = True
            else:
                if director_mode_capability(plan.mode).uses_asset_ledger:
                    # 打包器只认 ``asset-ledger.json``（CLI 的素材库台账形态）；
                    # 工作台的登记住在会话状态里，不落这一份就「没有参考图可挂」。
                    self._materialize_director_asset_ledger(session, directory)
                _job, report = prepare_director_pack(
                    directory, plan, settings=settings,
                    continuity_mode=continuity_mode)
                skipped = False
        except ValueError as exc:
            # 装配约束与坏段表都是 ValueError；打包器已点名是哪一条、哪一段，
            # 这里只翻成稳定错误码，不改写那句话（用户要照着它去改）。
            raise DirectorPackFailed(str(exc)) from exc
        if not skipped:
            self.store.register_artifact(
                session_id, ARTIFACT_DIRECTOR_PACK, job_id=job_id)
        # 打包成功后、写简报前核一次段缓存（#396）：这一步必须排在简报之前——本轮
        # 新写的简报要带删除留痕行，核验排在简报之后写出来的简报就成了删除前的旧话。
        # 越界抛 ``CacheOutOfRoot`` 往上走成 job 失败（一个文件不删），不吞成跳过。
        # verdict 随 result 交给 _finish_pack 写段卡留痕（#396）：只留在局部变量里
        # 收尾就读不到，前任那版 _finish_pack 直接引用未定义的 verdict、打包链
        # 每一轮都 NameError 红——留痕必须与删除同轮落进段行（见 _finish_pack_with_cache_notice）。
        from ..director.cache_verify import render_cache_verification_lines

        verdict = self._verify_director_segment_cache(session, plan, directory)
        cache_lines = render_cache_verification_lines(verdict)
        if cache_lines:
            report = "\n".join([report, *cache_lines])
        briefings = self._write_director_briefings(
            session_id, job_id, plan, session, directory, verdict=verdict)
        self._emit_progress(session_id, job_id, DIRECTOR_PACK_NODE, "done",
                            stage=step_machine.STEP_PACKING)
        return {
            "report": report,
            "node_lines": node_setup_lines(settings),
            "skipped": skipped,
            "briefings": briefings,
            # 核验结论随打包结果走（#396）：收尾线程拿不到 _execute_pack 的局部变量，
            # verdict 不进这份结果，段卡的 cache_notice 永远写不进去（删除留痕断在
            # 打包报告里、到不了段卡）。键名带下划线标明它是内部交接件，不进 job 详情。
            "_cache_verdict": verdict,
        }

    def _verify_director_segment_cache(
        self, session: Any, plan: Any, directory: Path,
    ) -> Any:
        """打包时段缓存三字段核验的接线（#396）：定位走唯一读口，越界翻稳定码。

        缓存根走 ``_director_cache_directory`` 同一口（配置读口 + 目录级越界判据）：
        定位不到返回 ``None``，核验件整轮跳过并由报告明写「未能核验段缓存」；
        目录越界在定位口就抛 ``CacheOutOfRoot``，一个文件不删。已通过段名单从
        快照现读（``session.segments``），不另记一份「哪些段通过了」的副本。
        """
        from ..director.cache_verify import verify_segment_cache

        cache_directory = self._director_cache_directory(session.brief)
        passed = frozenset(
            int(row.get("index") or 0) for row in session.segments
            if str(row.get("status") or "") == SEGMENT_STATUS_PASSED)
        try:
            return verify_segment_cache(
                directory, plan, cache_directory=cache_directory,
                passed_segments=passed)
        except ValueError as exc:
            # 逐文件越界在此翻码：与级联同一纪律，核验删到一半被拒也不许留半删
            # 状态冒充成功（assert_files_inside 先全量校验，实际删前已拦住）。
            raise CacheOutOfRoot(
                f"段缓存核验被拒，没有删除任何文件：{exc}") from exc

    def _write_director_briefings(
        self, session_id: str, job_id: str, plan: Any, session: Any,
        directory: Path, *, verdict: Any = None,
        only_segments: frozenset[int] | None = None,
        force_segments: frozenset[int] = frozenset(),
    ) -> list[str]:
        """补写缺失的逐段简报（D8 §8.5 / §4.6）：已存在的不重写。

        ``only_segments`` / ``force_segments``（#394 复审 B4）：打包路径保持「只补缺」
        （续跑不重写用户看过的清单）；改词路径必须**无条件重写被改的那一段**——本段
        正文换了，旧简报会把旧词再端给用户，与段文件/包三处分家。只重写被改段，
        其余简报一字不动。

        简报正文只走 ``wizard_display.render_director_segment_briefing`` 这一份渲染口
        （CLI 与工作台同源）。缓存目录**只用于定位**：配置缺失或路径非法就算了，
        不让一个给人看的清单因为定位信息不可得而整份失败。
        """
        from ..director.cache import cache_dir
        from ..director.cache_verify import (
            cache_deletion_notice,
            render_cache_verification_lines,
        )
        from ..ui.wizard_display import render_director_segment_briefing

        cache_name = str(session.brief.director_cache_name or "")
        cache_root = getattr(self.config, "director_comfy_output_root", None)
        cache_directory: Path | None = None
        if cache_root is not None:
            try:
                cache_directory = cache_dir(
                    cache_root(), cache_name,
                    getattr(session.brief, "director_node_id", ""))
            except (OSError, ValueError):
                cache_directory = None
        # 定位不到缓存根时简报也要明写未核验（#396）：核验整轮跳过不等于这件事
        # 没发生过——「未能核验段缓存」进每一份本轮简报，与打包报告同一句。
        unverified_lines = (
            render_cache_verification_lines(verdict)
            if verdict is not None and not verdict.checked else [])
        written: list[str] = []
        for segment in plan.segments:
            if only_segments is not None and segment.index not in only_segments:
                continue
            name = director_briefing_name(segment.index)
            if (directory / name).is_file() and segment.index not in force_segments:
                continue
            notice = ""
            if verdict is not None:
                notice = cache_deletion_notice(verdict, segment.index)
            text = render_director_segment_briefing(
                plan, segment, directory,
                cache_directory=cache_directory, cache_name=cache_name,
                cache_notice=notice)
            if unverified_lines:
                text = text.rstrip("\n") + "\n\n" + "\n".join(unverified_lines) + "\n"
            self.store.write_text_artifact(session_id, name, text, job_id=job_id)
            written.append(name)
        return written

    def _execute_stage2(self, session_id: str, job_id: str,
                        cancel_event: threading.Event) -> dict[str, Any]:
        """线程里跑的阶段 2 收尾（approve / 交帧之后）——整片组装已于 #410 删除。

        路线分叉全部保留（判据仍走既有唯一真源）：
        - 导演台：``_execute_director_stage2``（规划＋逐段写词，从不经整片）；
        - 新主干文生：``_execute_mainstream_stage2_finish``（逐镜文件即交付）；
        - 其余（base 首尾帧／ref）：整片先写再拆出口已随 #410 全删——这里只做
          **确定性收尾**：注入卡落盘（``_write_film_injection_card``，仍是进收尾前
          最后一件产物）、按交帧事实降级变体并记 ``variant_downgraded``，然后把
          阶段 1 产物原样交回 ``_finish_stage2``。整片视频提示词与中文摘要三件套
          不再产；长片的段循环由 ``_finish_stage2`` 从镜头表另行规划。

        降级与读图口径与删除前同源（``resolve_effective_variant``），保证
        「不交帧」时会话字段的记录面不变；读图本身在整片出口删除后不在收尾里
        再付一次——帧位事实已记进 state，段写词路径按各自口径取它。
        """
        director_session = load_session(self.store.session_directory(session_id))
        if director_session is not None and director_session.brief.is_director:
            return self._execute_director_stage2(
                session_id, job_id, cancel_event, director_session)
        # 新主干文生（#408 写词口径切换、#410 删除整片出口后收口）：逐镜全量词已是
        # 最终产物。判据走 ``is_mainstream_brief`` 唯一真源；这条分叉在假管线
        # 判定之前——桩要证明的正是「新主干不产整片词」。
        if director_session is not None and is_mainstream_brief(
                director_session.brief):
            return self._execute_mainstream_stage2_finish(
                session_id, job_id, cancel_event, director_session)
        # 整片注入卡是进收尾前的最后一件产物（D7 §9 / #257）：入口只此一处，
        # 写失败即本 job 失败。它不进下面的 state / brief，模型看不到它。
        self._write_film_injection_card(session_id, job_id)
        from ..ui.wizard import resolve_effective_variant

        state = dict(director_session.stage_state) if director_session else {}
        brief = self._ref_brief(director_session) if director_session else None
        if brief is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        original = brief.variant
        # 帧路径只读盘面登记（``_stage2_frame_paths``），不触发读图——整片组装
        # 删除后收尾不再需要画面事实来写整片正文（ADR 0045 决定 4：读图回写关闭）。
        paths = self._stage2_frame_paths(state)
        effective = resolve_effective_variant(
            original, "first" in paths, "last" in paths)
        downgraded = ""
        if effective != original:
            brief.variant = effective
            downgraded = f"{original}→{effective}"
            # 降级照向导记录、不静默：会话字段写回之外，日志也要能看出这件事发生过。
            logger.info("阶段 2 按提交的帧位降级（%s）：%s / %s",
                        downgraded, session_id, job_id)
        if paths:
            state["frame_images"] = self._frame_records(paths)
        state.pop(FRAME_SUBMISSION_KEY, None)
        # 桩收尾与真实收尾同形：不读图、不建模型，只落同一份 state/brief 交接
        # （交帧事实已记进 ``frame_images``，与真实路径同一份形状）。
        # 派生出来的 refs 不回写会话文件（与删除前同口径）：交回新副本，不动刚读到
        # 的那一份；降级后的 variant 仍照旧写回。
        # ``director_session`` 在上方已判空（brief 为 None 时抛错），类型收窄后
        # 这里仍是 SessionState；再判一次空只为过类型检查，不改运行时口径。
        assert director_session is not None
        persisted_brief = replace(brief, refs=list(director_session.brief.refs))
        return {"state": state, "brief": persisted_brief,
                "variant_downgraded": downgraded}

    # ------------------------------------------------------------------
    # 导演台阶段 2：规划 + 写段（D8 §8.1 / §8.2）
    # ------------------------------------------------------------------

    def _execute_director_stage2(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, session: Any,
    ) -> dict[str, Any]:
        """导演台阶段 2 的线程体：按帧落位 → ``director/plan.json`` → 逐段写词。

        三件事的**判据全在磁盘上**，不在 job 记录里（spec #253 §16）：``plan.json``
        已在就不重规划；某一段的 ``segment-NN.md`` 已在就不重写。于是中断/重启后的
        ``advance`` 是幂等的——它只会补缺的那几段，不会把用户已经看过的段词换一版。

        规划失败即 job 失败（没有机械回退，ADR 0026）：调用病与回复不合格都由
        ``plan_director_segments`` 抛出，这里不降级成别的分段口径。
        """
        from ..director.planning import (
            plan_path, read_plan_json, write_asset_budget, write_plan_json)

        directory = self.store.session_directory(session_id)
        mode = str(session.brief.director_mode)
        # 开场帧步恒列（#427）：导演台进度清单里这一格永远在，t2v 时报「已跳过」
        # 而不是消失——消失会让用户分不清「本模式不需要」和「忘跑了」。判据只认
        # 「本模式要不要开场首帧」这一件事实（与收图待办同一口径：
        # ``needs_frame_submission_for_brief``），不另写一份模式名单：这里不按
        # mode 字符串分叉，因为 i2v/fl2v 的真实收图走既有待办链、不经本节点。
        if not step_machine.needs_frame_submission_for_brief(session.brief):
            if cancel_event.is_set():
                raise JobCancelled(DIRECTOR_OPENING_NODE)
            self._emit_progress(
                session_id, job_id, DIRECTOR_OPENING_NODE, "skipped",
                stage=step_machine.STEP_STAGE2)
        state = dict(session.stage_state)
        # #435：定版镜头表只有 ``shot_table`` 一键（旧 ``mainstream_shot_table``
        # 已删），这里直接读唯一键，不再有「优先/回退」两路口径。
        shot_table = str(state.get("shot_table") or "").strip()
        if not shot_table.strip():
            # 没有分镜表就没有可规划的叙事单元（与向导同一道前置闸）：不拿空表让
            # 模型自由发挥，也不假装成功。
            raise RuntimeError(
                "导演台路线：会话里没有分镜表（阶段 1 产物缺失），无法做段规划")

        plan_file = plan_path(directory)
        context: _DirectorWriteContext | None = None
        if plan_file.is_file():
            # 续跑只认**当初定案的那张表**：未知段类型 / 非法帧数 / Σ 导出 ≠ 总帧
            # 都在 ``read_plan_json`` 里抛，绝不拿错表往下写段。写段入参（定义块/
            # 尾帧描述）等真要写缺段时按**本会话**重建（见 ``_director_resume_context``）。
            plan = read_plan_json(plan_file)
            if (director_mode_capability(plan.mode)
                    != director_mode_capability(mode)):
                raise ValueError(
                    f"director/plan.json 的模式是 {plan.mode}，与本次会话的 {mode} "
                    "不一致：不能拿错表续跑")
        else:
            plan, context = self._plan_director_project(
                session_id, job_id, cancel_event, session, state, shot_table, mode,
                directory)
            write_plan_json(plan_file, plan)
            if context.budget is not None:
                # 预算紧随段表落盘（写段只能在本段预算里选图，#188）；非 r2v 的
                # ``write_asset_budget`` 本身不写文件。续跑不重写预算——那是规划期
                # 的产物，重写会用「现在的台账」覆盖「当初定案的那份」。
                write_asset_budget(directory, context.budget)
        hard_cuts = self._director_hard_cut_segments(plan)
        # 主流 fl2v 首帧词批量产出（#430）：硬切段集只认 i2v（ADR 0043），fl2v
        # 的有槽段是段循环逐段的连续段——但收尾闸要在阶段二出口就挂出首帧词
        # 审批卡（不接打包），卡挂出来之前词必须在盘上，否则用户点批准时决议
        # 面会以「词文件不见了」422（#386 同口径：卡必须指向真文件）。这里只
        # 补产缺着的词、不挂卡（挂卡仍由收尾闸一处判），与 i2v 批次同一形态；
        # 准入谓词走 ``is_mainstream_fl2va``（#466），不再在此手拼两字段合取。
        if is_mainstream_fl2va(director_mode_capability(mode)):
            self._write_director_firstframe_batch(
                session_id, job_id, cancel_event, session, plan, directory)
        descriptions: dict[int, str] | None = None
        if hard_cuts:
            # 先图后词的顺序是契约（ADR 0043）：段 2..N 的**首帧词**先批量产出、挂
            # 审批待办；段图齐了、读完图，才拿逐段起点描述去写它们的段词。
            # 新主干 i2v（#428）两道门分列：先行核对帧词批准门（文字裁定事实），
            # 未批准的段不写运动词、只写开场段；批准后才取首帧词文本作起点。
            self._write_director_firstframe_batch(
                session_id, job_id, cancel_event, session, plan, directory)
            firstframe_approved = True
            if is_mainstream_brief(session.brief):
                firstframe_approved = self._director_firstframe_approved(
                    session_id, plan, directory)
            descriptions = (
                self._director_segment_start_descriptions(
                    session_id, plan, directory, brief=session.brief)
                if firstframe_approved else None)
        # fl2v 双批准门在阶段 2 出口的落点（#430）：有首帧槽或尾帧槽的段型，其运动词
        # 要等该段帧词经人批准。主流 fl2v 首轮只写无槽段（开场之外的 ``continue`` 等）；
        # 有槽段的运动词由段循环在批准后逐段补写（``_director_segment_step`` 的审批步
        # 只挡在「该段还没写运动词」时——已批准且已写过的段不重挡）。旧链 fl2v 一字不变。
        # 准入走 ``is_mainstream_fl2va`` 谓词（#466）：主流面与帧变体合取只此一处口径。
        fl2v_unapproved: set[int] = set()
        if is_mainstream_fl2va(director_mode_capability(mode)):
            from ..director.frames import needs_first_frame_image as _needs_first
            # 跳过集改判据为**槽位感知**（#430 复审修订）：原「有任一槽且双批才写」
            # 实测死循环——第 1 段有首帧槽却根本没有 frame 审批要过（开场批
            # 已在开场图交图闸之后）、ending/camera_same 无首帧槽也拿不到首帧
            # 审批，于是恒被跳过、段词永缺、续跑判回阶段 2 无限起包。阶段 2 的
            # 出口真正要挡的只有一段运动词的**起点**：它吃本段首帧词文本（#428
            # 同口径），所以只有「有首帧槽且该槽未批」的段在阶段 2 跳过；尾帧
            # 槽的批准发生在段循环里（尾帧词产于段循环、且其生产要吃段运动词
            # 事实，现在就要求双批＝永远等不到尾帧词），挡在尾帧词与成片之间，
            # 不进阶段 2 的出口判据。双批合起来仍覆盖票面两句：帧词批准才写
            # 该段运动词（首帧批挡运动词）、尾帧批才把本段成片交出去。
            # 第 1 段豁免与收尾闸同款（#430）：opening 在 fl2v 同样有首帧槽，
            # 但它的首帧词压根不在段循环里产生（开场画的事实在交开场图时已收），
            # 也就永远不会有一张 ``director_firstframe_review`` 等着批——把它
            # 塞进跳过集＝第 1 段运动词永缺、续跑判回阶段 2（本票实测：段 1
            # 词文件缺席、续段判据又不达标）。判据与闸函数的 ``index == 1``
            # 豁免同一条线，不各写一份。
            fl2v_unapproved = {
                segment.index for segment in plan.segments
                if segment.index > 1
                and _needs_first(segment.type, mode)
                and not self._director_frame_prompt_approved(
                    session, segment.index,
                    step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)
            }
        written = self._write_director_project(
            session_id, job_id, cancel_event, session, state, mode,
            directory, plan, context,
            # 描述齐了才允许写硬切段词；还没齐就只写第 1 段，等用户在各自图交回后
            # 由下一次阶段 2 job 续写（N=1 时 hard_cuts 为空，走原路径）。
            opening_only=bool(hard_cuts) and descriptions is None,
            segment_start_descriptions=descriptions,
            skip_segments=fl2v_unapproved)
        for item in written:
            self.store.register_artifact(
                session_id, director_segment_prompt_name(item.index), job_id=job_id)
        rows = _director_segment_rows(
            session_id, plan, directory, list(session.segments))
        return {
            "state": state,
            "brief": session.brief,
            "variant_downgraded": "",
            "director": True,
            "segments": rows,
        }

    def _director_registry(self, session: Any) -> tuple[tuple[int, str], ...]:
        """r2v 的素材登记表：``(全局编号, 语义名)``，编号与台账一致。

        走 ``ref_asset_registry``（与 CLI/多参同一条取数口）并把 ``_ref_brief`` 交进去：
        工作台会话的 brief 本身不带 ``refs``，台账才是唯一真源——不经过 ``_ref_brief``
        这里会拿到空登记，规划师就看不清可挑的图。
        """
        from ..generation import ref_asset_registry

        return tuple(
            (item.picture, item.name)
            for item in ref_asset_registry(
                session.stage_state, self._ref_brief(session)))

    def _director_ref_context(
        self, session: Any, state: dict[str, Any], directory: Path, mode: str,
    ) -> tuple[tuple[tuple[int, str], ...], Any]:
        """r2v 的登记表与全片英文定义块：**只生成一次**，盘上那份登记一致就复用。

        定义块是六节外壳的第 1、3 节，逐段重复；它在规划之前就位（规划吃它的闭包算
        预算），改写素材是阶段 1 的中文 ``subject_defs``——直接复制进段就是半份空定义
        （``refdefs`` 模块头记着 2026-11-01 的现场）。缓存判据包含登记表：台账变了，
        旧定义里的编号/语义名就对不上，必须重写。

        非 r2v 没有参考素材，返回空表与 ``None``（写段也不会用到）。
        """
        if not director_mode_capability(mode).uses_asset_ledger:
            return (), None
        from ..director import refdefs

        registry = self._director_registry(session)
        cached = refdefs.load_ref_sections(directory)
        if (cached is not None and refdefs.has_sections(cached)
                and cached.registry == registry):
            return registry, cached
        if self.fake_pipeline:
            from .fake_pipeline import director_ref_sections

            sections = director_ref_sections(registry)
        else:
            sections = refdefs.build_ref_sections(
                material=str(state.get("subject_defs", "")),
                registry=registry, llm=build_chat_model())
        refdefs.save_ref_sections(directory, sections)
        return registry, sections

    def _plan_director_project(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, session: Any, state: dict[str, Any],
        shot_table: str, mode: str, directory: Path,
    ) -> tuple[Any, _DirectorWriteContext]:
        """跑一次导演台规划，交回段表与**本次执行**的写段上下文（含预算）。"""
        from ..director.planning import plan_director_segments
        from ..director.prompts import (
            per_shot_prompts_from_state, visual_decision_source)
        from ..segment_prompts import frame_anchor_context, render_revision_context

        self._emit_progress(
            session_id, job_id, DIRECTOR_PLAN_NODE, "started",
            stage=step_machine.STEP_STAGE2)
        self._write_active_job(session_id, job_id, DIRECTOR_PLAN_NODE)
        # r2v 的登记表与英文定义块在**规划之前**就位（#268）：规划师按登记编号挑图，
        # 预算闭包读的也是这份定义块。桩模式同样生一份（确定性的英文两节）。
        registry, sections = self._director_ref_context(
            session, state, directory, mode)
        # #448：资产类别在规划之前取一次——规划预算、写段预算、改词都用这同一份；
        # 非 r2v 没有参考素材，空表即不改变旧路径。
        kinds = (self._ref_asset_kinds(session)
                 if director_mode_capability(mode).uses_asset_ledger else {})
        subject_definitions = (sections.subject_definitions
                               if sections is not None else "")
        if self.fake_pipeline:
            from .fake_pipeline import director_plan

            plan = director_plan(mode, session.brief.duration)
            budget = None
            if director_mode_capability(mode).uses_asset_ledger:
                # 预算仍由**真实**的闭包/锚降级算出（桩只替规划师挑了哪几张）。
                from ..director.planning import build_asset_budget

                numbers = tuple(number for number, _name in registry)
                budget = build_asset_budget(
                    plan,
                    {segment.index: numbers for segment in plan.segments},
                    subject_definitions=subject_definitions, registry=registry,
                    kinds=kinds or None)
            context = _DirectorWriteContext(
                shot_table=shot_table,
                # #451：终审修订后的逐镜词从本会话 state 现取（不是旧快照）：
                # 终审 revise 只改 ``per_shot_prompts``，阶段 2 写段要吃到定稿。
                per_shot_prompts=per_shot_prompts_from_state(state),
                sections=sections, registry=registry,
                kinds=kinds, budget=budget,
                # #324：桩分支同样**显式**填起点画面的两个槽位（与真实分支同形）。
                # 桩不读图、也没有图可读：填「盘上没有、没有描述」，而不是让字段
                # 悄悄吃默认值——漏传与「本来就没有」在用例里必须分得开。
                start_frame=False, start_frame_description="",
                # #298／#299／#300：桩模式同样显式填两个块的槽位；两个块都从**本会话**
                # 的 stage_state 现渲染（与真实分支、续跑重建同一份口径）。
                revision_context=render_revision_context(state),
                visual_decision=visual_decision_source(state, shot_table))
        else:
            from ..ui.wizard_director import prepare_director_still_facts

            # 新主干 i2v（#428）：开场读图注入关闭——规划师不看开场读图描述，
            # 起点画面以本段首帧词文本为准（#419 base 首帧章同口径）。判据只问
            # ``is_mainstream_brief`` 一份，不按 director_mode 字面量分叉：旧链
            # i2v 的规划/写段读图口径一字不变。关闭面要连「读图取数」一起关掉，
            # 只把描述清空仍会为一张根本不用的图付视觉调用、且读图失败还会把
            # 已关的路重新拦死；图存在性仍从盘上事实取（给图行要点名真图）。
            mainstream_i2v = is_mainstream_brief(session.brief)
            if mainstream_i2v:
                from ..director.frames import FIRST_SEGMENT_TYPE, needs_first_frame_image
                from ..director.pack import film_end_still, start_still

                start_frame_present = (
                    needs_first_frame_image(FIRST_SEGMENT_TYPE, mode)
                    and start_still(directory, position=1) is not None)
                # 全片尾帧与开场首帧同一取数口的另一半：i2v 无全片尾帧槽，
                # 描述恒空（与旧链 i2v 该槽恒空同形），不读图、不落 sidecar。
                film_end_present = (
                    director_mode_capability(mode).frame_variant == FRAME_VARIANT_FL2VA
                    and film_end_still(directory) is not None)
                planning_start_description = ""
                context_start_description = ""
                context_film_end = film_end_present
                context_film_end_description = ""
            else:
                # #324：两张用户交来的图一次取齐，盘面判断与描述同源（与 CLI 规划前
                # 共用 ``prepare_director_still_facts``，同一场失败不在两处说成两件事）。
                facts = prepare_director_still_facts(directory, mode)
                if not facts.ok:
                    # 点名是哪张图、原样带回病因：用户手上两张可换，只说「读图失败」
                    # 等于没给病因。兜底与拼装住 ``_still_failure_reason`` 一处。
                    reason = _still_failure_reason(facts)
                    raise RuntimeError(f"{reason}：没有做段规划、没有写段")
                start_frame_present = facts.start_frame
                planning_start_description = facts.start_frame_description
                context_start_description = facts.start_frame_description
                context_film_end = facts.film_end
                context_film_end_description = facts.film_end_description
            result = plan_director_segments(
                shot_table, session.brief.duration, build_chat_model(),
                mode=mode,
                # 与 base 的规划调用同源：真实关键帧画面压过分镜表、修订按优先序注入。
                frame_context=frame_anchor_context(state),
                revision_context=render_revision_context(state),
                film_end_description=context_film_end_description,
                start_frame_description=planning_start_description,
                registry=registry,
                subject_definitions=subject_definitions,
                kinds=kinds or None,
            )
            plan = result.plan
            context = _DirectorWriteContext(
                shot_table=shot_table,
                per_shot_prompts=per_shot_prompts_from_state(state),
                sections=sections,
                registry=registry,
                kinds=kinds,
                film_end=context_film_end,
                film_end_description=context_film_end_description,
                # #324：当轮规划这个构造点把起点画面事实填进上下文；写段出口与
                # 续跑重建都从这份显式上下文取值，不读任何实例级残留。
                # 新主干 i2v（#428）：起点画面以本段首帧词文本为准——上下文只带
                # 「盘上有首帧图」这一事实槽，描述恒空、不读图（#419 同口径）。
                start_frame=start_frame_present,
                start_frame_description=context_start_description,
                budget=result.budget,
                # #298／#299／#300：两个上下文块都从本会话阶段 1 产物渲染；修订块
                # 只取待落地那部分（共享渲染器的判据，这里不另判一次）。
                revision_context=render_revision_context(state),
                visual_decision=visual_decision_source(state, shot_table),
            )
        if cancel_event.is_set():
            raise JobCancelled(DIRECTOR_PLAN_NODE)
        self._emit_progress(
            session_id, job_id, DIRECTOR_PLAN_NODE, "done",
            stage=step_machine.STEP_STAGE2)
        return plan, context

    def _director_resume_context(
        self, directory: Path, session: Any, mode: str, shot_table: str,
    ) -> _DirectorWriteContext:
        """续写缺段时的上下文：**只从本会话的盘上事实**重建，不继承任何别的执行。

        定义块、全片尾帧与开场首帧描述都可能已经在盘上（上一轮或 CLI 产出）：写段
        请求要与当初规划时看到的一致，所以按本会话目录重新取一份。预算**不取**——
        续跑没有重新规划，预算文件是规划期的产物，不该被覆盖。
        """
        from ..director.prompts import (
            per_shot_prompts_from_state, visual_decision_source)
        from ..segment_prompts import render_revision_context
        from ..ui.wizard_director import prepare_director_still_facts

        # 定义块与登记表只从本会话的盘上事实取：缓存命中就复用；盘上没有（例如
        # 段表已落盘、定义块被删）就重生成一次——续写段词没有定义块就是半份空定义。
        registry, sections = self._director_ref_context(
            session, session.stage_state, directory, mode)
        # #448：续写缺段的写段预算/超限先舍道具要与当轮规划同一份类别表；按本会话
        # 盘上事实重算，不读实例残留。
        kinds = (self._ref_asset_kinds(session)
                 if director_mode_capability(mode).uses_asset_ledger else {})
        # #324：起点/终点画面事实与当轮规划同一个取数口（描述命中 sidecar 不重读）。
        # 续写缺段必须与首写看到**同一份**描述，否则续写段词会悄悄换口径。
        # 新主干 i2v（#428）续跑同口径关闭读图：与当轮规划同一个分叉点，
        # 不在这里另判一份「是不是新主干」。
        if self.fake_pipeline:
            # 桩模式不读图（无视觉模型）：与当轮规划的桩分支同形——「盘上没有图、
            # 没有描述」。i2v 多段的完整写段（#379 复审 B）会走到这条续跑路径，不能
            # 让它去打真实视觉模型，否则 CI 无密钥当场失败。
            film_end = False
            film_end_description = ""
            start_frame = False
            start_frame_description = ""
        elif brief_mainstream_surface(session.brief):
            # 续跑主流面分支按会话 brief 自身描述符判（#457 复审）：旧判据
            # ``is_mainstream_brief(session.brief)`` 只看会话路线，不是计划模式串；
            # 宽松查询兼容只有模式盘面事实的旧会话与测试夹具。
            from ..director.frames import FIRST_SEGMENT_TYPE, needs_first_frame_image
            from ..director.pack import film_end_still, start_still

            film_end = (
                director_mode_capability(mode).frame_variant == FRAME_VARIANT_FL2VA
                and film_end_still(directory) is not None)
            film_end_description = ""
            start_frame = (
                needs_first_frame_image(FIRST_SEGMENT_TYPE, mode)
                and start_still(directory, position=1) is not None)
            start_frame_description = ""
        else:
            facts = prepare_director_still_facts(directory, mode)
            if not facts.ok:
                reason = _still_failure_reason(facts)
                raise RuntimeError(f"{reason}：不能续写段词")
            film_end = facts.film_end
            film_end_description = facts.film_end_description
            start_frame = facts.start_frame
            start_frame_description = facts.start_frame_description
        state = dict(session.stage_state)
        return _DirectorWriteContext(
            shot_table=shot_table,
            # #451：续写缺段与当轮写段同源——终审定稿逐镜词从本会话盘上事实重建，
            # 续跑不能丢逐镜词（与镜头表、修订块同一份「不读实例残留」纪律）。
            per_shot_prompts=per_shot_prompts_from_state(state),
            sections=sections,
            registry=registry,
            kinds=kinds,
            film_end=film_end,
            film_end_description=film_end_description,
            start_frame=start_frame,
            start_frame_description=start_frame_description,
            # #298／#299／#300：两个上下文块必须与当轮规划同源。两块都从这里
            # **按本会话**（``session.stage_state``，也就是本会话盘上事实）现渲染，
            # 绝不读 runner 上的实例属性。
            revision_context=render_revision_context(state),
            visual_decision=visual_decision_source(state, shot_table),
        )

    def _write_director_project(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, session: Any, state: dict[str, Any],
        mode: str, directory: Path, plan: Any,
        context: _DirectorWriteContext | None, *,
        opening_only: bool = False,
        segment_start_descriptions: dict[int, str] | None = None,
        skip_segments: set[int] | None = None,
    ) -> list[Any]:
        """写缺的段词（已在盘上的一段都不碰）并交回本轮写出的清单。

        ``context`` 为 ``None`` ＝ 本轮是续跑（没有重新规划）：此时按**本会话**的
        盘上事实现建上下文，绝不读任何实例级残留。

        ``opening_only`` 只服务 i2v 多段的阶段 2 首轮（#386）：段 2..N 的段首帧图
        还没交，硬切段词缺「本段起点画面」事实，写不了也不该写。这里只写第 1 段；
        用户在各自图交回、读完图后，下一次阶段 2 再把缺的硬切段一次补齐。

        ``skip_segments`` 是 fl2v 双批准门在阶段 2 出口的落点（#430）：段号在此集合里
        的段本轮不写运动词（帧词还没经人批准），等段循环批准后逐段补写。

        ``segment_start_descriptions`` 是硬切段的逐段起点文本（#382/#428）：只在
        图与词都齐了之后由调用方传进来；缺项时组装口不出块（#428 删缺描述抛错），
        这里不兜底猜、不回退开场描述。
        """
        from ..director.prompts import segment_path, write_director_segments

        skip = skip_segments or set()
        missing = [
            segment for segment in plan.segments
            if segment.index not in skip
            and (not opening_only or segment.index == 1)
            and not segment_path(directory, segment.index).is_file()
        ]
        if not missing:
            return []
        self._emit_progress(
            session_id, job_id, DIRECTOR_WRITE_NODE, "started",
            stage=step_machine.STEP_STAGE2)
        self._write_active_job(session_id, job_id, DIRECTOR_WRITE_NODE)
        # #379 复审 B：i2v 多段的**完整写段**（所有段图都交回之后）走真实写段路径 +
        # ``StubChatModel``，端到端用例才能在请求进模型那一刻断言「第 2 段的写段请求
        # 带本段读图描述与累积修订」。首轮的「只写第 1 段」仍走下面的桩文本——那条
        # 路径不经模型，没有可断言的请求；单段 i2v 与 fl2v/t2v 也保持原样。
        route_i2v_write_through_model = (
            self.fake_pipeline
            and director_mode_capability(plan.mode).frame_variant == FRAME_VARIANT_I2VA
            and len(plan.segments) > 1 and not opening_only)
        if (self.fake_pipeline
                and not director_mode_capability(plan.mode).uses_asset_ledger
                and not route_i2v_write_through_model):
            from types import SimpleNamespace

            from .fake_pipeline import director_segment_prompt

            written: list[Any] = []
            for segment in missing:
                path = segment_path(directory, segment.index)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    director_segment_prompt(plan, segment) + "\n", encoding="utf-8")
                written.append(SimpleNamespace(index=segment.index, path=path))
        else:
            if context is None:
                # 续写上下文的镜头表与规划期同源（#435）：唯一键 ``shot_table``，
                # 与 ``_execute_director_stage2`` 取数同口径，避免首写/续写分家。
                resume_table = str(state.get("shot_table") or "").strip()
                context = self._director_resume_context(
                    directory, session, mode, resume_table)
            sections = context.sections
            if self.fake_pipeline:
                # r2v 的桩只替「谁写这段正文」：归一、六节校验、段内素材子集与
                # ``assets-in-segment.json`` 落盘全部走真实写段路径。桩另写一份
                # 子集就是「产物形状随开关变」，CI 也证明不了 #268 的接线。
                from .fake_pipeline import (
                    StubChatModel, director_segment_prompt, director_segment_reply,
                )

                if director_mode_capability(plan.mode).uses_asset_ledger:
                    llm = StubChatModel(director_segment_reply())
                else:
                    # i2v 多段（复审 B）：桩回一份三字段合格正文；写段请求仍由真实的
                    # ``build_segment_request`` 组装，``StubChatModel`` 把收到的请求
                    # 记下来供 e2e 断言。
                    llm = StubChatModel(director_segment_prompt(plan, plan.segments[0]))
            else:
                llm = build_chat_model()
            if opening_only:
                # i2v 多段首轮只写第 1 段（#386）。不能走
                # ``write_director_segments``——它按整表逐段写，硬切段缺齐了图与
                # 词时起点文本不齐、块成不了形；也不能传「只含第 1 段的子 plan」——表头与开场句都读
                # ``len(plan.segments)``，子 plan 会把「Segment 1/2」写成「1/1」、
                # 把「用户提供的首帧图」写成「全片只有这一段」。
                written = self._write_director_opening_segment(
                    plan, missing[0], context, directory,
                    # #404：单段入口也带同一张锁定卡，别让首轮第 1 段落成「无卡」。
                    film_lock=FilmLockCard.from_state(state))
                # 从这里直接收尾：余下的整表路径不该把第 1 段再写一次（已落盘）。
                if cancel_event.is_set():
                    raise JobCancelled(DIRECTOR_WRITE_NODE)
                self._emit_progress(
                    session_id, job_id, DIRECTOR_WRITE_NODE, "done",
                    stage=step_machine.STEP_STAGE2)
                return written
            written = write_director_segments(
                plan, llm=llm, session_dir=directory,
                shot_table=context.shot_table,
                sections=(sections.as_mapping() if sections is not None else None),
                registry=context.registry,
                kinds=context.kinds or None,
                film_end=context.film_end,
                film_end_description=context.film_end_description,
                # #324：起点画面事实从**同一份**写段上下文取值（当轮规划或续跑重建
                # 各自的那一份），首写与续写同源、互不串味。
                start_frame=context.start_frame,
                start_frame_description=context.start_frame_description,
                # #382/#428：硬切段只认映射里本段自己的起点文本；缺项组装口不出块。
                segment_start_descriptions=segment_start_descriptions,
                # #298：两个上下文块从**同一份**写段上下文取值，首写与续跑同源。
                revision_context=context.revision_context,
                visual_decision=context.visual_decision,
                # #451：终审定稿逐镜词同源透传（当轮规划或续跑重建各取自己那份）。
                per_shot_prompts=context.per_shot_prompts,
                # 续跑只补缺的段：已在盘上的段词是用户已经看过的产物，不重写、不重付。
                only_missing=True,
                # 全片锁定卡（#404）：首写与续写、单段与整表都从同一份 state 取卡，
                # 造型锁定/排除项/无配乐/缺陷按段轮转逐字注入每段官方字段。
                film_lock=FilmLockCard.from_state(state),
            )
        if cancel_event.is_set():
            raise JobCancelled(DIRECTOR_WRITE_NODE)
        self._emit_progress(
            session_id, job_id, DIRECTOR_WRITE_NODE, "done",
            stage=step_machine.STEP_STAGE2)
        return written

    @staticmethod
    def _director_hard_cut_segments(plan: Any) -> list[Any]:
        """i2v 多段的硬切段（段 2..N）：只有这些段要先图后词（ADR 0043）。

        判据问给图契约（``needs_first_frame_image``），不写段类型字面量：段表若把
        第 2 段写成别的类型，i2v 的规划校验早已拒绝，这里不应「猜一个类型」。
        """
        from ..director.frames import needs_first_frame_image

        if director_mode_capability(plan.mode).frame_variant != FRAME_VARIANT_I2VA:
            # fl2v 的 camera_cut/ending 也有首帧槽，但它们是段循环里逐段产词、逐段
            # 交图的连续段，不是「一次挂出 N 段词等审批」的硬切段；先图后词只属于
            # i2v 多段（ADR 0043）。按段类型判不够——camera_cut 在两种模式下都合法。
            return []
        return [
            segment for segment in plan.segments
            if segment.index > 1
            and needs_first_frame_image(segment.type, plan.mode)
        ]

    def _write_director_firstframe_batch(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, session: Any, plan: Any,
        directory: Path,
    ) -> list[int]:
        """批量补齐段 2..N 的段首帧词（#386）：盘上已有就跳过，失败点名段号即中止。

        为什么失败要中止整个阶段 2，而不是像 CLI 批量入口那样「记 failed 继续」：
        工作台的下一步是**挂审批待办**——缺词的段没有可审的东西，继续挂出来的是一张
        指向空文件的卡。CLI 不阻塞其余段的词（ADR 0043 零依赖），工作台这里宁可整次
        失败、让用户重推（重推只补缺，不重付已写出的段）。
        """
        from ..director.firstframe import firstframe_path, write_firstframe_prompts

        segments = self._director_hard_cut_segments(plan)
        if not segments:
            # 主流 fl2v（#430）：硬切段集恒空（ADR 0043 只认 i2v），但阶段二
            # 出口要给有首帧槽的段先把词产齐（收尾闸要挂审批卡，卡须指向真
            # 文件，见 ``_execute_director_stage2`` 的 fl2v 补产支）。段集按
            # 给图契约现推（段 2..N 有首帧槽），不在这里抄段类型字面量；路线准入
            # 走 ``is_mainstream_fl2va`` 谓词（#466）。
            if is_mainstream_fl2va(director_mode_capability(plan.mode)):
                from ..director.frames import needs_first_frame_image

                segments = [
                    segment for segment in plan.segments
                    if segment.index > 1
                    and needs_first_frame_image(segment.type, plan.mode)
                ]
            if not segments:
                return []
        node = DIRECTOR_FIRSTFRAME_BATCH_NODE
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_STAGE2)
        self._write_active_job(session_id, job_id, node)
        written: list[int] = []
        if self.fake_pipeline:
            from . import fake_pipeline

            for segment in segments:
                path = firstframe_path(directory, segment.index)
                if path.is_file():
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(
                    path,
                    fake_pipeline.director_firstframe_prompt(segment).rstrip() + "\n")
                written.append(segment.index)
        else:
            from ..image_config import load_frame_image_model

            results = write_firstframe_prompts(
                plan, llm=build_chat_model(),
                shot_table=str(session.stage_state.get("shot_table") or ""),
                brief=session.brief, session_dir=directory,
                model=load_frame_image_model(), state=session.stage_state)
            failures = [
                str(result.error or f"第 {result.position} 段段首帧词没有产出")
                for result in results if result.status == "failed"]
            if failures:
                raise RuntimeError("；".join(failures))
            written = [
                result.position for result in results
                if result.status == "written"]
        if cancel_event.is_set():
            raise JobCancelled(node)
        for number in written:
            self.store.register_artifact(
                session_id, director_first_frame_prompt_name(number), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_STAGE2)
        return written

    @staticmethod
    def _director_frame_prompt_approved(
        session: Any, number: int, kind: str,
    ) -> bool:
        """某段某档帧词是否经人批准（#430）：只认快照里该 kind 最近一次裁定。

        与 ``_director_firstframe_approved`` 同一种文字裁定事实：没有记录、仍
        pending、或最近一次是 revise（重出未落地）都算未批。不新造审批状态——
        批准事实住在待办快照里，步进机每次现判，崩溃重启后同一份事实仍在。
        """
        latest: dict[str, Any] | None = None
        for item in session.action_items:
            if str(item.get("kind") or "") != kind:
                continue
            if int(item.get("segment_index") or 0) == number:
                latest = dict(item)
        if latest is None or str(latest.get("status")) == "pending" \
                or str(latest.get("decision")) != step_machine.DECISION_APPROVE:
            return False
        return True

    def _director_firstframe_approved(
        self, session_id: str, plan: Any, directory: Path,
    ) -> bool:
        """帧词批准门（#428）：新主干 i2v 写硬切段运动词前，该段首帧词必须经人批准。

        返回 ``False`` ＝ 帧词批准门未通过（文字裁定事实）：没有审批记录、仍
        pending、或最近一次是 revise（重出未落地）的段，本轮不写其运动词，只
        写开场段；批准事实只认快照里的 ``director_firstframe_review`` 最近裁定
        （与阶段 2 收尾门同一份记录，不另造审批状态）。与先图后词闸（图存在性
        事实，见 ``_director_segment_start_descriptions`` 返回 ``None``）分列：
        用户在阶段 2 收尾看到的是哪一张待办卡，就知道是哪一条门在拦。
        """
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"帧词批准门：会话文件读不到：{session_id}")
        latest: dict[int, dict[str, Any]] = {}
        for item in session.action_items:
            if str(item.get("kind") or "") != \
                    step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW:
                continue
            number = item.get("segment_index")
            if number is None:
                continue
            latest[int(number)] = dict(item)
        for segment in self._director_hard_cut_segments(plan):
            review = latest.get(segment.index)
            if review is None or str(review.get("status")) == "pending" \
                    or str(review.get("decision")) != step_machine.DECISION_APPROVE:
                return False
        return True

    def _director_segment_start_descriptions(
        self, session_id: str, plan: Any, directory: Path,
        brief: Any = None,
    ) -> dict[int, str] | None:
        """硬切段的逐段起点画面文本（#382 起点映射，#428 改以首帧词文本为准）。

        **每一段**的段图都交回才返回；新主干 i2v（#428）映射值改取本段已批准
        首帧词正文（``director/firstframe-NN.md``）——批准事实由调用方的帧词批
        准门先行核对，这里只负责把文本取齐。旧链 i2v 仍走逐段读图描述，口径
        一字不变。任一段缺图（或旧链读图为空）返回 ``None``，调用方只写第 1 段。
        """
        from ..director.firstframe import (
            firstframe_path,
            get_segment_first_frame_description,
        )
        from ..director.pack import start_still

        segments = self._director_hard_cut_segments(plan)
        if not segments:
            # 主流 fl2v 的接打包前闸在 ``_director_firstframe_gate`` 里统一判
            # （#430）：那里返回非 None 时收尾已挂卡停机，本函数只被硬切段非空
            # 的 i2v 走到、或闸放行后的续算——fl2v 在这里直接返回 None 是对的
            # （起点文本映射对 fl2v 无事可做，不在这里再判一遍批准）。
            return None
        mainstream_i2v = brief is not None and is_mainstream_brief(brief)
        descriptions: dict[int, str] = {}
        for segment in segments:
            still = start_still(directory, segment.index)
            if still is None:
                return None
            if mainstream_i2v:
                # 起点文本以批准后的首帧词正文为准（#428）：不再读图取描述。
                text_path = firstframe_path(directory, segment.index)
                if not text_path.is_file():
                    return None
                text = text_path.read_text(encoding="utf-8").strip()
                if not text:
                    return None
                descriptions[segment.index] = text
                continue
            if self.fake_pipeline:
                from . import fake_pipeline

                descriptions[segment.index] = (
                    fake_pipeline.director_firstframe_still_description(segment))
                continue
            description = get_segment_first_frame_description(
                directory, segment.index, image_path=still)
            if description is None or not str(description).strip():
                return None
            descriptions[segment.index] = str(description)
        return descriptions

    def _write_director_opening_segment(
        self, plan: Any, segment: Any, context: _DirectorWriteContext,
        directory: Path, *, film_lock: FilmLockCard | None = None,
    ) -> list[Any]:
        """只写第 1 段（i2v 多段首轮，#386）：走与批量写段同一套校验与硬失败。

        为什么不用 ``write_director_segment``（公开单段入口）：它不收开场首帧图的两个
        事实（``start_frame`` / ``start_frame_description``，#322），第 1 段的
        「开场首帧画面」块会静默消失。为什么不能传「只含第 1 段的子 plan」：表头与
        开场句读 ``len(plan.segments)``，子 plan 会把「Segment 1/2」写成「1/1」、
        把「用户提供的首帧图」写成「全片只有这一段」。所以这里复用批量入口的
        组装与有界重写（``build_segment_request`` + ``_write_validated``），只把
        落盘循环缩到这一段；缺陷（单段公开入口缺首帧事实）已写进 #386 报告。
        """
        from ..director.prompts import (
            DIRECTOR_SEGMENT_WRITER_ROLE,
            DirectorSegmentRejectedError,
            _resolve_visual_decision,
            _write_validated,
            build_segment_request,
            rejected_segment_path,
            segment_path,
            write_segment_assets,
        )

        sections = (
            context.sections.as_mapping() if context.sections is not None else None)
        # 「字符串或按段工厂」的求值口径只有 ``director/prompts`` 那一处，别在这里
        # 复写一份 callable 判据（块首镜头号按段变化，写错一份就整块注错段）。
        visual = _resolve_visual_decision(context.visual_decision, segment)
        request = build_segment_request(
            plan, segment, shot_table=context.shot_table, sections=sections,
            film_end=context.film_end,
            film_end_description=context.film_end_description,
            start_frame=context.start_frame,
            start_frame_description=context.start_frame_description,
            revision_context=context.revision_context,
            visual_decision=visual,
            per_shot_prompts=context.per_shot_prompts,
            film_lock=film_lock)
        result = _write_validated(
            plan, segment, llm=build_chat_model(), base_request=request,
            sections=sections, role=DIRECTOR_SEGMENT_WRITER_ROLE,
            label=f"第 {segment.index} 段导演台写段",
            registry=context.registry, budget=context.budget,
            kinds=context.kinds or None,
            previous_text="", film_lock=film_lock)
        if result is None:
            raise RuntimeError(
                f"第 {segment.index} 段导演台写段调用失败："
                "失败原因见上一行警告；已落盘的段可续跑复用")
        text, issues, record = result
        errors = tuple(issue for issue in issues if issue.severity == "error")
        if errors:
            rejected = rejected_segment_path(directory, segment.index)
            rejected.parent.mkdir(parents=True, exist_ok=True)
            rejected.write_text(text.rstrip() + "\n", encoding="utf-8")
            raise DirectorSegmentRejectedError(segment.index, errors, rejected)
        path = segment_path(directory, segment.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.rstrip() + "\n", encoding="utf-8")
        if record is not None:
            write_segment_assets(directory, {segment.index: record})
        from types import SimpleNamespace

        return [SimpleNamespace(index=segment.index, path=path)]

    def _execute_mainstream_stage2_finish(
            self, session_id: str, job_id: str,
            cancel_event: threading.Event, session: Any) -> dict[str, Any]:
        """新主干文生的收尾（#408）：逐镜词已落盘即交付，不跑整片组装。

        为什么不在这里再补一遍落盘：``_write_stage1_artifacts`` 在阶段 1 收尾时
        已经按镜把 ``per_shot_prompts`` 写成独立文件并登记， approve 的这一跳
        只做两件确定性事——按盘面现状再落一次逐镜词（防阶段 1 中断续跑漏落）、
        把会话收成 completed。整片视频提示词与机械拆段的段词一律不产：
        ``_finish_stage2`` 对新主干 brief 不挂段循环任务（见其分叉点），
        本方法返回的 brief 也不带派生 refs，与真实路径 ``_execute_stage2`` 同形。

        逐镜词为空时当场报错而不是交付一份没有最终产物的会话——静默完成
        等于让用户以为盘面上有词，实际拿不到（与 ``_write_per_shot_artifacts``
        「坏条目直接报错」同一条纪律）。
        """
        state = dict(session.stage_state)
        self._write_per_shot_artifacts(session_id, job_id, state)
        rows = state.get("per_shot_prompts") or []
        if not rows:
            raise RuntimeError(
                "新主干会话没有逐镜词产物（per_shot_prompts 为空）："
                "阶段 1 未跑完或写词失败，先续跑阶段 1 再 approve")
        return {"state": state, "brief": session.brief, "variant_downgraded": ""}

    # ------------------------------------------------------------------
    # 素材循环（D7 §5.3 / §6）
    # ------------------------------------------------------------------

    @staticmethod
    def _picture_entry(ledger: Any, number: int) -> dict[str, Any]:
        """台账里第 ``number`` 件 Picture；找不到是内部不一致（待办不该存在）。"""
        for entry in ledger:
            if (str(entry.get("kind")) == KIND_PICTURE
                    and int(entry.get("number", 0)) == int(number)):
                return dict(entry)
        raise RuntimeError(f"素材台账里没有第 {number} 件 Picture")

    def _asset_step(self, session_id: str) -> tuple[str, int]:
        """``_asset_step_of`` 的读取版：``_run`` 里按 job 分派用。"""
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        return _asset_step_of(session.asset_ledger)

    def _execute_asset_write(self, session_id: str, job_id: str,
                             cancel_event: threading.Event,
                             number: int) -> dict[str, Any]:
        """写这一件的资产图词：落 ``assets/picture-NN.md``，job 结束。

        词来自**阶段 1 已经写好的那一份**（``generation.asset_prompt_for`` 按语义名取）：
        素材循环不是重写一遍词，而是把它逐件拿去过图核对（D7 §7 的理由：合并成一件会让
        「这件当时给的是哪一版词」脱钩）。桩模式只换「谁写了阶段 1 那份词」，取数与落盘
        仍是这条路——两处各写一份就成了「产物形状随开关变」。
        """
        from ..generation import asset_prompt_for

        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        entry = self._picture_entry(session.asset_ledger, number)
        name = str(entry["name"])
        artifact_name = asset_prompt_name(number)

        self._emit_progress(session_id, job_id, ASSET_WRITE_NODE, "started",
                            stage=step_machine.STEP_ASSET_LOOP)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_WRITE_NODE)
        artifact_id = f"{session_id}/{artifact_name}"
        if int(entry.get("round", 0)) > 0:
            # 轮次 > 0 ＝这件被校对打回过，盘上那一版是**按差异改过的词**。重出会把它
            # 悄悄换回阶段 1 的初稿（崩溃恢复正是这条路），所以只重开卡片、不动正文。
            self._emit_progress(session_id, job_id, ASSET_WRITE_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return {"step": ASSET_STEP_WRITE, "number": number, "name": name,
                    "artifact_id": artifact_id}
        variant = asset_prompt_for(session.brief, session.stage_state, name)
        info = self.store.write_text_artifact(
            session_id, artifact_name,
            _render_asset_prompt(number, name, variant.positive_prompt),
            job_id=job_id)
        self._emit_progress(session_id, job_id, ASSET_WRITE_NODE, "done",
                            stage=step_machine.STEP_ASSET_LOOP)
        return {"step": ASSET_STEP_WRITE, "number": number, "name": name,
                "artifact_id": info.artifact_id}

    def _execute_asset_proofread(self, session_id: str, job_id: str,
                                 cancel_event: threading.Event,
                                 number: int) -> dict[str, Any]:
        """读用户交的图并校对（D7 §6.2 / #287）：只产裁决，**不动盘上的词**。

        读图走**唯一入口** ``describe_image``（不另建视觉客户端）。通过（无偏差）→
        定稿；有偏差 → 同一件号重开卡片，``reason`` 是人读差异清单。补漏不参与通过
        判定，但仍照常出现在清单里，并随 ``reason`` 写进刚决议的那张卡
        （``_finish_asset_proofread``）——通过之后卡片不再回来，那是它唯一的可见面；
        补漏本身在定稿那一刻并入素材画面事实（同一个收尾函数里做）。

        校对**不改写生图词**：词是指令、图是既成事实（#286 / ADR 0039）。「按差异
        覆盖写回 ``assets/picture-NN.md``」与资产轮次账的那条路径已整体删除。

        **读图不可用时这一件照常定稿**（#290 / spec #286「读图不可用」）：建视觉
        客户端失败、 ``describe_image`` 抛错、结论解析不了，三种形态都判 ``passed``
        并把「校对未完成：哪一步——原因」写进刚决议那张卡的 ``reason``。不重试、
        不挂新的交图卡、不改写、不写轮次账——通过与这些副作用本来就不相干。

        桩模式（``fake_pipeline``）只把这个 job 的「读图」换成固定结论，台账转移、
        待办重开仍由收尾的同一份代码走——CI 里两条分支都要真的跑到。
        """
        if self.fake_pipeline:
            return self._execute_asset_proofread_fake(
                session_id, job_id, cancel_event, number)
        from ..asset_proofread import (
            build_proofread_request,
            compare_descriptions,
            render_proofread_report,
        )
        from ..generation import asset_prompt_for

        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        entry = self._picture_entry(session.asset_ledger, number)
        name = str(entry["name"])
        submitted = str(entry.get(ASSET_PROOFREAD_KEY) or "").strip()
        if not submitted:
            raise RuntimeError(f"第 {number} 件没有待校对的素材图标识")
        path = self.store.resolve_image_asset(session_id, submitted)
        artifact_name = asset_prompt_name(number)
        text = (self.store.session_directory(session_id)
                / artifact_name).read_text(encoding="utf-8")
        current = parse_asset_prompt(text)
        # 锁死清单是判偏差的唯一判据（#53）：没声明就不收窄，与 CLI 同一口径。
        variant = asset_prompt_for(session.brief, session.stage_state, name)
        locked = tuple(variant.locked_features)

        self._emit_progress(session_id, job_id, ASSET_PROOFREAD_NODE, "started",
                            stage=step_machine.STEP_ASSET_LOOP)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_PROOFREAD_NODE)
        # 读图模型名在**调用点**取（#292）：结论里注明「是谁读的这张图」，用户才判得了
        # 这次结论该不该信。不可用时也照报——配置里配的是哪一档，仍是排查的线索。
        vision_model = _vision_model_name()
        try:
            reading = _read_image_for_proofread(
                path, build_proofread_request(current, locked))
        except ProofreadUnavailable as exc:
            # 三种不可用都从这里收场：这一件照常定稿，结论写进刚决议那张卡
            # （通过之后卡片不再回来，那是它唯一的可见面）。
            logger.warning("第 %s 件校对未完成（%s），按定稿收尾：%s",
                           number, exc.step, exc.cause, exc_info=exc.cause)
            self._emit_progress(session_id, job_id, ASSET_PROOFREAD_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return {"step": ASSET_STEP_PROOFREAD, "number": number, "name": name,
                    "passed": True, "reason": _unproofread_reason(exc),
                    "vision_model": vision_model}
        report = compare_descriptions(current, reading, locked)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_PROOFREAD_NODE)
        # 三种条目全空时渲染结果只有一句「无偏差、无补漏」，不值得写进卡片的 reason。
        reason = (render_proofread_report(report)
                  if (report.deviations or report.omissions or report.exempted)
                  else "")
        self._emit_progress(session_id, job_id, ASSET_PROOFREAD_NODE, "done",
                            stage=step_machine.STEP_ASSET_LOOP)
        return {"step": ASSET_STEP_PROOFREAD, "number": number, "name": name,
                "passed": report.is_clean(), "reason": reason,
                "proofread": _proofread_payload(report),
                "vision_model": vision_model}

    def _execute_asset_proofread_fake(self, session_id: str, job_id: str,
                                      cancel_event: threading.Event,
                                      number: int) -> dict[str, Any]:
        """桩校对（#259 / #287）：伪造读图结论，**不调 ``describe_image``**、不建模型。

        结论必须确定性且两条路都覆盖：第 1 件第一轮不通过、其余通过（判据是台账
        轮次，不是调用次数——重跑/续跑不能换结论）。桩**不改写任何词**：它与真实
        路径同形，只换「谁判」，台账转移仍在 ``_finish_asset_proofread`` 那一份代码里。

        读图模型名照报（#292）：只读配置、不建客户端。浏览器里的形状因此与真实路径
        一致——桩模式唯一的谎言是「结论是假的」，不该再搭上一个「这一格是空的」。
        """
        from .fake_pipeline import asset_proofread_verdict

        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        entry = self._picture_entry(session.asset_ledger, number)
        name = str(entry["name"])
        submitted = str(entry.get(ASSET_PROOFREAD_KEY) or "").strip()
        if not submitted:
            raise RuntimeError(f"第 {number} 件没有待校对的素材图标识")
        # 归属与类型在 resolve 已判过一次；这里再确认那张图仍在盘上（读不到＝技术故障，
        # 不是「用户的图不合格」）。桩不为它开后门，只是不读图内容。
        self.store.resolve_image_asset(session_id, submitted)
        first_number = min(
            int(item["number"]) for item in session.asset_ledger
            if str(item.get("kind")) == KIND_PICTURE)
        passed, reason, proofread = asset_proofread_verdict(
            number, first_number, int(entry.get("round", 0)))

        self._emit_progress(session_id, job_id, ASSET_PROOFREAD_NODE, "started",
                            stage=step_machine.STEP_ASSET_LOOP)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_PROOFREAD_NODE)
        self._emit_progress(session_id, job_id, ASSET_PROOFREAD_NODE, "done",
                            stage=step_machine.STEP_ASSET_LOOP)
        return {"step": ASSET_STEP_PROOFREAD, "number": number, "name": name,
                "passed": passed, "reason": reason, "proofread": proofread,
                "vision_model": _vision_model_name()}

    def _finish_asset_write(self, session_id: str, job_id: str,
                            result: dict[str, Any]) -> None:
        """出词收尾：挂出本件唯一的 ``asset_image`` 待办，会话等人工交图。"""
        number = int(result["number"])
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_IMAGE,
            status="pending", created_at=_now(), asset_index=number)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            # 每件同时最多一个未决项：同类旧项先收掉再挂新的（与阶段 1 / 段循环同一条
            # 纪律）。严格串行也由这里兜住——新卡片出现时上一张必然已决议。
            items = [
                existing.model_dump(mode="json") for existing in detail.action_items
                if not (existing.kind == step_machine.ACTION_ASSET_IMAGE
                        and existing.status == "pending")]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": jobs,
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "asset_index": number}, job_id=job_id),
        ])

    def _finish_asset_extra_gate(self, session_id: str, job_id: str) -> None:
        """进入补交口：收掉这个推进任务，挂出 ``asset_extra`` 待办（#284）。

        正常路径（最后一件刚定稿）由 ``_finish_asset_proofread`` 与台账结算同一笔挂出；
        这里兜另外两种入口：阶段 1 派生 0 行时素材循环空转，以及循环已走完但待办还没
        挂出来的会话（重启/崩溃恢复）。两处挂的是**同一种待办**——判据只有「补交口
        还没落定」一条，所以不需要第二个中间状态。

        ``_resume_step`` 只在补交口未落定时给出 ``STEP_ASSET_EXTRA``，到这里时待办必然
        还没决议过；「不再重复问」由那条判据保证，不在这里再判一次（两处各判一次时，
        改一处就会让另一处把已落定的会话重新困住）。
        """
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_EXTRA,
            status="pending", created_at=_now())

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            items = [
                existing.model_dump(mode="json") for existing in detail.action_items
                if not (existing.kind == step_machine.ACTION_ASSET_EXTRA
                        and existing.status == "pending")]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": jobs,
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind}, job_id=job_id),
        ])

    def _finish_asset_proofread(self, session_id: str, job_id: str,
                                result: dict[str, Any]) -> JobSummary | None:
        """校验收尾：通过则定稿并接下一件（或转阶段 2）；不通过则同件号重开待办。

        去向只看台账（``_asset_step_of``）：全部定稿时起一个普通 ``advance`` 任务，
        由 ``_resume_step`` 落到阶段 2——阶段 2 的入口仍只有那一处。

        **通过的这一件若带着补漏/忽略条目，报告写进刚决议那张卡**（#287）：通过＝
        卡片不会再回来，那张卡是补漏唯一的可见面（``reason`` 在详情与待办报告里都读
        得到；#289 起同一段 ``reason`` 还追加「已按图补入 N 条」）。**补漏也在这一刻
        并入素材画面事实**（与四选的两条定稿出路同一份合并）——它是「定稿那一刻」的
        另一半，不并入就等于通过的图带来的事实永久没人用。事件类型不新增——仍是既有的
        ``action_item.resolved``，只多一个 ``reason`` 键。
        """
        number = int(result["number"])
        passed = bool(result["passed"])
        reason = str(result["reason"])
        # 读图模型名（#292）：随结论一起落到卡上（不通过的重开卡 / 通过后的补报告）。
        vision_model = str(result.get("vision_model") or "")
        # 下一个任务的 kind 由「这一件定稿之后的台账」决定。这里按磁盘快照先算一次，
        # 只为选路（继续写词 / 转阶段 2）；``_apply`` 里会按 mutate 的快照**再算一次**
        # 作为真正写盘的台账——锁内那次才是权威值。两次都调 ``_settle_asset``，规则
        # 单源，不另写一份转移规则（同一会话同时只有一个 job，resolve 在 running 时被拒）。
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        settled = _settle_asset(session.asset_ledger, number, passed)
        step, _ = _asset_step_of(settled)
        # 补漏在**定稿那一刻**并入，通过也是定稿（spec #286 US12）：通过的卡不会再回来，
        # 不并入就是永久丢掉那几条事实。与四选的两条定稿出路走同一份合并
        # （``_merge_image_facts``），不新写第二处。没有补漏就什么都不写——不凭空给
        # 每一件落一条描述记录。
        facts_preview: dict[str, Any] | None = None
        if passed:
            conclusion = result.get("proofread")
            candidate = self._image_facts_preview(
                session, session_id, number,
                dict(conclusion) if isinstance(conclusion, Mapping) else None,
                apply_deviations=False)
            if candidate["result"].facts:
                facts_preview = candidate
                note = _image_facts_note(candidate["result"], apply_deviations=False)
                reason = f"{reason}\n\n{note}".strip() if reason.strip() else note
        # 刚被这张卡决议的那一项：同一件号可能有多条历史决议（打回后又交），取最后一条。
        # 只在通过且报告非空时才找——不通过的报告由新卡自己带着，不需要回写旧卡。
        report_item_id = ""
        if passed and reason.strip():
            resolved = [
                entry for entry in session.action_items
                if (str(entry.get("kind")) == step_machine.ACTION_ASSET_IMAGE
                    and int(entry.get("asset_index") or 0) == number
                    and str(entry.get("status")) == "resolved")]
            if resolved:
                report_item_id = str(resolved[-1].get("item_id") or "")
            else:
                # 决议记录丢了（旧会话/快照损坏）：报告没有可落的卡片，但别静默吞掉。
                logger.warning(
                    "第 %s 件校对通过，但找不到刚决议的 asset_image 待办：%s",
                    number, session_id)
        next_job: JobSummary | None = None
        item: ActionItemOut | None = None
        if passed:
            if step != ASSET_STEP_DONE:
                next_job = JobSummary(
                    job_id=uuid.uuid4().hex,
                    # 还有下一件 → 继续素材循环。
                    kind=JOB_KIND_ASSET_LOOP, status="running", started_at=_now())
            elif session.brief.is_ref:
                # 补交口（#279 §补交口 / #284）：最后一件定稿**不直接进阶段 2**，
                # 先把「要不要补交素材视频/音频」挂出来。与定稿同一笔落盘，消除
                # 「循环已完、待办没挂」的中间态；零资产（循环空转）走的是
                # ``_finish_asset_extra_gate``，两条路挂的是同一张待办。
                item = ActionItemOut(
                    item_id=uuid.uuid4().hex,
                    kind=step_machine.ACTION_ASSET_EXTRA,
                    status="pending", created_at=_now())
            else:
                # 导演台 r2v 的循环形态本次不动（#279 Out of Scope）：走完照旧推进。
                next_job = JobSummary(
                    job_id=uuid.uuid4().hex, kind="advance",
                    status="running", started_at=_now())
        else:
            # 结构化结论随重开的卡片走（#288）：改词作业按它驱动；人读的 ``reason``
            # 仍是渲染报告。旧任务的 result 没有这一键（防御分支），按无结论处理。
            proofread = result.get("proofread")
            item = ActionItemOut(
                item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_IMAGE,
                status="pending", created_at=_now(), asset_index=number,
                reason=reason,
                proofread=(ProofreadConclusionOut.model_validate(proofread)
                           if isinstance(proofread, dict) else None),
                vision_model=vision_model or None)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            changes: dict[str, Any] = {
                "asset_ledger": _settle_asset(
                    detail.asset_ledger_snapshot(), number, passed)}
            if facts_preview is not None:
                # 素材画面事实与定稿同一笔落盘：分两次写会出现「这一件已定稿、
                # 描述里还没有那几条补漏」的中间态（下游写段词时读到的就是它）。
                fresh = load_session(self.store.session_directory(session_id))
                if fresh is None:
                    raise RuntimeError(f"会话文件读不到：{session_id}")
                changes["stage_state"] = _apply_image_facts(
                    dict(fresh.stage_state), facts_preview)
            items: list[dict[str, Any]] | None = None
            if next_job is not None:
                changes["status"] = step_machine.STATUS_RUNNING
                changes["jobs"] = _upsert_job(jobs, _job_dict(next_job))
            else:
                # 同一件号重开（或挂补交待办）：同类未决旧项先收掉再挂新的（收旧挂新）。
                # 未通过的这一支一定造了待办；闭包里 mypy 不追 ``if passed`` 的对应
                # 关系，显式取一次局部值把类型收窄（运行期不可能为空）。
                assert item is not None
                items = [
                    existing.model_dump(mode="json")
                    for existing in detail.action_items
                    if not (existing.kind == item.kind
                            and existing.status == "pending")]
                items.append(item.model_dump(mode="json"))
                changes["status"] = step_machine.STATUS_AWAITING_HUMAN
                changes["jobs"] = jobs
            if report_item_id:
                if items is None:
                    items = [entry.model_dump(mode="json")
                             for entry in detail.action_items]
                # 只添 reason 与读图模型名（#292），其余字段（决议值、决议时间、素材槽）
                # 原样保留：这不是第二次决议，是给已决议的卡片补一段结论。
                changes["action_items"] = [
                    ({**entry, "reason": reason, "vision_model": vision_model or None}
                     if entry.get("item_id") == report_item_id else entry)
                    for entry in items]
            elif items is not None:
                changes["action_items"] = items
            return changes

        next_status = (step_machine.STATUS_RUNNING if next_job is not None
                       else step_machine.STATUS_AWAITING_HUMAN)
        events = [EventDraft("job.succeeded", {"next": next_status}, job_id=job_id)]
        if next_job is not None:
            events.append(EventDraft(
                "job.started", {"kind": next_job.kind}, job_id=next_job.job_id))
        else:
            assert item is not None
            created_payload: dict[str, Any] = {
                "item_id": item.item_id, "kind": item.kind}
            if item.kind == step_machine.ACTION_ASSET_IMAGE:
                # 校差不通过才有这几个键：件号、差异清单与读图模型是重开卡片要读的。
                created_payload["asset_index"] = number
                created_payload["reason"] = reason
                if item.proofread is not None:
                    # 结构化结论随创建事件走（#288）：快照落后时重放能把它补回，
                    # 改词作业在崩溃续跑后才读得到偏差清单。
                    created_payload["proofread"] = item.proofread.model_dump(mode="json")
                if vision_model:
                    created_payload["vision_model"] = vision_model
            events.append(EventDraft(
                "action_item.created", created_payload, job_id=job_id))
        if report_item_id:
            # 补报告也走 ``action_item.resolved``（事件类型保持十种闭合集合）。重放侧
            # 只补 reason 与读图模型名，已决议的卡片不再改决议时间——它记的是人按下那一刻。
            payload: dict[str, Any] = {
                "item_id": report_item_id,
                "decision": step_machine.DECISION_SUBMIT_IMAGE,
                "reason": reason}
            if vision_model:
                payload["vision_model"] = vision_model
            events.append(EventDraft("action_item.resolved", payload, job_id=job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    async def _run_asset_reword(self, session_id: str, job_id: str,
                                cancel_event: threading.Event, number: int) -> None:
        """改词再掷的后台执行（#288）：按 job kind 分派，不走 ``_resume_step``。

        失败**不落成会话 failed**：词保持原样、卡片重开并写明原因（与 CLI「失败只提示、
        词不动、留在菜单」同一口径）。取消是唯一照常中断的结局。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_asset_reword, session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("改词作业失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            await asyncio.to_thread(
                self._finish_asset_reword, session_id, job_id, result)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    @staticmethod
    def _latest_asset_card(session: Any, number: int) -> dict[str, Any]:
        """这一件最近一次被决议掉的 ``asset_image`` 卡：改词作业从它读偏差清单。

        读的是**最近一条已决议**的卡片（重开后再改词，最新那张才是这一次的依据）；
        没有就返回空字典，调用方据此报「没有结构化结论」而不是猜着改。
        """
        cards = [
            entry for entry in session.action_items
            if (str(entry.get("kind")) == step_machine.ACTION_ASSET_IMAGE
                and int(entry.get("asset_index") or 0) == int(number)
                and str(entry.get("status")) == "resolved")]
        return dict(cards[-1]) if cards else {}

    def _execute_asset_reword(self, session_id: str, job_id: str,
                              cancel_event: threading.Event,
                              number: int) -> dict[str, Any]:
        """线程里的改词（#288）：按偏差清单做加法改写，锁死条目逐字保留。

        落盘与留痕都在这里（作业成功即事实）：``assets/picture-NN.md`` 写新正文、
        ``asset-rounds.jsonl`` 追加一行（触发口沿用「AI 按偏差改词」）。守卫不过时
        **一个字节都不写**，把缺失条目带回收尾，由它挂成待裁项。

        读模型这一路与 CLI 同源：``asset_assignment`` 取这一张记下的模型档，锁死清单
        取 ``asset_prompt_for``（与校对判据同一份），纪律文本按那一档现取。
        """
        from ..asset_loop import (
            TRIGGER_REGEN_AI_REWORD,
            LockedFeaturesLost,
            QueueItem,
            ai_reword_asset_prompt,
            log_asset_round,
        )
        from ..generation import asset_prompt_for

        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        entry = self._picture_entry(session.asset_ledger, number)
        name = str(entry["name"])
        directory = self.store.session_directory(session_id)
        artifact_name = asset_prompt_name(number)
        text = (directory / artifact_name).read_text(encoding="utf-8")
        current = parse_asset_prompt(text)
        variant = asset_prompt_for(session.brief, session.stage_state, name)
        locked = tuple(variant.locked_features)
        card = self._latest_asset_card(session, number)
        reason_before = str(card.get("reason") or "")
        raw_conclusion = card.get("proofread")
        conclusion = dict(raw_conclusion) if isinstance(raw_conclusion, dict) else None
        deviations = [
            (str(item.get("aspect") or ""), str(item.get("prompt_quote") or ""),
             str(item.get("observed") or ""))
            for item in ((conclusion or {}).get("deviations") or [])
            if isinstance(item, dict)]

        self._emit_progress(session_id, job_id, ASSET_REWORD_NODE, "started",
                            stage=step_machine.STEP_ASSET_LOOP)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REWORD_NODE)

        result: dict[str, Any] = {
            "number": number, "name": name, "prompt_before": current,
            "prompt_after": "", "reason_before": reason_before,
            "proofread": conclusion, "missing": [], "note": "",
            # 读图模型名随卡片一起带过去（#292）：重开的是同一份结论，谁给的别丢。
            "vision_model": str(card.get("vision_model") or ""),
        }
        if not deviations:
            # 旧版本重开的卡片没有结构化清单：不猜着改（CLI 同一条「没有清单就不改」）。
            result["note"] = (
                "这条卡片没有结构化的偏差清单（旧版本重开的卡片），这次没有改词；"
                "可以选「原词再掷」，或直接用现在的词重新生成。")
            self._emit_progress(session_id, job_id, ASSET_REWORD_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return result

        try:
            from ..ui.wizard_display import asset_assignment

            model_key = asset_assignment(
                session.stage_state, QueueItem(number, variant.kind, name))["model"]
            if self.fake_pipeline:
                from .fake_pipeline import asset_reword_text

                new_prompt = asset_reword_text(
                    current, list((conclusion or {}).get("deviations") or []))
                missing = [str(x) for x in locked
                           if str(x).strip() and str(x) not in new_prompt]
                if missing:
                    raise LockedFeaturesLost(
                        missing, f"桩改词丢了锁死特征：{'、'.join(missing)}")
            else:
                new_prompt = ai_reword_asset_prompt(
                    current, deviations, build_chat_model(),
                    locked_features=locked, model=model_key)
        except LockedFeaturesLost as exc:
            # 加法守卫：缺任一条目即本次改写**不落盘**，缺失清单交给收尾挂成待裁项。
            result["missing"] = list(exc.missing)
            self._emit_progress(session_id, job_id, ASSET_REWORD_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return result
        except Exception as exc:  # noqa: BLE001 — 词保持原样，卡片重开并写明原因
            result["note"] = f"这次改词没有完成：{exc}；生图词保持原样。"
            self._emit_progress(session_id, job_id, ASSET_REWORD_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return result
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REWORD_NODE)

        # 落盘（一个字节都不写直到这里）：正文走产物登记，轮次账追加在**会话目录**。
        self.store.write_text_artifact(
            session_id, artifact_name,
            _render_asset_prompt(number, name, new_prompt), job_id=job_id)
        log_asset_round(
            directory, name=name, kind=variant.kind,
            trigger=TRIGGER_REGEN_AI_REWORD,
            feedback=_reword_feedback(deviations),
            prompt_before=current, prompt_after=new_prompt)
        result["prompt_after"] = new_prompt
        self._emit_progress(session_id, job_id, ASSET_REWORD_NODE, "done",
                            stage=step_machine.STEP_ASSET_LOOP)
        return result

    def _finish_asset_reword(self, session_id: str, job_id: str,
                             result: dict[str, Any]) -> None:
        """改词收尾（#288）：重开同一件号的卡片，台账仍是 ``pending``。

        三种结局都重开卡片（成功的卡片带新词、``reason`` 为空；失败/守卫拦下的卡片
        保留原差异报告并附上这次为什么没改），会话回 ``awaiting_human``。
        """
        number = int(result["number"])
        missing = [str(item) for item in result.get("missing") or []]
        note = str(result.get("note") or "")
        reason_before = str(result.get("reason_before") or "")
        written = bool(str(result.get("prompt_after") or "").strip())
        proofread = result.get("proofread")
        proofread_out = (ProofreadConclusionOut.model_validate(proofread)
                         if isinstance(proofread, dict) else None)
        vision_model = str(result.get("vision_model") or "")
        if written:
            # 新词已在盘上：卡片回到「用新词重新生成并交回」的初始形态。
            reason = ""
        else:
            if missing:
                note = (
                    f"模型想删掉锁死清单里的「{'、'.join(missing)}」，要不要删？"
                    "这次改写**没有落盘**（锁死清单是判偏差的判据，加法改写不许删条目）。"
                    "生图词保持原样——可以再点一次改词，或选「原词再掷」直接重交。")
            reason = f"{reason_before}\n\n{note}".strip() if reason_before else note
        if written:
            job_detail = "已按偏差清单改词，生图词已更新"
        elif missing:
            job_detail = f"改写会删掉锁死条目「{'、'.join(missing)}」，没有落盘"
        else:
            job_detail = note or "这次没有改词"
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_IMAGE,
            status="pending", created_at=_now(), asset_index=number,
            reason=reason, proofread=proofread_out,
            vision_model=vision_model or None)

        def _apply(detail: Any) -> dict[str, Any]:
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(detail, job_id, detail_text=job_detail),
                "action_items": [
                    existing.model_dump(mode="json") for existing in detail.action_items
                    if not (existing.kind == step_machine.ACTION_ASSET_IMAGE
                            and existing.status == "pending")
                ] + [item.model_dump(mode="json")],
            }

        created_payload: dict[str, Any] = {
            "item_id": item.item_id, "kind": item.kind, "asset_index": number}
        if reason:
            created_payload["reason"] = reason
        if proofread_out is not None:
            created_payload["proofread"] = proofread_out.model_dump(mode="json")
        if vision_model:
            created_payload["vision_model"] = vision_model
        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft("action_item.created", created_payload, job_id=job_id),
        ])

    async def _run_asset_restore(self, session_id: str, job_id: str,
                                 cancel_event: threading.Event, number: int) -> None:
        """恢复阶段 1 原文的后台执行（#291）：与改词同形的分派入口。

        失败不落成会话 failed：词保持原样、卡片重开并写明原因（与改词同一条口径）。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_asset_restore, session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("恢复原文作业失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            await asyncio.to_thread(
                self._finish_asset_restore, session_id, job_id, result)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_asset_restore(self, session_id: str, job_id: str,
                               cancel_event: threading.Event,
                               number: int) -> dict[str, Any]:
        """把盘上的词覆盖写回阶段 1 原文（#291）：一次都不调视觉或改写模型。

        判据与「卡片上出不出现这个动作」是**同一份** ``asset_restore_candidate``：
        决议之后盘上的词可能已经变了（别处恢复过、用户手工改过），点下去那一刻看到的
        diff 不再是事实。不满足三条件时**一个字节都不写**，把原因带回收尾——宁可不恢复，
        也不许抹掉一次合法改写（有轮次账记录的改写）。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        entry = self._picture_entry(session.asset_ledger, number)
        name = str(entry["name"])
        directory = self.store.session_directory(session_id)
        card = self._latest_asset_card(session, number)

        self._emit_progress(session_id, job_id, ASSET_RESTORE_NODE, "started",
                            stage=step_machine.STEP_ASSET_LOOP)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_RESTORE_NODE)

        result: dict[str, Any] = {
            "number": number, "name": name, "diff": "", "note": "",
            "restored": False,
            # 没写成时卡片要保住旧的差异报告与「谁读的图」（#292）：那不是这次的结果，
            # 是这一件当前仍要面对的那份结论。
            "reason_before": str(card.get("reason") or ""),
            "proofread": (dict(card["proofread"])
                          if isinstance(card.get("proofread"), dict) else None),
            "vision_model": str(card.get("vision_model") or ""),
        }
        diff, original = asset_restore_candidate(
            directory, brief=session.brief, stage_state=session.stage_state,
            ledger=session.asset_ledger, number=number)
        if not diff:
            result["note"] = (
                "现在没有可恢复的差异：盘上的生图词已与阶段 1 原文一致，或这一件"
                "有轮次账记录，或它已不在可恢复的状态。这次没有写盘。")
            self._emit_progress(session_id, job_id, ASSET_RESTORE_NODE, "done",
                                stage=step_machine.STEP_ASSET_LOOP)
            return result
        if cancel_event.is_set():
            raise JobCancelled(ASSET_RESTORE_NODE)

        self.store.write_text_artifact(
            session_id, asset_prompt_name(number),
            _render_asset_prompt(number, name, original), job_id=job_id)
        result["diff"] = diff
        result["restored"] = True
        self._emit_progress(session_id, job_id, ASSET_RESTORE_NODE, "done",
                            stage=step_machine.STEP_ASSET_LOOP)
        return result

    def _finish_asset_restore(self, session_id: str, job_id: str,
                              result: dict[str, Any]) -> None:
        """恢复收尾（#291）：重开同一件号的卡片，台账状态与轮次账都不动。

        恢复成功时新卡**不带旧差异报告**：那份报告引用的句子属于被改坏的那版词，恢复之后
        它在词里根本不存在——留着就是 #286 事故 3 的那种自相矛盾卡片。没写成时保留旧报告
        并附上这次为什么没写，用户仍能在同一张卡上选别的出路。
        """
        number = int(result["number"])
        diff = str(result.get("diff") or "")
        note = str(result.get("note") or "")
        restored = bool(result.get("restored"))
        reason_before = str(result.get("reason_before") or "")
        proofread = result.get("proofread")
        proofread_out = (ProofreadConclusionOut.model_validate(proofread)
                         if isinstance(proofread, dict) else None)
        vision_model = str(result.get("vision_model") or "")
        if restored:
            reason = ""
            proofread_out = None
            vision_model = ""
            job_detail = diff
        else:
            reason = f"{reason_before}\n\n{note}".strip() if reason_before else note
            job_detail = note or "这次没有恢复"
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=step_machine.ACTION_ASSET_IMAGE,
            status="pending", created_at=_now(), asset_index=number,
            reason=reason, proofread=proofread_out,
            vision_model=vision_model or None)

        def _apply(detail: Any) -> dict[str, Any]:
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(detail, job_id, detail_text=job_detail),
                "action_items": [
                    existing.model_dump(mode="json") for existing in detail.action_items
                    if not (existing.kind == step_machine.ACTION_ASSET_IMAGE
                            and existing.status == "pending")
                ] + [item.model_dump(mode="json")],
            }

        created_payload: dict[str, Any] = {
            "item_id": item.item_id, "kind": item.kind, "asset_index": number}
        if reason:
            created_payload["reason"] = reason
        if proofread_out is not None:
            created_payload["proofread"] = proofread_out.model_dump(mode="json")
        if vision_model:
            created_payload["vision_model"] = vision_model
        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft("action_item.created", created_payload, job_id=job_id),
        ])

    def _execute_segment_planning(self, session_id: str, job_id: str,
                                  cancel_event: threading.Event) -> list[dict[str, Any]]:
        """线程里的分段规划（D6 spec §6）：复用 ``plan_segments``，产出只读段表。

        输入是阶段 1 的 ``shot_table``；``mode="base"`` 的段长上限是
        ``BASE_MAX_SEG_S``（4–10 秒，ADR 0012）。读图与用户修订按 CLI 的同一口径
        显式入参——规划层不读 state，看到什么在调用点一眼可见（issue #26）。
        ``segments/plan.json`` 落在**本会话目录**内，与 CLI 的同名产物互不覆盖。

        路线从 ``brief`` 读（D7 §10 / #258），不再硬编 ``"base"``：ref 走
        ``prepare_ref_segmentation`` 那一套（切点边界、段内素材子集、顺序卡与四列
        分镜表），并且**≤ 单次生成上限也不跳过分段**——直出形态同样是一个执行段。
        """
        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        shot_table = str(session.stage_state.get("shot_table") or "")
        if not shot_table.strip():
            raise RuntimeError("阶段 1 的分镜表为空，无法分段规划")

        self._emit_progress(
            session_id, job_id, SEGMENT_PLAN_NODE, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, SEGMENT_PLAN_NODE)
        if session.brief.is_ref:
            plans = self._plan_ref_segments(session_id, job_id, directory, session)
            if cancel_event.is_set():
                raise JobCancelled(SEGMENT_PLAN_NODE)
        else:
            plans = self._plan_base_segments(session, shot_table)
            # 规划是一次慢速模型调用：按「当前步骤结束才停」的取消语义收尾。
            if cancel_event.is_set():
                raise JobCancelled(SEGMENT_PLAN_NODE)
            if not plans:
                raise RuntimeError(
                    "分段规划回复不合格（段长档/内部边界须避开镜头切点/段尾钩子），"
                    "没有可用的段表")
            self._write_segment_plan(directory, plans)
        self._emit_progress(
            session_id, job_id, SEGMENT_PLAN_NODE, "done",
            stage=step_machine.STEP_SEGMENTING)
        return [self._segment_row(index, plan) for index, plan in enumerate(plans)]

    def _plan_base_segments(self, session: Any, shot_table: str) -> Any:
        """base 路线的分段规划：走 ``plan_segments(mode="base")`` 同一份实现。

        与 CLI 同一组入参（图锚、修订、切点表），切点表是 #343 的「边界避开镜头切点」
        判据的输入——两个 base 调用点各传一次，规则才不会只活在一个入口里。
        """
        if self.fake_pipeline:
            # 桩模式一个模型都不建（D4 spec §11）：桩规划与真实规划同一份段长上限。
            from .fake_pipeline import segment_plan

            return segment_plan(int(round(session.brief.duration)))
        from ..model_factory import build_chat_model
        from ..segment_planner import plan_segments, shot_cuts_from_table
        from ..segment_prompts import frame_anchor_context, render_revision_context

        return plan_segments(
            shot_table, session.brief.duration, build_chat_model(),
            # 图是用户提交的产物、分镜表是计划：冲突以图为准（与 CLI 同源）。
            frame_context=frame_anchor_context(session.stage_state),
            revision_context=render_revision_context(session.stage_state),
            mode="base",
            # #343：切点表让规划层把内部段边界挪离镜头切点（base 方向与多参相反）。
            # 抽不出（无时间戳/单镜）时返回 None＝不做该约束，调用方照常接受规划。
            shot_cuts=shot_cuts_from_table(shot_table, session.brief.duration))

    def _plan_ref_segments(self, session_id: str, job_id: str,
                           directory: Path, session: Any) -> Any:
        """ref 路线的分段规划：整片提示词 + 台账 → 段表、顺序卡、四列分镜表。

        两条路线共用 ``prepare_ref_segmentation``（不另写一套分段算法）。分流的是
        **段数形态**：≤ ``MAX_SEG_S`` 时整片就是唯一执行段（``is_single_segment_route``
        从常量派生，不写字面 15），段词直接取整片提示词原样——直出路线不重写、不套
        分段注记（段数=1 无从对位，与 CLI ``single_segment_result`` 同口径）。
        """
        from ..ref_segments import is_single_segment_route, prepare_ref_segmentation

        # 整片 ``final_prompt`` 已于 #410 删除：段规划取材改从 state 既有产物
        # （``shot_table``／``subject_defs``／``film_lock``，与台账登记同源）确定性
        # 拼装（``_ref_material_text``，口径与终端 ``ui.wizard`` 共用一处判据）。
        # 台账登记（``_ref_plan_inputs``）仍是段内子集的原号真源，取材文本只供
        # 规划器算切点与镜头块——一份事实两个入参，不再拿整片词当中间态。
        whole_prompt = self._ref_material_text(session)
        ref_meta, asset_paths = self._ref_plan_inputs(session)
        film_media = self._ref_film_media(session)
        # #448：资产类别交给共用素材规则——段内子集按 人物 > 场景 > 道具 排序，超每段
        # 硬上限 4 张先舍道具、保留人物与场景。
        ref_kinds = self._ref_asset_kinds(session)
        single = is_single_segment_route(session.brief.duration)
        llm = None
        if not single and not self.fake_pipeline:
            from ..model_factory import build_chat_model

            llm = build_chat_model()
        # 直出形态传 llm=None：它本来就不拆段，多一次规划调用只会得到同一个窗口。
        job = prepare_ref_segmentation(
            whole_prompt=whole_prompt, total_s=session.brief.duration,
            out_dir=directory, llm=llm, ref_meta=ref_meta,
            asset_paths=asset_paths or None, film_media=film_media,
            kinds=ref_kinds or None)
        if single:
            # 段词＝整片六段式原样（直出）。写段 job 走 ``reuse_written`` 直接复用这份
            # 文件，不再付一次 LLM——整片提示词就是那一段的提示词。
            atomic_write_text(
                directory / SEGMENTS_DIRNAME / "segment-01.md", whole_prompt)
        # 两件多参只读清单由 ``prepare_ref_segmentation`` 落盘，这里登记进产物表
        # （plan.json 是机器结构，已由 SegmentOut 表达，不进产物）。
        for name in (ARTIFACT_CONCAT_ORDER_CARD, ARTIFACT_REF_SHOT_TABLE):
            self.store.register_artifact(session_id, name, job_id=job_id)
        return list(job.plans)

    def _ref_material_text(self, session: Any) -> str:
        """ref 段规划取材：从会话 state 既有产物确定性拼装（#410，口径与终端共用）。

        为什么不在这里起整片组装：``prepare_ref_segmentation`` 只需要 summary 定
        任务类型、detailed_description 抽镜头切点、subject_definitions 算子集——
        三份事实阶段 1 已登记在 ``stage_state``，确定性拼装即够。段头从
        ``REF_SECTIONS`` 常量派生，与校验器段序判据同源（不抄字面量）；
        ``shot_table`` 为空明确报错，不静默降级成无切点规划。
        """
        state = dict(session.stage_state)
        shot_table = str(state.get("shot_table") or "").strip()
        if not shot_table:
            raise RuntimeError(
                "阶段 1 的分镜表为空，无法做多参分段规划（state 无 shot_table）"
            )
        from ..film_lock import FilmLockCard, render_card_text
        from ..tools.h3_validator import REF_SECTIONS

        subject_defs = str(state.get("subject_defs") or "").strip()
        card_text = render_card_text(FilmLockCard.from_state(state))
        parts: list[str] = []
        for section in REF_SECTIONS:
            if section == "subject_definitions":
                body = subject_defs
            elif section == "summary":
                body = f"reference generation\n{session.brief.plot}"
            elif section == "detailed_description":
                body = shot_table
            elif section == "retention_analysis":
                body = subject_defs
            elif section in ("overall_soundscape", "non_diegetic_music"):
                body = ""
            else:  # pragma: no cover - REF_SECTIONS 新增节时必须在这里表态
                raise RuntimeError(f"取材拼装未覆盖段头 {section!r}，请同步 _ref_material_text")
            parts.append(f"{section}: {body}" if body else f"{section}:")
        text = "\n\n".join(parts)
        if card_text:
            text = text + "\n\n" + card_text
        return text

    def _ref_plan_inputs(
            self, session: Any) -> tuple[list[tuple[int, str, str]], dict[int, str]]:
        """台账 → 段内子集算法要的 ``(ref_meta, 原号→正本路径)``。

        编号与语义名取**台账**（D7 §6.4 的会话真源），不按剧本重排：工作台的编号在
        上传时就定了，规划再排一次会让段内重编号与素材台账对不上。
        """
        ref_meta: list[tuple[int, str, str]] = []
        asset_paths: dict[int, str] = {}
        for entry in session.asset_ledger:
            if str(entry.get("kind")) != KIND_PICTURE:
                continue
            # 只取已定稿（#279）：``pending`` 行没有正本、``abandoned`` 行永远不会有，
            # 让它们进 ref_meta 就会在段内子集里算出一格没有图的槽——接线卡上多一个
            # 空位，而规划器看不出那一格本来就该是空的。
            if entry.get("status") != ASSET_LEDGER_STATUS_PASSED:
                continue
            number = int(entry["number"])
            ref_meta.append((number, str(entry.get("name") or ""), ""))
            try:
                asset_paths[number] = str(
                    self.store.resolve_asset_media(str(entry["asset_id"])).path)
            except Exception as exc:  # noqa: BLE001 - 卡上少一条路径，不阻断规划
                logger.warning("第 %d 件素材的正本解析不到（%s）：%s",
                               number, entry.get("asset_id"), exc)
        return ref_meta, asset_paths

    @staticmethod
    def _ref_film_media(session: Any) -> list[Any]:
        """整片视频/音频（没有段内子集，每次请求都带全）：容量闸的另一个来源。

        台账住会话状态，不是 ``out_dir`` 里那份 CLI 台账文件，所以显式交给
        ``_check_segment_capacity``——9/3/3/12 的数字不在这里重抄一份。
        """
        from ..ref_capacity import ReferenceItem

        return [
            ReferenceItem(str(entry["kind"]), int(entry["number"]),
                          str(entry.get("name") or ""))
            for entry in session.asset_ledger
            if str(entry.get("kind")) != KIND_PICTURE
        ]

    @staticmethod
    def _write_segment_plan(directory: Path, plans: Any) -> None:
        """段表落盘：形状与 CLI 的 ``segments/plan.json`` 一致（``to_dict`` 列表）。"""
        target = directory / "segments" / SEGMENT_PLAN_FILENAME
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            target,
            json.dumps([plan.to_dict() for plan in plans],
                       ensure_ascii=False, indent=2))

    @staticmethod
    def _segment_row(index: int, plan: Any) -> dict[str, Any]:
        """规划结果 → 快照里的段条目（``index`` 转成 1 起的执行段号）。

        段内参考素材子集（D7 §10 / #258）随段条目只读回显：``number`` 是段内重编号
        后的号（段词正文引用的就是它），``original_number`` 是整片原号。子集来自规划期
        定案并落进 plan.json 的那一份，不在这里重算。
        """
        assets: list[dict[str, Any]] = []
        stored = getattr(plan, "assets_in_segment", None)
        if stored:
            from ..segment_refs import SegmentAssetScope

            scope = SegmentAssetScope.from_dict(stored)
            assets = [
                {"number": item.new_picture, "name": item.name,
                 "original_number": item.original_picture}
                for item in scope.pictures
            ]
        return {
            "index": index + 1,
            "start_s": int(plan.start_s),
            "end_s": int(plan.end_s),
            "shots_in_segment": [int(shot) for shot in plan.shots_in_segment],
            "summary": str(plan.summary),
            "end_hook": str(plan.end_hook),
            "status": SEGMENT_STATUS_PENDING,
            "prompt_artifact_id": "",
            "video_asset_id": "",
            "assets": assets,
        }

    def _segment_step(self, session_id: str) -> tuple[str, int]:
        """下一次 segmenting job 该做哪件：看**已落盘**的段状态，不看 job 记录。

        段按 index 顺序推进：当前段＝第一条非 passed 的段。段状态本身就是步骤判据，
        于是失败重试无需额外记账——``validating`` 重跑校验、``pending`` 重跑写词。
        全部段都 passed 时只剩拼接（``assemble``）：拼接失败会落 ``failed``，重试时
        这里照样给出 ``assemble``，不需要另记一笔「还没拼」。
        """
        session = load_session(self.store.session_directory(session_id))
        if session is None or not session.segments:
            return (SEGMENT_STEP_PLANNING, 0)
        if session.brief.is_director:
            return self._director_segment_step(session_id, session)
        for row in sorted(
                session.segments, key=lambda item: int(item.get("index", 0))):
            status = str(row.get("status") or "")
            if status == SEGMENT_STATUS_PASSED:
                continue
            number = int(row.get("index") or 0)
            if status == SEGMENT_STATUS_VALIDATING:
                return (SEGMENT_STEP_VALIDATE, number)
            if status == SEGMENT_STATUS_PENDING:
                return (SEGMENT_STEP_WRITE, number)
            # waiting_video：在等人交视频，本不该有 job 在跑；给一个温和收尾。
            return (SEGMENT_STEP_DONE, number)
        return (SEGMENT_STEP_ASSEMBLE, 0)

    def _director_segment_step(
        self, session_id: str, session: Any,
    ) -> tuple[str, int]:
        """导演台段循环下一次做什么：**全部读盘**（段状态 + 词文件 + 段首图 sidecar）。

        与 base/ref 的区别只在「pending 的下一步」：一段在等视频之前，先要按需词
        （切镜段首帧词、运镜/收尾段尾帧词），切镜段还要等用户挂一张本段首帧图。
        段状态仍是同一套四态——``validating`` 只表示「视频收了、慢收尾还没落完」。
        """
        from ..director import frame_meta
        from ..director.frames import FIRST_SEGMENT_TYPE, needs_first_frame_image
        from ..director.pack import film_end_still
        from ..director.planning import plan_path, read_plan_json
        from ..director.firstframe import FIRST_FRAME_IMAGE_FIELD, firstframe_path
        from ..director.prompts import segment_path
        from ..director.tailframe import needs_tailframe, tailframe_path

        directory = self.store.session_directory(session_id)
        # 段表先读、先校验：坏表不能在「当前段在等视频」这一支被静默放过——续跑
        # 之后交付要读同一张表，坏表晚一点炸只会让用户更晚知道（#262 的同一条纪律）。
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"导演台段表读不回来，段循环无法继续：{exc}") from exc
        current = next(
            (row for row in sorted(
                session.segments, key=lambda item: int(item.get("index", 0)))
             if str(row.get("status")) != SEGMENT_STATUS_PASSED), None)
        if current is None:
            # 全部段通过：交付待办**已决议**（带两个素材 id）才跑交付 job；否则是
            # 刚挂出待办、正等用户交件——`_segment_step` 本不该被调到，但用它兜住
            # 能让「技巧性命名」这种错判退化成一次温和收尾，而不是起一份空交付。
            if self._director_delivery_submitted(session):
                return (DIRECTOR_STEP_DELIVERY, 0)
            return (DIRECTOR_STEP_DONE, 0)
        number = int(current.get("index") or 0)
        status = str(current.get("status") or "")
        if status == SEGMENT_STATUS_VALIDATING:
            return (DIRECTOR_STEP_FINALIZE, number)
        if status == SEGMENT_STATUS_WAITING_VIDEO:
            # 「等视频」本该有它的 pending 待办（入口挂在待办上）；改词收尾的
            # ``_drop`` 会按波及区间滤掉下游段的未决视频待办（#394 真实验收：
            # 第 6 段待办在第 5 段改词收尾被滤、段行却已是 waiting_video，步进机
            # 此前直接 DONE 温和收尾、待办永不长回来）。没有待办就补挂——
            # ``_hang_director_todo`` 挂法幂等（同类旧项先滤后挂），不会挂重。
            has_pending_video = any(
                str(item.get("kind")) == step_machine.ACTION_SEGMENT_VIDEO
                and str(item.get("status")) == "pending"
                and int(item.get("segment_index") or 0) == number
                for item in session.action_items)
            if has_pending_video:
                return (DIRECTOR_STEP_DONE, number)
            return (DIRECTOR_STEP_WAIT_VIDEO, number)
        if status == SEGMENT_STATUS_PASSED:
            return (DIRECTOR_STEP_DONE, number)

        segment = next(
            (item for item in plan.segments if item.index == number), None)
        if segment is None:
            raise RuntimeError(f"导演台段表里找不到第 {number} 段")
        # 主流 fl2v 运动词缺席兜底（#430）：阶段 2 出口跳过集（槽位感知、只挡
        # 有首帧槽未批段）挡下的段，首帧批下来之后运动词仍要有人写。步进机在
        # 判任何审批步之前先认「本段运动词在不在盘上」——在，落回下面的审批
        # 判定；不在，停在补写运动词的执行步（``DIRECTOR_STEP_SEGMENT_WRITE``，
        # 执行体与阶段 2 写段同源、只写缺的那一段）。否则批下来的段会卡在
        # 「等段图」而没有段词可对，跟判回阶段 2 死循环是同一个坑的另一面。
        if is_mainstream_fl2va(director_mode_capability(plan.mode)):
            _ff_ready = (
                needs_first_frame_image(segment.type, plan.mode)
                and firstframe_path(directory, number).is_file())
            if (_ff_ready
                    and self._director_frame_prompt_approved(
                        session, number,
                        step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)
                    and not segment_path(directory, number).is_file()):
                return (DIRECTOR_STEP_SEGMENT_WRITE, number)
        # 主流 i2v 换图运动词缺席兜底（#429）：换段首帧图删了本段段词后，
        # 步进机下一判先认「本段运动词在不在」——不在且首帧词已批（新鲜卡
        # 批准后）、段首图已在盘（换图受理时已落 sidecar），停在补写运动词
        # 执行步（``DIRECTOR_STEP_SEGMENT_WRITE``，与 fl2v 补写同一执行体）。
        # 判据与 fl2v 兜底同款（图在＋批在＋词不在），路线只认
        # ``is_mainstream_i2va`` 谓词一份（#466 收口主流面×I2VA 帧变体合取）：
        # i2v 旧链与主流 fl2v 该支恒假、行为不变；不在批前先判——未批时落回
        # 下面切镜段审批步停机（先图后词闸与帧词批准门分列两条，不合并）。
        if (is_mainstream_i2va(director_mode_capability(plan.mode))
                and needs_first_frame_image(segment.type, plan.mode)
                and number > 1
                and firstframe_path(directory, number).is_file()
                and self._director_frame_prompt_approved(
                    session, number,
                    step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)
                and not segment_path(directory, number).is_file()):
            _meta_i2v = frame_meta.read_frame_meta(
                firstframe_path(directory, number)) or {}
            _img_i2v = str(_meta_i2v.get(FIRST_FRAME_IMAGE_FIELD) or "")
            if _img_i2v and Path(_img_i2v).is_file():
                return (DIRECTOR_STEP_SEGMENT_WRITE, number)
        # 切镜段：首帧词自动产出；产完后等用户把用它生成的图挂回来。开场段的首帧
        # 已经在阶段 2 前的 director_start_image 收过，不再重复产词（CLI 同一判据）。
        if (segment.type != FIRST_SEGMENT_TYPE
                and needs_first_frame_image(segment.type, plan.mode)):
            prompt = firstframe_path(directory, number)
            if not prompt.is_file():
                return (DIRECTOR_STEP_FIRSTFRAME, number)
            # fl2v 双批准门·段首帧词（#430）：词在盘上但未经人批准时停在审批步，
            # 不挂段图待办、不写该段运动词。判据只问 ``is_mainstream_fl2va`` 谓词
            # 一份（#466：主流面＋FL2VA 帧变体才拦），旧链 fl2v 与 i2v 的步进
            # 一字不变；i2v 的批准事实由阶段 2 收尾门管，这里不重复判。
            if (is_mainstream_fl2va(director_mode_capability(plan.mode))
                    and not self._director_frame_prompt_approved(
                        session, number,
                        step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)):
                return (DIRECTOR_STEP_FIRSTFRAME_REVIEW, number)
            # i2v 换图审批步（#429）：主流 i2v 换图收尾挂的新鲜 pending 卡
            # supersede 旧批后，步进机须停在审批步等这张新卡裁定——判据与
            # fl2v 同款（``is_mainstream_i2va`` 谓词＋未批，#466 收口主流面×
            # I2VA 帧变体合取），只扩到 i2v 一份：i2v 旧链该支恒假。
            # 未批时停在这里，不落到下面的段图判据；批准后由上方兜底支在
            # 「词缺」时补写段词、词在时落回段图判据（图已在盘则等视频）。
            if (is_mainstream_i2va(director_mode_capability(plan.mode))
                    and not self._director_frame_prompt_approved(
                        session, number,
                        step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW)):
                return (DIRECTOR_STEP_FIRSTFRAME_REVIEW, number)
            meta = frame_meta.read_frame_meta(prompt) or {}
            image = str(meta.get(FIRST_FRAME_IMAGE_FIELD) or "")
            if not image or not Path(image).is_file():
                return (DIRECTOR_STEP_SEGMENT_IMAGE, number)
        # 运镜/收尾段：尾帧词自动产出；``ending`` 有作者给的全片尾帧时跳过（#149：
        # 作者终点优先，不写词、不花那次模型调用）。
        if needs_tailframe(segment.type, plan.mode):
            skip_ending = (segment.type == "ending"
                           and film_end_still(directory) is not None)
            if not skip_ending and not tailframe_path(directory, number).is_file():
                return (DIRECTOR_STEP_TAILFRAME, number)
            # fl2v 双批准门·段尾帧词（#430）：词在盘上但未批时停在尾帧词审批步，
            # 不挂 ``segment_video``——尾帧词经人批准才允许交该段成片。
            # ``ending`` 已给全片尾帧时 ``skip_ending`` 为真、尾帧词根本不产，
            # 这里不拦（作者终点优先，与写词步同一跳过判据）；路线准入走
            # ``is_mainstream_fl2va`` 谓词（#466）。
            if (is_mainstream_fl2va(director_mode_capability(plan.mode))
                    and not skip_ending
                    and tailframe_path(directory, number).is_file()
                    and not self._director_frame_prompt_approved(
                        session, number,
                        step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW)):
                return (DIRECTOR_STEP_TAILFRAME_REVIEW, number)
        return (DIRECTOR_STEP_WAIT_VIDEO, number)

    @staticmethod
    def _director_delivery_submitted(session: Any) -> bool:
        """交付待办是否已被决议且带着两个素材 id（#266 的续跑判据）。

        只看快照里的事实：崩溃/重启后重放会把这两个 id 补回待办上，所以「该跑交付」
        不依赖任何 job 记录或内存。
        """
        for item in session.action_items:
            if (str(item.get("kind")) != step_machine.ACTION_DIRECTOR_DELIVERY
                    or str(item.get("status")) != "resolved"):
                continue
            if (str(item.get("video_asset_id") or "").strip()
                    and str(item.get("pack_asset_id") or "").strip()):
                return True
        return False

    @staticmethod
    def _load_segment_plans(directory: Path) -> list[Any]:
        """读回本会话的 ``segments/plan.json``（与 CLI 同形，``from_dict`` 往返）。

        写词与校验都要 ``plan.end_hook`` 与段长；plan.json 是规划时落下的**同一套分段**
        事实（重算是另一套边界），所以只读它、不重算。
        """
        path = directory / SEGMENTS_DIRNAME / SEGMENT_PLAN_FILENAME
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        from ..segment_planner import SegmentPlan

        try:
            return [SegmentPlan.from_dict(entry) for entry in raw]
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"段表读不回来：{path}（{exc}）") from exc

    def _execute_segment_write(self, session_id: str, job_id: str,
                               cancel_event: threading.Event, number: int) -> dict[str, Any]:
        """写第 ``number`` 段提示词并落成产物（D6 §5.3/§7，D7 §10 分叉）。

        base（legacy #445 核查）：三档 mainstream 恒不进段循环，本支只剩旧 base 长片
        会话兼容。请求要带第 N-1 段视频的尾帧锚——它由上一段校验通过时写进
        ``stage_state.bridge_frame_descriptions``，这里只把 state 原样交给写段器，
        不另抄一份锚。写词必须**逐段增量**，不能一次把所有段写完再收视频。

        ref（现行非导演台段循环的唯一走法）：没有桥接帧，段词落
        ``segments/segment-NN.md``（与旧 base 的 ``shot-NN.md`` 并列的两条模式），
        走 ``RefSegmentJob.write_segment``。
        """
        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        if session.brief.is_ref:
            return self._write_ref_segment(
                session_id, job_id, cancel_event, number, directory, session)
        plans = self._load_segment_plans(directory)
        plan = next((item for item in plans if item.index == number - 1), None)
        if plan is None:
            raise RuntimeError(f"段表里找不到第 {number} 段")
        state = dict(session.stage_state)
        node = f"{SEGMENT_WRITE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if self.fake_pipeline:
            from .fake_pipeline import segment_prompt

            text: str | None = segment_prompt(plan, plans, state)
        else:
            from ..model_factory import build_chat_model
            from ..segment_prompts import write_segment_v2

            text = write_segment_v2(plan, plans, state, build_chat_model())
        if cancel_event.is_set():
            raise JobCancelled(node)
        if not text or not str(text).strip():
            raise RuntimeError(f"第 {number} 段写词没有产出可用提示词")
        name = f"{SEGMENTS_DIRNAME}/shot-{number:02d}.md"
        artifact = self.store.write_text_artifact(
            session_id, name, str(text), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number, "artifact_id": artifact.artifact_id}

    def _write_ref_segment(self, session_id: str, job_id: str,
                           cancel_event: threading.Event, number: int,
                           directory: Path, session: Any) -> dict[str, Any]:
        """多参写段（D7 §10 / #258）：从盘上重建作业，**不重新规划**。

        规划是慢速模型调用，重跑会得到另一套段边界，而已通过的段只对产出它的那一套
        有意义。所以写段只读 ``segments/plan.json``（边界已定案）＋从 state 现拼的
        取材素材（``_ref_material_text(session)``，经 ``whole_prompt`` 传入）——整片
        ``video-prompt.md`` 存档已于 #410 退役，这里不再读它（旧会话若仍有该文件由
        续跑 loader 兼容）。这条重建口与 CLI 续跑同源
        （``load_ref_segments_for_resume``）。直出形态的段文件在规划时就写好了，
        ``reuse_written`` 让它零 LLM 直接复用。
        """
        from ..ref_segments import load_ref_segments_for_resume

        ref_meta, _asset_paths = self._ref_plan_inputs(session)
        llm = None
        if not self.fake_pipeline:
            from ..model_factory import build_chat_model

            llm = build_chat_model()
        node = f"{SEGMENT_WRITE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started", stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        job = load_ref_segments_for_resume(
            directory, total_s=session.brief.duration, llm=llm, ref_meta=ref_meta,
            # 全片锁定卡（#404）：续跑/逐段写段时从会话状态带回来，别让后写的段丢掉它。
            film_lock=dict(session.stage_state).get("film_lock"),
            # 整片存档已删（#410）：续跑取材从 state 现拼传入，不再读 video-prompt.md。
            whole_prompt=self._ref_material_text(session))
        if number > len(job.plans):
            raise RuntimeError(f"段表里找不到第 {number} 段")
        text, _issues = job.write_segment(number)
        if cancel_event.is_set():
            raise JobCancelled(node)
        if not str(text).strip():
            raise RuntimeError(f"第 {number} 段写词没有产出可用提示词")
        name = f"{SEGMENTS_DIRNAME}/segment-{number:02d}.md"
        # 产物写入仍走 store 的唯一入口（原子写 + 登记 + 事件）；``write_segment``
        # 已按 CLI 口径落过同一份文件，这里再写一次是为了让工作台的产物账与事件成对。
        artifact = self.store.write_text_artifact(
            session_id, name, str(text), job_id=job_id)
        # 段级注入卡（#257 的唯一写入口）：段词落地即卡落地，与段词同屏。
        self._write_segment_injection_card(
            session_id, number, job, job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done", stage=step_machine.STEP_SEGMENTING)
        return {"number": number, "artifact_id": artifact.artifact_id}

    def _execute_segment_validation(self, session_id: str, job_id: str,
                                    cancel_event: threading.Event,
                                    number: int) -> dict[str, Any]:
        """剥尾帧 → 读图 → 与本段 ``end_hook`` 对照，产出一句**语义提示**（#270）。

        现行非导演台段循环只有 ref 走此函数上面的 ``is_ref`` 早分支（
        ``_validate_ref_segment``）；本段 base 分支是 legacy（#445 核查）：base 三档恒
        不进段循环，只服务旧 base 长片会话兼容。

        语义检查从硬闸门降级为提示（ADR 0039）：``end_hook`` 是规划期的意图，不是成片的
        验收判据。于是这里只有两种返回：

        - 技术异常（剥尾帧失败、文件读不到、素材缺失）**抛错**，由 ``_run`` 落 ``failed``
          ——下一段没有首帧锚，这是系统故障，重试重跑同一次校验、不要求重交素材；
        - 其余一律返回（段照常 ``passed``）：读图与末态一致 → 空提示；有差异 → 「语义检查
          提示」；读图或判据不可用 → 「语义检查未完成」。

        读图走唯一读图口 ``describe_bridge_frame``（内部 ``describe_image``）；桩管线把这
        一步连同判据一起桩掉，但**剥尾帧始终是真的**（cv2，无需模型）。
        """
        from ..tools.frame_auditor import describe_bridge_frame, extract_last_frame
        from ..segment_validation import (
            semantic_warning_text,
            validation_incomplete_text,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        if session.brief.is_ref:
            # ref 没有桥接帧、也没有「尾帧对照末态」这一道（ADR 0011）：段尾语义在
            # 写段时由段内注记判过，提交时只看技术档（resolve 已判）+ 段词还在。
            return self._validate_ref_segment(
                session_id, job_id, cancel_event, number, directory, session)
        row = next(
            (item for item in session.segments
             if int(item.get("index", 0)) == int(number)), None)
        if row is None:
            raise RuntimeError(f"快照里找不到第 {number} 段")
        asset_id = str(row.get("video_asset_id") or "")
        if not asset_id:
            raise RuntimeError(f"第 {number} 段没有已交的视频")
        # 已交素材的归属/mp4 容器在 resolve 时判过；这里只取路径（失败即技术异常）。
        resource = self.store.resolve_asset_media(asset_id)
        plans = self._load_segment_plans(directory)
        plan = next((item for item in plans if item.index == number - 1), None)
        if plan is None:
            raise RuntimeError(f"段表里找不到第 {number} 段")
        node = f"{SEGMENT_VALIDATE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        # 剥尾帧失败/文件读不到＝系统故障（下一段没有首帧锚），照旧抛错落 failed。
        # 落点是登记产物（kind ``bridge_frame``）：命名走 ``bridge_frame_name``，
        # 与「算不算产物」的模式共用一处，产物清单因此自动收录这张图。
        tail = extract_last_frame(
            resource.path,
            directory / bridge_frame_name(number),
            # 首尾帧链恒取末帧（issue #98）：取到倒数第几帧决定下一段回退几帧。
            sharpest=False)
        if cancel_event.is_set():
            raise JobCancelled(node)
        tail_description = ""
        semantic_warning = ""
        if self.fake_pipeline:
            from .fake_pipeline import judge_segment_end_hook, segment_tail_description

            tail_description = segment_tail_description(plan)
            difference = judge_segment_end_hook(
                plan.end_hook, tail_description, number)
            if difference:
                semantic_warning = semantic_warning_text(
                    difference, plan.end_hook, tail_description)
        else:
            try:
                # 读图返回可空；先落到独立变量再判空，否则 mypy 会按前一分支的 str 收窄。
                described = describe_bridge_frame(tail)
                if not described:
                    raise RuntimeError("视觉服务不可用")
                tail_description = described
                from ..model_factory import build_chat_model
                from ..segment_validation import judge_end_hook

                difference = judge_end_hook(
                    plan.end_hook, tail_description, build_chat_model())
            except Exception as exc:  # noqa: BLE001 - 读图/判据不可用不阻断，降级成提示
                # 语义检查做不成本身不是「视频不合格」：段照常通过，只附一句说明。
                semantic_warning = validation_incomplete_text(str(exc))
            else:
                if difference:
                    semantic_warning = semantic_warning_text(
                        difference, plan.end_hook, tail_description)
        if cancel_event.is_set():
            raise JobCancelled(node)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {
            "number": number,
            # 空串＝无提示；非空＝段记录与段卡片上展示的语义提示正文。
            "semantic_warning": semantic_warning,
            "description": tail_description,
            "end_hook": plan.end_hook,
        }

    def _validate_ref_segment(self, session_id: str, job_id: str,
                              cancel_event: threading.Event, number: int,
                              directory: Path, session: Any) -> dict[str, Any]:
        """ref 段校验：**不建桥接帧、不剥尾帧、不调读图、不判 end_hook**（ADR 0011）。

        多参的段尾语义靠写段时的段内注记（``validate_ref_segment``）判，不在提交时
        再读一次图：读图判据是首尾帧链的东西（下一段的帧锚要从尾帧来），ref 没有下一段
        的帧锚可喂。这里只剩两件：技术档（resolve 同步判过，重判会漂）与「段词还在」
        ——段落定成 ``passed`` 的前提是这一段的产出与提交对得上。
        """
        row = next(
            (item for item in session.segments
             if int(item.get("index", 0)) == int(number)), None)
        if row is None:
            raise RuntimeError(f"快照里找不到第 {number} 段")
        asset_id = str(row.get("video_asset_id") or "")
        if not asset_id:
            raise RuntimeError(f"第 {number} 段没有已交的视频")
        # 归属与容器在 resolve 判过；这里只确认素材仍在盘上（读不到＝技术故障）。
        self.store.resolve_asset_media(asset_id)
        prompt_path = directory / SEGMENTS_DIRNAME / f"segment-{number:02d}.md"
        if not prompt_path.is_file() or not prompt_path.read_text(
                encoding="utf-8").strip():
            raise RuntimeError(
                f"第 {number} 段的段词不见了（{prompt_path.name}）："
                "无从确认这份提交对应哪一段提示词")
        node = f"{SEGMENT_VALIDATE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started", stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if cancel_event.is_set():
            raise JobCancelled(node)
        self._emit_progress(
            session_id, job_id, node, "done", stage=step_machine.STEP_SEGMENTING)
        # ``description`` 留空：收尾据此跳过桥接帧锚的写入（ref 没有下段的帧锚）。
        # 语义提示恒空：ref 不做尾帧对照，段词域内校验已在写段时做过（ADR 0011）。
        return {"number": number, "semantic_warning": "",
                "description": "", "end_hook": ""}

    def _execute_segment_assemble(self, session_id: str, job_id: str,
                                  cancel_event: threading.Event) -> Any:
        """把本会话**已通过**的段接成 ``final.mp4``（D6 §9）：只调用 ``assemble_film``。

        ``plans`` 读本会话的 ``segments/plan.json``；``rows`` 由本会话段状态构造——
        CLI 的 ``segments/shot-ledger.jsonl`` 在这里一次都不读（spec §2/§10：两套风格
        互不续接）。「未通过即不拼」不住在这里：它住在 ``assemble_film`` 里，这里只
        提供「哪几段过了」这份事实。
        """
        from ..final_film import ConcatStrategy, assemble_film

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        plans = self._load_segment_plans(directory)
        rows: dict[int, dict[str, Any]] = {}
        for row in session.segments:
            if str(row.get("status")) != SEGMENT_STATUS_PASSED:
                continue
            number = int(row.get("index") or 0)
            asset_id = str(row.get("video_asset_id") or "")
            if not asset_id:
                # 通过却没有视频引用：不当成「这段可以拼」静默放行——缺席的段由
                # ``assemble_film`` 点名，用户才知道该补哪一段。
                continue
            try:
                resource = self.store.resolve_asset_media(asset_id)
            except WorkbenchError as exc:
                raise RuntimeError(
                    f"第 {number} 段的视频素材读不到（{asset_id}）：{exc}") from exc
            rows[number] = {"video": resource.path}

        node = SEGMENT_ASSEMBLE_NODE
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if cancel_event.is_set():
            raise JobCancelled(node)
        # 拼接口径是**路线属性**（D7 §10 / ``final_film`` 的既有纪律）：首尾帧链的第
        # N+1 段首帧就是第 N 段末帧，原样接会重一帧，所以裁首帧；ref 没有帧链、段与段
        # 之间没有共享首帧，裁首帧只会吃掉用户交的帧（成片少一帧）。
        if session.brief.is_ref:
            strategy = ConcatStrategy.STREAM_COPY_FIRST
        else:
            strategy = ConcatStrategy.TRIM_FIRST_FRAME
        film = assemble_film(
            plans=plans, rows=rows, total_s=int(session.brief.duration),
            out_path=directory / ARTIFACT_FINAL_FILM,
            strategy=strategy,
            reencode_crf=16,
            remedy_hint="重跑本段并重新验收通过后，成片会自动取用最新的那份视频。",
        )
        if cancel_event.is_set():
            raise JobCancelled(node)
        if film.path is None:
            # 不产出成片＝任务失败；reason 原样带走（它已经说了缺哪一段）。
            raise SegmentAssemblyRefused(film.reason)
        for note in film.warnings:
            # 成片提醒（只报短、接缝退回重复首帧）没有别的事件位可进，落日志至少留痕。
            logger.warning("成片提醒：%s / %s", session_id, note)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return film

    def _execute_revise(self, session_id: str, job_id: str,
                        cancel_event: threading.Event,
                        entries: list[dict[str, Any]]) -> dict[str, Any]:
        """线程里跑的修订重跑：设定级按层次截断重跑阶段 1，画面级重出关键帧提示词。

        多条修订的执行顺序＝**链上最上游的层次先跑，画面级最后**：设定级改动会换掉
        画面级节点的输入，反过来先跑画面级等于拿旧设定出词。
        """
        if self.fake_pipeline:
            return self._execute_revise_fake(session_id, job_id, cancel_event)
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN
        from ..user_revisions import (
            LAYER_FRAME,
            LAYER_SPECS,
            SETTING_REVISION_KEY,
            active_revisions,
            log_frame_round,
            mark_revision_applied,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        brief = self._stage1_brief(session)
        state = dict(session.stage_state)
        # 链按「所选链」现推（#418）：排序、分工与重跑切片都认这次修订实际走的那条链——
        # 钉死旧链常量时新主干会话会在第一层就被送进旧链切片（#416 跨票约束点名在案）。
        chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        setting_entries = [entry for entry in entries if entry["layer"] in LAYER_SPECS]
        setting_entries.sort(key=lambda entry: chain.index(
            LAYER_SPECS[entry["layer"]].resume_from))
        frame_entries = [entry for entry in entries if entry["layer"] == LAYER_FRAME]

        for entry in setting_entries:
            spec = LAYER_SPECS[entry["layer"]]
            initial_state = dict(state)
            # 本轮这条修订经独立入参键进重跑（唯一读者 user_revisions.setting_revision_block）
            initial_state[SETTING_REVISION_KEY] = {
                "layer": spec.value, "text": entry["text"]}
            state = self._rerun_stage1(
                session_id, job_id, cancel_event, brief, initial_state, spec.resume_from)
            # 入参块与断点元数据都不是产物，不许顺着 state 流到下一次重跑或阶段 2。
            state.pop(SETTING_REVISION_KEY, None)
            state.pop("_progress", None)
            # 先标已落地再落盘：清单与台账记的必须是同一个事实（重跑失败时走不到这里）。
            mark_revision_applied(state, entry)
            self._save_revision_state(session_id, state)
            log_frame_round(
                directory, round_index=int(entry["round"]), layer=spec.value,
                feedback_this_round=entry["text"],
                active_revisions=active_revisions(state),
                bundle=state.get("fl2va_prompt_bundle"),
                base_used=False)  # 设定级重跑不上基线（它改的就是设定产物本身）

        if frame_entries:
            state = self._rerun_frame_prompts(
                session_id, job_id, cancel_event, brief, state, frame_entries)
            self._save_revision_state(session_id, state)

        state.pop("_progress", None)
        # 每轮修订重跑完成都把审查面刷新一遍（spec §7 / §14 风险表）：审查看到的
        # 必须是这一稿，而不是上一轮意见之前的旧稿。
        self._write_stage1_artifacts(session_id, job_id, state)
        # 修订重跑用的是阶段 1 的 brief（ref 路线不带 refs，见 ``_stage1_brief``）；回执里
        # 交回原样，避免任何人顺手把它写回会话文件（台账是唯一真源）。
        return {"state": state, "brief": session.brief}

    def _execute_revise_fake(self, session_id: str, job_id: str,
                             cancel_event: threading.Event) -> dict[str, Any]:
        """桩修订：把本轮意见拼进固定稿并刷新产物，不区分层次。

        内容是假的不等于形状是假的：state 里仍带累积修订（``_decide`` 已写入），
        产物仍走同一个落盘入口——浏览器 E2E 要验的是「重跑后看到新稿」。
        """
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN
        from .fake_pipeline import stage1_state

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        # 桩修订只报链首/链尾两条：计划仍登记实际会报的那条链，序号总数才对得上（#416）。
        # 链按所选链现推（#418）：新主干会话报新链首尾、旧链会话报旧链首尾，不钉常量。
        chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        self._set_run_plan(job_id, chain)
        self._emit_progress(session_id, job_id, chain[0], "started")
        if cancel_event.is_set():
            raise JobCancelled(chain[0])
        state = stage1_state(self._stage1_brief(session), dict(session.stage_state))
        self._emit_progress(session_id, job_id, chain[-1], "done")
        self._write_stage1_artifacts(session_id, job_id, state)
        return {"state": state, "brief": session.brief}

    def _save_revision_state(self, session_id: str,
                             state: dict[str, Any]) -> None:
        """把一次重跑后的 state 落盘（会话仍在 running）：已落地标记与累积清单不能丢。"""
        self.store.mutate(session_id, lambda _detail: {
            "status": step_machine.STATUS_RUNNING, "stage_state": state})

    def _rerun_stage1(self, session_id: str, job_id: str,
                      cancel_event: threading.Event, brief: Any,
                      initial_state: dict[str, Any],
                      start_node: str) -> dict[str, Any]:
        """从 ``start_node`` 截断重跑阶段 1（复用 ``run_stage1(resume_from_node=...)``）。"""
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN, run_stage1

        # 切片与应跑总数都从「所选链」现推（#418）：brief 是这次修订真实的执行面，
        # 链外起点让 ``chain.index`` 当场抛错（大声拒绝），而不是钉死旧链静默降级。
        chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        steps = chain[chain.index(start_node):]
        # 本次重跑真正会边走边报的节点序列（#416）：来自切出来的 steps，不另抄链表。
        self._set_run_plan(job_id, steps)

        def on_step_done(node_name: str, current_state: dict) -> None:
            if node_name in steps:
                progress_state = dict(current_state)
                progress_state["_progress"] = {"last_completed_node": node_name}
                self._save_progress(
                    session_id, job_id, progress_state, node_name)
                self._emit_progress(session_id, job_id, node_name, "done")
            if cancel_event.is_set():
                raise JobCancelled(node_name)

        # 只报起点开始、随后按真实回调逐个报完成：中间有些节点在本路线不出产物、
        # 回调根本不会来，替它们编 started 会留下一条永远不结束的假事件。
        self._emit_progress(session_id, job_id, steps[0], "started")
        return dict(run_stage1(
            brief, self.config, initial_state=initial_state,
            resume_from_node=start_node, on_step_done=on_step_done)[0])

    def _rerun_frame_prompts(self, session_id: str, job_id: str,
                             cancel_event: threading.Event, brief: Any,
                             state: dict[str, Any],
                             entries: list[dict[str, Any]]) -> dict[str, Any]:
        """画面级修订：按向导既有语义重出 ``fl2va_frame_prompts``（基线块注入）。

        节点从 state 读累积清单（``render_revision_block(pending_revisions(...))``），
        所以这里只负责补上**修订基线**这个独立入参键——与 ``_user_revision_loop``
        同一条接线。撤销块留空：决议接口这一版不承载撤销（清单的撤走走向导）。

        单帧点名复用（#422）：本轮 frame 条目若恰有一条命中单帧重出（first/last）且只有
        一个目标帧，节点跑完后只取那一帧合并回当前包（走 ``_apply_single_frame_rerun``
        同一纯函数与断言）；多条分别命中两帧时不猜——整包路原样跑，点名两帧本来就是
        整包语义。台账沿用 entries 既有轮次逐条记，不另起轮次（旧链条目自带 round）。
        """
        from ..graph.nodes import make_nodes
        from ..ui.wizard import _build_role_agents_on_demand
        from ..user_revisions import (
            FRAME_BASELINE_KEY,
            FRAME_REVOKED_KEY,
            LAYER_FRAME,
            active_revisions,
            classify_frame_redo,
            log_frame_round,
            render_baseline_block,
        )

        directory = self.store.session_directory(session_id)
        model, agents = _build_role_agents_on_demand(brief)
        nodes = make_nodes(agents, model, brief, self.config)
        updated = dict(state)
        updated["brief"] = brief
        baseline = render_baseline_block(state.get("fl2va_prompt_bundle"))
        if baseline:
            updated[FRAME_BASELINE_KEY] = baseline
        else:
            updated.pop(FRAME_BASELINE_KEY, None)
        updated.pop(FRAME_REVOKED_KEY, None)

        self._emit_progress(
            session_id, job_id, step_machine.FRAME_PROMPT_NODE, "started")
        update = nodes[step_machine.FRAME_PROMPT_NODE](updated)
        # 台账的 base_used 取「节点真的拿到了基线」，不重判渲染结果（同向导接线）。
        base_used = FRAME_BASELINE_KEY in updated
        if isinstance(update, dict):
            updated.update(update)
        # 基线是本轮入参、不是产物：跑完即摘，不许顺着 state 流到阶段 2。
        updated.pop(FRAME_BASELINE_KEY, None)
        self._emit_progress(
            session_id, job_id, step_machine.FRAME_PROMPT_NODE, "done")
        if cancel_event.is_set():
            raise JobCancelled(step_machine.FRAME_PROMPT_NODE)

        # 单帧化（#422）：先收集本轮命中，再决定走不走合并——命中两帧各一则整包原样。
        redo_targets = {
            target for entry in entries
            if (target := classify_frame_redo(str(entry.get("text") or "")))
        }
        if len(redo_targets) == 1:
            frame_name = next(iter(redo_targets))
            fresh_dict = updated.get("fl2va_prompt_bundle")
            if not isinstance(fresh_dict, dict):
                raise RuntimeError(
                    f"单帧定向重出（{frame_name}）帧节点没有产出新帧包，拒绝落盘")
            # 先分离新旧两包再合：节点 update 已把新整包覆盖进 updated，合并口要拿
            # 的「当前包」是节点运行前的那份（state 原稿）。顺序钉死（#422）：current
            # 必须在 pop 之前从 state 取；旧链从无端到端用例时这条顺序写反了——pop
            # 掉覆盖后的 updated 再读 current 永远缺键、单帧化在旧链上必炸，而主流
            # 续段走独立装配（current 直接取自未被节点覆盖的 state）故未露头。
            current_dict = state.get("fl2va_prompt_bundle")
            # 先摘掉节点刚写的整包再合：合并口只动点名一帧，state 里留哪份都必须经它断言。
            updated.pop("fl2va_prompt_bundle", None)
            if isinstance(current_dict, dict):
                updated["fl2va_prompt_bundle"] = current_dict
            merged_state = self._apply_single_frame_rerun(
                directory, updated, frame_name=frame_name,
                fresh_bundle=fresh_dict,
                feedback_text="；".join(
                    str(entry.get("text") or "").strip()
                    for entry in entries
                    if str(entry.get("text") or "").strip()),
                base_used=base_used,
                round_index_override=int(entries[0]["round"]) if entries else None)
            # 台账已由合并口按首条轮次记了一行；其余条目（同轮多条时）不再逐条记——
            # 同一次帧节点调用只有一次产物，记两行会把「一轮两行 round 相同」又引进来。
            return merged_state

        for entry in entries:
            log_frame_round(
                directory, round_index=int(entry["round"]), layer=LAYER_FRAME,
                feedback_this_round=entry["text"],
                active_revisions=active_revisions(updated),
                bundle=updated.get("fl2va_prompt_bundle"),
                base_used=base_used)
        return updated

    # ------------------------------------------------------------------
    # 落盘
    # ------------------------------------------------------------------

    def _job_or_running(self, job_id: str, detail: Any) -> JobSummary:
        job = _find_job(detail.jobs, job_id)
        return job or JobSummary(job_id=job_id, status="running")

    def _succeed_job(self, detail: Any, job_id: str, *,
                     detail_text: str | None = None) -> list[dict[str, Any]]:
        """把本任务标成 ``succeeded`` 并 upsert 回快照，返回新的 jobs 列表。

        十几个收尾闭包逐字重复这三行（#253 复审：``_hang_director_todo`` /
        ``_finish_director_finalize`` / ``_finish_pack`` 等）。status 与 finished_at
        的写法一旦改口径，漏一处就是某个任务永远停在 running——单住这一处。
        ``detail_text`` 只在需要把结论写进 job 详情的收尾上传。
        """
        update: dict[str, Any] = {"status": "succeeded", "finished_at": _now()}
        if detail_text is not None:
            update["detail"] = detail_text
        job = self._job_or_running(job_id, detail).model_copy(update=update)
        return _upsert_job(detail.jobs, _job_dict(job))

    def _set_run_plan(self, job_id: str, plan: Sequence[str]) -> None:
        """登记本次跑会执行的节点序列（#416）。

        调用点必须传**它自己正在驱动的那个序列变量**（阶段 1 是选链/续跑切片后的
        ``chain``、重跑是切出来的 ``steps``），不传链常量字面量——#418 把重跑切到
        「所选链」以后，写死的那一份会静默给出错的应跑总数。
        """
        self._run_plans[job_id] = tuple(plan)

    def _plan_position(self, job_id: str, node: str) -> tuple[int, int] | None:
        """节点在本次跑序列里的 ``(1 起序号, 应跑总数)``；序列里没有就返回 ``None``。

        带段号的节点（``segment_write-02``）按前缀在计划里定位：计划登记的是链上的
        节点名，段号是运行期拼上去的。找不到时宁可不写这两个字段，也不编一个数。
        """
        plan = self._run_plans.get(job_id)
        if not plan:
            return None
        code = node
        if code not in plan:
            prefix = node.rsplit("-", 1)[0]
            if prefix in plan:
                code = prefix
        if code not in plan:
            return None
        return plan.index(code) + 1, len(plan)

    def _progress_payload(self, job_id: str, node: str, status: str,
                          stage: str, *,
                          elapsed_ms: int | None = None) -> dict[str, Any]:
        """进度事件 payload：既有四字段 + 序列现推的节点序号与应跑总数（#416）。"""
        payload: dict[str, Any] = {"stage": stage, "node": node, "status": status}
        position = self._plan_position(job_id, node)
        if position is not None:
            payload["node_index"], payload["node_total"] = position
        if elapsed_ms is not None:
            payload["elapsed_ms"] = elapsed_ms
        # 记住「哪个节点正在跑」：失败收尾要把 failed 钉在这个节点上。
        if status == "started":
            self._active_nodes[job_id] = node
        elif self._active_nodes.get(job_id) == node:
            self._active_nodes.pop(job_id, None)
        return payload

    def _save_progress(self, session_id: str, job_id: str,
                       stage_state: dict[str, Any], node: str, *,
                       elapsed_ms: int | None = None) -> None:
        def _apply(detail: Any) -> dict[str, Any]:
            job = self._job_or_running(job_id, detail)
            return {
                "status": "running",
                "stage_state": stage_state,
                "jobs": _upsert_job(detail.jobs, _job_dict(job)),
            }

        payload = self._progress_payload(
            job_id, node, "done", step_machine.STEP_STAGE1, elapsed_ms=elapsed_ms)
        # 读与写在存储层会话锁内完成：取消请求可能刚把 job 标成 cancel_requested，
        # 先读后写会把那个标记覆盖回旧值（#217 复审）。事件与快照同一把锁、先事件后
        # 快照，序号与状态转移因此不会分家（#218）。
        self.store.mutate(
            session_id, _apply,
            events=[EventDraft("job.progress", payload, job_id=job_id)])
        self._write_active_job(session_id, job_id, node)

    def _emit_progress(self, session_id: str, job_id: str, node: str,
                       status: str, *,
                       stage: str = step_machine.STEP_STAGE1) -> None:
        """节点进度（开始/完成/跳过/等检查点/失败）：追加事件并同步快照完成态。

        快照完成态由存储层按事件折进（``apply_progress_events``），这里不另写一份
        ——刷新页面从快照恢复，靠的就是事件与快照同一次落盘（#416）。
        """
        payload = self._progress_payload(job_id, node, status, stage)
        self.store.record_events(session_id, [
            EventDraft("job.progress", payload, job_id=job_id)])

    def _mainstream_checkpoint_kind(self, session: Any,
                                    stage_state: dict[str, Any]) -> str | None:
        """新主干检查点该挂哪一处（#407）：只看已落盘的事实，不看 job。

        两处停顿的先后由产物决定——镜头表定版后先审规划（``per_shot_prompts``
        还空），逐镜词齐且 POST 报告在后才终审语义项。旧链会话两个键都不在，
        返回 ``None``，收尾一字不变（expand 不断链）。
        """
        from ..brief_parser import is_mainstream_brief

        if not is_mainstream_brief(session.brief):
            return None
        if not str(stage_state.get("shot_table") or "").strip():
            return None
        if not (stage_state.get("per_shot_prompts") or []):
            return step_machine.ACTION_MAINSTREAM_SHOT_REVIEW
        reports = stage_state.get("qc_reports") or {}
        if isinstance(reports, dict) and "post" in reports:
            return step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW
        return None

    @staticmethod
    def _qc_report_reason(stage_state: dict[str, Any], gate: str) -> str:
        """检查点待办的 ``reason`` 文案（#407）：PRE/POST 报告的人读渲染。

        呈现走待办 ``reason`` 而不新设产物文件——报告是检查点的判据材料、
        不是交付物（AC2 的风险列要「在检查点呈现」）；新开一个 artifact kind
        会改契约、改前端分组，是把「看一眼的结论」升格成「可交付的件」。
        从已落盘的字典重建 ``QCReport`` 渲染，与判定层同一个出口
        ``render_report``，语义分从字典带回（终审要看见分数才知道哪一镜弱）。
        词终审（gate="post"）同时呈现 SEQUENCE 报告：批准门把 sequence_drift
        与 POST 阻断项同级拦截，若卡上只印 POST，用户要点「通过」撞 422 才
        第一次看到序列项（2026-12-16 实跑，卡上 4 条 sequence_drift 不可见）。
        """
        from ..qc_gates import (
            QCIssue,
            QCReport,
            QCShotRow,
            QCGateThresholds,
            render_report,
        )

        reports = stage_state.get("qc_reports") or {}

        def _render_one(one_gate: str) -> str:
            raw = reports.get(one_gate) if isinstance(reports, dict) else None
            if not isinstance(raw, dict):
                return ""
            thr_raw = raw.get("thresholds") or {}
            # 回退值从判定层唯一默认口取（#413 复审）：这里曾自带 0.0/20 的第二份
            # 字面量，定版改数值时漏同步——缺键字典会按定版前口径重建报告。
            from ..qc_gates import DEFAULT_THRESHOLDS as _QC_DEFAULTS

            thresholds = QCGateThresholds(
                min_semantic_score=float(
                    thr_raw.get("min_semantic_score") or _QC_DEFAULTS.min_semantic_score),
                min_prompt_chars=int(
                    thr_raw.get("min_prompt_chars") or _QC_DEFAULTS.min_prompt_chars),
                min_shots=int(thr_raw.get("min_shots") or _QC_DEFAULTS.min_shots))
            issues = tuple(
                QCIssue(code=str(i.get("code") or ""), shot=int(i.get("shot") or 0),
                        message=str(i.get("message") or ""))
                for i in (raw.get("issues") or []) if isinstance(i, dict))
            rows = tuple(
                QCShotRow(number=int(r.get("number") or 0),
                          face_risk=bool(r.get("face_risk")),
                          verdict=str(r.get("verdict") or "pass"))
                for r in (raw.get("rows") or []) if isinstance(r, dict))
            scores_raw = raw.get("semantic_scores") or {}
            scores = tuple(sorted(
                (int(k), float(v)) for k, v in scores_raw.items()
                if str(k).strip().lstrip("-").isdigit()))
            return render_report(QCReport(
                gate=one_gate, issues=issues, rows=rows,
                thresholds=thresholds, semantic_scores=scores))

        gates = (gate, "sequence") if gate == "post" else (gate,)
        return "\n\n".join(part for part in (_render_one(g) for g in gates) if part)

    @staticmethod
    def _repair_per_shot_prompt_locks(state: dict[str, Any]) -> bool:
        """存量逐镜词重走锁定注入（#455）：旧会话在修复节头识别后无需整跑即可自愈。

        写词节点的 ``apply_film_lock`` 曾因节头识别过窄漏注入（如 ``## `` 无冒号
        节头：``_section_span`` 返回 None，组装器静默原样返回）。只在判定层放宽
        识别而不回填已落盘的逐镜词，旧会话仍会缺锁定句、被 POST 拦死。这里按
        镜号逐条重走同一 ``apply_film_lock(route="base", segment_index=number-1)``
        （与写词节点、返工出口同一口径，defects 轮转与幂等性才不会漂），改动写回
        ``state["per_shot_prompts"]`` 并返回是否有改动。坏条目原样保留，交给各自
        落盘/校验口报错，不在修复口吞掉或造新形状。
        """
        from ..film_lock import FilmLockCard, apply_film_lock

        rows = state.get("per_shot_prompts")
        if not isinstance(rows, list) or not rows:
            return False
        card = FilmLockCard.from_state(state)
        if card.empty:
            return False
        changed = False
        repaired: list[Any] = []
        for row in rows:
            if not isinstance(row, dict):
                repaired.append(row)
                continue
            try:
                number = int(row.get("number") or 0)
            except (TypeError, ValueError):
                number = 0
            old = str(row.get("prompt") or "")
            if number < 1 or not old.strip():
                repaired.append(row)
                continue
            new = apply_film_lock(
                old, card, route="base", segment_index=number - 1)
            if new != old:
                row = dict(row)
                row["prompt"] = new
                changed = True
            repaired.append(row)
        if changed:
            state["per_shot_prompts"] = repaired
        return changed

    @staticmethod
    def _fresh_prompt_review_reports(
            session: Any, state: dict[str, Any]) -> dict[str, Any]:
        """按会话当前词面重算词终审两门报告（2026-12-16 旧会话自愈）。

        ``qc_reports`` 是写词时刻落盘的事实快照；判定规则修正后，旧会话里
        仍留着旧规则报出的阻断项。批准前用同一判定层纯函数从
        ``shot_table``/``per_shot_prompts`` 重新求值，过期误报不再拦人。
        模型侧语义自评不重跑：分数与语义阻断镜号沿用已落盘 POST 报告里的
        记录（判定层确定性项全部现算，锁句按 FilmLockCard 现读）。
        """
        from ..film_lock import FilmLockCard
        from ..qc_gates import entry_shape_inputs, evaluate_post, evaluate_sequence

        # 复算前先把存量逐镜词的锁定注入补齐（#455）：判定层按修复后的词面
        # 求值才算自愈；调用方据 state 是否变化落盘并补写逐镜产物。
        JobRunner._repair_per_shot_prompt_locks(state)
        reports = dict(state.get("qc_reports") or {})
        table_text = str(state.get("shot_table") or "")
        prompts = list(state.get("per_shot_prompts") or [])
        brief = session.brief
        card = FilmLockCard.from_state(state)
        # 文生事实直接读唯一共享闸实现（#466 删除本模块包装后无中转）。
        director_t2v = legacy_director_t2v_gate(brief)
        shape, duration_s = entry_shape_inputs(
            prompts, table_text,
            total_duration_s=float(brief.duration),
            director_t2v=director_t2v)
        old_post = reports.get("post")
        if not isinstance(old_post, dict):
            old_post = {}
        scores_raw = old_post.get("semantic_scores") or {}
        semantic_scores = {
            int(k): float(v) for k, v in scores_raw.items()
            if str(k).strip().lstrip("-").isdigit()
        }
        # 语义自评的阻断镜号在落盘报告里以 identity_break issue 的形式存着
        # （evaluate_post 的语义支文案固定）；从文案认回镜号，重算时原样喂回，
        # 不让确定性项的重算把模型侧阻断结论冲掉。
        semantic_blocking = tuple(
            int(i.get("shot") or 0)
            for i in (old_post.get("issues") or [])
            if isinstance(i, dict)
            and i.get("code") == "identity_break"
            and "语义自评报了阻断项" in str(i.get("message") or "")
        )
        reports["post"] = evaluate_post(
            table_text, prompts,
            lock_clauses=tuple(card.appearance),
            semantic_scores=semantic_scores,
            semantic_blocking=semantic_blocking,
            entry_shape=shape, segment_duration_s=duration_s,
            frame_variant=shot_prompt_frame_variant(brief)).to_dict()
        reports["sequence"] = evaluate_sequence(table_text, prompts).to_dict()
        return reports

    def _finish_succeeded(self, session_id: str, job_id: str,
                          stage_state: dict[str, Any]) -> None:
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        checkpoint_kind = self._mainstream_checkpoint_kind(session, stage_state)
        # 新主干检查点的 reason 呈现当门报告（#407）：风险列与阻断项必须在卡上看得见，
        # 不是只活在 state 里（前端按工单不变量不读 stage_state）。
        qc_reason = self._qc_report_reason(
            stage_state, "pre" if checkpoint_kind
            == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW else "post") \
            if checkpoint_kind else ""
        item = ActionItemOut(
            item_id=uuid.uuid4().hex,
            # 主流路线（base 三档与导演台四模式）收尾挂两张主流检查点之一（#407），
            # 都不落这里（``_mainstream_checkpoint_kind`` 返回 None 不算数）；能落回
            # ``stage1_review`` 的是 ref（现行，阶段 1 审查）与缺 shot_table 的旧会话
            # （legacy #445 核查）。别再把这句默认值当 base 检查点。
            kind=checkpoint_kind or step_machine.ACTION_STAGE1_REVIEW,
            status="pending", created_at=_now(), reason=qc_reason or "")
        # 资产清单的派生与「落齐 N 行」跟 stage1_review 待办**同一次 mutate**（#279
        # 「资产清单的派生与落盘」）：分两次写就会出现「阶段 1 已收尾、台账还空着」的
        # 中间态，而那个中间态与「本片确实没有素材」长得一模一样。
        #
        # **每次成功收尾都重新派生**（#279 复审）：用户在 ``stage1_review`` 上选「修订」
        # 改创意后，阶段 1 会再跑一遍，清单可能改名/增减；跳过派生会让台账停在旧集合上，
        # 对账硬失败失效，错误退化成后面出词时「阶段 1 没有为「旧名」写提示词」。此刻
        # 审查待办还没批准、素材循环尚未开始，整段替换 Picture 行是安全的。
        # ref 与导演台 r2v 同口径（2026-12-17 修正）：阶段 1 派生素材清单，零素材起跑。
        # 派生对账（清单 vs 资产图提示词）在落盘前跑，不合格就让阶段 1 失败点名。
        derive = route_uses_asset_ledger(session.brief)
        derived_rows: list[dict[str, Any]] | None = None
        if derive:
            # 对账在落盘**之前**：清单与资产图词对不上是阶段 1 的结论不合格，整条
            # 阶段 1 失败并点名（不落半份台账、不挂审查待办）。放在 mutate 里抛会让
            # 异常越过 ``_run`` 的 else 分支、job 永远停在 running。
            try:
                derived_rows = derived_asset_rows(session.brief, stage_state)
            except Exception as exc:  # noqa: BLE001 - 阶段 1 的结论坏了＝这个 job 失败
                logger.exception("阶段 1 资产清单对账失败：%s / %s", session_id, job_id)
                self._finish_failed(session_id, job_id, error_code(exc), str(exc))
                return

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            # 「恰好一条」是 AC5 的原话：同一种待办若有未决的旧项，先收掉再挂新的。
            # 同 kind 才收（#407）：新链两处停顿是两个 kind，收尾挂词终审时不许把
            # 还没审的镜头表待办顺手收掉——那会让一处停顿静默消失。
            items = [
                existing.model_dump(mode="json") for existing in detail.action_items
                if not (existing.kind == item.kind
                        and existing.status == "pending")
            ]
            items.append(item.model_dump(mode="json"))
            changes: dict[str, Any] = {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "stage_state": stage_state,
                "jobs": jobs,
                "action_items": items,
            }
            if derived_rows is not None:
                changes["asset_ledger"] = merge_derived_rows(
                    detail.asset_ledger_snapshot(), derived_rows)
                changes["asset_manifest_derived"] = True
            return changes

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN},
                       job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind},
                       job_id=job_id),
        ])

    # ------------------------------------------------------------------
    # 导演台段循环（D8 §5.5-§5.6 / §8.3-§8.4 / #264）
    # ------------------------------------------------------------------

    @staticmethod
    def _director_plan_segment(directory: Path, number: int) -> tuple[Any, Any]:
        """读回段表与第 ``number`` 段；坏表/缺段都是技术故障（不能让 job 静默跳过）。"""
        from ..director.planning import plan_path, read_plan_json

        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"导演台段表读不回来，第 {number} 段推进不了：{exc}") from exc
        segment = next(
            (item for item in plan.segments if item.index == int(number)), None)
        if segment is None:
            raise RuntimeError(f"导演台段表里找不到第 {number} 段")
        return plan, segment

    def _execute_director_firstframe(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """切镜段的段首帧词（#264）：轮到该段才写，盘上已有就沿用、不重付。

        慢调用（模型）只在这里；请求阶段只起 job。
        """
        from ..director.firstframe import firstframe_path, write_firstframe_prompt

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        path = firstframe_path(directory, number)
        if path.is_file():
            return {"number": number, "skipped": True}
        _plan, segment = self._director_plan_segment(directory, number)
        node = f"{DIRECTOR_STEP_FIRSTFRAME}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if self.fake_pipeline:
            from . import fake_pipeline

            text = fake_pipeline.director_firstframe_prompt(segment)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, text.rstrip() + "\n")
        else:
            from ..image_config import load_frame_image_model

            written_text = write_firstframe_prompt(
                segment, llm=build_chat_model(),
                shot_table=str(session.stage_state.get("shot_table") or ""),
                brief=session.brief, session_dir=directory,
                model=load_frame_image_model(), state=session.stage_state)
            if not written_text:
                raise RuntimeError(
                    f"第 {number} 段段首帧词没有产出（调用失败或回复里没有正文）")
            text = written_text
        if cancel_event.is_set():
            raise JobCancelled(node)
        self.store.register_artifact(
            session_id, director_first_frame_prompt_name(number), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number, "skipped": False}

    async def _run_director_firstframe_redo(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> None:
        """段首帧词按段重出的后台执行（#386）：自己的执行入口，不走 ``_resume_step``。

        失败照常落成 job.failed（会话 failed）；下一次 advance 会回到阶段 2，闸门看到
        最近一次决议是 revise，会重新挂一条审批待办并写明「重出没有完成」——用户不会
        停在一张已决议、没有出路的卡上。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_director_firstframe_redo,
                session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("段首帧词重出失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            await asyncio.to_thread(
                self._finish_director_firstframe_redo,
                session_id, job_id, result)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_director_firstframe_redo(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """按本段累积意见重出段首帧词，落盘并重新登记（#386）。

        真实路径走 #381 的 ``redo_firstframe_prompt``（读按段意见、推进轮次、写重出
        留痕）；桩路径不建模型，固定正文后附上本段意见清单——工作台用例要能观察到
        「改的是这一段」，轮次台账的语义仍由 #381 的单测钉住。
        """
        from ..director.firstframe import (
            firstframe_path,
            firstframe_revisions_for,
            redo_firstframe_prompt,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        _plan, segment = self._director_plan_segment(directory, number)
        path = firstframe_path(directory, number)
        if not path.is_file():
            raise RuntimeError(
                f"第 {number} 段的段首帧词文件不见了：没有可修订的底稿")
        node = f"{DIRECTOR_STEP_FIRSTFRAME}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_STAGE2)
        self._write_active_job(session_id, job_id, node)
        if self.fake_pipeline:
            from . import fake_pipeline

            text = fake_pipeline.director_firstframe_prompt(segment)
            revisions = [
                str(entry.get("text") or "").strip()
                for entry in firstframe_revisions_for(directory, number)]
            revisions = [entry for entry in revisions if entry]
            if revisions:
                text = text.rstrip() + "\n\n本段修订：" + "；".join(revisions)
            atomic_write_text(path, text.rstrip() + "\n")
        else:
            from ..image_config import load_frame_image_model

            written = redo_firstframe_prompt(
                segment, llm=build_chat_model(),
                shot_table=str(session.stage_state.get("shot_table") or ""),
                brief=session.brief, session_dir=directory,
                model=load_frame_image_model(), state=session.stage_state)
            if not written:
                raise RuntimeError(
                    f"第 {number} 段段首帧词重出没有产出"
                    "（调用失败或回复里没有正文）")
        if cancel_event.is_set():
            raise JobCancelled(node)
        self.store.register_artifact(
            session_id, director_first_frame_prompt_name(number), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_STAGE2)
        return {"number": number}

    async def _run_director_tailframe_redo(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> None:
        """段尾帧词按段重出的后台执行（#431）：自己的执行入口，不走 ``_resume_step``。

        与首帧重出（#386）同形：失败照常落成 job.failed（会话 failed）；成功由
        ``_finish_director_tailframe_redo`` 直接重挂审批卡。失败后下一次 advance
        经阶段 2 收尾门看「最近一次是 revise」再挂审批卡并写明「重出没有完成」
        ——用户不会停在一张已决议、没有出路的卡上。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_director_tailframe_redo,
                session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("段尾帧词重出失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            await asyncio.to_thread(
                self._finish_director_tailframe_redo,
                session_id, job_id, result)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_director_tailframe_redo(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """按本段累积意见重出段尾帧词，落盘并重新登记（#431）。

        真实路径走 ``tailframe.redo_tailframe_prompt``（读本段意见、推进轮次、带
        底稿重出、写留痕）；桩路径不建模型，固定正文后附上本段意见清单——工作台
        用例要能观察到「改的是这一段」，轮次台账的语义仍由本票单测钉住。

        起点描述与尾帧生产步（``_execute_director_tailframe``）同口径：主流 fl2v
        取已批帧词文本（切镜段取本段首帧词、引导段取上一段已批尾帧词），不读图；
        旧链则取本段起点画面路径由 ``redo_tailframe_prompt`` 内部读图。段词现读
        （``_read_segment_prompt`` 同口）——底稿三件套（底稿文本、段词、起点描述）
        只系在本段，重出不碰他段一字节。
        """
        from ..director.tailframe import (
            redo_tailframe_prompt,
            tailframe_path,
            tailframe_revisions_for,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        plan, segment = self._director_plan_segment(directory, number)
        path = tailframe_path(directory, number)
        if not path.is_file():
            raise RuntimeError(
                f"第 {number} 段的尾帧词文件不见了：没有可修订的底稿")
        node = f"{DIRECTOR_STEP_TAILFRAME}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if self.fake_pipeline:
            from . import fake_pipeline

            text = fake_pipeline.director_tailframe_prompt(segment, None)
            revisions = [
                str(entry.get("text") or "").strip()
                for entry in tailframe_revisions_for(directory, number)]
            revisions = [entry for entry in revisions if entry]
            if revisions:
                text = text.rstrip() + "\n\n本段修订：" + "；".join(revisions)
            atomic_write_text(path, text.rstrip() + "\n")
        else:
            from ..director.tailframe import _read_segment_prompt

            start_image = None
            start_description = ""
            if is_mainstream_fl2va(director_mode_capability(plan.mode)):
                # 主流口：起点文本取已批帧词文本（读图第三关 #430 同口），
                # 不读图——与 ``_execute_director_tailframe`` 的主流支同一取法；
                # 路线准入走 ``is_mainstream_fl2va`` 谓词（#466）。
                from ..director.firstframe import firstframe_path as _ff_path
                from ..director.tailframe import tailframe_path as _tf_path

                text_path = (
                    _ff_path(directory, number)
                    if segment.type == "camera_cut"
                    else _tf_path(directory, number - 1))
                if text_path.is_file():
                    start_description = text_path.read_text(
                        encoding="utf-8").strip()
            else:
                start_image = self._director_start_image(
                    directory, plan, segment)
            written = redo_tailframe_prompt(
                segment, mode=str(plan.mode), llm=build_chat_model(),
                session_dir=directory, start_image=start_image,
                start_frame_description=start_description,
                segment_prompt=_read_segment_prompt(directory, segment),
                identity_baseline=session.stage_state.get("character_design"))
            if not written:
                raise RuntimeError(
                    f"第 {number} 段尾帧词重出没有产出"
                    "（调用失败或结构校验没过）")
        if cancel_event.is_set():
            raise JobCancelled(node)
        self.store.register_artifact(
            session_id, director_tailframe_prompt_name(number), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number}

    async def _run_image_swap(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
        affected: tuple[int, ...], slot: str = "segment_tail",
    ) -> None:
        """换图三档两档的后台执行（#431 fl2v／#429 i2v）：自己的执行入口（镜像 ``_run_asset_replace``）。

        新图已在受理锁内落盘，词文件此刻还**在盘上**——本作业第一步就按受理时算
        好的作废集删词（``cascade.fl2v_image_swap_rerun``／``i2v_image_swap_rerun``
        的词文件面，先校验后删），随后强制重打导演包、只重写废段简报。失败照常
        落 ``job.failed``：已落盘的新图与已删的词不回滚，下一次推进的阶段 2 只
        补缺会把缺段词写回来，用户重提即可恢复。``slot`` 只决定收尾文案点名哪一
        档（见 ``_finish_image_swap``），作废半径与执行顺序五档共用同一条线；
        半径纯函数按 ``plan.mode`` 在执行体内分流（fl2v 三档／i2v 两档同口），
        不在这里按槽位字符串分叉成两份执行。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_image_swap,
                session_id, job_id, cancel_event, number, affected, slot)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("换图替换失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc),
                str(exc))
        else:
            next_job = await asyncio.to_thread(
                self._finish_image_swap,
                session_id, job_id, result)
            if next_job is not None:
                await self._launch(session_id, next_job)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_image_swap(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
        affected: tuple[int, ...], slot: str = "segment_tail",
    ) -> dict[str, Any]:
        """一次换图替换的线程体（#431 fl2v 三档／#429 i2v 两档）：顺序照受理时落下的事实，不重新反查。

        ① 按帧槽半径删词文件（``cascade.fl2v_image_swap_rerun``／
        ``i2v_image_swap_rerun`` 按 ``plan.mode`` 分流，只取词文件 + 作废行落账面；
        段缓存删除面不在这里——换图不改各段视频本身，缓存是插件侧证据，删它
        只会逼重跑剥帧；见两函数 ``cache_directory=None`` 口径）；② 强制重打
        导演包（删旧 zip 再走 ``_execute_pack``，绕开「zip 已在不重建」的续跑
        纪律——与改词强制重打同一条例外）；③ 只重写废段简报（``force_segments``，
        词换了必须换新简报）。

        段行状态推回 pending 与滤待办在收尾（``_finish_image_swap``），与替换收尾
        同一形态——这里只删词，不动行。次序为什么是「删词→打包」而不是镜像
        ``_execute_asset_replace`` 的「补写→打包」：换图删掉的是帧词，段运动词要吃
        新帧词当起点（步进机在帧批后才补写；i2v 阶段 2 前置批同口）；在执行体里
        先补写等于拿未批的新帧词写段词、把（双）批门绕过去。旧段词是按旧图写的、
        留着会进包，所以执行体必须先删、打包前段词以「缺席」示人——打包器对
        缺词硬失败（``_read_segment_prompts`` 点名段号），这一步因此必然红、旧包
        不会被新图冒充。缺段词由收尾起段 job 后步进机按盘逐段重产补齐，重打在
        帧词全批后由正常推进触发（见收尾 docstring）。

        打包点名失败只记 ``pack_error`` 不抛：删词已成事实、收尾还要挂新鲜审批
        卡并推废段回 pending——在这一步抛错会把收尾整段短路，会话停在「词删了、
        段行还 passed」的中间态，比缺词失败本身更难恢复。

        模式分流只认 ``plan.mode`` 一份（fl2v 走 ``fl2v_image_swap_rerun``、
        i2v 走 ``i2v_image_swap_rerun``），不认 ``slot`` 字符串——同一模式下
        五档共用一条执行线，槽位字符串只进文案与账行理由；按槽位分叉就是把
        「同一纪律」写成五份副本（本仓「同一语义只许一处口径」）。
        """
        from ..director import cascade as _cascade
        from ..director.pack import zip_path_for
        from ..director.planning import plan_path, read_plan_json

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        self._emit_progress(
            session_id, job_id, ASSET_REPLACE_NODE, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, ASSET_REPLACE_NODE)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"导演台段表读不回来，换图替换无法推进：{exc}") from exc
        segment_types = {
            int(seg.index): str(seg.type) for seg in plan.segments}
        # ① 删词：先校验后删、最后写作废行——校验跑完之前一个文件都不删。
        # 半径纯函数按 plan.mode 分流（fl2v 三档／i2v 两档同口），不按 slot 分叉。
        if director_mode_capability(plan.mode).frame_variant == FRAME_VARIANT_I2VA:
            result_cascade = _cascade.i2v_image_swap_rerun(
                directory, segments=affected, segment_types=segment_types,
                mode=str(plan.mode), cache_directory=None,
                reason=f"换图（槽位 {slot}，段 {number}）：帧槽半径作废（#429）")
        else:
            result_cascade = _cascade.fl2v_image_swap_rerun(
                directory, segments=affected, segment_types=segment_types,
                mode=str(plan.mode), cache_directory=None,
                reason=f"换图（槽位 {slot}，段 {number}）：帧槽半径作废（#431）")
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)
        # ② 强制重打：删旧 zip 后走打包执行体。打包会因缺段词点名失败——那是
        # 预期的中间态（旧词已删、新词待步进机重产＋重审），失败文案本身就是
        # 「缺哪一段词」的指路；收尾不会因为这一步失败而短路（见 docstring）。
        zip_file = zip_path_for(directory)
        if zip_file.is_file():
            zip_file.unlink()
        pack_error: str | None = None
        pack_result: dict[str, Any] = {}
        try:
            pack_result = self._execute_pack(session_id, job_id, cancel_event)
        except DirectorPackFailed as exc:
            pack_error = str(exc)
        if cancel_event.is_set():
            raise JobCancelled(ASSET_REPLACE_NODE)
        # ③ 简报只重写废段（打包成功时；打包点名缺词失败时简报留旧版，会随
        # 步进机补齐＋重打一起刷新——在这里强写会把「还没重打的词」端给用户）。
        if pack_error is None:
            try:
                self._write_director_briefings(
                    session_id, job_id, plan, session, directory,
                    verdict=pack_result.get("_cache_verdict"),
                    only_segments=frozenset(affected),
                    force_segments=frozenset(affected))
            except (OSError, ValueError) as exc:
                logger.warning("换图后重写简报失败：%s", exc)

        self._emit_progress(
            session_id, job_id, ASSET_REPLACE_NODE, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {
            "number": number,
            "referencing": list(affected),
            "slot": slot,
            "deleted": [str(p) for p in result_cascade.derived_deleted],
            "invalidated": list(result_cascade.invalidated),
            "pack": pack_result,
            "pack_error": pack_error,
        }

    async def _run_mainstream_continue(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, gate: str, decision: str,
        shots: list[int], revisions: list[dict[str, Any]],
        frame_redo: str = "",
        shot_frame_redos: list[int] | None = None,
    ) -> None:
        """新主干检查点续段的后台执行（#407）：自己的入口，不走 ``_resume_step``。

        门名与被点名镜号由锁内 ``_decide`` 给出（续段要做的事是裁定的事实，
        不是盘上步进能反推的）。失败照常落 ``job.failed``——续段不半落盘：
        写词在线程里整批算完才由收尾一次落盘，失败时原词与原报告都在。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_mainstream_continue,
                session_id, job_id, cancel_event, gate, decision, shots,
                revisions, frame_redo, shot_frame_redos)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("新主干续段失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc))
        else:
            # 收尾可能接出新任务（导演台 t2v 终审通过后接打包，#426）：新任务
            # 摘要已与旧任务 ``succeeded`` 同一次落盘，这里只负责把它起起来，
            # 与 ``_run_decision`` 接阶段 2 后续任务的同形（漏起会让会话停在
            # running 死端，快照里有任务、进程里没有线程）。
            next_job = await asyncio.to_thread(
                self._finish_mainstream_continue, session_id, job_id, result)
            if next_job is not None:
                await self._launch(session_id, next_job)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _apply_single_frame_rerun(
        self, directory: Any, state: dict[str, Any], *,
        frame_name: str, fresh_bundle: Any,
        feedback_text: str, base_used: bool,
        round_index_override: int | None = None,
        active_revisions_override: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """单帧定向重出合并口（#422）：合并、断言另一帧逐字节未动、落台账。

        合并走纯函数 ``merge_single_frame_rerun``（引用不换保证另一侧连改的机会都没有）；
        这里再加一道显式断言落盘前验：合并结果的另一侧 ``to_dict()`` 与合并前 current 的
        该侧序列化逐字节相等，不等整轮抛错拒绝落盘（#422）——结构保证是第一道，显式断言
        是第二道，两道都在才不靠「觉得结构对」。失败文案点名单帧档位，与镜级返工区分。
        """
        from ..generation import FL2VAPromptBundle, merge_single_frame_rerun
        from ..user_revisions import LAYER_FRAME, log_frame_round

        other = "last" if frame_name == "first" else "first"
        label = "首帧" if frame_name == "first" else "尾帧"
        raw_current = state.get("fl2va_prompt_bundle")
        if not isinstance(raw_current, dict):
            raise RuntimeError(
                f"单帧定向重出（{label}）没有可合并的当前帧包："
                "state 里缺 fl2va_prompt_bundle，拒绝落盘")
        current = FL2VAPromptBundle.from_dict(raw_current)
        fresh = (fresh_bundle if isinstance(fresh_bundle, FL2VAPromptBundle)
                 else FL2VAPromptBundle.from_dict(fresh_bundle))
        before_other = current.to_dict()[other]
        merged = merge_single_frame_rerun(current, frame_name, fresh)
        after_other = merged.to_dict()[other]
        # json 序列化比对（#422）：dict 相等已够严，但序列化把「键序与类型漂移」也钉住，
        # 免得 to_dict 哪天多塞一格另一侧悄悄变了而 dict 比较还放行。
        if json.dumps(before_other, ensure_ascii=False, sort_keys=True) != \
                json.dumps(after_other, ensure_ascii=False, sort_keys=True):
            raise RuntimeError(
                f"单帧定向重出（{label}）另一帧被改动，拒绝落盘："
                f"点名帧 {frame_name} 之外的 {other} 侧与合并前不一致。")
        merged_dict = merged.to_dict()
        state["fl2va_prompt_bundle"] = merged_dict
        # 台账轮次（#422）：旧链条目自带 round 时由调用方传入（与 entries 逐条记账同一
        # 轮次号，合并口只记一行不双写）；主流续段意见不进累积清单，没有现成轮次时用
        # next_round 现推一个只增的轮次号——从清单最大值自愈，与 record_user_revision
        # 同源，不另造计数。
        from ..user_revisions import active_revisions, next_round

        round_index = (round_index_override if round_index_override is not None
                       else next_round(state))
        # 台账活动的修订清单默认取 state 里的整片清单；主流单帧重出（#454）不走
        # 整片清单（#407 排除口径，避免污染后续无关唤醒），由调用方把本轮意见
        # 作为 override 传进来只记台账——否则真实验收里该轮 active_revisions 恒为 []。
        recorded_active = (
            active_revisions_override
            if active_revisions_override is not None
            else active_revisions(state))
        log_frame_round(
            directory, round_index=round_index, layer=LAYER_FRAME,
            feedback_this_round=feedback_text,
            active_revisions=recorded_active,
            bundle=merged_dict, base_used=base_used)
        return state

    def _apply_shot_first_frame_rerun(
        self, state: dict[str, Any], *, target: int, fresh_bundle: dict[str, Any],
    ) -> dict[str, Any]:
        """逐镜首帧重出合并口（base I2VA）：只替换目标镜，其余镜逐字节不变。

        显式断言其余镜 JSON 序列化前后一致：合并结构本身只碰目标条目，但万一哪天
        有人把「重建整表」塞进来，静默改到别的镜就会被这里当场拦下（与 #422 单帧
        合并口同形的双侧断言）。
        """
        current = state.get("shot_first_frame_bundles")
        if not isinstance(current, list) or not current:
            raise RuntimeError(
                f"第 {int(target)} 镜首帧重出没有可合并的逐镜首帧词："
                "state 里缺 shot_first_frame_bundles，拒绝落盘")
        wanted = int(target)
        merged: list[dict[str, Any]] = []
        found = False
        for entry in current:
            if not isinstance(entry, dict):
                raise RuntimeError(
                    f"逐镜首帧词条目坏了（第 {int(target)} 镜重出合并前）：{entry!r}")
            number = int(entry.get("number") or 0)
            if number == wanted:
                merged.append({"number": wanted, "bundle": fresh_bundle})
                found = True
            else:
                merged.append(entry)
        if not found:
            raise RuntimeError(
                f"第 {wanted} 镜首帧重出失败：state 的 shot_first_frame_bundles 里"
                f"没有该镜条目（现有镜号：{[int(e.get('number') or 0) for e in current if isinstance(e, dict)]}）。")
        before_other = [
            json.dumps(e, ensure_ascii=False, sort_keys=True)
            for e in current if int(e.get("number") or 0) != wanted]
        after_other = [
            json.dumps(e, ensure_ascii=False, sort_keys=True)
            for e in merged if int(e.get("number") or 0) != wanted]
        if before_other != after_other:
            raise RuntimeError(
                f"第 {wanted} 镜首帧重出：目标镜之外的条目被改动，拒绝落盘。")
        state["shot_first_frame_bundles"] = sorted(
            merged, key=lambda e: int(e.get("number") or 0))
        return state

    def _execute_mainstream_continue(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, gate: str, decision: str,
        shots: list[int], revisions: list[dict[str, Any]],
        frame_redo: str = "",
        shot_frame_redos: list[int] | None = None,
    ) -> dict[str, Any]:
        """续段线程体（#407）：按 gate 与 decision 分流到各自的执行面。

        - 镜头审 approve：从 逐镜词条目表 为空的断点续跑写词段
          （``resume_from_node=per_shot_prompts``），跑完 POST/SEQUENCE；
        - 镜头审普通 revise（``gate=pre``，#450）：只重写被点名镜的镜头表
          条目（未点名则整表逐镜重写），其余镜字节原样，重算 PRE 门后仍挂回
          镜头表审——逐镜写词与终审卡不得提前发生，等 approve 后才写词；
        - 镜头审「第 N 镜首帧重出」（#422）与 FL2VA 单帧重出各有专用执行面，
          不属于普通 revise；
        - 词终审 revise（单帧重出之外）：只重写被点名镜的逐镜词（意见文本
          互指），其余镜原样不动，再重跑 POST/SEQUENCE；
        - 词终审 approve：无模型调用；base 直接收尾 ``completed``，导演台 t2v
          （#426）转图外阶段 2（规划＋逐段写词）——终审在导演台只是阶段 1 的
          检查点，不是交付终点（导演包尚未生成，落 completed 等于拿没有包的
          会话冒充交付完成）。
        """
        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        brief = self._stage1_brief(session)
        state = dict(session.stage_state)
        node = MAINSTREAM_CONTINUE_NODE
        self._emit_progress(session_id, job_id, node, "started",
                            stage=step_machine.STEP_STAGE1)
        self._write_active_job(session_id, job_id, node)
        if cancel_event.is_set():
            raise JobCancelled(node)

        if gate == "post" and decision == step_machine.DECISION_APPROVE:
            # 终审通过且无阻断（``_decide`` 已复核）：不调模型。base 的逐镜词
            # 已是最终产物，直接落 completed；导演台 t2v 的逐镜词只是阶段 1
            # 产物，后面还有图外规划＋逐段写词＋打包三段（#426）——这里转
            # ``_execute_director_stage2``（与总分派 ``_execute_stage2`` 的导演台
            # 分叉同一条路），不新开平行执行体。
            # #435 r2v 也进统一链：它有素材台账，阶段 1 过了先走素材循环，走完
            # 再由续跑分派转导演台阶段 2（旧链靠 stage1_review 转 _BRANCH_ASSET_LOOP，
            # 该卡已不存在，若此处直接规划会跳过素材写词/交图）。
            if (route_uses_asset_ledger(session.brief)
                    and _asset_step_of(session.asset_ledger)[0] != ASSET_STEP_DONE):
                return {"state": state, "asset_loop_pending": True}
            if session.brief.is_director:
                result = self._execute_director_stage2(
                    session_id, job_id, cancel_event, session)
                # ``brief``/``variant_downgraded`` 同捎：双门收尾
                # （``_finish_director_stage2_gate``）与 ``_finish_stage2`` 同形
                # 取这三键，漏带 ``brief`` 会在收尾 mutate 时 KeyError 死端（#428）。
                return {
                    "state": result["state"],
                    "complete": False,
                    "director": True,
                    "segments": result["segments"],
                    "brief": result["brief"],
                    "variant_downgraded": result["variant_downgraded"],
                }
            self._emit_progress(session_id, job_id, node, "done",
                                stage=step_machine.STEP_STAGE1)
            return {"state": state, "complete": True}

        feedback_by_shot: dict[int, str] = {}
        for revision in revisions or []:
            text = str(revision.get("text") or "")
            import re as _re_ms

            for hit in _re_ms.finditer(r"第\s*(\d+)\s*镜", text):
                feedback_by_shot.setdefault(int(hit.group(1)), text)
        feedback_text_all = "；".join(
            str(revision.get("text") or "").strip()
            for revision in (revisions or [])
            if str(revision.get("text") or "").strip())
        # 镜头表审普通 revise（#450）：只改 shot-table.md 并重算 PRE 门，仍挂回
        # 镜头表审——不得落进下面逐镜写词支路（那是终审 revise 的语义，会把
        # 逐镜词提前写出并直接挂终审卡）。首帧重出/单帧重出各有专用执行面，
        # 不属于普通 revise；按旗标分流，不重判文本（判据在 _decide 一处）。
        shot_table_revise = bool(
            gate == "pre" and decision == step_machine.DECISION_REVISE
            and not shot_frame_redos and not frame_redo)
        table_targets: list[int] = []
        if shot_table_revise:
            from ..segment_prompts import shot_blocks

            table_targets = list(shots) or [
                number for number, _start, _text in shot_blocks(
                    str(state.get("shot_table") or ""))]
            if not table_targets:
                raise RuntimeError(
                    "镜头表审修订找不到可改的镜头：镜头表为空或没有 [Shot N] 标记。")

        if self.fake_pipeline:
            from .fake_pipeline import (
                mainstream_rewrite_shot_first_frames,
                mainstream_rewrite_shot_table,
                mainstream_rewrite_shots,
                stage1_state as _fake_stage1_state,
            )

            if gate == "pre" and decision == step_machine.DECISION_APPROVE:
                state = self._execute_stage1_fake_continue(session, shots)
            elif shot_table_revise:
                # 桩镜头表审修订（#450）：只动被点名镜并复算 PRE 一门；
                # 不碰 per_shot_prompts，收尾按缺少逐镜词的事实挂回镜头表审。
                state["shot_table"] = mainstream_rewrite_shot_table(
                    str(state.get("shot_table") or ""), table_targets,
                    feedback_by_shot, "" if shots else feedback_text_all)
                _record_fresh_pre_report(state, str(state["shot_table"]))
            elif shot_frame_redos:
                # 桩逐镜首帧重出：只改目标镜首帧词，其余镜原对象不动，不写 root
                # 帧包；产物重写走尾部同一出口（shots/firstframe-NN.md 只换目标）。
                target = int(shot_frame_redos[0])
                before = list(state.get("shot_first_frame_bundles") or [])
                rewritten = mainstream_rewrite_shot_first_frames(
                    before, target, feedback_by_shot.get(target, ""))
                fresh_bundle = next(
                    (e.get("bundle") for e in rewritten
                     if isinstance(e, dict) and int(e.get("number") or 0) == target),
                    None)
                if not isinstance(fresh_bundle, dict):
                    raise RuntimeError(
                        f"第 {target} 镜首帧重出桩路径没有生成新首帧包，拒绝落盘")
                state = self._apply_shot_first_frame_rerun(
                    state, target=target, fresh_bundle=fresh_bundle)
            elif frame_redo:
                # 桩单帧重出（#422）：桩只换「谁写」——按下一稿轮次重新生成一份整包再经
                # 同一纯函数合并写回，与真实路径共用合并与断言，不另写桩版合并。轮次取
                # 「用户修订条数 + 1」与 stage1_state 同源口（桩正文带第 N 稿标记），
                # 直接用同一份 previous 调 stage1_state 时修订条数没变、会产出同稿整包
                # ——那样合并后尾帧不变、断言「已换」必红，故在此往 previous 里补一条
                # 本轮意见使轮次推进；不改 fake_pipeline 的轮次口径，只在使用处补齐。
                _fake_prev = dict(session.stage_state)
                _fake_prev["user_revisions"] = [
                    *(_fake_prev.get("user_revisions") or []),
                    {"text": "；".join(
                        str(r.get("text") or "").strip()
                        for r in (revisions or [])
                        if str(r.get("text") or "").strip()),
                     "layer": "frame", "round": 0},
                ]
                fresh_state = _fake_stage1_state(
                    self._stage1_brief(session), _fake_prev)
                fresh_bundle = fresh_state.get("fl2va_prompt_bundle")
                if not isinstance(fresh_bundle, dict):
                    raise RuntimeError(
                        f"单帧定向重出（{frame_redo}）桩路径没有生成新帧包，拒绝落盘")
                feedback_text = "；".join(
                    str(r.get("text") or "").strip()
                    for r in (revisions or []) if str(r.get("text") or "").strip())
                state = self._apply_single_frame_rerun(
                    directory, state, frame_name=frame_redo,
                    fresh_bundle=fresh_bundle,
                    feedback_text=feedback_text, base_used=False)
            else:
                targets = shots or sorted({
                    int(r["number"]) for r in (state.get("per_shot_prompts") or [])
                    if isinstance(r, dict)})
                state["per_shot_prompts"] = mainstream_rewrite_shots(
                    state.get("per_shot_prompts") or [], targets,
                    feedback_by_shot)
                # 返工复算同样先补存量逐镜词锁句（#455）：未被点名镜若因旧节头
                # 漏注入，不补齐会在这里被 POST 误拦成 identity_break。
                self._repair_per_shot_prompt_locks(state)
                from ..film_lock import FilmLockCard
                from ..qc_gates import (
                    entry_shape_inputs, evaluate_post, evaluate_sequence)

                card = FilmLockCard.from_state(state)
                reports = dict(state.get("qc_reports") or {})
                table_text = str(state.get("shot_table") or "")
                prompts = list(state.get("per_shot_prompts") or [])
                # 续段复算走同一派生口（#420）：返工改词后条目形态可能变，
                # 形状现推而不是沿用首轮入参——沿用一份旧入参就是第二份口径。
                # 文生事实（#427/#466）：续段复算与首轮同一派生口、同一 brief
                # 事实，直接读 ``route_query`` 唯一共享闸实现；不沿用首轮入参也不
                # 另拼 mode 口径（#420 同纪律）。
                _director_t2v = legacy_director_t2v_gate(session.brief)
                shape, duration_s = entry_shape_inputs(
                    prompts, table_text,
                    total_duration_s=float(session.brief.duration),
                    director_t2v=_director_t2v)
                reports["post"] = evaluate_post(
                    table_text, prompts,
                    lock_clauses=tuple(card.appearance),
                    entry_shape=shape, segment_duration_s=duration_s,
                    frame_variant=shot_prompt_frame_variant(
                        session.brief)).to_dict()
                reports["sequence"] = evaluate_sequence(
                    table_text, prompts).to_dict()
                # 单段重跑失效半径（#420）：POST 复算后把本段之后段的结论
                # 回退到待写词（revise）——词文本不删（见 helper 注）、终审卡
                # 按复算报告重新挂起。半径只认最小被改段号：多点名时以最上游
                # 为准（下游的下游也已失效，取最小覆盖全样）。
                if targets:
                    reports = _invalidate_downstream_shots(
                        reports, from_shot=min(int(t) for t in targets))
                state["qc_reports"] = reports
            self._write_stage1_artifacts(session_id, job_id, state)
            self._emit_progress(session_id, job_id, node, "done",
                                stage=step_machine.STEP_STAGE1)
            return {"state": state, "complete": False}

        from ..graph.nodes import rewrite_one_shot_prompt
        from ..model_factory import build_chat_model

        # 真实路径：装配与 ``run_stage1`` 同源（同一份 agent 表），只多一件事——
        # 按裁定只调被点名镜的那一次请求。
        from ..agents import build_role_agents
        from ..graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN

        model = build_chat_model()
        agents = build_role_agents(
            model, brief.refs, brief.mode, brief.duration, brief.variant)
        from ..film_lock import FilmLockCard
        from ..qc_gates import (
            entry_shape_inputs, evaluate_post, evaluate_sequence)

        # 图节点要 TypedDict 形态（state["brief"] 直读）：这一份快照只是喂节点
        # 函数的入参、从不写盘，cast 成本地签名要的形态即可（返回的 state
        # 更新仍按 dict 收集，见本函数尾）。
        from typing import cast as _cast

        from ..graph.state import PipelineState as _PipelineState

        graph_state = _cast(_PipelineState, dict(state))
        graph_state["brief"] = brief
        chain = list(_MAIN_STREAM_STAGE1_CHAIN)
        if gate == "pre" and decision == step_machine.DECISION_APPROVE:
            # 镜头审通过：从写词节点续跑到链尾（POST/SEQUENCE 在图上）。
            from ..graph.pipeline import build_pipeline_graph

            start = chain.index("per_shot_prompts")
            graph, _agents = build_pipeline_graph(
                model, brief, self.config, stage=1,
                chain=chain[start:])
            for chunk in graph.stream(graph_state, stream_mode="updates"):
                for node_name, update in chunk.items():
                    if update:
                        graph_state.update(update)
                        if cancel_event.is_set():
                            raise JobCancelled(node_name)
                    if node_name == "qc_sequence":
                        break
            state = dict(graph_state)
        elif shot_table_revise:
            # 镜头表审普通 revise（#450）：逐镜改写 shot-table 被点名镜，其余镜
            # 字节不变；复算 PRE 一门后 complete=False → 收尾按 per_shot_prompts
            # 仍空挂回镜头表审。不碰 per_shot_prompts、也不发逐镜写词请求——
            # 逐镜写词仍等 approve 后的 ``per_shot_prompts`` 续跑支路。
            from ..graph.nodes import (
                rewrite_one_shot_table_row,
                splice_shot_table_row,
            )
            table_text = str(state.get("shot_table") or "")
            for _number in table_targets:
                if cancel_event.is_set():
                    raise JobCancelled(node)
                _feedback = feedback_by_shot.get(int(_number), "")
                if not _feedback and not shots:
                    _feedback = feedback_text_all
                _fresh_row = rewrite_one_shot_table_row(
                    agents, graph_state, brief, shot_number=int(_number),
                    table=table_text, feedback=_feedback)
                table_text = splice_shot_table_row(
                    table_text, int(_number), _fresh_row)
            state["shot_table"] = table_text
            _record_fresh_pre_report(state, table_text)
        elif shot_frame_redos:
            # 逐镜首帧重出（base I2VA）：只调目标镜这一条首帧请求，其他镜的
            # bundle 对象原样合并回去（合并口另断言逐字节未变）。不重写逐镜词、
            # 不重算 QC——首帧词换了，逐镜词还没重写，复查在镜头审批准后统一跑。
            from ..graph.nodes import _generate_shot_first_frame_bundle
            from ..image_config import load_frame_image_model
            from ..segment_prompts import shot_blocks
            from ..ui.wizard import _build_role_agents_on_demand

            redo_target = int(shot_frame_redos[0])
            redo_blocks = shot_blocks(str(state.get("shot_table") or ""))
            redo_index = next(
                (i for i, (n, _s, _r) in enumerate(redo_blocks)
                 if int(n) == redo_target), None)
            if redo_index is None:
                raise RuntimeError(
                    f"第 {redo_target} 镜首帧重出失败：镜头表里找不到该镜"
                    f"（现有镜号：{[int(n) for n, _s, _r in redo_blocks]}）。")
            frame_model, frame_agents = _build_role_agents_on_demand(brief)
            redo_row = redo_blocks[redo_index][2]
            redo_prev_row = (redo_blocks[redo_index - 1][2]
                             if redo_index > 0 else "")
            redo_next_row = (redo_blocks[redo_index + 1][2]
                             if redo_index + 1 < len(redo_blocks) else "")
            if cancel_event.is_set():
                raise JobCancelled(node)
            self._emit_progress(
                session_id, job_id, step_machine.FRAME_PROMPT_NODE, "started")
            try:
                redo_fresh_bundle = _generate_shot_first_frame_bundle(
                    frame_agents["frame_prompt_engineer"], state=graph_state,
                    brief=brief, frame_model=load_frame_image_model(),
                    shot_number=redo_target, row=redo_row,
                    prev_row=redo_prev_row, next_row=redo_next_row,
                    card=FilmLockCard.from_state(state),
                    feedback=feedback_by_shot.get(redo_target, ""))
            except Exception as exc:  # noqa: BLE001 - 失败要落成 job 状态并点名镜号
                raise RuntimeError(
                    f"第 {redo_target} 镜首帧重出失败：{exc}") from exc
            self._emit_progress(
                session_id, job_id, step_machine.FRAME_PROMPT_NODE, "done")
            if cancel_event.is_set():
                raise JobCancelled(step_machine.FRAME_PROMPT_NODE)
            state = self._apply_shot_first_frame_rerun(
                state, target=redo_target, fresh_bundle=redo_fresh_bundle)
        elif frame_redo:
            # 单帧定向重出（#422）：只跑帧节点重出整包，再经合并口只取点名一帧——
            # 帧节点本身产整包（双帧职责在它的提示词里），「只换尾帧」是合并口的
            # 结构保证，不靠给节点塞半包指令。照抄 ``_rerun_frame_prompts`` 的装配
            # 形态（基线注入、节点键取同一份常量），不新写一份装配。
            # 不重写逐镜词、不复算 QC：单帧粒度是帧词不是镜词，下游失效半径不触发
            # ——与 #420 的分界在注释：帧词换一帧不改变镜头表与逐镜词所锚的段计划，
            # 改镜才走半径，换帧不级联。
            from ..graph.nodes import make_nodes as _make_frame_nodes
            from ..ui.wizard import _build_role_agents_on_demand
            from ..user_revisions import (
                FRAME_BASELINE_KEY,
                FRAME_REVOKED_KEY,
                LAYER_FRAME,
                active_revisions,
                record_user_revision,
                render_baseline_block,
            )

            frame_label = "首帧" if frame_redo == "first" else "尾帧"
            frame_model, frame_agents = _build_role_agents_on_demand(brief)
            frame_nodes = _make_frame_nodes(
                frame_agents, frame_model, brief, self.config)
            frame_state = dict(state)
            frame_state["brief"] = brief
            # 本轮修订进帧节点上下文（#454）：帧节点靠
            # ``render_revision_block(pending_revisions(state))`` 取用户修订块。
            # 真实 base FL2VA 现场「首帧重出：…」revise 后根帧词与上一轮逐字节
            # 相同，因为这里只注入了基线、没把本轮意见写进 frame_state。写进
            # 浅拷贝 frame_state 而不写回持久化 state：与 ``_decide`` 有意把主流
            # 检查点排除在整片 user_revisions 清单外（#407：定向意见不得污染
            # 后续无关唤醒/段写段）同一纪律——意见只喂本轮节点，随后由
            # ``_apply_single_frame_rerun`` 只记入定向台账。
            round_revisions: list[dict[str, Any]] = []
            for revision in (revisions or []):
                revision_text = str(revision.get("text") or "").strip()
                if not revision_text:
                    continue
                round_revisions.append(record_user_revision(
                    frame_state,
                    layer=str(revision.get("layer") or LAYER_FRAME),
                    text=revision_text))
            baseline = render_baseline_block(state.get("fl2va_prompt_bundle"))
            if baseline:
                frame_state[FRAME_BASELINE_KEY] = baseline
            else:
                frame_state.pop(FRAME_BASELINE_KEY, None)
            frame_state.pop(FRAME_REVOKED_KEY, None)
            self._emit_progress(
                session_id, job_id, step_machine.FRAME_PROMPT_NODE, "started")
            try:
                frame_update = frame_nodes[step_machine.FRAME_PROMPT_NODE](
                    frame_state)
            except Exception as exc:  # noqa: BLE001 - 失败要落成 job 状态并点名档位
                raise RuntimeError(
                    f"单帧定向重出（{frame_redo}，{frame_label}）"
                    f"帧节点重出失败：{exc}") from exc
            base_used = FRAME_BASELINE_KEY in frame_state
            if isinstance(frame_update, dict):
                frame_state.update(frame_update)
            frame_state.pop(FRAME_BASELINE_KEY, None)
            self._emit_progress(
                session_id, job_id, step_machine.FRAME_PROMPT_NODE, "done")
            if cancel_event.is_set():
                raise JobCancelled(step_machine.FRAME_PROMPT_NODE)
            fresh_bundle = frame_state.get("fl2va_prompt_bundle")
            if not isinstance(fresh_bundle, dict):
                raise RuntimeError(
                    f"单帧定向重出（{frame_redo}，{frame_label}）"
                    "帧节点没有产出新帧包，拒绝落盘")
            frame_feedback_text = "；".join(
                str(r.get("text") or "").strip()
                for r in (revisions or [])
                if str(r.get("text") or "").strip())
            state = self._apply_single_frame_rerun(
                directory, state, frame_name=frame_redo,
                fresh_bundle=fresh_bundle,
                feedback_text=frame_feedback_text, base_used=base_used,
                # 台账记本轮意见只走 override（#454），不把定向意见塞进整片
                # state["user_revisions"]——与 #407 排除口径不打架。
                active_revisions_override=[
                    *active_revisions(state), *round_revisions])
        else:
            # 定向返工：只重写被点名镜（或未点名时整表），其余条目原样保留。
            existing = {
                int(r["number"]): dict(r)
                for r in (state.get("per_shot_prompts") or [])
                if isinstance(r, dict) and r.get("number")}
            from ..segment_prompts import shot_blocks

            targets = shots or sorted(existing) or [
                n for n, _s, _t in shot_blocks(
                    str(state.get("shot_table") or ""))]
            for number in targets:
                if cancel_event.is_set():
                    raise JobCancelled(node)
                rewritten_prompt = rewrite_one_shot_prompt(
                    agents, graph_state, brief, shot_number=int(number),
                    feedback=feedback_by_shot.get(int(number), ""))
                if rewritten_prompt.get("prompt"):
                    existing[int(number)] = rewritten_prompt
            state["per_shot_prompts"] = [
                existing[n] for n in sorted(existing)]
            # 未被点名的存量镜同样重走锁定注入（#455），与 approve 复算口
            # 同一 helper；改后的词随后由 _write_stage1_artifacts 落盘。
            self._repair_per_shot_prompt_locks(state)
            card = FilmLockCard.from_state(state)
            reports = dict(state.get("qc_reports") or {})
            table_text = str(state.get("shot_table") or "")
            # 语义项同一口径（#407）：返工后照样走一次 qa 自评给人终审看分数，
            # 与图内 qc_post 节点的入参同一条路（图节点侧 ``_qc_semantic_scores``）。
            from ..graph.nodes import _qc_semantic_scores

            # 语义自评必须读返工后的逐镜词（#455）：graph_state 是进入循环前的
            # 快照，不刷新它，被点名镜改完自评仍按旧词报阻断，返工等于白跑。
            graph_state["per_shot_prompts"] = state["per_shot_prompts"]
            sem_scores, sem_blocking = _qc_semantic_scores(agents, graph_state)
            # 真实续段与图节点同一派生口（#420）：形状与时长现推，节点层不拼
            # 第二份 mode 口径。
            # 文生事实（#427/#466）：与图节点、桩续段同一派生口同一 brief 事实，
            # 直接读 ``route_query`` 唯一共享闸实现（本模块包装已删）。
            _director_t2v = legacy_director_t2v_gate(brief)
            shape, duration_s = entry_shape_inputs(
                list(state["per_shot_prompts"]), table_text,
                total_duration_s=float(brief.duration),
                director_t2v=_director_t2v)
            reports["post"] = evaluate_post(
                table_text, list(state["per_shot_prompts"]),
                lock_clauses=tuple(card.appearance),
                semantic_scores=sem_scores,
                semantic_blocking=sem_blocking,
                entry_shape=shape, segment_duration_s=duration_s,
                frame_variant=shot_prompt_frame_variant(brief)).to_dict()
            reports["sequence"] = evaluate_sequence(
                table_text, list(state["per_shot_prompts"])).to_dict()
            # 下游失效半径（#420，与桩路径同一 helper）:本段之后段结论回
            # 待写词状态（revise），已落盘词文本逐字保留。
            if targets:
                reports = _invalidate_downstream_shots(
                    reports, from_shot=min(int(t) for t in targets))
            state["qc_reports"] = reports
        # 续段意见只是本轮入参：不进持久化白名单，收尾前摘掉（与设定级修订同纪律）。
        state.pop("_progress", None)
        self._write_stage1_artifacts(session_id, job_id, state)
        self._emit_progress(session_id, job_id, node, "done",
                            stage=step_machine.STEP_STAGE1)
        return {"state": state, "complete": False}

    def _execute_stage1_fake_continue(
        self, session: Any, shots: list[int],
    ) -> dict[str, Any]:
        """桩续段（#407）：镜头审通过后续写词——与 ``_execute_stage1_fake`` 同形，
        只从写词节点往后发进度并由 ``stage1_state`` 产出（此时已过停点，不截断）。

        ``shot_table_override``（#450）：镜头表审普通 revise 改过的镜头表在批准
        写词时带过去，否则 ``stage1_state`` 会按原稿重出，用户刚改的镜头表被
        静默覆盖回去。
        """
        from .fake_pipeline import stage1_state

        previous = dict(session.stage_state)
        state = stage1_state(
            self._stage1_brief(session), previous,
            shot_table_override=str(previous.get("shot_table") or ""))
        return state

    def _finish_mainstream_continue(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """续段收尾（#407）：终审通过落 ``completed``；其余重挂对应检查点待办。

        与 ``_finish_succeeded`` 同形（恰好一条、与 stage_state 同一次 mutate）：
        续段失败不改任何状态（原词与原报告都在快照里），用户在原卡上再提意见。

        导演台 t2v 终审通过（#426）在线程体内已转图外阶段 2（规划＋写段）：
        结果带 ``director`` 时段行与 stage_state 同一次落盘，并接打包 job——
        与 ``_finish_stage2`` 的导演台收尾同一形态（新任务摘要与旧任务
        ``succeeded`` 同一次落盘，读者看不到「已成功却没人接」的中间态）；
        恰好一条的纪律同样成立（段行整表替换来自 ``_execute_director_stage2``
        的盘面现推）。``_run_mainstream_continue`` 的收尾通道要把这个新任务
        起起来（见该方法的 else 分支调用方），故本函数返回新任务而非 ``None``。

        新主干 i2v（#428）在接打包之前先过同一份双门收尾闸
        （``_director_firstframe_gate``，与 ``_finish_stage2`` 同一入口）：未批/
        无图的硬切段先挂审批或交图卡停在 awaiting_human，不直接接打包——
        直接接打包会让打包器因缺段词/段图当场失败、会话落 failed 死端，
        而不是停在「等人批词/交图」的合法等待态。两处收尾必须同一口径，
        不在 ``_finish_mainstream_continue`` 里另判一份双门。
        """
        state = dict(result.get("state") or {})
        complete = bool(result.get("complete"))
        session = load_session(self.store.session_directory(session_id))
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        if result.get("asset_loop_pending"):
            # #435 r2v 统一链终审通过后先接素材循环（与旧 stage1_review 批准同一去向）；
            # 新任务与 succeeded 同笔落盘，_run 据 _resume_step 进入 STEP_ASSET_LOOP。
            next_job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_ASSET_LOOP,
                status="running", started_at=_now())

            def _apply_asset_loop(detail: Any) -> dict[str, Any]:
                jobs = self._succeed_job(detail, job_id)
                jobs = _upsert_job(jobs, _job_dict(next_job))
                return {
                    "status": step_machine.STATUS_RUNNING,
                    "stage_state": state,
                    "jobs": jobs,
                }

            self.store.mutate(session_id, _apply_asset_loop, events=[
                EventDraft("job.succeeded",
                           {"next": step_machine.STATUS_RUNNING},
                           job_id=job_id),
                EventDraft("job.started", {"kind": JOB_KIND_ASSET_LOOP},
                           job_id=next_job.job_id),
            ])
            return next_job
        if complete:
            def _apply_complete(detail: Any) -> dict[str, Any]:
                return {
                    "status": step_machine.STATUS_COMPLETED,
                    "stage_state": state,
                    "jobs": self._succeed_job(detail, job_id),
                }

            self.store.mutate(session_id, _apply_complete, events=[
                EventDraft("job.succeeded",
                           {"next": step_machine.STATUS_COMPLETED},
                           job_id=job_id)])
            return None
        if result.get("director"):
            # 新主干导演台开场首帧闸（#428 i2v、#430 fl2v）：终审转图外阶段 2
            # 的线程体只做规划与写第 1 段词，不经 ``director_start_image`` 交图卡；
            # 开场图缺失时打包器会当场点名失败、落 failed 死端。判定复用同一份
            # ``opening_start_still_missing``（传会话模式本身，它内部问给图契约，
            # 不在这里抄模式字面量），缺图时先挂开场交图卡停 awaiting_human——
            # 交图决议走既有 ``_BRANCH_DIRECTOR_START_IMAGE`` 通用分派续跑阶段 2，
            # 不新开卡。是否要开场首帧从路线描述符读表（#457）：t2v/r2v 恒为假。
            _start_missing = None
            if route_capabilities(session.brief).requires_opening_still:
                from ..director.pack import opening_start_still_missing

                _start_missing = opening_start_still_missing(
                    self.store.session_directory(session_id),
                    str(session.brief.director_mode or ""))
            if _start_missing is not None:
                start_item = ActionItemOut(
                    item_id=uuid.uuid4().hex,
                    kind=step_machine.ACTION_DIRECTOR_START_IMAGE,
                    status="pending", created_at=_now())

                def _apply_start(detail: Any) -> dict[str, Any]:
                    items = [
                        existing.model_dump(mode="json")
                        for existing in detail.action_items
                        if not (existing.kind
                                == step_machine.ACTION_DIRECTOR_START_IMAGE
                                and existing.status == "pending")]
                    items.append(start_item.model_dump(mode="json"))
                    return {
                        "status": step_machine.STATUS_AWAITING_HUMAN,
                        "stage_state": state,
                        "jobs": self._succeed_job(detail, job_id),
                        "segments": result["segments"],
                        "action_items": items,
                    }

                self.store.mutate(session_id, _apply_start, events=[
                    EventDraft("job.succeeded",
                               {"next": step_machine.STATUS_AWAITING_HUMAN},
                               job_id=job_id),
                    EventDraft("action_item.created",
                               {"item_id": start_item.item_id,
                                "kind": start_item.kind},
                               job_id=job_id),
                ])
                return None
            # 新主干导演台（#428/#430）：接打包前先过双门收尾闸（与
            # ``_finish_stage2`` 同一入口 ``_director_firstframe_gate``）：任一
            # 硬切段未批或无图时先挂审批/交图卡停 awaiting_human，不接打包——
            # 直连打包会让缺少段词与段图的盘面在打包器当场失败、落 failed 死端。
            # t2v 单段无硬切段，该闸恒返回 None、行为与 #426 逐字相同。
            gate_items = self._director_firstframe_gate(session_id)
            if gate_items is not None:
                self._finish_director_stage2_gate(
                    session_id, job_id, result, gate_items)
                return None
            # 导演台图外阶段 2 完成（#426）：段行进快照 + 接打包 job，与
            # ``_finish_stage2`` 的导演台收尾同一形态——两处各写一份收尾就是
            # 两套口径，段行与 stage_state 必须同一次落盘。
            next_job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_PACK, status="running",
                started_at=_now())

            def _apply_director(detail: Any) -> dict[str, Any]:
                jobs = self._succeed_job(detail, job_id)
                jobs = _upsert_job(jobs, _job_dict(next_job))
                return {
                    "status": step_machine.STATUS_RUNNING,
                    "stage_state": state,
                    "jobs": jobs,
                    "segments": result["segments"],
                }

            self.store.mutate(session_id, _apply_director, events=[
                EventDraft("job.succeeded",
                           {"next": step_machine.STATUS_RUNNING},
                           job_id=job_id),
                EventDraft("job.started", {"kind": JOB_KIND_PACK},
                           job_id=next_job.job_id),
            ])
            return next_job
        checkpoint = self._mainstream_checkpoint_kind(session, state)
        if checkpoint is None:
            # 续段跑完却没有检查点事实（报告缺失）：按原判据失败收尾，而不是
            # 静默挂一条不存在的卡——那会让会话停在无人能点的死端。
            self._finish_failed(
                session_id, job_id, "mainstream_checkpoint_missing",
                "续段完成但找不到应挂的检查点（镜头表或词缺失）："
                "请推进一次续跑补齐，再进入检查点。")
            return None
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=checkpoint,
            status="pending", created_at=_now(),
            reason=self._qc_report_reason(
                state, "pre" if checkpoint
                == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW else "post"))

        def _apply(detail: Any) -> dict[str, Any]:
            items = [
                existing.model_dump(mode="json") for existing in detail.action_items
                if not (existing.kind == checkpoint
                        and existing.status == "pending")
            ]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "stage_state": state,
                "jobs": self._succeed_job(detail, job_id),
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN},
                       job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind},
                       job_id=job_id),
        ])
        return None

    async def _run_ref_rewrite(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> None:
        """ref 带意见改词的后台执行（#425）：自己的执行入口，不走 ``_resume_step``。

        与导演台改词（``_run_director_rewrite``）同形：失败落 ``job.failed``、
        段词一字不动、段仍 ``passed``，失败原因（含保留面点名的节名）在 job
        ``detail`` 里；成功由 ``_execute_ref_rewrite`` 换正文→记账→断言保留面，
        再由 ``_finish_ref_rewrite`` 只废本段并挂视频待办——ref 没有导演包要重打、
        没有下游段要级联（段间独立），不照抄导演台的打包与级联两步。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_ref_rewrite,
                session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node,
                rewrite_segment=number, rewrite_key=REF_REWRITE_FEEDBACK_KEY)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("ref 已通过段改词失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc),
                rewrite_segment=number, rewrite_key=REF_REWRITE_FEEDBACK_KEY)
        else:
            await asyncio.to_thread(
                self._finish_ref_rewrite, session_id, job_id, result)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_ref_rewrite(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """ref 带意见改词的线程体（#425）：只换画面正文，保留面逐字断言。

        顺序是契约，与向导「修改提示词」一轮（``ui.wizard._revise_ref_segment_round``）
        同源、与导演台改词的「失败零损失」同纪律：

        ① 读意见（交接键，受理时已落盘）→ ② 调 ``revise_ref_segment_body``
        只换 ``detailed_description`` 画面正文（定义块、摘要、两条音轨与锁死
        声明由组装器原样取回）→ ③ ``assert_ref_rewrite_preserved`` 对改词前
        原文与拼装结果逐节比对，动了哪一块点名哪一块、整轮拒写 →
        ④ 断言过了才写回段文件并记 ``rewrite`` 账。

        任一步失败整轮不成立：段文件还没写（原词不动）、账不落、段保持
        ``passed``。保留面断言在写回**之前**跑——排在写回之后就会出现
        「盘上是新词、账说没改」的两处口径。
        """
        from ..ref_segments import (
            RefRewritePreservationError,
            assert_ref_rewrite_preserved,
            log_segment_rewrite_round,
            revise_ref_segment_body,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        path = directory / SEGMENTS_DIRNAME / f"segment-{number:02d}.md"
        try:
            before = path.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"第 {number} 段提示词读不回来，改词无从谈起：{exc}") from exc

        # 意见从交接键读回（受理时已落盘）：请求内存里的那份在重启后就没了。
        # 读走即在本轮收尾时摘掉——成功、失败、取消三条路径都摘（复审 S1），长期
        # 留着会让下一次无关唤醒把旧意见当新意见再改一轮。
        pending = session.stage_state.get(REF_REWRITE_FEEDBACK_KEY) or {}
        feedback = str(pending.get(str(number)) or "").strip()
        if not feedback:
            raise RuntimeError(
                f"第 {number} 段带意见改词的意见读不回来：交接键缺本段意见，"
                "不能在没有意见的情况下改词（那会变成原词重掷，与用户意图相反）")

        node = f"{REF_REWRITE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if cancel_event.is_set():
            raise JobCancelled(node)
        try:
            if self.fake_pipeline:
                llm: Any = build_chat_model()
            else:
                from ..model_factory import build_chat_model as _build

                llm = _build()
            rewritten = revise_ref_segment_body(before, feedback, llm)
        except RefRewritePreservationError:
            # 保留面动过：点名节名的原文就是失败文案（错码里带节名），原样上抛
            # 落进 job.detail——用户看的是「哪一块被模型顺手改了」，不是笼统一句。
            raise
        except Exception as exc:  # noqa: BLE001 - 改词失败要落成 job 失败原因
            raise RuntimeError(
                f"第 {number} 段带意见改词失败，本段提示词保持原样：{exc}") from exc
        if cancel_event.is_set():
            raise JobCancelled(node)
        # ③ 写回之前再断言一遍（``revise_ref_segment_body`` 内部已断言过拼装
        # 结果，这里对「落盘前的新词」比对一遍）：两道用同一份判据、同一个节名
        # 派生面，漏一处的代价是保留面静默漂——断言住在写回之前，失败时盘上
        # 还是改前那一份，整轮不成立（与导演台改词「账排在打包后」同纪律）。
        assert_ref_rewrite_preserved(before, rewritten)
        if cancel_event.is_set():
            raise JobCancelled(node)
        after = rewritten.rstrip() + "\n"
        path.write_text(after, encoding="utf-8")
        # ④ 断言过了才记账：feedback＝意见原文（受理时已 strip，与请求同一份）。
        log_segment_rewrite_round(
            directory, segment=number, feedback=feedback,
            prompt_before=before.strip(), prompt_after=after.strip())
        # 产物登记刷新：段词已换，读端点按 artifact_id 取正文——登记不刷新会拿
        # 旧 artifact_id 读到旧词。手段与 ``_write_ref_segment`` 同一个 store 入口。
        self.store.write_text_artifact(
            session_id, f"{SEGMENTS_DIRNAME}/segment-{number:02d}.md",
            after, job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number}

    def _finish_ref_rewrite(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> None:
        """ref 改词成功收尾（#425）：只废本段、挂新视频待办。

        「换段只废本段」（spec #414 ref 章）：段词与子集不动、只清视频引用——
        这一段的视频是拿旧词生成的，必须重交；其余段（含下游）纹丝不动，因为
        ref 段间独立、没有帧锚级联。收尾与空意见「换一段」同形（清引用＋挂
        待办），差别只在段词已经在执行体里换过——两档共用同一份收尾形态，
        前端据 job kind 分辨「只等视频」还是「已按意见改词」。
        """
        number = int(result["number"])
        item = ActionItemOut(
            item_id=uuid.uuid4().hex,
            kind=step_machine.ACTION_SEGMENT_VIDEO,
            status="pending", created_at=_now(), segment_index=number)

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) == number:
                    row["status"] = SEGMENT_STATUS_WAITING_VIDEO
                    row["video_asset_id"] = ""
                    row["semantic_warning"] = ""
            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind == step_machine.ACTION_SEGMENT_VIDEO
                        and existing.status == "pending"
                        and existing.segment_index == number)]
            items.append(item.model_dump(mode="json"))
            # 交接键读走即摘（执行体已读完）：长期留着会让下一次唤醒把旧意见
            # 当新意见再改一轮（理由见 ``_execute_ref_rewrite``）。
            stage_state = _stage_state_without_rewrite_feedback(
                detail, number, key=REF_REWRITE_FEEDBACK_KEY)
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "segments": rows,
                "action_items": items,
                "stage_state": stage_state,
                "jobs": self._succeed_job(
                    detail, job_id,
                    detail_text=f"第 {number} 段已按意见改词（只换画面正文，"
                                "保留面逐字未动），请交回新版视频。"),
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN},
                       job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "segment_index": number}, job_id=job_id),
        ])

    async def _run_director_rewrite(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> None:
        """带意见改词的后台执行（#397）：自己的执行入口，不走 ``_resume_step``。

        失败照常落成 ``job.failed``（会话 failed），但段文件/包/账/缓存一个字节
        都不动、段仍 ``passed``——失败原因在 job 详情里（服务端原话），用户修正
        后可重新提交意见。成功则在线程里完成改词→重打包→记账→作废→删缓存，
        再由 ``_finish_director_rewrite`` 把段回 ``pending`` 并起下一段 job 按盘
        重挂简报。与段首帧重出（#386）同形：段号由受理时的锁内判定传入。
        """
        try:
            result = await asyncio.to_thread(
                self._execute_director_rewrite,
                session_id, job_id, cancel_event, number)
        except JobCancelled as exc:
            await asyncio.to_thread(
                self._finish_cancelled, session_id, job_id, exc.node,
                rewrite_segment=number)
        except Exception as exc:  # noqa: BLE001 - 任务失败要落成 job 状态
            logger.exception("已通过段改词失败：%s / %s", session_id, job_id)
            await asyncio.to_thread(
                self._finish_failed, session_id, job_id, error_code(exc), str(exc),
                rewrite_segment=number)
        else:
            next_job = await asyncio.to_thread(
                self._finish_director_rewrite, session_id, job_id, result)
            if next_job is not None:
                await self._launch(session_id, next_job)
        finally:
            await asyncio.to_thread(self._cleanup, session_id, job_id)

    def _execute_director_rewrite(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """带意见改词的线程体（#397）：顺序是契约，与 CLI 共用同一套原语与同一契约。

        与 ``ui.wizard._rewrite_director_segment_round`` 是**两份编排、同一份顺序契约**：
        两者都调 ``rewrite_director_segment`` / ``prepare_director_pack`` /
        ``log_segment_rewrite_round``；⑤ 的删缓存各走各的受保护删除口——工作台由级联
        自带的目录级越界判据兜住本段（#394 复审 B1，不再单独预删），CLI 走
        ``delete_rewritten_segment_cache``，两侧共用 ``director.cache`` 同一份删除件与
        判据。CLI 走向导状态机、这里走 job 编排，入口形态不同凑不进同一函数（复审 B1）。
        下面这串顺序的真源由两处 docstring 互指——改顺序必须两边同改。

        ① 改词 LLM 调用（拿齐与首写同一份上下文）→ ② 新词写回段文件 → ③ 强制
        重打导演包并刷新产物登记 → ③.5 对重打后的包跑一次段缓存三字段全局核验
        （与打包路径同一件、同一时点：打包成功后、记账前；#394 复审 B3）→ ④ 打包
        成功后才记 ``rewrite`` 账（``feedback``＝意见原文）→ ⑤ 然后才作废通过行并删
        本段旧缓存（级联，与空意见换一段共用 ``_cascade_director_segments`` 同一份
        实现）。

        任一步失败整轮不成立：①调用失败/校验不过时段文件还没写（原词不动）；
        级联的目录级越界判据在①②之前只读预判一次（#394 复审 B2）——越界即抛，
        此时还没记账、没删缓存、没写段文件，整轮停在改前。③打包失败时回滚段文件
        （与 CLI 的「先落盘再打包、失败回滚」同一条，见
        ``ui.wizard._rewrite_director_segment_round``）。账排在打包之后、作废之
        前——排前会留下「账说改过、包说没改」的两处口径，排后会让作废先发生、
        失败时改词成功却没留痕。④⑤之间只剩受保护删除，与预判同一口径一份实现
        （目录级判据在 ``director.cache.assert_directory_inside``），不再有
        「已记账后失败」的形态。
        """
        from ..director.prompts import (
            per_shot_prompts_from_state, rewrite_director_segment, segment_path)
        from ..ref_segments import log_segment_rewrite_round
        from ..segment_prompts import MAX_SEGMENT_ATTEMPTS
        from ..tools.h3_validator import split_ref_sections
        from ..ui.wizard_director import (
            prepare_director_still_facts,
            segment_start_descriptions_for,
            write_context_blocks,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        plan, segment = self._director_plan_segment(directory, number)
        path = segment_path(directory, number)
        try:
            before = path.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"第 {number} 段提示词读不回来，改词无从谈起：{exc}") from exc

        # 意见从交接键读回（受理时已落盘）：请求内存里的那份在重启后就没了。
        # 读走即在本轮收尾时摘掉——成功、失败、取消三条路径都摘（复审 S1），长期
        # 留着会让下一次无关唤醒把旧意见当新意见再改一轮。
        pending = session.stage_state.get(DIRECTOR_REWRITE_FEEDBACK_KEY) or {}
        feedback = str(pending.get(str(number)) or "").strip()
        if not feedback:
            raise RuntimeError(
                f"第 {number} 段带意见改词的意见读不回来：交接键缺本段意见，"
                "不能在没有意见的情况下改词（那会变成原词重掷，与用户意图相反）")

        # ⑤ 的级联删除带目录级越界判据；该判据必须在改词与记账**之前**预判（#394
        # 复审 B2）：原先级联到 ⑤ 才抛 ``CacheOutOfRoot`` 时，段文件/包/账已是半新
        # 半旧，违反 spec「任一步失败整轮不成立」。这里只读预判受保护口（与级联的
        # 删除同一口径一份实现）——此刻一个字节都没写，越界直接抛，整轮停在改前。
        self._director_cache_directory(session.brief)

        node = f"{DIRECTOR_REWRITE_NODE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)

        state = dict(session.stage_state)
        sections = (split_ref_sections(before)
                    if director_mode_capability(plan.mode).uses_asset_ledger
                    else None)
        shot_table = str(state.get("shot_table") or "")
        if self.fake_pipeline:
            # 桩模式不读图（与阶段 2 桩分支同形）：仍走 ``build_chat_model`` 这一个
            # 接缝取模型，桩管线下它被用例换成 ``StubChatModel``——同一处替换点，
            # 真实/桩只差「谁写这句话」，校验与打包判据一字不由桩决定。把桩分支
            # 写死一份 ``StubChatModel(director_rewritten_prompt())`` 会让「模型回
            # 坏词」这类失败支在桩模式下永远测不出来（#397 校验用例实测）。
            llm: Any = build_chat_model()
            film_end = False
            film_end_description = ""
            start_frame = False
            start_frame_description = ""
            segment_start_descriptions = None
        elif is_mainstream_brief(session.brief):
            # 新主干 i2v 改词与首写同口径关读图（#428）：起点画面以本段首帧词
            # 文本为准，就从盘上取词正文组装映射；不调准备读图、不落 sidecar——
            # 只把描述清空仍会为不用的图付视觉调用且失败会误拦改词。批准事实
            # 已由首写时的帧词批准门判定，改词不再重复设门（改的是运动词本身）。
            from ..director.firstframe import firstframe_path
            from ..director.frames import FIRST_SEGMENT_TYPE, needs_first_frame_image
            from ..director.pack import film_end_still, start_still

            film_end = (
                director_mode_capability(plan.mode).frame_variant == FRAME_VARIANT_FL2VA
                and film_end_still(directory) is not None)
            film_end_description = ""
            start_frame = (
                needs_first_frame_image(FIRST_SEGMENT_TYPE, plan.mode)
                and start_still(directory, position=1) is not None)
            start_frame_description = ""
            if director_mode_capability(plan.mode).frame_variant == FRAME_VARIANT_I2VA:
                segment_start_descriptions = {}
                for hard_cut in self._director_hard_cut_segments(plan):
                    text_path = firstframe_path(directory, hard_cut.index)
                    if text_path.is_file():
                        segment_start_descriptions[hard_cut.index] = (
                            text_path.read_text(encoding="utf-8").strip())
            else:
                segment_start_descriptions = None
            llm = build_chat_model()
        else:
            facts = prepare_director_still_facts(directory, plan.mode)
            if not facts.ok:
                reason = _still_failure_reason(facts)
                raise RuntimeError(f"{reason}：本轮改词没有执行，本段提示词保持原样")
            film_end = facts.film_end
            film_end_description = facts.film_end_description
            start_frame = facts.start_frame
            start_frame_description = facts.start_frame_description
            # i2v 硬切段的起点描述必须与首写同源（#385）：不传则组装口不出起点
            # 块——首写能写、改词看不到起点，两条路径就在同一个请求契约上分家了。
            segment_start_descriptions = (
                segment_start_descriptions_for(directory, plan)
                if director_mode_capability(plan.mode).frame_variant == FRAME_VARIANT_I2VA
                else None)
            llm = build_chat_model()
        if cancel_event.is_set():
            raise JobCancelled(node)
        # #433 改词子集重裁：台账与本段预算与首写同源（经 ``rewrite_scope_facts`` 同一口），
        # 判据在改词器内（子集与新词 Picture 对账＋预算校验），这里只递事实、不另立预算。
        from ..ui.wizard_director import rewrite_scope_facts

        registry, segment_budget = rewrite_scope_facts(
            mode=plan.mode, state=state, brief=session.brief,
            session_dir=directory, segment_index=number)
        # #448：改词子集重裁也按共用素材规则先舍道具——类别与首写同源。
        kinds = (self._ref_asset_kinds(session)
                 if director_mode_capability(plan.mode).uses_asset_ledger else {})
        try:
            outcome = rewrite_director_segment(
                plan, segment, llm=llm, current_text=before,
                shot_table=shot_table,
                sections=sections,
                film_end=film_end,
                film_end_description=film_end_description,
                start_frame=start_frame,
                start_frame_description=start_frame_description,
                segment_start_descriptions=segment_start_descriptions,
                feedback=feedback, registry=registry, budget=segment_budget,
                kinds=kinds or None,
                # #451：改词与首写同一份写段上下文——终审定稿逐镜词同样进请求，
                # 否则首写吃逐镜词、改词不吃，同一段会有两套写作前提（#298 同罪）。
                per_shot_prompts=per_shot_prompts_from_state(state),
                **write_context_blocks(state, shot_table),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise RuntimeError(
                f"改词上下文不完整：{exc}；本段提示词保持原样") from exc
        if outcome.text is None:
            raise RuntimeError(
                "改词调用失败（病因见上一行警告）；本段提示词保持原样")
        if outcome.errors:
            issues = "；".join(
                f"[{issue.severity.upper()}] {issue.code}: {issue.message}"
                for issue in outcome.errors)
            raise RuntimeError(
                f"改词产出未通过校验（重写预算 {MAX_SEGMENT_ATTEMPTS} 次已用尽）："
                f"{issues}；本段提示词保持原样")
        if cancel_event.is_set():
            raise JobCancelled(node)

        # ② 先落盘再重打（反过来包里是旧词）。
        after = outcome.text.rstrip() + "\n"
        path.write_text(after, encoding="utf-8")
        if outcome.record:
            # #433 新子集表写回：与首写同一份合并口（``write_rewrite_segment_assets``），
            # 改后立与段文件同批落盘（打包失败回滚时子集表仍是新词对应的子集，与回滚段
            # 文件同批；与 CLI ``_rewrite_director_segment_round`` 同一顺序契约，两边同改）。
            from ..ui.wizard_director import write_rewrite_segment_assets

            write_rewrite_segment_assets(directory, number, outcome.record)
        try:
            from ..director.film_canvas import film_settings
            from ..director.pack import prepare_director_pack

            if director_mode_capability(plan.mode).uses_asset_ledger:
                # 打包器只认 ``asset-ledger.json``：工作台登记住在会话状态里，
                # 不落这一份就没有参考图可挂（与 ``_execute_pack`` 同一处纪律）。
                self._materialize_director_asset_ledger(session, directory)
            _pack_job, _report = prepare_director_pack(
                directory, plan,
                settings=film_settings(self.config.director_settings(), session.brief),
                continuity_mode=str(
                    session.brief.director_continuity_mode or ""))
        except (OSError, ValueError) as exc:
            # 打包失败＝这一轮改词整体不成立：回滚段文件，盘上三处一起停在改前
            # （账还没记，见 docstring 顺序）。
            path.write_text(before, encoding="utf-8")
            raise DirectorPackFailed(
                f"改完段提示词后导演包重打失败，段提示词已恢复为改前版本：{exc}"
            ) from exc
        if cancel_event.is_set():
            # 新词已落盘、包已重打，但还没记账/作废：摘掉交接键后整轮不成立——
            # 段文件停在新词是「用户已在导演台看到的包与段文件一致」的一致态，
            # 比回滚一半更安全；账与作废等用户重提意见再走一轮。
            raise JobCancelled(node)
        # ③ 刷新产物登记（强制重打包的包要能被列表读到，与续跑打包同一口径）。
        self.store.register_artifact(
            session_id, ARTIFACT_DIRECTOR_PACK, job_id=job_id)

        # ③.5 改词重打也核验段缓存（#394 复审 B3）：spec「每次打包时全局执行」不因本次
        # 打包是改词重打而豁免。时点与打包路径一致——打包成功后、记账之前
        # （``_execute_pack`` 在打包成功后、写简报前跑）。被改段此刻仍 ``passed``，按
        # 核验纪律跳过、随后由级联删它的缓存；核验的主要对象是其余段的异片残留
        # （级联波及、此刻尚未通过的段会被核，这是 spec 字面结果）。越界时与 B2 预判
        # 同一失败形态：回滚段文件、整轮不成立（核验件先校验再删，定位口越界零删除）。
        try:
            verdict = self._verify_director_segment_cache(session, plan, directory)
        except CacheOutOfRoot:
            path.write_text(before, encoding="utf-8")
            raise

        # ④ 打包成功后才记账：feedback＝意见原文（受理时已 strip，与请求同一份）。
        log_segment_rewrite_round(
            directory, segment=number, feedback=feedback,
            prompt_before=before.strip(), prompt_after=after.strip())

        # ⑤ 然后才作废通过行并删缓存（级联与空意见换一段同源）。本段的旧缓存由级联
        # 的受保护删除口一并删——它先做目录级越界判据再删（#394 复审 B1），所以这里
        # 不再单独预删一次：预删直调删除件、没有目录级判据，缓存键目录被链到根外时
        # 会逐文件删出去（复审指出的安全缺口），而且删完再级联等于同一件事做两遍。
        cascade_result = self._cascade_director_segments(
            directory, session.brief, number, len(plan.segments))

        # 改词成功后本段简报必须换新词（#394 复审 B4）：打包路径「只补缺」是续跑纪律
        # （不重写用户已看过的清单），但本段正文已改变——旧简报会把旧词再端给用户，
        # 与段文件/包三处分家。只重写被改的这一段，其余简报一字不动。简报是展示件：
        # 写失败只记警告，不把已记账、已作废的改词拖成失败（那会留下半旧半新的收尾）。
        try:
            self._write_director_briefings(
                session_id, job_id, plan, session, directory, verdict=verdict,
                only_segments=frozenset({number}),
                force_segments=frozenset({number}))
        except (OSError, ValueError) as exc:
            logger.warning("改词后重写第 %s 段简报失败：%s", number, exc)

        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {
            "number": number,
            "invalidated": list(cascade_result.invalidated),
            "follow_downstream": cascade_result.follow_downstream,
            # 核验结论随结果交给收尾线程（#394 复审 B3）：收尾拿不到这里局部变量，
            # 键名带下划线标明是内部交接件，不进 job 详情（与 ``_execute_pack`` 同形）。
            "_cache_verdict": verdict,
        }

    def _finish_director_rewrite(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """改词成功收尾（#397）：段回 ``pending``、清掉旧待办、摘交接键、起段 job。

        级联的作废行已在执行体里写完（与空意见换一段同一份 ``cascade_rerun``）；
        这里只把快照段行推回 ``pending`` 并起下一段 job——下一步写什么按盘判
        （``_segment_step``），不在这里重写一套子步骤判据。会话保持 ``running``
        （下一段 job 紧接着跑），与空意见换一段收尾同形。
        """
        number = int(result["number"])
        from ..director import cascade
        from ..director.cache_verify import (
            cache_deletion_notice, render_cache_verification_lines,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        total = len(session.segments) if session is not None else 0
        follow_downstream = bool(result.get("follow_downstream", True))
        affected = set(cascade.affected_segments(
            number, total, follow_downstream=follow_downstream))
        # 改词重打时的核验结论（#394 复审 B3）：删除留痕进 job 详情与段卡，与打包
        # 收尾（``_finish_pack_with_cache_notice``）同一份来源、同一句原因。
        verdict = result.get("_cache_verdict")
        notices = (
            {item.segment: cache_deletion_notice(verdict, item.segment)
             for item in verdict.deletions}
            if verdict is not None and verdict.checked else {})
        detail_text = "\n".join([
            f"第 {number} 段已按意见改词并重打导演包。",
            *(render_cache_verification_lines(verdict)
              if verdict is not None else []),
        ])

        next_job = JobSummary(
            job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
            status="running", started_at=_now())

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                index = int(row["index"])
                if index in affected:
                    row["status"] = SEGMENT_STATUS_PENDING
                    row["video_asset_id"] = ""
                    row["semantic_warning"] = ""
                # 被核验删掉缓存的段在段卡上点名原因（#394 复审 B3）：与打包收尾
                # （``_finish_pack_with_cache_notice``）共用同一句 ``cache_deletion_notice``。
                notice = notices.get(index, "")
                if notice:
                    row["cache_notice"] = notice

            def _cascades(existing: Any) -> bool:
                return (existing.segment_index is not None
                        and int(existing.segment_index) >= number)

            def _drop(existing: Any) -> bool:
                if existing.status != "pending":
                    return False
                if existing.kind == step_machine.ACTION_DIRECTOR_DELIVERY:
                    return True
                # 波及区间内未决的视频待办一并被滤（段行回 pending、稍后由段任务
                # 重新挂）：被滤的下游段待办靠步进机补挂回来——当前段为
                # waiting_video 且无其 pending 待办时 ``_director_segment_step``
                # 返回 WAIT_VIDEO（#394 真实验收：第 6 段待办在此处被滤、段行仍
                # waiting_video，补挂分支保证入口不丢）。
                return (_cascades(existing)
                        and int(existing.segment_index) in affected)

            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not _drop(existing)]
            # 交接键读走即摘（执行体已读完）：长期留着会让下一次唤醒把旧意见
            # 当新意见再改一轮（理由见 ``_execute_director_rewrite``）。
            # ``stage_state`` 不出 API（D4）：快照对象只有 ``stage_state_snapshot``
            # 只读口，写回走 mutate 的 ``stage_state`` 变更键——与 ``_decide`` 里
            # 帧交接键同一形态，不在闭包里直接改 pydantic 字段。失败/取消收尾走
            # 同一摘除口径（复审 S1），见 ``_stage_state_without_rewrite_feedback``。
            stage_state = _stage_state_without_rewrite_feedback(detail, number)
            jobs = self._succeed_job(
                detail, job_id, detail_text=detail_text)
            jobs = _upsert_job(jobs, _job_dict(next_job))
            return {
                "status": step_machine.STATUS_RUNNING,
                "segments": rows,
                "action_items": items,
                "stage_state": stage_state,
                "jobs": jobs,
            }

        events = [
            EventDraft("job.succeeded", {"next": step_machine.STATUS_RUNNING},
                       job_id=job_id),
            EventDraft("job.started", {"kind": next_job.kind},
                       job_id=next_job.job_id),
        ]
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _finish_director_firstframe_redo(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> None:
        """重出成功：重开该段的段首帧词审批待办（#386）。

        同一段最多一条待审：先收掉该段同 kind 的未决旧项再挂新的。会话回
        awaiting_human——审批是一个人的动作，不需要再跑 job。
        """
        number = int(result["number"])
        item = ActionItemOut(
            item_id=uuid.uuid4().hex,
            kind=step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
            status="pending", created_at=_now(), segment_index=number,
            reason="已按本段意见重出段首帧词，请再审。")

        def _apply(detail: Any) -> dict[str, Any]:
            kept = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind
                        == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW
                        and existing.status == "pending"
                        and existing.segment_index == number)]
            kept.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(
                    detail, job_id, detail_text="已按本段意见重出段首帧词"),
                "action_items": kept,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft(
                "action_item.created",
                {"item_id": item.item_id, "kind": item.kind,
                 "segment_index": number, "reason": item.reason},
                job_id=job_id),
        ])

    def _finish_director_tailframe_redo(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> None:
        """重出成功：重开该段的段尾帧词审批待办（#431）。

        同一段最多一条待审：先收掉该段同 kind 的未决旧项再挂新的。会话回
        awaiting_human——审批是一个人的动作，不需要再跑 job。与首帧重出收尾
        （``_finish_director_firstframe_redo``）同一形态，只换 kind 与文案。
        """
        number = int(result["number"])
        item = ActionItemOut(
            item_id=uuid.uuid4().hex,
            kind=step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW,
            status="pending", created_at=_now(), segment_index=number,
            reason="已按本段意见重出段尾帧词，请再审。")

        def _apply(detail: Any) -> dict[str, Any]:
            kept = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind
                        == step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW
                        and existing.status == "pending"
                        and existing.segment_index == number)]
            kept.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(
                    detail, job_id, detail_text="已按本段意见重出段尾帧词"),
                "action_items": kept,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft(
                "action_item.created",
                {"item_id": item.item_id, "kind": item.kind,
                 "segment_index": number, "reason": item.reason},
                job_id=job_id),
        ])

    def _finish_image_swap(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """换图成功收尾（#431 fl2v／#429 i2v）：废段回 ``pending``、滤掉波及待办、挂新鲜审批卡、起段 job。

        与素材替换收尾（``_finish_asset_replace``）同一形态，只是半径换成帧槽
        作废集而非引用集：废段行推回 ``pending`` 并清视频与语义提示，波及段的
        未决待办（含交付）先滤，随后起段 job 让步进机按盘续算——词文件已删，
        步进机下一判会停在重产词/审批步，而不是拿旧词放行。

        这一笔同时挂**新鲜 pending 审批卡**（见 ``_fresh_frame_review_items``）：
        删词文件不删批准事实，旧 ``resolved approve`` 仍是最近裁定——不挂新卡的
        话，步进机认「词缺→生产→词在→已批（旧批）」会跳过重审直接补写段词，
        等于新图对应的新词未经批准就放行。挂上 pending 后最近裁定就是它本身
        （未批），步进机停在生产→审批→等图→补写→尾帧审批链上逐段走。
        i2v 两档的槽位图已在受理锁内落盘并记进 sidecar，新卡挂出后批准门
        supersede 旧批、步进机认「词缺→重产→审批」——图存在性事实与全过程
        同在，不重挂段图待办（新图已在盘上，段图卡只会再问一次）。

        打包在执行体里因缺段词点名失败是预期中间态（旧包已删、新词待重产）：
        帧词全批后由正常推进触发重打，不在这里冒充「已强制重打」。出站文案如实
        点名这一段——说「已重打」而 zip 不在，比失败本身更坏。
        """
        number = int(result["number"])
        slot = str(result.get("slot") or "segment_tail")
        affected = {int(index) for index in result["referencing"]}
        directory = self.store.session_directory(session_id)
        from ..director.planning import plan_path, read_plan_json

        try:
            plan = read_plan_json(plan_path(directory))
            total = len(plan.segments)
        except (OSError, ValueError):
            plan = None
            total = 0
        review_items = (
            self._fresh_frame_review_items(session_id, plan, affected)
            if plan is not None else [])
        untouched = total - len(affected)
        labels = "、".join(
            (f"第 {index} 段" for index in sorted(affected))) or "（无）"
        slot_label = {
            "opening": "开场图",
            "segment_tail": f"第 {number} 段尾帧图",
            "segment_first": f"第 {number} 段首帧图",
            "film_end": "全片终帧图",
        }.get(slot, f"第 {number} 段帧图")
        pack_line = (
            "导演包已强制重打。"
            if result.get("pack_error") is None
            else "导演包待帧词重审通过后重打（旧包已删，当前缺段词）："
                 f"{result['pack_error']}")
        detail_text = "\n".join([
            f"{slot_label}已替换为新图：作废{labels}的段词与帧词，"
            "给新终点画面重写。",
            f"未动的 {untouched} 段一字不动。{pack_line}",
        ])

        next_job = JobSummary(
            job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
            status="running", started_at=_now())

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) in affected:
                    row["status"] = SEGMENT_STATUS_PENDING
                    row["video_asset_id"] = ""
                    row["semantic_warning"] = ""

            def _drop(existing: Any) -> bool:
                if existing.status != "pending":
                    return False
                if existing.kind == step_machine.ACTION_DIRECTOR_DELIVERY:
                    return True
                return (existing.segment_index is not None
                        and int(existing.segment_index) in affected)

            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not _drop(existing)]
            items.extend(item.model_dump(mode="json") for item in review_items)
            jobs = self._succeed_job(detail, job_id, detail_text=detail_text)
            jobs = _upsert_job(jobs, _job_dict(next_job))
            return {
                "status": step_machine.STATUS_RUNNING,
                "segments": rows,
                "action_items": items,
                "jobs": jobs,
            }

        events = [
            EventDraft("job.succeeded", {"next": step_machine.STATUS_RUNNING},
                       job_id=job_id),
            EventDraft("job.started", {"kind": next_job.kind},
                       job_id=next_job.job_id),
        ]
        for item in review_items:
            events.append(EventDraft(
                "action_item.created",
                {"item_id": item.item_id, "kind": item.kind,
                 "segment_index": item.segment_index, "reason": item.reason},
                job_id=job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _fresh_frame_review_items(
        self, session_id: str, plan: Any, affected: set[int],
    ) -> list[ActionItemOut]:
        """换图收尾要挂的新鲜 pending 审批卡（#431 fl2v／#429 i2v：supersede 旧批的唯一落点）。

        只对两类槽挂：有首帧槽且段号 >1 的段挂 ``director_firstframe_review``、有
        尾帧槽且非 ``skip_ending``（ending 且全片终帧在盘）的段挂
        ``director_tailframe_review``——判据与步进机同一份（``needs_first_frame_image``
        / ``needs_tailframe`` ＋ ``film_end_still``），不在这里另抄类型字面量。
        第 1 段豁免首帧审与收尾闸同一条线（opening 在 fl2v 同样有首帧槽，但它的
        首帧词压根不在段循环里产生、永远不会有一张卡等着批）。
        reason 点名「换图后重审」：与首产审批文案分列，用户能分清「第一次审」与
        「换图后重审」——混成同一句，排障时分不出这是新词走到了哪一步。

        i2v 两档（#429）同一新鲜卡口：段 2..N 换图后挂首帧审 pending，旧批
        supersede；第 1 段豁免不变（开场帧词不在段循环产生，见上）。i2v 无
        尾帧槽，``needs_tailframe`` 对硬切段恒假，尾帧审自然不挂——不在这里
        按模式分叉，判据问给图契约一处。
        """
        from ..director.frames import needs_first_frame_image
        from ..director.pack import film_end_still
        from ..director.tailframe import needs_tailframe

        directory = self.store.session_directory(session_id)
        items: list[ActionItemOut] = []
        for segment in plan.segments:
            if segment.index not in affected:
                continue
            if (segment.index > 1
                    and needs_first_frame_image(segment.type, plan.mode)):
                items.append(ActionItemOut(
                    item_id=uuid.uuid4().hex,
                    kind=step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                    status="pending", created_at=_now(),
                    segment_index=segment.index,
                    reason="换图后段首帧词待重审：旧批准已随换图作废，"
                           "新首帧词产出后先过段首帧词批准门才写运动词。"))
            if needs_tailframe(segment.type, plan.mode):
                skip_ending = (segment.type == "ending"
                               and film_end_still(directory) is not None)
                if not skip_ending:
                    items.append(ActionItemOut(
                        item_id=uuid.uuid4().hex,
                        kind=step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW,
                        status="pending", created_at=_now(),
                        segment_index=segment.index,
                        reason="换图后段尾帧词待重审：旧批准已随换图作废，"
                               "新尾帧词产出后先过段尾帧词批准门才交成片。"))
        return items

    def _director_start_image(
        self, directory: Path, plan: Any, segment: Any,
    ) -> Path:
        """本段尾帧词的起点画面（D8 §8.4）：切镜段用**自己的**首帧图，引导段用
        上一段的终点图，没有就取上一段成片视频的末帧。

        不拿段缓存当参考：插件默认 raw 编码常常读不了；用户实际跑的是哪一版视频，
        提示词就该描述哪一版（#114）。终点图优先于视频末帧：视频末帧每段都会漂。
        """
        from ..director import cache, ledger
        from ..director.frames import needs_first_frame_image
        from ..director.frame_meta import read_frame_meta
        from ..director.firstframe import FIRST_FRAME_IMAGE_FIELD, firstframe_path
        from ..director.tailframe import last_frame_png_path

        if needs_first_frame_image(segment.type, plan.mode):
            meta = read_frame_meta(firstframe_path(directory, segment.index)) or {}
            raw = str(meta.get(FIRST_FRAME_IMAGE_FIELD) or "")
            if not raw or not Path(raw).is_file():
                raise RuntimeError(
                    f"第 {segment.index} 段的段首帧图不见了（sidecar 记的是 {raw or '空'}）："
                    "尾帧词没有可用的起点画面")
            return Path(raw)
        previous = segment.index - 1
        if previous < 1:
            raise RuntimeError(
                f"第 {segment.index} 段不该要终点画面：首段没有起点画面")
        try:
            row = ledger.passed_director_rows(directory).get(previous) or {}
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"段产出账读不回来：{exc}") from exc
        end_image = str(row.get("end_image") or "")
        if end_image and Path(end_image).is_file():
            return Path(end_image)
        video = str(row.get("video") or "")
        if not video or not Path(video).is_file():
            raise RuntimeError(
                f"第 {segment.index} 段要终点画面，但账里没有上一段（第 {previous} 段）"
                "可用的起点画面（终点图与成片视频都没有）")
        return cache.export_last_frame(
            video, last_frame_png_path(directory, previous))

    def _execute_director_tailframe(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """运镜/收尾段的尾帧词（#264）：只在轮到时写；``ending`` 有全片尾帧则跳过。"""
        from dataclasses import replace

        from ..director.pack import film_end_still
        from ..director.tailframe import (
            needs_tailframe, tailframe_path, write_tailframe_prompts,
        )

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        plan, segment = self._director_plan_segment(directory, number)
        if not needs_tailframe(segment.type, plan.mode):
            return {"number": number, "skipped": True}
        if segment.type == "ending" and film_end_still(directory) is not None:
            # 作者给的全片终点优先（#149）：不写词、不花那次模型调用。
            return {"number": number, "skipped": True}
        path = tailframe_path(directory, number)
        if path.is_file():
            return {"number": number, "skipped": True}
        # 主流 fl2v（#430）：尾帧词生产走已批帧词文本口，不拿段首帧图——段图
        # 还没交时 ``_director_start_image`` 会抛「段首帧图不见了」收尾，合法
        # 停点被误报成技术故障（实测：交图后本步必炸）。取图只在旧链与真读图
        # 路径（下方非主流支）需要；主流支直接进文本映射组装。准入走
        # ``is_mainstream_fl2va`` 谓词（#466）。
        _mainstream_fl2v = is_mainstream_fl2va(
            director_mode_capability(plan.mode))
        start_image = (
            None if _mainstream_fl2v
            else self._director_start_image(directory, plan, segment))
        node = f"{DIRECTOR_STEP_TAILFRAME}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        if self.fake_pipeline:
            from . import fake_pipeline

            text = fake_pipeline.director_tailframe_prompt(segment, start_image)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, text.rstrip() + "\n")
        else:
            # #430 读图第三关：主流 fl2v 的尾帧词生产不再直调读图——起点画面
            # 以已批帧词文本为准（切镜段取本段首帧词正文，引导段起点即上一段
            # 终点、取上一段已批尾帧词正文）。旧链照旧走读图口；主线准入与上方
            # ``_mainstream_fl2v`` 同源，再读同一 ``is_mainstream_fl2va`` 谓词
            # （#466，不按会话简报另拼一份主流面）。
            start_descriptions: dict[int, str] = {}
            if is_mainstream_fl2va(director_mode_capability(plan.mode)):
                from ..director.firstframe import firstframe_path as _ff_path
                from ..director.tailframe import tailframe_path as _tf_path

                text_path = (
                    _ff_path(directory, number)
                    if segment.type == "camera_cut"
                    else _tf_path(directory, number - 1))
                if text_path.is_file():
                    start_descriptions[number] = text_path.read_text(
                        encoding="utf-8").strip()
            written = write_tailframe_prompts(
                replace(plan, segments=(segment,)), llm=build_chat_model(),
                session_dir=directory, start_image=start_image,
                identity_baseline=session.stage_state.get("character_design"),
                start_descriptions=start_descriptions or None)
            if not written:
                raise RuntimeError(f"第 {number} 段尾帧词没有产出")
        if cancel_event.is_set():
            raise JobCancelled(node)
        self.store.register_artifact(
            session_id, director_tailframe_prompt_name(number), job_id=job_id)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number, "skipped": False}

    def _execute_director_segment_write(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """批准后补写缺席的段运动词（#430 fl2v 步进兜底／#429 i2v 换图兜底）。

        只在步进机判「本段运动词不在盘上」时被调（见 ``_director_segment_step``
        的 DIRECTOR_STEP_SEGMENT_WRITE 兜底）——它不是新写段器，复用阶段 2 的
        ``_write_director_project``（``only_missing`` 语义保证它只碰缺的段、已
        在盘上的段词不重写），缺段清单只含第 ``number`` 段。起点文本取本段已批
        首帧词正文（主流读图关闭口同源，#428）：批准事实由收尾闸先行判定过，
        这里不重复设门；取不到文本就抛错收尾——缺了起点事实的补写会静默把
        handoff 块写丢，抛错停步比半成品进包好（与 ``_director_start_image``
        的「起点画面不见了」同纪律）。

        起点文本的取源按段型分流（同一份「补写吃批准后帧词文本」事实）：fl2v
        切镜段取本段首帧词、引导段取上一段已批尾帧词；i2v 硬切段取本段首帧词
        （#429 兜底同一取源）。判定只问段型在模式下的首帧槽（给图契约现推），
        不在此抄 ``camera_cut``／``hard_cut`` 字面量——补写支增一个新模式时
        取源自动跟上，不漏改一处。
        """
        from dataclasses import replace as _dc_replace
        from ..director.frames import needs_first_frame_image as _needs_first_write

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        plan, _segment = self._director_plan_segment(directory, number)
        node = f"{DIRECTOR_STEP_SEGMENT_WRITE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        from ..director.firstframe import firstframe_path as _ff_path
        from ..director.tailframe import tailframe_path as _tf_path

        text_path = (
            _ff_path(directory, number)
            if _needs_first_write(_segment.type, str(plan.mode))
            else _tf_path(directory, number - 1))
        start_text = (
            text_path.read_text(encoding="utf-8").strip()
            if text_path.is_file() else "")
        if not start_text:
            raise RuntimeError(
                f"第 {number} 段补写运动词缺起点帧词文本：{text_path}"
                " 不在盘上，补写中止（帧词批准通过后才该走到这一步）")
        state = dict(session.stage_state)
        sub_plan = _dc_replace(plan, segments=(_segment,))
        written = self._write_director_project(
            session_id, job_id, cancel_event, session, state, str(plan.mode),
            directory, sub_plan, None,
            segment_start_descriptions={number: start_text})
        if cancel_event.is_set():
            raise JobCancelled(node)
        from ..director.prompts import segment_path as _seg_path

        if not _seg_path(directory, number).is_file():
            raise RuntimeError(
                f"第 {number} 段运动词补写没有落盘（写段器返回 {len(written)} 段）")
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number}

    def _finish_director_segment_write(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """补写运动词落盘后：起下一个 segment job 让步进机续算（#430）。

        补写只补齐「运动词」这一件事实——同段若还有尾帧词步（camera_cut /
        camera_same / ending 的有槽段），步进机下一判还要先走尾帧词产出与
        段尾帧词批准门（``_director_segment_step`` 尾帧支），最后才到等视频。
        直接在这里挂 ``segment_video`` 会跳过那一整条尾帧链（实测：补写后
        直接挂视频待办、尾帧词文件缺席、段尾帧词审批门永远轮不到）。起 job
        的形态与 ``_finish_director_finalize`` 同形——收尾只把 job 放出去，
        下一步由步进机按盘判，不在这里重写一套子步骤判据。
        """
        next_job = JobSummary(
            job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
            status="running", started_at=_now())

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            jobs = _upsert_job(jobs, _job_dict(next_job))
            return {
                "status": step_machine.STATUS_RUNNING,
                "jobs": jobs,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_RUNNING}, job_id=job_id),
            EventDraft("job.started", {"kind": next_job.kind},
                       job_id=next_job.job_id),
        ])
        return next_job

    def _director_cache_file(self, session: Any, number: int) -> Path | None:
        """缓存段文件**只作定位**（#112 起不是证据）：找得到就记路径，找不到传 None。"""
        from ..director import cache

        root = getattr(self.config, "director_comfy_output_root", None)
        if root is None:
            return None
        try:
            directory = cache.cache_dir(
                root(), session.brief.director_cache_name,
                session.brief.director_node_id)
            for candidate in cache.segment_cache_files(directory, number):
                if candidate.is_file():
                    return candidate
        except (OSError, ValueError):
            return None
        return None

    def _execute_director_finalize(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event, number: int,
    ) -> dict[str, Any]:
        """视频已收、同步判帧已过：慢收尾——追加账本行并交回通过事实（#264）。

        账本行**幂等**：崩溃后重跑本段收尾时，同一段、同一条视频、同一实际帧数的
        通过行已经在了就不再追加（追加式账不会自己去重）。
        """
        from ..director import ledger

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        row = next(
            (item for item in session.segments
             if int(item.get("index", 0)) == int(number)), None)
        if row is None:
            raise RuntimeError(f"快照里找不到第 {number} 段")
        asset_id = str(row.get("video_asset_id") or "")
        if not asset_id:
            raise RuntimeError(f"第 {number} 段没有已交的视频")
        resource = self.store.resolve_asset_media(asset_id)
        _plan, segment = self._director_plan_segment(directory, number)
        actual, _verdict = self._judge_director_segment_video(
            session_id, number, resource.path)
        node = f"{DIRECTOR_STEP_FINALIZE}-{number:02d}"
        self._emit_progress(
            session_id, job_id, node, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, node)
        previous = ledger.passed_director_rows(directory).get(number)
        already = bool(
            previous
            and Path(str(previous.get("video") or "")).resolve()
            == resource.path.resolve()
            and previous.get("actual_frames") == actual)
        if not already:
            ledger.log_director_output(
                directory,
                segment=number,
                start_frame=segment.start_frame,
                end_frame=segment.end_frame,
                declared_frames=segment.declared_frames,
                export_frames=segment.export_frames,
                actual_frames=actual,
                video_path=resource.path,
                cache_path=self._director_cache_file(session, number),
            )
        if cancel_event.is_set():
            raise JobCancelled(node)
        self._emit_progress(
            session_id, job_id, node, "done",
            stage=step_machine.STEP_SEGMENTING)
        return {"number": number, "actual_frames": actual,
                "already_logged": already}

    def _execute_director_delivery(
        self, session_id: str, job_id: str,
        cancel_event: threading.Event,
    ) -> dict[str, Any]:
        """交付归档的线程体（D8 §12.2 / #266）：复制成片 → ``deliver`` → 补宽高。

        读的是**快照里已决议的交付待办**（不是本次 resolve 的参数）：崩溃/重启后
        ``advance`` 重跑同一份交付时，素材 id 只能从那里拿回来。
        """
        import shutil

        from ..director import delivery
        from ..director.planning import plan_path, read_plan_json
        from ..tools.frame_match import video_meta

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        item = next(
            (row for row in session.action_items
             if str(row.get("kind")) == step_machine.ACTION_DIRECTOR_DELIVERY
             and str(row.get("status")) == "resolved"
             and str(row.get("video_asset_id") or "").strip()
             and str(row.get("pack_asset_id") or "").strip()),
            None)
        if item is None:
            raise RuntimeError(
                "交付待办已决议但读不到两个素材 id：不能归档半份交付")
        video = self.store.resolve_video_asset(
            session_id, str(item["video_asset_id"]))
        pack = self.store.resolve_pack_asset(
            session_id, str(item["pack_asset_id"]))
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"导演台段表读不回来，无法交付：{exc}") from exc
        self._emit_progress(
            session_id, job_id, DIRECTOR_DELIVERY_NODE, "started",
            stage=step_machine.STEP_SEGMENTING)
        self._write_active_job(session_id, job_id, DIRECTOR_DELIVERY_NODE)
        if cancel_event.is_set():
            raise JobCancelled(DIRECTOR_DELIVERY_NODE)
        # 成片落在固定名 ``final.mp4``（既有 video 产物）：产物分区与 final-film.json
        # 因此指向同一份文件，不是两套坐标。
        film = directory / ARTIFACT_FINAL_FILM
        existed = film.exists()
        shutil.copyfile(video.path, film)
        try:
            report = delivery.deliver(
                directory, plan=plan, film_path=film, pack_zip=pack.path)
        except Exception:
            # deliver 先在内存里校验完才落盘；走到这里说明连成片副本都不该留。
            # 只删这一次自己建的那份，不碰用户原有的文件。
            if not existed:
                film.unlink(missing_ok=True)
            raise
        # 宽高是工作台这一层追加的（spec §13）：CLI 的 ``record_final_film`` 不写它，
        # 改它会把 CLI 的记录形状也一起改掉。
        record_path = delivery.final_film_path(directory)
        record = json.loads(record_path.read_text(encoding="utf-8"))
        meta = video_meta(film)
        width = int(meta.get("width") or 0)
        height = int(meta.get("height") or 0)
        record["width"] = width
        record["height"] = height
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        self._emit_progress(
            session_id, job_id, DIRECTOR_DELIVERY_NODE, "done",
            stage=step_machine.STEP_SEGMENTING)
        detail = "\n".join([
            report.render().strip(),
            "",
            f"成片宽高：{width}×{height}",
            "初始包＝计划，最终包＝结论：改词后的差异已补记成 rewrite 行，"
            "初始包没有被重建。",
        ])
        return {
            "changes": len(report.changes),
            "detail": detail,
        }

    def _finish_director_delivery(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """交付成功：登记三件产物并置 ``completed``（D8 §12 / #266）。

        先登记再落终态（事件说的必须是已发生的事实）：``final.mp4``、最终包、
        成片记录都已落盘；校验值不单独登记（spec §13），它随最终包显示。
        """
        self.store.register_artifact(
            session_id, ARTIFACT_FINAL_FILM, job_id=job_id)
        self.store.register_artifact(
            session_id, ARTIFACT_DIRECTOR_FINAL_PACK, job_id=job_id)
        self.store.register_artifact(
            session_id, ARTIFACT_DIRECTOR_FINAL_FILM, job_id=job_id)

        def _apply(current: Any) -> dict[str, Any]:
            return {
                "status": step_machine.STATUS_COMPLETED,
                "jobs": self._succeed_job(
                    current, job_id,
                    detail_text=str(result.get("detail") or "")),
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_COMPLETED}, job_id=job_id),
        ])
        return None

    def _hang_director_todo(
        self, session_id: str, job_id: str, number: int, todo_kind: str,
    ) -> JobSummary | None:
        """挂出导演台段循环的下一步待办（#264），并把本段状态推到对应档位。

        两种待办共用这一处：``director_segment_image`` 只等图（段仍是 ``pending``）；
        ``segment_video`` 等视频（段转 ``waiting_video``）。每段恰好一个同类待办。
        """
        waits_video = todo_kind == step_machine.ACTION_SEGMENT_VIDEO
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=todo_kind, status="pending",
            created_at=_now(), segment_index=number)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            rows = [row.model_dump() for row in detail.segments]
            if waits_video:
                for row in rows:
                    if int(row["index"]) == number:
                        row["status"] = SEGMENT_STATUS_WAITING_VIDEO
                        row["semantic_warning"] = ""
            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind == todo_kind
                        and existing.status == "pending")]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": jobs,
                "segments": rows,
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN},
                       job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "segment_index": number}, job_id=job_id),
        ])
        return None

    def _finish_director_firstframe(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """段首帧词写完：挂出本段的 ``director_segment_image`` 待办（#264）。

        主流 fl2v（#430）例外：词写完先挂同形审批待办（``director_firstframe_review``，
        reason 点名「段首帧词批准门」），步进机等批准后才走到段图步——批准门在
        写词与挂图之间，不在收尾之后。准入走 ``is_mainstream_fl2va`` 谓词
        （#466）：描述符由会话简报的导演台模式经 ``director_mode_capability`` 取得，
        双源条件合并为单源描述符。
        """
        number = int(result["number"])
        session = load_session(self.store.session_directory(session_id))
        if (session is not None and is_mainstream_fl2va(
                director_mode_capability(session.brief.director_mode))):
            return self._hang_director_frame_review(
                session_id, job_id, number,
                step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                "段首帧词批准门未通过：本段首帧词未经人批准（文字裁定事实），"
                "批准后才允许交该段首帧图并写该段运动词。")
        return self._hang_director_todo(
            session_id, job_id, number,
            step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE)

    def _finish_director_tailframe(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """尾帧词写完（或全片尾帧已给、跳过）：挂出本段 ``segment_video`` 待办。

        主流 fl2v（#430）：刚写出的尾帧词先过段尾帧词批准门（同形待办、
        reason 点名「段尾帧词批准门」），批准后才挂 ``segment_video``；
        ``ending`` 已给全片尾帧、跳过写词时无词可批，直接挂视频待办（#149 优先）。
        准入走 ``is_mainstream_fl2va`` 谓词（#466），与首帧词收尾同一口径：
        描述符仍由会话简报的导演台模式经 ``director_mode_capability`` 取得。
        """
        number = int(result["number"])
        if result.get("skipped"):
            return self._hang_director_todo(
                session_id, job_id, number, step_machine.ACTION_SEGMENT_VIDEO)
        session = load_session(self.store.session_directory(session_id))
        if (session is not None and is_mainstream_fl2va(
                director_mode_capability(session.brief.director_mode))):
            return self._hang_director_frame_review(
                session_id, job_id, number,
                step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW,
                "段尾帧词批准门未通过：本段尾帧词未经人批准（文字裁定事实），"
                "批准后才允许交该段成片。")
        return self._hang_director_todo(
            session_id, job_id, number, step_machine.ACTION_SEGMENT_VIDEO)

    def _hang_director_frame_review(
        self, session_id: str, job_id: str, number: int,
        review_kind: str, reason: str,
    ) -> JobSummary | None:
        """挂帧词审批待办（#430）：与 ``_hang_director_todo`` 同一收尾形态。

        每段每种帧词至多一张 pending 审批（同类旧项先滤后挂）——重出词后再挂
        不会叠卡。``reason`` 点名是哪一条门，与阶段 2 收尾门的文案分列口径同源。
        """
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=review_kind, status="pending",
            created_at=_now(), segment_index=number, reason=reason)

        def _apply(detail: Any) -> dict[str, Any]:
            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind == review_kind
                        and existing.status == "pending"
                        and existing.segment_index == number)]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(detail, job_id),
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN},
                       job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "segment_index": number, "reason": item.reason},
                       job_id=job_id),
        ])
        return None

    def _finish_director_todo(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """「只剩挂待办」的步骤（无慢调用）：按 todo 类型落到同一处挂法。

        #430 的两个审批步走同一挂法：步进机停在审批步时这里只把审批卡挂出来
        （``_hang_director_frame_review``），文案点名是哪一条门——步进机只判
        「到哪一步」，文案口径住收尾处一处。
        """
        step_kind = str(result.get("todo_kind") or "")
        number = int(result["number"])
        if step_kind == DIRECTOR_STEP_FIRSTFRAME_REVIEW:
            return self._hang_director_frame_review(
                session_id, job_id, number,
                step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                "段首帧词批准门未通过：本段首帧词未经人批准（文字裁定事实），"
                "批准后才允许交该段首帧图并写该段运动词。")
        if step_kind == DIRECTOR_STEP_TAILFRAME_REVIEW:
            return self._hang_director_frame_review(
                session_id, job_id, number,
                step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW,
                "段尾帧词批准门未通过：本段尾帧词未经人批准（文字裁定事实），"
                "批准后才允许交该段成片。")
        todo_kind = (
            step_machine.ACTION_SEGMENT_VIDEO
            if step_kind == DIRECTOR_STEP_WAIT_VIDEO
            else step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE)
        return self._hang_director_todo(
            session_id, job_id, number, todo_kind)

    def _finish_director_finalize(
        self, session_id: str, job_id: str, result: dict[str, Any],
    ) -> JobSummary | None:
        """通过行落盘后：段进 ``passed``，立刻起下一段的 job（#264）。

        下一段该写词还是只挂待办由 ``_segment_step`` 按盘判；这里只负责把 job 放出去，
        不在这儿重写一套子步骤判据。
        """
        number = int(result["number"])
        session = load_session(self.store.session_directory(session_id))
        total = len(session.segments) if session is not None else 0
        next_job = (
            JobSummary(job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
                       status="running", started_at=_now())
            if number < total else None)
        next_status = (step_machine.STATUS_RUNNING if next_job is not None
                       else step_machine.STATUS_AWAITING_HUMAN)
        # 最后一段通过＝该交付了（D8 §12 / #266）：挂出唯一一道交付闸门，载荷在
        # 决议时才带（两张素材还没交）。这是人工待办，所以会话停在 awaiting_human。
        delivery_item = (
            ActionItemOut(
                item_id=uuid.uuid4().hex,
                kind=step_machine.ACTION_DIRECTOR_DELIVERY,
                status="pending", created_at=_now())
            if next_job is None else None)

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) == number:
                    row["status"] = SEGMENT_STATUS_PASSED
                    row["semantic_warning"] = ""
            jobs = self._succeed_job(detail, job_id)
            if next_job is not None:
                jobs = _upsert_job(jobs, _job_dict(next_job))
            changes: dict[str, Any] = {
                "status": next_status,
                "jobs": jobs,
                "segments": rows,
            }
            if delivery_item is not None:
                items = [
                    item.model_dump(mode="json") for item in detail.action_items]
                items.append(delivery_item.model_dump(mode="json"))
                changes["action_items"] = items
            return changes

        events = [
            EventDraft("job.succeeded", {"next": next_status}, job_id=job_id)]
        if next_job is not None:
            events.append(EventDraft(
                "job.started", {"kind": next_job.kind},
                job_id=next_job.job_id))
        if delivery_item is not None:
            events.append(EventDraft(
                "action_item.created",
                {"item_id": delivery_item.item_id,
                 "kind": delivery_item.kind}, job_id=job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _finish_pack(self, session_id: str, job_id: str,
                     result: dict[str, Any]) -> JobSummary | None:
        """打包成功：装配结论与节点宽高进 job 详情，立刻接上段循环（#264）。

        不写 ``completed``：初始包只是「交给导演台去跑」的计划，交付在 #266。
        段循环的第一件（按需词或挂 ``segment_video``）由 ``_segment_step`` 按盘判。

        （#396）核验结论不在本函数参数里——它在 _execute_pack 的结果里以
        ``_cache_verdict`` 交接件带过来；旧调用方（没有该键）按「没核验」处理，
        段行 cache_notice 保持空，不报错。
        """
        return self._finish_pack_with_cache_notice(
            session_id, job_id, result, result.get("_cache_verdict"))

    def _finish_pack_with_cache_notice(
        self, session_id: str, job_id: str, result: dict[str, Any],
        verdict: Any,
    ) -> JobSummary | None:
        """打包收尾并把核验删除留痕写进段行（#396）：段卡与简报同源同一句原因。

        删除事实只写被删段的 ``cache_notice`` 一行，覆盖该段上一次的留痕；没删的段
        保留既有留痕、不清零——留痕是「**最近一次打包删除该段**」的事实，不是本轮
        标记（复审 S2）：段重跑通过后缓存已是新指纹，留痕字面仍指上一次删除，用户
        仍需知道它发生过。收尾仍走 ``_finish_pack`` 的同一份状态推进逻辑，
        这里只在它之前把留痕并进同一次 mutate 的快照变更——分两次落盘会留一窗
        「删了但段行还没说」的中间态，刷新读到的就是旧话。
        """
        # 函数级导入（#396）：render/cache 渲染在 _execute_pack 里局部导入过一次，
        # 这里是另一条调用栈，模块级不加导入是为不给 jobs.py 再添一个 director
        # 子模块的顶层依赖——导演台导入本就走函数级口（防环的惯例）。
        from ..director.cache_verify import cache_deletion_notice

        detail = "\n".join([str(result["report"]), "", *result["node_lines"]])
        session = load_session(self.store.session_directory(session_id))
        start_segments = bool(
            session is not None and session.segments
            and any(str(row.get("status")) != SEGMENT_STATUS_PASSED
                    for row in session.segments))
        next_job = (
            JobSummary(job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT,
                       status="running", started_at=_now())
            if start_segments else None)
        next_status = (step_machine.STATUS_RUNNING if next_job is not None
                       else step_machine.STATUS_AWAITING_HUMAN)
        notices = {
            item.segment: cache_deletion_notice(verdict, item.segment)
            for item in verdict.deletions
        } if verdict is not None and verdict.checked else {}

        def _apply(current: Any) -> dict[str, Any]:
            jobs = self._succeed_job(current, job_id, detail_text=detail)
            if next_job is not None:
                jobs = _upsert_job(jobs, _job_dict(next_job))
            changes: dict[str, Any] = {"status": next_status, "jobs": jobs}
            if notices:
                segments = []
                for row in current.segments:
                    updated = dict(row)
                    notice = notices.get(int(updated.get("index") or 0), "")
                    if notice:
                        updated["cache_notice"] = notice
                    segments.append(updated)
                changes["segments"] = segments
            return changes

        events = [
            EventDraft("job.succeeded", {"next": next_status}, job_id=job_id),
        ]
        if next_job is not None:
            events.append(EventDraft(
                "job.started", {"kind": next_job.kind}, job_id=next_job.job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _finish_stage2(self, session_id: str, job_id: str,
                       result: dict[str, Any]) -> JobSummary | None:
        """阶段 2 收尾：按路线把后续交给打包、分段规划或直接 completed（#263/#264/#408/#410）。

        导演台（i2v 多段先过段首帧词闸门）接打包任务（#263）；ref 经
        ``_needs_segment_loop`` 接分段规划任务（恒真，含 1 段直出）；主流 base 三档
        该判据恒假，落 completed。旧链「base 长片 >10 秒挂分段」已随 #410/#435 退役
        （legacy #445 核查）。

        只能落 completed 的会话没有后续任务，字段按 D4 交付语义：阶段 2 成功即
        completed，没有交付确认。有后续任务的会话不能落 completed——新任务的摘要
        与旧任务的 ``succeeded`` **在同一次落盘**里写出，读者不会看到「两个任务同时
        running」或「已成功却没人接」的中间态。返回新任务给调用方起执行线程。
        """
        next_job: JobSummary | None = None
        director = bool(result.get("director"))
        if director:
            # i2v 多段（#386）：段 2..N 的词审批与段图还没走完时**不能打包**——
            # 打包器要求每段都有 assets/NN/start，且段词要拿本段首帧读图结果。
            # 闸门先把缺的待办一次挂出、会话停在 awaiting_human；全部齐了才返回
            # None、照旧接打包（N=1 没有硬切段，这条恒为 None，原路径不变）。
            gate_items = self._director_firstframe_gate(session_id)
            if gate_items is not None:
                self._finish_director_stage2_gate(
                    session_id, job_id, result, gate_items)
                return None
            # 导演台阶段 2 的成功不等于交付：立刻接上**打包**（#263）。与长片的
            # 「阶段 2 后接分段规划」同一形态——新任务摘要与旧任务的 ``succeeded``
            # 在同一次落盘里写出，读者看不到「已成功却没人接」的中间态。
            next_job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_PACK, status="running",
                started_at=_now())
        elif self._needs_segment_loop(result["brief"]):
            # 长片接机械拆段规划（从镜头表切段，不是整片词切段——整片出口已于
            # #410 删除）。新主干 brief 不走这里：``_needs_segment_loop`` 对它
            # 返回 False 的判据在正文里（见该方法对 mainstream 的排除款）。
            next_job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT, status="running",
                started_at=_now())
        # 有后续任务时不能落 completed（页面会以为片子做完了）；导演台的交付在 #266。
        next_status = (step_machine.STATUS_RUNNING if next_job is not None
                       else step_machine.STATUS_COMPLETED)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            if next_job is not None:
                jobs = _upsert_job(jobs, _job_dict(next_job))
            changes: dict[str, Any] = {
                "status": next_status,
                "stage_state": result["state"],
                "jobs": jobs,
                "brief": result["brief"],
                "variant_downgraded": result["variant_downgraded"],
            }
            if director:
                # 段表进快照（#262 AC）：字段来自 director/plan.json，运行态从旧行
                # 保留（重建快照不能把已通过的段抹回 pending）。
                changes["segments"] = result["segments"]
            return changes

        events = [
            EventDraft("job.succeeded", {"next": next_status}, job_id=job_id),
        ]
        if next_job is not None:
            events.append(EventDraft(
                "job.started", {"kind": next_job.kind}, job_id=next_job.job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _director_firstframe_gate(
        self, session_id: str,
    ) -> list[ActionItemOut] | None:
        """i2v 多段阶段 2 的双门收尾（#428 两道门分列）：还缺什么待办，返回什么；齐了返回 None。

        两条门各管一类事实，失败待办的 ``reason`` 点名是哪一条，不合成一条：
        - 帧词批准门（文字裁定事实）：没有审批记录的硬切段 → 挂
          ``director_firstframe_review``，reason 点名「帧词批准门」；
        - 先图后词闸（图存在性事实）：已 approve 但段图还没交 → 挂（或已在等的）
          ``director_segment_image``，reason 点名「先图后词闸」；
        - 审批仍 pending → 等（该卡本身即批准门的待办）；
        - 最近一次是 revise（重出作业失败/被取消）→ 重新挂审批，不让会话死在一张
          已决议的卡上。

        判据全在盘上（段首帧词、段图）与快照的审批记录。
        返回 ``None`` 表示闸门全部放行（可以打包）；返回``[]`` 表示仍需等待但这次
        没有新待办要挂。两者语义不同，调用方不能把它当同一个真假值用。
        """
        from ..director.firstframe import firstframe_path
        from ..director.pack import start_still
        from ..director.planning import plan_path, read_plan_json

        directory = self.store.session_directory(session_id)
        session = load_session(directory)
        if session is None:
            raise RuntimeError(f"会话文件读不到：{session_id}")
        try:
            plan = read_plan_json(plan_path(directory))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"导演台段表读不回来，无法推进先图后词：{exc}") from exc
        segments = self._director_hard_cut_segments(plan)
        if not segments:
            # 主流 fl2v（#430）：硬切段集只认 i2v，但接打包前还有本段首帧词
            # 批准门要过——跳过集（阶段 2 出口）只挡首批运动词，批准事实由同
            # 一个快照裁定面在**这里**判一次：有首帧槽的段未批（文字裁定事实）
            # 时挂段首帧词审批卡停机、不接打包；已批则打包（段循环内逐段写运动
            # 词与段尾帧词批准由步进机管，与 i2v 的先图后词分工是同一条线）。
            # 放在 ``_director_segment_start_descriptions`` 里不行：那函数只在硬
            # 切段非空时被问、且返回值语义是起点文本映射，挂卡语义塞不进去——
            # 调用方问它时 plan 是 i2v 形态，fl2v 到这里恒放行、死循环起包（#430
            # 实测：19 连击 pack succeeded、无待办、状态恒 running）。挪到这里
            # 与 ``_finish_stage2``/主流续段收尾两处调用点同形，不各判一份；
            # 准入走 ``is_mainstream_fl2va`` 谓词（#466）。
            if is_mainstream_fl2va(director_mode_capability(plan.mode)):
                from ..director.frames import needs_first_frame_image

                fl2v_items: list[ActionItemOut] = []
                for segment in plan.segments:
                    if segment.index == 1:
                        continue
                    if not needs_first_frame_image(segment.type, plan.mode):
                        continue
                    if not self._director_frame_prompt_approved(
                            session, segment.index,
                            step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW):
                        fl2v_items.append(ActionItemOut(
                            item_id=uuid.uuid4().hex,
                            kind=step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                            status="pending", created_at=_now(),
                            segment_index=segment.index,
                            reason="段首帧词批准门未通过：本段首帧词未经人批准"
                                   "（文字裁定事实），批准后才允许交该段首帧图"
                                   "并写该段运动词。"))
                return fl2v_items or None
            return None
        latest_review: dict[int, dict[str, Any]] = {}
        pending_images: set[int] = set()
        for item in session.action_items:
            kind = str(item.get("kind") or "")
            number = item.get("segment_index")
            if number is None:
                continue
            number = int(number)
            if kind == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW:
                # 同一段可能被重出多次：列表按创建顺序追加，后者才是最近一次。
                latest_review[number] = dict(item)
            elif (kind == step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE
                  and str(item.get("status")) == "pending"):
                pending_images.add(number)
        items: list[ActionItemOut] = []
        blocking = False
        for segment in segments:
            if not firstframe_path(directory, segment.index).is_file():
                raise RuntimeError(
                    f"第 {segment.index} 段的段首帧词还没写出："
                    "先推进一次补齐，再进入审批/打包")
            review = latest_review.get(segment.index)
            image_present = start_still(directory, segment.index) is not None
            if review is None:
                blocking = True
                items.append(ActionItemOut(
                    item_id=uuid.uuid4().hex,
                    kind=step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                    status="pending", created_at=_now(),
                    segment_index=segment.index,
                    reason="帧词批准门未通过：本段首帧词未经人批准（文字裁定事实），"
                           "批准后才允许写该段运动词。"))
                continue
            if str(review.get("status")) == "pending":
                blocking = True
                continue
            if str(review.get("decision")) == step_machine.DECISION_APPROVE:
                if not image_present:
                    blocking = True
                    if segment.index not in pending_images:
                        items.append(ActionItemOut(
                            item_id=uuid.uuid4().hex,
                            kind=step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE,
                            status="pending", created_at=_now(),
                            segment_index=segment.index,
                            reason="先图后词闸未通过：本段首帧图还没交回"
                                   "（图存在性事实），交图后才写该段运动词。"))
                continue
            # 最近一次是 revise：重出没落地（作业失败/取消）。再挂一次审批——用户
            # 可以再审一次或重新提意见，会话不能停在一张已决议、没有出路的卡上。
            blocking = True
            items.append(ActionItemOut(
                item_id=uuid.uuid4().hex,
                kind=step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW,
                status="pending", created_at=_now(),
                segment_index=segment.index,
                reason="上一次按意见重出没有完成；请再审一次，或重新提意见后重出。"))
        if not blocking:
            return None
        return items

    def _finish_director_stage2_gate(
        self, session_id: str, job_id: str, result: dict[str, Any],
        items: list[ActionItemOut],
    ) -> None:
        """阶段 2 收尾但不打包：挂出缺的审批/段图待办，会话停在 awaiting_human。

        同一段可能在上一次失败后留下一条 pending 审批（例如重出失败重推）——先收掉
        同 kind 未决旧项，再挂这次的新项，保证「每段最多一条待审的段首帧词」。
        """
        created_events = [
            EventDraft(
                "action_item.created",
                {"item_id": item.item_id, "kind": item.kind,
                 "segment_index": item.segment_index},
                job_id=job_id)
            for item in items]

        def _apply(detail: Any) -> dict[str, Any]:
            # 只替换**这次要重挂的段**的旧未决审批：其它段可能还在等用户审，
            # 一次阶段 2 续跑（例如交完第 2 段图）不该把第 3 段的审批卡抹掉。
            replaced = {
                int(item.segment_index) for item in items
                if item.kind == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW
                and item.segment_index is not None}
            kept = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind
                        == step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW
                        and existing.status == "pending"
                        and existing.segment_index in replaced)]
            kept.extend(item.model_dump(mode="json") for item in items)
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "stage_state": result["state"],
                "brief": result["brief"],
                "variant_downgraded": result["variant_downgraded"],
                "jobs": self._succeed_job(detail, job_id),
                "segments": result["segments"],
                "action_items": kept,
            }

        events = [
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            *created_events,
        ]
        self.store.mutate(session_id, _apply, events=events)

    def _finish_segment_planning(self, session_id: str, job_id: str,
                                 segments: list[dict[str, Any]]) -> JobSummary | None:
        """分段规划收尾：段列表进快照，立刻接上第 1 段写词任务（D6 §5.3）。

        规划结果是**只读**的（Q4）：不挂「确认分段」待办、不需要用户点一下。写完即起
        第 1 段写词 job——这一步替换掉 D6-1 留下的「awaiting_human 无待办」过渡态。
        """
        next_job: JobSummary | None = None
        if segments:
            next_job = JobSummary(
                job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT, status="running",
                started_at=_now())
        next_status = (step_machine.STATUS_RUNNING if next_job is not None
                       else step_machine.STATUS_AWAITING_HUMAN)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            if next_job is not None:
                jobs = _upsert_job(jobs, _job_dict(next_job))
            return {
                "status": next_status,
                "jobs": jobs,
                "segments": segments,
            }

        events = [EventDraft("job.succeeded", {"next": next_status}, job_id=job_id)]
        if next_job is not None:
            events.append(EventDraft(
                "job.started", {"kind": JOB_KIND_SEGMENT}, job_id=next_job.job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _finish_segment_write(self, session_id: str, job_id: str,
                              result: dict[str, Any]) -> JobSummary | None:
        """第 N 段写词收尾：段转「等视频」，挂出本段唯一的 ``segment_video`` 待办。

        写词/校验/交视频的顺序按 spec §5.3：一段写完就停下来收本段视频，绝不一次写完全
        部段。待办载荷带段号（``segment_index``），等待期间会话是 ``awaiting_human``。
        """
        number = int(result["number"])
        artifact_id = str(result["artifact_id"])
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=step_machine.ACTION_SEGMENT_VIDEO,
            status="pending", created_at=_now(), segment_index=number)

        def _apply(detail: Any) -> dict[str, Any]:
            jobs = self._succeed_job(detail, job_id)
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) == number:
                    row["status"] = SEGMENT_STATUS_WAITING_VIDEO
                    row["prompt_artifact_id"] = artifact_id
            # 每段恰好一个待办：同类未决旧项先收掉再挂新的（与阶段 1 收尾同一条纪律）。
            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind == step_machine.ACTION_SEGMENT_VIDEO
                        and existing.status == "pending")]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": jobs,
                "segments": rows,
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "segment_index": number}, job_id=job_id),
        ])
        return None

    def _finish_segment_validation(self, session_id: str, job_id: str,
                                   result: dict[str, Any]) -> JobSummary | None:
        """段校验收尾：段一律 ``passed``，语义提示随段持久化（#270 / ADR 0039）。

        语义检查不再是闸门：走到这里就说明剥尾帧成功（技术异常在校验里已抛成
        ``failed``），段直接通过。非末段把尾帧锚写进 state 并起下一段写词 job；末段起
        拼接 job（D6 §9：不要求用户点任何按钮，也没有交付确认闸门）。

        语义提示（可能与计划末态有差异、或「语义检查未完成」）写进段记录后保留，段卡片
        上仍可见，由人决定要不要自己重生成这一段——系统不再重建待办、不发
        ``action_item.created``。
        """
        number = int(result["number"])
        description = str(result.get("description") or "")
        semantic_warning = str(result.get("semantic_warning") or "")

        # 通过就一定有下一步：非末段接下一段写词，末段接拼接（D6 §5.3/§9）。
        # 两者由 ``_segment_step`` 按已落盘的段状态分辨，这里只负责把 job 放出去。
        next_job = JobSummary(
            job_id=uuid.uuid4().hex, kind=JOB_KIND_SEGMENT, status="running",
            started_at=_now())
        next_status = step_machine.STATUS_RUNNING

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            for row in rows:
                if int(row["index"]) == number:
                    row["status"] = SEGMENT_STATUS_PASSED
                    # 段通过后仍保留语义提示：偏差要让人看见并自行判断。
                    row["semantic_warning"] = semantic_warning
            jobs = self._succeed_job(detail, job_id)
            jobs = _upsert_job(jobs, _job_dict(next_job))
            changes: dict[str, Any] = {
                "status": next_status,
                "jobs": jobs,
                "segments": rows,
            }
            # 尾帧锚在**锁内**基于当前 state 合并（D6 §5.4）：校验是慢速调用，开始前
            # 读到的 state 到收尾时可能已被别的写者推进，整份写回会盖掉那些键。
            # 段号取下一段的 0-based index（＝本段 1-based 段号），与
            # ``segment_prompts._frame_anchor_note`` 的取法同源。读图不可用时
            # ``description`` 为空，这一段就没有文字锚（实际帧图仍是下一段的首帧）。
            if number < len(rows) and description:
                anchor_state = detail.stage_state_snapshot()
                anchors = [
                    entry for entry in
                    anchor_state.get("bridge_frame_descriptions") or []
                    if isinstance(entry, dict)]
                anchors.append({"segment": number, "description": description})
                anchor_state["bridge_frame_descriptions"] = anchors
                changes["stage_state"] = anchor_state
            return changes

        events = [EventDraft("job.succeeded", {"next": next_status}, job_id=job_id)]
        events.append(EventDraft(
            "job.started", {"kind": JOB_KIND_SEGMENT}, job_id=next_job.job_id))
        self.store.mutate(session_id, _apply, events=events)
        return next_job

    def _finish_segment_assembly(self, session_id: str, job_id: str,
                                 film: Any) -> JobSummary | None:
        """拼接收尾：登记 ``final.mp4``，会话转 ``completed``（D6 §9）。

        「拼不出来」在 ``_execute_segment_assemble`` 里已经抛成任务失败，走到这里的
        只有成功一条：成片已落盘，先登记产物再落终态——事件说的必须是已发生的事实，
        反过来会让订阅者拿到一个还不存在的 ``artifact.created``。
        """
        self.store.register_artifact(
            session_id, ARTIFACT_FINAL_FILM, job_id=job_id)

        def _apply(detail: Any) -> dict[str, Any]:
            return {
                "status": step_machine.STATUS_COMPLETED,
                "jobs": self._succeed_job(detail, job_id),
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_COMPLETED}, job_id=job_id),
        ])
        return None

    def _finish_segment_done(self, session_id: str, job_id: str) -> JobSummary | None:
        """没有下一步可做（当前段在等人交视频）：温和收尾到 ``awaiting_human``。

        全部段都已通过时不走这里——那时该做的是拼接（``SEGMENT_STEP_ASSEMBLE``）。
        """
        def _apply(detail: Any) -> dict[str, Any]:
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "jobs": self._succeed_job(detail, job_id),
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.succeeded",
                       {"next": step_machine.STATUS_AWAITING_HUMAN}, job_id=job_id),
        ])
        return None

    def _finish_cancelled(self, session_id: str, job_id: str, node: str, *,
                          rewrite_segment: int | None = None,
                          rewrite_key: str = DIRECTOR_REWRITE_FEEDBACK_KEY) -> None:
        def _apply(detail: Any) -> dict[str, Any]:
            job = self._job_or_running(job_id, detail).model_copy(
                update={"status": "cancelled", "finished_at": _now(),
                        "cancelled_at_node": node or None,
                        "cancel_requested": True})
            changes: dict[str, Any] = {
                "status": step_machine.STATUS_CANCELLED,
                "jobs": _upsert_job(detail.jobs, _job_dict(job)),
            }
            # 取消也是收尾：本轮改词 job 认领的意见必须同口径摘掉（复审 S1），
            # 否则下一次无关唤醒会把旧意见当新意见再改一轮。ref 改词摘 ref 键（#425）。
            if rewrite_segment is not None:
                changes["stage_state"] = _stage_state_without_rewrite_feedback(
                    detail, rewrite_segment, key=rewrite_key)
            return changes

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.cancelled", {"at_node": node or ""}, job_id=job_id)])

    def _finish_failed(self, session_id: str, job_id: str, code: str,
                       detail: str, *, rewrite_segment: int | None = None,
                       rewrite_key: str = DIRECTOR_REWRITE_FEEDBACK_KEY) -> None:
        # 失败信号钉在正在跑的节点上（#416）：`job.failed` 事件不带节点名，进度条要
        # 「哪一步失败」就得先补一条 `job.progress / failed`。没有正在跑的节点
        #（失败发生在两个节点之间）就不编一条——那是收尾步骤的失败，不是节点失败。
        failed_node = self._active_nodes.pop(job_id, None)
        if failed_node is not None:
            try:
                self._emit_progress(session_id, job_id, failed_node, "failed")
            except Exception:  # noqa: BLE001 - 进度落盘失败不许盖掉真正的失败
                logger.exception("失败进度落盘失败：%s / %s", session_id, failed_node)

        def _apply(current: Any) -> dict[str, Any]:
            job = self._job_or_running(job_id, current).model_copy(
                update={"status": "failed", "finished_at": _now(),
                        "error_code": code, "detail": detail})
            changes: dict[str, Any] = {
                "status": step_machine.STATUS_FAILED,
                "jobs": _upsert_job(current.jobs, _job_dict(job)),
            }
            # 失败同口径：本轮 job 认领的意见收尾必摘（复审 S1，见
            # ``_execute_director_rewrite`` 里「三条路径都摘」的承诺）。ref 改词摘 ref 键（#425）。
            if rewrite_segment is not None:
                changes["stage_state"] = _stage_state_without_rewrite_feedback(
                    current, rewrite_segment, key=rewrite_key)
            return changes

        self.store.mutate(session_id, _apply, events=[
            EventDraft("job.failed", {"code": code, "detail": detail},
                       job_id=job_id)])

    def _request_cancel(self, session_id: str, job_id: str) -> JobSummary:
        holder: dict[str, JobSummary] = {}

        def _apply(detail: Any) -> dict[str, Any]:
            job = _find_job(detail.jobs, job_id)
            if job is None:
                raise JobNotFound(f"任务不存在：{job_id}")
            if job.status != "running":
                raise JobNotRunning(
                    f"任务已结束（{job.status}），没有可取消的执行。")
            requested = job.model_copy(update={"cancel_requested": True})
            holder["job"] = requested
            # 落盘让 GET 立刻看得到标记；执行器在节点边界读到同一个标记后收尾。
            return {"jobs": _upsert_job(detail.jobs, _job_dict(requested))}

        self.store.mutate(session_id, _apply)
        # 标记落盘之后才唤醒执行器：反过来会让「执行器已停、GET 还看不到取消」。
        event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()
        return holder["job"]

    # ------------------------------------------------------------------
    # 在跑标记与启动对账
    # ------------------------------------------------------------------

    def _active_job_path(self, session_id: str) -> Path:
        return self.store.session_directory(session_id) / ACTIVE_JOB_FILENAME

    def _write_active_job(self, session_id: str, job_id: str, node: str) -> None:
        payload = {
            "pid": os.getpid(),
            "job_id": job_id,
            "started_at": self._started_at.get(job_id, _now()),
            "node": node,
        }
        atomic_write_text(
            self._active_job_path(session_id),
            json.dumps(payload, ensure_ascii=False, indent=2))

    def _remove_active_job(self, session_id: str, job_id: str) -> None:
        path = self._active_job_path(session_id)
        data = _read_json(path)
        if isinstance(data, dict) and data.get("job_id") not in (None, job_id):
            # 标记已属于另一个任务：不能替它删。
            return
        path.unlink(missing_ok=True)

    def _reconcile_rehang_director_todo(
            self, session_id: str, session: Any) -> None:
        """启动对账补挂：``awaiting_human`` 无 pending 待办的导演台会话，按步进
        判定把当前段缺失的那张待办真挂出来（#394 真实验收死局）。

        判据全复用步进机（``_director_segment_step``）：它对「有 pending 待办的
        waiting_video 段」返回 DONE、没有才返回补挂步，所以这里再挂一遍也不会
        挂重。落到补挂步才写；其余步（写词/校验/收尾/交付）不是「只差一张待办」
        的盘面，对账不自动开工（spec §6「不自动续跑」），留给用户交件或再推进。
        挂法与 ``_hang_director_todo`` 同一口径（同类旧项先滤后挂），只是没有 job
        收尾可记，故只落 ``action_item.created`` 一条事件。
        """
        kind, number = self._director_segment_step(session_id, session)
        if kind == DIRECTOR_STEP_WAIT_VIDEO:
            todo_kind = step_machine.ACTION_SEGMENT_VIDEO
            waits_video = True
        elif kind == DIRECTOR_STEP_SEGMENT_IMAGE:
            todo_kind = step_machine.ACTION_DIRECTOR_SEGMENT_IMAGE
            waits_video = False
        elif kind == DIRECTOR_STEP_FIRSTFRAME_REVIEW:
            todo_kind = step_machine.ACTION_DIRECTOR_FIRSTFRAME_REVIEW
            waits_video = False
        elif kind == DIRECTOR_STEP_TAILFRAME_REVIEW:
            todo_kind = step_machine.ACTION_DIRECTOR_TAILFRAME_REVIEW
            waits_video = False
        else:
            return
        item = ActionItemOut(
            item_id=uuid.uuid4().hex, kind=todo_kind, status="pending",
            created_at=_now(), segment_index=number)

        def _apply(detail: Any) -> dict[str, Any]:
            rows = [row.model_dump() for row in detail.segments]
            if waits_video:
                for row in rows:
                    if int(row["index"]) == number:
                        row["status"] = SEGMENT_STATUS_WAITING_VIDEO
                        row["semantic_warning"] = ""
            items = [
                existing.model_dump(mode="json")
                for existing in detail.action_items
                if not (existing.kind == todo_kind
                        and existing.status == "pending")]
            items.append(item.model_dump(mode="json"))
            return {
                "status": step_machine.STATUS_AWAITING_HUMAN,
                "segments": rows,
                "action_items": items,
            }

        self.store.mutate(session_id, _apply, events=[
            EventDraft("action_item.created",
                       {"item_id": item.item_id, "kind": item.kind,
                        "segment_index": number}),
        ])

    def reconcile(self) -> list[str]:
        """启动对账：把上一个进程留下的 ``running`` 会话改成 ``interrupted``；
        ``awaiting_human`` 且无任何 pending 待办的导演台会话按步进补挂下一步待办。

        **不自动续跑**（spec §6）：用户再发一次 ``advance`` 才继续，起点由阶段 1 的
        ``_progress`` 决定。判据（spec §6 原文）：标记里的 pid **不是本进程且该进程还
        活着**才跳过；否则一律 interrupted。启动时刻本进程不可能已有 job 在跑，所以
        「pid 等于自己」的陈旧标记也必须收掉——否则它永远停在 running，再也推进不了。

        补挂（#394 真实验收第 6 段入口缺失）：改词收尾按波及区间滤掉下游未决视频
        待办后，会话停在 ``awaiting_human`` 无待办的死局——段 job 不会再自启、
        ``advance`` 被闸门拒，步进补挂永远等不到被调用的一天。启动对账是这种盘面
        唯一的合法唤醒点：只对「无 pending 待办」的 ``awaiting_human`` 导演台会话
        按 ``_director_segment_step`` 判下一步，落到等视频/等图就真挂（同
        ``_hang_director_todo`` 的挂法）；其余盘面一律不动。
        """
        marked: list[str] = []
        for directory in self.store.session_directories():
            try:
                session = load_session(directory)
                session_id = directory.resolve().relative_to(
                    self.store.root.resolve()).as_posix()
            except (ValueError, OSError) as exc:
                logger.warning("对账跳过损坏的会话：%s（%s）", directory, exc)
                continue
            if session is None:
                continue
            if session.status == step_machine.STATUS_AWAITING_HUMAN:
                # 无 pending 待办的等待态只有两种合法成因：正常停在待办上（有
                # pending 项，本支不触发），或改词收尾滤掉待办的死局（无 pending
                # 项且当前段在等视频/等图）。后者必须补挂，否则用户永远交不了件。
                if (not session.brief.is_director
                        or any(str(item.get("status")) == "pending"
                               for item in session.action_items)):
                    continue
                try:
                    self._reconcile_rehang_director_todo(session_id, session)
                except (ValueError, OSError) as exc:
                    logger.warning("对账补挂失败：%s（%s）", session_id, exc)
                continue
            if session.status != step_machine.STATUS_RUNNING:
                continue
            marker = _read_json(directory / ACTIVE_JOB_FILENAME)
            pid = marker.get("pid") if isinstance(marker, dict) else None
            if isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid):
                # 另一个还活着的服务进程在持有这个会话：不动它，避免双写。
                continue
            try:
                def _mark(detail: Any) -> dict[str, Any]:
                    if detail.status != step_machine.STATUS_RUNNING:
                        return {}
                    jobs = []
                    for item in detail.jobs:
                        if item.status == "running":
                            item = item.model_copy(update={
                                "status": step_machine.STATUS_INTERRUPTED,
                                "finished_at": _now()})
                        jobs.append(_job_dict(item))
                    return {"status": step_machine.STATUS_INTERRUPTED, "jobs": jobs}

                # 事件按快照里「正在跑」的任务逐个记（对账发生在启动时，读到的
                # 快照就是唯一事实）；一个都没有时记一条不带 job_id 的，重放时按
                # 「所有 running」收口。_mark 判定无事可做时这些事件不会落盘。
                interrupted_events = [
                    EventDraft("job.interrupted", {},
                               job_id=str(item.get("job_id") or "") or None)
                    for item in session.jobs
                    if item.get("status") == "running"
                ] or [EventDraft("job.interrupted", {})]
                self.store.mutate(session_id, _mark, events=interrupted_events)
            except (ValueError, OSError) as exc:
                logger.warning("对账失败：%s（%s）", session_id, exc)
                continue
            (directory / ACTIVE_JOB_FILENAME).unlink(missing_ok=True)
            marked.append(session_id)
        return marked


__all__ = ["ACTIVE_JOB_FILENAME", "JOB_HISTORY_LIMIT", "JobCancelled", "JobRunner"]
