"""#449 硬核 bug 回归：markdown 装饰节头下的锁定句注入、查面与重复句去重。

为什么单列一份：2026-12-17 真实 r2v 会话（`我住长江头…-a550f421/GEN001`）的
``qc_reports.post`` 对第 7、10 镜误报 ``identity_break``，而该会话正是两卡终审
卡住用户的主因。现场三条症状必须一条不落地钉住：

1. 第 7 镜节头写成 `` `integrated_multimodal_description:` ``、第 10 镜在节头前
   还有「以下为第 10 镜的全量描述提示词。」+ ``---``；``_find_sections`` 与
   ``_section_span`` 只认行首裸节头 → 查面空串（scope_len=0）、组装器注入落空；
2. 逐镜词里模型自己写过的锁定句与 ``apply_film_lock`` 注入的整句叠成两份
   （真实会话 clause 0 在 5 镜里各出现两次）——旧实现只做整句级幂等；
3. ``evaluate_post`` 仍必须逐镜逐字包含**全量**锁定句，不是相关性子集。

夹具是真实会话盘面（只读提取）的最小样本：17 条 ``film_lock.appearance`` 与 5 条
``defects`` 原样取自 ``session-state.json``，第 7/10 镜保留真实的装饰节头与模型
自写子集；测试自包含，不依赖主树 ``output/sessions/`` 在盘。
"""
from __future__ import annotations

import pytest

from minimax_h3_prompt import film_lock, qc_gates
from minimax_h3_prompt.film_lock import FilmLockCard, NO_MUSIC, apply_film_lock
from minimax_h3_prompt.tools.h3_validator import (
    BASE_SECTIONS,
    _find_sections,
)

# 真实会话 stage_state.film_lock.appearance（17 条，逐字）。
APPEARANCE = (
    "The ferryman is a thirty-year-old man with dark wheat skin, short stubble, "
    "black hair in a small back bun tied with a dark blue-gray cloth strip, and no crown.",
    "He wears a natural gray-brown coarse hemp cross-collar right-over-left short "
    "jacket with sleeves rolled below the elbow, a same-color old cloth belt, dark "
    "gray coarse trousers rolled to the calf, and old hemp or straw shoes.",
    "His hands stay thick with visible knuckles, yellow-gray old calluses, short "
    "nails, and a faint red rope mark at the side of the fingers.",
    "The weaver is a twenty-five-year-old woman with a narrow pale cool-toned oval "
    "face, thin flat brows, slender down-turned eyes, no makeup, and black soft hair "
    "in a low bun pinned with one old wooden hairpin and a plain blue-gray cloth band.",
    "She wears an old moon-white or lotus-gray coarse cloth cross-collar right-over-left "
    "short jacket with narrow sleeves rolled or bound at the wrist, a dark blue-gray "
    "hemp apron tied at the back with short tails, a gray-blue coarse skirt to the "
    "ankle, and old cloth shoes.",
    "Her fingers stay slender with thin calluses at the shuttle grip, and a very "
    "faint red fiber stain stays only at the tip or pad of her right fingers.",
    "The two leads never share a frame, and no letter or prop is ever passed between them.",
    "The faded dark brick-red rope stays tied to the short post on the port bow, "
    "never becomes bright red, and is never worn as clothing or an accessory; in "
    "the final morning scene it has one extra tight knot and a shorter tail.",
    "The red weft stays old madder red, only slightly warmer and fresher than the "
    "rope, and appears only on the shuttle or in the final woven cloth, never in "
    "hair or clothing.",
    "The two folded letters stay independent, made of the same old rice-yellow paper "
    "with deep creases; no readable text is visible on either letter.",
    "The upstream letter stays in the dark boat-board recess inside the canopy until "
    "it is tucked into the ferryman's inner garment in the final morning; the "
    "downstream letter stays in the weaver's hand or by the pillow until it is "
    "pressed under the pillow at the end.",
    "The coarse gray-brown ceramic bowl has one fixed small rim chip, no decoration "
    "or text, stays by the door except when used at the riverside steps, and is back "
    "by the door in later scenes.",
    "The cloth water pattern stays a fine low-contrast horizontal gray-blue weave "
    "with no printed pattern or lettering; dark red weft is added only in the final "
    "woven section.",
    "The coarse gray-brown oil lamp has one small spout and soot marks, stays on the "
    "small table by the loom, and is unlit except on the rainy night, when the flame "
    "is only bean-sized.",
    "No readable text appears anywhere in the film; the old ferry sign is weathered "
    "blank or illegible.",
    "The old wooden oar stays gray-brown with a chipped blade and a hemp-wrapped "
    "handle, and the thick gray-yellow-brown mooring rope is never red and never "
    "ties a letter.",
    "The upstream water is highest in the rain scene and recedes after rain; the "
    "downstream water reaches the step edge at the washed steps and recedes to "
    "expose them at the end.",
)
DEFECTS = (
    "handheld shake that never settles",
    "autofocus hunting",
    "exposure drift",
    "accidental zoom",
    "excessive digital noise",
)

