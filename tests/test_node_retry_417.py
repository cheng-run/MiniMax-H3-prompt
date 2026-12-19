"""失败节点「从此节点重试」接通真实截断续跑（#417 / spec #414 共享章）。

判据三面：

1. **入口面**：``POST /sessions/{id}/jobs`` 带 ``{"retry_from": "<节点名>"}`` 时，
   跑的正是「所选链自该节点截断」的续跑——已完成节点不重跑（事件为证），
   落所选链之外的节点大声拒绝（409 ``retry_node_not_in_chain``），不静默降级
   从头跑。它复用 ``_execute_stage1`` 的断点事实判定（#418），不另写一条续跑路。
2. **幂等面**：带节点的请求摘要含节点名——同键换节点重发不能重放上一份响应。
3. **兼容面**：不带 ``retry_from``（无 body 或空 body）与既有 ``advance`` 逐字同形。

用例只碰公开接缝：HTTP 端点、事件流、快照 `progress`。假管线只用来驱动状态机，
但它必须尊重截断起点——否则「从此节点重试」在��条路上跑的就是假续跑。

另有一条真实执行器用例（关 fake、桩 `run_stage1`）：假管线那条只能证明桩尊重
落点，证明不了真实执行器把点名落点传给了图——变异
``node_retry_truncation_ignored`` 打的就是真实执行器那一行覆盖，须有这条才杀得死。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from minimax_h3_prompt.graph.pipeline import _MAIN_STREAM_STAGE1_CHAIN
from minimax_h3_prompt.workbench_store import EVENTS_FILENAME
from workbench_client import workbench_client

RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"


def _open_app(tmp_path: Path, monkeypatch):
    from minimax_h3_prompt.api.app import create_app
    from minimax_h3_prompt.graph import pipeline

    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    root = tmp_path / "sessions"
    return create_app(sessions_root=root, runtime_config=RUNTIME), root


def _create(client) -> str:
    body = {
        "mode": "base", "variant": "T2VA", "duration": 4.0,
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


def _run_fail_at_storyboard(tmp_path, monkeypatch) -> tuple[object, Path, str]:
    """驱动一次假管线，让它在「分镜」炸掉：返回 (app, root, session_id)。"""
    app, root = _open_app(tmp_path, monkeypatch)
    runner = app.state.job_runner

    def _boom(session_id: str, job_id: str, cancel_event):
        plan = list(_MAIN_STREAM_STAGE1_CHAIN[: _MAIN_STREAM_STAGE1_CHAIN.index("mainstream_shots") + 1])
        runner._set_run_plan(job_id, plan)
        for name in plan[:-1]:
            runner._emit_progress(session_id, job_id, name, "started")
            runner._emit_progress(session_id, job_id, name, "done")
        runner._emit_progress(session_id, job_id, "mainstream_shots", "started")
        raise RuntimeError("分镜这一步炸了")

    monkeypatch.setattr(runner, "_execute_stage1", _boom)
    with workbench_client(app) as client:
        session_id = _create(client)
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        job = _wait_job(client, session_id, started.json()["job_id"])
        assert job["status"] == "failed", job
    return app, root, session_id


def test_retry_from_failed_node_reruns_only_from_that_node(tmp_path, monkeypatch):
    """从失败节点重试：只跑失败点及其下游，已完成节点不重跑（事件为证）。"""
    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    # 换回假管线的默认实现：重试这一程要真跑完（桩按截断起点只发下游节点）。
    monkeypatch.undo()
    app2, root2 = _open_app(tmp_path, monkeypatch)
    # 同一个 sessions_root 上的第二个 app 读同一份盘面事实（断点在 _progress 里）。
    assert root2 == root
    with workbench_client(app2) as client:
        restarted = client.post(
            f"/api/v1/sessions/{session_id}/jobs", json={"retry_from": "mainstream_shots"})
        assert restarted.status_code == 202, restarted.text
        job = _wait_job(client, session_id, restarted.json()["job_id"])
        assert job["status"] == "succeeded", job

        events = _progress_events(root, session_id)
        # 只看「重试这一程」的事件（按 job_id 切分）：全程事件里第一程跑过的
        # producer 等本来就在，拿全程断言会把「没重跑」误判成「重跑了」。
        this_run = [row for row in events if row.get("job_id") == restarted.json()["job_id"]]
        rerun_started = [
            row["payload"]["node"] for row in this_run
            if row["payload"]["status"] == "started"
        ]
        # 截断点之前已完成的节点（producer 起）不许在这次重跑里再出现 started。
        cut = _MAIN_STREAM_STAGE1_CHAIN.index("mainstream_shots")
        # 统一链（#435）：重试从镜头表跑到 PRE 检查点为止（#407 停点），
        # 逐镜词/QC 后续节点要等镜头审通过才继续，所以本程只到 qc_pre。
        end = _MAIN_STREAM_STAGE1_CHAIN.index("qc_pre") + 1
        expected = _MAIN_STREAM_STAGE1_CHAIN[cut:end]
        assert set(rerun_started) == set(expected), rerun_started
        assert "producer" not in rerun_started

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["progress"]["total"] == len(expected)
        states = {node["code"]: node["state"] for node in detail["progress"]["nodes"]}
        assert states["mainstream_shots"] == "done"
        # 快照跨 job 累计（#437 retro 改口径，原 #416 按本次跑清零）：
        # 截断点之前第一程跑过的节点仍留在表里（它们的状态是上一程的事实，
        # 「没重跑」由上面 this_run 的 started 集合证明）；本程只追加下游节点。
        assert set(states) == set(_MAIN_STREAM_STAGE1_CHAIN[:cut]) | set(expected)


def test_retry_from_unknown_node_is_refused_loudly(tmp_path, monkeypatch):
    """落所选链之外的节点：409 点名拒绝，常量级误传不静默从头跑。"""
    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    with workbench_client(app) as client:
        refused = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "storyboard"})  # 旧链节点已删，不在统一链上
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "retry_node_not_in_chain"
        # 拒绝之后不许留下任何新任务：会话状态与事件流都不动。
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["status"] == "failed"
        assert detail["current_job"] is None


def _approve_stage1_review(app, session_id: str) -> None:
    """把会话拨到「阶段 1 已过闸门、待跑阶段 2」的盘面（_resume_step 非阶段 1）。

    直接写待办事实而不是走 resolve 真链：这里钉的是「落点适用面」入口判据，
    不是决议端点本身。待办形态与 ``_resume_step`` 读的键同形（kind/status/decision）。
    """
    store = app.state.session_store
    store.mutate(session_id, lambda _detail: {
        "status": "failed",
        "action_items": [{
            "item_id": "review-1", "kind": "stage1_review", "status": "resolved",
            "decision": "approve", "created_at": "2026-01-01T00:00:00Z",
            "resolved_at": "2026-01-01T00:00:00Z", "reason": "",
        }],
    })


def test_chain_node_retry_is_refused_when_step_is_not_stage1(tmp_path, monkeypatch):
    """落点在阶段 1 链上、但当前步进已过阶段 1：入口 409，不产生任务（#417 补洞）。

    此前这条路会起任务、执行器走阶段 2，``_retry_from`` 被静默忽略——用户点名
    从 storyboard 重试，实际跑的却是默认步进。入口必须在起任务前点名拒绝。
    """
    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    _approve_stage1_review(app, session_id)
    with workbench_client(app) as client:
        refused = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "mainstream_shots"})
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "retry_node_not_in_chain"
        detail = refused.json()
        assert "阶段 1" in detail["detail"], detail
        session = client.get(f"/api/v1/sessions/{session_id}").json()
        assert session["status"] == "failed"
        assert session["current_job"] is None


def test_non_stage1_node_retry_is_refused_without_a_job(tmp_path, monkeypatch):
    """非阶段 1 节点（如分段规划）点名重试：入口 409 点名拒绝，不产生任务（#417）。"""
    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    with workbench_client(app) as client:
        refused = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "segment_plan"})
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "retry_node_not_in_chain"
        session = client.get(f"/api/v1/sessions/{session_id}").json()
        assert session["status"] == "failed"
        assert session["current_job"] is None


