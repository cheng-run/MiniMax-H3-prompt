"""D6-7（#250）：桩管线造合规段视频 + 三段 CI 全闭环。

两层判据：

1. **造件**：桩用 ffmpeg 现造的 6 秒档视频必须是 H3 实测档位（158 帧 / 736×1280），
   并且过得了**真实的** ``preflight.check_segment_video``——为了「让桩过」去放宽闸门
   等于让 CI 假绿。
2. **闭环**：18 秒 / 3 段走完规划 → 写词 → 回交 → 校验 → 拼接，``final.mp4`` 存在
   且可读；全程不建模型、不碰 ComfyUI、不读 ``output/accept-*``（D6-AC13/AC15）。

段长必须是 H3 真能生成的档位（4/5/6 秒，2026-11-12 用户裁定）：桩规划不再按 10 秒
上限等分，否则 8/9 秒的段在真实闸门上只能拿到「无法确证档位」的 warning。

#435 翻面（本棒 #438 分类修复，D 类停手后按协调裁定改判）：base 长片的机械拆段
段循环已停用（``_needs_segment_loop`` 对 base 恒假，两卡批完直接 ``completed``、
永不到 ``segment_video`` 停点）。三段闭环条翻为墓碑面：「两卡批完 completed +
零段行 + 无 ``final.mp4``」（探针：桩 base 18 秒两卡后 completed）。
造件三条（``write_segment_video`` 纯函数面）保留不变；段循环拼接执行面本体在
ref 路仍活，由 ``test_api_fake_pipeline_ref.py`` 闭环钉住。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api import fake_pipeline
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.tools.frame_match import video_meta
from minimax_h3_prompt.tools.preflight import (
    EXPECTED_VIDEO_SIZE,
    H3_TIER_FRAMES,
    check_segment_video,
)
from minimax_h3_prompt.workbench_store import EVENT_TYPES
from workbench_client import workbench_client

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"

# 18 秒 = 3 段 × 6 秒（H3 的 4/5/6 秒档里最大的那一档），正好覆盖「三段闭环」。
LONGFORM_SECONDS = 18.0


def _brief_body(duration: float = LONGFORM_SECONDS) -> dict:
    return {
        "mode": "base", "variant": "T2VA", "duration": duration,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信的雨夜街口",
    }


def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _wait_until(client, session_id: str, predicate, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _wait_idle(client, session_id: str, timeout: float = 60.0) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。"""
    return _wait_until(
        client, session_id,
        lambda body: body["status"] != "running" and not any(
            job["status"] == "running" for job in body["jobs"]), timeout)


def _approve_two_gates(client, session_id: str) -> dict:
    """#435 翻面共用推进件：逐张批统一两卡（镜头审＋词终审）到停稳。"""
    for _gate_round in range(4):
        detail = _wait_idle(client, session_id)
        pending = [entry for entry in detail["action_items"]
                   if entry["status"] == "pending"
                   and entry["kind"] in ("mainstream_shot_review",
                                          "mainstream_prompt_review")]
        if not pending:
            return detail
        gate_item = pending[0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{gate_item['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        if resp.json() is not None:
            job = _wait_job(client, session_id, resp.json()["job_id"])
            assert job["status"] == "succeeded", job
        _wait_idle(client, session_id)
    raise AssertionError(
        f"统一链两卡四轮还没批完："
        f"{client.get(f'/api/v1/sessions/{session_id}').json()['action_items']}")


def _pending_segment_todos(detail: dict) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"]


def _upload(client, session_id: str, path: Path) -> str:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (path.name, path.read_bytes(), "video/mp4")})
    assert resp.status_code == 201, resp.text
    return resp.json()["asset_id"]


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_stub_segment_video_passes_the_real_gate(tmp_path):
    """6 秒档造件：帧数/尺寸从仓内常量派生，真实闸门判它没有 error。

    这一条直接拿 ``check_segment_video``（生产闸门，不是测试重写的副本）判桩产物：
    桩造的视频若不合规，CI 里的「段校验通过」就是假的。
    """
    video = fake_pipeline.write_segment_video(tmp_path / "seg-06.mp4", 6)

    meta = video_meta(video)
    assert meta["frames"] == H3_TIER_FRAMES[6]
    assert (meta["width"], meta["height"]) == EXPECTED_VIDEO_SIZE
    issues = check_segment_video(video, expected_seconds=6)
    assert [issue for issue in issues if issue.severity == "error"] == []


def test_stub_segment_video_refuses_unknown_tiers(tmp_path):
    """档外秒数直接报错、不落文件：桩不静默造一段闸门证不了档位的视频。

    8 秒件在真实闸门上只拿得到 ``segment_video_duration_unknown_tier``（warning），
    交上去会被当成「通过了档位判定」——桩宁可不造，也不给 CI 这种假绿。
    """
    with pytest.raises(ValueError, match="H3 实测档位"):
        fake_pipeline.write_segment_video(tmp_path / "seg-08.mp4", 8)
    assert not (tmp_path / "seg-08.mp4").exists()


def test_stub_segment_plan_uses_only_h3_tier_lengths():
    """桩规划的每段时长都落在 H3 实测档位（4/5/6），且无缝覆盖总时长。

    判据不是「拆成几段」而是「拆出来的段 H3 真能生成」：按 10 秒上限等分会拆出
    8/9 秒的段，真实闸门只能给「无法确证档位」的 warning，CI 就证不了档位合规。
    """
    for total in (11, 12, 13, 18, 23, 24, 60):
        plans = fake_pipeline.segment_plan(total)
        durations = [plan.duration_s for plan in plans]
        assert sum(durations) == total, (total, durations)
        assert set(durations) <= set(H3_TIER_FRAMES), (total, durations)
        assert [plan.start_s for plan in plans] == [0, *[p.end_s for p in plans[:-1]]]


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    """开桩的真实 FastAPI + 临时会话根；``build_chat_model`` 一调就炸。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


def test_fake_pipeline_runs_the_three_segment_closed_loop(fake_app, tmp_path):
    """#435 翻面（墓碑）：base 18 秒长片不再走三段机械拆段闭环。

    原断言钉「规划 → 写词 ×3 → 回交 ×3 → 校验 ×3 → 拼接，final.mp4 可读」——
    base 两卡批完直接 completed、无段行后该面不可达。改钉：两卡批完
    completed、零段行、零段待办、盘上无 ``final.mp4``、无 ``segments/`` 目录
    （防机械拆段悄悄复活）。造件纯函数面由同文件三条造件用例钉住不变；
    段循环拼接执行面在 ref 路仍活（``test_api_fake_pipeline_ref.py``）。
    """
    app, root = fake_app
    assert app.state.job_runner.fake_pipeline is True

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])

        detail = _approve_two_gates(client, session_id)

    assert detail["status"] == "completed", detail
    assert [entry["kind"] for entry in detail["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not (detail.get("segments") or [])
    assert not _pending_segment_todos(detail)
    assert not (root / Path(session_id) / "final.mp4").exists()
    assert not (root / Path(session_id) / "segments").exists()

    types = [event["type"] for event in _events(root, session_id)]
    # 十种事件闭合：段循环挤进既有事件，不新增类型（D6 §11）。
    assert set(types) <= set(EVENT_TYPES)
    assert len(EVENT_TYPES) == 10
    assert "job.failed" not in types
