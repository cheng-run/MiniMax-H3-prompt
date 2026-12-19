"""进度节点字段与完成态快照真源（#416 / spec #414 共享章）。

判据分两面：
1. **事件面**：``job.progress`` 保持闭合类型不变，但补上节点序号、应跑总数与
   失败／已跳过／等待检查点三个状态信号——写入侧照旧按声明校验，坏值当场拒。
2. **快照面**：完成态集合落到会话快照（``SessionDetail.progress``），刷新页面从
   快照恢复，不靠事件流补发「最近一条进度」猜。

用例只碰公开接缝：``EventLog.append`` 的写入校验、``WorkbenchSessionStore`` 的
mutate 与详情读取、以及工作台 HTTP 的最高接缝（假管线全程）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.workbench_store import (
    EVENTS_FILENAME,
    EventDraft,
    EventLog,
    InvalidEventPayload,
    WorkbenchSessionStore,
)
from workbench_client import workbench_client


def _directory(tmp_path: Path) -> Path:
    directory = tmp_path / "主题" / "GEN001"
    directory.mkdir(parents=True)
    return directory


def _progress(**overrides: object) -> dict:
    payload: dict = {"stage": "stage1", "node": "producer", "status": "started"}
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. 事件面：新字段与新状态按声明校验
# ---------------------------------------------------------------------------

def test_progress_event_carries_node_index_and_total(tmp_path):
    """节点序号与应跑总数是可写字段：写入后原样出现在事件里。"""
    directory = _directory(tmp_path)
    event = EventLog(directory, "主题/GEN001").append([
        EventDraft("job.progress",
                   _progress(node_index=3, node_total=9), job_id="j1")])[0]

    assert event.payload["node_index"] == 3
    assert event.payload["node_total"] == 9
    line = json.loads(
        (directory / EVENTS_FILENAME).read_text(encoding="utf-8").strip())
    assert line["payload"]["node_index"] == 3
    assert line["payload"]["node_total"] == 9


@pytest.mark.parametrize("status", ["failed", "skipped", "waiting_checkpoint"])
def test_progress_event_accepts_the_three_new_states(tmp_path, status):
    """失败／已跳过／等待检查点是合法状态信号（闭合事件类型不变，只扩取值）。"""
    directory = _directory(tmp_path)

    event = EventLog(directory, "主题/GEN001").append([
        EventDraft("job.progress", _progress(status=status), job_id="j1")])[0]

    assert event.payload["status"] == status


@pytest.mark.parametrize(
    "overrides",
    [
        {"node_index": 0},
        {"node_index": -1},
        {"node_total": 0},
        {"node_index": "3"},
        {"node_index": True},
        {"node_index": 4, "node_total": 3},
        {"node_index": 1, "node_total": 0},
    ],
)
def test_progress_event_rejects_bad_node_counters(tmp_path, overrides):
    """序号 1 起、总数 ≥1、序号不得大于总数；类型不对不能悄悄存进去。"""
    directory = _directory(tmp_path)
    with pytest.raises(InvalidEventPayload):
        EventLog(directory, "主题/GEN001").append([
            EventDraft("job.progress", _progress(**overrides), job_id="j1")])


def test_progress_event_still_rejects_unknown_status(tmp_path):
    """扩取值不等于开口子：表外的状态照样拒。"""
    directory = _directory(tmp_path)
    with pytest.raises(InvalidEventPayload):
        EventLog(directory, "主题/GEN001").append([
            EventDraft("job.progress", _progress(status="paused"), job_id="j1")])


# ---------------------------------------------------------------------------
# 2. 快照面：完成态集合落后端快照字段
# ---------------------------------------------------------------------------

def _store(tmp_path: Path) -> WorkbenchSessionStore:
    return WorkbenchSessionStore(tmp_path)


def _brief(plot: str = "雨夜旧信") -> Brief:
    return Brief(mode="base", variant="T2VA", duration=4.0, plot=plot)


def test_snapshot_records_node_states_from_progress_events(tmp_path):
    """mutate 里的 job.progress 事件同步进详情快照：刷新只读快照也看得到完成态。"""
    store = _store(tmp_path)
    detail, _ = store.create(_brief(), fingerprint="body-1")
    session_id = detail.session_id

    store.record_events(
        session_id,
        events=[
            EventDraft("job.started", {"kind": "advance"}, job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="producer", status="started",
                                 node_index=1, node_total=3), job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="producer", status="done",
                                 node_index=1, node_total=3), job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="director", status="skipped",
                                 node_index=2, node_total=3), job_id="j1"),
        ])

    progress = store.get_session(session_id).progress
    assert progress.total == 3
    assert [(node.code, node.state) for node in progress.nodes] == [
        ("producer", "done"),
        ("director", "skipped"),
    ]


def test_asset_loop_progress_never_enters_the_node_total_denominator(tmp_path):
    """素材循环（图外步）的进度事件不带节点序号，也不进快照分母（#423）。

    为什么钉写入侧折叠：发射点不写 ``node_index/node_total`` 并不能单独保证
    分母干净——折叠层取「最近一次的 node_total」时若把素材事件的残缺计数
    也接住，分母会被图外事件改写。素材循环逐件处理 Picture（几件随台账
    派生），把件数塞进 ``node_total`` 会让节点百分比随素材件数漂移；
    第几件／共几件只能由台账在展示层现算。
    """
    store = _store(tmp_path)
    detail, _ = store.create(_brief(), fingerprint="body-1")
    session_id = detail.session_id

    # 发射点误带键：写入校验当场拒绝（见变异
    # ``asset_payload_taints_node_total``——删掉拒绝，这条当场红）。
    with pytest.raises(InvalidEventPayload):
        store.record_events(
            session_id,
            events=[
                EventDraft("job.progress",
                           _progress(stage="asset_loop", node="asset_write",
                                     status="done",
                                     node_index=4, node_total=99), job_id="j1"),
            ])
    # 合法图外事件（只有状态）照常落快照供展示，但不进分母。
    store.record_events(
        session_id,
        events=[
            EventDraft("job.started", {"kind": "advance"}, job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="producer", status="done",
                                 node_index=1, node_total=3), job_id="j1"),
            EventDraft("job.progress",
                       _progress(stage="asset_loop", node="asset_write",
                                 status="done"), job_id="j1"),
            EventDraft("job.progress",
                       _progress(stage="asset_loop", node="asset_proofread",
                                 status="started"), job_id="j1"),
        ])

    progress = store.get_session(session_id).progress
    assert progress.total == 3, "素材循环事件改写了节点应跑总数分母"
    assert [(node.code, node.state) for node in progress.nodes] == [
        ("producer", "done"),
        ("asset_write", "done"),
        ("asset_proofread", "started"),
    ]


def test_new_job_keeps_prior_states_and_latest_state_wins(tmp_path):
    """跨 job 累计（#437 retro）：续段 job 不清零，同节点重跑时新状态覆盖旧状态。

    原先 ``job.started`` 一开就把完成态清空，用户 2026-12-19 实跑 r2v 时在终审卡
    上只剩「续段执行 已完成」、节点进度 ``1/0 · 0%``——阶段 1 明明早已跑完。
    """
    store = _store(tmp_path)
    detail, _ = store.create(_brief(), fingerprint="body-1")
    session_id = detail.session_id

    store.record_events(
        session_id,
        events=[
            EventDraft("job.started", {"kind": "advance"}, job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="producer", status="done",
                                 node_index=1, node_total=2), job_id="j1"),
            EventDraft("job.progress",
                       _progress(node="qc_pre", status="waiting_checkpoint",
                                 node_index=2, node_total=2), job_id="j1"),
        ])
    store.record_events(
        session_id,
        events=[
            EventDraft("job.started", {"kind": "mainstream_continue"}, job_id="j2"),
            EventDraft("job.progress",
                       _progress(node="mainstream_continue", status="done"), job_id="j2"),
        ])

    progress = store.get_session(session_id).progress
    assert progress.total == 2, "续段 job 没有带 node_total，分母应保留上一次的应跑总数"
    assert [(node.code, node.state) for node in progress.nodes] == [
        ("producer", "done"),
        # 新 job 开跑说明检查点卡已放行：等待检查点的格子记为 done，不永远挂着。
        ("qc_pre", "done"),
        ("mainstream_continue", "done"),
    ]

    # 同一节点重跑（例如从 producer 截断重试）：started 覆盖旧 done，状态取最新一次。
    store.record_events(
        session_id,
        events=[
            EventDraft("job.started", {"kind": "advance"}, job_id="j3"),
            EventDraft("job.progress",
                       _progress(node="producer", status="started",
                                 node_index=1, node_total=2), job_id="j3"),
        ])
    states = {node.code: node.state for node in store.get_session(session_id).progress.nodes}
    assert states["producer"] == "started"
    assert states["mainstream_continue"] == "done"


def test_refresh_restores_the_completed_set_after_a_replay(tmp_path):
    """快照落后事件流时按事件重放补齐：重放后完成态仍从快照读得到（幂等）。"""
    store = _store(tmp_path)
    detail, _ = store.create(_brief(), fingerprint="body-1")
    session_id = detail.session_id
    directory = store.session_directory(session_id)

    store.mutate(
        session_id, lambda _detail: {},
        events=[EventDraft("job.started", {"kind": "advance"}, job_id="j1")])
    EventLog(directory, session_id).append([
        EventDraft("job.progress",
                   _progress(node="producer", status="done",
                             node_index=1, node_total=2), job_id="j1"),
        EventDraft("job.progress",
                   _progress(node="director", status="waiting_checkpoint",
                             node_index=2, node_total=2), job_id="j1"),
    ])

    restored = store.get_session(session_id).progress
    assert restored.total == 2
    assert [(node.code, node.state) for node in restored.nodes] == [
        ("producer", "done"),
        ("director", "waiting_checkpoint"),
    ]


# ---------------------------------------------------------------------------
# 3. 发射点：序号/总数从本次真正会跑的节点序列现推
# ---------------------------------------------------------------------------

RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"


def _open_app(tmp_path: Path, monkeypatch, *, fake: bool):
    from minimax_h3_prompt.api.app import create_app
    from minimax_h3_prompt.graph import pipeline

    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    if fake:
        monkeypatch.setenv(ENV, "1")
    else:
        monkeypatch.delenv(ENV, raising=False)
    root = tmp_path / "sessions"
    return create_app(sessions_root=root, runtime_config=RUNTIME), root


def _create(client, *, variant: str = "T2VA", mode: str = "base",
            duration: float = 4.0) -> str:
    body = {
        "mode": mode, "variant": variant, "duration": duration,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    }
    resp = client.post("/api/v1/sessions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _progress_events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / EVENTS_FILENAME
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    return [row for row in rows if row["type"] == "job.progress"]


def test_mainstream_stage1_reports_index_and_total_from_the_selected_chain(
        tmp_path, monkeypatch):
    """新主干会话的应跑总数＝**所选链**截到检查点的长度，不是旧链常量。"""
    from minimax_h3_prompt.graph.pipeline import (
        _MAIN_STREAM_STAGE1_CHAIN,
    )

    app, root = _open_app(tmp_path, monkeypatch, fake=True)
    with workbench_client(app) as client:
        session_id = _create(client)
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])

        expected_total = _MAIN_STREAM_STAGE1_CHAIN.index("qc_pre") + 1
        assert expected_total != len(_MAIN_STREAM_STAGE1_CHAIN), (
            "判别失效：所选链恰好与旧链等长时，这条守卫分不出「钉死链常量」的写法")

        progress = _progress_events(root, session_id)
        assert progress, "假管线没有发出任何进度事件"
        assert all(row["payload"]["node_total"] == expected_total for row in progress), (
            f"应跑总数不是所选链的长度：{[(r['payload']) for r in progress]}")
        started_rows = [row for row in progress if row["payload"]["status"] == "started"]
        assert [row["payload"]["node_index"] for row in started_rows] == \
            list(range(1, expected_total + 1))

        last = progress[-1]["payload"]
        assert last == {
            "stage": "stage1",
            "node": "qc_pre", "status": "waiting_checkpoint",
            "node_index": expected_total, "node_total": expected_total,
        }

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["progress"]["total"] == expected_total
        states = {node["code"]: node["state"] for node in detail["progress"]["nodes"]}
        assert states["producer"] == "done"
        assert states["qc_pre"] == "waiting_checkpoint"


def test_base_fl2va_runs_the_same_unified_chain_to_pre_checkpoint(tmp_path, monkeypatch):
    """#435 收口：旧链删除后 FL2VA 等 base 变体也走统一链，停在 PRE 检查点。"""
    from minimax_h3_prompt.graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN

    app, root = _open_app(tmp_path, monkeypatch, fake=True)
    with workbench_client(app) as client:
        session_id = _create(client, variant="FL2VA")
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        _wait_job(client, session_id, started.json()["job_id"])
        expected_total = _MAIN_STREAM_STAGE1_CHAIN.index("qc_pre") + 1
        progress = _progress_events(root, session_id)
        assert {row["payload"]["node_total"] for row in progress} == {expected_total}
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["progress"]["total"] == expected_total
        states = {node["code"]: node["state"] for node in detail["progress"]["nodes"]}
        assert states["qc_pre"] == "waiting_checkpoint"