def test_retry_request_idempotency_binds_the_node(tmp_path, monkeypatch):
    """同 Idempotency-Key 换节点重发不能重放：节点进请求摘要。"""
    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    with workbench_client(app) as client:
        first = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "producer"},
            headers={"Idempotency-Key": "retry-key-417"})
        assert first.status_code == 202, first.text
        _wait_job(client, session_id, first.json()["job_id"])
        replayed = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "producer"},
            headers={"Idempotency-Key": "retry-key-417"})
        assert replayed.status_code == 202, replayed.text
        assert replayed.headers.get("Idempotency-Replayed") == "true"
        assert replayed.json()["job_id"] == first.json()["job_id"]
        # 换个节点同键再发：摘要不同，不能拿到上一份响应（会再起一次新任务）。
        changed = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "director"},
            headers={"Idempotency-Key": "retry-key-417"})
        assert changed.status_code == 409, changed.text
        assert changed.json()["code"] == "idempotency_conflict"


def test_plain_advance_without_retry_from_is_unchanged(tmp_path, monkeypatch):
    """不带 retry_from 的空 body 与无 body 都还是既有 advance（兼容面）。"""
    app, root = _open_app(tmp_path, monkeypatch)
    with workbench_client(app) as client:
        session_id = _create(client)
        for body in (None, {}):
            started = client.post(f"/api/v1/sessions/{session_id}/jobs", json=body) \
                if body is not None else client.post(
                    f"/api/v1/sessions/{session_id}/jobs")
            assert started.status_code == 202, started.text
            job = _wait_job(client, session_id, started.json()["job_id"])
            # 第一程跑到审查闸门停在 awaiting_human，第二程无事可做也会收尾；
            # 这里只钉「空 body 不被当成非法请求拒掉」这一面。
            assert job["status"] in ("succeeded", "failed"), job
            if job["status"] == "succeeded":
                break


