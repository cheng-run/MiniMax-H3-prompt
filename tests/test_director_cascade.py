"""级联重跑（issue #106，设计 §3.8）：删该段整套缓存、作废下游通过行、回到第 N 段重跑。

三个缝（写断言前先定，别的都不测）：

1. ``director/cache.py`` 的 ``segment_cache_files`` / ``delete_segment_cache``
   ——「一段的缓存到底有哪几个文件、删哪几个」。清单真源是插件勘察
   （``docs/research/2026-10-29-director-插件原生格式.md`` §5.1 磁盘布局全表）。
2. ``director/cascade.py`` 的 ``cascade_rerun`` / ``render_cascade_notice``
   ——「作废谁、删谁、前 N-1 段不动」与两条路径（重跑／改词）的出站措辞。
3. ``ui/wizard._run_director_segment_handoff`` 的首尾两问——用户能看见、能答，
   答了真的回到第 N 段（入口口径＝2026-10-29 用户裁定：陪跑首尾各问一次）。

**绝不读真实 ComfyUI 目录**：缓存全部在 ``tmp_path`` 里现造，**空文件即可**——本票的
删除逻辑不看内容；数帧与判定是 #105 的用例在管（``tests/test_director_companion.py``）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from minimax_h3_prompt.director import cache as director_cache

# 插件 ``seg_{idx:04d}`` 之后的全部后缀（勘察 §5.1）。**手写**而不是从被测模块抄：
# 从被测模块抄一份，删错清单也能通过（本仓「守卫形态要从常量派生」的反面）。
_FINAL_SUFFIXES = (
    ".frames.mkv", ".pt", ".meta.json", ".av.pt", ".audio.pt", ".handoff.json",
)
_FIRST_PASS_SUFFIXES = tuple(f".pre{suffix}" for suffix in _FINAL_SUFFIXES) + (".pre.low.pt",)


def _plant_segment(cache_directory: Path, segment: int) -> list[Path]:
    """按插件磁盘布局把**一段的全部**副产物造出来（0 基文件名，空文件）。"""
    cache_directory.mkdir(parents=True, exist_ok=True)
    stem = f"seg_{segment - 1:04d}"
    paths = [cache_directory / f"{stem}{suffix}"
             for suffix in _FINAL_SUFFIXES + _FIRST_PASS_SUFFIXES]
    for path in paths:
        path.write_bytes(b"")
    return paths


# ---------------------------------------------------------------------------
# 删除原语（cache.py）
# ---------------------------------------------------------------------------

def test_segment_cache_files_is_the_plugin_layout(tmp_path):
    """清单＝勘察 §5.1 全表：6 个终稿副产物 ＋ 6 个一采副产物（含 ``.pre.low.pt``）。

    一采那一整套必须在内：插件的 ``confirm_first_pass`` 命中一采缓存就跳过一采只跑
    二采（票面「一采为什么必删」），留着它等于让重跑复用改段之前的采样条件。
    """
    names = {path.name for path in director_cache.segment_cache_files(tmp_path, 1)}
    assert names == {f"seg_0000{suffix}" for suffix in _FINAL_SUFFIXES + _FIRST_PASS_SUFFIXES}
    assert len(names) == 13


def test_cache_file_list_derives_from_the_suffix_constants(tmp_path, monkeypatch):
    """变异检验：改掉后缀常量，清单必须跟着变（写死的字符串咬不住插件改版）。"""
    monkeypatch.setattr(director_cache, "FRAMES_SUFFIX", ".zzz.mkv")
    monkeypatch.setattr(director_cache, "RAW_FRAMES_SUFFIX", ".zzz.pt")

    names = {path.name for path in director_cache.segment_cache_files(tmp_path, 1)}

    assert {"seg_0000.zzz.mkv", "seg_0000.zzz.pt",
            "seg_0000.pre.zzz.mkv", "seg_0000.pre.zzz.pt"} <= names
    assert not {"seg_0000.frames.mkv", "seg_0000.pt"} & names


def test_delete_segment_cache_removes_every_artifact_of_that_segment(tmp_path):
    """删掉该段整套副产物，并**如实**返回删了哪些（调用方要拿它出站）。"""
    planted = _plant_segment(tmp_path, 3)

    deleted = director_cache.delete_segment_cache(tmp_path, 3)

    assert sorted(path.name for path in deleted) == sorted(path.name for path in planted)
    assert all(path.name.startswith("seg_0002") for path in deleted), "0 基文件名"
    assert all(not path.exists() for path in planted)


def test_delete_segment_cache_leaves_other_segments_alone(tmp_path):
    """只删第 N 段：同目录里别的段还在用（设计 §3.5「不删整个缓存目录」）。"""
    keep = _plant_segment(tmp_path, 1) + _plant_segment(tmp_path, 2) + _plant_segment(tmp_path, 4)
    neighbour = tmp_path / "notes.txt"
    neighbour.write_text("用户自己的东西", encoding="utf-8")

    director_cache.delete_segment_cache(tmp_path, 3)

    assert all(path.exists() for path in keep)
    assert neighbour.exists()


def test_delete_segment_cache_is_idempotent(tmp_path):
    """级联会对整条下游重复执行：文件本来就不在不算错，也不虚报删除。"""
    _plant_segment(tmp_path, 2)

    assert len(director_cache.delete_segment_cache(tmp_path, 2)) == 13
    assert director_cache.delete_segment_cache(tmp_path, 2) == ()


def test_delete_segment_cache_rejects_a_bad_segment_number(tmp_path):
    """段号必须是 1 起的整数：0 会让文件名变成 ``seg_-001``，字符串则谁也说不清。"""
    for bad in (0, -1, True, "3"):
        with pytest.raises(ValueError, match="段号"):
            director_cache.delete_segment_cache(tmp_path, bad)


def test_delete_segment_cache_refuses_a_path_that_escapes_the_cache_directory(tmp_path):
    """越界**报错且一个都不删**：缓存目录来自用户配置，不许在目录外动手。

    越界的现实形态是「目录里有个指向别处的链接」（用户自己或插件留下的），所以这里
    用符号链接造现场；本机建不了链接就跳过，而不是让守卫测试默默什么都不测。
    """
    cache_directory = tmp_path / "cache"
    planted = _plant_segment(cache_directory, 1)
    outside = tmp_path / "precious.mkv"
    outside.write_bytes(b"must-not-be-touched")
    link = cache_directory / "seg_0000.frames.mkv"
    link.unlink()
    try:
        link.symlink_to(outside)
    except OSError as exc:  # 没开开发者模式的 Windows：跳过并写明原因
        pytest.skip(f"本机建不了符号链接：{exc}")

    with pytest.raises(ValueError, match="缓存目录"):
        director_cache.delete_segment_cache(cache_directory, 1)

    assert outside.read_bytes() == b"must-not-be-touched"
    assert all(path.exists() for path in planted if path != link), "报错就不许删到一半"


# ---------------------------------------------------------------------------
# 级联编排（cascade.py，设计 §3.8）
# ---------------------------------------------------------------------------

def _record_pass(directory: Path, cache_directory: Path, segment: int) -> Path:
    """把某段记成「已通过」（#112 的通过行），缓存与视频各用一份真文件当凭据。

    通过行要给视频与缓存各算一次 SHA256，所以两者都必须是真文件；本票不比对摘要，
    只要行写得进去。**已有帧文件时不覆盖**：陪跑用例里那张是能真数帧/真取末帧的
    FFV1，盖掉它，级联之后的「重新导出起点画面」就读不到文件了。
    """
    from minimax_h3_prompt.director import ledger

    path = director_cache.frames_path(cache_directory, segment)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_bytes(f"segment-{segment}".encode())
    # 扩展名用 .mkv：#114 起逐段起点画面要从这条视频真剥一帧，ffmpeg 不肯把 FFV1
    # 写进 .mp4 容器；需要真视频的用例会把这里的占位字节覆盖成 FFV1。
    film = cache_directory / f"film-{segment}.mkv"
    if not film.is_file():
        film.write_bytes(f"film-{segment}".encode())
    ledger.log_director_output(
        directory, segment=segment, start_frame=0, end_frame=100,
        declared_frames=100, export_frames=100, actual_frames=100,
        video_path=film, cache_path=path)
    return path


def _passed_five(tmp_path: Path) -> tuple[Path, Path]:
    """五段全部通过（各段全套副产物 ＋ 通过行），返回 (会话目录, 缓存目录)。"""
    directory = tmp_path / "GEN001"
    cache_directory = tmp_path / "cache"
    for segment in range(1, 6):
        _plant_segment(cache_directory, segment)
        _record_pass(directory, cache_directory, segment)
    return directory, cache_directory


def test_cascade_invalidates_the_target_segment_and_everything_after(tmp_path):
    """改第 3 段 → 第 3、4、5 段通过行作废、缓存删光（票面 AC1/AC2）。

    第 3 段自己也在内：票面设计写的是「第 N+1..」，但只作废下游等于让用户的
    「重跑第 3 段」被账上的通过行静默吞掉——重跑什么都不会发生。
    """
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)

    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert result.invalidated == (3, 4, 5)
    assert sorted(ledger.passed_director_rows(directory)) == [1, 2]
    for segment in (3, 4, 5):
        assert not any(path.exists() for path in director_cache.segment_cache_files(
            cache_directory, segment))
    invalidates = [row["segment"] for row in ledger.read_director_rows(directory)
                   if row["event"] == "invalidate"]
    assert invalidates == [3, 4, 5]
    assert len(result.deleted) == 3 * 13


def test_cascade_leaves_the_earlier_segments_untouched(tmp_path):
    """AC4：「不改动第 1、2 段的缓存」——一个文件都不许少，一行都不许加。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    untouched = [path for segment in (1, 2)
                 for path in director_cache.segment_cache_files(cache_directory, segment)]
    rows_before = [row for row in ledger.read_director_rows(directory)
                   if row["segment"] in (1, 2)]

    cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert all(path.is_file() for path in untouched), "前 2 段的缓存被误删"
    assert [row for row in ledger.read_director_rows(directory)
            if row["segment"] in (1, 2)] == rows_before


