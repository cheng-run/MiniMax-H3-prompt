"""CONTEXT.md 结构守卫：词条标题与正文不许静默错配。

**为什么需要它**：``CONTEXT.md`` 是领域术语的**唯一真源**（``docs/agents/domain.md``
指明「按 CONTEXT.md 定义的术语用词」），而它同时是最容易被顺手改坏的文件——新票几乎
都要往里加词条。词条格式是「``**术语（english）**:`` 标题行 ＋ 正文 ＋ 可选
``_Avoid_:`` 行」，条目之间**没有任何校验**：标题行被漏掉时，正文会**悬空挂在上一条目的
``_Avoid_:`` 后面**，读起来像它的续写，而测试、diff、grep 全都不报错。

2026-10-20 实测（issue #55）：往「总时长」之前插「段产出账」时吃掉了
``**总时长（total duration）**:`` 那一行，正文就此悬空；是代码复审用
``grep "总时长（total duration）"`` 返回 NOT FOUND 才抓出来的。本文件把那条人眼判据
变成会响的判据。

**判据只取结构性事实，不数个数**：数标题个数那类钉合每次加词条都要改测试，而且实测
挡不住这次这个 bug——文件里有 9 行以 ``**`` 开头但**不是**词条标题的强调行（如
``**已知边界**：…``），朴素的 ``grep -c '^\\*\\*'`` 在「标题被吃」的坏版上给 61
（看着 +1 正常），精确的 ``^\\*\\*.+\\*\\*:$`` 才给 52（+0，报红）。故这里用四条
彼此独立的不变式，各自能单独变红：

1. 词条块必须有正文（挡住「加了标题忘了写正文」）；
2. ``_Avoid_:`` 只能落在词条块里（挡住孤立的 ``_Avoid_:``）；
3. ``_Avoid_:`` 之后的下一个非空行必须是标题或文件结束（**直接咬住本次那个 bug**）；
4. 同一节内出现过词条块之后，不许再出现散文块（**咬住更一般的形态**：正文块被从它的
   标题上切下来——包括被切的那一条**没有** ``_Avoid_:`` 的情形，那时第 3 条不响）。

**已知边界**：``_Avoid_:`` 是可选的（53 个词条里 6 个没有），所以「把某个无 ``_Avoid_:``
词条的标题吃掉、且它前后都是散文」这种形态四条都咬不住——但那种形态要求该节整段都是
散文，而散文块按第 4 条只允许出现在节首。

**另有第 5 条不变式（Q20，2026-11-29）：`##` 节标题本身要钉住**。上面四条守的是
词条**内部**的结构，而节标题是 agent 检索 163KB 全文时唯一的入口——实测 88 个会话里
整读只占 1/23，其余全是 grep 按节名定位。节名一改，按旧措辞搜的那一节就整节消失，
表现是「agent 说没有这条约束」，极难归因。判据是集合相等：改名、删除、新增都红
（新增也红是有意的——不钉住新增的那条，清单会退化成只覆盖老节的过期缓存）。
"""
from __future__ import annotations

import re
from pathlib import Path

CONTEXT_PATH = Path(__file__).parents[1] / "CONTEXT.md"

# 词条标题：整行加粗并以冒号收尾（``**术语（english）**:``）。判据必须带 ``:$``——
# 只认 ``^\\*\\*`` 会把 9 行强调正文误算成标题，那正是「坏版看起来正常」的原因。
_HEADING = re.compile(r"^\*\*.+\*\*:$")
_SECTION = re.compile(r"^#{1,6} ")
_AVOID = re.compile(r"^_Avoid_:")


def _lines() -> list[str]:
    return CONTEXT_PATH.read_text(encoding="utf-8").splitlines()


def _blocks(lines: list[str]) -> list[list[tuple[int, str]]]:
    """按空行切成块，每行带 1-based 行号（报错时能直接指到行）。"""
    blocks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    for number, text in enumerate(lines, 1):
        if text.strip():
            current.append((number, text))
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _is_heading(block: list[tuple[int, str]]) -> bool:
    return bool(_HEADING.match(block[0][1]))


def _is_section(block: list[tuple[int, str]]) -> bool:
    return bool(_SECTION.match(block[0][1]))


def _describe(block: list[tuple[int, str]]) -> str:
    number, text = block[0]
    return f"第 {number} 行「{text[:48]}」"