def test_real_executor_honours_the_named_retry_node(tmp_path, monkeypatch):
    """真实执行器（关假管线）：点名落点必须传给图，覆盖盘上断点续跑起点。

    盘上断点停在 storyboard 之后（普通续跑的起点是其下一格）；用户点名从
    storyboard 重试时，执行器必须把 ``resume_from_node="storyboard"`` 传给
    ``run_stage1``。变异 ``node_retry_truncation_ignored`` 把这行覆盖抹掉后，
    图收到的是断点下一格——这条正好咬住它。
    """
    from minimax_h3_prompt.api.app import create_app
    from minimax_h3_prompt.graph import pipeline

    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.delenv(ENV, raising=False)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    seen: list[object] = []

    def record_run_stage1(brief, config, **kwargs):
        seen.append(kwargs.get("resume_from_node"))
        state = dict(kwargs.get("initial_state") or {})
        # 与真实管线同形地逐节点回调（覆盖 _execute_stage1 的进度节拍取数）。
        on_step_done = kwargs.get("on_step_done")
        for name in _MAIN_STREAM_STAGE1_CHAIN[_MAIN_STREAM_STAGE1_CHAIN.index("mainstream_shots"):]:
            if on_step_done is not None:
                on_step_done(name, dict(state))
        return (state, None, None)

    monkeypatch.setattr(pipeline, "run_stage1", record_run_stage1)
    with workbench_client(app) as client:
        session_id = _create(client)
        # 第一程：普通推进，断点落到 storyboard。
        first = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert first.status_code == 202, first.text
        first_job = _wait_job(client, session_id, first.json()["job_id"])
        assert first_job["status"] == "succeeded", first_job
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["status"] == "awaiting_human", detail["status"]
        # 把会话状态拨回可推进（模拟「上次在 storyboard 炸了」的人工现场）：
        # 直接改快照状态为 failed，并把断点写进 stage_state。
        store = app.state.session_store
        store.mutate(session_id, lambda _detail: {
            "status": "failed",
            "stage_state": {
                "_progress": {"last_completed_node": "mainstream_shots"},
                "script": "旧剧本",
            },
        })
        seen.clear()
        restarted = client.post(
            f"/api/v1/sessions/{session_id}/jobs",
            json={"retry_from": "mainstream_shots"})
        assert restarted.status_code == 202, restarted.text
        job = _wait_job(client, session_id, restarted.json()["job_id"])
        assert job["status"] == "succeeded", job
        # 点名落点覆盖断点：图从 storyboard 起，而不是 storyboard 的下一格。
        assert seen == ["mainstream_shots"], seen


def test_run_gate_refuses_cross_step_retry_without_executing(tmp_path, monkeypatch):
    """``_run`` 总闸（第二道拒绝）：绕过入口直起的跨步进点名任务必须落失败。

    入口判据与执行之间的窗口里步进可能被改写——这里直接给 runner 登记落点
    并起任务（模拟窗口期步进已变），断言任务以 ``retry_node_not_in_chain``
    失败收尾、且默认步进（阶段 2）一个字都没跑。变异
    ``node_retry_cross_step_silently_ignored`` 把总闸条件反转后，阶段 2 会被
    真正执行，这条正好咬住它（入口用例够不着这一层）。
    """
    import asyncio as _asyncio

    from minimax_h3_prompt.workbench_store import JobSummary

    app, root, session_id = _run_fail_at_storyboard(tmp_path, monkeypatch)
    runner = app.state.job_runner
    _approve_stage1_review(app, session_id)
    ran_stage2: list[str] = []

    def _record_stage2(sid: str, job_id: str, cancel_event):
        ran_stage2.append(sid)
        return {}

    monkeypatch.setattr(runner, "_execute_stage2", _record_stage2)
    job = JobSummary(job_id="gate-probe-1", kind="advance", status="running",
                     started_at="2026-01-01T00:00:00Z")
    runner._retry_from[job.job_id] = "mainstream_shots"

    async def _drive() -> None:
        await runner._launch(session_id, job)
        # 在同一事件循环里等任务收尾：跨循环看任务表等不到（任务归 _launch 的循环）。
        task = runner._tasks.get(job.job_id)
        if task is not None:
            await task

    _asyncio.run(_drive())
    with workbench_client(app) as client:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        jobs = {entry["job_id"]: entry for entry in detail["jobs"]}
        finished = jobs.get(job.job_id)
        assert finished is not None, detail["jobs"]
        assert finished["status"] == "failed", finished
        assert finished["error_code"] == "retry_node_not_in_chain", finished
    assert ran_stage2 == [], "总闸失效：默认步进被真正执行了"
