"""D7-6（#258）：ref 段循环按路线分叉。

钉住六件（spec #252 §5.4 / §10 / §11 / §13）：

1. 段规划从 brief 读路线：ref 走 ``prepare_ref_segmentation``（mode="ref"），base 一字不变。
2. 分段门槛是路线属性：ref ≤ ``MAX_SEG_S`` 是「1 段」直出（整片提示词即段词），
   不是长片。
3. 段词落 ``segments/segment-NN.md``（kind ``segment_prompt``），与 base 的
   ``shot-NN.md`` 并列；多参专属产物（顺序卡、分镜表）登记进产物表，plan.json 不进。
4. 写段 job **不重新规划**（规划是慢速模型调用）：RefSegmentJob 从盘上重建。
5. ref 段校验不建桥接帧、不剥尾帧、不读图：段落定只走 resolve 的技术档 + 段文本仍在。
6. 已通过段能「换一段」（ref 专属端点），base 会话被拒；base 专属载荷（frames）打 ref
   会话 → ``route_mismatch``。

模型、读图、规划、写段全部打桩——本文件绝不真发网络请求。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minimax_h3_prompt import model_factory, ref_segments
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.asset_proofread import ProofreadReport
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.segment_planner import SegmentPlan
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.tools import frame_auditor, reference_auditor
from minimax_h3_prompt.workbench_store import artifact_spec
from conftest import write_h3_tier_mp4
from workbench_client import workbench_client
from workbench_deterministic import DeterministicChatModel

RUNTIME = SimpleNamespace(
    roundtable_max_rounds=1, common_sense_qa=False, max_qa_iterations=0)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CAT = "橘猫"
LAMP = "台灯"

# ref 整片六段式：两张参考图分别只在各自那一段出场，段内子集因此可分辨。
WHOLE_PROMPT = """subject_definitions:
<Subject 1> 橘猫:
a photo of <Picture 1>, an orange cat sitting on the windowsill.
<Subject 2> 台灯:
a photo of <Picture 2>, a warm desk lamp.

summary:
reference generation: two shots of the cat and the lamp.

retention_analysis:
橘猫 fully_preserved; 台灯 fully_preserved.

detailed_description:
[Shot 1] At 00:00.000, a medium shot of 橘猫 by the window.
[Shot 2] At 00:09.000, a closer shot of 台灯 flickering.

overall_soundscape:
rain against the glass

