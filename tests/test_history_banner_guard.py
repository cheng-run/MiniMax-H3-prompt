"""历史文档边界横幅守卫（#438）。

为什么：``docs/design/``、``docs/research/``、``docs/handoffs/`` 里的日期文档是
当时的设计/调研/交接记录，正文里写满已删除的旧链行为（创意圆桌、旧阶段 2、
桥接帧等），没有醒目标记时后来读的人会把它们当现行流程依据——2026-12-18
验收时多条路线就是被旧文档口径带偏的。本守卫钉两件事：每份历史文档头部带
统一边界横幅；现行权威文档不被误标（2026-12-18 八路线研究由 #441 收口，
本票完全不碰它，横幅一贴就成误标）。

顺带钉死已删的旧伪现行底稿：文件必须不存在，且全仓 tracked
文本不得再出现它的路径或标题——删文件留引用＝断链靠人肉 grep 才发现。
（底稿标题不在本文件里写字面量：否则全文检索「无残留」会被本守卫自己刷出命中。）

变异：``scripts/mutation_check.py`` 的 ``history_banner_mark_ignored``
（改横幅判据常量）与 ``history_draft_reference_reintroduced``（往源码里
重新塞回底稿路径）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from conftest import git_env

REPO = Path(__file__).parents[1]

# 历史文档三目录：正文不删不改（证据价值），只在头部加统一边界横幅。
HISTORY_DIRS = ("docs/design", "docs/research", "docs/handoffs")

# 统一横幅的机读标记：横幅文案改动时同步改这里，守卫按标记判在不在，
# 不逐字比对整句横幅（文案微调不必连带改守卫）。
BANNER_MARK = "历史快照，不代表现行流程"

# 不得误标的现行权威：2026-12-18 八路线研究（#441 收口，本票不碰）；
# research 索引本身是活说明不是历史快照。
EXEMPT = frozenset({
    "docs/research/2026-12-18-工作台八条验收路线流程.md",
    "docs/research/README.md",
})

# 横幅必须在头部出现：标题之后、正文之前。放宽到前六行是给标题与空行留位，
# 再往下就是正文中间贴横幅，读者已经读进去了。
_HEAD_LINES = 6

_DRAFT_NAME = "pipeline" + "-current"
_DRAFT_TITLE = "现行管线" + "流程图"
_TEXT_SUFFIXES = {".md", ".py", ".sh", ".toml", ".yaml", ".yml", ".txt", ".json"}
_SELF = Path(__file__).resolve()


def _git_files(repo: Path) -> list[str]:
    raw = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"],
        capture_output=True, check=True, env=git_env()).stdout
    return [item.decode("utf-8") for item in raw.split(b"\0") if item]


def has_banner(text: str) -> bool:
    """头部数行内出现统一横幅标记才算贴了横幅。"""
    head = "\n".join(text.splitlines()[:_HEAD_LINES])
    return BANNER_MARK in head


def scan(root: Path, relative_files: list[str]) -> list[str]:
    """返回未贴横幅的历史文档相对路径；豁免清单里的不算。"""
    bad: list[str] = []
    for relative in relative_files:
        if relative in EXEMPT:
            continue
        if not any(relative.startswith(f"{d}/") for d in HISTORY_DIRS):
            continue
        if not relative.endswith(".md"):
            continue
        text = (root / relative).read_text(encoding="utf-8", errors="ignore")
        if not has_banner(text):
            bad.append(relative)
    return bad


def test_history_docs_carry_boundary_banner() -> None:
    """三类历史文档每份头部都要带统一边界横幅，缺一份即红。"""
    tracked = _git_files(REPO)
    bad = scan(REPO, tracked)
    assert not bad, (
        "这些历史文档缺边界横幅（读者会把旧口径当现行流程）：\n  "
        + "\n  ".join(bad))


def test_current_authority_doc_is_not_mislabelled() -> None:
    """2026-12-18 八路线研究是现行权威（#441 收口），不得被贴历史横幅。"""
    relative = "docs/research/2026-12-18-工作台八条验收路线流程.md"
    path = REPO / relative
    assert path.is_file(), f"现行权威文档不见了，守卫对象本身没了：{relative}"
    text = path.read_text(encoding="utf-8")
    assert relative in _git_files(REPO), f"现行权威文档未入库：{relative}"
    assert not has_banner(text), (
        "2026-12-18 八路线研究被误标为历史快照——它由 #441 收口，本票不碰")


def test_banner_scan_catches_missing_and_exempts_current(tmp_path: Path) -> None:
    """反例自检：无横幅被抓住、有横幅放行、豁免文档不贴也不报。"""
    # 夹具路径在源码里拆开拼：否则 test_doc_references_tracked 会把这份测试
    # 自己判成引用未入库 docs 的悬空引用（与 #438 无关的守卫误伤）。
    old_rel = "/".join(["docs", "design", "2026-01-01-旧设计.md"])
    new_rel = "/".join(["docs", "design", "2026-01-02-新设计.md"])
    exempt_rel = "/".join(
        ["docs", "research", "2026-12-18-工作台八条验收路线流程.md"])
    (tmp_path / "docs" / "design").mkdir(parents=True)
    (tmp_path / "docs" / "research").mkdir(parents=True)
    (tmp_path / old_rel).write_text("# 旧设计\n\n正文。\n", encoding="utf-8")
    (tmp_path / new_rel).write_text(
        "# 新设计\n\n> **" + BANNER_MARK + "**：正文。\n", encoding="utf-8")
    (tmp_path / exempt_rel).write_text("# 八路线\n\n现行口径。\n", encoding="utf-8")

    bad = scan(tmp_path, [
        old_rel,
        new_rel,
        exempt_rel,
        # 非历史目录与非 md 文件不归本守卫，别顺手误伤。
        "CONTEXT.md",
        "docs/design/表格.csv",
    ])

    assert bad == [old_rel], bad


def test_deleted_pipeline_draft_has_no_residual_reference() -> None:
    """已删旧伪现行底稿：文件不在、路径与标题全仓无残留。"""
    draft = REPO / "docs" / "design" / (_DRAFT_NAME + "-2026-12-13.md")
    assert not draft.exists(), f"伪现行底稿应已删除，但还在：{draft}"
    hits: list[str] = []
    for relative in _git_files(REPO):
        if (REPO / relative).resolve() == _SELF:
            continue
        if Path(relative).suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            text = (REPO / relative).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if _DRAFT_NAME in text or _DRAFT_TITLE in text:
            hits.append(relative)
    assert not hits, (
        "这些文件还引用已删底稿（断链）：\n  " + "\n  ".join(hits))
