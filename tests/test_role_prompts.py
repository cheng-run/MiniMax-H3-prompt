"""Agent 角色提示词（``src/minimax_h3_prompt/prompts/*.md``）与官方规范的一致性。

这些 .md 是 LLM 直接读到的文本——它们说错话，产出就跟着错，而链条上没有别的东西会报红。

2026-09-23（issue #8）的教训：`prompt_engineer.md` 把官方**明令要求**的 edge-stability 句
列为「自创结构」禁令，而同一批改动里分段模板又必须要求它——同一句话，一处禁一处要。
本文件钉住两条：

1. 「角色提示词不得与官方规范相反」（issue #8）；
2. 「官方原文只准有一处可写来源，角色 .md 只留指针、原文由加载处注入」（issue #35）——
   #410 整片出口删后，这条钉的是 ``per_shot_writer`` 一份（原文块唯一注入面）。
   第 2 条原先靠人工抄写维持，而抄写会漂移：本文件因此**同时**钉住「原文到得了模型眼前」
   （查加载口返回值）与「.md 里没有第二份手抄」（查文件本身）。
"""
import re
from pathlib import Path

from minimax_h3_prompt.agents import (
    OFFICIAL_VERBATIM_MARKER,
    OFFICIAL_VERBATIM_ROLES,
    load_role_prompt,
)
from minimax_h3_prompt.tools.h3_validator import ALIGN_TEMPLATES, EDGE_STABILITY_SENTENCE

# 与加载口各自独立地定位 .md：刻意不用 agents.PROMPTS_DIR，免得「目录常量写错」时两边一起错
PROMPTS_DIR = Path(__file__).parents[1] / "src" / "minimax_h3_prompt" / "prompts"


def test_per_shot_writer_requires_edge_stability_sentence():
    """逐镜写词工程师必须要求块尾 edge-stability 句，且不得再禁它。

    原钉 ``prompt_engineer``（整片组装出口，#410 已删、提示词文件同删）——
    官方原文的注入面随 #406/#413 收口到 ``per_shot_writer``（唯一
    ``OFFICIAL_VERBATIM_ROLES``），钉它的理由不变：这份 .md 一旦转头禁了
    官方明令的原句，产出跟着错还不报红（issue #8 教训原文）。
    """
    prompt = load_role_prompt("per_shot_writer")

    assert EDGE_STABILITY_SENTENCE in prompt, \
        "per_shot_writer.md 未要求 edge-stability 原句（每个镜头块都要以此收尾）"
    # 这份 .md 不该再用「防波纹咒语」框架提它——那正是 2026-09-22 误判的原话，
    # 留着它会把这个要求重新读成自创结构
    assert "防波纹" not in prompt, \
        "per_shot_writer.md 仍以「防波纹咒语」框架描述官方要求（那不是自创结构）"


def test_per_shot_writer_carries_every_official_verbatim_line():
    """逐字符原文必须**到达**加载口返回值：三行对齐指令 + edge-stability 原句，逐字符在场。

    缝在加载口：`load_role_prompt` 的返回值就是进 system prompt 的那份文本（#30 Testing
    Decisions 缝 1）。四条都要：少一条就有一种变体的首行、或每个镜头块的收尾句没依据。
    角色名单随 #410 删除翻转：整片出口下线后 ``per_shot_writer`` 是唯一
    拿到原文块的角色（``OFFICIAL_VERBATIM_ROLES``，#406）。
    """
    prompt = load_role_prompt("per_shot_writer")

    for variant, line in ALIGN_TEMPLATES.items():
        assert line in prompt, f"per_shot_writer 拿不到 {variant} 首行对齐指令原文"
    assert EDGE_STABILITY_SENTENCE in prompt, "per_shot_writer 拿不到 edge-stability 原句"


