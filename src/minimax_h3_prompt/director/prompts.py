"""导演台逐段提示词（issue #103）：四种模式的方言、绝对时间轴、确定性校验。

**为什么按模式分派而不是一份通用口径**：导演台的四种生成模式对提示词的要求不同
（`docs/research/2026-10-29-director-插件原生格式.md` §7）。插件侧 `TASK_PROMPT_SPECS`
的 system_prompt 全是空串——它**不校验、只会在执行期改写**（补 `<Picture N>`、删无效
`<Audio N>`，`plan.py:554-624`）。所以方言只能由项目侧保证，且**每种模式一份**：
- `r2v` 保留官方 ref 六节外壳（唯一含音频段的模式），`detailed_description` 改时序写法、
  去掉 `start_state`（导演台没有桥接帧概念）、主体用 `<Picture N>`；
- `t2v` / `i2v` / `fl2v` 是官方**三字段外壳**（`integrated_multimodal_description` →
  `overall_soundscape` → `non_diegetic_music`，字段名逐字、顺序固定）。#130 之前这里是
  「单段自由文本、音频并入正文」——那是按插件视图推出来的口径，与官方 base 格式相反；
  插件对这三种模式读的是一整段文本，三字段本来就在那段文本里（#118 只证到原样透传）。
  已取消的 `v2v` / `rv2v` / `mixed` 不再有方言，#170 起由「模式无效」兜底。

**时间轴按帧重算成成片坐标**：段表以帧为真源（#102），提示词里「第几秒」一律从
`start_frame / 24` 现算，不沿用「相对本段起点」的旧口径（那是 base/ref 的口径，
`CONTEXT.md`「细粒度时间戳」）。注记形态只住 ``_DIRECTOR_TIMELINE_NOTE`` 一处，
守卫从它派生——重抄一份字面就会在常量一改时静默失效（「永不为红＝没有」）。

**不碰 base/ref 的任何产物形态**：本模块只被导演台流程调用；六节外壳的拼装复用
``segment_prompts.assemble_ref_segment``（纯字符串拼装，没有多参的段序/时间轴判据），
校验则**另写**——``validate_ref_segment`` 那套按多参段序与相对时间轴判，套到导演台
上会把每一段都判红（设计 §3.3）。
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from .. import film_language
from ..film_lock import FilmLockCard, apply_film_lock, render_readonly_block
from ..material_rules import (
    ASSET_KIND_LABELS,
    SEGMENT_PICTURE_HARD_LIMIT,
    SEGMENT_PICTURE_RECOMMENDED,
    material_rules_text,
)
from ..text_patterns import AT_TIMESTAMP as _AT_TIME_RE
from ..writing_disciplines import (
    ANAPHORA_DISCIPLINE,
    CAMERA_SPEED_DISCIPLINE,
    FUTURE_EVENTS_DISCIPLINE,
    FUTURE_EVENTS_TITLE,
    MUSIC_CUE_DISCIPLINE_DIRECTOR,
    PROP_OWNERSHIP_DISCIPLINE,
    THRESHOLD_CROSSING_DISCIPLINE_DIRECTOR,
)
from .film_end import render_film_end_block
# 开场首帧图的画面事实（#322）：渲染器与规划期共用同一份措辞（#321 落地），
# 写段侧不另拼一套「以画面为准」的说法。
# 硬切段的段首帧图（#382 / ADR 0043 决定 5）只换标题、正文同源——两段描述各拼一套
# 措辞就会在下次改「冲突时以画面为准」时漏掉一边。
from .opening_still import render_opening_still_block, render_segment_still_block
from ..segment_refs import (
    SegmentAssetOverflowError,
    SegmentAssetScope,
    compute_segment_scope,
    rewrite_anchor_picture_labels,
    rewrite_picture_labels,
    scope_ref_sections,
)
# 跨模块取那两个下划线常量与直调出口，是**刻意的复用**而不是抄近路：
# - ``_REF_START/END_STATE_PREFIX`` 是「起止状态句」的唯一可写来源。导演台**禁止**这两句，
#   但「怎么认出来」必须跟着那边走——重抄一份字面，ref 的措辞一改，这里的禁令就再也咬不住
#   （「永不为红＝没有」，本仓吃过多次）。
# - ``_direct_write`` 是写段直调的唯一出口（看门狗 + 失败当场打印，ADR 0019/issue #70）；
#   在导演台另写一遍就是把重试与失败措辞分成两套会各自漂的口径。
from ..segment_prompts import (
    _REF_END_STATE_PREFIX,
    _REF_START_STATE_PREFIX,
    _direct_write,
    # 画面决策块（#299）的渲染器：标题、整份注入的纪律与优先序都在那边一处。
    # 导演台只把「本段窗口镜头号」喂给它，不在这里另拼一套同义的块（「同一语义
    # 只许一处口径」——重抄一份，base 改措辞时这里会静默漂）。
    _visual_decision_block_for_request,
    MAX_SEGMENT_ATTEMPTS,
    assemble_ref_segment,
    split_task_type,
)
from ..tools.h3_validator import (
    BASE_SECTIONS,
    REF_SECTIONS,
    ValidationIssue,
    # ``_find_sections`` 是「三字段／六节怎么定位」的唯一实现（#130）。形状闸只借它
    # 与本模块的 ``BASE_SECTIONS`` 判「缺节／乱序」，**不整体调 ``validate_base``**：
    # 后者顺带查切点、说话人、edge-stability，全是导演台不用的东西，整调会造一批假错。
    # 在这里另写一份定位正则，节常量或标题写法一改，两处就会各自漂。
    _find_sections,
    has_align_instruction,
    split_ref_sections,
)
from .frames import (
    FIRST_SEGMENT_TYPE,
    FPS,
    PLAN_MODES,
    DirectorPlan,
    DirectorSegment,
    is_guided,
    mode_has_image_slots,
    # 开场首帧块「该不该出现」的唯一判据：给图契约里有没有首帧槽（#322）。
    # 在调用点写模式字面量或段类型清单，等于把给图规则抄第二份——r2v 的开场段
    # 没有首帧槽，照类型名判就会给它塞一句指向不存在图的话。
    needs_first_frame_image,
)
# 窗口镜头号与分镜表切片共用同一份镜头块解析（#299）：块首的「本段只取 Shot N」
# 与分镜表节选必须落在同一个边界上，两处各切一套就会出现自相矛盾的请求。
from .firstframe import window_shot_excerpt, window_shot_numbers
# 产物目录名只有 ``planning.DIRECTOR_DIRNAME`` 一处声明（复审 H1）：段文件、段表、
# 尾帧与导演包必须落在**同一个** ``GENxxx/director/`` 下，各写一份字面量就是几条
# 会各自漂的路径口径（某一条改了，另一条只会表现为「读不到/缺文件」）。
# ``render_give_images`` 同理（#130）：写段请求里的「本段给图」与段表清单、出站清单
# **同一份**渲染，不在这里另写一份 token 翻译。
# 预算的三个类型也从规划层取（#188）：写段只在**规划期定下的那份预算**里选图，两处
# 各定义一套预算形态就会各推一套口径。
from .planning import (
    DIRECTOR_DIRNAME,
    AssetBudget,
    SegmentBudget,
    load_asset_budget,
    render_give_images,
)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_INSTRUCTION_NAME = "segment_writer_director.md"

# 可写段的模式 = 可叙事规划的模式（``frames.PLAN_MODES``）。同一份元组：
# 「能不能规划」与「能不能按它的方言写段」是同一件事，分头写两张表迟早一边漏改。
WRITE_MODES = PLAN_MODES

# 直调路径在事件与成本表里的角色名：**必须**与多参/首尾帧的写段角色分开（ADR 0019）——
# 混在一处就分不清钱花在哪条路线上。
DIRECTOR_SEGMENT_WRITER_ROLE = "role_director_segment_writer"
# 写段的「改写轮」没有独立角色名：改写与首写走同一个 writer 出口（同一份看门狗、
# 同一套失败措辞）。此前这里备了一个 ``..._REWRITER_ROLE`` 的常量，全仓无人引用
# ——死常量会让人以为存在一条独立的改写记账口径（复审 H2，已删）。
#
# #113 的「陪跑里改词」是**用户按键才发生**的另一类调用（与首写分开记账）：
# 成本表上要能一眼看出哪笔钱花在「看过成片之后的重写」上（同
# ``ref_segments.REF_SEGMENT_REVISER_ROLE`` 的理由，ADR 0019）。
DIRECTOR_SEGMENT_REVISER_ROLE = "role_director_segment_reviser"

# 绝对时间轴注记的唯一模板。占位符全部由**帧**现算（成片坐标，ADR 0025 的两套坐标
# 之「成片坐标」）：秒不是第二份真源，`plan.json` 里的 start_s/end_s 只是派生显示值。
_DIRECTOR_TIMELINE_NOTE = (
    "Segment {segment_number} of {total_segments}, covering "
    "{start_s:.3f}s-{end_s:.3f}s of the full {total_s:.3f}s video."
)

# r2v 六节里 summary 的任务类型前缀（官方 ref-en.txt §3）。导演台 r2v 的任务关系与
# 多参同源，故沿用同一个取值。
_REF_TASK_TYPE = "reference generation"

# 行内时间戳（`At MM:SS.mmm`）：导演台正文里最终是**成片坐标**，由组装器从模型写的
# 相对本段起点的时间戳加上 `start_frame / 24` 得到。格式只认两位分、两位秒、三位毫秒
# ——与官方 base/ref 的时间戳形态同一份，模型不会为导演台另造一种写法。
# 判据本体在 ``text_patterns.AT_TIMESTAMP``（2026-11-02 体检 P0-4 单一来源）。

# 段文件落点：``GENxxx/director/segment-NN.md``（1 起）。与 ``plan.json`` 同目录——
# ``segments/`` 是 base/ref 的地盘，两套产物混在一处会让按目录扫段的续跑读错路线。
SEGMENT_FILENAME = "segment-{position:02d}.md"


def _require_write_mode(mode: str) -> str:
    """可写段的模式校验；已取消的旧值**明确报错**（#170）。"""
    if mode in WRITE_MODES:
        return mode
    raise ValueError(
        f"导演台模式无效：{mode!r}（应为 {'/'.join(WRITE_MODES)} 之一，精确小写）")


def segment_path(session_dir: str | Path, position: int) -> Path:
    """第 ``position`` 段（1 起）的提示词文件路径：``GENxxx/director/segment-NN.md``。

    目录名取 ``planning.DIRECTOR_DIRNAME``（#104 复审 H1）：本模块原先硬写 ``"director"``，
    常量一改就会写到别处而不报错——段文件与段表分家，打包时表现为「缺提示词」。
    """
    return Path(session_dir) / DIRECTOR_DIRNAME / SEGMENT_FILENAME.format(position=position)


# 坏段（内容不合格、有界重写用尽）的扩展名。名字**从 ``segment_path`` 派生**而不是再写
# 一份 ``segment-{position:02d}.rejected.md`` 模板：两处各抄一份，段号位数或目录名一改
# 就会分家——坏段写到别处、正式文件照写，用户失去左右对照的凭据（#185）。
REJECTED_SEGMENT_SUFFIX = ".rejected.md"


def rejected_segment_path(session_dir: str | Path, position: int) -> Path:
    """第 ``position`` 段坏段的落点：与正式段文件**同目录、同段号**，多一段后缀。"""
    path = segment_path(session_dir, position)
    return path.with_name(path.stem + REJECTED_SEGMENT_SUFFIX)


# 指令文件里的占位符 → 真源文本。字典只在这里声明一份：键是 ASCII 形态（好认、
# 不会被中文输入法改坏），值是 ``writing_disciplines`` 的常量（#312）。
_WRITING_DISCIPLINE_PLACEHOLDERS = {
    "{{CAMERA_SPEED_DISCIPLINE}}": CAMERA_SPEED_DISCIPLINE,
    "{{FUTURE_EVENTS_DISCIPLINE}}": FUTURE_EVENTS_DISCIPLINE,
    "{{ANAPHORA_DISCIPLINE}}": ANAPHORA_DISCIPLINE,
    # #328：三条细节纪律从指令文件的内联正文搬进真源。导演台只取**强化版**
    # （按段类型分叉、要求写全）——弱化版是给 base 的，插进来就改变已验收的措辞。
    "{{MUSIC_CUE_DISCIPLINE}}": MUSIC_CUE_DISCIPLINE_DIRECTOR,
    "{{THRESHOLD_CROSSING_DISCIPLINE}}": THRESHOLD_CROSSING_DISCIPLINE_DIRECTOR,
    "{{PROP_OWNERSHIP_DISCIPLINE}}": PROP_OWNERSHIP_DISCIPLINE,
}


def _apply_writing_discipline_placeholders(text: str) -> str:
    """指令里的三族 ASCII 占位符 → 真源文本；不含占位符时逐字节原样返回。

    只在 ``load_instruction`` 这一个加载口生效：不引入通用模板引擎、不解析 markdown，
    所以其余提示词文件的字节一个都不动（#312 AC）。真源住
    ``writing_disciplines``，指令文件里只留占位符，改一次纪律四条模式同时生效。
    """
    for placeholder, value in _WRITING_DISCIPLINE_PLACEHOLDERS.items():
        text = text.replace(placeholder, value)
    return text


