#!/usr/bin/env python3
"""工作台活跃源码的裸路线模式比较 AST 守卫（#464，父规格 #455）。

能力描述符（``route_capabilities``）收口路线能力之后，迁移期的行为等价回归抓不住
「日后又写回 ``if mode == 'ref'``」：旧行为与新行为在迁移前本来就相同。这里按 AST
逐比较节点检查，凡比较的一方是原始路线模式字段、另一方是路线词字面量就报出来；
冻结旧 CLI、导演台内部策略与能力表本体显式豁免（见 ``EXEMPTIONS``），不做无关的
字符串或文档扫描——注释和 docstring 里提 ``mode == "ref"`` 不误报。

判据也刻意不用「整棵子树提到 mode 字段」那种粗粒度：``segment_planner`` 的
``_segment_prompt_family(mode) == "ref"`` 比的是提示词族不是裸路线值，粗判会在
活跃源码上恒红（#459 的局部探测即属此形态）。只认直接摸原始值的操作数，包装
（``str``/``bool``/去空白/大小写）与 ``getattr(obj, "director_mode", "")`` 照样命中。
"""
from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SRC = ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from minimax_h3_prompt.route_capabilities import DIRECTOR_MODES, ROUTE_MODES  # noqa: E402

# 扫描面相对仓库根：只查工作台所在包，tests/ 与 scripts/ 里的自检样本不在生产面。
SRC_REL = "src/minimax_h3_prompt"

# 显式豁免清单（#464，父规格 #455「守卫与文档」）：被豁免的路径仍出现在报告里，
# 防止冻结旧 CLI 或导演台内部策略被默默当成活跃源码，也防止豁免悄悄扩成后门。
EXEMPTIONS: dict[str, str] = {
    "src/minimax_h3_prompt/main.py": (
        "冻结旧 CLI 入口（#455 豁免清单：旧向导/旧入口不在工作台活跃源码范围）"
    ),
    "src/minimax_h3_prompt/topic_generation.py": (
        "冻结旧 CLI 主题生成（仅 main 与旧向导调用，#455 豁免清单：不属工作台活跃源码）"
    ),
    "src/minimax_h3_prompt/ui/": (
        "冻结旧向导 CLI（questionary 菜单交互层，#455 豁免清单：不属工作台活跃源码）"
    ),
    "src/minimax_h3_prompt/director/": (
        "导演台包内部策略（#455 豁免清单：包内 t2v/i2v/fl2v/r2v 策略自持，"
        "不是工作台路由分流）"
    ),
    "src/minimax_h3_prompt/route_capabilities.py": (
        "能力表本体（#456 唯一真源：fallback 里的 mode/director_mode 比较就是能力定义本身）"
    ),
    "src/minimax_h3_prompt/brief_parser.py": (
        "兼容委托层与旧终端 brief 文本解析（#455 豁免清单：route_capabilities 兼容"
        "委托与原 parse_brief_text 的旧 CLI 入口，不属工作台活跃分流）"
    ),
}

# 基线只许减少不许增加（#464）。四张后端迁移票（#457/#458/#459/#460）落地后活跃
# 源码按 AST 判据为零，故基线为空且总配额锁在 0；任何新裸比较或新增基线条目都会失败。
BASELINE: dict[str, int] = {}
BASELINE_MAX_TOTAL = 0

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class Finding:
    """一条活跃源码里的裸路线模式比较。"""

    path: str
    lineno: int
    expression: str


@dataclass(frozen=True)
class GuardReport:
    """守卫结论；SKIPPED 的 ``passed`` 必为 False——跳过不计通过。"""

    status: str
    scanned_files: int
    findings: tuple[Finding, ...]
    exempt_files: tuple[str, ...]
    baseline_issues: tuple[str, ...]
    parse_issues: tuple[str, ...]
    exemption_issues: tuple[str, ...]
    exemptions: tuple[tuple[str, str], ...]
    baseline: tuple[tuple[str, int], ...]
    baseline_max_total: int
    skipped_reason: str = ""

    @property
    def passed(self) -> bool:
        return self.status == STATUS_PASS


