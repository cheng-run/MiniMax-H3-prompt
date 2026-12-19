"""阶段二墓碑删净与向导文案退役守卫（#436 / 父 spec #414 / ADR 0045）。

为什么需要它：#410 删整片先写再拆出口后只剩墓碑存根 ``run_stage2`` 与孤儿
断点模块 ``stage2_checkpoint``，向导用户可见面还留着「阶段 1／阶段 2／两阶段」
笼统字样与已删 ``finalize`` 节点标签；#435 删净旧链/圆桌后这些残面没有机检，
绿一直绿到收尾。本文件把「墓碑符号已删净、向导字符串面零禁字」变成秒级
结构判据，复活即红；每条断言都有 ``scripts/mutation_check.py`` 里 #436 段的
专属变异钉住复活形态。

判据口径（与 ``test_retired_symbol_guard.py`` 同族取舍，向导面从严）：
- 墓碑符号面：``run_stage2`` 在 ``src/`` 与 ``tests/`` 的 NAME 面只许在墓碑断言
  文件 ``TOMBSTONE_TESTS`` 里以「断言缺席」形态出现；``stage2_checkpoint``
  模块已删，import 它必须 ``ImportError``。
- 向导文案面：``src/minimax_h3_prompt/ui/wizard*.py`` 与 ``main.py`` 的 STRING
  token（用户可见面 + docstring——docstring 同样是给人读的出口）不得含禁字串：
  已删节点名（``finalize``/``storyboard``/``roundtable`` 与两个已删角色）、
  阶段笼统字样（「阶段一/阶段二/阶段 1/阶段 2/两阶段」与无空格形）、整片组装
  与 ``run_stage2`` 字面。注释面（COMMENT token）放行：历史叙述里的「阶段 2」
  是删除来历留痕，扫它只会恒红；真用户面走 STRING，照样iss命中。
- ``NODE_LABELS`` 是展示侧节点表唯一真源（``report_node`` 读者）：标签键必须
  能在节点清单（``node_manifest``）里找到，已删 ``finalize`` 不许回流。
- 旧整片登记常量退役守卫（#437）：``ARTIFACT_VIDEO_PROMPT`` /
  ``ARTIFACT_SUMMARY_MARKDOWN`` / ``ARTIFACT_SUMMARY_JSON`` 三常量保留在册
  只作旧会话 legacy 兼容读（清单列得出、content 读得到，见 #443 标注），但
  不许再有当前生产者——``register_artifact`` / ``write_text_artifact`` 调用方
  命中任一即复活整片出口。

"""
from __future__ import annotations

import ast
import importlib
import io
import re
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src" / "minimax_h3_prompt"

# 向导字符串面禁字串：已删节点/角色名 + 阶段笼统字样（#436 文案同步面）。
_WIZARD_BANNED: tuple[str, ...] = (
    "阶段一", "阶段二", "阶段 1", "阶段 2", "阶段1", "阶段2", "两阶段",
    "finalize", "终检收尾", "storyboard", "roundtable", "圆桌",
    "sound_designer", "composer", "prompt_engineer", "整片组装", "run_stage2",
)

# 墓碑断言文件：run_stage2 只许在这里以「断言缺席」形态出现（与
# test_retired_symbol_guard.TOMBSTONE_TESTS 同一名单口径，加文件＝开后门）。
_TOMBSTONE_TESTS: frozenset[str] = frozenset({
    "tests/test_state_single_sided_fields.py",
    "tests/test_mainstream_whole_film_retired_410.py",
    "tests/test_mainstream_roundtable_sound_retired_409.py",
    "tests/test_frame_sanity.py",
    "tests/test_mainstream_pipeline_406.py",
    "tests/test_ref_route_prompts.py",
    "tests/test_cost_accounting.py",
})

_SELF_TEST = "tests/test_tombstone_retired_436.py"

# 旧整片登记三常量（#437）：保留只保旧会话 legacy 兼容读（清单与 content），生产者面零命中（#443 仍保留）。
_RETIRED_ARTIFACT_CONSTANTS: tuple[str, ...] = (
    "ARTIFACT_VIDEO_PROMPT",
    "ARTIFACT_SUMMARY_MARKDOWN",
    "ARTIFACT_SUMMARY_JSON",
)
# 登盘口只有一个生产面：store 的两个入口，写盘与登记都从这里走（#437）。
_PRODUCER_METHODS = frozenset({"register_artifact", "write_text_artifact"})


