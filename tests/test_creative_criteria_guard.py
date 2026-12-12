"""质量判据清单的前置与圆桌核对守卫（#402，父 spec #400）。

判据清单（结构/人物/台词/节奏/主题/可拍性/类型完成度）要前置到**导演阐述**与
**创意圆桌**：三方 persona 各带一句判据句、主持人按同一份清单核对锁定决策。
本文件守三件��：

1. **真源可核**：清单的七个名字与结构四条（转向/触发点/位置交代/价值翻转）用票面
   与父 spec #400 调研记录的原文片段**独立**写在这里——它们不从被测常量派生，否则
   常量删词时断言会跟着一起变，守卫永远不红（「永不为红＝没有」）。
2. **透传通道**：导演角色提示词（经 `load_role_prompt` 的占位符替换）与圆桌三方
   出站 system 提示都拿得到真源；圆桌主持人的出站提示带清单与核对规则。
3. **锁定决策文本**（最高缝）：缺项时主持人续轮并点名缺项，最后一轮的锁定决策
   末尾必须带「【判据核对】」，不静默放行。

出站文本用脚本化假模型取（复用既有圆桌 stub 形态）：模型同时看得到 system 与
用户消息，断言落在它收到的文本上，而不是某个内部函数的返回值。
"""
from __future__ import annotations

from minimax_h3_prompt import quality_criteria as qc
from minimax_h3_prompt.agents import load_role_prompt
from minimax_h3_prompt.graph import roundtable

# 票面 AC 与父 spec #400 调研记录的原文片段：独立写下。
SEVEN_LABELS = ("结构", "人物", "台词", "节奏", "主题", "可拍性", "类型完成度")
STRUCTURE_ITEMS = ("每一场都要有转向", "价值反转", "关键动作要能指回触发点",
                   "位置关系变化前先交代")

CREATIVE_ROLES = ("producer", "director", "screenwriter")


def test_checklist_covers_the_seven_ticket_criteria():
    """七项判据与结构四条原文都在真源里（缺词/改名都要红）。"""
    labels = tuple(criterion.label for criterion in qc.CRITERIA)
    assert labels == SEVEN_LABELS

    text = qc.render_checklist()
    for label in SEVEN_LABELS:
        assert f"{label}：" in text, f"清单缺判据「{label}」"
    for phrase in STRUCTURE_ITEMS:
        assert phrase in text, f"结构判据缺票面原文「{phrase}」"


def test_director_prompt_carries_the_checklist_from_the_single_source():
    """导演阐述的提示词经占位符拿到真源全文，且 .md 里不留未替换占位符。"""
    rendered = load_role_prompt("director")
    assert "{{QUALITY_CRITERIA}}" not in rendered
    assert qc.render_checklist() in rendered
    for phrase in STRUCTURE_ITEMS:
        assert phrase in rendered, f"导演提示词没拿到结构判据「{phrase}」"


def test_other_role_prompts_do_not_gain_the_checklist():
    """清单只进导演阐述：抄到别的角色就是第二份口径（Q16 的落点只有一个）。"""
    for role in ("producer", "screenwriter", "storyboard"):
        assert qc.AUDIT_HEADER not in load_role_prompt(role), \
            f"{role} 的提示词不该带判据核对段"


class _ScriptedModel:
    """脚本化假模型：主持人回复按队列取，发言者回复固定；记录每次出站消息。"""

    def __init__(self, *, moderator_replies, speaker_reply="同意当前方案。"):
        self._moderator_replies = list(moderator_replies)
        self._speaker_reply = speaker_reply
        self.requests: list[list] = []

    def invoke(self, request, config=None):  # noqa: ANN001 - 与 BaseChatModel 同形
        self.requests.append(list(request))
        system = str(request[0].content)
        text = (self._moderator_replies.pop(0)
                if "圆桌主持人" in system else self._speaker_reply)
        return type("Reply", (), {"content": text})()

    # 出站断言的两组取数口：发言者与主持人看到的第一条消息（system）。
    def speaker_systems(self) -> list[str]:
        return [str(req[0].content) for req in self.requests
                if "圆桌主持人" not in str(req[0].content)]

    def moderator_systems(self) -> list[str]:
        return [str(req[0].content) for req in self.requests
                if "圆桌主持人" in str(req[0].content)]

    def speaker_humans(self) -> list[str]:
        return [str(req[1].content) for req in self.requests
                if "圆桌主持人" not in str(req[0].content)]