def test_cascade_refuses_a_segment_outside_the_plan(tmp_path):
    """越界段号报错且什么都不做：删到段表之外或整条段表都是事故。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)

    for bad in (0, -1, 6, True, "3"):
        with pytest.raises(ValueError, match="段号"):
            cascade.cascade_rerun(
                directory, from_segment=bad, total_segments=5,
                cache_directory=cache_directory)

    assert sorted(ledger.passed_director_rows(directory)) == [1, 2, 3, 4, 5]
    assert all(path.is_file() for segment in range(1, 6)
               for path in director_cache.segment_cache_files(cache_directory, segment))


def test_cascade_does_not_invalidate_segments_that_never_passed(tmp_path):
    """下游没跑过的段不凭空长作废行：账上的每一行都要对应一次真实发生的通过。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory = tmp_path / "GEN001"
    cache_directory = tmp_path / "cache"
    _plant_segment(cache_directory, 1)
    _record_pass(directory, cache_directory, 1)

    result = cascade.cascade_rerun(
        directory, from_segment=2, total_segments=4, cache_directory=cache_directory)

    assert result.invalidated == ()
    assert ledger.read_director_rows(directory) == [
        row for row in ledger.read_director_rows(directory) if row["event"] == "output"]


def test_cascade_is_idempotent_when_the_cache_is_already_gone(tmp_path):
    """缓存已被删过一次时再级联不报错：级联会随「再改一段」反复执行。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)

    first = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)
    second = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert first.deleted and second.deleted == ()
    assert second.invalidated == ()  # 第二次没有「现在算通过」的段可作废


def test_cascade_notice_spells_out_the_two_rerun_paths(tmp_path):
    """两条路径都必须能走通、且出站说清差别（票面 AC3）。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)
    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    notice = cascade.render_cascade_notice(result)

    # 不改词：直接回导演台重跑，不需要重新打包；跑完在陪跑里贴本段成片视频路径。
    assert "不改词" in notice and "runSelection" in notice
    assert "在陪跑里贴本段成片视频路径" in notice
    # 改词：导演台 UI 里改，或陪跑里输入 e（#113 落地；这里只验指路文案）。
    assert "改词" in notice and "导演台 UI" in notice and "输入 e" in notice
    # 前 2 段没动要说出来，否则用户不知道第 1、2 段的缓存还能不能信。
    assert "第 1-2 段" in notice


