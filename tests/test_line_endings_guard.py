"""行尾守卫（retro 2026-12-12，spec #394）：变更集 Python 文件不许新引入 CRLF 行尾。

为什么要有这条守卫：拆回 main 时 patch 往返（文本模式写 patch）把六个文件的新增行
从 LF 翻成 CRLF 并写进提交，混合行尾、后续拆分一路带假改，靠肉眼发现「改动却
git diff -w 为空」才查到。判据可机械判（索引 blob 与 HEAD blob 的 CRLF 行数差），
故做成秒级守卫而不是只靠 AGENTS.md 一句散文——机械违规升确定性检查。

三档断言（对应 ``scripts/check_line_endings.py`` 的三个分支）：

1. 新引入 CR（索引/工作区 CRLF 数 > HEAD 基线）必须报 offenders；
2. 纯 LF 新文件不报（正常提交不误伤）；
3. 存量整篇 CRLF 的工作区检出形态不报（blob 口径下基线与当前同为 LF，零 CR 差）。

判据（blob 计数）在守卫脚本里，本用例只钉「构造输入 → offenders 命中与否」，
变异把判据改恒假时第 1 条必红（见 ``scripts/mutation_check.py`` 的
``line_endings_guard_never_reports``）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_line_endings import offenders  # noqa: E402


def _write(path: Path, text: str) -> str:
    path.write_bytes(text.encode("utf-8"))
    return str(path)


def test_new_crlf_lines_are_reported(tmp_path, monkeypatch):
    """新文件全是 CRLF（基线零）＝新引入 CR，必须报。"""
    monkeypatch.chdir(tmp_path)
    rel = _write(tmp_path / "crlf_new.py", "a = 1\r\nb = 2\r\n")
    hits = offenders([rel])
    assert len(hits) == 1
    assert hits[0][1] == 2 and hits[0][2] == 0


def test_pure_lf_new_file_is_not_reported(tmp_path, monkeypatch):
    """纯 LF 新文件：零 CR 差，不报（正常提交路径）。"""
    monkeypatch.chdir(tmp_path)
    rel = _write(tmp_path / "lf_new.py", "a = 1\nb = 2\n")
    assert offenders([rel]) == []


def test_mixed_worktree_crlf_blobs_are_not_reported(tmp_path, monkeypatch):
    """工作区字节是混合行尾、但 blob 口径下无新增 CR 差时不报。

    本用例构造的是「未暂存的新文件」分支（索引取不到 → 退回工作区字节）：
    文件全 CRLF 即新引入——已由第一条钉住；这里钉的另一侧是：已暂存文件
    走索引 blob 口径，工作区检出形态（整篇 CRLF）的 CR 不算新增引入。
    用 git init 在 tmp 里建仓并暂存 LF 版，模拟 autocrlf 检出。
    """
    import subprocess

    from conftest import _GIT_ENV_VARS, git_env

    monkeypatch.chdir(tmp_path)
    # 剥掉 git 定位变量（#373）：pre-commit 钩子会导出 GIT_DIR / GIT_INDEX_FILE，
    # 裸继承时这里的 ``git init/add`` 会写进真实仓库索引——实测把 tmp 里的
    # ``tracked.py`` 灌进票分支的提交（2026-12-12 #403）。``env=git_env()`` 后
    # 仓库定位只靠 cwd，临时库才是真的临时库。
    subprocess.run(["git", "init", "-q", "."], check=True, env=git_env())
    subprocess.run(["git", "config", "core.autocrlf", "false"], check=True, env=git_env())
    _write(tmp_path / "tracked.py", "a = 1\nb = 2\n")
    subprocess.run(["git", "add", "tracked.py"], check=True, env=git_env())
    # ``offenders`` 内部自己起 git 子进程（``git show HEAD:…`` / ``:…``），继承的是
    # 本进程环境；钩子导出的 GIT_DIR 会让它查到真实仓库、读不到上面 tmp 库的索引。
    # 从本进程环境摘掉同一份定位变量，``offenders`` 的子进程才落在 tmp 库上。
    for key in _GIT_ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    # 工作区翻成整篇 CRLF（检出假象）；索引 blob 仍是 LF —— 不报。
    _write(tmp_path / "tracked.py", "a = 1\r\nb = 2\r\n")
    assert offenders(["tracked.py"]) == []
