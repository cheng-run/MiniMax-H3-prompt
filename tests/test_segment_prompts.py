"""prompt 按镜头拆分与逐段重写测试（纯文本逻辑，不依赖资产库）。"""
from pathlib import Path

import pytest

from minimax_h3_prompt.segment_prompts import (
    is_degenerate_durations,
    rewrite_segment_prompt,
    shots_from_prompt,
    split_shots_from_prompt,
)

SAMPLE_PROMPT = """subject_definitions: <Subject 1> a paper plane.

summary: [任务类型] FL2VA test.

retention_analysis: keep the plane consistent.

For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.

[Shot 1] Live-action, the plane glides over a wheat field at dusk.
[Shot 2] At 00:05.000, the camera cuts to the plane diving through clouds.
[Shot 3] At 00:10.000, the shot cuts to the plane landing on a sill.

overall_soundscape: soft wind and distant birds.

non_diegetic_music: gentle piano.
"""


BARE_TIMESTAMP_SAMPLE = """[Shot 1] Close-up of a woman at the door.
At 00:05.000, a cut to the hallway.
At 00:10.000, the hallway is empty.

overall_soundscape: quiet room.

non_diegetic_music: piano.
"""


def test_split_shots_with_bare_timestamps():
    """LLM 漏标 [Shot N]、只写行首 At MM:SS.mmm 时，拆分器应自动补标镜头号。"""
    segments = split_shots_from_prompt(BARE_TIMESTAMP_SAMPLE, total_duration=12.0)
    assert [s.shot_number for s in segments] == [1, 2, 3]
    assert [s.start_seconds for s in segments] == [0.0, 5.0, 10.0]
    # 拆分后的单段里时间戳归零
    assert "At 00:05.000" not in segments[1].text
    assert segments[1].text.count("[Shot 2]") == 1


def test_split_shots_basic():
    segments = split_shots_from_prompt(SAMPLE_PROMPT)
    assert [s.shot_number for s in segments] == [1, 2, 3]
    # 每段都含全局前缀与声音后缀
    for segment in segments:
        assert "subject_definitions:" in segment.text
        assert "overall_soundscape:" in segment.text
        assert "non_diegetic_music:" in segment.text
    # 每段只含自己的镜头块（指令行里的交叉引用 `(from [Shot 1])` 允许保留）
    assert "[Shot 1] Live-action" not in segments[0].text or segments[0].shot_number == 1
    assert "[Shot 1] Live-action" not in segments[1].text
    assert "[Shot 2]" not in segments[0].text
    assert "[Shot 1] Live-action" not in segments[2].text
    # 时间戳归零：块首绝对时间戳被移除
    assert "At 00:05.000" not in segments[1].text
    assert "At 00:10.000" not in segments[2].text
    assert segments[1].text.count("[Shot 2]") == 1


def test_split_shots_single_or_empty():
    assert split_shots_from_prompt("") == []
    single = split_shots_from_prompt("just one prompt without shots")
    assert len(single) == 1
    assert single[0].text.startswith("just one prompt")


def test_shots_from_prompt_infers_durations():
    shots = shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    assert [s.shot_id for s in shots] == ["SH001", "SH002", "SH003"]
    assert [s.duration_seconds for s in shots] == pytest.approx([5.0, 5.0, 2.0])
    assert shots[1].previous_shot_id == "SH001"
    assert shots[2].start_state_derived_from == "SH002"
    assert shots[0].previous_shot_id == ""
    assert "wheat field" in shots[0].action


def test_shot_prompt_carries_time_window():
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    assert [s.start_seconds for s in segments] == [0.0, 5.0, 10.0]
    assert [s.duration_seconds for s in segments] == pytest.approx([5.0, 5.0, 2.0])


def test_rewrite_segment_prompt_uses_llm_and_window():
    class FakeLLM:
        def __init__(self):
            self.last_request = ""
        def invoke(self, request, config=None):
            self.last_request = request
            return "For the target video ... [Shot 1] rewritten, scoped."

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewritten = rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert rewritten.startswith("For the target video")
    assert "5s" in llm.last_request  # 时间窗已传入（整数秒格式）
    assert "Shot 2" in llm.last_request


def test_rewrite_segment_prompt_fallback_on_llm_error():
    class BrokenLLM:
        def invoke(self, request, config=None):
            raise RuntimeError("quota exhausted")

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    assert rewrite_segment_prompt(segments[0], SAMPLE_PROMPT, BrokenLLM()) is None


def test_is_degenerate_durations():
    assert is_degenerate_durations([5.0, 5.0, 5.0]) is True
    assert is_degenerate_durations([5.0, 5.0]) is False       # 不足 3 镜不判定
    assert is_degenerate_durations([4.0, 6.0, 5.0]) is False
    assert is_degenerate_durations([]) is False


def test_storyboard_uniform_durations_warning():
    """_shot_durations_from_table 应把时间戳镜头表展开为逐镜头时长。"""
    from minimax_h3_prompt.graph.nodes import _shot_durations_from_table

    table = (
        "[Shot 1] opens.\n"
        "[Shot 2] At 00:05.000, mid.\n"
        "[Shot 3] At 00:10.000, close-up.\n"
    )
    durations = _shot_durations_from_table(table, total_duration=15.0)
    assert durations == [5.0, 5.0, 5.0]
    assert is_degenerate_durations(durations) is True


# ---------------------------------------------------------------------------
# T2（issue #3）：soundscape/music 按段重写为英文摘要句（官方 §4.6/§4.7），
# 删除时间窗裁切措辞
# ---------------------------------------------------------------------------

class FakeLLM:
    def __init__(self, reply="rewritten"):
        self.last_request = ""
        self._reply = reply

    def invoke(self, request, config=None):
        self.last_request = request
        return self._reply


def test_rewrite_instruction_no_crop_wording():
    """回退流重写指令不再要求「按时间窗裁切/删除」，改为按段重写英文摘要句。"""
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    request = llm.last_request
    assert "一律删除" not in request
    assert "只保留本段时间窗内" not in request
    # 官方 §4.6/§4.7 纪律：英文摘要句 + 句数上限 + 无时间戳
    assert "1-4" in request
    assert "1-3" in request
    assert "English" in request
    assert "no timestamps" in request or "无时间戳" in request


def test_rewrite_instruction_asks_rewrite_not_crop():
    """指令语义是「为本段重写」而非「从整条裁出」。"""
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    request = llm.last_request
    assert "按段重写" in request or "rewrite" in request.lower()


def test_segment_paths_no_longer_carry_the_coexist_ban():
    """三条写段路径都不得再带「快机位 + 多拍」共存禁令，且都要保留「机位速度按剧情选」。

    2026-10-26 用户裁定：那条禁令是为旧模型 + 旧 LoRA 组合下的闪动设的；换成稳定方案后
    它把全片默认压成静态/慢速中景（实测 5/5 段 static 或 slow，成片帧间运动量掉到
    MAD≈0.3），直接造成「像慢放」。撤禁令后必须留一句正向指引，否则模板对机位速度失语，
    写段器仍会惯性回到静态。

    三条路径都要钉：首尾帧 v2、首尾帧回退、多参（v2 与回退共用同一条）。
    """
    from minimax_h3_prompt.segment_prompts import (
        _REF_SEGMENT_DISCIPLINES,
        _REWRITE_INSTRUCTION,
        _SEGMENT_V2_INSTRUCTION,
    )

    for name, tpl in (
        ("v2", _SEGMENT_V2_INSTRUCTION),
        ("fallback", _REWRITE_INSTRUCTION),
        ("ref", _REF_SEGMENT_DISCIPLINES),
    ):
        assert "不得同段共存" not in tpl, f"{name} 模板仍带共存禁令"
        assert "降机位" not in tpl, f"{name} 模板仍把「降机位」写成默认处置"
        assert "机位速度按剧情选" in tpl, f"{name} 模板缺机位速度的正向指引"


def test_both_segment_paths_require_edge_stability_sentence():
    """两条分段路径的所有镜头块都必须以 edge-stability 原句收尾（issue #8）。

    该句原先被模板列为禁令——2026-09-22 迁移把它误判为自创结构；base-en.txt:92-96
    有这一句（2026-11-01 核定属仓内增补、非上游原文），且给的理由正是本项目的桥接帧链
    （尾帧要留给下一段当首帧参考）。
    模板层的锚：纪律句丢了会在此报红（两条路径都要改，别只改主路径）。
    """
    from minimax_h3_prompt.segment_prompts import (
        _REWRITE_INSTRUCTION,
        _SEGMENT_V2_INSTRUCTION,
    )
    from minimax_h3_prompt.tools.h3_validator import EDGE_STABILITY_SENTENCE

    for name, tpl in (("v2", _SEGMENT_V2_INSTRUCTION), ("fallback", _REWRITE_INSTRUCTION)):
        assert EDGE_STABILITY_SENTENCE in tpl, f"{name} 模板缺 edge-stability 原句"
        assert "防波纹咒语" not in tpl, f"{name} 模板仍把它列为禁令"
        # 粒度必须是**逐块**，不是「只在段尾加一次」：v2 允许段内切镜，写成段尾粒度会让
        # 照做的 LLM 只给最后一个块加句，前面的块被校验判 warning（遵守模板却被判违规）
        assert "每个 Shot 块" in tpl, f"{name} 模板没把要求写成「每个 Shot 块」粒度"


def test_edge_stability_reaches_both_segment_requests():
    """接线断言写在**调用方**：两条路径真正发给 LLM 的请求都得带这句（issue #8）。

    只断言模块常量是「被测物自身的单测」——常量对了、请求组装时漏掉，照样不报红。
    本项目已犯过两次「规则在、接线不在」（threshold 未贯通 / validator 从未被调用），
    故在调用点钉住。
    """
    from minimax_h3_prompt.segment_prompts import (
        build_segment_v2_request,
        rewrite_segment_prompt,
    )
    from minimax_h3_prompt.tools.h3_validator import EDGE_STABILITY_SENTENCE

    plans = _v2_plans()
    v2_request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert EDGE_STABILITY_SENTENCE in v2_request, "v2 请求（调用点）没带上 edge-stability 原句"

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert EDGE_STABILITY_SENTENCE in llm.last_request, "回退路径请求（调用点）没带上 edge-stability 原句"


