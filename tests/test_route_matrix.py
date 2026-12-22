"""路线能力矩阵（体检 §5 盲区 2 / P4；#456 扩到九条路线）。

体检结论：base / ref / director 三条路线各写各的测试，没有「同一功能三路线都覆盖」
的矩阵——这正是 #141、#142、#139 都「全量绿着漏过去」的原因之一。

#456 把路由事实收进 ``route_capabilities`` 深模块，这张表随之从四条扩到九条：
八条现行路线（base T2VA/I2VA/FL2VA、ref、导演台 t2v/i2v/fl2v/r2v）加一行旧兼容
base L2VA。对**同一组共同行为**逐条断言：

1. 路线判定与能力判据（``validate_route_mode`` / ``route_emits_asset_prompts``）；
2. 会话往返与路线过滤（资产三键：多参/导演台 r2v 保留，其余路线丢掉）；
3. 整片校验器入口（每条路线都有明确入口，叙事路线不炸、导演台给 warning）。

外加 #456 的表驱动等价守卫：九行逐字段期望值（独立字面量，从规格而来）、
旧能力函数委托前后同值、未知/非法组合的保守默认值。

加路线或改判据时，这张表必须一起动；只动一处就是「另一条路线没人管」。
"""
from __future__ import annotations

from dataclasses import FrozenInstanceError, fields

import pytest

from minimax_h3_prompt import brief_parser, route_capabilities as rc
from minimax_h3_prompt.brief_parser import (
    Brief,
    route_emits_asset_prompts,
    validate_route_mode,
)
from minimax_h3_prompt.kinds import ASSET_PROMPT_KEYS
from minimax_h3_prompt.route_capabilities import RouteCapability
from minimax_h3_prompt.session_store import load_session, save_session
from minimax_h3_prompt.tools.h3_validator import validate_prompt

PLOT = "红裙女孩走进秋日庭院，把青铜钥匙交给蓝衫少年。"

# (用例名, brief, 是否产资产图提示词)
CASES = (
    ("base-t2va",
     Brief(mode="base", variant="T2VA", duration=10.0, plot=PLOT), False),
    ("base-i2va",
     Brief(mode="base", variant="I2VA", duration=10.0, plot=PLOT), False),
    ("base-fl2va",
     Brief(mode="base", variant="FL2VA", duration=10.0, plot=PLOT), False),
    ("base-l2va",
     Brief(mode="base", variant="L2VA", duration=10.0, plot=PLOT), False),
    ("ref", Brief(mode="ref", variant="T2VA", duration=10.0, plot=PLOT), True),
    ("director-t2v",
     Brief(mode="director", variant="T2VA", director_mode="t2v", duration=10.0, plot=PLOT),
     False),
    ("director-i2v",
     Brief(mode="director", variant="T2VA", director_mode="i2v", duration=10.0, plot=PLOT),
     False),
    ("director-fl2v",
     Brief(mode="director", variant="T2VA", director_mode="fl2v", duration=10.0, plot=PLOT),
     False),
    ("director-r2v",
     Brief(mode="director", variant="T2VA", director_mode="r2v", duration=10.0, plot=PLOT),
     True),
)

_IDS = [case[0] for case in CASES]


@pytest.mark.parametrize(("name", "brief", "emits_assets"), CASES, ids=_IDS)
def test_route_is_recognised_and_capability_matches(name, brief, emits_assets):
    assert validate_route_mode(brief.mode) == brief.mode
    assert route_emits_asset_prompts(brief) is emits_assets


