"""工作台会话存储：建会话、列表、详情；文件是唯一真源（D2 spec §5）。

为什么不做成数据库：一个会话是「一个目录 + 若干产物」，用户会直接看、直接拷、
直接删；文件布局本身就是交付物的一部分。事件流与快照的分工见 ADR 0032。

这一层只认 ``sessions_root`` 之下的相对路径，不接受任意本地路径——``session_id``
是登记根之下的标识（spec §5.1），越界一律按 404 处理，不泄漏根外文件是否存在。
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import threading
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Literal, Sequence, cast

from pydantic import BaseModel, Field, PrivateAttr, model_validator

from . import step_machine
from .brief_parser import Brief
from .kinds import KIND_PICTURE, KINDS
from .route_capabilities import route_capabilities
# 流字段比较共享常量统一从能力表派生（#455 复审意见 4），不在存储层另抄字面量。
from .route_query import DIRECTOR_STAGE2_FLOW
from .image_config import image_model_label
from .image_routing import ENTRY_KEY as IMAGE_MODEL_KEY
from .ref_capacity import (
    ASSET_KIND_TO_REFERENCE,
    ReferenceCapacityError,
    ReferenceItem,
    check_reference_capacity,
)
from .session_store import (
    SESSION_FILENAME,
    WORKBENCH_SCHEMA_VERSION,
    SessionState,
    atomic_write_text,
    load_session,
    save_session,
)
logger = logging.getLogger(__name__)

SessionStatus = Literal[
    "created", "running", "awaiting_human", "completed", "failed", "cancelled",
    "interrupted",
]
SESSION_STATUSES: tuple[str, ...] = (
    "created", "running", "awaiting_human", "completed", "failed", "cancelled",
    "interrupted",
)

# 执行段的状态（D6 spec §10 / #246）。规划完是 ``pending``；写词完成后等用户交视频是
# ``waiting_video``；交上视频、异步校验在跑（含失败待重试）是 ``validating``；通过是
# ``passed``。被拒的段回到 ``waiting_video``（换一段视频重交），**绝不落成 passed**
# 否则恢复会跳过它（spec §8）。
SEGMENT_STATUS_PENDING = "pending"
SEGMENT_STATUS_WAITING_VIDEO = "waiting_video"
SEGMENT_STATUS_VALIDATING = "validating"
SEGMENT_STATUS_PASSED = "passed"
SEGMENT_STATUSES: tuple[str, ...] = (
    SEGMENT_STATUS_PENDING,
    SEGMENT_STATUS_WAITING_VIDEO,
    SEGMENT_STATUS_VALIDATING,
    SEGMENT_STATUS_PASSED,
)

# 旧向导状态 → 工作台状态。历史会话全部是 completed；未完成的旧会话（用户还在
# 向导里续接的那些）对 API 也是 legacy，映射只是给列表/详情一个可读的状态，
# **不承诺它们能被 advance**——legacy 标记才是那个判据。
_LEGACY_STATUS = {
    "completed": "completed",
    "awaiting_frames": "awaiting_human",
    "stage1_running": "interrupted",
    "segmented_running": "interrupted",
    "ref_segments_running": "interrupted",
    "director_segments_running": "interrupted",
}

# 产物登记范围（D2 spec §10、D3 #222 §7、D6 §7）：登记表同时决定两件事——「哪些
# 名字算产物」与「某个名字按哪种形态读」。分成两张表各写一份时，改一处漏一处就会
# 让「按什么形态读」与「算不算产物」各说各话。
# 产物名字是契约的一部分：登记表、执行器写盘与用例都从这些常量取，不各写一份字面量
# （「守卫形态要从常量派生」——字面重抄在改名时会静默指到旧名字）。
# ``video-prompt.md`` 与下面两件摘要曾是阶段 2 交付三件套；整片组装出口随
# #410 全删后**已无当前生产者**（``api.jobs._execute_stage2`` 明说三件套不再产）。
# #436 票面字面为「旧整片登记常量删净」，与实现出入：三常量保留在册只作旧会话
# 兼容读路径（盘面已有旧文件仍可列清单、可读正文）；若在此摘登记，旧会话的最终
# 提示词与摘要会从清单消失、content 端点回 404。保留裁定由 #437 复审收口：
# 补退役守卫钉「三常量无当前生产者」（``tests/test_tombstone_retired_436.py`` 的
# ``test_retired_artifact_constants_have_no_current_producer``），复活即红。
# 新增生产者不许复活这三个名字——新口径是逐镜文件与段文件（见上 ``per_shot_prompt``）。
ARTIFACT_VIDEO_PROMPT = "video-prompt.md"
# 新主干逐镜产物（#406 / ADR 0045）：每镜一份 ``shots/shot-NN.md``，kind
# ``per_shot_prompt``。它不是 ``segment_prompt``（那是旧链整片机械拆段的执行段
# 词）：逐镜词是「先有镜头表、再逐镜写」的新链产物，同一会话目录里两种文件
# 靠 kind 分开，前端镜头表分区只认这一 kind。
PER_SHOT_PROMPT_KIND = "per_shot_prompt"
# 逐镜首帧词（base I2VA）：每镜一份 ``shots/firstframe-NN.md``，kind 与逐镜词分开——
# 产物分区要能一眼分清「丢进视频提示词框的逐镜词」与「拿去生图的首帧词」。
SHOT_FIRST_FRAME_PROMPT_KIND = "shot_first_frame_prompt"
SHOTS_DIRNAME = "shots"
_PER_SHOT_PROMPT_FILENAME = r"shot-\d{2}\.md"
_SHOT_FIRST_FRAME_PROMPT_FILENAME = r"firstframe-\d{2}\.md"


def shot_first_frame_prompt_name(position: int) -> str:
    """第 ``position`` 镜（1 起）的首帧生图词产物名（base I2VA 逐镜）。

    落盘与用例同取这一处：名字函数与登记正则各写一份时，改一处就会让产物清单里
    没有刚落的首帧词（同 ``per_shot_prompt_name`` 的纪律）。
    """
    return f"{SHOTS_DIRNAME}/firstframe-{position:02d}.md"


def per_shot_prompt_name(position: int) -> str:
    """第 ``position`` 镜（1 起）的逐镜词产物名（#406）。

    落盘（``api.jobs``）与用例都从这一处取名；正则模式与名字函数各写一份时，
    改一处就会让产物清单里没有刚落的词（同段词的纪律）。
    """
    return f"{SHOTS_DIRNAME}/shot-{position:02d}.md"
# 阶段 1 的中间产物（D4 spec §7）：剧本与分镜表每次阶段 1 完成都落；首/尾帧词只有
# 帧链会话（bundle 里真有那一帧）才落，两个文件同 kind ``frame_prompt``。
ARTIFACT_SCRIPT = "script.md"
ARTIFACT_SHOT_TABLE = "shot-table.md"
ARTIFACT_FIRST_FRAME_PROMPT = "first-frame-prompt.md"
ARTIFACT_LAST_FRAME_PROMPT = "last-frame-prompt.md"
# 阶段 2 的中文摘要两件：``video-prompt.md`` 的展示层提炼（向导与工作台共用同一格式）。
# 同 ``ARTIFACT_VIDEO_PROMPT`` 的兼容保留口径——当前管线不再产出，登记条目只保
# 旧盘面文件可列可读（#412）。
ARTIFACT_SUMMARY_MARKDOWN = "summary-zh.md"
ARTIFACT_SUMMARY_JSON = "summary-zh.json"
# 成片（D6 §9）：拼接成功后登记，仍是既有 ``video`` kind 与 ``video/mp4`` 媒体类型。
ARTIFACT_FINAL_FILM = "final.mp4"
# 整片注入卡（D7 §9 / #257）：进阶段 2 前的最后一件产物，只读接线清单。槽位名与
# 正本文件名只住在卡上——它是**给人照抄的**，绝不进任何一段的模型载荷。
ARTIFACT_INJECTION_CARD = "injection-card.md"
# 多参专属的两件只读清单（D7 §11 / #258）：拼接顺序卡是段序唯一依据，多参四列分镜表
# 是段内素材编号的对照表。两者都由规划阶段写出（与 CLI 同名同址），工作台只读。
ARTIFACT_CONCAT_ORDER_CARD = "segments/order-card.md"
ARTIFACT_REF_SHOT_TABLE = "segments/ref-shot-table.md"
# 导演台初始包（D8 §9 / #263）：唯一会写的二进制产物。它是**归档形态**——不能当
# ``<video>`` 播，但走同一条 content 端点、同一套单段 Range 语义（插件里也可能很大）。
# 登记成 ``application/zip`` 后自动进 ``ARTIFACT_MEDIA_TYPES``，端点不再认第二种形态。
ARTIFACT_DIRECTOR_PACK = "director/initial.mmxpack.zip"
# 交付归档（D8 §12.2 / #266）：最终包与成片记录。校验值 ``director/final.sha256``
# **不是**产物——它随最终包显示（spec §13），单独列一份只会让用户以为还有第三件要下载。
ARTIFACT_DIRECTOR_FINAL_PACK = "director/final.mmxpack.zip"
ARTIFACT_DIRECTOR_FINAL_FILM = "director/final-film.json"


@dataclass(frozen=True)
class ArtifactSpec:
    """一种产物的形态：``kind`` 进契约，``media_type`` 为空表示按文本读。"""

    kind: str
    media_type: str | None = None


# 固定名表：一个名字一条记录，「算不算产物」与「按什么形态读」从同一条取。
_FIXED_ARTIFACT_SPECS: dict[str, ArtifactSpec] = {
    ARTIFACT_VIDEO_PROMPT: ArtifactSpec("video_prompt"),
    ARTIFACT_SCRIPT: ArtifactSpec("script"),
    ARTIFACT_SHOT_TABLE: ArtifactSpec("shot_table"),
    ARTIFACT_FIRST_FRAME_PROMPT: ArtifactSpec("frame_prompt"),
    ARTIFACT_LAST_FRAME_PROMPT: ArtifactSpec("frame_prompt"),
    ARTIFACT_SUMMARY_MARKDOWN: ArtifactSpec("summary_markdown"),
    ARTIFACT_SUMMARY_JSON: ArtifactSpec("summary_json"),
    # 媒体产物：名字 → Content-Type。现有三件——成片 ``video/mp4``，导演台初始包与
    # 最终包 ``application/zip``（kind 分别是 ``video`` / ``director_pack`` /
    # ``director_final_pack``，产物分区要能分开「成片」「计划」「结论」）。
    ARTIFACT_FINAL_FILM: ArtifactSpec("video", "video/mp4"),
    # 注入卡是纯文本接线清单（1 MiB 上限与其余文本产物同一条口径）。
    ARTIFACT_INJECTION_CARD: ArtifactSpec("injection_card"),
    # 多参两件只读清单（D7 §11 / #258）：都是规划阶段一次写定的文本，没有写作入口。
    ARTIFACT_CONCAT_ORDER_CARD: ArtifactSpec("concat_order_card"),
    ARTIFACT_REF_SHOT_TABLE: ArtifactSpec("ref_shot_table"),
    # 导演台初始包（D8 §9 / #263）：归档形态，与成片共用 Range 语义。
    ARTIFACT_DIRECTOR_PACK: ArtifactSpec("director_pack", "application/zip"),
    # 交付两件（D8 §12.2 / #266）：最终包是归档、成片记录是纯文本。前者与初始包
    # 同一种读法（下载），但 kind 不同——产物分区要能分开「计划」与「结论」。
    ARTIFACT_DIRECTOR_FINAL_PACK: ArtifactSpec(
        "director_final_pack", "application/zip"),
    ARTIFACT_DIRECTOR_FINAL_FILM: ArtifactSpec("director_final_film"),
}

# 模式产物（D6 §7 / D7 §10）：每段一份。base 写 ``segments/shot-NN.md``，ref 写
# ``segments/segment-NN.md``——**两条模式并列**（不是改名，路线决定产物名），同一种
# kind ``segment_prompt``：读者只关心「这是第 N 段的提示词」，名字里带路线名。
# ``segments/`` 下的其他文件（``plan.json``、``shot-ledger.jsonl``）不在这条模式里。
SEGMENT_PROMPT_KIND = "segment_prompt"
SEGMENTS_DIRNAME = "segments"
_SEGMENT_PROMPT_FILENAME = r"(?:shot|segment)-\d{2}\.md"
_SEGMENT_PROMPT_SPEC = ArtifactSpec(SEGMENT_PROMPT_KIND)
# 导演台段词（D8 §8.2 / #262）：逐段 ``director/segment-NN.md``，与 base/ref 的
# ``segments/`` 目录并列。它不是 ``segment_prompt``：两条路线的段词同时出现在同一个
# 会话目录里时，按 kind 就能分开（产物分区与前端能力判据都靠它）。
DIRECTOR_DIRNAME = "director"
DIRECTOR_SEGMENT_PROMPT_KIND = "director_segment_prompt"
_DIRECTOR_SEGMENT_PROMPT_FILENAME = r"segment-\d{2}\.md"
# 逐段操作简报（D8 §8.5 / #263）：可复制文本，与段词同号、同目录。它不是段词：
# 前后端要能按 kind 把「照着在导演台里点」的清单与「丢进提示词框」的正文分开。
DIRECTOR_BRIEFING_KIND = "director_briefing"
_DIRECTOR_BRIEFING_FILENAME = r"briefing-\d{2}\.md"
# 按需词（D8 §8.3 / #264）：切镜段的首帧词与运镜/收尾段的尾帧词，逐段一份、与段号
# 同号。两者 kind 分开：产物分区里「复制去生图」的用途不同（首帧 vs 终点图变换）。
DIRECTOR_FIRST_FRAME_PROMPT_KIND = "director_first_frame_prompt"
_DIRECTOR_FIRST_FRAME_PROMPT_FILENAME = r"firstframe-\d{2}\.md"
DIRECTOR_TAILFRAME_PROMPT_KIND = "director_tailframe_prompt"
_DIRECTOR_TAILFRAME_PROMPT_FILENAME = r"tailframe-\d{2}\.md"


def director_segment_prompt_name(position: int) -> str:
    """第 ``position`` 段（1 起）的导演台段词产物名（与 CLI 落点同名同形）。"""
    return f"{DIRECTOR_DIRNAME}/segment-{position:02d}.md"


def director_briefing_name(position: int) -> str:
    """第 ``position`` 段（1 起）的导演台操作简报产物名。"""
    return f"{DIRECTOR_DIRNAME}/briefing-{position:02d}.md"


def director_first_frame_prompt_name(position: int) -> str:
    """第 ``position`` 段的段首帧词产物名（与 ``firstframe.py`` 落点同名同形）。"""
    return f"{DIRECTOR_DIRNAME}/firstframe-{position:02d}.md"


def director_tailframe_prompt_name(position: int) -> str:
    """第 ``position`` 段的尾帧词产物名（与 ``tailframe.py`` 落点同名同形）。"""
    return f"{DIRECTOR_DIRNAME}/tailframe-{position:02d}.md"

# 资产图词（D7 §7）：素材循环里每件参考素材一份 ``assets/picture-NN.md``，与台账
# 图片编号同号。改词重出**覆盖**同一份文件——历史靠台账轮次与待办决议表达。
ASSET_PROMPT_KIND = "asset_prompt"
# 名字函数与登记模式从同一份位宽常量拼（同 ``bridge_frame_name`` 的纪律）：各写一份
# 格式串时，改了一处就会让「清单里有、读的时候说没有」。
_ASSET_PROMPT_NUMBER_DIGITS = 2
_ASSET_PROMPT_FILENAME = rf"picture-\d{{{_ASSET_PROMPT_NUMBER_DIGITS}}}\.md"
_ASSET_PROMPT_SPEC = ArtifactSpec(ASSET_PROMPT_KIND)
# 段级注入卡（D7 §9 / #257）：每段一份 ``segments/injection-card-NN.md``，与段词同号。
# 段循环没跑到该段时没有这份文件——页面按产物存在与否显示，不做空卡。
SEGMENT_INJECTION_CARD_KIND = "segment_injection_card"
_SEGMENT_INJECTION_CARD_FILENAME = r"injection-card-\d{2}\.md"
_SEGMENT_INJECTION_CARD_SPEC = ArtifactSpec(SEGMENT_INJECTION_CARD_KIND)
# 桥接帧（D6 §7 / #277）：上一段视频剥出的尾帧落在这里，登记成 ``image/png`` 产物后
# 清单、内容端点、Range 与下载全部由既有机制获得，段卡片按段号来取。
# **名字里的段号是剥帧段号**：它同时是第 NN 段的尾帧与第 NN+1 段的起点图，前端第 N
# 段取 N−1 那张。CLI 历史布局（会话根 ``bridge_frames/``）不在这条模式里，老会话
# 的产物清单因此不变。
BRIDGE_FRAME_KIND = "bridge_frame"
BRIDGE_FRAMES_DIRNAME = "bridge_frames"
_BRIDGE_FRAMES_PATH = f"{SEGMENTS_DIRNAME}/{BRIDGE_FRAMES_DIRNAME}"
# 落盘命名与登记模式共用前后缀与段号位宽：名字函数与正则都从这几个常量拼，改一处
# 两边一起动。各写一份格式串时，改了一处就会让「清单里有、读的时候说没有」。
_BRIDGE_FRAME_PREFIX = "shot-"
_BRIDGE_FRAME_SUFFIX = "-start.png"
_BRIDGE_FRAME_DIGITS = 2
_BRIDGE_FRAME_SPEC = ArtifactSpec(BRIDGE_FRAME_KIND, "image/png")


def bridge_frame_name(segment_number: int) -> str:
    """第 ``segment_number`` 段尾帧的桥接帧产物名（同时是第 +1 段的起点图）。

    落盘（``jobs._execute_segment_validation``）与用例都从这一处取名；
    「登记模式」与「写到哪个名字」各写一遍时，产物清单里就会没有刚落的图。
    """
    return (
        f"{_BRIDGE_FRAMES_PATH}/"
        f"{_BRIDGE_FRAME_PREFIX}"
        f"{segment_number:0{_BRIDGE_FRAME_DIGITS}d}"
        f"{_BRIDGE_FRAME_SUFFIX}"
    )


_BRIDGE_FRAME_FILENAME = (
    re.escape(_BRIDGE_FRAME_PREFIX)
    + rf"\d{{{_BRIDGE_FRAME_DIGITS}}}"
    + re.escape(_BRIDGE_FRAME_SUFFIX))
# 目录名与文件名模式分开存：解析（名字 → 规格）与扫描（去哪个目录找）都从这一份
# 取；写死在两处时，改一处就会让「清单里有、读取说没有」。
#
# ``assets/`` 同时是上传素材的落点与资产图词的落点：素材正本是
# ``<16 位内容哈希>.<扩展名>``（``_resolved_asset_file`` 只认这一种），与
# ``picture-NN.md`` 不会互相认领——两边各自按自己的命名规则判定。
ASSETS_DIRNAME = "assets"
_PATTERN_ARTIFACT_SPECS: tuple[tuple[str, str, ArtifactSpec], ...] = (
    # 新主干逐镜词先于段词注册（#406）：``shots/`` 与 ``segments/`` 是两个目录，
    # 模式不重叠，顺序只为可读性——逐镜文件排在段词前面是因为新链在旧链之前
    # 被人看见（镜头表分区在产物分区里排在分段之前）。
    (SHOTS_DIRNAME, _PER_SHOT_PROMPT_FILENAME,
     ArtifactSpec(PER_SHOT_PROMPT_KIND)),
    # 逐镜首帧词与逐镜词同目录、不同 kind：base I2VA 每镜各一份首帧生图提示词。
    (SHOTS_DIRNAME, _SHOT_FIRST_FRAME_PROMPT_FILENAME,
     ArtifactSpec(SHOT_FIRST_FRAME_PROMPT_KIND)),
    (SEGMENTS_DIRNAME, _SEGMENT_PROMPT_FILENAME, _SEGMENT_PROMPT_SPEC),
    (SEGMENTS_DIRNAME, _SEGMENT_INJECTION_CARD_FILENAME, _SEGMENT_INJECTION_CARD_SPEC),
    # 桥接帧（#277）：目录在 ``segments/`` 之下，命名规则与 ``bridge_frame_name``
    # 共用同一份前后缀常量；同目录下的其他文件（``notes.txt``）不算产物。
    (_BRIDGE_FRAMES_PATH, _BRIDGE_FRAME_FILENAME, _BRIDGE_FRAME_SPEC),
    (ASSETS_DIRNAME, _ASSET_PROMPT_FILENAME, _ASSET_PROMPT_SPEC),
    # 导演台段词（#262）：``director/plan.json`` 不在这条模式里，所以它不是产物。
    (DIRECTOR_DIRNAME, _DIRECTOR_SEGMENT_PROMPT_FILENAME,
     ArtifactSpec(DIRECTOR_SEGMENT_PROMPT_KIND)),
    # 导演台逐段简报（#263）：同一个 ``director/`` 目录，文本形态。
    (DIRECTOR_DIRNAME, _DIRECTOR_BRIEFING_FILENAME,
     ArtifactSpec(DIRECTOR_BRIEFING_KIND)),
    # 导演台按需词（#264）：首帧词与尾帧词各一种 kind，产物分区按 kind 分开读。
    (DIRECTOR_DIRNAME, _DIRECTOR_FIRST_FRAME_PROMPT_FILENAME,
     ArtifactSpec(DIRECTOR_FIRST_FRAME_PROMPT_KIND)),
    (DIRECTOR_DIRNAME, _DIRECTOR_TAILFRAME_PROMPT_FILENAME,
     ArtifactSpec(DIRECTOR_TAILFRAME_PROMPT_KIND)),
)


def segment_injection_card_name(position: int) -> str:
    """第 ``position`` 段（1 起）的段级注入卡产物名（与 CLI 落点同名同形）。

    写入口与用例都从这一处取名：「算不算产物」的模式与「写到哪个名字」各写一遍
    时，改一处就会让产物清单里没有刚写的卡。
    """
    return f"{SEGMENTS_DIRNAME}/injection-card-{position:02d}.md"


def asset_prompt_name(number: int) -> str:
    """第 ``number`` 件的资产图词产物名（``assets/picture-NN.md``，与台账同号）。"""
    digits = _ASSET_PROMPT_NUMBER_DIGITS
    return f"{ASSETS_DIRNAME}/picture-{int(number):0{digits}d}.md"


def parse_asset_prompt(text: str) -> str:
    """从资产图词产物正文取回词本体（头部是给人看的标签，不参与校对与改写）。

    头部固定四行 + 一个空行。找不到分隔行时整篇当词——那时产物是旧形态，宁可多带
    一段标签也不要丢掉词。读的写的是同一份格式：渲染在 ``api.jobs``，解析住这里，
    因为工作台的详情读取（恢复动作的差异判定）也要用同一条规则。
    """
    _head, separator, body = str(text).partition("\n\n")
    return body if separator else str(text)


def artifact_spec(name: str) -> ArtifactSpec | None:
    """``name`` → 产物规格；不在登记范围内返回 ``None``。

    「算不算产物」「按文本还是媒体读」「清单从哪来」三个判断都走这一个函数，
    调用点不再各抄一份白名单字面量。
    """
    fixed = _FIXED_ARTIFACT_SPECS.get(name)
    if fixed is not None:
        return fixed
    directory, _, filename = name.rpartition("/")
    for dirname, filename_pattern, spec in _PATTERN_ARTIFACT_SPECS:
        if directory == dirname and re.fullmatch(filename_pattern, filename):
            return spec
    return None


def _text_spec(name: str) -> ArtifactSpec | None:
    """文本形态的规格；媒体产物与登记范围外的名字都返回 ``None``。"""
    spec = artifact_spec(name)
    return spec if spec is not None and spec.media_type is None else None


def _media_spec(name: str) -> ArtifactSpec | None:
    """媒体形态的规格；文本产物与登记范围外的名字都返回 ``None``。"""
    spec = artifact_spec(name)
    return spec if spec is not None and spec.media_type is not None else None


# 媒体表保留给路由的契约声明（``ARTIFACT_MEDIA_TYPES.values()``）：数据仍只有上面
# 那两张表，这里只是按形态筛一遍。固定名与模式产物都要进（#277）：漏掉模式产物时
# 桥接帧的 ``image/png`` 不会出现在内容端点的契约里，前端拿到的类型声明就少一档。
# 模式条目的键是「目录/文件名模式」，只用于取值与诊断，不参与名字解析。
ARTIFACT_MEDIA_TYPES: dict[str, str] = {
    name: spec.media_type for name, spec in _FIXED_ARTIFACT_SPECS.items()
    if spec.media_type is not None
}
ARTIFACT_MEDIA_TYPES.update({
    f"{dirname}/{filename_pattern}": spec.media_type
    for dirname, filename_pattern, spec in _PATTERN_ARTIFACT_SPECS
    if spec.media_type is not None
})

# 文本内容读取的上限（spec §10）：1 MiB，超出回 413 artifact_too_large。
ARTIFACT_MAX_BYTES = 1024 * 1024

# ---------------------------------------------------------------------------
# 上传素材（D3-2，#222 §5）
# ---------------------------------------------------------------------------
# ``ASSETS_DIRNAME`` 在产物登记表那一节声明（它是资产图词的目录，也是素材落点）。
# 临时文件的固定前缀：崩溃残留靠它认出来（启动清理只删这一种）。
ASSET_TMP_PREFIX = ".tmp-"
# 上传的读块大小。它同时是「边写边判」的粒度：一次最多多读一块就能发现超限，
# 不会出现「先把 512 MiB 读完再判」。
ASSET_CHUNK_BYTES = 64 * 1024
# 嗅探窗口。spec §5.2 写的是「前 16 字节」——PNG / JPEG / WebP / WAV / MP3 / MP4 的
# 魔数在这个窗口里就够。EBML 不够：WebM 与 Matroska 共用同一个 4 字节头，判据是后面的
# DocType（``webm`` / ``matroska``，通常落在第 24–40 字节）。所以窗口取 64，
# 前 16 字节就能定的格式行为不变。
ASSET_SNIFF_BYTES = 64
ASSET_NAME_MAX_CHARS = 120

# 支持的类型与各自上限（#222 §5.2）。按类型分开是因为视频本来就比图片大两个数量级：
# 一个统一上限要么拦不住图，要么把短视频也卡死。
ASSET_KIND_LIMITS: dict[str, int] = {
    "image": 20 * 1024 * 1024,
    "video": 512 * 1024 * 1024,
    "audio": 64 * 1024 * 1024,
    # 导演包（D8 §9.2 / #263）：包里装的是媒体，上限与视频同档。
    "zip": 512 * 1024 * 1024,
}

# 落盘扩展名 → (kind, 规范化格式)。嗅探与目录扫描共用这一张表：两处各写一份
# 「哪些扩展名算图片/视频/音频」时，改一处就会让列表与上传各说各话。
# ``jpg``/``jpeg`` 是同一个格式的两个写法，落盘一律取 ``jpg``。
_ASSET_FORMATS: dict[str, tuple[str, str]] = {
    "png": ("image", "png"),
    "jpg": ("image", "jpeg"),
    "jpeg": ("image", "jpeg"),
    "webp": ("image", "webp"),
    "mp4": ("video", "mp4"),
    "webm": ("video", "webm"),
    "wav": ("audio", "wav"),
    "mp3": ("audio", "mp3"),
    # 导演包（D8 §9.2）：上传侧只用来收「最终包」，本票不真正解包业务包。
    "zip": ("zip", "zip"),
}

# 规范化格式 → Content-Type。媒体读取端点与它自己的契约共用这一张表：端点按磁盘上
# 的扩展名给 Content-Type，契约里列出的可选类型也从这里派生，两处不会各说各话。
_FORMAT_MEDIA_TYPES: dict[str, str] = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "zip": "application/zip",
}
# 扩展名 → Content-Type：从 ``_ASSET_FORMATS`` **现算**，不给新扩展名留一条静默漏判
# 的路（加了扩展名却忘了媒体类型，这里当场 KeyError）。
ASSET_MEDIA_TYPES: dict[str, str] = {
    ext: _FORMAT_MEDIA_TYPES[fmt] for ext, (_kind, fmt) in _ASSET_FORMATS.items()
}

# ISO 基础媒体文件（MP4）的 major brand 白名单（``ftyp`` 盒第 8–12 字节）。
# 只认 ``ftyp`` 盒子不够：QuickTime（``qt  ``）、HEIC（``heic``/``mif1``）与 MP4 用
# 同一个盒子结构，前者不在 §5.2 白名单里、后者根本是图片——只判盒子会让它们以
# ``kind=video`` 落成 ``.mp4``（复审实测）。名单取常见封装器的输出。
_MP4_BRANDS = frozenset({
    b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"iso8", b"iso9",
    b"mp41", b"mp42", b"M4V ", b"M4A ", b"avc1", b"dash", b"MSNV", b"f4v ",
})

# 素材标识里的内容哈希前缀长度（#222 §5.4）。两条正则与 ``store_asset`` 截前缀都从
# 它派生——字面重抄三份的话，改宽度会静默漏改一处。
ASSET_HASH_CHARS = 16

# 素材文件名形如 ``<sha256 前 16 位>.<已知扩展名>``。``.tmp-*`` 不匹配这个形状；
# 边车 ``<hash>.json`` 形状上匹配，但扩展名不在 ``_ASSET_FORMATS`` 里，同样落选——
# 「残片/边车不出现在列表里」由这两条判据共同保证，不需要额外的排除清单。
_ASSET_NAME_RE = re.compile(
    rf"^(?P<hash>[0-9a-f]{{{ASSET_HASH_CHARS}}})\.(?P<ext>[a-z0-9]+)$")
# 素材标识的第二段：只有内容哈希前缀、没有扩展名（#222 §5.4）。扩展名是落盘形态，
# 不是标识的一部分——客户端拿列表里的 ``asset_id`` 就能拼出媒体 URL。
_ASSET_ID_RE = re.compile(rf"^[0-9a-f]{{{ASSET_HASH_CHARS}}}$")

_GEN_RE = re.compile(r"^GEN(\d+)$")
_IDEMPOTENCY_CAPACITY = 50


class WorkbenchError(Exception):
    """工作台领域错误；HTTP 层据此构造 problem+json。"""

    status_code = 500
    code = "workbench_error"


class SessionNotFound(WorkbenchError):
    status_code = 404
    code = "session_not_found"


class SessionLegacy(WorkbenchError):
    status_code = 409
    code = "session_legacy"


class SessionBusy(WorkbenchError):
    status_code = 409
    code = "session_busy"


class SessionCompleted(WorkbenchError):
    status_code = 409
    code = "session_completed"


class ActionItemPending(WorkbenchError):
    status_code = 409
    code = "action_item_pending"


class ActionItemNotFound(WorkbenchError):
    """待办不存在，或不属于 URL 里那个会话（两种情况不回不同码，避免泄漏他会话的 id）。"""

    status_code = 404
    code = "action_item_not_found"


class ActionItemResolved(WorkbenchError):
    status_code = 409
    code = "action_item_resolved"


class QCBlocked(WorkbenchError):
    """新主干检查点上 approve 时撞上 QC 阻断项（#407）：不论分数拦截。

    与 ``FrameInvalid``（422，载荷形态错）分开：这里载荷没错、是判据不放行，
    错误文案要逐条点名哪一镜、哪一项，人才能提修改意见而不是被一句
    「不合规」挡在门外。
    """

    status_code = 422
    code = "qc_blocked"


class IdempotencyConflict(WorkbenchError):
    status_code = 409
    code = "idempotency_conflict"


class JobNotFound(WorkbenchError):
    status_code = 404
    code = "job_not_found"


class JobNotRunning(WorkbenchError):
    status_code = 409
    code = "job_not_running"


class RetryNodeNotInChain(WorkbenchError):
    """「从此节点重试」点名了一个不在本会话所选链上的节点（#417）。

    单独一码而不是折进通用的 session_busy：链外节点多半是旧会话、跨链恢复或
    前端发来过期节点名——与同 #418 的 ``RESUME_UNKNOWN_NODE`` 同一条纪律：
    静默从头跑会把整条链的 LLM 调用重付一遍且无人察觉，只能点名拒绝。
    会话状态保持不变（不产生新任务），用户可以改选真实落点再点。
    """

    status_code = 409
    code = "retry_node_not_in_chain"


class ArtifactNotFound(WorkbenchError):
    """产物不存在、标识越界，或名字不在登记范围内。

    这几种情况不回不同码：越界与不存在若能区分，就等于泄漏登记根之外是否真有文件。
    """

    status_code = 404
    code = "artifact_not_found"


class ArtifactTooLarge(WorkbenchError):
    status_code = 413
    code = "artifact_too_large"


class UploadInvalid(WorkbenchError):
    """multipart 结构不对（不是表单、没有 ``file`` 字段、边界坏掉）。

    与 FastAPI 的 422 分开：422 说的是「字段值不合法」，这里说的是「请求根本不是
    一份能读的上传」——前端对这两种的处理不同（补字段 vs 改发送方式）。
    """

    status_code = 400
    code = "upload_invalid"


class UnsupportedMediaType(WorkbenchError):
    """魔数不在白名单（含「声明的扩展名与字节不符」）。

    判定只认字节（#222 §5.2）：用户文件名只作显示名。声明的扩展名若是**已知格式**却
    与嗅探结果不符，同样按 415 拒绝——文件名与内容互相矛盾时不猜哪一个是真的。
    """

    status_code = 415
    code = "unsupported_media_type"


class AssetTooLarge(WorkbenchError):
    status_code = 413
    code = "asset_too_large"


class AssetNotFound(WorkbenchError):
    """素材不存在、标识越界，或不是素材命名形态（#222 §8 / §10）。

    三种情况同码：能区分「越界」与「不存在」就等于泄漏登记根之外是否真有文件。
    """

    status_code = 404
    code = "asset_not_found"


class AssetLocked(WorkbenchError):
    """禁止在素材循环之外增删参考素材（D7 spec §4.3 / #279 位置锁 / #282）。

    判据从**时间锁**（起跑即锁死）改成**位置锁**（只许往当前待办那一件交）：起跑后
    仍然能交图，但只能交给素材循环正等着的那一件。原判据的意图没变——不许事后推翻
    已经写好的资产图词；变的是表达方式：循环里交图本是流程的一部分，拦的是「换一件
    来交」。**撤销登记**（``delete_asset``）仍按时间锁：派生集合由流程定，删掉一行
    就与阶段 1 写下的清单对不上。base 会话不受这条约束——帧提交上传走同一个端点。
    """

    status_code = 409
    code = "asset_locked"


class AssetReopenUnsupported(WorkbenchError):
    """这个路线／这个时刻不能「换一张图」（#282）。

    分开一码是为了让前端说得出**为什么**点不动：路线不对（导演台 r2v）、或素材循环
    已经结束（注入卡与段都在下游用掉了那份快照，那属于另一个粗动作）。
    """

    status_code = 409
    code = "asset_reopen_unsupported"


class AssetNotReopenable(WorkbenchError):
    """这一行没有可换的图：已放弃、或还没交过（#282）。

    与「循环已结束」分开：前者的出路是改流程（换不了），后者的出路是换一句话
    （这一件已经放弃，或还没轮到），前端要能分得开。
    """

    status_code = 409
    code = "asset_not_reopenable"


class AssetReplaceUnsupported(WorkbenchError):
    """素材替换这个动作在这一条路线／这个时刻不成立（#434）。

    与「换一张图」（``asset_reopen_unsupported``，循环内的打回）分码：替换是循环
    之外的粗动作——它要改台账正本、作废引用段并强制重打导演包，前端要分得开
    「这条路线没有素材替换」与「循环没走完去素材卡上换图」。**成功路径的失败
    文案由替换服务自己点名**：这件素材叫什么、废了哪几段、引用集与作废集的
    差在哪一段——错误体只承载码，用户看的句子全部来自服务层。
    """

    status_code = 409
    code = "asset_replace_unsupported"


class AssetNameInvalid(WorkbenchError):
    """ref 登记的语义名超长、会话内重复，或 base 会话带了语义名（D7 §4.2）。

    缺失**不**是触发条件：带 ``name`` 才算登记，不带就是普通素材（素材图与段视频
    回交走这条）。「必填」是前端上传框的界面规则，不是 API 规则。
    spec §13 的错误码表没给「语义名」单独一码（票面把这一条留给实现定），这里用
    ``asset_name_invalid``：它只描述「这个名字不能用」，与容量、类型、不存在分开。
    """

    status_code = 422
    code = "asset_name_invalid"


class AssetDuplicate(WorkbenchError):
    """同一份内容已经登记在台账里（D7 §4.2）。

    ref 不沿用 base 的「同内容返回同一份」：台账按语义名逐件计数，一份内容对应两条
    登记会让容量、编号与素材循环的件号同时说谎。
    """

    status_code = 422
    code = "asset_duplicate"


class RefCapacityExceeded(WorkbenchError):
    """参考素材超出官方 9/3/3/12 上限（D7 spec §8 / §13）。

    422 是同步闸门：上传时立刻拒，不留到跑起来才炸。超过哪一档由
    ``ref_capacity.check_reference_capacity`` 的文案点名，这里只换错误码——数字与
    文案都不在本模块再抄一份。
    """

    status_code = 422
    code = "ref_capacity_exceeded"


class RouteMismatch(WorkbenchError):
    """用一条路线的专属动作操作另一条路线的会话（D7 spec §13）。"""

    status_code = 409
    code = "route_mismatch"


class SegmentResubmitUnsupported(WorkbenchError):
    """base 会话请求「换一段」（D7 spec §5.5 / #258）。

    base 中途换段会断掉第 N+1 段的帧锚（ADR 0023:34-38），是结构性禁止而非产品选择，
    所以不开这条边——不是「暂不支持」，是这条路线上它永远不该发生。
    """

    status_code = 409
    code = "segment_resubmit_unsupported"


class SegmentNotFound(WorkbenchError):
    """会话里没有这个段号的执行段（#258 换段端点）。"""

    status_code = 404
    code = "segment_not_found"


