"""已删符号不得复活、不得再作生产接线——墓碑残留扫描守卫（retro 2026-12-14，#405 收尾）。

为什么要有这条守卫：#405 八票删符号时只在各票 `fast` 清单里跑秒级用例，拆回 main
跑 `full` 才爆出 187 条存量红——已删生产面（整片组装出口、整片角色、独立声音
角色）的测试行为残引用当时没有一处机检，绿一直绿到收尾。这一条把「已删符号只许
在墓碑文件里以断言形态出现」变成秒级结构判据，删符号的同一票就当场被拦。

这是带**自检**的守卫（与 `test_network_guard.py` 同族）：本文件自检用例会构造临时
仓库种入残引用并断言扫描报红；扫描逻辑本身只是纯函数 `scan()`，自检直接调它——
「扫描器坏了也不红」在自检条里露头，而不是在下一轮删除里露头。

判据是**词形扫描真代码面**，不是 AST：

- 符号表（`RETIRED_SYMBOLS`）钉的是**精确标识符**（只认裸词，现行角色
  `image_prompt_engineer` / `frame_prompt_engineer` 不算）。扫描面取 `tokenize` 的
  NAME / STRING / COMMENT token 覆盖的行，**跳过字符串字面量的内部字节**与
  docstring：行内注释里的「已删」叙述、报错文案里的字面量都可能合法提及已删符号
  （墓碑存根本身如此），扫叙述面只会恒红；但注释里写「原挂某已删符号」的夹具残引
  用形态（#405 存量清理当年的 187 条即此类）靠 STRING/NAME 面照样命中。
  ⚠️ 这是取舍不是疏漏：注释提及面放行，牺牲的是「注释级残引用」这一小类，
  换来守卫不恒红。注释里的残引用靠复审与删除票自查，不靠本条。
- `src/` 面：已删符号**不许以 NAME 出现**。墓碑存根的函数定义名是唯一例外
  （放行细则在 `SRC_ALLOW`，逐行写清为什么；存根报错文案是 STRING、不计）。
- `tests/` 面：已删符号只许出现在 `TOMBSTONE_TESTS` 白名单文件（墓碑断言文件）；
  其余文件以 NAME 或 STRING 字面量（角色名字符串）命中即红。断言面里
  `"已删角色" not in calls` 这类**合法墓碑断言**散落在十余个既有测试文件里
  （#405 存量清理落点的形态），它们恰恰是「已删行为不再发生」的证据——这类
  断言红了等于误伤证据。故 `tests/` 面只拦 NAME token（真调用/真引用），
  STRING 字面量里的角色名放行；真调用已删符号的桩挂载（`pipeline.run_stage2`
  之类属性引用）走 NAME 面，照样命中。
- 变异检验在 `scripts/mutation_check.py` 的
  `retired_symbol_guard_disabled` 条：把本守卫符号表清空（开关关），
  本条主用例（`RETIRED_SYMBOLS` 非空断言）必须红——「永不为红＝没有」。

为什么符号表只收已删的**角色/函数名**、不收已删产物文件名：产物名还有旧会话兼容
读路径（工作台登记表保留常量），扫它会误伤真生产代码；角色与函数名一旦删除即
全称死亡，扫它们无假阳性。符号表自身（本文件）列在 `tests/` 白名单外豁免：
本文件是扫描器本体，`RETIRED_SYMBOLS` 里的字面量是判据数据不是残引用——
豁免方式为文件自列（`SELF_TEST`），自检用例钉住豁免范围只此一处。
"""
from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SELF_TEST = "tests/test_retired_symbol_guard.py"

# 已删符号表（精确标识符；#405 删除面）：复活或再被接线即红。加新符号时在本行
# 写清删除来源（issue 号＋ADR）——删符号的同一票必须把符号加进来，否则这条守卫
# 守的只是上一轮的尸体。
RETIRED_SYMBOLS: tuple[str, ...] = (
    "prompt_engineer",        # 整片组装角色，#410 全删（ADR 0045 决定 1）
    "run_stage2",             # 整片先写再拆出口，#410 只剩墓碑存根
    "_make_finalize_node",    # 整片终检工厂，#410 删除
    "sound_designer",         # 独立声音角色，#409 随独立声音步下线
    "composer",               # 独立配乐角色，#409 随独立声音步下线
    "build_roundtable",       # 圆桌子图本体工厂，#435 删除（ADR 0045 决定 3）
)

# tests/ 白名单：墓碑断言文件——已删符号只许在这里以「断言不存在 / 断言大声失败」
# 形态出现（NAME 面引用）。新增文件不得往里加：墓碑断言的家只有这几张在案文件，
# 扩白名单＝给新残引用开后门，必须走复审。本守卫文件自身另行豁免（见 SELF_TEST）。
TOMBSTONE_TESTS: frozenset[str] = frozenset({
    # 文件头点名退役处理：两条翻墓碑断言（工厂不存在、整片出口大声失败直调）。
    "tests/test_state_single_sided_fields.py",
    # #410 下线守卫专文件：钉整片角色不在链/装配清单。
    "tests/test_mainstream_whole_film_retired_410.py",
    # #409 下线守卫专文件：钉独立声音两角色不在链/折叠/装配面。
    "tests/test_mainstream_roundtable_sound_retired_409.py",
    # 整片精修环墓碑直调三处（intake/qa/refine 三环已删断言）。
    "tests/test_frame_sanity.py",
    # #406 AC 翻转钉子：整片角色不在旧链（#410 全删后的口径）。
    "tests/test_mainstream_pipeline_406.py",
    # ref 段词面：整片出口墓碑直调一条（checkpoint 面已删断言）。
    "tests/test_ref_route_prompts.py",
})

