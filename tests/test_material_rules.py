"""ref 与 r2v 共用素材规则（issue #448）。

ref 路线与导演台 r2v 共用同一套素材取舍口径：
- 每段素材硬上限 4 张（官方 9 图只是外部单次请求容量契约，不改它）；
- 提示词按更低目标推荐（低于硬上限）；
- 每段选图遵循 人物 > 场景 > 道具；
- 超预算或超上限时先舍道具、保留人物与场景。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from minimax_h3_prompt import material_rules
from minimax_h3_prompt.material_rules import (
    ASSET_KIND_LABELS,
    ASSET_PRIORITY,
    ASSET_PRIORITY_TEXT,
    SEGMENT_PICTURE_HARD_LIMIT,
    SEGMENT_PICTURE_RECOMMENDED,
    asset_rank,
    is_droppable_prop,
    kind_label_suffix,
    kinds_by_picture,
    material_rules_text,
    normalize_kind_map,
    order_by_priority,
    select_within_limit,
)


def test_hard_limit_is_four_not_the_official_nine():
    """#448 AC3：每段素材硬上限压到 4 张；官方 9 图另有外部契约（见 ref_capacity）。"""
    assert SEGMENT_PICTURE_HARD_LIMIT == 4


def test_prompt_recommends_a_lower_target_than_the_hard_limit():
    """#448 AC3：提示词按更低目标推荐，推荐值必须严格低于硬上限。"""
    assert 0 < SEGMENT_PICTURE_RECOMMENDED < SEGMENT_PICTURE_HARD_LIMIT


def test_priority_order_is_character_then_scene_then_prop():
    """#448 AC2：每段选图优先级 人物 > 场景 > 道具。"""
    assert ASSET_PRIORITY == ("character", "scene", "prop")
    assert ASSET_PRIORITY_TEXT == "人物 > 场景 > 道具"
    # 标签与既有 generation.KIND_LABELS 同值（image_config.IMAGE_KINDS 的键序不得漂）
    assert ASSET_KIND_LABELS == {"character": "人物", "prop": "道具", "scene": "场景"}
    assert tuple(ASSET_KIND_LABELS) == ("character", "prop", "scene")


def test_asset_rank_puts_unknown_last_and_preserves_priority():
    assert asset_rank("character") < asset_rank("scene") < asset_rank("prop")
    assert asset_rank("") == asset_rank(None) == len(ASSET_PRIORITY)
    assert asset_rank("unknown-kind") == len(ASSET_PRIORITY)


def test_only_prop_is_droppable_while_character_and_scene_are_protected():
    """#448 AC2：先舍道具、保留人物与场景——判据从优先级末位派生（顺序扰动会红）。"""
    assert is_droppable_prop("prop") is True
    assert is_droppable_prop("character") is False
    assert is_droppable_prop("scene") is False
    # 未知类别保守不自动舍：旧调用不带类别时不能静默丢图。
    assert is_droppable_prop("") is False
    assert is_droppable_prop(None) is False


def test_order_by_priority_is_stable_within_same_kind():
    kinds = {1: "prop", 2: "scene", 3: "character", 4: "character", 5: "prop"}
    assert order_by_priority([1, 2, 3, 4, 5], kinds=kinds) == (3, 4, 2, 1, 5)


def test_order_by_priority_without_kinds_keeps_original_order():
    assert order_by_priority([5, 2, 9, 1], kinds=None) == (5, 2, 9, 1)
    assert order_by_priority([5, 2, 9, 1], kinds={}) == (5, 2, 9, 1)


def test_over_limit_drops_props_first_and_keeps_character_scene():
    """#448 AC2：5 张里 3 张人物/场景 + 2 张道具 → 舍掉排在后面的那张道具。"""
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "prop", 5: "scene"}
    kept, dropped = select_within_limit([1, 2, 3, 4, 5], kinds=kinds, limit=4)
    # 人物/场景全部保留（按优先级排在前面），只舍一张道具
    assert set(kept) == {1, 2, 5, 3}
    assert dropped == (4,)
    assert len(kept) == SEGMENT_PICTURE_HARD_LIMIT
    # 输出按人物 > 场景 > 道具排序
    assert kept == (1, 2, 5, 3)