class SegmentNotPassed(WorkbenchError):
    """只有 ``passed`` 的段能换一段（#258）：其它状态本来就在等重交或在校验中。"""

    status_code = 409
    code = "segment_not_passed"


class CacheOutOfRoot(WorkbenchError):
    """级联要删的路径解析后跑出了配置根（#265）。

    ``cascade_rerun`` 的越界判据（符号链接把段文件指到别处、缓存目录本身是链接）
    在接线层翻成这个稳定码：**一个文件都没删**是这条错误的语义，不能只当一句文案。
    """

    status_code = 400
    code = "cache_out_of_root"


class FrameInvalid(WorkbenchError):
    """帧槽引用无效（D4 spec §9 / §12）。

    与素材读取的 404 分开：这里回 422 且**不区分**「不存在」与「非本会话」——
    帧提交是写操作，回 404 会让人拿错误码去探测别人会话里有哪些素材。D7 §13 的
    ``asset_not_found`` 只覆盖 ref 素材循环（§6.3），不改这条已验收的路线契约。
    """

    status_code = 422
    code = "frame_invalid"


class SegmentVideoInvalid(WorkbenchError):
    """段视频回交无效（D6 spec §8 / §12）：段号不符、素材非本会话、非 mp4、技术档不合格。

    与 ``FrameInvalid`` 分开是一个**稳定错误码**（``segment_video_invalid``）：前端要把
    「本段视频不合格，重交一段」与「帧槽填错」这两种出路区分开。同码覆盖多种原因，
    具体原因进 ``detail`` 文案。
    """

    status_code = 422
    code = "segment_video_invalid"


class VideoUnreadable(WorkbenchError):
    """段视频读不出帧数（D8 §5.6 / #264）：容器坏了、不是能解码的视频。

    与 ``frame_mismatch`` 分开是**可证层的要求**：读不出是设备/文件问题，不是
    「贴错了段」。判 0 帧会把两者混成同一句话（``cache.actual_frames`` 的同一取舍）。
    """

    status_code = 422
    code = "video_unreadable"


class FrameMismatch(WorkbenchError):
    """帧数判不过（D8 §10 / #264）：这不是本段成片，或差得超出容差。

    判据只有 ``companion.judge_video_evidence`` 一份；这里只把结论翻成稳定错误码，
    文案原样带走（它已经点名该怎么做）。
    """

    status_code = 422
    code = "frame_mismatch"


class AssetImageInvalid(WorkbenchError):
    """素材图回交无效（D7 spec §6.3）：件号不符、素材非本会话、非图片、载荷错配。

    本会话里**不存在**的那一件不归这个码，按 §13 回 404 ``asset_not_found``。
    错误码 ``asset_image_invalid`` 是票面留给实现定的一格（spec §13 没单列）。它与
    ``frame_invalid`` 分开，是因为前端的出路不同：帧槽填错要重选槽位，素材图不合格
    要重新生成一张再交。
    """

    status_code = 422
    code = "asset_image_invalid"


class AssetExtraInvalid(WorkbenchError):
    """补交待办的回交无效（#279 §补交口 / #284）：载荷错配、或交的那件不是视频/音频。

    与 ``asset_image_invalid`` 分开是前端出路不同：素材图不合格要重新生成一张，
    补交的视频/音频不合格要换一份文件或改语义名。容量超限不归这里——那是
    ``ref_capacity_exceeded``，因为它点名的是「哪一档超了」而不是「这份文件不对」。
    """

    status_code = 422
    code = "asset_extra_invalid"


class AspectMismatchUnconfirmed(WorkbenchError):
    """开场首帧比例不符且用户没有显式确认（D8 spec §7.2 / §15）。

    与上传时的 422 分开：用户可能就是要有意用这个比例（CLI 里也是「回车继续」），
    所以这里**收下**上传，只在决议这一步要求一个明确的 ``confirm_aspect_mismatch``。
    """

    status_code = 409
    code = "aspect_mismatch_unconfirmed"


class ImageSwapUnsupported(WorkbenchError):
    """换图这个动作在这一条路线／这个时刻不成立（#431 fl2v 三档／#429 i2v 两档）。

    与 ``asset_replace_unsupported`` 分开：素材替换改的是参考素材台账正本，这里改
    的是某个帧槽的图片（开场首帧／某段首帧图／某段尾帧图／全片终帧图），前端的出路完全不同——
    「只有对应模式有帧槽可换」与「会话还在跑」要能分开说。槽不存在（该段没有对应
    帧槽）回 ``frame_invalid`` 的 422：那是这张图放错了位置，不是路线错配。
    """

    status_code = 409
    code = "image_swap_unsupported"


class StartImageRequired(WorkbenchError):
    """导演台 i2v/fl2v 没有开场首帧就起跑（D8 spec §7.3 / §15）。

    i2v 的每一段都必须有源图（插件 ``gen_timeline.py:304-310``），缺了会在导入后
    直接抛 ``Segment #N has no source image``——所以闸门放在起跑之前，不是打包期。
    """

    status_code = 409
    code = "start_image_required"


class StorageUnavailable(WorkbenchError):
    """素材落盘失败（磁盘满、只读目录）。请求本身没错，是这台机器的存储不行。"""

    status_code = 507
    code = "storage_unavailable"


class ArchiveInvalid(WorkbenchError):
    """导演包（或任何 zip）不可信：缺件、包内路径越界、符号链接、不是合法 ZIP。

    D8 spec §9.2 把「绝对路径 / ``..`` / 符号链接」列为**一律拒绝**：包来自用户
    或外部工具，解包路径绝不能让包内文字决定。与「上传类型不对」分开一码，是因为
    前端的出路不同（换一份包 vs 换一种文件）。
    """

    status_code = 422
    code = "archive_invalid"


class FinalFilmMismatch(WorkbenchError):
    """成片宽高与画布不符（D8 §12.3 / #266）：交付停在归档之前。

    判据不是这里写的——它来自 ``director.aspect_flow.final_film_verdict``（CLI 交付
    也是同一份）。这个类只把「判不过」翻成稳定错误码；文案逐字来自判据，已经给了
    期望/实际两个数与来源。
    """

    status_code = 422
    code = "final_film_mismatch"


# ---------------------------------------------------------------------------
# 事件流（D2 spec §5.3 / §8，ADR 0032）
# ---------------------------------------------------------------------------
EVENTS_FILENAME = "events.jsonl"

# 十种闭合类型（spec §8）。**闭合**指写入侧：不在表里的类型一律拒绝，加字段可以、
# 改语义不行。新增类型要连 spec 与前端生成客户端一起改，不能在某条调用路径上偷偷加。
EVENT_TYPES: tuple[str, ...] = (
    "session.created",
    "job.started",
    "job.progress",
    "job.succeeded",
    "job.failed",
    "job.cancelled",
    "job.interrupted",
    "action_item.created",
    "action_item.resolved",
    "artifact.created",
)

# 进度事件的取值从步骤机常量派生：阶段与状态各有一份声明，这里重抄一遍就会在
# 步骤机改名时静默放过错值（本仓「守卫形态要从常量派生」）。
_PROGRESS_STAGES = frozenset(step_machine.STEPS)
# 进度状态：前两态是既有取值；后三态是本票（#416）补的信号——失败、条件跳过与
# 等待检查点。事件类型仍闭合（仍是 ``job.progress``），只扩这一个字段的取值，
# 与 DECISIONS 加新决议值同一形态。六态里的「未开始」不是事件：它由前端按清单
# 里「没有状态记录」现推，写进事件流只会多一条永远不需要的信号。
_PROGRESS_STATUSES = frozenset({
    "started", "done", "failed", "skipped", "waiting_checkpoint"})
_SUCCEEDED_NEXT = frozenset(
    # ``running`` 自 D6 起合法：阶段 2 成功接上后续任务时不落 completed（现行 ref
    # 接分段规划任务、导演台接打包任务；旧链「base 长片 >10 秒挂分段」已随
    # #410/#435 退役，legacy #445 核查），会话仍是 running（事件类型不变，只是
    # 同一事件多一个合法去向）。
    {step_machine.STATUS_AWAITING_HUMAN, step_machine.STATUS_COMPLETED,
     step_machine.STATUS_RUNNING})
_DECISIONS = frozenset({
    step_machine.DECISION_APPROVE,
    step_machine.DECISION_REVISE,
    # 帧提交决议（D4 §9）：事件类型不变，只是同一事件多一个合法的 decision 取值。
    step_machine.DECISION_SUBMIT_FRAMES,
    # 段视频回交决议（D6 §8）：同上，只多一个取值。
    step_machine.DECISION_SUBMIT_VIDEO,
    # 素材图交回决议（D7 §6.3）：同上。
    step_machine.DECISION_SUBMIT_IMAGE,
    # 校对不通过的两条出路（#288）：默认的「改词强化原意再掷」与原词再掷。
    step_machine.DECISION_REWORD_REROLL,
    step_machine.DECISION_REROLL,
    # 四选的另外两条（#289）：按图改文案与明知故犯保留原描述。后两条让这一件定稿。
    step_machine.DECISION_ACCEPT_IMAGE_FACTS,
    step_machine.DECISION_KEEP_DESCRIPTION,
    # 把被旧逻辑改坏的词救回阶段 1 原文（#291）：第五个决议值，仍走同一条 resolve。
    step_machine.DECISION_RESTORE_PROMPT,
    # 素材循环里的第二种决议（#279 §循环的边界动作 / #282）：放弃这一件。
    step_machine.DECISION_ABANDON_ASSET,
    # 补交口的两种决议（#279 §补交口 / #284）：交完了，或者明确「没有，就这样」。
    step_machine.DECISION_SUBMIT_EXTRAS,
    step_machine.DECISION_NO_EXTRAS,
    # 导演台开场首帧决议（D8 §5.6）：唯一显式声明的 decision 取值。
    step_machine.DECISION_SUBMIT_START_IMAGE,
    # 切镜段段首图决议（D8 §5.6 / #264）：逐段的图槽，同样显式声明。
    step_machine.DECISION_SUBMIT_SEGMENT_IMAGE,
    # 交付归档决议（D8 §12 / #266）：整片成片与最终包一起交回。
    step_machine.DECISION_SUBMIT_DELIVERY,
})