non_diegetic_music:
low strings
"""


def _png(seed: int = 0) -> bytes:
    return PNG_MAGIC + bytes([seed % 256]) * 2048


def _stage1_state(names: tuple[str, ...]) -> dict:
    return {
        "script": "分场剧本：橘猫蹲在窗台，台灯亮着。",
        # 镜头行正文走**语义名**（段子集判据的种子口）：写英文 the cat/the lamp
        # 子集就只剩标签种子、算不出逐段子集；subject_defs 补同形定义块
        # （#410 后取材从 state 现拼，夹具必须带齐这两份事实）。
        "shot_table": (
            "[Shot 1] At 00:00.000, a medium shot of 橘猫 by the window.\n"
            "[Shot 2] At 00:09.000, a closer shot of 台灯 flickering."),
        "subject_defs": (
            "<Subject 1> 橘猫:\n"
            "a photo of <Picture 1>, an orange cat sitting on the windowsill.\n"
            "<Subject 2> 台灯:\n"
            "a photo of <Picture 2>, a warm desk lamp."),
        "character_image_prompts": [
            {"name": name, "positive_prompt": f"{name} 的画面",
             "negative_prompt": "", "locked_features": []}
            for name in names
        ],
    }


def _two_plans(total: int = 18) -> list[SegmentPlan]:
    return [
        SegmentPlan(index=0, start_s=0, end_s=9, shots_in_segment=(1,),
                    summary="开场", end_hook="猫停在窗台",
                    start_state="猫在窗台边"),
        SegmentPlan(index=1, start_s=9, end_s=total, shots_in_segment=(2,),
                    summary="收束", end_hook="台灯亮起",
                    start_state="猫离开窗台"),
    ]


class Harness:
    def __init__(self, client, root: Path, tmp_path: Path) -> None:
        self.client = client
        self.root = root
        self.tmp_path = tmp_path
        self.session_id = ""
        self.plan_calls: list[dict] = []
        self.write_calls: list[int] = []

    # -- HTTP 小抄 ---------------------------------------------------
    def detail(self) -> dict:
        return self.client.get(f"/api/v1/sessions/{self.session_id}").json()

    def wait_until(self, predicate, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            body = self.detail()
            if predicate(body):
                return body
            time.sleep(0.02)
        raise AssertionError(f"详情没有在 {timeout}s 内满足条件：{self.session_id}")

    def wait_job(self, job_id: str, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            body = self.client.get(
                f"/api/v1/sessions/{self.session_id}/jobs/{job_id}").json()
            if body["status"] != "running":
                return body
            time.sleep(0.02)
        raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")

    def wait_idle(self) -> dict:
        return self.wait_until(
            lambda body: body["status"] != "running"
            and body.get("current_job") is None)

    def wait_pending(self, kind: str) -> dict:
        return self.wait_until(
            lambda body: bool([item for item in body["action_items"]
                               if item["kind"] == kind
                               and item["status"] == "pending"]))

    def pending(self, kind: str) -> list[dict]:
        return [item for item in self.detail()["action_items"]
                if item["kind"] == kind and item["status"] == "pending"]

    def on_disk(self) -> dict:
        path = self.root / Path(self.session_id) / SESSION_FILENAME
        return json.loads(path.read_text(encoding="utf-8"))

    def events(self) -> list[dict]:
        path = self.root / Path(self.session_id) / "events.jsonl"
        return [json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def artifact_text(self, name: str) -> str:
        return (self.root / Path(self.session_id) / name).read_text(encoding="utf-8")

    def artifact_names(self) -> list[str]:
        return [item["name"] for item in self.detail()["artifacts"]]

    # -- 流程 --------------------------------------------------------
    def create(self, duration: float, mode: str = "ref") -> str:
        resp = self.client.post("/api/v1/sessions", json={
            "mode": mode, "variant": "T2VA", "duration": duration,
            "style": "写实", "language": "Chinese", "plot": "雨夜旧信"})
        assert resp.status_code == 201, resp.text
        self.session_id = resp.json()["session_id"]
        return self.session_id

    def upload_picture(self, name: str, seed: int) -> str:
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/assets",
            files={"file": (f"{seed}.png", _png(seed), "image/png")},
            data={"name": name})
        assert resp.status_code == 201, resp.text
        return resp.json()["asset_id"]

    def upload_plain_png(self, seed: int) -> str:
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/assets",
            files={"file": (f"proof-{seed}.png", _png(seed), "image/png")})
        assert resp.status_code == 201, resp.text
        return resp.json()["asset_id"]

    def start(self) -> dict:
        resp = self.client.post(f"/api/v1/sessions/{self.session_id}/jobs")
        assert resp.status_code == 202, resp.text
        return self.wait_job(resp.json()["job_id"])

    def approve_review(self) -> dict:
        review = self.pending("stage1_review")[0]
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/action-items/"
            f"{review['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        return self.wait_job(resp.json()["job_id"])

    def submit_asset_image(self, seed: int = 7) -> dict:
        item = self.pending("asset_image")[0]
        asset_id = self.upload_plain_png(seed)
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/action-items/"
            f"{item['item_id']}/resolve",
            json={"asset_id": asset_id})
        assert resp.status_code == 202, resp.text
        return self.wait_job(resp.json()["job_id"])

    def pass_extras_gate(self) -> None:
        """素材循环之后先过补交口（#284）：本文件看的是段循环，明确选「没有」。"""
        self.wait_pending("asset_extra")
        item = self.pending("asset_extra")[0]
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/action-items/"
            f"{item['item_id']}/resolve",
            json={"decision": "no_extras"})
        assert resp.status_code == 202, resp.text

    def to_segment_todo(self, duration: float, pictures: tuple[str, ...]) -> dict:
        """跑完阶段 1 → 素材循环 → 补交口 → 阶段 2 → 分段规划 → 写第 1 段。"""
        self.create(duration)
        for index, name in enumerate(pictures):
            self.upload_picture(name, index + 1)
        self.start()
        self.approve_review()
        for index in range(len(pictures)):
            self.wait_pending("asset_image")
            self.submit_asset_image(seed=index + 7)
        self.pass_extras_gate()
        return self.wait_until(
            lambda body: body["status"] != "running"
            and bool([item for item in body["action_items"]
                      if item["kind"] == "segment_video"
                      and item["status"] == "pending"]))

    def submit_segment_video(self, number: int, seconds: float,
                             seed: int = 0) -> dict:
        todo = [item for item in self.pending("segment_video")
                if item["segment_index"] == number][0]
        video = write_h3_tier_mp4(
            self.tmp_path / f"seg-{number}-{seed}.mp4", seconds)
        resp = self.client.post(
            f"/api/v1/sessions/{self.session_id}/assets",
            files={"file": (video.name, video.read_bytes(), "video/mp4")})
        assert resp.status_code == 201, resp.text
        asset_id = resp.json()["asset_id"]
        resolved = self.client.post(
            f"/api/v1/sessions/{self.session_id}/action-items/"
            f"{todo['item_id']}/resolve",
            json={"video_asset_id": asset_id})
        assert resolved.status_code == 202, resolved.text
        return self.wait_job(resolved.json()["job_id"])