def test_over_limit_keeps_as_many_protected_as_possible_even_if_no_props():
    """人物+场景本身超限：不静默丢它们——全部返回，由调用方点名报错。"""
    kinds = {n: "character" if n % 2 else "scene" for n in range(1, 6)}
    kept, dropped = select_within_limit([1, 2, 3, 4, 5], kinds=kinds, limit=4)
    assert kept == (1, 3, 5, 2, 4)
    assert dropped == ()
    assert len(kept) == 5


def test_select_within_limit_ignores_props_when_there_is_room():
    kinds = {1: "prop", 2: "prop", 3: "prop"}
    kept, dropped = select_within_limit([1, 2, 3], kinds=kinds, limit=4)
    assert kept == (1, 2, 3)
    assert dropped == ()


def test_unknown_kinds_are_not_dropped_automatically():
    """旧调用不带类别时行为不变：超限仍返回全部，交给原有报错路径。"""
    kept, dropped = select_within_limit([1, 2, 3, 4, 5], kinds=None, limit=4)
    assert kept == (1, 2, 3, 4, 5)
    assert dropped == ()


def test_rules_text_carries_limit_target_priority_and_drop_order():
    """AC4：提示词动态文案从同一组常量派生，数字与措辞改一处即红。"""
    text = material_rules_text()
    assert str(SEGMENT_PICTURE_HARD_LIMIT) in text
    assert str(SEGMENT_PICTURE_RECOMMENDED) in text
    assert ASSET_PRIORITY_TEXT in text
    assert "先舍道具" in text
    assert "保留人物" in text
    assert "场景" in text


def test_hard_limit_constant_is_the_single_source_used_by_the_module():
    """守卫能红：改硬上限/顺序常量必须改这里的期望（变异会打这一条）。"""
    assert material_rules.SEGMENT_PICTURE_HARD_LIMIT == 4
    assert material_rules.ASSET_PRIORITY == ("character", "scene", "prop")


@pytest.mark.parametrize("bad_kind", ["", None, "unknown", "picture"])
def test_non_prop_kinds_are_protected(bad_kind):
    assert is_droppable_prop(bad_kind) is False


# ---------------------------------------------------------------------------
# #448 AC2/AC3/AC4：ref 路线段内子集与共用规则同源（segment_refs.compute_segment_scope）
# ---------------------------------------------------------------------------
def _scope_registry(pairs):
    return [(n, name, "") for n, name in pairs]


def _all_shots(count: int) -> str:
    return " ".join(f"<Picture {n}>" for n in range(1, count + 1))


def test_ref_scope_drops_prop_first_and_renumbers_characters_scenes_first():
    """5 张（人物、场景、道具、人物、道具）→ 先舍排在后的道具，保留人物与场景。"""
    from minimax_h3_prompt.segment_refs import compute_segment_scope

    registry = _scope_registry([
        (1, "人物A"), (2, "场景B"), (3, "道具C"), (4, "人物D"), (5, "道具E")])
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "character", 5: "prop"}
    scope = compute_segment_scope(
        shot_text=_all_shots(5), subject_definitions="", registry=registry,
        kinds=kinds)
    # 人物 > 场景 > 道具排序后保留前 4 张：人物 1、4、场景 2、道具 3
    assert [item.original_picture for item in scope.pictures] == [1, 4, 2, 3]
    assert [item.new_picture for item in scope.pictures] == [1, 2, 3, 4]
    assert [item.original_picture for item in scope.dropped] == [5]
    assert scope.dropped[0].kind == "prop"
    assert "先舍道具" in scope.dropped[0].reason
    assert ASSET_PRIORITY_TEXT in scope.dropped[0].reason


def test_ref_scope_with_protected_overflow_names_remaining_and_dropped_props():
    """人物+场景本身超限：不静默丢它们，点名保留素材并说破已先舍的道具。"""
    from minimax_h3_prompt.segment_refs import (
        SegmentAssetOverflowError, compute_segment_scope)

    registry = _scope_registry([
        (1, "人物A"), (2, "场景B"), (3, "人物C"), (4, "场景D"),
        (5, "人物E"), (6, "道具F")])
    kinds = {1: "character", 2: "scene", 3: "character", 4: "scene",
             5: "character", 6: "prop"}
    with pytest.raises(SegmentAssetOverflowError) as excinfo:
        compute_segment_scope(
            shot_text=_all_shots(6), subject_definitions="", registry=registry,
            kinds=kinds, segment_label="第 1/2 段")
    msg = str(excinfo.value)
    assert "第 1/2 段" in msg
    assert f"硬上限 {SEGMENT_PICTURE_HARD_LIMIT}" in msg
    assert "先舍掉道具" in msg and "道具F" in msg
    # 保留的人物/场景未被静默截断：错误里逐一列名
    for number in (1, 2, 3, 4, 5):
        assert f"<Picture {number}>" in msg
    assert "超限不截断" in msg


