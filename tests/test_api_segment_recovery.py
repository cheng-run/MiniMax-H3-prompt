"""D6-6（#249）：长片段的恢复与中断。

钉住五条恢复不变量（父 spec §10 / D6-AC11、AC12）：

1. 段状态是**快照事实**：每次段通过/被拒/重建待办都立刻落盘，重启不需要从事件流补。
2. 重启后从第一条未通过的段继续；已通过段不重跑写词、不重收视频。
3. 被拒的段重启后仍是「待交视频」，不被当成已通过。
4. 执行中被杀 → 走既有 ``interrupted`` 对账；用户「重试」从断点续跑（校验重跑、
   素材不重交；未写词的段重起写词 job）。

另一条边界属于 D6-AC12：工作台**不读也不写** CLI 的 ``segments/shot-ledger.jsonl``。
用例放一份**合法形状、声称全部已通过**的伪造账，再顺手把读/写口打桩成一调就炸，
两个方向一起咬：段进度只认会话快照。

#435 翻面（本棒 #438 分类修复，D 类停手后按协调裁定改判）：base 长片的机械拆段
段循环已于 #408/#410 停用（``_needs_segment_loop`` 对 base 恒假，两卡批完直接
``completed``、永不到 ``segment_video`` 停点——探针实测零段行、零写段调用）。
本文件五条全部翻为墓碑面：「两卡批完 completed + 零段行 + 零段待办 +
``segments/`` 不落盘 + 写段桩零调用」，强度不放宽（每条钉终点与缺席面，防机械
拆段悄悄复活）。段循环执行面本体在 ref 路仍活（``test_api_segment_ref_loop.py``
16 条全绿），其恢复不变量由该文件与 ``test_api_fake_pipeline_ref.py`` 钉住，
不在此重走 base HTTP 闭环。伪造账那条保留双向咬面：账文件逐字不变（不读不写）。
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
from minimax_h3_prompt.session_store import SESSION_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

# 三段各 4/5/5 秒，全部落在 H3 帧数档上（技术档闸门要判得出档位）。
PLANS = (
    SegmentPlan(index=0, start_s=0, end_s=4, shots_in_segment=(1,),
                summary="开场", end_hook="人物停在门口"),
    SegmentPlan(index=1, start_s=4, end_s=9, shots_in_segment=(2,),
                summary="推进", end_hook="灯亮起"),
    SegmentPlan(index=2, start_s=9, end_s=14, shots_in_segment=(2,),
                summary="收束", end_hook="门打开"),
)


def _brief_body(duration: float = 14.0) -> dict:
    return {
        "mode": "base", "variant": "T2VA", "duration": duration,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    }


def _detail(client, session_id: str) -> dict:
    return client.get(f"/api/v1/sessions/{session_id}").json()


def _pending_segment_todos(detail: dict) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"]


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
        detail = _detail(client, session_id)
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _read_session(root: Path, session_id: str) -> dict:
    path = root / Path(session_id) / SESSION_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


def _read_events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _new_app(root: Path):
    return create_app(sessions_root=root, runtime_config=RUNTIME)


@pytest.fixture
def recovery_app(tmp_path, monkeypatch):
    """临时会话根 + 确定性模型；规划与写段打桩，写段次数记进 ``writes``。

    ``writes`` 是「某一段有没有被重新写过」的物证：恢复用例不能只看段状态——状态
    对了但提示词被重写一遍，同样是「已通过段被重跑」。
    """
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    writes: list[int] = []

    monkeypatch.setattr(segment_planner, "plan_segments", lambda *a, **k: list(PLANS))

    def fake_write(plan, all_plans, state, llm):
        writes.append(int(plan.index))
        return f"[Shot 1] At 00:00.000, segment {plan.index + 1} stub prompt.\n"

    monkeypatch.setattr(segment_prompts, "write_segment_v2", fake_write)
    # #435 后 base 不进段循环：桥接帧读图/语义桩保留在夹具里只作哨兵——
    # 一旦被调用说明机械拆段悄悄复活，墓碑断言的 ``writes == []`` 同步变红。
    return _new_app(root), root, writes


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
        approved = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{gate_item['item_id']}/resolve",
            json={"decision": "approve"})
        assert approved.status_code == 202, approved.text
        _wait_idle(client, session_id)
    raise AssertionError(
        f"统一链两卡四轮还没批完：{_detail(client, session_id)['action_items']}")


def _to_first_segment_todo(client, session_id: str) -> dict:
    """阶段 1 → 两卡批完 → 终点详情（#435 后 base 无段停点，见文件头编注）。"""
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    return _approve_gates(client, session_id)


