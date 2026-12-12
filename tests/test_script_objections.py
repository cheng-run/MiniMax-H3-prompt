"""编剧「骨架异议清单」块的解析与节点接线（#401）。

票面 AC2：编剧产物附「骨架异议清单」字段——异议条目可见、可被下游消费，且**不触发
回滚重跑**。与资产清单块（``asset_manifest``）相反，这份块是留痕而不是硬依赖：块缺失
或坏形都不报错、不重问。

本文件同时钉住「短题面自补」的接线：补全所需的上游产物（导演阐述、创意锁定）必须真的
出现在编剧节点的请求里，产出里的补全正文与「（来源：…）」标注原样留在 ``script``。
"""
from __future__ import annotations

from minimax_h3_prompt import script_objections as so
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph import nodes

# 短题面：只给标题，没有起步澄清。
SHORT_BRIEF = Brief(mode="base", variant="FL2VA", duration=18.0, plot="一个下午")


def test_splits_entries_and_strips_block_from_script():
    """块被摘出正文，条目原样返回（围栏漏进剧本会被下游写段当设定读）。"""
    reply = (
        "形式：短叙事（18 秒，三场）\n\n"
        "第一场 夜 屋内\n动作：她起身走向窗（来源：补全）\n\n"
        "```skeleton-objections\n"
        '{"objections": [{"scene": "第一场", "problem": "缺事件", "source": "导演阐述"}]}\n'
        "```\n"
    )
    body, entries = so.split_objections_reply(reply)

    assert entries == [{"scene": "第一场", "problem": "缺事件", "source": "导演阐述"}]
    assert so.OBJECTIONS_FENCE not in body, "围栏留在剧本正文里了"
    assert "第一场" in body and "（来源：补全）" in body, "补全正文被块解析误删"


def test_missing_block_is_not_an_error():
    """块缺失不是失败：留痕不是下游硬依赖，不重问、不报错（AC2 不触发回滚）。"""
    body, entries = so.split_objections_reply("形式：单段\n\n正文")
    assert entries == []
    assert body.strip() == "形式：单段\n\n正文"


def test_malformed_block_is_stripped_but_not_raised():
    """坏块不炸，也不许把坏内容漏进剧本正文。"""
    reply = "形式：单段\n\n正文\n```skeleton-objections\nnot json\n```\n"
    body, entries = so.split_objections_reply(reply)
    assert entries == []
    assert "not json" not in body


def test_render_makes_entries_human_readable():
    """落进会话与阶段产物的形态要人读得懂（场景/问题/来源三要素都在）。"""
    text = so.render_objections(
        [{"scene": "第一场", "problem": "缺动机", "source": "创意锁定"}])
    assert "第一场" in text and "缺动机" in text and "创意锁定" in text
    assert so.render_objections([]) == ""


def test_screenwriter_node_keeps_augmented_text_and_stores_objections(monkeypatch):
    """补全正文留在 script，异议单独落 script_objections，且上游产物真的进了请求。"""
    reply = (
        "形式：短叙事（18 秒）\n"
        "第一场 夜 屋内\n动作：她起身走向窗（来源：补全）\n\n"
        "```skeleton-objections\n"
        '{"objections": [{"scene": "第一场", "problem": "缺动机", "source": "创意锁定"}]}\n'
        "```\n"
    )
    seen: list[str] = []
    monkeypatch.setattr(nodes, "run_agent",
                        lambda agent, message: seen.append(message) or reply)

    update = nodes._make_screenwriter_node({"screenwriter": object()})({
        "brief": SHORT_BRIEF,
        "director_brief": "导演补的雨夜",
        "creative_lock": "圆桌锁定母亲生病",
    })

    assert "第一场" in update["script"] and "（来源：补全）" in update["script"]
    assert so.OBJECTIONS_FENCE not in update["script"]
    assert "创意锁定" in update["script_objections"]
    assert "导演补的雨夜" in seen[0] and "圆桌锁定母亲生病" in seen[0], \
        "短题面自补所需的上游产物没进编剧请求"


def test_screenwriter_node_without_block_still_returns_empty_objections(monkeypatch):
    """旧回复/没按格式回：script 原样，异议为空串，不炸。"""
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: "形式：单段\n正文")
    update = nodes._make_screenwriter_node({"screenwriter": object()})({"brief": SHORT_BRIEF})
    assert update["script"].strip() == "形式：单段\n正文"
    assert update["script_objections"] == ""


def test_prior_objections_are_fed_back_on_story_revision(monkeypatch):
    """「供下一轮修订消费」：剧情层重跑时把上一版异议回灌进编剧请求。"""
    seen: list[str] = []
    monkeypatch.setattr(nodes, "run_agent",
                        lambda agent, message: seen.append(message) or "形式：单段\n正文")
    state = {
        "brief": SHORT_BRIEF,
        "script_objections": "- 第一场：缺动机（来源：补全）",
        "setting_revision": {"layer": "story", "text": "把结尾改暖"},
    }
    nodes._make_screenwriter_node({"screenwriter": object()})(state)
    assert "第一场：缺动机" in seen[0], "剧情层重跑没把上一版骨架异议交给编剧"


def test_prior_objections_do_not_leak_into_a_plain_run(monkeypatch):
    """没有剧情层修订时，异议块不凭空进请求（普通重跑请求一个字都不多）。"""
    seen: list[str] = []
    monkeypatch.setattr(nodes, "run_agent",
                        lambda agent, message: seen.append(message) or "形式：单段\n正文")
    nodes._make_screenwriter_node({"screenwriter": object()})({
        "brief": SHORT_BRIEF,
        "script_objections": "- 第一场：缺动机（来源：补全）",
    })
    assert "第一场：缺动机" not in seen[0]