class UnknownEventType(ValueError):
    """写入了一个不在闭合集合里的事件类型（编程错误，不是用户输入错误）。"""


class InvalidEventPayload(ValueError):
    """事件 payload 缺少该类型的必需字段，或取值不在声明的范围内。"""


def _require_str(payload: dict[str, Any], key: str) -> None:
    if not isinstance(payload.get(key), str):
        raise InvalidEventPayload(f"事件 payload 缺字符串字段 {key!r}：{payload!r}")


def _require_choice(payload: dict[str, Any], key: str, allowed: frozenset[str]) -> None:
    value = payload.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise InvalidEventPayload(
            f"事件 payload 的 {key!r} 必须是 {sorted(allowed)} 之一：{value!r}")


def _validate_progress(payload: dict[str, Any]) -> None:
    _require_choice(payload, "stage", _PROGRESS_STAGES)
    _require_str(payload, "node")
    _require_choice(payload, "status", _PROGRESS_STATUSES)
    elapsed = payload.get("elapsed_ms")
    if elapsed is not None and (type(elapsed) is not int or elapsed < 0):
        raise InvalidEventPayload(f"事件的 elapsed_ms 必须是非负整数：{elapsed!r}")
    # 节点序号与应跑总数（#416）：序号 1 起、总数 ≥1，序号不得越过分母。`type is int`
    # 挡掉 ``True == 1`` 这类假整数——布尔混进计数会让分母静默错一位。
    node_index = payload.get("node_index")
    node_total = payload.get("node_total")
    if node_index is not None and (type(node_index) is not int or node_index < 1):
        raise InvalidEventPayload(f"事件的 node_index 必须是 ≥1 的整数：{node_index!r}")
    if node_total is not None and (type(node_total) is not int or node_total < 1):
        raise InvalidEventPayload(f"事件的 node_total 必须是 ≥1 的整数：{node_total!r}")
    if node_index is not None and node_total is not None and node_index > node_total:
        raise InvalidEventPayload(
            f"事件的 node_index 不能大于 node_total：{node_index} > {node_total}")
    # 图外步（素材循环）只报状态、不报节点序号与总数（#423）：件数由台账在展示层
    # 现算，塞进 node_total 就污染节点百分比的分母。拒绝点钉在写入校验这一层——
    # 事件根本不许落盘，比折叠层「不接住」更早（发射点误带键在写入即响）。
    from .node_manifest import build_node_manifest

    node_code = payload.get("node")
    if isinstance(node_code, str) and (
        type(node_index) is int or type(node_total) is int
    ):
        off_chain_codes = {
            spec.code for spec in build_node_manifest() if spec.chain == "asset"
        }
        if node_code in off_chain_codes:
            raise InvalidEventPayload(
                f"素材循环等图外步的进度事件不许带 node_index/node_total："
                f"node={node_code!r} node_index={node_index!r} node_total={node_total!r}")


def _no_required_fields(_payload: dict[str, Any]) -> None:
    return None


def apply_progress_events(
    nodes: Sequence[dict[str, Any]], total: int, events: Sequence[Event],
) -> tuple[list[dict[str, Any]], int]:
    """把一批事件折进进度完成态集合（``(节点状态表, 应跑总数)``）。

    写入侧（``mutate`` / ``record_events``）与重放侧（``_replay_snapshot``）共用这
    一处折叠，避免两份口径：``job.progress`` 按节点名 upsert 状态（首次出现定次序，
    重复事件只改状态），``node_total`` 取最近一次带值的事件。同一批事件重放两次与
    一次结果相同（upsert、绝对赋值），幂等靠这两点而不是「只写一次」的调用方纪律。

    **``job.started`` 不再清零（#437 retro 修正）**：原口径「开新一次跑就清空」把
    「一次会话」误当成「一个 job」——现实里一个会话跨十几个 job（阶段 1 → 检查点
    续跑 → 素材循环 → 阶段 2 → 段循环 → 交付），每个续段 job 一启动就把前面已跑完
    的节点全抹成「未开始」：用户 2026-12-19 实跑 r2v 时，终审卡上只剩「续段执行
    已完成」、节点进度显示 `1/0 · 0%`（证据截图
    ``output/verify-workbench/20261219-director-r2v/evidence/
    review-mainstream_prompt_review-approve-fac44328-before.png``）。改为跨 job 累计：
    同一节点重跑时 ``started`` 覆盖旧 ``done``，状态永远是最新一次。此外
    ``job.started`` 到达时把还挂着 ``waiting_checkpoint`` 的格子改记为 ``done``——
    下一步能开跑说明那张检查点卡已裁定放行，节点本身的活早就干完了。
    """
    updated: list[dict[str, Any]] = [dict(entry) for entry in nodes]
    result_total = int(total)
    for event in events:
        if event.type == "job.started":
            for entry in updated:
                if entry.get("state") == "waiting_checkpoint":
                    entry["state"] = "done"
            continue
        if event.type != "job.progress":
            continue
        payload = event.payload
        code = payload.get("node")
        state = payload.get("status")
        if not isinstance(code, str) or not code or state not in _PROGRESS_STATUSES:
            continue
        for entry in updated:
            if entry.get("code") == code:
                entry["state"] = state
                break
        else:
            updated.append({"code": code, "state": state})
        emitted_total = payload.get("node_total")
        if type(emitted_total) is int and emitted_total >= 1:
            result_total = emitted_total
    return updated, result_total


def _validate_failed(payload: dict[str, Any]) -> None:
    _require_str(payload, "code")
    _require_str(payload, "detail")


# 待办载荷里「在等第几段 / 第几件 / 为什么被拒」的键（D7-1 / spec §14）：校验与重放
# 共用这一份。各抄一份字面量时，将来加键漏一处不会报错——重放读不到就等于没写，
# 恢复后的待办静默少一项（「守卫形态要从常量派生」）。
_ACTION_ITEM_INDEX_KEYS: tuple[str, ...] = ("segment_index", "asset_index")
_ACTION_ITEM_REASON_KEY = "reason"
# 一个待办收两件素材的槽位（D8 §7.1）：键与 ``ActionItemOut`` 同形，创建与决议两条
# 事件的校验、重放都从这一份常量派生——抄两份时加第三个槽位就会静默丢。
_ACTION_ITEM_ASSET_KEYS: tuple[str, ...] = ("start_asset_id", "end_asset_id")
# 交付归档的两个素材槽（D8 §12 / #266）：成片 mp4 与最终包 zip。它们与上一行的图槽
# 分开声明，是因为重放侧的处理不同——图槽在两个事件（created/resolved）上都补，
# 交付槽只在 resolved 上补（待办创建时用户还没交）。两份键表都不许手抄。
_ACTION_ITEM_DELIVERY_KEYS: tuple[str, ...] = ("video_asset_id", "pack_asset_id")
# 校对结论的结构化形态（#288）：偏差 ``aspect/prompt_quote/observed`` 与补漏
# ``aspect/fact``。改词作业按它驱动，**不从渲染后的 ``reason`` 文本反解析**。
_ACTION_ITEM_PROOFREAD_KEY = "proofread"
_ACTION_ITEM_PROOFREAD_DEVIATION_KEYS: tuple[str, ...] = (
    "aspect", "prompt_quote", "observed")
_ACTION_ITEM_PROOFREAD_OMISSION_KEYS: tuple[str, ...] = ("aspect", "fact")
# 校对结论附带的读图模型名（#292）：只出现在素材校对那两种事件上（不通过的重开卡、
# 通过后的补报告）。它随事件走，快照落后时靠重放补回来——否则刷新后「读图模型」那一行
# 会静默变成「未知」，把「没记」和「没读到」混成同一件事。
_ACTION_ITEM_PROOFREAD_KEYS: tuple[str, ...] = ("vision_model",)
_ACTION_ITEM_PAYLOAD_KEYS: tuple[str, ...] = (
    *_ACTION_ITEM_INDEX_KEYS, _ACTION_ITEM_REASON_KEY, *_ACTION_ITEM_ASSET_KEYS,
    *_ACTION_ITEM_DELIVERY_KEYS, *_ACTION_ITEM_PROOFREAD_KEYS,
    _ACTION_ITEM_PROOFREAD_KEY)


def _validate_action_item_created(payload: dict[str, Any]) -> None:
    _require_str(payload, "item_id")
    _require_str(payload, "kind")
    # 待办载荷（D7-1 / spec §14）：段号与素材件号是「在等第几段 / 第几件」的唯一
    # 依据，出现时必须是 1 起的整数（``type is int`` 挡掉 ``True == 1``）。不出现
    # 是允许的——旧会话的事件只有 item_id + kind，仍要能重放（AC4）。
    for key in _ACTION_ITEM_INDEX_KEYS:
        value = payload.get(key)
        if value is not None and (type(value) is not int or value < 1):
            raise InvalidEventPayload(
                f"事件 payload 的 {key!r} 必须是 ≥1 的整数：{value!r}")
    reason = payload.get(_ACTION_ITEM_REASON_KEY)
    if reason is not None and not isinstance(reason, str):
        raise InvalidEventPayload(
            f"事件 payload 的 {_ACTION_ITEM_REASON_KEY!r} 必须是字符串：{reason!r}")
    _validate_action_item_string_keys(payload, _ACTION_ITEM_ASSET_KEYS)
    _validate_action_item_string_keys(payload, _ACTION_ITEM_DELIVERY_KEYS)
    _validate_action_item_string_keys(payload, _ACTION_ITEM_PROOFREAD_KEYS)
    _validate_proofread_conclusion(payload.get(_ACTION_ITEM_PROOFREAD_KEY))


def _validate_proofread_conclusion(value: Any) -> None:
    """待办载荷里的结构化校对结论（#288）：偏差与补漏两张清单，字段必须是字符串。

    出现才校验：旧会话的 ``action_item.created`` 没有这个键，重放时要照旧能建出待办。
    不认识的**顶层**键放行（``vision_model`` 由 #292 并列声明，走另一条字符串校验）；
    条目里的键则按声明取——拼错的键会让改词作业读到空串，那是「静默改错方向」。
    """
    if value is None:
        return
    if not isinstance(value, dict):
        raise InvalidEventPayload(
            f"事件 payload 的 {_ACTION_ITEM_PROOFREAD_KEY!r} 必须是对象：{value!r}")
    for list_key, keys in (
            ("deviations", _ACTION_ITEM_PROOFREAD_DEVIATION_KEYS),
            ("omissions", _ACTION_ITEM_PROOFREAD_OMISSION_KEYS)):
        rows = value.get(list_key)
        if not isinstance(rows, list):
            raise InvalidEventPayload(
                f"校对结论的 {list_key!r} 必须是列表：{rows!r}")
        for row in rows:
            if not isinstance(row, dict):
                raise InvalidEventPayload(f"校对结论的 {list_key!r} 条目必须是对象：{row!r}")
            for key in keys:
                if not isinstance(row.get(key), str):
                    raise InvalidEventPayload(
                        f"校对结论的 {list_key!r} 条目缺字符串字段 {key!r}：{row!r}")


def _validate_action_item_string_keys(
    payload: dict[str, Any], keys: tuple[str, ...],
) -> None:
    """素材槽标识出现时必须是字符串（D8 §7.1 / §12）：半截值会在读详情时炸。

    图槽与交付槽形状相同、只是键表不同，合并成一个按**键名列表**参数化的校验。键表
    仍是模块级常量（``_ACTION_ITEM_ASSET_KEYS`` / ``_ACTION_ITEM_DELIVERY_KEYS``），
    这里只收一份，不重抄。交付槽只在决议事件里出现（创建时用户还没交），但校验放在
    共用位置：两张事件的形状随时可能被人扩展成「创建时就带候选」，那时这里已经咬得住。
    """
    for key in keys:
        value = payload.get(key)
        if value is not None and not isinstance(value, str):
            raise InvalidEventPayload(
                f"事件 payload 的 {key!r} 必须是字符串：{value!r}")


def _validate_action_item_resolved(payload: dict[str, Any]) -> None:
    _require_str(payload, "item_id")
    _require_choice(payload, "decision", _DECISIONS)
    # 决议事件也可能带图槽（导演台开场首帧）：与创建事件同一份校验。
    _validate_action_item_string_keys(payload, _ACTION_ITEM_ASSET_KEYS)
    # 交付槽（成片/最终包）只在这条事件上出现，同样要挡住半截值；读图模型名随
    # 「补报告」也走这条事件（#292）。
    _validate_action_item_string_keys(payload, _ACTION_ITEM_DELIVERY_KEYS)
    _validate_action_item_string_keys(payload, _ACTION_ITEM_PROOFREAD_KEYS)
    # 补报告（#287）：素材校对定稿后，补漏清单随同一条事件回写进已决议的卡片。
    # 出现时必须是字符串——重放侧会把它原样放进待办的 ``reason``。
    reason = payload.get(_ACTION_ITEM_REASON_KEY)
    if reason is not None and not isinstance(reason, str):
        raise InvalidEventPayload(
            f"事件 payload 的 {_ACTION_ITEM_REASON_KEY!r} 必须是字符串：{reason!r}")
    # 修订载荷是可选的加字段（D4 spec §7）：写了就必须是 [{layer, text}, …]，
    # 否则重放时 ``ActionItemOut`` 会拿半截字典去建模型并在**读详情**时报错。
    revisions = payload.get("revisions")
    if revisions is None:
        return
    if not isinstance(revisions, list):
        raise InvalidEventPayload(f"事件的 revisions 必须是列表：{revisions!r}")
    for entry in revisions:
        if not isinstance(entry, dict):
            raise InvalidEventPayload(f"修订条目必须是字典：{entry!r}")
        _require_str(entry, "layer")
        _require_str(entry, "text")


def _validate_artifact_created(payload: dict[str, Any]) -> None:
    _require_str(payload, "artifact_id")
    _require_str(payload, "kind")
    _require_str(payload, "name")


_PAYLOAD_RULES: dict[str, Callable[[dict[str, Any]], None]] = {
    "session.created": lambda payload: _require_str(payload, "status"),
    "job.started": lambda payload: _require_str(payload, "kind"),
    "job.progress": _validate_progress,
    "job.succeeded": lambda payload: _require_choice(
        payload, "next", _SUCCEEDED_NEXT),
    "job.failed": _validate_failed,
    "job.cancelled": lambda payload: _require_str(payload, "at_node"),
    "job.interrupted": _no_required_fields,
    "action_item.created": _validate_action_item_created,
    "action_item.resolved": _validate_action_item_resolved,
    "artifact.created": _validate_artifact_created,
}


@dataclass(frozen=True)
class EventDraft:
    """待写入的一条事件；``seq`` 由 :class:`EventLog` 在会话锁内分配。"""

    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    job_id: str | None = None


@dataclass(frozen=True)
class Event:
    """已落盘的一条事件（包封见 spec §8）。"""

    seq: int
    type: str
    at: str
    session_id: str
    payload: dict[str, Any]
    job_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "seq": self.seq,
            "type": self.type,
            "at": self.at,
            "session_id": self.session_id,
        }
        if self.job_id is not None:
            body["job_id"] = self.job_id
        body["payload"] = self.payload
        return body

    def sse_frame(self) -> str:
        """SSE 帧：``id`` / ``event`` / ``data`` 三行加一个空行（spec §8）。"""
        return (f"id: {self.seq}\nevent: {self.type}\n"
                f"data: {json.dumps(self.to_dict(), ensure_ascii=False)}\n\n")


class EventLog:
    """``<会话目录>/events.jsonl`` 的只追加读写面。

    **序号分配必须在会话锁内**——``last_seq`` 与随后的写入之间若别人插进来，
    两条事件会拿到同一个号（D2-AC11）。本类自己不加锁：调用方是
    ``WorkbenchSessionStore``，它持有每会话一把 ``threading.Lock``。
    """

    def __init__(self, directory: str | Path, session_id: str = "") -> None:
        self.directory = Path(directory)
        self.session_id = session_id

    @property
    def path(self) -> Path:
        return self.directory / EVENTS_FILENAME

    def append(self, drafts: Sequence[EventDraft]) -> list[Event]:
        """按顺序追加一组事件并返回带 seq 的落盘结果；空列表不触碰文件。"""
        if not drafts:
            return []
        for draft in drafts:
            if draft.type not in EVENT_TYPES:
                raise UnknownEventType(
                    f"不是闭合集合里的事件类型：{draft.type!r}；"
                    f"可用类型：{', '.join(EVENT_TYPES)}")
            _PAYLOAD_RULES[draft.type](draft.payload)
        seq = self.last_seq()
        # 崩溃可能把最后一行写了一半：它从未落进快照，续写前先截掉，否则新事件会
        # 粘在残行后面，读回时整行作废（崩在这条事件上的序号被复用是正确的）。
        self._drop_torn_tail()
        at = datetime.now(timezone.utc).isoformat()
        events = [
            Event(seq=seq + offset, type=draft.type, at=at,
                  session_id=self.session_id, payload=dict(draft.payload),
                  job_id=draft.job_id)
            for offset, draft in enumerate(drafts, start=1)
        ]
        text = "".join(
            json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
            for event in events)
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return events

    def read(self, *, after_seq: int = 0) -> list[Event]:
        return [event for event in self._read_all() if event.seq > after_seq]

    def latest_of_type(self, event_type: str, *, up_to_seq: int) -> Event | None:
        """``seq <= up_to_seq`` 里最后一条指定类型的事件；没有则 ``None``。

        新订阅要恢复「游标那一刻的当前节点」：只回放序号更大的事件时，刷新后
        ``job.progress`` 全落在游标之前，前端就没有节点可显示（#271）。
        """
        if event_type not in EVENT_TYPES:
            raise UnknownEventType(f"不是闭合集合里的事件类型：{event_type!r}")
        matches = [event for event in self._read_all()
                   if event.type == event_type and event.seq <= up_to_seq]
        return matches[-1] if matches else None

    def last_seq(self) -> int:
        events = self._read_all()
        return events[-1].seq if events else 0

    def _read_all(self) -> list[Event]:
        if not self.path.is_file():
            return []
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("事件文件读不出来，按空流处理：%s（%s）", self.path, exc)
            return []
        events: list[Event] = []
        previous = 0
        for number, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                seq = item["seq"]
                if type(seq) is not int:
                    raise TypeError(f"seq 不是整数：{seq!r}")
                event = Event(
                    seq=seq,
                    type=str(item["type"]),
                    at=str(item["at"]),
                    session_id=str(item["session_id"]),
                    payload=dict(item.get("payload") or {}),
                    job_id=item.get("job_id"),
                )
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                # 半截行只可能来自「写事件」那一刻被强杀；它没有落进任何快照，
                # 跳过即可。真正的损坏（序号回退）在下面大声报错。
                logger.warning("事件文件第 %d 行无法解析，已跳过：%s（%s）",
                               number, self.path, exc)
                continue
            if event.seq <= previous:
                raise ValueError(
                    f"事件序号不单调：{self.path} 第 {number} 行 seq={event.seq}，"
                    f"上一行是 {previous}")
            previous = event.seq
            events.append(event)
        return events

    def _drop_torn_tail(self) -> None:
        if not self.path.is_file():
            return
        data = self.path.read_bytes()
        if not data or data.endswith(b"\n"):
            return
        with self.path.open("r+b") as handle:
            handle.truncate(data.rfind(b"\n") + 1)


def _replay_event_job(jobs: list[dict[str, Any]], event: Event,
                      updates: dict[str, Any]) -> None:
    """把一条 job 事件的结论并回快照的 job 摘要（按 ``job_id`` 覆盖）。"""
    if event.job_id is None:
        return
    for item in jobs:
        if item.get("job_id") == event.job_id:
            item.update(updates)
            return
    jobs.append({
        "job_id": event.job_id, "kind": "advance", "status": "",
        "started_at": "", "finished_at": "", "error_code": None,
        "cancelled_at_node": None, "cancel_requested": False, **updates,
    })


def _replay_interrupted(jobs: list[dict[str, Any]], event: Event) -> None:
    """``job.interrupted`` 的 payload 是空的：命中的任务由事件上的 ``job_id`` 指名，
    没有 ``job_id``（启动对账不认识具体任务）时按「所有 running」收。"""
    for item in jobs:
        if event.job_id is not None and item.get("job_id") != event.job_id:
            continue
        if item.get("status") == "running":
            item.update({"status": step_machine.STATUS_INTERRUPTED,
                         "finished_at": event.at})


def _replay_snapshot(
    session: SessionState, events: Sequence[Event],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]],
           list[dict[str, Any]], int]:
    """由事件流推出快照里被它们覆盖的字段（spec §5.3 的「重放补齐」）。

    ``job.progress`` 也重放：完成态集合是快照字段（#416），崩在「事件已写、快照还没
    写」之间时，下一次读取要把这些节点状态按事件补回来，不能只留一条「还在跑」。
    ``artifact.created`` 是空操作——产物清单由 ``_artifacts`` 现扫目录得到，
    多记一份就是同一件事两处口径。

    幂等靠两点：待办按 ``item_id`` 去重、其余字段一律**绝对赋值**而非累加。同一批
    事件重放两次与一次的结果相同，所以「重复加载」不会长出第二条待办。
    """
    status = session.status
    jobs = [dict(item) for item in session.jobs]
    action_items = [dict(item) for item in session.action_items]
    progress_nodes, progress_total = apply_progress_events(
        session.progress_nodes, session.progress_total, events)
    for event in events:
        payload = event.payload
        if event.type == "session.created":
            status = str(payload["status"])
        elif event.type == "job.started":
            status = step_machine.STATUS_RUNNING
            # kind 也要跟着事件走：``pack`` 与 ``segment`` 混在默认值 ``advance`` 里，
            # 快照丢失后重放出来的任务列表就分不清「跑了三分钟那条是什么」（#263）。
            started: dict[str, Any] = {"status": step_machine.STATUS_RUNNING,
                                       "started_at": event.at}
            if isinstance(payload.get("kind"), str):
                started["kind"] = payload["kind"]
            _replay_event_job(jobs, event, started)
        elif event.type == "job.progress":
            status = step_machine.STATUS_RUNNING
        elif event.type == "job.succeeded":
            status = str(payload["next"])
            _replay_event_job(jobs, event, {"status": "succeeded",
                                            "finished_at": event.at})
        elif event.type == "job.failed":
            status = step_machine.STATUS_FAILED
            _replay_event_job(jobs, event, {"status": "failed",
                                            "finished_at": event.at,
                                            "error_code": payload["code"]})
        elif event.type == "job.cancelled":
            status = step_machine.STATUS_CANCELLED
            _replay_event_job(jobs, event, {
                "status": "cancelled", "finished_at": event.at,
                "cancelled_at_node": payload["at_node"] or None,
                "cancel_requested": True})
        elif event.type == "job.interrupted":
            status = step_machine.STATUS_INTERRUPTED
            _replay_interrupted(jobs, event)
        elif event.type == "action_item.created":
            if not any(item.get("item_id") == payload["item_id"]
                       for item in action_items):
                created: dict[str, Any] = {
                    "item_id": payload["item_id"], "kind": payload["kind"],
                    "status": "pending", "created_at": event.at,
                    "resolved_at": "", "decision": None,
                }
                # 决议所需的载荷随事件走（D7-1 / spec §14）：段号/件号/被拒原因在
                # 快照补齐后仍要说得出「在等第几段 / 第几件」。旧会话没有这些键，
                # 保持缺省而不是补一个看似有值的零。键表与校验共用一份常量。
                for key in _ACTION_ITEM_PAYLOAD_KEYS:
                    if key in payload:
                        created[key] = payload[key]
                action_items.append(created)
        elif event.type == "action_item.resolved":
            revisions = payload.get("revisions")
            for item in action_items:
                if item.get("item_id") == payload["item_id"]:
                    # 同一件可能再落一条「补报告」的决议事件（#287：校对定稿后把
                    # 补漏清单写进刚决议那张卡）。已决议的卡片不重记决议时间——
                    # 它记的是人按下那一刻，补报告不是第二次决议。
                    already_resolved = item.get("status") == "resolved"
                    update: dict[str, Any] = {
                        "status": "resolved",
                        "decision": payload["decision"],
                        # 修订历史只从这条事件补（D4 spec §7）：快照落后时
                        # 也要能回显用户当时说了什么。
                        "revisions": (
                            [dict(entry) for entry in revisions]
                            if isinstance(revisions, list) else [])}
                    if not already_resolved:
                        update["resolved_at"] = event.at
                    if isinstance(payload.get(_ACTION_ITEM_REASON_KEY), str):
                        update[_ACTION_ITEM_REASON_KEY] = payload[_ACTION_ITEM_REASON_KEY]
                    item.update(update)
                    # 图槽标识（D8 §7.1）：一个待办收两张图，重放要把两个槽都补回来。
                    for key in _ACTION_ITEM_ASSET_KEYS:
                        if isinstance(payload.get(key), str):
                            item[key] = payload[key]
                    # 交付素材槽（D8 §12 / #266）：崩在「已决议、未完成」之间时，
                    # 续跑要靠重放把两个素材 id 拿回来（job 从快照读它们）。
                    for key in _ACTION_ITEM_DELIVERY_KEYS:
                        if isinstance(payload.get(key), str):
                            item[key] = payload[key]
                    # 读图模型名（#292）：通过后的「补报告」只带 reason 与它，重放要
                    # 把它补回去，否则刷新一次「读图模型」那行就退回「未知」。
                    for key in _ACTION_ITEM_PROOFREAD_KEYS:
                        if isinstance(payload.get(key), str):
                            item[key] = payload[key]
        # artifact.created：产物清单从目录现扫（_artifacts），没有快照字段要补。
    return (status, jobs, action_items, progress_nodes, progress_total)


