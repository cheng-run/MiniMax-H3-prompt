"""#382 i2v 多段：每段自己的起点画面事实进入写段请求。

ADR 0043 决定 5（先图后词）要求每段段词的 0.00 秒以**本段自己的真实首帧**为准；
此前写段请求只有「开场首帧图」这一份全片级描述（#322），第 2..N 段的请求根本
拿不到自己的起点画面。本票把「段号 → 起点画面描述」映射接进写段入口：

1. ``hard_cut`` 段用映射里**本段自己**那一份，缺了（没传映射、缺键、值全空白）
   就点名段号报错，绝不静默回退成开场首帧描述——回退出的段词第一拍会与成片首帧
   当场矛盾，而且错误会按段数倍增；
2. ``opening`` 段仍用开场首帧描述（``start_frame_description``，#322 的来源），
   本票不改它的口径；
3. 一份请求里起点画面块**只出现本段那一份**；
4. N=1 与其它模式的默认调用路径逐字节不变（下面冻结改前的 sha256）。

缝取**出站文本**（``build_segment_request`` / ``write_director_segments`` / 单段与
改词组装口的返回值），不断言内部函数调用序列。
"""
from __future__ import annotations

import hashlib

import pytest

from minimax_h3_prompt.director.frames import (
    DirectorPlan,
    DirectorSegment,
    give_images_for,
    is_guided,
)
from minimax_h3_prompt.director.opening_still import (
    OPENING_STILL_BLOCK_HEAD,
    SEGMENT_STILL_BLOCK_HEAD,
)

# 两份描述刻意不同：字符串相同就分不清「哪一段的描述进了哪一份请求」。
_OPENING = "开场首帧：雨夜便利店门口，女人站在檐下，左手撑着黑伞。"
_SEGMENT_2 = "第 2 段起点：巷口积水倒映霓虹，男人背对镜头推门。"
_SHOT_TABLE = "[Shot 1] 雨夜街道。"
# 冻结哈希用的是改前脚本里的同一串字面量（#382 实现不动这些字节）。
_BASELINE_STILL = "雨夜便利店门口，女人站在檐下，左手撑着黑伞。"

# r2v 的定义块是写段请求的必填项（六节外壳的第 1、3 节逐字取它）。
_SUBJECT_DEFS = """subject_definitions:
<Picture 1> is a woman in a grey trench coat holding a black umbrella.

retention_analysis:
<Picture 1>: fully_preserved."""


def _seg(index: int, seg_type: str, mode: str, *, start: int = 0,
         export_frames: int = 107) -> DirectorSegment:
    """一段合法的段表条目：给图清单从给图契约取，不手写字面量。"""
    guided = is_guided(seg_type)
    declared = export_frames - 12 if guided else export_frames
    return DirectorSegment(
        index=index, type=seg_type, guided=guided, start_frame=start,
        end_frame=start + export_frames, declared_frames=declared,
        export_frames=export_frames, summary=f"段 {index} 剧情概述",
        end_hook=f"段 {index} 落定画面",
        give_images=give_images_for(seg_type, mode))


def _plan(mode: str, types: tuple[str, ...], *,
          export_frames: int = 107) -> DirectorPlan:
    segments = tuple(_seg(index, seg_type, mode,
                          start=(index - 1) * export_frames,
                          export_frames=export_frames)
                     for index, seg_type in enumerate(types, 1))
    return DirectorPlan(mode=mode, total_frames=export_frames * len(types),
                        segments=segments)


def _i2v_multi() -> DirectorPlan:
    """ADR 0043 的两段 i2v：第 1 段 opening、第 2 段 hard_cut。"""
    return _plan("i2v", ("opening", "hard_cut"))


# ---------------------------------------------------------------------------
# 1. 默认调用路径逐字节不变：改前（#380 分支 tip）同一批入参的请求哈希
# ---------------------------------------------------------------------------

