"""编剧「骨架异议清单」块的解析（#401）。

编剧在分场剧本末尾附一个机器可读块：

    ```skeleton-objections
    {"objections": [{"scene": "第一场", "problem": "缺动机", "source": "导演阐述"}]}
    ```

与资产清单块（``asset_manifest``）**正相反**：这一份是**留痕不是硬依赖**——块缺失、
坏 JSON 或坏形状都不报错、不重问、不触发回滚（票面 AC2「不触发回滚重跑」，自动回滚
回路 Q17b 暂缓）。解析失败时整块仍从正文里摘掉：围栏和 JSON 漏进剧本会被下游写段
当设定读，那是比丢一条留痕更糟的污染。
"""
from __future__ import annotations

import json
import re

# 围栏标签：编剧提示词与解析器共用这一个常量。两边各写一份字面量时，改一处只有一边
# 跟着动——模型照新标签回、解析器还找旧标签，异议块被当正文吞掉且不报错
# （CODING_STANDARDS §四：守卫形态从常量派生）。
OBJECTIONS_FENCE = "skeleton-objections"

# 正则从常量派生而非重抄字面量：``re.escape`` 保证标签里的正则元字符不被当通配。
_BLOCK_RE = re.compile(
    r"```" + re.escape(OBJECTIONS_FENCE) + r"[^\n]*\n(.*?)```", re.DOTALL)


def split_objections_reply(reply: str) -> tuple[str, list[dict]]:
    """把编剧回复切成 ``(剧本正文, 异议条目)``；块缺失或不可解析时条目为空表。

    **不抛异常**是刻意的：这份块只供下一轮修订参考，让它成为硬依赖就等于给短题面
    补全又装一道闸——回得差一点整条阶段 1 就退回去（票面 AC2）。
    """
    match = _BLOCK_RE.search(reply)
    if match is None:
        return reply.strip(), []
    # 无论能否解析都先把块从正文摘掉：坏内容漏进剧本比丢一条留痕更糟。
    body = (reply[:match.start()] + reply[match.end():]).strip()
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return body, []
    if not isinstance(payload, dict):
        return body, []
    raw = payload.get("objections")
    if not isinstance(raw, list):
        return body, []
    # 只收 dict 条目：字符串等异形不逐条报错（留痕不是校验），直接丢掉。
    return body, [item for item in raw if isinstance(item, dict)]


def render_objections(entries: list[dict]) -> str:
    """把异议条目渲染成人读清单，落进会话与阶段产物（``script_objections`` 字段）。

    存成字符串而不是 list：``observability.StageSaver`` 只写字符串字段，存 list 会让
    异议在 ``output/stages/screenwriter.txt`` 里**看不见**——票面 AC2 要求「条目可见」。
    """
    lines: list[str] = []
    for item in entries:
        scene = str(item.get("scene") or "").strip()
        problem = str(item.get("problem") or "").strip()
        source = str(item.get("source") or "").strip()
        if not (scene or problem or source):
            continue
        # 三要素缺哪个就省哪个，不写空占位：留痕要读得懂，不是填表。
        head = f"{scene}：" if scene else ""
        tail = f"（来源：{source}）" if source else ""
        lines.append(f"- {head}{problem or '（未写明问题）'}{tail}")
    return "\n".join(lines)


__all__ = ["OBJECTIONS_FENCE", "render_objections", "split_objections_reply"]