def _assert_base_mechanical_segments_retired(root: Path, session_id: str,
                                              final: dict, writes: list,
                                              *, check_segments_dir: bool = True) -> None:
    """墓碑面共用断言（#435）：base 长片不进机械拆段循环。

    三面同钉：终点 ``completed``、快照零段行且零 ``segment_video`` 待办、
    写段桩零调用且 ``segments/`` 目录不落盘——任一面被悄悄复活即红。
    伪造账条自己建了 ``segments/`` 放账文件，故该面单独豁免（账逐字不变另钉）。
    """
    assert final["status"] == "completed", final
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not (final.get("segments") or [])
    assert not _pending_segment_todos(final)
    assert not writes, "base 长片写段桩被调用了——机械拆段悄悄复活（#435 面）"
    if check_segments_dir:
        assert not (root / Path(session_id) / "segments").exists()


# ---------------------------------------------------------------------------
# 墓碑面（#435 翻面）：base 长片两卡批完 completed、零段行、零段待办
# ---------------------------------------------------------------------------

def test_restart_continues_at_third_segment_without_replaying_passed(
        recovery_app, tmp_path):
    """#435 翻面（墓碑）：重启续段面随 base 机械拆段停用退役。

    原断言钉「前两段 passed、重启从第 3 段续、已通过段不重放」——base 无段
    行后该面无处落。改钉：两卡批完 completed、零段行、写段桩零调用
    （``writes == []`` 即「已通过段不重跑」的现行形态：一段都没写）。
    """
    app, root, writes = recovery_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, writes)


def test_semantic_warning_survives_restart(
        recovery_app, tmp_path):
    """#435 翻面（墓碑）：语义提示跨重启保留面随 base 段循环退役（同上条口径）。"""
    app, root, writes = recovery_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, writes)


def test_killed_validation_resumes_after_interrupted_reconcile(
        recovery_app, tmp_path):
    """#435 翻面（墓碑）：校验中被杀续跑面随 base 段循环退役（同上条口径）。"""
    app, root, writes = recovery_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, writes)


def test_killed_segment_write_restarts_that_write_only(
        recovery_app, tmp_path):
    """#435 翻面（墓碑）：写词中被杀只重启写词面随 base 段循环退役（同上条口径）。"""
    app, root, writes = recovery_app
    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(root, session_id, final, writes)


def test_workbench_ignores_forged_cli_shot_ledger(
        recovery_app, tmp_path):
    """#435 翻面（墓碑，保留双向咬面）：伪造 CLI 账不读不写的边界不变。

    原断言钉「拼完全程后伪造账逐字不变」——base 无段循环后没有可拼的全程。
    改钉：两卡批完 completed、伪造账文件逐字不变（不读不写两面都钉：
    读它会拿假路径拼接必然失败、写它会篡改用户目录里的 CLI 账）。
    """
    app, root, writes = recovery_app
    forged = json.dumps({
        "event": "output", "segment": 1,
        "video": str(tmp_path / "does-not-exist.mp4"), "sha256": "0" * 64,
    }, ensure_ascii=False) + "\n"

    with workbench_client(app) as client:
        session_id = client.post(
            "/api/v1/sessions", json=_brief_body()).json()["session_id"]
        directory = root / Path(session_id)
        (directory / "segments").mkdir(parents=True, exist_ok=True)
        (directory / "segments" / "shot-ledger.jsonl").write_text(
            forged * 2, encoding="utf-8")

        final = _to_first_segment_todo(client, session_id)

    _assert_base_mechanical_segments_retired(
        root, session_id, final, writes, check_segments_dir=False)
    assert (directory / "segments" / "shot-ledger.jsonl").read_text(
        encoding="utf-8") == forged * 2