def test_ref_scope_honours_a_lower_configured_limit_by_dropping_props_first():
    """配置可向下收紧：每段 2 张时先舍道具，人物与场景保留。"""
    from minimax_h3_prompt.segment_refs import compute_segment_scope

    registry = _scope_registry([
        (1, "人物A"), (2, "场景B"), (3, "道具C"), (4, "道具D")])
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "prop"}
    scope = compute_segment_scope(
        shot_text=_all_shots(4), subject_definitions="", registry=registry,
        refs_per_segment=2, kinds=kinds)
    assert [item.original_picture for item in scope.pictures] == [1, 2]
    assert [item.original_picture for item in scope.dropped] == [3, 4]


def test_ref_scope_hard_limit_wins_over_a_larger_configured_value():
    """配置 12 与官方 9 图都不能放宽产品硬上限 4；官方 9 是独立的外部契约。"""
    from minimax_h3_prompt.ref_capacity import (
        MAX_PICTURES, ReferenceItem, check_reference_capacity)
    from minimax_h3_prompt.segment_refs import (
        SegmentAssetOverflowError, compute_segment_scope)

    registry = _scope_registry([(n, f"人物{n}") for n in range(1, 6)])
    with pytest.raises(SegmentAssetOverflowError) as excinfo:
        compute_segment_scope(
            shot_text=_all_shots(5), subject_definitions="", registry=registry,
            refs_per_segment=12)
    msg = str(excinfo.value)
    assert f"硬上限 {SEGMENT_PICTURE_HARD_LIMIT}" in msg
    assert "每段上限 9" not in msg
    # 官方 9 图外部容量契约仍然独立存在：9 张图单次请求合法、第 10 张才拒
    assert MAX_PICTURES == 9
    check_reference_capacity(
        [ReferenceItem("picture", n) for n in range(1, 10)])
    from minimax_h3_prompt.ref_capacity import ReferenceCapacityError

    with pytest.raises(ReferenceCapacityError):
        check_reference_capacity(
            [ReferenceItem("picture", n) for n in range(1, 11)])


def test_dropped_prop_labels_are_rewritten_before_renumbering():
    """被先舍道具的 <Picture N> 改写成无标签占位；定义条目不再保留该图。"""
    from minimax_h3_prompt.segment_refs import (
        compute_segment_scope, scope_ref_sections)

    registry = _scope_registry([
        (1, "主角"), (2, "雨棚"), (3, "旧钥匙"), (4, "路人"), (5, "雨伞")])
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "character", 5: "prop"}
    defs = "\n".join([
        "<Subject 1> is 主角 from <Picture 1>.",
        "<Subject 2> is 雨棚 from <Picture 2>.",
        "<Picture 3> is 旧钥匙.",
        "<Subject 3> is 路人 from <Picture 4>.",
        "<Picture 5> is 雨伞.",
    ])
    scope = compute_segment_scope(
        shot_text="主角 雨棚 旧钥匙 路人 雨伞",
        subject_definitions=defs, registry=registry, kinds=kinds)
    scoped = scope_ref_sections({
        "subject_definitions": defs,
        "summary": "主角在雨棚下拿着 <Picture 5> 和 <Picture 4>。",
        "detailed_description": "",
    }, scope)
    # 道具 5 被舍、道具 3 保留（新号 4）：原号 4（路人）重编为新号 2
    assert [item.original_picture for item in scope.pictures] == [1, 4, 2, 3]
    assert "<Picture 5>" not in scoped["subject_definitions"]
    assert "<Picture 3> is 旧钥匙" not in scoped["subject_definitions"]
    assert "<Picture 5>" not in scoped["summary"]
    assert "<Picture 2>" in scoped["summary"]  # 路人原号 4 → 新号 2
    assert "对应参考素材" in scoped["summary"]


