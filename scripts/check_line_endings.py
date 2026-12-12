#!/usr/bin/env python3
"""结构守卫：变更集里的 Python 文件不许新引入 CRLF 行尾（retro 2026-12-12，spec #394）。

为什么：拆分支回来时 patch 往返（文本模式写 patch）把六个文件的新增行从 LF 翻成
CRLF 并写进提交，混合行尾、后续拆分一路带假改，最终改写提交才清干净。当时靠肉眼
发现「改动却 git diff -w 为空」才查到。纯字节判据可机械判，故做成秒级守卫而不是
只靠 AGENTS.md 一句散文。

判据只咬「新引入的 CR」：**索引版 blob**（git 口径、已归一 LF）的 CRLF 行数减
HEAD 版 blob 的 CRLF 行数大于零才报，直接读工作区字节会把 autocrlf 检出的假象
（9 个存量全篇 CRLF 文件）误报成新引入。存量改动时不误伤；顺手归一（变少）放行；
新文件基线为零。范围只认变更集里的 ``*.py``（参数传入路径列表）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def _crlf_count(data: bytes) -> int:
    return data.count(b"\r\n")


def _blob_crlf_count(rev_path: str) -> int:
    """取某个 rev:path 的 blob 的 CRLF 行数；取不到按零。"""
    proc = subprocess.run(
        ["git", "show", rev_path],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        return 0
    return _crlf_count(proc.stdout)


def _head_crlf_count(path: str) -> int:
    """HEAD 版该文件的 CRLF 行数；新文件（HEAD 里没有）基线为零。"""
    return _blob_crlf_count(f"HEAD:{path}")


def _index_crlf_count(path: str) -> int | None:
    """索引版（已暂存待提交内容）的 CRLF 行数；索引里没有（未暂存新文件）返回
    None，由调用方退回读工作区字节。"""
    proc = subprocess.run(
        ["git", "show", f":{path}"],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        return None
    return _crlf_count(proc.stdout)


def offenders(paths: list[str]) -> list[tuple[str, int, int]]:
    """返回 [(路径, 当前 CR 行数, HEAD CR 行数)]；只有 CR 变多才算 offender。"""
    found: list[tuple[str, int, int]] = []
    for rel in paths:
        if not rel.endswith(".py"):
            continue
        cur = Path(rel)
        if not cur.is_file():
            continue
        indexed = _index_crlf_count(rel)
        now = indexed if indexed is not None else _crlf_count(cur.read_bytes())
        base = _head_crlf_count(rel)
        if now > base:
            found.append((rel, now, base))
    return found


def main(argv: list[str]) -> int:
    paths = [arg for arg in argv[1:]]
    bad = offenders(paths)
    for rel, now, base in bad:
        print(
            f"{rel}: CRLF 行尾 {now} 行（HEAD 基线 {base} 行），多出 {now - base} 行——"
            "新引入的 CR 多半是 patch 往返或文本模式写入把 LF 翻成了 CRLF。"
            "用二进制方式写回并保持 LF（勿用文本模式写 patch，见 AGENTS.md 票据工作流）。",
            file=sys.stderr,
        )
    if bad:
        print(f"[check] 行尾结构守卫：{len(bad)} 个文件新引入 CRLF 行尾", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