def _producer_hits(relative: str, text: str) -> list[str]:
    """本文件登盘调用方命中退役产物的清单：解析 AST 调用节点，只看两个登盘口。

    名字经调用实参的 NAME 面命中（常量名或其字面值）；字符串字面量里的提及与
    注释、docstring 放行——找的是「谁真登记了这件产物」，不是「谁提过这件产物」。
    """
    lines = text.splitlines()
    needles = set(_RETIRED_ARTIFACT_CONSTANTS)
    from minimax_h3_prompt.workbench_store import (
        ARTIFACT_SUMMARY_JSON,
        ARTIFACT_SUMMARY_MARKDOWN,
        ARTIFACT_VIDEO_PROMPT,
    )

    needles.update({ARTIFACT_VIDEO_PROMPT, ARTIFACT_SUMMARY_MARKDOWN,
                    ARTIFACT_SUMMARY_JSON})
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [
            f"{relative}:{no} [生产者扫失败回退] {line.strip()[:90]}"
            for no, line in enumerate(lines, 1)
            if any(needle in line for needle in needles)
        ]
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = ""
        if isinstance(func, ast.Attribute):
            called = func.attr
        elif isinstance(func, ast.Name):
            called = func.id
        if called not in _PRODUCER_METHODS:
            continue
        for arg in node.args:
            hit = ""
            if isinstance(arg, ast.Name) and arg.id in needles:
                hit = arg.id
            elif isinstance(arg, ast.Constant) and arg.value in needles:
                hit = str(arg.value)
            if hit:
                out.append(
                    f"{relative}:{arg.lineno} [{hit} via {called}] "
                    f"{lines[arg.lineno - 1].strip()[:90]}")
    return out