def _run(moderator_replies: list[str], max_rounds: int):
    model = _ScriptedModel(moderator_replies=moderator_replies)
    graph = roundtable.build_roundtable(
        model, list(CREATIVE_ROLES), max_rounds, quality_gate=True)
    result = graph.invoke({
        "discussion": [], "round": 1, "topic": "锁定创意方向",
        "context": "原始剧情：一个下雨的夜晚。", "lock": "", "focus": "",
    })
    return model, result


def test_roundtable_personas_carry_their_criteria_sentence():
    """三方 persona 各带一句判据句，而且不背完整生产提示词（Q18 否决）。"""
    model, _ = _run(["锁定决策：结构、人物、台词、节奏、主题、可拍性、类型完成度都已核对。"], 1)

    systems = model.speaker_systems()
    assert len(systems) == len(CREATIVE_ROLES)
    for role in CREATIVE_ROLES:
        assert any(qc.PERSONA_CRITERIA[role] in system for system in systems), \
            f"{role} 的 persona 没有判据句"
    for system in systems:
        assert "## 你的产出" not in system, "圆桌发言者背上了完整生产提示词"


def test_moderator_prompt_carries_the_checklist_and_audit_rule():
    """主持人出站 system 带同一份清单与「逐项核对」规则。"""
    model, _ = _run(["锁定决策：结构、人物、台词、节奏、主题、可拍性、类型完成度都已核对。"], 1)

    systems = model.moderator_systems()
    assert systems, "没有抓到主持人的出站消息"
    assert qc.render_checklist() in systems[0]
    assert qc.AUDIT_HEADER in systems[0]


def test_lock_decision_text_carries_the_criteria_audit():
    """最高缝：锁定决策文本末尾带判据核对结果，缺项被点名（最后一轮不静默放行）。"""
    _, result = _run(["锁定决策：自拟方向，节奏快一点。"], max_rounds=1)

    lock = result["lock"]
    assert qc.AUDIT_HEADER in lock
    for label in SEVEN_LABELS:
        assert label in lock, f"锁定决策的核对结果缺「{label}」"
    # 只提到「节奏」，其余六项必须点名为缺项——静默放行会让 checklist 变成装饰。
    assert "缺项" in lock


def test_creative_lock_state_field_carries_the_audit():
    """流水线缝：创意圆桌节点写进 state 的 ``creative_lock`` 带核对结果。

    圆桌子图不是产线终点——下游编剧读的是主状态里的 ``creative_lock``。这里走
    ``make_creative_rt_node`` 的真实映射（含 focus 初值），确认核对段一路到得 state。
    """
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.graph import nodes

    model = _ScriptedModel(moderator_replies=["锁定决策：自拟方向。"])
    graph = roundtable.build_roundtable(
        model, list(CREATIVE_ROLES), 1, quality_gate=True)
    brief = Brief(mode="base", variant="FL2VA", duration=5.0, plot="雨夜")
    out = nodes.make_creative_rt_node(graph, object(), brief)(
        {"production_plan": "制作计划", "director_brief": "导演阐述"})

    assert qc.AUDIT_HEADER in out["creative_lock"]