class RefOut(BaseModel):
    """素材台账摘要（D7 spec §12）：语义名 / 官方三型 / 同类编号 / 素材标识。

    这里回显的是**台账**（会话状态），不是上传目录的现扫结果；两者语义不同
    （``SessionDetail.assets`` 仍是目录现扫）。``asset_id`` 用来把摘要接到缩略图与
    媒体读取上。**没有本地路径字段**：工作台的素材只能走上传接口（spec §4.1）。
    """

    name: str
    kind: str
    number: int
    asset_id: str
    # 每一行走到哪一步（#279 台账四态）与来路：素材分区要能显示「待办 / 已定稿 /
    # 已放弃」，而「已被放弃、顺序还在后面的件」在待办列表里根本不存在——前端拿待办
    # 反推不出来，只能由台账直接回显。``source`` 让「流程派生」与「用户上传」不必靠
    # ``mode`` 反推。
    status: str = ""
    source: str = ""
    # 生图档位（#292）：``image_model`` 是键（``qwen`` / ``moss`` / ``z_image``），
    # ``image_model_label`` 是显示名。**显示名只在这里渲染一次**（映射住
    # ``image_config.IMAGE_MODEL_LABELS``）：卡片与素材分区都读这一个字段，前端不许
    # 再抄一份名字表——那样改一档的称呼就会只在其中一处生效。
    # 用 ``None`` 缺省（不是空串，同 ``ActionItemOut`` 的图槽口径）：旧台账行没有这个
    # 键，``None`` 说的是「没有记录」，界面显示「未知」而不编造；也让契约里保持可选。
    image_model: str | None = None
    image_model_label: str | None = None


class VideoOutputOut(BaseModel):
    ratio: str
    megapixels: float
    multiple: int


class FilmSizeOut(BaseModel):
    """成片尺寸的**推导声明值**（#367 / spec #363 US9）。

    它**不是**实测值（CONTEXT「视频输出」：跑出来那条视频的真实宽高以节点为准），
    也不是用户直接填的尺寸——两条路线各有一份既有推导函数，这里只是把它们的结果
    投影给概览页：

    - ``film_aspect``（导演台）：``director.film_canvas.film_size_for`` 的成片画幅，
      即向导唯一问一次的答案；旧会话没有这一问时（``film_size`` 整个为 ``None``，
      不是这里）本行不出。
    - ``video_output``（base／ref）：注入卡那份「声明优先、画布推导」定案
      （``injection_card.resolve_video_output``）；``canvas`` 是推导源画布，显式声明
      三元组时为空，``notes`` 是推导过程的说破行（比例档回退、面积夹档）。

    ``source`` 让前端按路线换口径文案，而不是在前端再判一次路线；值本身**只由**
    这两份函数算出来（票面 AC：用例直接调该函数比对，前端不另算一遍）。
    """

    width: int
    height: int
    source: Literal["film_aspect", "video_output"]
    canvas: list[int] | None = None
    notes: list[str] = Field(default_factory=list)


class BriefOut(BaseModel):
    mode: str
    variant: str
    director_mode: str = ""
    # 导演台三个打包参数（D8 §4.2）：创建时问齐、落 Brief，详情页据此回显。空串＝
    # 不是导演台路线（非 director 带它们会在创建口被 422 拒掉）。
    director_node_id: str = ""
    director_cache_name: str = ""
    director_continuity_mode: str = ""
    duration: float
    style: str
    language: str
    plot: str
    clarifications: str = ""
    draft: str = ""
    canvases: dict[str, list[int]] = Field(default_factory=dict)
    # 画布行的**显示文本**（#367）：家族显示名只住 ``image_config`` 一份，前端不抄
    # 第二张对照表（``RefOut.image_model_label`` 同款口径：显示名只由服务端渲染一次）。
    # 空表＝没选画布——「未选，按各档默认」由前端照实说，这里不编一句假数据。
    canvas_lines: list[str] = Field(default_factory=list)
    video_output: VideoOutputOut | None = None
    refs: list[RefOut] = Field(default_factory=list)


class JobSummary(BaseModel):
    job_id: str
    kind: str = "advance"
    status: str
    started_at: str = ""
    finished_at: str = ""
    error_code: str | None = None
    cancelled_at_node: str | None = None
    # 取消是协作式的：请求后只打标记，job 要等当前节点跑完才进 cancelled。
    cancel_requested: bool = False
    # 给人看的结果/失败说明（#263）：打包 job 在这里带装配结论与节点该设的宽高，
    # 失败的 job 带已点名约束与段的那句话。其余任务留空——它不是事件流的替代品。
    detail: str = ""


class RevisionOut(BaseModel):
    """一条用户修订的对外回显：内部四档层次 + 意见原文（D4 spec §7）。

    历史从**待办列表**重建（决议事件带着当时的载荷），与 ``stage_state.user_revisions``
    是两本账：前者是「用户在这张闸门上说过什么」，后者带轮次与落地标记、只给重跑用。
    """

    layer: str
    text: str


class ProofreadDeviationOut(BaseModel):
    """一条结构化偏差（#288）：描述原文 ``prompt_quote`` 与图中实见 ``observed``。

    与 ``asset_proofread.Deviation`` 同形是**契约与领域件的两侧**，不是别名：领域件可以
    随判据演化，对外契约只承诺这三项。改词作业按它驱动，不从 ``reason`` 渲染文本反解析。
    """

    aspect: str = ""
    prompt_quote: str = ""
    observed: str = ""


class ProofreadOmissionOut(BaseModel):
    """一条结构化补漏（#288）：图里有 ``fact`` 而描述没有 ``aspect`` 那一项。"""

    aspect: str = ""
    fact: str = ""


class ProofreadConclusionOut(BaseModel):
    """校对结论的结构化形态（#288）：偏差与补漏两张清单。

    人读的报告仍是待办的 ``reason``；这里供「改词再掷」消费。读图模型名是待办上的
    并列字段 ``vision_model``（#292），不塞进这张清单——它是「谁给的结论」，不是
    结论本身。缺省空清单而不是 ``None``：一张没有偏差的结论是合法值。
    """

    deviations: list[ProofreadDeviationOut] = Field(default_factory=list)
    omissions: list[ProofreadOmissionOut] = Field(default_factory=list)


class ActionItemOut(BaseModel):
    item_id: str
    kind: str
    status: str
    created_at: str = ""
    resolved_at: str = ""
    decision: str | None = None
    # 决议时提交的「层次 + 意见」，按提交顺序原样回显；未决议与 approve 是空表。
    revisions: list[RevisionOut] = Field(default_factory=list)
    # 段视频待办的段号（1 起，与 segments[].index 同号，D6 §8「载荷带段号」）。其它
    # 待办类型为 None。resolve 用它判「段号与当前段是否一致」。
    segment_index: int | None = None
    # 素材循环待办的件号（1 起，与素材台账同号，D7 §6.3）。其它待办类型为 None。
    asset_index: int | None = None
    # 导演台开场首帧待办交回的两张素材（D8 §7.1）：**一个待办两个图槽**，首帧必填、
    # 全片尾帧可空。只记素材标识（与 ``asset_id`` 同形），不记路径。用 ``None`` 缺省
    # 而不是空串：这两个槽只属于一种待办，其余 kind 的待办**没有**它们；顺带让这个
    # 新增字段在契约里保持可选，存量客户端与夹具不必为无关 kind 补两个空键。
    start_asset_id: str | None = None
    end_asset_id: str | None = None
    # 交付归档的两个素材槽（D8 §12 / #266）：成片 mp4 与最终包 zip。只有
    # ``director_delivery`` 待办会填；用 ``None`` 缺省（同图槽的理由：它不是所有
    # kind 都有的字段，空串会让无关待办在契约里多长两个键）。
    video_asset_id: str | None = None
    pack_asset_id: str | None = None
    # 被拒原因/校对差异等给人看的文本：段循环被拒、素材校对不通过时填（D7 §6.3）。
    reason: str = ""
    # 校对结论的结构化形态（#288）：``reason`` 是给人读的报告，这里是给「改词再掷」
    # 消费的清单。只有素材校对不通过时随 ``action_item.created`` 一起写；
    # 旧会话没有这个键时保持 ``None``（不是空清单——「没校对过」与「校对过没偏差」是
    # 两件事，空清单会让改词作业误以为有一条可以照着改的清单）。
    proofread: ProofreadConclusionOut | None = None
    # 本次读图结论是哪个视觉模型给的（#292）：只出现在素材校对那两种卡上（不通过的
    # 重开卡、通过后的补报告）。用 ``None`` 缺省（同图槽口径）：其余待办没有这一项，
    # 也让契约里保持可选；``None`` ＝读图模型未知，界面照实说「未知」。
    vision_model: str | None = None
    # 恢复阶段 1 原文（#291）：只在「未定稿 ＋ 盘上词与原文不一致 ＋ 轮次账里没有这一件
    # 的记录」时由**详情读取**现算（见 ``asset_restore_candidate``），不写进快照——
    # 它是盘上事实的派生值，旧会话（快照里根本没有这两个键）也必须能拿到。
    # 用 ``None`` 缺省（同图槽口径）：不是所有待办都有这一项，也让契约里保持可选，
    # 存量客户端与夹具不必为无关 kind 补两个键。``restore_diff`` 是改前改后的统一 diff。
    restore_available: bool | None = None
    restore_diff: str | None = None


class SegmentAssetOut(BaseModel):
    """本段实际要喂进 ComfyUI 的那几张参考图（D7 §10 / #258）。

    ``number`` 是**段内重编号**后的 Picture 号（从 1 连续，段词正文里引用的就是它），
    ``original_number`` 是整片台账原号（溯源用）。界面**只读**：段内子集由系统算，
    没有任何手改入口——逐段手填等于把闭包算法搬到前端。
    """

    number: int
    name: str
    original_number: int = 0


def semantic_warning_of(row: Any) -> str:
    """段记录里的语义提示：新键优先，旧快照的 ``rejection_reason`` 只读（#270 / ADR 0039）。

    只读旧键、不写回；``SegmentOut`` 载入与导演台快照重建共用这一份映射，避免两处
    各写一条 ``or`` 链——空串新键配着残留旧键时，两条链会给出不同结论。
    """
    if not isinstance(row, Mapping):
        return ""
    if "semantic_warning" in row:
        return str(row.get("semantic_warning") or "")
    return str(row.get("rejection_reason") or "")


class SegmentOut(BaseModel):
    """长片的一个执行段（D6 spec §11）：规划完成后进会话快照，详情一次取到。

    ``index`` 是**1 起**的执行段号（与 ``segments/shot-NN.md`` 同号）；段状态在
    快照里，不靠 job 历史表达（``JOB_HISTORY_LIMIT`` 对 15 段偏紧）。
    """

    index: int
    start_s: int
    end_s: int
    # 覆盖的镜头号（1 起，与分镜表的 ``[Shot N]`` 同号）。
    shots_in_segment: list[int] = Field(default_factory=list)
    summary: str = ""
    end_hook: str = ""
    status: str = SEGMENT_STATUS_PENDING
    # 本段提示词产物与已回交视频素材：D6-2 起才会被填上。
    prompt_artifact_id: str = ""
    video_asset_id: str = ""
    # 段通过后给用户看的**语义提示**（#270 / ADR 0039）：计划末态 vs 实际尾帧的差异，
    # 或「语义检查未完成」。它不是闸门——有它段照样 `passed`，由人决定要不要重生成。
    semantic_warning: str = ""
    # 段内参考素材子集（D7 §10 / #258）：只有 ref 有，base 是空表；只读回显。
    assets: list[SegmentAssetOut] = Field(default_factory=list)
    # 导演台的帧执行契约（D8 §6.1）：**只加可选字段**，不另开第二套段模型。
    # base/ref 全部留空，前端按 ``segment_type`` 有没有值决定渲不渲染这一行。
    # ``start_frame`` / ``end_frame`` 是成片坐标（累计导出帧），``start_s`` /
    # ``end_s`` 仍是它们的向下截断——两套坐标同时给出，读的人不用自己除 24。
    start_frame: int | None = None
    end_frame: int | None = None
    declared_frames: int | None = None
    export_frames: int | None = None
    segment_type: str | None = None
    guided: bool | None = None
    give_images: list[str] = Field(default_factory=list)
    # 打包时段缓存核验删了本段的留痕（#396）：「第 N 段：打包时核验删除（原因…）」，
    # 由打包 job 写进快照行、段卡原样展示。它记的是「最近一次打包删除该段」这一**事实**，
    # 不是本轮标记：命中才写、从不清零，段重跑通过后缓存已是新指纹，留痕字面仍指
    # 上一次删除——用户需要知道它发生过（复审 S2）。空 = 从没有过删除留痕（或还没
    # 打包），不是静默跳过的同义词：没核验时详情层另有「未能核验段缓存」口径（打包
    # 报告），这里只承载删除事实。
    cache_notice: str = ""

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_rejection_reason(cls, data: Any) -> Any:
        """旧快照的 ``rejection_reason`` 读成 ``semantic_warning``（#270）。

        只读旧键、不写回：``model_dump`` 只产出新键，下一次落盘旧键自然消失。已有会话
        不会因为字段更名打不开，也不会把旧键重新写回快照。
        """
        if isinstance(data, dict) and "semantic_warning" not in data:
            legacy = semantic_warning_of(data)
            if legacy:
                data = {**data, "semantic_warning": legacy}
        return data


class ArtifactInfo(BaseModel):
    artifact_id: str
    kind: str
    name: str
    bytes: int
    created_at: str


@dataclass(frozen=True)
class MediaResource:
    """一份可读字节的磁盘文件及其缓存标识（#222 §6.1）。

    ``etag`` 由各来源自己给：素材的文件名**就是**内容哈希，成片则用「mtime+大小」
    ——为一次请求去哈希几百 MiB 的成片是拿磁盘换一个不会变的字符串。
    """

    path: Path
    media_type: str
    size: int
    mtime: float
    etag: str
    # 显示名（进 ``Content-Disposition``）；素材取边车里的名字，产物就是文件名。
    filename: str = ""


class Asset(BaseModel):
    """上传素材的对外形状（#222 §9）。``asset_id`` 与 ``artifact_id`` 同形：
    ``<session_id>/<sha256 前 16 位>``——路径参数按 ``{asset_id:path}`` 承接。

    ``number`` 只有 ref 上传（台账登记）才有值（D7 §12「返回编号与类型」）；base
    上传与目录现扫（列表/详情）为 ``None``。``kind`` 始终是**嗅探类型**
    （image/video/audio），台账里的官方三型（picture/video/audio）在 ``brief.refs``。
    """

    asset_id: str
    kind: str
    name: str
    bytes: int
    created_at: str
    number: int | None = None


class ProgressNodeOut(BaseModel):
    """一个进度节点的持久状态（#416）：代码名 + 六态之一。

    代码名与 ``GET /api/v1/pipeline-nodes`` 的 ``code`` 同源；带段号的步骤带 ``-NN``
    后缀（清单条目的 ``per_segment`` 为真）。前端按清单渲染，不在这一层翻译。
    """

    code: str
    state: str


class SessionProgressOut(BaseModel):
    """当前/最近一次跑的进度快照（#416）：应跑总数 + 逐节点完成态。

    空表＋总数 0 是合法的「还没开跑」（旧会话也读成这样）。前端拿它恢复完成态，
    不靠事件流补发「最近一条进度」猜——补发只有一条，跑过的节点会全丢。
    """

    total: int = 0
    nodes: list[ProgressNodeOut] = Field(default_factory=list)


class SessionSummary(BaseModel):
    session_id: str
    status: SessionStatus
    legacy: bool
    revision: int
    created_at: str
    updated_at: str
    plot: str
    mode: str
    variant: str


class SessionDetail(SessionSummary):
    brief: BriefOut
    last_event_seq: int
    # 成片尺寸的推导声明值（#367）：放在详情而不是 brief 上——它不是 brief 的语义
    # （brief 里已有两条路线的**原料**：``canvases`` 与 ``video_output``），而是
    # 「这次会话按那些原料会跑出多大」的派生回显，且与 ``director_notes`` 一样是
    # 读详情时现算的（不落快照、旧会话也能拿到）。``None`` 只有两种来由：导演台旧
    # 会话没有成片画幅答案，或 base／ref 的推导读不出（降级，见 ``_film_size``）。
    # 拿不出声明值就不编，界面照实说。
    film_size: FilmSizeOut | None = None
    # 进度完成态（#416）：来自快照字段，刷新后照旧可读；空表是「还没开跑」。
    progress: SessionProgressOut = Field(default_factory=SessionProgressOut)
    current_job: JobSummary | None = None
    jobs: list[JobSummary] = Field(default_factory=list)
    action_items: list[ActionItemOut] = Field(default_factory=list)
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    # 素材是目录现扫的结果，与产物同款（#222 §5.3）：不进快照、不占会话状态写入。
    assets: list[Asset] = Field(default_factory=list)
    # 长片的段列表（D6 spec §11）：来自快照字段，≤10 秒的会话是空表。
    segments: list[SegmentOut] = Field(default_factory=list)
    # 导演台的总长落位说明（D8 §6.1 / #262）：目标帧不可达时写「目标 / 实际 / 差」。
    # 由 ``director/plan.json`` 现读派生，不是会话状态里的一份副本（ADR 0025 的说明
    # 不落盘——读回的表不该带上一轮的措辞）；非导演台会话恒为空表。
    director_notes: list[str] = Field(default_factory=list)
    # 快照 state 的内部副本（D6 §5.4）：只给 ``mutate`` 的 mutator 在会话锁内读，
    # 让「读 state → 改 → 写回」不再绕开单写入者。用 PrivateAttr 而不是字段：
    # 它不进 JSON Schema、不跨 API 边界（D4 §7 的裁定，mutation
    # ``session_detail_leaks_stage_state`` 守着）。
    _stage_state: dict[str, Any] = PrivateAttr(default_factory=dict)

    def stage_state_snapshot(self) -> dict[str, Any]:
        """mutator 内读原始 state 的唯一入口；返回副本，改它不会写回。"""
        return dict(self._stage_state)

    # 素材台账的内部副本（D7 §6.4 同款理由）：素材循环的「在等第几件」只从台账推，
    # 而 mutator 拿到的是详情、不是会话文件。做成内部副本后，收尾写台账不必在锁内
    # 再读一次文件。同样用 PrivateAttr：台账不进 JSON Schema、不跨 API 边界
    # （对外只有 ``brief.refs`` 那份摘要）。
    _asset_ledger: list[dict[str, Any]] = PrivateAttr(default_factory=list)

    def asset_ledger_snapshot(self) -> list[dict[str, Any]]:
        """mutator 内读台账的唯一入口；返回逐条副本，改它不会写回。"""
        return [dict(entry) for entry in self._asset_ledger]


class SessionPage(BaseModel):
    items: list[SessionSummary]
    next_cursor: str | None = None