def test_cinematic_wordlist_reaches_both_segment_requests():
    """落笔侧词表接线（issue #32）：两条写段路径真正发给 LLM 的请求都得带真源切片。

    与上面 edge-stability 那条同一个理由、同一副形状（接线断言写在**调用方**、
    断言真实请求字符串而不是模板常量）。词表只接一条路径正是本票要防的
    「规划失败掉一个档次」——两条路径各拼各的 f-string，一处分叉就静默掉档
    （issue #26 的锚定与修订就在回退路径上掉过一次）。
    """
    from minimax_h3_prompt import film_language
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    marker = film_language.video_source_headline().strip()
    assert marker, "真源没有标题行——标记串取空会让这条断言永远为真"

    plans = _v2_plans()
    v2_request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert marker in v2_request, "v2 写段请求（调用点）没带上电影语言词表切片"
    assert "## 词表：景别" in v2_request, "v2 写段请求只带了标题，词表正文没到"

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert marker in llm.last_request, "回退写段请求（调用点）没带上电影语言词表切片"
    assert "## 词表：景别" in llm.last_request, "回退写段请求只带了标题，词表正文没到"


# ---------------------------------------------------------------------------
# issue #34：阶段 1 的画面决策（镜头评审锁定 / 画面细化）进两条写段请求
# ---------------------------------------------------------------------------

# 两份产物的内容标记。真源是 state 的 ``shot_review_lock``（分镜圆桌）与 ``visual_design``
# （摄影指导）——断标记串不断全文，内容会随角色提示词演进（与词表那条用例同一纪律）。
# 退役点名（#409）：``shot_review_lock`` 随分镜圆桌下线，写段请求不再注入它——
# 下面三条用例里原先钉「锁定到达」的断言已删，守卫改钉「锁定**不**到达」：
# state 里残留旧值也绝不进请求（圆桌已删，没人再生产它，注入了就是把
# 历史盘面的死数据当现行依据）。保留 ``SHOT_REVIEW_MARKER`` 只为钉这条墓碑面。
SHOT_REVIEW_MARKER = "全片硬约束：取消 Shot 2 的快速跟拍"
VISUAL_DESIGN_MARKER = "构图：主体压在画面右侧三分之一"


def _visual_decisions_state(**extra) -> dict:
    """带画面决策的 state（形状对齐真实会话产物：锁定是结论表，画面细化是逐镜 markdown）。"""
    state = {
        "shot_table": "x",
        # 锁定键不放：#409 删了分镜圆桌后没人生产 shot_review_lock，
        # 放进来只会测一份不存在的 state 形状。
        "visual_design": f"## Shot 2：固定机位\n- **构图**：{VISUAL_DESIGN_MARKER}",
    }
    state.update(extra)
    return state


def test_segment_v2_request_carries_visual_decisions():
    """v2 写段请求必须带上画面细化与镜头评审锁定（issue #34）。

    这两份产物**本来就在 state 里、也在持久化白名单里**，只是没人递给写段——于是长视频
    每一段只看到分镜表原文，摄影指导已经做出的构图/光线/景深取舍对落笔不可见（#30 记录的
    结构性缺口）。本仓的高发病正是「规则在、接线不在」，故断言写在**真实请求字符串**上
    （先例：上面 edge-stability 与词表两条到达性用例）。
    """
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, _visual_decisions_state())
    assert VISUAL_DESIGN_MARKER in request, "v2 写段请求（调用点）没带上画面细化"
    # #409 后镜头评审锁定已下线：即使 state 里残留旧值也不许进请求。
    with_lock = build_segment_v2_request(
        plans[1], plans,
        _visual_decisions_state(shot_review_lock=SHOT_REVIEW_MARKER))
    assert SHOT_REVIEW_MARKER not in with_lock, \
        "已下线的镜头评审锁定又进了写段请求（#409 墓碑）"


def test_segment_v2_request_scopes_visual_decisions_to_this_segment():
    """两块产物都是**全片**的，必须同时声明「只取本段 Shot」——否则等于给时间窗纪律开洞。

    画面细化与镜头评审锁定覆盖整条片子（本段之外的镜头也在里面），而整条分镜表灌进每一段
    已被判定会「把其他时间窗的事件一起喂给 H3」（见 ``_segment_shot_texts`` 的注释）。
    故注入时必须带上本段覆盖的 Shot 号，与既有的「时间窗外剧情禁区」同一条纪律。

    用**多镜头段**断言（Shot 3＋Shot 4）：单镜头段只验得出「号对不对」，多镜头段还验得出
    「有几个」——写死一个号或只写第一个的实现都会在这里红。
    """
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans() + [SegmentPlan(index=2, start_s=10, end_s=16, shots_in_segment=(3, 4),
                                       summary="猫蹭手后店员抚摸", end_hook="店员手停猫背上")]
    request = build_segment_v2_request(plans[2], plans, _visual_decisions_state())
    assert "只取 Shot 3、Shot 4" in request, "v2 请求没声明本段画面决策的作用范围（Shot 号）"
    assert "只取 Shot 1" not in request and "只取 Shot 2" not in request, "注入了别段的 Shot 号"


def test_visual_decision_block_carries_the_future_events_discipline():
    """块里那句「只取本段」的纪律必须是真源常量（#310 US3）：真源一改，块跟着改。

    画面决策块与时间窗外禁区是同一条纪律的两种载体；块里若再抄一份字面量，真源
    改了这里就静默漂，而守卫只查出站文本含真源全文——两份同时存在时照样绿。
    断言钉在块自己的句式上（``只取 Shot N 的内容，`` 紧跟真源），不和 v2 指令里
    另一处引用混为一谈。
    """
    from minimax_h3_prompt import writing_disciplines as wd
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, _visual_decisions_state())
    assert f"只取 Shot 2 的内容，{wd.FUTURE_EVENTS_DISCIPLINE}" in request, \
        "画面决策块没带上时间窗外剧情禁区纪律（真源插值漏了或又抄了一份）"


def test_fallback_segment_request_carries_visual_decisions():
    """回退写段路径同样要带画面决策（issue #34）：两条路径不许「规划一失败就掉一个档次」。

    分段有两条产出路径（v2 规划式、规划失败回退式），只在主路径接线过两次都复发过缺陷
    （issue #26 的锚定与修订就掉在回退路径上，见 ``render_revision_context`` 的注释）。
    本仓的处理办法是一条共享渲染函数 + 两条路径各自在**调用点**断言。
    """
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm,
                           state=_visual_decisions_state(), position_index=1)
    assert VISUAL_DESIGN_MARKER in llm.last_request, "回退写段请求（调用点）没带上画面细化"
    # 回退路径同墓碑：下线的锁定不许借回退路径借尸还魂（#409）。
    llm2 = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm2,
                           state=_visual_decisions_state(
                               shot_review_lock=SHOT_REVIEW_MARKER),
                           position_index=1)
    assert SHOT_REVIEW_MARKER not in llm2.last_request, \
        "已下线的镜头评审锁定又进了回退写段请求（#409 墓碑）"
    # 作用范围按**本段的镜头号**声明（回退路径的段＝单镜头机械拆分段）
    assert f"只取 Shot {segments[1].shot_number}" in llm.last_request


def test_visual_decisions_declare_their_place_in_the_priority_order():
    """注入块必须写明它在既有优先序里的位置：**低于**画面与用户累积修订。

    不写这句，画面细化会以「最细、离正文最近」的姿态挤掉用户修订——而优先序本身不是新
    裁定：画面细化由分镜表细化而来、同属「模型生成的计划文本」，那条裁定对它的细化版同样
    成立。这是纪律句，丢了没有校验器看得住。

    断言按 ``PRIORITY_TIERS`` **常量**认，不另抄一份字面量：这句话在全仓是被三处测试与
    向导核对块共用的判据字符串，块里再写一句同义的（复审 #34 前的形态：「低于 Picture 1
    的实际画面与用户累积修订」）就是同一裁定两套措辞，改一次要散改两处。
    """
    from minimax_h3_prompt.segment_prompts import PRIORITY_TIERS, build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, _visual_decisions_state())
    assert PRIORITY_TIERS in request, "画面决策块没声明它在优先序里的位置"
    assert "以画面为准" in request and "以修订为准" in request


def test_visual_decisions_degrade_when_missing():
    """缺这两份产物时诚实降级：不报错、**不注入空块**（issue #34 验收第二条）。

    真实链上两份都可能为空：``shot_review_lock`` 由分镜圆桌产出、``visual_design`` 由摄影
    指导产出，设定级截断重跑与降级路径都会让它们缺席。空块比不写更坏——模型会读到
    「本段落笔依据」这个标题，却拿不到任何依据。
    """
    from minimax_h3_prompt.segment_prompts import (
        VISUAL_DECISION_HEADER,
        build_segment_v2_request,
    )

    plans = _v2_plans()
    # ① 两个键都不存在（多数既有 fixture 的形态）
    request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert VISUAL_DECISION_HEADER not in request, "state 里没有画面决策却注入了空块"
    # ② 键存在但为空串／纯空白：同样不许注入
    blank = build_segment_v2_request(
        plans[1], plans, {"shot_table": "x", "visual_design": "   "})
    assert VISUAL_DECISION_HEADER not in blank, "空白值被当成有内容注入了空块"
    # ③ 回退路径同样降级——那条路只在规划失败时才走，缺陷要等规划真失败才现形；
    #    它的 state 是「可能为 None」的入参（``state or {}``），故单独钉一次。
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm, state={"shot_table": "x"})
    assert VISUAL_DECISION_HEADER not in llm.last_request, "回退写段请求注入了空块"
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)  # 完全不传 state
    assert VISUAL_DECISION_HEADER not in llm.last_request, "没有 state 时回退写段请求注入了空块"


def test_visual_decisions_inject_only_the_half_that_exists():
    """缺画面细化只注入空块的同义词——整块不出现；锁定键再有值也不顶上（#409）。

    原用例钉「两份产物只到一份时只注入那一份」；分镜圆桌下线后锁定这份
    产物不存在了，只剩画面细化一份在注入面。判据翻面：只有锁定键有值时
    请求里连块标题都不许出现——拿下线产物的残值把块顶起来，就是让
    已删出口借道回生产面。
    """
    from minimax_h3_prompt.segment_prompts import (
        VISUAL_DECISION_HEADER,
        build_segment_v2_request,
    )

    plans = _v2_plans()
    only_design = build_segment_v2_request(
        plans[1], plans, {"shot_table": "x", "visual_design": VISUAL_DESIGN_MARKER})
    assert VISUAL_DESIGN_MARKER in only_design
    assert "镜头评审锁定（分镜圆桌" not in only_design, "只有画面细化却把锁定的空标题也写了"

    # 只有锁定键有值（历史盘面残值）：块整体不出现，锁定原文绝不进请求。
    only_lock = build_segment_v2_request(
        plans[1], plans, {"shot_table": "x", "shot_review_lock": SHOT_REVIEW_MARKER})
    assert SHOT_REVIEW_MARKER not in only_lock, \
        "已下线的镜头评审锁定顶起了画面决策块（#409 墓碑）"
    assert VISUAL_DECISION_HEADER not in only_lock, \
        "画面细化缺席却注入了空块（块标题在、内容空）"