def test_missing_criteria_trigger_a_focused_round_and_are_named():
    """非最后一轮缺项：主持人续轮，下一轮发言者被点名缺项；补齐后锁定带核对结果。"""
    gap = "锁定决策：结构、人物、台词都已核对。"
    full = "锁定决策：结构、人物、台词、节奏、主题、可拍性、类型完成度全部已核对。"
    model, result = _run([gap, full], max_rounds=2)

    assert len(model.moderator_systems()) == 2, "缺项没有触发续轮"
    human = model.speaker_humans()[len(CREATIVE_ROLES)]  # 第二轮第一位发言者
    assert "缺项" in human
    assert "节奏" in human, "续轮没有点名缺的是哪几项"

    lock = result["lock"]
    assert qc.AUDIT_HEADER in lock
    assert "缺项" not in lock, "七项都核对过时不该再报缺项"


# ---------------------------------------------------------------------------
# 关档 / 空 focus 时发言者提示逐字不变（#400 复审，e4f588b 的回归钉）
#
# e4f588b 已实现「空 focus 分支沿用原来的两个换行」，但当时没有用例钉住，
# 回归会静默把镜头评审/身份圆桌（``quality_gate`` 默认关）的出站提示改样。
# 预期文本**独立写死**在这里（不从 ``DISCUSSION_PERSONAS`` 派生）：从真源派生
# 会让 persona 改字时断言跟着变、守卫永不红——和本文件头部对七项判据的纪律同款。
# ---------------------------------------------------------------------------

# 镜头评审圆桌（``pipeline`` 里关档那一张）：关档时三位发言者的出站文本，
# 与 #402 改动前（183cfd8 的父提交）逐字一致的形态。
_GATE_OFF_SPEAKERS = (
    (
        "storyboard",
        "你是分镜师：关注镜头拆分、景别、构图、节奏。",
        "背景：背景Y\n\n已发言：\n（尚未有人发言）\n\n现在轮到你（storyboard）发言：",
    ),
    (
        "cinematographer",
        "你是摄影指导：关注构图、机位运动、光线、景深。",
        "背景：背景Y\n\n已发言：\nstoryboard：同意当前方案。\n\n"
        "现在轮到你（cinematographer）发言：",
    ),
    (
        "feasibility_reviewer",
        "你是可生成性审查员：关注每个镜头能否被 H3 生成、风险与修改建议。",
        "背景：背景Y\n\n已发言：\nstoryboard：同意当前方案。\n"
        "cinematographer：同意当前方案。\n\n现在轮到你（feasibility_reviewer）发言：",
    ),
)


def test_gate_off_speaker_prompts_are_byte_identical_to_before_the_gate():
    """关档（``quality_gate`` 不开）且 ``focus`` 为空时，发言者提示逐字不变。

    这是 e4f588b「空 focus 时保持发言者提示逐字不变」的回归钉：e4f588b 之前
    空分支只拼一个换行，关档圆桌的人类消息会比改动前少一个换行。走真实圆桌
    子图（关档配置与产线 ``pipeline`` 里镜头评审圆桌同款），断言落在假模型
    收到的出站文本上——不是某个内部拼接函数的返回值。
    """
    model = _ScriptedModel(moderator_replies=["锁定决策：镜头评审结论。"])
    graph = roundtable.build_roundtable(
        model, [role for role, _persona, _human in _GATE_OFF_SPEAKERS], 1)
    graph.invoke({
        "discussion": [], "round": 1, "topic": "议题X",
        "context": "背景Y", "lock": "", "focus": "",
    })

    systems = model.speaker_systems()
    humans = model.speaker_humans()
    assert len(systems) == len(_GATE_OFF_SPEAKERS)
    for (role, persona, human), system, human_text in zip(
            _GATE_OFF_SPEAKERS, systems, humans):
        assert system == (
            f"{persona}\n你正参与圆桌讨论「议题X」。"
            "请简短直接表态，给可执行的结论、质疑或修改建议，不要复述背景，100 字以内。"
        ), f"{role} 关档时 system 提示漂移了"
        assert human_text == human, f"{role} 关档时 human 提示漂移了"
        assert "判据" not in system and "主持人点名" not in human_text, \
            f"{role} 关档时混进了开档才有的判据文案"
