"""#459：会话存储、假管线与创建路由的路线判定迁移到能力描述符后的等价回归。

为什么需要这组守卫：
- 票面 AC5 要求活跃源码里不再保留裸路线 ``mode``／``director_mode`` 比较；只看
  人工 grep 抓不住 ``str(getattr(brief, "director_mode", "") or "") == "t2v"``
  这类嵌套写法，所以逐文件钉住；扫描判据统一用唯一真源
  ``scripts/route_mode_guard.py``（#464 复审收口，本文件不再自带第二份扫描器）。
- 迁移只换判据来源，不许换行为：ref 与导演台 r2v 的画布／画幅分流、素材台账与
  素材替换、各导演台模式的假管线产物、未知与非法组合的保守拦截都必须保持迁移前
  的既有结果。期望值取既有业务函数或规格字面量，不从能力表反算（避免同义反复）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import route_mode_guard as guard  # noqa: E402

from minimax_h3_prompt.brief_parser import Brief  # noqa: E402

SRC = ROOT / "src" / "minimax_h3_prompt"


def _file_bare_route_mode_comparisons(relative: str) -> list[str]:
    """用唯一 AST 守卫扫描单文件（#464 复审：不再在测试里复制扫描逻辑）。"""
    path = SRC / relative
    hits = guard.bare_route_mode_comparisons(path.read_text(encoding="utf-8"))
    return [f"{relative}:{lineno}（{expr}）" for lineno, expr in hits]


# ---- 逐文件静态守卫：判据本身由 scripts/route_mode_guard.py 与其自检覆盖 ----

def test_sessions_route_extraction_has_no_bare_route_mode_comparisons() -> None:
    """创建路由的路线判定必须走能力描述符；四条裸比较（#459 开工现场）要清零。"""
    assert _file_bare_route_mode_comparisons("api/routes/sessions.py") == []


# ---- 创建口等价回归：ref 与导演台 r2v 分流、入口校验仍拦截 ----

def _client(tmp_path: Path) -> TestClient:
    from minimax_h3_prompt.api.app import create_app
    from workbench_client import workbench_client

    return workbench_client(create_app(sessions_root=tmp_path))


def _pin_frame_model(monkeypatch, model: str = "qwen") -> None:
    from minimax_h3_prompt import image_config

    monkeypatch.setattr(image_config, "load_frame_image_model", lambda: model)


def _detail(client: TestClient, created: dict) -> dict:
    encoded = quote(created["session_id"], safe="")
    resp = client.get(f"/api/v1/sessions/{encoded}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_ref_create_routes_canvas_to_generation_family_and_injection_film_size(
    tmp_path: Path,
) -> None:
    """ref：高层 canvas 落生图家族画布（逐档同尺寸），成片尺寸走注入卡口径。"""
    from minimax_h3_prompt.generation import CANVAS_CHOICE_FAMILIES

    client = _client(tmp_path)
    created = client.post("/api/v1/sessions", json={
        "mode": "ref", "variant": "T2VA", "duration": 4.0,
        "plot": "雨夜旧信", "canvas": {"width": 1080, "height": 1920},
    })
    assert created.status_code == 201, created.text
    detail = _detail(client, created.json())

    brief = detail["brief"]
    assert brief["mode"] == "ref"
    assert brief["variant"] == "T2VA"
    assert brief["canvases"] == {
        family: [1080, 1920] for family in CANVAS_CHOICE_FAMILIES}
    assert detail["film_size"]["source"] == "video_output"


def test_director_r2v_create_routes_canvas_to_film_grid_and_film_aspect_size(
    tmp_path: Path, monkeypatch,
) -> None:
    """导演台 r2v：canvas 落对齐网格后的成片画幅，成片尺寸读 film_size_for。"""
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.director.film_canvas import (
        film_frame_canvases, film_size_for, snap_film_size)

    _pin_frame_model(monkeypatch, "qwen")
    client = _client(tmp_path)
    created = client.post("/api/v1/sessions", json={
        "mode": "director", "variant": "FL2VA", "duration": 4.0,
        "plot": "雨夜旧信", "director_mode": "r2v",
        "director_node_id": "node-r2v",
        "canvas": {"width": 1080, "height": 1920},
    })
    assert created.status_code == 201, created.text
    detail = _detail(client, created.json())

    brief = detail["brief"]
    expected_canvases = film_frame_canvases(
        snap_film_size(1080, 1920), "qwen")
    assert brief["mode"] == "director"
    assert brief["director_mode"] == "r2v"
    assert brief["director_node_id"] == "node-r2v"
    assert brief["director_continuity_mode"] == "guide"
    # 导演台 variant 服务端固定为 T2VA 占位（ADR 0024），请求里的 FL2VA 不起作用。
    assert brief["variant"] == "T2VA"
    assert brief["canvases"] == {
        family: list(size) for family, size in expected_canvases.items()}
    expected_film = film_size_for(Brief(
        mode="director", variant="T2VA", director_mode="r2v", duration=4.0,
        plot="雨夜旧信",
        canvases={family: tuple(size)
                  for family, size in brief["canvases"].items()}))
    assert expected_film is not None
    film = detail["film_size"]
    assert film["source"] == "film_aspect"
    assert (film["width"], film["height"]) == expected_film