def test_segment_v2_request_english_summary_soundscape():
    """v2 主路径：字段 4/5 要求英文摘要句（1-4/1-3 句、无时间戳），不再裁时间窗。"""
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plan = SegmentPlan(index=1, start_s=4, end_s=10, shots_in_segment=(2,),
                       summary="猫进店跳上柜台", end_hook="猫前爪搭上柜台沿")
    request = build_segment_v2_request(plan, [plan], {"shot_table": "x"})
    # soundscape/music 字段要求英文摘要句
    assert "1-4 句" in request and "1-3 句" in request
    assert "English" in request
    # 裁切措辞已删
    assert "超出的一律删" not in request
    assert "只保留本段时间窗内的配乐" not in request


# ---------------------------------------------------------------------------
# T3（issue #5）：提示词模板产出官方英文格式（I2VA 指令行 + 锚定句 + 中文摘要层）
# ---------------------------------------------------------------------------

def _v2_plans():
    from minimax_h3_prompt.segment_planner import SegmentPlan
    return [
        SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                    summary="深夜便利店全景，店员打盹，片尾玻璃门被顶开窄缝",
                    end_hook="玻璃门刚被顶开窄缝，猫眼从门缝探出"),
        SegmentPlan(index=1, start_s=4, end_s=10, shots_in_segment=(2,),
                    summary="橘猫进店跳上柜台蹭店员的手",
                    end_hook="猫前爪搭上柜台沿"),
    ]


def _official_segment_reply():
    """过交付前校验的官方格式回复（v2 写段用例共用，避免每条测试各抄一份）。"""
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE

    return (
        f"{I2VA_ANCHOR_LINE}\n\n"
        "integrated_multimodal_description: [Shot 1] Live-action, cinematic, "
        "a close shot frames an orange tabby cat landing on a checkout counter "
        "under warm light. At 00:02.000, the cat rubs its head against the "
        "clerk's hand. The scene settles on the cat leaning into her palm. "
        "Keep every character's silhouette, facial outline, and clothing edges "
        "crisp and stable throughout; no rippling, warping, or edge shimmer.\n\n"
        "overall_soundscape: A low refrigerator hum continues while soft purring "
        "rises near the counter. The clerk's sleeve rustles as the cat leans in.\n\n"
        "non_diegetic_music: N/A"
    )


def test_write_segment_v2_request_carries_this_segments_end_state():
    """issue #95：写段模型必须看得到本段末态声明（此前完全看不到）。

    这是「规则在、接线不在」的又一形态：规划师写下了「动作刚落定」，写段请求却
    只带剧情概述——写段模型按分镜表自由收尾，动作常做到一半就把时间用完了。
    记录型桩模型抓的是**真实出站请求**（先例：上面 edge-stability / 词表两条），
    不猜 ``create_agent`` 的图结构。
    """
    from minimax_h3_prompt.segment_prompts import (
        SEGMENT_END_STATE_HEADER,
        write_segment_v2,
    )

    plans = _v2_plans()
    plan = plans[1]
    # 用记**全部**请求的桩（§C4 写段侧先例），不用只记最后一次的 FakeLLM：
    # 若校验触发重写，末态声明在重写请求里也得在，最后一串覆盖不了这一点。
    llm = SequencedLLM([_official_segment_reply()])
    text = write_segment_v2(plan, plans, {"shot_table": "x"}, llm)
    assert text
    assert llm.calls == 1, "合规回复不应触发重写，出站应只有一份请求"
    request = llm.requests[0]
    assert plan.end_hook in request, "出站写段请求没带本段末态声明"
    assert SEGMENT_END_STATE_HEADER in request
    assert "本段时长内落定" in request
    # 禁令不冲突：末态是**上下文声明块**，不是要求模型输出 END_HOOK: 字段
    assert "不写 `END_HOOK:`" in request


def test_segment_v2_instruction_requires_action_to_settle_within_segment():
    """写段指令本身要求动作在本段时长内落定（issue #95 AC4）。

    请求块给的是「落成什么样」，指令句给的是「什么时候必须落完」——只给末态不
    给时限，模型仍可能把动作拖到最后一帧才起步。
    """
    from minimax_h3_prompt.segment_prompts import _SEGMENT_V2_INSTRUCTION

    assert "本段时长内落定" in _SEGMENT_V2_INSTRUCTION


def test_segment_v2_request_omits_end_state_block_for_old_plans():
    """旧 plan.json 缺末态声明时诚实降级：不注入空块（issue #95 的兼容面）。

    旧分段是续跑的唯一依据，它们的 ``end_hook`` 读到空串；此时给模型一个只有标题
    没有内容的「末态声明」比不写更坏（同画面决策块的降级纪律）。
    """
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.segment_prompts import (
        SEGMENT_END_STATE_HEADER,
        build_segment_v2_request,
    )

    plan = SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                       summary="旧规划", end_hook="")
    request = build_segment_v2_request(plan, [plan], {"shot_table": "x"})
    assert SEGMENT_END_STATE_HEADER not in request


def test_segment_v2_request_official_format_discipline():
    """v2 请求模板要求官方英文格式：I2VA 指令行、英文正文、节拍纪律、单 Shot 默认。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    # 官方结构要求出现：I2VA 指令行模板
    assert "For the target video, at 0.00 seconds into the target video," in request
    assert "<Picture 1> (from [Shot 1]) is fully referenced." in request
    # 实体首次出场纪律
    assert "首次出场" in request
    # 节拍距段尾 ≥1s 纪律
    assert "距段尾" in request or "1s" in request
    # 单 Shot 默认
    assert "[Shot 1]" in request


def test_segment_v2_request_no_legacy_structures():
    """v2 请求不再含 GLOBAL_LOCK/BRIDGE_FROM/END_HOOK 组装块。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    # 组装块不再注入；模板「禁止」节的禁令说明（不写 `X:`）允许出现
    assert "GLOBAL_LOCK（" not in request
    assert "BRIDGE_FROM（" not in request
    assert "END_HOOK（" not in request
    # 不存在任何把 X: 字段注入请求正文的组装行（禁令行都是「不写 `X:`」形式）
    for marker in ("GLOBAL_LOCK", "BRIDGE_FROM", "END_HOOK"):
        assert f"不写 `{marker}:`" in request  # 禁令在
        lines_with_marker = [ln for ln in request.splitlines()
                             if marker in ln and not ln.strip().startswith(("- 不写", "；"))]
        assert lines_with_marker == [], f"{marker} 出现在非禁令行：{lines_with_marker}"


def test_write_segment_v2_output_official_shape():
    """v2 写段 mock：模板纪律 + validator 断言新产出过 T1 新裁判。"""
    from minimax_h3_prompt.segment_prompts import write_segment_v2
    from minimax_h3_prompt.tools.h3_validator import validate_base

    official_reply = _official_segment_reply()
    plans = _v2_plans()
    text = write_segment_v2(plans[1], plans, {"shot_table": "x"}, FakeLLM(official_reply))
    assert text == official_reply
    issues = validate_base(text, duration=6.0, variant="I2VA")
    assert issues == []


def test_split_keeps_i2va_instruction_line_for_later_segments():
    """官方 I2VA 指令行含 `(from [Shot 1])`，机械拆分后续段必须保留（T3 评审发现）。"""
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    assert "fully referenced" in segments[1].text
    assert "fully referenced" in segments[2].text


# ---------------------------------------------------------------------------
# 分段锚定行：每段只喂一张图（本段开场帧）→ 恒用单图锚定行（issue #9 裁定 B）
#
# 票面原提法（按 brief.variant 从 ALIGN_TEMPLATES 选行）经取证判为前提不成立；
# 理由与裁定全文见 segment_prompts.SEGMENT_ANCHOR_VARIANT 与 CONTEXT.md。
# 真缺陷在回退路径：整片 FL2VA/L2VA 的锚定行被整行剔掉，段 ≥2 变成无锚定行。
# ---------------------------------------------------------------------------

def _whole_video_prompt(align_line: str) -> str:
    """整片帧变体提示词（两镜，共 12s）：锚定行的 S.SS 是**整片**时长。"""
    return (
        f"{align_line}\n\n"
        "integrated_multimodal_description: [Shot 1] a cat sits by the glass door.\n"
        "[Shot 2] At 00:06.000, the cat jumps onto the counter.\n\n"
        "overall_soundscape: quiet room tone.\n\n"
        "non_diegetic_music: N/A\n"
    )


def _whole_video_align_lines() -> dict:
    """三种变体的整片锚定行（FL2VA/L2VA 的 S.SS=12.00 是整片时长，N=末镜 2）。"""
    from minimax_h3_prompt.tools.h3_validator import ALIGN_TEMPLATES

    return {
        "I2VA": ALIGN_TEMPLATES["I2VA"],
        "FL2VA": ALIGN_TEMPLATES["FL2VA"].replace("Shot N", "Shot 2").replace("S.SS", "12.00"),
        "L2VA": ALIGN_TEMPLATES["L2VA"].replace("[Shot N]", "[Shot 2]").replace("S.SS", "12.00"),
    }


def _align_errors(text: str, duration: float | None) -> list:
    """只取锚定行相关的 issue（分段语义下 variant 恒为单图锚定形态）。"""
    from minimax_h3_prompt.tools.h3_validator import validate_base

    issues = validate_base(text, duration, variant="I2VA")
    return [i for i in issues if "ALIGN" in i.code]


def test_segment_anchor_line_single_source_and_validates_clean():
    """接线断言：模板实际发出的锚定行必须与 validator 的官方模板**同一来源**，且被判合格。

    此前 segment_prompts 与 h3_validator 各写一份同字面量——两份字面量会漂移，
    漂移后模板发出的行会被 validator 报 ALIGN_INSTRUCTION_FORMAT（模板与校验各说各话）。
    """
    from minimax_h3_prompt.segment_prompts import (
        _REWRITE_INSTRUCTION,
        _SEGMENT_V2_INSTRUCTION,
        I2VA_ANCHOR_LINE,
        SEGMENT_ANCHOR_VARIANT,
    )
    from minimax_h3_prompt.tools.h3_validator import ALIGN_TEMPLATES

    assert I2VA_ANCHOR_LINE == ALIGN_TEMPLATES[SEGMENT_ANCHOR_VARIANT] == ALIGN_TEMPLATES["I2VA"]
    # 两条路径的模板都必须内嵌这一行（改了一条漏另一条 = 本项目踩过的「只改主路径」坑）
    assert I2VA_ANCHOR_LINE in _SEGMENT_V2_INSTRUCTION
    assert I2VA_ANCHOR_LINE in _REWRITE_INSTRUCTION
    # 模板发出的行必须能过 validator：不然重写循环会把合规产出反复判死
    body = (
        "integrated_multimodal_description: [Shot 1] a cat sits by the door.\n\n"
        "overall_soundscape: quiet room tone.\n\n"
        "non_diegetic_music: N/A"
    )
    assert _align_errors(f"{I2VA_ANCHOR_LINE}\n\n{body}", 6.0) == []