def test_scope_with_dropped_props_round_trips_through_plan_json():
    from minimax_h3_prompt.segment_refs import (
        SegmentAssetScope, compute_segment_scope)

    registry = _scope_registry([
        (1, "人物A"), (2, "场景B"), (3, "道具C"), (4, "人物D"), (5, "道具E")])
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "character", 5: "prop"}
    scope = compute_segment_scope(
        shot_text=_all_shots(5), subject_definitions="", registry=registry,
        kinds=kinds)
    assert SegmentAssetScope.from_dict(scope.to_dict()) == scope
    assert scope.to_dict()["dropped"][0]["number"] == 5
    assert scope.non_depicted_numbers == (5,)


def test_ref_route_plan_scope_uses_the_shared_kind_rule():
    """ref 写段期入口（ref_segments._plan_scope）接的也是同一份共用规则。"""
    from minimax_h3_prompt.ref_segments import _plan_scope
    from minimax_h3_prompt.segment_planner import SegmentPlan

    registry = _scope_registry([
        (1, "人物A"), (2, "场景B"), (3, "道具C"), (4, "人物D"), (5, "道具E")])
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "character", 5: "prop"}
    plan = SegmentPlan(index=0, start_s=0, end_s=5, shots_in_segment=(1,),
                       summary="s", end_hook="h")
    blocks = [(1, 0, _all_shots(5))]
    scope = _plan_scope(
        plan, sections={"subject_definitions": ""}, blocks=blocks, total_s=5,
        used_fallback=False, ref_meta=registry, asset_paths=None,
        refs_per_segment=4, position=1, total=1, ref_kinds=kinds)
    assert [item.original_picture for item in scope.pictures] == [1, 4, 2, 3]
    assert [item.original_picture for item in scope.dropped] == [5]


def test_asset_registry_carries_asset_kind_for_ref_and_r2v():
    """RefItem.kind 由资产图提示词回填：ref 与 r2v 登记同一来源（#448 AC4）。"""
    from minimax_h3_prompt.brief_parser import Brief, RefItem
    from minimax_h3_prompt.generation import ref_asset_registry

    state = {
        "script": "红裙女孩走进庭院，把青铜钥匙交给蓝衫少年。",
        "character_image_prompts": [
            {"name": "蓝衫少年", "positive_prompt": "少年·正向"},
            {"name": "红裙女孩", "positive_prompt": "女孩·正向"},
        ],
        "prop_image_prompts": [{"name": "青铜钥匙", "positive_prompt": "钥匙·正向"}],
        "scene_image_prompts": [{"name": "庭院", "positive_prompt": "庭院·正向"}],
    }
    registry = ref_asset_registry(state, Brief(mode="ref"))
    assert {r.name: r.kind for r in registry} == {
        "红裙女孩": "character", "青铜钥匙": "prop",
        "蓝衫少年": "character", "庭院": "scene",
    }
    # 台账/brief 支路（description 为空）同样按语义名回填类别
    refs = [RefItem(picture=1, name="红裙女孩", description=""),
            RefItem(picture=2, name="庭院", description=""),
            RefItem(picture=3, name="青铜钥匙", description="")]
    registry_r2v = ref_asset_registry(
        state, Brief(mode="director", director_mode="r2v", refs=refs))
    assert {r.name: r.kind for r in registry_r2v} == {
        "红裙女孩": "character", "庭院": "scene", "青铜钥匙": "prop",
    }


def test_api_and_wizard_take_the_same_r2v_asset_kinds_map():
    """#448 AC4：API 与向导都经同一份登记口取类别，不各写一套映射。"""
    from types import SimpleNamespace

    from minimax_h3_prompt.api.jobs import JobRunner
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.ui.wizard_director import director_asset_kinds

    state = {
        "script": "红裙女孩走进庭院。",
        "character_image_prompts": [
            {"name": "红裙女孩", "positive_prompt": "女孩·正向"}],
        "prop_image_prompts": [
            {"name": "青铜钥匙", "positive_prompt": "钥匙·正向"}],
    }
    brief = Brief(mode="director", director_mode="r2v")
    session = SimpleNamespace(
        brief=brief, stage_state=state,
        asset_ledger=[
            {"kind": "picture", "status": "passed", "number": 1,
             "name": "红裙女孩"},
            {"kind": "picture", "status": "passed", "number": 2,
             "name": "青铜钥匙"},
        ])
    runner = SimpleNamespace(
        _ref_brief=lambda sess: JobRunner._ref_brief(SimpleNamespace(), sess))
    assert JobRunner._ref_asset_kinds(runner, session) == {
        1: "character", 2: "prop"}
    assert director_asset_kinds(
        mode="r2v", state=state, brief=brief) == {1: "character", 2: "prop"}
    # 非 r2v 没有参考素材，空表即不改旧路径。
    assert director_asset_kinds(
        mode="t2v", state=state, brief=brief) == {}