def test_skipped_chain_nodes_are_reported_as_skipped(tmp_path, monkeypatch):
    """本路线早退、没有回调的链上节点报「已跳过」，不消失在进度里。"""
    from workbench_deterministic import DeterministicChatModel
    from minimax_h3_prompt import model_factory

    monkeypatch.setattr(model_factory, "build_chat_model", lambda: DeterministicChatModel())
    app, root = _open_app(tmp_path, monkeypatch, fake=False)
    with workbench_client(app) as client:
        session_id = _create(client)
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        _wait_job(client, session_id, started.json()["job_id"])

        progress = _progress_events(root, session_id)
        skipped = [row["payload"] for row in progress
                   if row["payload"]["status"] == "skipped"]
        # T2VA 的 base 路线：资产图提示词与首尾帧词两格都早退、不产任何东西。
        assert {payload["node"] for payload in skipped} == {
            "parallel_image_prompts", "fl2va_frame_prompts"}, (
            "已跳过集合不对："
            + repr([(row["payload"]["node"], row["payload"]["status"]) for row in progress]))
        for payload in skipped:
            assert 1 <= payload["node_index"] <= payload["node_total"]
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        states = {node["code"]: node["state"] for node in detail["progress"]["nodes"]}
        assert states["parallel_image_prompts"] == "skipped"
        assert states["fl2va_frame_prompts"] == "skipped"