# 2026-12-10 在 #380 分支 tip 上用同一批 fixture 算出的 sha256。**有意**改 writing
# 指令或任何默认块时更新这里（当成一次显式决定），否则本基线就是 #382 的回归证据：
# 新形参的默认值一旦被改成「有描述/有映射」，所有既有调用点都会静默多出一块或报错。
_PRE_CHANGE_SHA256 = {
    "t2v_continue": "b7a3e0e80580587d5e49e897cba2dff4836b3c31beb8fb08f619d71f72f1df38",
    "t2v_opening": "66fc7560e0bf0f3f2198157d52b921354ef8f9431befcbacbb3d400509eec409",
    "i2v_single_opening_with_still":
        "abf44d95e3594b4dd8a2f4ad3a09e9bb7d2603e29a0effaa84a298e85f95e8fc",
    "i2v_single_opening_default":
        "5fe03df121564990b69242ee325b9e29d6259bd19ba2acbdf8d0b9857516169c",
    "fl2v_opening_with_still":
        "f65dce2f5dc08669c76d42f3eec94d30d5a06383dd98fce7a2c9078186c2046c",
    "fl2v_camera_cut":
        "e82a2d7eafdee9df7fa11ad5222c988ed639cba1d2ec745e60e0186a7bfb46a2",
    # #448 有意改 r2v 写段指令：每段素材硬上限 9→4、推荐 2 张、人物 > 场景 > 道具
    # 与超限先舍道具的规则句（规划清单、写段预算块与静态 r2v 规则句同源）；其余六条
    # 默认请求逐字节不变（2026-12-18 因静态段规则句一并更新本值）。
    "r2v_continue":
        "477732c4e3a4f26d6cc5a89fe40e6a180599a0c9c09edcfbde653989987e8de3",
}


def _baseline_requests() -> dict[str, str]:
    """七份改前基线请求：覆盖四种模式、有无开场首帧图、切镜段与定义块。"""
    from minimax_h3_prompt.director.prompts import (
        build_segment_request,
        split_ref_sections,
    )

    cases: dict[str, str] = {}
    t2v = _plan("t2v", ("opening", "continue", "camera_cut", "ending"))
    cases["t2v_opening"] = build_segment_request(
        t2v, t2v.segments[0], shot_table=_SHOT_TABLE)
    cases["t2v_continue"] = build_segment_request(
        t2v, t2v.segments[1], shot_table=_SHOT_TABLE)
    i2v = _plan("i2v", ("opening",))
    cases["i2v_single_opening_default"] = build_segment_request(
        i2v, i2v.segments[0], shot_table=_SHOT_TABLE)
    cases["i2v_single_opening_with_still"] = build_segment_request(
        i2v, i2v.segments[0], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_BASELINE_STILL)
    fl2v = _plan("fl2v", ("opening", "continue", "camera_cut", "ending"))
    cases["fl2v_opening_with_still"] = build_segment_request(
        fl2v, fl2v.segments[0], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_BASELINE_STILL)
    cases["fl2v_camera_cut"] = build_segment_request(
        fl2v, fl2v.segments[2], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_BASELINE_STILL)
    r2v = _plan("r2v", ("opening", "continue", "ending"))
    cases["r2v_continue"] = build_segment_request(
        r2v, r2v.segments[1], shot_table=_SHOT_TABLE,
        sections=split_ref_sections(_SUBJECT_DEFS))
    return cases


def test_default_paths_are_byte_identical_to_the_pre_change_request():
    """#382 AC：N=1 与其它模式的默认参数请求与改前逐字节相同。"""
    for name, text in _baseline_requests().items():
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert digest == _PRE_CHANGE_SHA256[name], (
            f"{name} 的默认请求变了：新形参的默认值不许改变既有调用路径。"
            "若这是有意的写段指令改动，更新 _PRE_CHANGE_SHA256 并在提交信息里说明。")


def test_passing_an_empty_mapping_changes_nothing_outside_hard_cut():
    """空映射不是 hard_cut，既有模式传了也不许多块、不许改字节。"""
    from minimax_h3_prompt.director.prompts import build_segment_request
    from minimax_h3_prompt.director.prompts import split_ref_sections

    t2v = _plan("t2v", ("opening", "continue"))
    default = build_segment_request(t2v, t2v.segments[1], shot_table=_SHOT_TABLE)
    explicit = build_segment_request(
        t2v, t2v.segments[1], shot_table=_SHOT_TABLE,
        segment_start_descriptions={})
    assert explicit == default, "空映射给 t2v 改了请求字节"

    i2v = _plan("i2v", ("opening",))
    default = build_segment_request(i2v, i2v.segments[0], shot_table=_SHOT_TABLE,
                                    start_frame=True,
                                    start_frame_description=_OPENING)
    explicit = build_segment_request(
        i2v, i2v.segments[0], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_OPENING,
        segment_start_descriptions={})
    assert explicit == default, "空映射给 i2v N=1 改了请求字节"

    r2v = _plan("r2v", ("opening", "continue"))
    default = build_segment_request(
        r2v, r2v.segments[1], shot_table=_SHOT_TABLE,
        sections=split_ref_sections(_SUBJECT_DEFS))
    explicit = build_segment_request(
        r2v, r2v.segments[1], shot_table=_SHOT_TABLE,
        sections=split_ref_sections(_SUBJECT_DEFS),
        segment_start_descriptions={})
    assert explicit == default, "空映射给 r2v 改了请求字节"