# ---------------------------------------------------------------------------
# #448 AC4：r2v 写段预算与提示词同源（预算外先舍道具、非道具回灌、规则句可读）
# ---------------------------------------------------------------------------

def _r2v_single_segment():
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment

    segment = DirectorSegment(
        index=1, type="opening", guided=False, start_frame=0, end_frame=107,
        declared_frames=107, export_frames=107, summary="主角在庭院拿着钥匙",
        end_hook="雨伞落在台阶上", give_images=())
    return DirectorPlan(mode="r2v", total_frames=107, segments=(segment,)), segment


def _r2v_sections(numbers):
    defs = "\n".join(f"<Picture {n}> is 素材{n}." for n in numbers)
    retention = "\n".join(
        f"<Picture {n}>: fully_preserved." for n in numbers)
    return {"subject_definitions": defs, "retention_analysis": retention}


def test_r2v_write_prompt_and_budget_list_use_shared_rules():
    """#448 AC3/AC4：r2v 写段请求带 4 张硬上限、2 张推荐、优先级与先舍道具规则句。"""
    from minimax_h3_prompt.director.planning import BudgetPicture, SegmentBudget
    from minimax_h3_prompt.director.prompts import build_segment_request

    plan, segment = _r2v_single_segment()
    request = build_segment_request(
        plan, segment, sections=_r2v_sections([1]))
    assert f"每段素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张" in request
    assert f"推荐控制在 {SEGMENT_PICTURE_RECOMMENDED} 张以内" in request
    assert ASSET_PRIORITY_TEXT in request
    assert "先舍道具、保留人物与场景" in request
    budget = SegmentBudget(pictures=(
        BudgetPicture(number=1, name="主角", kind="character"),))
    with_budget = build_segment_request(
        plan, segment, sections=_r2v_sections([1]), budget=budget)
    assert "<Picture 1> = 主角（人物）" in with_budget
    assert f"每段素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张" in with_budget
    assert "先舍道具、保留人物与场景" in with_budget


def test_r2v_scope_drops_out_of_budget_prop_and_keeps_character_scene():
    """#448 AC2/AC4：预算外的道具先舍（改写标签/不留定义），人物与场景保留。"""
    from minimax_h3_prompt.director.planning import BudgetPicture, SegmentBudget
    from minimax_h3_prompt.director.prompts import _scope_segment_text
    from minimax_h3_prompt.director.prompts import render_timeline_note
    from minimax_h3_prompt.tools.h3_validator import split_ref_sections

    plan, segment = _r2v_single_segment()
    sections = _r2v_sections([1, 2, 3, 4])
    note = render_timeline_note(plan, segment)
    text = (
        f"subject_definitions:\n{sections['subject_definitions']}\n\n"
        "summary:\n[reference generation] 主角在庭院拿着 <Picture 3> 和 <Picture 4>。\n\n"
        f"retention_analysis:\n{sections['retention_analysis']}\n\n"
        "detailed_description:\n"
        f"{note}\n"
        "[Shot 1] <Picture 1>, <Picture 2>, <Picture 3>, <Picture 4> stand.\n\n"
        "overall_soundscape:\nRain taps the awning.\n\n"
        "non_diegetic_music:\nN/A"
    )
    registry = [(1, "主角"), (2, "庭院"), (3, "旧钥匙"), (4, "雨伞")]
    kinds = {1: "character", 2: "scene", 3: "prop", 4: "prop"}
    budget = SegmentBudget(pictures=(
        BudgetPicture(number=1, name="主角", kind="character"),
        BudgetPicture(number=2, name="庭院", kind="scene"),
        BudgetPicture(number=3, name="旧钥匙", kind="prop"),
    ))
    scoped, record = _scope_segment_text(
        text, plan=plan, segment=segment, sections=sections, registry=registry,
        kinds=kinds, budget=budget)
    # 预算外道具 4 先舍；人物 1 与场景 2 保留；记录仍是精确三键。
    assert [row["original"] for row in record] == [1, 2, 3]
    assert set(record[0]) == {"new", "original", "name"}
    assert "<Picture 4>" not in scoped
    parts = split_ref_sections(scoped)
    assert "<Picture 4>" not in parts["detailed_description"]
    assert "corresponding reference material" in parts["detailed_description"]
    assert "<Picture 4>" not in parts["subject_definitions"]