class IdempotencyRegistry:
    """``key → 响应`` 的最近 N 组登记表（spec §6）。

    每会话一份（``<会话目录>/.idempotency.json``），建会话用根目录下的一份。
    FIFO 淘汰：文件里仍保留插入顺序，超过容量就丢最老的键。
    """

    def __init__(self, path: Path, capacity: int = _IDEMPOTENCY_CAPACITY) -> None:
        self.path = Path(path)
        self.capacity = capacity

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # 登记表坏了不等于请求该失败；但也不能静默——丢掉它意味着幂等重发会
            # 重复建目录，日志要留下线索。
            logger.warning("幂等登记表无法读取，按空表处理：%s（%s）", self.path, exc)
            return {}
        entries = raw.get("entries") if isinstance(raw, dict) else None
        return dict(entries) if isinstance(entries, dict) else {}

    def replay(self, key: str, *, fingerprint: str) -> dict[str, Any] | None:
        entry = self._read().get(key)
        if entry is None:
            return None
        if entry.get("fingerprint") != fingerprint:
            raise IdempotencyConflict(
                f"Idempotency-Key {key!r} 已用于另一份请求体；换一个键或原样重发。")
        response = entry.get("response")
        return response if isinstance(response, dict) else None

    def record(self, key: str, *, fingerprint: str, response: dict[str, Any]) -> None:
        entries = self._read()
        entries[key] = {
            "fingerprint": fingerprint,
            "response": response,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        while len(entries) > self.capacity:
            entries.pop(next(iter(entries)))
        atomic_write_text(
            self.path,
            json.dumps({"entries": entries}, ensure_ascii=False, indent=2),
        )


def _status_for(raw_status: str, *, legacy: bool) -> SessionStatus:
    if not legacy:
        if raw_status not in SESSION_STATUSES:
            raise ValueError(f"工作台会话的状态非法：{raw_status!r}")
        return cast(SessionStatus, raw_status)
    return cast(SessionStatus, _LEGACY_STATUS.get(raw_status, "interrupted"))


def _ledger_order(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """台账的对外顺序：图 → 视频 → 音频，同类按编号升序（spec §4.2「按编号升序」）。

    顺序在两个地方用同一份判据（详情回显与上传后的重排），各写一遍时改一处就会让
    列表顺序与编号顺序各说各话。
    """
    return sorted(
        entries,
        key=lambda entry: (KINDS.index(str(entry["kind"])), int(entry["number"]),
                           str(entry.get("asset_id", ""))))


def _renumber_ledger(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把同类编号重排成从 1 起的连续序号，返回新列表（不就地改入参）。

    为什么删除后要重排：spec §4.2 的编号语义是「同类内第几件」，删掉第 2 件后留着
    空洞会让下一件与既有件撞号（max+1），素材循环的「第 N 件」也就与编号脱钩。
    台账只在起跑前可改，重排不会推翻任何已经写好的词。
    """
    renumbered = [dict(entry) for entry in _ledger_order(entries)]
    counters = {kind: 0 for kind in KINDS}
    for entry in renumbered:
        counters[str(entry["kind"])] += 1
        entry["number"] = counters[str(entry["kind"])]
    return renumbered


def _check_ref_capacity(entries: Sequence[dict[str, Any]], *, where: str) -> None:
    """按台账算 9 图 / 3 视频 / 3 音频 / 12 文件；超限换成工作台错误码。

    数字与「超了哪一档」的文案都来自 ``ref_capacity``（外部契约只住那一处），这里
    只做词表翻译与错误码包装。

    **已放弃的行不进计数**：放弃件永远没有正本（``_derived_picture_entry`` 起就没有
    ``asset_id``，放弃也不会补），而补交口与前端 ``AssetsTab`` 早就把它排除在外。
    算进来只会让界面显示「7/9 全绿」而上传回 422——同一份台账在两处读出两个数字，
    用户照着哪个都是错的。
    """
    items = [
        ReferenceItem(kind=str(entry["kind"]), number=int(entry["number"]),
                      name=str(entry["name"]))
        for entry in entries
        if str(entry.get("status")) != ASSET_LEDGER_STATUS_ABANDONED
    ]
    try:
        check_reference_capacity(items, where=where)
    except ReferenceCapacityError as exc:
        raise RefCapacityExceeded(str(exc)) from exc


# 台账条目的状态（D7 修订 spec #279 / §台账与进度）：``pending`` ＝ 已派生、还没交回
# （校对被判不通过也会退回这一档，等用户按差异重交）；``registered`` ＝ 交回了、还没
# 校对过；``passed`` ＝ 定稿。**这一行的存在只说明流程派生了这一件**，交没交看状态
# （CONTEXT.md「素材台账」的 _Avoid_）。状态名与 spec 逐字对齐，别把 ``registered``
# 读成「已定稿」或长期态——它是交图与校对结论之间那一小段。
ASSET_LEDGER_STATUS_PENDING = "pending"
ASSET_LEDGER_STATUS_REGISTERED = "registered"
ASSET_LEDGER_STATUS_PASSED = "passed"
# 显式放弃（#282）：用户点了「放弃这一件」，这一行永远不会有正本。它和 ``pending``
# 的区别是**流程要跳过它**——判进度的「最大连续通过编号 + 1」若不跳过，放弃一件就会
# 让循环永远停在那件上，等于用另一种姿势再死锁一次。
ASSET_LEDGER_STATUS_ABANDONED = "abandoned"

# 台账条目的来源（同一 spec）：``derived`` ＝流程按阶段 1 的资产图词派生（ref 与
# 导演台 r2v 现在的全部 Picture），``uploaded`` ＝用户上传（created 状态下的 API 上传
# 与历史预上传行）。判「这件该不该由流程派生」看来源，不靠 ``mode`` 反推——路线名
# 答的是另一个问题。
ASSET_LEDGER_SOURCE_DERIVED = "derived"
ASSET_LEDGER_SOURCE_UPLOADED = "uploaded"

# 素材循环把「用户刚交的那张图」暂存在台账条目上，而不是 stage_state：会话文件是唯一
# 真源（ADR 0032），而 ``stage_state`` 只保存白名单里的键——写进去会在下次保存时被
# 静默丢掉。它也是崩溃恢复的唯一依据：本键在＝这张还没校对，重启后重跑校对而不是
# 重新出词（用户不必重交）。校对落定（通过或被拒）即清掉它。
ASSET_PROOFREAD_KEY = "proofread_asset_id"


def _ledger_entry(name: str, asset_kind: str, number: int, asset_id: str,
                  sha256: str,
                  source: str = ASSET_LEDGER_SOURCE_UPLOADED) -> dict[str, Any]:
    """一条素材台账记录（D7 §6.4 的七字段 + 来源）。

    ``kind`` 落**官方三型**（picture / video / audio）而不是嗅探结果的
    image/video/audio：台账是参考素材的账，``<Picture N>`` 与分镜表标签都按这套词表
    说话；翻译只在 ``ASSET_KIND_TO_REFERENCE`` 一处做。
    """
    return {
        "name": name,
        "kind": ASSET_KIND_TO_REFERENCE[asset_kind],
        "number": number,
        "asset_id": asset_id,
        "sha256": sha256,
        "round": 0,
        "status": ASSET_LEDGER_STATUS_REGISTERED,
        "source": source,
    }


def _derived_picture_entry(name: str, number: int,
                           image_model: str = "") -> dict[str, Any]:
    """阶段 1 派生的一件 Picture：**还没交回来**（``pending``）、没有正本（id 与哈希留空）。

    正本要等素材循环里交图并定稿才落进这一行（``jobs._settle_asset``）。先塞一个占位
    ``asset_id`` 会让下游把它当成一条能读的素材，卡上出现一个打不开的槽。

    生图档位（#292）随行落进台账：``image_model`` 在这里存的是**档位键**（如 ``qwen``），
    而 state 条目上的同名字段是 ``{model, source, keyword, evidence}`` 判定对象
    （``image_routing``）。两者同名不同层，**别把台账行交给 ``model_of``**——它要的是
    判定对象。取数住 ``generation.asset_image_models``：条目上没有记录时按历史 Z-Image
    读（与产物出口同一条读法）；名字根本不在那里（用户登记的 ref）才留空串，前端显示
    「未知」而不编造。
    """
    return {
        "name": name,
        "kind": KIND_PICTURE,
        "number": number,
        "asset_id": "",
        "sha256": "",
        "round": 0,
        "status": ASSET_LEDGER_STATUS_PENDING,
        "source": ASSET_LEDGER_SOURCE_DERIVED,
        IMAGE_MODEL_KEY: image_model,
    }


def _ledger_source(entry: Mapping[str, Any]) -> str:
    """条目的来源；**没有这个键的旧行一律读成 uploaded**。

    台账在 #279 之前只有上传一条来路，旧行缺 ``source`` 是当时的事实而不是损坏。
    缺键时返回空串会让前端把每一件历史素材显示成「来源不明」，而真相是确定的。
    """
    source = str(entry.get("source") or "")
    return source or ASSET_LEDGER_SOURCE_UPLOADED


def unsettled_picture_entries(
        ledger: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """台账里**还没定稿、也还没被放弃**的 Picture 行，按编号升序。

    它就是「素材循环还剩哪几件」的全部事实：第一行是当前件，一行都没有＝循环走完了。
    两个消费者——推进度（``api.jobs._asset_step_of``）与位置锁（``_register_ledger_entry``）
    ——共用这一份，谁都不许另写一遍状态筛选：两处各写一遍时，加第三档「跳过」的场合
    会有一处漏掉，而漏掉的那一处正好是死锁（#282「放弃一件别把进度卡在它身上」）。
    """
    return sorted(
        (dict(entry) for entry in ledger
         if (str(entry.get("kind")) == KIND_PICTURE
             and str(entry.get("status")) not in (
                 ASSET_LEDGER_STATUS_PASSED, ASSET_LEDGER_STATUS_ABANDONED))),
        key=lambda entry: int(entry["number"]))


def asset_restore_candidate(
    directory: str | Path,
    *,
    brief: Brief,
    stage_state: Mapping[str, Any],
    ledger: Sequence[Mapping[str, Any]],
    number: int,
) -> tuple[str, str]:
    """「恢复阶段 1 原文」可用时返回 ``(改前改后 diff, 阶段 1 原文)``，否则两空串（#291）。

    三个条件**同时**成立才给恢复动作（spec #286「恢复动作」）：

    1. 这一件还没定稿（``pending`` / ``registered`` 之类）——已定稿或已放弃的件没有
       「再掷一次」的下文，恢复对它们没有意义；
    2. 盘上 ``assets/picture-NN.md`` 的词与阶段 1 原文不是逐字一致；
    3. 资产轮次账里**没有**这一件的任何记录。有账＝合法改写（用户认可的、或改词作业
       落过痕的），一键抹掉它就是删历史——这一条正是「无账差异」的判据。

    阶段 1 原文与出词同一个取数口（``generation.asset_prompt_for``），不另读一份：
    两处各取一次的场合，恢复出来的「原文」会与当时写下去的那份慢慢分家。

    轮次账坏行或阶段 1 没有这一件的词时**不给恢复**（空串）并留警告：详情读取不该
    因为一张坏账 500，但「读不懂账」绝不能冒充「无账」——那会让人一键抹掉合法改写。
    """
    entry = next(
        (dict(row) for row in ledger
         if (str(row.get("kind")) == KIND_PICTURE
             and int(row.get("number", 0)) == int(number))), None)
    if entry is None or str(entry.get("status")) in (
            ASSET_LEDGER_STATUS_PASSED, ASSET_LEDGER_STATUS_ABANDONED):
        return "", ""
    name = str(entry.get("name") or "")
    path = Path(directory) / asset_prompt_name(number)
    if not name or not path.is_file():
        return "", ""

    from .asset_loop import read_asset_rounds

    try:
        if read_asset_rounds(directory, name=name):
            return "", ""
    except ValueError:
        logger.warning("资产轮次账读不了，不提供恢复动作：%s", directory, exc_info=True)
        return "", ""

    from .generation import AssetPromptMissing, asset_prompt_for

    try:
        original = str(asset_prompt_for(brief, stage_state, name).positive_prompt)
    except AssetPromptMissing:
        logger.warning("阶段 1 没有为「%s」写资产图提示词，不提供恢复动作", name)
        return "", ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "", ""
    current = parse_asset_prompt(text)
    if current.strip() == original.strip():
        return "", ""
    return _restore_diff(current, original), original


def _restore_diff(before: str, after: str) -> str:
    """改前（盘上）→ 改后（阶段 1 原文）的统一 diff；两种文本都按行比。"""
    return "\n".join(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile="改前（磁盘上的生图词）", tofile="改后（阶段 1 原文）",
        lineterm=""))


def asset_extra_pending(items: Sequence[Mapping[str, Any]]) -> bool:
    """补交待办是否还在等用户（#279 §补交口 / #284）。

    位置锁用它开口：只有这张待办未解时，循环结束后的视频/音频登记才放行；它与
    ``asset_extras_settled`` 是同一件事的两面，分开写比一个三态枚举更不容易被
    某处误读成「还没问过」。
    """
    return any(str(item.get("kind")) == step_machine.ACTION_ASSET_EXTRA
               and str(item.get("status")) == "pending" for item in items)


def asset_extras_settled(items: Sequence[Mapping[str, Any]]) -> bool:
    """补交口是否已经落定（#284）：「没有，就这样」与「交完了」都算落定。

    落定是**持久事实**（待办记录在会话里），不是内存里的一次性判断：重启、刷新、
    重新进页面之后都不该把这个问题再问一遍。
    """
    return any(str(item.get("kind")) == step_machine.ACTION_ASSET_EXTRA
               and str(item.get("status")) == "resolved" for item in items)


def derived_asset_rows(brief: Brief,
                       state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """阶段 1 收尾要落进台账的 N 行（编号＝剧本出场序，来源 ``derived``）。

    取数与对账都住 ``generation.derived_asset_registry``（缺件/多件/改名在那里硬失败），
    编号口径与 ``ref_asset_registry`` 同源——两处各排一次就会「台账写 2、分镜表写 1」。
    这一步**会抛** ``AssetPromptMissing``：调用方要么让它中止阶段 1，要么先别落盘。

    生图档位（``image_model``，#292）与名字走同一份条目：取数住
    ``generation.asset_image_models``（``image_routing`` 是唯一事实源），这里不再
    按名字各算一遍。
    """
    from .generation import asset_image_models, derived_asset_registry

    models = asset_image_models(brief, state)
    return [_derived_picture_entry(ref.name, ref.picture, models.get(ref.name, ""))
            for ref in derived_asset_registry(brief, state)]


def merge_derived_rows(ledger: Sequence[dict[str, Any]],
                       rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把派生结果并进现有台账：**Picture 行整段替换**，视频/音频行原样保留。

    替换而不是追加：ref 的 Picture 件数与名字从此由阶段 1 说了算，#279 之前预上传的
    那些行描述的是另一个集合；两套并存会撞号，素材循环还会按旧名去要词。视频/音频不
    属于派生集合（它们在循环之后补交，#284），删掉就是静默丢用户的素材。
    """
    kept = [dict(entry) for entry in ledger
            if str(entry.get("kind")) != KIND_PICTURE]
    return _renumber_ledger([*kept, *rows])


def _next_number(ledger: Sequence[dict[str, Any]], asset_kind: str) -> int:
    """同类下一件的编号：取现有最大值 + 1（删除后 ``_renumber_ledger`` 会把它压回连续）。"""
    kind = ASSET_KIND_TO_REFERENCE[asset_kind]
    return max((int(entry["number"]) for entry in ledger if entry["kind"] == kind),
               default=0) + 1


def _validate_semantic_name(name: str) -> None:
    """走台账的会话（ref / 导演台 r2v）登记的语义名：只限长度。

    「必填」不在这一层：带 ``name`` 才是登记，不带就是不记账的普通素材（#256/#258
    回交通道）。前端「上传参考素材」框的必填校验是界面规则，不是 API 规则。
    """
    if len(name) > ASSET_NAME_MAX_CHARS:
        raise AssetNameInvalid(
            f"语义名最多 {ASSET_NAME_MAX_CHARS} 个字符（收到 {len(name)} 个）。")


def _brief_out(brief: Brief,
               ledger: Sequence[dict[str, Any]] = (),
               *,
               stage_state: Mapping[str, Any] | None = None) -> BriefOut:
    # 档位回落表（#294）：只有台账行缺字段时才用到，按语义名取阶段 1 的判定。
    # 取数走 ``generation.asset_image_models``（``image_routing`` 是唯一事实源），
    # 不在这里另算一遍；懒导入避开模块级循环（generation 也依赖本模块的常量）。
    stage_models: dict[str, str] = {}
    if stage_state:
        from .generation import asset_image_models

        stage_models = asset_image_models(brief, stage_state)
    return BriefOut(
        mode=brief.mode,
        variant=brief.variant,
        director_mode=brief.director_mode,
        director_node_id=brief.director_node_id,
        director_cache_name=brief.director_cache_name,
        director_continuity_mode=brief.director_continuity_mode,
        duration=brief.duration,
        style=brief.style,
        language=brief.language,
        plot=brief.plot,
        clarifications=brief.clarifications,
        draft=brief.draft,
        canvases={family: [width, height]
                  for family, (width, height) in brief.canvases.items()},
        canvas_lines=_canvas_lines(brief.canvases),
        video_output=(
            VideoOutputOut(
                ratio=brief.video_output.ratio,
                megapixels=brief.video_output.megapixels,
                multiple=brief.video_output.multiple,
            )
            if brief.video_output is not None else None
        ),
        # brief.refs 属于 CLI 文件流程（带本地路径的那套登记），工作台的参考素材
        # 只能从台账来（spec §4.1）：这里统一按台账回显，不让两套登记混进同一个字段。
        # 档位的回落（#294）：旧台账行没有 ``image_model``，按语义名从阶段 1 条目取
        # （与资产图词产物出口同一份 ``asset_image_models``）；取不到才是「未知」。
        refs=[_ref_out(entry, fallback_model=stage_models.get(str(entry["name"]), ""))
              for entry in _ledger_order(ledger)],
    )


def _canvas_lines(canvases: Mapping[str, tuple[int, int]]) -> list[str]:
    """画布表 → 概览行（#367）：``Z-Image Turbo：640×1280``。

    显示名取 ``generation.IMAGE_FAMILY_LABELS``——它与新建表单读的那份
    ``canvas-presets.fallback_canvases[].label``、CLI 画布问答的标题**同一张表**
    （``ui.wizard._choose_canvases`` 也取它）：用户在选择器上看到的名字与概览回显
    的必须逐字相同，否则「我选的不是这个档」会变成一个新的误解。
    （``image_config.IMAGE_MODEL_LABELS`` 是**出词横幅**那份称呼——Z-Image 那里多
    一个 Turbo——不是画布选择器的口径，两张表都在用、不可互换。）
    前端不抄任何一张对照表（同 ``RefOut.image_model_label`` 的口径：显示名只由
    服务端渲染一次）。
    """
    from .generation import IMAGE_FAMILY_LABELS

    return [f"{IMAGE_FAMILY_LABELS.get(family, family)}：{width}×{height}"
            for family, (width, height) in canvases.items()]


def _film_size(brief: Brief) -> FilmSizeOut | None:
    """详情里的成片尺寸声明值（#367）：按路线取**既有**推导函数，不新写算法。

    - 导演台（能力流 ``director_stage2_pack``）：成片画幅（``film_size_for``，
      向导唯一问一次的答案）；旧会话没有这一问的答案时返回 ``None``——拿不出
      声明值就不编；
    - ``base``／``ref``：注入卡那份「声明优先、画布推导」定案
      （``resolve_video_output``）——工作台与 CLI 写卡走的是同一份接线（#257），
      概览因此与卡上「最终 W×H」逐位一致。base 当前不产卡，但推导口径相同
      （票面：base／ref 都用注入卡口径），所以它也能看到这个声明值。

    #459：路线来源只取 ``brief`` 的能力描述符，不再另传入参 ``mode``——同一份
    路线事实不许有两个入口（调用方传 mode 与 brief.mode 分叉时就会各说各话）。

    纯派生、不落盘：旧会话与幂等缓存里都没有它，读详情时现算（同 ``director_notes``）。

    **坏数据不 500**（同 ``_director_notes`` 的「详情端点不该因一张坏表崩」）：画布
    非法（0 宽、家族拼错）或本机 ``config/image.yaml`` 读不了时，推导函数会抛
    ``ValueError``／``ConfigError``——那是别的入口该大声报的病，概览这里降级成
    「拿不出声明值」，日志留痕。冒泡成 500 会让整页打不开，用户连待办都处理不了。
    """
    try:
        return _derive_film_size(brief)
    except (ValueError, OSError) as exc:
        logger.warning("成片尺寸声明值推导失败，详情按「没有」处理：%s（%s）", brief.plot, exc)
        return None


def _derive_film_size(brief: Brief) -> FilmSizeOut | None:
    """``_film_size`` 的本体：两条既有推导函数各取一处，纯函数、无降级。"""
    # #459：导演台路线从能力描述符的分流字段识别（与创建口／假管线同一条口径）；
    # base／ref 及未知组合的兜底行都不是导演台流，保持注入卡口径。
    if route_capabilities(brief).post_stage1_flow == DIRECTOR_STAGE2_FLOW:
        from .director.film_canvas import film_size_for

        film = film_size_for(brief)
        if film is None:
            return None
        return FilmSizeOut(width=film[0], height=film[1], source="film_aspect")

    from .injection_card import resolve_video_output

    derivation = resolve_video_output(brief.video_output, brief.canvases)
    width, height = derivation.params.size
    return FilmSizeOut(
        width=width,
        height=height,
        source="video_output",
        canvas=list(derivation.canvas) if derivation.canvas else None,
        notes=list(derivation.notes),
    )


def _ref_out(entry: Mapping[str, Any], *, fallback_model: str = "") -> RefOut:
    """台账一行 → 详情响应里的摘要（含生图档位，#292 / #294）。

    ``image_model`` 是档位键，``image_model_label`` 是**唯一一次**的显示名渲染。
    **台账优先**：那是「这条词当年按哪一档的纪律写成」的记录。台账行没有这个字段时
    退回 ``fallback_model``——旧会话（#292 之前派生）的行没有它，但阶段 1 条目里
    有判定；只认台账会让整批旧会话显示「未知」，用户就不知道该贴进哪个节点（#294）。
    两处都没有时才给 ``None``、由界面说「未知」——不编造一档。非空值写入时已过
    ``image_routing`` 的值域校验，这里再遇到错值就该响，不静默换成「未知」掩盖坏数据。
    """
    model = str(entry.get(IMAGE_MODEL_KEY) or "") or str(fallback_model or "")
    return RefOut(
        name=str(entry["name"]), kind=str(entry["kind"]),
        number=int(entry["number"]), asset_id=str(entry["asset_id"]),
        status=str(entry.get("status") or ""),
        source=_ledger_source(entry),
        image_model=model or None,
        image_model_label=image_model_label(model) if model else None,
    )


def _director_notes(directory: Path, duration: float) -> list[str]:
    """导演台总长落位说明（#262）：目标帧与段表实际落位不一致时点名差几帧。

    读的是盘上的 ``director/plan.json``，与续跑/写段同一个严格读回口；坏表在这里
    只降级成「没有说明」（详情端点不该因一张坏表 500，真正的拦阻由执行器做）。
    目标帧走 ``director.frames.target_frames_for``——与规划器同一份口径；``plan.json``
    的 ``total_frames`` 是**落位后**的实际值（ADR 0025），不是目标。
    """
    from .director.frames import length_note, target_frames_for
    from .director.planning import plan_path, read_plan_json

    path = plan_path(directory)
    if not path.is_file():
        return []
    try:
        plan = read_plan_json(path)
    except ValueError:
        return []
    target = target_frames_for(duration)
    # 文案与规划器同一份（``director.frames.length_note``）：这里只数无引导段数。
    note = length_note(
        target, plan.total_frames,
        sum(1 for segment in plan.segments if not segment.guided))
    return [note] if note else []


def _with_restore_candidate(
    item: ActionItemOut, directory: Path, session: SessionState,
) -> ActionItemOut:
    """给未决的素材交图卡补上「恢复阶段 1 原文」的可用性与 diff（#291）。

    只在**详情读取**里算、不写进快照：旧逻辑改坏的那间会话，卡片是旧代码挂出来的，
    快照里没有这两个键；只在建卡时算的话，那些会话永远看不到这个出口（`#291` 要救的
    正是它们）。派生值还有一个好处：恢复完成、盘上词与原文一致之后，下一次读详情自然
    就不再出现这个动作，不需要任何回写。
    """
    if (item.kind != step_machine.ACTION_ASSET_IMAGE or item.status != "pending"
            or item.asset_index is None):
        return item
    diff, _original = asset_restore_candidate(
        directory, brief=session.brief, stage_state=session.stage_state,
        ledger=session.asset_ledger, number=int(item.asset_index))
    if not diff:
        return item
    return item.model_copy(
        update={"restore_available": True, "restore_diff": diff})


def _artifact_info(session_id: str, name: str, path: Path) -> ArtifactInfo:
    spec = artifact_spec(name)
    if spec is None:
        raise ArtifactNotFound(f"不是登记范围内的产物名：{name!r}")
    stat = path.stat()
    return ArtifactInfo(
        artifact_id=f"{session_id}/{name}",
        kind=spec.kind,
        name=name,
        bytes=stat.st_size,
        created_at=datetime.fromtimestamp(
            stat.st_mtime, tz=timezone.utc).isoformat(),
    )


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _split_artifact_id(artifact_id: str) -> tuple[str, str]:
    """``<会话标识>/<产物名>`` → 两段；按登记表**最长合法后缀**切分。

    产物名可以带斜杠（``segments/shot-01.md``），会话标识本身也可以
    （``<主题>/GEN00N``），所以不能按最后一个斜杠切：从最靠左的斜杠试起，第一个
    能让后半段成为合法产物名的位置就是切点（此时后缀最长）。越界与不存在的判定
    在各自的 ``_resolve`` / ``_artifact_path`` 里，不在这里替它们下结论。
    """
    for index, char in enumerate(artifact_id):
        if char != "/":
            continue
        session_id, name = artifact_id[:index], artifact_id[index + 1:]
        if session_id and artifact_spec(name) is not None:
            return session_id, name
    raise ArtifactNotFound(f"产物标识必须形如 <会话标识>/<产物名>：{artifact_id}")


def _unlink_quietly(path: Path) -> None:
    """删临时文件；已经不在就当成功。清理路径不该因为「本来就没有」再失败一次。"""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("删除素材临时文件失败：%s（%s）", path, exc)


def _candidate_artifact_names(directory: Path) -> list[str]:
    """会话目录下**名字合法**的产物名（相对路径形态）：固定名 + 模式目录现扫。

    模式目录取自 ``_PATTERN_ARTIFACT_SPECS``，与解析函数同一份数据——目录或模式
    写死在两处时，改一处就会让清单与读取各说各话。扫描到的候选名仍要过
    ``artifact_spec``：``segments/plan.json`` 这种同目录下的文件不算产物。
    """
    names = set(_FIXED_ARTIFACT_SPECS)
    for dirname, _filename_pattern, _spec in _PATTERN_ARTIFACT_SPECS:
        sub = directory / dirname
        if not sub.is_dir():
            continue
        for entry in sub.rglob("*"):
            name = entry.relative_to(directory).as_posix()
            if artifact_spec(name) is not None:
                names.add(name)
    return sorted(names)


def _artifacts(session_id: str, directory: Path, root: Path) -> list[ArtifactInfo]:
    """会话目录下登记范围内的产物元数据；不读内容（内容读取归 #220）。

    解析后不在登记根之下的条目不出现：名字合法不代表落点在根内（符号链接）。
    """
    found: list[ArtifactInfo] = []
    for name in _candidate_artifact_names(directory):
        path = (directory / name).resolve()
        if not path.is_file() or not _is_within(path, root):
            continue
        found.append(_artifact_info(session_id, name, path))
    return found


def _is_webm(head: bytes) -> bool:
    """EBML 容器里只接受 WebM：DocType 元素（ID ``0x4282``）的值必须是 ``webm``。

    Matroska（``matroska``）与 WebM 共用同一个 4 字节 EBML 头。只认头会把 ``.mkv``
    当视频收进来，而它不在 §5.2 的白名单里（复审实测）。
    """
    marker = head.find(b"\x42\x82")
    if marker < 0:
        return False
    return b"webm" in head[marker:marker + 16]


def _sniff_asset(head: bytes) -> tuple[str, str] | None:
    """按前若干字节判定 ``(kind, 落盘扩展名)``；认不出返回 None。

    只认魔数、不解码（#222 §5.2）：魔数对但内容损坏的文件放行，交给下游报错。
    RIFF 同时是 WebP 与 WAV 的容器头，``ftyp`` 同时被 MP4 / MOV / HEIC 使用，
    EBML 同时被 WebM / Matroska 使用——这三处都必须再往后看一层才算定案。
    """
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "jpg"
    if head[:4] == b"RIFF":
        if head[8:12] == b"WEBP":
            return "image", "webp"
        if head[8:12] == b"WAVE":
            return "audio", "wav"
        return None
    if head[4:8] == b"ftyp":
        if head[8:12] in _MP4_BRANDS:
            return "video", "mp4"
        return None
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return ("video", "webm") if _is_webm(head) else None
    # MP3 有两种开头：ID3v2 标签，或直接是帧同步（``0xFF`` + 高三位全 1）。
    # JPEG 的 ``0xFF 0xD8`` 不满足后半条（``0xD8 & 0xE0 != 0xE0``），不会撞车。
    if head.startswith(b"ID3"):
        return "audio", "mp3"
    # ZIP（导演包）：普通条目 ``PK\x03\x04``，空包是 ``PK\x05\x06``（只有中央目录
    # 结束记录）。两种都认，否则空包会被当成「认不出类型」拒掉。
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "zip", "zip"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "audio", "mp3"
    return None


def _archive_member_problem(info: zipfile.ZipInfo) -> str | None:
    """包内条目名的越界判据；合法返回 ``None``，否则给一句给人看的原因。

    只认 **POSIX 形态**：ZIP 规范用 ``/``；反斜杠在 Windows 上会被解释成分隔符，
    同一份包因此在两端解到不同的位置——一律拒绝，不替它归一。盘符（``C:``）在
    ``PurePosixPath`` 眼里不是「绝对路径」，必须单独判。
    """
    name = str(info.filename or "")
    if not name:
        return "空文件名"
    if "\\" in name:
        return "包含反斜杠"
    parts = name.split("/")
    if name.startswith("/"):
        return "是绝对路径"
    if re.match(r"^[A-Za-z]:", parts[0]):
        return "带盘符（绝对路径）"
    if ".." in parts:
        return "包含 .."
    mode = info.external_attr >> 16
    if mode and stat.S_ISLNK(mode):
        return "是符号链接"
    return None


def extract_archive_zip(
    zip_path: str | Path, destination: str | Path,
) -> list[str]:
    """把 zip 安全解到 ``destination``，返回写出的相对路径（POSIX 形态）。

    **不信任包内路径**（D8 spec §9.2 / #263）：绝对路径、``..``、符号链接任一出现
    就整份拒绝，一个字节都不落盘。调用方拿到的异常带稳定码 ``archive_invalid``。

    #266 的最终包比对会复用这一份：两处各写一遍解包，安全判据就会在某一次重构后
    只留在其中一条路径上。
    """
    archive_path = Path(zip_path)
    target_root = Path(destination)
    try:
        archive = zipfile.ZipFile(archive_path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ArchiveInvalid(f"不是可读的 ZIP 包：{archive_path}（{exc}）") from exc
    written: list[str] = []
    with archive:
        for info in archive.infolist():
            problem = _archive_member_problem(info)
            if problem is not None:
                raise ArchiveInvalid(
                    f"包内条目不可信：{info.filename!r} {problem}——"
                    "导演包只接受包内相对路径（ASCII 文件名），"
                    "绝对路径、.. 与符号链接一律拒绝")
            if info.is_dir() or info.filename.endswith("/"):
                continue
            relative = info.filename.rstrip("/")
            target = target_root / relative
            resolved = target.resolve()
            root_resolved = target_root.resolve()
            if root_resolved != resolved and root_resolved not in resolved.parents:
                # 名字层面已拦住越界；这里再按**真实落点**兜一次（防御性，不是主判据）。
                raise ArchiveInvalid(
                    f"包内条目 {relative!r} 解出的位置越出目标目录")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as sink:
                while True:
                    chunk = source.read(ASSET_CHUNK_BYTES)
                    if not chunk:
                        break
                    sink.write(chunk)
            written.append(relative)
    return written


def _claimed_extension(filename: str) -> str:
    """取用户文件名声明的扩展名（小写、不含点）；取不出返回空串。"""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    _, dot, ext = name.rpartition(".")
    if not dot or len(ext) > 8:
        return ""
    return ext.lower()


def _check_declared_extension(filename: str, ext: str) -> None:
    """声明的扩展名与嗅探结果矛盾时按 415 拒绝（#222 §5.2 / §14）。

    为什么不是「以字节为准、悄悄改扩展名」：扩展名是发送方的声明，字节是事实；
    两者矛盾说明这份上传的来源本身不可信，替它挑一个不报错，等于把矛盾藏起来。
    声明里没有扩展名（或扩展名不在已知表里）时不做这层判定——那不算矛盾。
    """
    claimed = _claimed_extension(filename)
    known = _ASSET_FORMATS.get(claimed)
    if known is None:
        return
    if known[0] != _ASSET_FORMATS[ext][0] or known[1] != _ASSET_FORMATS[ext][1]:
        raise UnsupportedMediaType(
            f"文件内容的实际格式（{ext}）与文件名声明的扩展名（{claimed}）不符。")


def _display_name(filename: str, fallback: str) -> str:
    """显示名：去掉路径分隔符与控制字符，超长保留尾部（保住扩展名）。

    它**永不参与路径构造**（#222 §5.2）：落盘名永远是内容哈希加嗅探出的扩展名，
    所以这里清洗不干净也不会影响落点，只影响用户看到的名字。
    """
    cleaned = "".join(
        ch for ch in filename
        if ch not in '\\/:*?"<>|' and ord(ch) >= 32 and ch != "\x7f")
    cleaned = cleaned.strip()
    if not cleaned:
        return fallback
    return cleaned[-ASSET_NAME_MAX_CHARS:]


def _read_asset_sidecar(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # 边车坏了不影响正本可用：按最小形态退回（显示名由哈希现拼）。
        logger.warning("素材边车无法读取，按最小形态处理：%s（%s）", path, exc)
        return None
    return raw if isinstance(raw, dict) else None


def _asset_sidecar(name: str, kind: str, size: int, created_at: str) -> str:
    return json.dumps(
        {"name": name, "kind": kind, "bytes": size, "created_at": created_at},
        ensure_ascii=False, indent=2)


def _asset_default_name(hash16: str, ext: str) -> str:
    """没有可用显示名时的兜底名：孤儿正本与「用户没给文件名」都走它。"""
    return f"asset-{hash16}.{ext}"


def _resolved_asset_file(path: Path, root: Path) -> tuple[Path, re.Match[str]] | None:
    """素材正本 → ``(解析后的路径, 名字匹配)``；残片、边车与根外落点返回 ``None``。

    列表扫描与媒体读取共用这一份判定：两处各写一遍时，改「什么算素材」只会改到一处
    （``.tmp-*`` 与边车靠的是同一个命名正则）。
    """
    match = _ASSET_NAME_RE.match(path.name)
    if match is None:
        return None
    if match.group("ext") not in _ASSET_FORMATS:
        return None
    resolved = path.resolve()
    if not resolved.is_file() or not _is_within(resolved, root):
        return None
    return resolved, match


def _asset_from_path(session_id: str, path: Path, root: Path) -> Asset | None:
    """把一个磁盘文件解释成素材；不是素材形态（临时文件、边车、未知扩展名）返回 None。

    ``bytes`` 与 ``kind`` 一律从磁盘取：边车只是**显示名与首次创建时间**的载体，
    它坏了或被改过都不该让列表里的字节数说谎。
    """
    found = _resolved_asset_file(path, root)
    if found is None:
        return None
    resolved, match = found
    ext = match.group("ext")
    known = _ASSET_FORMATS[ext]
    hash16 = match.group("hash")
    stat = resolved.stat()
    kind = known[0]
    name = _asset_default_name(hash16, ext)
    created_at = datetime.fromtimestamp(
        stat.st_mtime, tz=timezone.utc).isoformat()
    sidecar = _read_asset_sidecar(resolved.with_suffix(".json"))
    if sidecar is not None:
        if isinstance(sidecar.get("name"), str) and sidecar["name"]:
            name = str(sidecar["name"])
        if isinstance(sidecar.get("created_at"), str) and sidecar["created_at"]:
            created_at = str(sidecar["created_at"])
    return Asset(asset_id=f"{session_id}/{hash16}", kind=kind, name=name,
                 bytes=stat.st_size, created_at=created_at)


def _assets_of(session_id: str, directory: Path, root: Path) -> list[Asset]:
    """会话素材清单：``assets/`` 目录现扫（#222 §5.3，与产物登记同款）。

    没有登记表要维护，所以「残片不出现在列表里」不靠清洗、靠命名规则：只有
    ``<16 位十六进制>.<已知扩展名>`` 才是素材，``.tmp-*`` 与边车天然落选。
    """
    assets_dir = directory / ASSETS_DIRNAME
    if not assets_dir.is_dir():
        return []
    found: list[Asset] = []
    for path in sorted(assets_dir.iterdir()):
        asset = _asset_from_path(session_id, path, root)
        if asset is not None:
            found.append(asset)
    found.sort(key=lambda item: (item.created_at, item.asset_id))
    return found


def _encode_cursor(updated_at: str, session_id: str) -> str:
    raw = json.dumps(
        {"u": updated_at, "s": session_id}, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[str, str]:
    padded = cursor + "=" * (-len(cursor) % 4)
    raw = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    return str(raw["u"]), str(raw["s"])


def _is_after(item: SessionSummary, cursor: tuple[str, str]) -> bool:
    """列表顺序：``updated_at`` 降序，同刻按 ``session_id`` 升序。"""
    updated_at, session_id = cursor
    if item.updated_at != updated_at:
        return item.updated_at < updated_at
    return item.session_id > session_id


class WorkbenchSessionStore:
    """``sessions_root`` 之上的会话仓库。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        # 建会话涉及「分配 GEN 号 + 写文件 + 记幂等」三步，进程内串行避免两发请求
        # 同时看到同一个空目录、都挑 GEN001。
        self._create_lock = threading.Lock()
        # 每会话一把进程内互斥锁，覆盖「读快照 → 改字段 → 整份写回」。执行器的进度写
        # （worker 线程）与取消请求（请求线程）会并发落到同一个会话文件；没有这把锁，
        # 先读到快照的一方会把另一方刚写的字段覆盖回旧值（#217 复审）。它是
        # ``threading.RLock`` 而不是 ``asyncio.Lock``：调用方在 ``asyncio.to_thread``
        # 的线程里，跨线程加锁只能靠线程原语。
        # **可重入**（#279）：有条写路径在 ``mutate`` 的临界区里还要走一次
        # 「补齐派生清单」（``_start`` → ``_resume_step``）。普通 Lock 在那里自锁——
        # 2026-11-15 全量实测：job 卡死、会话永远停在 running。跨线程互斥不变。
        self._locks_guard = threading.Lock()
        self._session_locks: dict[str, Any] = {}

    def _lock_for(self, session_id: str) -> Any:
        with self._locks_guard:
            return self._session_locks.setdefault(session_id, threading.RLock())

    def _resolve(self, session_id: str) -> Path:
        """把 ``session_id`` 解析成会话目录；越界、绝对路径、``..`` 一律 404。"""
        if not session_id or "\\" in session_id or session_id.startswith("/"):
            raise SessionNotFound("会话标识必须形如 <主题>/GEN00N。")
        parts = session_id.split("/")
        if any(part in ("", ".", "..") or ":" in part for part in parts):
            raise SessionNotFound("会话标识必须形如 <主题>/GEN00N。")
        root = self.root.resolve()
        directory = (root / Path(*parts)).resolve()
        try:
            directory.relative_to(root)
        except ValueError as exc:
            raise SessionNotFound("会话不在登记目录之下。") from exc
        if directory == root or not directory.is_dir():
            raise SessionNotFound(f"会话不存在：{session_id}")
        return directory

    def _derived_session_id(self, directory: Path) -> str:
        return directory.relative_to(self.root.resolve()).as_posix()

    def _load(self, session_id: str) -> tuple[Path, Any, str, bool]:
        directory = self._resolve(session_id)
        session = load_session(directory)
        if session is None:
            raise SessionNotFound(f"会话不存在：{session_id}")
        derived = self._derived_session_id(directory)
        legacy = (session.schema_version != WORKBENCH_SCHEMA_VERSION
                  or not session.session_id)
        if not legacy and session.session_id != derived:
            # 冗余存的 session_id 是自校验用的：对不上说明文件被搬过或改过，
            # 静默按目录继续等于把一份来历不明的快照当成合法会话。
            raise ValueError(
                f"会话文件的 session_id 与目录不符：{session.session_id!r} != {derived!r}")
        return directory, session, derived, legacy

    def _summary(self, session_id: str, session: Any, legacy: bool) -> SessionSummary:
        return SessionSummary(
            session_id=session_id,
            status=_status_for(session.status, legacy=legacy),
            legacy=legacy,
            revision=session.revision,
            created_at=session.created_at,
            updated_at=session.updated_at,
            plot=session.brief.plot,
            mode=session.brief.mode,
            variant=session.brief.variant,
        )

    def create(
        self,
        brief: Brief,
        *,
        idempotency_key: str | None = None,
        fingerprint: str,
    ) -> tuple[SessionDetail, bool]:
        """建会话；返回 ``(详情, 是否幂等重放)``。

        ``fingerprint`` 是请求体的摘要：同一个 key 配不同请求体是冲突，不能把
        第一次的响应冒充成第二次的答案（spec 错误码 ``idempotency_conflict``）。
        """
        registry = IdempotencyRegistry(
            self.root / ".workbench" / "create-idempotency.json")
        with self._create_lock:
            if idempotency_key:
                cached = registry.replay(idempotency_key, fingerprint=fingerprint)
                if cached is not None:
                    return SessionDetail.model_validate(cached), True

            # 延迟导入：``topic_generation`` 顶层拉起 LangGraph 管线，API 启动不该为
            # 一个 slug 函数付整条生成链的导入成本。
            from .topic_generation import topic_slug

            slug_dir = self.root / topic_slug(brief.plot)
            slug_dir.mkdir(parents=True, exist_ok=True)
            numbers = [
                int(match.group(1))
                for path in slug_dir.iterdir()
                if path.is_dir() and (match := _GEN_RE.match(path.name))
            ]
            generation = f"GEN{max(numbers, default=0) + 1:03d}"
            directory = slug_dir / generation
            directory.mkdir(parents=True, exist_ok=False)
            session_id = f"{slug_dir.name}/{generation}"
            # 与 ``update`` 共用同一把会话锁：建完立刻就有读者/写者时（幂等重放、
            # 紧跟着的详情查询），不会看到「文件已写、幂等表还没记」的中间态。
            with self._lock_for(session_id):
                # 先事件、后快照（ADR 0032 第 5 条）：崩在两者之间时，快照的
                # last_event_seq 落后，下一次读取按事件重放补齐。
                created = EventLog(directory, session_id).append(
                    [EventDraft("session.created", {"status": "created"})])[0]
                save_session(
                    directory, brief, {},
                    status="created",
                    session_id=session_id,
                    last_event_seq=created.seq,
                )
                detail = self._detail_unlocked(session_id)
                if idempotency_key:
                    registry.record(
                        idempotency_key, fingerprint=fingerprint,
                        response=detail.model_dump(mode="json"))
            return detail, False

    def get_session(self, session_id: str) -> SessionDetail:
        """会话详情；快照落后于事件流时先按事件重放补齐（spec §5.3）。

        为什么要在这里重放而不是只在启动时：崩溃窗口落在「事件已落盘、快照还没写」
        之间时，进程可能还活着（只有那个 job 崩了），读者下一次查询就该看到补齐后的
        真相。补齐是落盘的，所以这件事每个会话最多发生一次。
        """
        with self._lock_for(session_id):
            self._replay_if_needed(session_id)
            self._ensure_manifest_derived_unlocked(session_id)
            return self._detail_unlocked(session_id)

    def ensure_asset_manifest_derived(self, session_id: str) -> None:
        """阶段 1 已完成却还没派生时补齐；**幂等**（#279「任何入口都补齐」）。

        续跑、恢复、重新进页面三条入口都会看到同一个中间态：阶段 1 已经收尾、台账却
        还是空的。没有这一步，素材循环（判据是「台账还没走完」）会把「清单漏落了一次
        盘」读成「本片没有素材」，整条参考素材静默消失。已有 derived 行就一行不动——
        修订重跑会再次走到这里，重排会推翻已经在循环里交过的件号。
        """
        with self._lock_for(session_id):
            self._ensure_manifest_derived_unlocked(session_id)

    def _ensure_manifest_derived_unlocked(self, session_id: str) -> None:
        """``ensure_asset_manifest_derived`` 的锁内形态（详情读取已持锁，不能再取一次）。"""
        directory, session, derived, legacy = self._load(session_id)
        # 历史会话只读；不走台账的路线（base、导演台 t2v/i2v/fl2v）不派生。
        # 导演台 r2v 与 ref 同口径（2026-12-17 修正）：素材集合是阶段 1 的产出而不是
        # 预上传输入，零素材起跑后由这一处补落派生行。
        if (legacy or session.asset_manifest_derived
                or not route_capabilities(session.brief).uses_asset_ledger):
            return
        # 「阶段 1 已完成」看**审查待办存在**：这里只对走台账的路线跑（ref 与导演台
        # r2v）。ref 阶段 1 收尾落 ``stage1_review``（现行，阶段 1 审查）；导演台 r2v
        # 走统一链落镜头审／词终审两张主流卡。三张任一出现都说明阶段 1 已收尾，最终
        # state 里没有 ``_progress`` 这类续跑元数据。
        stage1_cards = (step_machine.ACTION_STAGE1_REVIEW,
                        step_machine.ACTION_MAINSTREAM_SHOT_REVIEW,
                        step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW)
        if not any(str(item.get("kind")) in stage1_cards
                   for item in session.action_items):
            return
        rows = derived_asset_rows(session.brief, session.stage_state)
        self._state_with(
            directory, session, derived,
            asset_ledger=merge_derived_rows(session.asset_ledger, rows),
            asset_manifest_derived=True).save()

    def _detail_unlocked(self, session_id: str) -> SessionDetail:
        directory, session, derived, legacy = self._load(session_id)
        summary = self._summary(derived, session, legacy)
        jobs = [JobSummary.model_validate(item) for item in session.jobs]
        action_items = [
            _with_restore_candidate(item, directory, session)
            for item in (ActionItemOut.model_validate(entry)
                         for entry in session.action_items)]
        current_job = next(
            (job for job in reversed(jobs) if job.status == "running"), None)
        detail = SessionDetail(
            **summary.model_dump(),
            brief=_brief_out(session.brief, session.asset_ledger,
                             stage_state=session.stage_state),
            last_event_seq=session.last_event_seq,
            current_job=current_job,
            jobs=jobs,
            action_items=action_items,
            artifacts=_artifacts(derived, directory, self.root.resolve()),
            assets=_assets_of(derived, directory, self.root.resolve()),
            segments=[SegmentOut.model_validate(item) for item in session.segments],
            progress=SessionProgressOut(
                total=session.progress_total,
                nodes=[ProgressNodeOut.model_validate(entry)
                       for entry in session.progress_nodes]),
            film_size=_film_size(session.brief),
            director_notes=(
                _director_notes(directory, session.brief.duration)
                if route_capabilities(session.brief).post_stage1_flow
                == DIRECTOR_STAGE2_FLOW else []),
        )
        detail._stage_state = dict(session.stage_state)
        detail._asset_ledger = [dict(entry) for entry in session.asset_ledger]
        return detail

    def _replay_if_needed(self, session_id: str) -> None:
        """快照的 ``last_event_seq`` 落后于事件流尾号时，把差额重放进快照并落盘。

        必须是幂等的：事件只是记录、不是命令（ADR 0032 第 4 条），重放同一批事件
        两次与一次结果相同，见 ``_replay_snapshot``。
        """
        directory, session, derived, legacy = self._load(session_id)
        if legacy:
            # 历史会话没有事件流，也不参与补齐（spec §5.4）。
            return
        log = EventLog(directory, derived)
        tail = log.last_seq()
        if tail <= session.last_event_seq:
            return
        status, jobs, action_items, progress_nodes, progress_total = _replay_snapshot(
            session, log.read(after_seq=session.last_event_seq))
        logger.info("快照落后事件流，已重放补齐：%s（%d → %d）",
                    session_id, session.last_event_seq, tail)
        self._state_with(
            directory, session, derived, status=status, jobs=jobs,
            action_items=action_items, progress_nodes=progress_nodes,
            progress_total=progress_total, last_event_seq=tail).save()

    def _state_with(
        self,
        directory: Path,
        session: SessionState,
        derived: str,
        *,
        status: str | None = None,
        stage_state: dict[str, Any] | None = None,
        jobs: Sequence[dict[str, Any]] | None = None,
        action_items: Sequence[dict[str, Any]] | None = None,
        last_event_seq: int | None = None,
        brief: Brief | None = None,
        variant_downgraded: str | None = None,
        segments: Sequence[dict[str, Any]] | None = None,
        asset_ledger: Sequence[dict[str, Any]] | None = None,
        asset_manifest_derived: bool | None = None,
        progress_nodes: Sequence[dict[str, Any]] | None = None,
        progress_total: int | None = None,
    ) -> SessionState:
        """以现有快照为底，覆盖调用方点名要改的字段。"""
        return SessionState(
            directory=directory,
            brief=session.brief if brief is None else brief,
            stage_state=(
                dict(stage_state) if stage_state is not None
                else dict(session.stage_state)),
            status=session.status if status is None else status,
            variant_downgraded=(
                session.variant_downgraded if variant_downgraded is None
                else variant_downgraded),
            frame_images=session.frame_images,
            created_at=session.created_at,
            updated_at=session.updated_at,
            schema_version=session.schema_version,
            session_id=derived,
            revision=session.revision,
            last_event_seq=(
                session.last_event_seq if last_event_seq is None
                else last_event_seq),
            jobs=tuple(jobs) if jobs is not None else session.jobs,
            action_items=(
                tuple(action_items) if action_items is not None
                else session.action_items),
            segments=(
                tuple(segments) if segments is not None
                else session.segments),
            asset_ledger=(
                tuple(asset_ledger) if asset_ledger is not None
                else session.asset_ledger),
            asset_manifest_derived=(
                session.asset_manifest_derived if asset_manifest_derived is None
                else bool(asset_manifest_derived)),
            progress_nodes=(
                tuple(progress_nodes) if progress_nodes is not None
                else session.progress_nodes),
            progress_total=(
                session.progress_total if progress_total is None
                else int(progress_total)),
        )

    def list_sessions(
        self, *, limit: int = 50, cursor: str | None = None
    ) -> SessionPage:
        limit = max(1, min(limit, 200))
        summaries: list[SessionSummary] = []
        if self.root.is_dir():
            for path in self.root.glob(f"**/{SESSION_FILENAME}"):
                directory = path.parent
                session_id = directory.resolve().relative_to(
                    self.root.resolve()).as_posix()
                try:
                    session = load_session(directory)
                except ValueError as exc:
                    # 单个损坏文件不许炸掉整个列表；它也不许静默消失（留日志）。
                    logger.warning("会话文件损坏，列表已跳过：%s（%s）", directory, exc)
                    continue
                if session is None:
                    continue
                legacy = (session.schema_version != WORKBENCH_SCHEMA_VERSION
                          or not session.session_id)
                summaries.append(self._summary(session_id, session, legacy))
        # 两趟稳定排序：先按 id 升序，再按 updated_at 降序。
        summaries.sort(key=lambda item: item.session_id)
        summaries.sort(key=lambda item: item.updated_at, reverse=True)

        if cursor:
            after = _decode_cursor(cursor)
            summaries = [item for item in summaries if _is_after(item, after)]
        page = summaries[:limit]
        next_cursor = None
        if page and len(summaries) > limit:
            last = page[-1]
            next_cursor = _encode_cursor(last.updated_at, last.session_id)
        return SessionPage(items=page, next_cursor=next_cursor)

    def ensure_can_advance(self, detail: SessionDetail) -> None:
        """推进前的闸门（#217 的作业入口复用这一处判定）。"""
        if detail.legacy:
            raise SessionLegacy("历史会话（legacy）只读，不能起任务。")
        if detail.status == "running":
            raise SessionBusy("会话已有任务在跑；同一会话同时只允许一个任务。")
        if detail.status == "completed":
            raise SessionCompleted("会话已完成，不能再推进。")
        if detail.status == "awaiting_human":
            raise ActionItemPending("会话停在人工待办上，请先提交决定。")


    def session_directory(self, session_id: str) -> Path:
        """会话目录（执行器要在旁边写 ``active-job.json``）。"""
        return self._resolve(session_id)

    def delete_session(self, session_id: str) -> None:
        """整目录删一个会话（#389 / spec #388 会话删除，ADR 0032「目录即会话」的自然延伸）。

        判据顺序刻意如此：先经 ``_resolve`` 落到会话根之内的目录，再经加载口
        ``_load`` 确认它真是会话（主题目录、无会话文件的目录、越界标识、加载口
        读不到一律 404 ``session_not_found``，防删到根外或非会话目录）；legacy
        历史会话没有工作台事件流、也没有可变的运行态，按只读状态同样可删——
        删的是目录不是状态，legacy 的守卫只挡「起任务/改快照」，不挡「清理磁盘」。

        运行中判定与任务启动写成 running 在**同一把存储层会话锁**内完成：
        ``advance`` 的闸门判定与写 running 都在 ``mutate`` 的这把锁里（jobs.py），
        本方法查状态与删目录也在这把锁里持锁完成，先查后删之间不会被新任务插入。
        状态读的是 ``_replay_if_needed`` 补齐后的快照——崩在事件之后时快照落后于
        事件流，盘上旧状态说「不在跑」而真相是 running，只读盘上字段会把正在跑的
        会话目录删掉（ADR 0032 第 5 条的重放口径，与 ``get_session`` 同一条路）。
        """
        # 显式 acquire/release 而非 ``with lock``：``mutate`` 里
        # ``lock = self._lock_for(session_id)`` 紧跟 ``with lock:`` 的两行组合被
        # 既有变异 session_lock_off 当唯一锚点钉着；这里再写一份同字面会让锚点
        # 在文件里出现两次而失效（2026-12-10 本票实测被锚点守卫当场拦下）。
        lock = self._lock_for(session_id)
        lock.acquire()
        try:
            try:
                self._replay_if_needed(session_id)
            except ValueError:
                # 加载口的自校验（session_id 与目录不符 / 状态非法）读不到即可删的
                # 会话，按「它根本不是一个可读会话」处理回 404，绝不凭目录存在就删。
                raise SessionNotFound(f"会话不存在：{session_id}") from None
            directory, session, _derived, legacy = self._load(session_id)
            if not legacy and session.status == "running":
                raise SessionBusy("会话有任务在跑，等它停下再删除。")
            # 删整目录（含全部产物、素材、段账与事件流）；会话目录外的落点
            # （长期素材库副本、导演台段缓存）物理上不在这个目录里，不跟删。
            # 不写删除事件、不留登记、不设回收站（spec #388 明示，防误删靠前端确认）。
            shutil.rmtree(directory)
            # 锁条目**不随目录摘除**（#388 复审）：持锁时 pop 会让排队者继续等旧锁、
            # 新调用者拿到一把新锁，两者同时进临界区。同一受保护资源的锁对象必须
            # 稳定；字典按会话标识缓存，增长以会话数为界，不回收。
        finally:
            lock.release()

    def write_text_artifact(self, session_id: str, name: str, text: str,
                            *, job_id: str | None = None) -> ArtifactInfo:
        """写一份文本产物并登记：写盘与发事件只此一处，后来的产出方照这条入口走。

        先落盘再登记——事件说的必须是已经发生的事实，反过来会让订阅者拿到一个
        还不存在的产物标识。
        """
        if _text_spec(name) is None:
            raise ValueError(f"不是文本产物名：{name!r}")
        directory = self.session_directory(session_id)
        atomic_write_text(directory / name, text)
        return self.register_artifact(session_id, name, job_id=job_id)

    def register_artifact(self, session_id: str, name: str, *,
                          job_id: str | None = None) -> ArtifactInfo:
        """产物登记的唯一入口：文件必须已在盘上，这里只发 ``artifact.created``。

        产物清单本身从目录现扫（``_artifacts``），事件是给订阅者的「它出现了」信号；
        重复产出同名文件是真实的第二次创建，每次都发，不在登记表里去重。
        """
        if artifact_spec(name) is None:
            raise ArtifactNotFound(f"不是登记范围内的产物名：{name!r}")
        directory = self.session_directory(session_id)
        path = self._artifact_path(directory, name)
        if path is None:
            raise ArtifactNotFound(f"产物不存在：{session_id}/{name}")
        info = _artifact_info(session_id, name, path)
        self.record_events(session_id, [EventDraft(
            "artifact.created",
            {"artifact_id": info.artifact_id, "kind": info.kind, "name": info.name},
            job_id=job_id)])
        return info

    def read_artifact_text(self, artifact_id: str) -> tuple[ArtifactInfo, str]:
        """文本产物全文；``artifact_id`` = ``<session_id>/<文件名>``（spec §7 / §10）。

        媒体类与越界标识共用 404：能区分「不存在」与「越界」就等于泄漏登记根之外
        是否真有文件（spec §12）。
        """
        session_id, name = _split_artifact_id(artifact_id)
        # 切分已保证名字在登记范围内；这里排除的是媒体形态（成片不按文本读）。
        if _text_spec(name) is None:
            raise ArtifactNotFound(f"没有可读的文本产物：{artifact_id}")
        try:
            directory = self.session_directory(session_id)
        except SessionNotFound as exc:
            # 产物端点不回报「会话存在与否」：越界、不存在的会话与不存在的文件同码。
            raise ArtifactNotFound(f"产物不存在：{artifact_id}") from exc
        path = self._artifact_path(directory, name)
        if path is None:
            raise ArtifactNotFound(f"产物不存在：{artifact_id}")
        size = path.stat().st_size
        if size > ARTIFACT_MAX_BYTES:
            raise ArtifactTooLarge(
                f"文本产物 {artifact_id} 有 {size} 字节，超过 "
                f"{ARTIFACT_MAX_BYTES} 字节上限。")
        return _artifact_info(session_id, name, path), path.read_text(encoding="utf-8")

    def is_media_artifact(self, artifact_id: str) -> bool:
        """该名字按**媒体**形态读吗（False ⇒ 纯文本 + 1 MiB 上限）。

        形态由登记表派生，端点不再抄第二份白名单（#222 §7）。名字不在登记范围
        内就 404，与读内容同码。
        """
        _session_id, name = _split_artifact_id(artifact_id)
        return _media_spec(name) is not None

    def resolve_artifact_media(self, artifact_id: str) -> MediaResource:
        """媒体产物的可读字节（#222 §7）：与素材共用同一套 Range 口径。"""
        session_id, name = _split_artifact_id(artifact_id)
        spec = _media_spec(name)
        if spec is None:
            raise ArtifactNotFound(f"没有可读的媒体产物：{artifact_id}")
        try:
            directory = self.session_directory(session_id)
        except SessionNotFound as exc:
            raise ArtifactNotFound(f"产物不存在：{artifact_id}") from exc
        path = self._artifact_path(directory, name)
        if path is None:
            raise ArtifactNotFound(f"产物不存在：{artifact_id}")
        stat = path.stat()
        return MediaResource(
            path=path,
            media_type=cast(str, spec.media_type),
            size=stat.st_size,
            mtime=stat.st_mtime,
            # 不哈希成片：一次请求读几百 MiB 换个缓存标识不值，mtime+大小够本机用。
            etag=f"{stat.st_mtime_ns:x}-{stat.st_size:x}",
            filename=name,
        )

    def _artifact_path(self, directory: Path, name: str) -> Path | None:
        """解析成真实文件并确认仍在登记根之下；符号链接逃逸返回 ``None``。

        登记表里的名字要么是固定名，要么是 ``segments/shot-NN.md``——都不含
        ``..``；这里再解析一次是因为**文件本身**可能是指向根外的符号链接，
        名字合法不代表落点在根内。
        """
        path = (directory / name).resolve()
        if not path.is_file() or not _is_within(path, self.root.resolve()):
            return None
        return path

    def ensure_upload_target(self, session_id: str) -> None:
        """上传前的会话判定：存在且非 legacy（#222 §5.2 的第一条）。

        单独成方法是为了让路由能在**读请求体之前**就把 404/409 发出去：先收完 512 MiB
        再告诉对方「这个会话不存在」没有道理，也不是 spec 的检查顺序。

        **起跑锁不在这里**：同一个端点既收参考素材登记，也收素材图与段视频回交
        （#256/#258，那时会话早已离开 ``created``）。锁只挡**台账登记**，见
        ``_ensure_asset_writable``——把它挪到这层会把整条回交路径一起锁死。
        """
        _directory, _session, _derived, legacy = self._load(session_id)
        if legacy:
            raise SessionLegacy("历史会话（legacy）只读，不能上传素材。")

    @staticmethod
    def _ensure_asset_writable(session: SessionState) -> None:
        """台账**撤销**的时间锁：起跑（离开 ``created``）后不能删行（#282）。

        只管撤销：登记改走位置锁（``_asset_position_lock``）——派生集合由流程定，
        删掉一行就与阶段 1 写下的清单对不上；而交图本来就是循环里的事，不该一起锁死。
        没有台账的会话（base 与导演台 t2v/i2v/fl2v）整条判据对它是空操作。
        """
        if (route_capabilities(session.brief).uses_asset_ledger
                and session.status != "created"):
            raise AssetLocked(
                "参考素材只能在起跑前撤销：会话已经开始，删掉一行就与阶段 1 写下的"
                "素材清单对不上。")

    @staticmethod
    def _asset_position_lock(
        session: SessionState, ledger: Sequence[Mapping[str, Any]], asset_kind: str,
    ) -> None:
        """位置锁（#279 §素材分区 / #282 / #284）：起跑后带语义名的登记只留**补交口**。

        放行返回 ``None``，拒绝抛 ``AssetLocked``（409）。四档判据：

        - 还没起跑（created）：放行——API 层的普通上传仍可用（台账路线 UI 不给入口）；
        - **Picture 一律拒**：交图只能走素材待办卡，那条路会置校对键并触发读图校对；
          从这里进来的图没人校过，写进台账就是一条「有 ``asset_id``、却不守信」的行
          （spec §12：ref 的上传口只负责循环之后的视频/音频补交）；
        - 循环已走完、补交待办未落定：Video / Audio 放行（#284 的唯一放宽）；
        - 其余（循环中交视频/音频、补交口已落定）：409。

        错误文案指向**待办卡**而不是只说「不许」：用户手里那张图该去哪儿交，是这条
        锁唯一需要回答的问题。
        """
        if (not route_capabilities(session.brief).uses_asset_ledger
                or session.status == "created"):
            return
        if ASSET_KIND_TO_REFERENCE.get(asset_kind) == KIND_PICTURE:
            raise AssetLocked(
                "参考图请在素材待办卡上把图交回：系统会读图校对；带语义名的直接"
                "上传不经过校对，不会被当作这一件的正本。")
        if not unsettled_picture_entries(ledger):
            if asset_extra_pending(session.action_items):
                return
            raise AssetLocked(
                "素材循环已经结束：参考素材只能在循环里逐件交回，不能再登记新的。")
        raise AssetLocked(
            "素材循环还没走完：视频/音频请在循环结束后的补交待办上补交。")

    def list_assets(self, session_id: str) -> list[Asset]:
        """会话的素材清单（目录现扫）；会话不存在与产物清单同口径，一律 404。"""
        directory, _session, derived, _legacy = self._load(session_id)
        return _assets_of(derived, directory, self.root.resolve())

    def resolve_asset_media(self, asset_id: str) -> MediaResource:
        """把 ``<会话标识>/<16 位内容哈希>`` 解析成可读字节的素材文件。

        ``asset_id`` 只认 §5.4 的形态（哈希前缀、无扩展名）：扩展名由磁盘上的文件
        决定，客户端拼 URL 时不该猜它。非素材命名形态、根外落点、符号链接逃逸与
        不存在的素材一律 ``asset_not_found``（#222 §8，与产物读取同一取舍）。
        """
        session_id, _, hash16 = asset_id.rpartition("/")
        if not session_id or _ASSET_ID_RE.match(hash16) is None:
            raise AssetNotFound("素材标识必须形如 <会话标识>/<16 位内容哈希>。")
        try:
            directory, _session, derived, _legacy = self._load(session_id)
        except SessionNotFound as exc:
            raise AssetNotFound(f"素材不存在：{asset_id}") from exc
        root = self.root.resolve()
        assets_dir = directory / ASSETS_DIRNAME
        # 前缀碰撞时同一哈希可能对应多个扩展名文件；按名字排序取第一个，结果稳定。
        for candidate in sorted(assets_dir.glob(f"{hash16}.*")):
            found = _resolved_asset_file(candidate, root)
            if found is None:
                continue  # 边车（.json）、临时文件与根外落点都落选
            resolved, match = found
            asset = _asset_from_path(derived, resolved, root)
            if asset is None:
                continue
            stat = resolved.stat()
            return MediaResource(
                path=resolved,
                media_type=ASSET_MEDIA_TYPES[match.group("ext")],
                size=stat.st_size,
                mtime=stat.st_mtime,
                etag=match.group("hash"),
                filename=asset.name,
            )
        raise AssetNotFound(f"素材不存在：{asset_id}")

    def resolve_frame_asset(self, session_id: str, asset_id: str) -> Path:
        """把帧槽里的 ``asset_id`` 解析成本会话 ``assets/`` 下的图片文件（D4 spec §9）。

        与 ``resolve_asset_media`` 的分工：那个服务**读字节**（404 语义、标识里自带
        会话），这个服务**写决议**（422 语义、必须正是 URL 里那个会话、必须是图片）。
        「什么算素材」仍只判定一次（``_resolved_asset_file`` 那条路），这里只叠加
        会话归属与类型，不另写一份命名规则。
        """
        return self._resolve_owned_image(
            session_id, asset_id, FrameInvalid, "帧槽",
            missing_is_not_found=False)

    def resolve_image_asset(self, session_id: str, asset_id: str) -> Path:
        """把素材循环交回的 ``asset_id`` 解析成本会话的图片文件（D7 spec §6.3）。

        与 ``resolve_frame_asset`` 同一个判据、不同的错误码：素材图不合格的出路是
        「重新生成一张再交」，与帧槽填错不是一回事，前端要分得开；本会话里**不存在**
        的那一件也归 404 ``asset_not_found``（D7 §13）。
        """
        return self._resolve_owned_image(
            session_id, asset_id, AssetImageInvalid, "素材图",
            missing_is_not_found=True)

    def _resolve_owned_image(self, session_id: str, asset_id: str,
                             error: type[WorkbenchError], what: str, *,
                             missing_is_not_found: bool) -> Path:
        """归属 + 类型两道的单一声明：两个图片写入口共用，不各写一遍。

        「本会话里没有这一件」的码**按路线不同**（``missing_is_not_found``）：
        D4 spec §12 的帧槽是已验收的 422 ``frame_invalid``，D7 spec §13 的素材循环
        是 404 ``asset_not_found``。两边都是各自 spec 的原文，这里故意不折中成同一
        行为——改其中一边要先改对应的 spec，再改这个开关。

        「前缀不属于本会话」两侧一致回 ``error``（422）：能区分就等于给了一个探测
        别人会话素材的 oracle。
        """
        prefix, _, _hash16 = asset_id.rpartition("/")
        if prefix != session_id:
            raise error(f"{what}引用的素材不属于本会话：{asset_id}")
        try:
            resource = self.resolve_asset_media(asset_id)
        except AssetNotFound:
            if missing_is_not_found:
                raise
            raise error(f"{what}引用的素材不存在：{asset_id}") from None
        except WorkbenchError as exc:
            raise error(f"{what}引用的素材不存在：{asset_id}") from exc
        if not resource.media_type.startswith("image/"):
            raise error(f"{what}只接受图片素材（收到 {resource.media_type}）：{asset_id}")
        return resource.path

    def resolve_video_asset(self, session_id: str, asset_id: str) -> MediaResource:
        """把段视频待办的 ``video_asset_id`` 解析成本会话的 mp4 素材（D6 spec §8）。

        与 ``resolve_frame_asset`` 同一条路：归属必须正是 URL 里那个会话、类型收窄；
        差别只在要求 ``video/mp4``——spec §8 的「容器是 mp4」是**硬判据**（webm 之类
        同是视频但下游剥帧/拼接口径不同）。「什么算素材」仍只由 ``resolve_asset_media``
        判定一次，这里不另写命名规则。
        """
        return self._resolve_owned_media(
            session_id, asset_id, media_type="video/mp4",
            error=SegmentVideoInvalid, noun="段视频素材",
            label="本段视频", container="mp4")

    def resolve_pack_asset(self, session_id: str, asset_id: str) -> MediaResource:
        """把交付待办的 ``pack_asset_id`` 解析成本会话的 zip 素材（D8 §12 / #266）。

        与 ``resolve_video_asset`` 同一条路：归属必须正是 URL 里那个会话、类型收窄到
        ``application/zip``。缺件与类型不符都回 ``archive_invalid``——前端对这两种
        情形的出路相同（换一份包），分码只会让人以为要改代码。
        """
        return self._resolve_owned_media(
            session_id, asset_id, media_type="application/zip",
            error=ArchiveInvalid, noun="最终包素材",
            label="最终包", container="zip")

    def _resolve_owned_media(
        self, session_id: str, asset_id: str, *, media_type: str,
        error: type[WorkbenchError], noun: str, label: str, container: str,
    ) -> MediaResource:
        """归属 + 媒体类型的单一声明：段视频与交付最终包共用，不各写一遍。

        ``noun`` 进「不属于本会话 / 不存在」两句（主体是「素材」），``label`` 与
        ``container`` 进类型不符那句（主体是「这一段」）。错误码从 ``error`` 传入，
        两边的码与消息逐字保持不变——它们各自是 spec 的原文。
        「前缀不属于本会话」回 ``error``：能区分就等于给了一个探测别人会话素材的 oracle。
        """
        prefix, _, _hash16 = asset_id.rpartition("/")
        if prefix != session_id:
            raise error(f"{noun}不属于本会话：{asset_id}")
        try:
            resource = self.resolve_asset_media(asset_id)
        except WorkbenchError as exc:
            # 不存在与不可读同码：能区分就等于给了一个探测他会话素材的 oracle。
            raise error(f"{noun}不存在：{asset_id}") from exc
        if resource.media_type != media_type:
            raise error(
                f"{label}必须是 {container} 容器（收到 {resource.media_type}）：{asset_id}")
        return resource

    def store_asset(
        self,
        session_id: str,
        source: BinaryIO,
        *,
        filename: str = "",
        semantic_name: str = "",
        idempotency_key: str | None = None,
    ) -> tuple[Asset, bool]:
        """把一份上传写进 ``<会话目录>/assets``；返回 ``(素材, 是否幂等重放)``。

        顺序照 #222 §5.2：会话存在且非 legacy → 嗅探（顺带定上限）→ 边写边判超限。
        嗅探**先于**读完整份内容：类型不在白名单就立刻 415，不陪一份 512 MiB 的垃圾
        走完全程。

        同一个端点收两种东西，判据只有一个：**带语义名 = 登记参考素材**（D7 §4.2，
        ref 专属）——语义名会话内唯一、容量按台账 9/3/3/12 在落盘前就 422、起跑后
        不再接受登记；**不带语义名 = 普通素材**——ref 与 base 行为一致，不记账、不
        编号、不进容量、不受起跑锁（素材图与段视频回交走这条，#256/#258）。base
        会话带语义名是 422 ``asset_name_invalid``：它没有台账可登记。

        「流式」的边界要说清：multipart 的解析由 Starlette 完成，>1 MiB 的部件先落
        **系统临时目录**里的 SpooledTemporaryFile——那一层不归本函数管（#222 §13 已
        记录）。这里保证的是「从部件到会话目录」这一段逐块搬运、逐块计数、超限即停，
        整份内容从不进内存。

        幂等键的指纹是**完整内容哈希**：同一个键配另一份内容属于冲突，不能把第一次的
        素材冒充成第二次的答案（与建会话的 ``idempotency_conflict`` 同一口径）。指纹
        就是内容本身，所以重放判定只能在读完之后——那一次仍会先落临时文件再删掉；
        「不重复写盘」说的是**正式正本**一份都不多写（#222 §5.3 的去重同款）。
        """
        # 会话判定与路由共用一处（``ensure_upload_target``）：两处各写一遍 legacy
        # 判据时，改判据的人只会改到一处。
        self.ensure_upload_target(session_id)
        directory, session, derived, _legacy = self._load(session_id)
        # #459：是否登记台账只从能力描述符取（ref 与导演台 r2v 为真，其余路线不登记）。
        uses_ledger = route_capabilities(session.brief).uses_asset_ledger
        semantic_name = semantic_name.strip()
        # **带语义名 = 登记参考素材；不带 = 普通素材**（用户 2026-11-13 裁定）。
        # 同一个端点也收素材图与段视频回交（#256/#258），那时会话早已离开 created；
        # 按「起跑就锁全部上传」会把这些回交一起锁死，所以台账约束只挂在登记这条路上。
        registering = bool(semantic_name)
        if registering:
            if not uses_ledger:
                raise AssetNameInvalid(
                    "这条路线没有参考素材台账：语义名只对 ref 与导演台 r2v 有效。")
            # 名字不合格不该陪一份 512 MiB 的字节流跑完整条通路。
            _validate_semantic_name(semantic_name)
        assets_dir = directory / ASSETS_DIRNAME
        tmp = assets_dir / f"{ASSET_TMP_PREFIX}{secrets.token_hex(8)}"
        digest = hashlib.sha256()
        total = 0
        kind = ""
        ext = ""
        limit = 0
        try:
            try:
                assets_dir.mkdir(parents=True, exist_ok=True)
                handle = tmp.open("wb")
            except OSError as exc:
                raise StorageUnavailable(f"素材目录写不进去：{exc}") from exc
            with handle:
                while True:
                    chunk = source.read(ASSET_CHUNK_BYTES)
                    if not chunk:
                        break
                    if not ext:
                        sniffed = _sniff_asset(chunk[:ASSET_SNIFF_BYTES])
                        if sniffed is None:
                            raise UnsupportedMediaType(
                                "认不出上传内容的类型：只接受 PNG / JPEG / WebP 图片、"
                                "MP4 / WebM 视频、WAV / MP3 音频与 ZIP 导演包。")
                        kind, ext = sniffed
                        _check_declared_extension(filename, ext)
                        limit = ASSET_KIND_LIMITS[kind]
                        if registering:
                            # ZIP 是导演包的上传通道，不是参考素材类型：台账只有
                            # picture/video/audio 三型，硬记会在这里 KeyError 成 500。
                            if kind not in ASSET_KIND_TO_REFERENCE:
                                raise UnsupportedMediaType(
                                    "ZIP 归档不能登记为参考素材：参考素材只收图片 / "
                                    "视频 / 音频，导演包请不带语义名上传。")
                            # 位置锁先判一次：不许登记的请求不值得陪它搬完整份字节
                            # （锁内还会权威地再判一次，#282）。能走到这一行就一定会
                            # 新增一行台账，容量按「现有 + 这一行」算。
                            self._asset_position_lock(
                                session, session.asset_ledger, kind)
                            # 快速失败：拿当前台账快照先判一次，超限就不搬剩余字节。
                            # 权威判定在会话锁内再做一次（并发上传可能同时通过这一关）。
                            _check_ref_capacity(
                                [*session.asset_ledger,
                                 _ledger_entry(
                                     semantic_name, kind,
                                     _next_number(session.asset_ledger, kind),
                                     "", "")],
                                where="上传参考素材")
                    # 先判后写：超限的那一块一个字节都不落盘，残片也不会长过上限。
                    if total + len(chunk) > limit:
                        raise AssetTooLarge(
                            f"素材超过 {kind} 类型的 {limit} 字节上限，已中止写入。")
                    handle.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
            if not ext:
                raise UnsupportedMediaType("上传内容为空：无法判定类型。")
        except OSError as exc:
            # 磁盘满、只读目录：请求本身没错，是这台机器的存储不行（#222 §10 的 507）。
            _unlink_quietly(tmp)
            raise StorageUnavailable(f"素材落盘失败：{exc}") from exc
        except BaseException:
            # 任何失败（超限、客户端断开）都不许留下残片。
            _unlink_quietly(tmp)
            raise

        hash_full = digest.hexdigest()
        hash16 = hash_full[:ASSET_HASH_CHARS]
        target = assets_dir / f"{hash16}.{ext}"
        registry = self.session_registry(session_id)
        with self._lock_for(session_id):
            if idempotency_key:
                cached = registry.replay(idempotency_key, fingerprint=hash_full)
                if cached is not None:
                    _unlink_quietly(tmp)
                    return Asset.model_validate(cached), True
            # 锁内重新读一次：另一次并发上传可能已经改了台账；起跑也可能刚好发生
            # （``ensure_upload_target`` 是进入锁之前的事）。
            _directory2, fresh, _derived2, _legacy2 = self._load(session_id)
            ledger = [dict(entry) for entry in fresh.asset_ledger]
            registered = ledger
            if registering:
                try:
                    registered = self._register_ledger_entry(
                        fresh, ledger, semantic_name=semantic_name,
                        asset_id=f"{derived}/{hash16}", sha256=hash_full,
                        asset_kind=kind)
                except BaseException:
                    _unlink_quietly(tmp)
                    raise
            if target.exists():
                # 去重：同内容不产生第二份文件，``created_at`` 保持首次（#222 §5.3）。
                _unlink_quietly(tmp)
            else:
                try:
                    os.replace(tmp, target)
                except OSError as exc:
                    _unlink_quietly(tmp)
                    raise StorageUnavailable(f"素材落盘失败：{exc}") from exc
            sidecar = target.with_suffix(".json")
            if not sidecar.exists():
                # 先正本后边车（#222 §5.3）：崩在两者之间只留孤儿正本，启动时补边车。
                try:
                    atomic_write_text(sidecar, _asset_sidecar(
                        _display_name(filename, _asset_default_name(hash16, ext)),
                        kind, target.stat().st_size,
                        datetime.now(timezone.utc).isoformat()))
                except OSError as exc:
                    # 正本已在盘上、列表也能按最小形态读出它，但这次请求确实没完整落盘；
                    # 按存储错误回报，别让调用方以为一切正常（重发会走去重补上边车）。
                    raise StorageUnavailable(f"素材边车写入失败：{exc}") from exc
            asset = _asset_from_path(derived, target, self.root.resolve())
            if asset is None:
                raise StorageUnavailable(f"素材落盘后读不回来：{target.name}")
            if registering:
                # 上传响应带台账分配的编号（D7 §12「返回编号与类型」）；类型仍是
                # 嗅探类型，官方三型见详情里的 brief.refs。
                entry = next(item for item in registered
                             if item["asset_id"] == asset.asset_id)
                asset = asset.model_copy(update={"number": int(entry["number"])})
                # 台账与快照同一次落盘完成：正本已经在了，登记不能只留在内存里。
                self._state_with(directory, fresh, derived,
                                 asset_ledger=registered).save()
            if idempotency_key:
                registry.record(idempotency_key, fingerprint=hash_full,
                                response=asset.model_dump(mode="json"))
            return asset, False

    def ensure_ref_capacity(
        self, entries: Sequence[Mapping[str, Any]], *, where: str,
    ) -> None:
        """按给定台账现算 9/3/3/12 并点名超限档（#279 §补交口 / #284）。

        与上传时那道闸共用 ``ref_capacity`` 这一份数字与文案；补交口落定那一刻再算
        一次，是因为「注入卡与段内子集以这份快照为准，此后不再接受增补」——快照要
        在落定时就是合法的，而不是靠每次上传各判一半拼出来。
        """
        _check_ref_capacity([dict(entry) for entry in entries], where=where)

    def _register_ledger_entry(
        self,
        session: SessionState,
        ledger: list[dict[str, Any]],
        *,
        semantic_name: str,
        asset_id: str,
        sha256: str,
        asset_kind: str,
    ) -> list[dict[str, Any]]:
        """把一次带语义名的上传登记进台账，返回新台账（不落盘）。

        四道判据都在会话锁内跑：位置锁（#282）、语义名唯一、同一份内容不重复登记
        （``asset_duplicate``）与容量 9/3/3/12。**每一次放行的登记都新增一行**——
        起跑后的 Picture 由位置锁直接拒（交图走素材待办卡）；能走到这里的只有
        created 状态下的普通上传（API 仍允许，UI 对台账路线不再摆上传框）与
        循环结束后的视频/音频补交。阶段 1 收尾的派生会整段替换 Picture 行，
        预上传的旧 Picture 不会沿用到素材循环。
        """
        self._asset_position_lock(session, ledger, asset_kind)
        if any(str(entry["name"]) == semantic_name for entry in ledger):
            raise AssetNameInvalid(
                f"语义名「{semantic_name}」在本会话已用过：参考素材的语义名必须唯一。")
        if any(str(entry["asset_id"]) == asset_id for entry in ledger):
            raise AssetDuplicate(
                f"同一份素材已经在台账里（{asset_id}）：请换一份内容，或删掉旧登记。")
        updated = _renumber_ledger(
            [*ledger, _ledger_entry(semantic_name, asset_kind,
                                    _next_number(ledger, asset_kind), asset_id,
                                    sha256)])
        _check_ref_capacity(updated, where="上传参考素材")
        return updated

    def delete_asset(self, session_id: str, asset_id: str) -> None:
        """撤销一条参考素材**登记**并删掉它的正本（D7 §4.2，用户 2026-11-13 裁定新增）。

        只认台账里登记过的素材：台账外的 asset_id（含普通上传的素材图、段视频）一律
        404 ``asset_not_found``——删除撤销的是「登记」，不是「文件」；#256/#258 回交的
        普通素材不是参考素材，不该被这个端点摘掉。

        ``asset_id`` 与 ``GET /api/v1/media/{asset_id}`` 同形：``<会话标识>/<16 位哈希>``。
        拒法各有自己的码：base 会话调它 → ``route_mismatch``；不在台账里 → 404；
        **在台账里但已起跑** → ``asset_locked``（判据顺序如此：先说「没有这条登记」，
        再说「这条现在不能动」）。
        """
        directory, session, derived, legacy = self._load(session_id)
        if legacy:
            raise SessionLegacy("历史会话（legacy）只读，不能删除素材。")
        if not route_capabilities(session.brief).uses_asset_ledger:
            raise RouteMismatch(
                "这条路线没有参考素材台账：只有 ref 会话与导演台 r2v 的素材能删。")
        prefix, _, hash16 = asset_id.rpartition("/")
        if prefix != derived or _ASSET_ID_RE.match(hash16) is None:
            raise AssetNotFound(f"素材不存在：{asset_id}")
        with self._lock_for(session_id):
            # 锁内重读：起跑与另一次删除都可能刚好发生。
            directory, fresh, derived, _legacy = self._load(session_id)
            if not route_capabilities(fresh.brief).uses_asset_ledger:
                raise RouteMismatch(
                    "这条路线没有参考素材台账：只有 ref 会话与导演台 r2v 的素材能删。")
            ledger = [dict(entry) for entry in fresh.asset_ledger]
            remaining = [entry for entry in ledger
                         if str(entry["asset_id"]) != asset_id]
            if len(remaining) == len(ledger):
                raise AssetNotFound(f"素材不存在：{asset_id}")
            # 起跑锁只挡「撤销登记」：先确认它真在台账里，再判能不能动。
            self._ensure_asset_writable(fresh)
            # 先落台账再删文件：台账是唯一真源，反过来会在「已删文件、台账还在」的
            # 窗口里让详情指向一份读不到的素材。
            self._state_with(directory, fresh, derived,
                             asset_ledger=_renumber_ledger(remaining)).save()
            for candidate in sorted((directory / ASSETS_DIRNAME).glob(f"{hash16}.*")):
                try:
                    candidate.unlink()
                except OSError as exc:
                    # 台账已经不再引用它：残留文件不影响任何读法，只记一行。
                    logger.warning("删除素材文件失败（台账已摘除）：%s（%s）",
                                   candidate, exc)

    def replace_asset(self, session_id: str, asset_id: str, *,
                      new_asset_id: str, new_sha256: str) -> list[dict[str, Any]]:
        """同号替换一件参考素材的正本（#434）：只改台账一行，不动编号、语义名与状态。

        这是「替换素材」这个动作的存储层一半：触发面（上传替换件、作废引用段、
        重打导演包）住 ``api.jobs.JobRunner.replace_director_asset``，它在调用前
        已按子集表反查出引用集并判完失败文案。这里只做四件落盘事，且每一件的
        顺序都是契约：

        1. 校验新件属于本会话、是一张已落盘的普通素材（``resolve_image_asset``
           同一入口；归属错／不存在／非图片各自点名）；
        2. 锁内重读台账，认 ``asset_id`` 那一行（不在台账 → 404，与 ``delete_asset``
           同口径，不给探测他会话的 oracle）；
        3. 同号替换 ``asset_id`` 与 ``sha256``——编号、语义名、状态、轮次原样保留：
           替换是「这件素材换了正本」，不是「重新登记一件」；序号是子集表与预算
           对齐的键，动它就把引用集也一起改写了（同一语义一处口径）；
        4. 先落台账再返回（台账是唯一真源）；旧正本文件留着不删——已打的导演包
           里还嵌着它，删了只会让「替换前包」变成读不出的残片（与删除登记时
           「先落台账再删文件」是同一条方向的反面：这里替换不删，等强制重打包
           成功后以包内新图为准）。

        返回全份新台账（调用方照它落 ``asset-ledger.json`` 给打包器，两处各拼
        一份正本解析就是第二份口径——与 ``_materialize_director_asset_ledger``
        同纪律，这里只把「正本解析」留给调用方）。

        为什么单独立一个方法而不是把替换塞进 ``store_asset`` 的登记路：登记路
        一行新增、容量现算、语义名唯一——替换是同号改一行，复用它会把新件
        编成新号（语义名已用过直接 422），正是 #434 的「触发面与作废面要分得开」。
        """
        self.ensure_upload_target(session_id)
        new_path = self.resolve_image_asset(session_id, new_asset_id)
        _ = new_path  # 归属与类型判定已由 ``resolve_image_asset`` 完成，这里只借它的结论。
        with self._lock_for(session_id):
            # 锁内重读：另一次替换或删行可能刚好发生；起跑状态也可能刚变。
            directory, fresh, derived, _legacy = self._load(session_id)
            ledger = [dict(entry) for entry in fresh.asset_ledger]
            for entry in ledger:
                if str(entry.get("asset_id")) == asset_id:
                    break
            else:
                raise AssetNotFound(f"素材不存在：{asset_id}")
            entry["asset_id"] = new_asset_id
            entry["sha256"] = new_sha256
            # 台账先落盘：调用方拿着这份新台账去重打导演包，包失败时盘上是
            # 「新正本已登记、旧包还在」——重打可重试，不会留半旧半新的子集表。
            self._state_with(directory, fresh, derived,
                             asset_ledger=ledger).save()
            return [dict(row) for row in ledger]

    def cleanup_assets(self) -> None:
        """启动清理（#222 §5.3）：删崩溃残留的 ``.tmp-*``，给孤儿正本补最小边车。

        为什么在启动做：「残片不出现在列表里」已由命名规则保证（见 ``_assets_of``），
        这里要的是**把盘上的垃圾清掉**，而崩溃残留只可能来自上一个进程。单个文件读写
        失败不阻断启动——与 ``list_sessions`` 跳过坏文件是同一个取舍。
        """
        if not self.root.is_dir():
            return
        for path in self.root.glob(f"**/{ASSETS_DIRNAME}/*"):
            try:
                if not path.is_file():
                    continue
                if path.name.startswith(ASSET_TMP_PREFIX):
                    _unlink_quietly(path)
                    continue
                match = _ASSET_NAME_RE.match(path.name)
                if match is None:
                    continue
                known = _ASSET_FORMATS.get(match.group("ext"))
                if known is None:
                    continue
                sidecar = path.with_suffix(".json")
                if sidecar.exists():
                    continue
                hash16 = match.group("hash")
                stat = path.stat()
                atomic_write_text(sidecar, _asset_sidecar(
                    _asset_default_name(hash16, match.group("ext")), known[0],
                    stat.st_size,
                    datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()))
            except OSError as exc:
                logger.warning("启动清理素材时跳过：%s（%s）", path, exc)

    def session_directories(self) -> list[Path]:
        """登记根下所有会话目录；单个坏文件由调用方自己决定怎么跳过。"""
        if not self.root.is_dir():
            return []
        return sorted(path.parent for path in self.root.glob(f"**/{SESSION_FILENAME}"))

    def mutate(
        self,
        session_id: str,
        mutator: Callable[[SessionDetail], dict[str, Any] | None],
        *,
        events: Sequence[EventDraft] = (),
    ) -> SessionDetail:
        """在会话锁内读-改-写：``mutator`` 拿到**当前**详情，返回要覆盖的字段。

        为什么需要回调而不是先 ``get_session`` 再 ``update``：调用方（执行器的进度写与
        取消请求）来自不同线程，两次文件读之间别人可能已经写过。把读也放进临界区，
        「找 job → 改字段 → 写回」才是原子的（#217 复审：取消标记曾被下一次进度写盖掉）。
        可覆盖的字段是 ``status`` / ``stage_state`` / ``jobs`` / ``action_items`` /
        ``brief`` / ``variant_downgraded`` / ``segments`` / ``asset_ledger`` /
        ``asset_manifest_derived``（#219 起阶段 2 收尾要把生效
        变体与降级事实一起写回，绕开会话锁用 ``update_session_file`` 会把并发写盖掉；
        D6 起段状态也是快照字段，每次段通过立刻落盘）。

        ``events`` 是这次改动要**一起**落盘的事件（#218）：事件先写、快照后写，且两者
        在同一把锁内——序号分配与状态转移因此不会被别的写者插进来。``mutator`` 返回空
        dict / None 时不写文件、也不写事件（「没事干」的判定只有一处，不会因为带了事件
        就把一次空转记成真的发生过）。没有状态变化的进展用 ``record_events``。
        """
        lock = self._lock_for(session_id)
        with lock:
            self._replay_if_needed(session_id)
            detail = self._detail_unlocked(session_id)
            changes = mutator(detail) or {}
            if not changes:
                return detail
            directory, session, derived, legacy = self._load(session_id)
            if legacy:
                raise SessionLegacy("历史会话（legacy）只读，不能改写。")
            appended = EventLog(directory, derived).append(events)
            # 进度完成态随同批事件折进快照（#416）：写入与重放共用
            # ``apply_progress_events`` 一处，快照因此永远是「刷新也读得到」的真源。
            progress_nodes, progress_total = apply_progress_events(
                session.progress_nodes, session.progress_total, appended)
            self._state_with(
                directory, session, derived,
                status=changes.get("status"),
                stage_state=changes.get("stage_state"),
                jobs=changes.get("jobs"),
                action_items=changes.get("action_items"),
                brief=changes.get("brief"),
                variant_downgraded=changes.get("variant_downgraded"),
                segments=changes.get("segments"),
                asset_ledger=changes.get("asset_ledger"),
                asset_manifest_derived=changes.get("asset_manifest_derived"),
                progress_nodes=progress_nodes,
                progress_total=progress_total,
                last_event_seq=(
                    appended[-1].seq if appended else session.last_event_seq),
            ).save()
            return self._detail_unlocked(session_id)

    def record_events(
        self, session_id: str, events: Sequence[EventDraft],
    ) -> SessionDetail:
        """只追加事件、不改快照字段（节点开始这类「没有状态变化」的进展）。

        快照仍然重写一次：把 ``last_event_seq`` 推到事件流尾号，否则下一次读取会把刚
        写的这条事件当成缺口，再重放一遍。进度完成态是**唯一例外**（#416）：节点开始
        也要落进快照，否则刷新后「进行中／已跳过」这些状态只剩一条补发事件可猜。
        """
        if not events:
            return self.get_session(session_id)
        with self._lock_for(session_id):
            self._replay_if_needed(session_id)
            directory, session, derived, legacy = self._load(session_id)
            if legacy:
                raise SessionLegacy("历史会话（legacy）只读，不能改写。")
            appended = EventLog(directory, derived).append(events)
            progress_nodes, progress_total = apply_progress_events(
                session.progress_nodes, session.progress_total, appended)
            self._state_with(
                directory, session, derived,
                progress_nodes=progress_nodes,
                progress_total=progress_total,
                last_event_seq=appended[-1].seq,
            ).save()
            return self._detail_unlocked(session_id)

    def update(
        self,
        session_id: str,
        *,
        status: str | None = None,
        stage_state: dict[str, Any] | None = None,
        jobs: list[dict[str, Any]] | None = None,
        action_items: list[dict[str, Any]] | None = None,
    ) -> SessionDetail:
        """补写会话快照的若干字段（``mutate`` 的固定字段版），其余键原样保留。

        为什么绕开 ``save_session``：执行器要在**不重建**会话对象的前提下推进
        （``variant_downgraded`` / ``frame_images`` 等键必须原样留在文件里）；重新构造
        一份缺省值的 ``SessionState`` 会把它们静默抹掉。``revision`` 由 ``save`` 按
        文件现值 +1，与建会话走同一口径。整段读-改-写在会话锁内完成，不会丢并发更新。
        """
        changes: dict[str, Any] = {}
        if status is not None:
            changes["status"] = status
        if stage_state is not None:
            changes["stage_state"] = stage_state
        if jobs is not None:
            changes["jobs"] = jobs
        if action_items is not None:
            changes["action_items"] = action_items
        return self.mutate(session_id, lambda _detail: changes)

    def session_registry(self, session_id: str) -> IdempotencyRegistry:
        """会话级幂等登记表（#217 起复用；建会话用根目录的那份）。"""
        directory = self._resolve(session_id)
        return IdempotencyRegistry(directory / ".idempotency.json")


__all__ = [
    "ActionItemNotFound", "ActionItemOut", "ActionItemPending", "ActionItemResolved", "QCBlocked",
    "ARTIFACT_FINAL_FILM", "ARTIFACT_FIRST_FRAME_PROMPT", "ARTIFACT_LAST_FRAME_PROMPT",
    "ARTIFACT_MAX_BYTES", "ARTIFACT_SCRIPT", "ARTIFACT_SHOT_TABLE",
    "ARTIFACT_SUMMARY_JSON", "ARTIFACT_SUMMARY_MARKDOWN",
    "ARTIFACT_VIDEO_PROMPT", "ARTIFACT_INJECTION_CARD",
    "ARTIFACT_DIRECTOR_FINAL_PACK", "ARTIFACT_DIRECTOR_FINAL_FILM",
    "ArchiveInvalid", "FinalFilmMismatch", "extract_archive_zip",
    "SEGMENT_INJECTION_CARD_KIND", "segment_injection_card_name",
    # 新主干逐镜产物（#406）：逐镜词与逐镜首帧词同目录不同 kind，名字函数一并导出。
    "PER_SHOT_PROMPT_KIND", "SHOT_FIRST_FRAME_PROMPT_KIND", "SHOTS_DIRNAME",
    "per_shot_prompt_name", "shot_first_frame_prompt_name",
    "Asset", "AssetTooLarge",
    "AssetDuplicate", "AssetImageInvalid", "AssetLocked", "AssetNameInvalid",
    "AssetReopenUnsupported", "AssetNotReopenable", "AssetReplaceUnsupported",
    "ASSET_PROMPT_KIND", "ASSET_LEDGER_STATUS_PASSED", "ASSET_PROOFREAD_KEY",
    "asset_prompt_name", "parse_asset_prompt", "asset_restore_candidate",
    "ASSET_LEDGER_STATUS_PENDING", "ASSET_LEDGER_STATUS_REGISTERED",
    "ASSET_LEDGER_STATUS_ABANDONED",
    "ASSET_LEDGER_SOURCE_DERIVED", "ASSET_LEDGER_SOURCE_UPLOADED",
    "derived_asset_rows", "merge_derived_rows", "unsettled_picture_entries",
    "RefCapacityExceeded", "RouteMismatch", "CacheOutOfRoot",
    "ArtifactInfo", "ArtifactNotFound", "ArtifactTooLarge", "BriefOut",
    "EVENT_TYPES", "EVENTS_FILENAME", "Event", "EventDraft", "EventLog",
    "FrameInvalid", "FrameMismatch", "VideoUnreadable",
    "DIRECTOR_FIRST_FRAME_PROMPT_KIND", "DIRECTOR_TAILFRAME_PROMPT_KIND",
    "director_first_frame_prompt_name", "director_tailframe_prompt_name",
    "IdempotencyConflict", "IdempotencyRegistry", "InvalidEventPayload",
    "RetryNodeNotInChain",
    "JobNotFound", "JobNotRunning",
    "JobSummary", "RefOut", "RevisionOut", "SessionBusy", "SessionCompleted", "SessionDetail",
    "ProgressNodeOut", "SessionProgressOut",
    "ProofreadConclusionOut", "ProofreadDeviationOut", "ProofreadOmissionOut",
    "SessionLegacy", "SessionNotFound", "SessionPage", "SessionSummary",
    "SegmentOut", "SEGMENT_STATUS_PENDING", "SEGMENT_STATUS_WAITING_VIDEO",
    "SEGMENT_STATUS_VALIDATING", "SEGMENT_STATUS_PASSED", "SEGMENT_STATUSES",
    "SegmentVideoInvalid",
    "SESSION_STATUSES", "StorageUnavailable", "UnknownEventType",
    "UnsupportedMediaType", "UploadInvalid", "VideoOutputOut", "WorkbenchError",
    "WorkbenchSessionStore",
]
