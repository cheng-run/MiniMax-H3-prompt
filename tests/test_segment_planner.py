"""segment planner（4-10s 整秒分段规划）测试。"""
import pytest

from minimax_h3_prompt.segment_planner import (
    FRAME_CONTEXT_HEADER,
    SegmentPlan,
    _load_instruction,
    parse_segment_plan,
    plan_segments,
)


def _sample(**overrides):
    payload = {
        "index": 0,
        "start_s": 0,
        "end_s": 4,
        "shots_in_segment": [1],
        "summary": "开场",
        "end_hook": "她起身走出教室",
    }
    payload.update(overrides)
    return payload


def test_parse_valid_two_segments():
    text = """{"segments": [
        {"index": 0, "start_s": 0, "end_s": 4, "shots_in_segment": [1], "summary": "A", "end_hook": "钩子A"},
        {"index": 1, "start_s": 4, "end_s": 9, "shots_in_segment": [2], "summary": "B", "end_hook": "钩子B"}
    ]}"""
    plans = parse_segment_plan(text, total_s=9)
    assert plans is not None
    assert len(plans) == 2
    assert plans[0].duration_s == 4
    assert plans[1].start_s == 4
    assert plans[1].end_hook == "钩子B"


def test_reject_non_integer_boundary():
    # start_s = "4.5" 应int化失败
    text = '{"segments": [{"index": 0, "start_s": "4.5", "end_s": 9, "shots_in_segment": [1]}]}'
    assert parse_segment_plan(text, total_s=9) is None


def test_reject_too_short_segment():
    text = '{"segments": [{"index": 0, "start_s": 0, "end_s": 2, "shots_in_segment": [1]}]}'
    assert parse_segment_plan(text, total_s=2) is None


def test_ref_plan_accepts_11_to_15_but_base_stays_conservative():
    """规划验收闸分路线（ADR 0012）：ref 档 4–15（59- 节点契约，issue #46）；
    base 保持 4–10 保守档**硬闸**——工作流 62 节点档未复核，放行 11–15s 就是让
    不听话的 LLM 规划出 ComfyUI 可能选不出时长的段（「≤15s 路径不受影响」）。"""
    text = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 11, "shots_in_segment": [1],'
            ' "summary": "A", "start_state": "s0", "end_hook": "e0"}]}')
    assert parse_segment_plan(text, total_s=11, mode="ref") is not None
    assert parse_segment_plan(text, total_s=11) is None  # base：11s 拒收（行为与 #46 前一致）


def test_reject_too_long_segment():
    text = '{"segments": [{"index": 0, "start_s": 0, "end_s": 16, "shots_in_segment": [1]}]}'
    assert parse_segment_plan(text, total_s=16) is None
    ref_text = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 16, "shots_in_segment": [1],'
                ' "summary": "A", "start_state": "s0", "end_hook": "e0"}]}')
    assert parse_segment_plan(ref_text, total_s=16, mode="ref") is None  # ref 上限 15


def test_reject_coverage_gap():
    text = """{"segments": [
        {"index": 0, "start_s": 0, "end_s": 4, "shots_in_segment": [1]},
        {"index": 1, "start_s": 6, "end_s": 10, "shots_in_segment": [2]}
    ]}"""
    assert parse_segment_plan(text, total_s=10) is None


def test_reject_incomplete_coverage():
    # 最后一段没覆盖到 total_s
    text = '{"segments": [{"index": 0, "start_s": 0, "end_s": 4, "shots_in_segment": [1]}]}'
    assert parse_segment_plan(text, total_s=9) is None


def test_end_can_extend_past_total():
    # 末段允许略长（4-10s 硬约束，超 1-2 秒留剪辑余量）
    # issue #95 起新写的规划必须声明末态，故 fixture 带上 end_hook——这条测的是时长
    # 余量，不是末态契约（末态契约由下面专门的两条用例钉）。
    text = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 10, "shots_in_segment": [1],'
            ' "summary": "A", "end_hook": "她收住脚步、肩膀仍微微前倾"}]}')
    plans = parse_segment_plan(text, total_s=9)
    assert plans is not None
    assert plans[0].end_s == 10