@pytest.mark.parametrize("variant", ["I2VA", "FL2VA", "L2VA"])
def test_split_replaces_whole_video_align_line_with_segment_anchor(variant):
    """整片锚定行不得留在分段里：每段必须换成规范单图锚定行，且零 ALIGN issue。

    FL2VA 的整片行声明 Picture 2（用户逐段不喂）；L2VA 的整片行把这张开场图
    声明成对齐 S.SS 的尾帧锚。两者留在段里 = 给 H3 错误的输入声明。
    """
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE

    segments = split_shots_from_prompt(
        _whole_video_prompt(_whole_video_align_lines()[variant]), total_duration=12.0
    )
    assert [s.shot_number for s in segments] == [1, 2]
    for segment in segments:
        assert segment.text.splitlines()[0] == I2VA_ANCHOR_LINE, (
            f"{variant} 段 {segment.shot_number} 首行不是单图锚定行："
            f"{segment.text.splitlines()[0]!r}"
        )
        assert "Picture 2" not in segment.text, f"{variant} 整片 Picture 2 声明漏进了段"
        assert _align_errors(segment.text, segment.duration_seconds) == [], (
            f"{variant} 段 {segment.shot_number} 锚定行校验不过"
        )


def test_split_does_not_invent_align_line_for_non_frame_prompt():
    """非帧变体（无锚定行的提示词）不得被凭空注入锚定行。"""
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE

    segments = split_shots_from_prompt(BARE_TIMESTAMP_SAMPLE, total_duration=12.0)
    assert all(I2VA_ANCHOR_LINE not in s.text for s in segments)


def test_split_keeps_reference_picture_lines_for_later_segments():
    """ref 模式的 <Picture N> 定义行必须保留：参考图逐段都喂，与帧变体的整片布局行不同。

    旧过滤条件是「行内含 Picture 2 就剔」，会把 `<Subject 2> is the young man in
    <Picture 2>…` 这类**主体定义行**从段 ≥2 整行删掉（issue #9 顺带修掉）。
    """
    ref_prompt = (
        "subject_definitions:\n"
        "<Subject 1> is the white-haired old woman in <Picture 1>, wearing a dark robe.\n"
        "<Subject 2> is the young man in <Picture 2>, in a green robe with a sword at his waist.\n\n"
        "summary:\n[reference generation] the young man bows.\n\n"
        "[Shot 1] A wide shot frames the two figures in the misty forest.\n"
        "[Shot 2] At 00:06.000, the young man steps forward and bows.\n\n"
        "overall_soundscape: wind through bamboo.\n\n"
        "non_diegetic_music: N/A\n"
    )
    segments = split_shots_from_prompt(ref_prompt, total_duration=12.0)
    assert len(segments) == 2
    for segment in segments:
        assert "<Subject 2> is the young man in <Picture 2>" in segment.text


@pytest.mark.parametrize("variant", ["I2VA", "FL2VA", "L2VA"])
def test_v2_request_anchor_line_is_variant_independent(variant):
    """v2 路径：写段请求内嵌的锚定行与 brief.variant 无关（分段恒为单图开场锚）。"""
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE, build_segment_v2_request

    Brief(mode="base", variant=variant, duration=12.0, style="写实", plot="便利店橘猫")
    request = build_segment_v2_request(_v2_plans()[0], _v2_plans(), _frame_state(shot_table=SHOT_TABLE))
    assert I2VA_ANCHOR_LINE in request
    # 判据取**锚定行原文**（ALIGN_TEMPLATES 派生），不再用「请求里出现 Picture 2」当代理：
    # #130 把官方 FL2VA 例文（`… established by Picture 2 at the end of the shot.`）写进了
    # 共用真源的「运镜怎么写」一节，而词表切片本来就会进 v2 写段请求——那条例句是写法，
    # 不是整片锚定行。要钉的是「FL2VA/L2VA 的**锚定行**没漏进段」，字面代理会把合法例句
    # 一起判死（守卫形态从常量派生，不抄字面）。
    align = _whole_video_align_lines()
    assert align["FL2VA"] not in request and align["L2VA"] not in request


def test_gate_flags_whole_video_align_line_landing_in_segment():
    """接线断言（负方向）：整片 FL2VA 锚定行若漏进段，交付闸门必须报红。

    这是「模板与校验各说各话」的另一半：校验口径若跟着 brief.variant 走，
    这种段就会被判合格，用户直接粘进 H3。
    """
    from minimax_h3_prompt.segment_prompts import validate_segment

    body = (
        "integrated_multimodal_description: [Shot 1] a cat sits by the door.\n\n"
        "overall_soundscape: quiet room tone.\n\n"
        "non_diegetic_music: N/A"
    )
    text = f"{_whole_video_align_lines()['FL2VA']}\n\n{body}"
    assert "ALIGN_INSTRUCTION_FORMAT" in {i.code for i in validate_segment(text, 6.0)}


# ---------------------------------------------------------------------------
# 首帧锚定：分段请求必须以「图片实际画面」为准
# bug：同一 GEN 里主提示词锚定了首帧真实画面，但喂给 H3 的 segments/shot-01.md
# 写的是分镜表里的「空店 + 店员趴着 + 无猫」→ 与首帧图直接矛盾，首段崩。
# ---------------------------------------------------------------------------

# 取自 2026-09-22 实测：用户提交的首帧图读图结果（截断版）
FIRST_FRAME_DESC = (
    "画面为竖构图，从便利店敞开的玻璃门外向内拍摄：室内灯光明亮，左侧是摆满瓶装与盒装商品的货架；"
    "右侧收银台后站着一名年轻男性店员；前景下方偏左处，一只橘色虎斑猫站在门口地砖上，尾巴高高竖起。"
)
LAST_FRAME_DESC = "猫的侧脸贴住店员手背，店员指腹没入猫头顶软毛，暖光自侧后勾出绒边。"


def _frame_state(**extra):
    state = {
        "shot_table": "[Shot 1] 深夜空店内，店员趴在柜台后……\n\n[Shot 2] At 00:04.500，橘猫顶开玻璃门……",
        "fl2va_frame_descriptions": [
            {"role": "first", "description": FIRST_FRAME_DESC},
            {"role": "last", "description": LAST_FRAME_DESC},
        ],
    }
    state.update(extra)
    return state


def test_segment_v2_request_carries_first_frame_description():
    """段 1 请求不再注入首帧读图描述（#419 关开场读图回写，此处钉关闭面）。

    原断言「段 1 必须注入首帧读图结果」随 #419 翻面：读图只供执行侧人判，
    写段请求只声明「图片是唯一事实源」——描述文本本身不进请求（ADR 0045 决定 4）。
    本票 #421 把末段尾帧读图一并收口后，三处读图回写一起关（见同文件末段用例）。
    """
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[0], plans, _frame_state())
    assert FIRST_FRAME_DESC not in request, "首帧读图描述又进段 1 请求了"
    assert "唯一事实源" in request
    # 冲突时的裁定方向不变：图片压过计划文本（以交图事实为准，不以读图文本为准）
    assert "以帧词文本" in request or "以交图事实" in request or "图片是唯一事实源" in request


def test_segment_v2_request_carries_last_frame_description_for_final_segment():
    """末段请求不再注入尾帧读图描述（#421 末段尾帧读图关闭面）。

    原断言「末段必须注入尾帧读图结果」随 #421 翻面：终态以段计划文本（本段末态
    声明）与交图事实为准，承诺保留但读图描述文本不进请求。与 #419 关开场/桥接
    两处同族——执行侧人判仍可从 state 取原文，关的是注入口。
    """
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[-1], plans, _frame_state())
    assert LAST_FRAME_DESC not in request, "尾帧读图描述又进末段请求了"
    assert "最后一段" in request and "尾帧" in request


# ---------------------------------------------------------------------------
# 本段 Shot 定位：只喂本段覆盖的镜头，不灌整条分镜表
# bug：state 里从没有 shot_text_N，每段都拿到整条 2226 字分镜表 → 其他时间窗的
# 事件被一起喂给 H3，与「时间窗纪律」直接冲突。
# ---------------------------------------------------------------------------

SHOT_TABLE = (
    "# 分镜镜头表\n\n"
    "## [Shot 1] 起 · 深夜的容器\n店员趴在暖光柜台后，台面内侧摆着白瓷碟小鱼干。\n\n"
    "## [Shot 2] 承 · 不速之客\nAt 00:04.500，橘猫顶开玻璃门，侧身挤入店内。\n\n"
    "## [Shot 3] 转 · 轻盈的登场\nAt 00:08.000，猫在柜台前蓄力跃起，四爪落上台面暖光锥中央。\n"
)


def test_segment_v2_request_scopes_shot_text_to_this_segment():
    """段 1 的请求只含 Shot 1 原文，其他镜头的剧情不得进入（时间窗纪律）。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    state = _frame_state(shot_table=SHOT_TABLE)
    request = build_segment_v2_request(plans[0], plans, state)
    assert "白瓷碟小鱼干" in request         # 本段 Shot 1 原文在
    assert "四爪落上台面暖光锥中央" not in request  # Shot 3（其他时间窗）不在
    assert "只含本段覆盖的镜头" in request


def test_segment_v2_request_handles_last_frame_only_variant():
    """仅尾帧模式（L2VA）：尾帧读图描述不进请求（#421 翻面），锚文仍认尾帧图事实。

    L2VA 是降级产物、不在创建档，本用例只钉关闭面的一致性：state 里有 last
    读图时，请求也不带描述文本（终态以段计划文本为准），与 FL2VA 末段同口径。
    """
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    state = {
        "shot_table": SHOT_TABLE,
        "fl2va_frame_descriptions": [{"role": "last", "description": LAST_FRAME_DESC}],
    }
    request = build_segment_v2_request(plans[0], plans, state)
    # 段 1（非末段）不再因 state 里有 last 读图就把尾帧落点承诺塞进段 1——
    # 承诺只属于末段（见 _frame_anchor_note 的 is_last 分支）。
    assert LAST_FRAME_DESC not in request


def test_segment_v2_request_does_not_invite_negating_visible_entities():
    """模板不得把 `No cat is visible in the frame.` 当范例推荐——那正是首段跑偏的原句。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    request = build_segment_v2_request(_v2_plans()[0], _v2_plans(), _frame_state())
    # 例句可以出现（说明「什么时候才该用」），但必须带上「首帧图里已有的实体绝不能否定」的限定
    assert "只有该实体在本段首帧（Picture 1）里确实不存在时" in request
    assert "绝不能" in request


