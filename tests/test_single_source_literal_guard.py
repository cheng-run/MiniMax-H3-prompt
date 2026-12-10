"""单源常量字面量守卫：跨模块同名概念不许各写一份字符串字面量。

为什么需要它：``firstframe.FIRSTFRAME_REVISION_LAYER`` 曾在 ``director/firstframe.py``
写一份 ``"frame"``，与 ``user_revisions.LAYER_FRAME`` 各存一份（spec #379 复审
Standards 抓到）。两份字面量改一份漏一份，工作台按旧档名放行、CLI 按新档名
拒绝，同一条修订在两个入口得到两种结论。判据只查「名字里带 ``_LAYER`` 或以
``_LAYER =`` 结尾的模块级常量被字符串字面量赋值」这一形态——单源概念的取值
已存在于一处真源，其余地方必须派生（导入或引用真源），不许再写一份同值字面量。

范围说明：只查名含 ``LAYER`` 的常量。键名、角色名、模式字面量等更泛的形态
没有稳定的机器判据（同值未必是同一概念），不在本条裁定内，靠复审。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "minimax_h3_prompt"


def _is_layer_constant(name: str) -> bool:
    """常量名是否在「层次档名」这一族里（字面量复制的事故族）。"""
    return "LAYER" in name


def layer_literal_problems(src: Path = SRC) -> list[str]:
    """返回「以字面量给层次常量赋值、且仓内已有同值常量」的位置清单。"""
    # 先收集真源：模块级 ``NAME = "字面量"``（真源本身合法——取值必须有一处
    # 定义）。同一字面量若在**第二个**模块以层次常量名出现，第二处即命中。
    literal_owners: dict[str, list[str]] = {}
    for path in sorted(src.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not isinstance(node.value, ast.Constant) or not isinstance(node.value.value, str):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and _is_layer_constant(target.id):
                    try:
                        where = str(path.relative_to(ROOT))
                    except ValueError:
                        where = str(path)
                    literal_owners.setdefault(node.value.value, []).append(
                        f"{where}:{node.lineno} {target.id}")
    problems: list[str] = []
    for value, owners in sorted(literal_owners.items()):
        if len(owners) > 1:
            problems.append(
                f"字面量 {value!r} 被多处层次常量定义（真源一份即可，其余必须派生）："
                + "；".join(owners))
    return problems


def test_layer_constants_are_not_redefined_as_literals_in_a_second_module() -> None:
    problems = layer_literal_problems()
    assert not problems, (
        "层次档名字面量在多处各写了一份——改一份漏一份时两个入口结论不一致：\n  "
        + "\n  ".join(problems)
        + "\n补法：留一处真源定义，其余模块从真源导入（从常量派生，不抄字面量）。")


def test_layer_guard_reports_a_second_definition(tmp_path: Path) -> None:
    """反例自检：造两个模块各定义同值层次常量，守卫必须报出来（永不为红＝没有）。"""
    (tmp_path / "a.py").write_text('LAYER_FRAME = "frame"\n', encoding="utf-8")
    (tmp_path / "b.py").write_text(
        'FIRSTFRAME_REVISION_LAYER = "frame"\n', encoding="utf-8")
    problems = layer_literal_problems(tmp_path)
    assert problems, "两处同值定义必须被报出来，报不出来这条守卫就是摆设"
    assert any("frame" in problem for problem in problems)

    # 反向自检：一处真源＋一处派生（导入赋值，不是字面量）必须放行。
    (tmp_path / "b.py").write_text(
        'from a import LAYER_FRAME\nFIRSTFRAME_REVISION_LAYER = LAYER_FRAME\n',
        encoding="utf-8")
    assert layer_literal_problems(tmp_path) == [], (
        "派生形态必须放行——若它也红，这条守卫在误伤正确接线")