def test_every_term_heading_has_a_body() -> None:
    """词条块里标题之后、``_Avoid_:`` 之前必须有正文（空词条＝术语没了定义）。"""
    bad = []
    for block in _blocks(_lines()):
        if not _is_heading(block):
            continue
        body = [text for _number, text in block[1:] if not _AVOID.match(text)]
        if not body:
            bad.append(_describe(block))
    assert not bad, "这些词条只有标题、没有正文：\n  " + "\n  ".join(bad)


def test_avoid_lines_live_inside_a_term_block() -> None:
    """``_Avoid_:`` 是词条的收尾行，不许单独成块（孤立＝它的标题被吃掉了）。"""
    bad = [
        _describe(block)
        for block in _blocks(_lines())
        if any(_AVOID.match(text) for _number, text in block) and not _is_heading(block)
    ]
    assert not bad, "这些块里有 _Avoid_: 却不以词条标题开头（标题可能被吃掉）：\n  " + "\n  ".join(bad)


def test_nothing_follows_an_avoid_line_without_a_heading() -> None:
    """``_Avoid_:`` 之后的下一个非空行必须是标题或文件结束。

    这条直接对应 issue #55 实测的那个形态：标题被吃 → 下一条目的正文紧跟在
    ``_Avoid_:`` 后面，读起来像上一条的续写。**中间隔不隔空行都要抓**，所以这里按
    行遍历而不是按块遍历（隔了空行时块级判据也能响，没隔空行时只有这条响）。
    """
    lines = _lines()
    bad = []
    for index, text in enumerate(lines):
        if not _AVOID.match(text):
            continue
        following = next((t for t in lines[index + 1:] if t.strip()), None)
        if following is not None and not (_HEADING.match(following) or _SECTION.match(following)):
            bad.append(f"第 {index + 1} 行的 _Avoid_: 之后是「{following[:48]}」")
    assert not bad, (
        "_Avoid_: 之后必须是词条标题或节标题（不是的话，下一条的正文悬空了）：\n  "
        + "\n  ".join(bad))


# #320：导演台有两张名字都带「首帧」的图——开场首帧图（全片第一帧，收在阶段 1 之后）
# 与段首帧图（切镜段逐段挂的那张，写段时还不存在）。混用会直接推出错误实现，所以
# 「两条词条同时在场」本身是契约：只写一条、或把两条并成一条，读的人就无法分辨。
# 只钉标题原文（与 ``_HEADING`` 同一口径），不钉正文措辞——正文怎么改都行，名字不能少。
_DISTINCT_FRAME_IMAGES = (
    "**开场首帧图（opening still）**:",
    "**段首帧图（segment first frame）**:",
)


def test_opening_and_segment_first_frames_stay_distinct_terms() -> None:
    """两张「首帧图」必须各有一条词条，且分属两个标题（#320）。"""
    headings = {block[0][1] for block in _blocks(_lines()) if _is_heading(block)}
    missing = [heading for heading in _DISTINCT_FRAME_IMAGES if heading not in headings]
    assert not missing, (
        "这两张图的词条必须同时在场（混用它们会推出错误实现方案）：\n  "
        + "\n  ".join(missing))


# #335：两类空间关系必须分开命名。C1 事故（「窗在人物左侧」被改写成「窗在身后」）改的是
# **朝向**，而她「靠不靠窗」在改写前后没变——把两者并成一个「空间关系」，事后既说不清
# 改了什么，也会让守卫的缺口看起来比实际更宽。与 #320 同款判据：只钉标题原文与互相点名，
# 不钉正文措辞。
_SPATIAL_RELATION_TERMS = (
    "**朝向关系（orientation relation）**:",
    "**接触关系（contact relation）**:",
)


def _section_text(keyword: str) -> str:
    """取标题里含 ``keyword`` 那一节的全部正文（到下一个标题为止）。"""
    lines = _lines()
    start = next((index for index, text in enumerate(lines)
                  if _SECTION.match(text) and keyword in text), None)
    if start is None:
        return ""
    body = []
    for text in lines[start + 1:]:
        if _SECTION.match(text):
            break
        body.append(text)
    return "\n".join(body)


def _term_body(heading: str) -> list[str]:
    """取某条词条的正文行（不含标题行，空表＝这条词条不在）。"""
    for block in _blocks(_lines()):
        if _is_heading(block) and block[0][1] == heading:
            return [text for _number, text in block[1:]]
    return []


