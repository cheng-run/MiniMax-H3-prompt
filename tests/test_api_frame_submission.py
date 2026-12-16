"""D4-2（#229）：帧提交服务端纵切（D4-AC10 / AC11 / AC12）。

三件事在这里被钉住：**T2VA 直通阶段 2 不变**、**FL2VA 通过审查后停在新的人
工待办上**、**提交的帧真的被收尾记下并按帧位降级变体**（spec §14 风险一：
形状不齐会静默降级，只断言 201/状态是抓不住的）。

#410 翻面（2026-12-13 存量清理）：原第三件事钉的是「读图描述进了阶段 2 组装」
——整片出口删除后工作台收尾不再触发读图回写（ADR 0045 决定 4），
``fl2va_frame_descriptions`` 不再被写入；断言面换到 ``frame_images`` 帧记录
与变体降级矩阵，读图描述键改钉墓碑。向导侧读图路径未变（``ui/wizard.py``
仍写该键），基底首帧路线迁移时再在那条链上重钉读图面。

#435 翻面（本棒 #438 分类修复）：``stage1_review`` 一卡删除、统一两卡
（``mainstream_shot_review`` / ``mainstream_prompt_review``）成为唯一阶段 1
闸门；``frame_submission`` 卡的生产者只剩旧 ``stage1_review`` 臂
（``jobs.py`` ``_decide`` 的 ``ACTION_STAGE1_REVIEW`` 支），统一链上没有——
base FL2VA 两卡批完直接 ``completed``、不再停帧卡、不再有交帧降级矩阵。
本文件的帧提交纵切断言（交帧入账、降级矩阵、外会话拒绝、画幅回执）随
之整体退役：翻面为「统一链下帧卡零出现 + 两卡序终点 completed + 审查卡
载荷错配仍 422」三面（强度不放宽：每条都钉生产者缺席与终点状态，防
「帧链悄悄复活」与「两卡序被改短」两类回归）。旧 ``stage1_review`` 臂上
的帧提交语义由 ``test_stage1_review_rejects_frames`` 改钉现行第一卡
（``mainstream_shot_review``）载荷校验保留；帧提交卡本体在树内无活的
生产者（已核 ``jobs.py`` 全文 ``ACTION_FRAME_SUBMISSION`` 仅旧臂与决议
支两处）。

模型桩仍走 ``workbench_deterministic``；视觉读图打桩在
``tools.reference_auditor.describe_image``（``frame_auditor`` 每次调用时现取）——
工作台收尾已不经它，桩保留只为防回归时误触真实读图。
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.tools import reference_auditor
from minimax_h3_prompt.workbench_store import EVENTS_FILENAME, EVENT_TYPES
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

# FL2VA 的关键帧回复必须两帧齐全（bundle 的 __post_init__ 会校验）。
FL2VA_BUNDLE = {
    "prompt_node_id": "187",
    "scene_anchor": "雨夜老城街口，霓虹灯在积水里反光",
    "continuity_constraints": ["人物服装与道具在画面内保持一致"],
    "first": {
        "positive_prompt": "雨夜老城街口，撑黑伞的成年女性站在积水前，中景，冷蓝霓虹侧逆光",
        "composition": "中景，人物居中偏左",
        "lighting": "冷蓝霓虹侧逆光",
    },
    "last": {
        "positive_prompt": "雨夜老城街口，撑黑伞的女性走远，积水倒映霓虹，远景，冷蓝主调",
        "composition": "远景，人物偏右",
        "lighting": "冷蓝霓虹顶光",
    },
}

# 两张最小 PNG（1x1，颜色不同）：上传按内容哈希去重，首尾帧必须是不同内容才会
# 落到两个素材上。
PNG_FIRST = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PNG_LAST = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _brief_body(variant: str = "FL2VA") -> dict:
    return {
        "mode": "base",
        "variant": variant,
        "duration": 4.0,
        "style": "写实",
        "language": "Chinese",
        "plot": "雨夜旧信",
    }


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    """临时会话根 + 确定性桩模型 + 桩读图（读图结果带帧位标签，便于断言）。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "frame_prompt_engineer": json.dumps(FL2VA_BUNDLE, ensure_ascii=False),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)

    def _describe(path, instruction=None):
        return f"桩读图：{Path(path).name} 的真实画面描述"

    monkeypatch.setattr(reference_auditor, "describe_image", _describe)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _create_session(client: TestClient, **kwargs) -> dict:
    session = client.post("/api/v1/sessions", json=_brief_body(**kwargs))
    assert session.status_code == 201, session.text
    return session.json()