_ILLEGAL_CREATE_BODIES = (
    ("unknown-route", {"mode": "v2v", "plot": "雨夜"}, 422, "director_mode_invalid"),
    ("uppercase-route", {"mode": "Director", "plot": "雨夜"}, 422,
     "director_mode_invalid"),
    ("unknown-director-mode", {
        "mode": "director", "plot": "雨夜", "director_mode": "v2v",
        "director_node_id": "node-42"}, 422, "director_mode_invalid"),
    ("director-missing-node", {
        "mode": "director", "plot": "雨夜", "director_mode": "t2v"}, 422,
     "director_param_missing"),
    ("base-with-director-mode", {
        "mode": "base", "plot": "雨夜", "director_mode": "t2v"}, 422,
     "director_param_missing"),
    ("ref-with-director-node", {
        "mode": "ref", "plot": "雨夜", "director_node_id": "node-42"}, 422,
     "director_param_missing"),
)


@pytest.mark.parametrize(("label", "body", "status", "code"),
                         _ILLEGAL_CREATE_BODIES,
                         ids=[case[0] for case in _ILLEGAL_CREATE_BODIES])
def test_create_entry_still_rejects_illegal_routes_and_parameters(
    tmp_path: Path, label: str, body: dict, status: int, code: str,
) -> None:
    """入口校验仍由既有校验函数拦截：非法组合稳定 422，且不留下半个会话。"""
    client = _client(tmp_path)
    resp = client.post("/api/v1/sessions", json=body)
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == code
    assert list(tmp_path.rglob("session-state.json")) == []


def test_create_ref_still_rejects_frame_chain_variant(tmp_path: Path) -> None:
    """ref 的帧链变体拒绝保留（ADR 0011）：262 之外不该被描述符分流放过。"""
    client = _client(tmp_path)
    resp = client.post("/api/v1/sessions", json={
        "mode": "ref", "variant": "FL2VA", "duration": 4.0, "plot": "雨夜旧信"})
    assert resp.status_code == 422, resp.text
    assert "variant" in resp.text.lower() or "变体" in resp.text
    assert list(tmp_path.rglob("session-state.json")) == []


def test_fake_pipeline_route_extraction_has_no_bare_route_mode_comparisons() -> None:
    """假管线的导演台 t2v 判定与 director_plan 分段分流不得再比裸 mode 字面量。"""
    assert _file_bare_route_mode_comparisons("api/fake_pipeline.py") == []


# ---- 假管线等价回归：stage1_state 产物与 director_plan 分段 ----

def _fake_brief(mode: str, variant: str, director_mode: str = ""):
    from minimax_h3_prompt.brief_parser import Brief

    return Brief(mode=mode, variant=variant, director_mode=director_mode,
                 duration=4.0, plot="雨夜旧信")


def _isolate_fake_asset_env(monkeypatch) -> None:
    """桩资产件数/漏件取默认（2 件），不受本机环境变量污染。"""
    monkeypatch.delenv("MINIMAX_FAKE_ASSET_COUNT", raising=False)
    monkeypatch.delenv("MINIMAX_FAKE_ASSET_DROP", raising=False)


_ALL_ROUTE_SHAPES = (
    ("base-t2va", "base", "T2VA", ""),
    ("base-i2va", "base", "I2VA", ""),
    ("base-fl2va", "base", "FL2VA", ""),
    ("ref", "ref", "T2VA", ""),
    ("director-t2v", "director", "T2VA", "t2v"),
    ("director-i2v", "director", "T2VA", "i2v"),
    ("director-fl2v", "director", "T2VA", "fl2v"),
    ("director-r2v", "director", "T2VA", "r2v"),
)


@pytest.mark.parametrize(("label", "mode", "variant", "director_mode"),
                         _ALL_ROUTE_SHAPES,
                         ids=[row[0] for row in _ALL_ROUTE_SHAPES])
