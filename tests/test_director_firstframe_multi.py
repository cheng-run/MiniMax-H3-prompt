# fast-tier: excluded — 本票（#381）定向模块单测约 1.5s，随「本票定向用例」跑；不属于秒级结构守卫
"""i2v 多段的段首帧词（#381）：批量产出、按段修订、sidecar provenance、读图。

缝（全部是外部可观察行为，票面 AC 逐条对应）：

1. ``director.firstframe.write_firstframe_prompts``——分段规划后一次补齐段 2..N
   的首帧词；盘上已有就跳过、不重付；某段失败点名段号，已写出的条目保留；
2. ``build_firstframe_request``——请求带本段分镜窗口与整表、设计上下文、场景词、
   画幅、风格、澄清，以及**会话累积修订**与**本段累积修订**；
3. ``add_firstframe_revision`` / ``revoke_firstframe_revision`` /
   ``firstframe_revisions_for`` / ``redo_firstframe_prompt``——修订按段号隔离，
   追加、撤销、重出；重出把该段意见清单喂进请求，台账可追溯；
4. ``write_firstframe_prompt`` 的 sidecar——段号、生图模型档、首帧词自身哈希；
   重写旧词把旧哈希留进 history（provenance）；
5. ``get_first_frame_description``——读图口复用 ``director.still_description`` 的
   缓存契约（图指纹定命中），sidecar 落**会话目录**、不往用户图目录写；读图失败
   抛错、不落半份 sidecar。

视觉调用与模型调用一律打桩（conftest 的出网守卫会拦真实请求）。
"""
from __future__ import annotations

import json


def _segment(index, segment_type, start, end):
    from minimax_h3_prompt.director.frames import DirectorSegment

    return DirectorSegment(
        index=index, type=segment_type,
        guided=segment_type not in ("opening", "hard_cut"),
        start_frame=start, end_frame=end,
        declared_frames=end - start, export_frames=end - start,
        summary=f"第 {index} 段剧情", end_hook=f"第 {index} 段落定画面",
        give_images=("first",),
    )


def _plan(count=3):
    from minimax_h3_prompt.director.frames import DirectorPlan

    types = ["opening", *(("hard_cut",) * (count - 1))]
    segments = tuple(
        _segment(index, segment_type, (index - 1) * 107, index * 107)
        for index, segment_type in enumerate(types, 1))
    return DirectorPlan(mode="i2v", total_frames=count * 107,
                        segments=segments)


_SHOT_TABLE = """# 分镜表
形式：短叙事（13 秒）

**[Shot 1]**
- 机位运动：Static Shot。
- 时长与切点：5.0秒。

**[Shot 2]**
- 机位运动：Push In。
- 时长与切点：4.0秒；切入 At 00:05.000。
"""


def _brief():
    from minimax_h3_prompt.brief_parser import Brief

    return Brief(mode="director", director_mode="i2v", duration=13.0,
                 plot="雨夜街头", style="写实")


def _patch_agent(monkeypatch, behaviour):
    """打桩角色栈；``behaviour`` 按请求文本决定回复或抛错，返回收到的请求列表。"""
    from minimax_h3_prompt import agents

    requests: list[str] = []

    def fake_run(agent, request):
        requests.append(request)
        return behaviour(request)

    monkeypatch.setattr(agents, "build_role_agents",
                        lambda *a, **k: {"frame_prompt_engineer": object()})
    monkeypatch.setattr(agents, "run_agent", fake_run)
    return requests