# src/ 放行行（路径 → 行内须含的子串）：墓碑存根本体定义行。只放行 `def` 行这一处
# NAME 出现，其余 src NAME 命中一律红——收窄到「哪一行因为什么原因存在」。存根的
# 报错文案是 STRING token（#410 墓碑在案），不在 NAME 面内，不需要放行项。
SRC_ALLOW: dict[str, tuple[str, ...]] = {
    "src/minimax_h3_prompt/graph/pipeline.py": (
        "def run_stage2(",  # 墓碑存根本体（#410）：被三条墓碑用例钉住的存根定义行
    ),
}

_WORD = {sym: re.compile(r"(?<![A-Za-z0-9_])" + re.escape(sym) + r"(?![A-Za-z0-9_])")
         for sym in RETIRED_SYMBOLS}


def _hits(relative: str, text: str) -> list[str]:
    """本文件 NAME 残引用清单：逐 NAME token 串与符号表精确相等才算命中。

    只认 token 串本身（不是整行正则）——字符串字面量里的符号名是 STRING 内容、
    不在 NAME token 里，天然放行；`image_prompt_engineer` 是另一个 NAME token，
    与表内裸词不相等、不算。这是「墓碑断言里的字符串角色名放行、真调用命中」
    的取舍落点。tokenize 失败退回行级词形扫描并在注释里点名（测试文件语法错
    会被 pytest 自己先炸，退路只可能来自 src 的个别文件）。
    """
    lines = text.splitlines()
    allow = SRC_ALLOW.get(relative, ())

    def _line_ok(no: int) -> bool:
        if not (1 <= no <= len(lines)):
            return False
        return not any(sub in lines[no - 1] for sub in allow)

    out: list[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        for no, line in enumerate(lines, 1):
            if not _line_ok(no):
                continue
            for sym, pat in _WORD.items():
                if pat.search(line):
                    out.append(f"{relative}:{no} [{sym}] {line.strip()[:90]}")
        return out
    symbol_set = set(RETIRED_SYMBOLS)
    for tok in tokens:
        if tok.type == tokenize.NAME and tok.string in symbol_set:
            no = tok.start[0]
            if not _line_ok(no):
                continue
            out.append(f"{relative}:{no} [{tok.string}] {lines[no - 1].strip()[:90]}")
    return out


def scan(root: Path = ROOT) -> list[str]:
    """全仓扫已删符号 NAME 残引用；返回命中清单（空＝干净）。"""
    bad: list[str] = []
    for base in ("src", "tests"):
        for path in sorted((root / base).rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            if base == "tests" and (relative in TOMBSTONE_TESTS or relative == SELF_TEST):
                continue
            bad += _hits(relative, path.read_text(encoding="utf-8", errors="replace"))
    return bad


def test_no_retired_symbol_outside_tombstone_files() -> None:
    """已删符号只许在墓碑文件里以断言形态出现（retro 2026-12-14，#405 收尾）。"""
    assert RETIRED_SYMBOLS, "符号表清空＝守卫被关（变异存活面）——不许静默放行"
    bad = scan()
    assert not bad, (
        "已删符号在墓碑文件之外被引用（复活或残接线）：\n  "
        + "\n  ".join(bad)
        + "\n改法：生产接线改挂现行接缝；已删行为断言翻墓碑断言（进 "
        "TOMBSTONE_TESTS 既有文件）或整条删除并在文件头点名。")


def test_scan_detects_a_planted_reference(tmp_path: Path) -> None:
    """自检：种一个残引用，扫描必须报红——防「扫描器坏了也不红」的永假绿。"""
    (tmp_path / "src" / "x").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    bad_src = 'def f():\n    return prompt_engineer  # 种的残引用：应被报\n'
    (tmp_path / "src" / "x" / "bad.py").write_text(bad_src, encoding="utf-8")
    bad_test = 'from minimax_h3_prompt.graph import pipeline\npipeline.run_stage2({})\n'
    (tmp_path / "tests" / "test_bad.py").write_text(bad_test, encoding="utf-8")
    bad = scan(tmp_path)
    assert len(bad) == 2, bad
    # docstring 与字符串字面量里的提及放行（叙述面）：清掉种的引用后应干净。
    (tmp_path / "src" / "x" / "bad.py").write_text(
        '"""prompt_engineer 已删（#410）——这行放行。"""\nX = "run_stage2"\n',
        encoding="utf-8")
    (tmp_path / "tests" / "test_bad.py").write_text('X = "sound_designer"\n', encoding="utf-8")
    assert scan(tmp_path) == []


def test_this_guard_itself_is_in_the_fast_tier() -> None:
    """守卫自己也得挂快档（#370 同族）：漏挂就退化成全量才跑到。"""
    check = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert SELF_TEST in check, (
        f"{SELF_TEST} 自身必须进 scripts/check.sh 的 FAST_TESTS")
