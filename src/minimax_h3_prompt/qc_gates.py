"""新主干 QC 三门（#407 / ADR 0045 决定 6）：文本判据的唯一一份判定层。

三门按 ADR 0045 的骨架走：PRE（镜头表＋全量词生成前检查）→ POST（逐镜词
写完）→ SEQUENCE（拼装前序列检查）。分工只有一条线：**格式与结构项走
确定性程序校验**（这一文件），**语义项走 LLM 自评＋人终审**（分数由图节点
另一侧的模型调用产出，经 ``semantic_scores`` 入参喂进来；人终审落在工作台
检查点待办上）。

阻断项清单（``BLOCKING_CODES``）的四类问题——身份破裂、动作缺失、终态不对、
渲染文字——**不论分数拦截**：确定性命中即 ``blocked``，LLM 给满分也翻不了案。
其余项按数值阈值判（``QCTHresholds``），阈值口径只此一份数据对象，数值留
#413 实跑校准后只改这里的默认值，不改任何判据代码路径。

本层只吃纯文本（镜头表正文、逐镜词条目、锁定句只读块），不读写文件、不建
模型：节点（``graph.nodes``）与桩管线（``api.fake_pipeline``）都调这里的
纯函数，同一份判据不会因为换了调用方分家。

条目形状分流（#424 / spec #414 ref 章、#420 / spec #414 base 首帧章、
#427 t2v 章）：POST 门的「长度下界」与「锁定句查面」按条目形态分流——
单镜条目（shot，#407 既有行为）查整条、长度用固定下限；段条目长度按段档、
锁定句只查各形态的组装器注入口节（ref 查 detailed_description、
base 与导演台文生 t2v 查 integrated_multimodal_description 的画面描述节——
三者分别是 ``film_lock.apply_film_lock`` 中 ``route == "ref"`` 与其余路线
的固定注入头）。形态是 ``ENTRY_SHAPES`` 的四值声明（#420 与 #427 在同一
判定层汇合，协调点名收敛为一份，见下方声明处）：
真正的接线点在调用方（节点层按条目真实形态派生入参），判据层不读
mode——同一条判据被 fake_pipeline 与真实节点共同调用时，mode 派生写两处
就是两个源。外壳契约（导演台段级七条）不进三门（#427 登记），三门只查
语义项。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "BASE_LOCK_SCOPE_SECTION",
    "BLOCKING_CODES",
    "CODE_FRAME_ANCHOR",
    "DIRECTOR_T2V_LOCK_SCOPE_SECTION",
    "ENTRY_SHAPES",
    "FACE_RISK_WORDS",
    "GATE_ORDER",
    "DEFAULT_THRESHOLDS",
    "QCError",
    "QCGateThresholds",
    "QCIssue",
    "QCReport",
    "QCShotRow",
    "REF_LOCK_SCOPE_SECTION",
    "SEGMENT_ENTRY_SHAPES",
    "evaluate",
    "evaluate_pre",
    "evaluate_post",
    "evaluate_sequence",
    "entry_shape_inputs",
    "face_risk_in",
    "has_action_text",
    "render_report",
]

# 三门顺序：PRE 先于 POST，POST 先于 SEQUENCE（拼装前）。顺序写成数据表：
# 节点链与报告标题都从这里派生，不各写一份字面量。
GATE_ORDER: tuple[str, ...] = ("pre", "post", "sequence")

GATE_LABELS: dict[str, str] = {
    "pre": "PRE（镜头表检查）",
    "post": "POST（逐镜词检查）",
    "sequence": "SEQUENCE（拼装前序列检查）",
}

# 阻断项清单（ADR 0045 决定 6 / spec #405）：身份破裂、动作缺失、终态不对、
# 渲染文字。这四类不论分数拦截——语义分再高也过不了。代码名只此一份，
# 工作台检查点与返工入口都认这一份，不另抄近义词。
CODE_IDENTITY_BREAK = "identity_break"
CODE_MISSING_ACTION = "missing_action"
CODE_WRONG_FINAL_STATE = "wrong_final_state"
CODE_RENDERED_TEXT = "rendered_text"
# 逐镜帧锚行（base I2VA/T2VA）：I2VA 缺/重复/错模板/错镜号/缺空行、T2VA 误写对齐行
# 或任何变体出现作者自述元行。帧锚错了拼装期才被对齐校验器拦，这里提前到 POST 门。
CODE_FRAME_ANCHOR = "frame_anchor"
BLOCKING_CODES: tuple[str, ...] = (
    CODE_IDENTITY_BREAK,
    CODE_MISSING_ACTION,
    CODE_WRONG_FINAL_STATE,
    CODE_RENDERED_TEXT,
    CODE_FRAME_ANCHOR,
)

# 不阻断、只计分的结构/语义项代码：缺镜词、语义低分、序列漂移里非阻断的部分。
CODE_MISSING_PROMPT = "missing_prompt"
CODE_LOW_SEMANTIC = "low_semantic_score"
CODE_SEQUENCE_DRIFT = "sequence_drift"

# 脸部风险词表（#407 AC2）：镜头表「带可读面孔」的确定性近似，只标风险列，
# 不设硬门（ADR 0045 取舍原文：DirectorSKILL 带脸硬门不进文生线，只标镜头
# 表风险、由检查点裁定）。词表只有这一份：加一个近义词就扩这一份，三门与报
# 告渲染不各写一份——两处各存一份就是下一轮的分歧源。
FACE_RISK_WORDS: tuple[str, ...] = (
    "面部", "面孔", "脸部", "脸庞", "特写",
    "close-up", "closeup", "face",
)

# 动作的最低确定性信号：一个镜头行/一镜词里连一个动词或运动词都没有，
# 静态描述当不了「这一镜在动」——ADR 0045 的「动作缺失」阻断项。词表取
# 中英双语的常见运动动词（与 ``h3-guard-lexicon-language-coupling`` 同一条
# 纪律：词侧必须双语，否则中文路径整类误判）。
# 2026-12-19 第三次实跑误报后重做（卜算子第 4 镜「Pan Right…摇向…进入画面」
# 被判静态；旧判据是裸子串，既漏运镜词又被「保持」里的「持」误命中）：
# 补常用接触动词，并把匹配改成词边界＋剥静态合成词（见 ``has_action_text``）。
_ACTION_WORDS: tuple[str, ...] = (
    "走", "跑", "抬", "落", "推", "拉", "转身", "回头", "低头", "伸手", "握",
    "递", "开门", "关门", "坐下", "起身", "站起", "停下", "望向", "看向",
    # 2026-12-19 卜算子实跑第 8 镜「站在门前…伸向灯芯但停在半空」：旧表漏了
    # 站/伸/停/悬的常用双字形，只能靠「保持」里的「持」误命中放行。
    "站在", "站着", "站定", "伸向", "伸出", "探向", "探入", "停在", "停住",
    "悬停", "微张", "张开", "垂落", "掏出", "取出", "放入", "交给", "接过",
    "拿起", "端起", "倒入", "饮下", "俯下", "弯下",
    "walks", "walk", "runs", "lifts", "lowers", "pushes", "pulls", "turns",
    "looks", "reaches", "opens", "closes", "sits", "stands", "stops",
    "crossing", "moving", "approaches", "retreats",
)

# 位姿类动作词（#420 / spec #414 base 首帧章「动作词表同步扩位姿类双语词」）：
# 首帧路线的一镜词常以「姿势／站位／朝向」承担这一镜的运动信息（人没走动、
# 只换了姿态），旧表只认位移动词时会把这类合法条目整类误判 missing_action。
# 只扩这一份表、不另写第二份动作判据：PRE 与 POST 共用 ``_has_action`` 一处，
# 扩表即两门同扩。裸泛词（颗粒/style/film/人物）不入表——它们描述质感与
# 主体、不描述运动，进入动作判据只会让静态描述蒙混过关（既有纪律）。
_POSE_ACTION_WORDS: tuple[str, ...] = (
    "站立", "伫立", "端坐", "盘腿", "跪坐", "蹲下", "俯身", "侧身", "背对",
    "面朝", "朝向", "面向", "侧脸", "仰头", "垂首", "探头", "倚靠", "扶着",
    "抱着", "持", "握着", "举着", "举起", "放下", "抬起", "垂下", "摆出",
    "pose", "posing", "poses", "stance", "posture", "standing", "seated",
    "sitting", "kneeling", "crouching", "leaning", "facing", "turned",
    "holds", "holding", "raises", "raising", "lowers head", "tilts",
    "tilting", "nods", "nodding", "shrugs", "gestures", "pointing",
    "points at",
)

# 静态机位下的画面内动态（2026-12-19 重做）：机位保持 Static Shot 时，水纹、
# 雾、雨、灯、光的变化同样是「这一镜在动什么」。旧表只认人体动作，模型写
# 「水纹与雾层缓慢移动」竟靠「保持」里的「持」误命中才放行；这里补双字动态词，
# 不用单字（单字「落/走」会落进「角落/走廊」这类静态合成词，误命中面太大）。
_INFRAME_MOTION_WORDS: tuple[str, ...] = (
    "移动", "流动", "漂移", "飘动", "晃动", "摇曳", "闪烁", "起伏", "漫过",
    "掠过", "滑过", "滚动", "翻涌", "荡漾", "涌动", "滴落", "飘落", "散开",
    "聚集", "变幻", "变化", "亮起", "熄灭",
    "flowing", "drifting", "flickering", "swaying", "rippling",
    "shimmering", "billowing", "falling", "floating",
)

# 运镜词表（2026-12-19 重做）：从视频半真源的「官方白名单」表行派生，不手抄
# 第二份——真源增删运镜词时这里自动跟随。Static Shot 是静止口径、POV 是视角
# 不是运镜，两者不进「在动」词。为何必须算：storyboard.md 铁律「只有距离或
# 轻微角度不同时改用机位运动完成」，镜头表把机位运动单列一行；第 4 镜
# 「Pan Right…摇向…进入画面」被旧表整个漏掉才判成静态阻断。
_CAMERA_MOTION_ZH_WORDS: tuple[str, ...] = (
    "推近", "推拉", "拉远", "拉近", "摇向", "横摇", "纵摇", "平摇", "摇镜",
    "平移", "横移", "升降", "环绕", "跟拍", "俯仰", "滚转", "抖动", "变焦",
    "焦点转移",
)
# 英文屈折词干：白名单写原形（Push In），自然句常写 pushes in / pans right /
# pulling back——只认原形会把「The camera pushes in…」整类漏掉。
_CAMERA_VERB_STEMS: dict[str, str] = {
    "push": r"push(?:es|ing)?",
    "pull": r"pull(?:s|ing)?",
    "pan": r"pan(?:s|ning|ned)?",
    "truck": r"truck(?:s|ing)?",
    "tilt": r"tilt(?:s|ing)?",
    "pedestal": r"pedestal(?:s|ing)?",
    "zoom": r"zoom(?:s|ing)?",
    "arc": r"arc(?:s|ing)?",
    "track": r"track(?:s|ing)?",
    "shake": r"shak(?:e|es|ing)",
    "roll": r"roll(?:s|ing)?",
}


def _official_camera_motion_terms() -> tuple[str, ...]:
    """从 ``film-language-video.md`` 的官方白名单表行派生英文运镜词（唯一真源）。"""
    from .film_language import video_source_text

    row = next((line for line in video_source_text().splitlines()
                if line.startswith("| 运动类型 |")), "")
    terms: list[str] = []
    for cell in re.findall(r"`([^`]+)`", row):
        for term in cell.split(" / "):
            term = term.strip()
            if term and term not in ("Static Shot", "POV"):
                terms.append(term)
    return tuple(terms)


def _camera_term_pattern(term: str) -> str:
    lowered = term.lower()
    verb, _, rest = lowered.partition(" ")
    stem = _CAMERA_VERB_STEMS.get(verb, re.escape(verb))
    if not rest:
        return rf"\b{stem}\b"
    if verb in ("shake", "roll"):
        # 官方名带幅度/方向词（Shake Slightly / Roll Clockwise），自然句常省
        return rf"\b{stem}\b"
    if rest == "shot":
        # Arc Shot / Tracking Shot：真源示范句写 arcs around / tracks her
        return (rf"\b{stem}\s+(?:shot|around|over|above|to|across|behind"
                rf"|from|the|her|him|them)\b")
    if rest == "out":
        # Pull Out 的自然句也写 pulling back（真源示范句原话）
        return rf"\b{stem}\s+(?:out|back)\b"
    return rf"\b{stem}\s+{re.escape(rest)}\b"


CAMERA_MOTION_TERMS: tuple[str, ...] = _official_camera_motion_terms()
_CAMERA_MOTION_RE = re.compile("|".join(
    [*(_camera_term_pattern(term) for term in CAMERA_MOTION_TERMS),
     *(re.escape(word) for word in _CAMERA_MOTION_ZH_WORDS)]),
    re.IGNORECASE,
)
ACTION_WORDS: tuple[str, ...] = (
    _ACTION_WORDS + _POSE_ACTION_WORDS + _INFRAME_MOTION_WORDS)
# 英文按词边界匹配并容许常见屈折后缀；中文走子串但先剥静态合成词——旧裸子串
# 让「保持」里的「持」把整镜判成有动作（实跑现场，见 has_action_text）。
_ASCII_ACTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"(?<![a-z]){re.escape(word)}(?:s|es|ed|d|ing)?(?![a-z])")
    for word in ACTION_WORDS if word.isascii())
_ZH_ACTION_WORDS: tuple[str, ...] = tuple(
    word for word in ACTION_WORDS if not word.isascii())
_NON_ACTION_COMPOUNDS: tuple[str, ...] = (
    "保持", "维持", "主持", "支持", "坚持", "持续", "秉持", "把持",
    "角落", "段落", "部落", "坐落", "走廊", "跑道",
    "推敲", "推测", "推理", "推荐", "拉链",
)

# 终态信号：一镜词若声明「未完待续」类开口结尾（未完待续/to be continued），
# 最后一镜的终态就是错的——终态不对阻断项。只认明确指向故事未完结的措辞本身：
# 旧表曾收 continues to/about to/still walking/still moving，普通运动描写
# （2026-12-16 实跑：the river surface continues to flow from left to right）
# 被按子串命中，把合法尾镜误判成未完待续。图内持续动作不是叙事开口，不入表。
_UNFINISHED_WORDS: tuple[str, ...] = (
    "未完待续", "待续", "to be continued",
)

# 渲染文字的确定性近似（ADR 0045 阻断项）：H3 最容易把「画面里出现可读文字」
# 写成招牌/字幕——词里**要求**出现可读文字即命中。只认「要求出现」的措辞，
# 「没有文字/无字幕」这类否定句不命中（否定句恰恰是合规写法）。
# 否定必须按命中词就近判：全片锁定句「No other animal, no human and no visible
# text appears anywhere in the film.」会被注进每一镜；若全文一见否定就整条放行，
# 同一镜另写的「招牌上写着 OPEN」也会被一并吞掉（2026-12-17 base-fl2va 实跑暴露：
# 旧否定词表只有 no text/no readable，子串 text appears 命中 no visible text appears）。
_RENDERED_TEXT_WORDS: tuple[str, ...] = (
    "出现文字", "出现清晰", "可读的文字", "招牌上写着", "字幕显示",
    "readable text", "text appears", "sign reads",
)
# 句子边界：命中词所在句子里判否定；句号/分号/换行才断句，逗号不断句——
# 「with no cables, packaging, price card, or readable text」的 no 要跨过逗号列举
# 覆盖到 readable text（2026-12-17 director-i2v 实跑暴露：按逗号切分只剩
# "or readable text"，看不到前面的 no，否定清单被误判成要求渲染文字）。
_RENDERED_TEXT_SENTENCE_BREAK_RE = re.compile(r"[;；。.!?！？\n]")
# 转折连词后的正向小句不再继承前面的否定：No text, but a sign reads OPEN 要拦。
_RENDERED_TEXT_CONTRAST_RE = re.compile(
    r"\b(?:but|however|yet|whereas|although|though|while|except)\b"
    r"|但是|但|不过|然而|却|只是|而是")
# 英文否定词：命中词所在句子（转折词之后）里出现即按否定处理。
_RENDERED_TEXT_NEG_EN_WORDS: frozenset[str] = frozenset(
    {"no", "not", "never", "without", "none", "nowhere"})
# 中文否定：多字否定词后容 0–3 个字（没有可读的 / 没有任何可读的），或单字「不」
# 紧贴命中词（不出现文字）。「不断出现文字」的「不」后面不是否定结构，不命中。
_RENDERED_TEXT_NEG_ZH_RE = re.compile(
    r"(?:没有|无|不要|不得|不可|不能|不允许|不许|禁止|避免|勿|别|未)"
    r"[^\s，。,.!?；;]{0,3}$|不$")


# 精修分流的唯一一份声明（#424 / spec #414 ref 章、#420 / spec #414 base
# 首帧章、#427 t2v 章——协调验收收敛）：每种条目形状各走一条「长度按什么
# 判、锁定句查哪一节」的判法——段条目按段档判长度，查面按其官方结构收窄到
# 组装器注入口一节，单镜条目查整条。节点只能从这里取判定，不许按 mode 各自
# 拼判断（拼第二份就是另一套校验器）。形状只能从条目真实形态（官方字段齐备
# 程度）派生：ref 六段式与 base/t2v 三字段的形态代码在调用方同一处
# （``resolve_entry_shape``），mode 只决定「条目本该是哪种形态」，不进入判
# 定层——判定层禁读 mode 是 #424 定下的不变量。#420 的 ``base_segment`` 与
# #427 的 ``t2v_segment`` 同为三字段外壳（同一节表、同一注入口），在本文件
# 汇合为两个形状名共用同一查面实现，不各留一份判定面（协调点名）。
ENTRY_SHAPES: tuple[str, ...] = (
    "shot", "ref_segment", "base_segment", "t2v_segment")

# 走段档长度的形状集（#420/#427）：段条目的共同点是「按段时长分档」，与查面
# 节无关——长度解析只认这个集合，不认某个具体形状名，新增段形状时档位自动跟
# 已声明的集合走，不在解析口再并列一份 if。
SEGMENT_ENTRY_SHAPES: tuple[str, ...] = (
    "ref_segment", "base_segment", "t2v_segment")

# ref 段条目的锁定句查面节名（#424 立样板、验收后修正）：组装器真实落点是
# ``detailed_description`` 正文首句（``film_lock.apply_film_lock`` 对
# ``route == "ref"`` 的固定头），不是节表首项 subject_definitions——#424 按
# 首项定义查面会把经组装器合法落盘的六段词误判身份破裂（协调在 ticket-425
# 树实测复现）。本常量从校验器 REF_SECTIONS 中按注入口节定位派生（节名只抄
# ``detailed_description`` 这一份注入口名，其余节序仍由校验器唯一声明），
# 不抄第二份节表，校验器挪节序时查面跟着走。
from .tools.h3_validator import BASE_SECTIONS as _BASE_SECTIONS  # noqa: E402
from .tools.h3_validator import REF_SECTIONS as _REF_SECTIONS  # noqa: E402

REF_LOCK_SCOPE_SECTION: str = _REF_SECTIONS[
    _REF_SECTIONS.index("detailed_description")]

# base 三段式与导演台文生段条目的锁定句查面节名（#420 base 首帧章「锁定句只
# 在定义处查」／#427 t2v 章「锁定句只查画面描述节」）：两形态共用三字段外壳与
# 同一注入口——``apply_film_lock`` 对 route != ref 的固定头正是该节首句。节位
# 从校验器 BASE_SECTIONS 首项派生，两个公开名指同一节（汇合不得分家，见上方
# 形态声明处），不抄第二份节名字面量。亲核结论：其落点与本查面一致，不动。
BASE_LOCK_SCOPE_SECTION: str = _BASE_SECTIONS[0]
DIRECTOR_T2V_LOCK_SCOPE_SECTION: str = BASE_LOCK_SCOPE_SECTION

# 段档长度下界（#424 / spec #414 ref 章「长度按段档」）：六段式段条目按段时
# 长分档判长度下界，四档边界即 ref 执行段规划时长区间（``MIN_SEG_S`` /
# ``BASE_MAX_SEG_S`` / ``MAX_SEG_S``）——档表只从这三个规划常量派生，不抄
# 第二份 4/10/15 字面量（抄一份就会在改规划档时静默漂）。每档一条下界，
# 按时长升序列，段越长下界越高；超过最长执行段的段按最高档判（超长本身由
# 规划闸判，QC 只按最严下界找残句）。单镜条目保持原有固定下界，不走段档。
# t2v 段条目与 ref 共用这一份档表（同一语义项、同一段档口径）：另立一份档表
# 就是第二份下界口径，改一处漏一处（#427 不另起档表，照 #424 样板复用）。
from .segment_planner import BASE_MAX_SEG_S as _BASE_MAX_SEG_S  # noqa: E402
from .segment_planner import MAX_SEG_S as _MAX_SEG_S  # noqa: E402
from .segment_planner import MIN_SEG_S as _MIN_SEG_S  # noqa: E402

# 下界数值是 QC 自己的校准口（随实跑只改这里）；边界从规划真源派生，改规划
# 档时档表自动跟随，不会在两个旋钮之间漂。
_REF_SEG_TIERS: tuple[tuple[float, int], ...] = (
    (float(_MIN_SEG_S), 40),
    (float(_BASE_MAX_SEG_S), 80),
    (float(_MAX_SEG_S), 120),
)
# 段条目档表别名（#427）：ref 与 t2v 共用同一份对象，不复制一份字面量——共用
# 同一对象意味着改一处档位两形态同变，另存一份就分叉了。
_SEGMENT_TIERS = _REF_SEG_TIERS



def _resolve_min_prompt_chars(thresholds: "QCGateThresholds", *,
                              entry_shape: str = "shot",
                              segment_duration_s: float | None = None) -> int:
    """长度下界的唯一解析口（#424、#420、#427）：段条目按段档、单镜条目按固定下界。

    为什么不在``evaluate_post``里就地``if entry_shape == ...``：下界档表是一份
    数据，解析是另一件事；解析收成一个函数后，mutation 可以直接把「查错了
    档」打在这条线上，而不是去扰动 ``min_prompt_chars`` 的定义（那会同时
    打掉 shot 路径的既有钉合）。走段档的形状认 ``SEGMENT_ENTRY_SHAPES`` 一份
    集合（#420）：base 段条目与 ref 段条目共用同一档表，因为下界只按段时长
    定、与条目走哪种官方结构无关。
    """
    if entry_shape not in SEGMENT_ENTRY_SHAPES:
        return thresholds.min_prompt_chars
    if segment_duration_s is None:
        raise QCError(f"{entry_shape} 条目缺 segment_duration_s——段条目必须带段时长，"
                      "没有时长的段条目没法按段档判长度（#424/#420/#427）。")
    duration = float(segment_duration_s)
    for tier_max, floor in _SEGMENT_TIERS:
        if duration <= tier_max:
            return floor
    return _SEGMENT_TIERS[-1][1]


def _segment_lock_scope(text: str, entry_shape: str) -> str:
    """段条目的锁定句查面正文（#424 ref / #420 base / #427 t2v，汇合后一处）：

    base 与 t2v 同取三字段外壳的画面描述节（同一份查面实现，查面节名两份公
    开声明指同一个值，见 ``BASE_LOCK_SCOPE_SECTION``）；ref 取六节定义节。切节
    仍走校验器同一份 ``_find_sections``（节头认法与节序在校验器里只有一份，QC
    若另写一份行首正则就成「同一契约两处口径」——切段口径跟着校验器走，QC 只
    决定「锁定句查哪一节」，不决定「节怎么切」）。本函数是三段式查面的唯一实
    现体，``_base_segment_lock_scope`` 是它的薄命名，不另存一份切面（#437：t2v 改
    与 base 共用同一名后原包装删除，见 ``_LOCK_SCOPE_BY_SHAPE``）。
    """
    from .tools.h3_validator import _find_sections

    body = str(text or "")
    if entry_shape == "ref_segment":
        sections = _find_sections(body, list(_REF_SECTIONS))
        return sections.get(REF_LOCK_SCOPE_SECTION, ("", 0))[0]
    sections = _find_sections(body, list(_BASE_SECTIONS))
    return sections.get(BASE_LOCK_SCOPE_SECTION, ("", 0))[0]




def _ref_segment_lock_scope(text: str) -> str:
    """六段式段条目的锁定句查面正文（#424 立样板、验收后修正）：只取正文节。

    查面从校验器六节表 ``REF_SECTIONS`` 中按组装器注入口节
    （``REF_LOCK_SCOPE_SECTION``，即 detailed_description）定位——#424 原按
    首项 subject_definitions 查面，与 ``apply_film_lock(route="ref")`` 的
    真实注入头不一致，合法六段词必被误判（协调实测）。切节仍复用校验器
    ``split_ref_sections`` 同一份切分，QC 只改「查哪一节」这一份声明。
    """
    return _segment_lock_scope(text, "ref_segment")


def _base_segment_lock_scope(text: str) -> str:
    """base 三段式段条目的锁定句查面正文（#420）：只取描述节。

    与 ref 查面同一条纪律同一实现体：切节走校验器的 ``_find_sections``（经
    ``_segment_lock_scope`` 一处，节头认法只有一份），QC 只决定「锁定句查描
    述节」这一件。查面取不到该节（条目不是三段式）时返回空串——锁定句必不
    在空面内、判为身份破裂，不回退整条（回退整条等于形状分流失效，锁句在声
    音节里蒙混过关）。#427 汇合后 base/t2v 共用本名（#437）：两条同走三字段外壳、
    注入口同为画面描述节，另立第二份切面就是两份口径。
    """
    return _segment_lock_scope(text, "base_segment")


# 形状 → 查面函数的唯一映射（#420/#427 汇合）：加一种段形状只在这里登记
# 一行，POST 门按表取面，不就地拼第二份 if（拼在条件里会绕过变异锚——
# #424 的解析口纪律同一条）。shot 不入表：它查整条是既有行为，入表等于给它
# 多一份声明。base/t2v 共用 ``_base_segment_lock_scope``（同一外壳、同一注入口，
# #437 删除只转发一层的 t2v 包装，映射表才是唯一入口）。
_LOCK_SCOPE_BY_SHAPE = {
    "ref_segment": _ref_segment_lock_scope,
    "base_segment": _base_segment_lock_scope,
    "t2v_segment": _base_segment_lock_scope,
}


def resolve_entry_shape(text: str) -> str:
    """从条目文本本身派生形状（#420）：认官方字段齐备程度，不认 mode 字符串。

    - 六节头齐（ref 形态）→ ``ref_segment``；三节头齐（base 官方三段式）→
      ``base_segment``；两者都缺 → ``shot``（裸逐镜正文，查整条的老形态）。

    为什么派生口收在判定层：三个生产调用点（图节点、续段两路、假管线）若各
    自按 brief.mode 派生，同一个「ref 段条目该传什么」就会有三份声明，改一处
    漏两处——#424 缺口正是「判定层有形状、调用层无人传」；派生收成判定层纯
    函数后，调用点只调这一个函数传结果，形状语义只有一个家。节头判断走校验
    器 ``_find_sections`` 的现成切分结果，不另写第二份节头正则。
    """
    from .tools.h3_validator import _find_sections, split_ref_sections

    body = str(text or "")
    if len(split_ref_sections(body)) == len(_REF_SECTIONS):
        return "ref_segment"
    base_sections = _find_sections(body, list(_BASE_SECTIONS))
    if len(base_sections) == len(_BASE_SECTIONS):
        return "base_segment"
    return "shot"


def entry_shape_inputs(
    prompts: list[dict],
    table: str = "",
    *,
    total_duration_s: float | None = None,
    director_t2v: bool = False,
) -> tuple[str, float | None]:
    """由条目集现推 ``evaluate_post`` 的形状入参（#420，接线唯一派生口；#427 扩文生支）。

    判定层纪律分两层认：**文本形态**（六节齐→ref 段条目，三节齐→三段式段条
    目，都缺→shot）由 ``resolve_entry_shape`` 从条目本身现推；**brief 事实**
    （这条会话是不是导演台文生）由调用方传入——判定层从不读 mode 字符串本身，
    只认调用方已派生好的事实布尔。三段式文本分不出 base 与 t2v（同为三字段官
    方外壳），故文生支必须靠这份事实分流：导演台文生 brief 的条目集整体定为
    ``t2v_segment``（#427 接线面，与 ``resolve_entry_shape`` 的文本支同住这
    一个派生口，不另立第二份派生函数）。顺序：文本先认 ref 六节（六节形态与
    三字段外壳不可能同表共存，ref 文本恒六节），再认 director_t2v 事实，最后
    回落文本三节支（base）。非段形状恒返回 ``(shape, None)``。

    段条目形状（ref/base/t2v）必须带段时长才能按段档判长度——单值
    ``segment_duration_s`` 装不下逐镜不等长时怎么办：主流链是「一镜即一段」
    的执行窗口（nodes._shot_durations_from_table 的既有切分口径），各镜时长
    从镜头表相邻起点差现推，末镜用总时长兜底；求值时同一形状下各镜按各自
    时长查档的逐镜下界由调用方无法单值表达——故这里只承诺「形状正确、时长
    取该镜时长」的一致对：POST 门当前按单值查档，多镜不等长时调用方逐镜
    分别调用或取最短镜时长从严判。主流链单镜全片（≤10s 短片）与假管线两镜
    均分时严口径无损。

    为什么收成一个函数：四处生产调用点（图 qc_post 节点、jobs 假与真实
    续段、假管线入口）若各自写「派生形状＋取时长」，同一个接线决策就存四
    份——#424 的缺口正是因为判定层入参 nobody 传；收成一处后，新增调用点
    只有「调这个函数」一个动作，不可能再落一份不可达判定面。
    """
    rows = [row for row in (prompts or []) if isinstance(row, dict)]
    shape = "shot"
    for row in rows:
        candidate = resolve_entry_shape(str(row.get("prompt") or ""))
        if candidate in SEGMENT_ENTRY_SHAPES:
            shape = candidate
            break
    if shape not in SEGMENT_ENTRY_SHAPES:
        if rows:
            shape = resolve_entry_shape(str(rows[0].get("prompt") or ""))
        else:
            shape = resolve_entry_shape(str(table or ""))
    # 文生支（#427）：三段式文本分不出 base 与文生段条目，分流靠调用方传入的
    # brief 事实——导演台文生 brief 的条目集（含裸三字段正文）恒定 t2v 段形状。
    # 置于文本支之后：非三段文本（空表/裸正文）不冒充文生段条目，只有「已确认
    # 是三段面或条目集本身为文生会话」时事实才生效；ref 六节文本先认走（六节
    # 与三字段外壳不可能同表，顺序无歧义）。判定层只认这份已派生事实，不读
    # brief.mode 原值——「哪种 brief 算文生」仍只有 ``is_mainstream_brief`` 一份。
    if director_t2v and shape == "base_segment":
        shape = "t2v_segment"
    if shape not in SEGMENT_ENTRY_SHAPES:
        return shape, None
    # 段时长：从镜头表相邻起点差现推（与 nodes._shot_durations_from_table
    # 同一口径：下一镜起点－本镜起点，末镜用总时长兜底）。取最短镜时长从严：
    # 任一镜短于段档下界按残句判——用最长镜兜底会让短镜残句蒙混过关。
    from .segment_prompts import shot_blocks

    blocks = shot_blocks(str(table or ""))
    durations: list[float] = []
    if len(blocks) >= 2:
        durations = [
            round(float(blocks[index + 1][1] - blocks[index][1]), 3)
            for index in range(len(blocks) - 1)
        ]
        if total_duration_s is not None:
            durations.append(
                round(max(float(total_duration_s) - float(blocks[-1][1]), 0.0), 3))
    durations = [d for d in durations if d > 0]
    if durations:
        return shape, min(durations)
    if total_duration_s is not None and float(total_duration_s) > 0:
        return shape, float(total_duration_s)
    # 表里切不出时长又没有总时长：段条目无时长不可判——大声报错而不是
    # 静默当 shot 放行（#424 缺时长报错的同一条纪律，移到派生口统一承担）。
    raise QCError(
        f"{shape} 条目缺段时长来源——镜头表切不出镜级时长且未给总时长，"
        "没法按段档判长度（#420）。")

class QCError(ValueError):
    """QC 三门的入参错误（门名未知、报告喂错了形状）。"""


@dataclass(frozen=True)
class QCGateThresholds:
    """三门共用的数值阈值口（唯一一份，#413 只改默认值）。

    为什么抽成数据对象而不是散在各门函数的默认参数里：#413 实跑校准时要
    「只改数值就换结论」——数值住在一处，判据代码一行不动。
    """

    # 语义自评的最低分（LLM 自评 0..1）：低于它整镜不通过，进入人终审清单。
    # 定版值 0.8（#413 实跑校准 2026-12-13，见 #405 修订评论）：样本会话
    # GEN002 四镜自评 0.88–0.97、最低 0.88；0.8 留一档余量，低于它即
    # 「模型自己也觉得没达意」——记 low_semantic_score 待改项、人终审
    # 裁定，不设硬阻断（语义项归人终审，ADR 0045 决定 6）。
    min_semantic_score: float = 0.8
    # 一镜词最短长度（字符）：短于它基本是没写完的残句，按缺失处理。
    min_prompt_chars: int = 200
    # 镜头表最少镜数下限由时长在节点侧给；这里只声明「至少一镜」这一条结构线。
    min_shots: int = 1


# 默认阈值（#413 定版 2026-12-13）：数值由真实文生会话实跑校准后写死于此，
# 判据代码路径不变——改数值只改这三个默认值（spec #405 原文「数值随实跑校准」）。
# min_prompt_chars=200：（GEN002 实测逐镜词 3932–6015 字，远高于下限；
#   200 只拦「没写完的残句」，不误杀短镜的正常全量词）。
DEFAULT_THRESHOLDS = QCGateThresholds()


@dataclass(frozen=True)
class QCIssue:
    """一条确定性命中（或语义项的一次计分结论）。"""

    code: str
    shot: int  # 0 ＝ 整片级问题，不挂某一镜
    message: str

    @property
    def blocking(self) -> bool:
        return self.code in BLOCKING_CODES


@dataclass(frozen=True)
class QCShotRow:
    """镜头表风险列的一行（#407 AC2）：镜号 + 脸部风险 + 本镜结论。

    风险列只呈现、不裁定（ADR 0045 取舍）：``face_risk`` 为真只是让检查点
    的人知道「这一镜文生带脸、要多看一眼」，不拦截。
    """

    number: int
    face_risk: bool = False
    verdict: str = "pass"  # pass | blocked | revise


@dataclass(frozen=True)
class QCReport:
    """一门检查的整份结论：阻断项清单 + 风险列 + 每镜裁定请求。"""

    gate: str
    issues: tuple[QCIssue, ...] = ()
    rows: tuple[QCShotRow, ...] = ()
    thresholds: QCGateThresholds = field(default=DEFAULT_THRESHOLDS)
    # 逐镜语义分只读回显：人终审看的是「哪一镜、哪一项」，分数是给人找弱点的，
    # 不是裁定本身（阻断项不论分数）。
    semantic_scores: tuple[tuple[int, float], ...] = ()

    @property
    def blocked(self) -> bool:
        """这一门放不放行：阻断项命中、缺镜词、序列漂移，或语义分被阈值卡下。

        为什么不止 ``BLOCKING_CODES`` 四类：缺一镜的词就拼不出片、序列漂移
        就是拼错片，这两类与阻断项同为拼装前的硬伤。清单的四类是「不论分
        数」的那一份（``BLOCKING_CODES``），这里多收的是结构上同样过不了拼
        装的项——都不是分数项，阈值抬不抬都拦。
        """
        if any(issue.blocking for issue in self.issues):
            return True
        if any(issue.code in (CODE_MISSING_PROMPT, CODE_SEQUENCE_DRIFT)
               for issue in self.issues):
            return True
        if self.thresholds.min_semantic_score > 0.0:
            return any(
                issue.code == CODE_LOW_SEMANTIC for issue in self.issues)
        return False

    @property
    def blocking(self) -> tuple[QCIssue, ...]:
        """阻断项清单（``blocking_issues`` 的同义名，顺调用方习惯取）。"""
        return tuple(issue for issue in self.issues if issue.blocking)

    @property
    def blocking_issues(self) -> tuple[QCIssue, ...]:
        return self.blocking

    def verdict(self, shot: int) -> str:
        """这一镜能不能放行：有阻断项 → ``blocked``；只有低分/缺失项 → ``revise``。"""
        for row in self.rows:
            if row.number == shot:
                return row.verdict
        # 报告里没有这一镜的行（表外镜号）：按最严口径回答，不默认放行。
        if any(issue.shot == shot and issue.blocking for issue in self.issues):
            return "blocked"
        return "revise"

    def blocked_shots(self) -> tuple[int, ...]:
        return tuple(row.number for row in self.rows if row.verdict == "blocked")

    def to_dict(self) -> dict:
        """落盘/进快照的纯数据形态（节点零改代码就能存取）。"""
        return {
            "gate": self.gate,
            "blocked": self.blocked,
            "issues": [
                {"code": issue.code, "shot": issue.shot,
                 "message": issue.message, "blocking": issue.blocking}
                for issue in self.issues
            ],
            "rows": [
                {"number": row.number, "face_risk": row.face_risk,
                 "verdict": row.verdict}
                for row in self.rows
            ],
            "semantic_scores": dict(self.semantic_scores),
            "thresholds": {
                "min_semantic_score": self.thresholds.min_semantic_score,
                "min_prompt_chars": self.thresholds.min_prompt_chars,
                "min_shots": self.thresholds.min_shots,
            },
        }


def face_risk_in(text: str) -> bool:
    """这一行文本是否带可读面孔的风险信号（只标列，不拦截）。"""
    lowered = str(text or "").lower()
    return any(word.lower() in lowered for word in FACE_RISK_WORDS)


def _has_action(text: str) -> bool:
    return has_action_text(text)


def has_action_text(text: str) -> bool:
    """这一段文本是否带动作信号（公开口，#420；2026-12-19 重做匹配方式）。

    PRE 与 POST 共用这一处。判据三路取一：官方运镜白名单派生词（含英文屈折与
    中文运镜词）、动作/位姿/画面内动态词表（英文按词边界容许屈折；中文先剥
    「保持/角落」等静态合成词再子串匹配）。三路缺一，真实输出就会在
    「Pan Right…摇向」「机位保持 Static Shot」这类常见句上两头误判。
    """
    lowered = str(text or "").lower()
    if _CAMERA_MOTION_RE.search(lowered):
        return True
    stripped = lowered
    for compound in _NON_ACTION_COMPOUNDS:
        stripped = stripped.replace(compound, "□" * len(compound))
    if any(word in stripped for word in _ZH_ACTION_WORDS):
        return True
    return any(pattern.search(stripped) for pattern in _ASCII_ACTION_PATTERNS)


def _negated_rendered_text(prefix: str) -> bool:
    """命中词所在句子里，否定词是否覆盖到它（跨逗号列举仍属同一否定）。"""
    sentence = _RENDERED_TEXT_SENTENCE_BREAK_RE.split(prefix)[-1].strip()
    # 转折连词起的新小句是正向要求，不能继承前半句的否定。
    segment = _RENDERED_TEXT_CONTRAST_RE.split(sentence)[-1].strip()
    if _RENDERED_TEXT_NEG_ZH_RE.search(segment):
        return True
    words = re.findall(r"[a-z']+", segment.lower())
    return any(word in _RENDERED_TEXT_NEG_EN_WORDS for word in words)


def _asks_for_rendered_text(text: str) -> bool:
    lowered = str(text or "").lower()
    for word in _RENDERED_TEXT_WORDS:
        start = 0
        while True:
            index = lowered.find(word, start)
            if index == -1:
                break
            # 逐处命中分别判否定：同一镜里的否定锁句不能把别处的正向要求也吞掉。
            if not _negated_rendered_text(lowered[:index]):
                return True
            start = index + len(word)
    return False


def _shot_numbers(table: str) -> list[int]:
    from .text_patterns import shot_block_matches

    return [int(m.group(1)) for m in shot_block_matches(table)]


def _row_texts(table: str) -> dict[int, str]:
    """镜头表切行：与生产侧 segment_prompts.shot_blocks 同一口径——
    按 SHOT_TAG 子串扫描切块，不认行首形态。

    为什么判据层必须跟生产侧同口径（#413 实跑暴露）：分镜师提示词
    （prompts/storyboard.md）定的是列表粗体形 - **[Shot N]**，
    真实模型照此产出；旧切行只认行首裸标记，真实表整份切不到——
    每镜动作判缺失、脸部风险全假阴性，整张镜头表被误杀在写词前。
    生产侧 shot_blocks 本就是子串扫描（写词链切得到），判据层
    再自立一份行首正则就是「同一契约两处口径」，改一处漏另一处。
    子串扫描会把正文中顺带提到的 [Shot N] 也当块首——与生产侧
    _shot_starts 排除 (from [Shot N]) 交叉引用的处理一致：
    紧跟 ) 的引用不切（真实引用形见 segment_prompts docstring）。
    正文里用反引号提到的 `[Shot N]` 同样不是块首（2026-12-17 director-r2v
    实跑：正文一句「`[Shot 1]` 不写时间戳」被算成第 1 镜出现两次）；
    两头共用 text_patterns.shot_block_matches 这一处判据。
    """
    text = str(table or "")
    from .text_patterns import shot_block_matches

    starts = list(shot_block_matches(text))
    blocks: dict[int, str] = {}
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        blocks[int(match.group(1))] = text[match.start():end].strip()
    return blocks


def _verdict_for(shot: int, issues: list[QCIssue],
                 thresholds: QCGateThresholds) -> str:
    mine = [issue for issue in issues if issue.shot == shot]
    if any(issue.blocking for issue in mine):
        return "blocked"
    # 缺镜词与序列漂移同为拼装硬伤，与阻断项同级裁定（见 ``blocked`` 属性的注释）。
    if any(issue.code in (CODE_MISSING_PROMPT, CODE_SEQUENCE_DRIFT)
           for issue in mine):
        return "blocked"
    if mine:
        return "revise"
    return "pass"


def _build_rows(numbers: list[int], row_texts: dict[int, str],
                issues: list[QCIssue],
                thresholds: QCGateThresholds) -> tuple[QCShotRow, ...]:
    return tuple(
        QCShotRow(number=n, face_risk=face_risk_in(row_texts.get(n, "")),
                  verdict=_verdict_for(n, issues, thresholds))
        for n in numbers
    )


def evaluate_pre(table: str, *, thresholds: QCGateThresholds = DEFAULT_THRESHOLDS,
                 ) -> QCReport:
    """PRE 门：镜头表生成后、逐镜写词之前（ADR 0045 三门的第一道）。

    查两类确定性项：表为空/镜数不足（结构），与每镜行有没有动作（动作缺失
    阻断）。脸部风险在这里只落风险列（ADR 0045 取舍：不设硬门）。
    """
    numbers = _shot_numbers(table)
    row_texts = _row_texts(table)
    issues: list[QCIssue] = []
    if len(numbers) < thresholds.min_shots:
        issues.append(QCIssue(
            CODE_MISSING_ACTION, 0,
            f"镜头表只有 {len(numbers)} 镜，低于下限 {thresholds.min_shots} 镜——"
            "先修镜头表，不要拿空表硬写。"))
    seen: set[int] = set()
    for number in numbers:
        if number in seen:
            issues.append(QCIssue(
                CODE_MISSING_ACTION, number,
                f"第 {number} 镜在镜头表里出现了两次，镜号口径先对齐。"))
        seen.add(number)
        if not _has_action(row_texts.get(number, "")):
            issues.append(QCIssue(
                CODE_MISSING_ACTION, number,
                f"第 {number} 镜只有静态描述、没有动作词——这一镜在动什么，"
                "镜头表里要写清。"))
    rows = _build_rows(sorted(set(numbers)), row_texts, issues, thresholds)
    return QCReport(gate="pre", issues=tuple(issues), rows=rows,
                    thresholds=thresholds)


def evaluate_post(table: str, prompts: list[dict],
                  *, lock_clauses: tuple[str, ...] = (),
                  semantic_scores: dict[int, float] | None = None,
                  semantic_blocking: tuple[int, ...] = (),
                  thresholds: QCGateThresholds = DEFAULT_THRESHOLDS,
                  entry_shape: str = "shot",
                  segment_duration_s: float | None = None,
                  frame_variant: str | None = None,
                  ) -> QCReport:
    """POST 门：逐镜全量词写完后做（ADR 0045 三门的第二道）。

    确定性项：缺镜词/残句（结构）、动作缺失与渲染文字（阻断）、锁定句逐字
    不在词里（身份破裂阻断）。``semantic_scores`` 是 LLM 自评的入口——分数
    只记账、只在阈值被抬高时才升级为拦截；``semantic_blocking`` 是语义侧报
    上来的阻断镜号，出现即按身份破裂口径拦截（语义项里只有这一条能直接升
    级，终审仍归人）。

    entry_shape（#424 / spec #414 ref 章、#420 base 首帧章、#427 t2v 章）：
    条目形状分流——``shot`` 查整条（既有行为，一字不变）；``ref_segment``
    是六段式段条目、``base_segment`` 是官方三段式段条目、``t2v_segment``
    是导演台文生三字段段条目，三者长度按段档判（``segment_duration_s`` 必
    填）、锁定句只查各自的定义节（ref 查定义节、base/t2v 查画面描述节）。
    这两个入参是纯函数入参而非图节点里的 mode 开关：节点层按条目真实形态
    经 ``resolve_entry_shape`` 派生它们传进来，判据层只认形状着两份判据，
    不认 mode 字符串（mode 是一种路线，不是一条条目的形态）。外壳契约
    （导演台段级七条）不进三门：缺节/乱序/时间戳窗口一类结构项仍归
    ``director.prompts.validate_director_segment``（#427 登记）。

    ``frame_variant`` 是 base I2VA/T2VA 逐镜词的帧锚行口径：I2VA 必须恰好一行
    官方 I2VA 对齐行作首个非空行且后跟空行，T2VA 禁止任何对齐行，所有变体禁止
    作者自述元行。其他变体/导演台传空串即不检查（导演台逐镜词另有外壳契约）。
    """
    if entry_shape not in ENTRY_SHAPES:
        raise QCError(
            f"不认识的条目形状：{entry_shape!r}（只认 {'/'.join(ENTRY_SHAPES)}）"
            "——形状写错就整门报出，不要默默当单镜条目放行（#424/#427）。")
    min_chars_for_entry = _resolve_min_prompt_chars(
        thresholds, entry_shape=entry_shape,
        segment_duration_s=segment_duration_s)
    numbers = _shot_numbers(table)
    row_texts = _row_texts(table)
    by_number = {
        int(row["number"]): str(row.get("prompt") or "")
        for row in prompts if isinstance(row, dict) and row.get("number")}
    issues: list[QCIssue] = []
    scores = dict(semantic_scores or {})
    for number in sorted(set(numbers)):
        text = by_number.get(number, "")
        if not text.strip():
            issues.append(QCIssue(
                CODE_MISSING_PROMPT, number,
                f"第 {number} 镜没有逐镜词——镜头表有这一镜、盘上没有这一份。"))
            continue
        if len(text.strip()) < min_chars_for_entry:
            # 长度下界按条目形状分流（#424/#420/#427）：shot 查固定下限、段条目查
            # 段档下限——用的是同一条「残句」文案，但下界数值由解析口派生，
            # 不在门函数里就地拼第二份 if（拼在条件里会让变异打不到解析口）。
            if entry_shape in SEGMENT_ENTRY_SHAPES:
                tier_desc = f"（段档 {segment_duration_s}s·下限 {min_chars_for_entry} 字）"
            else:
                tier_desc = ""
            issues.append(QCIssue(
                CODE_MISSING_PROMPT, number,
                f"第 {number} 镜的词只有 {len(text.strip())} 字，短于下限 "
                f"{min_chars_for_entry} 字{tier_desc}——像是没写完的残句。"))
        if not _has_action(text):
            issues.append(QCIssue(
                CODE_MISSING_ACTION, number,
                f"第 {number} 镜的词里没有动作——静态描述当不了「这一镜在动」。"))
        if number == max(set(numbers)) and any(
                word in text.lower() for word in _UNFINISHED_WORDS):
            # 尾镜声明「未完待续/正准备」即终态不对：这是确定性可判的开口结尾。
            issues.append(QCIssue(
                CODE_WRONG_FINAL_STATE, number,
                f"第 {number} 镜是全片最后一镜，词里写了未完待续类开口结尾"
                "——尾镜终态不对，先于拼装拦住。"))
        if _asks_for_rendered_text(text):
            issues.append(QCIssue(
                CODE_RENDERED_TEXT, number,
                f"第 {number} 镜的词要求画面里出现可读文字——渲染文字是硬伤，"
                "改成无字描述。"))
        if frame_variant:
            from .shot_frame_anchor import shot_frame_anchor_issues

            for anchor_problem in shot_frame_anchor_issues(text, frame_variant):
                issues.append(QCIssue(
                    CODE_FRAME_ANCHOR, number,
                    f"第 {number} 镜（{frame_variant}）帧锚行不合规：{anchor_problem}"))
        # 混形状（#454）：整组形状只用于长度档与「这组含段条目」的判断，不能给
        # 每一条套同一查面——真实验收 director i2v 首轮第 1 镜是 Markdown ``## ``
        # 节头（resolve_entry_shape 判 shot），第 2/3 镜是冒号三字段（判
        # base_segment）；整组套 base_segment 后 ``_base_segment_lock_scope(shot1)``
        # 切不出节返回空串，字面就在正文里的锁定句被误报 identity_break。
        # 仅在整组已判为段形状时逐条按自身形状取查面；整组 shot 保持既有整条行为。
        row_shape = entry_shape
        if entry_shape in SEGMENT_ENTRY_SHAPES:
            row_shape = resolve_entry_shape(text)
        for clause in lock_clauses:
            # 锁定句查面按条目形状分流（#424/#420/#427）：段条目只查各自定义节
            # （``_LOCK_SCOPE_BY_SHAPE`` 一份映射），正文别节出现不算引用；
            # shot 查整条（既有行为）。查面只此一份声明，节点层不许按 mode
            # 另拼一份。
            scope_fn = _LOCK_SCOPE_BY_SHAPE.get(row_shape)
            check_text = scope_fn(text) if scope_fn is not None else text
            if clause and clause not in check_text:
                issues.append(QCIssue(
                    CODE_IDENTITY_BREAK, number,
                    f"第 {number} 镜没有逐字引用全片锁定句「{clause}」——"
                    "逐镜词只许逐字引用，不另立第二份身份设定。"))
                break
        if number in semantic_blocking:
            issues.append(QCIssue(
                CODE_IDENTITY_BREAK, number,
                f"第 {number} 镜语义自评报了阻断项（身份/动作/终态类）——"
                "阻断项不论分数拦截。"))
        score = scores.get(number)
        if score is not None and score < thresholds.min_semantic_score:
            issues.append(QCIssue(
                CODE_LOW_SEMANTIC, number,
                f"第 {number} 镜语义自评 {score:.2f} 低于门槛 "
                f"{thresholds.min_semantic_score:.2f}。"))
    extra = sorted(set(by_number) - set(numbers))
    for number in extra:
        issues.append(QCIssue(
            CODE_MISSING_PROMPT, number,
            f"第 {number} 镜有词、镜头表里没有这一镜——两边对不齐先停。"))
    rows = _build_rows(sorted(set(numbers) | set(by_number)), row_texts,
                       issues, thresholds)
    return QCReport(
        gate="post", issues=tuple(issues), rows=rows, thresholds=thresholds,
        semantic_scores=tuple(sorted(scores.items())))


def evaluate_sequence(table: str, prompts: list[dict], *,
                      thresholds: QCGateThresholds = DEFAULT_THRESHOLDS,
                      ) -> QCReport:
    """SEQUENCE 门：确定性拼装之前查序列（ADR 0045 三门的第三道）。

    逐镜核对镜头表和逐镜词的主体：镜头表该镜写明的主体（中文「女子/男子」、
    人称「她/他」）与逐镜词里的英文称呼（woman/man 及人称代词）归并到同一组
    主体标签，两边非空且无交集才报 ``sequence_drift``。旧实现拿相邻两镜的
    标记求交集，双人交替叙事（2026-12-16 真实验收会话：江头女子与江尾男子
    交替出现、第 11 镜同框）每一处切人都会被误判成人称漂移；逐镜对表才分得清
    「同一个人称呼漂了」和「镜头切给了另一个人」。不做语义理解：表里没写
    主体标记（空镜/风景镜）或词里没写标记时不判。
    """
    numbers = sorted({int(row["number"]) for row in prompts
                      if isinstance(row, dict) and row.get("number")})
    by_number = {
        int(row["number"]): str(row.get("prompt") or "")
        for row in prompts if isinstance(row, dict) and row.get("number")}
    row_texts = _row_texts(table)
    issues: list[QCIssue] = []
    for number in numbers:
        actual_markers = _subject_markers(by_number.get(number, ""))
        expected_markers = _subject_markers(row_texts.get(number, ""))
        if not expected_markers or not actual_markers:
            continue
        if expected_markers.isdisjoint(actual_markers):
            issues.append(QCIssue(
                CODE_SEQUENCE_DRIFT, number,
                f"第 {number} 镜的主体称呼与镜头表对不上（词里 "
                f"{sorted(actual_markers)} vs 表里 {sorted(expected_markers)}）"
                "——拼装前先对齐是两个人还是同一个人的人称漂了。"))
    rows = _build_rows(
        sorted(set(numbers) | set(_shot_numbers(table))),
        row_texts, issues, thresholds)
    return QCReport(gate="sequence", issues=tuple(issues), rows=rows,
                    thresholds=thresholds)


# 主体标签的归并词表（中英）：「女子」类与「男子」类各一份正则，命中的是
# **主体标签**而不是展示文本。英文词必须按字母边界匹配——`he`/`her` 是
# `the`/`there`/`other` 的子串，没边界会让每句英文同时命中两种性别；
# 中文「他」排除「其他」避免非人称用法误命中。镜头表用中文、逐镜词用英文
# 是常态，两侧必须收进同一份归并表才能逐镜对照。
_SUBJECT_MARKER_PATTERNS: dict[str, re.Pattern[str]] = {
    "woman": re.compile(
        r"(?:女子|女性|她|(?<![A-Za-z])"
        r"(?:woman|women|girl|girls|she|her|hers|herself)(?![A-Za-z]))"),
    "man": re.compile(
        r"(?:(?<!其)他|男子|男性|(?<![A-Za-z])"
        r"(?:man|men|boy|boys|he|him|his|himself)(?![A-Za-z]))"),
}


def _subject_markers(text: str) -> set[str]:
    lowered = str(text or "").lower()
    return {
        marker for marker, pattern in _SUBJECT_MARKER_PATTERNS.items()
        if pattern.search(lowered)
    }


def evaluate(gate: str, table: str, prompts: list[dict], **kwargs) -> QCReport:
    """按门名分派（``GATE_ORDER`` 是唯一一份门顺序声明）。"""
    if gate == "pre":
        return evaluate_pre(table, thresholds=kwargs.pop("thresholds", DEFAULT_THRESHOLDS))
    if gate == "post":
        return evaluate_post(table, prompts, **kwargs)
    if gate == "sequence":
        return evaluate_sequence(
            table, prompts,
            thresholds=kwargs.pop("thresholds", DEFAULT_THRESHOLDS))
    raise QCError(f"不认识的 QC 门：{gate!r}（只认 {'/'.join(GATE_ORDER)}）")


def render_report(report: QCReport) -> str:
    """给人读的一份报告：结论在前，阻断项与风险列随后（检查点呈现用）。"""
    label = GATE_LABELS.get(report.gate, report.gate.upper())
    lines = [f"QC {label}：{'拦截' if report.blocked else '通过'}"]
    if report.blocking_issues:
        lines.append("阻断项（不论分数，先改这些镜）：")
        for issue in report.blocking_issues:
            where = f"第 {issue.shot} 镜" if issue.shot else "全片"
            lines.append(f"- ① {where}（{issue.code}）：{issue.message}")
    other = [i for i in report.issues if not i.blocking]
    if other:
        lines.append("待改项：")
        for issue in other:
            where = f"第 {issue.shot} 镜" if issue.shot else "全片"
            lines.append(f"- {where}（{issue.code}）：{issue.message}")
    if report.rows:
        lines.append("镜头表风险列（脸部风险只标不拦，由检查点裁定）：")
        for row in report.rows:
            risk = "脸部风险" if row.face_risk else "无脸部风险"
            lines.append(f"- 第 {row.number} 镜：{risk}，结论 {row.verdict}")
    return "\n".join(lines)