def test_fake_pipeline_stage1_state_matches_route_shapes(
    monkeypatch, label: str, mode: str, variant: str, director_mode: str,
) -> None:
    """桩阶段 1 产物按既有路线形状：资产只给 ref/r2v、帧包与逐镜按变体分流。"""
    from minimax_h3_prompt.api import fake_pipeline
    from minimax_h3_prompt.kinds import ASSET_KIND_FIELDS, ASSET_MANIFEST_FIELDS

    _isolate_fake_asset_env(monkeypatch)
    state = fake_pipeline.stage1_state(
        _fake_brief(mode, variant, director_mode))

    has_assets = (mode, variant, director_mode) in (
        ("ref", "T2VA", ""), ("director", "T2VA", "r2v"))
    asset_keys = [family[0] for family in ASSET_KIND_FIELDS.values()]
    manifest_keys = list(ASSET_MANIFEST_FIELDS.values())
    if has_assets:
        character = state[ASSET_KIND_FIELDS["character"][0]]
        assert [row["name"] for row in character] == ["桩素材1", "桩素材2"]
        assert all(row["negative_prompt"] == "" for row in character)
        assert all(row["locked_features"] == ["米色风衣", "黑色长柄伞"]
                   for row in character)
        assert all("米色风衣" in row["positive_prompt"]
                   and "写实电影感（桩管线固定词）" in row["positive_prompt"]
                   for row in character)
        assert state[ASSET_KIND_FIELDS["prop"][0]] == []
        assert state[ASSET_KIND_FIELDS["scene"][0]] == []
        assert state[ASSET_MANIFEST_FIELDS["character"]] == ["桩素材1", "桩素材2"]
        assert state[ASSET_MANIFEST_FIELDS["prop"]] == []
        assert state[ASSET_MANIFEST_FIELDS["scene"]] == []
    else:
        assert not [key for key in (*asset_keys, *manifest_keys) if key in state]

    mainstream = (mode, variant, director_mode) != ("ref", "T2VA", "")
    if mainstream:
        assert [row["number"] for row in state["per_shot_prompts"]] == [1, 2]
        assert set(state["qc_reports"]) == {"pre", "post", "sequence"}
        if (mode, variant, director_mode) == ("base", "I2VA", ""):
            # 既有形状：逐镜词首行均为官方对齐行（现有归一器对每行写 [Shot 1]，
            # 属已知现状，本票只迁移判据来源，不顺手改行为）。
            for row in state["per_shot_prompts"]:
                assert row["prompt"].startswith(
                    "For the target video, at 0.00 seconds into the target video, "
                    "<Picture 1> (from [Shot 1]) is fully referenced.")
        elif (mode, variant, director_mode) == ("base", "T2VA", "") or mode == "base":
            # 非 I2VA 的 base 逐镜词不得带 I2VA 的官方对齐行（否则是锚归一错派）。
            assert all("For the target video, at 0.00 seconds" not in row["prompt"]
                       for row in state["per_shot_prompts"])
    else:
        assert "per_shot_prompts" not in state
        assert "qc_reports" not in state

    if (mode, variant, director_mode) == ("base", "I2VA", ""):
        assert len(state["shot_first_frame_bundles"]) == 2
        assert [row["number"] for row in state["shot_first_frame_bundles"]] == [1, 2]
        assert "fl2va_prompt_bundle" not in state
    elif (mode, variant, director_mode) == ("base", "FL2VA", ""):
        bundle = state["fl2va_prompt_bundle"]
        assert (len(bundle["first"]), len(bundle["last"])) == (1, 1)
        assert "shot_first_frame_bundles" not in state
    elif (mode, variant, director_mode) == ("director", "T2VA", "i2v"):
        bundle = state["fl2va_prompt_bundle"]
        assert (len(bundle["first"]), len(bundle["last"])) == (1, 0)
    elif (mode, variant, director_mode) == ("director", "T2VA", "fl2v"):
        bundle = state["fl2va_prompt_bundle"]
        assert (len(bundle["first"]), len(bundle["last"])) == (1, 1)
    else:
        assert "shot_first_frame_bundles" not in state
        assert "fl2va_prompt_bundle" not in state


def test_brief_block_exact_base_and_director_routes_match_legacy() -> None:
    """请求块按旧精确 mode 口径：未知路线与大小写拼错 fail closed、不向模型报路线事实。

    迁移首版曾按 ``post_stage1_flow == "base_complete"`` 填变体，未知模式和
    大写 REF 的兜底流也恰好是 base_complete，会把变体误送进请求（#464 复审）。
    """
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.graph.nodes import _brief_block

    base_l2va = _brief_block(Brief(mode="base", variant="L2VA"))
    assert "【变体】\nL2VA" in base_l2va
    for brief in (
        Brief(mode="mystery", variant="FL2VA", director_mode="t2v"),
        Brief(mode="REF", variant="I2VA"),
    ):
        text = _brief_block(brief)
        assert "【变体】" not in text
        assert "【导演台模式】" not in text
    director = _brief_block(
        Brief(mode="director", variant="FL2VA", director_mode="t2v"))
    assert "【导演台模式】\nt2v" in director
    assert "【变体】" not in director


def test_director_helpers_match_legacy_on_illegal_combinations(tmp_path, monkeypatch) -> None:
    """续跑上下文与参考工具在非法组合上继续按旧口径：看真实 brief，而非合成 mode。"""
    from types import SimpleNamespace

    from minimax_h3_prompt import agents as agents_module
    from minimax_h3_prompt.api import jobs
    from minimax_h3_prompt.brief_parser import Brief, RefItem
    from minimax_h3_prompt.ui import wizard_director

    refs = [RefItem(picture=1, name="红裙女孩", description="红裙")]
    for mode, variant, expected in (
        ("director", "I2VA", True),
        ("director", "FL2VA", True),
        ("base", "i2va", False),
        ("DIRECTOR", "T2VA", False),
    ):
        names = {tool.name for tool in agents_module._make_tools(
            refs, mode, 5.0, variant, "qa")}
        assert ("list_reference_assets" in names) is expected, (mode, variant)

    seen: list[str] = []

    def fake_facts(directory, mode):
        seen.append(mode)
        return wizard_director.DirectorStillFacts(
            ok=True, film_end=True, film_end_description="尾帧描述",
            start_frame=True, start_frame_description="首帧描述")

    monkeypatch.setattr(wizard_director, "prepare_director_still_facts", fake_facts)
    runner = SimpleNamespace(
        fake_pipeline=False,
        _director_ref_context=lambda *args, **kwargs: ((), None))
    # 旧判据 is_mainstream_brief(session.brief) 看的是 brief 自身的 mode；
    # ref 会话即便收到 t2v 模式参数也不得走主流支（当前合成 director brief 会误走）。
    session = SimpleNamespace(
        stage_state={},
        brief=Brief(mode="ref", variant="T2VA", director_mode="t2v"))
    context = jobs.JobRunner._director_resume_context(
        runner, tmp_path, session, "t2v", "[Shot 1] ...")
    assert seen == ["t2v"]
    assert (context.film_end_description, context.start_frame_description) == (
        "尾帧描述", "首帧描述")