def test_segment_v2_request_flags_unscoped_fallback():
    """分镜表没有 [Shot N] 标记时回退整表，但必须显式标注只准取本段内容。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    state = _frame_state(shot_table="整条分镜表但没有镜头标记：猫顶开门，跳上柜台。")
    request = build_segment_v2_request(plans[0], plans, state)
    assert "未能按 Shot 号定位本段镜头" in request
    assert "只准取本段时间窗内的内容" in request


# ---------------------------------------------------------------------------
# 回退路径（规划失败时）同样要锚定帧图
# bug：segment_planner 规划失败 → 回退 split_shots_from_prompt + rewrite_segment_prompt，
# 该分支不注入帧读图结果 → 规划一失败，首帧不锚定的缺陷原样复发。
# ---------------------------------------------------------------------------

def test_rewrite_segment_prompt_carries_first_frame_anchor():
    """回退路径第一段同样不注入首帧读图描述（#419 同族，翻面钉关闭面）。"""
    from minimax_h3_prompt.segment_prompts import rewrite_segment_prompt

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewrite_segment_prompt(
        segments[0], SAMPLE_PROMPT, llm,
        state={"fl2va_frame_descriptions": [{"role": "first", "description": FIRST_FRAME_DESC}]},
        is_first=True,
    )
    assert FIRST_FRAME_DESC not in llm.last_request
    assert "唯一事实源" in llm.last_request


def test_rewrite_segment_prompt_carries_last_frame_anchor():
    """回退路径末段：尾帧落点承诺在、读图描述不进请求（#421 关闭面）。"""
    from minimax_h3_prompt.segment_prompts import rewrite_segment_prompt

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewrite_segment_prompt(
        segments[-1], SAMPLE_PROMPT, llm,
        state={"fl2va_frame_descriptions": [{"role": "last", "description": LAST_FRAME_DESC}]},
        is_last=True,
    )
    assert LAST_FRAME_DESC not in llm.last_request
    assert "最后一段" in llm.last_request and "尾帧" in llm.last_request


def test_rewrite_segment_prompt_without_state_stays_generic():
    """没有帧读图结果时不注入帧描述块（T2VA / 未提交帧图），只留通用锚定句。"""
    from minimax_h3_prompt.segment_prompts import rewrite_segment_prompt

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=12.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[0], SAMPLE_PROMPT, llm, is_first=True)
    assert "读图结果" not in llm.last_request  # 「读图结果」只随真实帧描述出现
    assert "Picture 1 是用户提交的首帧图" in llm.last_request


# ---------------------------------------------------------------------------
# 时间基 + 段落形状 + 交付前校验
#
# bug（2026-09-22，GEN003 实测）：v2 与回退两条重写路径都用「绝对片时」框定本段，
# 却从未规定正文里 `At 00:XX.XXX` 用哪个基准 → LLM 跨段随机选边：段 2/3 写成绝对秒
# （4.0/5.2/6.4/6.9，而该片段只有 4s），段 1/4 写成相对秒；人工验收坏的正是 2/3。
# 官方 base-en.txt：`target video` 指被生成的这条片段，切点时间必须落在时长内。
# 另外全部官方案例正文都以 `integrated_multimodal_description: [Shot 1] ` 开头，
# 缺该标记会让首行 `(from [Shot 1])` 引用悬空（本仓库 validator 直接报 NO_SHOT）。
#
# 而 validator 本就能用真实产物把好坏分开（段 2/3 报 LAST_TIMESTAMP_TOO_CLOSE_TO_END，
# 段 1/4 干净）——规则在、接线不在：分段是唯一「产出即交付」的路径，从不校验。
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures"


class SequencedLLM:
    """按顺序返回多条回复并记录每次请求；回复用完后一直返回最后一条。"""

    def __init__(self, replies: list[str]):
        self._replies = list(replies)
        self.requests: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def invoke(self, request, config=None):
        self.requests.append(request)
        index = min(len(self.requests), len(self._replies)) - 1
        return self._replies[index]


def _bad_segment_text() -> str:
    """真实坏产物：GEN003 段 2（绝对时间戳 + 无 [Shot 1] 标记）。

    末尾换行按 ``write_segment_v2`` 的既有契约去掉（LLM 回复同样会被 strip）。
    """
    raw = (FIXTURES / "segment_absolute_timestamps_bad.md").read_text(encoding="utf-8")
    return raw.strip()


def _good_segment_text() -> str:
    """合规样本：直接用官方正样本 fixture（4-10s 时长零 error），不再手写一份。"""
    raw = (FIXTURES / "official_shot01_i2va.md").read_text(encoding="utf-8")
    return raw.strip()


def test_v2_request_declares_segment_relative_timebase():
    """v2 请求必须把写段时间基定死为「本段 0 起」，绝对片时只作剧情定位。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()  # 第 2 段：4-10s，时长 6s
    request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert "0-6s" in request, "写段时间窗必须以本段 0 起，否则 LLM 会写绝对片时"
    assert "仅作剧情定位" in request, "绝对片时必须显式降级为「只用于定位、不得写进时间戳」"


def test_v2_request_teaches_shot1_marker():
    """模板示例必须带 [Shot 1] 标记，否则首行 (from [Shot 1]) 引用悬空。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    request = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert "[Shot 1] Live-action" in request


def test_rewrite_request_declares_segment_relative_timebase():
    """回退路径的逐段重写同样要定死时间基（两条路径都得改，别只改主路径）。"""
    from minimax_h3_prompt.segment_prompts import rewrite_segment_prompt

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    assert segments[1].start_seconds == 5.0  # 第 2 镜：整片 5-10s，时长 5s
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert "0-5s" in llm.last_request
    assert "仅作剧情定位" in llm.last_request
    assert "绝对片时 5s – 10s" in llm.last_request  # 既有契约：绝对位置仍要传、且标明只作定位
    assert "Shot 2" in llm.last_request


def test_validate_segment_flags_real_bad_artifact():
    """真实坏产物必须被判不合格（这条是本次缺陷的可复现红线）。"""
    from minimax_h3_prompt.segment_prompts import validate_segment

    issues = validate_segment(_bad_segment_text(), 4.0, start_s=4.0)
    assert "LAST_TIMESTAMP_TOO_CLOSE_TO_END" in {i.code for i in issues if i.severity == "error"}, \
        "4s 片段的 6.9s 节拍没被拦下"
    assert "TIMESTAMPS_LOOK_ABSOLUTE" in {i.code for i in issues}


def test_validate_segment_catches_absolute_base_where_error_checks_cannot():
    """error 级抓不到的那半个洞：本段 start < duration 时绝对片时与合法写法同形。

    复现：段 2（start=4s、时长 6s）写成绝对 ``At 00:04.000``/``00:04.600``（应为 0.0/0.6），
    绝对秒落在 [0,6) 内 → error 级全绿。GEN003 段 2/3 被抓到只因 6.9s 超过了 4s 片段，
    凡是 start < duration 的段都会漏网，故用 warning 启发式补上。
    """
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE, segment_errors, validate_segment

    text = (
        f"{I2VA_ANCHOR_LINE}\n\n"
        "integrated_multimodal_description: [Shot 1] Live-action, cinematic, a full shot "
        "frames the store. At 00:04.000, the door is nudged open. At 00:04.600, the cat "
        "slips in low. The scene settles on the door seam.\n\n"
        "overall_soundscape: A low hum sits under the quiet room tone.\n\n"
        "non_diegetic_music: N/A"
    )
    assert segment_errors(text, 6.0, start_s=4.0) == [], "前提失效：error 级本应抓不到这个洞"
    assert "TIMESTAMPS_LOOK_ABSOLUTE" in {i.code for i in validate_segment(text, 6.0, start_s=4.0)}

    # 合法的相对写法（本段第 4 秒）不得误报——这正是它只报 warning 的原因
    legal = text.replace("At 00:04.000", "At 00:00.000").replace("At 00:04.600", "At 00:00.600")
    assert "TIMESTAMPS_LOOK_ABSOLUTE" not in {i.code for i in validate_segment(legal, 6.0, start_s=4.0)}

    # 本段从整片 0 起时该启发式无意义（start_s == 0 不做此项检查）
    assert "TIMESTAMPS_LOOK_ABSOLUTE" not in {i.code for i in validate_segment(text, 6.0)}


def test_validate_segment_accepts_compliant_text():
    """合规产物零 error——否则重试循环会把好文本也判死。"""
    from minimax_h3_prompt.segment_prompts import validate_segment

    issues = validate_segment(_good_segment_text(), 6.0)
    assert [i for i in issues if i.severity == "error"] == []


def test_write_segment_v2_reasks_when_timestamps_overrun_segment():
    """不合格产出必须先重写；重写请求要带上校验反馈供 LLM 修正。"""
    from minimax_h3_prompt.segment_prompts import write_segment_v2

    llm = SequencedLLM([_bad_segment_text(), _good_segment_text()])
    plans = _v2_plans()  # 第 2 段时长 6s
    text = write_segment_v2(plans[1], plans, {"shot_table": "x"}, llm)

    assert llm.calls == 2, "首次产出不合格却没有重写"
    assert text == _good_segment_text()
    assert "LAST_TIMESTAMP_TOO_CLOSE_TO_END" in llm.requests[1], "重写请求没带上失败原因"


def test_write_segment_v2_retry_is_bounded_and_never_silent():
    """始终不合格时：有界重试，且交回原文（返回 None 会变成向导里的静默跳过）。"""
    from minimax_h3_prompt.segment_prompts import MAX_SEGMENT_ATTEMPTS, write_segment_v2

    llm = SequencedLLM([_bad_segment_text()])
    plans = _v2_plans()
    text = write_segment_v2(plans[1], plans, {"shot_table": "x"}, llm)

    assert llm.calls == MAX_SEGMENT_ATTEMPTS, "重试次数无界"
    assert text == _bad_segment_text()


# ---------------------------------------------------------------------------
# 闸门接线（原「快机位 + 多拍」共存用例已于 2026-10-26 随禁令一并撤除；
# tests/fixtures/flicker_arms/ 作为历史物证保留，但不再有检查消费它）
# ---------------------------------------------------------------------------

ARMS = Path(__file__).parent / "fixtures" / "flicker_arms"


def _arm(name: str) -> str:
    suffix = "" if name.endswith(".md") else ".txt"
    return (ARMS / f"{name}{suffix}").read_text(encoding="utf-8")