def _reply(text):
    return json.dumps({"first": {"qwen": {"positive_prompt": text}}},
                      ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. 批量入口：段 2..N、跳过盘上已有、失败点名段号且保留已写出的条目
# ---------------------------------------------------------------------------

def test_batch_writes_firstframe_prompts_for_segments_two_to_n(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_path, write_firstframe_prompts,
    )

    requests = _patch_agent(
        monkeypatch, lambda request: _reply(
            f"段首帧词：{request.splitlines()[5]}"))

    results = write_firstframe_prompts(
        _plan(3), llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
        session_dir=tmp_path, model="qwen")

    assert [item.position for item in results] == [2, 3]
    assert all(item.status == "written" for item in results)
    assert firstframe_path(tmp_path, 2).is_file()
    assert firstframe_path(tmp_path, 3).is_file()
    assert not firstframe_path(tmp_path, 1).exists(), \
        "段 1 沿用阶段 1 的开场首帧图，批量入口不该为它产词"
    assert len(requests) == 2, "段 1 与已有词都不该花模型调用"


def test_batch_skips_segments_whose_prompt_is_already_on_disk(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_path, write_firstframe_prompts,
    )

    existing = firstframe_path(tmp_path, 2)
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("盘上旧词\n", encoding="utf-8")
    requests = _patch_agent(monkeypatch, lambda request: _reply("新词"))

    results = write_firstframe_prompts(
        _plan(3), llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
        session_dir=tmp_path, model="qwen")

    assert [item.status for item in results] == ["skipped", "written"]
    assert existing.read_text(encoding="utf-8") == "盘上旧词\n", \
        "已有词必须沿用，不重付、不覆盖（用户可能已经拿它生成过图）"
    assert len(requests) == 1, "只该为缺失的第 3 段调用一次"


def test_batch_names_the_failed_segment_and_keeps_already_written_entries(
        tmp_path, monkeypatch, capsys):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_path, write_firstframe_prompts,
    )

    def behaviour(request):
        if "第 3 段" in request:
            raise RuntimeError("网关 502")
        return _reply("本段首帧词")

    _patch_agent(monkeypatch, behaviour)

    results = write_firstframe_prompts(
        _plan(4), llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
        session_dir=tmp_path, model="qwen")

    failed = [item for item in results if item.status == "failed"]
    assert [item.position for item in failed] == [3], "失败必须点名段号"
    assert "第 3 段" in (failed[0].error or "")
    assert firstframe_path(tmp_path, 2).is_file(), \
        "失败前的产出要保留（不整批回滚）"
    assert firstframe_path(tmp_path, 4).is_file(), \
        "一段失败不拦后续段（各段互不依赖，ADR 0043）"
    out = capsys.readouterr().out
    assert "[错误] 第 3 段" in out, "终端要点名失败的段，不能静默跳过"


# ---------------------------------------------------------------------------
# 2. 请求注入：会话累积修订 + 本段累积修订（票面 AC 第 2 条）
# ---------------------------------------------------------------------------

def test_request_carries_session_revisions_and_the_segment_own_revisions():
    from minimax_h3_prompt.director.firstframe import build_firstframe_request

    state = {
        "script": "分场剧本：雨棚下骑手接电话。",
        "character_design": "人物设计：林远，短寸，灰色雨衣。",
        "user_revisions": [
            {"round": 1, "layer": "frame", "text": "把雨夜改成黄昏。"},
        ],
    }
    revisions = [
        {"round": 1, "layer": "frame", "text": "第 2 段的人物不要戴帽子。"},
    ]

    request = build_firstframe_request(
        _segment(2, "hard_cut", 107, 214), shot_table=_SHOT_TABLE,
        brief=_brief(), model="qwen", state=state, revisions=revisions)

    assert "把雨夜改成黄昏。" in request, "会话累积修订必须进首帧词请求"
    assert "第 2 段的人物不要戴帽子。" in request, "本段意见清单必须进重出请求"
    assert "【本段剧情】" in request and "【本段终点（不要画成首帧）】" in request
    assert "【整片分镜表（对照用）】" in request
    assert "人物设计：林远" in request
    assert "【场景词】" in request and "【画布】" in request
    assert "【视觉风格】" in request and "【起步澄清】" in request


# ---------------------------------------------------------------------------
# 3. 修订按段隔离：追加、撤销、重出（票面 AC 第 3 条）
# ---------------------------------------------------------------------------

def test_revisions_are_stored_per_segment_and_only_open_frame_level(tmp_path):
    import pytest

    from minimax_h3_prompt.director.firstframe import (
        add_firstframe_revision, firstframe_revisions_for,
    )

    add_firstframe_revision(tmp_path, 2, "第 2 段：路灯改成暖黄。")
    add_firstframe_revision(tmp_path, 2, "第 2 段：人物站得再靠左一点。")
    add_firstframe_revision(tmp_path, 3, "第 3 段：换到清晨。")

    segment_two = firstframe_revisions_for(tmp_path, 2)
    segment_three = firstframe_revisions_for(tmp_path, 3)
    assert [item["text"] for item in segment_two] == [
        "第 2 段：路灯改成暖黄。", "第 2 段：人物站得再靠左一点。"]
    assert [item["text"] for item in segment_three] == ["第 3 段：换到清晨。"], \
        "修订必须以段号为键隔离，不能跨段串味"

    with pytest.raises(ValueError):
        add_firstframe_revision(tmp_path, 2, "  ")
    with pytest.raises(ValueError):
        add_firstframe_revision(tmp_path, 2, "改人物设定", layer="character"), \
            "首帧词修订只开画面级（ADR 0043 / 父 spec US16）"