def test_cascade_notice_omits_the_earlier_segment_line_when_rerunning_from_one(tmp_path):
    """从第 1 段起重跑时没有「前 N-1 段没动」可言，别印一句空话。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)
    result = cascade.cascade_rerun(
        directory, from_segment=1, total_segments=5, cache_directory=cache_directory)

    notice = cascade.render_cascade_notice(result)

    assert "第 1-0 段" not in notice and "前面" not in notice
    assert result.invalidated == (1, 2, 3, 4, 5)




# ---------------------------------------------------------------------------
# 派生件（2026-10-29 用户裁定）：级联连带删尾帧文档与末帧导出图
# ---------------------------------------------------------------------------
#
# 为什么必须删：``tailframe-NN.md`` 是从第 N-1 段的**旧**末帧写出来的词，
# ``frame-KK-last.png`` 是那帧的导出图。重跑第 N..末段会改变这些锚的像素，
# 不删就等于让 #105 的「已在盘上就沿用、不重付」一直喂陈旧词（用户会发现不了：
# 文件在、词也在，只有画面变了）。

def test_cascade_derived_artifacts_cover_the_range_and_the_preceding_anchor(tmp_path):
    """第 3..5 段重跑 → 删 tailframe-03..05.md 与 frame-02..04-last.png。

    ``frame-02`` 是第 N-1 段（第 2 段）的末帧导出图——它的缓存与通过行不动，但这张
    图是「第 3 段起点画面」的物化件，第 3 段重跑后它一定过期。
    ``frame-05`` 不是任何人的锚（末段没有下一段），不该删。
    """
    from minimax_h3_prompt.director import cascade

    names = {path.name for path in
             cascade.cascade_derived_artifacts(tmp_path, from_segment=3, total_segments=5)}

    assert names == {"tailframe-03.md", "tailframe-04.md", "tailframe-05.md",
                     "frame-02-last.png", "frame-03-last.png", "frame-04-last.png"}
    assert all(path.parent == tmp_path / "director" for path in
               cascade.cascade_derived_artifacts(tmp_path, from_segment=3, total_segments=5))


def test_cascade_derived_artifacts_start_at_frame_one_for_the_first_segment(tmp_path):
    """N=1 时没有第 0 段：末帧图从 ``frame-01-last.png`` 起（绝不能拼出 frame-00）。"""
    from minimax_h3_prompt.director import cascade

    names = {path.name for path in
             cascade.cascade_derived_artifacts(tmp_path, from_segment=1, total_segments=5)}

    assert {f"frame-{index:02d}-last.png" for index in (1, 2, 3, 4)} <= names
    assert "frame-00-last.png" not in names
    assert {f"tailframe-{index:02d}.md" for index in (1, 2, 3, 4, 5)} <= names


def test_cascade_deletes_the_derived_artifacts_of_the_range(tmp_path):
    """真的删：区间内的派生件消失，区间外的一个不动（第 5 段的末帧图不是任何人的锚）。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    planted = {}
    for segment in range(1, 6):
        md = director_dir / f"tailframe-{segment:02d}.md"
        md.write_text(f"第 {segment} 段的旧尾帧词\n", encoding="utf-8")
        planted[f"md{segment}"] = md
        png = director_dir / f"frame-{segment:02d}-last.png"
        png.write_bytes(b"old-frame")
        planted[f"png{segment}"] = png

    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert {path.name for path in result.derived_deleted} == {
        "tailframe-03.md", "tailframe-04.md", "tailframe-05.md",
        "frame-02-last.png", "frame-03-last.png", "frame-04-last.png"}
    for name in ("md3", "md4", "md5", "png2", "png3", "png4"):
        assert not planted[name].exists(), f"{planted[name].name} 该删"
    for name in ("md1", "md2", "png1", "png5"):
        assert planted[name].exists(), f"{planted[name].name} 不该删"