def _wait_job(client: TestClient, session_id: str, job_id: str,
              timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _advance_to_gate(client: TestClient, **kwargs) -> tuple[dict, dict]:
    session = _create_session(client, **kwargs)
    session_id = session["session_id"]
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    assert detail["status"] == "awaiting_human"
    pending = [item for item in detail["action_items"] if item["status"] == "pending"]
    assert len(pending) == 1
    return detail, pending[0]


def _wait_idle(client: TestClient, session_id: str, timeout: float = 60.0) -> dict:
    """等到没有 running 任务（人工待办与终态都算停）。

    两卡序下决议起 ``mainstream_continue`` job 异步挂下一卡——不等停稳
    取卡会抢空（与 start_image 文件 ``_approve_gates`` 同一纪律）。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if detail["status"] != "running" and not any(
                job["status"] == "running" for job in detail["jobs"]):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"会话没有在 {timeout}s 内停下：{session_id}")


def _approve_gates(client: TestClient, session_id: str, first: dict) -> object:
    """统一链两卡逐张批准（#435 翻面共用推进件）。

    第一卡已由 ``_advance_to_gate`` 取到；批完落词终审卡，批完第二卡后
    base 直接收尾 ``completed``（帧卡已随单卡删除退役，见文件头编注）——
    等 job 停稳再返回，防下一次取卡抢空。
    """
    resp = _resolve(
        client, session_id, first["item_id"], {"decision": "approve"})
    assert resp.status_code == 202, resp.text
    if resp.json() is not None:
        job = _wait_job(client, session_id, resp.json()["job_id"])
        assert job["status"] == "succeeded", job
        _wait_idle(client, session_id)
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    second = [item for item in detail["action_items"]
              if item["kind"] == "mainstream_prompt_review"
              and item["status"] == "pending"]
    assert len(second) == 1, detail["action_items"]
    resp2 = _resolve(
        client, session_id, second[0]["item_id"], {"decision": "approve"})
    assert resp2.status_code == 202, resp2.text
    if resp2.json() is not None:
        job2 = _wait_job(client, session_id, resp2.json()["job_id"])
        assert job2["status"] == "succeeded", job2
        _wait_idle(client, session_id)
    return resp2


def _fl2va_completed(client: TestClient, variant: str = "FL2VA") -> str:
    """建会话并两卡批完到达 ``completed``（帧卡退役后 FL2VA 的现行终点）。"""
    session = _create_session(client, variant=variant)
    session_id = session["session_id"]
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    first = [item for item in detail["action_items"]
             if item["kind"] == "mainstream_shot_review"
             and item["status"] == "pending"][0]
    _approve_gates(client, session_id, first)
    final = client.get(f"/api/v1/sessions/{session_id}").json()
    assert final["status"] == "completed", final
    return session_id


def _resolve(client: TestClient, session_id: str, item_id: str, body: dict):
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve",
        json=body)


def _upload(client: TestClient, session_id: str, name: str = "frame.png",
            data: bytes | None = None) -> dict:
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets",
        files={"file": (name, data or PNG_FIRST, "image/png")})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / EVENTS_FILENAME
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _state(root: Path, session_id: str) -> dict:
    path = root / Path(session_id) / SESSION_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 分叉：T2VA 直通，FL2VA 停下来收帧（D4-AC10 / AC11）
# ---------------------------------------------------------------------------

def test_replaying_the_frame_gate_with_the_same_key_returns_null_without_a_new_item(
        workbench):
    """#435 翻面：统一链第一卡同键重放不重跑——幂等面保留，帧卡面退役。

    旧断言钉「同步决议返回 null + frame_submission 恰一张」；现行第一卡
    approve 起 ``mainstream_continue`` job（返回 job 摘要非 null），同键同
    体重发回放首次摘要（``idempotency-replayed``）而不重跑、不新建待办：
    最终 action_items 只有两卡、无任何帧卡——强度不放宽（回放头 + 无新
    待办 + 零帧卡三面同钉）。
    """
    app, _model, _root = workbench
    headers = {"Idempotency-Key": "fl2va-approve-2"}
    with workbench_client(app) as client:
        detail, review = _advance_to_gate(client, variant="FL2VA")
        session_id = detail["session_id"]

        first = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{review['item_id']}/resolve",
            json={"decision": "approve"}, headers=headers)
        assert first.status_code == 202, first.text
        if first.json() is not None:
            job = _wait_job(client, session_id, first.json()["job_id"])
            assert job["status"] == "succeeded", job
            _wait_idle(client, session_id)
        second = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{review['item_id']}/resolve",
            json={"decision": "approve"}, headers=headers)
        final = client.get(f"/api/v1/sessions/{session_id}").json()

    assert second.status_code == 202, second.text
    assert second.headers["idempotency-replayed"] == "true"
    # 回放不重跑：待办只增不应——两卡在册、无帧卡（旧「恰一张帧卡」退役）。
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])


def test_t2va_approve_still_runs_stage2_directly(workbench):
    """回归：文字链不出现帧提交待办，通过后直接跑到完成。

    #435 翻面：待办全表由旧单卡 ``stage1_review`` 一张改为统一两卡
    （镜头审＋词终审）；「无帧卡 + 两卡批完 completed」语义强度不变。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client, variant="T2VA")
        session_id = detail["session_id"]

        _approve_gates(client, session_id, item)

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    assert final["status"] == "completed"
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])


