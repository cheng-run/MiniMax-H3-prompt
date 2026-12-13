"""有界圆桌讨论子图：共享 discussion 通道，≤max_rounds 轮，主持人收束成锁定决策。

参与者以「讨论 persona」轻量 LLM 节点发言（避免背全部生产 prompt 的成本）。
子图输出 `lock` 字段；外层用 make_roundtable_node 把它映射到主状态对应字段。

创意圆桌（``quality_gate=True``，#402）额外按质量判据清单核对：三方 persona 各带
一句判据句，主持人收束时逐项核锁定决策——缺项续轮并点名，最后一轮把
「【判据核对】」附进锁定决策。清单真源在 ``quality_criteria``，本模块只做接线；
镜头评审/身份圆桌不传该开关，行为逐字不变。

保留理由（#409 复审点名）：三场圆桌(prod 链节点）已下线，本子图无产线调用方，
仅 ``tests/test_creative_criteria_guard.py`` 的直调覆盖守卫与
``tests/test_roundtable.py`` 的子图行为用例消费它。删本体须连同那两份守卫一起
退役（替换判据=导演阐述前置+QC 三门人终审），不在圆桌删除票内顺手做。
两条已下线角色 persona（sound_designer/composer）已删——留着只会让人以为
声音线还能经圆桌回来。
"""
from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from ..agents import _content_to_text
from ..errors import ConfigError
from ..quality_criteria import (
    AUDIT_HEADER,
    CRITERIA,
    PERSONA_CRITERIA,
    ensure_audit,
    missing_criteria,
    render_audit,
    render_checklist,
)

DISCUSSION_PERSONAS = {
    "producer": "你是制片人：关注任务类型、时长、风格约束、成本与可交付性。",
    "director": "你是导演：关注情绪基调、视觉风格、叙事节奏。",
    "screenwriter": "你是编剧：关注剧情逻辑、对白、角色动机。",
    "art_director": "你是美术指导：统筹人物、背景、道具设计，解决冲突并锁定统一视觉约束。",
    "character_designer": "你是人物形象设计师：关注人物外观锚点、身份动机与剧情中的状态变化。",
    "background_designer": "你是背景设计师：关注剧情空间、环境状态、光色氛围与场景连续性。",
    "prop_designer": "你是道具设计师：关注叙事道具的外观、用途、持有关系与跨镜头连续性。",
    "storyboard": "你是分镜师：关注镜头拆分、景别、构图、节奏。",
    "cinematographer": "你是摄影指导：关注构图、机位运动、光线、景深。",
    "reference_consistency": "你是参考资产与一致性经理：关注 <Picture N> 标签映射与跨镜头身份一致性。",
    "feasibility_reviewer": "你是可生成性审查员：关注每个镜头能否被 H3 生成、风险与修改建议。",
    "qa": "你是质检员：关注格式与内容是否合格。",
}

_CONTINUE = "继续"


# 直调角色名前缀（ADR 0019 决定 1 原句点名「圆桌」，复审 S1）。保留发言人后缀，
# 成本表与进度面板仍能看出「是哪个角色说的」，同时全部以 role_roundtable 归族。
ROUNDTABLE_ROLE_PREFIX = "role_roundtable"


def _invoke(role: str, model: BaseChatModel, msgs: list) -> str:
    """带观测地调用一次模型（圆桌发言/主持），返回纯文本。

    走 ``agents.run_direct_call``（ADR 0019 决定 1）：圆桌是长调用，裸 ``model.invoke``
    没有首字节心跳、没有卡住重试、也不进成本表——用户盯着一动不动的终端，分不出
    「在生成」与「网关挂起」（复审 S1）。失败照旧抛异常：圆桌的空结论会流进下游
    锁定字段，静默返回空串等于把「没讨论出结果」伪装成结论。
    """
    from ..agents import run_direct_call  # 延迟导入：避免入口期拉起角色装配栈

    result = run_direct_call(model, msgs, role=role)
    if not result.ok:
        raise RuntimeError(result.error)
    # 取文本口径不变：``DirectCallResult.text`` 只做 ``str(content)``，而圆桌的响应
    # 可能是 blocks 列表（thinking 模型），仍由 ``_content_to_text`` 提取。
    content = getattr(result.response, "content", result.response)
    return _content_to_text(content)


class RoundTableState(TypedDict):
    discussion: Annotated[list[str], operator.add]
    round: int
    topic: str
    context: str
    lock: str
    # 主持人上一轮点名的判据缺项（#402）：只有创意圆桌会写它，其他圆桌恒为空串。
    focus: str