@pytest.mark.parametrize(
    ("brief", "slot", "expected_exception"),
    [
        (Brief(mode="director", variant="FL2VA", director_mode="i2v"),
         "opening", "FrameInvalid"),
        (Brief(mode="director", variant="I2VA", director_mode="fl2v"),
         "opening", "FrameInvalid"),
        (Brief(mode="base", variant="T2VA", director_mode="i2v"),
         "opening", "ImageSwapUnsupported"),
        (Brief(mode="director", variant="FL2VA", director_mode="t2v"),
         "opening", "ImageSwapUnsupported"),
        (Brief(mode="director", variant="T2VA", director_mode="i2v"),
         "segment_tail", "ImageSwapUnsupported"),
    ],
    ids=[
        "director-fl2va-i2v-opening-allowed",
        "director-i2va-fl2v-opening-allowed",
        "base-stray-i2v-rejected",
        "director-t2v-opening-rejected",
        "i2v-tail-slot-rejected",
    ],
)
def test_image_swap_admission_matches_legacy_matrix(
    tmp_path, monkeypatch, brief, slot, expected_exception,
) -> None:
    """换图准入只看真实路线+模式字符串，不被非法 variant 的兜底描述符误拒放行。"""
    import asyncio
    from types import SimpleNamespace

    from minimax_h3_prompt.api import jobs
    from minimax_h3_prompt.director import planning

    directory = tmp_path / "swap"
    directory.mkdir(exist_ok=True)

    def missing_plan(_path):
        raise OSError("no plan yet")

    # 非法组合未必过的了会话读回校验；这里直接给闸门注入 loaded 夹具，只测准入。
    monkeypatch.setattr(
        jobs, "load_session",
        lambda _directory: SimpleNamespace(status=None, brief=brief))
    # 通过准入的两例应走到读段表（随后因缺 plan 报 FrameInvalid），证明首闸确已放行。
    monkeypatch.setattr(planning, "read_plan_json", missing_plan)
    runner = object.__new__(jobs.JobRunner)
    runner._locks = {}
    runner.store = SimpleNamespace(session_directory=lambda _sid: directory)
    expected_cls = getattr(jobs, expected_exception)
    with pytest.raises(expected_cls):
        asyncio.run(runner.replace_director_image(
            "session-1", slot=slot, asset_id="asset-1"))


_T2V_FLAG_CASES = (
    ("base-t2va", "base", "T2VA", "", False),
    ("base-i2va", "base", "I2VA", "", False),
    ("base-fl2va", "base", "FL2VA", "", False),
    ("ref", "ref", "T2VA", "", None),
    ("director-t2v", "director", "T2VA", "t2v", True),
    ("director-i2v", "director", "T2VA", "i2v", False),
    ("director-fl2v", "director", "T2VA", "fl2v", False),
    ("director-r2v", "director", "T2VA", "r2v", False),
    ("director-unknown-mode", "director", "T2VA", "v2v", False),
    # #464 复审等价修正：旧桩判据只看「是否主流面 + director_mode 精确 t2v」，
    # base 夹带 t2v 与未知路线夹带 t2v 都曾落 True（#456 首版行为严格等价约束）。
    ("base-stray-director-mode", "base", "T2VA", "t2v", True),
    ("director-nonstandard-variant-t2v", "director", "FL2VA", "t2v", True),
    ("unknown-route-stray-t2v", "mystery", "T2VA", "t2v", True),
    ("uppercase-ref-stray-t2v", "REF", "T2VA", "t2v", True),
    # 大小写拼错的导演台模式不走表内 t2v 行，旧严格字符串也不等。
    ("director-uppercase-t2v", "director", "T2VA", "T2V", False),
)


@pytest.mark.parametrize(("label", "mode", "variant", "director_mode", "expected"),
                         _T2V_FLAG_CASES,
                         ids=[row[0] for row in _T2V_FLAG_CASES])