# ---------------------------------------------------------------------------
# 2. hard_cut 用本段自己的描述；opening 仍用开场首帧描述
# ---------------------------------------------------------------------------

def test_hard_cut_uses_its_own_start_description():
    """第 2 段（hard_cut）拿到的必须是它自己那份，且只有这一份。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _i2v_multi()
    request = build_segment_request(
        plan, plan.segments[1], shot_table=_SHOT_TABLE,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})

    assert SEGMENT_STILL_BLOCK_HEAD in request, "hard_cut 请求没带本段起点画面块"
    assert _SEGMENT_2 in request, "本段的起点画面描述没进请求"
    assert _OPENING not in request, "hard_cut 请求混进了开场首帧描述"
    assert OPENING_STILL_BLOCK_HEAD not in request, \
        "hard_cut 请求不该出现「开场首帧图」的块标题"
    assert request.count(SEGMENT_STILL_BLOCK_HEAD) == 1, "起点画面块出现了不止一份"


def test_opening_keeps_the_opening_still_description():
    """opening 的来源是开场首帧描述（#322），不因多段映射改变口径。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _i2v_multi()
    request = build_segment_request(
        plan, plan.segments[0], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_OPENING,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})

    assert OPENING_STILL_BLOCK_HEAD in request, "开场段丢了起点画面块"
    assert _OPENING in request, "开场首帧描述没进请求"
    assert _SEGMENT_2 not in request, "开场段混进了第 2 段的起点描述"
    assert SEGMENT_STILL_BLOCK_HEAD not in request, "开场段用了硬切段的块标题"
    assert request.count(OPENING_STILL_BLOCK_HEAD) == 1, "起点画面块出现了不止一份"


def test_multi_segment_opening_does_not_claim_it_is_the_only_segment():
    """i2v 多段的段 1：「全片只有这一段」是 #380 前单段形态的旧话，多段下与表头冲突。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _i2v_multi()
    request = build_segment_request(
        plan, plan.segments[0], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_OPENING,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})
    start_line = next(line for line in request.splitlines()
                      if line.startswith("【本段起点】"))
    assert "用户提供的首帧图" in start_line, start_line
    assert "全片只有这一段" not in start_line, \
        f"两段 i2v 的段 1 仍自称全片唯一一段：{start_line}"
    assert "Segment 1/2" in request


@pytest.mark.parametrize("descriptions,label", [
    (None, "没有传映射"),
    ({1: _OPENING}, "映射缺本段这一项"),
    ({1: _OPENING, 2: "  \n\t "}, "本段描述是纯空白"),
])
def test_missing_hard_cut_description_names_the_segment(descriptions, label):
    """缺本段描述时不出块、不回退开场描述，也不抛错（#428 删缺描述抛错判据）。

    ``None`` 也算缺：hard_cut 只存在于 i2v 多段（#380），它的起点画面事实没有
    任何「全片级」兜底来源——缺项就老实不出块，不拿开场描述顶替。齐不齐由
    调用方的先图后词闸与帧词批准门判定（#428），组装口不再抛错替上游把关。
    """
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _i2v_multi()
    request = build_segment_request(
        plan, plan.segments[1], shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_OPENING,
        segment_start_descriptions=descriptions)
    assert SEGMENT_STILL_BLOCK_HEAD not in request,         f"{label} 缺本段描述却拼出了起点画面块"
    assert _OPENING not in request,         f"{label} 缺本段描述时回退用了开场描述"


def test_a_three_segment_plan_never_leaks_another_segments_description():
    """3 段：每份请求只出现本段那一份描述（起点画面块不串段）。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _plan("i2v", ("opening", "hard_cut", "hard_cut"))
    descriptions = {1: _OPENING, 2: _SEGMENT_2,
                    3: "第 3 段起点：天桥下车流成河，两人隔着站牌相望。"}
    for segment in plan.segments:
        request = build_segment_request(
            plan, segment, shot_table=_SHOT_TABLE,
            start_frame=True, start_frame_description=_OPENING,
            segment_start_descriptions=descriptions)
        own = descriptions[segment.index]
        assert own in request, f"第 {segment.index} 段没拿到自己的起点描述"
        for other_index, other in descriptions.items():
            if other_index == segment.index:
                continue
            assert other not in request, \
                f"第 {segment.index} 段的请求混进了第 {other_index} 段的起点描述"


# ---------------------------------------------------------------------------
# 3. 生产者的接线：组装会拼 ≠ 调用方传了（本仓被咬过六次的形态）
# ---------------------------------------------------------------------------

