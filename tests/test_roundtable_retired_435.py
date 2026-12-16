"""圆桌子图本体退役守卫（#435 / spec #414 收口 A / ADR 0045 决定 3）。

为什么要有这条守卫：三场圆桌的链位已随 #409 摘除，但子图本体
（``graph.roundtable``）一直留着，仅剩两份直调守卫消费。#435 按删除面五件套
一次删净本体与两份守卫；本文件钉「复活即红」——子图模块文件不许回来、
``build_roundtable`` 等本体符号不许在 ``src/`` 以 NAME 形态出现、判据模块的
圆桌专属导出（``PERSONA_CRITERIA`` 等）不许复活。

扫描面取 tokenize 的 NAME token（真引用），字符串字面量与注释里的叙述放行
（与 ``test_retired_symbol_guard`` 同口径）；本文件自身列在豁免内，因为判据
字面量是数据不是残引用。

状态字段与配置键面（五件套③④）：圆桌子图无自有持久化状态键（``RoundTableState``
是子图内部 TypedDict，随本体一并删除）；其配置键 ``roundtable_max_rounds``
的已知表收口已于 #409 完成，yaml 死键属基线缺陷另案处置（#435 不动它）。
"""
from __future__ import annotations

import io
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF_TEST = "tests/test_roundtable_retired_435.py"

_BODY_FILE = "src/minimax_h3_prompt/graph/roundtable.py"

# 本体符号：复活任一即红（模块文件、构造工厂、发言人表、主持人语义的状态类型）。
_RETIRED_SYMBOLS = frozenset({
    "build_roundtable", "RoundTableState", "DISCUSSION_PERSONAS",
    "ROUNDTABLE_ROLE_PREFIX",
})

# 判据模块的圆桌专属导出（#435 瘦身删除）：导演阐述单消费方的
# ``CRITERIA``/``render_checklist`` 不在此列。
_RETIRED_CRITERIA_EXPORTS = frozenset({
    "PERSONA_CRITERIA", "missing_criteria", "render_audit", "ensure_audit",
    "AUDIT_HEADER",
})


def _name_tokens(text: str) -> set[str]:
    try:
        return {
            tok.string
            for tok in tokenize.generate_tokens(io.StringIO(text).readline)
            if tok.type == tokenize.NAME
        }
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return set(text.split())


def test_roundtable_module_file_does_not_return() -> None:
    """子图本体文件不许复活（#435）：文件在即本体在。"""
    assert not (ROOT / _BODY_FILE).exists(), (
        f"{_BODY_FILE} 复活＝圆桌子图本体回来——替代面是导演阐述前置与 "
        "QC 三门人终审（ADR 0045 决定 3），不许再立第二条评审路")


def test_no_roundtable_body_symbol_in_src() -> None:
    """本体符号不许以 NAME 形态出现在 src/（真引用面；字符串叙述放行）。"""
    bad: list[str] = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        names = _name_tokens(path.read_text(encoding="utf-8", errors="replace"))
        hit = names & _RETIRED_SYMBOLS
        if hit:
            bad.append(f"{path.relative_to(ROOT).as_posix()}: {sorted(hit)}")
    assert not bad, "圆桌本体符号复活：\n  " + "\n  ".join(bad)


def test_quality_criteria_roundtable_exports_stay_deleted() -> None:
    """判据模块的圆桌专属导出不许复活；真源两符号必须在（防整模块被搬走）。"""
    from minimax_h3_prompt import quality_criteria as qc

    present = {name for name in _RETIRED_CRITERIA_EXPORTS if hasattr(qc, name)}
    assert not present, f"圆桌专属导出复活：{sorted(present)}（#435 瘦身面）"
    assert qc.CRITERIA and callable(qc.render_checklist), \
        "判据真源被搬走＝导演阐述占位符断链（保留面）"


def test_this_guard_itself_is_in_the_fast_tier() -> None:
    """守卫自己也得挂快档：漏挂就退化成全量才跑到（与 retired_symbol_guard 同纪律）。"""
    check = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert SELF_TEST in check, (
        f"{SELF_TEST} 自身必须进 scripts/check.sh 的 FAST_TESTS")
    assert SELF_TEST != "tests/test_roundtable.py", "自检定位漂移"