def test_orientation_and_contact_relations_stay_distinct_terms() -> None:
    """两类空间关系各有一条词条，且互相点名（#335）。"""
    missing = [heading for heading in _SPATIAL_RELATION_TERMS if not _term_body(heading)]
    assert not missing, (
        "这两条词条必须同时在场（并成一条就说不清 C1 改的是哪一类关系）：\n  "
        + "\n  ".join(missing))
    orientation, contact = (_term_body(heading) for heading in _SPATIAL_RELATION_TERMS)
    assert any("接触关系" in line for line in orientation), (
        "「朝向关系」正文必须点名「接触关系」，否则读一条找不到另一条")
    assert any("朝向关系" in line for line in contact), (
        "「接触关系」正文必须点名「朝向关系」，否则读一条找不到另一条")


def test_frame_description_states_its_layer_boundary() -> None:
    """「关键帧实际画面」要写清效力只覆盖画面层，并注明现有守卫对两类关系都看不见（#335）。"""
    body = "\n".join(_term_body("**关键帧实际画面（frame description）**:"))
    assert body, "「关键帧实际画面」词条不见了"
    for token in ("画面层", "设定层", "看不见"):
        assert token in body, (
            f"「关键帧实际画面」的边界必须写明「{token}」——"
            "读者要能看出它的优先级管不到设定层、也没有机读守卫盯着这两类关系")
    # 补边界是**就地追加**：原有的事实源表述一条都不许丢（不删历史正文）。
    for original in ("唯一画面事实源", "分镜表只是计划", "两者冲突时一律以画面为准"):
        assert original in body, f"既有正文被改写了，原文片段「{original}」必须保留"


def test_n6_ruling_is_recorded_as_not_done_yet() -> None:
    """N6 的裁定（维持以画面为准、根因归首帧图、延后方向归 N6 自己的批次）要落在「明确不做」里（#335）。

    延后方向在 2026-11-19（#352）改成「**归 N6 自己的批次**，**不**并入共享编剧层那批」。
    旧 token「共享编剧层」靠否定句也能满足——把裁定改回「并入共享编剧层那批」时，那四个
    字仍在、用例照样绿，断言已失去区分力。所以 token 换成「归 N6 自己的批次」，并另断言
    否定形态本身在：只有「不并入」这半句还在，N6 才不会被顺回动机批次。
    """
    rulings = _section_text("明确不做")
    assert rulings, "CONTEXT.md 没有「明确不做」一节，N6 的裁定无处可落"
    for token in ("N6", "以画面为准", "首帧图", "归 N6 自己的批次"):
        assert token in rulings, (
            f"「明确不做」里的 N6 条目必须写明「{token}」——理由与延后方向缺一样，"
            "下一轮就会当成「还没发现」重新讨论一遍")
    assert "**不**并入共享编剧层那批" in rulings, (
        "N6 的延后方向必须明确「不并入共享编剧层那批」——只留「归 N6 自己的批次」"
        "仍可能被读成与动机批次同批；改回并入写法时正需要这条报红")


def test_a_section_does_not_go_back_to_prose_after_its_terms() -> None:
    """同一节内出现过词条块之后，不许再出现散文块。

    节首的散文是合法的（如「提示词格式纪律」节先讲迁移结论、再逐条给术语），但
    **词条之后**再冒出散文块，就是某条正文被从它的标题上切了下来——包括被切的那一条
    没有 ``_Avoid_:`` 的情形（那时上一条判据不响）。文件开头的引言区不属于任何节，不受此限。
    """
    bad = []
    in_section = False
    seen_term = False
    for block in _blocks(_lines()):
        if _is_section(block):
            in_section, seen_term = True, False
            continue
        if not in_section:
            continue
        if _is_heading(block):
            seen_term = True
        elif seen_term:
            bad.append(_describe(block))
    assert not bad, (
        "这些节在词条之后又出现了散文块（正文可能被从标题上切下来）：\n  "
        + "\n  ".join(bad))