def test_fake_pipeline_t2v_shape_fact_comes_from_route_capability(
    monkeypatch, label: str, mode: str, variant: str, director_mode: str,
    expected: bool | None,
) -> None:
    """t2v 段形状事实只在导演台 t2v 成立；未知/非法组合保守为 False，不崩。

    观测点：``qc_gates.entry_shape_inputs`` 是桩阶段 1 与真实图节点同一条派生口，
    用透传包装记录它收到的 ``director_t2v`` 布尔；非主流路线（ref）不调用该口。
    """
    from minimax_h3_prompt import qc_gates
    from minimax_h3_prompt.api import fake_pipeline

    _isolate_fake_asset_env(monkeypatch)
    seen: list[bool] = []
    real = qc_gates.entry_shape_inputs

    def spy(prompts, table="", *, total_duration_s=None, director_t2v=False):
        seen.append(director_t2v)
        return real(
            prompts, table, total_duration_s=total_duration_s,
            director_t2v=director_t2v)

    monkeypatch.setattr(qc_gates, "entry_shape_inputs", spy)
    fake_pipeline.stage1_state(_fake_brief(mode, variant, director_mode))

    if expected is None:
        assert seen == []
    else:
        assert seen == [expected], (
            f"{label}：entry_shape_inputs 收到的 director_t2v 应为 {expected}，"
            f"实际 {seen}")


_DIRECTOR_PLAN_CASES = (
    ("i2v-triple-above-24s", "i2v", 25.0, 321,
     (("opening", 0, 107, 107), ("hard_cut", 107, 107, 107),
      ("hard_cut", 214, 107, 107))),
    ("i2v-pair-above-10s", "i2v", 24.0, 214,
     (("opening", 0, 107, 107), ("hard_cut", 107, 107, 107))),
    ("i2v-short-single", "i2v", 4.0, None, (("opening", 0, None, None),)),
    ("fl2v-triple-above-10s", "fl2v", 14.0, 333,
     (("opening", 0, 107, 107), ("camera_cut", 107, 107, 107),
      ("ending", 214, 107, 119))),
    ("fl2v-exact-10s-single", "fl2v", 10.0, None, (("opening", 0, None, None),)),
    ("t2v-single", "t2v", 14.0, None, (("opening", 0, None, None),)),
    ("r2v-single", "r2v", 14.0, None, (("opening", 0, None, None),)),
    ("unknown-mode-single", "v2v", 14.0, None, (("opening", 0, None, None),)),
    ("empty-mode-single", "", 14.0, None, (("opening", 0, None, None),)),
)


@pytest.mark.parametrize(("label", "mode", "total_s", "total_frames", "segments"),
                         _DIRECTOR_PLAN_CASES,
                         ids=[row[0] for row in _DIRECTOR_PLAN_CASES])
def test_fake_director_plan_keeps_mode_branches_after_capability_lookup(
    label: str, mode: str, total_s: float, total_frames: int | None,
    segments: tuple,
) -> None:
    """桩规划仍按模式/时长分流：i2v 两/三段、fl2v 长片三段，其余单段不崩。"""
    from minimax_h3_prompt.api import fake_pipeline
    from minimax_h3_prompt.director.frames import give_images_for

    plan = fake_pipeline.director_plan(mode, total_s)
    assert plan.mode == mode
    assert len(plan.segments) == len(segments)
    for index, (seg_type, start, declared, export) in enumerate(segments, 1):
        actual = plan.segments[index - 1]
        assert actual.index == index
        assert actual.type == seg_type
        assert actual.start_frame == start
        if declared is None:
            assert actual.declared_frames == actual.export_frames
            assert actual.end_frame == start + actual.export_frames
        else:
            assert (actual.declared_frames, actual.export_frames) == (declared, export)
            assert actual.end_frame == start + export
        if mode in ("t2v", "i2v", "fl2v", "r2v"):
            assert actual.give_images == give_images_for(seg_type, mode)
        else:
            # 未知模式走能力表兜底行：不崩，给图槽保守归零。
            assert actual.give_images == ()
    if total_frames is not None:
        assert plan.total_frames == total_frames
        assert sum(seg.export_frames for seg in plan.segments) == total_frames
    else:
        assert plan.total_frames == plan.segments[0].export_frames
        assert plan.total_frames > 0


# ---- 工作台存储等价回归：ref 与导演台 r2v 的台账、替换、画幅与说明 ----

def test_workbench_store_route_extraction_has_no_bare_route_mode_comparisons() -> None:
    """工作台存储层的路线级判据不得保留裸 mode／director_mode 比较。"""
    assert _file_bare_route_mode_comparisons("workbench_store.py") == []


_LEDGER_ROUTE_CASES = (
    ("ref", {"mode": "ref", "variant": "T2VA", "duration": 4.0,
             "plot": "雨夜旧信"}),
    ("director-r2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                      "plot": "雨夜旧信", "director_mode": "r2v",
                      "director_node_id": "node-r2v"}),
)


def _png_bytes(seed: int) -> bytes:
    """魔数正确、内容各不相同的 PNG 载荷（与既有 HTTP 素材用例同口径）。"""
    return b"\x89PNG\r\n\x1a\n" + bytes([seed % 256]) * 4096


def _upload_asset(
    client: TestClient, session_id: str, payload: bytes, filename: str,
    *, name: str | None = None,
):
    files = {"file": (filename, payload, "image/png")}
    data = {} if name is None else {"name": name}
    return client.post(
        f"/api/v1/sessions/{session_id}/assets", files=files, data=data)


def _create_route_session(client: TestClient, body: dict) -> dict:
    created = client.post("/api/v1/sessions", json=body)
    assert created.status_code == 201, created.text
    return created.json()


@pytest.mark.parametrize(("label", "body"), _LEDGER_ROUTE_CASES,
                         ids=[row[0] for row in _LEDGER_ROUTE_CASES])