def test_gate_surfaces_validation_issue(tmp_path, monkeypatch, capsys):
    """接线断言（调用点）：写段产出有 error 时，向导闸门必须当面报红，不得静默交付。

    原用例钉的是「快机位 + 多拍」共存码（GEN004 shot-02 物证）；禁令撤除后那条码不存在，
    但**闸门本身不能跟着失效**——所以改钉另一条仍然有牙的 error
    （``LAST_TIMESTAMP_TOO_CLOSE_TO_END``：末节拍压在段尾），断言点不变。
    """
    from types import SimpleNamespace

    from minimax_h3_prompt import segment_prompts as _sp, session_store
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.segment_planner import SegmentPlan
    from minimax_h3_prompt.ui import wizard

    # R1_camera_only 在 4s 档下会报 LAST_TIMESTAMP_TOO_CLOSE_TO_END（末节拍压在段尾），
    # 用它代替已失去牙口的共存物证，确保本用例测的始终是「闸门会不会报」而非某条具体规则。
    bad = _arm("R1_camera_only")
    brief = Brief(mode="base", variant="I2VA", duration=10.0, style="写实", plot="便利店橘猫")
    generation_dir = tmp_path / "GEN001"
    generation_dir.mkdir()
    session = session_store.SessionState(
        directory=generation_dir, brief=brief,
        stage_state={"shot_table": "[Shot 1] 深夜空店内……"},
        status=session_store.STATUS_COMPLETED,
    )
    plans = [SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                         summary="深夜便利店全景", end_hook="玻璃门刚被顶开窄缝")]
    monkeypatch.setattr(_sp, "write_segment_v2", lambda *a, **k: bad)
    monkeypatch.setattr(wizard, "_prompt", lambda *a, **k: "")
    monkeypatch.setattr(wizard, "_confirm", lambda *a, **k: False)

    wizard._run_segmented_flow_v2(session, plans, {}, SimpleNamespace())

    out = capsys.readouterr().out
    assert "LAST_TIMESTAMP_TOO_CLOSE_TO_END" in out, "闸门对 error 静默了"
    assert "可立即复制到 H3" not in out


# ---------------------------------------------------------------------------
# 用户修订进每一段（issue #26）
# 缺陷形态：写段请求收了一个**从未被引用**的 brief 参数、分段规划函数根本没有这个
# 入参——于是长视频（本项目主用途）的每一段都拿不到用户提过的修订。修法是从 state
# 读修订 ＋ 把死参数**删掉**，不是给它派新活（设计稿 §5、§13）。
# ---------------------------------------------------------------------------

REVISION_TEXT = "汉服太朴素了，参考现代汉服，颜值高"
# 优先序旧字面「首帧读图结果 > 用户累积修订 > 分镜表」随 #419/#421 读图关闭翻面：
# 现行判据字符串住在 segment_prompts.PRIORITY_TIERS（「提交帧图 > 用户累积修订 > 分镜表」），
# 本文件按常量认这条声明，不再抄旧字面——抄字面就是第二份副本、改真源时悄悄红错地方。
from minimax_h3_prompt.segment_prompts import PRIORITY_TIERS as REVISION_PRIORITY_MARKER  # noqa: E402


def _revision_state(**extra):
    """带累积修订的 state：``user_revisions`` 的形态与阶段 1 人机循环写入的一致。"""
    state = _frame_state(
        user_revisions=[{"round": 1, "layer": "frame", "text": REVISION_TEXT}],
    )
    state.update(extra)
    return state


def test_every_v2_segment_request_carries_the_revisions():
    """**每一段**都要出现累积修订块与优先序声明——只落第一段等于没修。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    state = _revision_state()
    for plan in plans:
        request = build_segment_v2_request(plan, plans, state)
        assert REVISION_TEXT in request, f"第 {plan.index + 1} 段写段请求没带用户修订"
        assert REVISION_PRIORITY_MARKER in request, f"第 {plan.index + 1} 段没声明注入优先序"


def test_v2_request_without_revisions_omits_the_block():
    """没有修订就不注入空块（与帧锚定块的既有口径一致）。"""
    from minimax_h3_prompt.segment_prompts import (
        REVISION_CONTEXT_HEADER,
        build_segment_v2_request,
    )

    plans = _v2_plans()
    request = build_segment_v2_request(plans[0], plans, _frame_state())
    assert REVISION_CONTEXT_HEADER not in request
    assert REVISION_PRIORITY_MARKER not in request


def test_fallback_rewrite_request_carries_the_revisions():
    """回退路径（规划失败）同样要带——「只改了主路径就以为改完了」本项目踩过一次。"""
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm,
                           state=_revision_state(), position_index=1)
    assert REVISION_TEXT in llm.last_request
    assert REVISION_PRIORITY_MARKER in llm.last_request


def test_write_segment_requests_no_longer_take_the_dead_brief_param():
    """死参数必须**删掉**：修订从 state 读，写段请求里没有 brief 的读者。"""
    import inspect

    from minimax_h3_prompt.segment_prompts import build_segment_v2_request, write_segment_v2

    for fn in (build_segment_v2_request, write_segment_v2):
        assert "brief" not in inspect.signature(fn).parameters, f"{fn.__name__} 还收着死参数 brief"


# ---------------------------------------------------------------------------
# 多参分段（issue #46）：自包含六段式 + 时间轴注记 + 起止状态声明 + 禁指代前文
# 多参无桥接帧：锚定由全片共享参考素材承担，分段**不得**套用 issue #9 的
# 「分段恒单图开场锚」（I2VA 锚定行进 ref 段即为误用）。
# ---------------------------------------------------------------------------

from minimax_h3_prompt.segment_prompts import (  # noqa: E402
    assemble_ref_segment,
    render_ref_segment_annotations,
    validate_ref_segment,
)
from minimax_h3_prompt.tools.h3_validator import split_ref_sections  # noqa: E402

_REF_WHOLE_PROMPT = """subject_definitions:
<Subject 1> is 红裙女孩 (the girl in <Picture 1>), with long dark hair and a red dress.
<Subject 2> is 青铜钥匙 (the key in <Picture 2>), with an old green patina.

summary:
[reference generation] The target video shows 红裙女孩 walking into the garden and handing 青铜钥匙 over.

retention_analysis:
<Subject 1> (appears in [Shot 1], [Shot 2]): fully_preserved - the red dress and long dark hair are retained.
<Subject 2> (appears in [Shot 1], [Shot 2]): fully_preserved - the green patina is retained.

detailed_description:
The target video is in a cinematic autumn style with warm soft lighting.
[Shot 1] A medium shot frames the garden path. 红裙女孩 walks in holding 青铜钥匙.
[Shot 2] At 00:04.000, the shot cuts to a close-up as she hands 青铜钥匙 to the boy.

overall_soundscape:
Soft outdoor ambience with light footsteps continues throughout the scene.

non_diegetic_music:
N/A
"""

_REF_SEGMENT_BODY = """The target video is in a cinematic autumn style with warm soft lighting.
[Shot 1] A medium shot frames the garden path. 红裙女孩 walks in holding 青铜钥匙.
[Shot 2] At 00:03.000, the shot cuts to a close-up as she hands 青铜钥匙 to the boy."""


def _ref_segment_sample(anaphora: str = "", omit_annotations: bool = False) -> str:
    """自包含六段式正样本：定义性段落逐段重复 + 时间轴注记 + 起止状态声明。"""
    annotations = render_ref_segment_annotations(
        segment_number=2, total_segments=3, start_s=8, end_s=15, total_s=22,
        start_state="the girl in the red dress stands on the garden path holding the bronze key",
        end_state="the bronze key has just been handed over to the boy",
    )
    sections = split_ref_sections(_REF_WHOLE_PROMPT)
    return assemble_ref_segment(
        subject_definitions=sections["subject_definitions"],
        retention_analysis=sections["retention_analysis"],
        task_type="reference generation",
        summary_body="The girl in the red dress hands the bronze key over on the garden path.",
        detailed_body=_REF_SEGMENT_BODY + anaphora,
        overall_soundscape="Soft outdoor ambience with light footsteps continues.",
        non_diegetic_music="N/A",
        annotations="" if omit_annotations else annotations,
    )


def test_ref_segment_annotations_carry_order_window_and_states():
    """时间轴注记（段序+起止秒）与起止状态声明：canonical 形态一次成型。"""
    line = render_ref_segment_annotations(
        segment_number=2, total_segments=4, start_s=8, end_s=15, total_s=22,
        start_state="the girl stands at the gate", end_state="the key is handed over")
    assert "Segment 2 of 4" in line
    assert "covering 8s-15s of the full 22s video" in line
    assert "This segment begins with the girl stands at the gate." in line
    assert "This segment ends with the key is handed over." in line


def test_validate_ref_segment_flags_retention_subject_without_definition():
    """留存分析点名了定义块里没有的 Subject（2026-10-26 段 4 实测）。

    素材子集按图裁、留存分析按镜头裁，两者不同源时就会留下悬空标签：段 4 的定义块
    只剩 A，缩到 Shot 4 的那条仍写着另外五个 Subject。此前这一层没有任何检查，
    校验器给 0 条 issue——必须有牙，否则只能靠组装器悄悄兜底。
    """
    text = _ref_segment_sample().replace(
        "<Subject 2> (appears in", "<Subject 9> (appears in")
    issues = validate_ref_segment(
        text, duration=7, segment_number=2, total_segments=3, start_s=8, total_s=22,
        ref_meta=[(1, "红裙女孩", "…"), (2, "青铜钥匙", "…")])
    codes = [i.code for i in issues if i.severity == "error"]
    assert "SEGMENT_RETENTION_UNDEFINED" in codes, codes


def test_validate_ref_segment_accepts_compliant_sample():
    issues = validate_ref_segment(
        _ref_segment_sample(), duration=7, segment_number=2, total_segments=3,
        start_s=8, total_s=22, ref_meta=[(1, "红裙女孩", "…"), (2, "青铜钥匙", "…")])
    errors = [i for i in issues if i.severity == "error"]
    assert errors == [], [f"{i.code}: {i.message}" for i in errors]


def test_validate_ref_segment_flags_anaphora():
    """禁用指代前文的措辞（issue #46）：对无记忆模型「如前所述」是无效信息。"""
    for phrase in ("as mentioned before", "as described earlier",
                   "the previous segment", "如前所述"):
        issues = validate_ref_segment(
            _ref_segment_sample(anaphora=f" She {phrase} explained the plan."),
            duration=7, segment_number=2, total_segments=3, start_s=8, total_s=22)
        codes = [i.code for i in issues if i.severity == "error"]
        assert "SEGMENT_ANAPHORA" in codes, f"{phrase!r} 未被判出：{codes}"


