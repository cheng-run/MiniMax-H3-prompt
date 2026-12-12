"""打包时段缓存三字段核验（#396 / spec #394 缺陷二）：插件 meta 与本片段表对不上就整套硬删。

判据只测外部行为（spec Testing Decisions）：缓存文件在不在、删除留痕在不在、
简报文案点没点名。不测内部调用顺序。真实插件 meta 样本（2026-12-11 本机
``365/seg_0000.meta.json``）：``prompt/start/end`` 三键与本仓段表的**声明坐标**
同口径——插件 ``_gen_segment_ranges`` 按声明帧累加，导出坐标（本仓
``start_frame/end_frame``）会系统性差 12 帧/段。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from minimax_h3_prompt.director import cache as cache_module
from minimax_h3_prompt.director.cache_verify import (
    CacheVerification,
    declared_range,
    expected_identity,
    load_segment_meta,
    verify_segment_cache,
)
from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.workbench_store import SEGMENT_STATUS_PASSED


def _segment(index: int, *, declared: int, export: int) -> DirectorSegment:
    return DirectorSegment(
        index=index, type="opening" if index == 1 else "continuation",
        guided=index > 1, start_frame=0, end_frame=export,
        declared_frames=declared, export_frames=export,
        summary="", end_hook="", give_images=())


def _plan() -> DirectorPlan:
    # 第 1 段声明 129 / 导出 141（引导段导出 = 声明 + 12）：插件 start/end 用声明坐标累计。
    return DirectorPlan(mode="t2v", total_frames=265, segments=(
        _segment(1, declared=129, export=141),
        _segment(2, declared=124, export=124),
    ))


def _write_meta(cache_directory: Path, segment: int, *, prompt: str,
                start: int, end: int, index: int | None = None) -> Path:
    cache_directory.mkdir(parents=True, exist_ok=True)
    path = cache_directory / f"seg_{segment - 1:04d}.meta.json"
    path.write_text(json.dumps({
        "index": (segment - 1) if index is None else index,
        "start": start, "end": end, "prompt": prompt,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _expected_meta(directory: Path, plan: DirectorPlan, segment: int) -> dict:
    return expected_identity(directory, plan, segment)


def test_declared_range_uses_declared_coordinates():
    """插件 start/end 是声明坐标累计；用导出坐标比对会把每段都判错位（#396）。"""
    plan = _plan()
    assert declared_range(plan, 1) == (0, 129)
    assert declared_range(plan, 2) == (129, 253)


@pytest.mark.parametrize("perturb", ["prompt", "start", "end"])
def test_each_field_disturbance_is_deleted(tmp_path, perturb):
    """三字段各一例扰动（改一字 / 挪一帧）都判「不属于本片」并整套硬删。"""
    plan = _plan()
    directory = tmp_path / "session"
    segment_path(directory, 1).parent.mkdir(parents=True)
    segment_path(directory, 1).write_text("本段提示词正文\n", encoding="utf-8")
    cache_directory = tmp_path / "comfy" / cache_module.CACHE_ROOT_DIRNAME / "365"
    base = _expected_meta(directory, plan, 1)
    meta = dict(base)
    if perturb == "prompt":
        meta["prompt"] = meta["prompt"][:-1] + "X"
    elif perturb == "start":
        meta["start"] = meta["start"] + 1
    else:
        meta["end"] = meta["end"] + 1
    meta_path = _write_meta(cache_directory, 1, prompt=str(meta["prompt"]),
                            start=int(meta["start"]), end=int(meta["end"]))
    frames = cache_module.frames_path(cache_directory, 1)
    frames.write_bytes(b"frames")
    verdict = verify_segment_cache(
        directory, plan, cache_directory=cache_directory,
        passed_segments=frozenset())
    assert verdict.deleted_segments == (1,)
    assert [d.segment for d in verdict.deletions] == [1]
    assert perturb in verdict.deletions[0].mismatched_fields
    assert not meta_path.exists() and not frames.exists()