def test_write_director_segments_threads_the_mapping_to_every_request(tmp_path):
    """批量写段：第 1 段用开场描述、第 2 段用本段描述，两张请求各拿各的。"""
    from minimax_h3_prompt.director.prompts import write_director_segments
    from test_director_prompts import _DialectLLM, _single_reply

    plan = _i2v_multi()
    llm = _DialectLLM(lambda index: _single_reply(plan.segments[index - 1], plan))
    written = write_director_segments(
        plan, llm=llm, session_dir=tmp_path, shot_table=_SHOT_TABLE,
        start_frame=True, start_frame_description=_OPENING,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})

    assert len(written) == 2
    opening_request = next(r for r in llm.requests if "Segment 1/" in r)
    hard_cut_request = next(r for r in llm.requests if "Segment 2/" in r)
    assert OPENING_STILL_BLOCK_HEAD in opening_request and _OPENING in opening_request
    assert _SEGMENT_2 not in opening_request
    assert SEGMENT_STILL_BLOCK_HEAD in hard_cut_request and _SEGMENT_2 in hard_cut_request
    assert _OPENING not in hard_cut_request


def test_all_write_and_rewrite_entries_forward_the_mapping():
    """单段首写、改词组装、改词执行三个出口都接同一个映射（任一漏传都会报红）。"""
    from minimax_h3_prompt.director import prompts
    from test_director_prompts import _DialectLLM, _single_reply

    plan = _i2v_multi()
    segment = plan.segments[1]
    descriptions = {1: _OPENING, 2: _SEGMENT_2}

    # 出口 1：单段首写
    single = _DialectLLM(lambda index: _single_reply(segment, plan))
    assert prompts.write_director_segment(
        plan, segment, llm=single, shot_table=_SHOT_TABLE,
        segment_start_descriptions=descriptions) is not None
    assert _SEGMENT_2 in single.requests[0], "单段首写漏传本段起点描述"

    # 出口 2：改词请求的组装
    rewrite_request = prompts.build_rewrite_request(
        plan, segment, current_text="[Shot 1] old", shot_table=_SHOT_TABLE,
        segment_start_descriptions=descriptions)
    assert _SEGMENT_2 in rewrite_request, "改词请求漏传本段起点描述"

    # 出口 3：改词执行
    rewritten = _DialectLLM(lambda index: _single_reply(segment, plan))
    outcome = prompts.rewrite_director_segment(
        plan, segment, llm=rewritten, current_text="[Shot 1] old",
        shot_table=_SHOT_TABLE, segment_start_descriptions=descriptions)
    assert outcome.text is not None
    assert _SEGMENT_2 in rewritten.requests[0], "改词执行漏传本段起点描述"


# ---------------------------------------------------------------------------
# 4. 与块标题同源的硬切起点句：请求不许自相矛盾
# ---------------------------------------------------------------------------

def test_hard_cut_start_fact_says_hard_cut_not_continuation():
    """【本段起点】必须说「本段首帧图 / 硬切」，不能说「没有首帧图 / 上一段落定」。

    #382 给 hard_cut 注入了「本段起点画面」块；若起点句仍走引导段分支，同一份请求
    会同时说「本段没有首帧图」和「本段第一帧的唯一画面事实就是这张图」——模型只能
    二选一，两个说法必有一个把段词写歪。
    """
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan = _i2v_multi()
    request = build_segment_request(
        plan, plan.segments[1], shot_table=_SHOT_TABLE,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})
    start_line = next(line for line in request.splitlines()
                      if line.startswith("【本段起点】"))
    assert "硬切" in start_line, f"hard_cut 的起点句没写硬切：{start_line}"
    assert "本段首帧图" in start_line, f"hard_cut 的起点句没指向本段首帧图：{start_line}"
    assert "本段没有首帧图" not in start_line, \
        f"起点句与起点画面块互相打架：{start_line}"
    # 「上一段落定画面」可以作为只作剧情参考的括注出现；不许的是引导段的承接句。
    assert "本段第一拍从这里接着写" not in start_line, \
        f"hard_cut 不该按续接段承接上一段：{start_line}"
    assert "不承接" in start_line, f"hard_cut 的起点句没写不承接：{start_line}"


def test_hard_cut_description_never_appears_in_other_modes():
    """其它模式即使收到映射也不注入本段起点块（给图契约没有它们的份）。"""
    from minimax_h3_prompt.director.prompts import build_segment_request

    t2v = _plan("t2v", ("opening", "continue"))
    request = build_segment_request(
        t2v, t2v.segments[1], shot_table=_SHOT_TABLE,
        segment_start_descriptions={1: _OPENING, 2: _SEGMENT_2})
    assert SEGMENT_STILL_BLOCK_HEAD not in request
    assert _SEGMENT_2 not in request