# ---------------------------------------------------------------------------
# 多参分段（issue #46）：mode="ref" 的规划产物契约
# 多参无桥接帧：end_hook 不再是「下段首帧锚」，与 start_state 一起作为**起止状态声明**
# 进每段提示词（时间轴注记的对位依据），故两者缺一即拒收（拒收→调用方回退机械拆分）。
# ---------------------------------------------------------------------------

def test_parse_ref_plan_requires_start_and_end_states():
    """ref 规划缺 start_state（或缺末态）→ None：状态声明是每段提示词的必带内容。"""
    no_start = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8,'
                ' "shots_in_segment": [1], "summary": "A", "end_hook": "她合上书"}]}')
    no_end = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8,'
              ' "shots_in_segment": [1], "summary": "A", "start_state": "她站在门口"}]}')
    assert parse_segment_plan(no_start, total_s=8, mode="ref") is None
    assert parse_segment_plan(no_end, total_s=8, mode="ref") is None


def test_parse_ref_plan_carries_states():
    text = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8, "shots_in_segment": [1],'
            ' "summary": "A", "start_state": "the girl stands at the gate",'
            ' "end_hook": "the girl hands the key over"}]}')
    plans = parse_segment_plan(text, total_s=8, mode="ref")
    assert plans is not None
    assert plans[0].start_state == "the girl stands at the gate"
    assert plans[0].end_hook == "the girl hands the key over"


def test_base_plan_still_needs_no_start_state():
    """首尾帧链（base）的 plan 契约不变：end_hook 之外不新增必填字段。"""
    text = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8, "shots_in_segment": [1],'
            ' "summary": "A", "end_hook": "钩子"}]}')
    plans = parse_segment_plan(text, total_s=8)
    assert plans is not None
    assert plans[0].start_state == ""


def test_base_parse_rejects_missing_or_blank_end_hook():
    """issue #95：新写的首尾帧链规划必须声明本段末态（与多参对齐）。

    末态声明是写段器「动作在本段时长内落定」的唯一对照物，也是锚帧语义校验判
    「尾帧到没到」的参照——空串照样过等于让每段自己随意收尾。
    """
    missing = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8, "shots_in_segment": [1],'
               ' "summary": "A"}]}')
    empty = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8, "shots_in_segment": [1],'
             ' "summary": "A", "end_hook": ""}]}')
    blank = ('{"segments": [{"index": 0, "start_s": 0, "end_s": 8, "shots_in_segment": [1],'
             ' "summary": "A", "end_hook": "   "}]}')
    assert parse_segment_plan(missing, total_s=8) is None
    assert parse_segment_plan(empty, total_s=8) is None
    assert parse_segment_plan(blank, total_s=8) is None


def test_old_plan_json_without_end_hook_key_still_reads():
    """向后兼容：旧 plan.json 缺 ``end_hook`` 键仍可读、不得炸（issue #95）。

    严格化只针对**新写的**规划（``parse_segment_plan`` 解析模型输出）；已落盘的旧
    分段是续跑的唯一依据，因缺一个键就读不回来等于把用户的进度变成废纸。
    """
    old = {"index": 0, "start_s": 0, "end_s": 4,
           "shots_in_segment": [1], "summary": "旧规划"}
    plan = SegmentPlan.from_dict(old)
    assert plan.end_hook == ""


def test_planner_instructions_forbid_cutting_mid_action():
    """issue #95：两份规划提示词都必须明文「不得在动作中途切开」。

    此前只有 base 的「优先在剧情节拍处切」——那是偏好，不是禁令；规划师照样可以把
    一个动作拦腰切成两段，写段器只能把半个动作压进时长里。2026-10-27 用户裁定多参
    侧同样加入；ref 必须保留它**既有**的例外：单个镜头本身超过 15 秒时允许镜内再切
    （那是装不进执行窗口的唯一合法例外，不许被这条禁令挤掉）。
    """
    for mode in ("base", "ref"):
        text = _load_instruction(mode)
        assert "不得在动作中途切开" in text, f"{mode} 规划指令缺动作切分禁令"
    # 例外必须长在**这条禁令自己身上**：只查全文会让上方「硬约束」里的同一句话
    # 冒充通过——那条规则管的是拆段入口，读者读到「不得中途切开」时看不到它。
    ref = _load_instruction("ref")
    bullet = next(
        (blk for blk in ref.split("\n- ") if "不得在动作中途切开" in blk), "")
    assert "唯一例外" in bullet and "超过 15 秒" in bullet and "镜内" in bullet, (
        "ref 的『不得在动作中途切开』没带超长镜头的镜内切例外")