def test_ref_and_director_r2v_share_ledger_numbering_and_delete(
    tmp_path: Path, label: str, body: dict,
) -> None:
    """ref 与导演台 r2v 的语义名登记、同类编号、撤销重排完全同一口径。"""
    client = _client(tmp_path)
    created = _create_route_session(client, body)
    session_id = created["session_id"]

    first = _upload_asset(
        client, session_id, _png_bytes(1), "cat.png", name="橘猫")
    assert first.status_code == 201, first.text
    assert (first.json()["kind"], first.json()["number"]) == ("image", 1)
    second = _upload_asset(
        client, session_id, _png_bytes(2), "lamp.png", name="台灯")
    assert second.status_code == 201, second.text
    assert second.json()["number"] == 2

    detail = _detail(client, created)
    assert [(ref["number"], ref["name"], ref["kind"], ref["status"])
            for ref in detail["brief"]["refs"]] == [
        (1, "橘猫", "picture", "registered"),
        (2, "台灯", "picture", "registered"),
    ]
    duplicate = _upload_asset(
        client, session_id, _png_bytes(3), "cat-2.png", name="橘猫")
    assert duplicate.status_code == 422, duplicate.text
    assert duplicate.json()["code"] == "asset_name_invalid"

    deleted = client.delete(
        f"/api/v1/sessions/{session_id}/assets/{first.json()['asset_id']}")
    assert deleted.status_code == 204, deleted.text
    detail = _detail(client, created)
    assert [(ref["number"], ref["name"])
            for ref in detail["brief"]["refs"]] == [(1, "台灯")]
    missing = client.delete(
        f"/api/v1/sessions/{session_id}/assets/{first.json()['asset_id']}")
    assert missing.status_code == 404, missing.text
    assert missing.json()["code"] == "asset_not_found"


_NON_LEDGER_ROUTES = (
    ("base", {"mode": "base", "variant": "T2VA", "duration": 4.0,
              "plot": "雨夜旧信"}),
    ("director-t2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                      "plot": "雨夜旧信", "director_mode": "t2v",
                      "director_node_id": "node-1"}),
    ("director-i2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                      "plot": "雨夜旧信", "director_mode": "i2v",
                      "director_node_id": "node-1"}),
    ("director-fl2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                       "plot": "雨夜旧信", "director_mode": "fl2v",
                       "director_node_id": "node-1"}),
)


@pytest.mark.parametrize(("label", "body"), _NON_LEDGER_ROUTES,
                         ids=[row[0] for row in _NON_LEDGER_ROUTES])
def test_non_ledger_routes_keep_rejecting_semantic_uploads_and_deletes(
    tmp_path: Path, label: str, body: dict,
) -> None:
    """素材台账判断只对 ref 与导演台 r2v 生效：其余路线无台账、行为不变。"""
    client = _client(tmp_path)
    created = _create_route_session(client, body)
    session_id = created["session_id"]

    named = _upload_asset(
        client, session_id, _png_bytes(1), "cat.png", name="橘猫")
    assert named.status_code == 422, named.text
    assert named.json()["code"] == "asset_name_invalid"

    deleted = client.delete(
        f"/api/v1/sessions/{session_id}/assets/{session_id}/deadbeefdeadbeef")
    assert deleted.status_code == 409, deleted.text
    assert deleted.json()["code"] == "route_mismatch"


@pytest.mark.parametrize(("label", "body"), _LEDGER_ROUTE_CASES,
                         ids=[row[0] for row in _LEDGER_ROUTE_CASES])
def test_ref_and_director_r2v_replace_asset_preserves_ledger_alignment(
    tmp_path: Path, label: str, body: dict,
) -> None:
    """ref 与 r2v 的同号替换都只改一行正本：编号/语义名/状态/轮次/另一行不变。"""
    import hashlib

    from minimax_h3_prompt.session_store import load_session
    from minimax_h3_prompt.workbench_store import (
        AssetImageInvalid, AssetNotFound)

    client = _client(tmp_path)
    created = _create_route_session(client, body)
    session_id = created["session_id"]
    cat = _upload_asset(
        client, session_id, _png_bytes(1), "cat.png", name="橘猫").json()
    _upload_asset(
        client, session_id, _png_bytes(2), "lamp.png", name="台灯")

    store = client.app.state.session_store
    # 固化非默认状态，证明替换保留的是行内既有事实，而不是重建成默认上传行。
    store.mutate(session_id, lambda detail: {"asset_ledger": [
        ({**entry, "status": "passed"} if entry["number"] == 1 else entry)
        for entry in detail.asset_ledger_snapshot()]})
    directory = tmp_path / Path(session_id)
    before = {row["number"]: dict(row)
              for row in load_session(directory).asset_ledger}
    assert before[1]["status"] == "passed"
    assert before[1]["round"] == 0

    replacement = _upload_asset(
        client, session_id, _png_bytes(77), "cat-new.png").json()
    new_sha256 = hashlib.sha256(_png_bytes(77)).hexdigest()
    ledger = store.replace_asset(
        session_id, cat["asset_id"],
        new_asset_id=replacement["asset_id"], new_sha256=new_sha256)

    row = next(item for item in ledger if item["number"] == 1)
    assert row["asset_id"] == replacement["asset_id"]
    assert row["sha256"] == new_sha256
    assert (row["name"], row["kind"], row["status"], row["round"]) == (
        "橘猫", "picture", "passed", 0)
    assert next(item for item in ledger if item["number"] == 2) == before[2]
    stored = {item["number"]: item
              for item in load_session(directory).asset_ledger}
    assert stored[1]["asset_id"] == replacement["asset_id"]
    assert store.resolve_asset_media(cat["asset_id"]).path.is_file()

    with pytest.raises(AssetNotFound):
        store.replace_asset(
            session_id, f"{session_id}/{'0' * 16}",
            new_asset_id=replacement["asset_id"], new_sha256=new_sha256)
    with pytest.raises(AssetImageInvalid):
        store.replace_asset(
            session_id, cat["asset_id"],
            new_asset_id="other-session/0123456789abcdef",
            new_sha256=new_sha256)


