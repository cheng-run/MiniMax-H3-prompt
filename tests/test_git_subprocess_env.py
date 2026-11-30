# fast-tier: excluded — 全树 AST 扫描约百来个测试文件，Python 侧 1~2 秒；不算秒级，
# 但很便宜，全量跑一次足以。判据是**整棵树**（不止变更集）：存量裸继承也一并清零，
# 于是任何一处 ``git init`` 用例回退成裸继承都能被咬住，不依赖「本次改了哪个文件」。
"""测试里 ``git init`` 临时仓库的子进程必须剥掉 git 定位变量（#373）。

为什么要有这条守卫：``tests/test_worktree_script.py`` 的 ``_git()`` 曾裸继承
``os.environ``。若外部环境带了 ``GIT_DIR`` / ``GIT_INDEX_FILE``（用户在 shell 里 export、
或包了一层 wrapper），``git -C <临时仓库> init/commit`` 会写进那个 GIT_DIR 指向的库，
临时仓库一个 ``.git`` 都建不出来、受害库反被灌进测试文件（2026-11-30 独立临时库实测）。
共享的 ``conftest.git_env`` 是唯一的取环境入口；本守卫确保 git 用例不会各裸继承。

判据扫描**整棵** ``tests/**/*.py``：存量 git 调用点已全部合规，任何新写的裸继承都会红。
不满足于「只扫变更集」——那个范围在干净 main 上空转，守卫永远不会红、也就没人发现它
守着什么（「永不为红＝没有」）。

检测用 AST 不用正则：只认 ``subprocess.<run|check_output|Popen|call>`` 且 argv 列表首元素
是字面量 ``"git"`` 的调用，要求它带 ``env=`` 实参、且值来自 ``conftest.git_env``。非 git
的 subprocess（跑 bash 脚本等）不在此列。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_SUBPROCESS_FUNCS = {"run", "check_output", "Popen", "call"}


def all_test_files() -> list[Path]:
    """整棵 ``tests/**/*.py``（不含 conftest 自身——它在别处被当模块导入，不调 git）。"""
    return sorted(Path(ROOT / "tests").rglob("*.py"))


def _is_git_argv(node: ast.AST) -> bool:
    """argv 是否是字面量列表且首元素为 ``"git"``（含 ``git.exe``）。"""
    if not isinstance(node, ast.List) or not node.elts:
        return False
    first = node.elts[0]
    return (isinstance(first, ast.Constant) and isinstance(first.value, str)
            and first.value.lower() in {"git", "git.exe"})


def _env_from_git_env(node: ast.AST, helper_names: set[str]) -> bool:
    """``env=`` 的值是否来自 ``conftest.git_env``：内联 ``git_env(...)``，或指向它的变量名。"""
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else "")
        return name == "git_env"
    if isinstance(node, ast.Name):
        return node.id in helper_names
    return False


def bare_git_calls(source: str) -> list[int]:
    """源码里「调 git 但没传 ``env=git_env(...)``」的 ``subprocess`` 调用行号列表。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    # 收集 ``X = git_env(...)`` 形式的变量名，供 ``env=X`` 这种写法放行。
    helper_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else "")
            if name == "git_env" and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                helper_names.add(node.targets[0].id)

    offenders: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in _SUBPROCESS_FUNCS
                and isinstance(func.value, ast.Name) and func.value.id == "subprocess"):
            continue
        argv = node.args[0] if node.args else next(
            (k.value for k in node.keywords if k.arg == "args"), None)
        if not _is_git_argv(argv):
            continue
        env_kw = next((k.value for k in node.keywords if k.arg == "env"), None)
        if env_kw is None or not _env_from_git_env(env_kw, helper_names):
            offenders.append(node.lineno)
    return offenders


def offending_files(paths: list[Path]) -> dict[str, list[int]]:
    result: dict[str, list[int]] = {}
    for path in paths:
        lines = bare_git_calls(path.read_text(encoding="utf-8", errors="replace"))
        if lines:
            result[str(path.relative_to(ROOT)).replace("\\", "/")] = lines
    return result


def test_tests_strip_git_env_for_git_calls() -> None:
    offenders = offending_files(all_test_files())
    assert not offenders, (
        "这些测试文件里，调 git 的 subprocess 没有剥 git 定位变量（#373）：\n  "
        + "\n  ".join(f"{path}: 行 {lines}" for path, lines in offenders.items())
        + "\n补法：`from conftest import git_env`，然后 "
        "`subprocess.run([\"git\", ...], env=git_env())`"
        "（要 commit 用 `git_env(identity=True)`）。裸继承时外部 GIT_DIR 会把临时仓库的 "
        "init/commit 写进别的库、临时仓库本身建不出来。")


# ---- 自检：检测器既能放行合规写法，也能咬住裸继承（永不为红＝没有） ----

def test_detector_flags_bare_inheritance() -> None:
    bad = (
        "import subprocess\n"
        "def f(repo):\n"
        "    subprocess.run([\"git\", \"-C\", str(repo), \"init\"], check=True)\n"
    )
    assert bare_git_calls(bad) == [3]


def test_detector_accepts_git_env_variants() -> None:
    inline = (
        "import subprocess\n"
        "from conftest import git_env\n"
        "def f(repo):\n"
        "    subprocess.run([\"git\", \"init\"], env=git_env(identity=True))\n"
    )
    assert bare_git_calls(inline) == []
    via_name = (
        "import subprocess\n"
        "from conftest import git_env\n"
        "def f(repo):\n"
        "    env = git_env()\n"
        "    subprocess.run([\"git\", \"init\"], env=env)\n"
    )
    assert bare_git_calls(via_name) == []


def test_detector_ignores_non_git_subprocess() -> None:
    # 跑 bash 脚本的 subprocess 首元素不是 "git"，不该被咬（避免误伤 worktree 冒烟）。
    other = (
        "import subprocess\n"
        "def f(bash, repo):\n"
        "    subprocess.run([bash, str(repo)], check=True)\n"
    )
    assert bare_git_calls(other) == []