def test_cascade_derived_deletion_is_idempotent(tmp_path):
    """文件不在不算错：级联会随「再改一段」反复执行。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)

    first = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)
    second = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert first.derived_deleted == ()      # 一条都没造过：如实报「没删到」
    assert second.derived_deleted == ()


def test_cascade_refuses_derived_paths_outside_the_session(tmp_path):
    """越出会话目录 → 报错且**缓存也不删**：先全量校验，再动手。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside.md"
    outside.write_text("不许动", encoding="utf-8")
    link = director_dir / "tailframe-03.md"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"本机建不了符号链接：{exc}")

    with pytest.raises(ValueError, match="会话目录"):
        cascade.cascade_rerun(
            directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert outside.read_text(encoding="utf-8") == "不许动"
    assert all(path.is_file() for segment in range(1, 6)
               for path in director_cache.segment_cache_files(cache_directory, segment)), \
        "校验失败时缓存也不许删到一半"
    assert sorted(ledger.passed_director_rows(directory)) == [1, 2, 3, 4, 5]


def test_cascade_notice_lists_the_derived_artifacts_it_deleted(tmp_path):
    """出站要点名删了哪些派生件：用户可能正开着那份 md。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    (director_dir / "tailframe-03.md").write_text("旧词\n", encoding="utf-8")
    (director_dir / "frame-02-last.png").write_bytes(b"old")

    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    notice = cascade.render_cascade_notice(result)

    assert "tailframe-03.md" in notice and "frame-02-last.png" in notice
    assert "派生件" in notice


def test_cascade_rejects_a_bad_range_for_the_derived_artifacts(tmp_path):
    """纯函数也要守段号：越界会让文件名落到不存在的段上。"""
    from minimax_h3_prompt.director import cascade

    for bad in (0, -1, 6):
        with pytest.raises(ValueError, match="段号"):
            cascade.cascade_derived_artifacts(tmp_path, from_segment=bad, total_segments=5)


# ---------------------------------------------------------------------------
# 不追随下游（i2v 硬切段，#384；ADR 0043 决定 3）
# ---------------------------------------------------------------------------
#
# 为什么要有这个选项：i2v 多段每个执行段从**自己的**段首帧起跑、段间零依赖
# （ADR 0043 决定 3），重跑第 k 段不改变第 k+1..N 段的输入。默认的级联口径把
# 下游的通过行、缓存与尾帧派生件一并作废——用户只想修一段，却要为整条尾巴重付。
# 默认（不传选项）必须是旧的级联口径：fl2v 的连续段确实依赖上一段末帧。

def test_affected_segments_without_following_downstream_is_only_the_target():
    """不追随下游时只波及本段；默认仍是从本段到末段（旧口径逐字不变）。"""
    from minimax_h3_prompt.director import cascade

    assert cascade.affected_segments(3, 5, follow_downstream=False) == (3,)
    assert cascade.affected_segments(3, 5) == (3, 4, 5)


def test_cascade_without_downstream_keeps_the_tailframe_derivatives(tmp_path):
    """不删尾帧派生件：尾帧词与末帧导出图锚在**上一段**的末帧上，重跑本段不会让它们过期。

    i2v 硬切段更是根本不产尾帧变换词（ADR 0043 决定 4），这里一并守的是「不删」。
    """
    from minimax_h3_prompt.director import cascade

    assert cascade.cascade_derived_artifacts(
        tmp_path, from_segment=3, total_segments=5,
        follow_downstream=False) == ()


def test_cascade_without_downstream_leaves_the_later_segments_passing(tmp_path):
    """i2v 多段重跑第 3/5 段：第 4、5 段的通过行、缓存与派生件原样保留（AC 3）。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    for segment in range(1, 6):
        (director_dir / f"tailframe-{segment:02d}.md").write_text(
            f"第 {segment} 段的旧尾帧词\n", encoding="utf-8")
        (director_dir / f"frame-{segment:02d}-last.png").write_bytes(b"old-frame")

    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5,
        cache_directory=cache_directory, follow_downstream=False)

    assert result.invalidated == (3,)
    assert sorted(ledger.passed_director_rows(directory)) == [1, 2, 4, 5]
    assert [row["segment"] for row in ledger.read_director_rows(directory)
            if row["event"] == "invalidate"] == [3]
    # 只有第 3 段自己的缓存被删（13 个副产物），第 4、5 段一个不少。
    assert len(result.deleted) == 13
    assert not any(path.exists() for path in director_cache.segment_cache_files(
        cache_directory, 3))
    for segment in (4, 5):
        assert all(path.is_file() for path in director_cache.segment_cache_files(
            cache_directory, segment)), f"第 {segment} 段的缓存被误删"
    # 派生件一张都不删（包括第 3 段自己的 tailframe-03.md 与 frame-02-last.png）。
    assert result.derived_deleted == ()
    assert all(path.is_file() for path in director_dir.iterdir())


def test_cascade_default_still_invalidates_the_whole_downstream(tmp_path):
    """默认（不传选项）与今天逐字一致：第 3..5 段作废、缓存与派生件照删（AC 2）。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    stale = director_dir / "tailframe-05.md"
    stale.write_text("旧词\n", encoding="utf-8")

    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5, cache_directory=cache_directory)

    assert result.follow_downstream is True
    assert result.invalidated == (3, 4, 5)
    assert sorted(ledger.passed_director_rows(directory)) == [1, 2]
    assert not stale.exists(), "默认模式必须照旧删掉下游派生件"
    assert len(result.deleted) == 3 * 13


@pytest.mark.parametrize("follow_downstream", [True, False],
                         ids=["downstream", "segment-only"])
def test_both_modes_share_the_boundary_check(tmp_path, follow_downstream):
    """越界校验两路共用同一判据：两种模式对同一批坏段号都报错，且一个文件都不删。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)

    for bad in (0, -1, 6, True, "3"):
        with pytest.raises(ValueError, match="段号"):
            cascade.cascade_rerun(
                directory, from_segment=bad, total_segments=5,
                cache_directory=cache_directory,
                follow_downstream=follow_downstream)
        with pytest.raises(ValueError, match="段号"):
            cascade.cascade_derived_artifacts(
                tmp_path, from_segment=bad, total_segments=5,
                follow_downstream=follow_downstream)

    assert sorted(ledger.passed_director_rows(directory)) == [1, 2, 3, 4, 5]
    assert all(path.is_file() for segment in range(1, 6)
               for path in director_cache.segment_cache_files(cache_directory, segment))