@pytest.mark.parametrize(("label", "body", "expected_source"),
                         (*[(label, body, "video_output")
                            for label, body in _LEDGER_ROUTE_CASES[:1]],
                          *[(label, body, "film_aspect")
                            for label, body in _LEDGER_ROUTE_CASES[1:]]),
                         ids=[row[0] for row in _LEDGER_ROUTE_CASES])
def test_ref_and_director_r2v_film_size_branch_is_route_specific(
    tmp_path: Path, monkeypatch, label: str, body: dict, expected_source: str,
) -> None:
    """同一画布下 ref 走注入卡口径、导演台 r2v 走成片画幅口径，互不串线。"""
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.director.film_canvas import film_size_for
    from minimax_h3_prompt.injection_card import resolve_video_output

    _pin_frame_model(monkeypatch, "qwen")
    client = _client(tmp_path)
    created = _create_route_session(
        client, {**body, "canvas": {"width": 1080, "height": 1920}})
    detail = _detail(client, created)

    film = detail["film_size"]
    assert film["source"] == expected_source
    canvases = {family: tuple(size)
                for family, size in detail["brief"]["canvases"].items()}
    if expected_source == "video_output":
        derivation = resolve_video_output(None, canvases)
        assert (film["width"], film["height"]) == derivation.params.size
        assert film["canvas"] == (
            list(derivation.canvas) if derivation.canvas else None)
    else:
        expected = film_size_for(Brief(
            mode="director", variant="T2VA", director_mode="r2v",
            duration=4.0, plot="雨夜旧信", canvases=canvases))
        assert expected is not None
        assert (film["width"], film["height"]) == expected


_DIRECTOR_NOTES_ROUTES = (
    ("base", {"mode": "base", "variant": "T2VA", "duration": 4.0,
              "plot": "雨夜旧信"}, False),
    ("ref", {"mode": "ref", "variant": "T2VA", "duration": 4.0,
             "plot": "雨夜旧信"}, False),
    ("director-t2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                      "plot": "雨夜旧信", "director_mode": "t2v",
                      "director_node_id": "node-1"}, True),
    ("director-r2v", {"mode": "director", "variant": "T2VA", "duration": 4.0,
                      "plot": "雨夜旧信", "director_mode": "r2v",
                      "director_node_id": "node-r2v"}, True),
)


@pytest.mark.parametrize(("label", "body", "expects_notes"),
                         _DIRECTOR_NOTES_ROUTES,
                         ids=[row[0] for row in _DIRECTOR_NOTES_ROUTES])
def test_director_notes_only_appear_on_director_routes(
    tmp_path: Path, monkeypatch, label: str, body: dict, expects_notes: bool,
) -> None:
    """详情里的导演台总长说明只对导演台路线派生；ref／base 即使盘上有 plan.json 也不显示。"""
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
    from minimax_h3_prompt.director.planning import plan_path, write_plan_json

    _pin_frame_model(monkeypatch, "qwen")
    client = _client(tmp_path)
    created = _create_route_session(client, body)
    directory = tmp_path / Path(created["session_id"])
    write_plan_json(plan_path(directory), DirectorPlan(
        mode="t2v", total_frames=90, segments=(
            DirectorSegment(
                index=1, type="opening", guided=False, start_frame=0,
                end_frame=90, declared_frames=90, export_frames=90,
                summary="", end_hook="人物走进门廊", give_images=()),
        )))

    notes = _detail(client, created)["director_notes"]
    if expects_notes:
        assert notes, f"{label}：导演台路线应显示总长说明"
        assert any("目标" in note for note in notes)
    else:
        assert notes == []


# ---- 会话存储等价回归：资产提示词过滤与导演台参数校验 ----

def test_session_store_route_extraction_has_no_bare_route_mode_comparisons() -> None:
    """会话存储层的路线判据不得保留裸 mode／director_mode 比较。"""
    assert _file_bare_route_mode_comparisons("session_store.py") == []


_SESSION_ROUTE_SHAPES = (
    ("base-t2va", "base", "T2VA", "", False),
    ("base-i2va", "base", "I2VA", "", False),
    ("ref", "ref", "T2VA", "", True),
    ("director-t2v", "director", "T2VA", "t2v", False),
    ("director-i2v", "director", "T2VA", "i2v", False),
    ("director-fl2v", "director", "T2VA", "fl2v", False),
    ("director-r2v", "director", "T2VA", "r2v", True),
)