def test_r2v_write_validated_drops_out_of_budget_prop_without_requeue(tmp_path):
    """#448 AC4：写段入口（write_director_segments）接 kinds→预算外道具自动先舍。"""
    from minimax_h3_prompt.director.planning import (
        AssetBudget, BudgetPicture, SegmentBudget, write_asset_budget)
    from minimax_h3_prompt.director.prompts import (
        load_segment_assets, render_timeline_note, write_director_segments)

    plan, segment = _r2v_single_segment()
    note = render_timeline_note(plan, segment)
    sections = _r2v_sections([1, 2, 3, 4])
    reply = (
        f"subject_definitions:\n{sections['subject_definitions']}\n\n"
        "summary:\n[reference generation] 主角在庭院拿着 <Picture 3> 和 <Picture 4>。\n\n"
        f"retention_analysis:\n{sections['retention_analysis']}\n\n"
        "detailed_description:\n"
        f"{note}\n[Shot 1] <Picture 1> <Picture 2> <Picture 3> <Picture 4>.\n\n"
        "overall_soundscape:\nRain.\n\nnon_diegetic_music:\nN/A"
    )
    session_dir = tmp_path / "GEN001"
    write_asset_budget(session_dir, AssetBudget(segments={1: SegmentBudget(pictures=(
        BudgetPicture(number=1, name="主角", kind="character"),
        BudgetPicture(number=2, name="庭院", kind="scene"),
        BudgetPicture(number=3, name="旧钥匙", kind="prop"),
    ))}))
    requests = []

    class _LLM:
        def invoke(self, request, config=None):
            requests.append(str(request))
            return reply

    written = write_director_segments(
        plan, llm=_LLM(), session_dir=session_dir, sections=sections,
        registry=[(1, "主角"), (2, "庭院"), (3, "旧钥匙"), (4, "雨伞")],
        kinds={1: "character", 2: "scene", 3: "prop", 4: "prop"})
    assert len(requests) == 1, "预算外道具应自动先舍，不该回灌重写"
    assert written[0].issues == ()
    assert [row["original"] for row in load_segment_assets(session_dir)[1]] == [1, 2, 3]


def test_r2v_write_validated_rejects_out_of_budget_scene_via_requeue(tmp_path):
    """#448 AC2/AC4：预算外的场景不自动舍（回灌点名）；修好后才落盘。"""
    from minimax_h3_prompt.director.planning import (
        AssetBudget, BudgetPicture, SegmentBudget, write_asset_budget)
    from minimax_h3_prompt.director.prompts import (
        load_segment_assets, render_timeline_note, write_director_segments)

    plan, segment = _r2v_single_segment()
    note = render_timeline_note(plan, segment)
    sections = _r2v_sections([1, 22])
    bad = (
        f"subject_definitions:\n{sections['subject_definitions']}\n\n"
        "summary:\n[reference generation] 主角站在前院。\n\n"
        f"retention_analysis:\n{sections['retention_analysis']}\n\n"
        "detailed_description:\n"
        f"{note}\n[Shot 1] <Picture 1> <Picture 22>.\n\n"
        "overall_soundscape:\nWind.\n\nnon_diegetic_music:\nN/A"
    )
    good = (bad.replace("<Picture 1> <Picture 22>.", "<Picture 1>.")
            .replace("主角站在前院", "主角站在门口"))
    session_dir = tmp_path / "GEN001"
    write_asset_budget(session_dir, AssetBudget(segments={1: SegmentBudget(pictures=(
        BudgetPicture(number=1, name="主角", kind="character"),))}))
    requests = []
    replies = [bad, good]

    class _LLM:
        def invoke(self, request, config=None):
            requests.append(str(request))
            return replies[min(len(requests) - 1, 1)]

    written = write_director_segments(
        plan, llm=_LLM(), session_dir=session_dir, sections=sections,
        registry=[(1, "主角"), (22, "前院")],
        kinds={1: "character", 22: "scene"})
    assert len(requests) == 2, "预算外场景必须回灌重写，不静默丢"
    assert "DIRECTOR_BUDGET_VIOLATION" in requests[1]
    assert "<Picture 22>" in requests[1]
    assert "先舍道具、保留人物与场景" in requests[1]
    assert written[0].issues == ()
    assert [row["original"] for row in load_segment_assets(session_dir)[1]] == [1]