@pytest.mark.parametrize(("name", "brief", "emits_assets"), CASES, ids=_IDS)
def test_session_round_trip_filters_asset_keys_by_route(tmp_path, name, brief, emits_assets):
    """同一份 stage_state 存进去，读回来时按路线过滤——三条路线同一条规则。"""
    stage_state = {
        "script": "剧本正文",
        "frame_images": [{"role": "首帧", "path": "a.png"}],
        **{key: [{"name": "红裙女孩", "positive_prompt": "提示词"}] for key in ASSET_PROMPT_KEYS},
    }
    save_session(tmp_path / name, brief, stage_state)

    loaded = load_session(tmp_path / name)
    assert loaded is not None
    assert loaded.brief.mode == brief.mode
    assert loaded.brief.variant == brief.variant
    # 导演台模式必须在往返里活着（漏登记就是静默丢，重启后按模式分派会拿到空值）
    assert loaded.brief.director_mode == brief.director_mode
    for key in ASSET_PROMPT_KEYS:
        assert (key in loaded.stage_state) is emits_assets, (
            f"{name} 路线读回的资产键 {key} 与路线能力不符："
            "多留着会喂错产物，丢掉了会中断续跑")
    # 非资产产物任何路线都不许丢
    assert loaded.stage_state["script"] == "剧本正文"
    assert loaded.stage_state["frame_images"][0]["path"] == "a.png"


@pytest.mark.parametrize(("name", "brief", "emits_assets"), CASES, ids=_IDS)
def test_whole_prompt_validator_has_an_entry_for_every_route(name, brief, emits_assets):
    """整片校验器对每条路线都**有入口**：叙事路线按段落判，导演台给 warning 指路。

    导演台分支若退化成 ``else``，它会静默掉进 base 分支被按三节判红——那正是
    issue #103 修掉的形态。
    """
    text = "一段随便写的内容。"
    issues = validate_prompt(text, brief.mode, duration=brief.duration,
                             variant=brief.variant, ref_meta=None)
    assert isinstance(issues, list)
    if brief.mode == "director":
        assert [issue.code for issue in issues] == ["DIRECTOR_WHOLE_PROMPT_UNUSED"]
        assert issues[0].severity == "warning"
    else:
        assert issues, f"{name} 路线对空壳提示词应当报错，实际全绿"


# ---------------------------------------------------------------------------
# #456 路线能力表（RouteCapability）：九行逐字段期望（规格字面，不从实现反算）
# ---------------------------------------------------------------------------
# 期望值来自 #455 spec / #456 票面与迁移前旧函数的逐值实测；实现无论如何重构，
# 这九行必须逐字段保持同值——改了任何一格都要先改规格并说明理由。
_EXPECTED_ROWS = (
    {
        "mode": "base", "variant": "T2VA", "director_mode": "", "selectable": True,
        "post_stage1_flow": "base_complete",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "base",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "T2VA",
        "emits_frame_prompts": False,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": (),
        "shot_prompt_frame_variant": "T2VA",
        "uses_refs": False,
        "min_refs": 0,
    },
    {
        "mode": "base", "variant": "I2VA", "director_mode": "", "selectable": True,
        "post_stage1_flow": "base_complete",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "base",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "I2VA",
        "emits_frame_prompts": True,
        "emits_per_shot_first_frames": True,
        "root_frame_redo_frames": (),
        "shot_prompt_frame_variant": "I2VA",
        "uses_refs": True,
        "min_refs": 1,
    },
    {
        "mode": "base", "variant": "FL2VA", "director_mode": "", "selectable": True,
        "post_stage1_flow": "base_complete",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "base",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "FL2VA",
        "emits_frame_prompts": True,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": ("first", "last"),
        "shot_prompt_frame_variant": "FL2VA",
        "uses_refs": True,
        "min_refs": 2,
    },
    {
        "mode": "ref", "variant": "T2VA", "director_mode": "", "selectable": True,
        "post_stage1_flow": "ref_asset_segment",
        "stage1_mainstream_surface": False,
        "requires_opening_still": False,
        "segment_prompt_family": "ref",
        "emits_asset_prompts": True,
        "uses_asset_ledger": True,
        "frame_variant": "T2VA",
        "emits_frame_prompts": False,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": (),
        "shot_prompt_frame_variant": "T2VA",
        "uses_refs": True,
        "min_refs": 1,
    },
    {
        "mode": "director", "variant": "T2VA", "director_mode": "t2v",
        "selectable": True,
        "post_stage1_flow": "director_stage2_pack",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "director",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "",
        "emits_frame_prompts": False,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": (),
        "shot_prompt_frame_variant": "",
        "uses_refs": False,
        "min_refs": 0,
    },
    {
        "mode": "director", "variant": "T2VA", "director_mode": "i2v",
        "selectable": True,
        "post_stage1_flow": "director_stage2_pack",
        "stage1_mainstream_surface": True,
        "requires_opening_still": True,
        "segment_prompt_family": "director",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "I2VA",
        "emits_frame_prompts": True,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": ("first",),
        "shot_prompt_frame_variant": "",
        "uses_refs": False,
        "min_refs": 0,
    },
    {
        "mode": "director", "variant": "T2VA", "director_mode": "fl2v",
        "selectable": True,
        "post_stage1_flow": "director_stage2_pack",
        "stage1_mainstream_surface": True,
        "requires_opening_still": True,
        "segment_prompt_family": "director",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "FL2VA",
        "emits_frame_prompts": True,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": ("first", "last"),
        "shot_prompt_frame_variant": "",
        "uses_refs": False,
        "min_refs": 0,
    },
    {
        "mode": "director", "variant": "T2VA", "director_mode": "r2v",
        "selectable": True,
        "post_stage1_flow": "director_stage2_pack",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "ref",
        "emits_asset_prompts": True,
        "uses_asset_ledger": True,
        "frame_variant": "",
        "emits_frame_prompts": False,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": (),
        "shot_prompt_frame_variant": "",
        "uses_refs": True,
        "min_refs": 0,
    },
    {
        # 旧兼容行：L2VA 仍可被旧会话读入，但新向导不提供（selectable=False）。
        "mode": "base", "variant": "L2VA", "director_mode": "", "selectable": False,
        "post_stage1_flow": "base_complete",
        "stage1_mainstream_surface": True,
        "requires_opening_still": False,
        "segment_prompt_family": "base",
        "emits_asset_prompts": False,
        "uses_asset_ledger": False,
        "frame_variant": "L2VA",
        "emits_frame_prompts": True,
        "emits_per_shot_first_frames": False,
        "root_frame_redo_frames": ("last",),
        "shot_prompt_frame_variant": "L2VA",
        "uses_refs": True,
        "min_refs": 1,
    },
)