@pytest.mark.parametrize(("label", "mode", "variant", "director_mode", "keeps_assets"),
                         _SESSION_ROUTE_SHAPES,
                         ids=[row[0] for row in _SESSION_ROUTE_SHAPES])
def test_session_store_keeps_asset_keys_only_on_ledger_routes(
    tmp_path: Path, label: str, mode: str, variant: str, director_mode: str,
    keeps_assets: bool,
) -> None:
    """会话读回按路线过滤资产三键与设计清单：只有 ref 与导演台 r2v 保留。"""
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.kinds import (
        ASSET_MANIFEST_FIELDS, ASSET_MANIFEST_KEYS, ASSET_PROMPT_KEYS)
    from minimax_h3_prompt.session_store import load_session, save_session

    brief = Brief(
        mode=mode, variant=variant, director_mode=director_mode,
        duration=4.0, plot="雨夜旧信")
    state = {
        "shot_table": "[Shot 1] 深夜空店内……",
        ASSET_PROMPT_KEYS[0]: [
            {"name": "店员", "positive_prompt": "年轻男性店员，白衬衫"}],
        ASSET_PROMPT_KEYS[1]: [],
        ASSET_PROMPT_KEYS[2]: [],
        ASSET_MANIFEST_FIELDS["character"]: ["店员"],
        ASSET_MANIFEST_FIELDS["prop"]: [],
        ASSET_MANIFEST_FIELDS["scene"]: [],
        "asset_proofreads": {"店员": {"status": "passed"}},
    }
    generation_dir = tmp_path / f"GEN-{label}"
    save_session(generation_dir, brief, state)

    loaded = load_session(generation_dir)
    assert loaded is not None
    if keeps_assets:
        assert set(ASSET_PROMPT_KEYS) <= loaded.stage_state.keys()
        assert set(ASSET_MANIFEST_KEYS) <= loaded.stage_state.keys()
        assert loaded.stage_state[ASSET_PROMPT_KEYS[0]] == state[ASSET_PROMPT_KEYS[0]]
        assert loaded.stage_state[ASSET_MANIFEST_FIELDS["character"]] == ["店员"]
        assert loaded.stage_state["asset_proofreads"] == state["asset_proofreads"]
    else:
        assert not [key for key in (*ASSET_PROMPT_KEYS, *ASSET_MANIFEST_KEYS)
                    if key in loaded.stage_state]
    assert loaded.stage_state["shot_table"] == state["shot_table"]


def test_session_store_director_pack_settings_roundtrip_and_validation_unchanged(
    tmp_path: Path,
) -> None:
    """导演台识别改读能力描述符后：合法值往返、非法组合仍按原校验大声报错。"""
    from minimax_h3_prompt.brief_parser import Brief, UserInputError
    from minimax_h3_prompt.session_store import load_session, save_session

    valid = Brief(
        mode="director", variant="T2VA", director_mode="r2v",
        director_node_id="node-r2v", director_cache_name="雨夜",
        director_continuity_mode="guide", duration=4.0, plot="雨夜旧信")
    save_session(tmp_path / "GEN-valid", valid, {})
    loaded = load_session(tmp_path / "GEN-valid")
    assert loaded is not None
    assert (loaded.brief.mode, loaded.brief.director_mode) == ("director", "r2v")
    assert (loaded.brief.director_node_id, loaded.brief.director_cache_name,
            loaded.brief.director_continuity_mode) == ("node-r2v", "雨夜", "guide")

    # 非导演台（base／ref）夹带导演台打包参数：保持原有的严格拒绝。
    for index, mode in enumerate(("base", "ref"), 1):
        bad_non_director = Brief(
            mode=mode, variant="T2VA", director_node_id="42",
            duration=4.0, plot="雨夜旧信")
        path = tmp_path / f"GEN-non-director-{index}"
        save_session(path, bad_non_director, {})
        with pytest.raises(ValueError, match="director_node_id"):
            load_session(path)

    # 导演台未知模式仍旧入口校验拦截（不静默扶正/回落）。
    unknown = Brief(mode="director", variant="T2VA", director_mode="v2v",
                    director_node_id="42", duration=4.0, plot="雨夜旧信")
    save_session(tmp_path / "GEN-unknown-mode", unknown, {})
    with pytest.raises(UserInputError, match="导演台模式无效"):
        load_session(tmp_path / "GEN-unknown-mode")

    # 非导演台夹带 director_mode：保持拒绝，不被误当成导演台。
    stray = Brief(mode="base", variant="T2VA", director_mode="t2v",
                  duration=4.0, plot="雨夜旧信")
    save_session(tmp_path / "GEN-stray", stray, {})
    with pytest.raises(ValueError, match="director_mode"):
        load_session(tmp_path / "GEN-stray")

    # 未知路线值仍由入口校验拦截。
    unknown_route = Brief(mode="v2v", variant="T2VA", duration=4.0, plot="雨夜旧信")
    save_session(tmp_path / "GEN-unknown-route", unknown_route, {})
    with pytest.raises(UserInputError, match="路线无效"):
        load_session(tmp_path / "GEN-unknown-route")