@pytest.fixture
def ref_app(tmp_path, monkeypatch):
    """ref 会跑到的每一处慢速调用都打桩；其余（状态机、落盘、产物）走真实代码。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setattr(
        model_factory, "build_chat_model", lambda: DeterministicChatModel())
    root = tmp_path / "sessions"
    harness = Harness(None, root, tmp_path)

    def fake_stage1(brief, config, **kwargs):
        return _stage1_state((CAT, LAMP)), None, None

    # run_stage2 已于 #410 全删（墓碑存根）：本 fixture 不再桩它。收尾取材走
    # _ref_material_text 从 state 现拼（shot_table/subject_defs 已在夹具里），
    # 桩 WHOLE_PROMPT 的旧 final_prompt 回填面不存在，留着只会误导后来人
    # 以为段规划还读它。

    def fake_plan_segments(shot_table, total_s, llm, *, mode="base", **kwargs):
        harness.plan_calls.append({"mode": mode, "kwargs": kwargs})
        return _two_plans(int(round(total_s)))

    def fake_write_ref_segment(plan, all_plans, **kwargs):
        harness.write_calls.append(plan.index + 1)
        return (
            "subject_definitions:\n<Picture 1> 段内参考素材\n\n"
            "summary:\nsegment\n\n"
            "retention_analysis:\nN/A\n\n"
            "detailed_description:\n"
            f"[Shot 1] At 00:00.000, segment {plan.index + 1} stub.\n\n"
            "overall_soundscape:\nrain\n\nnon_diegetic_music:\nN/A\n")

    monkeypatch.setattr(pipeline, "run_stage1", fake_stage1)
    # ref_segments 在模块导入时绑定了 plan_segments，必须打在它那份引用上
    # （打 ``segment_planner.plan_segments`` 不会影响已绑定的名字）。
    monkeypatch.setattr(ref_segments, "plan_segments", fake_plan_segments)
    monkeypatch.setattr(ref_segments, "write_ref_segment_v2", fake_write_ref_segment)
    # 素材校对不在本票范围：一律判干净（#256 的判据由它自己的用例咬）。
    monkeypatch.setattr(
        reference_auditor, "describe_image",
        lambda path, request: '{"claims": []}')
    monkeypatch.setattr(
        "minimax_h3_prompt.asset_proofread.compare_descriptions",
        lambda *a, **k: ProofreadReport())
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        harness.client = client
        yield harness, app


# ---------------------------------------------------------------------------
# 规划：路线从 brief 读
# ---------------------------------------------------------------------------
def test_ref_planning_uses_ref_route_and_writes_segment_product(ref_app):
    harness, _app = ref_app
    detail = harness.to_segment_todo(18.0, (CAT, LAMP))

    assert [segment["index"] for segment in detail["segments"]] == [1, 2]
    assert [call["mode"] for call in harness.plan_calls] == ["ref"]

    names = harness.artifact_names()
    assert "segments/segment-01.md" in names
    assert "segments/order-card.md" in names
    assert "segments/ref-shot-table.md" in names
    assert "segments/plan.json" not in names
    assert artifact_spec("segments/segment-01.md").kind == "segment_prompt"
    assert artifact_spec("segments/order-card.md").kind == "concat_order_card"
    assert artifact_spec("segments/ref-shot-table.md").kind == "ref_shot_table"

    # 段词落 segment-NN.md（与 base 的 shot-NN.md 并列），不是改名。
    assert harness.artifact_text("segments/segment-01.md").strip()
    assert not (harness.root / Path(harness.session_id)
                / "segments" / "shot-01.md").exists()


def test_ref_short_film_is_a_single_segment_direct_output(ref_app):
    """12 秒 ref 走「1 段」：不调规划模型直出，段词即取材全文原样（#410 后形态）。

    原断言钉「段词 == 整片 WHOLE_PROMPT」——整片组装已于 #410 删除，直出段词
    改为 ``_ref_material_text`` 从 state 现拼的取材文本（六段头从常量派生、
    段落空节只剩段头）。断言面改钉三件事：不调规划（plan_calls 空）、段词含
    两镜镜头行原文（切点事实源没丢）、六段头顺序与 REF_SECTIONS 同源常量
    一致——取材拼错任一节头都会红，不再钉整片字面量。
    """
    from minimax_h3_prompt.tools.h3_validator import REF_SECTIONS

    harness, _app = ref_app
    detail = harness.to_segment_todo(12.0, (CAT, LAMP))

    assert len(detail["segments"]) == 1
    segment = detail["segments"][0]
    assert (segment["start_s"], segment["end_s"]) == (0, 12)
    text = harness.artifact_text("segments/segment-01.md")
    assert text.strip()
    heads = [line.split(":", 1)[0] for line in text.splitlines()
             if line.startswith(tuple(f"{name}:" for name in REF_SECTIONS))]
    assert heads == list(REF_SECTIONS)
    assert "橘猫 by the window" in text and "台灯 flickering" in text
    assert harness.plan_calls == []


def test_ref_segment_rows_expose_readonly_asset_subset(ref_app):
    harness, _app = ref_app
    detail = harness.to_segment_todo(18.0, (CAT, LAMP))

    first, second = detail["segments"]
    # 段内重编号从 1 连续；原号保留供溯源。两张图分属两段，子集可分辨。
    assert [(item["number"], item["name"]) for item in first["assets"]] == [(1, CAT)]
    assert [(item["number"], item["name"]) for item in second["assets"]] == [(1, LAMP)]
    assert first["assets"][0]["original_number"] == 1
    assert second["assets"][0]["original_number"] == 2


def test_ref_write_job_never_replans(ref_app):
    """两段都写完之后，规划调用仍只有一次：写段从盘上的 plan.json 重建。"""
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    harness.submit_segment_video(1, 9.0)
    harness.wait_until(
        lambda body: body["status"] != "running"
        and bool([item for item in body["action_items"]
                  if item["kind"] == "segment_video"
                  and item["status"] == "pending"
                  and item["segment_index"] == 2]))

    assert len(harness.plan_calls) == 1
    assert harness.write_calls == [1, 2]


def test_ref_segment_write_emits_segment_injection_card(ref_app):
    harness, _app = ref_app
    detail = harness.to_segment_todo(18.0, (CAT, LAMP))

    card = next((item for item in detail["artifacts"]
                 if item["name"] == "segments/injection-card-01.md"), None)
    assert card is not None
    assert card["kind"] == "segment_injection_card"


def test_ref_planning_hard_fails_when_segment_subset_overflows(
        ref_app, tmp_path, monkeypatch):
    """段内子集超上限在**规划期**硬失败，并点名超限素材（不跑到一半才炸）。"""
    harness, _app = ref_app
    # 一段里同时用两张图，而每段上限被压到 1：闭包必然超限——判据与官方 9 图同一条。
    monkeypatch.setattr(
        ref_segments, "plan_segments",
        lambda *a, **k: [
            SegmentPlan(index=0, start_s=0, end_s=18, shots_in_segment=(1, 2),
                        summary="整片", end_hook="台灯亮起",
                        start_state="猫在窗台边")])
    monkeypatch.setattr(
        ref_segments, "workflow_settings",
        lambda: SimpleNamespace(refs_per_segment=1))

    harness.create(18.0)
    harness.upload_picture(CAT, 1)
    harness.upload_picture(LAMP, 2)
    harness.start()
    harness.approve_review()
    for index in range(2):
        harness.wait_pending("asset_image")
        harness.submit_asset_image(seed=index + 7)
    harness.pass_extras_gate()
    detail = harness.wait_until(lambda body: body["status"] == "failed")

    assert detail["segments"] == []
    failure = [event for event in harness.events()
               if event["type"] == "job.failed"][-1]
    message = str(failure["payload"].get("detail") or "")
    assert "超过" in message
    assert CAT in message and LAMP in message


# ---------------------------------------------------------------------------
# 校验：ref 不剥尾帧、不读图
# ---------------------------------------------------------------------------
def test_ref_segment_validation_skips_bridge_frame_and_vision(
        ref_app, monkeypatch):
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))

    def _boom(*args, **kwargs):
        raise AssertionError("ref 段校验不许建桥接帧或读图（ADR 0011）")

    monkeypatch.setattr(frame_auditor, "extract_last_frame", _boom)
    monkeypatch.setattr(frame_auditor, "describe_bridge_frame", _boom)

    harness.submit_segment_video(1, 9.0)
    detail = harness.wait_until(
        lambda body: body["status"] != "running"
        and bool([item for item in body["action_items"]
                  if item["kind"] == "segment_video"
                  and item["status"] == "pending"
                  and item["segment_index"] == 2]))
    assert detail["segments"][0]["status"] == "passed"
    # 没有桥接帧锚：段尾语义靠写段时的段内注记，不靠读图回填。
    assert "bridge_frame_descriptions" not in harness.on_disk()["stage_state"]


def test_ref_missing_segment_assembly_failure_names_segment(ref_app):
    """ref 段拼接遇缺段时，点名的段号原样进 job.failed，不许泛化成「拼接失败」。

    #435 后 base 不再进机械段循环，但 ref 的段循环与自动拼接仍活。把盘上
    plan.json 换成三段表（模拟同目录 CLI 留下的另一套段表），快照里只有前两段
    通过：末段校验通过后自动进拼接，assemble_film 看到第 3 段缺视频必须有
    reason（点名第 3 段），且盘上不许出现半成品 final.mp4。
    """
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    harness.submit_segment_video(1, 9.0)
    harness.wait_until(
        lambda body: body["status"] != "running"
        and [item["segment_index"] for item in body["action_items"]
             if item["kind"] == "segment_video" and item["status"] == "pending"]
        == [2])

    extended = _two_plans(18) + [
        SegmentPlan(index=2, start_s=18, end_s=27, shots_in_segment=(2,),
                    summary="尾段", end_hook="灯灭", start_state="灯灭")]
    directory = harness.root / Path(harness.session_id)
    (directory / "segments" / "plan.json").write_text(
        json.dumps([plan.to_dict() for plan in extended], ensure_ascii=False),
        encoding="utf-8")

    harness.submit_segment_video(2, 9.0)
    failed = harness.wait_until(lambda body: body["status"] == "failed")
    assert not (directory / "final.mp4").exists()
    assert [row["status"] for row in failed["segments"]] == ["passed", "passed"]

    failure = [event for event in harness.events()
               if event["type"] == "job.failed"][-1]
    detail = str(failure["payload"].get("detail") or "")
    assert "第 3 段" in detail
    assert detail != "拼接失败"
    assert failure["payload"].get("code") == "segment_assembly_refused"


def test_ref_resume_validating_segment_revalidates_instead_of_rewriting(ref_app):
    """段行 status=validating 时，ref 续跑必须重跑校验，不许当成没写过重写。

    快照来自真实 ref 会话（跑完第一段写词停在段视频待办），再按被杀在异步校验
    中途时盘上应有的形状改段行：validating + 视频引用在。续跑只重跑校验并让段
    变 passed，下一段写词才发生；若判成 write，第 1 段会被重写、段行停在
    waiting_video（D6-AC11 / #249 的 ref 活路面）。
    """
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    assert harness.write_calls == [1]
    video = write_h3_tier_mp4(harness.tmp_path / "seg-01.mp4", 9.0)
    uploaded = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/assets",
        files={"file": (video.name, video.read_bytes(), "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["asset_id"]

    session_file = harness.root / Path(harness.session_id) / SESSION_FILENAME
    raw = json.loads(session_file.read_text(encoding="utf-8"))
    row = raw["segments"][0]
    assert row["status"] == "waiting_video"
    row["status"] = "validating"
    row["video_asset_id"] = asset_id
    for item in raw["action_items"]:
        if item["kind"] == "segment_video" and item["status"] == "pending":
            item["status"] = "resolved"
            item["decision"] = "submit_video"
            item["resolved_at"] = "2026-01-01T00:00:00+00:00"
            item["revisions"] = []
            item["video_asset_id"] = asset_id
            break
    else:
        raise AssertionError("找不到待交第 1 段的 segment_video 待办")
    raw["status"] = "interrupted"
    session_file.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    resumed = harness.client.post(f"/api/v1/sessions/{harness.session_id}/jobs")
    assert resumed.status_code == 202, resumed.text
    harness.wait_job(resumed.json()["job_id"])
    detail = harness.wait_idle()
    assert detail["segments"][0]["status"] == "passed"
    assert detail["segments"][0]["video_asset_id"] == asset_id
    # 第 1 段不重写；新写词只发生在原本轮到的第 2 段。
    assert harness.write_calls == [1, 2]
    assert [item["segment_index"] for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"] == [2]


def test_ref_resume_pending_segment_rewrites_instead_of_skipping(ref_app):
    """段行 status=pending 时，ref 续跑必须重起写词 job，不许直接 DONE 收尾。

    快照模拟被杀在写词落盘前：段行 pending、段词文件不在、段视频待办还没挂出。
    续跑要真的补写第 1 段并挂出 segment_video 待办；判成 DONE 会让会话空转成
    awaiting_human 且段词永远缺着（spec §10 / #249 的 ref 活路面）。
    """
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    assert harness.write_calls == [1]
    directory = harness.root / Path(harness.session_id)
    session_file = directory / SESSION_FILENAME
    raw = json.loads(session_file.read_text(encoding="utf-8"))
    raw["segments"][0]["status"] = "pending"
    raw["segments"][0]["prompt_artifact_id"] = ""
    raw["action_items"] = [
        item for item in raw["action_items"]
        if not (item["kind"] == "segment_video" and item["status"] == "pending")]
    raw["status"] = "interrupted"
    session_file.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    segment_file = directory / "segments" / "segment-01.md"
    if segment_file.exists():
        segment_file.unlink()

    resumed = harness.client.post(f"/api/v1/sessions/{harness.session_id}/jobs")
    assert resumed.status_code == 202, resumed.text
    harness.wait_job(resumed.json()["job_id"])
    detail = harness.wait_idle()
    assert detail["segments"][0]["status"] == "waiting_video"
    assert detail["segments"][0]["prompt_artifact_id"] != ""
    assert segment_file.is_file()
    assert harness.write_calls == [1, 1]
    assert [item["segment_index"] for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"] == [1]


# ---------------------------------------------------------------------------
# 换一段（ref 专属端点）
# ---------------------------------------------------------------------------
def test_ref_passed_segment_can_be_reopened(ref_app):
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    harness.submit_segment_video(1, 9.0)
    detail = harness.wait_until(
        lambda body: body["status"] != "running"
        and bool([segment for segment in body["segments"]
                  if segment["index"] == 1
                  and segment["status"] == "passed"]))
    before = detail["segments"][0]["assets"]

    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/1/reopen")
    assert resp.status_code == 200, resp.text
    assert resp.json()["kind"] == "segment_video"
    assert resp.json()["segment_index"] == 1

    after = harness.detail()
    assert after["status"] == "awaiting_human"
    segment = after["segments"][0]
    assert segment["status"] == "waiting_video"
    assert segment["video_asset_id"] == ""
    assert segment["prompt_artifact_id"]
    # 换段只换视频：段内参考素材子集一个字都不变。
    assert segment["assets"] == before
    todos = [item for item in after["action_items"]
             if item["kind"] == "segment_video" and item["status"] == "pending"]
    assert [item["segment_index"] for item in todos] == [1]

    # 重交后重过闸门：段回到 passed。
    harness.submit_segment_video(1, 9.0, seed=1)
    final = harness.wait_until(
        lambda state: state["segments"][0]["status"] == "passed")
    assert final["segments"][0]["status"] == "passed"


def test_reopen_is_rejected_on_base_sessions(ref_app):
    harness, _app = ref_app
    harness.create(4.0, mode="base")
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/1/reopen")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "segment_resubmit_unsupported"


def test_reopen_unknown_segment_is_not_found(ref_app):
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/99/reopen")
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "segment_not_found"


def test_reopen_pending_segment_is_conflict(ref_app):
    harness, _app = ref_app
    harness.to_segment_todo(18.0, (CAT, LAMP))
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/1/reopen")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "segment_not_passed"


def _passed_ref_segment(harness, number: int = 1) -> dict:
    """跑到第 ``number`` 段已通过（两段片：猫在第 1 段、灯在第 2 段）。
    带意见改词两档与保留面断言共用这一前置：段已通过才有换段的资格面。"""
    harness.to_segment_todo(18.0, (CAT, LAMP))
    harness.submit_segment_video(number, 9.0)
    detail = harness.wait_until(
        lambda body: body["status"] != "running"
        and bool([segment for segment in body["segments"]
                  if segment["index"] == number
                  and segment["status"] == "passed"]))
    return detail


def _reopen_with_feedback(harness, number: int, feedback: str):
    return harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/{number}/reopen",
        json={"feedback": feedback})


def test_ref_feedback_rewrite_changes_only_the_body_and_wastes_only_this_segment(ref_app, monkeypatch):
    """带意见改词（#425）：只换画面正文、保留面逐字不动、只废本段。

    桩模型按「本段画面正文」块回一段新正文——改词请求面与向导同一份
    （``build_ref_segment_revision_request``），执行体走的是
    ``revise_ref_segment_body`` 这一真实路径，不是另写一套拼装。"""
    harness, _app = ref_app
    detail = _passed_ref_segment(harness, 1)
    assets_before = detail["segments"][0]["assets"]
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: _RefRewriteStub())
    resp = _reopen_with_feedback(harness, 1, "把猫改成站在窗台上伸懒腰")
    assert resp.status_code == 200, resp.text
    job = harness.wait_job(resp.json()["job_id"], timeout=30.0)
    assert job["status"] == "succeeded", job
    assert job["kind"] == "ref_rewrite"

    after = harness.detail()
    segment = after["segments"][0]
    # 只废本段：本段回等视频、视频引用清空；子集与提示词门面不动。
    assert segment["status"] == "waiting_video"
    assert segment["video_asset_id"] == ""
    assert segment["assets"] == assets_before
    assert segment["prompt_artifact_id"]
    # 本段恰好一条新待办（第 2 段的待办是段循环批式挂的，不在本断言面内）。
    todos = [item for item in after["action_items"]
             if item["kind"] == "segment_video" and item["status"] == "pending"
             and item["segment_index"] == 1]
    assert [item["segment_index"] for item in todos] == [1]
    text = harness.artifact_text("segments/segment-01.md")
    assert "伸懒腰" in text
    assert "segment 1 stub" not in text
    # 下一段未通过、未被改词波及：仍在等它自己的视频，状态与引用都没被动过
    # （「只废本段」的反面就是下游段不动——段间独立、没有帧锚级联）。
    assert after["segments"][1]["status"] == "waiting_video"
    ledger = harness.on_disk()
    assert ledger["stage_state"].get("_ref_rewrite_feedback") is None


def test_ref_empty_feedback_reopen_only_clears_the_video_reference(ref_app):
    """「换一段」空意见档（#425 分清两档）：段词一字不动、只清视频引用。

    与带意见档在触发面/失败文案上可区分：这一档点下即挂待办（无 job），
    段词文件前后逐字一致——带意见改词的桩正文绝不该出现在这一档的盘面上。"""
    harness, _app = ref_app
    _passed_ref_segment(harness, 1)
    before = harness.artifact_text("segments/segment-01.md")
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/segments/1/reopen")
    assert resp.status_code == 200, resp.text
    assert resp.json()["kind"] == "segment_video"
    after = harness.detail()
    assert after["segments"][0]["status"] == "waiting_video"
    assert harness.artifact_text("segments/segment-01.md") == before


def test_ref_feedback_rewrite_preservation_failure_keeps_the_word_and_segment(ref_app, monkeypatch):
    """保留面被模型顺手改了 → 整轮不成立（#425）：段词保持原样、段仍已通过。

    桩故意在新正文里改掉锁死末态句——``assert_locked_annotations_intact`` 与
    ``assert_ref_rewrite_preserved`` 两道里任一一道漏了，断言面就假绿。
    失败文案必须点名「保留面」，用户看的是哪一块被动过，不是笼统一句。"""
    harness, _app = ref_app
    _passed_ref_segment(harness, 1)
    before = harness.artifact_text("segments/segment-01.md")
    monkeypatch.setattr(
        model_factory, "build_chat_model",
        lambda: _RefRewriteStub(tamper_locked=True))
    resp = _reopen_with_feedback(harness, 1, "把猫改成站在窗台上伸懒腰")
    assert resp.status_code == 200, resp.text
    job = harness.wait_job(resp.json()["job_id"], timeout=30.0)
    assert job["status"] == "failed", job
    # 失败文案点名被改的那句锁死声明（注记断言原文），不是笼统一句「改词失败」。
    assert "This segment ends with a completely different final pose" in str(
        job.get("detail") or "")
    assert harness.artifact_text("segments/segment-01.md") == before
    assert harness.detail()["segments"][0]["status"] == "passed"


class _RefRewriteStub:
    """带意见改词桩（#425）：按请求里的「本段画面正文」块回新正文。

    ``revise_ref_segment_body`` 请求里带正文块与意见块，桩把正文块里的
    ``segment 1 stub`` 换成新画面句——正文真的变了，但五节与锁死声明由
    组装器原样取回。``tamper_locked`` 时顺手改掉末态声明句，用来钉
    保留面断言那一刀（改一处保留面、删一道断言，这条用例就绿）。"""

    def __init__(self, *, tamper_locked: bool = False) -> None:
        self.tamper_locked = tamper_locked

    def invoke(self, request: str, config=None):  # noqa: ANN001 - 桩签名同 DeterministicChatModel
        from langchain_core.messages import AIMessage

        body = request.replace(
            "segment 1 stub", "the cat stretching on the windowsill 伸懒腰")
        if self.tamper_locked:
            # 固定段词里没有注记行（夹具形态），追加一句与锁定声明不同的末态句
            # 冒充顺手改写——``assert_locked_annotations_intact`` 按形态正则命中
            # 并判「不在锁定文本里」，与声明真实存在时同一条判据。
            body += "\nThis segment ends with a completely different final pose."
        return AIMessage(content=body)





# ---------------------------------------------------------------------------
# 路线错配
# ---------------------------------------------------------------------------
def test_frames_payload_on_ref_session_is_route_mismatch(ref_app):
    harness, _app = ref_app
    detail = harness.to_segment_todo(18.0, (CAT, LAMP))
    todo = [item for item in detail["action_items"]
            if item["kind"] == "segment_video" and item["status"] == "pending"][0]
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/action-items/"
        f"{todo['item_id']}/resolve",
        json={"frames": {"first": "", "last": ""}})
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "route_mismatch"


# ---------------------------------------------------------------------------
# 重建：不调规划模型
# ---------------------------------------------------------------------------
def test_rebuild_ref_job_reads_plan_from_disk_without_replanning(
        tmp_path, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(
        ref_segments, "plan_segments",
        lambda *a, **k: calls.append(1) or [])

    prepared = ref_segments.prepare_ref_segmentation(
        whole_prompt=WHOLE_PROMPT, total_s=18, out_dir=tmp_path, llm=None)
    # 续跑取材双口径（#410）：盘上存档优先、缺了用传入的 whole_prompt 现拼。
    # 本条钉「不调规划模型重建」这一件，取材走传入面（与工作台 ``_ref_material_text``
    # 输出同形）——旧会话 video-prompt.md 兼容读法由 test_wizard_ref_resume 钉住，
    # 这里不落存档文件，避免把已删交付形态误钉成现行路径。
    rebuilt = ref_segments.load_ref_segments_for_resume(
        tmp_path, total_s=18, llm=None, whole_prompt=WHOLE_PROMPT)

    assert [plan.to_dict() for plan in rebuilt.plans] == [
        plan.to_dict() for plan in prepared.plans]
    assert calls == []
