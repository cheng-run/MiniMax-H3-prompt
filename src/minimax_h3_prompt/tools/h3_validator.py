"""H3 提示词规则校验器。

规则取自 ``references/base-en.txt``、``ref-en.txt`` 两份 vendor 文本。那两份是**给人读的
对照物**、不是运行时输入（本模块不打开它们）：要逐字符照抄的部分在这里落成常量，由
``tests/test_official_references.py`` 逐字钉回**仓内副本**——**改常量不同步副本、或重新
vendor 副本不同步常量，都会报红**。裁定与取舍见 ``docs/adr/0008``。

注意副本里混着 3 处**本仓增补**（整秒切点、`:89` 示例、edge-stability 段），
逐条定性见 ``references/README.md`` 的账本；它们不是上游原文，注释里不许写「官方要求」。
供质检节点 / 提示词工程师 / agent 工具调用。

严重级别：
- error   阻塞性问题，必须修（格式/标签/时间戳/段落顺序）
- warning 建议性问题（词数、句子数、编号跳跃、缺 edge-stability 句等）
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from ..route_capabilities import route_capabilities
from ..text_patterns import (
    AT_TIMESTAMP as _TIME_RE,
    PICTURE_TAG as _PICTURE_RE,
    SHOT_TAG as _SHOT_RE,
    TIMESTAMP_ONLY_LINE as _BARE_TIMESTAMP_LINE,
)

# 镜头标记口径（有意区别于 text_patterns.shot_block_matches）：段提示词验证器把
# 正文里出现的每个 [Shot N] 都当结构标记——官方 base-en.txt:181 的多镜样例就把
# [Shot 2] 写在上一句之后（同一行），按行首过滤会漏掉块、误放 MULTI_SHOT_SEGMENT。
# 行首判据只属于镜头表与生产拆分的口径（那里必须排除正文内联 `[Shot N]` 提及，
# 2026-12-17 director-r2v 实跑）；两边各守自己的形态，不互相套用。

_DIALOG_OPEN_RE = re.compile(r"<d>")
_DIALOG_CLOSE_RE = re.compile(r"</d>")
_LANG_TAG_RE = re.compile(r"<d>\s*\[([A-Za-z\-]{2,})\]")
_SPEAKER_RE = re.compile(r"\(S(\d+)\)")
_AUDIO_RE = re.compile(r"<Audio\s+(\d+)>")
_VIDEO_RE = re.compile(r"<Video\s+(\d+)>")
_WORD_RE = re.compile(r"[A-Za-z]+")
_SENTENCE_RE = re.compile(r"[.!?]+")

# 官方格式迁移（2026-09-22 spec / issue #2）：自创结构一律禁止（行首标记式）
_BANNED_SECTION_MARKERS = ("GLOBAL_LOCK", "BRIDGE_FROM", "END_HOOK")
# 首行时长句（官方由帧变体指令行承载时长）
_DURATION_SENTENCE_RE = re.compile(r"^This is a \d+(?:\.\d+)?-second continuous shot\.")
# 关键节拍距段尾最小余量（spec 决策 Q1：出场动作需要展开空间）
_END_MARGIN_S = 1.0

# edge-stability 句，逐字符取自 ``references/base-en.txt`` 第 92-96 行。
# **这一段是仓内增补，不是上游官方原文**（2026-11-01 核定，账本见 ``references/README.md``）：
# 上游 HF / GitHub 两份同源文本里都搜不到它，注释、票面、文档里都不许写成「官方要求」。
# 保留它的理由是本项目自己的桥接帧链——抽出的尾帧要保持轮廓锐利，留给下一段当首帧参考，
# 与上游 §4.2 那段理由句无关（那句同属仓内增补）。
#
# **代码里唯一一处写死照抄原文的地方**（2026-09-27，issue #35）：写段模板（segment_prompts）
# 从这里插值，角色提示词由加载处（``agents.OFFICIAL_VERBATIM_ROLES``）注入，测试用例取常量
# 而不另抄——原先那三处手抄已删。
# 「唯一」的口径是**出站文本的来源**，不含文档引文与样本：CONTEXT.md / ADR / playbook 里的
# 同句是引文，正样本 fixture 与各条用例里内联的同句是**样本**（样本本来就得长得像真实产出），
# 它们与这里分叉时由下面的守卫报红，但改产出文本不需要动它们。
# 唯一性由两侧守卫：常量与 references 副本的逐字一致见 tests/test_official_references.py，
# 角色 .md 里不得再出现原文、且白名单角色必须留指针见 tests/test_role_prompts.py。
# 宿主选这里不是随意的——segment_prompts 已经从本模块导入（ALIGN_TEMPLATES 同理），
# 常量若住 segment_prompts 而本模块要用，就成循环导入。校验器是裁判，判据随裁判走。
# 正样本 fixture 里同样有原文，但那是**样本不是来源**（样本本来就得长得像真实产出）。
# 2026-09-23（issue #8）：2026-09-22 迁移把它的中文译文当自创结构禁掉了，判断反了。
EDGE_STABILITY_SENTENCE = (
    "Keep every character's silhouette, facial outline, and clothing edges "
    "crisp and stable throughout; no rippling, warping, or edge shimmer."
)

REF_SECTIONS = [
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
]
BASE_SECTIONS = [
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
]
RETENTION_MARKERS = (
    "fully_preserved",
    "partially_preserved",
    "attribute_transfer",
    "weak_reference",
    "fully_copy",
    "partially_copy",
    "reference",
)

# 帧变体首行对齐指令：官方模板逐字符固定（base-en.txt 2.1）。
# 与 EDGE_STABILITY_SENTENCE 同属「全仓唯一一处写死照抄原文的地方」，见那上面的注释。
ALIGN_TEMPLATES = {
    "I2VA": "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.",
    "FL2VA": "How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot N) aligns with the S.SS-second mark of the target video.",
    "L2VA": "How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the S.SS-second mark of the target video.",
}
# 对齐指令行的检出标记：官方 base-en.txt 2.1 只有这两种句首形态。
# 判据只此一份——分段路径识别「整片锚定行」时也调 has_align_instruction，
# 两处各写一份会漂移（锚定行文本已于 issue #9 收敛到 ALIGN_TEMPLATES 单一来源）。
_ALIGN_LINE_MARKERS = (
    "For the target video",
    "How the reference pictures align with the target video",
)


def has_align_instruction(line: str) -> bool:
    """该行是否为一行图片对齐指令（首行锚定句的官方两种句首形态之一）。"""
    return any(marker in line for marker in _ALIGN_LINE_MARKERS)


_I2VA_INSTRUCTION_RE = re.compile(
    r"^For the target video, at 0\.00 seconds into the target video, "
    r"<Picture 1> \(from \[Shot (\d+)\]\) is fully referenced\.$"
)
_FL2VA_INSTRUCTION_RE = re.compile(
    r"^How the reference pictures align with the target video — "
    r"Picture 1 \(from Shot (\d+)\) aligns with the 0\.00-second mark of the target video; "
    r"Picture 2 \(from Shot (\d+)\) aligns with the (\d+)\.(\d{2})-second mark of the target video\.$"
)
_L2VA_INSTRUCTION_RE = re.compile(
    r"^How the reference pictures align with the target video — "
    r"<Picture 1> \(from \[Shot (\d+)\]\) aligns with the (\d+)\.(\d{2})-second mark of the target video\.$"
)


def _check_align_instruction(text: str, first_line: str, body: str, variant: str,
                             duration: float | None, issues: list[ValidationIssue]) -> None:
    """帧变体首行指令：模板逐字符一致、S.SS=时长两位小数、N=最终镜头、后跟一个空行。"""
    stripped = first_line.strip()
    matched = False
    if variant == "I2VA":
        m = _I2VA_INSTRUCTION_RE.match(stripped)
        if m:
            matched = True
            if int(m.group(1)) != 1:
                issues.append(ValidationIssue("error", "ALIGN_FIRST_SHOT_MISMATCH",
                                              f"I2VA 首行应为 (from [Shot 1])，实际 (from [Shot {m.group(1)}])"))
    elif variant == "FL2VA":
        m = _FL2VA_INSTRUCTION_RE.match(stripped)
        if m:
            matched = True
            first_shot, last_shot = int(m.group(1)), int(m.group(2))
            seconds = int(m.group(3)) + int(m.group(4)) / 100.0
            if first_shot != 1:
                issues.append(ValidationIssue("error", "ALIGN_FIRST_SHOT_MISMATCH",
                                              f"FL2VA 首帧应 from Shot 1，实际 Shot {first_shot}"))
            shot_nums = [int(n) for n in re.findall(r"\[Shot\s+(\d+)\]", body)]
            if shot_nums and last_shot != max(shot_nums):
                issues.append(ValidationIssue("error", "ALIGN_LAST_SHOT_MISMATCH",
                                              f"FL2VA 尾帧应对齐最终镜头 [Shot {max(shot_nums)}]，实际写 Shot {last_shot}（见 base-en.txt 2.1/3.2）"))
            if duration is not None and abs(seconds - duration) > 0.011:
                issues.append(ValidationIssue("error", "ALIGN_TIME_MISMATCH",
                                              f"FL2VA 尾帧对齐秒数应为时长两位小数 {duration:.2f}，实际 {seconds:.2f}"))
            if len(set(shot_nums)) > 1:
                issues.append(ValidationIssue("warning", "FL2VA_MULTI_SHOT",
                                              "官方规范建议 FL2VA 用单镜头连续插值；多镜头仅限用户明确指定时（base-en.txt 3.2）"))
    elif variant == "L2VA":
        m = _L2VA_INSTRUCTION_RE.match(stripped)
        if m:
            matched = True
            last_shot = int(m.group(1))
            seconds = int(m.group(2)) + int(m.group(3)) / 100.0
            shot_nums = [int(n) for n in re.findall(r"\[Shot\s+(\d+)\]", body)]
            if shot_nums and last_shot != max(shot_nums):
                issues.append(ValidationIssue("error", "ALIGN_LAST_SHOT_MISMATCH",
                                              f"L2VA 尾帧应对齐最终镜头 [Shot {max(shot_nums)}]，实际写 Shot {last_shot}"))
            if duration is not None and abs(seconds - duration) > 0.011:
                issues.append(ValidationIssue("error", "ALIGN_TIME_MISMATCH",
                                              f"L2VA 尾帧对齐秒数应为时长两位小数 {duration:.2f}，实际 {seconds:.2f}"))
    if not matched:
        issues.append(ValidationIssue("error", "ALIGN_INSTRUCTION_FORMAT",
                                      f"{variant} 首行对齐指令与官方模板不一致，必须逐字符按：{ALIGN_TEMPLATES[variant]}"))

    # 指令是第一行，之后必须有一个空行再接核心字段（base-en.txt 2.1）
    lines = text.splitlines()
    first_idx = next((i for i, l in enumerate(lines) if l.strip()), 0)
    if first_idx + 1 < len(lines) and lines[first_idx + 1].strip():
        issues.append(ValidationIssue("warning", "ALIGN_BLANK_LINE_MISSING",
                                      "对齐指令后应空一行再接核心字段"))


@dataclass
class ValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str


def only_errors(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    """只取 error 级（warning 是建议性的，不阻塞交付）。"""
    return [i for i in issues if i.severity == "error"]


def _time_to_seconds(tt: re.Match[str]) -> float:
    minutes = int(tt.group(1))
    seconds = int(tt.group(2))
    millis = int(tt.group(3))
    return minutes * 60 + seconds + millis / 1000.0


def timestamps_seconds(text: str) -> list[float]:
    """正文里所有 `At MM:SS.mmm` 的秒数，按出现顺序。"""
    return [_time_to_seconds(m) for m in _TIME_RE.finditer(text)]


# 官方字段节头行的唯一识别口径（#449/#455）：2026-12-17 真实 r2v 会话第 7/10 镜
# 写成 `` `integrated_multimodal_description:` ``（整行反引号包裹）或前置说明句 +
# ``---`` 再接反引号节头；2026-12-19 又出现第 9 镜写成 Markdown 标题
# ``## integrated_multimodal_description``（无冒号）——旧正则只认行首裸 ``header:``，
# 没有装饰/无冒号的节头一多，切节为空 → 锁定句查面 scope_len=0、注入落空、
# evaluate_post 误报 identity_break。放宽的只是行首 markdown 装饰（列表/引用/
# 标题前缀与反引号/粗斜体/删除线包边）；非标题字段名后仍必须有冒号，标题形式则
# 允许无冒号但必须整行收尾（不允许前缀命中 ``## integrated_..._extra``）。
# ``_section_span``（film_lock）与 ``_find_sections`` 必须同一口径——两处各写一份
# 正则时改一处漏一处就是又一轮「同一契约两处口径」，所以都从这里派生。
_MD_HEADING_PREFIX = r"[ \t]*#{1,6}[ \t]+"
_MD_OTHER_PREFIX = r"[ \t]*(?:>[ \t]*|[-*+][ \t]+)?"
_MD_WRAP = r"[`*_~]*"
_MD_WRAP_TAIL = r"(?:[`*_~]+(?=[ \t\r]|$))?"


def field_header_re(label_pattern: str) -> re.Pattern[str]:
    """一行「字段名:」的装饰容忍正则（#449/#455）：冒号前后的 markdown 包边可收尾。

    ``_MD_WRAP_TAIL`` 只在包边后紧跟空白/行尾时吃掉它（`` `header: ` ``），
    否则整组跳过——裸节头同行后接以 ``*``/``_`` 起笔的正文不能被错当装饰。
    Markdown 标题（``## integrated_multimodal_description``）可省略冒号，但只认
    标题整行是字段名的形态；冒号后带概述（``### header: overview``）继续兼容。
    """
    label = rf"{_MD_WRAP}(?:{label_pattern}){_MD_WRAP}"
    heading = (
        rf"{_MD_HEADING_PREFIX}{label}[ \t]*"
        rf"(?:[:：]{_MD_WRAP_TAIL}|(?=[ \t\r]*(?:\r?\n|$)))")
    plain = rf"{_MD_OTHER_PREFIX}{label}[ \t]*[:：]{_MD_WRAP_TAIL}"
    return re.compile(rf"^(?:{heading}|{plain})", re.MULTILINE)


def section_header_re(header: str) -> re.Pattern[str]:
    """单个官方字段节头的定位正则（装饰容忍，见上方口径说明）。"""
    return field_header_re(re.escape(header))


def section_headers_re(headers: Sequence[str]) -> re.Pattern[str]:
    """一组官方字段节头的定位正则（film_lock 找「下一节头」的界标用）。"""
    return field_header_re("|".join(map(re.escape, headers)))


def _find_sections(text: str, headers: list[str]) -> dict[str, tuple[str, int]]:
    """定位各段头，返回 {header: (内容, 起始行号)}。内容为段头到下一段头之间。

    节头识别统一走 ``section_header_re``（#449）：行首 markdown 装饰节头照样定位，
    ``film_lock._section_span`` 与这里共用同一份口径。
    """
    positions: list[tuple[int, int, str]] = []
    for h in headers:
        m = section_header_re(h).search(text)
        if m:
            positions.append((m.start(), m.end(), h))
    positions.sort()
    result: dict[str, tuple[str, int]] = {}
    for i, (start, end, h) in enumerate(positions):
        next_start = positions[i + 1][0] if i + 1 < len(positions) else len(text)
        result[h] = (text[end:next_start].strip(), text.count("\n", 0, start))
    return result


def _check_banned_structures(text: str, issues: list[ValidationIssue]) -> None:
    """官方格式迁移：GLOBAL_LOCK/BRIDGE_FROM/END_HOOK/首行时长句出现即报 error。

    结构标记按行首匹配（字段式自创结构）。

    **曾经的 RIPPLE_SPELL_BANNED 已移除**（issue #8）：那条规则把 Shot 块尾的中文
    「全程保持…无波纹、扭曲或边缘抖动」判为自创结构，而它正是 edge-stability 句的
    译文（英文原文见 ``EDGE_STABILITY_SENTENCE``）。要求与禁令指向同一句话，
    自相矛盾；现由 `_check_edge_stability` 单向判「块尾是否为该句原文」。
    """
    for marker in _BANNED_SECTION_MARKERS:
        if re.search(rf"^{marker}\s*[:：]", text, re.MULTILINE):
            issues.append(ValidationIssue(
                "error", f"{marker}_BANNED",
                f"自创结构 {marker}: 不存在于官方 base-en.txt 规范，必须删除"
                "（实体外观写进首次出场的 Shot；段首靠 Picture 1 锚定句；段尾收于 "
                "edge-stability 句）"))
    first_nonempty = next((l for l in text.splitlines() if l.strip()), "")
    if _DURATION_SENTENCE_RE.match(first_nonempty.strip()):
        issues.append(ValidationIssue(
            "error", "DURATION_SENTENCE_BANNED",
            "首行时长句「This is a N-second continuous shot.」是自创结构；"
            "帧变体时长由对齐指令行（S.SS-second mark）承载，T2VA 不写时长句"))


def _check_beat_and_shot_count(text: str, duration: float | None,
                               issues: list[ValidationIssue]) -> None:
    """官方格式纪律：最后节拍距段尾 ≥1s（error）；段内默认单 Shot（warning）。"""
    # 最后时间戳 ≤ 时长-1s（确定性代理：无法识别「关键出场节拍」，以最晚时间戳为准）
    if duration is not None:
        timestamps = timestamps_seconds(text)
        if timestamps:
            last = max(timestamps)
            if last > duration - _END_MARGIN_S:
                issues.append(ValidationIssue(
                    "error", "LAST_TIMESTAMP_TOO_CLOSE_TO_END",
                    f"最后节拍 {last:.3f}s 距段尾 {duration}s 不足 {_END_MARGIN_S:g}s——"
                    "关键出场节拍需要展开空间（spec 决策 Q1：问题①猫提前出现的对策）"))
    # 段内默认单 Shot（Q7：切镜是显式例外，warning 提醒不禁止）
    shot_nums = {int(m.group(1)) for m in _SHOT_RE.finditer(text)}
    if len(shot_nums) > 1:
        issues.append(ValidationIssue(
            "warning", "MULTI_SHOT_SEGMENT",
            f"段内含 {len(shot_nums)} 个 Shot——段内切镜是显式例外（仅景别跳变等确有必要时），"
            "单 Shot 让 I2VA 只锚定一个构图"))


def _check_edge_stability(body: str, issues: list[ValidationIssue]) -> None:
    """每个镜头块必须以 edge-stability 句收尾（常量见 ``EDGE_STABILITY_SENTENCE``）。

    缺失报 **warning**——2026-09-23 裁定：本条规则刚落地、合规真实样本为零，
    不足以立 error 闸门（同 #11 的教训：n 不够就别急着让规则有牙齿）。

    按块尾判，不按「全文出现过」判：措辞是 *end every shot block with*，
    句中出现而块尾是别的话，尾帧照样拿不到那句约束。
    没有 ``[Shot N]`` 标记时直接返回——那是 NO_SHOT（error）的辖区，不重复报。
    """
    marks = list(_SHOT_RE.finditer(body))
    for idx, mark in enumerate(marks):
        block_end = marks[idx + 1].start() if idx + 1 < len(marks) else len(body)
        if not body[mark.start():block_end].strip().endswith(EDGE_STABILITY_SENTENCE):
            issues.append(ValidationIssue(
                "warning", "EDGE_STABILITY_MISSING",
                f"[Shot {mark.group(1)}] 块尾缺 edge-stability 原句——本仓要求每个镜头块"
                "以此句收尾，理由是抽出的尾帧要保持轮廓锐利、留给下一段当首帧参考。"
                f"逐字符应为：{EDGE_STABILITY_SENTENCE}"))


def _check_shots(text: str, duration: float | None, issues: list[ValidationIssue]) -> None:
    """[Shot N] 序号连续、首镜无时间戳、切点单调递增且在时长内。

    额外检出"裸时间戳镜头"：行首为 At MM:SS.mmm 但同行没有 [Shot N] 标记——
    说明模型分了多个镜头却漏写标记，分段执行会无法拆分，属 error 级。
    """
    # 裸时间戳镜头检测：行首 At MM:SS.mmm 且行内无 [Shot N]
    bare_ts_lines = [
        i for i, line in enumerate(text.splitlines(), 1)
        if _BARE_TIMESTAMP_LINE.match(line) and not _SHOT_RE.search(line)
    ]
    if len(bare_ts_lines) >= 1 and duration is not None and duration > 10:
        issues.append(ValidationIssue(
            "error", "BARE_TIMESTAMP_SHOT",
            f"行 {', '.join(map(str, bare_ts_lines))}：检测到独立时间戳镜头但缺 [Shot N] 标记。"
            "长视频需要逐镜头拆分执行，每个镜头必须以 [Shot N] 开头（如 '[Shot 2] At 00:05.000, ...'）。"))

    shots: list[tuple[int, float | None, int]] = []  # (N, time_sec, line_no)
    for i, line in enumerate(text.splitlines(), 1):
        for sm in _SHOT_RE.finditer(line):
            n = int(sm.group(1))
            # 时间只取「本镜标记 → 本行下一个 [Shot M]」之间的片段，避免把下一镜的时间算给本镜
            next_shot = _SHOT_RE.search(line, sm.end())
            seg_end = next_shot.start() if next_shot else len(line)
            tm = _TIME_RE.search(line[sm.end():seg_end])
            time_sec = _time_to_seconds(tm) if tm else None
            # 官方格式：[Shot 1] 句子内部允许 At 00:XX.XXX 节拍（写在句中而非紧跟标记）；
            # 只有紧跟标记的切点式时间戳（官方切镜写法，首镜无切点）才报错
            if n == 1 and tm and line[sm.end():].lstrip().startswith("At"):
                issues.append(ValidationIssue("error", "FIRST_SHOT_TIMESTAMP",
                                              f"行 {i}：[Shot 1] 是首镜，不应带切点时间戳（官方规范）"))
            shots.append((n, time_sec, i))

    if not shots:
        issues.append(ValidationIssue("error", "NO_SHOT", "找不到任何 [Shot N] 标记"))
        return

    seen: set[int] = set()
    expected = 1
    for n, _t, ln in shots:
        if n in seen:
            issues.append(ValidationIssue("error", "SHOT_REPEAT", f"行 {ln}：[Shot {n}] 重复出现"))
        seen.add(n)
        if n > expected:
            issues.append(ValidationIssue("warning", "SHOT_GAP",
                                          f"行 {ln}：[Shot {n}] 跳过了 [Shot {expected}]"))
        expected = max(expected, n + 1)

    prev_time: float | None = None
    for n, time_sec, ln in shots:
        if n == 1:
            continue
        if time_sec is None:
            issues.append(ValidationIssue("error", "SHOT_NO_TIMESTAMP",
                                          f"行 {ln}：[Shot {n}] 缺少切点时间（应写 At MM:SS.mmm）"))
            continue
        if prev_time is not None and time_sec <= prev_time:
            issues.append(ValidationIssue("error", "TIMESTAMP_ORDER",
                                          f"行 {ln}：[Shot {n}] 时间 {time_sec:.3f}s 未严格递增"))
        if duration is not None and time_sec >= duration:
            issues.append(ValidationIssue("error", "TIMESTAMP_OVER_DURATION",
                                          f"行 {ln}：[Shot {n}] 时间 {time_sec:.3f}s 超出视频时长 {duration}s"))
        prev_time = time_sec


def _check_dialogues(text: str, issues: list[ValidationIssue]) -> None:
    opens = len(_DIALOG_OPEN_RE.findall(text))
    closes = len(_DIALOG_CLOSE_RE.findall(text))
    if opens != closes:
        issues.append(ValidationIssue("error", "DIALOG_UNBALANCED",
                                      f"<d> 开/闭不平衡（open={opens}, close={closes}）"))
    for i, line in enumerate(text.splitlines(), 1):
        if "<d>" in line and "</d>" in line and _LANG_TAG_RE.search(line) is None:
            issues.append(ValidationIssue("warning", "DIALOG_NO_LANGTAG",
                                          f"行 {i}：<d> 内缺少 [语言] 标签（应为 <d>[English] …</d>）"))


def _check_speakers(text: str, issues: list[ValidationIssue]) -> None:
    """(Sx) 首次出现顺序应从 1 连续。"""
    seen_order: list[int] = []
    for m in _SPEAKER_RE.finditer(text):
        num = int(m.group(1))
        if num not in seen_order:
            seen_order.append(num)
    for idx, num in enumerate(seen_order, 1):
        if num != idx:
            issues.append(ValidationIssue("warning", "SPEAKER_ORDER",
                                          f"(S{num}) 首次出现时 (S{idx}) 还未出现，编号建议按出场顺序从 1 连续分配"))


def _check_label_continuity(text: str, issues: list[ValidationIssue], prefix: str,
                            expected: list[int] | tuple[int, ...] | None = None) -> None:
    """同类标签编号应从 1 连续；``expected`` 给了就按**声明的范围**判（段内子集）。

    段内重编号（issue #75）只改 Picture，Subject 保持整片原号——于是段内的 Subject
    号天然带洞（例如只用到 <Subject 1> 与 <Subject 11>）。「从 1 连续」是**整片**
    编号的判据，套到段上会把每一段都判红。所以段级调用传入本段保留的 Subject 原号
    集合，判据改成「声明的每个号都要出现」：同样是「定义块不许漏项」，但口径跟着
    产物形态走（同一个函数、显式参数，不另写一份守卫）。
    """
    nums = sorted({int(m.group(1)) for m in re.compile(rf"<{prefix}\s+(\d+)>").finditer(text)})
    if not nums and not expected:
        return
    if expected is not None:
        missing = sorted(set(int(n) for n in expected) - set(nums))
        if missing:
            issues.append(ValidationIssue(
                "error", f"LABEL_GAP_{prefix.upper()}",
                f"本段声明的 <{prefix} {'>, <'.join(map(str, missing))}> 没有出现在提示词里"
                "（段内定义块必须把本段用到的标签全部写上）"))
        return
    if not nums:
        return
    missing = [n for n in range(1, nums[-1] + 1) if n not in nums]
    if missing:
        issues.append(ValidationIssue("error", f"LABEL_GAP_{prefix.upper()}",
                                      f"<{prefix} N> 编号有缺口，缺少 <{prefix} {'>, <'.join(map(str, missing))}>（应从 1 连续）"))


def _check_pictures_used(text: str, ref_meta: list[tuple[int, str, str]] | None,
                         issues: list[ValidationIssue]) -> None:
    """ref 模式：N 张 <Picture N> 覆盖式校验（定义与引用双向对齐，issue #41）。

    覆盖式（同地点词覆盖式校验的口径，ADR 0009）：每张登记图被**定义或引用任一处**
    覆盖即可，不要求每段都出现。双向对齐的两条腿：

    - **引用 → 定义**：全文出现的每个 ``<Picture N>`` 都要能在 ``subject_definitions``
      对回定义（官方 ref-en.txt §2：标签的定义都住在那里）——正文引用没定义即报；
    - **登记 ↔ 全文**：登记的每张图都要在提示词里出现、提示词不许引用登记外的图
      （``PICTURE_UNUSED`` / ``PICTURE_UNDEFINED`` 这对，登记来自 N 张素材清单）。

    「定义过的必须被正文再引用」**有意不查**：官方示例里图片只在 subject_definitions
    被引（作为 subject 的来源），正文走语义名（素材指称体系，CONTEXT.md「参考素材」），
    查它会把官方示例本身判红。
    """
    sections = _find_sections(text, REF_SECTIONS)
    defs_text = sections.get("subject_definitions", ("", 0))[0]
    defined = {int(m.group(1)) for m in _PICTURE_RE.finditer(defs_text)}
    used = {int(m.group(1)) for m in _PICTURE_RE.finditer(text)}
    dangling = used - defined
    if dangling:
        issues.append(ValidationIssue(
            "error", "PICTURE_NO_DEFINITION",
            f"提示词引用了未在 subject_definitions 定义的 <Picture "
            f"{'>, <Picture '.join(map(str, sorted(dangling)))}>"
            "（定义与引用双向对齐：每处引用都要能对回 subject_definitions 里的定义）"))
    if not ref_meta:
        return
    registry = {p for p, _, _ in ref_meta}
    unused = registry - used
    if unused:
        issues.append(ValidationIssue("error", "PICTURE_UNUSED",
                                      f"参考图未在提示词中被引用：<Picture {'>, <Picture '.join(map(str, sorted(unused)))}>"))
    undefined = used - registry
    if undefined:
        issues.append(ValidationIssue("error", "PICTURE_UNDEFINED",
                                      f"提示词引用了未定义的 <Picture {'>, <Picture '.join(map(str, sorted(undefined)))}>"))


# --- 正文语言守卫（issue #75）-----------------------------------------------
# 写段模板与整片模板都要求「全部英文」（``segment_prompts`` 的写段纪律、
# ``prompts/prompt_engineer.md``），但校验器一直没有语言判据：2026-10-22 的真实运行
# 里 subject_definitions / retention_analysis 整段中文照样过闸。规则写在模板里、
# 闸门不在校验器里，就是本仓「规则在、接线不在」的又一次。
#
# 判据是**占比 + 绝对字数**双阈值，两个都要过才报：
# - 绝对字数挡「专名误杀」：英文句里夹「红裙女孩」（4 字）、一段定义里重复出现几十个
#   中文专名，都是合法写法，不该判红；
# - 占比挡「半中半英」：整段中文散文的 CJK 占比接近 1，远超阈值。
# 只判占比会误杀专名多的英文块，只判绝对字数会让「四成中文」的段落溜过去。
_CJK_RE = re.compile(r"[㐀-䶿一-鿿]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# ``<d>[语言] … </d>`` 是**对白**：按设定语言写，不是散文（官方要求保留原语言）。
_DIALOG_SPAN_RE = re.compile(r"<d>.*?</d>", re.DOTALL)
# 引号内可见文字（招牌/字幕/屏幕）同理保留原文；只收成对引号，避免把英文撇号当边界。
_QUOTED_SPAN_RE = re.compile(
    r"“[^”\n]*”|\"[^\"\n]*\"|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』")
# 判哪些段落：定义/摘要/保留分析/两条音轨。**detailed_description 不判**——它承载
# ``<d>`` 对白，且「画面正文是否英文」另有写段纪律与既有校验，不在这里重复。
_LANGUAGE_SECTIONS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "overall_soundscape",
    "non_diegetic_music",
)
_CJK_MIN_CHARS = 30
_CJK_RATIO_THRESHOLD = 0.30


def _cjk_ratio(text: str) -> tuple[int, float]:
    """(中文字符数, 中文占「中文＋拉丁字母」的比例)；先剥对白与引号内可见文字。"""
    stripped = _QUOTED_SPAN_RE.sub(" ", _DIALOG_SPAN_RE.sub(" ", str(text or "")))
    cjk = len(_CJK_RE.findall(stripped))
    latin = len(_LATIN_RE.findall(stripped))
    total = cjk + latin
    return cjk, (cjk / total if total else 0.0)


def _check_body_language(text: str, issues: list[ValidationIssue]) -> None:
    """``<d>`` 对白与引号内外文之外，正文段落是中文散文就报 error（issue #75 AC6）。

    判据住在校验器而不是写段提示词里，是为了让重写循环能**看见并修**它：段级
    ``validate_ref_segment`` 直接复用 ``validate_ref``，于是 ``MAX_SEGMENT_ATTEMPTS``
    那几轮重写天然带着这条闸（同一份判据，不另写一套）。
    """
    sections = _find_sections(text, REF_SECTIONS)
    for name in _LANGUAGE_SECTIONS:
        body = sections.get(name, ("", 0))[0]
        if not body.strip():
            continue
        cjk, ratio = _cjk_ratio(body)
        if cjk >= _CJK_MIN_CHARS and ratio >= _CJK_RATIO_THRESHOLD:
            issues.append(ValidationIssue(
                "error", "BODY_NOT_ENGLISH",
                f"{name} 是中文散文（{cjk} 个中文字符，占 {ratio:.0%}）——ref 提示词正文"
                "必须全英文（官方 ref-en.txt 的六段式；`<d>` 对白与引号内可见文字保留"
                "原语言，英文句中的中文专名不算违规）。请把这一段改写成英文再交付"))


def validate_base(text: str, duration: float | None = None, variant: str = "T2VA",
                  ref_meta: list[tuple[int, str, str]] | None = None) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    sections = _find_sections(text, BASE_SECTIONS)
    body, _ = sections.get("integrated_multimodal_description", ("", 0))
    _check_banned_structures(text, issues)
    # 镜头/对白/说话人只在描述正文里检查（其他段落里的 [Shot N] 是引用，不是镜头标记）
    _check_shots(body, duration, issues)
    _check_dialogues(body, issues)
    _check_speakers(body, issues)
    _check_beat_and_shot_count(body, duration, issues)
    _check_edge_stability(body, issues)
    present_headers = list(sections.keys())
    if len(present_headers) != len(BASE_SECTIONS):
        missing = [h for h in BASE_SECTIONS if h not in sections]
        issues.append(ValidationIssue("error", "BASE_SECTION_MISSING", f"缺少段落：{', '.join(missing)}"))
    else:
        order = [h for h, _ in sorted(sections.items(), key=lambda kv: kv[1][1])]
        if order != BASE_SECTIONS:
            issues.append(ValidationIssue("error", "BASE_SECTION_ORDER",
                                          f"段落顺序错误：应为 {' → '.join(BASE_SECTIONS)}，实际 {' → '.join(order)}"))

    first_nonempty = next((l for l in text.splitlines() if l.strip()), "")
    if variant in ("I2VA", "FL2VA", "L2VA"):
        if not has_align_instruction(first_nonempty):
            issues.append(ValidationIssue("error", "MISSING_ALIGN_INSTRUCTION",
                                          f"{variant} 模式首行必须有图片对齐指令（见 base-en.txt 2.1）"))
        _check_align_instruction(text, first_nonempty, body, variant, duration, issues)

    soundscape, _ = sections.get("overall_soundscape", ("", 0))
    music, _ = sections.get("non_diegetic_music", ("", 0))
    if soundscape and soundscape != "N/A":
        n = len([s for s in _SENTENCE_RE.split(soundscape) if s.strip()])
        if n > 4:
            issues.append(ValidationIssue("warning", "SOUNDSCAPE_TOO_LONG",
                                          f"overall_soundscape 建议 1–4 句，当前约 {n} 句"))
    if music and music != "N/A":
        n = len([s for s in _SENTENCE_RE.split(music) if s.strip()])
        if n > 3:
            issues.append(ValidationIssue("warning", "MUSIC_TOO_LONG",
                                          f"non_diegetic_music 建议 1–3 句，当前约 {n} 句"))
    return issues


def validate_ref(text: str, duration: float | None = None,
                 ref_meta: list[tuple[int, str, str]] | None = None,
                 subject_scope: list[int] | tuple[int, ...] | None = None,
                 ) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    sections = _find_sections(text, REF_SECTIONS)
    body, _ = sections.get("detailed_description", ("", 0))
    _check_shots(body, duration, issues)
    _check_dialogues(body, issues)
    _check_speakers(body, issues)
    _check_label_continuity(text, issues, "Subject", expected=subject_scope)
    _check_label_continuity(text, issues, "Picture")
    _check_label_continuity(text, issues, "Audio")
    _check_label_continuity(text, issues, "Video")
    _check_pictures_used(text, ref_meta, issues)
    _check_body_language(text, issues)
    present_headers = list(sections.keys())
    if len(present_headers) != len(REF_SECTIONS):
        missing = [h for h in REF_SECTIONS if h not in sections]
        issues.append(ValidationIssue("error", "REF_SECTION_MISSING", f"缺少段落：{', '.join(missing)}"))
    else:
        order = [h for h, _ in sorted(sections.items(), key=lambda kv: kv[1][1])]
        if order != REF_SECTIONS:
            issues.append(ValidationIssue("error", "REF_SECTION_ORDER",
                                          f"段落顺序错误：应为 {' → '.join(REF_SECTIONS)}，实际 {' → '.join(order)}"))

    summary, _ = sections.get("summary", ("", 0))
    if summary and not re.match(r"^\s*\[[a-z\s+]*\]", summary):
        issues.append(ValidationIssue("error", "SUMMARY_NO_TASKTYPE",
                                      "summary 必须以 [任务类型] 前缀开头（如 [reference generation]）"))

    retention, _ = sections.get("retention_analysis", ("", 0))
    if retention and not any(mk in retention for mk in RETENTION_MARKERS):
        issues.append(ValidationIssue("warning", "RETENTION_NO_MARKER",
                                      "retention_analysis 中没找到关系标记（fully_preserved 等，见 ref-en.txt 4.1）"))

    detailed, _ = sections.get("detailed_description", ("", 0))
    if detailed:
        n_words = len(_WORD_RE.findall(detailed))
        if n_words < 350:
            issues.append(ValidationIssue("warning", "DETAILED_TOO_SHORT",
                                          f"detailed_description 约 {n_words} 词，生成任务建议 350–500 词"))
        elif n_words > 500:
            issues.append(ValidationIssue("warning", "DETAILED_TOO_LONG",
                                          f"detailed_description 约 {n_words} 词，生成任务建议 350–500 词"))
    return issues


@dataclass
class _RouteQuery:
    """校验入口只拿得到 mode/variant 字符串，这里补出能力表查询需要的最小 brief 形状。

    #460：不直接 import Brief，避免低层校验器被 brief_parser 的解析/文件依赖拖住；
    能力表只读 ``mode``/``variant``/``director_mode`` 三个属性。
    """
    mode: str
    variant: str = "T2VA"
    director_mode: str = ""


def validate_prompt(text: str, mode: str, duration: float | None = None, variant: str = "T2VA",
                    ref_meta: list[tuple[int, str, str]] | None = None) -> list[ValidationIssue]:
    """整片提示词校验：按路线能力表的 ``segment_prompt_family`` 分派。

    ref 走六段式、base 走三节式；``director`` 是**第三条路线**、不是 base 的同义词
    （issue #103）：它的产物是逐段方言（``director.prompts.validate_director_segment``），
    阶段 1 的整片提示词只是占位，不参与交付。这里给显式分支 + 一条 warning，把读者
    指回正确的口；不抛错，因为阶段 1 管线对每条路线都会走一遍这条校验（抛错会把导演台
    会话的整条阶段 1 炸掉）。

    #460：分支判据改从 ``route_capabilities`` 的 ``segment_prompt_family`` 取值，
    不再在本地写裸 ``mode == "director"/"ref"`` 比较——能力表是路线事实唯一真源，
    未知/非法组合的保守默认也由表统一给出，校验器不另立第二套分流口径。
    """
    family = route_capabilities(_RouteQuery(mode=mode, variant=variant)).segment_prompt_family
    if family == "director":
        return [ValidationIssue(
            "warning", "DIRECTOR_WHOLE_PROMPT_UNUSED",
            "导演台路线的交付物是逐段提示词（director/prompts.py），整片提示词只作阶段 1 占位，"
            "不按 base/ref 的段落结构校验")]
    if family == "ref":
        return validate_ref(text, duration, ref_meta)
    return validate_base(text, duration, variant, ref_meta)


def split_ref_sections(text: str) -> dict[str, str]:
    """ref 六段式 → ``{段名: 内容}``（只含出现的段）。

    分段组装（issue #46）用它取整片提示词里的**定义性段落原文**逐段重复——
    切段解析与校验器同用 ``_find_sections``，「哪段从哪到哪」不许有第二份口径。
    """
    return {h: body for h, (body, _ln) in _find_sections(text, REF_SECTIONS).items()}


class IssueLike(Protocol):
    """渲染只需要这三个字段：``preflight.Issue`` 与 ``ValidationIssue`` 同形，
    让渲染口接受形状而不是逼调用方换类型（换类型就得派生出第四份问题类）。"""

    severity: str
    code: str
    message: str


def format_issues(issues: Sequence[IssueLike]) -> str:
    if not issues:
        return "通过：未发现格式问题。"
    lines = [f"[{i.severity.upper()}] {i.code}: {i.message}" for i in issues]
    errors = sum(1 for i in issues if i.severity == "error")
    return f"{len(lines)} 个问题（{errors} 个错误）：\n" + "\n".join(lines)