# --------------------------------------------------------------------------- Q20
# `##` 节标题是 agent 检索 163KB 全文时的**唯一入口**（Q20，2026-11-29 实测：88 个会话
# 里整读 13 次、grep 定位 296 次，约 1:23）。节名一改，按旧措辞搜的那一节就整节消失，
# 而四条词条判据全是节内结构、一个字都不会响——表现是「agent 说没有这条约束」。
#
# 判据是**集合相等**，不是「包含」：
# - 改名 / 删除 → 旧名消失，报红（这是 Q20 要挡住的主形态；本仓历史上已发生过一次，
#   「防波纹约束」节在 `fec30b3` 被删、无人报错）；
# - 新增 → 也报红，逼作者把新节名补进清单。只钉「包含」的话，清单会变成只覆盖老节的
#   过期缓存，新节永远落不进检索面——那正是列表类静态守卫的典型失效形态。
# 有意改名/新增时改这份清单即可（改清单是显式动作，比「静默改名」好归因）。
_LEVEL_TWO_HEADINGS: tuple[str, ...] = (
    "## 项目流程总览（先读这一节）",
    "## 进度口径（汇报用）",
    "## 视频结构与拆段",
    "## 空间关系（画面里的「谁在哪一侧」）",
    "## 设计产物与素材库",
    "## 多参生成路线（ref2va）",
    "## 起步澄清",
    "## 阶段 1 的意见与质检",
    "## 提示词字段",
    "## 断点恢复",
    "## 调用等待与卡住",
    "## 观测与取证",
    "## 工程化守卫",
    "## 提示词格式纪律（2026-09-22 官方格式迁移）",
    "## 电影语言选词",
    "## 画幅与视频输出",
    "## 生成质量与采样配置",
    "## 主题地点守卫",
    "## 导演台生成路线（director）",
    "## 不迁清单（刻意不搬的导演台纪律）",
    "## 明确不做（本批记下、暂不实现）",
    "## 前端工作台",
    "## 历史词条归档入口（#441）",
)


def heading_problems(live: list[str], pinned: list[str]) -> list[str]:
    """节标题清单与现状的差异说明（空表＝没问题）。抽成纯函数是为了能拿造的输入自检。"""
    renamed_or_removed = [heading for heading in pinned if heading not in live]
    added = [heading for heading in live if heading not in pinned]
    duplicated = sorted({heading for heading in live if live.count(heading) > 1})

    problems: list[str] = []
    if renamed_or_removed:
        problems.append(
            "清单里的节标题在 CONTEXT.md 已找不到（改名或删除都要同步本清单，"
            "否则按旧措辞 grep 的那一节整节检索不到）：\n  "
            + "\n  ".join(renamed_or_removed))
    if added:
        problems.append(
            "CONTEXT.md 新增了未登记的 `##` 节（补进 `_LEVEL_TWO_HEADINGS`，"
            "让下一轮检索面也是完整的）：\n  " + "\n  ".join(added))
    if duplicated:
        problems.append(
            "同一个 `##` 节标题出现了不止一次（检索会落到先出现的那一节，"
            "另一节静默不可达）：\n  " + "\n  ".join(duplicated))
    return problems


def test_level_two_headings_are_pinned() -> None:
    """`##` 节标题集合必须与清单逐一相等（Q20）。

    只管 ``##`` 这一级：``###`` 子小节是节内导航，不是 agent 的检索入口（实测 grep
    命中的是 ``##`` 那一级），子小节改名不报，免得把守卫变成「动一个字就红」的噪音源。
    """
    problems = heading_problems(
        [text for text in _lines() if text.startswith("## ")],
        list(_LEVEL_TWO_HEADINGS),
    )
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# #441：CONTEXT 瘦身——历史词条迁出主文件，现行八路线分叉口径钉住
# ---------------------------------------------------------------------------
# **为什么需要新守卫**：#441 把旧圆桌 / 桥接帧 / 旧阶段 2 断点 / 旧段账等历史词条迁出
# CONTEXT.md（迁入 ``docs/research/2026-12-18-CONTEXT-历史词条归档.md`` 并在主文件留归档
# 入口），并修正「分叉只在阶段 1 之后」的错误概括（ref 在阶段 1 节点内早退、审查卡
# 不同，见研究文档 Q1/Q3 与 ``docs/agents/workbench.md``）。节清单相等判据（Q20）只保证
# 「节名集合不变」，保证不了「历史词条真的搬走了」与「错误概括真的改掉了」——后两者
# 不钉就会静默回潮：有人再往主文件贴一条桥接帧词条、或把「统一链 / 分叉只在之后」
# 写回总览，上面四条结构判据一个字也不会响。下面四条各自能单独变红，锚点全部取
# **现行真源里的原文**（研究文档 Q1/Q3 与本文件迁出清单），不复刻实现算法。


def _context_text() -> str:
    """读 CONTEXT.md 全文（新守卫共用，报错时能直接拿来比对）。"""
    return CONTEXT_PATH.read_text(encoding="utf-8")


