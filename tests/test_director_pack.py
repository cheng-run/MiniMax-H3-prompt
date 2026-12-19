"""导演包构建与装配校验（issue #104）。

缝是 ``prepare_director_pack``（设计 §3.4「准备口形状」）：纯函数 + 临时目录，返回
``(job, report)``。测试只断言外部可观察行为——包内文件与 JSON 字段、出站文本、
拒绝路径的报错内容；不跑 ComfyUI、不断言私有函数的调用顺序。

口径来源（写断言前先读，别自造）：
- ``docs/design/2026-10-29-导演台路线实现设计.md`` §3.4 / §3.4.1（两套坐标、八条约束、
  素材来源裁定）；
- ``docs/research/2026-10-29-director-插件原生格式.md``「四、对项目侧实现的硬约束清单」
  打包 1–14 条（每条对应插件 ``director/pack.py`` 的 file:line，HEAD ``4c6245e``）。
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt.director.planning import parse_director_plan
from minimax_h3_prompt.director import pack as director_pack
from minimax_h3_prompt.director import prompts as director_prompts

# 30 秒五段（1 开场 + 4 续接）：设计 §3.2 的算例——时间线 671 帧（Σ 声明）/
# 成片预计 719 帧（Σ 导出）。这两个数**手写在断言里**，故意不重算：它们是 ADR 0025
# 的定案值，重算一遍等于自证。
_PLAN_JSON = """{"segments": [
  {"start_s": 0, "end_s": 6, "type": "opening", "summary": "a", "end_hook": "h1"},
  {"start_s": 6, "end_s": 12, "type": "continue", "summary": "b", "end_hook": "h2"},
  {"start_s": 12, "end_s": 18, "type": "continue", "summary": "c", "end_hook": "h3"},
  {"start_s": 18, "end_s": 24, "type": "continue", "summary": "d", "end_hook": "h4"},
  {"start_s": 24, "end_s": 30, "type": "continue", "summary": "e", "end_hook": "h5"}
]}"""

_TIMELINE_TOTAL = 671   # Σ 声明帧（导演台时间线显示的长度）
_FILM_TOTAL = 719       # Σ 导出帧（成片预计长度）

# i2v 单段（ADR 0026 修订版）：整片就是那一段。141 声明帧 ↔ 5.8s（ADR 0025 的定案换算），
# 总时长取反演区间内的 5.875 秒，能被 ``land_exports`` 原样接受。
_I2V_PLAN_JSON = """{"segments": [
  {"start_s": 0, "end_s": 5.875, "type": "opening", "summary": "只有一个镜头",
   "end_hook": "人物停在窗前"}
]}"""
_I2V_TOTAL_S = 5.875

# i2v 多段（ADR 0043 / #383）：第 1 段开场、第 2 段硬切。两段各 6 秒，落在 4–15 秒规划
# 窗口内；段间无引导、各自从自己的段首帧图起跑。
_I2V_MULTI_PLAN_JSON = """{"segments": [
  {"start_s": 0, "end_s": 6, "type": "opening", "summary": "开场", "end_hook": "门口"},
  {"start_s": 6, "end_s": 12, "type": "hard_cut", "summary": "切到室内",
   "end_hook": "坐下"}
]}"""
_I2V_MULTI_TOTAL_S = 12.0


def _plan(mode: str = "t2v"):
    if mode == "i2v":
        return parse_director_plan(_I2V_PLAN_JSON, _I2V_TOTAL_S, mode=mode)
    return parse_director_plan(_PLAN_JSON, 30.0, mode=mode)


def _write_prompts(session_dir: Path, plan, texts: dict[int, str] | None = None) -> None:
    """把段提示词直接写盘：打包器只负责读它，不负责生它（写段属 #103）。"""
    for segment in plan.segments:
        path = director_prompts.segment_path(session_dir, segment.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = (texts or {}).get(segment.index, f"Segment {segment.index} of 5. 正文。")
        path.write_text(text + "\n", encoding="utf-8")


def _session(tmp_path: Path, plan, texts: dict[int, str] | None = None) -> Path:
    session_dir = tmp_path / "GEN001"
    _write_prompts(session_dir, plan, texts)
    return session_dir


def _settings(**overrides):
    from minimax_h3_prompt.director.pack import DirectorPackSettings

    values = dict(width=736, height=1280, ref_max_size=864, ref_image_size="max")
    values.update(overrides)
    return DirectorPackSettings(**values)


def _zip_names(job) -> list[str]:
    with zipfile.ZipFile(job.zip_path) as archive:
        return archive.namelist()


def _pack_timeline(job) -> dict:
    return json.loads((job.pack_dir / "timeline.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 包结构：解包目录 + zip、时间线用声明坐标、两个总数都在出站里
# ---------------------------------------------------------------------------

def test_prepare_t2v_pack_writes_the_importable_layout(tmp_path):
    """最小生成类包：目录布局、pack.json 与 timeline.json 的必填字段一次到位。

    导入侧只认这四处（插件 ``pack.py:1019-1067``）：``pack.json`` 的格式串与版本、
    ``timeline.json`` 本体、``shared_params/shared_params.json``、``asset_groups``。
    断言里的 671/719 来自设计 §3.2 的算例，不是对实现的重算。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, report = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())

    assert job.pack_dir == tmp_path / "GEN001" / "director" / "pack"
    assert job.zip_path == tmp_path / "GEN001" / "director" / "initial.mmxpack.zip"
    names = _zip_names(job)
    for required in ("pack.json", "timeline.json", "shared_params/shared_params.json"):
        assert required in names, f"包内缺 {required}"
    assert job.zip_path.is_file()

    pack_json = json.loads((job.pack_dir / "pack.json").read_text(encoding="utf-8"))
    assert pack_json["format"] == "minimax-h3-director-pack"
    assert pack_json["formatVersion"] == 1
    assert pack_json["taskType"] == "t2v"
    # 插件按 widgets.task_type > pack.taskType > timeline.global.taskType 取值，
    # 三处必须同一个模式（``pack.py:1056-1061``；研究笔记硬约束 14）。
    assert pack_json["widgets"]["task_type"] == "t2v"

    timeline = _pack_timeline(job)
    assert timeline["timelineMode"] == "prompt_batch"
    assert timeline["editMode"] == "segment"
    assert timeline["frameRate"] == 24
    assert timeline["totalFrames"] == _TIMELINE_TOTAL
    assert timeline["global"]["taskType"] == "t2v"
    assert [segment["start"] for segment in timeline["segments"]] == [0, 107, 248, 389, 530]
    assert [segment["frameCount"] for segment in timeline["segments"]] == [107, 141, 141, 141, 141]
    assert [segment["length"] for segment in timeline["segments"]] == [107, 141, 141, 141, 141]
    # durationSec 与声明帧自洽且**优先整秒**（ADR 0025；``frames.duration_sec_for_declared``
    # 是唯一换算口，这里按定案值核：107↔4.0、141↔5.8）。
    assert [segment["durationSec"] for segment in timeline["segments"]] == [4.0, 5.8, 5.8, 5.8, 5.8]
    # 段提示词正文逐字进包（#108 以 segments[].prompt 做比对源）。
    assert timeline["segments"][1]["prompt"].startswith("Segment 2 of 5.")
    # 段 id 必须唯一且 ASCII：UI 新建段用 uid()，我们的 id 是 #108 的 join 键。
    ids = [segment["id"] for segment in timeline["segments"]]
    assert len(set(ids)) == len(ids) and all(re.fullmatch(r"[A-Za-z0-9_.-]+", i) for i in ids)


def test_output_block_carries_the_continuity_contract(tmp_path):
    """引导配置只能挂 ``output`` 下（UI 的 stripTimelineContinuityRootFields 会删根级）。

    五条必填（设计 §3.4 约束 7）+ 生成类必须 ``mode="fixed"``（研究笔记硬约束 6）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, _ = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    timeline = _pack_timeline(job)
    output = timeline["output"]
    assert output["continuityEnabled"] is True
    assert output["continuityOverlapFrames"] == 22
    assert output["continuityKeepTail"] is True
    assert output["exportMode"] == "all"
    assert output["continuityMode"] == "guide"
    assert output["mode"] == "fixed"
    assert output["width"] == 736 and output["height"] == 1280
    assert output["refImageSize"] == "max"
    # 根级不许出现同名键：最终包会被 UI 删掉，等于配置丢了（``minimax_timeline.js:271-277``）。
    for key in ("continuityEnabled", "continuityOverlapFrames", "continuityKeepTail"):
        assert key not in timeline


def test_common_reference_is_off_in_both_places(tmp_path):
    """约束 2：公共参考关闭，``shared_params.json`` 与 ``timeline.global`` 两处都要假。

    为真时全局词会拼到每段词前、参考图按槽位合并（``plan.py:202-212``），段内
    子集与 `<Picture N>` 的编号就对不上了。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, _ = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    shared = json.loads(
        (job.pack_dir / "shared_params" / "shared_params.json").read_text(encoding="utf-8"))
    assert shared["commonEnabled"] is False
    assert _pack_timeline(job)["global"]["commonEnabled"] is False


def test_zip_entries_are_ascii_by_the_plugin_regex(tmp_path):
    """约束 1 的成品侧：导入侧逐条判 ``^[A-Za-z0-9_./]+$``（``pack.py:35``、``:673``）。

    白名单字面照抄插件的正则**是故意的**：这一条要独立于实现里的常量，否则常量
    一放宽，守卫跟着放宽，等于没测（本仓「永不为红＝没有」）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, _ = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    plugin_re = re.compile(r"^[A-Za-z0-9_./]+$")
    for name in _zip_names(job):
        assert plugin_re.fullmatch(name), f"包内路径不是 ASCII：{name}"
        assert ".." not in name.split("/") and not name.startswith("/")


def test_report_lists_both_totals_constraints_and_the_handoff_line(tmp_path):
    """出站清单：两个总帧数、逐段段类型/给图/包内路径、全部装配约束逐条结论、包路径。

    只报一个总帧数会让用户以为导演台里显示的 27.958s 是错的（设计 §3.2「两套坐标」）；
    末行必须说明逐段执行由 #105 跟进，不让用户以为现在就能跑。约束条数从注册表派生：
    报告头声明的条数必须等于实际结论行数（#308）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, report = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    assert "时间线总帧" in report and str(_TIMELINE_TOTAL) in report
    assert "成片预计帧" in report and str(_FILM_TOTAL) in report
    assert "段1" in report and "开场" in report and "段5" in report and "续接" in report
    rows = [line.strip() for line in report.splitlines()
            if re.match(r"^\d+\. ", line.strip())]
    assert len(rows) == len(director_pack.ASSEMBLY_CONSTRAINTS), report
    assert [int(row.split(".", 1)[0]) for row in rows] == list(range(1, len(rows) + 1))
    header = re.search(r"装配约束（(\d+) 条，逐条结论）：", report)
    assert header, report
    assert int(header.group(1)) == len(rows), "报告头声明的条数与实际结论行数不符"
    assert str(job.pack_dir) in report and str(job.zip_path) in report
    assert report.rstrip().splitlines()[-1].strip().endswith("#105 跟进")


def test_report_drops_mixed_only_constraints_and_renumbers(tmp_path):
    """#170/#308：报告按注册表顺序列出全部装配约束，编号连续；mixed 专用两条不复活。

    第 7、8 条是 #308 新增的（同段两图 / 两侧 taskType），必须排在原 1–6 之后。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    _, report = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    rows = [line.strip() for line in report.splitlines()
            if re.match(r"^\d+\. ", line.strip())]
    assert len(rows) == len(director_pack.ASSEMBLY_CONSTRAINTS), report
    assert rows[0].startswith("1. 包内路径 ASCII")
    assert rows[5].startswith("6. output 五条引导/导出配置")
    assert "genImage" in rows[6] and "startImage" in rows[6], rows[6]
    assert "task_type" in rows[7] and "taskType" in rows[7], rows[7]
    constraint_block = "\n".join(rows)
    assert "mixed" not in constraint_block, constraint_block
    assert re.search(r"装配约束（\d+ 条，逐条结论）：", report), report


# ---------------------------------------------------------------------------
# 素材来源（设计 §3.4.1，2026-10-29 用户裁定）
# ---------------------------------------------------------------------------

def _picture_record(name: str, number: int, path: str):
    from minimax_h3_prompt.asset_ledger import AssetRecord

    return AssetRecord(name=name, kind="picture", number=number, path=path,
                       sha256="0" * 64)


def _write_ledger(session_dir: Path, records, *, library_root: str = "") -> None:
    """写一份真实台账文件（不放 fixture 假对象：读取口必须走生产路径）。"""
    from minimax_h3_prompt.asset_ledger import AssetLedger, save_asset_ledger

    save_asset_ledger(session_dir, AssetLedger(entries=tuple(records),
                                               library_root=library_root))


def _write_asset(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return path


def _write_budget(session_dir: Path, numbers_by_segment: dict[int, list[int]]) -> None:
    """写一份真实预算文件（走生产读取口，不放假对象）。"""
    from minimax_h3_prompt.director.planning import (
        AssetBudget,
        BudgetPicture,
        SegmentBudget,
        write_asset_budget,
    )

    write_asset_budget(session_dir, AssetBudget(segments={
        index: SegmentBudget(pictures=tuple(
            BudgetPicture(number=number, name=f"图{number}") for number in numbers))
        for index, numbers in numbers_by_segment.items()
    }))


def _r2v_with_subset(tmp_path: Path, *, originals: dict[int, list[int]]):
    """五段 r2v + 三张台账 + 段内素材子集；返回 ``(session_dir, plan)``。"""
    from minimax_h3_prompt.director.prompts import write_segment_assets

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan,
                           texts={i: "<Picture 1>" for i in range(1, 6)})
    records = []
    for number in range(1, 4):
        _write_asset(session_dir / "assets" / f"图{number}.png")
        records.append(_picture_record(f"图{number}", number, f"assets/图{number}.png"))
    _write_ledger(session_dir, records)
    write_segment_assets(session_dir, {
        index: [{"new": slot, "original": number, "name": f"图{number}"}
                for slot, number in enumerate(numbers, 1)]
        for index, numbers in originals.items()
    })
    return session_dir, plan


def test_r2v_mounts_every_registered_picture_on_every_segment(tmp_path):
    """r2v 每段挂**全量**已登记图：全局登记号 = 段内局部槽号，段词一字不改。

    用户裁定（设计 §3.4.1）：走 ``segment_refs`` 子集就必须在打包期重编
    ``<Picture N>``，等于新增第二条改写口径。这里钉住「全量 + index 从 0 连续」。
    素材名是中文（只留在台账与提示词里），包内名必须是 ASCII 的 ``PictureK.png``。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={
        1: "subject_definitions: 阿岚，<Picture 1>；灯，<Picture 2>；街，<Picture 3>。",
        2: "continue <Picture 3>", 3: "continue", 4: "continue", 5: "continue",
    })
    records = []
    for number, name in enumerate(("人物 阿岚", "道具 旧灯", "场景 雨街"), 1):
        _write_asset(session_dir / "assets" / f"{name}.png")
        records.append(_picture_record(name, number, f"assets/{name}.png"))
    _write_ledger(session_dir, records)

    job, report = prepare_director_pack(session_dir, plan, settings=_settings())

    timeline = _pack_timeline(job)
    for position, segment in enumerate(timeline["segments"], 1):
        assert [ref["index"] for ref in segment["refs"]] == [0, 1, 2], "每段挂全量"
        assert [ref["imageFile"] for ref in segment["refs"]] == [
            f"asset_groups/{position:02d}/Picture1.png",
            f"asset_groups/{position:02d}/Picture2.png",
            f"asset_groups/{position:02d}/Picture3.png",
        ]
        # 必须写 imageFile（只写 fileName 的导入时不会被改写，运行时找不到图）。
        assert all(ref["imageFile"] and ref["type"] == "input" for ref in segment["refs"])
    for position in range(1, 6):
        for slot in (1, 2, 3):
            assert (job.pack_dir / "asset_groups" / f"{position:02d}"
                    / f"Picture{slot}.png").is_file()
    assert "asset_groups/05/Picture3.png" in report


def test_r2v_mounts_the_segment_subset_from_the_sidecar(tmp_path):
    """有段内素材表就**照表**挂图（2026-11-01 用户裁定，推翻设计 §3.4.1 的全量口径）。

    插件容量契约是**每次请求**（＝每段）9 张图 + 3 视频 + 3 音频（``lib/ref_images.py:8``
    ``MAX_REFERENCE_IMAGES = 9``），但 #448 起产品每段素材硬上限收到 4 张（规划、写段、
    打包共用 ``material_rules.SEGMENT_PICTURE_HARD_LIMIT``；官方 9 只是外部容量契约）。
    所以 13 张登记可以存在，但每段只挂本段用到的那些（≤4）；段内槽号从 1 连续，包内
    文件名 Picture{槽号}。

    这里钉的是「挂的是不是那几张」：段 1 用 5/9 号，包里 Picture1/Picture2 必须是
    台账里那两条语义名的正本（按字节比对，不看名字）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack
    from minimax_h3_prompt.director.prompts import write_segment_assets

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={
        i: "subject_definitions: x\n<Picture 1> 与 <Picture 2>" for i in range(1, 6)
    })
    records = []
    for number in range(1, 14):
        path = session_dir / "assets" / f"图{number}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + str(number).encode())
        records.append(_picture_record(f"图{number}", number, f"assets/图{number}.png"))
    _write_ledger(session_dir, records)
    write_segment_assets(session_dir, {
        index: [{"new": 1, "original": 5, "name": "图5"},
                {"new": 2, "original": 9, "name": "图9"}]
        for index in range(1, 6)
    })

    job, report = prepare_director_pack(session_dir, plan, settings=_settings())

    timeline = _pack_timeline(job)
    for position, segment in enumerate(timeline["segments"], 1):
        assert [ref["index"] for ref in segment["refs"]] == [0, 1], "只挂本段那两张"
        assert [ref["imageFile"] for ref in segment["refs"]] == [
            f"asset_groups/{position:02d}/Picture1.png",
            f"asset_groups/{position:02d}/Picture2.png",
        ]
    packed = job.pack_dir / "asset_groups" / "01" / "Picture1.png"
    assert packed.read_bytes() == (session_dir / "assets" / "图5.png").read_bytes(), \
        "槽号 1 必须是台账里 5 号那张：段词的 <Picture 1> 指的正是它"
    assert (job.pack_dir / "asset_groups" / "01" / "Picture2.png").read_bytes() == \
        (session_dir / "assets" / "图9.png").read_bytes()
    assert "≤ 4" in report and "2 张/段" in report, "出站要写清每段实际挂了几张"


def test_r2v_refuses_a_subset_naming_an_unregistered_asset(tmp_path):
    """段内素材表与台账对不上（换了版）→ 点名段号与素材名，不静默少挂一张。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack
    from minimax_h3_prompt.director.prompts import write_segment_assets

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan,
                           texts={i: "<Picture 1>" for i in range(1, 6)})
    _write_asset(session_dir / "assets" / "图1.png")
    _write_ledger(session_dir, [_picture_record("图1", 1, "assets/图1.png")])
    write_segment_assets(session_dir, {
        index: [{"new": 1, "original": 1, "name": "图9"}] for index in range(1, 6)
    })

    with pytest.raises(ValueError, match="第 1 段.*图9"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_r2v_with_a_budget_accepts_a_subset_inside_it(tmp_path):
    """有预算且每段子集都在预算里 → 照常打包，清单不出现「无预算」那句。

    预算按**段号**对齐：段 2 的预算可以比段 1 大，校验只看各段自己那一份。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    session_dir, plan = _r2v_with_subset(
        tmp_path, originals={1: [1], 2: [1, 2], 3: [2], 4: [3], 5: [1, 3]})
    _write_budget(session_dir, {
        1: [1], 2: [1, 2], 3: [2, 3], 4: [3], 5: [1, 2, 3]})

    job, report = prepare_director_pack(session_dir, plan, settings=_settings())

    assert [ref["index"] for ref in _pack_timeline(job)["segments"][1]["refs"]] == \
        [0, 1], "预算只做上限，不改变实际挂的那几张"
    assert "本会话无预算，未做预算校验" not in report, \
        "真校验过了就不能再说「未校验」——两句不许混成一句"


def test_r2v_refuses_a_subset_outside_the_budget(tmp_path):
    """子集里有预算外的图 → 点名段号与多出来的那张，不静默挂上去。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    session_dir, plan = _r2v_with_subset(
        tmp_path, originals={index: [1, 2] for index in range(1, 6)})
    # 只有第 3 段的预算装不下它的两张：按段号对齐，别段不能被牵连。
    _write_budget(session_dir, {
        1: [1, 2], 2: [1, 2], 3: [1], 4: [1, 2], 5: [1, 2]})

    with pytest.raises(ValueError, match="第 3 段.*图2") as caught:
        prepare_director_pack(session_dir, plan, settings=_settings())
    assert "预算" in str(caught.value)
    assert not (session_dir / "director" / "pack").exists(), "校验没过就不许落盘"


def test_r2v_with_a_budget_refuses_a_segment_without_a_subset_record(tmp_path):
    """有预算却没有该段子集记录 → 报错点名段号，不静默跳过校验。

    缺子集时打包器会按旧口径全量挂图，那条路绕开了预算门；「没核对」不能因为
    产物缺一块就变成「不在核对范围内」。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    session_dir, plan = _r2v_with_subset(
        tmp_path, originals={index: [1] for index in range(1, 5)})
    _write_budget(session_dir, {index: [1] for index in range(1, 6)})

    with pytest.raises(ValueError, match="第 5 段.*子集"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_r2v_without_a_budget_says_it_did_not_check(tmp_path):
    """旧会话（没有预算文件）照子集挂图，但清单固定写明「没校验」。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    session_dir, plan = _r2v_with_subset(
        tmp_path, originals={index: [1, 2] for index in range(1, 6)})

    job, report = prepare_director_pack(session_dir, plan, settings=_settings())

    assert [ref["index"] for ref in _pack_timeline(job)["segments"][0]["refs"]] == \
        [0, 1], "无预算不阻断，照子集挂图"
    assert "本会话无预算，未做预算校验" in report


def test_r2v_refuses_a_corrupt_budget_instead_of_calling_it_absent(tmp_path):
    """预算文件在但读不出 → 报错点名文件，不静默当成「旧会话没有预算」。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    session_dir, plan = _r2v_with_subset(
        tmp_path, originals={index: [1] for index in range(1, 6)})
    budget_path = session_dir / "director" / "asset-budget.json"
    budget_path.write_text('{"1": {"pictures": not-json', encoding="utf-8")

    with pytest.raises(ValueError, match="asset-budget.json"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_r2v_resolves_library_root_layout(tmp_path):
    """新布局台账（``library_root``）也要走 ``resolve_asset_path`` 这一个解析口。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={i: "<Picture 1>" for i in range(1, 6)})
    library = tmp_path / "素材库"
    _write_asset(library / "雨夜-abc123" / "Picture1-人物.png")
    _write_ledger(session_dir, [_picture_record("人物", 1, "雨夜-abc123/Picture1-人物.png")],
                  library_root=str(library))

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    assert (job.pack_dir / "asset_groups" / "01" / "Picture1.png").is_file()


def test_r2v_refuses_without_registered_pictures(tmp_path):
    """台账没登记图 → 拒绝打包并点名：段词里的 `<Picture N>` 会全部悬空。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={i: "<Picture 1>" for i in range(1, 6)})
    with pytest.raises(ValueError, match="素材台账"):
        prepare_director_pack(session_dir, plan, settings=_settings())
    assert not (session_dir / "director" / "pack").exists(), "校验没过就不许落盘"


def test_r2v_refuses_registered_picture_missing_on_disk(tmp_path):
    """登记了但盘上没有正本 → 点名是哪一张（标签 + 语义名 + 路径）。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={i: "<Picture 1>" for i in range(1, 6)})
    _write_ledger(session_dir, [_picture_record("人物 阿岚", 1, "assets/不存在.png")])
    with pytest.raises(ValueError, match="Picture 1"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_r2v_refuses_more_than_the_slot_limit(tmp_path):
    """约束 5 的素材侧：旧会话（无子集表）登记图超 4 就拒绝，且**点名段号**。

    旧口径每段都挂全量，所以超限的是**每一段**——报错要这么说，并把张数说清是
    台账全量，不能让人读成「某一段挂了 10 张」（#180 事故原话就是错的）。
    变异检验：把 ``material_rules.SEGMENT_PICTURE_HARD_LIMIT`` 放宽，这条立刻变红
    （10 张会被放行；每段 4 张是 #448 产品硬上限，不是官方 9 图外部契约）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={i: "<Picture 1>" for i in range(1, 6)})
    records = []
    for number in range(1, 11):
        _write_asset(session_dir / "assets" / f"图{number}.png")
        records.append(_picture_record(f"图{number}", number, f"assets/图{number}.png"))
    _write_ledger(session_dir, records)
    with pytest.raises(ValueError) as caught:
        prepare_director_pack(session_dir, plan, settings=_settings())
    message = str(caught.value)
    assert "第 1–5 段" in message, "要点名是哪几段超限"
    assert "按旧会话口径整份台账挂图" in message
    assert "台账全量，不是任何一段的张数" in message


def test_r2v_refuses_a_prompt_referencing_an_unregistered_slot(tmp_path):
    """段词引用 `<Picture 5>` 但只登记了 3 张 → 点名段号与槽号。

    这类悬空引用插件不会报错（它会按槽位顺序补前缀），跑出来是「主体换了张图」。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={
        1: "<Picture 1> 与 <Picture 5>", 2: "<Picture 1>", 3: "<Picture 1>",
        4: "<Picture 1>", 5: "<Picture 1>",
    })
    records = []
    for number in range(1, 4):
        _write_asset(session_dir / "assets" / f"图{number}.png")
        records.append(_picture_record(f"图{number}", number, f"assets/图{number}.png"))
    _write_ledger(session_dir, records)
    with pytest.raises(ValueError, match="第 1 段.*Picture 5"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_i2v_opening_requires_its_start_image(tmp_path):
    """i2v 开场缺 ``director/assets/01/start.png`` → 拒绝并点名段号。

    插件侧依据 ``gen_timeline.py:304-310``：i2v 段没有源图会在**建计划阶段**抛
    ``Segment #N has no source image``（不是静默降级成文生视频）。打包前拦下，用户
    才不会导入后只看到一句英文报错。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("i2v")
    session_dir = _session(tmp_path, plan)
    with pytest.raises(ValueError, match="第 1 段.*start"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_i2v_writes_gen_image_and_image_file_for_its_only_segment(tmp_path):
    """i2v 单段：那一段的首图进 ``genImage`` + 段级 ``imageFile``（**不写 startImage**）。

    写两处不同内容会静默丢一张：导出时都落 ``asset_groups/NN/start.<ext>``
    （``pack.py:237-242``）。单段制的依据是插件执行分支——i2v 每段都必须自带源图、
    且只要有首帧就跳过段间引导（ADR 0026 修订版）；多段 i2v 现在由规划期拒绝，
    所以包里不可能再出现「第 2 段没有源图」那种被插件当场拒绝的形态。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("i2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    timeline = _pack_timeline(job)
    assert len(timeline["segments"]) == 1
    opening = timeline["segments"][0]
    assert opening["genImage"]["imageFile"] == "asset_groups/01/start.png"
    assert opening["genImage"]["fileName"] == "start.png"
    assert opening["imageFile"] == "asset_groups/01/start.png"
    assert opening["startImage"] is None and opening["endImage"] is None
    assert (job.pack_dir / "asset_groups" / "01" / "start.png").is_file()


def test_i2v_multi_segment_mounts_each_segments_own_start_image(tmp_path):
    """#383 AC1：i2v 每段挂 ``assets/NN/start``，写 ``genImage``/``imageFile``、
    关引导、不给尾帧。

    两张图内容不同，才能证明每段挂的是**自己那一张**（同图复制两次也会让「挂上了」
    的断言变绿，但第 2 段画面就错了）。i2v 每段必须自带源图、带首帧就强制关引导是
    插件事实（ADR 0043；``executor_core.py:851-856``），所以段间只有硬切。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = parse_director_plan(_I2V_MULTI_PLAN_JSON, _I2V_MULTI_TOTAL_S, mode="i2v")
    session_dir = _session(tmp_path, plan)
    first = _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    second = _write_asset(session_dir / "director" / "assets" / "02" / "start.png")
    first.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
    second.write_bytes(b"\x89PNG\r\n\x1a\nsecond")

    job, report = prepare_director_pack(session_dir, plan, settings=_settings())
    timeline = _pack_timeline(job)

    assert len(timeline["segments"]) == 2, "i2v 多段：两段都要进包"
    # 项目段类型**不进插件包**（ADR 0043 决定 4），只派生任务类型与引导开关；硬切
    # 语义在这里就是 taskType=i2v + continuityFromPrev=false + 每段自带首帧。
    assert [row["taskType"] for row in timeline["segments"]] == ["i2v", "i2v"]
    assert [row["continuityFromPrev"] for row in timeline["segments"]] == [False, False], \
        "硬切段与开场段都无段间引导：i2v 带首帧图时插件强制关引导"
    for position, row in enumerate(timeline["segments"], 1):
        assert row["genImage"]["imageFile"] == f"asset_groups/{position:02d}/start.png"
        assert row["genImage"]["fileName"] == "start.png"
        assert row["imageFile"] == f"asset_groups/{position:02d}/start.png"
        assert row["startImage"] is None, "i2v 认 genImage，不写 startImage"
        assert row["endImage"] is None, "硬切段只给本段首帧，不给尾帧"
    assert (job.pack_dir / "asset_groups" / "01" / "start.png").read_bytes() == \
        b"\x89PNG\r\n\x1a\nfirst", "第 1 段挂的不是自己那张图"
    assert (job.pack_dir / "asset_groups" / "02" / "start.png").read_bytes() == \
        b"\x89PNG\r\n\x1a\nsecond", "第 2 段挂的不是自己那张图"
    assert "段2 硬切" in report and "asset_groups/02/start.png" in report


def test_i2v_multi_segment_missing_start_names_the_segment_and_expected_path(tmp_path):
    """#383 AC2：缺第 k 段图时点名段号与期望落点，且**一个文件都不写**。

    第 2 段是硬切段，但漏图同样是打包期错误：缺图的 i2v 段会被插件在建计划阶段
    拒绝（``Segment #N has no source image``），不能等导入后才发现。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = parse_director_plan(_I2V_MULTI_PLAN_JSON, _I2V_MULTI_TOTAL_S, mode="i2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")

    with pytest.raises(ValueError) as caught:
        prepare_director_pack(session_dir, plan, settings=_settings())

    message = str(caught.value)
    assert "第 2 段" in message, message
    assert "assets" in message and "02" in message and "start" in message, message
    assert not (session_dir / "director" / "pack").exists(), "校验没过就不许落盘"


def test_i2v_pack_rejects_a_second_segment_that_is_not_hard_cut(tmp_path):
    """#383 AC4：打包器自己的段类型闸门对 i2v 多段生效（不依赖规划器先拦）。

    段表**绕过规划器**直接构造：第 2 段写成 ``continue`` 是「起点接上一段终点」的
    声明，i2v 带首帧图时插件会强制关引导、静默硬切——正是要在打包前点名拒绝的。
    """
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
    from minimax_h3_prompt.director.pack import prepare_director_pack

    opening = DirectorSegment(index=1, type="opening", guided=False, start_frame=0,
                              end_frame=107, declared_frames=107, export_frames=107,
                              summary="s", end_hook="h", give_images=("first",))
    cont = DirectorSegment(index=2, type="continue", guided=True, start_frame=107,
                           end_frame=248, declared_frames=141, export_frames=153,
                           summary="s", end_hook="h", give_images=())
    plan = DirectorPlan(mode="i2v", total_frames=260, segments=(opening, cont))
    session_dir = _session(tmp_path, plan)

    with pytest.raises(ValueError, match="第 2 段.*hard_cut"):
        prepare_director_pack(session_dir, plan, settings=_settings())
    assert not (session_dir / "director" / "pack").exists()


def test_other_modes_keep_their_media_layout_after_i2v_multisegment_support(tmp_path):
    """#383 AC3：i2v 逐段挂图**不许**串到 t2v/fl2v/r2v。

    这条与改动前后的全文快照互为印证（快照证明逐字节；这里把「不串线」钉成常驻断言）：
    t2v 一个媒体都不带；fl2v 只有开场段有首/尾帧；r2v 每段只有参考图、没有首帧。
    若 i2v 的新分支误用了 ``plan.mode in (...)`` 的旧形态，三种模式会在这里当场变红。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    t2v_plan = _plan("t2v")
    t2v_session = _session(tmp_path / "t2v", t2v_plan)
    _write_asset(t2v_session / "director" / "assets" / "01" / "start.png")
    t2v_job, _ = prepare_director_pack(t2v_session, t2v_plan, settings=_settings())
    for row in _pack_timeline(t2v_job)["segments"]:
        assert row["genImage"] == {"imageFile": "", "fileName": ""}
        assert row["imageFile"] == "" and row["endImage"] is None
    assert [name for name in _zip_names(t2v_job)
            if name.startswith("asset_groups/") and not name.endswith("group.json")] == []

    fl2v_plan = _plan("fl2v")
    fl2v_session = _session(tmp_path / "fl2v", fl2v_plan)
    _write_asset(fl2v_session / "director" / "assets" / "01" / "start.png")
    _write_asset(fl2v_session / "director" / "assets" / "01" / "end.png")
    fl2v_job, _ = prepare_director_pack(fl2v_session, fl2v_plan, settings=_settings())
    fl2v_rows = _pack_timeline(fl2v_job)["segments"]
    assert fl2v_rows[0]["genImage"]["imageFile"] == "asset_groups/01/start.png"
    assert fl2v_rows[0]["endImage"]["imageFile"] == "asset_groups/01/end.png"
    for row in fl2v_rows[1:]:
        assert row["genImage"] == {"imageFile": "", "fileName": ""}
        assert row["imageFile"] == "" and row["endImage"] is None

    r2v_plan = _plan("r2v")
    r2v_session = _session(tmp_path / "r2v", r2v_plan)
    records = []
    for number in range(1, 4):
        _write_asset(r2v_session / "assets" / f"图{number}.png")
        records.append(_picture_record(f"图{number}", number, f"assets/图{number}.png"))
    _write_ledger(r2v_session, records)
    r2v_job, _ = prepare_director_pack(r2v_session, r2v_plan, settings=_settings())
    for row in _pack_timeline(r2v_job)["segments"]:
        assert [ref["index"] for ref in row["refs"]] == [0, 1, 2]
        assert row["genImage"] == {"imageFile": "", "fileName": ""}
        assert row["imageFile"] == "" and row["endImage"] is None


def test_fl2v_writes_shots_and_segments_with_first_and_last_fields(tmp_path):
    """fl2v：``timelineMode=fl2v``、``shots`` 与 ``segments`` 两处同源，无 ``startImage``。

    UI 以 ``shots`` 为准、后端只读 ``segments``（研究笔记 §3.2）：两处说法不一致时
    导入后画面与提示词各按一份走。段级用 ``genImage``（首帧）+ ``endImage``（尾帧）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("fl2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    _write_asset(session_dir / "director" / "assets" / "01" / "end.png")

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    timeline = _pack_timeline(job)
    assert timeline["timelineMode"] == "fl2v"
    assert timeline["editMode"] == "segment"
    assert len(timeline["shots"]) == len(timeline["segments"]) == 5
    opening = timeline["segments"][0]
    assert opening["genImage"]["imageFile"] == "asset_groups/01/start.png"
    assert opening["endImage"]["imageFile"] == "asset_groups/01/end.png"
    assert opening["startImage"] is None, "fl2v 段级没有 startImage 这个槽（会与 genImage 撞名）"
    assert opening["negativePrompt"] == "bad video"
    shot = timeline["shots"][0]
    assert shot["startImage"]["imageFile"] == "asset_groups/01/start.png"
    assert shot["endImage"]["imageFile"] == "asset_groups/01/end.png"
    assert shot["durationSec"] == 4.0 and shot["frameCount"] == 107


def test_single_segment_fl2v_uses_the_film_end_image_as_its_end(tmp_path):
    """单段 fl2v：全片尾帧（``assets/film-end.png``）就是这一段的终点画面。

    依据是首尾帧路线：「用户提交的尾帧 = 末段落到的画面」（``segment_prompts.py:666``）。
    单段时末段就是开场段，所以打包把它挂成这一段 的 ``endImage``——否则用户按提示词
    辛苦生成的尾帧在单段片子上没有任何落点。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = parse_director_plan(_I2V_PLAN_JSON, _I2V_TOTAL_S, mode="fl2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    _write_asset(session_dir / "director" / "assets" / "film-end.png")

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())

    opening = _pack_timeline(job)["segments"][0]
    assert opening["endImage"]["imageFile"] == "asset_groups/01/end.png"
    assert (job.pack_dir / "asset_groups" / "01" / "end.png").is_file()


def test_multi_segment_fl2v_does_not_hang_the_film_end_on_the_opening(tmp_path):
    """多段 fl2v：全片尾帧**不许**被挂到第 1 段。

    2026-10-30 实跑现场：4 段各 5 秒的片子，向导把 20 秒处的「隧道深处」当成了
    第 1 段的终点画面——第 1 段要在 5 秒里跑完整片。多段时它属于最后一段，
    由用户在导演台 UI 里挂（设计 §3.4.1 第 3 条）。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("fl2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    _write_asset(session_dir / "director" / "assets" / "film-end.png")

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())

    opening = _pack_timeline(job)["segments"][0]
    assert opening["endImage"] is None, "全片尾帧被挂到第 1 段了（它属于最后一段）"


def test_fl2v_end_image_is_optional(tmp_path):
    """fl2v 的尾帧可选（官方允许只给首帧）：只给 start.png 也要能打包。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("fl2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    opening = _pack_timeline(job)["segments"][0]
    assert opening["endImage"] is None
    assert opening["genImage"]["imageFile"] == "asset_groups/01/start.png"


def test_t2v_pack_ignores_images_left_in_the_session(tmp_path):
    """t2v 没有任何图槽：段目录里放着图，包内也不带媒体（#199／#200）。

    ``pack._plan_media`` 早就对 t2v 返回空媒体；这条把它钉在包的**可观察产物**上——
    用户误放一个文件时，包不该因此变样，段词也不该被引向一张不存在的图。
    各条媒体路径都放一张，任何一种被挑进包都会让这条变红。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    session_dir = _session(tmp_path, plan)
    _write_asset(session_dir / "director" / "assets" / "01" / "start.png")
    _write_asset(session_dir / "director" / "assets" / "01" / "end.png")
    _write_asset(session_dir / "director" / "assets" / "film-end.png")
    _write_asset(session_dir / "assets" / "图1.png")

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())

    # 段目录下的 group.json 是结构件，不是媒体：媒体只看它之外的包内文件。
    packed_media = [name for name in _zip_names(job)
                    if name.startswith("asset_groups/") and not name.endswith("/group.json")]
    assert packed_media == [], f"t2v 包内带了媒体：{packed_media}"
    for position in range(1, 6):
        files = sorted(path.name for path in
                       (job.pack_dir / "asset_groups" / f"{position:02d}").iterdir())
        assert files == ["group.json"], (position, files)
    for segment in _pack_timeline(job)["segments"]:
        assert segment["refs"] == []
        assert segment["genImage"] == {"imageFile": "", "fileName": ""}
        assert segment["startImage"] is None and segment["endImage"] is None


def test_repacking_replaces_the_pack_dir_so_stale_media_does_not_survive(tmp_path):
    """重打一次包必须清掉上一轮的媒体：残留的 Picture3 会被导入侧一起拷进 input。

    复用同一个 GEN 目录时，包目录是整份覆盖的（``_write_pack`` 先删再写）；这条钉住
    它——「旧图还在、新包没提它」正是 #58 复审里「复用目录吞掉账」的镜像形态。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("r2v")
    session_dir = _session(tmp_path, plan, texts={i: "<Picture 1>" for i in range(1, 6)})
    for number in range(1, 4):
        _write_asset(session_dir / "assets" / f"图{number}.png")
    _write_ledger(session_dir, [
        _picture_record(f"图{n}", n, f"assets/图{n}.png") for n in range(1, 4)])
    prepare_director_pack(session_dir, plan, settings=_settings())
    assert (session_dir / "director" / "pack" / "asset_groups" / "01" / "Picture3.png").exists()

    _write_ledger(session_dir, [
        _picture_record(f"图{n}", n, f"assets/图{n}.png") for n in range(1, 3)])
    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    assert not (job.pack_dir / "asset_groups" / "01" / "Picture3.png").exists()
    assert all("Picture3" not in name for name in _zip_names(job))


def test_camera_cut_segment_ships_continuity_from_prev_false(tmp_path):
    """#142：包内切镜段必须写 ``continuityFromPrev=false``，续接段才是 true。

    插件在字段**缺失**时才默认 true（``segment_continuity.py:210-231``）。本仓的包
    一旦漏写或写反，硬切会被当续接执行：多出 12 帧「保完整」尾、帧数判定必挂
    （#137 A/B 段2 实测 136 帧／累计 311）。这条钉住**包侧**契约；插件导入后是否丢
    字段（#142 的另一半）需要 ComfyUI 现场，本用例不声称覆盖。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    text = json.dumps({"segments": [
        {"start_s": 0, "end_s": 6, "type": "opening", "summary": "a", "end_hook": "h1"},
        {"start_s": 6, "end_s": 12, "type": "continue", "summary": "b", "end_hook": "h2"},
        {"start_s": 12, "end_s": 18, "type": "camera_cut", "summary": "c", "end_hook": "h3"},
    ]}, ensure_ascii=False)
    plan = parse_director_plan(text, 18.0, mode="t2v")
    session_dir = _session(tmp_path, plan)

    job, _ = prepare_director_pack(session_dir, plan, settings=_settings())
    timeline = _pack_timeline(job)

    assert [s["continuityFromPrev"] for s in timeline["segments"]] == [False, True, False], \
        "continuityFromPrev 必须按段类型派生：切镜/开场 false，续接 true"


def test_cancelled_modes_are_refused_with_only_four_values(tmp_path):
    """v2v/rv2v/mixed 已取消（#170）：打包器自己的模式闸门必须独立咬住，且只列四值。

    段表**绕过规划器**直接构造：规划器本来就拒绝这三个模式，而打包器不能依赖
    「上游一定拦住」——它自己的模式闸门必须独立咬得住（本仓「规则在、接线不在」）。
    """
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
    from minimax_h3_prompt.director.pack import prepare_director_pack

    segment = DirectorSegment(index=1, type="opening", guided=False, start_frame=0,
                              end_frame=107, declared_frames=107, export_frames=107,
                              summary="s", end_hook="h", give_images=("first",))
    for mode in ("v2v", "rv2v", "mixed"):
        plan = DirectorPlan(mode=mode, total_frames=107, segments=(segment,))
        session_dir = _session(tmp_path / mode, plan)
        with pytest.raises(ValueError) as excinfo:
            prepare_director_pack(session_dir, plan, settings=_settings())
        message = str(excinfo.value)
        assert "模式无效" in message
        assert "t2v/i2v/fl2v/r2v 之一" in message
        assert message.count(mode) == 1, message
        for gone in ("二期", "#109", "#110"):
            assert gone not in message, message


def test_first_segment_must_be_an_opening_even_outside_the_planner(tmp_path):
    """首段不是开场就拒绝：i2v/fl2v 的首图会挂到「起点在上一段终点」的段上。

    与 ``frames.validate_segment_types`` 同一份真源——打包器被直接调用时（续跑拼表、
    外部脚本）也不能绕过这条结构性约束。
    """
    from minimax_h3_prompt.director.frames import DirectorPlan, DirectorSegment
    from minimax_h3_prompt.director.pack import prepare_director_pack

    segment = DirectorSegment(index=1, type="continue", guided=True, start_frame=0,
                              end_frame=153, declared_frames=141, export_frames=153,
                              summary="s", end_hook="h", give_images=())
    plan = DirectorPlan(mode="t2v", total_frames=153, segments=(segment,))
    session_dir = _session(tmp_path, plan)
    with pytest.raises(ValueError, match="开场|opening"):
        prepare_director_pack(session_dir, plan, settings=_settings())


# ---------------------------------------------------------------------------
# 八条装配约束：逐条拒绝路径 + 变异检验
# ---------------------------------------------------------------------------

def test_constraint_1_pack_paths_reject_non_ascii_and_escaping_names():
    """约束 1：非 ASCII / 绝对路径 / ``..`` 一律拒绝（插件导入直接拒包，``pack.py:673``）。

    变异检验：把空格或中文加进 ``ASCII_PATH_ALLOWED``，前两组断言立刻变红
    （下一条用例用程序化的方式证明这层绑定）。
    """
    from minimax_h3_prompt.director.pack import validate_pack_paths

    validate_pack_paths(["pack.json", "asset_groups/01/Picture1.png"])
    for bad in ("asset_groups/01/画面1.png", "asset_groups/01/a b.png",
                "../pack.json", "/etc/passwd", ""):
        with pytest.raises(ValueError, match="ASCII|非 ASCII"):
            validate_pack_paths([bad])


def test_constraint_1_ascii_guard_is_bound_to_the_character_set(monkeypatch):
    """ASCII 白名单**从常量派生**：放宽字符集后同一个坏路径会被放行（守卫不再咬）。

    这条是变异检验本身：只要守卫还把「空格」判成非法，放宽常量就必然让断言翻面。
    """
    from minimax_h3_prompt.director import pack

    assert pack.is_ascii_pack_path("a b.png") is False
    widened = re.compile("^[" + re.escape(pack.ASCII_PATH_ALLOWED + " ") + "]+$")
    monkeypatch.setattr(pack, "_PACK_PATH_RE", widened)
    assert pack.is_ascii_pack_path("a b.png") is True


def test_constraint_2_common_enabled_must_be_literally_false():
    """约束 2：两处都得是 ``False``；缺键（None）同样算违规。"""
    from minimax_h3_prompt.director.pack import validate_common_disabled

    validate_common_disabled({"commonEnabled": False}, {"global": {"commonEnabled": False}})
    with pytest.raises(ValueError, match="commonEnabled"):
        validate_common_disabled({"commonEnabled": True}, {"global": {"commonEnabled": False}})
    with pytest.raises(ValueError, match="commonEnabled"):
        validate_common_disabled({"commonEnabled": False}, {"global": {"commonEnabled": True}})
    with pytest.raises(ValueError, match="commonEnabled"):
        validate_common_disabled({}, {"global": {}})


def test_constraint_2_guard_bites_when_the_switch_flips(monkeypatch, tmp_path):
    """变异检验：把 ``COMMON_ENABLED`` 改成 True，打包当场报错（不是产出错包）。"""
    from minimax_h3_prompt.director import pack

    plan = _plan("t2v")
    session_dir = _session(tmp_path, plan)
    monkeypatch.setattr(pack, "COMMON_ENABLED", True)
    with pytest.raises(ValueError, match="commonEnabled"):
        pack.prepare_director_pack(session_dir, plan, settings=_settings())
    assert not (session_dir / "director" / "pack").exists()


def test_constraint_3_canvas_must_be_32_aligned():
    """约束 3：宽高都是 32 的倍数；非正整数也拒绝（bool 是 int 的子类，要单独挡）。"""
    from minimax_h3_prompt.director.pack import validate_canvas

    validate_canvas(736, 1280)
    for width, height in ((720, 1280), (736, 1279), (700, 480), (0, 480)):
        with pytest.raises(ValueError):
            validate_canvas(width, height)
    with pytest.raises(ValueError):
        validate_canvas(True, 1280)


def test_constraint_3_canvas_guard_follows_the_alignment_constant(monkeypatch):
    """变异检验：把 ``CANVAS_ALIGN`` 改成 16，720 立刻从「拒绝」变成「放行」。"""
    from minimax_h3_prompt.director import pack

    with pytest.raises(ValueError):
        pack.validate_canvas(720, 480)
    monkeypatch.setattr(pack, "CANVAS_ALIGN", 16)
    pack.validate_canvas(720, 480)  # 720 % 16 == 0


def test_constraint_4_ref_image_size_only_match_or_max():
    """约束 4：其它档在官方节点上会被静默归一成 match（``plan.py:101-107``）。"""
    from minimax_h3_prompt.director.pack import validate_ref_image_size

    for good in ("match", "max"):
        validate_ref_image_size(good)
    for bad in ("1024", "1280", "Max", "", "MAX"):
        with pytest.raises(ValueError, match="refImageSize"):
            validate_ref_image_size(bad)


def test_constraint_4_guard_follows_the_allowed_set(monkeypatch):
    """变异检验：往允许集合里加 ``1024``，原来被拒的值立刻放行。"""
    from minimax_h3_prompt.director import pack

    with pytest.raises(ValueError):
        pack.validate_ref_image_size("1024")
    monkeypatch.setattr(pack, "REF_IMAGE_SIZES", ("match", "max", "1024"))
    pack.validate_ref_image_size("1024")


def test_constraint_5_reference_capacity_and_slot_continuity():
    """约束 5：每段 ≤ 4 张（#448 共用素材规则硬上限）、index 从 0 连续。"""
    from minimax_h3_prompt.director.pack import validate_reference_capacity

    four = {"id": "seg01", "refs": [{"index": i} for i in range(4)]}
    validate_reference_capacity([four])
    five = {"id": "seg01", "refs": [{"index": i} for i in range(5)]}
    with pytest.raises(ValueError, match="4"):
        validate_reference_capacity([five])
    gapped = {"id": "seg02", "refs": [{"index": 0}, {"index": 2}]}
    with pytest.raises(ValueError, match="连续"):
        validate_reference_capacity([gapped])


def test_constraint_5_guard_follows_the_slot_limit(monkeypatch):
    """变异检验：上限改成 12 后 10 张放行——上限必须从常量取，不许在判据里重抄 4。"""
    from minimax_h3_prompt.director import pack

    ten = {"id": "seg01", "refs": [{"index": i} for i in range(10)]}
    with pytest.raises(ValueError):
        pack.validate_reference_capacity([ten])
    monkeypatch.setattr(pack, "PICTURE_SLOT_LIMIT", 12)
    pack.validate_reference_capacity([ten])


def test_gen_and_start_image_conflicts_are_rejected():
    """同段给出内容不同的 ``genImage`` 与 ``startImage``：导出时后一张会静默消失。

    报错必须点名**段号与两个文件名**——只写「冲突」用户没法定位是哪一段的哪两张图。
    """
    from minimax_h3_prompt.director.pack import validate_segment_media_fields

    validate_segment_media_fields([{
        "id": "seg01",
        "genImage": {"imageFile": "asset_groups/01/start.png"},
        "startImage": {"imageFile": "asset_groups/01/start.png"},
    }])
    with pytest.raises(ValueError) as caught:
        validate_segment_media_fields([{
            "id": "seg01",
            "genImage": {"imageFile": "asset_groups/01/start.png"},
            "startImage": {"imageFile": "asset_groups/01/other.png"},
        }])
    message = str(caught.value)
    assert "seg01" in message, message
    assert "asset_groups/01/start.png" in message, message
    assert "asset_groups/01/other.png" in message, message


def test_constraint_7_output_requires_every_continuity_setting():
    """设计 §3.4 约束 7：五条配置缺一不可，且生成类 ``output.mode`` 必须是 fixed。"""
    from minimax_h3_prompt.director.pack import REQUIRED_OUTPUT, validate_output_config

    good = {**REQUIRED_OUTPUT, "continuityMode": "guide", "mode": "fixed"}
    validate_output_config(good)
    for key in REQUIRED_OUTPUT:
        broken = dict(good)
        broken.pop(key)
        with pytest.raises(ValueError, match="output"):
            validate_output_config(broken)
    with pytest.raises(ValueError, match="continuityMode"):
        validate_output_config({**good, "continuityMode": ""})
    with pytest.raises(ValueError, match="fixed"):
        validate_output_config({**good, "mode": "long_edge"})


def test_constraint_7_guard_follows_the_required_map(monkeypatch):
    """变异检验：从必备表里删掉 ``continuityKeepTail``，缺它就不再报错。"""
    from minimax_h3_prompt.director import pack

    broken = {"continuityEnabled": True, "continuityOverlapFrames": 22,
              "exportMode": "all", "continuityMode": "guide", "mode": "fixed"}
    with pytest.raises(ValueError):
        pack.validate_output_config(broken)
    monkeypatch.setattr(pack, "REQUIRED_OUTPUT", {
        "continuityEnabled": True,
        "continuityOverlapFrames": 22,
        "exportMode": "all",
    })
    pack.validate_output_config(broken)


def test_pack_settings_are_checked_before_anything_is_written(tmp_path):
    """画布/参考图尺寸不合格时**一个文件都不许写**（票面：不得先写包后校验）。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    session_dir = _session(tmp_path, plan)
    with pytest.raises(ValueError, match="32"):
        prepare_director_pack(session_dir, plan, settings=_settings(width=720))
    with pytest.raises(ValueError, match="refImageSize"):
        prepare_director_pack(session_dir, plan, settings=_settings(ref_image_size="1024"))
    assert not (session_dir / "director" / "pack").exists()


def test_missing_segment_prompt_stops_the_pack_by_number(tmp_path):
    """段提示词文件缺失 → 点名段号（半份段表打出来的包会缺段内容）。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    session_dir = _session(tmp_path, plan)
    director_prompts.segment_path(session_dir, 4).unlink()
    with pytest.raises(ValueError, match="第 4 段"):
        prepare_director_pack(session_dir, plan, settings=_settings())


def test_empty_segment_prompt_is_refused_by_number(tmp_path):
    """空段词会被插件回落成全局提示词（全局词我们也留空）——本段内容静默丢失。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    session_dir = _session(tmp_path, plan)
    director_prompts.segment_path(session_dir, 2).write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="第 2 段.*空"):
        prepare_director_pack(session_dir, plan, settings=_settings())


# ---------------------------------------------------------------------------
# 配置：画布与参考图尺寸从 config/agent.yaml 的 director 节读（不写死在模块里）
# ---------------------------------------------------------------------------

def test_director_settings_are_read_from_config_and_canvas_aligned():
    """默认 736×1280、refImageSize=match、refMaxSize=864，且画布 32 对齐（设计 §4）。

    ``match`` 是插件与官方节点的默认值（2026-10-29 用户裁定）；``max`` 是备选旋钮，
    改 ``config/agent.yaml`` 一行即可——这条断言钉的是「发出去的默认值」。
    """
    from minimax_h3_prompt.config import config

    settings = config.director_settings()
    assert (settings.width, settings.height) == (736, 1280)
    assert settings.width % 32 == 0 and settings.height % 32 == 0
    assert settings.ref_image_size == "match"
    assert settings.ref_max_size == 864


def test_director_settings_reject_bad_config_values(monkeypatch):
    """配置写错（非 32 对齐 / 非法 refImageSize）**读的时候就报错**，不许带到包里。"""
    from minimax_h3_prompt import config as config_module

    config = config_module.config
    monkeypatch.setitem(config.raw, "director", {"width": 720, "height": 1280})
    with pytest.raises(ValueError, match="32"):
        config.director_settings()
    monkeypatch.setitem(config.raw, "director",
                        {"width": 736, "height": 1280, "ref_image_size": "1024"})
    with pytest.raises(ValueError, match="refImageSize"):
        config.director_settings()


# ---------------------------------------------------------------------------
# Brief 新字段：会话开头问一次，落 Brief，重启后读回（设计 §4）
# ---------------------------------------------------------------------------

def _director_brief(**overrides):
    from minimax_h3_prompt.brief_parser import Brief

    values = dict(mode="director", variant="T2VA", director_mode="t2v",
                  duration=30.0, plot="雨夜旧信")
    values.update(overrides)
    return Brief(**values)


def test_brief_roundtrips_the_director_pack_settings(tmp_path):
    """三个字段逐个进 ``_brief_to_dict``/``_brief_from_dict``：漏一个＝重启后丢答案。"""
    from minimax_h3_prompt.session_store import load_session, save_session

    brief = _director_brief(director_node_id="42", director_cache_name="雨夜",
                            director_continuity_mode="continue")
    save_session(tmp_path / "GEN001", brief, {})
    loaded = load_session(tmp_path / "GEN001")
    assert loaded is not None
    assert loaded.brief.director_node_id == "42"
    assert loaded.brief.director_cache_name == "雨夜"
    assert loaded.brief.director_continuity_mode == "continue"


def test_non_director_route_may_not_carry_director_pack_settings(tmp_path):
    """非导演台路线带着这些值 → 读回报错（``_director_mode_from_dict`` 的严格口径）。"""
    from minimax_h3_prompt.session_store import load_session, save_session

    save_session(tmp_path / "GEN002", _director_brief(mode="base", director_mode="",
                                                      director_node_id="42"), {})
    with pytest.raises(ValueError, match="director_node_id"):
        load_session(tmp_path / "GEN002")


def test_bad_director_continuity_mode_is_refused_on_read(tmp_path):
    """引导模式是精确数据：``Guide`` 这类大小写变体不许静默扶正。"""
    from minimax_h3_prompt.session_store import load_session, save_session

    save_session(tmp_path / "GEN003",
                 _director_brief(director_continuity_mode="Guide"), {})
    with pytest.raises(ValueError, match="continuity"):
        load_session(tmp_path / "GEN003")


# ---------------------------------------------------------------------------
# 向导接线：问一次 → 写段之后打包 → 出站清单；失败大声报错并返回非零
# ---------------------------------------------------------------------------

# 写段桩：t2v/i2v/fl2v 的官方三字段外壳。#185 起内容不合格会硬失败（坏段只进
# ``.rejected.md``），所以打包流程的桩必须是**合格**段词，否则用例测的就不是打包了。
_SINGLE_BODY = """integrated_multimodal_description:
[Shot 1] A woman in a grey trench coat steps under the awning.
[Shot 2] The camera pushes in until her face fills the frame.

overall_soundscape:
Rain drums on the metal awning; footsteps on wet concrete.

non_diegetic_music:
N/A
"""


class _FlowLLM:
    """规划与写段共用一个模型（真实流程也是同一个网关，按角色名分派）。"""

    def __init__(self, mode: str):
        # i2v 是单段模式（ADR 0026 修订版）：整片＝那一段，所以喂给它的规划回复也必须
        # 是一段式。拿 30 秒五段喂 i2v，现在会在调模型之前就被时长/段数闸拦下。
        if mode == "i2v":
            self.plan_json, self.total_s = _I2V_PLAN_JSON, _I2V_TOTAL_S
        else:
            self.plan_json, self.total_s = _PLAN_JSON, 30.0
        self.plan = parse_director_plan(self.plan_json, self.total_s, mode=mode)
        self.requests: list[str] = []

    def invoke(self, request, config=None):
        self.requests.append(request)
        if "分段规划师" in request:
            return self.plan_json
        return _SINGLE_BODY


def _wizard_session(tmp_path: Path, mode: str = "t2v", **brief_overrides):
    from minimax_h3_prompt.session_store import SessionState

    return SessionState(
        directory=tmp_path / "GEN001",
        brief=_director_brief(director_mode=mode, **brief_overrides),
        stage_state={"shot_table": "分镜表：[Shot 1] 雨夜便利店……"},
        status="awaiting_frames",
    )


def _stub_llm(monkeypatch, mode: str) -> "_FlowLLM":
    from minimax_h3_prompt import model_factory

    llm = _FlowLLM(mode)
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: llm)
    return llm


def test_wizard_asks_pack_settings_once_and_saves_them(tmp_path, monkeypatch, capsys):
    """进导演台流程时把节点 id / 缓存名 / 引导模式问一次并落 Brief。

    节点 id 必填（缓存目录名是「缓存名_节点id」，缺了就找不到缓存）；空输入重问，
    不许静默留空。三个答案必须进会话文件——重启续接不该再问一遍。
    """
    from minimax_h3_prompt.session_store import load_session
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "t2v")
    session = _wizard_session(tmp_path)
    answers = iter(["", "42", "雨夜", ""])
    asked: list[str] = []

    def fake_prompt(text: str) -> str:
        asked.append(text)
        # #106 的陪跑首问（有要重跑的段吗）：本文件只测打包参数，不重跑任何段。
        # 按问题文本作答，别往下面的答案表里追加——那张表按次序取，多一问就整体错位。
        if "有要重跑的段吗" in text:
            return ""
        # #105 起打包之后会接着逐段陪跑（要用户回导演台跑再回车）。本文件测的是
        # **打包参数问答**，陪跑一进来就输入 q 停下，别让它去读真的 stdin。
        if "成片视频路径" in text:
            return "q"
        return next(answers)

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    assert wizard._run_director_flow(session) == 0
    pack_questions = [q for q in asked if any(key in q for key in (
        "unique_id", "段缓存名", "段间引导模式"))]
    assert len(pack_questions) == 4, "节点 id 空输入必须重问一次（其余各问一次）"
    loaded = load_session(session.directory)
    assert loaded is not None
    assert loaded.brief.director_node_id == "42"
    assert loaded.brief.director_cache_name == "雨夜"
    assert loaded.brief.director_continuity_mode == "guide"  # 回车 = 官方基线
    capsys.readouterr()


def test_wizard_packs_the_answered_film_size_and_tells_the_node(tmp_path, monkeypatch, capsys):
    """#161 接线：向导答的成片画幅要进包 ``output``，并在打包后交代节点。

    「规则在、接线不在」的守卫：``film_canvas`` 的纯函数用例只证明算法对；这条证明
    ``_run_director_flow`` 真的拿它打包、真的把节点设置打给用户。样本故意用 1920×1088
    （与 ``config/agent.yaml`` 默认的 736×1280 不同），让「没接线」也能测红。
    """
    import json

    from minimax_h3_prompt.image_config import (
        canonical_image_model, load_frame_image_model)
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "t2v")
    family = canonical_image_model(load_frame_image_model())
    session = _wizard_session(tmp_path, canvases={family: (1920, 1088)})
    answers = iter(["42", "雨夜", ""])

    def fake_prompt(text: str) -> str:
        if "有要重跑的段吗" in text:
            return ""
        if "成片视频路径" in text:
            return "q"
        return next(answers)

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    assert wizard._run_director_flow(session) == 0
    out = capsys.readouterr().out

    timeline = json.loads(
        (session.directory / "director" / "pack" / "timeline.json").read_text(encoding="utf-8"))
    assert (timeline["output"]["width"], timeline["output"]["height"]) == (1920, 1088), \
        "包 output 没有取向导答的成片画幅"
    assert "width / height" in out and "1920 / 1088" in out, \
        "打包后没有交代节点该设的画幅"


def test_wizard_rejects_an_unsafe_node_id_at_the_question(tmp_path, monkeypatch, capsys):
    """H3：``..`` 这类节点 id 必须在**问答这一步**被拒，不许等进陪跑才炸。

    判据住 ``director/cache.py``（与 ``cache_dir`` 同一条）。向导原先自写的字符白名单
    ``isalnum() or "_.-"`` 恰好放过 ``..``：用户答完三问、进陪跑才在 ``cache_dir`` 报错，
    那时另外两个答案也已经落盘。这里钉「同一道题上重问」。
    """
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "t2v")
    session = _wizard_session(tmp_path)
    answers = iter(["..", "42", "雨夜", ""])

    def fake_prompt(text: str) -> str:
        # #106 的陪跑首问与 #105 的段问答按文本匹配，不占用答案表（#57 的教训）。
        if "有要重跑的段吗" in text:
            return ""
        if "成片视频路径" in text:
            return "q"
        return next(answers)

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    assert wizard._run_director_flow(session) == 0
    out = capsys.readouterr().out
    assert "缓存键不安全或为空" in out, "不安全的节点 id 没有在问句上被拒"
    assert session.brief.director_node_id == "42", "重问后的合法值应被采用"


def test_wizard_does_not_ask_again_when_the_answers_are_known(tmp_path, monkeypatch, capsys):
    """Brief 里已有答案就不再问：续跑反复追问同一件事是噪音，也容易被误答覆盖。"""
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "t2v")
    session = _wizard_session(tmp_path, director_node_id="42",
                              director_cache_name="", director_continuity_mode="guide")

    def _boom_if_pack_question(text: str) -> str:
        # 打包参数三问不该再出现；#106 的陪跑首问照常答「不用」，#105 的段问答 q 停下。
        if "有要重跑的段吗" in text:
            return ""
        if "成片视频路径" in text:
            return "q"
        raise AssertionError("已知答案还在追问")

    monkeypatch.setattr(wizard, "_prompt", _boom_if_pack_question)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    assert wizard._run_director_flow(session) == 0
    capsys.readouterr()


def test_wizard_flow_packs_and_prints_the_report(tmp_path, monkeypatch, capsys):
    """写段之后真的打包：出站含两个总帧数、装配约束逐条结论与包路径，末行指向 #105。"""
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "t2v")
    session = _wizard_session(tmp_path, director_node_id="42",
                              director_cache_name="", director_continuity_mode="guide")
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    # #105 的逐段陪跑接在打包之后：输入 q 停在轮到第 1 段处，本用例只看打包出站。
    # #106 的首问（有要重跑的段吗）答「不用」，否则 q 会停在陪跑开始前、看不到 runSelection。
    monkeypatch.setattr(
        wizard, "_prompt",
        lambda text: "" if "有要重跑的段吗" in text else "q")

    assert wizard._run_director_flow(session) == 0
    out = capsys.readouterr().out
    assert "时间线总帧" in out and "671" in out
    assert "成片预计帧" in out and "719" in out
    assert "initial.mmxpack.zip" in out
    # 打包报告的末行是「导入后逐段执行由 #105 跟进」，#105 的陪跑就接在它后面。
    assert "导入后逐段执行由 #105 跟进" in out
    assert "runSelection" in out, "#105 起打包之后直接进逐段陪跑"
    assert (session.directory / "director" / "initial.mmxpack.zip").is_file()


def test_wizard_pack_failure_is_loud_and_returns_nonzero(tmp_path, monkeypatch, capsys):
    """放包失败必须大声报错并返回非零：不许打一行警告就继续，让用户以为包好了。

    打包失败的注入点在 ``prepare_director_pack`` 本身：首图缺失这条路现在**更早**
    就被拦了（阶段 1 收尾的「收图片路径」等待，10-30 真实跑现场加的），打包器再不会
    因为缺图失败——所以这里直接让它抛错，验的是流程的**报错纪律**而不是某条具体病因。
    """
    from minimax_h3_prompt.director import pack as pack_module
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "i2v")
    session = _wizard_session(tmp_path, mode="i2v", duration=_I2V_TOTAL_S,
                              director_node_id="42",
                              director_cache_name="", director_continuity_mode="guide")
    # 首图先就位：跳过阶段 1 收尾的收图等待（那条路由别的用例覆盖）。
    _write_asset(session.directory / "director" / "assets" / "01" / "start.png")

    def boom(*args, **kwargs):
        raise ValueError("第 1 段 测试注入的打包失败")

    monkeypatch.setattr(pack_module, "prepare_director_pack", boom)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)
    # #323：收图之后的读图在规划前也会补一次（本用例的首图是直接写盘的）。桩住视觉
    # 调用，否则会真出网；本用例验的是打包失败的报错纪律，不是读图。
    monkeypatch.setattr(
        "minimax_h3_prompt.tools.reference_auditor.describe_image",
        lambda path, instruction=None: "雨夜便利店的门口，灯箱在左侧。")
    # #158 起 i2v 在段规划前会做画幅预检（本机 image.yaml 的 qwen 画布与 director 声明
    # 不符）：回车继续即可。别的问题在本用例里不该出现。
    monkeypatch.setattr(
        wizard, "_prompt",
        lambda text: "" if "画幅" in text else pytest.fail(f"不该问：{text}"))

    assert wizard._run_director_flow(session) == 1
    out = capsys.readouterr().out
    assert "[错误]" in out and "第 1 段" in out
    assert not (session.directory / "director" / "initial.mmxpack.zip").exists()


def test_wizard_aspect_precheck_blocks_before_planning_when_canvases_disagree(
        tmp_path, monkeypatch, capsys):
    """#158：i2v/fl2v 在段规划**之前**核对关键帧画布与 ``director`` 声明画幅。

    1920×1088 的关键帧对 736×1280 的声明画幅差 207%——超 5% 必须**显式回车**才继续；
    这里按 ``q``，流程应停在规划之前（``plan.json`` 不落盘），文案同时给出两边数值、
    两边比例与「锚点会被裁」的后果。
    """
    from minimax_h3_prompt import config as config_module
    from minimax_h3_prompt import generation
    from minimax_h3_prompt.director.planning import plan_path
    from minimax_h3_prompt.ui import wizard

    _stub_llm(monkeypatch, "i2v")
    monkeypatch.setitem(config_module.config.raw, "director",
                        {"width": 736, "height": 1280})
    # 关键帧档固定回 1920×1088：本用例不读本机 image.yaml，换档也不会漂。
    monkeypatch.setattr(generation, "frame_canvas_size",
                        lambda *_args, **_kwargs: (1920, 1088))
    session = _wizard_session(tmp_path, mode="i2v", duration=_I2V_TOTAL_S,
                              director_node_id="42", director_cache_name="",
                              director_continuity_mode="guide")
    asked: list[str] = []

    def fake_prompt(text: str) -> str:
        asked.append(text)
        if "画幅" in text:
            return "q"
        raise AssertionError(f"预检拦下之前不该问别的：{text}")

    monkeypatch.setattr(wizard, "_prompt", fake_prompt)
    monkeypatch.setattr(wizard, "_drain_stdin", lambda: None)

    assert wizard._run_director_flow(session) == 0

    out = capsys.readouterr().out
    assert "1920×1088" in out and "736×1280" in out, "两边数值没有一起打印"
    assert "1.765" in out and "0.575" in out, "两边比例没有一起打印"
    assert "锚点会被裁" in out, "后果没有说给用户"
    assert not plan_path(session.directory).exists(), "q 之后仍然做了段规划"


# ---------------------------------------------------------------------------
# 复审修复（2026-10-29）：常量唯一真源、任务类型一致性、结论由实际值生成
# ---------------------------------------------------------------------------

def test_artifact_paths_all_derive_from_the_shared_director_dirname(tmp_path, monkeypatch):
    """H1：段表/段文件/尾帧/导演包共用 ``planning.DIRECTOR_DIRNAME``。

    改动前 ``prompts.py`` / ``tailframe.py`` / ``pack.py`` 各硬写一份 ``"director"``：
    常量一改，段文件写到 A 目录、段表读 B 目录，**没有任何一处会报错**——打包时才表现为
    「缺提示词」。这里逐模块改常量，证明每一条路径都真的跟着走。
    """
    from minimax_h3_prompt.director import pack, planning, prompts, tailframe

    for module in (pack, planning, prompts, tailframe):
        monkeypatch.setattr(module, "DIRECTOR_DIRNAME", "moved")

    root = tmp_path / "GEN001"
    assert planning.plan_path(root) == root / "moved" / "plan.json"
    assert prompts.segment_path(root, 1) == root / "moved" / "segment-01.md"
    assert tailframe.tailframe_path(root, 2) == root / "moved" / "tailframe-02.md"
    assert tailframe.last_frame_png_path(root, 2) == root / "moved" / "frame-02-last.png"
    assert pack.pack_dir_for(root) == root / "moved" / "pack"
    assert pack.zip_path_for(root) == root / "moved" / "initial.mmxpack.zip"
    still = root / "moved" / "assets" / "01" / "start.png"
    still.parent.mkdir(parents=True)
    still.write_bytes(b"png")
    assert pack._find_still(root, 1, pack.START_STEM) == still


def test_pack_task_type_mismatch_is_refused():
    """H5：``widgets.task_type`` 与 ``timeline.global.taskType`` 不一致必须抛。

    一致性检查抽成纯函数后，可以**直接构造**不匹配入参证明它咬得住——此前内联在
    ``_validate_all`` 末尾，两侧都由 ``plan.mode`` 构造，正常流程不可能触发，
    也没有任何用例能证明这道闸真的存在。报错必须点名两侧各自的取值。
    """
    from minimax_h3_prompt.director.pack import validate_pack_task_type

    timeline = {"global": {"taskType": "r2v"}}
    validate_pack_task_type({"widgets": {"task_type": "r2v"}}, timeline)
    with pytest.raises(ValueError) as caught:
        validate_pack_task_type({"widgets": {"task_type": "t2v"}}, timeline)
    message = str(caught.value)
    assert "t2v" in message and "r2v" in message, message
    with pytest.raises(ValueError, match="task_type"):
        validate_pack_task_type({}, timeline)


# ---------------------------------------------------------------------------
# 结论与校验同源（#308）：注册表是条数、编号与顺序的唯一来源
# ---------------------------------------------------------------------------

def _pack_arguments(job) -> dict:
    """把 ``_validate_all`` 的入参从**真实包**里读回（不放假对象）。"""
    return {
        "timeline": json.loads((job.pack_dir / "timeline.json").read_text(encoding="utf-8")),
        "pack_json": json.loads((job.pack_dir / "pack.json").read_text(encoding="utf-8")),
        "shared": json.loads(
            (job.pack_dir / "shared_params" / "shared_params.json").read_text(encoding="utf-8")),
        "segments": job.segments,
        "media": director_pack._collect_media(job.segments),
    }


def _violate_pack_paths(arguments):
    arguments["media"] = [SimpleNamespace(pack_rel="画面1.png")]


def _violate_common_enabled(arguments):
    arguments["timeline"]["global"]["commonEnabled"] = True


def _violate_canvas(arguments):
    arguments["timeline"]["width"] = 100


def _violate_ref_image_size(arguments):
    arguments["timeline"]["output"]["refImageSize"] = "1024"


def _violate_reference_capacity(arguments):
    arguments["timeline"]["segments"][0]["refs"] = [{"index": 0}, {"index": 2}]


def _violate_output_config(arguments):
    arguments["timeline"]["output"]["mode"] = "long_edge"


def _violate_segment_media_fields(arguments):
    segment = arguments["timeline"]["segments"][0]
    segment["genImage"] = {"imageFile": "asset_groups/01/start.png",
                           "fileName": "start.png"}
    segment["startImage"] = {"imageFile": "asset_groups/01/other.png",
                             "fileName": "other.png"}


def _violate_task_type(arguments):
    arguments["pack_json"]["widgets"]["task_type"] = "r2v"


# 顺序与注册表一一对应；每个函数只违反自己那一条，其余约束仍通过。
_CONSTRAINT_VIOLATIONS = (
    _violate_pack_paths,
    _violate_common_enabled,
    _violate_canvas,
    _violate_ref_image_size,
    _violate_reference_capacity,
    _violate_output_config,
    _violate_segment_media_fields,
    _violate_task_type,
)


@pytest.mark.parametrize(
    "position", range(len(director_pack.ASSEMBLY_CONSTRAINTS)),
    ids=[f"constraint-{number}"
         for number in range(1, len(director_pack.ASSEMBLY_CONSTRAINTS) + 1)])
def test_every_conclusion_recomputes_its_own_criterion(position, tmp_path, monkeypatch):
    """H5/#308：把注册表某一项换成空实现，对应那条结论仍须自己算出「不通过」。

    结论若复用校验函数的返回值（或写死「通过」），校验器被删空时报告会继续全绿——
    而这份报告是用户判断「能不能导入」的唯一依据。原用例只覆盖画布一条，这里按
    注册表**逐项**覆盖。
    """
    assert len(_CONSTRAINT_VIOLATIONS) == len(director_pack.ASSEMBLY_CONSTRAINTS), (
        "每条约束都要有对应的坏入参：注册表加了条目却没补用例")

    plan = _plan("t2v")
    job, _ = director_pack.prepare_director_pack(_session(tmp_path, plan), plan,
                                                 settings=_settings())
    arguments = _pack_arguments(job)
    _CONSTRAINT_VIOLATIONS[position](arguments)
    with pytest.raises(ValueError):
        # 没架空校验时，这条坏入参真的会抛（证明坏入参确实踩中这一条）
        director_pack._validate_all(**arguments)

    emptied = tuple(
        dataclasses.replace(constraint, validate=lambda context: None)
        if number == position else constraint
        for number, constraint in enumerate(director_pack.ASSEMBLY_CONSTRAINTS))
    monkeypatch.setattr(director_pack, "ASSEMBLY_CONSTRAINTS", emptied)
    conclusions = director_pack._validate_all(**arguments)

    assert conclusions[position].startswith(f"{position + 1}. "), conclusions[position]
    assert "不通过" in conclusions[position], (
        f"结论没有反映被架空的校验：{conclusions[position]}")

    report = director_pack.render_pack_report(job, conclusions=conclusions)
    report_rows = [line.strip() for line in report.splitlines()
                   if re.match(rf"^{position + 1}\. ", line.strip())]
    assert report_rows and "不通过" in report_rows[0], report


def _artifact_bytes(job) -> dict[str, bytes]:
    """包内四份 JSON 的字节 ＋ zip 的条目清单与每项内容（不比整份 zip：时间戳会变）。"""
    artifacts = {
        "pack.json": (job.pack_dir / "pack.json").read_bytes(),
        "timeline.json": (job.pack_dir / "timeline.json").read_bytes(),
        "shared_params.json": (
            job.pack_dir / "shared_params" / "shared_params.json").read_bytes(),
    }
    for group_path in sorted((job.pack_dir / "asset_groups").glob("*/group.json")):
        artifacts[f"group/{group_path.parent.name}.json"] = group_path.read_bytes()
    with zipfile.ZipFile(job.zip_path) as archive:
        for name in archive.namelist():
            artifacts[f"zip/{name}"] = archive.read(name)
    return artifacts


def test_pack_artifacts_are_stable_and_untouched_by_the_report_pass(tmp_path):
    """#308：报告多两条结论不改包内容——同输入两次打包逐字节一致，校验/报告只读不写。"""
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    first, _ = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    snapshot = _artifact_bytes(first)

    second_plan = _plan("t2v")
    second, _ = prepare_director_pack(_session(tmp_path / "again", second_plan), second_plan,
                                      settings=_settings())
    assert _artifact_bytes(second) == snapshot, "同一份输入的打包产物不一致"

    arguments = _pack_arguments(first)
    before = copy.deepcopy(arguments)
    director_pack._validate_all(**arguments)
    assert arguments == before, "校验/结论渲染改动了入参"
    assert _artifact_bytes(first) == snapshot, "校验/结论渲染改动了包产物"


def test_group_json_mirrors_the_timeline_segment(tmp_path):
    """H8：``group.json`` 与 timeline 的同段对象**逐键相同**（不另抄一份键表）。

    插件在某段 ``prompt`` 为空时拿 group.json 兜底；重抄一份键表会在
    ``_segment_dict`` 将来加键时静默少一个——兜底读到的段与时间线不同形。
    """
    from minimax_h3_prompt.director.pack import prepare_director_pack

    plan = _plan("t2v")
    job, _ = prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    timeline = json.loads((job.pack_dir / "timeline.json").read_text(encoding="utf-8"))
    for position, row in enumerate(timeline["segments"], 1):
        group_path = job.pack_dir / "asset_groups" / f"{position:02d}" / "group.json"
        group = json.loads(group_path.read_text(encoding="utf-8"))
        assert group == row, f"第 {position} 段的 group.json 与 timeline 段不同形"


def test_group_json_follows_a_new_key_on_the_segment_object(tmp_path, monkeypatch):
    """H8 的变异检验：段对象多出一个键，``group.json`` 必须跟着有。

    逐键重抄的实现会在这里静默少一个键（这正是「兜底来源与时间线不同形」的形态）。
    """
    from minimax_h3_prompt.director import pack

    original = pack._segment_dict

    def with_extra_key(segment, *, start, settings):
        row = original(segment, start=start, settings=settings)
        row["futureKey"] = "x"
        return row

    monkeypatch.setattr(pack, "_segment_dict", with_extra_key)
    plan = _plan("t2v")
    job, _ = pack.prepare_director_pack(_session(tmp_path, plan), plan, settings=_settings())
    first_group = json.loads(
        (job.pack_dir / "asset_groups" / "01" / "group.json").read_text(encoding="utf-8"))
    assert first_group.get("futureKey") == "x", "group.json 没有从段对象派生"