def test_cascade_notice_without_downstream_names_only_the_rerun_segment(tmp_path):
    """不追随下游的出站：只说「从第 3 段起重跑」，并点名第 4、5 段没动。"""
    from minimax_h3_prompt.director import cascade

    directory, cache_directory = _passed_five(tmp_path)
    result = cascade.cascade_rerun(
        directory, from_segment=3, total_segments=5,
        cache_directory=cache_directory, follow_downstream=False)

    notice = cascade.render_cascade_notice(result)

    assert "从第 3 段起重跑" in notice
    assert "第 3-5 段" not in notice
    assert "第 4-5 段" in notice, "后面的段没动要说出来"
    assert "第 1-2 段" in notice


# ---------------------------------------------------------------------------
# 子集引用反查级联（#434）：素材替换只废引用段
# ---------------------------------------------------------------------------

def _subset_entry(original: int, name: str = "橘猫") -> dict:
    """子集表里的一条记录形状（``new`` 段内槽号 / ``original`` 全局登记号 / ``name``）。"""
    return {"new": 1, "original": original, "name": name}


def test_referencing_segments_reverses_the_subset_table_by_original_number():
    """反查认 ``original`` 登记号：命中集升序、无引用段不入集、坏条目不入集（#434）。

    引用集就是子集表反查的结果——维护第二份引用表会在两处口径分家时静默错位，
    这里钉的是「反查==作废」这条双向等式的左半边。
    """
    from minimax_h3_prompt.director import cascade

    subsets = {
        1: [_subset_entry(2, "台灯")],
        2: [_subset_entry(1), _subset_entry(2, "台灯")],
        3: [_subset_entry(3, "旧信")],
        4: [{"new": 1, "original": "坏号", "name": "橘猫"}],
    }

    assert cascade.referencing_segments(subsets, original=1) == (2,)
    assert cascade.referencing_segments(subsets, original=2) == (1, 2)
    assert cascade.referencing_segments(subsets, original=3) == (3,)
    assert cascade.referencing_segments(subsets, original=99) == ()


def test_subset_cascade_invalidates_exactly_the_referencing_segments(tmp_path):
    """只废引用段：通过行、缓存与派生件的删除集恰等于反查集（双向等式，#434）。

    现场：五段全通过，引用集 ={2, 4}（跳号）。断言下界（引用段全被作废）与上界
    （没被引用的段一个字不动）同时成立——任何一处把半径扩成区间（第 2..5 段）
    或漏掉一段，本用例都会红。
    """
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    director_dir = directory / "director"
    director_dir.mkdir(parents=True, exist_ok=True)
    derived = {}
    for name in ("tailframe-02.md", "tailframe-04.md", "frame-02-last.png",
                 "frame-04-last.png", "frame-01-last.png", "tailframe-01.md"):
        path = director_dir / name
        path.write_text("旧派生件\n", encoding="utf-8")
        derived[name] = path
    segment_types = {1: "opening", 2: "camera_same", 3: "continue",
                     4: "ending", 5: "ending"}

    result = cascade.subset_cascade_rerun(
        directory, segments=(2, 4), segment_types=segment_types, mode="fl2v",
        cache_directory=cache_directory,
        reason="素材替换：子集引用反查作废（#434）")

    # 下界：引用集全被作废，缓存整套删。
    assert result.invalidated == (2, 4)
    assert sorted(ledger.passed_director_rows(directory)) == [1, 3, 5]
    for segment in (2, 4):
        assert not any(path.exists() for path in director_cache.segment_cache_files(
            cache_directory, segment)), f"第 {segment} 段的缓存没删干净"
    # 上界：没引用的段通过行与缓存一字不动。
    for segment in (1, 3, 5):
        assert all(path.is_file() for path in director_cache.segment_cache_files(
            cache_directory, segment)), f"第 {segment} 段被误伤"
    # 派生件：被作废段自己的尾帧文档＋锚在它末帧上的导出图（下一段引导型时）；
    # 没被作废段的派生件（frame-01/tailframe-01）原样留着。
    deleted_names = {path.name for path in result.derived_deleted}
    # frame-02-last.png 不在内：第 3 段是 continue（引导但不要终点画面），它的尾帧词
    # 并不取第 2 段的末帧导出图——导出图只为「下一段要写尾帧词」的段存在。
    assert deleted_names == {
        "tailframe-02.md", "tailframe-04.md", "frame-04-last.png"}
    assert derived["frame-01-last.png"].is_file()
    assert derived["tailframe-01.md"].is_file()
    assert all(not derived[name].exists() for name in deleted_names)


def test_subset_cascade_derived_skips_non_fl2v_slots(tmp_path):
    """r2v 没有 fl2v 帧槽：子集级联的派生件集为空，不按类型名猜槽位（#434）。

    ``give_images_for`` 对 r2v 每段只给参考素材——照 ``camera_same`` 类型名判尾帧词
    会给 r2v 会话排一份根本不存在的派生件；判据必须问给图契约这一份。
    """
    from minimax_h3_prompt.director import cascade

    segment_types = {1: "opening", 2: "camera_same", 3: "ending"}

    assert cascade.subset_cascade_derived(
        tmp_path, (2,), segment_types=segment_types, mode="r2v") == ()
    # 同一张表换 fl2v 模式就排得到：尾帧文档在、末帧图在（第 3 段是引导型 ending）。
    fl2v = cascade.subset_cascade_derived(
        tmp_path, (2,), segment_types=segment_types, mode="fl2v")
    assert {path.name for path in fl2v} == {"tailframe-02.md", "frame-02-last.png"}