def test_clean_disk_deletes_nothing(tmp_path):
    """无残留的正常盘面：一个文件不删，删除清单为空。"""
    plan = _plan()
    directory = tmp_path / "session"
    segment_path(directory, 1).parent.mkdir(parents=True)
    segment_path(directory, 1).write_text("本段提示词正文\n", encoding="utf-8")
    cache_directory = tmp_path / "comfy" / cache_module.CACHE_ROOT_DIRNAME / "365"
    base = _expected_meta(directory, plan, 1)
    meta_path = _write_meta(cache_directory, 1, prompt=str(base["prompt"]),
                            start=int(base["start"]), end=int(base["end"]))
    verdict = verify_segment_cache(
        directory, plan, cache_directory=cache_directory,
        passed_segments=frozenset())
    assert verdict == CacheVerification(checked=True, deletions=())
    assert meta_path.is_file()


def test_passed_segment_is_never_verified_or_deleted(tmp_path):
    """已通过段不核验：三字段全错位也不删（成片证据已交回，#396）。"""
    plan = _plan()
    directory = tmp_path / "session"
    segment_path(directory, 1).parent.mkdir(parents=True)
    segment_path(directory, 1).write_text("本段提示词正文\n", encoding="utf-8")
    cache_directory = tmp_path / "comfy" / cache_module.CACHE_ROOT_DIRNAME / "365"
    meta_path = _write_meta(cache_directory, 1, prompt="异片残留词",
                            start=999, end=1999)
    verdict = verify_segment_cache(
        directory, plan, cache_directory=cache_directory,
        passed_segments=frozenset({1}))
    assert verdict.deleted_segments == ()
    assert meta_path.is_file()


def test_missing_cache_root_is_reported_not_silent(tmp_path):
    """定位不到缓存根：checked=False 明写未核验，不报错、不删。"""
    verdict = verify_segment_cache(
        tmp_path, _plan(), cache_directory=None, passed_segments=frozenset())
    assert verdict.checked is False
    assert verdict.deleted_segments == ()


def test_missing_meta_is_not_a_mismatch(tmp_path):
    """没跑过生成、没有 meta：不是残留，不删、不报错。"""
    cache_directory = tmp_path / "comfy" / cache_module.CACHE_ROOT_DIRNAME / "365"
    cache_directory.mkdir(parents=True)
    verdict = verify_segment_cache(
        tmp_path, _plan(), cache_directory=cache_directory,
        passed_segments=frozenset())
    assert verdict.checked is True
    assert verdict.deleted_segments == ()


def test_corrupt_meta_is_treated_as_foreign(tmp_path):
    """meta 读不出（截断/坏 JSON）：无法证明属于本片，按不属于本片整套删并留痕。"""
    plan = _plan()
    directory = tmp_path / "session"
    segment_path(directory, 1).parent.mkdir(parents=True)
    segment_path(directory, 1).write_text("本段提示词正文\n", encoding="utf-8")
    cache_directory = tmp_path / "comfy" / cache_module.CACHE_ROOT_DIRNAME / "365"
    cache_directory.mkdir(parents=True)
    meta_path = cache_directory / "seg_0000.meta.json"
    meta_path.write_text("{坏掉的 json", encoding="utf-8")
    verdict = verify_segment_cache(
        directory, plan, cache_directory=cache_directory,
        passed_segments=frozenset())
    assert verdict.deleted_segments == (1,)
    assert verdict.deletions[0].reason == "段缓存元数据无法读取"
    assert not meta_path.exists()


def test_load_segment_meta_absent_returns_none(tmp_path):
    assert load_segment_meta(tmp_path, 1) is None


def test_passed_status_constant_is_the_segment_row_source():
    """已通过段的口径常量仍是快照那一套（防核验件自创状态名）。"""
    assert SEGMENT_STATUS_PASSED == "passed"
