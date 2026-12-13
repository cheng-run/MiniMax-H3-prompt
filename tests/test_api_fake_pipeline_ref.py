"""D7-6（#259）：桩管线扩到 ref —— 素材循环 + 两段闭环 + 拼接。

判据面取 HTTP（与 Playwright 走同一套服务）与盘上产物，两层：

1. **闭环**：桩模式下 ref 会话从阶段 1 一路跑到 ``completed``，两件素材（第 1 件
   不通过重开、第 2 件一次通过）、两段、拼出 ``final.mp4``；全程不建模型
   （``build_chat_model`` 一调就炸）、不读图（桩不调 ``describe_image``）。
2. **互斥**：开关关掉时没有任何一条路径会伪造结论——出词走真实取数口，取不到就
   硬失败，而不是拿桩词顶替。

桩与真实的分界仍是 ``fake_pipeline_enabled()``（环境变量，默认关、无 HTTP 入口）。
CI 里跑通的是**桩**，不能写成真实模型可用。
"""
from __future__ import annotations

import json
import threading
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
    check_segment_video,
)
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.workbench_store import EVENT_TYPES
from workbench_client import workbench_client

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)
ENV = "MINIMAX_FAKE_PIPELINE"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# 20 秒（>15 才拆段），桩造件按 24fps 折算（帧数表只校准到 6 秒，见 fake_pipeline）。
# 拆段边界随桩分镜表时间戳变（见下方边界断言处注释），不预设等分。
REF_SECONDS = 20.0
CAT = "橘猫"


def _png(seed: int = 0) -> bytes:
    return PNG_MAGIC + bytes([seed % 256]) * 4096


class _NoModel:
    """``build_chat_model`` 的替身：桩模式下一调就炸。"""

    def __call__(self):  # pragma: no cover - 被调到就是失败
        raise AssertionError("桩管线不许建真实模型")