def test_official_verbatim_block_stays_off_other_roles():
    """没拿原文块的角色就是拿不到——与词表白名单同一纪律：不声明即拿不到。

    甄别判据是「这个角色会不会自己逐字符写这段原文」：审查 / 质检角色是拿校验器工具去判，
    写段那两条路径是代码拼的请求（`segment_prompts` 直接插值常量），都不需要这条注入。
    全线加白名单会让每个角色的上下文都背上四段与自己无关的英文原文。
    """
    for role in ("qa", "storyboard", "cinematographer"):
        assert EDGE_STABILITY_SENTENCE not in load_role_prompt(role), \
            f"{role} 不该拿到官方原文块"


def test_every_declared_role_leaves_a_pointer_to_the_injected_block():
    """白名单里**每个**角色的 .md 都要留下指向注入块的指针。

    只钉 prompt_engineer 一份的写法有个口子：将来往 ``OFFICIAL_VERBATIM_ROLES`` 里加角色
    却忘了在它的 .md 里写指针，原文虽然送出去了、模型却不知道文末那块是干什么用的，
    而没有任何东西会报红。判据取 ``OFFICIAL_VERBATIM_MARKER``——改块标题而不改 .md 指针、
    或反之，同样报红。
    """
    for role in sorted(OFFICIAL_VERBATIM_ROLES):
        text = (PROMPTS_DIR / f"{role}.md").read_text(encoding="utf-8")
        assert OFFICIAL_VERBATIM_MARKER in text, \
            f"{role}.md 没有指向加载处注入块（{OFFICIAL_VERBATIM_MARKER}）的指针"


# .md 里「见文末【…原文】」形式的指针。只认方括号里以「原文」收尾的写法——那是
# 指针正在点名注入块的唯一形状，比较目标取自 ``OFFICIAL_VERBATIM_MARKER``。
_POINTER = re.compile(r"【[^】]*原文】")


def test_pointer_sentences_name_the_injected_block_verbatim():
    """指针必须逐字等于注入块标题：指向一半在文本上完全合法，模型却找不到那一块。

    2026-11-01 复审实测：``prompt_engineer.md`` 写着「见文末【逐字符原文】」，而注入块
    标题是「【官方逐字符原文】」。旧用例只断言标记串**出现过**（:14 的指针就满足），
    于是这条断链没有东西会报红——指针等于没写。
    """
    for path in sorted(PROMPTS_DIR.glob("*.md")):
        pointers = set(_POINTER.findall(path.read_text(encoding="utf-8")))
        wrong = pointers - {OFFICIAL_VERBATIM_MARKER}
        assert not wrong, (
            f"{path.name} 的指针没有逐字指向注入块：{sorted(wrong)}"
            f"（应为 {OFFICIAL_VERBATIM_MARKER!r}）")


# ── 剧情层体裁声明「三跳」（issue #129 / L1-01、L1-10、L1-11） ──
# 一行文本跨三个角色传递：编剧写 → 分镜师原样抄 → 规划师读。三处任何一处丢掉行前缀，
# 链路就断，而链条上没有别的东西会报红（没有人核对分镜表首行是不是编剧原话）。
# 判据只取一个常量：提示词里「形式：」的写法三处必须一致；档名与段数带也只在
# 编剧/规划师两端各出现一次，改一端不改另一端必须报红。
FORM_LINE_PREFIX = "形式："
GENRE_TIERS = ("单段", "短叙事", "长叙事")


def _prompt_text(role: str) -> str:
    return (PROMPTS_DIR / f"{role}.md").read_text(encoding="utf-8")