def test_validate_ref_segment_requires_timeline_note():
    issues = validate_ref_segment(
        _ref_segment_sample(omit_annotations=True),
        duration=7, segment_number=2, total_segments=3, start_s=8, total_s=22)
    codes = [i.code for i in issues if i.severity == "error"]
    assert "SEGMENT_TIMELINE_MISSING" in codes
    assert "SEGMENT_STATE_MISSING" in codes


def test_validate_ref_segment_requires_all_registry_pictures_in_definitions():
    """「定义逐段重复」要有牙：登记图有一张没进 subject_definitions 即 error——
    段 2 不带定义就是无参照描述（issue #46）。"""
    text = _ref_segment_sample().replace(
        "<Subject 2> is 青铜钥匙 (the key in <Picture 2>), with an old green patina.\n", "")
    issues = validate_ref_segment(
        text, duration=7, segment_number=2, total_segments=3, start_s=8, total_s=22,
        ref_meta=[(1, "红裙女孩", "…"), (2, "青铜钥匙", "…")])
    codes = [i.code for i in issues if i.severity == "error"]
    assert "SEGMENT_DEFS_INCOMPLETE" in codes


def test_assemble_ref_segment_repeats_definitional_sections_verbatim():
    """组装器保证「定义性段落逐段重复」：subject_definitions / retention_analysis
    取整片原文逐字进每段，注记置于 detailed_description 顶部。"""
    sections = split_ref_sections(_REF_WHOLE_PROMPT)
    annotations = render_ref_segment_annotations(
        segment_number=1, total_segments=2, start_s=0, end_s=15, total_s=22,
        start_state="the garden is empty", end_state="the girl stands on the path")
    out = assemble_ref_segment(
        subject_definitions=sections["subject_definitions"],
        retention_analysis=sections["retention_analysis"],
        task_type="reference generation",
        summary_body="The girl walks into the garden.",
        detailed_body=_REF_SEGMENT_BODY,
        overall_soundscape="Outdoor ambience.",
        non_diegetic_music="N/A",
        annotations=annotations)
    parsed = split_ref_sections(out)
    assert parsed["subject_definitions"].strip() == sections["subject_definitions"].strip()
    assert parsed["retention_analysis"].strip() == sections["retention_analysis"].strip()
    assert parsed["detailed_description"].startswith(annotations)
    assert "Segment 1 of 2" in parsed["detailed_description"]
    assert parsed["summary"].lstrip().startswith("[reference generation]")


def test_ref_segment_prompt_has_no_i2va_anchor_line():
    """issue #9「分段恒单图开场锚」不进多参：ref 段不得出现 I2VA 对齐锚定行。"""
    from minimax_h3_prompt.tools.h3_validator import has_align_instruction

    text = _ref_segment_sample()
    assert not any(has_align_instruction(line) for line in text.splitlines())


def test_validate_ref_segment_bans_align_lines():
    """锚定行混入多参段 → error（对抗验证 B2）：检出必须有牙——写段指令删掉禁令、
    写手吐了 L2VA 锚定行时，ref 校验原本只会报词数 warning、0 error。"""
    for anchor in (I2VA_ANCHOR_LINE, ALIGN_TEMPLATES["L2VA"]):
        text = anchor + "\n\n" + _ref_segment_sample()
        codes = [i.code for i in validate_ref_segment(
            text, duration=7, segment_number=2, total_segments=3,
            start_s=8, total_s=22) if i.severity == "error"]
        assert "REF_SEGMENT_ALIGN_BANNED" in codes, f"锚定行未被判出：{anchor!r}"


def test_rebase_keeps_in_sentence_beats_on_first_shot():
    """首块句中节拍不是切点时间：`\\A` 锚定后不被当切点剥掉（对抗验证 B1）。

    删掉 `rebase_ref_shot_blocks` 的首块剥切点逻辑、或把 `_LEADING_AT_RE` 的
    `\\A` 锚去掉，本条都必须红——句中节拍被静默吞掉是无告警的数据损坏。
    """
    from minimax_h3_prompt.segment_prompts import rebase_ref_shot_blocks

    body = rebase_ref_shot_blocks(
        ["[Shot 1] Wide view of the harbor. At 00:02.500, gulls scatter as the ferry docks."], 0)
    assert "At 00:02.500" in body  # 句中节拍保留（0 基下数值不变）
    assert "At 00:00.000" not in body

    mid = rebase_ref_shot_blocks(
        ["[Shot 2] At 00:12.000, the shot cuts to the pier. At 00:14.000, a gull lands."], 12)
    assert "At 00:12.000" not in mid  # 段内首镜的切点时间剥掉（[Shot 1] 无切点）
    assert "At 00:02.000" in mid      # 句中节拍重基（14-12=2）


# --- 多参写段请求（v2 规划式 与 规划失败回退式，同改同测）---------------------

from minimax_h3_prompt.segment_planner import SegmentPlan  # noqa: E402
from minimax_h3_prompt.segment_prompts import (  # noqa: E402
    I2VA_ANCHOR_LINE,
    build_ref_segment_v2_request,
    rewrite_ref_segment_prompt,
)
from minimax_h3_prompt.tools.h3_validator import ALIGN_TEMPLATES  # noqa: E402


def _ref_plans():
    return [
        SegmentPlan(index=0, start_s=0, end_s=8, shots_in_segment=(1,), summary="开场",
                    end_hook="the girl stands at the gate", start_state="the garden path is empty"),
        SegmentPlan(index=1, start_s=8, end_s=15, shots_in_segment=(2,), summary="交钥匙",
                    end_hook="the key has been handed over",
                    start_state="the girl stands on the garden path holding the key"),
    ]


def _ref_request_kwargs():
    sections = split_ref_sections(_REF_WHOLE_PROMPT)
    return dict(
        sections=sections,
        shot_texts=["[Shot 2] A close-up as she hands 青铜钥匙 to the boy."],
        total_s=22,
    )


def _ref_v2_llm():
    class _LLM:
        def __init__(self):
            self.requests: list[str] = []

        def invoke(self, request, config=None):
            self.requests.append(request)
            return _ref_segment_sample()

    return _LLM()


def test_ref_v2_request_carries_multi_ref_disciplines():
    """v2 规划式请求：时间窗纪律、起止状态、定义块照抄、禁指代前文、无 I2VA 锚定。"""
    plan, all_plans = _ref_plans()[1], _ref_plans()
    request = build_ref_segment_v2_request(plan, all_plans, **_ref_request_kwargs())
    # 自包含六段式与定义逐段重复
    assert "subject_definitions" in request and "原样复制" in request
    assert "<Subject 1> is 红裙女孩" in request  # 定义块给到手上
    # 时间轴注记与起止状态声明由组装器注入（写段器不得自写、不得改动）
    assert "组装器注入" in request
    assert "the girl stands on the garden path holding the key" in request  # 起始状态
    assert "the key has been handed over" in request  # 末态
    # 时间窗纪律与禁止指代前文
    assert "时间窗" in request
    assert "as mentioned before" in request  # 禁令点名典型形态
    assert "无跨段记忆" in request
    # 多参锚定语义（issue #46 AC7）：无桥接帧、不套 issue #9 单图开场锚
    assert "桥接帧" in request and "参考素材" in request
    assert I2VA_ANCHOR_LINE not in request


def test_fallback_ref_rewrite_request_carries_same_disciplines():
    """回退式（规划失败）的重写请求同改同测：漏一条就等规划一失败掉一个档次。"""
    sections = split_ref_sections(_REF_WHOLE_PROMPT)

    class _LLM:
        last_request = ""

        def invoke(self, request, config=None):
            self.llm_last = request
            return _ref_segment_sample()

    llm = _LLM()
    rewrite_ref_segment_prompt(
        base_prompt=_REF_WHOLE_PROMPT, plan=_ref_plans()[1], total_segments=2,
        total_s=22, shot_texts=["[Shot 2] A close-up as she hands the key over."], llm=llm)
    request = llm.llm_last
    assert "subject_definitions" in request and "原样复制" in request
    assert "as mentioned before" in request
    assert "无跨段记忆" in request
    assert "组装器注入" in request
    assert I2VA_ANCHOR_LINE not in request
    assert sections["subject_definitions"].splitlines()[1] in request  # 定义块随请求下发


# ---------------------------------------------------------------------------
# 禁止指代前文单源化（#315）：四条 Python 写段请求都带真源那句，模板里只剩一份措辞
# ---------------------------------------------------------------------------
from minimax_h3_prompt.writing_disciplines import ANAPHORA_DISCIPLINE  # noqa: E402


def test_anaphora_discipline_has_exactly_one_copy_in_each_template():
    """纪律文本只剩一处真源：每个模板里它恰好出现一次（重抄一份就会数到 2）。"""
    from minimax_h3_prompt.segment_prompts import (
        _REF_SEGMENT_DISCIPLINES,
        _REWRITE_INSTRUCTION,
        _SEGMENT_V2_INSTRUCTION,
    )

    for name, tpl in (
        ("首尾帧 v2", _SEGMENT_V2_INSTRUCTION),
        ("首尾帧回退", _REWRITE_INSTRUCTION),
        ("多参", _REF_SEGMENT_DISCIPLINES),
    ):
        assert tpl.count(ANAPHORA_DISCIPLINE) == 1, \
            f"{name} 模板里禁止指代前文的纪律不是恰好一份"


def test_all_four_python_write_requests_carry_the_anaphora_discipline():
    """首尾帧 v2/回退、多参 v2/回退四条请求都含规范纪律句（#315 AC）。

    首尾帧两条此前**根本没有**这条纪律：写段器照抄「如前所述」会被校验器判死，
    白耗一轮有界重写；多参那两条原来是硬拷贝，现在与真源同一句。
    """
    # 首尾帧 v2
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _v2_plans()
    frame_v2 = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    # 首尾帧回退（规划失败才走的那条）
    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    frame_llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, frame_llm)
    # 多参 v2 与规划失败回退
    ref_all = _ref_plans()
    ref_plan = ref_all[1]
    ref_v2 = build_ref_segment_v2_request(ref_plan, ref_all, **_ref_request_kwargs())
    ref_llm = _ref_v2_llm()
    rewrite_ref_segment_prompt(
        base_prompt=_REF_WHOLE_PROMPT, plan=ref_plan, total_segments=2,
        total_s=22, shot_texts=["[Shot 2] A close-up as she hands the key over."],
        llm=ref_llm)

    for name, request in (
        ("首尾帧 v2", frame_v2),
        ("首尾帧回退", frame_llm.last_request),
        ("多参 v2", ref_v2),
        ("多参回退", ref_llm.requests[0]),
    ):
        assert ANAPHORA_DISCIPLINE in request, f"{name} 请求缺禁止指代前文的纪律句"