CARD = FilmLockCard(appearance=APPEARANCE, defects=DEFECTS)

# 真实第 7 镜形态：节头整体被反引号包住，模型只自写了渡工侧 5 条（0/1/2/6/7）。
SHOT7_RAW = (
    "`integrated_multimodal_description:`\n\n"
    "[Shot 7] At 00:00.000, a medium shot at eye level on the upstream bow of a "
    "wooden ferry boat in thin day fog. The camera holds a static shot as the "
    "ferryman lowers himself to the wet bow, cups river water in both hands, and "
    "drinks while the ripples spread below him.\n\n"
    f"{APPEARANCE[0]} {APPEARANCE[1]} {APPEARANCE[7]} {APPEARANCE[2]} {APPEARANCE[6]}\n\n"
    "`overall_soundscape:`\n\n"
    "Close, fog-muffled sound on the upstream bow: river water lapping softly "
    "against the wooden hull.\n\n"
    "`non_diegetic_music:`\n\nN/A\n"
)

# 真实第 10 镜形态：前置说明句 + 分隔线 + 反引号节头，模型只自写了织女侧 6 条
# （3/4/5/6/12/13）。
SHOT10_RAW = (
    "以下为第 10 镜的全量描述提示词。\n\n---\n\n"
    "`integrated_multimodal_description:`\n\n"
    "[Shot 10]\nAt 00:00.000, a close-up at eye level with shallow focus. The "
    "weaver sits before the still loom while her fingertips trace the "
    "low-contrast water pattern on the cloth.\n\n"
    f"{APPEARANCE[12]} {APPEARANCE[5]} {APPEARANCE[3]} {APPEARANCE[4]} "
    f"{APPEARANCE[13]} {APPEARANCE[6]}\n\n"
    "`overall_soundscape:`\n\n"
    "No spoken dialogue in this shot. Steady night rain patters on the river "
    "surface.\n\n"
    "`non_diegetic_music:`\n\nN/A\n"
)

# 对照镜：裸节头、模型自写了全量 17 条（真实会话里裸节头镜都能过查面）。
SHOT1_RAW = (
    "integrated_multimodal_description:\n"
    "[Shot 1] At 00:00.000, a wide shot over the misted river as the ferryman "
    "crouches at the mooring post and walks to the bow. "
    + " ".join(APPEARANCE)
    + "\n\noverall_soundscape: Water laps softly against the wooden hull.\n\n"
    "non_diegetic_music: N/A\n"
)

TABLE = (
    "[Shot 1] At 00:00.000, a wide shot over the misted river as the ferryman "
    "crouches at the mooring post.\n"
    "[Shot 7] At 00:12.000, a medium shot on the bow as the ferryman lowers "
    "himself to drink.\n"
    "[Shot 10] At 00:24.000, a close-up as the weaver sits at the loom and "
    "traces the cloth.\n"
)


def _per_shot_node_outputs() -> list[dict]:
    """复刻 ``_make_per_shot_prompts_node`` 的产出后注入：逐镜 ``apply_film_lock``。"""
    raw_by_number = {1: SHOT1_RAW, 7: SHOT7_RAW, 10: SHOT10_RAW}
    return [
        {"number": number,
         "prompt": apply_film_lock(raw, CARD, route="base",
                                   segment_index=number - 1)}
        for number, raw in sorted(raw_by_number.items())
    ]