def test_planner_instruction_example_agrees_with_static_ban():
    """规划提示词的示例与正文禁令不得自相矛盾（issue #95）。

    旧版示例写「她停住脚步」，正文却把「停住不动」列成坏例子——照示例写就违规。
    用户裁定（2026-10-27）：示例改成**动作刚落定的姿态**（不与禁令字面撞词）；正文
    禁令收窄为只禁「画面完全静止／定格／冻结」，并明说「停住、站定、收住脚步」这类
    落定姿态可接受。
    """
    text = _load_instruction()
    assert "她停住脚步" not in text, "示例仍用与禁令字面撞的「停住脚步」"
    assert "她停住不动" not in text, "禁令仍把「停住」本身列为坏例子"
    assert "站定" in text and "收住脚步" in text, "没写明落定姿态（停住/站定/收住脚步）可接受"
    assert "画面完全静止" in text and "定格" in text and "冻结" in text


def test_parse_ref_plan_rejects_boundaries_off_shot_cuts():
    """「边界落在镜头切点」（issue #46 AC1）：给定切点表时，内部边界不在切点上即拒收。

    例外：镜头本身超长（>15s）时允许镜内切——那是「一个长镜头拆成多个执行段」
    （CONTEXT.md「Segment」）唯一允许的非切点边界。
    """
    cuts = (0, 5, 9, 14, 20)
    off_cut = ('{"segments": ['
               '{"index": 0, "start_s": 0, "end_s": 7, "shots_in_segment": [1], "summary": "A",'
               '  "start_state": "s0", "end_hook": "e0"},'
               '{"index": 1, "start_s": 7, "end_s": 20, "shots_in_segment": [2], "summary": "B",'
               '  "start_state": "s1", "end_hook": "e1"}]}')
    assert parse_segment_plan(off_cut, total_s=20, mode="ref", shot_cuts=cuts) is None

    on_cut = ('{"segments": ['
              '{"index": 0, "start_s": 0, "end_s": 9, "shots_in_segment": [1], "summary": "A",'
              '  "start_state": "s0", "end_hook": "e0"},'
              '{"index": 1, "start_s": 9, "end_s": 20, "shots_in_segment": [2], "summary": "B",'
              '  "start_state": "s1", "end_hook": "e1"}]}')
    plans = parse_segment_plan(on_cut, total_s=20, mode="ref", shot_cuts=cuts)
    assert plans is not None
    assert [p.start_s for p in plans] == [0, 9]


def test_parse_ref_plan_allows_split_inside_overlong_shot():
    """单镜 17s（>15）：镜内边界合法（否则该镜头根本装不进 4–15s 窗口）。"""
    cuts = (0, 17)
    split_inside = ('{"segments": ['
                    '{"index": 0, "start_s": 0, "end_s": 10, "shots_in_segment": [1], "summary": "A",'
                    '  "start_state": "s0", "end_hook": "e0"},'
                    '{"index": 1, "start_s": 10, "end_s": 17, "shots_in_segment": [1], "summary": "B",'
                    '  "start_state": "s1", "end_hook": "e1"}]}')
    plans = parse_segment_plan(split_inside, total_s=17, mode="ref", shot_cuts=cuts)
    assert plans is not None


def test_json_in_fence():
    text = '```json\n{"segments": [{"index": 0, "start_s": 0, "end_s": 5, "shots_in_segment": [1], "summary": "A", "end_hook": "B"}]}\n```'
    plans = parse_segment_plan(text, total_s=5)
    assert plans is not None
    assert plans[0].summary == "A"


def test_garbage_returns_none():
    assert parse_segment_plan("not json at all", total_s=10) is None


# ---------------------------------------------------------------------------
# 首帧锚定：plan 层不能只由中文分镜表生成
# bug：分镜表写「空店 + 店员趴着」，用户提交的首帧图却是「猫已在店内」，
# plan 层（summary/end_hook）固化了「空店→猫进门」，段 1 就此跑偏。
# ---------------------------------------------------------------------------

