"""全片锁定卡透传通道的守卫（#404，父 spec #400）。

缝只取票面点名的两处外部行为：**最终提示词文本**（组装后段词里锁句逐字节在场、
无配乐字段为 ``N/A``、排除项落官方字段内部、缺陷按段轮转）与**写段请求**（只读卡
在场、写段器被明确要求不要重写）。本票只证明透传通道通，**不**宣称成片差距缩小
（Q6 两栏记账：守卫绿 ≠ 效果达标）。

每条断言都必须能红：变异登记在 ``scripts/mutation_check.py``，改常量/删一句即失败。
"""
from __future__ import annotations

from dataclasses import dataclass

from minimax_h3_prompt.film_lock import (
    N_A,
    NO_MUSIC,
    FilmLockCard,
    apply_film_lock,
    build_film_lock_card,
    register_exclusions,
    register_music_intent,
    render_readonly_block,
    split_lock_block,
)

# 一条最简 base 三段式段词（直接从官方回复裁出来，不依赖模板内部结构）。
BASE_SEGMENT = (
    "For the target video, at 0.00 seconds into the target video, "
    "<Picture 1> (from [Shot 1]) is fully referenced.\n\n"
    "integrated_multimodal_description: [Shot 1] Live-action, cinematic, a wide "
    "shot frames a girl walking toward a flower stall. At 00:01.000, she tucks a "
    "small flower into her bag. She turns and looks back at the camera.\n\n"
    "overall_soundscape: Street ambience and footsteps.\n\n"
    "non_diegetic_music: Gentle piano underscores the scene."
)

REF_SEGMENT = (
    "subject_definitions:\n<Subject 1> a girl in a blue dress.\n\n"
    "summary:\n[reference generation] A girl buys a flower.\n\n"
    "retention_analysis:\n<Subject 1> is fully_preserved.\n\n"
    "detailed_description:\nSegment 1 of 6, covering 0s-5s of the full 30s video. "
    "This segment begins with the girl at the stall. This segment ends with her "
    "holding a flower.\nThe girl walks to the stall at 00:01.000 and takes a flower.\n\n"
    "overall_soundscape:\nStreet ambience and footsteps.\n\n"
    "non_diegetic_music:\nGentle piano."
)

APPEARANCE = (
    "The skirt stays knee-length throughout the film.",
    "The small yellow flower stays tucked into the bag mouth.",
    "At the end she neither looks back nor shows her face.",
)
DEFECTS = ("handheld shake that never settles", "autofocus hunting",
           "exposure drift", "accidental zoom")


@dataclass
class _Issue:
    severity: str


