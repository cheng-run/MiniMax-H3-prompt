"""测试桩形状守卫：冒充 ``JobRunner`` 的 ``SimpleNamespace`` 必须补齐方法真实读的实例属性。

为什么需要它：``src/minimax_h3_prompt/api/jobs.py`` 的导演台规划链（当轮规划 /
续跑重建 / 写段）会在桩对象上直接读 ``self.fake_pipeline`` 等实例属性。桩是
``SimpleNamespace``、没有类定义，mypy 看不见属性缺失，于是「桩少了一个字段」
只在 ``full`` 跑到 ``test_api_director_planning.py`` 时炸（spec #379 复审补
``fake_pipeline``，2026-12-10 ``58e72d1`` 补桩）。判据只查被冒充的真实调用形态，
不查任意 ``SimpleNamespace``（仓内普通数据桩有几百处，不在本条裁定内）。

被冒充的调用形态：``JobRunner._plan_director_project`` /
``_director_resume_context`` / ``_write_director_project``。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
JOBS = ROOT / "src" / "minimax_h3_prompt" / "api" / "jobs.py"

# 被冒充的方法名 -> jobs.py 里这些方法（及其直接调用的同检查方法）真实读取的
# ``self.<attr>`` 集合。直接调用按一层传递展开：被调用方法内部的读取也算实际
# 读取，只读了却不在桩里＝运行期 AttributeError。
_GUARDED_METHODS = (
    "_plan_director_project",
    "_director_resume_context",
    "_write_director_project",
)
# 一层传递：规划链方法彼此互调时，调用方桩也要带上被调方法读的属性。
_DIRECT_CALLS: dict[str, tuple[str, ...]] = {
    "_plan_director_project": (),
    "_director_resume_context": (),
    "_write_director_project": ("_director_resume_context",),
}


def _self_attrs_in(tree: ast.Module, wanted: set[str]) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Attribute)
                    and isinstance(sub.value, ast.Name)
                    and sub.value.id == "self"
                ):
                    found.add(sub.attr)
    return found


def _required_attrs() -> dict[str, set[str]]:
    tree = ast.parse(JOBS.read_text(encoding="utf-8"))
    required: dict[str, set[str]] = {}
    for method in _GUARDED_METHODS:
        attrs = _self_attrs_in(tree, {method})
        for callee in _DIRECT_CALLS[method]:
            attrs |= _self_attrs_in(tree, {callee})
        # 方法引用本身（self._x(...) 调用）不需要桩提供缺省值：测试会显式传
        # lambda 替身。只要求**非调用型**数据属性在桩的关键字里出现。
        required[method] = attrs
    return required


def _namespace_kwargs(call: ast.Call) -> set[str] | None:
    func = call.func
    is_namespace = (
        (isinstance(func, ast.Name) and func.id == "SimpleNamespace")
        or (
            isinstance(func, ast.Attribute)
            and func.attr == "SimpleNamespace"
        )
    )
    if not is_namespace:
        return None
    if any(keyword.arg is None for keyword in call.keywords):
        # **kwargs 展开：属性可能藏在字典变量里，静态看不见——宁可放行也不能
        # 误报。真实形态见 tests/test_api_director_planning.py 的关键字桩。
        return None
    return {keyword.arg for keyword in call.keywords if keyword.arg}


def stub_problems() -> list[str]:
    """返回桩缺字段的清单（空表＝通过）。抽成纯函数是为了能拿造的输入自检。"""
    required = _required_attrs()
    problems: list[str] = []
    for path in sorted(TESTS.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "JobRunner"
                and func.attr in _GUARDED_METHODS
            ):
                continue
            if not node.args:
                continue
            first = node.args[0]
            kwargs: set[str] | None = None
            if isinstance(first, ast.Call):
                kwargs = _namespace_kwargs(first)
            if kwargs is None:
                continue
            missing = sorted(required[func.attr] - kwargs)
            # ``self._x`` 的同类方法调用不要求桩预置：测试用例里以 lambda 替身
            # 显式传入时关键字在表内，不在表内说明该入口根本不走那条方法。
            missing = [item for item in missing if not item.startswith("_")]
            if missing:
                problems.append(
                    f"{path.relative_to(ROOT)}:{node.lineno} "
                    f"JobRunner.{func.attr} 的桩缺字段：{', '.join(missing)}")
    return problems


def test_jobrunner_stubs_carry_the_attributes_the_real_methods_read() -> None:
    problems = stub_problems()
    assert not problems, (
        "这些 ``JobRunner`` 桩缺了被冒充方法真实读取的实例属性"
        "（``SimpleNamespace`` 没有类定义，mypy 看不见，漏字段只会在 full 才炸）：\n  "
        + "\n  ".join(problems)
        + "\n补法：在桩的关键字里补齐缺的字段（数据属性），方法型替身一律显式传 lambda。")


def test_stub_guard_reports_a_missing_field() -> None:
    """反例自检：把已提交改动里的一个 ``fake_pipeline=False`` 删掉，守卫必须报出来。

    这是 #379 事故的原形态——生产代码新增读 ``self.fake_pipeline`` 后，桩不带
    该字段。用纯函数自检而不是改真文件：真文件的桩全齐时守卫恒绿，自检要在
    造出来的输入上证明它会红。
    """
    required = _required_attrs()
    assert "_director_resume_context" in required
    assert "fake_pipeline" in required["_director_resume_context"], (
        "jobs.py 的续跑重建不再读 fake_pipeline 时，这条守卫的形态已经变了，"
        "要同步本文件顶部的说明与变异锚点")
    provided = {"fake_pipeline": False}
    missing = sorted(required["_director_resume_context"] - provided.keys())
    missing = [item for item in missing if not item.startswith("_")]
    assert missing == [], (
        "带 fake_pipeline 的桩不该缺数据属性（自检的绿必须真的绿，不是恒红冒充）")
    provided_without = {"_director_ref_context": lambda *a, **k: ((), None)}
    missing = sorted(
        item for item in required["_director_resume_context"] - provided_without.keys()
        if not item.startswith("_"))
    assert "fake_pipeline" in missing, (
        "缺 fake_pipeline 的桩必须被报出来，报不出来这条守卫就是摆设")
