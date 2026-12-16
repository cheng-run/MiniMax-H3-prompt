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

条目形状分流（#424 / spec #414 ref 章）：POST 门的「长度下界」与「锁定句
查面」按条目形态分流——单镜条目（shot，#407 既有行为）查整条、长度用固定
下限；六段式段条目（ref_segment）长度按段档、锁定句只查定义节。形态是
``ENTRY_SHAPES`` 的两值减一声明，ref 路线还没有入主干（#424 判定层适配先
落）：真正的接线点在调用方（节点层按 brief.mode 派生入参），判据层不读
mode——同一条判据被 fake_pipeline 与真实节点共同调用时，mode 派生写两处
就是两个源。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "BLOCKING_CODES",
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
    "evaluate",
    "evaluate_pre",
    "evaluate_post",
    "evaluate_sequence",
    "face_risk_in",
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
BLOCKING_CODES: tuple[str, ...] = (
    CODE_IDENTITY_BREAK,
    CODE_MISSING_ACTION,
    CODE_WRONG_FINAL_STATE,
    CODE_RENDERED_TEXT,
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
_ACTION_WORDS: tuple[str, ...] = (
    "走", "跑", "抬", "落", "推", "拉", "转身", "回头", "低头", "伸手", "握",
    "递", "开门", "关门", "坐下", "起身", "站起", "停下", "望向", "看向",
    "walks", "walk", "runs", "lifts", "lowers", "pushes", "pulls", "turns",
    "looks", "reaches", "opens", "closes", "sits", "stands", "stops",
    "crossing", "moving", "approaches", "retreats",
)

# 终态信号：一镜词若声明「未完待续」类开口结尾（continues/about to/正准备…），
# 最后一镜的终态就是错的——终态不对阻断项。只认开口措辞本身：没有开口信号
# 时不臆测终态对错（#406 的既有逐镜回复没有收束词但尾镜成立，强求收束词
# 会把合法尾镜整类误拦，见 test_qc_gates_407 的 _GOOD_SHOT_TWO）。
_UNFINISHED_WORDS: tuple[str, ...] = (
    "未完待续", "正准备", "准备要", "尚未完成", "to be continued",
    "continues to", "about to", "still walking", "still moving",
)

# 渲染文字的确定性近似（ADR 0045 阻断项）：H3 最容易把「画面里出现可读文字」
# 写成招牌/字幕——词里**要求**出现可读文字即命中。只认「要求出现」的措辞，
# 「没有文字/无字幕」这类否定句不命中（否定句恰恰是合规写法）。
_RENDERED_TEXT_WORDS: tuple[str, ...] = (
    "出现文字", "出现清晰", "可读的文字", "招牌上写着", "字幕显示",
    "readable text", "text appears", "sign reads",
)
_RENDERED_TEXT_NEGATIONS: tuple[str, ...] = (
    "没有文字", "无文字", "不出现文字", "无字幕", "no text", "no readable",
)


# 精修分流的唯一一份声明（#424 / spec #414 ref 章）：单镜条目与六段式段条目
# 各走一条「长度按什么判、锁定句查哪一节」的判法——段条目按段档判长度且锁
# 定句只查定义节，单镜条目查整条。节点只能从这里取判定，不许按 mode 各自拼
# 判断（拼第二份就是另一套校验器）。条目形状是设计不变量、不是运行下限口径：
# ref 路线还没有入主干，所以这个分流声明是纯函数入参；真正调用方接上后
# 从 brief.mode 派生入参，不要在节点里按 mode 字符串另写一份（那样判据层
# 与节点层就有了两个家）。
ENTRY_SHAPES: tuple[str, ...] = ("shot", "ref_segment")

# 六段式段条目的锁定句查面节名（#424 / spec #414 ref 章「锁定句只查定义节」）：
# 定义节在六节表里的位置由校验器 REF_SECTIONS 唯一声明，本常量只把它的首项
# 派生成公开名——不抄第二份节名字面量，校验器挪定义节时查面跟着走。
from .tools.h3_validator import REF_SECTIONS as _REF_SECTIONS  # noqa: E402

REF_LOCK_SCOPE_SECTION: str = _REF_SECTIONS[0]

# 段档长度下界（#424 / spec #414 ref 章「长度按段档」）：六段式段条目按段时
# 长分档判长度下界，四档边界即 ref 执行段规划时长区间（``MIN_SEG_S`` /
# ``BASE_MAX_SEG_S`` / ``MAX_SEG_S``）——档表只从这三个规划常量派生，不抄
# 第二份 4/10/15 字面量（抄一份就会在改规划档时静默漂）。每档一条下界，
# 按时长升序列，段越长下界越高；超过最长执行段的段按最高档判（超长本身由
# 规划闸判，QC 只按最严下界找残句）。单镜条目保持原有固定下界，不走段档。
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


def _resolve_min_prompt_chars(thresholds: "QCGateThresholds", *,
                              entry_shape: str = "shot",
                              segment_duration_s: float | None = None) -> int:
    """长度下界的唯一解析口（#424）：段条目按段档、单镜条目按固定下界。

    为什么不在``evaluate_post``里就地``if entry_shape == ...``：下界档表是一份
    数据，解析是另一件事；解析收成一个函数后，mutation 可以直接把「查错了
    档」打在这条线上，而不是去扰动 ``min_prompt_chars`` 的定义（那会同时
    打掉 shot 路径的既有钉合）。
    """
    if entry_shape != "ref_segment":
        return thresholds.min_prompt_chars
    if segment_duration_s is None:
        raise QCError("ref_segment 条目缺 segment_duration_s——段条目必须带段时长，"
                      "没有时长的六段式没法按段档判长度（#424）。")
    duration = float(segment_duration_s)
    for tier_max, floor in _REF_SEG_TIERS:
        if duration <= tier_max:
            return floor
    return _REF_SEG_TIERS[-1][1]


def _ref_segment_lock_scope(text: str) -> str:
    """六段式段条目的锁定句查面正文（#424）：只取定义节。

    直接复用校验器的六段切分（``tools.h3_validator.split_ref_sections``）取
    定义节这一个节：节头的认法与六节顺序在校验器里只有一份，QC 若另写一份
    行首正则就成「同一契约两处口径」——切段口径跟着校验器走，QC 只决定
    「锁定句查哪一节」，不决定「节怎么切」。「查哪一节」这一份声明从校验器
    的六节表派生（定义节是它的首项），不另抄节名字面量；公开名
    ``REF_LOCK_SCOPE_SECTION`` 就等于这份派生本身，节点与测试认它、不认字面
    量——校验器挪定义节位置时查面一起跟，不会漂。
    """
    from .tools.h3_validator import split_ref_sections

    return split_ref_sections(str(text or "")).get(REF_LOCK_SCOPE_SECTION, "")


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
    lowered = str(text or "").lower()
    return any(word in lowered for word in _ACTION_WORDS)


def _asks_for_rendered_text(text: str) -> bool:
    lowered = str(text or "").lower()
    if any(neg in lowered for neg in _RENDERED_TEXT_NEGATIONS):
        return False
    return any(word in lowered for word in _RENDERED_TEXT_WORDS)


def _shot_numbers(table: str) -> list[int]:
    return [int(n) for n in re.findall(r"\[Shot\s+(\d+)\]", str(table or ""))]


def _row_texts(table: str) -> dict[int, str]:
    """镜头表切行：与生产侧 segment_prompts._shot_blocks 同一口径——
    按 SHOT_TAG 子串扫描切块，不认行首形态。

    为什么判据层必须跟生产侧同口径（#413 实跑暴露）：分镜师提示词
    （prompts/storyboard.md）定的是列表粗体形 - **[Shot N]**，
    真实模型照此产出；旧切行只认行首裸标记，真实表整份切不到——
    每镜动作判缺失、脸部风险全假阴性，整张镜头表被误杀在写词前。
    生产侧 _shot_blocks 本就是子串扫描（写词链切得到），判据层
    再自立一份行首正则就是「同一契约两处口径」，改一处漏另一处。
    子串扫描会把正文中顺带提到的 [Shot N] 也当块首——与生产侧
    _shot_starts 排除 (from [Shot N]) 交叉引用的处理一致：
    紧跟 ) 的引用不切（真实引用形见 segment_prompts docstring）。
    """
    from .text_patterns import SHOT_TAG

    text = str(table or "")
    starts = [
        match for match in SHOT_TAG.finditer(text)
        if text[match.end():match.end() + 1] != ")"
    ]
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
                  ) -> QCReport:
    """POST 门：逐镜全量词写完后做（ADR 0045 三门的第二道）。

    确定性项：缺镜词/残句（结构）、动作缺失与渲染文字（阻断）、锁定句逐字
    不在词里（身份破裂阻断）。``semantic_scores`` 是 LLM 自评的入口——分数
    只记账、只在阈值被抬高时才升级为拦截；``semantic_blocking`` 是语义侧报
    上来的阻断镜号，出现即按身份破裂口径拦截（语义项里只有这一条能直接升
    级，终审仍归人）。

    entry_shape（#424 / spec #414 ref 章）：条目形状分流——``shot`` 查整条
    （既有行为，一字不变）；``ref_segment`` 是六段式段条目，长度按段档判
    （``segment_duration_s`` 必填）、锁定句只查定义节。这两个入参是纯函数
    入参而非图节点里的 mode 开关：节点层按 brief.mode 派生它们传进来，
    判据层只认形状着两份判据，不认 mode 字符串（mode 是一种路线，不是一
    条条目的形态）。
    """
    if entry_shape not in ENTRY_SHAPES:
        raise QCError(
            f"不认识的条目形状：{entry_shape!r}（只认 {'/'.join(ENTRY_SHAPES)}）"
            "——形状写错就整门报出，不要默默当单镜条目放行（#424）。")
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
            # 长度下界按条目形状分流（#424）：shot 查固定下限、ref_segment 查
            # 段档下限——用的是同一条「残句」文案，但下界数值由解析口派生，
            # 不在门函数里就地拼第二份 if（拼在条件里会让变异打不到解析口）。
            if entry_shape == "ref_segment":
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
        for clause in lock_clauses:
            # 锁定句查面按条目形状分流（#424）：六段式段条目只查定义节
            # （REF_LOCK_SCOPE_SECTION），正文里出现不算引用；shot 查整条
            # （既有行为）。查面只此一份声明，节点层不许按 mode 另拼一份。
            check_text = (_ref_segment_lock_scope(text)
                          if entry_shape == "ref_segment" else text)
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

    只查一类确定性项：相邻两镜对同一主体的称呼自相矛盾（「她」下一镜变
    「the man」）——这类漂移是拼错片的根。主体称呼取最朴素的信号（性
    别/人称词），不做语义理解；语义顺不顺归 LLM 自评＋人终审。
    """
    numbers = sorted({int(row["number"]) for row in prompts
                      if isinstance(row, dict) and row.get("number")})
    by_number = {
        int(row["number"]): str(row.get("prompt") or "")
        for row in prompts if isinstance(row, dict) and row.get("number")}
    row_texts = _row_texts(table)
    issues: list[QCIssue] = []
    markers_previous: set[str] | None = None
    for number in numbers:
        markers = _subject_markers(by_number.get(number, ""))
        if markers_previous is not None and markers \
                and markers.isdisjoint(markers_previous):
            issues.append(QCIssue(
                CODE_SEQUENCE_DRIFT, number,
                f"第 {number} 镜的主体称呼与上一镜对不上（{sorted(markers)} vs "
                f"{sorted(markers_previous)}）——拼装前先对齐，是两个人还是"
                "同一个人的人称漂了。"))
        if markers:
            markers_previous = markers
    rows = _build_rows(
        sorted(set(numbers) | set(_shot_numbers(table))),
        row_texts, issues, thresholds)
    return QCReport(gate="sequence", issues=tuple(issues), rows=rows,
                    thresholds=thresholds)


# 主体人称/性别的朴素信号（中英）：只用来抓「她 → the man」这类肉眼可见的漂移，
# 不是语义理解。英文小词必须按词界匹配——`he` 是 `the` 的子串，子串匹配会让
# 每一句英文都同时命中两种性别（#407 首轮实测 sequence 整门失效）。
_SUBJECT_MARKERS: tuple[str, ...] = (
    "她", "这位女性", "the woman", "the girl", "这个女孩",
    "他", "这位男性", "the man", "the boy", "这个男孩",
)
_SUBJECT_MARKER_PATTERNS: dict[str, re.Pattern] = {
    marker: re.compile(rf"(?<![A-Za-z]){re.escape(marker)}(?![A-Za-z])")
    if marker[0].isascii() else re.compile(re.escape(marker))
    for marker in _SUBJECT_MARKERS
}
# 「她的/他的」与「她/他」同源：直接写进别名表归一，不单列分支。
_SUBJECT_ALIASES = {"她的": "她", "他的": "他"}


def _subject_markers(text: str) -> set[str]:
    lowered = str(text or "").lower()
    found = {
        marker for marker, pattern in _SUBJECT_MARKER_PATTERNS.items()
        if pattern.search(lowered)
    }
    for alias, canonical in _SUBJECT_ALIASES.items():
        if alias in lowered:
            found.add(canonical)
    return found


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