def _wait_until(client, session_id: str, predicate, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        if predicate(detail):
            return detail
        time.sleep(0.02)
    raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{session_id}")


def _wait_job(client, session_id: str, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _pending(detail: dict, kind: str) -> list[dict]:
    return [item for item in detail["action_items"]
            if item["kind"] == kind and item["status"] == "pending"]


def _upload(client, session_id: str, payload: bytes, filename: str,
            content_type: str, name: str | None = None) -> dict:
    files = {"file": (filename, payload, content_type)}
    data = {} if name is None else {"name": name}
    resp = client.post(
        f"/api/v1/sessions/{session_id}/assets", files=files, data=data)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / "events.jsonl"
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def fake_app(tmp_path, monkeypatch):
    """开桩的真实 FastAPI + 临时会话根；``build_chat_model`` 一调就炸。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setenv(ENV, "1")
    monkeypatch.setattr(model_factory, "build_chat_model", _NoModel())
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, root


# ---------------------------------------------------------------------------
# 造件：4–15 秒整数档的桩段视频要过真实闸门
# ---------------------------------------------------------------------------

def test_stub_ref_segment_video_passes_the_real_gate(tmp_path):
    """10 秒桩段：帧数按 24fps 折算，真实闸门判它只有「无法确证档位」warning。"""
    video = fake_pipeline.write_ref_segment_video(tmp_path / "seg-10.mp4", 10)

    meta = video_meta(video)
    assert meta["frames"] == 10 * fake_pipeline.H3_VIDEO_FPS
    assert (meta["width"], meta["height"]) == EXPECTED_VIDEO_SIZE
    issues = check_segment_video(video, expected_seconds=10)
    assert [issue for issue in issues if issue.severity == "error"] == []
    codes = {issue.code for issue in issues}
    # 7–15 秒没有实测帧数样本：只给 warning，桩不冒充「档位已核对」。
    assert "segment_video_duration_unknown_tier" in codes


def test_stub_ref_segment_video_refuses_out_of_range(tmp_path):
    """3 秒 / 16 秒都不在 H3 单段 4–15 秒档内：桩不造，也不静默截断。"""
    for seconds in (3, 16):
        with pytest.raises(ValueError, match="多参执行段"):
            fake_pipeline.write_ref_segment_video(tmp_path / f"seg-{seconds}.mp4", seconds)
        assert not (tmp_path / f"seg-{seconds}.mp4").exists()


# ---------------------------------------------------------------------------
# 素材循环：出词 → 交图 → 不通过重开 → 再交 → 通过 → 下一件
# ---------------------------------------------------------------------------

def test_fake_ref_closed_loop_rejects_then_settles(fake_app, tmp_path):
    """20 秒 / 2 件素材 / 2 段：桩模式跑完素材循环、段循环与拼接。

    这一条同时钉三件事：不通过时**同一件号**重开且差异清单有内容；通过后自动进下
    一件；拼接走多参的 stream-copy 而非首尾帧链的报首帧（成片帧数 = 两段帧数之和）。
    """
    app, root = fake_app
    assert app.state.job_runner.fake_pipeline is True

    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "ref", "variant": "T2VA", "duration": REF_SECONDS,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信的多参闭环"})
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]

        # 零素材起跑（#279）：件数与语义名由阶段 1 派生，不再先传两张图。
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "stage1_review"))
        # 派生落行：桩默认造两件，来源 derived、状态 pending（一件都还没交）。
        refs = detail["brief"]["refs"]
        assert [(ref["kind"], ref["number"], ref["status"], ref["source"])
                for ref in refs] == [
            ("picture", 1, "pending", "derived"), ("picture", 2, "pending", "derived")]
        first_name, second_name = (ref["name"] for ref in refs)
        review = _pending(detail, "stage1_review")[0]
        client.post(
            f"/api/v1/sessions/{session_id}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})

        # 第 1 件：出词 job 落 assets/picture-01.md，挂 asset_image 待办。
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "asset_image")
            and any(item["asset_index"] == 1 for item in _pending(body, "asset_image")))
        artifacts = {item["name"]: item for item in detail["artifacts"]}
        assert artifacts["assets/picture-01.md"]["kind"] == "asset_prompt"
        word = (root / Path(session_id) / "assets" / "picture-01.md").read_text(
            encoding="utf-8")
        assert first_name in word and "桩管线固定词" in word, "桩词仍走真实落盘路径"

        # 第 1 次交图 → 校对不通过 → 同一件号重开，差异清单提到词与图的差别。
        first_image = _upload(client, session_id, _png(11), "cat-1.png", "image/png")
        todo = _pending(detail, "asset_image")[0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{todo['item_id']}/resolve",
            json={"asset_id": first_image["asset_id"]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = _wait_until(
            client, session_id,
            lambda body: [item for item in _pending(body, "asset_image")
                          if item["asset_index"] == 1 and item["reason"]])
        reopened = [item for item in _pending(detail, "asset_image")
                    if item["asset_index"] == 1][0]
        assert "差异" in reopened["reason"] and "伞" in reopened["reason"]
        # 不通过只给裁决，不改词（#287）：桩与真实路径同形，盘上那一份逐字未动。
        assert (root / Path(session_id) / "assets" / "picture-01.md").read_text(
            encoding="utf-8") == word, "桩校对改写了生图词"
        assert not (root / Path(session_id) / "asset-rounds.jsonl").exists()
        # 不通过不是「落定」：台账轮次 +1、状态仍未通过。
        ledger = (root / Path(session_id) / "session-state.json").read_text(
            encoding="utf-8")
        assert '"round": 1' in ledger

        # 第 2 次交图 → 通过 → 自动出第 2 件的词。
        second_image = _upload(client, session_id, _png(12), "cat-2.png", "image/png")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{reopened['item_id']}/resolve",
            json={"asset_id": second_image["asset_id"]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = _wait_until(
            client, session_id,
            lambda body: any(item["asset_index"] == 2 for item in _pending(body, "asset_image")))
        artifacts = {item["name"]: item for item in detail["artifacts"]}
        assert "assets/picture-02.md" in artifacts

        # 第 2 件一次通过 → 素材循环收尾 → **补交口**（#284）→ 阶段 2 → 2 段
        # （12+8：桩分镜表每 2 秒一镜，机械打包贪心吞窗到 ≤15 秒上限后收口）。
        # 边界不是 10+10：#410 后取材从 state 现拼，切点取自桩分镜表时间戳
        # （fake_pipeline 每 2 秒切一镜：窗 [(0,2),(2,4),(4,20)]，贪心合并越过
        # 切点在 12 秒处先收口——期望值以 pack_shots_into_segments 的机械口径为准，
        # 不是整片词时期的 10 秒等分（那时切点是 duration*index/len(refs)）。
        third_image = _upload(client, session_id, _png(13), "lamp-1.png", "image/png")
        todo2 = [item for item in _pending(detail, "asset_image")
                 if item["asset_index"] == 2][0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{todo2['item_id']}/resolve",
            json={"asset_id": third_image["asset_id"]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "asset_extra"))
        extra = _pending(detail, "asset_extra")[0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{extra['item_id']}/resolve",
            json={"decision": "no_extras"})
        assert resp.status_code == 202, resp.text
        detail = _wait_until(
            client, session_id,
            lambda body: body["status"] != "running"
            and len(body.get("segments") or []) == 2)

        # 整片注入卡在产物分区（kind 由登记表给），段内只读子集按段落位。
        artifacts = {item["name"]: item for item in detail["artifacts"]}
        assert artifacts["injection-card.md"]["kind"] == "injection_card"
        card = (root / Path(session_id) / "injection-card.md").read_text(encoding="utf-8")
        assert first_name in card and second_name in card, "注入卡按台账列出两件素材"
        assert [(seg["index"], seg["start_s"], seg["end_s"])
                for seg in detail["segments"]] == [(1, 0, 12), (2, 12, 20)]
        # 严格串行：第 1 段写完就停下来收视频，第 2 段还是待写（pending）。
        assert [seg["status"] for seg in detail["segments"]] == ["waiting_video", "pending"]
        # 段内子集走机械回退的重叠归属（_window_blocks）：第 1 段窗 (0,12) 与两镜块
        # （Shot 1：0–2s、Shot 2：2–20s）都重叠，Shot 原文含两镜，故子集两件——
        # 这是回退路径的预期口径（跨窗长块重复进相邻窗，docstring 明写机械降级接受），
        # 不是串段 bug；规划式路径才按 shots_in_segment 精确切。第 2 段窗 (12,20)
        # 只与 Shot 2 重叠，子集一件（第二件）。
        assert [asset["name"] for asset in detail["segments"][0]["assets"]] == [first_name, second_name]
        assert [asset["name"] for asset in detail["segments"][1]["assets"]] == [second_name]
        assert artifacts["segments/segment-01.md"]["kind"] == "segment_prompt"
        assert "segments/order-card.md" in artifacts
        assert "segments/ref-shot-table.md" in artifacts

        # 逐段交桩视频（按段计划时长造件：12/8 秒，真实技术闸门按 4–15 整数秒档判过）
        # → 拼接 → completed。时长取自段表（detail["segments"]）——机械打包的边界随
        # 分镜时间戳变，没有与段表对齐的等分常量可依。
        segment_seconds = {seg["index"]: seg["end_s"] - seg["start_s"]
                           for seg in detail["segments"]}
        for number in (1, 2):
            todo = [item for item in _pending(detail, "segment_video")
                    if item["segment_index"] == number][0]
            video = fake_pipeline.write_ref_segment_video(
                tmp_path / f"seg-{number:02d}.mp4", segment_seconds[number])
            video_asset = _upload(
                client, session_id, video.read_bytes(), video.name, "video/mp4")
            response = client.post(
                f"/api/v1/sessions/{session_id}/action-items/{todo['item_id']}/resolve",
                json={"video_asset_id": video_asset["asset_id"]})
            assert response.status_code == 202, response.text
            job = _wait_job(client, session_id, response.json()["job_id"])
            assert job["status"] == "succeeded", job
            detail = _wait_until(
                client, session_id,
                lambda body, n=number: body["status"] != "running" and (
                    body["status"] == "completed"
                    if n == 2 else
                    any(item["segment_index"] == n + 1
                        for item in _pending(body, "segment_video"))))

        assert detail["status"] == "completed"
        film = client.get(f"/api/v1/artifacts/{session_id}/final.mp4/content")
        assert film.status_code == 200, film.text
        assert film.headers["content-type"] == "video/mp4"
        assert film.content[4:8] == b"ftyp"

    final_path = root / Path(session_id) / "final.mp4"
    assert final_path.is_file()
    # 多参拼接口径是 stream-copy（首尾帧链才裁首帧）：成片帧数＝两段之和，一帧不丢。
    # 总时长恒为 REF_SECONDS（12+8 亦然），帧数公式仍锚在总时长而非等分段长。
    assert video_meta(final_path)["frames"] == int(REF_SECONDS) * fake_pipeline.H3_VIDEO_FPS
    assert [seg["status"] for seg in detail["segments"]] == ["passed", "passed"]

    types = [event["type"] for event in _events(root, session_id)]
    assert set(types) <= set(EVENT_TYPES)
    assert len(EVENT_TYPES) == 10
    assert "job.failed" not in types


# ---------------------------------------------------------------------------
# 桩的件数旋钮（#279）：零资产与「出词节点故意漏一件」
# ---------------------------------------------------------------------------

def test_fake_dropped_asset_fails_stage1_and_names_both_sides(fake_app, monkeypatch):
    """``MINIMAX_FAKE_ASSET_DROP`` 漏掉第 1 件：阶段 1 收尾对账硬失败并点名两边。

    「落行与对账是同一处」：清单里那一件还在、资产图词里没有（缺件），错位的词不许进
    台账。文案要同时给出「现有」与「缺失」，人才知道该改哪一边。
    """
    monkeypatch.setenv("MINIMAX_FAKE_ASSET_DROP", "1")
    app, root = fake_app

    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "ref", "variant": "T2VA", "duration": REF_SECONDS,
            "style": "写实", "language": "Chinese", "plot": "桩漏一件"})
        session_id = created.json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        detail = _wait_until(client, session_id, lambda body: body["status"] == "failed")

    failures = [event["payload"] for event in _events(root, session_id)
                if event["type"] == "job.failed"]
    assert failures, "对账失败没有落成 job.failed 事件"
    text = failures[-1]["detail"]
    assert "桩素材1" in text, "缺失的那一件要点名"
    assert "桩素材2" in text, "现有的名字也要点名"
    # 半份台账比没有台账更难收拾：失败时一件都不落，派生标记也不能置真。
    assert detail["brief"]["refs"] == []
    assert [item for item in detail["action_items"]
            if item["kind"] == "stage1_review"] == []
    raw = json.loads(
        (root / Path(session_id) / "session-state.json").read_text(encoding="utf-8"))
    assert raw["asset_manifest_derived"] is False


def test_fake_zero_assets_derives_nothing_and_moves_on(fake_app, monkeypatch):
    """``MINIMAX_FAKE_ASSET_COUNT=0``：派生 0 行、标记为真，流程照常往下走。

    纯风景片没有参考素材是**合法结论**（#279 US17）：不许报错，也不许把「本片没有
    素材」与「清单没派生」混成一个状态。4 秒＝单段直出，整条推进不需要模型。
    """
    monkeypatch.setenv("MINIMAX_FAKE_ASSET_COUNT", "0")
    app, root = fake_app

    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "ref", "variant": "T2VA", "duration": 4.0,
            "style": "写实", "language": "Chinese", "plot": "没有参考素材的风景片"})
        session_id = created.json()["session_id"]
        started = client.post(f"/api/v1/sessions/{session_id}/jobs")
        assert started.status_code == 202, started.text
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "stage1_review"))
        review = _pending(detail, "stage1_review")[0]
        client.post(
            f"/api/v1/sessions/{session_id}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})
        # 素材循环空转，但**不跳过补交口**（#284）：零资产同样要问一次
        # 「要不要补交素材视频/音频」，「没有」是一个能点下去的答案。
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "asset_extra"))
        extra = _pending(detail, "asset_extra")[0]
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{extra['item_id']}/resolve",
            json={"decision": "no_extras"})
        assert resp.status_code == 202, resp.text
        # 之后才是阶段 2 与单段，停在收段视频那一格。
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "segment_video"))

    assert detail["brief"]["refs"] == []
    assert [item for item in detail["action_items"]
            if item["kind"] == "asset_image"] == []
    assert detail["status"] == "awaiting_human"
    # 0 件与「没派生」必须能分开（#279）：空台账 + 标记为真 ＝ 本片确实没有素材；
    # 只看台账的话，一次漏落盘也会长得一模一样。
    raw = json.loads(
        (root / Path(session_id) / "session-state.json").read_text(encoding="utf-8"))
    assert raw["asset_manifest_derived"] is True


# ---------------------------------------------------------------------------
# 桩与真实互斥：开关关掉时没有一条路径伪造结论
# ---------------------------------------------------------------------------

def test_fake_switch_off_never_fabricates_conclusions(tmp_path, monkeypatch):
    """env 关掉 → runner 不是桩；出词走真实取数口，取不到就硬失败。

    这一条不跑真实阶段 1（那要模型）：只确认**桩的词没有被拿来顶替**——真实取数口
    ``asset_prompt_for`` 找不到语义名时抛 ``AssetPromptMissing``，而且盘上不会出现
    任何 ``assets/picture-NN.md``。
    """
    from minimax_h3_prompt.api.jobs import JobRunner
    from minimax_h3_prompt.generation import AssetPromptMissing

    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    runner = app.state.job_runner
    assert isinstance(runner, JobRunner)
    assert runner.fake_pipeline is False
    assert fake_pipeline.fake_pipeline_enabled() is False

    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "ref", "variant": "T2VA", "duration": REF_SECONDS,
            "style": "写实", "language": "Chinese", "plot": "点开关关掉"})
        session_id = created.json()["session_id"]
        _upload(client, session_id, _png(1), "cat.png", "image/png", name=CAT)

        with pytest.raises(AssetPromptMissing):
            runner._execute_asset_write(
                session_id, "job", threading.Event(), 1)

    assert not (root / Path(session_id) / "assets" / "picture-01.md").exists()


def test_fake_ref_reword_reroll_and_resubmit_settles_the_item(fake_app, tmp_path):
    """桩里的「校对不通过 → 改词再掷 → 重交 → 定稿」（#288）。

    改词作业在桩模式下也必须能跑：桩只换「谁写」（确定性文本、保留锁死条目），
    轮次账、卡片重开与台账转移全走真实路径；全程不建模型（``build_chat_model`` 一调
    就炸），所以这条用例同时钉住「桩不偷偷走真实改词」。
    """
    app, root = fake_app

    with workbench_client(app) as client:
        created = client.post("/api/v1/sessions", json={
            "mode": "ref", "variant": "T2VA", "duration": REF_SECONDS,
            "style": "写实", "language": "Chinese", "plot": "改词再掷的桩闭环"})
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        assert client.post(f"/api/v1/sessions/{session_id}/jobs").status_code == 202
        detail = _wait_until(
            client, session_id, lambda body: _pending(body, "stage1_review"))
        review = _pending(detail, "stage1_review")[0]
        client.post(
            f"/api/v1/sessions/{session_id}/action-items/{review['item_id']}/resolve",
            json={"decision": "approve"})

        # 第 1 件：交图 → 校对不通过 → 同一件号重开，卡片带着结构化偏差清单。
        detail = _wait_until(
            client, session_id,
            lambda body: _pending(body, "asset_image")
            and any(item["asset_index"] == 1 for item in _pending(body, "asset_image")))
        todo = _pending(detail, "asset_image")[0]
        word_path = root / Path(session_id) / "assets" / "picture-01.md"
        word_before = word_path.read_text(encoding="utf-8")
        image = _upload(client, session_id, _png(21), "cat-1.png", "image/png")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{todo['item_id']}/resolve",
            json={"asset_id": image["asset_id"]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = _wait_until(
            client, session_id,
            lambda body: [item for item in _pending(body, "asset_image")
                          if item["asset_index"] == 1 and item["reason"]])
        reopened = [item for item in _pending(detail, "asset_image")
                    if item["asset_index"] == 1][0]
        assert reopened["proofread"]["deviations"], "桩没有给出结构化偏差清单"
        assert word_path.read_text(encoding="utf-8") == word_before

        # 默认出路：改词再掷。桩只换「谁写」，卡片、轮次账与台账都走真实路径。
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/"
            f"{reopened['item_id']}/resolve",
            json={"decision": "reword_reroll"})
        assert resp.status_code == 202, resp.text
        job = resp.json()
        assert job["kind"] == "asset_reword"
        done = _wait_job(client, session_id, job["job_id"])
        assert done["status"] == "succeeded", done

        detail = _wait_until(
            client, session_id,
            lambda body: [item for item in _pending(body, "asset_image")
                          if item["asset_index"] == 1 and not item["reason"]])
        word_after = word_path.read_text(encoding="utf-8")
        assert "桩管线改词" in word_after
        for locked in ("米色风衣", "黑色长柄伞"):
            assert locked in word_after, f"桩改词丢了锁死条目：{locked}"
        # 台账仍是未交图（四态语义不变）——台账不在详情契约里，直接读会话文件。
        snapshot = json.loads(
            (root / Path(session_id) / SESSION_FILENAME).read_text(encoding="utf-8"))
        pictures = [entry for entry in snapshot["asset_ledger"]
                    if entry["kind"] == "picture"]
        assert (pictures[0]["round"], pictures[0]["status"]) == (1, "pending")

        rounds = [json.loads(line) for line in (
            root / Path(session_id) / "asset-rounds.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()]
        assert [record["trigger"] for record in rounds] == ["regen_ai_reword"]
        assert word_before.split("\n\n", 1)[1].strip() == rounds[0]["prompt_before"].strip()

        # 重交一张 → 第 1 件定稿（轮次 1 的桩校对通过），循环接下一件。
        card = [item for item in _pending(detail, "asset_image")
                if item["asset_index"] == 1][0]
        again = _upload(client, session_id, _png(22), "cat-2.png", "image/png")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{card['item_id']}/resolve",
            json={"asset_id": again["asset_id"]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        _wait_until(
            client, session_id,
            lambda body: [item for item in _pending(body, "asset_image")
                          if item["asset_index"] == 2])
        snapshot = json.loads(
            (root / Path(session_id) / SESSION_FILENAME).read_text(encoding="utf-8"))
        first = [entry for entry in snapshot["asset_ledger"]
                 if entry["kind"] == "picture" and entry["number"] == 1][0]
        assert (first["round"], first["status"]) == (2, "passed")