def test_genre_form_line_chain_closes_across_three_roles():
    """编剧写、分镜师原样抄、规划师读——断在哪一跳这里就红在哪一跳。"""
    writer = _prompt_text("screenwriter")
    board = _prompt_text("storyboard")
    planner = _prompt_text("segment_planner_director")

    assert FORM_LINE_PREFIX in writer, "编剧提示词没有要求写体裁声明行"
    for tier in GENRE_TIERS:
        assert tier in writer, f"编剧提示词没列出体裁档「{tier}」"
    assert FORM_LINE_PREFIX in board, "分镜师提示词没有要求抄写体裁声明行"
    assert "原样" in board, "分镜师提示词没写「原样抄写」（抄写而非重写是 #129 的判据）"
    assert FORM_LINE_PREFIX in planner, "规划师提示词没有读取体裁声明行"
    for tier in GENRE_TIERS:
        assert tier in planner, f"规划师提示词没给出体裁档「{tier}」的段数带"
    # 缺声明时的兜底必须写死在规划师里；「短叙事」这一档名也承自同一条链路
    assert "兜底" in planner and "短叙事" in planner and "2–6 段" in planner, \
        "规划师缺「无声明按短叙事（2–6 段）兜底」的口径"


def test_structural_and_shot_layer_rules_land_in_their_roles():
    """结构层落导演 / 镜头层落分镜师 / 段层落规划师——错位或漏条都报红。"""
    # 导演的结构纪律自 #402 起住在 ``quality_criteria.py``，经 ``load_role_prompt``
    # 的占位符替换才到模型眼前；读渲染后的文本才是「模型实际收到的那份」。
    vid = load_role_prompt("director")
    board = _prompt_text("storyboard")
    planner = _prompt_text("segment_planner_director")

    # 结构层四条（L1-02…L1-05）：场景转向 / 价值反转次数 / 动机可回溯 / 位置变化前先交代
    for phrase in ("每一场", "价值反转", "触发点", "先交代"):
        assert phrase in vid, f"导演提示词缺结构层条目关键词「{phrase}」"

    # 镜头层三条（L1-07…L1-09）：一镜一维度 / 只变距离角度改用运镜 / 3–8 秒且不得均分
    assert "一个维度" in board, "分镜师提示词缺「一镜只承载一个维度」"
    assert "改用机位运动" in board, "分镜师提示词缺「只变距离或轻微角度就改用运镜」"
    assert "3–8 秒" in board and "均分" in board, "分镜师提示词缺镜头长度带或均分禁令"

    # 段层（L1-11…L1-13）：4–15 秒单段带与 end_hook 必须与起点不同
    assert "4–15 秒" in planner, "规划师提示词缺 4–15 秒段长带"
    assert "end_hook" in planner, "规划师提示词缺 end_hook 约束"


def test_planner_forbids_a_fake_camera_cut_at_the_same_location():
    """`camera_cut` 必须换空间/时间，同一地点再切一次＝假切镜（P3，2026-11-02 验收）。

    #137 实跑：段1 停在便利店雨棚，段2 又判 `camera_cut` 切到同一个雨棚——切镜没有
    带来任何新信息，尾帧词也被迫从「站立/手插袋」大改成「骑行离开」。规划器违反的是
    它自己的类型契约，而当时提示词里没有一句拦它。
    """
    planner = _prompt_text("segment_planner_director")

    assert "假切镜" in planner, "规划师提示词没有点名「假切镜」这种错误"
    assert "同一地点" in planner and "camera_cut" in planner, \
        "规划师提示词没写「同一地点不许用 camera_cut」"
    assert "换空间" in planner or "换时间" in planner, \
        "规划师提示词没写 camera_cut 的判据（换空间或换时间）"


def test_storyboard_forbids_pasting_wordlist_examples_with_picture_refs():
    """分镜表不得照抄词表例句，也不得写 `Picture N` 落点句（P9，2026-11-02 验收）。

    #138 实跑：分镜表末行多出一句「The push-in settles into the pose … established by
    Picture 2 …」——来源是 `knowledge/film-language-video.md:57` 的官方例句被原样抄走。
    剧情链阶段没有 Picture 编号，这句会随分镜表进后续请求。
    """
    board = _prompt_text("storyboard")

    assert "照抄" in board, "分镜师提示词没禁止照抄词表例句"
    assert "Picture N" in board, "分镜师提示词没点名不许写 Picture N 落点句"