# ---------------------------------------------------------------------------
# 症状一：装饰节头让 _find_sections / _section_span 定位失败（scope_len=0）
# ---------------------------------------------------------------------------

def test_find_sections_and_section_span_locate_markdown_decorated_headers():
    for label, raw in (("shot7 backtick header", SHOT7_RAW),
                       ("shot10 preamble+backtick header", SHOT10_RAW)):
        sections = _find_sections(raw, list(BASE_SECTIONS))
        assert set(sections) == set(BASE_SECTIONS), (
            f"{label}：装饰节头没被 _find_sections 认出，切节结果={sorted(sections)}")
        visual, _line = sections["integrated_multimodal_description"]
        assert "ferryman" in visual.lower() or "weaver" in visual.lower(), label
        assert "**" not in visual and "`" not in visual, (
            f"{label}：节头装饰字符漏进正文={visual[:20]!r}")

        span = film_lock._section_span(raw, "integrated_multimodal_description")
        assert span is not None, f"{label}：_section_span 定位失败"
        section = raw[span[0]:span[1]]
        assert "ferryman" in section.lower() or "weaver" in section.lower(), label
        # 装饰过的下一节头也要能截断本段，否则注入会把声音节整段吞进去。
        assert "overall_soundscape" not in section, label


def test_decorated_header_scope_is_non_empty_for_qc_post():
    """真实 r2v 会话复算里 shot 7/10 的 scope_len 是 0——这里钉它不再为空。"""
    for label, raw in (("shot7", SHOT7_RAW), ("shot10", SHOT10_RAW)):
        scope = qc_gates._base_segment_lock_scope(raw)
        assert scope.strip(), f"{label}：base_segment 查面仍为空串"
        assert APPEARANCE[0] in scope or APPEARANCE[3] in scope, label


# ---------------------------------------------------------------------------
# 症状二：锁定句确定性注入失效 + identity_break 误报（真实 r2v 场景端到端）
# ---------------------------------------------------------------------------

def test_real_r2v_decorated_shots_get_lock_injected_and_pass_post():
    """真实 r2v 失败场景：注入生效、每镜全量锁定句逐字在场、POST 不再误报。"""
    prompts = _per_shot_node_outputs()
    processed = {row["number"]: row["prompt"] for row in prompts}

    for number in (1, 7, 10):
        text = processed[number]
        for clause in APPEARANCE:
            assert clause in text, f"第 {number} 镜缺锁定句：{clause}"
        assert "[Shot 7]" in processed[7] and "[Shot 10]" in processed[10]
        # 注入后的锁句在画面描述节内（身份查面只查这一节）。
        scope = qc_gates._base_segment_lock_scope(text)
        for clause in APPEARANCE:
            assert clause in scope, f"第 {number} 镜锁定句不在查面节内：{clause}"

    shape, duration_s = qc_gates.entry_shape_inputs(
        prompts, TABLE, total_duration_s=60.0)
    assert shape == "base_segment"  # 与真实会话复算的形状一致
    report = qc_gates.evaluate_post(
        TABLE, prompts,
        lock_clauses=APPEARANCE,
        entry_shape=shape,
        segment_duration_s=duration_s)
    identity = [(i.shot, i.code) for i in report.issues if i.code == "identity_break"]
    assert identity == [], f"装饰节头误报 identity_break：{identity}"
    assert report.blocked is False


def test_film_lock_does_not_stack_clauses_the_model_already_wrote():
    """重复锁定句逐条去重：模型自写的条目不再被注入叠第二份（#449 AC3）。

    真实会话里 clause 0 在 5 镜里出现 2 次——一次是模型正文自己写的，一次是
    ``_insert_into_section`` 整句注入补回来的。修复后每个条目恰好一份，且
    再跑一次注入仍幂等。
    """
    for label, raw in (("shot1 bare", SHOT1_RAW),
                       ("shot7 backtick", SHOT7_RAW),
                       ("shot10 preamble", SHOT10_RAW)):
        out = apply_film_lock(raw, CARD, route="base",
                              segment_index={"shot1 bare": 0, "shot7 backtick": 6,
                                             "shot10 preamble": 9}[label])
        for clause in APPEARANCE:
            assert out.count(clause) == 1, (
                f"{label}：锁定句出现 {out.count(clause)} 次（应恰好 1 次）：{clause}")
        assert apply_film_lock(out, CARD, route="base",
                               segment_index={"shot1 bare": 0, "shot7 backtick": 6,
                                              "shot10 preamble": 9}[label]) == out


