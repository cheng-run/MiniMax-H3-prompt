"""全仓共享的文本判据（2026-11-02 体检 §3.3，P0-4）。

为什么要集中：同一语义在四个模块各写一份时，改一处漏一处不会报错；本仓已经出现过
**同名不同义**——``segment_prompts._BARE_TIMESTAMP_LINE`` 不允前导空白且捕获三组，
``h3_validator._BARE_TIMESTAMP_LINE`` 允许前导空白且不捕获。两个都叫「裸时间戳行」，
语义却不同，下一次「顺手统一」就会静默改掉其中一条路径。

时间戳在这里分成四种语义，**刻意不合并**：

1. ``AT_TIMESTAMP``：行内时间戳，用来算秒（不接受逗号）；
2. ``LEADING_TIMESTAMP``：行首时间戳，用来剥前缀（允许逗号与尾随空白，大小写不敏感）；
3. ``TIMESTAMP_ONLY_LINE``：判断「这一行只有时间戳」（允许前导空白，不捕获）；
4. ``INLINE_TIMESTAMP_STRIP``：把句中 ``At 00:01.000,`` 剥掉（可选逗号与尾随空白）。

纯正则、无 I/O；任何模块都可以 import 它而不拉起重依赖。
"""
from __future__ import annotations

import re

# SHA-256 十六进制摘要：资产账、项目模型、任务包、生成侧共用一条判据。
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")

# 提示词里的标签：镜头号、参考图号、主体号。三处解析（写词、校验、打包）必须同一口径，
# 否则「校验器认、打包器不认」会让同一段文本在两个环节得到不同编号。
SHOT_TAG = re.compile(r"\[Shot\s+(\d+)\]")
# 真正的镜头块起点：行首（允许列表/粗体/标题这些 markdown 前缀），排除
# 正文里提到的 `[Shot 1]` 与 `(from [Shot 1])` 式交叉引用。2026-12-17
# director-r2v 实跑：镜头表正文写了一句「`[Shot 1]` 不写时间戳」，按子串
# 计数把第 1 镜算成出现两次而 QC PRE 误拦。
# 行首前缀允许：markdown 列表/粗体/标题符号，或行内小节标签（如
# `integrated_multimodal_description: [Shot 1]` 的字段名）。反引号、中文正文、
# 括号等都不在允许集里——那些是正文提及，不是新镜头块。
_SHOT_LINE_PREFIX_RE = re.compile(
    r"^[ \t*>#_*-]*(?:[A-Za-z_][A-Za-z0-9_]*:\s*)?$")


def shot_block_matches(text: str):
    """按生产/判据同一口径返回真正的 [Shot N] 块起点 match 序列。"""
    for match in SHOT_TAG.finditer(str(text or "")):
        line_start = str(text).rfind("\n", 0, match.start()) + 1
        prefix = str(text)[line_start:match.start()]
        if not _SHOT_LINE_PREFIX_RE.match(prefix):
            continue
        if str(text)[match.end():match.end() + 1] == ")":
            continue  # (from [Shot N]) 交叉引用
        yield match


def shot_block_line_spans(text: str) -> list[tuple[int, int, int]]:
    """按镜返回原始行跨度的 ``[(镜号, 块行首, 块尾)]``（#450）。

    与 ``shot_block_matches`` 同一份块首判据，区别只在返回**原始文本坐标**：
    块行首含 markdown 行前缀（如 ``- **``），块尾对齐到下一镜行首/表尾。
    镜头表按镜修订要「只替换被点名镜、其余镜逐字节不动」，切块必须保留
    原始缩进与时间戳；``segment_prompts.shot_blocks`` 会剥时间戳、不够用，
    另起一份行首正则又会与判据层口径分家，所以扩展在这里一处。
    """
    raw = str(text or "")
    matches = list(shot_block_matches(raw))
    spans: list[tuple[int, int, int]] = []
    for index, match in enumerate(matches):
        start = raw.rfind("\n", 0, match.start()) + 1
        if index + 1 < len(matches):
            next_start = raw.rfind("\n", 0, matches[index + 1].start()) + 1
            end = next_start if next_start > start else matches[index + 1].start()
        else:
            end = len(raw)
        spans.append((int(match.group(1)), start, end))
    return spans


PICTURE_TAG = re.compile(r"<Picture\s+(\d+)>")
SUBJECT_TAG = re.compile(r"<Subject\s+(\d+)>")

# 行内时间戳：``At 00:03.750`` → (00, 03, 750)。不接受逗号——带逗号的是行首/剥离形态。
AT_TIMESTAMP = re.compile(r"At\s+(\d{2}):(\d{2})\.(\d{3})")

# 行首时间戳（剥前缀）：允许逗号与尾随空白；大小写不敏感沿用原实现。
LEADING_TIMESTAMP = re.compile(
    r"^At\s+(\d{2}):(\d{2})\.(\d{3}),?\s*", re.IGNORECASE)

# 「整行只有时间戳」：允许前导空白，不捕获（校验器用它判「缺时间」）。
TIMESTAMP_ONLY_LINE = re.compile(r"^\s*At\s+\d{2}:\d{2}\.\d{3}")

# 句中时间戳剥离：可选逗号与尾随空白（清洗正文用）。
INLINE_TIMESTAMP_STRIP = re.compile(r"At\s+\d{2}:\d{2}\.\d{3},?\s*")