# ---------------------------------------------------------------------------
# #448 AC4/AC5：打包硬闸、静态提示词与术语文档都从同一组规则常量派生
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parents[1]


def test_pack_slot_limit_derives_from_the_shared_hard_limit():
    """#448 AC4：打包硬闸不收另一份 9 上限，必须直接取共用素材规则常量。"""
    from minimax_h3_prompt.director import pack

    assert pack.PICTURE_SLOT_LIMIT == SEGMENT_PICTURE_HARD_LIMIT
    pack.validate_reference_capacity([
        {"id": "seg01", "refs": [{"index": i}
                                for i in range(SEGMENT_PICTURE_HARD_LIMIT)]}])
    over = {"id": "seg01", "refs": [
        {"index": i} for i in range(SEGMENT_PICTURE_HARD_LIMIT + 1)]}
    with pytest.raises(ValueError, match=str(SEGMENT_PICTURE_HARD_LIMIT)):
        pack.validate_reference_capacity([over])


def test_prompt_docs_carry_rule_text_derived_from_shared_constants():
    """#448 AC1/AC3/AC4/AC5：静态提示词按常量值写规则句，改常量/删句即红。"""
    rule = material_rules_text()
    for relative in (
        "src/minimax_h3_prompt/prompts/segment_planner_director.md",
        "src/minimax_h3_prompt/prompts/segment_planner_ref.md",
        "src/minimax_h3_prompt/prompts/segment_writer_director.md",
    ):
        text = (_ROOT / relative).read_text(encoding="utf-8")
        assert rule in text, f"{relative} 缺共用素材规则句（或与常量漂移）：{rule}"
    prop = (_ROOT / "src/minimax_h3_prompt/prompts/prop_designer.md").read_text(
        encoding="utf-8")
    assert "只为动作/剧情必需立道具资产" in prop
    assert "非必要不新增道具" in prop
    # ref 路线的动态写段指令（规划式与回退式共用）也必须实际带上规则句。
    from minimax_h3_prompt.segment_prompts import _REF_SEGMENT_DISCIPLINES

    assert rule in _REF_SEGMENT_DISCIPLINES


def test_context_documents_the_shared_material_rules():
    """#448 AC4/AC5：CONTEXT 写明硬上限/推荐/优先级/先舍道具与官方 9 的外部契约边界。"""
    text = (_ROOT / "CONTEXT.md").read_text(encoding="utf-8")
    assert "**素材取舍规则（material rules，#448）**:" in text
    for token in (
        f"① **每段素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张**",
        f"推荐 {SEGMENT_PICTURE_RECOMMENDED} 张",
        ASSET_PRIORITY_TEXT,
        "先舍道具",
        "保留人物与场景",
        "外部容量契约",
        "material_rules.py",
        "refs_per_segment",
    ):
        assert token in text, f"CONTEXT.md 缺素材规则口径：{token}"
    # 道具按需立的 AC1 口径也落在设计产物节。
    assert "只为动作/剧情必需立道具资产" in text


# ---------------------------------------------------------------------------
# #448 AC5：现行文档不得残留旧「每段 ≤9」口径，验收配方要带共用素材规则
# ---------------------------------------------------------------------------
# 为什么钉负向而不是只钉新词：旧句「段内参考图 ≤9 / 每段素材预算 ≤9」与新句
# 「硬上限 4 张」可以同时留在同一份文档里，只查新词存在时旧口径静默存活，
# 读文档的人/代理仍会按 9 张行事（#437 复审 M1）。
_ACTIVE_RULE_DOCS = (
    "CONTEXT.md",
    "README.md",
    "PRODUCT.md",
    "docs/agents/workbench.md",
    "docs/research/2026-12-18-工作台八条验收路线流程.md",
    ".cursor/skills/verify-workbench/features/README.md",
    ".cursor/skills/verify-workbench/features/base-ref.md",
    ".cursor/skills/verify-workbench/features/director-r2v.md",
)