def test_historical_terms_are_moved_out_of_context() -> None:
    """#441 迁出清单里的历史词条，必须已不在 CONTEXT.md 主文件（在归档文件里留存）。"""
    moved = (
        "**尾帧桥接（bridge frame）**:",
        "**尾帧剥离（extract tail frame)**:",
        "**锚帧来源校验（anchor provenance check）**:",
        "**交接校验（handoff check）**:",
        "**锚帧语义校验（anchor semantic check）**:",
        "**末段尾帧核验（last-frame check）**:",
        "**闸门遭遇记录（gate-log）**:",
        "**段首末帧语义核验（segment semantic check）**:",
        "**修改提示词（rewrite the segment prompt）**:",
        "**按需写段（write segment on demand）**:",
        "**段产出账（segment ledger）**:",
        "**分段规划（segment plan）**:",
        "**段尾钩子（end_hook）**:",
        "**分段锚定行**:",
        "**阶段 2 断点（stage2 checkpoint）**:",
        "**分段续跑（segment resume）**:",
        "**质量判据清单（quality criteria checklist）**:",
        "**中文摘要（summary）**:",
    )
    text = _context_text()
    still_present = [heading for heading in moved if heading in text]
    assert not still_present, (
        "这些历史词条按 #441 已迁出 CONTEXT.md 主文件（现行八路线术语与归档入口才留），"
        "又贴回来等于旧链重新冒充现行口径：\n  " + "\n  ".join(still_present))
    # 归档入口必须在主文件里、且归档文件真的存在（悬空入口＝读者按指针找不到东西）。
    archive = CONTEXT_PATH.parent / "docs/research/2026-12-18-CONTEXT-历史词条归档.md"
    assert archive.is_file(), f"归档文件不见了，主文件的归档入口悬空：{archive}"
    assert "2026-12-18-CONTEXT-历史词条归档.md" in text, (
        "CONTEXT.md 里必须留一条归档入口，指到迁出词条的归档文件落点")


def test_ref_early_exit_and_review_card_difference_are_stated() -> None:
    """ref 的「阶段 1 节点内早退」与审查卡差异必须写明（#441 修正错误概括的 AC 本体）。

    旧概括是「八条路线共用统一阶段 1 链，分叉只在阶段 1 之后」——它漏了两件事：
    ref 在 ``parallel_image_prompts`` 等节点内早退（不产逐镜词/帧词，见研究文档
    `## 4. base 多参` 后台第 2 步），且 ref 的阶段 1 审查卡是单卡 ``stage1_review``，
    不是主流两卡（研究文档 Q1/Q3 与「岔路总览」表）。下面逐个钉这两个事实词。
    """
    text = _context_text()
    for token in ("节点内早退", "stage1_review", "审查卡"):
        assert token in text, (
            f"「ref 在节点内早退、审查卡不同」必须写明「{token}」——"
            "只留「共用统一链」会让读者以为 ref 与主流两卡同路（#441）")


def test_no_unified_chain_fork_after_stage1_claim() -> None:
    """错误概括「共用统一阶段 1 链，分叉只在阶段 1 之后」不许再出现在 CONTEXT.md（#441）。"""
    offenders = [
        line
        for line in _context_text().splitlines()
        if "分叉只在阶段 1 之后" in line
    ]
    assert not offenders, (
        "「分叉只在阶段 1 之后」是 #441 要修正的错误概括（ref 在节点内早退、"
        "审查卡不同），又出现即回潮：\n  " + "\n  ".join(offenders[:5]))


def test_heading_guard_reports_a_rename_and_an_addition() -> None:
    """反例自检：改名、删除、新增三种形态都必须报出来（永不为红＝没有）。"""
    pinned = ["## 甲", "## 乙"]

    # 改名（等价于删除旧名 + 新增新名，两条都要出现在说明里）
    problems = heading_problems(["## 甲", "## 丙"], pinned)
    assert len(problems) == 2
    assert "## 乙" in problems[0] and "## 丙" in problems[1]

    # 纯新增
    assert "## 丙" in "\n".join(heading_problems(["## 甲", "## 乙", "## 丙"], pinned))

    # 重名：检索会落到先出现的那一节
    assert "不止一次" in "\n".join(heading_problems(["## 甲", "## 甲", "## 乙"], pinned))

    # 完全对齐时不报
    assert heading_problems(["## 甲", "## 乙"], pinned) == []