SAMPLE_PLAN_JSON = (
    '{"segments": [{"index": 0, "start_s": 0, "end_s": 5, "shots_in_segment": [1],'
    ' "summary": "开场", "end_hook": "钩子"}]}'
)


class FakeLLM:
    def __init__(self, reply=SAMPLE_PLAN_JSON):
        self.last_request = ""
        self._reply = reply

    # config 是直调等待看门狗传进来的回调配置（issue #67）——生产模型都收这个参数，
    # 假模型也必须同形，否则接线一上就 TypeError。
    def invoke(self, request, config=None):
        self.last_request = request
        return self._reply


def test_plan_segments_passes_frame_context_to_planner():
    """规划请求必须带上真实首帧画面，并声明它压过分镜表。"""
    llm = FakeLLM()
    plans = plan_segments("分镜表：[Shot 1] 深夜空店内……", 5, llm,
                          frame_context="视频第一帧实际画面：猫已站在门口地砖上")
    assert plans is not None
    assert FRAME_CONTEXT_HEADER in llm.last_request
    assert "猫已站在门口地砖上" in llm.last_request


def test_plan_segments_without_frame_context_omits_anchor_block():
    """没有帧图读图结果时不注入空锚定块（T2VA 视频无关键帧）。"""
    llm = FakeLLM()
    plan_segments("分镜表：[Shot 1] ……", 5, llm)
    assert FRAME_CONTEXT_HEADER not in llm.last_request


def test_planner_instruction_treats_real_frame_as_truth():
    """规划师指令本身写明了：实际画面是唯一事实源，冲突时以画面为准。"""
    instruction = _load_instruction()
    assert "实际画面" in instruction
    assert "以画面为准" in instruction
    # 图中已有的事物不得写成「尚未出现」
    assert "尚未出现" in instruction


# ---------------------------------------------------------------------------
# 用户修订进分段规划（issue #26）
# 规划层产出段边界与每段剧情概述——它看不到修订，段划分就可能与用户要求矛盾。
# 但**不依赖 state**：修订沿用 frame_context 的既有模式，经显式入参进来。
# ---------------------------------------------------------------------------

def test_plan_segments_passes_revision_context_to_planner():
    """规划请求必须带上累积修订与注入优先序。"""
    from minimax_h3_prompt.segment_prompts import render_revision_context

    llm = FakeLLM()
    ctx = render_revision_context(
        {"user_revisions": [{"round": 1, "layer": "frame", "text": "汉服改成现代审美"}]})
    plans = plan_segments("分镜表：[Shot 1] 深夜空店内……", 5, llm, revision_context=ctx)

    assert plans is not None
    assert "汉服改成现代审美" in llm.last_request
    # #419 关读图回写后优先序第一档换成「提交帧图」（交图事实本身），裁定不变。
    assert "提交帧图 > 用户累积修订 > 分镜表" in llm.last_request


def test_plan_segments_without_revisions_omits_block_and_never_takes_state():
    """没有修订时不注入空块；且规划函数**不依赖 state**——修订只能经显式入参进来。"""
    import inspect

    llm = FakeLLM()
    plan_segments("分镜表：[Shot 1] ……", 5, llm)

    assert "用户累积修订" not in llm.last_request
    assert "state" not in inspect.signature(plan_segments).parameters


# ---------------------------------------------------------------------------
# 多参分段规划（issue #46）：mode="ref"
# 多参无桥接帧（连续性靠共享参考素材＋起止状态声明＋时间轴注记对位）；issue #9
# 「分段恒单图开场锚」属首尾帧链，不许被误用到多参分段。
# ---------------------------------------------------------------------------

_REF_PLAN_JSON = (
    '{"segments": [{"index": 0, "start_s": 0, "end_s": 9, "shots_in_segment": [1],'
    ' "summary": "A", "start_state": "the girl stands at the gate",'
    ' "end_hook": "the girl hands the key over"}]}'
)