# 旧「每段 ≤9」口径的几种实际写法；官方 9 图外部容量契约措辞（≤9 图 + …）不命中，
# 两者不能混为一谈。
_STALE_NINE_LIMIT_PHRASES = (
    "段内参考图 ≤9",
    "段内参考图≤9",
    "每段素材预算 ≤9",
    "每段素材预算≤9",
    "每段参考图 ≤9",
    "每段参考图 ≤ 9",
    "每段预算 ≤9",
    "每段素材硬上限 9",
    "每段参考素材硬上限 9",
)


def test_active_docs_do_not_restate_the_old_nine_per_segment_limit():
    """#448 AC5 负向守卫：现行文档不得再把旧「每段 ≤9」当产品规则。"""
    for relative in _ACTIVE_RULE_DOCS:
        text = (_ROOT / relative).read_text(encoding="utf-8")
        for stale in _STALE_NINE_LIMIT_PHRASES:
            assert stale not in text, f"{relative} 仍残留旧上限口径：{stale}"


def test_research_summary_states_four_limit_and_external_nine_contract():
    """#448 AC5：研究汇总保留历史快照，但每处现行口径须写硬上限 4 与官方 9 外部契约。"""
    relative = "docs/research/2026-12-18-工作台八条验收路线流程.md"
    text = (_ROOT / relative).read_text(encoding="utf-8")
    for token in (
        "每段素材预算硬上限 4 张、更低目标推荐 2 张",
        "每段素材预算硬上限 4 张（推荐 2；",
        "r2v 素材来源改为段内子集（每段硬上限 4 张",
        "r2v 素材改为段内子集（每段硬上限 4 张",
        "官方 9 图仅外部容量契约",
        ASSET_PRIORITY_TEXT,
        "超限先舍道具",
    ):
        assert token in text, f"{relative} 缺现行素材口径：{token}"


def test_acceptance_recipes_carry_shared_material_rules():
    """#448 AC5：ref / r2v 验收配方与地图必须写清 4 张硬上限、优先级与外部 9 契约。"""
    features = _ROOT / ".cursor/skills/verify-workbench/features"
    expected_limit_token = {
        "base-ref.md": f"每段参考素材硬上限 **{SEGMENT_PICTURE_HARD_LIMIT} 张**",
        "director-r2v.md": f"每段参考素材硬上限 **{SEGMENT_PICTURE_HARD_LIMIT} 张**",
        "README.md": f"每段参考素材硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 张",
    }
    for name, limit_token in expected_limit_token.items():
        text = (features / name).read_text(encoding="utf-8")
        assert limit_token in text, f"{name} 缺每段硬上限 {SEGMENT_PICTURE_HARD_LIMIT} 口径"
        assert f"推荐 {SEGMENT_PICTURE_RECOMMENDED} 张" in text, name
        assert ASSET_PRIORITY_TEXT in text, name
        assert "先舍道具" in text, name
        assert "外部容量契约" in text, name
        assert "不是产品每段上限" in text, name
        assert "非必要不立" in text, name

def test_picture_kind_mapping_helper_is_the_single_normalization_point():
    """#437 复审：三处 picture→kind 映射共用一个 helper；空类别不进表、原号转 int。"""
    class _Item:
        def __init__(self, picture, kind):
            self.picture = picture
            self.kind = kind

    items = [
        _Item("2", "character"),
        _Item(3, "scene"),
        _Item(4, ""),      # 旧会话空类别：不能进表，否则把已有真类别盖空
        _Item(5, None),
        _Item(2, "prop"),  # 同号后写覆盖（与原内联推导式同语义）
    ]
    assert kinds_by_picture(items) == {2: "prop", 3: "scene"}
    assert normalize_kind_map({2: "character", 3: "", 4: None}) == {2: "character"}
    assert normalize_kind_map(None) == {}
    assert kind_label_suffix("character") == "（人物）"
    assert kind_label_suffix("prop") == "（道具）"
    assert kind_label_suffix("") == ""
    assert kind_label_suffix("unknown") == ""