def load_instruction(mode: str) -> str:
    """取该模式的写作指令小节（一个文件按模式分节，加载口按模式取节）。

    为什么一个文件而不是四个：四份文件里相同的纪律（时间窗、禁状态句、机位速度）
    会各自漂；分节后共同纪律只有一份，改一处四条模式同时生效。缺小节**报错**——
    静默取到空指令等于让模型自由发挥。
    """
    _require_write_mode(mode)
    text = (PROMPTS_DIR / _INSTRUCTION_NAME).read_text(encoding="utf-8")
    sections = _split_instruction_file(text)
    missing = [key for key in ("common", mode) if key not in sections]
    if missing:
        raise ValueError(
            f"导演台写段指令缺小节：{'、'.join(missing)}（{_INSTRUCTION_NAME} 必须按模式分节）")
    return _apply_writing_discipline_placeholders(
        f"{sections['common']}\n\n{sections[mode]}")


def _split_instruction_file(text: str) -> dict[str, str]:
    """按 ``## <键>`` 分节；键取小节标题原文（全等匹配，不做模糊归一）。"""
    parts: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []
    for line in str(text).splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            if current is not None:
                parts[current] = "\n".join(buffer).strip()
            current = heading.group(1).strip()
            buffer = []
            continue
        if current is not None:
            buffer.append(line)
    if current is not None:
        parts[current] = "\n".join(buffer).strip()
    return parts


def render_timeline_note(plan: DirectorPlan, segment: DirectorSegment) -> str:
    """绝对时间轴注记：段序 + 本段在全片里的起止秒 + 全片长度，秒**从帧现算**。

    与 base/ref 的 ``render_ref_segment_timeline_note`` 不是同一个契约：那边按整秒、
    这段按 24fps 的三位小数（107 帧 → 4.458s）。导演台的段边界就是帧，显示成整秒
    会让用户拿 4 去核 4.458 的段，核不上。
    """
    return _DIRECTOR_TIMELINE_NOTE.format(
        segment_number=segment.index,
        total_segments=len(plan.segments),
        start_s=segment.start_frame / FPS,
        end_s=segment.end_frame / FPS,
        total_s=plan.total_frames / FPS,
    )


def _timeline_note_shape() -> str:
    """``_DIRECTOR_TIMELINE_NOTE`` → 形态正则（占位符换通配），由模板**派生**。

    派生而不是字面重抄：模板一改，重抄的那份就再也匹配不上，拿它做的守卫成了永远
    不响的守卫（ADR 0008 裁定二「只留一处可写来源，其余派生或被钉住」）。

    占位符一律放宽成 ``[^\\n]*`` 而不是多参 ``_timeline_note_shape`` 的 ``[^.\\n]*``：
    导演台的秒是三位小数（``4.458s-10.833s``），按「遇到句点就断」放宽会把合法注记
    判成不匹配——守卫于是永不为红（本次实测）。
    """
    return re.sub(r"\\\{[^}]*\\\}", lambda _match: r"[^\n]*",
                  re.escape(_DIRECTOR_TIMELINE_NOTE))


def _strip_self_written_notes(text: str) -> str:
    """去掉模型自写的注记行：注记以组装器为准，留两份只会挤掉正文。"""
    shape = _timeline_note_shape()
    kept = [line for line in str(text or "").splitlines()
            if not re.match(shape, line.strip())]
    return "\n".join(kept).strip()