def test_plan_segments_ref_mode_requests_shot_cut_boundaries_and_states():
    """ref 规划请求必须钉三件事：边界落在镜头切点、4–15s 整数档、起止状态（英文进提示词）。"""
    llm = FakeLLM(_REF_PLAN_JSON)
    plans = plan_segments("分镜表：[Shot 1] ……", 9, llm,
                          mode="ref", shot_cuts=(0, 5, 9))
    assert plans is not None
    request = llm.last_request
    assert "镜头切点" in request
    assert "4-15" in request or "4–15" in request
    assert "start_state" in request and "end_hook" in request
    assert "英文" in request  # 状态声明进英文提示词正文，规划侧直接给英文


def test_plan_segments_ref_mode_rejects_off_cut_reply():
    """规划回复的边界不在切点上 → None（回退机械拆分），不把坏边界交给写段。"""
    off_cut = (
        '{"segments": ['
        '{"index": 0, "start_s": 0, "end_s": 7, "shots_in_segment": [1], "summary": "A",'
        '  "start_state": "s0", "end_hook": "e0"},'
        '{"index": 1, "start_s": 7, "end_s": 12, "shots_in_segment": [2], "summary": "B",'
        '  "start_state": "s1", "end_hook": "e1"}]}'
    )
    llm = FakeLLM(off_cut)
    assert plan_segments("分镜表：[Shot 1] ……", 12, llm,
                         mode="ref", shot_cuts=(0, 5, 8, 12)) is None


def test_base_planner_request_states_boundaries_off_shot_cuts():
    """#343：base 规划请求必须在**模型眼前的请求全文**里写出「边界不得落在切点」。

    判据只在 ``parse_segment_plan`` 里、指令不写，模型就只能凭自身偏好收口到切点，
    每条合规规划都被拒、回退机械拆分（它恰恰按切点切）——主修静默失效。
    同一句禁令也不得出现在多参请求里：两套规则方向相反，抄串就是串线。
    """
    base_llm = FakeLLM()
    plan_segments("分镜表：[Shot 1] At 00:00.000 ……", 9, base_llm)
    assert "内部段边界不得落在镜头切点上" in base_llm.last_request

    ref_llm = FakeLLM(_REF_PLAN_JSON)
    plan_segments("分镜表：[Shot 1] At 00:00.000 ……", 9, ref_llm,
                  mode="ref", shot_cuts=(0, 5, 9))
    assert "内部段边界不得落在镜头切点上" not in ref_llm.last_request
    # 反方向同样要防：多参那条「边界落在镜头切点」的硬规则不得被抄进 base 指令。
    # 规则行从 ref 指令真源**派生**、不字面重抄：抄一份字符串，ref 一改措辞它就
    # 恒不命中，守卫永不为红（原写法正是这个形态）。先断言派生源找得到规则行，
    # 找不到说明抽取条件失效，同样要让这条红。
    ref_rule_lines = [line.strip() for line in _load_instruction("ref").splitlines()
                      if "边界落在镜头切点" in line]
    assert ref_rule_lines, "多参规划指令里找不到「边界落在镜头切点」规则行——派生源失效"
    for line in ref_rule_lines:
        assert line not in base_llm.last_request, \
            f"多参的「边界落在镜头切点」规则被抄进了 base 指令（两路线方向相反）：{line}"


# ---------------------------------------------------------------------------
# base 段边界避开镜头切点（#343 / spec #342）
#
# base 长片靠尾帧桥接串段：内部段边界落在镜头切点上，段 2 的开场就是另一次机位，
# 桥接帧作为 first_frame 与段词打架（spec #342 的问题陈述：画面差量 50.8 vs 基线 7.4）。
# 多参的判据方向正好相反（边界**必须**落在切点上），两套各自只在自己的 mode 里生效。
# ---------------------------------------------------------------------------

_BASE_ON_CUT_REPLY = (
    '{"segments": ['
    '{"index": 0, "start_s": 0, "end_s": 6, "shots_in_segment": [1], "summary": "A",'
    ' "end_hook": "她停在栏杆边"},'
    '{"index": 1, "start_s": 6, "end_s": 12, "shots_in_segment": [2], "summary": "B",'
    ' "end_hook": "她坐下"}]}'
)
_BASE_OFF_CUT_REPLY = (
    '{"segments": ['
    '{"index": 0, "start_s": 0, "end_s": 7, "shots_in_segment": [1], "summary": "A",'
    ' "end_hook": "她停在栏杆边"},'
    '{"index": 1, "start_s": 7, "end_s": 12, "shots_in_segment": [2], "summary": "B",'
    ' "end_hook": "她坐下"}]}'
)