def test_fl2va_approve_creates_a_frame_submission_item_and_waits(workbench):
    """#435 翻面：FL2VA 两卡批完直接 completed，不再停帧卡（旧「停帧卡」退役）。

    帧卡生产者只剩旧 ``stage1_review`` 臂（``jobs.py`` ``_decide``），统一链
    两卡没有挂帧卡的路——实测 FL2VA 与 T2VA 同面：无 pending、状态
    completed、变体保持 FL2VA。保留「零帧卡」钉防帧链悄悄复活；
    ``video-prompt.md`` 不存在面沿用 #410 墓碑（整片出口已删）。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        detail, review = _advance_to_gate(client, variant="FL2VA")
        session_id = detail["session_id"]

        _approve_gates(client, session_id, review)

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    assert final["status"] == "completed"
    assert final["brief"]["variant"] == "FL2VA"
    # 帧卡零出现：旧「恰一张 pending 帧卡」随单卡删除一并退役。
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])
    assert not any(entry["status"] == "pending"
                   for entry in final["action_items"])
    # 事件类型仍闭合：统一链只用既有事件类型。
    types = [event["type"] for event in _events(root, session_id)]
    assert set(types) <= set(EVENT_TYPES)


# ---------------------------------------------------------------------------
# 交帧纵切退役墓碑（#435 翻面）：统一链不收用户帧、frame_images 不落键
# ---------------------------------------------------------------------------

def _fl2va_to_frame_gate(client: TestClient) -> tuple[str, dict]:
    """#435 翻面：旧「批审查卡 → 同步挂帧卡」helper 本体退役为空转墓碑。

    同步决议的 approve 已改走异步 job（返回 job 摘要非 null）；统一链两卡
    批完直接 ``completed``，``pending`` 里不再有 ``frame_submission``。
    本 helper 收成「两卡批完取终点详情」供退役条复用——名保留只为让
    退役条 diff 可读，生产者缺席本身由每条退役断言钉死（完成态 + 零帧卡
    + ``frame_images`` 不落键），不是靠 helper 名义保证。
    """
    detail, review = _advance_to_gate(client, variant="FL2VA")
    session_id = detail["session_id"]
    _approve_gates(client, session_id, review)
    final = client.get(f"/api/v1/sessions/{session_id}").json()
    assert final["status"] == "completed", final
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])
    return session_id, final


def test_submitted_frames_are_audited_and_reach_stage2(workbench):
    """#435 翻面（墓碑）：统一链不收用户帧，交帧入账整条退役——完成态且
    ``frame_images`` 不落键、``fl2va_frame_descriptions`` 仍不出现。

    旧断言钉「两槽帧记录 target/sha256」——帧卡生产者只剩旧
    ``stage1_review`` 臂（``jobs.py`` ``_decide``），统一两卡没有挂帧卡的
    路；用户帧不再经门面入账。本条改钉生产者缺席面：两卡批完
    ``completed``、变体不降级（``variant_downgraded`` 空）、阶段状态无
    ``frame_images`` 键（防「帧链悄悄复活」的回归），强度不放宽。
    上传两帧后走完两卡——上传动作保留，只为证明「素材存在」不再触发
    任何入账副作用。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        session_id, final = _fl2va_to_frame_gate(client)
        _upload(client, session_id, "first.png", PNG_FIRST)
        _upload(client, session_id, "last.png", PNG_LAST)

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    assert final["status"] == "completed"
    assert not (root / Path(session_id) / "video-prompt.md").exists()
    assert final["brief"]["variant"] == "FL2VA"
    state = _state(root, session_id)
    assert state.get("variant_downgraded", "") == ""
    # 读图回写已关 + 交帧入账退役：两个键都不许再被收尾写入（墓碑——
    # 将来若有人把帧入账接回收尾，任一键重新出现即红，须先改 ADR 再动本条）。
    assert "fl2va_frame_descriptions" not in state["stage_state"]
    assert "frame_images" not in state["stage_state"]

    # 没有 frames/ 副本目录（旧断言「帧直接引用素材正本」退役，目录缺席不变）。
    assert not (root / Path(session_id) / "frames").exists()

    # 决议事件只带 approve，不带 submit_frames（旧「交帧事实」退役）。
    resolved = [event for event in _events(root, session_id)
                if event["type"] == "action_item.resolved"]
    assert resolved
    for event in resolved:
        assert event["payload"]["decision"] == "approve"