def test_subset_cascade_rejects_out_of_range_segments_without_deleting(tmp_path):
    """越界段号一个文件都不删、一种通过行都不作废（与区间级联同一条纪律，#434）。"""
    from minimax_h3_prompt.director import cascade, ledger

    directory, cache_directory = _passed_five(tmp_path)
    segment_types = {segment: "opening" for segment in range(1, 6)}

    with pytest.raises(ValueError, match="段号"):
        cascade.subset_cascade_rerun(
            directory, segments=(99,), segment_types=segment_types, mode="r2v",
            cache_directory=cache_directory)

    assert sorted(ledger.passed_director_rows(directory)) == [1, 2, 3, 4, 5]
    assert all(path.is_file() for segment in range(1, 6)
               for path in director_cache.segment_cache_files(
                   cache_directory, segment))


# ---------------------------------------------------------------------------
# 向导接线（ui/wizard.py）：陪跑首尾各问一次「要重跑哪一段」（用户裁定 2026-10-29）
# ---------------------------------------------------------------------------
#
# 作答方式（#57 实测的坑）：给新问答作答必须**按问题文本**匹配，不许往输入表末尾追加
# ——追加会被上游菜单（回车=出队首）吃掉，流程整体挪一步，还会真发 LLM 请求。

_HEAD_QUESTION = "有要重跑的段吗"
_TAIL_QUESTION = "有要改哪一段重来吗"
# #112 起每段证据是成片视频（统一问答），不再是「按回车数缓存」。
_SEGMENT_QUESTION = "成片视频路径"
# #108 的交付问答：全部通过之后接在陪跑末尾。本票只测级联与两问，所以一进交付就用
# q 停在交付前——**不答回车**：空路径会被交付那层当成错误反复重问（死循环）。
_DELIVERY_QUESTION = "成片 mp4 路径"
# 交付那层的头一行（#108）：用来断言「尾问排在交付之前」。
_DELIVERY_ANNOUNCEMENT = "接下来在导演台里合并成片"


def _write_ffv1_mkv(path: Path, frames: int, *, width: int = 32, height: int = 24) -> Path:
    """造一段与插件同编码（FFV1 / rgb24）的真帧文件——陪跑要真数帧，空文件不行。"""
    import subprocess

    import imageio_ffmpeg

    path.parent.mkdir(parents=True, exist_ok=True)
    raw = bytes((index * 37) % 256 for index in range(width * height * 3 * frames))
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", "24", "-i", "pipe:0",
        "-c:v", "ffv1", "-pix_fmt", "rgb24", str(path),
    ]
    result = subprocess.run(command, input=raw, capture_output=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return path


def _director_brief(*, mode: str = "t2v"):
    from minimax_h3_prompt.brief_parser import Brief

    return Brief(mode="director", variant="T2VA", director_mode=mode,
                 duration=30.0, plot="雨夜旧信",
                 director_node_id="42", director_cache_name="雨夜",
                 director_continuity_mode="guide")


def _plan_of(types: tuple[str, ...], *, mode: str = "t2v"):
    """按段类型造一张段表；尾帧触发器从给图契约现算（t2v 已经不再要终点画面）。"""
    from minimax_h3_prompt.director.frames import (
        DirectorPlan, DirectorSegment, export_frames_for_declared, give_images_for,
        is_guided,
    )

    segments = []
    cursor = 0
    for index, segment_type in enumerate(types, 1):
        guided = is_guided(segment_type)
        declared = 141 if guided else 107
        export = export_frames_for_declared(declared, guided=guided)
        segments.append(DirectorSegment(
            index=index, type=segment_type, guided=guided,
            start_frame=cursor, end_frame=cursor + export,
            declared_frames=declared, export_frames=export,
            summary=f"段{index}概述", end_hook=f"段{index}落定画面",
            give_images=tuple(give_images_for(segment_type, mode)),
        ))
        cursor += export
    return DirectorPlan(mode=mode, total_frames=cursor, segments=tuple(segments))


def _director_session(tmp_path: Path, types: tuple[str, ...] = ("opening", "continue", "continue"),
                      *, mode: str = "t2v"):
    from minimax_h3_prompt.director.planning import plan_path, write_plan_json
    from minimax_h3_prompt.director.prompts import segment_path
    from minimax_h3_prompt.session_store import (
        STATUS_DIRECTOR_SEGMENTS_RUNNING, SessionState,
    )

    directory = tmp_path / "GEN001"
    plan = _plan_of(types, mode=mode)
    write_plan_json(plan_path(directory), plan)
    for segment in plan.segments:
        path = segment_path(directory, segment.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"段 {segment.index} 的提示词\n", encoding="utf-8")
    return SessionState(directory=directory, brief=_director_brief(mode=mode),
                        stage_state={}, status=STATUS_DIRECTOR_SEGMENTS_RUNNING)


def _run_config(monkeypatch, tmp_path: Path):
    """只填 ``director:`` 节的 Config——不读仓里那份 YAML（换机器/换网关都不影响）。"""
    from minimax_h3_prompt import config as config_module

    monkeypatch.setattr(config_module, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setattr(config_module, "_load_yaml",
                        lambda _path: {"director": {"comfy_output_root": str(tmp_path)}})
    monkeypatch.delenv("H3_COMFY_OUTPUT_ROOT", raising=False)
    return config_module.Config()


def _cache_dir_for(config, brief) -> Path:
    return director_cache.cache_dir(
        config.director_comfy_output_root(), brief.director_cache_name,
        brief.director_node_id)


def _plant_ready(config, session, frames: dict[int, int]) -> Path:
    """把若干段造好：全套副产物（空文件）＋ 一张能真数帧的终稿帧文件。"""
    cache_directory = _cache_dir_for(config, session.brief)
    for segment, count in frames.items():
        _plant_segment(cache_directory, segment)
        _write_ffv1_mkv(director_cache.frames_path(cache_directory, segment), count)
    return cache_directory


def _labels(asks: list[str]) -> list[str]:
    """把问过的题目归类（作答与断言都按问题文本，不按调用次序数）。"""
    labels = []
    for text in asks:
        if _HEAD_QUESTION in text:
            labels.append("head")
        elif _TAIL_QUESTION in text:
            labels.append("tail")
        elif _SEGMENT_QUESTION in text:
            labels.append("segment")
        else:
            labels.append("other")
    return labels


def test_handoff_head_question_cascades_and_reruns_that_segment(
        tmp_path, monkeypatch, capsys):
    """首问答「2」：级联作废第 2、3 段＋删它们的缓存，然后**从第 2 段重跑**（不回第 1 段）。"""
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107, 2: 153, 3: 153})
    for segment in (1, 2, 3):
        _record_pass(session.directory, cache_directory, segment)

    asked: list[str] = []
    segment_asks = {"n": 0}

    def fake_prompt(text: str) -> str:
        if _DELIVERY_QUESTION in text:   # #108 的交付：停在交付前，本票不测交付
            return "q"
        asked.append(text)
        if _HEAD_QUESTION in text:
            return "2"
        if _TAIL_QUESTION in text:
            return ""
        segment_asks["n"] += 1
        # 用户回导演台重跑：第 2、3 段各贴一条 153 帧的成片视频（视频证据唯一）。
        return str(_write_ffv1_mkv(
            tmp_path / f"rerun-{segment_asks['n']}.mkv", 153))

    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._resume_director_handoff(config, session) == 0

    out = capsys.readouterr().out
    assert "[级联]" in out and "作废通过行" in out
    assert "第 1 段" in out          # 前 N-1 段没动要说出来
    # 只问了第 2、3 段：第 1 段没被重跑。
    assert _labels(asked) == ["head", "segment", "segment", "tail"]
    assert "第 2/3 段" in asked[1] and "第 3/3 段" in asked[2]
    rows = ledger.read_director_rows(session.directory)
    assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [2, 3]
    assert sorted(ledger.passed_director_rows(session.directory)) == [1, 2, 3]
    # 第 1 段的**全套**副产物一个不少（AC4），第 2、3 段的一采残留被删掉了。
    assert (cache_directory / "seg_0000.pre.frames.mkv").is_file()
    assert not (cache_directory / "seg_0001.pre.frames.mkv").exists()
    assert not (cache_directory / "seg_0002.pre.frames.mkv").exists()