def test_base_plan_rejects_internal_boundary_on_shot_cut():
    """base：内部段边界落在镜头切点上（6s）→ 拒收，调用方回退机械拆分。"""
    assert parse_segment_plan(_BASE_ON_CUT_REPLY, total_s=12, shot_cuts=(0, 6, 12)) is None


def test_base_plan_accepts_internal_boundary_off_shot_cut():
    """base：边界避开切点（7s，落在 Shot 2 内部）→ 接受。"""
    plans = parse_segment_plan(_BASE_OFF_CUT_REPLY, total_s=12, shot_cuts=(0, 6, 12))
    assert plans is not None
    assert [plan.end_s for plan in plans[:-1]] == [7]


def test_base_plan_without_shot_cuts_skips_the_constraint():
    """切点抽不出来（传 None）时该约束不生效：同一份「边界在切点」的规划照常接受。"""
    assert parse_segment_plan(_BASE_ON_CUT_REPLY, total_s=12) is not None


@pytest.mark.parametrize("mode", ["mystery", "BASE"])
def test_unknown_mode_does_not_inherit_base_boundary_rule(mode):
    """非法/未知 mode 不套 base 边界纪律（#455 复审意见 1）。

    旧判据只在精确 ``mode == "base"`` 判边界；两段 0–5/5–10 且切点在 5，
    未知 mode 必须返回两段而非因误套 base 规则被拒收。
    """
    reply = (
        '{"segments": ['
        '{"start_s": 0, "end_s": 5, "shots_in_segment": [1], '
        '"summary": "A", "end_hook": "她停在栏杆边"},'
        '{"start_s": 5, "end_s": 10, "shots_in_segment": [2], '
        '"summary": "B", "end_hook": "她坐下"}]}'
    )
    plans = parse_segment_plan(
        reply, total_s=10, mode=mode, shot_cuts=(5,))
    assert plans is not None
    assert [(plan.start_s, plan.end_s) for plan in plans] == [(0, 5), (5, 10)]
    assert parse_segment_plan(reply, total_s=10, mode="base", shot_cuts=(5,)) is None


def test_ref_plan_judges_the_same_replies_the_opposite_way():
    """多参同一份回复的判定与 base 相反（防两条判据串线）。"""
    cuts = (0, 6, 12)
    on_cut_ref = _BASE_ON_CUT_REPLY.replace(
        '"summary"', '"start_state": "s", "summary"')
    off_cut_ref = _BASE_OFF_CUT_REPLY.replace(
        '"summary"', '"start_state": "s", "summary"')
    assert parse_segment_plan(on_cut_ref, total_s=12, mode="ref", shot_cuts=cuts) is not None
    assert parse_segment_plan(off_cut_ref, total_s=12, mode="ref", shot_cuts=cuts) is None


def test_old_plan_json_reads_even_if_its_boundary_sits_on_a_cut():
    """已落盘旧 plan.json 的兼容读口不受影响：``from_dict`` 不做切点校验。"""
    plan = SegmentPlan.from_dict({
        "index": 0, "start_s": 0, "end_s": 6, "shots_in_segment": [1],
        "summary": "旧规划", "end_hook": "钩子"})
    assert plan.end_s == 6  # 6s 恰是切点，但兼容读口不看切点表


# ---------------------------------------------------------------------------
# 切点抽取（#343）：复用多参侧 ``_shot_blocks`` 这一份实现——两套路线的边界规则
# 方向相反，但「切点在哪」必须是同一个答案。
# ---------------------------------------------------------------------------

from minimax_h3_prompt.segment_planner import shot_cuts_from_table  # noqa: E402


def test_shot_cuts_from_table_reads_shot_timestamps():
    table = (
        "分镜镜头表：\n"
        "[Shot 1] At 00:00.000, a medium shot of the woman under the umbrella.\n"
        "[Shot 2] At 00:06.400, a closer shot as she walks through the puddle."
    )
    # 时间戳按整数秒取整（ComfyUI 只有整数时长档），表尾补总时长。
    assert shot_cuts_from_table(table, 12) == (0, 6, 12)