_DESCRIPTOR_FIELDS = (
    "mode", "variant", "director_mode", "selectable",
    "post_stage1_flow", "stage1_mainstream_surface", "requires_opening_still",
    "segment_prompt_family",
    "emits_asset_prompts", "uses_asset_ledger", "frame_variant",
    "emits_frame_prompts", "emits_per_shot_first_frames", "root_frame_redo_frames",
    "shot_prompt_frame_variant", "uses_refs", "min_refs",
)


def _brief_from_row(row: dict) -> Brief:
    return Brief(mode=row["mode"], variant=row["variant"],
                 director_mode=row["director_mode"])


def _row_id(row: dict) -> str:
    return f"{row['mode']}-{row['variant']}-{row['director_mode'] or 'none'}"


def _assert_descriptor_matches(descriptor: RouteCapability, row: dict) -> None:
    for field_name in _DESCRIPTOR_FIELDS:
        actual = getattr(descriptor, field_name)
        assert actual == row[field_name], (
            f"{_row_id(row)} 的 {field_name} 应为 {row[field_name]!r}，实际 {actual!r}"
        )


def test_route_capability_descriptor_shape_is_frozen_and_exact() -> None:
    """描述符字段必须恰好是票面三组 17 个，不能漏字段，也不能悄悄多出兜底字段。"""
    assert tuple(field.name for field in fields(RouteCapability)) == _DESCRIPTOR_FIELDS
    descriptor = rc.route_capabilities(_brief_from_row(_EXPECTED_ROWS[0]))
    with pytest.raises(FrozenInstanceError):
        descriptor.mode = "ref"  # type: ignore[misc]


def test_all_route_capabilities_lists_the_nine_rows_and_no_fallback() -> None:
    """全集只收九条宣告路线；未知或非法组合由查询口回落，不占一行全集。"""
    table = rc.all_route_capabilities()
    assert isinstance(table, tuple)
    assert len(table) == len(_EXPECTED_ROWS) == 9
    for descriptor, row in zip(table, _EXPECTED_ROWS):
        _assert_descriptor_matches(descriptor, row)
    # 除 L2VA 旧兼容行外，八条现行路线都必须可选。
    selectable_rows = [
        (row["variant"] if row["mode"] == "base" else
         f"director-{row['director_mode']}" if row["mode"] == "director" else row["mode"])
        for row in _EXPECTED_ROWS if row["selectable"]
    ]
    assert selectable_rows == [
        "T2VA", "I2VA", "FL2VA", "ref",
        "director-t2v", "director-i2v", "director-fl2v", "director-r2v",
    ]