def test_handoff_head_question_with_a_blank_answer_changes_nothing(
        tmp_path, monkeypatch, capsys):
    """回车＝不用：账与缓存一个都不许动（首问是可选动作，默认不动）。"""
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107, 2: 153, 3: 153})
    for segment in (1, 2, 3):
        _record_pass(session.directory, cache_directory, segment)
    rows_before = ledger.read_director_rows(session.directory)

    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(
        wizard, "_prompt",
        lambda text: "q" if _DELIVERY_QUESTION in text else "")

    assert wizard._resume_director_handoff(config, session) == 0

    out = capsys.readouterr().out
    assert "[级联]" not in out
    assert ledger.read_director_rows(session.directory) == rows_before
    assert all((cache_directory / f"seg_{segment - 1:04d}.handoff.json").is_file()
               for segment in (1, 2, 3))


def test_handoff_head_question_reasks_on_an_illegal_answer(
        tmp_path, monkeypatch, capsys):
    """非法/越界必须**重问**，不许静默当成「不用」（用户会以为自己触发了重跑）。"""
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107, 2: 153, 3: 153})
    # 首问只在账里已有**有效通过行**时出现（#112）：先把三段记成已通过。
    for segment in (1, 2, 3):
        _record_pass(session.directory, cache_directory, segment)

    asked: list[str] = []
    answers = iter(["abc", "9", ""])

    def fake_prompt(text: str) -> str:
        if _DELIVERY_QUESTION in text:   # #108 的交付：停在交付前
            return "q"
        asked.append(text)
        if _HEAD_QUESTION in text:
            return next(answers)
        return ""

    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._resume_director_handoff(config, session) == 0

    out = capsys.readouterr().out
    assert "无效段号" in out
    assert _labels(asked).count("head") == 3, "abc 与 9 都要重问，只有回车才是「不用」"
    # 重问之后按「不用」走完全程：只该有通过行，不该凭空长作废行。
    assert [row["event"] for row in ledger.read_director_rows(session.directory)
            if row["event"] == "invalidate"] == []


def test_handoff_head_question_quit_leaves_everything_alone(
        tmp_path, monkeypatch, capsys):
    """首问答 q：停在陪跑开始前，账与缓存都没被碰过（不落账、不删文件）。"""
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107})
    # 首问只在账里已有通过行时出现（#112）；本用例要验的正是「首问答 q」。
    _record_pass(session.directory, cache_directory, 1)
    rows_before = ledger.read_director_rows(session.directory)

    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(wizard, "_prompt", lambda text: "q")

    assert wizard._resume_director_handoff(config, session) == 0

    out = capsys.readouterr().out
    assert "陪跑开始前" in out
    assert ledger.read_director_rows(session.directory) == rows_before
    assert all(path.is_file() for path in director_cache.segment_cache_files(
        cache_directory, 1))