def _music_field(text: str) -> str:
    import re

    match = re.search(r"^non_diegetic_music\s*:\s*(.*)$", text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _visual_field(text: str) -> str:
    import re

    match = re.search(
        r"^integrated_multimodal_description\s*:\s*(.*)$", text, re.MULTILINE)
    if match:
        return text[match.start():].split("overall_soundscape:")[0]
    return text


def _ref_detailed(text: str) -> str:
    start = text.index("detailed_description:")
    end = text.index("overall_soundscape:")
    return text[start:end]


# ---------------------------------------------------------------------------
# 登记：无配乐只认显式（Q4），推断不生效
# ---------------------------------------------------------------------------

def test_music_intent_registers_only_an_explicit_request():
    assert register_music_intent("不要配乐，只要现场声") == NO_MUSIC
    assert register_music_intent("no music, only diegetic sound") == NO_MUSIC
    # 风格信号只提示不生效：不登记就绝不能锁死整片
    assert register_music_intent("DV 现场实录感，手持随拍") == ""
    assert register_music_intent("想要温暖的钢琴配乐") == ""


def test_build_card_reads_user_exclusions_and_art_director_block():
    class Brief:
        plot = "千禧年 DV 随拍，不要配乐，禁字幕、禁水印、不要旁白"
        clarifications = "绝不拍成广告感"

    art = (
        "## 人物视觉约束\n服装见上。\n\n"
        "```film-lock\n"
        '{"appearance": ["The skirt stays knee-length.", '
        '"The flower stays in the bag mouth."], '
        '"defects": ["handheld shake", "autofocus hunting"]}\n'
        "```\n"
    )
    card = build_film_lock_card(Brief(), art)
    assert card.music_intent == NO_MUSIC
    assert "No subtitles" in card.exclusions
    assert "No watermark" in card.exclusions
    assert "No narration" in card.exclusions
    assert "Not a glossy advertisement" in card.exclusions
    assert card.appearance == ("The skirt stays knee-length.",
                               "The flower stays in the bag mouth.")
    assert card.defects == ("handheld shake", "autofocus hunting")


def test_exclusion_wordlist_covers_common_chinese_negations():
    """排除词表覆盖最常见中文否定形态（2026-12-12 验收探针抓出的漏登记）。

    「绝非广告感」（词表里只有「绝不是」）、「不要有字幕」「画面里不要出现字幕」
    （否定词与对象之间隔量词）是用户最自然的说法——登记漏掉等于排除项根本没上卡。
    反向仍要守：正面「要有广告感」不得误登记成排除项（Q4「只认显式」同精神）。
    """
    assert "Not a glossy advertisement" in register_exclusions("绝非广告感")
    assert "No subtitles" in register_exclusions("画面里不要出现字幕")
    assert "No watermark" in register_exclusions("不要有水印")
    assert "No on-screen text" in register_exclusions("不要出现画面文字")
    assert register_exclusions("要有广告感的质感") == ()


def test_lock_block_is_stripped_from_the_design_body():
    raw = "## 美术\n正文\n```film-lock\n{\"appearance\": [\"a\"]}\n```\n"
    body, payload = split_lock_block(raw)
    assert "```" not in body and "film-lock" not in body
    assert payload["appearance"] == ["a"]
    # 坏块不报错、也不漏进正文
    cleaned, payload = split_lock_block("正文\n```film-lock\n{坏JSON\n```\n")
    assert cleaned == "正文" and payload == {}


# ---------------------------------------------------------------------------
# 无配乐：登记了六段全 N/A；没登记不被误写 N/A
# ---------------------------------------------------------------------------

def test_registered_no_music_rewrites_the_field_and_leaves_the_rest():
    card = FilmLockCard(music_intent=NO_MUSIC)
    out = apply_film_lock(BASE_SEGMENT, card, route="base")
    assert _music_field(out) == N_A
    assert "[Shot 1] Live-action" in out  # 正文没被动


def test_unregistered_music_is_never_forced_to_na():
    # 空卡：逐字节不变，写段器写的配乐保留
    assert apply_film_lock(BASE_SEGMENT, FilmLockCard(), route="base") == BASE_SEGMENT
    assert _music_field(BASE_SEGMENT) == "Gentle piano underscores the scene."


def test_music_na_keeps_fields_after_a_non_last_music_field():
    """``non_diegetic_music`` 非末位时只换本字段值，后文逐字保留（#400 复审）。

    复审实测原形：音乐字段后面跟 ``continuity_and_negative:`` 时，旧实现按
    「到下一个官方字段头」的整段替换把它整段吞掉。守的正是这条：只替换本字段，
    尾字段与其正文一个字都不许丢。已是 ``N/A`` 时再跑一遍必须幂等。
    """
    card = FilmLockCard(music_intent=NO_MUSIC)
    text = ("overall_soundscape: rain on tin roof.\n"
            "non_diegetic_music: a soft piano tune.\n"
            "continuity_and_negative: no subtitles.\n")
    out = apply_film_lock(text, card, route="base")
    assert _music_field(out) == N_A
    assert "continuity_and_negative: no subtitles." in out
    already = apply_film_lock(out, card, route="base")
    assert _music_field(already) == N_A
    assert "continuity_and_negative: no subtitles." in already


def test_music_na_replaces_only_the_multiline_value_of_its_own_field():
    """跨行值只替换本字段：值跨两行、后接官方字段时，后字段逐字保留（#400 复审）。

    官方 ``non_diegetic_music`` 可写成字段名下一行起笔的多行值。只替换首行会
    留下残值行混进配乐字段；按整段替换又会吞掉后面的官方字段——两头都要钉住。
    """
    card = FilmLockCard(music_intent=NO_MUSIC)
    text = ("non_diegetic_music:\nGentle piano line one\n"
            "and a soft second line.\n\n"
            "overall_soundscape: rain on tin roof.\n")
    out = apply_film_lock(text, card, route="base")
    assert _music_field(out) == N_A
    assert "Gentle piano line one" not in out
    assert "soft second line" not in out
    assert "overall_soundscape: rain on tin roof." in out


# ---------------------------------------------------------------------------
# 造型锁定：逐字节出现在官方字段；写段器改写不生效
# ---------------------------------------------------------------------------

def test_appearance_lock_is_byte_present_and_precedes_writer_drift():
    card = FilmLockCard(appearance=APPEARANCE)
    out = apply_film_lock(BASE_SEGMENT, card, route="base")
    visual = _visual_field(out)
    for sentence in APPEARANCE:
        assert visual.count(sentence) == 1, f"锁定句不在官方字段内：{sentence}"
    # 写段器若改写成「短裙/包带/回头」，锁句仍必须出现在这些漂移措辞之前——
    # 权威声明在前，漂移不会盖过它（Q20「逐字复读」）。
    assert visual.index(APPEARANCE[0]) < visual.index("turns and looks back")


def test_appearance_lock_lands_inside_the_ref_detailed_field():
    card = FilmLockCard(appearance=APPEARANCE)
    out = apply_film_lock(REF_SEGMENT, card, route="ref")
    detailed = _ref_detailed(out)
    for sentence in APPEARANCE:
        assert sentence in detailed
    # 时间轴注记仍在该字段首行（切点没被挪走）
    assert detailed.splitlines()[1].startswith("Segment 1 of 6")


# ---------------------------------------------------------------------------
# 排除清单：每条路线的官方字段合法落位；自创尾段逐路线经校验器放行
# ---------------------------------------------------------------------------

def test_exclusions_land_in_official_fields_for_every_route():
    card = FilmLockCard(exclusions=("No subtitles", "No watermark", "No narration"))
    for route, text in (("base", BASE_SEGMENT), ("director", BASE_SEGMENT),
                        ("ref", REF_SEGMENT)):
        out = apply_film_lock(text, card, route=route)
        assert "No subtitles" in out and "No watermark" in out, route
        assert "No narration" in out, route
        assert "GLOBAL_LOCK:" not in out, "官方明令禁止的集中结构不许出现"
        # 音频否定句落 overall_soundscape，而不是散在任意字段
        audio = out.split("overall_soundscape:")[1]
        assert "No narration" in audio.split("non_diegetic_music:")[0]


def test_selfmade_tail_is_injected_only_when_the_validator_approves():
    card = FilmLockCard(exclusions=("No subtitles",))

    def approve(candidate):
        return []

    def reject(candidate):
        return [_Issue("error")]

    approved = apply_film_lock(BASE_SEGMENT, card, route="base", tail_validator=approve)
    rejected = apply_film_lock(BASE_SEGMENT, card, route="base", tail_validator=reject)
    assert "NEGATIVE: No subtitles." in approved
    assert "NEGATIVE:" not in rejected
    # 未放行的路线仍保留官方字段内的主落位（不会因此丢掉排除项）
    assert "No subtitles" in rejected


# ---------------------------------------------------------------------------
# 缺陷分配：逐段可见、连续段不叠加、不全量重复
# ---------------------------------------------------------------------------

def test_defects_rotate_per_segment_and_never_stack_all():
    card = FilmLockCard(defects=DEFECTS)
    seen = []
    for index in range(6):
        out = apply_film_lock(BASE_SEGMENT, card, route="base", segment_index=index)
        present = [defect for defect in DEFECTS if defect in out]
        assert len(present) == 1, f"第 {index} 段应只带一个缺陷，实际 {present}"
        seen.append(present[0])
    # 连续段不叠加同一缺陷
    for left, right in zip(seen, seen[1:]):
        assert left != right


# ---------------------------------------------------------------------------
# 写段器只读：请求里带只读卡；空卡时请求不多一个字
# ---------------------------------------------------------------------------

def test_readonly_block_carries_the_locks_and_the_segment_defect():
    card = FilmLockCard(music_intent=NO_MUSIC, appearance=APPEARANCE,
                        exclusions=("No subtitles",), defects=DEFECTS)
    block = render_readonly_block(card, segment_index=1)
    assert "只读" in block
    for sentence in APPEARANCE:
        assert sentence in block
    assert DEFECTS[1] in block  # 第 1 段（0-based）轮到第二个缺陷
    assert render_readonly_block(FilmLockCard()) == ""


# ---------------------------------------------------------------------------
# 真实写段路径：会漂移的写段器 + 组装器盖卡（AC1/AC2/AC5 的「谁走得到它」）
#
# 上面的用例直接调 ``apply_film_lock``（组装器本体）。这一组从**每条路线的写段
# 入口**进去，证明接线真的走到注入点——「规则在、接线不在」是本仓反复咬过的坑。
# ---------------------------------------------------------------------------

def _six_plans():
    from minimax_h3_prompt.segment_planner import SegmentPlan

    return [
        SegmentPlan(index=index, start_s=index * 4, end_s=(index + 1) * 4,
                    shots_in_segment=(index + 1,), summary=f"段 {index}",
                    end_hook=f"段 {index} 落定")
        for index in range(6)
    ]


def _base_drift_reply() -> str:
    """写段器把造型写成「回头/短裙」的漂移回复；配乐字段写了具体配乐。"""
    from minimax_h3_prompt.segment_prompts import I2VA_ANCHOR_LINE

    return (
        f"{I2VA_ANCHOR_LINE}\n\n"
        "integrated_multimodal_description: [Shot 1] Live-action, cinematic, a wide "
        "shot frames a girl walking toward a flower stall. At 00:02.000, she tucks a "
        "small flower into her bag strap and wears a short skirt. "
        "She turns and looks back at the camera.\n\n"
        "overall_soundscape: Street ambience and footsteps.\n\n"
        "non_diegetic_music: Gentle piano underscores the scene."
    )


class _StubLLM:
    def __init__(self, reply: str):
        self.reply = reply
        self.requests: list[str] = []

    def invoke(self, request, config=None):
        self.requests.append(request)
        return self.reply


def test_base_write_six_segments_force_na_and_inject_lock(tmp_path):
    """base 真实写段入口：六段成稿配乐逐段 N/A，锁句压在漂移措辞之前（AC1/AC2）。"""
    from minimax_h3_prompt.segment_prompts import write_segment_v2

    plans = _six_plans()
    card = FilmLockCard(music_intent=NO_MUSIC, appearance=APPEARANCE, defects=DEFECTS)
    state = {"shot_table": "x", "film_lock": card.to_dict()}
    texts = [write_segment_v2(plan, plans, state, _StubLLM(_base_drift_reply()))
             for plan in plans]
    seen_defects: list[str] = []
    for index, text in enumerate(texts):
        assert _music_field(text) == N_A, f"第 {index} 段配乐未置 N/A"
        visual = _visual_field(text)
        for sentence in APPEARANCE:
            assert visual.count(sentence) == 1, f"第 {index} 段锁句不在官方字段内"
        # 锁句在写段器的漂移措辞之前（权威声明在前，漂移盖不过它）
        assert visual.index(APPEARANCE[0]) < visual.index("turns and looks back")
        present = [defect for defect in DEFECTS if defect in text]
        assert len(present) == 1, f"第 {index} 段缺陷应恰好一个，实际 {present}"
        seen_defects.append(present[0])
    for left, right in zip(seen_defects, seen_defects[1:]):
        assert left != right, "连续段不得叠加同一缺陷（AC5）"


def test_base_request_carries_readonly_block_only_when_a_card_exists():
    """写段请求：有卡带只读块（写段器被告知不要重写），空卡逐字节不变。"""
    from minimax_h3_prompt.segment_prompts import build_segment_v2_request

    plans = _six_plans()
    card = FilmLockCard(appearance=APPEARANCE, defects=DEFECTS)
    with_card = build_segment_v2_request(
        plans[0], plans, {"shot_table": "x", "film_lock": card.to_dict()})
    without = build_segment_v2_request(plans[0], plans, {"shot_table": "x"})
    assert "只读" in with_card
    assert APPEARANCE[0] in with_card and DEFECTS[0] in with_card
    assert "只读" not in without


def _director_segment(index: int = 1):
    from minimax_h3_prompt.director.frames import DirectorSegment

    return DirectorSegment(
        index=index, type="opening", guided=False,
        start_frame=0, end_frame=107, declared_frames=107, export_frames=107,
        summary=f"段 {index} 剧情", end_hook=f"段 {index} 落定画面", give_images=())


_DIRECTOR_BODY = (
    "integrated_multimodal_description:\n"
    "[Shot 1] A wide shot frames a girl walking toward a flower stall. "
    "At 00:02.000, she wears a short skirt and turns and looks back at the camera.\n\n"
    "overall_soundscape:\nStreet ambience and footsteps.\n\n"
    "non_diegetic_music:\nGentle piano underscores the scene."
)


def test_director_write_path_injects_lock_and_forces_na(tmp_path):
    """导演台 t2v 真实写段：请求带只读卡，成稿配乐 N/A、锁句进三字段正文（AC2）。"""
    from minimax_h3_prompt.director.frames import DirectorPlan
    from minimax_h3_prompt.director.prompts import write_director_segments

    plan = DirectorPlan(mode="t2v", total_frames=107, segments=[_director_segment()])
    card = FilmLockCard(music_intent=NO_MUSIC, appearance=APPEARANCE, defects=DEFECTS)
    llm = _StubLLM(_DIRECTOR_BODY)
    written = write_director_segments(
        plan, llm=llm, session_dir=tmp_path, film_lock=card)
    text = written[0].text
    assert _music_field(text) == N_A
    visual = _visual_field(text)
    for sentence in APPEARANCE:
        assert sentence in visual
    assert DEFECTS[0] in text
    assert llm.requests, "写段请求没打到模型"
    assert "只读" in llm.requests[0]
    assert APPEARANCE[0] in llm.requests[0]


def test_director_r2v_lock_lands_in_detailed_field():
    """导演台 r2v 复用 ref 六节：锁句必须进 ``detailed_description``（官方字段）。"""
    from minimax_h3_prompt.director.frames import DirectorPlan
    from minimax_h3_prompt.director.prompts import normalize_segment_output
    from minimax_h3_prompt.tools.h3_validator import split_ref_sections

    plan = DirectorPlan(mode="r2v", total_frames=107, segments=[_director_segment()])
    card = FilmLockCard(appearance=APPEARANCE)
    out = normalize_segment_output(
        REF_SEGMENT, plan=plan, segment=_director_segment(),
        sections=split_ref_sections(REF_SEGMENT), film_lock=card)
    detailed = _ref_detailed(out)
    for sentence in APPEARANCE:
        assert sentence in detailed


def test_ref_write_path_injects_lock_into_detailed_field(tmp_path):
    """多参写段真实入口：组装器把锁句盖进 detailed_description、配乐 N/A。"""
    from minimax_h3_prompt.ref_segments import RefSegmentJob
    from minimax_h3_prompt.tools.h3_validator import split_ref_sections

    plan = _six_plans()[0]
    card = FilmLockCard(music_intent=NO_MUSIC, appearance=APPEARANCE, defects=DEFECTS)
    # 真实准备口（``prepare_ref_segmentation``）会建 segments/；这里直接构造作业，
    # 手动补上落盘目录，避免把「目录建没建」混进本用例的判据。
    (tmp_path / "segments").mkdir(parents=True, exist_ok=True)
    job = RefSegmentJob(
        plans=[plan],
        sections=split_ref_sections(REF_SEGMENT),
        blocks=[(1, 0.0, "[Shot 1] A medium shot frames the girl at the stall.")],
        whole_prompt=REF_SEGMENT, total_s=6, task_type="reference generation",
        out_dir=tmp_path, llm=_StubLLM(REF_SEGMENT), used_fallback=False,
        film_lock=card.to_dict())
    text, _issues = job.write_segment(1)
    assert _music_field(text) == N_A
    detailed = _ref_detailed(text)
    for sentence in APPEARANCE:
        assert sentence in detailed
    assert DEFECTS[0] in text


# ---------------------------------------------------------------------------
# 常识质检的上游合法来源：锁定卡也在这里登记（否则混音/缺陷补全被判无中生有）
# ---------------------------------------------------------------------------

def test_qa_upstream_sources_expose_the_lock_card():
    from minimax_h3_prompt.graph.pipeline import _qa_upstream_sources

    card = FilmLockCard(appearance=("The skirt stays knee-length.",))
    sources = _qa_upstream_sources({"film_lock": card.to_dict()})
    assert "全片锁定卡" in sources
    assert "The skirt stays knee-length." in sources["全片锁定卡"]
    # 空卡渲染成空串，交给 ``_upstream_line`` 跳过——请求不多一个字
    assert _qa_upstream_sources({})["全片锁定卡"] == ""


def test_frame_sanity_rules_mention_the_lock_card():
    from minimax_h3_prompt.tools import frame_sanity

    assert any("全片锁定卡" in rule for rule in frame_sanity._SANITY_RULES)