def build_roundtable(model: BaseChatModel, participants: list[str], max_rounds: int,
                     *, quality_gate: bool = False):
    """构造有界圆桌子图。participants 为角色 key 列表（按发言顺序）。

    ``quality_gate`` 只给创意圆桌开（#402）：三方 persona 带判据句、主持人按同一份
    判据清单核对锁定决策。默认关闭，镜头评审与身份圆桌的提示词逐字不变。
    """

    def make_speaker(role: str):
        persona = DISCUSSION_PERSONAS.get(role, f"你是{role}。")
        criteria_sentence = PERSONA_CRITERIA.get(role)
        if criteria_sentence:
            persona = (
                f"{persona}\n{criteria_sentence}"
                "表态时必须点名引用判据清单里与你领域相关的条目（格式「判据·<名>」），"
                "并说明通过还是缺项。"
            )

        def speak(state: RoundTableState) -> dict:
            past = "\n".join(state.get("discussion") or [])
            # 上一轮缺项只在创意圆桌的续轮里出现：透给发言者，下一轮才能补上
            # 主持人点名的判据（#402）。其他圆桌 focus 为空，拼出的提示词与改动前
            # 逐字相同（空分支沿用原来的两个换行）。
            focus = state.get("focus") or ""
            focus_line = (f"\n\n主持人点名的判据缺项：{focus}；本轮优先补齐。\n"
                          if focus else "\n\n")
            msgs = [
                SystemMessage(
                    content=(
                        f"{persona}\n你正参与圆桌讨论「{state['topic']}」。"
                        "请简短直接表态，给可执行的结论、质疑或修改建议，不要复述背景，100 字以内。"
                    )
                ),
                HumanMessage(
                    content=(
                        f"背景：{state['context']}\n\n已发言：\n{past or '（尚未有人发言）'}"
                        f"{focus_line}"
                        f"现在轮到你（{role}）发言："
                    )
                ),
            ]
            reply = _invoke(f"{ROUNDTABLE_ROLE_PREFIX}_{role}", model, msgs)
            return {"discussion": [f"{role}：{reply}"]}

        return speak

    def moderate(state: RoundTableState) -> dict:
        past = "\n".join(state.get("discussion") or [])
        current_round = state.get("round", 1)
        forced = current_round >= max_rounds
        checklist = (
            "\n\n判据清单（锁定决策必须逐项核对，并在末尾附一节「"
            f"{AUDIT_HEADER}」）：\n{render_checklist()}\n"
            "· 有判据没结论时：未到最后一轮只输出一行「继续」并点名缺哪几项；"
            "最后一轮必须在核对段里点名缺项，不许省略。"
            if quality_gate else ""
        )
        sys = (
            "你是圆桌主持人。判断讨论是否已达共识：\n"
            "· 若已共识 → 直接输出最终「锁定决策」（一段结构化结论，含任务类型/方向/关键决定）。\n"
            "· 若未共识 → 只输出一行「继续」，并指出下一轮要聚焦的分歧点。"
            if not forced else
            "你是圆桌主持人。这是最后一轮，请忽略分歧，直接把讨论收束成最终「锁定决策」（一段结构化结论）。"
        ) + checklist
        msgs = [
            SystemMessage(content=sys),
            HumanMessage(content=f"议题：{state['topic']}\n讨论记录：\n{past}\n\n你的判断："),
        ]
        reply = _invoke(f"{ROUNDTABLE_ROLE_PREFIX}_moderator", model, msgs).strip()

        if reply.startswith(_CONTINUE):
            if forced:
                # 最后一轮仍"继续"→ 强制再收束一次
                msgs2 = [
                    SystemMessage(content=(
                        "请直接把上面的讨论收束成最终「锁定决策」，不要再说继续。"
                        + (f"\n锁定决策末尾必须附「{AUDIT_HEADER}」一节，逐项点名："
                           "、".join(criterion.label for criterion in CRITERIA) + "。"
                           if quality_gate else "")
                    )),
                    HumanMessage(content=f"议题：{state['topic']}\n讨论记录：\n{past}"),
                ]
                reply = _invoke(f"{ROUNDTABLE_ROLE_PREFIX}_moderator", model, msgs2).strip()
            else:
                return {"lock": "", "round": current_round + 1}

        if not reply:
            # 兜底：模型返回空 → 用最后一条讨论发言作决策，避免空 lock 流入下游
            reply = past.strip().splitlines()[-1] if past.strip() else "（讨论未产出结论）"

        if quality_gate:
            missing = missing_criteria(reply)
            if missing and not forced:
                # 缺项不静默放行（#402）：续轮，并把缺的判据名透给下一轮发言者。
                return {"lock": "", "round": current_round + 1,
                        "focus": "、".join(missing)}
            # 最后一轮缺项→点名写进核对段；全项覆盖时也补一段核对结果，
            # 让「锁定决策文本含判据核对结果」有确定形态（AC 的最高缝）。
            reply = (f"{reply.rstrip()}\n\n{render_audit(reply)}" if missing
                     else ensure_audit(reply))
        return {"lock": reply, "round": current_round + 1}

    g = StateGraph(RoundTableState)
    # 先判空再取首个参与者（#333）：顺序写反时空清单先抛 IndexError，紧跟的业务错误
    # 永不执行，注释还写着「调用方已经拦了」——一句谎报把真实缺口藏了起来。原子图
    # 装配参数错属配置错，故用 ``ConfigError``（仍是 ValueError，存量处理器不受影响）。
    if not participants:
        raise ConfigError("圆桌至少需要一个参与者")
    first = participants[0]
    prev: str | None = None
    for role in participants:
        g.add_node(f"speak_{role}", make_speaker(role))
        if prev is None:
            g.add_edge(START, f"speak_{role}")
        else:
            g.add_edge(prev, f"speak_{role}")
        prev = f"speak_{role}"

    g.add_node("moderator", moderate)
    # 用 participants[-1] 而不是循环里攒的 prev：后者的类型是 str | None，
    # 而空清单在上面已经拦过，这里就是最后一位发言者。
    g.add_edge(f"speak_{participants[-1]}", "moderator")

    def route(state: RoundTableState) -> str:
        if not state.get("lock") and state.get("round", 1) <= max_rounds:
            return f"speak_{first}"
        return END

    g.add_conditional_edges("moderator", route, {f"speak_{first}": f"speak_{first}", END: END})
    return g.compile()
