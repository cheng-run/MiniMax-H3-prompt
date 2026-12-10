"""段交图前的画幅核对（spec #379 US18）：CLI 与工作台共用同一份判据。

为什么单独成文件：`prepare_i2v_segment_stills` 整条流程要造 FFV1 视频、跑模型，
属 e2e；而「比例相符放行 / 超差拒绝 / 确认后放行」这三条是纯判定，进度快、定位准。
判据本体只住 `director.aspect_flow.segment_still_aspect_message`，CLI 的
`check_segment_still_aspect` 只负责把文案打给人再等一个显式回车。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.director.film_canvas import film_frame_canvases
from minimax_h3_prompt.image_config import load_frame_image_model


def _brief(film: tuple[int, int] = (64, 32)) -> Brief:
    """成片画幅 64×32 的 i2v 会话：画幅核对只读 ``canvases`` 家族那一格。"""
    return Brief(
        mode="director", variant="T2VA", director_mode="i2v",
        duration=12.0, plot="雨夜旧信", language="Chinese",
        canvases=film_frame_canvases(film, load_frame_image_model()),
        director_node_id="42", director_cache_name="",
        director_continuity_mode="guide")


def _png(path: Path, width: int, height: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (10, 20, 30)).save(path, format="PNG")
    return path


# ---------------------------------------------------------------------------
# 共享判据：segment_still_aspect_message（唯一一份，CLI 与工作台都调它）
# ---------------------------------------------------------------------------

def test_message_is_silent_when_aspect_matches():
    """比例相符：返回 None（不打印、不提问）。"""
    from minimax_h3_prompt.director.aspect_flow import segment_still_aspect_message

    assert segment_still_aspect_message(
        "i2v", actual_size=(64, 32), declared=(64, 32)) is None


def test_message_flags_a_mismatch_and_shows_both_sides():
    """比例超差：文案同时给两边数值，用户才知道该改哪一边。"""
    from minimax_h3_prompt.director.aspect_flow import segment_still_aspect_message

    message = segment_still_aspect_message(
        "i2v", actual_size=(32, 64), declared=(64, 32))

    assert message is not None
    assert "32×64" in message and "64×32" in message


@pytest.mark.parametrize(
    "actual,declared",
    [(None, (64, 32)), ((64, 32), None)],
)
def test_message_is_silent_when_it_cannot_judge(actual, declared):
    """读不出尺寸 / 旧会话没有画幅答案：放行（元信息缺失不制造假停）。"""
    from minimax_h3_prompt.director.aspect_flow import segment_still_aspect_message

    assert segment_still_aspect_message(
        "i2v", actual_size=actual, declared=declared) is None


# ---------------------------------------------------------------------------
# CLI：check_segment_still_aspect（相符通过 / 超差拒绝 / 确认后放行）
# ---------------------------------------------------------------------------

def test_cli_passes_a_matching_still_without_asking(tmp_path):
    from minimax_h3_prompt.ui.wizard_director import check_segment_still_aspect

    still = _png(tmp_path / "ok.png", 64, 32)
    asked: list[str] = []

    ok = check_segment_still_aspect(
        mode="i2v", source=still, brief=_brief(),
        segment_index=2, ask=lambda question: asked.append(question) or "")

    assert ok is True
    assert asked == [], "画幅相符时不该问用户"


def test_cli_refuses_a_mismatch_when_user_stops(tmp_path):
    from minimax_h3_prompt.ui.wizard_director import check_segment_still_aspect

    still = _png(tmp_path / "tall.png", 32, 64)

    ok = check_segment_still_aspect(
        mode="i2v", source=still, brief=_brief(),
        segment_index=2, ask=lambda question: "q")

    assert ok is False, "比例超差、用户 q＝停在复制与写段之前"


def test_cli_accepts_a_mismatch_after_an_explicit_enter(tmp_path):
    from minimax_h3_prompt.ui.wizard_director import check_segment_still_aspect

    still = _png(tmp_path / "tall.png", 32, 64)

    ok = check_segment_still_aspect(
        mode="i2v", source=still, brief=_brief(),
        segment_index=2, ask=lambda question: "")

    assert ok is True, "空回车＝我知悉锚点会被裁、仍要继续"