@pytest.mark.parametrize("row", _EXPECTED_ROWS, ids=_row_id)
def test_route_capabilities_lookup_matches_expected_row(row: dict) -> None:
    _assert_descriptor_matches(rc.route_capabilities(_brief_from_row(row)), row)


_LEGACY_WRAPPERS = (
    ("stage1_mainstream_surface", brief_parser.is_mainstream_brief),
    ("emits_asset_prompts", brief_parser.route_emits_asset_prompts),
    ("uses_asset_ledger", brief_parser.route_uses_asset_ledger),
    ("frame_variant", brief_parser.director_frame_variant),
    ("emits_frame_prompts", brief_parser.route_emits_frame_prompts),
    ("emits_per_shot_first_frames", brief_parser.route_emits_per_shot_first_frames),
    ("root_frame_redo_frames", brief_parser.root_frame_redo_frames),
    ("shot_prompt_frame_variant", brief_parser.shot_prompt_frame_variant),
    ("uses_refs", brief_parser.brief_uses_refs),
    ("min_refs", brief_parser.min_refs),
)


@pytest.mark.parametrize(("field_name", "legacy_fn"), _LEGACY_WRAPPERS,
                         ids=[name for name, _ in _LEGACY_WRAPPERS])
def test_legacy_capability_wrappers_still_match_spec_rows(field_name, legacy_fn) -> None:
    """旧函数委托到能力表后，九行上的返回值与迁移前规格逐项同值。"""
    for row in _EXPECTED_ROWS:
        assert legacy_fn(_brief_from_row(row)) == row[field_name], (
            f"{legacy_fn.__name__} 在 {_row_id(row)} 上不再等于规格值 {row[field_name]!r}"
        )


def test_legacy_route_predicates_keep_strict_lowercase_equality() -> None:
    """路线谓词仍只认精确小写：大写/拼错值分别是 False，不当成另一条路线。"""
    for mode in ("base", "ref", "director", "REF", "Director", "", "other"):
        assert brief_parser.is_ref_mode(mode) is (mode == "ref")
        assert brief_parser.is_director_mode(mode) is (mode == "director")


def test_route_vocabulary_constants_move_to_route_capabilities() -> None:
    """词汇常量唯一住户是 route_capabilities；brief_parser 保留原导入路径指向同对象。"""
    assert rc.ROUTE_MODES == ("base", "ref", "director")
    assert rc.DIRECTOR_MODES == ("t2v", "i2v", "fl2v", "r2v")
    assert rc.DIRECTOR_ASSET_MODES == ("r2v",)
    assert rc.FRAME_VARIANTS == ("I2VA", "FL2VA", "L2VA")
    assert rc._DIRECTOR_FRAME_VARIANTS == {"i2v": "I2VA", "fl2v": "FL2VA"}
    assert brief_parser.ROUTE_MODES is rc.ROUTE_MODES
    assert brief_parser.DIRECTOR_MODES is rc.DIRECTOR_MODES
    assert brief_parser.DIRECTOR_ASSET_MODES is rc.DIRECTOR_ASSET_MODES
    assert brief_parser.FRAME_VARIANTS is rc.FRAME_VARIANTS
    assert brief_parser._DIRECTOR_FRAME_VARIANTS is rc._DIRECTOR_FRAME_VARIANTS


