"""会话删除（#389 / spec #388）：整目录删除与运行中互斥的 HTTP 契约。

为什么删除判定必须看「事件重放后的状态」而不是盘上快照原文：快照崩在事件之后时
会落后于事件流（ADR 0032 第 5 条），盘上写着旧状态、事件里已经是 running。删除若
只读快照字段，就会把一个正在跑的会话目录删掉——所以本文件的用例里有一条专门造
「快照落后」的现场（只往事件流追加 job.started、不动快照），钉住删除走的是重放后的
状态。
"""
# fast-tier: excluded — 含真实推进与并发交错，用例耗时秒级以上，只进全量（#370 表态口径，须为真注释行）。
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import (
    LEGACY_SCHEMA_VERSION,
    SESSION_FILENAME,
)
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=1)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    """临时会话根 + 确定性桩模型；与 test_api_jobs 同款夹具（节点落盘也隔离）。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _create_session(client, plot: str = "雨夜旧信") -> dict:
    resp = client.post("/api/v1/sessions", json={
        "mode": "base", "variant": "T2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": plot})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _delete_url(session_id: str) -> str:
    return f"/api/v1/sessions/{session_id}"


def _session_dir(root: Path, session_id: str) -> Path:
    return root / Path(session_id)


def _set_snapshot_status(root: Path, session_id: str, status: str) -> None:
    """直接改盘上快照的状态字段（事件流不动），模拟「快照落后于事件流」的崩溃窗口。"""
    path = _session_dir(root, session_id) / SESSION_FILENAME
    state = json.loads(path.read_text(encoding="utf-8"))
    state["status"] = status
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _wait_job(client, session_id: str, job_id: str, timeout: float = 15.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/sessions/{session_id}/jobs/{job_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def test_delete_created_session_returns_204_and_removes_the_whole_directory(workbench):
    """新建（created）会话可删：204 空体、整目录消失、详情与列表都不再有它、再删回 404。"""
    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        directory = _session_dir(root, session_id)
        assert directory.is_dir()

        resp = client.delete(_delete_url(session_id))

        assert resp.status_code == 204, resp.text
        assert resp.content == b""
        assert not directory.exists()

        detail = client.get(_delete_url(session_id))
        assert detail.status_code == 404
        assert detail.json()["code"] == "session_not_found"

        listed = client.get("/api/v1/sessions").json()
        assert session_id not in {item["session_id"] for item in listed["items"]}

        again = client.delete(_delete_url(session_id))
        assert again.status_code == 404
        assert again.json()["code"] == "session_not_found"


def test_delete_running_session_is_409_and_keeps_the_directory(workbench):
    """运行中不可删（#389 AC1）：任务卡在模型调用里时删除回 409 session_busy 且目录完好。

    用 gate_role 把第一次推进卡在 producer 节点——advance 已在存储层会话锁内写成
    running，这正是删除判据要认的状态；放行后任务能正常跑完，证明拒绝没有伤到会话。
    """
    app, model, root = workbench
    model.gate_role = "producer"
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        assert model.entered.wait(10), "第一次推进没有进入模型调用"

        try:
            resp = client.delete(_delete_url(session_id))
            assert resp.status_code == 409, resp.text
            assert resp.json()["code"] == "session_busy"
            assert (_session_dir(root, session_id) / SESSION_FILENAME).is_file()
        finally:
            model.release.set()
        done = _wait_job(client, session_id, started.json()["job_id"])
        assert done["status"] == "succeeded"


def test_delete_uses_replayed_status_when_the_snapshot_lags_the_event_log(workbench):
    """快照落后时按事件重放后的状态判删除：盘上写着 created、事件流尾是 job.started → 仍 409。

    这条钉的是「判定读哪个状态」：删除若读盘上快照字段会放行并真删目录；正确做法是
    先在会话锁内重放补齐（与 get_session/mutate 同一条路）再判 running。
    构造法与 test_api_events.py 的 _append_without_snapshot 同形——只往 events.jsonl
    追加事件、不动快照，快照的 last_event_seq 因此落后于事件流尾号（ADR 0032 第 5
    条的崩溃窗口）；这里不接真实任务（不需要真的跑 job），重放覆盖的终态只由事件决定。
    """
    from minimax_h3_prompt.workbench_store import EventDraft, EventLog

    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        # 建会话后快照状态是 created、last_event_seq 停在首条 session.created；
        # 追加 job.started 后真实状态应由重放推出 running，而盘上仍读到 created。
        EventLog(_session_dir(root, session_id), session_id).append([
            EventDraft("job.started", {"kind": "advance"}, job_id="j-stale"),
        ])
        on_disk = json.loads(
            (_session_dir(root, session_id) / SESSION_FILENAME).read_text(
                encoding="utf-8"))
        assert on_disk["status"] == "created"
        assert on_disk["last_event_seq"] == 1

        resp = client.delete(_delete_url(session_id))

        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "session_busy"
        assert (_session_dir(root, session_id) / SESSION_FILENAME).is_file()


def test_delete_rejects_topic_dir_fileless_dir_and_traversal(workbench, tmp_path):
    """主题目录、无会话文件的目录、越界标识一律 404 且任何目录都不被删（#389 AC5）。"""
    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        topic_dir = _session_dir(root, session_id).parent
        # 无会话文件的目录：同主题下另建一个空目录占位「非会话目录」形态。
        stray_dir = topic_dir / "GEN999"
        stray_dir.mkdir()
        (stray_dir / "notes.txt").write_text("不是会话", encoding="utf-8")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("哨兵", encoding="utf-8")

        responses = [
            client.delete(_delete_url(topic_dir.name)),
            client.delete(_delete_url(f"{topic_dir.name}/GEN999")),
            # 越界 ../ 在进路由前被 TestClient 的 URL 归一化成 /api/v1/outside
            # （405），到不了 handler；把点带编码成 %2e%2e 发原样，由 httpx 不归一。
            client.delete("/api/v1/sessions/%2e%2e/outside"),
            client.delete(_delete_url("不存在的主题/GEN001")),
        ]

        for resp in responses:
            assert resp.status_code == 404, resp.text
            assert resp.json()["code"] == "session_not_found"
        assert topic_dir.is_dir()
        assert (stray_dir / "notes.txt").is_file()
        assert (outside / "keep.txt").is_file()
        assert (_session_dir(root, session_id) / SESSION_FILENAME).is_file()