# 路线词只从能力表派生：加路线或改名时守卫自动覆盖，避免在守卫里另抄一份词表。
def route_words() -> frozenset[str]:
    """返回能力表声明的全部路线模式词（小写归一）。"""
    return frozenset(word.lower() for word in (*ROUTE_MODES, *DIRECTOR_MODES))


_STR_WRAPPERS = frozenset({"str", "bool", "int"})
_STR_METHODS = frozenset({"strip", "lstrip", "rstrip", "lower", "upper", "casefold"})


def _is_mode_field(name: str) -> bool:
    """字段/变量名是不是裸路线模式值（``mode`` 或 ``director_mode`` 一族）。"""
    return name == "mode" or name.endswith("_mode")


def _is_bare_mode_value(expr: ast.AST) -> bool:
    """该操作数是否直接摸到原始路线模式值（允许常见的透传包装）。"""
    if isinstance(expr, ast.Attribute) and _is_mode_field(expr.attr):
        return True
    if isinstance(expr, ast.Name) and _is_mode_field(expr.id):
        return True
    if isinstance(expr, ast.Call):
        func = expr.func
        if (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and len(expr.args) >= 2
            and isinstance(expr.args[1], ast.Constant)
            and isinstance(expr.args[1].value, str)
            and _is_mode_field(expr.args[1].value)
        ):
            return True
        if isinstance(func, ast.Name) and func.id in _STR_WRAPPERS and expr.args:
            return _is_bare_mode_value(expr.args[0])
        if isinstance(func, ast.Attribute) and func.attr in _STR_METHODS:
            return _is_bare_mode_value(func.value)
    if isinstance(expr, ast.BoolOp):
        # ``(brief.director_mode or "")`` 这类兜底表达式里仍直接带着原始字段。
        return any(_is_bare_mode_value(value) for value in expr.values)
    if isinstance(expr, ast.IfExp):
        return any(
            _is_bare_mode_value(part)
            for part in (expr.test, expr.body, expr.orelse)
        )
    return False


def _has_route_literal(expr: ast.AST) -> bool:
    """操作数里是否含路线词字符串字面量（含元组/集合成员与嵌套容器）。"""
    words = route_words()
    for child in ast.walk(expr):
        if (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and child.value.lower() in words
        ):
            return True
    return False


def bare_route_mode_comparisons(source: str) -> list[tuple[int, str]]:
    """返回源码中「一方是原始路线模式值、另一方含路线词」的比较节点。"""
    tree = ast.parse(source)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        if any(_is_bare_mode_value(operand) for operand in operands) and any(
            _has_route_literal(operand) for operand in operands
        ):
            hits.append((node.lineno, ast.unparse(node)))
    return sorted(hits)


def exemption_reason(
    relative: str, exemptions: Mapping[str, str] | None = None
) -> str | None:
    """路径命中显式豁免表时返回理由；只做精确文件或目录前缀匹配。"""
    table = EXEMPTIONS if exemptions is None else exemptions
    for pattern, reason in table.items():
        if pattern.endswith("/"):
            if relative.startswith(pattern):
                return reason
        elif relative == pattern:
            return reason
    return None