def test_shot_cuts_from_table_returns_none_when_unextractable():
    """抽不出切点 → None（不做边界约束）：无时间戳、单镜、空表都算抽不出。"""
    assert shot_cuts_from_table("[Shot 1] 深夜空店内……", 12) is None
    assert shot_cuts_from_table(
        "[Shot 1] At 00:00.000, 深夜空店内……\n[Shot 2] 猫走进来", 12) is None
    assert shot_cuts_from_table("", 12) is None


# ---------------------------------------------------------------------------
# 机械拆段（issue #46「不均匀硬切，边界落在镜头切点」）：规划失败回退的确定性底座
# ---------------------------------------------------------------------------

from minimax_h3_prompt.segment_planner import pack_shots_into_segments  # noqa: E402


def _check_packed(segments, total_s, cuts):
    """公共结构断言：整数边界、4–15s、无缝覆盖全程。

    「边界落切点」不在这查：借秒/回挪产生的必要镜内边界与超长镜头拆分都是合法例外，
    精确到边界的期望由各用例自己断言（切点纪律见 test_pack_keeps_boundaries_on_shot_cuts）。
    """
    assert segments[0][0] == 0 and segments[-1][1] == total_s
    for (s0, e0), (s1, e1) in zip(segments, segments[1:]):
        assert e0 == s1  # 无缝
    for s, e in segments:
        assert float(s).is_integer() and float(e).is_integer()
        assert 4 <= e - s <= 15


def test_pack_keeps_boundaries_on_shot_cuts():
    """常规镜头群：段边界全部落在切点上（不均匀硬切）。"""
    cuts = [0, 5, 9, 14, 20]
    segments = pack_shots_into_segments([(0, 5), (5, 9), (9, 14), (14, 20)], 20)
    _check_packed(segments, 20, cuts)
    assert all(b in cuts for _, b in segments[:-1])
    assert len(segments) >= 2  # 20s 必然拆多段


def test_pack_merges_short_shots_to_reach_minimum():
    """碎镜（<4s）并邻：2s+2s 并成 4s 段，边界仍在切点上。"""
    cuts = [0, 2, 4, 17]
    segments = pack_shots_into_segments([(0, 2), (2, 4), (4, 17)], 17)
    _check_packed(segments, 17, cuts)
    assert segments[0] == (0, 4)


def test_pack_splits_overlong_shot_inside():
    """单镜 17s（>15）：镜内再切（唯一允许的非切点边界），整数档、末块吸收余数。"""
    cuts = [0, 17]
    segments = pack_shots_into_segments([(0, 17)], 17)
    _check_packed(segments, 17, cuts)
    assert len(segments) == 2


def test_pack_rebalances_tiny_window_before_long_shot():
    """首镜 3s 紧跟 13s 长镜：3s 单独成段违反 4s 下限 → 从长镜借 1s（必要镜内边界）。"""
    cuts = [0, 3, 16]
    segments = pack_shots_into_segments([(0, 3), (3, 16)], 16)
    _check_packed(segments, 16, cuts)
    assert segments == [(0, 4), (4, 16)]


def test_pack_pulls_back_from_previous_when_tail_under_min():
    """末段 2s 不够 4s 下限 → 从上一段挪秒（上段保持 ≥4s），而不是交出违规段。"""
    cuts = [0, 15, 17]
    segments = pack_shots_into_segments([(0, 15), (15, 17)], 17)
    _check_packed(segments, 17, cuts)
    assert segments == [(0, 13), (13, 17)]


def test_pack_single_short_film_keeps_one_segment():
    """≤15s 整条（打包入口不该走到这，但纯函数要定死行为）：原样单段。"""
    assert pack_shots_into_segments([(0, 9)], 9) == [(0, 9)]


def test_ref_planner_instruction_declares_no_bridge_semantics():
    """ref 规划指令必须写明锚定语义（参考素材承担、无桥接帧），不许沿用首尾帧链的
    「下段首帧锚」语义（issue #9 裁定不进多参）。"""
    from minimax_h3_prompt.segment_planner import _load_instruction

    instruction = _load_instruction("ref")
    assert "参考素材" in instruction
    assert "桥接帧" in instruction
    assert "start_state" in instruction
    # 「首帧锚」只允许以**否定式**出现（声明 end_hook 不是它）——凡提及必为免责
    anchor_lines = [l for l in instruction.splitlines() if "首帧锚" in l]
    assert anchor_lines, "应当显式声明 end_hook 与首尾帧链的『下段首帧锚』无关"
    assert all("不是" in l for l in anchor_lines)


