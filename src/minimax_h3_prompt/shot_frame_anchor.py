"""逐镜词帧锚行的确定性归一与检查（base I2VA / T2VA）。

为什么要有这一份独立模块：真实会话里模型会自己猜锚行，混出三种互斥形态——
正确一行、错镜号 ``from [Shot 9]``、以及 T2VA 文末补一段官方原文自述；
行内嵌在 ``integrated_multimodal_description:`` 同一物理行上的也有（实测 shot-04）。
写词首写与返工两条出口若各自清一遍，规则迟早分叉；QC 的判据也必须认同一份，
否则出现「归一器清掉一半、门却放行」或「门报错、重出仍同错」的来回。

对齐行原文的唯一来源是 ``tools.h3_validator.ALIGN_TEMPLATES``（本模块只引用，
不手抄官方句）；I2VA 的对齐行恒指本镜开场（``from [Shot 1]``）——逐镜词是单镜
独立产物，每个镜头的词都从 0.00s 起。
"""
from __future__ import annotations

import re

from .tools.h3_validator import ALIGN_TEMPLATES, has_align_instruction

__all__ = [
    "I2VA_SHOT_ANCHOR",
    "apply_shot_frame_anchor",
    "shot_first_frame_prompt",
    "shot_frame_anchor_issues",
]

I2VA_SHOT_ANCHOR = ALIGN_TEMPLATES["I2VA"]

# 两类官方对齐句的完整句形（含错镜号等合法语法变体）：用于从行内嵌的锚句中
# 剥掉锚句、保留同一行其余正文。句末标点后可能还有空格分隔正文（shot-04 实测）。
_ALIGN_SENTENCE_RE = re.compile(
    r"(?:"
    r"For the target video,\s*at\s+\d+(?:\.\d+)?\s+seconds into the target video,\s*"
    r"<Picture\s+1>\s*\(from\s+\[Shot\s+\d+\]\)\s+is fully referenced\.\s*"
    r"|"
    r"How the reference pictures align with the target video[^\n]*?target video\.\s*"
    r")"
)
_I2VA_SHOT_NUM_RE = re.compile(
    r"^For the target video, at \d+(?:\.\d+)? seconds into the target video, "
    r"<Picture 1> \(from \[Shot (\d+)\]\) is fully referenced\.$"
)

# 模型自述行（真实会话形态）：不是在写画面，而是在解释自己怎么写/为什么这么写。
# 只认中文元说明，不误伤英文画面正文（"motion" / "anchor" 等正常词不进判据）。
_META_MARKERS = (
    "本镜为 T2VA",
    "本镜为T2VA",
    "T2VA：未给参考帧",
    "帧对齐行",
    "帧对齐指令",
    "官方逐字符原文",
    "官方逐字符",
    "keep pure-english",
    "pure-english",
    "block?",
)
_META_PREFIXES = ("帧变体：", "帧变体:", "变体：", "变体:", "**帧变体", "**变体")


def _is_meta_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    dirty = stripped.replace("**", "").strip()
    if dirty.startswith(_META_PREFIXES):
        return True
    lowered = dirty.lower()
    if any(marker.lower() in lowered for marker in _META_MARKERS):
        return True
    # 括号整行自述：形如「（本镜为 I2VA：…）」或「(本镜为 T2VA: …)」。
    if (dirty.startswith("（") or dirty.startswith("(")) and "本镜为" in dirty:
        return True
    return False


def _strip_align_sentences(line: str) -> str:
    """剥掉一行里的官方对齐句（含行内嵌），保留同一行其余正文。"""
    cleaned = line
    while True:
        match = _ALIGN_SENTENCE_RE.search(cleaned)
        if match is None:
            break
        before = cleaned[:match.start()]
        after = cleaned[match.end():]
        # 行内锚句通常夹在字段头与正文之间：两侧各补一个空格避免粘连单词。
        if before and after and not before.endswith((" ", "\t")):
            before += " "
        cleaned = before + after
    # 非标准句形但命中了官方句首（例如错模板）：整行若只剩锚句就删掉；
    # 若行内还有字段头/正文，截到句首之前并保留前缀之后的残余不可靠，宁可整行删。
    if has_align_instruction(cleaned) and not cleaned.strip().startswith(
            ("integrated_multimodal_description:", "overall_soundscape:", "non_diegetic_music:")):
        return ""
    if has_align_instruction(cleaned):
        # 字段头与锚句同行的非标准形态：从句首标记之后到句尾全部剥掉。
        marker_pos = min(
            (pos for marker in ("For the target video",
                                "How the reference pictures align with the target video")
             if (pos := cleaned.find(marker)) != -1),
            default=-1)
        if marker_pos != -1:
            return cleaned[:marker_pos].rstrip()
    return cleaned


def _clean_body(text: str) -> str:
    """剥掉模型自写的锚行/自述与官方原文尾块，返回纯正文。"""
    lines = str(text or "").splitlines()
    out: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if "官方逐字符原文" in stripped and (
                stripped.startswith("#") or stripped.startswith("【")):
            # 文末整段「官方逐字符原文」自述块：从标题行起整段丢掉，不是正文。
            break
        if _is_meta_line(raw_line):
            continue
        line = _strip_align_sentences(raw_line)
        if has_align_instruction(line):
            # 认不出句形的锚行：整行就是锚定噪声，清掉而不是留给正文。
            continue
        if not line.strip():
            # 折叠连续空行，避免清掉自述行后留下多个空段。
            if out and out[-1].strip():
                out.append("")
            continue
        out.append(line.rstrip())
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out).strip()


