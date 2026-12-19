"""全片锁定卡的登记与逐字注入（#404，父 spec #400）。

为什么要有这张卡：实测三部片子在剧本→成稿的损耗里，有一整类是**全局约束无处登记、
逐段重写后漂走**——裙长及膝变短裙、小黄花从包口挪到包带、剧本「结尾不回头不给正脸」
成稿却回头看了镜头；无配乐被「同一支 cue 延续」的默认配乐纪律吞掉；介质缺陷（手抖/
搜焦/曝光漂移/误变焦/噪点）散在分镜里没有人按段分配（见 ``docs/research/
2026-12-12-剧本差距对比.md`` §2.2 损耗四条）。

四字段合并成一张整片级产物（spec #400 Q3）：

- ``music_intent``：**只认显式**（Q4）。用户明说「不要配乐／只要现场声」才登记，
  风格信号（现场实录感等）只提示不生效——猜错就会把整片锁死成静音；
- ``exclusions``：用户明说的否定项（禁字幕／禁水印／绝非广告感等），翻成英文否定句；
- ``appearance``：逐件造型锁定（人物服装发型配饰、关键道具位置状态），由美术统筹在
  ``art_design`` 末尾的 ```` ```film-lock ```` 机器可读块里登记（英文，逐字注入）；
- ``defects``：介质缺陷词表，**按段轮转分配**（同一缺陷不在每段全量叠加）。

注入形态（Q20／Q21）：写段器**只读不写**——请求里带一份只读锁定卡（``render_readonly_block``），
组装器在段词产出后把锁句**逐字**注入官方字段（``apply_film_lock``）：
``integrated_multimodal_description``／``detailed_description`` 的正文首句放造型锁定与
视觉排除句，``overall_soundscape`` 末尾放音频排除句，``non_diegetic_music`` 在登记了
无配乐时整体置为 ``N/A``。自创尾段（``NEGATIVE:``）仅作兜底，且必须由该路线的校验器
放行后才启用（未放行不注入）——``GLOBAL_LOCK:`` 这类集中结构官方格式明令禁止。

为什么注入要逐字节断言：漂移三处全是写段器改写锁定句时漂的，复读抗漂移的前提是原样
复读；这层只有一份判据（本模块），三条路线的组装口都从这里取。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

# 节头行的识别口径（#449）只住校验器一份：字段节头允许 markdown 装饰（反引号/
# 粗体/标题），``_find_sections`` 与这里的 ``_section_span`` 必须认出同一批行，
# 否则「QC 认不出、注入也落空」或反过来只修一边，装饰节头仍会误报 identity_break。
from .tools.h3_validator import (
    field_header_re,
    section_header_re,
    section_headers_re,
)

__all__ = [
    "LOCK_FENCE", "NO_MUSIC", "N_A",
    "FilmLockCard", "build_film_lock_card", "split_lock_block",
    "register_music_intent", "register_exclusions",
    "render_readonly_block", "render_card_text", "apply_film_lock",
]

# 无配乐的法定值：写进 ``FilmLockCard.music_intent``，不是直接写进提示词（见模块头）。
NO_MUSIC = "no_music"
N_A = "N/A"

# 美术统筹在 ``art_design`` 末尾附的机器可读块围栏。产出（提示词）与解析共用这一个
# 常量：两边各写一份字面量时，改一处只有一边跟着动，块会被当正文吞掉且不报错
# （与 ``script_objections.OBJECTIONS_FENCE`` 同一条纪律）。
LOCK_FENCE = "film-lock"

_BLOCK_RE = re.compile(
    r"```" + re.escape(LOCK_FENCE) + r"[^\n]*\n(.*?)```", re.DOTALL)

# 官方字段名：分段拼接只认这些行首标题。**从 BASE/REF 官方结构抄的常量**——它们不是
# 本模块的私有约定，改这里等于改官方格式，别为了省事重排。
_SECTION_HEADERS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
)
# 下一节头的界标与单个节头定位共用校验器那份装饰容忍正则（#449）。
_HEADER_RE = section_headers_re(_SECTION_HEADERS)

# 无配乐只认**显式**表达（Q4）：「不要/不用/无需/不加/没有/无 + 音乐/配乐」「只要/仅
# 现场声/环境声/同期声」以及英文同义句。**刻意不匹配**「现场实录感」「DV 质感」这类
# 风格信号——它们只触发起步澄清多问一句，不直接登记（Q4 否决「由风格推断登记」）。
_NO_MUSIC_RE = re.compile(
    r"(?:不要|不用|无需|不加|没有|无)\s*(?:背景)?(?:配乐|音乐)"
    r"|(?:只要|仅要|只需要|仅)\s*(?:现场声|环境声|同期声|自然声)"
    r"|no\s+(?:background\s+)?music"
    r"|without\s+(?:background\s+)?music"
    r"|music[- ]free",
    re.IGNORECASE,
)

# 否定项词表：中文/英文触发词 → 官方字段里可用的英文否定句。只收**确定形态**，
# 且只在用户原始剧情与起步澄清里找（不去推断剧本，避免把剧情里的「字幕」当成要求）。
# 否定语境容忍「不要有/不要出现」这类量词隔断——2026-12-12 验收脚本实测探针：
# 「绝非广告感」「不要有字幕」「画面里不要出现字幕」三种最常见说法全部漏登记。
_EXCLUSION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"禁字幕|不要(?:有|出现)?字幕|无字幕|不加字幕|no\s+subtitles?|without\s+subtitles?",
     "No subtitles"),
    (r"禁水印|不要(?:有|出现)?水印|无水印|不加水印|no\s+watermarks?|without\s+watermarks?",
     "No watermark"),
    # 「广告」只在**否定语境**里算排除项：裸「广告感」也会命中「要有广告感」这种
    # 正面要求，把用户的诉求反过来锁死（Q4「只认显式」的同一条精神）。
    (r"(?:绝(?:不是?|非|不要)|不像|不要|别|禁止|避免|不想|拒绝|no|not)\s*[^，。,\n]{0,8}"
     r"(?:广告|ad(?:vertisement)?)",
     "Not a glossy advertisement"),
    (r"禁旁白|不要(?:有)?旁白|无旁白|no\s+narration|without\s+narration|no\s+voice-?over",
     "No narration"),
    (r"禁美颜|不要(?:有)?美颜|美颜滤镜|no\s+beauty\s+filters?",
     "No beauty filter"),
    (r"禁花字|不要(?:有)?花字|不出现画面文字|不要出现画面文字|no\s+on-screen\s+text",
     "No on-screen text"),
    (r"禁对白|不要(?:有)?对白|无对白|no\s+dialogue|without\s+dialogue",
     "No dialogue"),
)

# 音频字段否定句的分类：其余（字幕/水印/广告感/美颜/画面文字）都落视觉正文。
_AUDIO_HINTS = ("narration", "voice", "dialogue", "sound", "music")

# 自创尾段的前缀。``NEGATIVE:`` 不在官方字段里，只在「校验器放行」的兜底路径出现；
# ``GLOBAL_LOCK:`` 这类官方明令禁止的集中结构**永不**生成。
_TAIL_PREFIX = "NEGATIVE:"


@dataclass(frozen=True)
class FilmLockCard:
    """整片锁定卡（四字段）。空卡＝什么都没登记，注入必须逐字节不改原文。"""

    music_intent: str = ""
    exclusions: tuple[str, ...] = ()
    appearance: tuple[str, ...] = ()
    defects: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.music_intent or self.exclusions or self.appearance or self.defects)

    def to_dict(self) -> dict:
        return {
            "music_intent": self.music_intent,
            "exclusions": list(self.exclusions),
            "appearance": list(self.appearance),
            "defects": list(self.defects),
        }

    @classmethod
    def from_dict(cls, raw: object) -> "FilmLockCard":
        """从 state 里的 dict（或旧会话的 JSON 字符串）读回；坏形状一律当空卡。

        坏形状不报错：卡片是**增强通道**，把它变成硬依赖等于让一次旧会话读不出卡就
        整条阶段 2 失败。空卡只是不注入，原文逐字保留。
        """
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                return cls()
        if not isinstance(raw, dict):
            return cls()
        return cls(
            music_intent=str(raw.get("music_intent") or "").strip(),
            exclusions=_string_tuple(raw.get("exclusions")),
            appearance=_string_tuple(raw.get("appearance")),
            defects=_string_tuple(raw.get("defects")),
        )

    @classmethod
    def from_state(cls, state: object) -> "FilmLockCard":
        if not isinstance(state, dict):
            return cls()
        return cls.from_dict(state.get("film_lock"))

    def defect_for(self, segment_index: int) -> str:
        """本段的介质缺陷（0-based 段号轮转）。

        为什么轮转而不是每段全量：范文的缺陷清单是**全片级**的，但每段都写一遍手抖/
        搜焦/曝光漂移，就成了每段重复的特效而不是设备的真实手感（票面 AC5）。轮转还
        保证连续段拿到不同缺陷——同一缺陷不连续叠加。
        """
        if not self.defects:
            return ""
        return self.defects[int(segment_index) % len(self.defects)]


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def split_lock_block(text: str) -> tuple[str, dict]:
    """把美术统筹产出末尾的 ```` ```film-lock ```` 块切出来：``(正文, 块 dict)``。

    块缺失或坏 JSON 时返回 ``(原文, {})`` 并**不报错**——它是登记通道，不是硬依赖。
    能解析时把块从正文里摘掉：JSON 漏进 ``art_design`` 会被下游当设计正文读。
    """
    body = str(text or "")
    match = _BLOCK_RE.search(body)
    if match is None:
        return body.strip(), {}
    cleaned = (body[:match.start()] + body[match.end():]).strip()
    try:
        payload = json.loads(match.group(1))
    except (TypeError, ValueError):
        return cleaned, {}
    return cleaned, payload if isinstance(payload, dict) else {}


def register_music_intent(text: str) -> str:
    """显式「无配乐」→ ``NO_MUSIC``；否则空串（不登记，绝不猜）。"""
    return NO_MUSIC if _NO_MUSIC_RE.search(str(text or "")) else ""


def register_exclusions(text: str) -> tuple[str, ...]:
    """用户明说的否定项 → 英文否定句（去重保序）。"""
    source = str(text or "")
    found: list[str] = []
    for pattern, phrase in _EXCLUSION_PATTERNS:
        if phrase not in found and re.search(pattern, source, re.IGNORECASE):
            found.append(phrase)
    return tuple(found)


def build_film_lock_card(brief, art_design: str = "") -> FilmLockCard:
    """登记四字段：用户输入侧（音乐意图/排除项）+ 美术统筹块（造型锁定/缺陷词表）。

    这是「一处登记、三条路线共用」的那一处（spec #400 Q2）——三条路线共用阶段 1，
    锁定卡在美术统筹节点建一次，写段时按需读回。
    """
    source = "\n".join(
        part for part in (
            getattr(brief, "plot", ""),
            getattr(brief, "clarifications", ""),
        ) if str(part or "").strip()
    )
    _body, block = split_lock_block(art_design)
    return FilmLockCard(
        music_intent=register_music_intent(source),
        exclusions=register_exclusions(source),
        appearance=_string_tuple(block.get("appearance")),
        defects=_string_tuple(block.get("defects")),
    )


def render_card_text(card: FilmLockCard) -> str:
    """人读版（供产物/QA 合法来源/续跑诊断）。空卡返回空串。"""
    if card.empty:
        return ""
    lines: list[str] = []
    if card.music_intent == NO_MUSIC:
        lines.append("音乐意图：全片无配乐（每段 non_diegetic_music 置为 N/A）")
    if card.appearance:
        lines.append("造型锁定：\n" + "\n".join(f"- {item}" for item in card.appearance))
    if card.exclusions:
        lines.append("排除清单：" + "；".join(card.exclusions))
    if card.defects:
        lines.append("介质缺陷（按段轮转，不每段全量叠加）：" + "；".join(card.defects))
    return "\n".join(lines)


def render_readonly_block(card: FilmLockCard, segment_index: int = 0) -> str:
    """写段请求里的只读锁定卡块（Q20：「写段器只读不写」）。

    空卡返回空串——请求逐字节不变（普通运行不多一个字）。
    """
    if card.empty:
        return ""
    # 只说「只读」而不说「不要写」：组装器会逐字注入权威事实，写词器可以
    # 在正文里引用，但必须逐字照抄，不能自己改写或另立第二份（#455 文案冲突）。
    lines = ["\n【全片锁定卡（只读：下列内容是组装器逐字注入的权威事实；"
             "正文需要引用锁定句时必须逐字照抄，不得改写或另立第二份）】"]
    if card.music_intent == NO_MUSIC:
        lines.append("- 音乐意图：全片无配乐——本段 `non_diegetic_music` 会被组装器置为 "
                     "`N/A`，你不要另写配乐。")
    for item in card.appearance:
        lines.append(f"- 造型锁定（正文引用时逐字照抄，不得改写）：{item}")
    if card.exclusions:
        lines.append("- 排除清单（组装器注入，不得改写成别的否定句）："
                     + "；".join(card.exclusions))
    defect = card.defect_for(segment_index)
    if defect:
        lines.append(f"- 本段介质缺陷（只本段，别把全片缺陷清单一起写上）：{defect}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 组装器：逐字注入官方字段（写段器产出之后执行）
# ---------------------------------------------------------------------------

def _section_span(text: str, header: str) -> tuple[int, int] | None:
    """节头到下一官方节头之间的字符区间；节头识别走校验器同一份装饰容忍口径。

    #449：真实 r2v 会话第 7/10 镜的 ``integrated_multimodal_description`` 带反引号
    或前置说明句 + ``---``；旧正则只认裸节头，注入在这里直接返回 None（落空）。
    """
    match = section_header_re(header).search(text)
    if match is None:
        return None
    nxt = _HEADER_RE.search(text, match.end())
    return match.end(), (nxt.start() if nxt else len(text))


def _ensure_sentence(text: str) -> str:
    body = str(text or "").strip()
    if not body:
        return ""
    return body if body.endswith((".", "。", "!", "?")) else body + "."


# 配乐字段之后另起一段的界标：官方字段头之外，还要认本仓可能出现的蛇形字段
# （如 ``continuity_and_negative:``）与自创尾段头（``NEGATIVE:``）。#400 复审实测：
# 只认官方字段头时，非末位的 ``non_diegetic_music`` 连同其后正文被整段吞掉。
# 蛇形/大写尾字段也走同一份装饰容忍正则（#449），不另抄一份包边规则。
_MUSIC_NEXT_FIELD_RE = field_header_re(
    r"[a-z][a-z0-9_]*_[a-z0-9_]*|[A-Z][A-Z0-9_]*")
_MUSIC_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")


def _music_value_end(text: str, start: int) -> int:
    """配乐字段自身值的结束位置（值可跨行，但不越过下一段正文）。

    为什么不用 ``_section_span`` 的「到下一个官方字段头」：那是给插入锁句用的
    段界口径，拿它替换值会把官方字段名单之外的后文（``continuity_and_negative:``
    这类尾字段、字段后的自由正文）一并吞掉（#400 复审实测）。所以这里取三者
    最近处：下一官方字段头、下一蛇形/大写字段头、值之后的空行分隔——空行是
    「值已写完、下一段开始」的分界，值紧跟字段头跨行写时不触发（值还空着）。
    """
    ends = [len(text)]
    for pattern in (_HEADER_RE, _MUSIC_NEXT_FIELD_RE):
        nxt = pattern.search(text, start)
        if nxt is not None:
            ends.append(nxt.start())
    pos = start
    while True:
        blank = _MUSIC_BLANK_LINE_RE.search(text, pos)
        if blank is None:
            break
        if text[start:blank.start()].strip():
            ends.append(blank.start())
            break
        pos = blank.end()
    return min(ends)


def _force_music_na(text: str) -> str:
    """把 ``non_diegetic_music`` 字段自身的值整体置为 ``N/A``，后文原样保留。

    只替换本字段的值（单行或跨多行都一样），字段后的官方字段、蛇形尾字段与
    空行分隔的正文一律不动；已是 ``N/A`` 时输出不变（幂等）。早先实现拿
    ``_section_span`` 的段界整段替换，``non_diegetic_music`` 非末位时把后面的
    ``continuity_and_negative:`` 整段吞掉（#400 复审实测）——值替换与段内插入
    是两种操作，不能共用一个段界。
    """
    match = section_header_re("non_diegetic_music").search(text)
    if match is None:
        return text
    start = match.end()
    boundary = _music_value_end(text, start)
    segment = text[start:boundary]
    trailing = segment[len(segment.rstrip()):]
    return text[:start] + f" {N_A}" + trailing + text[boundary:]


def _missing_parts(section: str, parts) -> list[str]:
    """目标节正文里还没逐字出现的条目（#449：逐条去重，不叠写）。

    为什么只看目标节、不看全文：身份判据按条目形状只查查面节
    （``qc_gates._LOCK_SCOPE_BY_SHAPE``）；锁句若只在声音节或别节出现，全文命中
    就跳过注入，``evaluate_post`` 照样报 ``identity_break``——那种「去重」把误报
    留着。2026-12-17 真实 r2v 会话里模型自写条目（clause 0 在 5 镜里各出现两次）
    与注入整句叠成两份，旧的整句级幂等只认「整串是否已在全文」，挡不住局部重叠。
    """
    missing: list[str] = []
    for part in parts:
        text = str(part or "").strip()
        if text and text not in section:
            missing.append(text)
    return missing


def _insert_into_section(text: str, header: str, parts,
                         *, after_marker: str = "") -> str:
    """把缺失的锁句条目插进官方字段内部；已逐字在目标节内的条目不重复写（幂等）。

    base/director：插在 ``[Shot 1] `` 标记之后，成为正文首句（官方要求标记紧跟字段名，
    所以只能插在标记**后面**）；ref：插在 detailed_description 首个非空行（时间轴注记）
    之后，不破坏「注记在顶部」的切点。装饰节头（#449）由 ``_section_span`` 统一识别。
    """
    span = _section_span(text, header)
    if span is None:
        return text
    start, end = span
    section = text[start:end]
    missing = _missing_parts(section, parts)
    if not missing:
        return text
    body = _ensure_sentence(" ".join(missing))
    if after_marker and after_marker in section:
        pos = section.index(after_marker) + len(after_marker)
        return text[:start] + section[:pos] + " " + body + section[pos:] + text[end:]
    # 无标记（ref / 异常产出 / 逐镜第 N 镜的 [Shot N] 标记）：插在首个非空行之后，
    # 否则紧跟字段名。
    rest = section
    leading_nl = len(rest) - len(rest.lstrip("\n"))
    prefix = rest[:leading_nl]
    rest = rest[leading_nl:]
    first_line, sep, tail = rest.partition("\n")
    if first_line.strip():
        new_section = prefix + first_line + "\n" + body + (("\n" + tail) if sep else "")
    else:
        new_section = prefix + body + (("\n" + rest) if rest else "")
    return text[:start] + new_section + text[end:]


def _append_to_section(text: str, header: str, parts) -> str:
    """把缺失的排除句条目追加到目标节末尾；逐条去重同样限定在目标节内（#449）。"""
    span = _section_span(text, header)
    if span is None:
        return text
    start, end = span
    raw = text[start:end]
    missing = _missing_parts(raw, parts)
    if not missing:
        return text
    body = _ensure_sentence(" ".join(missing))
    section = raw.rstrip()
    trailing = raw[len(section):]
    return text[:start] + section + (" " + body if section else body) + trailing + text[end:]


def _visual_exclusions(card: FilmLockCard) -> list[str]:
    return [item for item in card.exclusions
            if not any(hint in item.lower() for hint in _AUDIO_HINTS)]


def _audio_exclusions(card: FilmLockCard) -> list[str]:
    return [item for item in card.exclusions
            if any(hint in item.lower() for hint in _AUDIO_HINTS)]


def _visual_parts(card: FilmLockCard, segment_index: int) -> list[str]:
    """画面描述节要注入的逐条锁定项（造型句 + 视觉排除 + 本段缺陷）。

    返回条目列表而非拼串：``_insert_into_section`` 需要逐条比对目标节已有内容，
    模型自写过的条目才不会被注入叠第二份（#449）。
    """
    parts = list(card.appearance) + _visual_exclusions(card)
    defect = card.defect_for(segment_index)
    if defect:
        parts.append(defect)
    return [part for part in parts if part]


def _audio_parts(card: FilmLockCard) -> list[str]:
    """声音节要追加的逐条排除句（同样保留条目边界供逐条去重，见上）。"""
    parts = _audio_exclusions(card)
    if card.music_intent == NO_MUSIC:
        parts.append("No non-diegetic music")
    return [part for part in parts if part]


def apply_film_lock(text: str, card: FilmLockCard, *, route: str,
                    segment_index: int = 0, tail_validator=None) -> str:
    """组装器入口：把锁定卡逐字注入段提示词的官方字段。

    - 空卡 / 空正文：原样返回（逐字节不变，普通运行零差异）；
    - ``route == "ref"`` 用 ``detailed_description``，其余路线用
      ``integrated_multimodal_description``（官方 base 三段式）；
    - ``tail_validator`` 非空时尝试自创尾段 ``NEGATIVE:``，**只有**校验器无 error 才
      采用；``None`` ＝该路线未启用尾段（官方字段已合法落位，不额外造结构）。
    """
    if card.empty or not str(text or "").strip():
        return text
    out = text
    if card.music_intent == NO_MUSIC:
        out = _force_music_na(out)
    visual = _visual_parts(card, segment_index)
    if visual:
        header = "detailed_description" if route == "ref" else "integrated_multimodal_description"
        out = _insert_into_section(
            out, header, visual,
            after_marker="" if route == "ref" else "[Shot 1]")
    audio = _audio_parts(card)
    if audio:
        out = _append_to_section(out, "overall_soundscape", audio)
    if tail_validator is not None and card.exclusions:
        candidate = (out.rstrip() + "\n\n" + _TAIL_PREFIX + " "
                     + "; ".join(card.exclusions) + ".")
        if not any(issue.severity == "error" for issue in tail_validator(candidate)):
            out = candidate
    return out