def test_a_failed_node_reports_the_failure_signal(tmp_path, monkeypatch):
    """任务在某个节点上炸掉：进度先报该节点 failed（序号/总数齐），再落 job.failed。"""
    app, root = _open_app(tmp_path, monkeypatch, fake=True)
    runner = app.state.job_runner

    def _boom(session_id: str, job_id: str, cancel_event) -> dict:
        runner._set_run_plan(job_id, ["producer", "director"])
        runner._emit_progress(session_id, job_id, "producer", "started")
        raise RuntimeError("模型输出坏了")

    monkeypatch.setattr(runner, "_execute_stage1", _boom)
    with workbench_client(app) as client:
        session_id = _create(client)
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        job = _wait_job(client, session_id, started.json()["job_id"])

        assert job["status"] == "failed"
        path = root / Path(session_id) / EVENTS_FILENAME
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        failed_progress = [
            row for row in rows
            if row["type"] == "job.progress" and row["payload"]["status"] == "failed"]
        assert failed_progress, "失败没有落成节点级进度信号"
        payload = failed_progress[-1]["payload"]
        assert payload["node"] == "producer"
        assert payload["node_index"] == 1
        assert payload["node_total"] == 2
        assert rows.index(failed_progress[-1]) < next(
            index for index, row in enumerate(rows) if row["type"] == "job.failed")

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        states = {node["code"]: node["state"] for node in detail["progress"]["nodes"]}
        assert states["producer"] == "failed"
