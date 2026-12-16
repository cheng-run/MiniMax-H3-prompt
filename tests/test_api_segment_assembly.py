"""D6（#248）：拼接与交付纵切——末段通过自动拼成 ``final.mp4`` 并收成 completed。

钉住五件事：
1. 最后一段通过后**自动**起拼接 job（``stage=segmenting``），用户不需要点任何按钮。
2. 拼接成功产出 ``final.mp4``、登记为既有 ``video`` 产物、可按 Range 读取；会话转
   ``completed``，**没有交付确认闸门**（D4 已裁定）。
3. 缺段不拼半成品：``assemble_film`` 的 reason 原样进 ``job.failed`` 的 detail（它已点名
   第几段），会话 ``failed``、盘上没有 ``final.mp4``——不许改写成泛泛的「拼接失败」。
4. 补齐后走既有重试机制（``POST /jobs``）续拼成功，已通过段不重收、不重传。
5. 工作台不读也不写 CLI 的 ``segments/shot-ledger.jsonl``。

「缺段」怎么构造：段表来自本会话的 ``segments/plan.json``，而 CLI 与工作台共用目录
布局（spec §10「同一个会话目录若曾被 CLI 跑过」）。CLI 在同一目录写下自己的一套段表
时，plan.json 的段数会多于快照里已通过的段——这正是 ``assemble_film`` 的点名缺段分支。
拼接真跑 ffmpeg（``TRIM_FIRST_FRAME`` 重编码），造件用 ``write_h3_tier_mp4``。

#435 翻面（本棒 #438 分类修复，D 类停手后按协调裁定改判）：base 长片的机械拆段
段循环已于 #408/#410 停用（``_needs_segment_loop`` 对 base 恒假，两卡批完直接
``completed``、永不到段待办停点——探针实测零段行、零拼接）。
本文件三条全部翻为墓碑面：「两卡批完 completed + 零段行 + 无 ``final.mp4``」，
强度不放宽（每条钉终点与缺席面，防机械拆段/拼接悄悄复活）。
段循环拼接执行面本体在 ref 路仍活，由 ``test_api_fake_pipeline_ref.py`` 的
``final.mp4`` 闭环断言（:295-300）与 ``test_api_segment_ref_loop.py`` 钉住，
不在此重走 base HTTP 闭环。伪造账条保留双向咬面（文件逐字不变）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory, segment_planner, segment_prompts
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.segment_planner import SegmentPlan
from minimax_h3_prompt.workbench_store import EVENT_TYPES
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

# 两段 6 秒（H3 6 秒档 = 158 帧）：24 秒的真实长片太重，3 段里两段就够证明「末段触发，
# 而不是第一段就拼」。
PLANS = (
    SegmentPlan(index=0, start_s=0, end_s=6, shots_in_segment=(1,),
                summary="开场", end_hook="人物停在门口"),
    SegmentPlan(index=1, start_s=6, end_s=12, shots_in_segment=(2,),
                summary="收束", end_hook="灯亮起"),
)

def _brief_body(duration: float = 12.0, variant: str = "T2VA",
                plot: str = "雨夜旧信") -> dict:
    return {
        "mode": "base", "variant": variant, "duration": duration,
        "style": "写实", "language": "Chinese", "plot": plot,
    }


def _wait_job(client, session_id: str, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _wait_until(client, session_id: str, predicate, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _pending_segment_todos(detail: dict) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"]


def _upload(client, session_id: str, path: Path) -> str:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (path.name, path.read_bytes(), "video/mp4")})
    assert resp.status_code == 201, resp.text
    return resp.json()["asset_id"]


def _resolve(client, session_id: str, item_id: str, body: dict):
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve", json=body)


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _session_dir(root: Path, session_id: str) -> Path:
    return root / Path(session_id)


@pytest.fixture
def loop_app(tmp_path, monkeypatch):
    """临时会话根 + 确定性模型；规划/写段/语义判据都打在既有函数上。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"

    monkeypatch.setattr(segment_planner, "plan_segments", lambda *a, **k: list(PLANS))
    monkeypatch.setattr(
        segment_prompts, "write_segment_v2",
        lambda plan, all_plans, state, llm:
            f"[Shot 1] At 00:00.000, segment {plan.index + 1} stub prompt.\n")
    # #435 后 base 不进段循环：桥接帧读图/语义桩随段循环退役一并删去——
    # 它们只服务 HTTP 段校验闭环，留着只会误导后来人以为 base 还走段循环。
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