def test_wordlist_reaches_both_ref_segment_requests():
    """落笔侧词表（ADR 0007 同一份切片）也进两条多参写段请求——「一套有一套没有」
    正是 ADR 0007 否决的形态，回退路径最晚暴露。"""
    from minimax_h3_prompt import film_language

    marker = film_language.video_source_headline().strip()
    assert marker, "真源没有标题行——标记串取空会让这条断言永远为真"

    plan, all_plans = _ref_plans()[1], _ref_plans()
    v2_request = build_ref_segment_v2_request(plan, all_plans, **_ref_request_kwargs())
    assert marker in v2_request and "## 词表：景别" in v2_request
    # 词表前言自带「edge-stability / 锚定行」两处首尾帧链指针（对抗验证 C2 实证）——
    # 注入必须带多参适用范围声明把它中和，否则与本请求的禁止清单自相矛盾。
    assert "一概不用" in v2_request

    class _LLM:
        def invoke(self, request, config=None):
            self.last = request
            return _ref_segment_sample()

    llm = _LLM()
    rewrite_ref_segment_prompt(
        base_prompt=_REF_WHOLE_PROMPT, plan=plan, total_segments=2,
        total_s=22, shot_texts=["[Shot 2] …"], llm=llm)
    assert marker in llm.last and "## 词表：景别" in llm.last
    assert "一概不用" in llm.last


def test_write_ref_segment_v2_returns_self_contained_document():
    """v2 写段产出经组装器归一：定义逐字重复、注记置顶、校验零 error。"""
    from minimax_h3_prompt.segment_prompts import write_ref_segment_v2

    plan, all_plans = _ref_plans()[1], _ref_plans()
    llm = _ref_v2_llm()
    text = write_ref_segment_v2(
        plan, all_plans, llm=llm,
        ref_meta=[(1, "红裙女孩", "…"), (2, "青铜钥匙", "…")],
        task_type="reference generation", **_ref_request_kwargs())
    assert text is not None
    sections = split_ref_sections(text)
    whole = split_ref_sections(_REF_WHOLE_PROMPT)
    assert sections["subject_definitions"].strip() == whole["subject_definitions"].strip()
    assert "Segment 2 of 2" in sections["detailed_description"]
    assert "covering 8s-15s of the full 22s video" in sections["detailed_description"]
    errors = [i for i in validate_ref_segment(
        text, duration=plan.duration_s, segment_number=2, total_segments=2,
        start_s=8, total_s=22, ref_meta=[(1, "红裙女孩", "…"), (2, "青铜钥匙", "…")])
        if i.severity == "error"]
    assert errors == [], [f"{i.code}: {i.message}" for i in errors]


def test_write_ref_segment_v2_retries_on_errors_bounded():
    """产出含指代前文 → issue 回插重写（有界 MAX_SEGMENT_ATTEMPTS），不静默放行。"""
    from minimax_h3_prompt.segment_prompts import MAX_SEGMENT_ATTEMPTS, write_ref_segment_v2

    bad = _ref_segment_sample(anaphora=" As mentioned before, she also waves.")
    replies = [bad, bad, bad]  # 全坏：验证重写有界

    class _LLM:
        def __init__(self):
            self.requests: list[str] = []

        def invoke(self, request, config=None):
            self.requests.append(request)
            return replies[len(self.requests) - 1]

    llm = _LLM()
    plan, all_plans = _ref_plans()[1], _ref_plans()
    text = write_ref_segment_v2(
        plan, all_plans, llm=llm,
        task_type="reference generation", **_ref_request_kwargs())
    assert len(llm.requests) == MAX_SEGMENT_ATTEMPTS  # 有界
    assert "SEGMENT_ANAPHORA" in llm.requests[1]  # issue 回插重写请求
    assert text is not None  # 仍不合格交回原文（当面给用户看），不返回 None 装死


def test_camera_speed_guidance_reaches_all_five_segment_requests():
    """「机位速度按剧情选」必须真发到**五条**写段路径（2026-10-26 撤禁令时的接线断言）。

    只断言模板常量是「被测物自身的单测」——常量对了、请求组装时漏掉，照样不报红。
    本仓已多次吃过「规则在、接线不在」，所以这里在五个调用点直接钉：
    首尾帧 v2 / 首尾帧回退 / 多参 v2 / 多参回退 / 导演台（#316 补齐第五个消费者）。

    #313 起 marker 用真源常量全文：只钉「机位速度按剧情选」这几个字的话，各处仍可
    各留一份缩水拷贝而不报红——单源化的验收物就是「出站请求里是同一整句」。
    """
    from minimax_h3_prompt.segment_prompts import (
        build_segment_v2_request,
        rewrite_ref_segment_prompt,
        rewrite_segment_prompt,
    )
    from minimax_h3_prompt.writing_disciplines import CAMERA_SPEED_DISCIPLINE

    marker = CAMERA_SPEED_DISCIPLINE

    plans = _v2_plans()
    base_v2 = build_segment_v2_request(plans[1], plans, {"shot_table": "x"})
    assert marker in base_v2, "首尾帧 v2 请求没带上机位速度指引"

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert marker in llm.last_request, "首尾帧回退请求没带上机位速度指引"

    plan, all_plans = _ref_plans()[1], _ref_plans()
    ref_v2 = build_ref_segment_v2_request(plan, all_plans, **_ref_request_kwargs())
    assert marker in ref_v2, "多参 v2 请求没带上机位速度指引"

    ref_llm = _ref_v2_llm()
    rewrite_ref_segment_prompt(
        base_prompt=_REF_WHOLE_PROMPT, plan=plan, total_segments=len(all_plans),
        total_s=22, shot_texts=["[Shot 2] A close-up as she hands 青铜钥匙 to the boy."],
        llm=ref_llm,
    )
    assert marker in ref_llm.requests[-1], "多参回退请求没带上机位速度指引"

    # 第五个消费者：导演台的写段模型先读系统提示，指令里没有这句话就整条路线缺失。
    from minimax_h3_prompt.director.prompts import load_instruction

    assert marker in load_instruction("r2v"), "导演台写段指令没带上机位速度指引"


def test_director_write_modes_carry_the_single_camera_speed_discipline():
    """导演台四种写段模式的指令都携带真源全文，旧措辞「不要把「静态」当默认」绝迹（#313）。

    导演台侧由占位符取值（#312），这里守的是**替换后的出站文本**：真源一改，四种模式
    同时生效；旧措辞若从某处漏回来，说明还有第二份拷贝。
    """
    from minimax_h3_prompt.director.prompts import load_instruction
    from minimax_h3_prompt.writing_disciplines import CAMERA_SPEED_DISCIPLINE

    for mode in ("t2v", "i2v", "fl2v", "r2v"):
        text = load_instruction(mode)
        assert CAMERA_SPEED_DISCIPLINE in text, f"{mode} 缺机位速度真源全文"
        assert "不要把「静态」当默认" not in text, f"{mode} 仍带旧措辞"


def test_future_events_discipline_reaches_all_four_segment_requests():
    """「时间窗外剧情禁区」这一族必须真发到四条写段请求（#314）。

    两条 v2 请求靠「块尾追加纪律句」携带；两条回退路径拿不到 all_plans（没有窗外
    清单可列），纪律句直接写进共用的指令正文——否则五条写段路径里有两条整族缺失，
    #316 的跨路线守卫会当场红。只断言常量本身是「被测物自身的单测」，钉的是接线。
    """
    from minimax_h3_prompt import writing_disciplines as wd
    from minimax_h3_prompt.segment_prompts import (
        build_segment_v2_request,
        rewrite_ref_segment_prompt,
        rewrite_segment_prompt,
    )

    plans = _v2_plans()
    base_v2 = build_segment_v2_request(plans[0], plans, {"shot_table": "x"})
    assert wd.FUTURE_EVENTS_DISCIPLINE in base_v2, "首尾帧 v2 请求没带上窗外剧情禁区纪律"
    assert wd.FUTURE_EVENTS_TITLE in base_v2, "首尾帧 v2 请求没带上真源标题句"

    segments = split_shots_from_prompt(SAMPLE_PROMPT, total_duration=15.0)
    llm = FakeLLM()
    rewrite_segment_prompt(segments[1], SAMPLE_PROMPT, llm)
    assert wd.FUTURE_EVENTS_DISCIPLINE in llm.last_request, \
        "首尾帧回退请求没带上窗外剧情禁区纪律"

    plan, all_plans = _ref_plans()[0], _ref_plans()
    ref_v2 = build_ref_segment_v2_request(plan, all_plans, **_ref_request_kwargs())
    assert wd.FUTURE_EVENTS_DISCIPLINE in ref_v2, "多参 v2 请求没带上窗外剧情禁区纪律"
    assert wd.FUTURE_EVENTS_TITLE in ref_v2, "多参 v2 请求没带上真源标题句"

    ref_llm = _ref_v2_llm()
    rewrite_ref_segment_prompt(
        base_prompt=_REF_WHOLE_PROMPT, plan=plan, total_segments=len(all_plans),
        total_s=22, shot_texts=["[Shot 1] A wide view of the garden path."],
        llm=ref_llm,
    )
    assert wd.FUTURE_EVENTS_DISCIPLINE in ref_llm.requests[-1], \
        "多参回退请求没带上窗外剧情禁区纪律"


def test_v2_requests_keep_computing_the_future_event_list():
    """清单仍由调用点现算（#314 AC2）：后续段的 summary 必须原样出现在两条 v2 请求里。

    真源只有标题句与纪律句；把清单也搬进常量就会在此处红——同一份输入下，
    清单内容与改动前一致才是「行为不变」的判据。
    """
    from minimax_h3_prompt.segment_prompts import (
        build_ref_segment_v2_request,
        build_segment_v2_request,
    )

    plans = _v2_plans()
    request = build_segment_v2_request(plans[0], plans, {"shot_table": "x"})
    later = plans[1]
    assert later.summary not in plans[0].summary  # 标记串不能是本段自己的
    assert f"- Segment {later.index + 1} ({later.start_s}-{later.end_s}s): {later.summary}" \
        in request, "首尾帧 v2 的事件清单没有现算后续段"

    ref_plan, ref_all = _ref_plans()[0], _ref_plans()
    ref_later = ref_all[1]
    ref_request = build_ref_segment_v2_request(
        ref_plan, ref_all, **_ref_request_kwargs())
    assert f"- Segment {ref_later.index + 1} ({ref_later.start_s}-{ref_later.end_s}s): " \
        f"{ref_later.summary}" in ref_request, "多参 v2 的事件清单没有现算后续段"