def test_decorated_sound_and_music_headers_deduped_and_music_forced_na():
    """装饰过的声音节头/配乐节头同样可被组装器定位（#449 同一份识别口径）。

    真实失败会话里 ``overall_soundscape`` 与 ``non_diegetic_music`` 也带反引号；
    若只有画面节头放宽，无配乐锁会静默不生效、音频排除句也追加不进去。
    """
    card = FilmLockCard(
        appearance=APPEARANCE, music_intent=NO_MUSIC,
        exclusions=("No narration", "No subtitles"), defects=DEFECTS)
    raw = SHOT7_RAW.replace(
        "`overall_soundscape:`\n\n",
        "`overall_soundscape:`\n\nNo narration. ",
    ).replace(
        "`non_diegetic_music:`\n\nN/A\n",
        "`non_diegetic_music:`\n\nSoft flute and low strings.\n",
    )
    out = apply_film_lock(raw, card, route="base", segment_index=6)
    assert "Soft flute and low strings." not in out, "装饰节头下配乐未被强制置 N/A"
    assert "N/A" in out
    for clause in APPEARANCE:
        assert out.count(clause) == 1, clause
    # 模型自写的音频排除句不叠第二份；视觉排除句照常落进画面描述节。
    assert out.count("No narration") == 1
    assert out.count("No subtitles") == 1
    assert "No subtitles" in qc_gates._base_segment_lock_scope(out)


# ---------------------------------------------------------------------------
# 症状三：硬要求不降级——缺任意一条全量锁定句仍报 identity_break
# ---------------------------------------------------------------------------

def test_post_still_requires_every_clause_under_decorated_header():
    """装饰节头下仍逐条查全量锁定句：少最后一条也必须报它、不是放行。"""
    missing_clause = APPEARANCE[-1]
    body = (
        "`integrated_multimodal_description:`\n"
        "[Shot 1] At 00:00.000, a wide shot as the ferryman walks to the bow. "
        + " ".join(APPEARANCE[:-1])
        + "\n\n`overall_soundscape:` Rain on the river.\n\n"
        "`non_diegetic_music:` N/A\n"
    )
    assert missing_clause not in body
    report = qc_gates.evaluate_post(
        "[Shot 1] At 00:00.000, a wide shot as the ferryman walks to the bow.\n",
        [{"number": 1, "prompt": body}],
        lock_clauses=APPEARANCE,
        entry_shape="base_segment",
        segment_duration_s=12.0)
    breaks = [issue for issue in report.issues if issue.code == "identity_break"]
    assert len(breaks) == 1, f"少一条锁定句应报且仅报一条身份破裂：{breaks}"
    assert missing_clause in breaks[0].message, (
        "报出的缺失句不是被删掉的那一条——说明查面没切到装饰节头或判据被放宽："
        f"{breaks[0].message}")


@pytest.mark.parametrize("decorated_line", [
    "`integrated_multimodal_description: overview`",
    "`integrated_multimodal_description`: overview",
    "**integrated_multimodal_description:** overview",
    "**integrated_multimodal_description**: overview",
    "### integrated_multimodal_description: overview",
])
def test_section_header_variants_are_recognized(decorated_line):
    """markdown 装饰节头的常见变体走同一份识别口径（反引号/粗体/标题）。"""
    text = (decorated_line + "\n\n"
            "overall_soundscape: rain\n\nnon_diegetic_music: N/A\n")
    sections = _find_sections(text, list(BASE_SECTIONS))
    assert set(sections) == set(BASE_SECTIONS)
    assert sections["integrated_multimodal_description"][0].startswith("overview")
