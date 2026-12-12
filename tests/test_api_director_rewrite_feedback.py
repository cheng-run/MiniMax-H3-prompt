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

桩管线下改词模型走 ``api.jobs.build_chat_model`` 这一处接缝（测试在该层打桩）：
``fake_pipeline`` 开启时执行器不建真实模型，改用 ``director_rewritten_prompt``
那一份固定合格正文——它仍要过真实校验器与真实打包器，与 CLI 改词同一条路径。
"""
from __future__ import annotations

import json
from pathlib import Path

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
    _run_to_first_todo,
    _segment_row,
    _submit_cut_image,
    _pass_segment,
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
        assert _wait_job(client, session_id, job_id)["status"] == "succeeded"

        settled = _wait_idle(client, session_id)
        rows = {row["index"]: row for row in settled["segments"]}
        # fl2v 级联同口径：第 2 段回 pending（随后段 job 挂简报停在等视频），
        # 第 3 段同样回 pending（它锚在第 2 段末帧上）；第 1 段不动。
        assert rows[1]["status"] == "passed"
        assert rows[2]["status"] == "waiting_video"
        assert rows[2]["video_asset_id"] == ""
        assert rows[3]["status"] == "pending"
        assert rows[3]["video_asset_id"] == ""

        # 段文件是新词，包内段词与段文件一致（强制重打包，不是「zip 已在就跳过」）。
        after_segment = segment_path(directory, 2).read_text(encoding="utf-8")
        assert after_segment != before_segment
        assert REWRITTEN_MARKER in after_segment
        assert _timeline_segment_prompt(directory, 2).strip() == after_segment.strip()
        # 第 1、3 段段词一个字不动（只改轮到的那一段）。
        assert segment_path(directory, 1).read_text(encoding="utf-8")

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

        # 段 job 已按新词重挂：第 2 段等视频待办在位，第 3 段回 pending 等下一轮。
        assert [item["segment_index"] for item in _pending(settled, "segment_video")] == [2]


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

        # 把第 2 段重新交回通过（改词后段回 pending，等视频——用现成回交路径），
        # 这样第二轮改词面对的「改前词」就是上面那版新词，断言才有区分度。
        detail = _wait_idle(client, session_id)
        assert _segment_row(detail, 2)["status"] == "waiting_video"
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
        assert _segment_row(settled, 2)["status"] == "waiting_video"
        assert _segment_row(settled, 3)["status"] == "pending"
        assert segment_path(directory, 2).read_bytes() == before_segment
        assert zip_path_for(directory).read_bytes() == before_pack
        assert read_segment_ledger(directory, event=SEGMENT_EVENT_REWRITE) == []
        rows = ledger.read_director_rows(directory)
        assert [row["segment"] for row in rows if row["event"] == "invalidate"] == [2]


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