_FALLBACK_CASES = (
    (
        "base-unknown-variant",
        Brief(mode="base", variant="UNKNOWN"),
        {
            "mode": "base", "variant": "UNKNOWN", "director_mode": "",
            "selectable": False,
            "post_stage1_flow": "base_complete",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "base",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "UNKNOWN",
            "emits_frame_prompts": False,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "UNKNOWN",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
    (
        "base-lowercase-variant",
        Brief(mode="base", variant="i2va"),
        {
            "mode": "base", "variant": "i2va", "director_mode": "",
            "selectable": False,
            "post_stage1_flow": "base_complete",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "base",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "I2VA",
            "emits_frame_prompts": True,
            "emits_per_shot_first_frames": True,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "I2VA",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
    (
        "unknown-mode",
        Brief(mode="mystery", variant="T2VA"),
        {
            "mode": "mystery", "variant": "T2VA", "director_mode": "",
            "selectable": False,
            "post_stage1_flow": "base_complete",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "base",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "T2VA",
            "emits_frame_prompts": False,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "T2VA",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
    (
        "uppercase-mode-ref",
        Brief(mode="REF", variant="T2VA"),
        {
            "mode": "REF", "variant": "T2VA", "director_mode": "",
            "selectable": False,
            "post_stage1_flow": "base_complete",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "base",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "T2VA",
            "emits_frame_prompts": False,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "T2VA",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
    (
        "ref-with-frame-variant",
        Brief(mode="ref", variant="FL2VA"),
        {
            "mode": "ref", "variant": "FL2VA", "director_mode": "",
            "selectable": False,
            "post_stage1_flow": "ref_asset_segment",
            "stage1_mainstream_surface": False,
            "requires_opening_still": False,
            "segment_prompt_family": "ref",
            "emits_asset_prompts": True,
            "uses_asset_ledger": True,
            "frame_variant": "FL2VA",
            "emits_frame_prompts": True,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "FL2VA",
            "uses_refs": True,
            "min_refs": 1,
        },
    ),
    (
        "director-unknown-mode",
        Brief(mode="director", variant="T2VA", director_mode="v2v"),
        {
            "mode": "director", "variant": "T2VA", "director_mode": "v2v",
            "selectable": False,
            "post_stage1_flow": "director_stage2_pack",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "director",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "",
            "emits_frame_prompts": False,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
    (
        "director-mismatched-variant",
        Brief(mode="director", variant="FL2VA", director_mode="fl2v"),
        {
            "mode": "director", "variant": "FL2VA", "director_mode": "fl2v",
            "selectable": False,
            "post_stage1_flow": "director_stage2_pack",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "director",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "FL2VA",
            "emits_frame_prompts": True,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": ("first", "last"),
            "shot_prompt_frame_variant": "",
            "uses_refs": False,
            "min_refs": 2,
        },
    ),
    (
        "base-with-stray-director-mode",
        Brief(mode="base", variant="T2VA", director_mode="r2v"),
        {
            "mode": "base", "variant": "T2VA", "director_mode": "r2v",
            "selectable": False,
            "post_stage1_flow": "base_complete",
            "stage1_mainstream_surface": True,
            "requires_opening_still": False,
            "segment_prompt_family": "base",
            "emits_asset_prompts": False,
            "uses_asset_ledger": False,
            "frame_variant": "T2VA",
            "emits_frame_prompts": False,
            "emits_per_shot_first_frames": False,
            "root_frame_redo_frames": (),
            "shot_prompt_frame_variant": "T2VA",
            "uses_refs": False,
            "min_refs": 0,
        },
    ),
)


@pytest.mark.parametrize(("label", "brief", "expected"), _FALLBACK_CASES,
                         ids=[case[0] for case in _FALLBACK_CASES])
def test_invalid_or_unknown_route_falls_back_to_legacy_equivalent_defaults(
        label, brief, expected) -> None:
    """未知/非法组合不抛错，返回与迁移前旧判据逐字段等价的保守默认值。"""
    descriptor = rc.route_capabilities(brief)
    _assert_descriptor_matches(descriptor, expected)
    # 旧委托函数同样返回期望值（不只新接口对，旧调用方也保持行为等价）。
    for field_name, legacy_fn in _LEGACY_WRAPPERS:
        assert legacy_fn(brief) == expected[field_name], (
            f"{label}：旧函数 {legacy_fn.__name__} 与保守默认值不一致"
        )


def test_shot_prompt_frame_variant_accepts_none_for_legacy_callers() -> None:
    """旧调用方传 None 的口径不能因委托而丢：仍返回空串。"""
    assert brief_parser.shot_prompt_frame_variant(None) == ""
