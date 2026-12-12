"""高质量判据清单的唯一可写来源（#402，父 spec #400）。

为什么要有这个模块：判据清单要同时进**导演阐述**（定骨架）与**创意圆桌**（三方
评审口径、主持人核对锁定决策）。按 AGENTS.md「同一语义只许一处口径」，清单不能在
`prompts/director.md` 与 `graph/roundtable.py` 各抄一份——抄一份改一份漏一份，正是
spec #400 要堵的形态（判据来源与逐项清单见父票 #400 的调研记录）。

三个消费方：

- ``agents.load_role_prompt`` 把导演角色提示词里的 ``{{QUALITY_CRITERIA}}`` 替换成
  ``render_checklist()``（#312 起本仓的惯例：文本住 Python 真源，.md 只留占位符）；
- ``graph.roundtable`` 的创意圆桌三方 persona 各取 ``PERSONA_CRITERIA`` 的一句判据句
  ——Q18 明确否决让发言者背完整生产提示词（成本翻倍且纪律互相冲突）；
- 创意圆桌主持人收束时用 ``missing_criteria`` 核对锁定决策：缺项续轮并点名，最后一轮
  把 ``render_audit`` 的「【判据核对】」附在锁定决策末尾，不静默放行。
"""
from __future__ import annotations

from dataclasses import dataclass

# 锁定决策里那段核对结果的标题。检测与追加都认这一行，改它要连测试一起改。
AUDIT_HEADER = "【判据核对】"


@dataclass(frozen=True)
class Criterion:
    """一条可逐项核的判据：中文名（也是锁定决策里的点名）＋若干可核条目。"""

    label: str
    items: tuple[str, ...]


# 七项来自票面（结构/人物/台词/节奏/主题/可拍性/类型完成度）。结构四条（转向、
# 价值反转、触发点、位置交代）是导演阐述原有的结构纪律，原样搬进这里当第一族；
# 其余条目取自调研文档 §4，措辞保持「能逐项回答」而不是形容词。
CRITERIA: tuple[Criterion, ...] = (
    Criterion("结构", (
        "每一场都要有转向：写清这一场结束时谁的想法、处境或关系变了；说不出变化的场删掉或与相邻场合并",
        "价值反转要写清从什么价值翻到什么价值；次数按体裁给（短叙事至少 1 次、长叙事至少 2 次），叙事弧开关关闭时豁免",
        "关键动作要能指回触发点：推门、递物、转身都要在前文有一个可指认的触发（一句对白、一个画面或一件道具），指不回就先补触发",
        "位置关系变化前先交代：换空间或跨场景走位之前，用一个交代镜头或段首地理句说清「谁在哪」",
        "钩子在场末或段末可指认；伏笔在后文有回收点；无无效场景（删之不损剧情的场删或合并）",
    )),
    Criterion("人物", (
        "弧光完整：开场状态≠落定状态",
        "每个关键动作动机可信且能指回触发点",
        "关系有张力：一场内至少一对关系在动",
    )),
    Criterion("台词", (
        "有潜台词：说出的≠想要的",
        "不说废话：删掉后剧情不受损的台词删",
        "性格化：换个角色说不成立",
    )),
    Criterion("节奏", (
        "张弛有度、场场有推进",
    )),
    Criterion("主题", (
        "立意从故事里长出来：删掉主题句后故事仍自洽",
    )),
    Criterion("可拍性", (
        "场景集中、预算友好：地点与人物数量有上限意识",
        "视听化：关键信息能从画面动作读出，不靠旁白解释",
    )),
    Criterion("类型完成度", (
        "类型规则玩熟且有新意",
        "人物驱动而非噱头撑场",
    )),
)

# 创意圆桌三方各带一句判据句（Q18：只带判据，不背各自完整生产提示词）。
# 分工按角色职责：制片看交付与成本、导演看基调与节奏、编剧看逻辑与动机。
PERSONA_CRITERIA: dict[str, str] = {
    "producer": (
        "判据句（可拍性·类型完成度）：场景是否集中、预算是否友好、"
        "类型规则是否玩熟且有新意；缺哪项就在表态里点名，空泛评价不算表态。"
    ),
    "director": (
        "判据句（节奏·主题）：是否张弛有度、场场有推进，立意是否从故事里长出来；"
        "缺哪项就在表态里点名，空泛评价不算表态。"
    ),
    "screenwriter": (
        "判据句（结构·人物·台词）：每场是否有转向、关键动作能否指回触发点、"
        "动机是否可信、台词是否有潜台词；缺哪项就在表态里点名，空泛评价不算表态。"
    ),
}


def render_checklist() -> str:
    """渲染整份清单：一行一项判据，条目用「；」连接。"""
    return "\n".join(
        f"{criterion.label}：" + "；".join(criterion.items) + "。"
        for criterion in CRITERIA
    )


def missing_criteria(text: str) -> tuple[str, ...]:
    """锁定决策里没被提到的判据名（按清单顺序返回）。

    判据名是主持人被要求逐项点名的词（如「结构：已核对」），按子串判定足够且不
    依赖模型格式；没提＝没结论，交给主持人续轮或最后一轮点名。
    """
    return tuple(criterion.label for criterion in CRITERIA
                 if criterion.label not in text)


def render_audit(text: str) -> str:
    """按锁定决策文本生成「【判据核对】」段：每项标已核对或缺项。"""
    missing = set(missing_criteria(text))
    lines = [AUDIT_HEADER]
    for criterion in CRITERIA:
        status = "缺项（锁定决策未覆盖）" if criterion.label in missing else "已核对"
        lines.append(f"- {criterion.label}：{status}")
    return "\n".join(lines)


def ensure_audit(text: str) -> str:
    """锁定决策末尾没有核对段时补上（模型自己写过就不重复追加）。"""
    if AUDIT_HEADER in text:
        return text
    return f"{text.rstrip()}\n\n{render_audit(text)}"