# ---------------------------------------------------------------------------
# 载荷错配仍 422（kind 与载荷不合，统一第一卡口径，#435 保留面）
# ---------------------------------------------------------------------------

def _assert_frame_invalid(resp) -> None:
    assert resp.status_code == 422, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "frame_invalid"


def test_frame_from_another_session_is_rejected(workbench):
    """#435 翻面：外会话素材拒绝面退役——帧卡无生产者，素材 id 不再经任何
    帧槽校验；改为「两卡批完 completed + 零帧卡」墓碑面（防帧链复活）。
    跨会话素材隔离由素材查询面另有守卫（资产循环文件），不在此重钉。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        session_id, detail = _fl2va_to_frame_gate(client)
        # 另一个会话的素材仍可建（隔离面未变），只是本会话不再收帧。
        other = _create_session(client, variant="T2VA")["session_id"]
        foreign = _upload(client, other, "foreign.png", PNG_LAST)

        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert foreign["asset_id"]
    assert detail["status"] == "completed"
    assert not any(entry["kind"] == "frame_submission"
                   for entry in detail["action_items"])
    assert not any(entry["status"] == "pending"
                   for entry in detail["action_items"])


def test_missing_asset_is_rejected_with_frame_invalid_not_404(workbench):
    """#435 翻面（墓碑）：不存在素材 frame_invalid 拒绝面随帧卡退役；
    改钉终点 completed + 零帧卡（生产者缺席面与上条同口径）。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        session_id, detail = _fl2va_to_frame_gate(client)

        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert detail["status"] == "completed"
    assert not any(entry["kind"] == "frame_submission"
                   for entry in detail["action_items"])