def _format_absolute_timecode(total_s: float) -> str:
    """秒 → ``MM:SS.mmm``（成片坐标；30 秒片分恒为 00，仍写两位以对齐官方形态）。"""
    total_ms = int(round(float(total_s) * 1000))
    minutes, remainder = divmod(max(total_ms, 0), 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def absolutize_timestamps(text: str, start_frame: int) -> str:
    """正文里的相对本段起点时间戳 → **成片坐标**：``start_frame / 24 + 本段内相对秒``。

    为什么由组装器算、不让模型直接写绝对秒：模型算 107/24 = 4.458 会算错，而错一帧
    在导演台里就是段边界对不上（票面 AC「时间轴注记按帧网格重算，与段表一致」）。
    """
    offset_s = start_frame / FPS

    def _rebase(match: re.Match[str]) -> str:
        relative = (int(match.group(1)) * 60 + int(match.group(2))
                    + int(match.group(3)) / 1000.0)
        return f"At {_format_absolute_timecode(offset_s + relative)}"

    return _AT_TIME_RE.sub(_rebase, str(text or ""))


def relativize_timestamps(text: str, start_frame: int) -> str:
    """``absolutize_timestamps`` 的逆：成片坐标 → **本段相对坐标**（#113 复审采纳）。

    为什么改词必须先逆一次：盘上的段文件是组装器产物，``At`` 已是成片坐标；把它原样
    贴进改词请求，模型会照抄，组装器再 ``absolutize_timestamps`` 加一次本段起点——时间
    戳翻倍并落到本段窗口之外（2026-10-31 复审实测：107 帧的段里 00:06.958 变成
    00:11.416，校验器判 ``DIRECTOR_TIMESTAMP_OUT_OF_RANGE``，重写预算被白白耗光）。

    负秒夹到 0：早于本段起点的坐标说明这段原文本身有问题，夹到段首至少不会写出一句
    不可能的时间戳；真正的问题由校验器在本轮产出上判。
    """
    offset_s = start_frame / FPS

    def _rebase(match: re.Match[str]) -> str:
        absolute = (int(match.group(1)) * 60 + int(match.group(2))
                    + int(match.group(3)) / 1000.0)
        return f"At {_format_absolute_timecode(max(absolute - offset_s, 0.0))}"

    return _AT_TIME_RE.sub(_rebase, str(text or ""))


def _section_headers_in_order(text: str) -> list[str]:
    """正文里出现的 ref 段头，按出现位置排序（只认行首 ``header:``）。

    复用 ``_find_sections``：段头怎么认只有那一处实现（#130）。在这里另跑一份正则，
    节常量或标题写法一改，两处就会各自漂。
    """
    found = _find_sections(text, list(REF_SECTIONS))
    return [header for header, _ in sorted(found.items(), key=lambda item: item[1][1])]


def _at_timestamps(text: str) -> list[float]:
    return [int(m.group(1)) * 60 + int(m.group(2)) + int(m.group(3)) / 1000.0
            for m in _AT_TIME_RE.finditer(text)]


# 段词里的 ``[Shot N]`` 是模型自己写的分镜块（形状闸不管它，节头才是格式）。
# 这里只借它切「首镜」与「上一段末镜」两块正文。
_SHOT_MARKER_RE = re.compile(r"\[Shot\s+(\d+)\]", re.IGNORECASE)

# #201：t2v 没有图槽，段词里任何图片指称都指向一张不存在的图。有/无尖括号两种形态
# 由同一个 ``\b`` 边界覆盖：``<`` 与空格都是非词字符，``\bPicture`` 在两处都成立
# （r2v 写 ``<Picture 1>``，实测 t2v 段词写的是没有尖括号的 ``Picture 2``）。
_PICTURE_REFERENCE_RE = re.compile(r"\bPicture\s+\d+", re.IGNORECASE)


def _next_section_offset(text: str) -> int:
    """``text`` 里第一个节头的字符偏移；没有节头时返回全文长度（＝取到结尾）。

    节头怎么认只有 ``_find_sections`` 一处实现（#130）。它返回的是行号，这里换算成
    字符偏移，好与 ``_SHOT_MARKER_RE`` 的匹配位置直接取小——重抄一份节头正则会随
    ``REF_SECTIONS`` / ``BASE_SECTIONS`` 的改动静默失效（「永不为红＝没有」）。
    """
    found = _find_sections(text, [*REF_SECTIONS, *BASE_SECTIONS])
    if not found:
        return len(text)
    line = min(entry[1] for entry in found.values())
    offset = 0
    for _ in range(line):
        offset = text.index("\n", offset) + 1
    return offset


def _shot_block_body(text: str, marker_end: int) -> str:
    """``marker_end`` 之后那一镜的正文：到下一个镜头标记、本节结束或全文结束。

    取到节尾就停，避免把环境声/配乐段落进「首镜」——那些句子与承接无关，混进来只会
    让重叠更容易发生、把该拦的漏掉。
    """
    rest = text[marker_end:]
    shot = _SHOT_MARKER_RE.search(rest)
    stops = ([shot.start()] if shot else []) + [_next_section_offset(rest)]
    return rest[:min(stops)]


def _first_shot_body(text: str) -> str:
    """本段第一个 ``[Shot 1]`` 的正文；取不到返回空串（空串＝不判）。"""
    match = next((found for found in _SHOT_MARKER_RE.finditer(text)
                  if found.group(1) == "1"), None)
    return _shot_block_body(text, match.end()) if match else ""


def _last_shot_body(text: str) -> str:
    """上一段最后一个 ``[Shot N]`` 的正文；没有镜头标记时整段都算。"""
    markers = list(_SHOT_MARKER_RE.finditer(text))
    return _shot_block_body(text, markers[-1].end()) if markers else text


def _bigrams(text: str) -> set[str]:
    """归一成小写字母/数字/汉字后取相邻二元组（标点与空白先丢掉）。"""
    normalized = re.sub(r"[^0-9a-z一-鿿]+", "", str(text).lower())
    return {normalized[i:i + 2] for i in range(len(normalized) - 1)}


def _first_shot_disconnected(text: str, segment: DirectorSegment,
                             previous_text: str) -> bool:
    """引导段首镜与上一段末镜**零二元组重叠**。

    这是**启发式**：零重叠只能证明两边「毫无交集」，不能证明上一版就承接得好，也
    不能证明这一版承接得对。``<Subject N>`` / ``<Picture N>`` 编号不同仍会共享
    ``subj``、``ubje`` 这类二元组——放行不等于真的接上了，别把它读成语义检查。
    任意一侧取不出正文（空段、没有 ``[Shot 1]``）时一律放行：信号不够就不臆造。
    """
    if not is_guided(segment.type):
        return False
    if not str(previous_text or "").strip():
        return False
    first = _bigrams(_first_shot_body(text))
    previous = _bigrams(_last_shot_body(str(previous_text)))
    return bool(first) and bool(previous) and not (first & previous)



def validate_director_segment(text: str, mode: str, *, plan: DirectorPlan,
                              segment: DirectorSegment,
                              previous_text: str = "") -> list[ValidationIssue]:
    """导演台段提示词的确定性校验（票面 AC：每种模式都有对应测试）。

    与 ``validate_ref_segment`` 的差别是**判据的来源不同**：多参那套按「段序 + 相对
    时间轴 + 起止状态声明」判，导演台没有桥接帧、时间轴是绝对坐标，照搬会把每一段
    都判红（设计 §3.3 点名「不得复用多参段序/时间轴相关的假错判据」）。这里只判本路线
    的七条契约：

    1. ``DIRECTOR_EMPTY``：空段；
    2. ``DIRECTOR_SECTION_*``：r2v 六节齐全且有序；t2v/i2v/fl2v 三字段齐全且有序
       （#130 起闸是**正向**的：段头必需，缺节／乱序才报错）；
    3. ``DIRECTOR_STATE_ANNOTATION``：出现起止状态句（导演台没有桥接帧，这两句是
       base/ref 的产物，写进来就是错口径）；
    4. ``DIRECTOR_ALIGN_LINE``：出现 base 的图片对齐指令行（帧槽属于首尾帧链）；
    5. ``DIRECTOR_TIMELINE_*`` / ``DIRECTOR_TIMESTAMP_OUT_OF_RANGE``：注记与段表一致、
       所有 ``At`` 时间戳落在本段帧窗口内（相对口径漏改的信号）；
    6. ``DIRECTOR_FIRST_SHOT_DISCONNECTED``：引导段（``continue`` / ``camera_same`` /
       ``ending``）的首镜与**上一段实际写出的段词**末镜零二元组重叠（#197）。参照物
       刻意不取 ``plan`` 的 ``end_hook``：它是中文规划，段词是英文，跨语言取二元组
       必然恒零重叠（A 臂第 9 段实测），会把已知合格的段判红。判据是**启发式**——零
       重叠只证明「毫无交集」，不证明「承接得好」；硬切段本来就不承接，不判。
    7. ``DIRECTOR_PICTURE_PHANTOM``：**只对 t2v** 生效，段词里出现图片指称
       （``Picture N`` 或 ``<Picture N>``）即报错——t2v 没有图槽，这类指称指向一张
       不存在的图，段间衔接靠段间引导（#201）。i2v/fl2v 的同类字样靠提示词纪律，
       不做硬判据。
    """
    _require_write_mode(mode)
    body = str(text or "").strip()
    if not body:
        return [ValidationIssue("error", "DIRECTOR_EMPTY",
                                "段提示词为空：导演台会把空词回落到全局提示词，段内容就此丢失")]

    issues: list[ValidationIssue] = []
    if mode == "r2v":
        present = _section_headers_in_order(body)
        missing = [header for header in REF_SECTIONS if header not in present]
        if missing:
            issues.append(ValidationIssue(
                "error", "DIRECTOR_SECTION_MISSING",
                f"r2v 段缺六节段头：{', '.join(missing)}"
                "（ref 六节外壳是唯一含音频段的官方格式，缺一节就是错格式）"))
        elif present != list(REF_SECTIONS):
            issues.append(ValidationIssue(
                "error", "DIRECTOR_SECTION_ORDER",
                f"六节顺序错误：应为 {' → '.join(REF_SECTIONS)}，实际 {' → '.join(present)}"))
        if not re.search(r"<Picture\s+\d+>", body):
            issues.append(ValidationIssue(
                "error", "DIRECTOR_PICTURE_MISSING",
                "r2v 段正文没有 <Picture N>：参考主体必须按槽号指称，"
                "否则插件会按槽位顺序自行补前缀，指称与挂图对不上"))
    else:
        # #130：t2v/i2v/fl2v 恢复官方三字段外壳（`integrated_multimodal_description` →
        # `overall_soundscape` → `non_diegetic_music`）。闸的判据**翻了正向**：从前
        # 「出现段头即报错」，现在段头是必需的格式，缺节／乱序才报错。
        # 判据只用节常量与节查找（都不是本模块的私有实现），不整体调 `validate_base`。
        sections = _find_sections(body, BASE_SECTIONS)
        missing = [header for header in BASE_SECTIONS if header not in sections]
        if missing:
            issues.append(ValidationIssue(
                "error", "DIRECTOR_SECTION_MISSING",
                f"{mode} 段缺三字段段头：{', '.join(missing)}"
                "（官方 base 的三字段外壳：画面描述 → 环境声 → 配乐，缺一节就是错格式）"))
        else:
            order = [header for header, _ in sorted(sections.items(),
                                                    key=lambda item: item[1][1])]
            if order != list(BASE_SECTIONS):
                issues.append(ValidationIssue(
                    "error", "DIRECTOR_SECTION_ORDER",
                    f"三字段顺序错误：应为 {' → '.join(BASE_SECTIONS)}，"
                    f"实际 {' → '.join(order)}"))

    if not mode_has_image_slots(mode):
        picture = _PICTURE_REFERENCE_RE.search(body)
        if picture:
            issues.append(ValidationIssue(
                "error", "DIRECTOR_PICTURE_PHANTOM",
                f"第 {segment.index} 段正文出现图片指称「{picture.group(0)}」——"
                f"{mode} 没有任何图槽，段间衔接靠段间引导：请删掉这处图片指称，"
                "改成按承接写法接上一段的落定画面，而不是去补一张图"))

    state_hits = [prefix for prefix in (_REF_START_STATE_PREFIX, _REF_END_STATE_PREFIX)
                  if prefix in body]
    if state_hits:
        issues.append(ValidationIssue(
            "error", "DIRECTOR_STATE_ANNOTATION",
            f"出现起止状态句：{'、'.join(state_hits)}——导演台没有桥接帧，"
            "段间衔接靠潜空间引导，状态句不属于本路线的输出契约"))

    align_lines = [line for line in body.splitlines() if has_align_instruction(line)]
    if align_lines:
        issues.append(ValidationIssue(
            "error", "DIRECTOR_ALIGN_LINE",
            f"{len(align_lines)} 行图片对齐指令（I2VA/FL2VA/L2VA 锚定行）混入导演台段"
            "——帧槽属于首尾帧链，导演台的给图由包结构承担"))

    expected_note = render_timeline_note(plan, segment)
    if expected_note not in body:
        issues.append(ValidationIssue(
            "error", "DIRECTOR_TIMELINE_MISSING",
            f"时间轴注记与段表不符（应含：{expected_note}）"
            "——注记由组装器按帧注入，秒从 start_frame/24 现算"))

    start_s = segment.start_frame / FPS
    end_s = segment.end_frame / FPS
    # 一个帧周期的容差：时间戳按毫秒写，帧边界落在毫秒之外（4.458 vs 107/24=4.4583…）。
    tolerance = 1.0 / FPS
    outside = [stamp for stamp in _at_timestamps(body)
               if not (start_s - tolerance <= stamp <= end_s + tolerance)]
    if outside:
        issues.append(ValidationIssue(
            "error", "DIRECTOR_TIMESTAMP_OUT_OF_RANGE",
            f"时间戳落在本段帧窗口 {start_s:.3f}s-{end_s:.3f}s 之外："
            f"{', '.join(f'{stamp:.3f}s' for stamp in outside)}"
            "——多半是还按「相对本段起点」写的，组装器应已加过 start_frame/24"))

    # 段号与「上一段在不在表里」都由 plan 判：单段入口（改词/首写单段）拿不到上一段，
    # 传空串即自动不判——守卫只在批量逐段写的时候有足够的事实。
    if segment.index > 1 and any(item.index == segment.index - 1
                                 for item in plan.segments):
        if _first_shot_disconnected(body, segment, previous_text):
            issues.append(ValidationIssue(
                "error", "DIRECTOR_FIRST_SHOT_DISCONNECTED",
                "引导段的首镜与上一段末尾没有任何共同字符二元组：主体名、地点名、"
                "正在进行的动作一个都没延续，读起来像凭空重新起势。请让第一拍接上"
                "上一段最后一镜（延续同一主体/空间/动作），而不是另起一个场面"))
    return issues


# ---------------------------------------------------------------------------
# 写段：请求 → 直调 → 归一 → 校验 → 有界重写 → 落盘
# ---------------------------------------------------------------------------

# 落笔侧词表切片（issue #32 的 ``segment_writer`` 键，与首尾帧/多参两条写段路径**同一份**）。
# 不为导演台新增白名单键：三条写段路径写的是同一件事（最终 H3 正文），多一个键就多一份
# 会各自漂的词表。取不到会报错（真源小节标题改了就是改了），不静默少送。
_WRITING_WORDLIST = film_language.video_slice("segment_writer")

# #193：``end_hook`` 是本段的**切点**，不是要停下来的终点画面。请求行与词表免责块
# 引用同一句；两处各抄一份就会各自漂（「同一契约两处口径」在本仓已咬过两次）。
# #302 补齐语义的两半：写到那一刻就结束（不落定）只是「不越过」的一半；另一半是
# **推进到**它——模型缺这一半时会提前收（差一口气），缺那一半时会越过它写下一段。
END_HOOK_CUT_CLAUSE = (
    "正文必须**推进到**这个状态：本段结束那一刻的画面就是它——"
    "不要提前收（不要为它停顿、不要补一个落定的收尾镜头、不要把它摆成静止构图），"
    "也**不越过**它去写下一段的事"
)
# 四个角色共用的词表里与导演台相左的那条指针。免责块点名它、测试也按它派生：
# 真源那句措辞一改，这里会一起报红，而不是静默指着一句不存在的话。
SETTLED_FRAME_POINTER = "没给尾帧时改成落本段的落定画面"


@dataclass(frozen=True)
class WrittenSegment:
    """一段的落盘结果：路径、最终文本与**定稿时**的校验结论（出站清单上逐段展示）。"""

    index: int
    type: str
    path: Path
    text: str
    issues: tuple[ValidationIssue, ...]
    # 实际挂上去的参考图张数（子集记录的长度，锚不算）。出站清单的「实用 M」取它，
    # 不在展示层另数一遍正文标签——那会把定义块里的标签也算进去（#188）。
    used_pictures: int | None = None

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")


class DirectorSegmentRejectedError(ValueError):
    """写段**内容不合格**（有界重写用尽）：坏段已存 ``.rejected.md``，正式段文件未写。

    为什么单独一个类型而不是复用 ``RuntimeError``：调用失败（网关/卡住/空回复）是
    「这次没写成」，重跑可能就好；内容不合格是「模型按清单改过仍未改好」，用户要去看
    坏段或改素材。两类处置不同，混成一个类型就只能靠读消息分辨（ADR 0019 的同一条纪律）。
    """

    def __init__(self, index: int, issues: Sequence[ValidationIssue],
                 rejected_path: Path) -> None:
        self.index = index
        self.issues = tuple(issues)
        self.rejected_path = Path(rejected_path)
        detail = "；".join(f"{issue.code}: {issue.message}" for issue in self.issues)
        # 点名段号与问题：用户不该为了定位去翻完整份日志（#185）。
        super().__init__(
            f"第 {index} 段导演台写段内容不合格（有界重写用尽），正式段文件未写："
            f"{detail}；坏段已存 {self.rejected_path}")


def _require_r2v_sections(sections: dict[str, str] | None) -> dict[str, str]:
    """r2v 的定义块必须有：六节的第 1、3 段内容全部来自它，缺了就是半份空定义。"""
    if not sections:
        raise ValueError(
            "r2v 段需要 subject_defs 定义块（subject_definitions / retention_analysis）："
            "六节外壳的第 1、3 节逐字取它，缺了写出来的就是无参照描述")
    missing = [key for key in ("subject_definitions", "retention_analysis")
               if not str(sections.get(key, "")).strip()]
    if missing:
        raise ValueError(
            f"subject_defs 定义块缺 {'、'.join(missing)}：r2v 六节外壳无法拼装")
    return sections


def _future_events_block(plan: DirectorPlan, segment: DirectorSegment) -> str:
    """时间窗外剧情禁区：其他段的概述逐条列出（与多参 v2 请求同形）。

    标题句与纪律句取 ``writing_disciplines`` 真源（#314）；清单**不进真源**——
    它是按本段现算的数据（格式 ``- 段 N（label）：summary``、按段序、跳过本段），
    搬进常量就会让每一段收到同一份别人的剧情。
    """
    others = [f"- 段 {item.index}（{item.label}）：{item.summary}"
              for item in plan.segments if item.index != segment.index]
    if not others:
        return ""
    return (f"\n{FUTURE_EVENTS_TITLE}\n"
            + "\n".join(others) + f"\n{FUTURE_EVENTS_DISCIPLINE}\n")


def _definitions_block(sections: dict[str, str]) -> str:
    return (
        "\nsubject_definitions 定义块（**原样复制**进你的输出，一字不改）：\n"
        f"{str(sections.get('subject_definitions', '')).strip()}\n"
        "\nretention_analysis 定义块（**原样复制**进你的输出，一字不改）：\n"
        f"{str(sections.get('retention_analysis', '')).strip()}\n"
    )


def _segment_start_block(plan: DirectorPlan, segment: DirectorSegment) -> str:
    """「本段起点」事实块（#147 fl2v / #192 r2v / #302 t2v・i2v）：第一拍从哪接。

    为什么必须有这一块：段类型只决定给哪几张图，「第一拍从哪接」既不是图也不是
    ``end_hook``（那是终点）。不写进请求，模型只能按类型名猜——``continue`` 会被写成
    从一张不存在的首帧图开始，``camera_cut`` 会被写成与上一段同景的软过渡。

    四种模式的切镜段措辞必须分叉：r2v 与 t2v 都没有帧槽（``frames.give_images_for``
    对两者一个图槽都不给），照抄 fl2v 的「本段第一帧来自本段首帧图」会把模型引向一张
    不存在的图。原名 ``_fl2v_start_block`` 已同时服务 i2v 硬切段（ADR 0043），故改名为
    ``_segment_start_block``：名字跟着职责走，免得下一个人以为 i2v 不走这里。
    """
    if plan.mode not in ("fl2v", "r2v", "t2v", "i2v"):
        return ""
    if segment.type == "opening":
        opening = "\n【本段起点】全片开场：本段第一帧就是全片第一帧，没有上一段可承接。"
        if plan.mode == "i2v":
            # i2v 的每一段都自带首帧图（ADR 0043）：段 1 是用户交的开场首帧图。
            # 「全片只有这一段」只在 N=1 成立——#380 放开多段后，段 1 的请求里再写
            #「全片只有这一段」与表头「Segment 1/N」直接冲突（#382 用例钉住）。
            opening += "本段第一帧就是**用户提供的首帧图**"
            opening += ("，全片只有这一段。" if len(plan.segments) == 1
                        else "。")
        return opening + "\n"
    previous = next(
        (item for item in plan.segments if item.index == segment.index - 1), None)
    if previous is None:
        return ""
    if segment.type == "hard_cut":
        # ADR 0043 决定 4／#382：硬切段只给本段首帧图、关引导——起点不在上一段终点。
        # 不写这一支会落到下面的引导段措辞（「上一段落定画面……本段没有首帧图」），
        # 与同一份请求里的【本段起点画面】块互相打架（模型只能二选一，必写歪一边）。
        return (
            "\n【本段起点】硬切：本段第一帧来自**本段首帧图**，是**硬切**的新场景——"
            "**不承接**上一段的画面、构图与人物位置；上一段落定画面"
            f"（{previous.end_hook}）只作剧情先后参考，不要写成同一空间。\n")
    if segment.type == "camera_cut":
        if plan.mode in ("r2v", "t2v"):
            # 2026-11-17 coord 裁定：t2v 切镜段复用 r2v 的无图措辞——硬切新场景、
            # 不承接上一段，且不得出现任何指向图槽的指称。
            return (
                "\n【本段起点】切镜：**硬切**的新场景——**不承接**上一段的画面、"
                "构图与人物位置。\n")
        return (
            "\n【本段起点】切镜：本段第一帧来自**本段首帧图**，是**硬切**的新场景——"
            "**不承接**上一段的画面、构图与人物位置；上一段落定画面"
            f"（{previous.end_hook}）只作剧情先后参考，不要写成同一空间。\n")

    # continue / camera_same / ending：都是引导段，第一拍从上一段终点接着写。
    # 两种模式的句子只有括注不同，前半逐字相同——两处各抄一遍，改一句就只改一半，
    # 而这段文本没有校验器看得住「哪一半忘了改」。
    if plan.mode == "t2v":
        # 2026-11-17 coord 裁定：t2v 一个图槽都没有，措辞必须说「没有可挂的图」；
        # 不得出现「首帧图」——那句话在无图槽的模式里就是一个假指称。
        note = "本模式没有图槽，也没有可挂的图。"
    else:
        note = "本段没有首帧图。"
    return (
        "\n【本段起点】上一段落定画面："
        f"{previous.end_hook}\n"
        f"（本段第一拍从这里接着写；{note}）\n")


def _film_end_block(plan: DirectorPlan, segment: DirectorSegment, *,
                    film_end: bool, description: str) -> str:
    """全片尾帧的终点约束（#160）：只进**终点落在该图上**的那一段的请求。

    两类段有这张图：多段的 ``ending``；单段 fl2v 的 ``opening``（整片只有这一段，
    用户给的 film-end 就是它的终点，见 ``frames.optional_images_for``）。判据里带
    ``film_end`` 是为了与给图行同源：盘上没这张图时 ``film_end=False``，不该凭
    描述字符串「碰巧」注入。
    """
    if plan.mode != "fl2v" or not str(description).strip():
        return ""
    is_endpoint = segment.type == "ending" or (
        film_end and len(plan.segments) == 1 and segment.type == "opening")
    return render_film_end_block(str(description)) if is_endpoint else ""


def _segment_budget_block(entry: SegmentBudget | None) -> str:
    """写段请求里的预算清单（#188）：``<Picture 原号> = 语义名`` 是可执行的那一份。

    抽象约束（「别超过 4 张」）模型只会当成一句提醒；把本段预算的**原号与语义名**逐行
    写出来，它才有据可依地在第一版就按剧情取舍。清单外的图会被退回重写，不是截断。
    #448：硬上限收窄到 4 张、推荐 2 张，规则句与 ref 路线同源（``material_rules``）。
    """
    if entry is None:
        return ""
    if not entry.pictures:
        # 规划师没挑图（#186 的「空预算」）：写段照常按正文需要挑，仍受每段硬上限 4 张。
        # 这条"不约束"是刻意的——空预算在这里若当"零张"用，写段永远满足不了
        # （``compute_segment_scope`` 认不出素材时会保留全部登记图）。
        return (
            "\n【本段参考图预算清单】规划师没有为本段挑图（预算为空）："
            f"按正文实际需要引用定义块里的素材，仍受每段素材硬上限 "
            f"{SEGMENT_PICTURE_HARD_LIMIT} 张（推荐 {SEGMENT_PICTURE_RECOMMENDED} 张以内）。"
            f"{material_rules_text()}\n")
    def _row(item) -> str:
        label = ASSET_KIND_LABELS.get(str(item.kind or ""), "")
        suffix = f"（{label}）" if label else ""
        return f"<Picture {item.number}> = {item.name}{suffix}"

    rows = "\n".join(_row(item) for item in entry.pictures)
    return (
        "\n【本段参考图预算清单】本段预算清单就是上限：最多挂 "
        f"{min(entry.slot_count, SEGMENT_PICTURE_HARD_LIMIT)} 张"
        f"（每段素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张、"
        f"推荐 {SEGMENT_PICTURE_RECOMMENDED} 张以内），"
        "且只能从下列清单里挑（清单外的图一律不许挂）：\n"
        f"{rows}\n"
        "挂了清单外的图会被退回重写；少用几张不算错——预算只是上限，不是承诺。\n"
        f"{material_rules_text()}\n")


def _budget_violation(segment: DirectorSegment, record: Sequence[dict] | None,
                      entry: SegmentBudget | None) -> ValidationIssue | None:
    """本段实际子集 vs 预算：多出来的图做成一条校验错误（点名段号与图）。

    空预算**不**触发（见 ``_segment_budget_block`` 的理由）；``entry is None`` 是旧会话
    没有预算文件，同样不校验（打包期由 #189 出声）。少于预算是合法的：预算本是上限。
    #448：预算外的**道具**已由 ``compute_segment_scope`` 先舍（不占槽也不留记录），
    走到这里的额外图只会是人物/场景或未标类别的旧数据——不替用户静默丢掉主体。
    """
    if entry is None or not entry.pictures or record is None:
        return None
    permitted = {item.number for item in entry.pictures}
    extra = [row for row in record if int(row["original"]) not in permitted]
    if not extra:
        return None
    listed = "、".join(f"<Picture {row['original']}> {row['name']}" for row in extra)
    allowed = "、".join(f"<Picture {item.number}> {item.name}" for item in entry.pictures)
    return ValidationIssue(
        "error", "DIRECTOR_BUDGET_VIOLATION",
        f"第 {segment.index} 段挂了本段预算之外的参考图：{listed}。"
        f"本段预算清单就是上限（{allowed}）；请删掉预算外的引用，"
        "或把它们改写成不含 <Picture N> 的纯文字描述。"
        f"超预算先舍道具、保留人物与场景：{material_rules_text()}")


@dataclass(frozen=True)
class _SegmentRequestContext:
    """一次段请求组装要用的全部事实（入参原样 ＋ 按帧现算的注记与秒数）。

    为什么先收成一份上下文：块与块之间不再互相读拼接现场里的局部变量，provider
    只拿这一份，顺序完全由 ``_SEGMENT_REQUEST_BLOCKS`` 决定。于是「会拼」与「传了」
    的接线判断只落在两处：``build_segment_request`` 收参数、清单一处排顺序。
    """

    plan: DirectorPlan
    segment: DirectorSegment
    shot_table: str
    # #451：阶段 1 终审定稿的逐镜词（镜号 → 正文）。None/空＝旧调用路径，不产生块。
    per_shot_prompts: Mapping[int, str] | None
    sections: dict[str, str] | None
    film_end: bool
    film_end_description: str
    # 开场首帧图（#322）：盘上真有这张图 + 读图结果。判据只在 provider 里判一次，
    # 这里只负责把调用方给的事实带到块前面。
    start_frame: bool
    start_frame_description: str
    # 逐段起点画面事实（#382）：段号 → 本段自己的起点文本（旧链为本段读图结果，
    # 新主干 i2v 为本段首帧词正文，#428）。``None`` ＝ 调用方没接这条线（旧路径，
    # 逐字节不变）；``hard_cut`` 段拿到 ``None`` 或空值不出块、不回退开场描述，
    # 见 ``_hard_cut_start_still_block``。开场段仍取 ``start_frame_description``。
    segment_start_descriptions: Mapping[int, str] | None
    budget: SegmentBudget | None
    # 调用方渲染好的整块文本（标题、正文、优先序都在里面，见 ``_context_block``）。
    revision_context: str
    visual_decision: str
    note: str
    start_s: float
    duration_s: float


def _context_block(value: str) -> str:
    """把调用方渲染好的上下文块放进请求：空值不产生块、也不产生空行。

    契约：入参是**已经渲染完整**的块（标题、正文与优先序都由共享渲染器给出——
    ``segment_prompts.render_revision_context`` / ``_visual_decision_block_for_request``，
    只读复用、不在这里另拼一套）。本函数只负责分隔与空值：两处各写一遍「有没有块 +
    补不补换行」迟早漏一处，而请求文本没有校验器看得住这种错。
    """
    body = str(value or "").strip()
    return f"\n{body}\n" if body else ""


def _request_instruction_block(ctx: _SegmentRequestContext) -> str:
    return f"{load_instruction(ctx.plan.mode)}\n\n---\n"


def _request_header_block(ctx: _SegmentRequestContext) -> str:
    segment = ctx.segment
    return (
        f"本段编号：Segment {segment.index}/{len(ctx.plan.segments)}\n"
        f"段类型：{segment.label}\n"
        f"本段时长：{ctx.duration_s:.3f}s（声明 {segment.declared_frames} 帧 / "
        f"导出 {segment.export_frames} 帧）\n"
        f"本段在成片中的起点（成片坐标，供你理解；**不要写进正文**）：{ctx.start_s:.3f}s\n"
        "时间轴注记（组装器注入，你不要写；正文叙事须与它一致）：\n"
        f"{ctx.note}\n"
    )


def _request_give_images_block(ctx: _SegmentRequestContext) -> str:
    # 本段给图（#130）：改动前请求里**没有任何**「本段有没有首尾帧图」的信息，而
    # 「有尾帧才写终点构图句」等规则全依赖它。这条事实段表里现成、也有中文渲染，
    # 直接调 ``render_give_images``——与段表清单、出站清单同一份，不另写 token 翻译。
    # ``film_end`` 只对**单段** fl2v 的开场有效：全片尾帧在单段片子里就是这一段的
    # 终点画面；多段时它属于最后一段（见 ``frames.optional_images_for``，#147）。
    give_images = render_give_images(ctx.segment, ctx.plan.mode,
                                     single_segment=len(ctx.plan.segments) == 1,
                                     film_end=ctx.film_end)
    return f"【本段给图】{give_images}\n"


def _opening_still_block(plan: DirectorPlan, segment: DirectorSegment, *,
                         start_frame: bool, description: str) -> str:
    """开场首帧图的画面事实（#322）：只进**开场段**、且该模式确有首帧槽的请求。

    判据三合一（spec #317 §5），且全部从事实与契约取、不写模式字面量：

    - ``segment.type == FIRST_SEGMENT_TYPE``：这张图是**全片第一帧**（用户交的开场
      图），只对开场段成立。``fl2v`` 的切镜段也有首帧槽，但那张图是段循环里逐段产出
      的段首帧图，写段时盘上还不存在——照槽位名放进来就会指一张不存在的图；
    - ``needs_first_frame_image(...)``：给图契约说这模式这类型有没有首帧槽。r2v 的
      开场段没有（画面来源只有参考素材），t2v 一个图槽都没有；
    - ``start_frame``：盘上真收了这张图。与 ``_film_end_block`` 的 ``film_end`` 同理，
      只凭描述字符串「碰巧」注入就会在无图会话里写出指向空气的段词。

    描述为空不产生块（``render_opening_still_block`` 自己返回空串，再叠一层
    ``_context_block`` 式的空值契约在这里没有意义——模板本身以换行开头）。
    """
    if not start_frame or not str(description).strip():
        return ""
    if segment.type != FIRST_SEGMENT_TYPE:
        return ""
    if not needs_first_frame_image(segment.type, plan.mode):
        return ""
    return render_opening_still_block(str(description))


def _request_start_block(ctx: _SegmentRequestContext) -> str:
    return _segment_start_block(ctx.plan, ctx.segment)


def _hard_cut_start_still_block(ctx: _SegmentRequestContext) -> str:
    """硬切段的起点画面事实（#382 / ADR 0043 决定 5）：只认本段自己那份描述。

    为什么缺了不出块、也不回退到 ``start_frame_description``：后者是**开场首帧图**的
    读图结果，属于全片第一段；硬切段的起点不在上一段终点（ADR 0043 决定 4），拿开场
    描述写出来的 0.00 秒与它自己那张段首帧图当场矛盾，而且每个硬切段都会错一次。
    决定 5 要求「每段段词的 0.00 秒以自己那张真实首帧为准」——#428 起这份文本
    在新主干 i2v 改认本段首帧词正文（已批准），缺项由调用方的闸门判定，组装口
    不再抛错。

    ``segment_start_descriptions is None`` 同样算缺：不拼块、也不回退到开场描述
    ——硬切段没有「全片级」画面事实，编一份开场描述顶上只会张冠李戴。调用方的
    先图后词闸与帧词批准门在写段之前已把「图/词齐没齐」判清（#428），组装口只
    负责有文本就拼、没文本就不拼，不再拿抛错替上游把关。
    """
    segment = ctx.segment
    if not needs_first_frame_image(segment.type, ctx.plan.mode):
        # 给图契约说本模式这类型没有首帧槽（当前 hard_cut 只属于 i2v，这里是防御）：
        # 没有图槽就不该逼调用方造一份指向不存在图的描述。
        return ""
    raw = ""
    if ctx.segment_start_descriptions is not None:
        raw = str(ctx.segment_start_descriptions.get(segment.index) or "")
    if not raw.strip():
        # 缺描述不再抛错（#428「连带删缺描述抛错判据」）：齐不齐由先图后词闸与
        # 帧词批准门在调用方判定，组装口缺项只不出块——抛错会把合法的无起点
        # 文本场景（新主干以首帧词文本为准、旧链由闸门兜底）一并打死。
        return ""
    return render_segment_still_block(raw)


def _request_start_still_block(ctx: _SegmentRequestContext) -> str:
    """「起点画面是什么」：紧贴「本段起点是哪」，文字事实与画面事实相邻（spec §5）。

    两份事实按段类型分源（#382）：开场段用全片唯一那张开场首帧图的读图结果
    （``start_frame_description``，#322 口径不变）；硬切段用映射里本段自己那份。
    一份请求只出现本段那一份——映射里别的段即使有描述也不许混进来。
    """
    if ctx.segment.type == "hard_cut":
        return _hard_cut_start_still_block(ctx)
    return _opening_still_block(ctx.plan, ctx.segment,
                                start_frame=ctx.start_frame,
                                description=ctx.start_frame_description)


def _request_revision_block(ctx: _SegmentRequestContext) -> str:
    """用户累积修订块（#298 留位、#300 供内容）：给图/起点之后、剧情概述之前。"""
    return _context_block(ctx.revision_context)


def _request_film_end_block(ctx: _SegmentRequestContext) -> str:
    return _film_end_block(ctx.plan, ctx.segment, film_end=ctx.film_end,
                           description=ctx.film_end_description)


def _request_story_block(ctx: _SegmentRequestContext) -> str:
    segment = ctx.segment
    return (
        f"本段剧情概述（中文，仅供你理解剧情，不得写进提示词）：{segment.summary}\n"
        f"本段最后一帧的画面（end_hook）：{segment.end_hook}。{END_HOOK_CUT_CLAUSE}\n"
    )


def _request_shell_block(ctx: _SegmentRequestContext) -> str:
    # 本段输出外壳（#130）：r2v 的六节外壳已在指令里写死，这里只服务三条单段模式。
    # 为什么要在**请求里**再写一遍：指令是通用纪律，请求是这一次的执行前提；三字段是
    # 逐字要照抄的格式，写在离产出最近的地方，模型才不会按自己习惯改字段名。
    if ctx.plan.mode == "r2v":
        return ""
    return (
        "\n【本段输出外壳】\n"
        "本段正文必须是三个字段，字段名逐字、顺序固定、节间空一行：\n"
        "`integrated_multimodal_description:` → `overall_soundscape:` → `non_diegetic_music:`。\n"
        "全英文；`<d>` 对白、歌词与画面可见文字保留原语言。不要输出这三节之外的任何段落。\n"
        # L2-02（#144 A）：声场与正文的分工写在**离产出最近**的地方。只写在角色提示词里
        # 时，模型仍会把对白与唱歌抄进 soundscape——两处写的是同一件事，缺一处就会漂。
        "`overall_soundscape:` 只写环境声、动作声与非语言人声，"
        "不重复对白、唱歌与角色能听到的音乐（它们只写在正文里）。\n"
    )


def _request_future_events_block(ctx: _SegmentRequestContext) -> str:
    return _future_events_block(ctx.plan, ctx.segment)


def _request_visual_decision_block(ctx: _SegmentRequestContext) -> str:
    """画面决策块（#299）：剧情概述之后、分镜表之前；内容由调用方渲染后传入。"""
    return _context_block(ctx.visual_decision)


# 画面决策块的两种来源形态（#299）：调用方已渲染好的整块文本，或**按段**渲染的
# 工厂。窗口镜头号是按段的（段边界常切在镜头中间），一份整块文本无法同时写对
# 两段的「本段只取 Shot N」——多段出口收工厂，单段出口与旧调用仍可传字符串。
VisualDecisionSource = str | Callable[[DirectorSegment], str]


def visual_decision_source(state: dict[str, Any],
                           shot_table: str) -> VisualDecisionSource:
    """阶段 1 画面决策块的**按段**渲染源（#299）：块首「本段只取 Shot N」取本段窗口。

    渲染本身只读复用 ``segment_prompts._visual_decision_block_for_request``——标题、
    「整份注入、其他镜头不许写进正文」的纪律与优先序声明都在那一处；本函数只负责
    把**本段窗口镜头号**（``firstframe.window_shot_numbers``，与分镜表切片同一份
    解析）喂给它，不另拼一套同义的块。

    没有可注入的内容时返回空串（用同一个渲染器判空，不另写一条判据）：调用方据此
    不产生请求块、也不多空行，与 ``_context_block`` 的空值契约一致。
    """
    if not _visual_decision_block_for_request(state):
        return ""
    return lambda segment: _visual_decision_block_for_request(
        state, window_shot_numbers(shot_table, segment.start_s, segment.end_s))


def _resolve_visual_decision(source: VisualDecisionSource,
                             segment: DirectorSegment) -> str:
    """按段取画面决策块：工厂就以本段求值，字符串原样返回（#299）。"""
    return source(segment) if callable(source) else source


# 分镜表块的两种措辞（#301）：切片成功 / 回落整表。请求里给的是哪一份必须与
# 实际下发的内容一致——回落时若仍说「只取本段窗口内」，模型会以为窗口外的镜头
# 已被省略，转而按剧情概述补写。测试从这两个常量派生形态（改字面即报红）。
SHOT_TABLE_SLICE_WORDING = (
    "分镜表（**只取本段 {start:.3f}s 起的 {window:.3f}s 窗口内**的镜头；"
    "其他镜头一个字都不能写进正文）：")
SHOT_TABLE_FULL_WORDING = (
    "分镜表（**整表**：本段窗口没有切分出镜头块，故全文给出；"
    "正文只写本段 {start:.3f}s 起的 {window:.3f}s 窗口内的镜头，"
    "窗口外的镜头一个字都不能写进正文）：")


def _request_shot_table_block(ctx: _SegmentRequestContext) -> str:
    if not str(ctx.shot_table).strip():
        return ("\n（缺分镜表原文：按本段剧情概述与 end_hook（切点）写，"
                "不得虚构窗外事件）\n")
    # 窗口与画面决策块的窗口镜头号同一份解析（``firstframe``）：写段只看到本段
    # 窗口覆盖到的镜头原文，模型不必自己在整张表里找时间窗，窗口外的镜头细节也
    # 不会串进这一段（#301）。
    excerpt, sliced = window_shot_excerpt(
        ctx.shot_table, ctx.start_s, ctx.start_s + ctx.duration_s)
    wording = SHOT_TABLE_SLICE_WORDING if sliced else SHOT_TABLE_FULL_WORDING
    return f"\n{wording.format(start=ctx.start_s, window=ctx.duration_s)}\n{excerpt}\n"


# 终审定稿逐镜词进写段请求（#451）：标题与两种措辞都只住这一处，测试从常量认
# （与 SHOT_TABLE_SLICE_WORDING / SHOT_TABLE_FULL_WORDING 同一条纪律：给的是切片
# 还是整份，请求里的话必须与事实一致，不能回落整份却声称「只取本段窗口」）。
PER_SHOT_PROMPTS_HEADER = "【逐镜词终审定稿（阶段 1 人工终审通过；本段落笔依据）】"
PER_SHOT_PROMPTS_SLICE_WORDING = (
    "下面这些是阶段 1 逐镜写词经人工终审通过后的定稿：本段只取 {scope} 的逐镜词，"
    "其他镜头的逐镜词一个字都不能写进本段正文（与分镜表同一条时间窗纪律）。"
)
PER_SHOT_PROMPTS_FULL_WORDING = (
    "下面这些是阶段 1 逐镜写词经人工终审通过后的定稿（**整份**给出：本段窗口没有"
    "切分出镜头块，故全文给出；正文只写本段 {start:.3f}s 起的 {window:.3f}s 窗口内"
    "的内容，窗口外的镜头一个字都不能写进本段正文）。"
)


def per_shot_prompts_from_state(state: Mapping[str, Any]) -> dict[int, str]:
    """把阶段 1 状态里的 ``per_shot_prompts`` 归一成「镜号 → 正文」映射（#451）。

    为什么在导演台模块里归一而不到调用点各写一次：``state`` 的形状是
    ``[{"number": N, "prompt": "..."}]``（#406 逐镜写词节点产出），写段/改词
    四个出口都要同一份映射；各写一次解析，改一处漏一处时某个出口就会静默少投
    逐镜词。空键/坏条目在这里宽容跳过（坏条目已由落盘处点名报错），不让旧会话
    缺键把阶段 2 拦死。
    """
    rows = state.get("per_shot_prompts") or []
    if not isinstance(rows, (list, tuple)):
        return {}
    mapping: dict[int, str] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            number = int(row.get("number", 0))
        except (TypeError, ValueError):
            continue
        text = str(row.get("prompt") or "").strip()
        if number >= 1 and text:
            mapping[number] = text
    return mapping


def _request_per_shot_prompts_block(ctx: _SegmentRequestContext) -> str:
    """终审通过的逐镜词块（#451）：给写段器本段窗口内那些镜的定稿原文。

    为什么按本段窗口切片而不是整份注入：逐镜词是会被写段器**照抄改写**的逐镜
    正文（与分镜表同性质），窗口外的镜头细节一旦完整出现在请求里就会串进本段
    段词（与 #301 分镜表切片同一条理由）；窗口按 ``window_shot_numbers`` 现算，
    与画面决策块同一份解析。分镜表解析不出镜头块时退回整份逐镜词（与
    ``window_shot_excerpt`` 的整表回落同口径：无法切就必须让模型自己按时间窗
    判别）。
    """
    prompts = ctx.per_shot_prompts or {}
    if not prompts:
        return ""
    window = window_shot_numbers(
        ctx.shot_table, ctx.start_s, ctx.start_s + ctx.duration_s)
    if window:
        selected = [(number, str(prompts.get(number) or "").strip())
                    for number in window]
        wording = PER_SHOT_PROMPTS_SLICE_WORDING.format(
            scope="、".join(f"Shot {number}" for number in window))
    else:
        selected = sorted((int(number), str(text or "").strip())
                          for number, text in prompts.items())
        wording = PER_SHOT_PROMPTS_FULL_WORDING.format(
            start=ctx.start_s, window=ctx.duration_s)
    selected = [(number, text) for number, text in selected if text]
    if not selected:
        return ""
    lines = [
        f"\n{PER_SHOT_PROMPTS_HEADER}",
        wording,
        # 逐镜词的 timestamp 是镜内相对坐标（真实样本 shot-02 从 00:00.000 重起），
        # 而本段正文要按本段时间轴注记写成段内相对坐标；外壳也按本段模式为准
        # （r2v 六节外壳 / 其余三字段），别让写段器把逐镜词原样当成品抄进来。
        "逐镜词里的画面、动作、声场与配乐要求就是本段要落实的内容依据；"
        "逐镜词的时间戳以各镜自己的起点为 00:00.000（镜内相对），**不要照抄**："
        "本段正文按上方时间轴注记与本段起点换算；产出格式仍按本段请求的"
        "【本段输出外壳】与写作纪律为准（逐镜词中的字段名只是原稿外壳，"
        "不要整段照搬或改变本段的输出外壳）。",
    ]
    for number, text in selected:
        lines.append(f"【定稿 Shot {number}】\n{text}")
    return "\n".join(lines) + "\n"


def _request_definitions_block(ctx: _SegmentRequestContext) -> str:
    return (_definitions_block(_require_r2v_sections(ctx.sections))
            if ctx.plan.mode == "r2v" else "")


def _request_budget_note_block(ctx: _SegmentRequestContext) -> str:
    # 参考图预算是**事前的**，不是事后截断：本段最终只会挂正文真正点名的那几张。
    # #448 收窄为每段素材硬上限 4 张（官方 9 图只作外部容量契约）、按更低目标推荐 2 张；
    # 先写清上限与选图优先级，模型才在第一版就按剧情取舍，而不是写满再被退回。
    if ctx.plan.mode != "r2v":
        return ""
    return (
        f"\n【本段参考图预算】最多引用 {SEGMENT_PICTURE_HARD_LIMIT} 张不同的 <Picture N>："
        f"每段素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张，"
        f"推荐控制在 {SEGMENT_PICTURE_RECOMMENDED} 张以内；"
        "请按本段剧情挑选**真正出场**的素材，"
        f"超过 {SEGMENT_PICTURE_HARD_LIMIT} 张会被退回重写（不会替你删图——删掉的图在"
        "正文里没有接线可落）。"
        f"{material_rules_text()}\n"
    )


def _request_budget_list_block(ctx: _SegmentRequestContext) -> str:
    # 本段的具体预算清单（#188）：上限之外还要说清**哪几张**能挂，否则规划期挑的图
    # 与写段实际挂的图会各推一套（#180 事故的第 10 张就是这么来的）。
    return _segment_budget_block(ctx.budget) if ctx.plan.mode == "r2v" else ""


def _request_wordlist_block(ctx: _SegmentRequestContext) -> str:
    return (
        "\n## 词表切片（ADR 0007 落笔侧同一份）\n"
        "下面词表**前言**里「edge-stability 句」「分段首行的锚定行」两处指针是首尾帧链的"
        "义务，导演台分段**一概不用**（见上方禁止清单）。"
        # 词表被四个角色共用，改一句等于改四份系统提示词；只能用近处声明压过远处词表。
        f"「{SETTLED_FRAME_POINTER}」这一条按上面的 end_hook 语义理解："
        "导演台分段没给尾帧时，最后一帧是本段切开的那一刻，不是要停下来摆好的落定构图；"
        "有尾帧时仍以尾帧构图为终点。词表正文的选词与写法照用。\n\n"
        f"{_WRITING_WORDLIST}\n"
    )


# 请求块的**唯一顺序真源**：新增块只在这里插一行，不碰相邻块的拼接现场。
# 顺序约束（#297）：修订块在「本段给图／本段起点」之后、剧情概述之前；画面决策块
# 在剧情概述之后、分镜表之前——越靠近产出的越靠后。
_SEGMENT_REQUEST_BLOCKS = (
    _request_instruction_block,
    _request_header_block,
    _request_give_images_block,
    _request_start_block,
    # 「本段起点是哪」之后紧跟「起点画面是什么」（spec #317 §5）：同一件事的文字
    # 事实与画面事实相邻，模型不必跨过用户修订去拼两条互不相干的线索。
    _request_start_still_block,
    _request_revision_block,
    _request_film_end_block,
    _request_story_block,
    _request_shell_block,
    _request_future_events_block,
    _request_visual_decision_block,
    _request_shot_table_block,
    # 终审通过的逐镜词紧跟在分镜表之后（#451）：镜表定边界、逐镜词定内容，
    # 两者相邻；空映射时本块返回空串，旧默认请求逐字节不变（#382 基线仍成立）。
    _request_per_shot_prompts_block,
    _request_definitions_block,
    _request_budget_note_block,
    _request_budget_list_block,
    _request_wordlist_block,
)


def build_segment_request(plan: DirectorPlan, segment: DirectorSegment, *,
                          shot_table: str = "",
                          sections: dict[str, str] | None = None,
                          film_end: bool = False,
                          film_end_description: str = "",
                          start_frame: bool = False,
                          start_frame_description: str = "",
                          segment_start_descriptions: Mapping[int, str] | None = None,
                          budget: SegmentBudget | None = None,
                          revision_context: str = "",
                          visual_decision: str = "",
                          per_shot_prompts: Mapping[int, str] | None = None,
                          film_lock: FilmLockCard | None = None) -> str:
    """组装一段的写段请求（入参全部显式，不依赖 state——issue #26 的教训）。

    请求里的时间轴提示句取 ``render_timeline_note`` 与 ``absolutize_timestamps`` 的
    同一份口径：请求里不手抄第二份注记形态，也不让模型自己算绝对秒。

    组装形态是**按固定顺序拼接的命名块**（``_SEGMENT_REQUEST_BLOCKS``）：每个块一个
    provider，块之间不共享拼接现场的局部变量。``revision_context`` /
    ``visual_decision`` 接的是调用方用共享渲染器拼好的整块文本（本模块不读 state、
    也不另拼标题）；空串/纯空白时不出现、也不多出空行（#298）。

    ``start_frame`` / ``start_frame_description`` 是开场首帧图的事实（#322）：
    盘上真有这张图，以及它被读懂成什么。注入判据只在 provider 里判一次——段类型是
    开场段、给图契约说这模式有首帧槽、描述非空（spec #317 §5）。

    ``segment_start_descriptions`` 是 i2v 多段的**逐段**起点画面事实（#382）：
    「段号 → 本段起点文本」（旧链为本段首帧图读图结果；新主干 i2v 为本段首帧词
    正文，#428）。``hard_cut`` 段只认自己这一项，缺了（含没传映射、缺键、值全
    空白）不出块、不回退开场描述；开场段仍取 ``start_frame_description``。
    传 ``None`` 保持旧路径逐字节不变。齐不齐由先图后词闸与帧词批准门在调用方
    判定（#428），不再由组装口抛错。

    ``per_shot_prompts`` 是阶段 1 终审定稿的逐镜词（镜号 → 正文，#451）：
    导演台阶段 2 此前完全没读 ``per_shot_prompts``，终审卡里改写的逐镜词到不了
    写段请求、也进不了导演包。给了才按本段窗口切片拼块；``None``/空映射不加块、
    默认调用路径逐字节不变（#382 基线）。
    """
    _require_write_mode(plan.mode)
    ctx = _SegmentRequestContext(
        plan=plan,
        segment=segment,
        shot_table=shot_table,
        per_shot_prompts=per_shot_prompts,
        sections=sections,
        film_end=film_end,
        film_end_description=film_end_description,
        start_frame=start_frame,
        start_frame_description=start_frame_description,
        segment_start_descriptions=segment_start_descriptions,
        budget=budget,
        revision_context=revision_context,
        visual_decision=visual_decision,
        note=render_timeline_note(plan, segment),
        start_s=segment.start_frame / FPS,
        duration_s=segment.export_frames / FPS,
    )
    request = "".join(provider(ctx) for provider in _SEGMENT_REQUEST_BLOCKS)
    # 全片锁定卡只读块（#404）：与 base/ref 同一份纪律——写段器读得到、但被告知
    # 不要重写，组装器随后逐字注入官方字段。空卡时返回空串，请求逐字节不变。
    if film_lock is not None:
        request += render_readonly_block(film_lock, segment.index - 1)
    return request


def normalize_segment_output(text: str, *, plan: DirectorPlan,
                             segment: DirectorSegment,
                             sections: dict[str, str] | None = None,
                             film_lock: FilmLockCard | None = None) -> str:
    """LLM 产出 → 自包含的段提示词：定义块取请求给定、注记按帧注入、时间戳换算成成片坐标。

    r2v 复用 ``assemble_ref_segment``（纯字符串拼装，没有多参的段序/时间轴判据）；
    单段模式直接把注记置顶。模型的服从性不参与这两件事——它们是代码性质，
    同 ``normalize_ref_segment_output`` 的理由。

    ``film_lock``（#404）：非空时在归一之后、校验之前把锁定卡逐字注入官方字段——
    写段器改写锁句不生效。r2v 落 ``detailed_description``，三条单段模式落
    ``integrated_multimodal_description``（与各自官方外壳同源）。空/None 时逐字节不变。
    """
    _require_write_mode(plan.mode)
    raw = str(text or "").strip()
    note = render_timeline_note(plan, segment)
    route = "ref" if plan.mode == "r2v" else "director"
    if plan.mode == "r2v":
        sections = _require_r2v_sections(sections)
        parts = split_ref_sections(raw)
        if not parts:
            # 段落都没解析出来：原样交回，由校验器报缺段（不拼假内容）。
            return raw
        task_type, summary_body = split_task_type(parts.get("summary", ""))
        detailed = absolutize_timestamps(
            _strip_self_written_notes(parts.get("detailed_description", "")),
            segment.start_frame)
        assembled = assemble_ref_segment(
            subject_definitions=sections["subject_definitions"],
            retention_analysis=sections["retention_analysis"],
            task_type=task_type or _REF_TASK_TYPE,
            summary_body=summary_body,
            detailed_body=detailed,
            overall_soundscape=parts.get("overall_soundscape", ""),
            non_diegetic_music=parts.get("non_diegetic_music", ""),
            annotations=note,
        )
        return apply_film_lock(assembled, film_lock or FilmLockCard(),
                               route=route, segment_index=segment.index - 1)
    body = absolutize_timestamps(_strip_self_written_notes(raw), segment.start_frame)
    return apply_film_lock(f"{note}\n{body}".strip(), film_lock or FilmLockCard(),
                           route=route, segment_index=segment.index - 1)


def _write_validated(plan: DirectorPlan, segment: DirectorSegment, *, llm,
                     base_request: str, sections: dict[str, str] | None,
                     role: str, label: str,
                     registry: Sequence[Sequence] = (),
                     budget: SegmentBudget | None = None,
                     kinds: Mapping[int, str] | None = None,
                     previous_text: str = "",
                     film_lock: FilmLockCard | None = None
                     ) -> tuple[str, tuple[ValidationIssue, ...], list[dict] | None] | None:
    """首写与改词共用的循环：请求 → 直调 → 归一 → 校验 → 有界重写。

    为什么抽成一处：两条路径的落笔纪律必须逐条相同（同一份请求上下文、同一套
    ``normalize_segment_output`` 时间戳换算、同一个 ``validate_director_segment``、
    同一份 ``MAX_SEGMENT_ATTEMPTS`` 预算与问题清单措辞）。此前两份循环各写一遍，
    改一处（比如重试探针或问题清单标题）另一处会静默漂——「同一语义只许一处口径」。

    返回 ``None`` ＝ **调用失败**（网关/卡住/空回复）；否则返回 ``(最后一版文本,
    问题清单, 段内素材子集记录)``。预算用尽后仍不合格时也照常返回文本与清单：改词由
    调用方「不落盘」地报给用户；批量写段据清单里的 error 硬失败，把坏文本存成
    ``.rejected.md``（#185）——处置不同，判定内容却同源。

    ``registry`` 非空时（r2v）每轮合格后还要**裁段内素材子集**；超过每段硬上限
    （#448 起 4 张）会作为一条校验错误回灌给模型重写（2026-11-01 真实现场：第 2 段
    引用了 10 张、当时上限 9）。超限时按 ``material_rules`` 先舍道具、保留人物与场景，
    人物/场景仍超限才回灌。「超了就地截断」不是选项——截掉的图在正文里没有接线可落，
    写出来的段会指着空气。给了 ``budget`` 时再核一道「子集 ⊆ 预算」（#188）：预算外的
    道具按同一规则先舍，预算外的人物/场景回灌重写。``kinds`` 是原号→资产类别（共用
    规则输入，与 ref 路线同源）。

    ``previous_text`` 是上一段的**定稿段词**，只服务跨段首镜守卫（#197）：批量逐段写
    时由 ``write_director_segments`` 传现成的 ``written[-1].text``；单段首写与改词拿不到
    上一段，传空串即自动不判（宁可放过，不做无事实的猜测）。
    """
    request = base_request
    # 初值给空串而不是 None：循环体保证第一次走到 return 前一定赋过值，
    # 用 None 只会让每个 return 站点都要多一次无意义的判空。
    text = ""
    issues: tuple[ValidationIssue, ...] = ()
    for attempt in range(MAX_SEGMENT_ATTEMPTS):
        # 每一轮都从「没有子集记录」开始：``record`` 只由本轮的裁剪产生。放在循环外
        # 初始化时，上一轮裁好子集、这一轮直接写坏的情况会把旧 record 配着新 text
        # 一起返回——调用方照它落 ``assets-in-segment.json``，段词与挂图就不同源了。
        record: list[dict] | None = None
        raw = _direct_write(llm, request, role=role, label=label)
        if raw is None:
            return None
        text = normalize_segment_output(
            raw, plan=plan, segment=segment, sections=sections, film_lock=film_lock)
        issues = tuple(validate_director_segment(
            text, plan.mode, plan=plan, segment=segment,
            previous_text=previous_text))
        errors = [issue for issue in issues if issue.severity == "error"]
        if not errors and registry and sections is not None:
            try:
                text, record = _scope_segment_text(
                    text, plan=plan, segment=segment,
                    sections=sections, registry=registry,
                    kinds=kinds, budget=budget)
            except SegmentAssetOverflowError as exc:
                # 只接「本段素材太多」这一类（``compute_segment_scope`` 的设计边界）：
                # 它是**可以被模型自己修好的**——少引用一张、把两张合并成一句描述。
                # 同时并进 ``issues``：预算用尽时调用方要能在出站清单上看到这条，
                # 而不是只有「六节齐全」的一串绿。
                overflow = ValidationIssue(
                    "error", "DIRECTOR_PICTURE_OVERFLOW", str(exc))
                issues = (*issues, overflow)
                errors = [overflow]
            else:
                # 裁完的正文换了图号，再走一遍同一条校验器（标号改了，悬空与否重算）。
                # 子集重建会重新拼装六节，锁定卡在这里再盖一遍（幂等）——保证校验器
                # 看到的永远是「已注入锁定卡」的最终正文，而不是重建前的中间态（#404）。
                text = apply_film_lock(
                    text, film_lock or FilmLockCard(),
                    route=("ref" if plan.mode == "r2v" else "director"),
                    segment_index=segment.index - 1)
                issues = tuple(validate_director_segment(
                    text, plan.mode, plan=plan, segment=segment,
                    previous_text=previous_text))
                errors = [issue for issue in issues if issue.severity == "error"]
                if not errors:
                    # 台账对账（#433）：子集原号必须都在台账里。不在台账的号是模型
                    # 编出来的槽位——``compute_segment_scope`` 会把它当「未登记素材」
                    # 一并收进子集、重编号后正文与子集自洽，校验器便无从判悬空；
                    # 不在这里拦，就会落一份引用不存在槽位的段词（定义块还被裁空）。
                    # 与预算校验同格、同一条回灌路：点名段号与槽号，可区分于预算文案。
                    registered = {int(row[0]) for row in registry}
                    ghosts = [row for row in (record or [])
                              if int(row["original"]) not in registered]
                    if ghosts:
                        listed = "、".join(
                            f"<Picture {row['original']}>" for row in ghosts)
                        mismatch = ValidationIssue(
                            "error", "DIRECTOR_PICTURE_RECONCILE_MISMATCH",
                            f"第 {segment.index} 段引用了台账上不存在的槽位：{listed}。"
                            "新词 Picture 与台账子集对账不一致，已拒写；"
                            "请删掉不存在的引用，或先把素材登记进台账。")
                        issues = (*issues, mismatch)
                        errors = [mismatch]
                    else:
                        # 子集 ⊆ 预算才算合格（#188）：超出去的图是规划与写段各推一套的
                        # 证据，回灌给模型自己取舍——用尽后由调用方的硬失败接住。
                        violation = _budget_violation(segment, record, budget)
                        if violation is None:
                            return text, issues, record
                        issues = (*issues, violation)
                        errors = [violation]
        elif not errors:
            return text, issues, record
        if attempt + 1 == MAX_SEGMENT_ATTEMPTS:
            # 重试预算用尽：交回最后一版与问题清单，由调用方决定怎么展示/是否落盘。
            return text, issues, record
        request = (
            f"{base_request}\n\n"
            "【上一次产出被校验器判为不合格，请按下列问题修正后重写】\n"
            + "\n".join(f"- {issue.code}: {issue.message}" for issue in errors)
        )
    return text, issues, record


def write_director_segment(plan: DirectorPlan, segment: DirectorSegment, *, llm,
                           shot_table: str = "",
                           sections: dict[str, str] | None = None,
                           registry: Sequence[Sequence] = (),
                           kinds: Mapping[int, str] | None = None,
                           film_end: bool = False,
                           film_end_description: str = "",
                           segment_start_descriptions: Mapping[int, str] | None = None,
                           revision_context: str = "",
                           visual_decision: VisualDecisionSource = "",
                           per_shot_prompts: Mapping[int, str] | None = None,
                           film_lock: FilmLockCard | None = None) -> str | None:
    """写一段（直调看门狗 + 有界重写）。调用失败返回 None（调用方据此大声报错）。

    契约与 ``write_ref_segment_v2`` 同形：**调用失败**返回 None；**内容不合格**带着
    问题清单重写 ``MAX_SEGMENT_ATTEMPTS`` 次，仍不合格交回原文由出站清单当面展示
    ——不返回 None 装死（那会把「模型写坏了」和「网关卡住了」混成一件事）。

    ``revision_context`` / ``visual_decision`` 原样穿给 ``build_segment_request``：
    单段首写与批量首写必须从同一份上下文取值，否则同一张段表会有两套写作前提（#298）。
    ``visual_decision`` 可以是按段渲染的工厂（#299）：块首的窗口镜头号按段不同。
    ``segment_start_descriptions`` 同样原样穿：逐段起点画面事实的判据只在组装口
    判一次（#382），单段入口不另写一份「缺了怎么办」。
    """
    base_request = build_segment_request(
        plan, segment, shot_table=shot_table,
        sections=sections, film_end=film_end,
        film_end_description=film_end_description,
        segment_start_descriptions=segment_start_descriptions,
        revision_context=revision_context,
        visual_decision=_resolve_visual_decision(visual_decision, segment),
        per_shot_prompts=per_shot_prompts,
        film_lock=film_lock)
    result = _write_validated(
        plan, segment, llm=llm, base_request=base_request, sections=sections,
        role=DIRECTOR_SEGMENT_WRITER_ROLE,
        label=f"第 {segment.index} 段导演台写段", registry=registry,
        kinds=kinds, film_lock=film_lock)
    return None if result is None else result[0]


# 改词请求的块标题：请求文本、测试里的假模型（按 ``_REWRITE_CURRENT_HEAD`` 切出当前段）
# 与断言三处共用这一份（各写一遍就是又一个会各自漂的字面量，同
# ``ref_segments.REF_SEGMENT_BODY_HEAD`` 的纪律）。
_REWRITE_REQUIREMENT_HEAD = "【用户看过成片后不满意：只改画面正文】"
_REWRITE_CURRENT_HEAD = "【当前段提示词（只改其中的画面正文）】"


@dataclass(frozen=True)
class RewriteOutcome:
    """一轮改词的结果（#113）。

    ``text is None`` ＝ **调用失败**（网关/卡住/空回复）；``errors`` 非空 ＝ **产出不合格**
    （重写预算已用尽）。两类都必须让调用方「原词不动、不落账、留在等待里」，所以不能像
    首写那样把两种失败压成同一个 ``str | None``——首写的失败由出站清单逐段展示，
    改词的失败则要当场说清是哪一类，用户才知道该重按 e 还是先查网关。
    """

    text: str | None
    issues: tuple[ValidationIssue, ...] = ()
    # 新子集记录（#433）：改词器完成子集重裁后交回，调用方照它回写段内素材表——
    # 否则新词换了引用图、表还是旧的，打包期照旧表挂图就成了「词指新图、包挂旧图」。
    record: tuple[dict, ...] = ()

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")


def build_rewrite_request(plan: DirectorPlan, segment: DirectorSegment, *,
                          current_text: str, shot_table: str = "",
                          sections: dict[str, str] | None = None,
                          film_end: bool = False,
                          film_end_description: str = "",
                          start_frame: bool = False,
                          start_frame_description: str = "",
                          segment_start_descriptions: Mapping[int, str] | None = None,
                          revision_context: str = "",
                          feedback: str = "",
                          visual_decision: VisualDecisionSource = "",
                          per_shot_prompts: Mapping[int, str] | None = None,
                          film_lock: FilmLockCard | None = None) -> str:
    """一轮改词的请求（#113）：**同一份写段上下文** ＋ 当前段提示词 ＋ 只改正文的要求。

    为什么直接复用 ``build_segment_request`` 而不是另写一份精简请求：改词的落笔纪律与
    首写必须逐条相同（时间窗外禁区、分镜窗口、词表切片、r2v 定义块），少一处就会
    改出「首写合格、改词走样」的两套方言（「同一语义只许一处口径」）。两个上下文块
    也因此天然同源：两者都来自上游同一份上下文（画面决策块是按段求值的工厂时，
    各段仍由同一个渲染器产出），这里与首写走同一个组装（#298／#299）。
    ``segment_start_descriptions`` 也走同一个组装（#382）：改词时传不传映射，
    请求拼法与首写同源——首写与改词看到的是同一份起点画面事实（#428 起缺项
    不出块、不报错，见 ``build_segment_request``）。

    时间基那句是本请求最要紧的提示：``current_text`` 是盘上的段文件，里面的 ``At``
    时间戳已是**成片坐标**（组装器加过本段起点）；模型照抄它会被组装器再加一次、
    落出本段窗口。所以下面先把当前段原文**转回本段相对坐标**再交给模型，并在要求里
    写清「00:00.000 = 本段第一帧」与组装器会补上的起点秒——实现与提示两边同一条口径，
    不能只靠模型自觉（2026-10-31 复审实测：只写提示时模型照抄，时间戳翻倍）。

    ``feedback`` ＝ 用户的原话意见（#395）：非空时意见全文紧跟在要求头之后、放在「只改
    画面正文」纪律之前——意见只定位问题，纪律仍是硬约束，顺序不能反。空/纯空白时整份
    请求与现行逐字一致（CLI 按 e 的写死文案保留，不偷偷长出一段空意见）。
    """
    base = build_segment_request(
        plan, segment, shot_table=shot_table,
        sections=sections, film_end=film_end,
        film_end_description=film_end_description,
        start_frame=start_frame,
        start_frame_description=start_frame_description,
        segment_start_descriptions=segment_start_descriptions,
        revision_context=revision_context,
        visual_decision=_resolve_visual_decision(visual_decision, segment),
        per_shot_prompts=per_shot_prompts,
        film_lock=film_lock)
    start_s = segment.start_frame / FPS
    relative_current = relativize_timestamps(current_text, segment.start_frame)
    opinion = str(feedback or "").strip()
    opinion_block = f"用户意见：{opinion}\n\n" if opinion else ""
    return (
        f"{base}\n\n"
        "---\n"
        f"{_REWRITE_REQUIREMENT_HEAD}\n"
        f"{opinion_block}"
        "用户已经在导演台里看过这一段的成片，画面不满意。请按同样的写作纪律重写本段，"
        "让画面更贴合本段剧情概述、end_hook（切点）与分镜表。\n\n"
        "纪律：\n"
        "1. **只改画面正文**：不写时间轴注记、不写起止状态句、不写图片对齐指令行"
        "（上文禁止清单照旧生效）——注记由组装器按帧注入。\n"
        "2. 没被点名的问题不要顺手改：提示词是逐轮小步改的，全篇重写会把没提到的细节"
        "一并漂走。\n"
        f"3. 正文时间基**相对本段起点**（00:00.000 = 本段第一帧）；组装器会再加上本段在"
        f"成片里的起点 {start_s:.3f}s——**不要照抄**下面当前段提示词里的绝对时间戳。\n"
        "4. 只输出提示词纯正文：不要解释、不要 markdown 围栏、不要前言或结语。\n\n"
        f"{_REWRITE_CURRENT_HEAD}\n{str(relative_current).strip()}\n"
    )


def rewrite_director_segment(plan: DirectorPlan, segment: DirectorSegment, *, llm,
                             current_text: str, shot_table: str = "",
                             sections=None, film_end: bool = False,
                             film_end_description: str = "",
                             start_frame: bool = False,
                             start_frame_description: str = "",
                             segment_start_descriptions: Mapping[int, str] | None = None,
                             revision_context: str = "",
                             feedback: str = "",
                             visual_decision: VisualDecisionSource = "",
                             per_shot_prompts: Mapping[int, str] | None = None,
                             registry: Sequence[Sequence] = (),
                             budget: SegmentBudget | None = None,
                             kinds: Mapping[int, str] | None = None,
                             film_lock: FilmLockCard | None = None) -> RewriteOutcome:
    """按「看过成片、不满意」重写一段（#113）：与 ``write_director_segment`` 同形。

    同形之处就是票面要的「同一份写段指令与同一个校验器」：请求从
    ``build_segment_request`` 的同一份上下文长出来，产出走
    ``normalize_segment_output``（注记代码注入、时间戳合成片坐标）＋
    ``validate_director_segment``（禁起止状态句、禁对齐行、时间戳落本段窗口），
    不合格按 ``MAX_SEGMENT_ATTEMPTS`` 有界重写。

    与首写的差别只有一个返回值形态：首写把「调用失败」与「内容坏」都交给出站清单逐段
    展示；改词发生在等待循环里，必须当场分开报（见 ``RewriteOutcome``），且**任何一类
    都不许覆盖原段提示词**（写坏词比不改更糟：用户会拿它去重跑）。

    ``sections`` 只在 r2v 用到：六节外壳的第 1、3 节逐字取它（``_require_r2v_sections``）。
    调用方从**盘上的段文件**取（``split_ref_sections(current_text)``），不从阶段 1 的
    中文素材取——那份素材已经过 ``refdefs`` 变成英文、又按段裁成了子集；改词若退回
    全局中文块，改出来的段会和同目录其它段用两套定义（2026-11-01 真实现场）。

    ``feedback`` ＝用户意见全文（#395），原样穿给 ``build_rewrite_request``：本函数
    只负责「把意见递到模型眼前」，不清洗不截断——账行记的是同一份原文，两处各洗一次
    就会在账上对不上（「同一语义只许一处口径」）。

    ``registry`` / ``budget``（#433）：改词也按新正文重裁本段子集——台账是全片登记、
    预算是本段那条，与首写同源；新子集与新词 Picture 对账、预算校验在循环内拦截，
    合格才把新子集记录交回（看 ``RewriteOutcome.record``）。不传则退回改词前行为
    （不裁子集，适合非 r2v 与无台账的旧调用）。``kinds``（#448 原号→资产类别）与
    首写同源透传，超限/超预算先舍道具。

    保留面断言（#433）：r2v 时返回前逐字核对新词的定义块与保留分析两节——全量口径
    （子集＝台账全量、未发生重编号）下须与传入 ``sections`` 逐字一致；子集重裁口径下
    须与原词那两节裁剪重编号后的预期一致（否则「定义块悄悄变了」会被当作新词落盘）。
    哪一节不一致就合成一条 ``DIRECTOR_REWRITE_PRESERVE_MISMATCH`` 点名节名拒写。
    """
    parts = _sections_mapping(sections)
    sections = _require_r2v_sections(parts) if plan.mode == "r2v" else None
    base_request = build_rewrite_request(
        plan, segment, current_text=current_text, shot_table=shot_table,
        sections=sections, film_end=film_end,
        film_end_description=film_end_description,
        start_frame=start_frame,
        start_frame_description=start_frame_description,
        segment_start_descriptions=segment_start_descriptions,
        revision_context=revision_context, feedback=feedback,
        visual_decision=visual_decision, per_shot_prompts=per_shot_prompts,
        film_lock=film_lock)
    result = _write_validated(
        plan, segment, llm=llm, base_request=base_request, sections=sections,
        role=DIRECTOR_SEGMENT_REVISER_ROLE,
        label=f"第 {segment.index} 段导演台改词", registry=registry,
        budget=budget, kinds=kinds, film_lock=film_lock)
    if result is None:
        return RewriteOutcome(text=None)
    text, issues, record = result
    if plan.mode == "r2v" and record is not None:
        # 保留面逐字断言（#433）：子集重裁后那两节已按新子集裁剪重编号，不能再拿传入
        # 的全量/旧子集原文比——比的必须是「原词那两节按新子集裁剪后」的预期形态。
        # 这也是对账的一部分：新词若在重裁之外又动了定义块，预期与实际就对不上。
        scope = SegmentAssetScope.from_dict(
            {"pictures": [{"new": item["new"], "original": item["original"],
                            "name": item.get("name", "")} for item in record],
             "subjects": [item["original"] for item in record]})
        expected = scope_ref_sections(split_ref_sections(current_text), scope)
        actual = split_ref_sections(text)
        mismatched = [
            name for name in ("subject_definitions", "retention_analysis")
            if actual.get(name, "") != expected.get(name, "")]
        if mismatched:
            detail = "；".join(
                f"第 {segment.index} 段改词保留面不一致：节「{name}」被改动"
                "（定义块与保留分析须逐字保留，只许随子集裁剪重编号），已拒写"
                for name in mismatched)
            issues = (*issues, ValidationIssue(
                "error", "DIRECTOR_REWRITE_PRESERVE_MISMATCH", detail))
            return RewriteOutcome(text=text, issues=issues, record=tuple(record))
    return RewriteOutcome(text=text, issues=issues, record=tuple(record) if record else ())


# 段内素材表（r2v）：``director/assets-in-segment.json``，段号 → 该段挂的图
# （``new`` 是段内槽号，``original`` 是全局登记号，``name`` 是台账语义名）。
# 打包**照它挂图**、不自己再推一遍子集：写段与打包各推一次就是同一契约两处口径，
# 哪边先改都会让「段词里的 <Picture 3>」和「包里的第 3 张」变成两张不同的图。
SEGMENT_ASSETS_FILENAME = "assets-in-segment.json"


def segment_assets_path(session_dir: str | Path) -> Path:
    return Path(session_dir) / DIRECTOR_DIRNAME / SEGMENT_ASSETS_FILENAME


def _sections_mapping(sections) -> dict[str, str] | None:
    """``RefSections`` / 字典 / None → 两节字典（None 原样返回，非 r2v 不用定义块）。"""
    if sections is None:
        return None
    if hasattr(sections, "as_mapping"):
        return sections.as_mapping()
    return dict(sections)


def _scope_segment_text(text: str, *, plan: DirectorPlan, segment: DirectorSegment,
                        sections: dict[str, str], registry: Sequence[Sequence],
                        kinds: Mapping[int, str] | None = None,
                        budget: SegmentBudget | None = None
                        ) -> tuple[str, list[dict] | None]:
    """段正文 → (按本段素材子集重写后的正文, 子集记录)。

    子集按**已写出的正文**算，不按规划期的梗概猜：正文才是这一段真正点名了谁的证据
    （``compute_segment_scope`` 认 ``<Picture N>`` 标签与语义名两条口）。三段之后的重编号
    全部交给 ``scope_ref_sections`` / ``rewrite_picture_labels``——那是多参路线已经用
    过的同一套改写，导演台不另写一份。

    ``registry`` 为空时**不裁**（返回原文与 None）：只有测试与旧调用会走这一支，
    真实流程必须给登记表，否则超过每段硬上限会在打包期点名报错（不静默丢图）。

    #448：``refs_per_segment`` 取共用硬上限 4 张（官方 9 图只是外部容量契约）；``kinds``
    让超限时按 人物 > 场景 > 道具 先舍道具；``budget`` 有出镜预算时把预算原号传给
    ``compute_segment_scope``——预算外的道具按同一规则先舍，预算外的人物/场景留给
    ``_budget_violation`` 回灌（空预算是「不约束」，不传 budget_numbers）。
    """
    if not registry:
        return text, None
    parts = split_ref_sections(text)
    if not parts:
        return text, None
    shot_text = "\n".join(filter(None, (
        parts.get("summary", ""), parts.get("detailed_description", ""))))
    budget_numbers = (
        {item.number for item in budget.pictures}
        if budget is not None and budget.pictures else None)
    scope = compute_segment_scope(
        shot_text=shot_text,
        subject_definitions=str(sections.get("subject_definitions", "")),
        registry=[(int(item[0]), str(item[1]), "") for item in registry],
        refs_per_segment=SEGMENT_PICTURE_HARD_LIMIT,
        segment_label=f"段 {segment.index}",
        kinds=kinds, budget_numbers=budget_numbers)
    record = [{"new": item.new_picture, "original": item.original_picture,
               "name": item.name} for item in scope.pictures]
    full = {int(item[0]): int(item[0]) for item in registry}
    if len(scope.pictures) == len(registry) and scope.picture_map == full:
        return text, record  # 全量即为子集：段词一字不改（与改动前行为逐字一致）

    scoped = scope_ref_sections(parts, scope)
    note = render_timeline_note(plan, segment)
    # #448：被先舍的道具与一致性锚一样不占槽——正文里它们先按原号换成无标签描述，
    # 再按新号重编号；顺序不能反（理由同 ``scope_ref_sections._filter_block``）。
    detailed = rewrite_anchor_picture_labels(
        parts.get("detailed_description", ""), scope.non_depicted_numbers)
    detailed = rewrite_picture_labels(detailed, scope.picture_map)
    if detailed.startswith(note):
        # 组装器已注入的注记：重建时由 assemble_ref_segment 再加一次，先摘掉。
        detailed = detailed[len(note):].lstrip("\n")
    # 摘要与音轨两节也要取**裁剪后**的版本（票 #184）：它们本来就是段内视角的文本，
    # 模型却按整片编号写（真实现场：第 1 段只挂 2 张，摘要却写 <Picture 18>）。
    # 用未裁剪的 ``parts`` 重建，正文换了号、摘要还指着旧号，段内标签于是悬空。
    task_type, summary_body = split_task_type(scoped.get("summary", ""))
    rebuilt = assemble_ref_segment(
        subject_definitions=scoped.get("subject_definitions", ""),
        retention_analysis=scoped.get("retention_analysis", ""),
        task_type=task_type or _REF_TASK_TYPE,
        summary_body=summary_body,
        detailed_body=detailed,
        overall_soundscape=scoped.get("overall_soundscape", ""),
        non_diegetic_music=scoped.get("non_diegetic_music", ""),
        annotations=note,
    )
    return rebuilt, record


def write_segment_assets(session_dir: str | Path,
                         scopes: dict[int, list[dict]]) -> Path | None:
    """段内素材表**合并写**；没有 r2v 段（空表）时**不写文件**（别的模式没有素材子集）。

    为什么先读盘再并（票 #184）：重跑单段时调用方只带本轮那一段的记录，整份覆盖写会把
    其它段的子集一起抹掉，而且不报错——打包期就照空表挂图、或退回旧口径整份挂，
    「修好一段、弄坏九段」。所以盘上已有的段原样保留，只有本轮出现的段号被替换；
    条目仍由同一份 ``json.dumps`` 序列化，其它段逐字节不变。
    """
    if not scopes:
        return None
    path = segment_assets_path(session_dir)
    merged = load_segment_assets(session_dir)
    for index, entries in scopes.items():
        merged[int(index)] = list(entries)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {str(index): entries for index, entries in sorted(merged.items())}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_segment_assets(session_dir: str | Path) -> dict[int, list[dict]]:
    """读段内素材表；文件不在＝**旧会话**（全量挂图口径），返回空表。

    空表不是错误：改动前的包就是「每段挂全量」，旧会话续跑必须照旧打得出来。
    """
    path = segment_assets_path(session_dir)
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {int(index): list(entries) for index, entries in raw.items()}


def write_director_segments(plan: DirectorPlan, *, llm, session_dir: str | Path,
                            shot_table: str = "",
                            sections=None,
                            registry: Iterable[Sequence] = (),
                            kinds: Mapping[int, str] | None = None,
                            film_end: bool = False,
                            film_end_description: str = "",
                            start_frame: bool = False,
                            start_frame_description: str = "",
                            segment_start_descriptions: Mapping[int, str] | None = None,
                            revision_context: str = "",
                            visual_decision: VisualDecisionSource = "",
                            per_shot_prompts: Mapping[int, str] | None = None,
                            only_missing: bool = False,
                            film_lock: FilmLockCard | None = None) -> list[WrittenSegment]:
    """逐段写并落盘 ``GENxxx/director/segment-NN.md``（1 起）。

    出错就**停下并点名段号**：调用失败（``RuntimeError``）与模式不可写（``ValueError``）
    都不许写成半段假内容——半份段表比没写更糟，用户会拿它去打包（#104）。
    已落盘的前几段保留：它们是真实产物，重跑会覆盖同名文件。

    **内容不合格同样硬失败（#185）**：有界重写用尽仍有 error（含
    ``DIRECTOR_PICTURE_OVERFLOW``）时不写正式段文件，坏文本改存同目录同段号的
    ``segment-NN.rejected.md``，抛 ``DirectorSegmentRejectedError``。以前这里照写正式
    文件，用户要等到打包才收到一句不点名的话——「超了也照写」让坏段看起来是成品。
    每次写成功后只清掉**该段自己**那份 ``.rejected.md``，绝不整批清空：别的段的坏段
    是用户排查到一半的证据，跑一次第 1 段就抹掉它们等于毁证。

    ``sections`` 是**全片**定义块（r2v 必填；来自 ``refdefs.build_ref_sections`` 的英文
    两节）。每段写完后按本段正文裁一份子集（#448 起每段素材硬上限 4 张，超限按共用
    规则先舍道具、保留人物与场景），裁完的子集落 ``assets-in-segment.json`` 给打包期
    照挂——段词与挂图同源，不许各推一遍。``kinds``（原号→资产类别）原样穿给
    ``_write_validated``，与 ref 路线同一套 ``material_rules`` 口径。

    段内素材预算（``asset-budget.json``，#186 落盘）从盘上读：本段实际子集必须是它的
    **子集**（#188）。超出的图作为一条 ``DIRECTOR_BUDGET_VIOLATION`` 进有界重写，用尽
    仍超就走下面的硬失败。少于预算不阻断；没有预算文件的旧会话不校验（#189 出声）。

    ``only_missing`` 只服务工作台的续跑（#262）：已在盘上的段词是用户已经看过的产物，
    不重写、也不重付一次模型调用；跳过时仍把盘上正文当作「上一段定稿」喂给跨段守卫。

    ``revision_context`` / ``visual_decision`` 是**本轮执行**的两个上下文块
    （#298／#299）：逐段穿给 ``build_segment_request``；画面决策块可以是按段渲染的
    工厂，逐段以本段窗口镜头号求值。调用方（工作台、向导）从同一份写段上下文取值；
    续跑重建的那一份也必须来自本会话盘上事实，不读实例级残留。

    ``start_frame`` / ``start_frame_description`` 是开场首帧图的事实（#322）：盘上
    真有这张图、以及它被读懂成了什么。原样逐段透传——该不该注入由 provider 按给图
    契约判，调用方只负责把事实交进来。

    ``segment_start_descriptions`` 是 i2v 多段的**逐段**起点画面事实（#382）：
    段号 → 本段首帧图的读图结果，原样逐段透传给组装口。``hard_cut`` 段缺自己那一项
    时组装口点名段号抛 ``ValueError``（不是跳过、也不是回退成开场描述）；本入口
    不重复判据——两处各判一次，改一处漏一处时请求会悄悄少块。
    """
    _require_write_mode(plan.mode)
    global_sections = _sections_mapping(sections)
    if plan.mode == "r2v":
        global_sections = _require_r2v_sections(global_sections)
    # 预算从**盘上**读：向导在写段之前已由 #186 落盘（``persist_director_plan``）。
    # 文件不在＝旧会话，空表 → 每段 ``for_segment`` 返回 None → 不做预算校验（#189
    # 在打包期出声）；r2v 的「规划师没挑图」是**有**条目的空 ``pictures``，两种情形
    # 不混（见 ``_budget_violation``）。
    budget = (load_asset_budget(Path(session_dir))
              if plan.mode == "r2v" else None)
    registry_rows = tuple(registry)
    written: list[WrittenSegment] = []
    for segment in plan.segments:
        path = segment_path(session_dir, segment.index)
        if only_missing and path.is_file():
            # 已落盘的段原样算进 ``written``：下一段的跨段首镜守卫要比的是盘上
            # **定稿正文**，跳过后留一个空洞会让守卫静默失效。
            written.append(WrittenSegment(
                index=segment.index, type=segment.type, path=path,
                text=path.read_text(encoding="utf-8"), issues=()))
            continue
        # 子集裁剪在**有界重写循环里**（``_write_validated``）：超过每段硬上限 4 张时把
        # 「本段素材太多」当一条校验错误回灌，让模型自己取舍后再写一遍；三次仍超才停。
        # 裁完再校验、再落盘——盘上的段文件与段内素材表永远同一版。
        segment_budget = budget.for_segment(segment.index) if budget is not None else None
        # 上一段的**定稿文本**（不是 end_hook）：跨段首镜守卫要比的是同一条流水线
        # 真的写出来的东西，中英混排的规划字段无法与英文段词比二元组（#197）。
        previous_text = (written[-1].text
                         if written and written[-1].index == segment.index - 1 else "")
        base_request = build_segment_request(
            plan, segment, shot_table=shot_table, sections=global_sections,
            film_end=film_end, film_end_description=film_end_description,
            # 开场首帧图的事实原样透传；「该不该出现」只在 provider 里判一次，
            # 这里不重复判据（两处各判一次，改一处漏一处时请求会悄悄多一块）。
            start_frame=start_frame,
            start_frame_description=start_frame_description,
            segment_start_descriptions=segment_start_descriptions,
            budget=segment_budget,
            revision_context=revision_context,
            visual_decision=_resolve_visual_decision(visual_decision, segment),
            per_shot_prompts=per_shot_prompts,
            film_lock=film_lock)
        result = _write_validated(
            plan, segment, llm=llm, base_request=base_request,
            sections=global_sections, role=DIRECTOR_SEGMENT_WRITER_ROLE,
            label=f"第 {segment.index} 段导演台写段", registry=registry_rows,
            budget=segment_budget, kinds=kinds, previous_text=previous_text,
            film_lock=film_lock)
        if result is None:
            raise RuntimeError(
                f"第 {segment.index} 段导演台写段调用失败（已落盘 {len(written)} 段）："
                "失败原因见上一行警告；已落盘的段可续跑复用")
        text, issues, record = result
        errors = tuple(issue for issue in issues if issue.severity == "error")
        if errors:
            # 有界重写用尽仍不合格：坏文本**只**存成 ``.rejected.md``，正式段文件一个
            # 字节都不写。继续往下走会让一份注定打不出包的段表看起来像成品（#185）。
            rejected = rejected_segment_path(session_dir, segment.index)
            rejected.parent.mkdir(parents=True, exist_ok=True)
            rejected.write_text(text.rstrip() + "\n", encoding="utf-8")
            raise DirectorSegmentRejectedError(segment.index, errors, rejected)
        path = segment_path(session_dir, segment.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.rstrip() + "\n", encoding="utf-8")
        if record is not None:
            # 每段写完就**合并落盘**（#190 复审）：攒到循环结束再整份写的话，第 K 段
            # 硬失败会把 1..K-1 段已经写出的记录一起丢掉——段文件在、挂图表不在，
            # 打包期照空表挂图，而且不报错。失败段走不到这里，所以失败段不留记录。
            write_segment_assets(session_dir, {segment.index: record})
        # 该段这次合格了：它自己那份坏段证据已无对照价值，清掉。只删这一段——别的段的
        # ``.rejected.md`` 归它们自己，批量 glob 会把用户还没看的排查证据一起抹掉。
        rejected = rejected_segment_path(session_dir, segment.index)
        if rejected.is_file():
            rejected.unlink()
        written.append(WrittenSegment(
            index=segment.index,
            type=segment.type,
            path=path,
            text=text,
            # 用**重写循环交回的那一份**，不在调用处复跑校验器：复跑算不出循环里合成的
            # ``DIRECTOR_PICTURE_OVERFLOW``（它只活在 ``_write_validated`` 里），
            # 出站清单会漏报真正的问题（#185）。
            issues=issues,
            used_pictures=len(record) if record is not None else None,
        ))
    return written


def render_written_listing(plan: DirectorPlan,
                           written: list[WrittenSegment],
                           *, film_end: bool = False,
                           budget: AssetBudget | None = None) -> str:
    """出站：逐段给段号 / 类型 / 给图清单 / 文件路径，并把校验问题贴在该段下面。

    给图清单与段类型必须并排展示：段类型误判会让该段**静默丢掉首帧**（spec 风险清单），
    用户只有在这一步能核。

    ``budget`` 给了就在该段下补一句「本段预算 N、实用 M」（#188）：预算估多了、写段
    用少了不阻断，但用户得看得见差在哪。M 取写段期的子集记录（``used_pictures``），
    没有记录（非 r2v / 无素材登记）时不显示，不另造一份「数正文标签」的口径。
    """
    from .planning import render_give_images  # 与段表清单同一份渲染（不再抄一份 token 翻译）

    lines = [f"导演台段提示词（{plan.mode} · {len(written)} 段）："]
    single_segment = len(plan.segments) == 1
    for item in written:
        segment = plan.segments[item.index - 1]
        images = render_give_images(segment, plan.mode,
                                    single_segment=single_segment, film_end=film_end)
        lines.append(
            f"  段{item.index} {segment.label}  给图：{images}  → {item.path}")
        entry = budget.for_segment(item.index) if budget is not None else None
        if entry is not None and item.used_pictures is not None:
            lines.append(f"    本段预算 {entry.slot_count}、实用 {item.used_pictures}")
        for issue in item.errors:
            lines.append(f"     [{issue.severity.upper()}] {issue.code}: {issue.message}")
    return "\n".join(lines)