def test_no_role_prompt_md_hardcodes_official_text():
    """角色 .md 一律不得再手抄官方原文（issue #35）——原文只留指针，由加载处注入。

    为什么要查**文件**而不是加载口：注入块本来就该出现在返回值里（上一条用例钉它），
    这条钉的是「第 2 份可写来源已经消失」。判据只能是文件本身——手抄的那份若留着，
    改了常量它不会跟着动，而返回值里两份都在场，谁也看不出哪份是旧的。
    """
    hardcopies = (EDGE_STABILITY_SENTENCE, *ALIGN_TEMPLATES.values())

    for path in sorted(PROMPTS_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        for copied in hardcopies:
            assert copied not in text, \
                f"{path.name} 仍手抄着官方原文：{copied[:48]}…（应改为指针，原文由加载处注入）"

    # 指针必须留下——「见官方规范」这种含糊说法指不到注入块，模型不知道文末那块是干嘛的。
    # 逐角色的指针由 test_every_declared_role_leaves_a_pointer_to_the_injected_block 钉住。


# ── 编剧层动作动机（#351 / spec #349 C2-2） ──
# 三条路线（base／ref／导演台）共用同一个编剧阶段：编剧层不要求动机，下游没有
# 一处补得回来。#350 基线实测改前戏剧动机 1/20（base 0/9），缺的是「动机的表述」，
# 不是「动作太多」——所以这里钉两条：既要求写出想要什么／为什么此刻做，也要求
# 取不到动机时写无动作状态，不许硬塞小动作。


def test_screenwriter_actions_carry_their_motive():
    """编剧层动作条目必须要求动机，且**允许短题面自补、要求标注来源**（#401）。

    #401 把旧口径「动机只能取自三处输入、不得为动机发明动作」删掉了——它把短题面
    （只给标题）压成停顿式流水账。新口径：输入不够时允许补全事件/动作/动机，但补的
    动机要逐条标注来源，供下游质检分清「输入里有的」与「补的」；补不出时仍写无动作
    状态而不是硬塞小动作。

    判据取 ``load_role_prompt`` 的返回值（模型眼前的系统提示），不查文件本身：
    加载口若哪天把这段摘掉，查文件的断言会照绿（同 #30 缝 1）。只做子串断言，
    不钉整段措辞——措辞会漂。
    """
    prompt = load_role_prompt("screenwriter")

    assert "想要什么" in prompt and "为什么此刻做" in prompt, \
        "编剧提示词没要求动作读得出「想要什么／为什么此刻做」"
    assert "允许你按人物与故事逻辑补全事件、动作与动机" in prompt, \
        "编剧提示词没放开短题面自补（#401 要的正是不再被「不得发明」压成流水账）"
    assert "逐条标注来源" in prompt, \
        "编剧提示词没要求给补全的动机标注来源 → 下游分不清输入与补全"
    assert "无动作状态" in prompt, \
        "编剧提示词缺「真补不出动机就写无动作状态」的兜底"
    assert "不得为动机发明输入里没有的动作" not in prompt, \
        "旧禁令又回来了——它正是 #401 要删的那条闸"


def test_screenwriter_declares_the_skeleton_objections_block():
    """编剧提示词必须要求「骨架异议清单」机器可读块（#401 AC2）。

    判据同样取加载后的系统提示；围栏标签从解析器常量取，不重抄字面量。
    """
    from minimax_h3_prompt.script_objections import OBJECTIONS_FENCE

    prompt = load_role_prompt("screenwriter")
    assert "骨架异议清单" in prompt, "编剧提示词没要求产出骨架异议清单"
    assert OBJECTIONS_FENCE in prompt, \
        "编剧提示词缺机器可读围栏标签 → 异议块解析器永远收不到东西"
# ── 叙事弧正交开关（#403 / spec #400「叙事弧正交开关」） ──
# 观察流题材（如「一个没什么事的下午」式纯生活记录）不该被硬拗成弧光故事。开关挂在
# 体裁三档**之外**：导演阐述裁定并登记、编剧抄进剧本独立一行、分镜师原样抄、规划师
# 取段只读 `形式：` 不读它。它不是第四档体裁——改它不许动三档枚举与段数带。
# 判据只取一个前缀常量：三处写法必须一致；两档枚举在导演／编剧两端逐字出现。
NARRATIVE_ARC_PREFIX = "叙事弧："
NARRATIVE_ARC_STATES = ("开", "关")


def test_narrative_arc_switch_sits_outside_the_genre_line():
    """开关三跳（导演登记→编剧抄写→分镜师原样抄），且规划师取段不读它（#403 AC1/AC3）。

    为什么钉提示词而不是跑管线：本仓对这两条结构纪律没有代码级校验器，豁免能否生效
    唯一取决于模型眼前的系统提示——提示词没说「关档豁免」，模型就会继续对生活流硬拗弧光。
    """
    director = _prompt_text("director")
    writer = _prompt_text("screenwriter")
    board = _prompt_text("storyboard")
    planner = _prompt_text("segment_planner_director")

    # 第一跳：导演阐述按题材裁定并登记两档
    assert NARRATIVE_ARC_PREFIX in director, "导演提示词没有登记叙事弧开关"
    for state in NARRATIVE_ARC_STATES:
        assert f"{NARRATIVE_ARC_PREFIX}{state}" in director, \
            f"导演提示词没有列出叙事弧档「{state}」"

    # 第二跳：编剧把它抄进剧本，且明确独立成行、与体裁声明正交
    assert NARRATIVE_ARC_PREFIX in writer, "编剧提示词没有要求写叙事弧开关行"
    for state in NARRATIVE_ARC_STATES:
        assert f"{NARRATIVE_ARC_PREFIX}{state}" in writer, \
            f"编剧提示词没有列出叙事弧档「{state}」"
    assert "正交" in writer and "另起一行" in writer, \
        "编剧提示词没有钉死「开关独立成行、与体裁声明正交」"

    # 第三跳：分镜师原样抄写，既不并进 `形式：` 行也不丢
    assert NARRATIVE_ARC_PREFIX in board, "分镜师提示词没有要求抄写叙事弧开关行"
    assert "原样" in board, "分镜师提示词没写「原样抄写」叙事弧开关行"

    # 规划师取段只读 `形式：`，明确不读开关（承诺「不改规划师取段逻辑」）
    assert NARRATIVE_ARC_PREFIX in planner, "规划师提示词没有点名叙事弧开关行"
    assert "不参与" in planner and "段数" in planner, \
        "规划师提示词没写「叙事弧开关不参与段数判定」"


def test_narrative_arc_off_exempts_turn_and_reversal_only():
    """关档只豁免「每场转向」「价值反转次数」两条，开档照常（#403 AC2）。

    两条原要求仍留在提示词里——豁免是受控例外，不是把结构纪律整条删掉：开档（默认）
    时观察流以外的题材照样要满足，删掉就等于对叙事片也放水。
    """
    director = _prompt_text("director")

    # 两条原要求仍在（开档照常）
    assert "每一场" in director and "转向" in director, "导演提示词缺「每场转向」原要求"
    assert "价值反转" in director, "导演提示词缺「价值反转次数」原要求"

    # 关档豁免句：点名档位与豁免；开档写明照常
    assert f"{NARRATIVE_ARC_PREFIX}关" in director, "导演提示词没有 `叙事弧：关` 档位"
    assert "豁免" in director, "导演提示词没写 `叙事弧：关` 对两条的豁免"
    assert f"{NARRATIVE_ARC_PREFIX}开" in director and "照常" in director, \
        "导演提示词没写 `叙事弧：开` 时两条照常生效"
