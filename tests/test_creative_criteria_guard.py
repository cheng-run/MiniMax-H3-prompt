"""质量判据清单的前置守卫（#402，父 spec #400；圆桌面随 #435 删除后收口）。

判据清单（结构/人物/台词/节奏/主题/可拍性/类型完成度）前置到**导演阐述**：
导演角色提示词经加载口占位符替换拿到真源全文。本文件守两件事：

1. **真源可核**：清单的七个名字与结构四条（转向/触发点/位置交代/价值翻转）用票面
   与父 spec #400 调研记录的原文片段**独立**写在这里——它们不从被测常量派生，否则
   常量删词时断言会跟着一起变，守卫永远不红（「永不为红＝没有」）。
2. **透传通道**：导演角色提示词（经 ``load_role_prompt`` 的占位符替换）拿得到真源；其余
   角色不拿清单——清单只进导演阐述一处，不许抄成第二份口径。

替代判据（#435 点名）：判据核对的职责由导演阐述提示词前置（本文件第 2 件）与 QC
三门人终审（#407）承担；原圆桌三方 persona 判据句、主持人核对与缺项续轮用例随子图
本体删除（``graph.roundtable`` 已删，见 ``test_roundtable_retired_435.py``）。
"""
from __future__ import annotations

from minimax_h3_prompt import quality_criteria as qc
from minimax_h3_prompt.agents import load_role_prompt

# 票面 AC 与父 spec #400 调研记录的原文片段：独立写下。
SEVEN_LABELS = ("结构", "人物", "台词", "节奏", "主题", "可拍性", "类型完成度")
STRUCTURE_ITEMS = ("每一场都要有转向", "价值反转", "关键动作要能指回触发点",
                   "位置关系变化前先交代")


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
        assert "【判据核对】" not in load_role_prompt(role), \
            f"{role} 的提示词不该带判据核对段"