def test_revoke_removes_one_opinion_from_that_segment_only(tmp_path):
    from minimax_h3_prompt.director.firstframe import (
        add_firstframe_revision, firstframe_revisions_for,
        revoke_firstframe_revision,
    )

    add_firstframe_revision(tmp_path, 2, "第一条")
    add_firstframe_revision(tmp_path, 2, "第二条")
    add_firstframe_revision(tmp_path, 3, "别段的意见")

    revoked = revoke_firstframe_revision(tmp_path, 2, 1)

    assert revoked["text"] == "第一条"
    assert [item["text"] for item in firstframe_revisions_for(tmp_path, 2)] == ["第二条"]
    assert [item["text"] for item in firstframe_revisions_for(tmp_path, 3)] == ["别段的意见"], \
        "撤销只动本段清单"


def test_redo_feeds_that_segments_opinions_into_the_request_and_logs_it(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        add_firstframe_revision, firstframe_path, firstframe_rounds_path,
        redo_firstframe_prompt,
    )

    add_firstframe_revision(tmp_path, 2, "第 2 段：路灯改成暖黄。")
    add_firstframe_revision(tmp_path, 3, "第 3 段：换到清晨。")
    requests = _patch_agent(monkeypatch, lambda request: _reply("重出的段首帧词"))

    firstframe_rounds_before = firstframe_rounds_path(tmp_path)
    assert not firstframe_rounds_before.exists()

    text = redo_firstframe_prompt(
        _segment(2, "hard_cut", 107, 214), llm=object(),
        shot_table=_SHOT_TABLE, brief=_brief(), session_dir=tmp_path,
        model="qwen")

    assert text == "重出的段首帧词"
    assert firstframe_path(tmp_path, 2).is_file()
    assert not firstframe_path(tmp_path, 3).exists(), "重出一段不许连带重出别段"
    assert "第 2 段：路灯改成暖黄。" in requests[0], \
        "重出必须把本段意见清单喂进请求"
    assert "第 3 段：换到清晨。" not in requests[0], \
        "别段的意见不许串进本段请求"

    rows = [json.loads(line) for line in
            firstframe_rounds_path(tmp_path).read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows[-1]["segment"] == 2
    assert rows[-1]["action"] == "redo"
    assert rows[-1]["revisions"] == ["第 2 段：路灯改成暖黄。"]
    assert rows[-1]["prompt_sha256"], "重出留痕要能追溯到产出那一版"


def test_two_redos_get_distinct_traceable_rounds(tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_rounds_path, redo_firstframe_prompt,
    )

    _patch_agent(monkeypatch, lambda request: _reply("段首帧词"))
    segment = _segment(2, "hard_cut", 107, 214)
    for _ in range(2):
        redo_firstframe_prompt(
            segment, llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
            session_dir=tmp_path, model="qwen")

    rows = [json.loads(line) for line in
            firstframe_rounds_path(tmp_path).read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert [row["round"] for row in rows] == [1, 2], \
        "重出轮次要单调递增，台账才能按轮对齐"


# ---------------------------------------------------------------------------
# 4. sidecar：段号 / 模型档 / 首帧词自身哈希；重写留 provenance（AC 第 4 条）
# ---------------------------------------------------------------------------

def test_sidecar_records_segment_model_and_the_firstframe_prompt_hash(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_meta_path, firstframe_path, write_firstframe_prompt,
    )

    _patch_agent(monkeypatch, lambda request: _reply("A rider under the awning."))
    write_firstframe_prompt(
        _segment(2, "hard_cut", 107, 214), llm=object(), shot_table=_SHOT_TABLE,
        brief=_brief(), session_dir=tmp_path, model="qwen")

    meta = json.loads(firstframe_meta_path(tmp_path, 2).read_text(encoding="utf-8"))
    body = firstframe_path(tmp_path, 2).read_text(encoding="utf-8")
    import hashlib

    assert meta["segment"] == 2
    assert meta["model"] == "qwen"
    assert meta["firstframe_prompt_sha256"] == hashlib.sha256(
        body.encode("utf-8")).hexdigest(), \
        "哈希必须与盘上正文逐字节可比（先图后词后记录的是首帧词自身）"
    assert meta["revision_round"] is None, "首轮产出不是重出，不该编一个轮次号"


def test_rewriting_keeps_the_previous_prompt_hash_as_provenance(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        add_firstframe_revision, firstframe_meta_path, firstframe_path,
        redo_firstframe_prompt, write_firstframe_prompt,
    )

    import hashlib

    _patch_agent(monkeypatch, lambda request: _reply("第一版词"))
    segment = _segment(2, "hard_cut", 107, 214)
    write_firstframe_prompt(
        segment, llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
        session_dir=tmp_path, model="qwen")
    first_body = firstframe_path(tmp_path, 2).read_text(encoding="utf-8")

    add_firstframe_revision(tmp_path, 2, "把雨改成雪。")
    _patch_agent(monkeypatch, lambda request: _reply("第二版词"))
    redo_firstframe_prompt(
        segment, llm=object(), shot_table=_SHOT_TABLE, brief=_brief(),
        session_dir=tmp_path, model="qwen")
    second_body = firstframe_path(tmp_path, 2).read_text(encoding="utf-8")

    meta = json.loads(firstframe_meta_path(tmp_path, 2).read_text(encoding="utf-8"))
    assert meta["firstframe_prompt_sha256"] == hashlib.sha256(
        second_body.encode("utf-8")).hexdigest()
    assert meta["revision_round"] == 1
    history = meta["history"]
    assert len(history) == 1, "重写一次要留下上一版的 provenance"
    assert history[0]["prompt_sha256"] == hashlib.sha256(
        first_body.encode("utf-8")).hexdigest(), "历史项要指向旧正文"
    assert history[0]["model"] == "qwen"


# ---------------------------------------------------------------------------
# 5. 读图口：会话目录内 sidecar、图指纹缓存、失败抛错（AC 第 5 条）
# ---------------------------------------------------------------------------

def _patch_describe(monkeypatch, behaviour):
    from minimax_h3_prompt.tools import reference_auditor

    calls: list = []

    def fake_describe(path, instruction=None):
        calls.append(path)
        return behaviour(len(calls), path)

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)
    return calls


def _record_image(tmp_path, position, image):
    from minimax_h3_prompt.director.firstframe import record_first_frame_image

    record_first_frame_image(tmp_path, position, image)


def test_read_image_caches_the_description_inside_the_session_not_the_user_dir(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        firstframe_still_sidecar_path, get_segment_first_frame_description,
    )

    user_dir = tmp_path / "user-images"
    user_dir.mkdir()
    image = user_dir / "seg-02.png"
    image.write_bytes(b"first-frame-image")
    _record_image(tmp_path, 2, image)
    calls = _patch_describe(monkeypatch, lambda _n, _p: "画面：雨棚下的骑手。")

    assert get_segment_first_frame_description(tmp_path, 2) == "画面：雨棚下的骑手。"
    assert calls == [image], "首次取描述读一次图"

    session_sidecar = firstframe_still_sidecar_path(tmp_path, 2)
    assert session_sidecar.is_file(), "读图 sidecar 必须落在会话目录内"
    assert not (user_dir / "seg-02.meta.json").exists(), \
        "不许往用户自己的图目录写 sidecar"
    meta = json.loads(session_sidecar.read_text(encoding="utf-8"))
    assert meta["kind"] == "firstframe_still"
    assert meta["description"] == "画面：雨棚下的骑手。"


def test_read_image_reuses_the_cache_by_fingerprint_and_rereads_when_changed(
        tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        get_segment_first_frame_description,
    )

    image = tmp_path / "seg-02.png"
    image.write_bytes(b"v1")
    _record_image(tmp_path, 2, image)
    _patch_describe(monkeypatch, lambda _n, _p: "第一版画面")
    assert get_segment_first_frame_description(tmp_path, 2) == "第一版画面"

    def _boom(_n, _p):
        raise AssertionError("图没换又读了图：续跑重复付费")

    monkeypatch.setattr(
        "minimax_h3_prompt.tools.reference_auditor.describe_image", _boom)
    assert get_segment_first_frame_description(tmp_path, 2) == "第一版画面"

    image.write_bytes(b"v2")
    _patch_describe(monkeypatch, lambda _n, _p: "第二版画面")
    assert get_segment_first_frame_description(tmp_path, 2) == "第二版画面", \
        "图换了、指纹变了，必须重读"


def test_read_image_failure_raises_and_leaves_no_half_sidecar(
        tmp_path, monkeypatch):
    import pytest

    from minimax_h3_prompt.director.firstframe import (
        firstframe_still_sidecar_path, get_segment_first_frame_description,
    )

    image = tmp_path / "seg-02.png"
    image.write_bytes(b"v1")
    _record_image(tmp_path, 2, image)

    def fail(_path, instruction=None):
        raise RuntimeError("网关 502")

    monkeypatch.setattr(
        "minimax_h3_prompt.tools.reference_auditor.describe_image", fail)

    with pytest.raises(RuntimeError) as excinfo:
        get_segment_first_frame_description(tmp_path, 2)
    message = str(excinfo.value)
    assert message.startswith("段首帧图读图失败（图：")
    assert "网关 502" in message

    assert not firstframe_still_sidecar_path(tmp_path, 2).exists(), \
        "读图失败不许落下半份 sidecar"


def test_read_image_returns_none_when_no_image_is_recorded(tmp_path, monkeypatch):
    from minimax_h3_prompt.director.firstframe import (
        get_segment_first_frame_description,
    )

    _patch_describe(monkeypatch, lambda _n, _p: "不该被调到")
    assert get_segment_first_frame_description(tmp_path, 2) is None




