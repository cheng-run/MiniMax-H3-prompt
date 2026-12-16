# fast-tier: excluded — 端到端桩用例带 ffmpeg 造件与多段后台 job，不属于秒级结构守卫
"""#397：已通过段带意见改词走「改词→重打包→记账→作废→删缓存→重挂简报」。

用例全部走真实落盘（真校验器、真打包器、真账本），只换模型那一层：

- 带意见成功：段文件是新词、包内段词与段文件一致、``rewrite`` 账恰一行且
  ``feedback`` 为意见原文、第 2 段旧缓存整套已删、通过行被作废行取代、段回
  ``pending``（随后段 job 重挂简报停在等视频）；
- 改词校验失败：段文件/包/账/缓存逐字节不变、段仍 ``passed``、失败原因在卡片可见；
- 打包失败：段文件回滚、整轮不成立（不落账、不删缓存、不作废）；
- 空意见：逐字走现行换一段（段词不动、不重打包、不落 rewrite 账）；
- 级联口径：fl2v 改第 2 段废第 2..末段（本文件）；i2v 只废本段
  （``test_api_fake_pipeline_director_i2v_multi.py`` 同族断言）。

#430 后段行口径翻面（本棒 #438 分类修复）：改词收尾只把作废段回 ``pending``
并起段 job 续算，``waiting_video`` 要等步进机判到该段（词齐、图齐、批齐）
才由挂卡处写。实测（探针盘面）：带双门的 fl2v 停 pending + 尾帧词审批
（``director_tailframe_review``），``segment_video`` 在该审批批掉后才挂；
无双门的 r2v 则直接续算到 ``waiting_video`` + ``segment_video`` 在位——
停点差异在双门有无，不在改词编排。故本文件段行断言分路径钉：fl2v 三条
由 ``waiting_video`` 翻为 ``pending`` 并钉尾帧审批待办面，r2v 条保持
``waiting_video`` 并钉 ``segment_video`` 面。

桩管线下改词模型走 ``api.jobs.build_chat_model`` 这一处接缝（测试在该层打桩）：
``fake_pipeline`` 开启时执行器不建真实模型，改用 ``director_rewritten_prompt``
那一份固定合格正文——它仍要过真实校验器与真实打包器，与 CLI 改词同一条路径。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from minimax_h3_prompt.director import ledger
from minimax_h3_prompt.director.pack import pack_dir_for, zip_path_for
from minimax_h3_prompt.director.prompts import segment_path
from minimax_h3_prompt.ref_segments import SEGMENT_EVENT_REWRITE, read_segment_ledger

from test_api_director_segments import (
    _cache_directory,
    _create,
    _detail,
    _mp4,
    _pending,
    _plant_cache,
    _resolve,
    _run_to_first_todo,
    _segment_row,
    _submit_cut_image,
    _pass_segment,
    _approve_stage1_gates,
    _approve_frame_review,
    _wait_idle,
    _wait_job,
)

# fixture 从邻文件导入注册（pytest 按模块级名字发现 fixture）：用普通赋值引用
# 而不是函数参数同名导入，避开 ruff 对「未用导入 + 参数重定义」的误报（#397）。
director_app = __import__("test_api_director_segments").director_app

FEEDBACK = "画面太糊，雨丝细节看不出来"
REWRITTEN_MARKER = "grey trench coat"


def _reopen_with_feedback(client, session_id: str, index: int, feedback: str):
    return client.post(
        f"/api/v1/sessions/{session_id}/segments/{index}/reopen",
        json={"feedback": feedback})


def _timeline_segment_prompt(directory: Path, index: int) -> str:
    timeline = json.loads(
        (pack_dir_for(directory) / "timeline.json").read_text(encoding="utf-8"))
    return timeline["segments"][index - 1]["prompt"]


def _pass_two_segments(client, session_id: str, tmp_path: Path):
    """第 1、2 段通过、第 3 段等视频——改词现场（fl2v 三段表）。"""
    _run_to_first_todo(client, session_id)
    _pass_segment(client, session_id, _mp4(tmp_path, 107, "o"), "o.mp4")
    _submit_cut_image(client, session_id)
    _pass_segment(client, session_id, _mp4(tmp_path, 214, "c"), "c.mp4")


def test_director_passed_segment_feedback_rewrite_cascades_and_repacks(
        director_app, monkeypatch):
    """带意见：改词→重打包→记账→作废→删缓存→段回 pending（fl2v 废 N..末段）。"""
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module

    app, root, tmp_path = director_app
    # 成功支用桩模型回合格正文（与 CLI 改词同一份形状，过真实校验器）：
    # ``director_app`` 已把 ``model_factory.build_chat_model`` 钉成「一调就抛」，
    # 这里只把 ``api.jobs.build_chat_model`` 这一个接缝换成桩——替「谁写这句话」，
    # 不是替判据（#397）。
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))
    with _client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        planted = _plant_cache(cache_directory, (1, 2, 3))
        keeper = cache_directory / "notes.txt"
        keeper.write_text("不是段缓存，谁也别碰", encoding="utf-8")
        before_segment = segment_path(directory, 2).read_text(encoding="utf-8")
        before_pack_prompt = _timeline_segment_prompt(directory, 2)
        assert before_segment.strip() == before_pack_prompt
        assert _segment_row(_detail(client, session_id), 2)["status"] == "passed"

        response = _reopen_with_feedback(client, session_id, 2, FEEDBACK)
        assert response.status_code == 200, response.text
        # 带意见也起后台 job（改词是分钟级模型调用，不在请求里同步跑）。
        assert response.json() is not None
        job_id = response.json()["job_id"]
        job = _wait_job(client, session_id, job_id)
        assert job["status"] == "succeeded"
        # 改词重打也跑「打包时全局核验」（#394 复审 B3）：第 3 段尚未通过、种下的
        # 缓存元数据读不出来＝不属于本片的残留，核验硬删并在 job 详情点名（改词路径
        # 没有打包报告可写，留痕走详情与段卡）。
        assert "第 3 段" in job["detail"], job["detail"]

        settled = _wait_idle(client, session_id)
        rows = {row["index"]: row for row in settled["segments"]}
        # fl2v 级联同口径：第 2 段回 pending（随后段 job 挂简报停在等视频），
        # 第 3 段同样回 pending（它锚在第 2 段末帧上）；第 1 段不动。
        # #430 翻面：段行停在 pending（非旧 waiting_video 字面）——改词收尾
        # 不写段行状态，步进机挂卡时才推（见文件头编注）。真实停点由下方
        # 尾部断言钉：段 job 已按新词续算到尾帧词审批（tailframe_review(2)），
        # segment_video 在该审批批掉后才挂。
        assert rows[1]["status"] == "passed"
        assert rows[2]["status"] == "pending"
        assert rows[2]["video_asset_id"] == ""
        assert rows[3]["status"] == "pending"
        assert rows[3]["video_asset_id"] == ""
        # 核验删除留痕写进被删段的段卡（#394 复审 B3），与打包收尾同一句原因。
        assert "核验删除" in rows[3]["cache_notice"]

        # 段文件是新词，包内段词与段文件一致（强制重打包，不是「zip 已在就跳过」）。
        after_segment = segment_path(directory, 2).read_text(encoding="utf-8")
        assert after_segment != before_segment
        assert REWRITTEN_MARKER in after_segment
        assert _timeline_segment_prompt(directory, 2).strip() == after_segment.strip()
        # 第 1、3 段段词一个字不动（只改轮到的那一段）。
        assert segment_path(directory, 1).read_text(encoding="utf-8")
        # 本段简报也换新词（#394 复审 B4）：打包路径只补缺，改词路径无条件重写这一段；
        # 其余段简报一字不动——旧简报把旧词端回去会让用户复制到改前版本。
        briefing_2 = (directory / "director" / "briefing-02.md").read_text(
            encoding="utf-8")
        assert REWRITTEN_MARKER in briefing_2
        assert "fixed stub establishing shot" not in briefing_2
        briefing_1 = (directory / "director" / "briefing-01.md").read_text(
            encoding="utf-8")
        assert "fixed stub establishing shot" in briefing_1

        # rewrite 账恰一行，feedback 为意见原文，prompt_before/after 可对照。
        rewrites = read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE)
        assert len(rewrites) == 1
        assert rewrites[0]["segment"] == 2
        assert rewrites[0]["feedback"] == FEEDBACK
        assert rewrites[0]["prompt_before"] == before_segment.strip()
        assert rewrites[0]["prompt_after"] == after_segment.strip()

        # 级联：通过行被作废行取代（账只追加）。
        ledger_rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in ledger_rows if row["event"] == "output"] == [1, 2]
        assert [row["segment"] for row in ledger_rows if row["event"] == "invalidate"] == [2]
        assert sorted(ledger.passed_director_rows(directory)) == [1]

        # 旧缓存整套已删：第 2 段（改词段）与第 3 段（级联下游）的都删，第 1 段的留。
        deleted = {path for path in planted if not path.exists()}
        assert {path.name for path in deleted} == {
            "seg_0001.frames.mkv", "seg_0001.meta.json",
            "seg_0002.frames.mkv", "seg_0002.meta.json"}
        assert keeper.is_file() and cache_directory.is_dir()

        # 段 job 已按新词续算：停在尾帧词审批（tailframe_review(2)），
        # segment_video 在该审批批掉后才挂；第 3 段回 pending 等下一轮。
        assert [item["segment_index"] for item in
                _pending(settled, "director_tailframe_review")] == [2]
        assert _pending(settled, "segment_video") == []


def test_director_feedback_rewrite_refuses_a_cache_directory_outside_the_root(
        director_app, monkeypatch):
    """波及区间缓存目录被链到根外：整轮不成立、盘上全停在改前（#394 复审 B2）。

    级联的目录级越界判据必须在记账之前**只读预判**：其前实现④记账 → ⑤级联才抛
    ``CacheOutOfRoot``，段文件/包/账已半新半旧，违反 spec「任一步失败整轮不成立」。
    本用例先建链接再提意见：断言的正是那一刻——段文件逐字节回滚（此处连写都没写）、
    rewrite 账零行、通过行不动、根外文件一个字节未被删。
    """
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module

    app, root, tmp_path = director_app
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))
    with _client(app) as client:
        session_id = _create(client)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        before_segment = segment_path(directory, 2).read_bytes()
        before_pack = zip_path_for(directory).read_bytes()
        outside = tmp_path / "outside-cache"
        outside.mkdir()
        victim = outside / "seg_0001.frames.mkv"
        victim.write_bytes(b"outside-segment-cache")
        cache_directory = _cache_directory(tmp_path)
        cache_directory.parent.mkdir(parents=True, exist_ok=True)
        # 段没跑过，缓存目录此刻尚不存在——正好是建链接的最小现场。
        assert not cache_directory.exists()
        try:
            cache_directory.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"本机建不了符号链接：{exc}")

        response = _reopen_with_feedback(client, session_id, 2, FEEDBACK)
        assert response.status_code == 200, response.text
        job = _wait_job(client, session_id, response.json()["job_id"])
        assert job["status"] == "failed", job
        assert job["error_code"] == "cache_out_of_root"

        settled = _wait_idle(client, session_id)
        assert _segment_row(settled, 2)["status"] == "passed"
        # 三处全停在改前：段文件、导演包、账；通过行也不动（级联根本没走到）。
        assert segment_path(directory, 2).read_bytes() == before_segment
        assert zip_path_for(directory).read_bytes() == before_pack
        assert read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE) == []
        rows = ledger.read_director_rows(directory)
        assert not [row for row in rows if row["event"] == "invalidate"]
        assert sorted(ledger.passed_director_rows(directory)) == [1, 2]
        # 根外文件原样留在盘上：越界零删除。
        assert victim.read_bytes() == b"outside-segment-cache"


def _client(app):
    from workbench_client import workbench_client
    return workbench_client(app)


def test_director_feedback_rewrite_validation_failure_has_zero_side_effects(
        director_app, monkeypatch):
    """改词产出校验不过：段文件/包/账/缓存逐字节不变，段仍 passed，原因可见。"""
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module

    app, root, tmp_path = director_app
    # 桩模型回一份缺三字段外壳的坏词：真实校验器必然判不合格（重写预算用尽）。
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            "overall_soundscape:\nrain\n[Shot 1] A woman turns.\n"))
    with _client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        planted = _plant_cache(cache_directory, (2,))
        before_segment = segment_path(directory, 2).read_bytes()
        before_pack = zip_path_for(directory).read_bytes()
        before_timeline = (pack_dir_for(directory) / "timeline.json").read_bytes()

        response = _reopen_with_feedback(client, session_id, 2, FEEDBACK)
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        job = _wait_job(client, session_id, job_id)
        assert job["status"] == "failed", job

        settled = _wait_idle(client, session_id)
        assert _segment_row(settled, 2)["status"] == "passed"
        # 三处逐字节不变：段文件、导演包 zip、包内 timeline。
        assert segment_path(directory, 2).read_bytes() == before_segment
        assert zip_path_for(directory).read_bytes() == before_pack
        assert (pack_dir_for(directory) / "timeline.json").read_bytes() == before_timeline
        # 账不落、缓存不动、通过行不作废。
        assert read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE) == []
        assert all(path.is_file() for path in planted)
        rows = ledger.read_director_rows(directory)
        assert not [row for row in rows if row["event"] == "invalidate"]
        assert sorted(ledger.passed_director_rows(directory)) == [1, 2]
        # 失败原因卡片可见：job 的 detail 里点名校验问题（服务端原话）。
        assert job.get("detail"), job
        assert "校验" in job["detail"] or "DIRECTOR" in job["detail"] or "无效" in job["detail"]
        # 失败收尾也要摘交接键（复审 S1）：留着会让下一次无关唤醒把旧意见当新意见
        # 再改一轮（原词重掷）。stage_state 不出 API，直接读会话文件核对。
        from minimax_h3_prompt.session_store import (
            DIRECTOR_REWRITE_FEEDBACK_KEY,
            load_session,
        )
        reloaded = load_session(root / Path(session_id))
        assert reloaded is not None
        assert str(2) not in (
            reloaded.stage_state.get(DIRECTOR_REWRITE_FEEDBACK_KEY) or {})


def test_director_feedback_rewrite_pack_failure_rolls_back_the_segment(
        director_app, monkeypatch):
    """打包失败：段文件回滚成改前版本，整轮不成立（不落账、不删缓存、不作废）。

    先在同一会话上跑通一轮成功改词（证明新词确实会落盘、包装确实会重打），
    再对下一轮注入打包失败——回滚断言才咬得住「先写新词、失败写回旧词」，
    而不是「从没写过新词」的假象（#397 变异两轮实测）。
    """
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module
    from minimax_h3_prompt.director import pack as pack_module

    app, root, tmp_path = director_app
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))

    def _broken_pack(*args, **kwargs):
        raise ValueError("桩：打包装配约束失败（第 2 段）")

    with _client(app) as client:
        session_id = _create(client)
        cache_directory = _cache_directory(tmp_path)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        planted = _plant_cache(cache_directory, (2,))

        # 第一轮成功：新词落盘、包重打、账落一行、通过行作废、缓存删——
        # 证明「写新词」这条路径真的走得通（回滚断言的前置）。
        first = _reopen_with_feedback(client, session_id, 2, FEEDBACK)
        assert first.status_code == 200, first.text
        assert _wait_job(
            client, session_id, first.json()["job_id"])["status"] == "succeeded"
        _wait_idle(client, session_id)
        rewritten_segment = segment_path(directory, 2).read_bytes()
        assert REWRITTEN_MARKER.encode("utf-8") in rewritten_segment
        assert read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE)

        # 把第 2 段重新交回通过（改词后段行停在 pending、步进机停在尾帧词
        # 审批——批掉它才挂 segment_video——用现成回交路径），这样第二轮
        # 改词面对的「改前词」就是上面那版新词，断言才有区分度。
        # #430 翻面：段行 pending + tailframe_review(2) 是现行停点（见文件头）；
        # 批审批后真实盘面为 segment_video(2) 在位（_pass_segment 的取数口）。
        detail = _wait_idle(client, session_id)
        assert _segment_row(detail, 2)["status"] == "pending"
        assert [item["segment_index"] for item in
                _pending(detail, "director_tailframe_review")] == [2]
        _approve_frame_review(
            client, session_id, "director_tailframe_review", 2)
        detail = _wait_idle(client, session_id)
        assert [item["segment_index"]
                for item in _pending(detail, "segment_video")] == [2]
        _pass_segment(client, session_id, _mp4(tmp_path, 214, "c2"), "c2.mp4")
        planted = _plant_cache(cache_directory, (2,))
        before_segment = segment_path(directory, 2).read_bytes()
        before_pack = zip_path_for(directory).read_bytes()
        assert before_segment == rewritten_segment

        # 第二轮注入打包失败：段文件必须逐字节回滚到第二轮的改前版本。
        monkeypatch.setattr(pack_module, "prepare_director_pack", _broken_pack)
        response = _reopen_with_feedback(client, session_id, 2, FEEDBACK)
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        job = _wait_job(client, session_id, job_id)
        assert job["status"] == "failed", job

        settled = _wait_idle(client, session_id)
        assert _segment_row(settled, 2)["status"] == "passed"
        assert segment_path(directory, 2).read_bytes() == before_segment
        assert zip_path_for(directory).read_bytes() == before_pack
        # 第二轮不落新账：rewrite 账仍只有第一轮那一行。
        rewrites = read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE)
        assert len(rewrites) == 1
        assert all(path.is_file() for path in planted)
        rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [2]
        assert sorted(ledger.passed_director_rows(directory)) == [1, 2]


def test_director_empty_feedback_keeps_the_current_reopen_semantics(director_app):
    """空意见：逐字走现行换一段（段词不动、不重打包、不落 rewrite 账）。"""
    app, root, tmp_path = director_app
    with _client(app) as client:
        session_id = _create(client)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        before_segment = segment_path(directory, 2).read_bytes()
        before_pack = zip_path_for(directory).read_bytes()

        response = client.post(f"/api/v1/sessions/{session_id}/segments/2/reopen")
        assert response.status_code == 200, response.text
        assert response.json() is None  # 空意见无 job，与现行换一段逐字一致

        settled = _wait_idle(client, session_id)
        # #430 翻面：空意见换一段后段行停在 pending（非旧 waiting_video），
        # 且步进机先停在尾帧词审批（``director_tailframe_review(2)``）——
        # ``segment_video`` 要等该审批批掉才挂（见文件头编注；探针实测：
        # 空意见后 pending 为 tailframe_review(2)、段行 pending）。
        assert _segment_row(settled, 2)["status"] == "pending"
        assert [item["segment_index"] for item in
                _pending(settled, "director_tailframe_review")] == [2]
        assert _pending(settled, "segment_video") == []
        assert _segment_row(settled, 3)["status"] == "pending"
        assert segment_path(directory, 2).read_bytes() == before_segment
        assert zip_path_for(directory).read_bytes() == before_pack
        assert read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE) == []
        rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [2]


def test_director_feedback_rewrite_works_on_r2v(director_app, monkeypatch):
    """r2v 带意见改词与 fl2v 同级（#394 复审建议 5）：一份编排不分模式。

    r2v 的段文件是六节外壳、定义块来自 refdefs，改词仍要过同一份 r2v 校验器；
    这里照 ``test_api_fake_pipeline_director_r2v`` 的素材循环走到单段打包，再在
    已通过段上提意见——断言与 fl2v 主用例同级：段文件新词、包内一致、``rewrite``
    恰一行、通过行作废、旧缓存整套删、段回 ``pending``。
    """
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module
    from minimax_h3_prompt.director.frames import (
        FPS,
        DirectorPlan,
        DirectorSegment,
        align_frames,
        give_images_for,
        is_guided,
    )
    from minimax_h3_prompt.director.planning import plan_path, read_plan_json

    app, root, tmp_path = director_app

    def _single_r2v_plan(mode, total_s):
        """r2v 的桩规划（fake_pipeline 本身只给 fl2v/i2v 造多段）。"""
        landed = align_frames(round(float(total_s) * FPS))
        return DirectorPlan(mode=mode, total_frames=landed, segments=(
            DirectorSegment(
                index=1, type="opening", guided=is_guided("opening"),
                start_frame=0, end_frame=landed,
                declared_frames=landed, export_frames=landed,
                summary="第 1 段（桩）", end_hook="第 1 段落定画面（桩）",
                give_images=tuple(give_images_for("opening", mode))),))

    monkeypatch.setattr(fake_pipeline, "director_plan", _single_r2v_plan)
    # 改词正文必须是 r2v 六节可组装形状：定义块由真实组装器按盘上段文件注入，
    # 模型只写 summary/detailed_description/soundscape/music（与首写 reply 同一份）。
    # 换一个标志串，断言才分得清「新词」与「原样」。
    rewritten_reply = fake_pipeline.director_segment_reply().replace(
        "4 秒雨夜街口", "4 秒雨夜街口·改词")
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(rewritten_reply))

    def _ref_png(seed: int) -> bytes:
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), (seed % 256, 40, 90)).save(buffer, format="PNG")
        return buffer.getvalue()

    def _upload_ref(client, session_id: str, seed: int, name: str | None = None):
        data = {} if name is None else {"name": name}
        resp = client.post(
            f"/api/v1/sessions/{session_id}/assets",
            files={"file": ("ref.png", _ref_png(seed), "image/png")}, data=data)
        assert resp.status_code == 201, resp.text
        return resp.json()["asset_id"]

    with _client(app) as client:
        session_id = _create(client, mode="r2v")
        # r2v 的素材集合由用户上传建立（台账语义名）：先传两件，阶段 1 才有参考素材。
        _upload_ref(client, session_id, 1, name="橘猫")
        _upload_ref(client, session_id, 2, name="台灯")
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        assert _wait_job(
            client, session_id, started.json()["job_id"])["status"] == "succeeded"

        # #435 翻面：r2v 统一链两卡（镜头审→词终审）批完落素材循环入口
        # （旧单卡 stage1_review 同步决议 + asset_loop 字面已删）；推进件按
        # pending 种类逐张批到 asset_image 出现，与 segments 文件同一口径。
        detail = _approve_stage1_gates(client, session_id, "asset_image")
        # 素材循环：第 1 件第一轮必被桩校对判不过（与 r2v 端到端用例同一条），
        # 同号重交一次；第 2 件一次通过。收尾自动接规划/写段/打包。
        todo = [item for item in _pending(detail, "asset_image")
                if item["asset_index"] == 1][0]
        _resolve(client, session_id, todo["item_id"],
                 {"asset_id": _upload_ref(client, session_id, 11)})
        detail = _wait_idle(client, session_id)
        reopened = [item for item in _pending(detail, "asset_image")
                    if item["asset_index"] == 1][0]
        assert "差异" in reopened["reason"]
        _resolve(client, session_id, reopened["item_id"],
                 {"asset_id": _upload_ref(client, session_id, 12)})
        detail = _wait_idle(client, session_id)
        todo2 = [item for item in _pending(detail, "asset_image")
                 if item["asset_index"] == 2][0]
        _resolve(client, session_id, todo2["item_id"],
                 {"asset_id": _upload_ref(client, session_id, 13)})
        detail = _wait_idle(client, session_id)
        assert _pending(detail, "segment_video"), detail["action_items"]

        directory = root / Path(session_id)
        plan = read_plan_json(plan_path(directory))
        assert plan.mode == "r2v" and len(plan.segments) == 1
        cache_directory = _cache_directory(tmp_path)
        _pass_segment(client, session_id,
                      _mp4(tmp_path, plan.segments[0].export_frames, "r2v"), "r2v.mp4")
        planted = _plant_cache(cache_directory, (1,))
        before_segment = segment_path(directory, 1).read_text(encoding="utf-8")
        assert "改词" not in before_segment

        response = _reopen_with_feedback(client, session_id, 1, FEEDBACK)
        assert response.status_code == 200, response.text
        job = _wait_job(client, session_id, response.json()["job_id"])
        assert job["status"] == "succeeded", job
        settled = _wait_idle(client, session_id)

        after_segment = segment_path(directory, 1).read_text(encoding="utf-8")
        assert after_segment != before_segment and "改词" in after_segment
        assert _timeline_segment_prompt(directory, 1).strip() == after_segment.strip()
        rewrites = read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE)
        assert len(rewrites) == 1
        assert rewrites[0]["segment"] == 1
        assert rewrites[0]["feedback"] == FEEDBACK
        rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [1]
        assert sorted(ledger.passed_director_rows(directory)) == []
        # r2v 单段无下游级联；无双门（尾帧词只在 fl2v）——改词收尾后段
        # job 已续算到等视频，段行 waiting_video、segment_video(1) 在位。
        # 与 fl2v 的 pending 停点不同：模式差异在双门有无，不在改词编排
        # （文件头编注的 pending 面只对带双门路径成立）。
        assert _segment_row(settled, 1)["status"] == "waiting_video"
        assert [item["segment_index"]
                for item in _pending(settled, "segment_video")] == [1]
        assert all(not path.exists() for path in planted)
        # 简报同步换新词（#394 复审 B4 走同一份渲染口，不分模式）。
        briefing = (directory / "director" / "briefing-01.md").read_text(
            encoding="utf-8")
        assert "改词" in briefing


def test_rewrite_pack_wording_is_narrowed_to_resume_vs_rewrite():
    """「改词不重打包」旧口径已收窄为「续跑不重打包、改词必重打包」（#397）。

    断言钉的是**行为文案本身**（jobs.py 里的两句运行文案），不是文档指针：
    旧句一旦回潮，续跑报告会把改词路径也说成「不重打包」——两个相反口径
    同时挂在系统里（spec #394 US20）。扰动验红见 mutation_check 的
    ``pack_wording_reverts_to_no_rewrite_repack``。
    """
    jobs_source = (
        Path(__file__).resolve().parents[1]
        / "src" / "minimax_h3_prompt" / "api" / "jobs.py"
    ).read_text(encoding="utf-8")
    assert "续跑不重打包；改词必重打包（#397）" in jobs_source
    assert "改词不重打包" not in jobs_source
    assert "初始包是计划、改词不重打包" not in jobs_source


def test_rewrite_forces_repack_when_user_lands_new_wording(
        director_app, monkeypatch, tmp_path):
    """「改词强制重打」触发事实（#427 二）：用户落新词（带意见改词）→ 强制重打。

    触发事实是**用户落了新词**（段文件被改词路径写回新正文），不是 zip 在不在：
    改词路径无条件调 ``prepare_director_pack`` 重打——zip 已在也不能跳过，
    否则包里会是旧词冒充新词。与续跑条（zip 在就跳过）是一对相反判据，
    各钉触发事实、禁止合并（spec #414 导演台文生章）：把两条并成一条断言，
    「zip 在时改词仍重打」这一半就会失去独立守卫。
    """
    from minimax_h3_prompt.api import fake_pipeline, jobs as jobs_module

    app, root, _tmp = director_app
    monkeypatch.setattr(
        jobs_module, "build_chat_model",
        lambda: fake_pipeline.StubChatModel(
            fake_pipeline.director_rewritten_prompt()))
    with _client(app) as client:
        session_id = _create(client)
        _pass_two_segments(client, session_id, tmp_path)
        directory = root / Path(session_id)
        zip_file = zip_path_for(directory)
        assert zip_file.is_file(), "前置：盘面已有包（续跑条的触发面）"
        before_zip = zip_file.read_bytes()
        before_segment = segment_path(directory, 1).read_text(encoding="utf-8")

        # 用户落新词：带意见改词（触发事实本尊——意见原文落进交接键）。
        response = _reopen_with_feedback(client, session_id, 1, FEEDBACK)
        assert response.status_code == 200, response.text
        job = _wait_job(client, session_id, response.json()["job_id"])
        assert job["status"] == "succeeded", job
        _wait_idle(client, session_id)

        after_segment = segment_path(directory, 1).read_text(encoding="utf-8")
        assert after_segment != before_segment, "触发事实成立：新词已落段文件"
        # 包必须已重打：zip 内容变化且包内段词与段文件逐字一致（旧词包冒充新词
        # 会在这一条上红）。
        assert zip_file.read_bytes() != before_zip, "触发事实=用户落新词，zip 必须重打"
        assert _timeline_segment_prompt(directory, 1).strip() == after_segment.strip()