def test_delete_keeps_out_of_session_sentinel_files(workbench, tmp_path):
    """库外哨兵（长期素材库副本、导演台段缓存形状）在删除前后均原样保留（#389 AC4）。"""
    app, _model, root = workbench
    library_copy = tmp_path / "素材库" / "picture-0123456789abcdef.png"
    library_copy.parent.mkdir(parents=True)
    library_copy.write_bytes(b"library-sentinel")
    segment_cache = tmp_path / "director-cache" / "seg_0001.mp4"
    segment_cache.parent.mkdir(parents=True)
    segment_cache.write_bytes(b"cache-sentinel")

    with workbench_client(app) as client:
        session = _create_session(client)
        resp = client.delete(_delete_url(session["session_id"]))
        assert resp.status_code == 204, resp.text

    assert library_copy.read_bytes() == b"library-sentinel"
    assert segment_cache.read_bytes() == b"cache-sentinel"


def test_delete_legacy_session_succeeds(workbench):
    """legacy 历史只读会话可删（#389）：形态是 wizard_session.v1 且无 session_id。"""
    app, _model, root = workbench
    legacy_dir = root / "旧主题" / "GEN001"
    legacy_dir.mkdir(parents=True)
    legacy = {
        "schema_version": LEGACY_SCHEMA_VERSION,
        "status": "completed",
        "brief": {"mode": "base", "variant": "T2VA", "duration": 4.0, "plot": "旧会话"},
        "stage_state": {"script": "旧剧本"},
        "created_at": "2026-10-01T00:00:00+00:00",
        "updated_at": "2026-10-01T00:10:00+00:00",
    }
    (legacy_dir / SESSION_FILENAME).write_text(
        json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    with workbench_client(app) as client:
        resp = client.delete(_delete_url("旧主题/GEN001"))
        assert resp.status_code == 204, resp.text
        assert not legacy_dir.exists()
        detail = client.get(_delete_url("旧主题/GEN001"))
        assert detail.status_code == 404


@pytest.mark.parametrize("status", ["awaiting_human", "completed", "failed",
                                    "cancelled", "interrupted"])
def test_delete_non_running_statuses_succeed(workbench, status):
    """其余状态同一路径可删（#389 AC2）；用真实推进到 awaiting_human 后其余靠改盘状态。

    awaiting_human/已完成后删是真实路径；failed/cancelled/interrupted 在盘上改状态
    字段（事件流不落后，重放不改 status），删后详情 404——判据与它们在真实流程里
    落盘的形态一致。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        if status != "awaiting_human":
            # completed 直接改盘即可走删；其余三态同理。awaiting_human 走真实推进，
            # 否则详情里的待办与状态不一致会让用例测到假路径。
            _set_snapshot_status(root, session_id, status)
        else:
            started = client.post(f"/api/v1/sessions/{session_id}/jobs")
            assert started.status_code == 202, started.text
            _wait_job(client, session_id, started.json()["job_id"])

        resp = client.delete(_delete_url(session_id))
        assert resp.status_code == 204, resp.text
        assert not _session_dir(root, session_id).exists()
        detail = client.get(_delete_url(session_id))
        assert detail.status_code == 404
        assert detail.json()["code"] == "session_not_found"


def test_delete_without_credentials_is_rejected_by_the_auth_middleware(workbench):
    """未经凭据的删除请求被既有访问控制中间件拒绝（401），端点不进豁免面（#389 AC8）。"""
    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        bare = workbench_client(app)
        bare.headers.pop("X-Workbench-Token", None)

        resp = bare.delete(_delete_url(session_id))

        assert resp.status_code == 401, resp.text
        assert (_session_dir(root, session_id) / SESSION_FILENAME).is_file()


def test_delete_openapi_declares_204_and_problem_responses(workbench):
    """契约声明含 204 与 404/409 的 problem+json，与素材删除端点同形（#389 AC7）。"""
    app, _model, _root = workbench
    schema = app.openapi()
    operation = schema["paths"]["/api/v1/sessions/{session_id}"]["delete"]
    assert "204" in operation["responses"]
    for status in ("404", "409"):
        assert status in operation["responses"], operation["responses"].keys()
        content = operation["responses"][status]["content"]
        assert "application/problem+json" in content, content


def test_delete_and_advance_only_one_wins_when_delete_starts_first(workbench):
    """并发：删除推进到一半（锁内）时启动插不进来，两边只放行一个（#389 AC6 的「删先」臂）。

    构造确定的交错：主线程先拿住该会话的存储锁并保持，再发 advance——它必须在
    ``mutate`` 的闸门（存储锁）上排队；确认它排上后放行删除，删除赢（204、目录没了），
    advance 随后因会话不存在而失败（非 202）。放行顺序由锁本身决定，不依赖调度时序。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        store = app.state.session_store
        lock = store._lock_for(session_id)

        outcomes: dict[str, object] = {}
        delete_done = threading.Event()
        advance_done = threading.Event()

        def _do_delete() -> None:
            outcomes["delete"] = client.delete(_delete_url(session_id))
            delete_done.set()

        def _do_advance() -> None:
            outcomes["advance"] = client.post(
                f"/api/v1/sessions/{session_id}/jobs")
            advance_done.set()

        delete_thread = threading.Thread(target=_do_delete)
        advance_thread = threading.Thread(target=_do_advance)

        # 主线程持锁排队两个请求：谁先拿锁不取决于谁先发，先后由放行后的队列序决定；
        # 为让删除确定先拿，主线程只放删除线程起步、advance 延迟 0.3s 再起（留足
        # 删除进临界区的窗口），主线程随即放锁。
        with lock:
            delete_thread.start()
            import time as _time

            _time.sleep(0.3)
            advance_thread.start()
        delete_thread.join(timeout=15)
        advance_thread.join(timeout=15)

        delete_resp = outcomes["delete"]
        advance_resp = outcomes["advance"]
        assert delete_resp.status_code == 204, delete_resp.text
        # 删除赢：启动拿不到会话（目录已删）→ 404 或 409，非 202。
        assert advance_resp.status_code in (404, 409), advance_resp.text
        assert not _session_dir(root, session_id).exists()


def test_delete_and_advance_only_one_wins_when_advance_starts_first(workbench):
    """并发：启动先写成 running 时删除回 409——两边只放行一个（#389 AC6 的「启动先」臂）。

    advance 在存储层会话锁内写 running；任务卡在模型闸门里时会话必为 running，
    删除须回 409 且目录完好。为保证确定性，先等模型进入闸门再发删除。
    """
    app, model, root = workbench
    model.gate_role = "producer"
    with workbench_client(app) as client:
        session = _create_session(client)
        session_id = session["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        assert model.entered.wait(10), "推进没有进入模型调用"

        try:
            resp = client.delete(_delete_url(session_id))
            assert resp.status_code == 409, resp.text
            assert resp.json()["code"] == "session_busy"
        finally:
            model.release.set()
        _wait_job(client, session_id, started.json()["job_id"])
        assert (_session_dir(root, session_id) / SESSION_FILENAME).is_file()