def _string_hits(relative: str, text: str) -> list[str]:
    """本文件 STRING 面禁字命中清单：逐 STRING token 串查禁字子串。"""
    lines = text.splitlines()
    out: list[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        for no, line in enumerate(lines, 1):
            for banned in _WIZARD_BANNED:
                if banned in line:
                    out.append(f"{relative}:{no} [{banned}] {line.strip()[:90]}")
        return out
    for tok in tokens:
        if tok.type == tokenize.STRING:
            for banned in _WIZARD_BANNED:
                if banned in tok.string:
                    no = tok.start[0]
                    out.append(f"{relative}:{no} [{banned}] {lines[no - 1].strip()[:90]}")
    return out


def _name_hits(relative: str, text: str, symbol: str) -> list[str]:
    """本文件 NAME 面精确标识符命中清单（字符串字面量里的提及放行）。"""
    lines = text.splitlines()
    out: list[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(symbol) + r"(?![A-Za-z0-9_])")
        for no, line in enumerate(lines, 1):
            if pat.search(line):
                out.append(f"{relative}:{no} [{symbol}] {line.strip()[:90]}")
        return out
    for tok in tokens:
        if tok.type == tokenize.NAME and tok.string == symbol:
            no = tok.start[0]
            out.append(f"{relative}:{no} [{symbol}] {lines[no - 1].strip()[:90]}")
    return out


def test_stage2_tombstone_symbols_stay_deleted() -> None:
    """整片出口存根与断点孤儿模块已删净：run_stage2 缺席、stage2_checkpoint 不可 import。"""
    from minimax_h3_prompt.graph import pipeline

    assert _WIZARD_BANNED, "禁字表清空＝守卫被关（变异存活面）——不许静默放行"
    assert not hasattr(pipeline, "run_stage2"), \
        "run_stage2 存根复活（#436 已删净）——整片先写再拆出口不许回来"
    with pytest.raises(ImportError, match="stage2_checkpoint"):
        importlib.import_module("minimax_h3_prompt.stage2_checkpoint")


def test_run_stage2_name_only_in_tombstone_tests() -> None:
    """run_stage2 的 NAME 引用只许在墓碑断言文件里，src/ 与其余 tests/ 全面缺席。"""
    bad: list[str] = []
    for base in ("src", "tests"):
        for path in sorted((ROOT / base).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if base == "tests" and (relative in _TOMBSTONE_TESTS or relative == _SELF_TEST):
                continue
            bad += _name_hits(relative, path.read_text(encoding="utf-8", errors="replace"),
                              "run_stage2")
    assert not bad, (
        "run_stage2 在墓碑文件之外被引用（存根复活或残接线）：\n  "
        + "\n  ".join(bad)
        + "\n改法：生产接线走统一链现行接缝；墓碑断言进既有 TOMBSTONE_TESTS 文件。")


def test_wizard_visible_strings_have_no_banned_words() -> None:
    """向导用户可见 STRING 面零禁字：已删节点名与阶段笼统字样不得回来（#436）。"""
    bad: list[str] = []
    surfaces = sorted((SRC_DIR / "ui").rglob("wizard*.py")) + [SRC_DIR / "main.py"]
    assert len(surfaces) >= 3, "向导扫描面过小，守卫可能在空转"
    for path in surfaces:
        relative = path.relative_to(ROOT).as_posix()
        bad += _string_hits(relative, path.read_text(encoding="utf-8", errors="replace"))
    assert not bad, (
        "向导可见面出现已删节点名/阶段笼统字样：\n  " + "\n  ".join(bad)
        + "\n改法：文案切到统一链口径（_MAIN_STREAM_STAGE1_CHAIN / 两卡 / 节点清单），"
        "历史来历写进注释（COMMENT 面放行）不要留在字符串里。")


def test_node_labels_have_no_retired_entries() -> None:
    """NODE_LABELS 只许现行节点：已删 finalize 缺席，且每个标签键都能在清单里找到。"""
    from minimax_h3_prompt.node_manifest import build_node_manifest
    from minimax_h3_prompt.ui.wizard_display import NODE_LABELS

    assert "finalize" not in NODE_LABELS, "finalize 标签复活（#436 已摘）"
    manifest_codes = {spec.code for spec in build_node_manifest()}
    orphans = sorted(set(NODE_LABELS) - manifest_codes)
    assert not orphans, f"NODE_LABELS 里的键不在节点清单中（死标签面）：{orphans}"


def test_retired_artifact_constants_have_no_current_producer() -> None:
    """三退役常量保留只作 legacy 兼容读、不许再被登盘口登记（#437；#443 保留负向守卫）。

    扫描面是 ``src/`` 全部 ``*.py`` 的 AST 调用节点，命中形态为
    ``register_artifact`` / ``write_text_artifact`` 的实参出现三常量任一名字面
    或其值字面。登记表本身（``_FIXED_ARTIFACT_SPECS``）、前端名字派生与本文件
    的常量名提及都不算生产者——守的是「别再产整片」，不是「别再提这件旧产物」。
    """
    bad: list[str] = []
    scanned = 0
    for path in sorted(SRC_DIR.rglob("*.py")):
        scanned += 1
        relative = path.relative_to(ROOT).as_posix()
        bad += _producer_hits(
            relative, path.read_text(encoding="utf-8", errors="replace"))
    assert scanned >= 20, "生产者扫描面过小，守卫可能在空转"
    assert not bad, (
        "退役整片产物被重新登记（生产者面复活）：\n  " + "\n  ".join(bad)
        + "\n改法：新主干只产逐镜词与段文件；三常量保留只作旧会话兼容读，"
        "不许再有当前生产者（#437）。")


def test_string_scan_detects_a_planted_banned_word(tmp_path: Path) -> None:
    """自检：种一个禁字进 STRING，扫描必须报红——防「扫描器坏了也不红」的永假绿。"""
    dirty = tmp_path / "src" / "bad.py"
    dirty.parent.mkdir(parents=True)
    dirty.write_text('X = "请提交图片（阶段 2）"\n', encoding="utf-8")
    bad = _string_hits("src/bad.py", dirty.read_text(encoding="utf-8"))
    assert len(bad) == 1, bad
    clean = 'X = "请提交图片，收尾交付前确认"\n# 阶段 2 的历史叙述放行\n'
    assert _string_hits("src/bad.py", clean) == []


def test_producer_scan_detects_a_planted_retired_registration(tmp_path: Path) -> None:
    """自检：登记调用里种一个退役常量，生产者扫描必须报红（#437）。

    两形态都要咬：常量名形态与字面值形态。只种其一的扫描器若对另一形态失明，
    复活面就能绕过去——自检把两条路都走一遍，防「扫描器对一种写法瞎了」。
    """
    dirty = tmp_path / "bad.py"
    dirty.write_text(
        "def f(store, session_id, job_id):\n"
        "    store.register_artifact(session_id, ARTIFACT_VIDEO_PROMPT, job_id=job_id)\n",
        encoding="utf-8")
    bad = _producer_hits("src/bad.py", dirty.read_text(encoding="utf-8"))
    assert len(bad) == 1 and "ARTIFACT_VIDEO_PROMPT" in bad[0], bad

    literal = tmp_path / "bad2.py"
    literal.write_text(
        "def g(store, session_id):\n"
        "    store.write_text_artifact(session_id, 'video-prompt.md', 'x')\n",
        encoding="utf-8")
    bad2 = _producer_hits("src/bad2.py", literal.read_text(encoding="utf-8"))
    assert len(bad2) == 1 and "video-prompt.md" in bad2[0], bad2

    clean = tmp_path / "good.py"
    clean.write_text(
        "def h(store, session_id):\n"
        "    store.write_text_artifact(session_id, 'script.md', 'x')\n",
        encoding="utf-8")
    assert _producer_hits("src/good.py", clean.read_text(encoding="utf-8")) == []


def test_this_guard_itself_is_in_the_fast_tier() -> None:
    """守卫自己也得挂快档：漏挂就退化成全量才跑到（与 test_retired_symbol_guard 同族）。"""
    check = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert _SELF_TEST in check, (
        f"{_SELF_TEST} 自身必须进 scripts/check.sh 的 FAST_TESTS")