def _package_files(root: Path) -> list[tuple[str, Path]]:
    """列出包内所有 .py 源码（相对仓库根），供扫描与豁免过期检查共用。"""
    package_dir = root / SRC_REL
    files: list[tuple[str, Path]] = []
    for path in package_dir.rglob("*.py"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        files.append((path.relative_to(root).as_posix(), path))
    return sorted(files, key=lambda item: item[0])


def check_exemptions(
    relative_files: Sequence[str], exemptions: Mapping[str, str]
) -> list[str]:
    """豁免项必须每条都真有对应源码；目标没了还留在表里就是过期豁免。"""
    issues: list[str] = []
    for pattern, reason in exemptions.items():
        if not pattern.strip() or not reason.strip():
            issues.append(f"豁免项缺少路径或理由：{pattern!r}")
            continue
        if pattern.endswith("/"):
            matched = any(rel.startswith(pattern) for rel in relative_files)
        else:
            matched = pattern in relative_files
        if not matched:
            issues.append(f"豁免路径已无对应源码（过期项请删除）：{pattern}")
    return issues


def baseline_problems(
    findings: Sequence[Finding],
    baseline: Mapping[str, int],
    max_total: int = BASELINE_MAX_TOTAL,
) -> list[str]:
    """检查只减不增的存量基线：新增、增长、过期项和总配额超限都算失败。

    ``max_total`` 是冻结上限（#464 落地后为 0）：即使某路径恰好有一条存量，往基线
    里加条目本身也越权——防止用「补一条基线」把新长出的裸比较洗成合规。
    """
    counts = Counter(finding.path for finding in findings)
    issues: list[str] = []
    for path, allowed in sorted(baseline.items()):
        if allowed <= 0:
            issues.append(f"基线项必须是正整数（为 0 应直接删条目）：{path}")
    total = sum(baseline.values())
    if total > max_total:
        issues.append(
            f"基线只许减少不许增加：当前配额合计 {total} 条，"
            f"超过冻结上限 {max_total} 条"
        )
    for path, actual in sorted(counts.items()):
        allowed = baseline.get(path, 0)
        if actual > allowed:
            sample = [
                f"{finding.path}:{finding.lineno}（{finding.expression}）"
                for finding in findings if finding.path == path
            ][:3]
            issues.append(
                f"{path}: 新增裸路线模式比较（现存 {actual} 条，基线仅允许 {allowed} 条）："
                + "；".join(sample)
            )
    for path, allowed in sorted(baseline.items()):
        actual = counts.get(path, 0)
        if allowed > 0 and actual < allowed:
            issues.append(
                f"{path}: 基线项过期，现存 {actual} 条少于基线 {allowed} 条；"
                "基线只许减少，请收紧/删除该条目"
            )
    return issues


def run_guard(
    root: Path | None = None,
    *,
    baseline: Mapping[str, int] | None = None,
    max_total: int | None = None,
    exemptions: Mapping[str, str] | None = None,
) -> GuardReport:
    """扫描活跃源码并给出可审计结论；配置表快照随报告一起返回，保证可见。"""
    repo_root = ROOT if root is None else Path(root)
    exemption_table = EXEMPTIONS if exemptions is None else exemptions
    baseline_table = BASELINE if baseline is None else baseline
    limit = BASELINE_MAX_TOTAL if max_total is None else max_total
    exemptions_snapshot = tuple(exemption_table.items())
    baseline_snapshot = tuple(sorted(baseline_table.items()))

    package_dir = repo_root / SRC_REL
    if not package_dir.is_dir():
        # 源码不可见绝不算绿（#464 AC）：显式跳过并交出非零退出码。
        return GuardReport(
            status=STATUS_SKIPPED,
            scanned_files=0,
            findings=(),
            exempt_files=(),
            baseline_issues=(),
            parse_issues=(),
            exemption_issues=(),
            exemptions=exemptions_snapshot,
            baseline=baseline_snapshot,
            baseline_max_total=limit,
            skipped_reason=f"源码目录不存在：{SRC_REL}（未安装或不在仓库根）",
        )
    files = _package_files(repo_root)
    if not files:
        return GuardReport(
            status=STATUS_SKIPPED,
            scanned_files=0,
            findings=(),
            exempt_files=(),
            baseline_issues=(),
            parse_issues=(),
            exemption_issues=(),
            exemptions=exemptions_snapshot,
            baseline=baseline_snapshot,
            baseline_max_total=limit,
            skipped_reason=f"源码目录 {SRC_REL} 下没有 .py 文件（未安装或空安装）",
        )

    relative_files = [relative for relative, _path in files]
    exempt_files: list[str] = []
    findings: list[Finding] = []
    parse_issues: list[str] = []
    scanned_files = 0
    for relative, path in files:
        if exemption_reason(relative, exemption_table) is not None:
            exempt_files.append(relative)
            continue
        scanned_files += 1
        try:
            source = path.read_text(encoding="utf-8")
            hits = bare_route_mode_comparisons(source)
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            # 语法坏掉不是「跳过」：它意味着源码面没被检查，必须显式失败。
            parse_issues.append(f"{relative}: 解析/读取失败：{exc}")
            continue
        findings.extend(Finding(relative, lineno, expr) for lineno, expr in hits)

    exemption_issues = check_exemptions(relative_files, exemption_table)
    baseline_issues = baseline_problems(findings, baseline_table, max_total=limit)
    failed = bool(parse_issues or exemption_issues or baseline_issues)
    status = STATUS_FAIL if failed else STATUS_PASS
    return GuardReport(
        status=status,
        scanned_files=scanned_files,
        findings=tuple(findings),
        exempt_files=tuple(exempt_files),
        baseline_issues=tuple(baseline_issues),
        parse_issues=tuple(parse_issues),
        exemption_issues=tuple(exemption_issues),
        exemptions=exemptions_snapshot,
        baseline=baseline_snapshot,
        baseline_max_total=limit,
    )


def format_report(report: GuardReport) -> str:
    """把结论渲染成可读报告：豁免清单与基线清单始终出现，跳过不写 PASS。"""
    lines: list[str] = []
    if report.status == STATUS_SKIPPED:
        lines.append(
            "[route-mode-guard] 跳过（SKIPPED，未安装或源码缺失，不计通过）："
            f"{report.skipped_reason}"
        )
    elif report.status == STATUS_PASS:
        total = sum(allowed for _path, allowed in report.baseline)
        lines.append(
            f"[route-mode-guard] PASS：扫描 {report.scanned_files} 个活跃源码文件，"
            f"无新增裸路线模式比较；基线存量 {total} 条"
            f"（上限 {report.baseline_max_total} 条）。"
        )
    else:
        lines.append(
            f"[route-mode-guard] FAIL：扫描 {report.scanned_files} 个活跃源码文件，"
            f"发现 {len(report.findings)} 条裸路线模式比较。"
        )
    lines.append(f"豁免清单（显式可见，{len(report.exemptions)} 项）：")
    for pattern, reason in report.exemptions:
        lines.append(f"  - {pattern} — {reason}")
    lines.append(
        f"基线清单（只许减少不许增加，上限 {report.baseline_max_total} 条）："
    )
    if report.baseline:
        for path, allowed in report.baseline:
            lines.append(f"  - {path}: {allowed}")
    else:
        lines.append("  - （空）")
    if report.exempt_files:
        lines.append(f"本次豁免文件（{len(report.exempt_files)} 个）：")
        lines.extend(f"  - {path}" for path in report.exempt_files)
    issues = (
        *report.exemption_issues,
        *report.parse_issues,
        *report.baseline_issues,
    )
    if issues:
        lines.append("问题：")
        lines.extend(f"  - {issue}" for issue in issues)
    if report.findings:
        lines.append("活跃源码命中：")
        lines.extend(
            f"  - {finding.path}:{finding.lineno}（{finding.expression}）"
            for finding in report.findings
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：PASS=0、FAIL=1、跳过/未安装=2（非零且报告显式标出）。"""
    parser = argparse.ArgumentParser(
        description="扫描工作台活跃源码是否新增裸路线 mode/director_mode 比较（#464）"
    )
    parser.add_argument("--root", type=Path, default=None, help="仓库根目录（默认本仓）")
    args = parser.parse_args(argv)
    report = run_guard(args.root)
    if isinstance(sys.stdout, TextIOWrapper):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    print(format_report(report))
    if report.status == STATUS_SKIPPED:
        return 2
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