# ---------------------------------------------------------------------------
# 拆段改走直调等待看门狗（issue #67 / ADR 0019）
#
# 此前拆段直接 ``llm.invoke``：没有首字节事件、没有重试、没有预算，异常被吞成 None，
# 用户只看到白等 30 秒后静默降级为机械拆分。这里钉住两件事：
# 1) 调用失败会按尝试上限重试，且把病因与次数交回调用方（不再吞掉）；
# 2) 回复不合格仍是 None——「内容病」与「调用病」不压成一句诊断（ADR 0015）。
# ---------------------------------------------------------------------------

class _TimeoutLLM:
    """每次调用都在首字节前超时（生产形态：``openai.APITimeoutError``）。"""

    def __init__(self):
        self.calls = 0

    def invoke(self, request, config=None):
        import httpx
        from openai import APITimeoutError

        self.calls += 1
        raise APITimeoutError(
            request=httpx.Request("POST", "https://gw.example/v1/chat/completions"))


def test_plan_segments_retries_then_raises_with_cause_and_attempts():
    """规划调用卡住：按尝试上限重试，然后把「病因＋尝试次数」交给调用方。

    变异检验：把看门狗拆掉（退回裸 ``llm.invoke`` + 吞异常）时，``llm.calls`` 只有 1、
    也不会抛错——这条即红。
    """
    from minimax_h3_prompt import model_factory

    llm = _TimeoutLLM()
    with pytest.raises(RuntimeError) as excinfo:
        plan_segments("分镜表：[Shot 1] ……", 9, llm)

    assert llm.calls == model_factory._LLM_MAX_ATTEMPTS
    msg = str(excinfo.value)
    assert "卡住" in msg
    assert f"{model_factory._LLM_MAX_ATTEMPTS} 次" in msg


def test_plan_segments_emits_wait_events_for_the_banner_heartbeat():
    """等待事件从拆段这一层发出——这正是「已等 Xs / 判定卡住」行的来源。"""
    from minimax_h3_prompt.observability import reporter

    got: list[dict] = []
    reporter.subscribe(got.append)
    try:
        with pytest.raises(RuntimeError):
            plan_segments("分镜表：[Shot 1] ……", 9, _TimeoutLLM())
    finally:
        reporter.unsubscribe(got.append)

    waits = [e for e in got if e.get("type") == "agent_wait"]
    states = [e["state"] for e in waits]
    assert states.count("stuck") >= 1
    assert "retrying" in states
    assert all(e["role"] == "role_segment_planner" for e in waits)


def test_plan_segments_still_returns_none_on_bad_reply():
    """回复不合格（非 JSON）仍是 None：内容病不重试，交调用方回退机械拆分。"""
    llm = FakeLLM("not json at all")
    assert plan_segments("分镜表：[Shot 1] ……", 9, llm) is None
    # 只调一次：内容病没有重试（重发同样的问题没有意义）
    assert llm.last_request


def test_both_planner_prompts_no_longer_default_to_longer_simple_segments():
    """两条规划路线必须共用同一条时长分配口径（2026-10-26）。

    首尾帧与多参各有一份规划师提示词（`segment_planner.md` / `segment_planner_ref.md`），
    「改一处漏半处」是本仓反复吃过的那类缺陷。旧规则「简单场景可以拉长 8-10s / 8-15s」
    会让「一个呼吸＋两次抬眼」摊满整段，成片像慢放（实测帧间 MAD 0.26，同参数带拍点
    的上批 1.5–9.9）；两份都已改成「也不默认拉长」，这里把两条路径一起钉住。
    """
    from minimax_h3_prompt.segment_planner import _load_instruction

    for mode in ("base", "ref"):
        text = _load_instruction(mode)
        assert "也不默认拉长" in text, f"{mode} 规划指令仍把简单场景默认拉长"
        assert "简单场景可以拉长" not in text, f"{mode} 规划指令保留了旧的默认拉长措辞"