def shot_first_frame_prompt(state: object, shot_number: int) -> str:
    """取第 ``shot_number`` 镜的首帧提示词正文（逐镜写词请求的输入）。

    优先读新 state 键 ``shot_first_frame_bundles``；旧会话没有这一键时回退到
    根 ``fl2va_prompt_bundle`` 的唯一首帧行（只读兼容）。新键存在但缺本镜时
    大声报错而不是回退根包：逐镜首帧词缺失意味着该镜的开场图词没人写过，
    拿整片开场词顶替会让第二镜以后全部画成第一镜。
    """
    from .generation import FL2VAPromptBundle

    rows = state.get("shot_first_frame_bundles") if isinstance(state, dict) else None
    if rows:
        for entry in rows:
            if not isinstance(entry, dict):
                continue
            if int(entry.get("number") or 0) != int(shot_number):
                continue
            bundle = FL2VAPromptBundle.from_dict(entry.get("bundle") or {})
            if not bundle.first:
                break
            return bundle.first[0].positive_prompt
        raise ValueError(
            f"第 {shot_number} 镜缺首帧提示词（shot_first_frame_bundles 无此镜或首帧行为空）"
            "——先补齐这一镜的首帧词，不要拿别镜的首帧顶替。")
    raw_root = state.get("fl2va_prompt_bundle") if isinstance(state, dict) else None
    if isinstance(raw_root, dict):
        bundle = FL2VAPromptBundle.from_dict(raw_root)
        if bundle.first:
            return bundle.first[0].positive_prompt
    raise ValueError(
        f"I2VA 逐镜写词前没有可用的第 {shot_number} 镜首帧提示词："
        "state 缺 shot_first_frame_bundles，也没有旧根包 fl2va_prompt_bundle。"
        "本镜没有开场图锚定时不要硬写。")


def apply_shot_frame_anchor(text: str, variant: str) -> str:
    """确定性归一逐镜词的帧锚行：I2VA 剥掉模型自写后由程序注入官方首行。

    - I2VA：首行恒为官方 I2VA 对齐行（``from [Shot 1]``），其后一个空行，再接正文；
      模型写错镜号/重复行/行内嵌锚行/自述元行一律先剥再注入（幂等）。
    - T2VA：剥掉任何对齐行与自述元行，不再注入锚行。
    - 其他（FL2VA/L2VA/空）：原样返回——本轮只改 base I2VA/T2VA 的逐镜词口径。
    """
    normalized = str(variant or "").upper()
    if normalized == "I2VA":
        body = _clean_body(text)
        return f"{I2VA_SHOT_ANCHOR}\n\n{body}" if body else I2VA_SHOT_ANCHOR
    if normalized == "T2VA":
        return _clean_body(text)
    return text


def _meta_issues(text: str) -> list[str]:
    found = [line.strip() for line in str(text or "").splitlines()
             if _is_meta_line(line)]
    if not found:
        return []
    sample = found[0][:60]
    return [f"出现作者自述/元说明行（{sample}）——逐镜词只写画面正文，不解释写法。"]


def shot_frame_anchor_issues(text: str, variant: str) -> list[str]:
    """检查逐镜词的帧锚行形态；返回问题文案列表（空＝通过）。

    I2VA 要求**恰好一行**官方对齐行、位于首个非空行、逐字符等于模板（镜号必须
    ``Shot 1``）、后跟一个空物理行；缺行/重复/错模板/错镜号/缺空行均阻断。
    T2VA 禁止任何帧对齐行。两者都禁止模型自述元行。
    """
    normalized = str(variant or "").upper()
    content = str(text or "")
    lines = content.splitlines()
    nonempty = [(idx, line) for idx, line in enumerate(lines) if line.strip()]
    issues: list[str] = []

    if normalized == "I2VA":
        if not nonempty:
            return ["逐镜词正文为空，缺 I2VA 帧对齐行。"]
        first_idx, first_raw = nonempty[0]
        first = first_raw.strip()
        align_indices = [idx for idx, line in nonempty if has_align_instruction(line)]
        if not has_align_instruction(first):
            if align_indices:
                issues.append(
                    f"I2VA 帧对齐行不在首个非空行（实际在第 {align_indices[0] + 1} 个物理行）"
                    "——必须作为第一行紧跟一个空行。")
            issues.append(
                f"缺 I2VA 帧对齐行：首个非空行必须是官方行「{I2VA_SHOT_ANCHOR}」。")
        elif first != I2VA_SHOT_ANCHOR:
            match = _I2VA_SHOT_NUM_RE.match(first)
            if match and int(match.group(1)) != 1:
                issues.append(
                    f"I2VA 帧对齐行镜号错误：应为 (from [Shot 1])，实际 (from [Shot {match.group(1)}])。")
            else:
                issues.append(
                    "I2VA 首行帧对齐行与官方模板不一致：必须逐字符等于 "
                    f"「{I2VA_SHOT_ANCHOR}」。")
        # 重复/多行：除了正确首行之外，任何非空行再出现对齐指令都算多锚行。
        extras = [idx for idx, line in nonempty
                  if has_align_instruction(line) and idx != first_idx]
        if extras:
            issues.append(
                f"I2VA 帧对齐行出现了 {len(extras) + 1} 行（重复/多余位于第 "
                f"{extras[0] + 1} 个物理行）——只允许恰好一行官方锚行。")
        if not issues and (first_idx + 1 >= len(lines)
                           or lines[first_idx + 1].strip()):
            issues.append(
                "I2VA 帧对齐行后缺空行——官方模板要求锚行后空一个物理行再接正文。")
    elif normalized == "T2VA":
        align_lines = [line.strip() for line in lines if has_align_instruction(line)]
        if align_lines:
            issues.append(
                "T2VA 不得出现帧对齐行——没有参考帧却写了对齐指令"
                f"（{align_lines[0][:60]}）。")

    if normalized in {"I2VA", "T2VA"}:
        issues.extend(_meta_issues(content))
    return issues