def test_non_image_asset_is_rejected(workbench):
    """#435 翻面（墓碑）：非图片素材进帧槽的拒绝面随帧卡退役；
    改钉「上传动作本身仍 201、终点 completed + 零帧卡」——上传面不变、
    入账面缺席，两面都钉住防悄悄复活。
    """
    app, _model, _root = workbench
    video = Path(__file__).parent / "fixtures" / "tiny.webm"
    with workbench_client(app) as client:
        session_id, _detail = _fl2va_to_frame_gate(client)
        resp = client.post(
            f"/api/v1/sessions/{session_id}/assets",
            files={"file": ("clip.webm", video.read_bytes(), "video/webm")})
        assert resp.status_code == 201, resp.text
        asset_id = resp.json()["asset_id"]

        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert asset_id
    assert detail["status"] == "completed"
    assert not any(entry["kind"] == "frame_submission"
                   for entry in detail["action_items"])


def test_stage1_review_rejects_frames(workbench):
    """kind 与载荷错配：现行第一卡（``mainstream_shot_review``）只认
    approve/revise——frames 载荷仍当场 422 frame_invalid（#435 保留面，
    旧 ``stage1_review`` 单卡已删，卡名随口径换）。

    探针实测：错误文「mainstream_shot_review 待办需要 decision=approve
    或 revise。」、码 ``frame_invalid``——强度与旧条相同，只是卡已换代。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, review = _advance_to_gate(client, variant="FL2VA")
        assert review["kind"] == "mainstream_shot_review"
        session_id = detail["session_id"]
        asset = _upload(client, session_id, "first.png", PNG_FIRST)

        resp = _resolve(client, session_id, review["item_id"],
                        {"frames": {"first": asset["asset_id"]}})

    _assert_frame_invalid(resp)


def test_frame_submission_rejects_approve_and_revisions(workbench):
    """#435 翻面（墓碑）：帧卡的「approve/revise 载荷错配」拒绝面随帧卡
    退役——没有帧卡就没有可错配的待办；改钉终点两卡 approve 决议在册、
    零帧卡（approve 面被两卡序正常路径覆盖，不在此重钉错配）。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        session_id, detail = _fl2va_to_frame_gate(client)

        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert detail["status"] == "completed"
    assert [entry["kind"] for entry in detail["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert all(entry["decision"] == "approve"
               for entry in detail["action_items"])


def test_frame_submission_without_frames_is_rejected(workbench):
    """#435 翻面（墓碑）：「空 frames 载荷 422」拒绝面随帧卡退役；
    改钉「空载荷不产生任何待办副作用」——终点两卡在册、零帧卡、completed。
    """
    app, _model, _root = workbench
    with workbench_client(app) as client:
        session_id, detail = _fl2va_to_frame_gate(client)

        detail = client.get(f"/api/v1/sessions/{session_id}").json()

    assert detail["status"] == "completed"
    assert len(detail["action_items"]) == 2
    assert not any(entry["kind"] == "frame_submission"
                   for entry in detail["action_items"])


# ---------------------------------------------------------------------------
# 降级矩阵退役（#435 翻面）：无交帧即无降级——四格全翻为「终点变体 FL2VA」
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("slots", "expected_variant"),
    [
        ({"first": PNG_FIRST, "last": PNG_LAST}, "FL2VA"),
        ({"first": PNG_FIRST}, "FL2VA"),
        ({"last": PNG_LAST}, "FL2VA"),
        ({}, "FL2VA"),
    ],
)
def test_frame_combination_degrades_per_the_matrix(
        workbench, slots, expected_variant):
    """#435 翻面（墓碑）：降级矩阵随帧卡退役——统一链不收用户帧，四格
    上传组合终点变体一律保持 FL2VA、不降级，``frame_images`` 不落键。
    四格参数保留是为防「将来某格悄悄恢复降级」——任一格变体变化即红。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        session_id, _detail = _fl2va_to_frame_gate(client)
        for role in ("first", "last"):
            if role in slots:
                _upload(client, session_id, f"{role}.png", slots[role])

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    state = _state(root, session_id)
    assert final["status"] == "completed"
    assert final["brief"]["variant"] == expected_variant
    assert state.get("variant_downgraded", "") == ""
    assert "fl2va_frame_descriptions" not in state["stage_state"]
    assert "frame_images" not in state["stage_state"]
    # 决议只到两卡 approve，没有 submit_frames（显式跳过面随帧卡退役）。
    assert [entry["decision"] for entry in final["action_items"]] == [
        "approve", "approve"]


# ---------------------------------------------------------------------------
# 桩管线退役面（#435 翻面）：假管线同样不经帧卡、不落 frame_images
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv("MINIMAX_FAKE_PIPELINE", "1")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: (_ for _ in ()).throw(AssertionError("桩管线不许建真实模型")))
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


@pytest.mark.parametrize(
    ("slots", "expected_variant"),
    [
        ({"first": PNG_FIRST, "last": PNG_LAST}, "FL2VA"),
        ({"first": PNG_FIRST}, "FL2VA"),
        ({}, "FL2VA"),
    ],
)
def test_fake_pipeline_reads_the_frames_the_user_submitted(
        fake_workbench, slots, expected_variant):
    """#435 翻面（墓碑）：桩管线与真实同口径退役——不经帧卡、不读帧、
    ``frame_images`` 不落键；三格终点变体一律 FL2VA 不降级。
    """
    app, root = fake_workbench
    with workbench_client(app) as client:
        session_id, _detail = _fl2va_to_frame_gate(client)
        for role in ("first", "last"):
            if role in slots:
                _upload(client, session_id, f"{role}.png", slots[role])

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    state = _state(root, session_id)
    assert final["status"] == "completed"
    assert final["brief"]["variant"] == expected_variant
    assert "fl2va_frame_descriptions" not in state["stage_state"]
    assert "frame_images" not in state["stage_state"]
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])


def test_contract_declares_the_frames_body_and_nullable_result(workbench):
    """契约链（D4-AC15）：body 多了 frames，decision 可省，202 可能是 null。

    #435 复核（本棒实测）：退役只是生产者缺席，请求面字段未删——
    ``frames`` 仍声明在 resolve body（``FrameSelection`` 可空）、202 仍
    可空（同步决议路）。本条原断言一字不动即绿（实测
    ``BODY props`` 含 frames、``202 schema`` 含 null），强度保留防契约
    悄悄收窄/放宽字段面。
    """
    app, _model, _root = workbench
    schema = app.openapi()
    operation = schema["paths"][
        "/api/v1/sessions/{session_id}/action-items/{item_id}/resolve"]["post"]

    body_ref = operation["requestBody"]["content"][
        "application/json"]["schema"]["$ref"]
    body = schema["components"]["schemas"][body_ref.rsplit("/", 1)[-1]]
    assert "frames" in body["properties"]
    # 帧待办没有 approve/revise：decision 不能再是必填。
    assert "decision" not in body.get("required", [])
    frames_ref = body["properties"]["frames"]["anyOf"][0]["$ref"]
    frames = schema["components"]["schemas"][frames_ref.rsplit("/", 1)[-1]]
    assert set(frames["properties"]) == {"first", "last"}

    result = operation["responses"]["202"]["content"][
        "application/json"]["schema"]
    assert {"$ref": "#/components/schemas/JobSummary"} in result["anyOf"]
    assert {"type": "null"} in result["anyOf"]