def test_handoff_tail_question_sends_the_user_back_to_that_segment(
        tmp_path, monkeypatch, capsys):
    """全部通过后再问一次「有要改哪一段重来吗？」：答「2」回到第 2 段，答回车收工。"""
    from minimax_h3_prompt.director import ledger
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path)
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107, 2: 153, 3: 153})

    asked: list[str] = []
    captured: list[str] = []
    tail_asks = {"n": 0}
    segment_asks = {"n": 0}

    def fake_prompt(text: str) -> str:
        if _DELIVERY_QUESTION in text:   # #108 的交付：停在交付前，本票不测交付
            return "q"
        asked.append(text)
        if _HEAD_QUESTION in text:
            return ""
        if _TAIL_QUESTION in text:
            tail_asks["n"] += 1
            if tail_asks["n"] == 2:
                # 第二次尾问此刻的出站：到这里为止还不能出现交付（#108）——
                # 尾问必须排在交付**之前**，否则用户会带着一段没跑的词直接归档。
                captured.append(capsys.readouterr().out)
                assert _DELIVERY_ANNOUNCEMENT not in captured[-1]
                return ""
            return "2"
        segment_asks["n"] += 1
        # 头一轮照常跑第 1..3 段；重跑那一轮再补第 2 段的缓存——它是第 3 段
        # 尾帧词的起点画面（#114 之前仍从缓存取），与视频证据无关。
        if segment_asks["n"] == 4:
            _write_ffv1_mkv(director_cache.frames_path(cache_directory, 2), 153)
        frames = 107 if "第 1/3 段" in text else 153
        return str(_write_ffv1_mkv(
            tmp_path / f"film-{segment_asks['n']}.mkv", frames))

    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._resume_director_handoff(config, session) == 0

    out = "".join(captured) + capsys.readouterr().out
    # #112：账里一开始没有通过行 → 不问首问；三段全部贴视频通过后才出尾问。
    assert _labels(asked) == ["segment", "segment", "segment",
                              "tail", "segment", "segment", "tail"]
    assert tail_asks["n"] == 2
    assert "[级联]" in out
    assert [row["segment"] for row in ledger.read_director_rows(session.directory)
            if row["event"] == "invalidate"] == [2, 3]
    assert sorted(ledger.passed_director_rows(session.directory)) == [1, 2, 3]
    assert _DELIVERY_ANNOUNCEMENT in out, "尾问答完回车之后才轮到交付"
    assert "停在交付前（成片路径）" in out, "交付按 q 停下，不归档"


def test_cascade_then_the_tailframe_prompt_is_written_again(tmp_path, monkeypatch, capsys):
    """级联删掉旧尾帧词之后，轮到该段必须**重新写**，不是「已在盘上就沿用」。

    与 #105 的 ``test_handoff_reuses_an_existing_tailframe_prompt`` 是一对
    （那条测「没级联时沿用」，这条测「级联之后不沿用」）：两条合起来才说明删除真的
    改变了行为，而不只是账面上少了几行。

    #114 起起点画面取账内上一段的**成片视频**（不再读段缓存），所以第 1 段的
    ``film-1.mkv`` 必须是真能解码的视频——``_record_pass`` 落的是占位字节，这里覆盖它。
    """
    from minimax_h3_prompt.director import aspect_flow, tailframe
    from minimax_h3_prompt.ui import wizard

    session = _director_session(tmp_path, ("opening", "camera_same"), mode="fl2v")
    # 尾帧词只对「有尾帧槽的段」有意义（#200 夹具迁到 fl2v）。fl2v 逐段贴回会核画幅，
    # 本用例验的是级联后重写尾帧词，不是画幅：把期望画布对齐夹具视频的 32×24。
    monkeypatch.setattr(aspect_flow, "frame_canvas", lambda *args, **kwargs: (32, 24))
    config = _run_config(monkeypatch, tmp_path)
    cache_directory = _plant_ready(config, session, {1: 107, 2: 153})
    for segment in (1, 2):
        _record_pass(session.directory, cache_directory, segment)
    _write_ffv1_mkv(cache_directory / "film-1.mkv", 107)

    stale = session.directory / "director" / "tailframe-02.md"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(
        "### 变换指令\n旧词：不该被沿用。\n\n"
        "### 保留项声明\n旧。\n\n### 锁死清单\n- 旧\n", encoding="utf-8")

    # #430 尾帧词停步翻面后的桩面修正：``fresh`` 须过 ``validate_tailframe_prompt``
    # 的结构校验（绑定参考图 ＋ A→B 位移 ＋ 锁死条目逐字摘自正文），否则
    # ``write_tailframe_prompt`` 有界重写耗尽即抛错停步、续接返回 1——改前是
    # 「交回原文」形态，桩文不必达标。现桩文三样齐备（``以这张输入图为参考`` 命中
    # 绑定正则、``身后``/``正前方`` 命中位移两端、清单两条逐字出现于保留项），
    # 判据本身不动；断言仍钉「级联删旧词后按新起点重写」。
    fresh = (
        "### 变换指令\n以这张输入图为参考，把镜头推到雨幕后门框的正前方，"
        "雨幕后的门框留在身后。\n\n"
        "### 保留项声明\n雨衣的灰色、招牌的橙光。\n\n"
        "### 锁死清单\n- 雨衣的灰色\n- 招牌的橙光\n"
    )

    class _TailLLM:
        def invoke(self, request, config=None):
            return fresh

    seen_images: list[Path] = []

    def fake_describe(image, instruction=""):
        seen_images.append(Path(image))
        return "起止画面：雨衣的人是灰色的，招牌是橙色的。"

    monkeypatch.setattr(tailframe, "describe_image", fake_describe)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    def fake_prompt(text: str) -> str:
        if _DELIVERY_QUESTION in text:
            return "q"
        if _HEAD_QUESTION in text:
            return "2"
        if _TAIL_QUESTION in text:
            return ""
        # 段问答：用户回导演台重跑第 2 段后贴回成片视频（#112 起唯一证据）。
        return str(_write_ffv1_mkv(tmp_path / "film-02.mkv", 153))

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)

    assert wizard._resume_director_handoff(config, session, llm=_TailLLM()) == 0

    text = stale.read_text(encoding="utf-8")
    assert "旧词" not in text, "级联之后不许沿用陈旧的尾帧词"
    assert "雨幕后门框的正前方" in text, "要按新起点画面重写"
    assert seen_images and seen_images[0].name == "frame-01-last.png", \
        "旧末帧图已被删，起点画面必须重新导出"
    assert "tailframe-02.md" in capsys.readouterr().out
