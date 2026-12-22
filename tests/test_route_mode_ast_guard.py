"""工作台活跃源码的裸路线模式比较 AST 守卫（#464，父规格 #455）。

为什么要有这条守卫：能力描述符（route_capabilities）把路线能力收成一张表之后，
行为等价回归在迁移前也能全绿，抓不住日后某处又写回 ``if mode == "ref"``。守卫按
AST 扫工作台活跃源码，禁止比较的一方是原始路线模式字段、另一方是路线词字面量；
明确豁免的冻结旧 CLI 与导演台内部策略不报。豁免清单和只许减少的基线都显式列在
``scripts/route_mode_guard.py``，且跳过/未安装不能冒充 PASS。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import route_mode_guard as guard  # noqa: E402

# 规格字面（#455 路线矩阵）：独立于实现常量，钉住「路线词从能力表派生且覆盖全量」。
_SPEC_ROUTE_WORDS = frozenset(("base", "ref", "director", "t2v", "i2v", "fl2v", "r2v"))

_ACTIVE = "src/minimax_h3_prompt/api/jobs.py"
_DIRECTOR = "src/minimax_h3_prompt/director/prompts.py"
_WIZARD = "src/minimax_h3_prompt/ui/wizard.py"
_OLD_CLI = "src/minimax_h3_prompt/main.py"
_TOPIC = "src/minimax_h3_prompt/topic_generation.py"
_BRIEF = "src/minimax_h3_prompt/brief_parser.py"
_TABLE = "src/minimax_h3_prompt/route_capabilities.py"


def _write(tmp_root: Path, relative: str, source: str) -> None:
    path = tmp_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


@pytest.mark.parametrize(("source", "expected_line"), [
    ('if mode == "ref":\n    pass\n', 1),
    ('if director_mode != "t2v":\n    pass\n', 1),
    ('if mode == "base" or total_s > 24:\n    pass\n', 1),
    ('x = payload.mode in ("ref", "director")\n', 1),
    (
        'flag = bool(brief is not None\n'
        '    and str(getattr(brief, "director_mode", "") or "") == "t2v")\n',
        2,
    ),
    ('if (plan.mode or "").strip().lower() == "R2V":\n    pass\n', 1),
    ('x = mode in {"base", "ref"}\n', 1),
    ('x = bool(mode) is True and mode == "ref"\n', 1),
], ids=[
    "bare-name-ref", "director-mode", "long-or", "membership-tuple",
    "getattr-nested", "wrapped-upper", "membership-set", "bool-wrapped",
])
def test_scanner_reports_bare_route_mode_comparisons(
        source: str, expected_line: int) -> None:
    hits = guard.bare_route_mode_comparisons(source)
    assert [line for line, _expr in hits] == [expected_line], hits


@pytest.mark.parametrize("source", [
    'if family == "ref":\n    pass\n',
    'if _segment_prompt_family(mode) == "ref":\n    pass\n',
    'if cap.post_stage1_flow != "director_stage2_pack":\n    pass\n',
    'if payload.variant != "FL2VA":\n    pass\n',
    'if capability.mode not in modes:\n    pass\n',
    'if img.mode not in ("RGB", "L"):\n    pass\n',
    'if route.mode == "not-a-route":\n    pass\n',
    '# mode == "ref"\n"""mode == "ref" 只是文档叙述"""\n',
    'if capability.director_mode not in allowed:\n    pass\n',
], ids=[
    "family-compare", "prompt-family-call", "flow-descriptor", "variant-check",
    "mode-not-in-runtime-list", "image-mode", "non-route-word", "comments-only",
    "director-mode-list-membership",
])
def test_scanner_does_not_flag_descriptor_or_non_route_checks(source: str) -> None:
    assert guard.bare_route_mode_comparisons(source) == []


def test_scanned_route_words_come_from_capability_table() -> None:
    """守卫的路线词必须从能力表唯一真源派生并覆盖全部规格路线（缩表/漏词即红）。"""
    derived = set(guard.route_words())
    assert derived == set(_SPEC_ROUTE_WORDS), derived
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "minimax_h3_prompt.route_capabilities"
        for node in ast.walk(ast.parse(
            (ROOT / "scripts" / "route_mode_guard.py").read_text(encoding="utf-8"))))

# ---- 豁免、基线与跳过语义（#464）----

_EXEMPT_SAMPLES = (
    _OLD_CLI, _TOPIC, _WIZARD, _DIRECTOR, _TABLE,
)


def _seed_exempt_files(root: Path) -> None:
    """在临时仓库里给每类路径豁免放一条裸比较：豁免必须显式不报且清单可见。"""
    for relative in _EXEMPT_SAMPLES:
        _write(root, relative, 'def legacy(mode):\n    return mode == "ref"\n')
    # 符号豁免指向的文件也必须存在，否则其余用例会被「过期符号豁免」误判成 FAIL。
    _seed_brief_parser(root)


def _seed_brief_parser(root: Path, *, active_bare: bool = False) -> None:
    """brief_parser 只做符号级豁免：旧 CLI 解析函数内的裸比较放行，函数外照扫。

    为什么不能整份文件豁免（#464 复审）：兼容委托层 ``is_ref_mode`` 等函数也在
    同一文件里，整文件豁免会让日后委托层重新写回 ``.mode == "ref"`` 从守卫底下
    静默溜走；所以这里种两条，``active_bare`` 打开时函数外那条必须被报出来。
    """
    body = (
        'def parse_brief_text(text):\n'
        '    brief = make_brief(text)\n'
        '    return brief.mode == "base"  # 旧 CLI 入口的既有裸比较\n'
        '\n'
        'def is_ref_mode(mode):\n'
        + ('    return mode == "ref"\n' if active_bare
           else '    return bool(mode)\n')
    )
    _write(root, _BRIEF, body)


def test_exemption_list_is_explicit_and_classified() -> None:
    """冻结旧 CLI、导演台内部策略、能力表本体必须显式列在豁免表；brief_parser 只按符号豁免。"""
    assert set(guard.EXEMPTIONS) == {
        _OLD_CLI,
        _TOPIC,
        "src/minimax_h3_prompt/ui/",
        "src/minimax_h3_prompt/director/",
        _TABLE,
    }
    # #464 复审：brief_parser 不得整份文件豁免（兼容委托仍在活跃面），只豁免旧 CLI 解析符号。
    assert _BRIEF not in guard.EXEMPTIONS
    assert all(reason.strip() for reason in guard.EXEMPTIONS.values())
    assert "旧 CLI" in guard.EXEMPTIONS[_OLD_CLI]
    assert "旧 CLI" in guard.EXEMPTIONS[_TOPIC]
    assert "旧向导" in guard.EXEMPTIONS["src/minimax_h3_prompt/ui/"]
    assert "导演台" in guard.EXEMPTIONS["src/minimax_h3_prompt/director/"]
    assert "能力表" in guard.EXEMPTIONS[_TABLE]
    assert set(guard.SYMBOL_EXEMPTIONS) == {_BRIEF}
    assert set(guard.SYMBOL_EXEMPTIONS[_BRIEF]) == {"parse_brief_text"}
    brief_reason = guard.SYMBOL_EXEMPTIONS[_BRIEF]["parse_brief_text"]
    assert "旧 CLI" in brief_reason
    assert "解析" in brief_reason


def test_exempt_paths_are_not_reported(tmp_path: Path) -> None:
    _seed_exempt_files(tmp_path)
    _seed_brief_parser(tmp_path)
    _write(tmp_path, _ACTIVE, 'x = cap.post_stage1_flow\n')
    report = guard.run_guard(tmp_path)
    assert report.passed, report
    assert report.findings == ()
    assert set(report.exempt_files) == set(_EXEMPT_SAMPLES)
    text = guard.format_report(report)
    for key, reason in guard.EXEMPTIONS.items():
        assert key in text
        assert reason in text
    for path, symbols in guard.SYMBOL_EXEMPTIONS.items():
        for symbol, reason in symbols.items():
            assert f"{path}::{symbol}" in text
            assert reason in text


def test_brief_parser_symbol_exemption_only_skips_that_symbol(tmp_path: Path) -> None:
    """符号豁免只放行函数体内的旧比较；同一文件里的兼容委托重新长回裸比较必须报红。"""
    _seed_exempt_files(tmp_path)
    _seed_brief_parser(tmp_path, active_bare=True)
    _write(tmp_path, _ACTIVE, 'x = 1\n')
    report = guard.run_guard(tmp_path)
    assert report.status == "FAIL"
    assert not report.passed
    assert [(f.path, f.lineno) for f in report.findings] == [(_BRIEF, 6)]
    assert _BRIEF not in report.exempt_files

    # 旧 CLI 函数内的比较仍被跳过（同一个报告里能读出符号豁免本身）。
    _write(tmp_path, _ACTIVE, 'x = 2\n')
    _seed_brief_parser(tmp_path, active_bare=False)
    clean_report = guard.run_guard(tmp_path)
    assert clean_report.findings == ()


def test_stale_symbol_exemption_is_reported(tmp_path: Path) -> None:
    """符号豁免指向的函数改名/删掉后必须报过期，不能变成永久后门。"""
    _seed_exempt_files(tmp_path)
    _write(tmp_path, _BRIEF, 'def other(mode):\n    return bool(mode)\n')
    _write(tmp_path, _ACTIVE, 'x = 1\n')
    report = guard.run_guard(tmp_path)
    assert report.status == "FAIL"
    assert any("parse_brief_text" in issue for issue in report.exemption_issues), report


def test_active_injection_is_reported(tmp_path: Path) -> None:
    _seed_exempt_files(tmp_path)
    _write(tmp_path, _ACTIVE, 'def route(mode):\n    if mode == "ref":\n        return 1\n')
    report = guard.run_guard(tmp_path)
    assert report.status == "FAIL"
    assert not report.passed
    assert [(f.path, f.lineno) for f in report.findings] == [(_ACTIVE, 2)]
    assert "mode == 'ref'" in report.findings[0].expression
    assert any("新增" in issue for issue in report.baseline_issues)
    text = guard.format_report(report)
    assert "FAIL" in text and _ACTIVE in text


def test_baseline_is_zero_and_adding_an_entry_fails(tmp_path: Path) -> None:
    """四张后端迁移票落地后基线为零；新增基线条目不能把新裸比较洗白。"""
    _seed_exempt_files(tmp_path)
    _write(tmp_path, _ACTIVE, 'def route(mode):\n    return mode == "ref"\n')
    assert guard.BASELINE == {}
    assert guard.BASELINE_MAX_TOTAL == 0

    report = guard.run_guard(tmp_path, baseline={_ACTIVE: 1})
    assert report.status == "FAIL"
    assert not report.passed
    assert any("只许减少不许增加" in issue for issue in report.baseline_issues), report

    # 机制本身：基线存在期间，相等放行、变多报新增、变少报过期必须收紧基线。
    findings = (guard.Finding(_ACTIVE, 1, "mode == 'ref'"),)
    assert guard.baseline_problems(findings, {_ACTIVE: 1}, max_total=0)
    assert guard.baseline_problems(findings, {_ACTIVE: 1}, max_total=1) == []
    grown = guard.baseline_problems(
        (*findings, guard.Finding(_ACTIVE, 9, "mode == 'base'")),
        {_ACTIVE: 1}, max_total=1)
    assert any("新增" in issue for issue in grown), grown
    stale = guard.baseline_problems(findings, {_ACTIVE: 2}, max_total=2)
    assert any("过期" in issue for issue in stale), stale


def test_missing_source_is_explicitly_skipped_not_pass(tmp_path: Path) -> None:
    """源码目录缺失（未安装）必须显式标跳过且不算 PASS。"""
    report = guard.run_guard(tmp_path)
    assert report.status == "SKIPPED"
    assert not report.passed
    assert report.scanned_files == 0
    text = guard.format_report(report)
    assert "跳过" in text and "未安装" in text
    assert "PASS" not in text
    assert guard.main(["--root", str(tmp_path)]) != 0


def test_empty_source_package_is_explicitly_skipped_not_pass(tmp_path: Path) -> None:
    """目录在但一个源码文件都没有＝未安装/空安装，同样不算 PASS。"""
    (tmp_path / guard.SRC_REL).mkdir(parents=True)
    report = guard.run_guard(tmp_path)
    assert report.status == "SKIPPED"
    assert not report.passed
    text = guard.format_report(report)
    assert "跳过" in text and "未安装" in text
    assert "PASS" not in text


def test_parse_failure_is_fail_not_skip(tmp_path: Path) -> None:
    """坏语法不能被当成「跳过」吞掉：解析错误必须显式 FAIL。"""
    _write(tmp_path, _ACTIVE, 'def broken(:\n')
    report = guard.run_guard(tmp_path, exemptions={})
    assert report.status == "FAIL"
    assert not report.passed
    assert report.parse_issues
    assert any(_ACTIVE in issue for issue in report.parse_issues)


def test_stale_exemption_entry_is_reported(tmp_path: Path) -> None:
    """豁免目标消失后仍留在清单里必须报出来，防止豁免表悄悄变成后门。"""
    _seed_exempt_files(tmp_path)
    _write(tmp_path, _ACTIVE, 'x = 1\n')
    (tmp_path / _DIRECTOR).unlink()
    report = guard.run_guard(tmp_path)
    assert report.status == "FAIL"
    assert any("director/" in issue for issue in report.exemption_issues)


def test_active_source_has_no_new_bare_route_mode_comparisons() -> None:
    """真实扫描：活跃源码基线必须清零且扫描非空；注入裸比较（变异）时本条红。"""
    report = guard.run_guard()
    assert report.passed, guard.format_report(report)
    assert report.status == "PASS"
    assert report.findings == ()
    assert sum(guard.BASELINE.values()) == 0
    assert guard.BASELINE_MAX_TOTAL == 0
    assert report.exemption_issues == ()
    assert report.parse_issues == ()
    assert report.scanned_files >= 30, (
        f"只扫描了 {report.scanned_files} 个活跃文件，守卫溯源可能指错了目录")
    # 豁免项在报告里始终可见，即使基线已经为零。
    text = guard.format_report(report)
    assert "豁免清单" in text
    for key, reason in guard.EXEMPTIONS.items():
        assert key in text and reason in text
    assert report.exempt_files
    assert _OLD_CLI in report.exempt_files
    assert _TOPIC in report.exempt_files
    assert _TABLE in report.exempt_files
    # #464 复审：brief_parser 不再整文件豁免，报告里以符号豁免形式可见。
    assert _BRIEF not in report.exempt_files
    symbol_entries = {(path, symbol): reason
                      for path, symbol, reason in report.symbol_exemptions}
    assert (_BRIEF, "parse_brief_text") in symbol_entries
    assert "旧 CLI" in symbol_entries[(_BRIEF, "parse_brief_text")]
    assert f"{_BRIEF}::parse_brief_text" in text
    assert any(path.startswith("src/minimax_h3_prompt/director/")
               for path in report.exempt_files)
    assert any(path.startswith("src/minimax_h3_prompt/ui/")
               for path in report.exempt_files)