def _wait_idle(client, session_id: str, timeout: float = 15.0) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。

    两卡序下决议起 ``mainstream_continue`` job 异步挂下一卡——不等停稳
    取卡会抢空（与已落的 ``_approve_stage1_gates`` 同纪律）。
    """
    return _wait_until(
        client, session_id,
        lambda body: body["status"] != "running" and not any(
            job["status"] == "running" for job in body["jobs"]), timeout)


def _approve_gates(client, session_id: str) -> dict:
    """#435 翻面共用推进件：逐张批统一两卡到停稳（镜头审＋词终审）。

    旧「批第一张 pending 即到段待办」在单卡口径下成立；两卡口径下只批第一
    张永远等不到段待办，且 base 两卡批完直接 ``completed``——推进件走到
    「无 pending」即返回终点详情（completed），四轮耗尽抛错带盘面待办全表。
    """
    for _gate_round in range(4):
        detail = _wait_idle(client, session_id)
        if _pending_segment_todos(detail):
            return detail
        pending = [item for item in detail["action_items"]
                   if item["status"] == "pending"]
        if not pending:
            if detail["status"] == "completed":
                return detail
            raise AssertionError(detail["action_items"])
        gate_item = pending[0]
        assert gate_item["kind"] in ("mainstream_shot_review",
                                     "mainstream_prompt_review"), detail["action_items"]
        approved = _resolve(
            client, session_id, gate_item["item_id"], {"decision": "approve"})
        assert approved.status_code == 202, approved.text
        _wait_idle(client, session_id)
    raise AssertionError(
        f"统一链两卡四轮还没批完："
        f"{client.get(f'/api/v1/sessions/{session_id}').json()['action_items']}")


def _to_first_segment_todo(client, session_id: str) -> dict:
    """阶段 1 → 两卡批完 → 终点详情（#435 后 base 无段停点，见文件头编注）。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return _approve_gates(client, session_id)


def _assert_base_mechanical_segments_retired(root: Path, session_id: str,
                                              final: dict) -> None:
    """墓碑面共用断言（#435）：base 长片不进机械拆段、不产 ``final.mp4``。

    三面同钉：终点 ``completed``、快照零段行且零 ``segment_video`` 待办、
    盘上无 ``final.mp4``——任一面被悄悄复活即红。伪造账条自己建了
    ``segments/``，目录面不查（账逐字不变另钉）。
    """
    assert final["status"] == "completed", final
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not (final.get("segments") or [])
    assert not _pending_segment_todos(final)
    assert not (_session_dir(root, session_id) / "final.mp4").exists()


# ---------------------------------------------------------------------------
# 墓碑面（#435 翻面）：base 长片两卡批完 completed、无 final.mp4
# ---------------------------------------------------------------------------

def test_last_segment_auto_assembles_final_film_and_completes(
        loop_app):
    """#435 翻面（墓碑）：末段自动拼接面随 base 机械拆段停用退役。

    原断言钉「末段通过自动拼 ``final.mp4``」——base 无段行后无拼接可自动。
    改钉：两卡批完 completed、零段行、盘上无 ``final.mp4``（防拼接悄悄复活）。
    拼接执行面在 ref 路仍活，由 ``test_api_fake_pipeline_ref.py`` 闭环钉住。
    """
    app, root = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final)
    # 事件类型仍闭合：终点流只用既有类型（拼接事件面随拼接退役，不新增）。
    types = [event["type"] for event in _events(root, session_id)]
    assert set(types) <= set(EVENT_TYPES)


def test_missing_segment_fails_with_named_segment_and_retry_after_fix(
        loop_app):
    """#435 翻面（墓碑）：缺段点名失败面随 base 段循环退役（同上条口径）。

    缺段 reason 纯函数面（``assemble_film`` 点名文案）在拼接层另有守卫，
    不在此重走 base HTTP 闭环。
    """
    app, root = loop_app

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final)


def test_forged_shot_ledger_is_neither_read_nor_written(loop_app):
    """#435 翻面（墓碑，保留双向咬面）：伪造 CLI 账不读不写的边界不变。

    原断言钉「拼完全程后伪造账逐字不变」——base 无段循环后没有可拼的全程。
    改钉：两卡批完 completed、伪造账文件逐字不变（不读不写两面都钉）。
    """
    app, root = loop_app
    forged = json.dumps({
        "event": "output", "segment": 1,
        "video": "does-not-exist.mp4", "sha256": "0" * 64,
    }, ensure_ascii=False) + "\n"

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        directory = _session_dir(root, session_id)
        (directory / "segments").mkdir(parents=True, exist_ok=True)
        (directory / "segments" / "shot-ledger.jsonl").write_text(
            forged * 2, encoding="utf-8")

        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final)
    assert (directory / "segments" / "shot-ledger.jsonl").read_text(
        encoding="utf-8") == forged * 2
