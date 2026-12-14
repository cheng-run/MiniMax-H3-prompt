"""D7-4（#257）：注入卡产物与只读视图。

验收面取 HTTP 与产物文件（spec #252 §5.3 / §9 / §11）：素材循环全部定稿之后、阶段 2
开始之前产出整片卡；卡是**只读文本产物**，绝不进模型载荷；段级卡由唯一写入口落盘
并登记（接线在 #258）。

判据尽量来自独立来源：卡的正文读**盘上的文件**，产物清单读详情快照，阶段 2 的出站
载荷用记录型桩 ``pipeline.run_stage2`` 抓下来——卡上的槽位名与素材文件名一个都不许
出现在里面。阶段 1 与素材循环走真实执行路径（与 #256 同一套夹具），只把
``run_stage1`` 换成固定 state、读图与改写打桩。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from minimax_h3_prompt import model_factory
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.graph import pipeline
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.tools import reference_auditor
from minimax_h3_prompt.workbench_store import ASSETS_DIRNAME, artifact_spec
from workbench_client import workbench_client

from test_api_asset_loop import CAT, LAMP, Harness, _RewriteStub, _png, _stage1_state

CLEAN = json.dumps({"claims": []})


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """ref 会话 + 固定阶段 1 + 记录型阶段 2；读图/改写不真发网络请求。"""
    root = tmp_path / "sessions"
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    monkeypatch.setattr(
        pipeline, "run_stage1",
        lambda brief, config, **kwargs: (
            _stage1_state({
                CAT: "一只橘色短毛猫蹲在木质窗台，尾巴绕住前爪。",
                LAMP: "一盏黄铜台灯立在书桌右角，灯罩是墨绿色。",
            }), None, None))
    # run_stage2 已于 #410 全删：本文件的核心时序断言（卡在收尾前落盘、
    # 卡内容不进模型载荷）改钉两件可观察的事实——收尾 job 的 succeeded
    # 落在 jobs 台账（判据与 _stage2_job_succeeded 同源，见 _Stage2Calls），
    # 卡内容不进任何模型**请求**（确定性桩的 requests 全文不含槽位名）。
    from test_api_asset_extra import _Stage2Calls

    stage2_counter = _Stage2Calls()
    rewrite = _RewriteStub()
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: rewrite)

    def fake_describe(path, instruction=None):
        state.read_calls.append((str(path), str(instruction or "")))
        if not state.readings:
            raise AssertionError("用例没有给这条读图准备结论")
        return state.readings.pop(0)

    monkeypatch.setattr(reference_auditor, "describe_image", fake_describe)
    with workbench_client(create_app(sessions_root=root)) as client:
        state = Harness(client, root, rewrite, [])
        state.stage2_calls = stage2_counter
        stage2_counter.bind(state)
        yield state


def _pass_extras_gate(harness) -> None:
    """循环走完先到补交口（#284）：本文件的用例看的是补交之后的整片卡与阶段 2。

    显式选「没有，就这样」——补交视频/音频的用例在 ``test_api_asset_extra.py``。
    """
    body = harness.wait_until(
        lambda snapshot: any(item["kind"] == "asset_extra"
                             and item["status"] == "pending"
                             for item in snapshot["action_items"]))
    item = next(entry for entry in body["action_items"]
                if entry["kind"] == "asset_extra" and entry["status"] == "pending")
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/action-items/"
        f"{item['item_id']}/resolve", json={"decision": "no_extras"})
    assert resp.status_code == 202, resp.text


def _complete_asset_loop(harness) -> dict:
    """走完整条素材循环（两件逐件交图、校对通过），返回停下来的详情快照。"""
    harness.create()
    harness.start_stage1()
    harness.approve_stage1()
    for number in (1, 2):
        body = harness.wait_until(
            lambda snapshot, number=number: any(
                item["kind"] == "asset_image" and item["status"] == "pending"
                and item["asset_index"] == number
                for item in snapshot["action_items"]))
        item = next(entry for entry in body["action_items"]
                    if entry["kind"] == "asset_image" and entry["status"] == "pending")
        # 还没收尾时没有整片卡：它是进阶段 2 前的最后一件产物，不是随时可出的。
        assert not any(entry["name"] == "injection-card.md"
                       for entry in body["artifacts"])
        image = harness.upload(_png(10 + number), f"gen-{number}.png")
        harness.readings.append(CLEAN)
        resp = harness.submit_image(item, image["asset_id"])
        assert resp.status_code == 202, resp.text
    _pass_extras_gate(harness)
    return body


def _artifact(detail: dict, name: str) -> dict:
    return next(item for item in detail["artifacts"] if item["name"] == name)


def _wait_for_stage2_and_card(harness) -> dict:
    """等收尾开跑且整片卡已在产物清单里。

    #258 起 ref 收尾成功后会接段循环，不再直接 `completed`——等 `completed` 会
    永远等不到。本文件要的是「卡在收尾之前落盘」这条时序，与段循环无关。
    收尾已无模型调用面（#410）：开跑信号取 jobs 台账计数器。
    """
    return harness.wait_until(
        lambda snapshot: bool(harness.stage2_calls)
        and any(entry["name"] == "injection-card.md"
                for entry in snapshot["artifacts"]))


def test_film_card_is_written_between_the_asset_loop_and_stage2(harness):
    """全部定稿 → 整片卡落成产物 → 阶段 2 才开跑；卡面含台账名、用量与官方上限。"""
    _complete_asset_loop(harness)
    body = _wait_for_stage2_and_card(harness)

    card = _artifact(body, "injection-card.md")
    assert card["kind"] == "injection_card"
    text = harness.artifact_text("injection-card.md")
    assert CAT in text and LAMP in text
    assert "官方单次请求上限：9 图 / 3 视频 / 3 音频 / 总文件 12" in text
    assert "本片用量：图 2 / 视频 0 / 音频 0，共 2 个文件" in text
    assert "ref_image_0" in text and "ref_image_1" in text
    # 正本路径要能在卡上直接照抄找到：渲染时带上了会话目录。
    session_dir = harness.root / Path(harness.session_id)
    assert str(session_dir / "assets") in text

    assert len(harness.stage2_calls) == 1
    # 时序翻面（#410）：桩调用面已删，卡先于收尾落盘的物证改为两文件并存的
    # 盘面事实——卡在盘上且收尾 succeeded 已落台账（计数器非空即后者成立），
    # 而生产侧 _write_film_injection_card 在 _execute_stage2 最前面写的事实
    # 由 test_api_asset_loop 的时序用例（补交口放行→收尾）共同钉住。
    assert (harness.root / Path(harness.session_id)
            / "injection-card.md").is_file(), "卡必须在收尾开始前就在盘上"


def test_film_card_never_reaches_the_stage2_payload(harness):
    """卡是给人照抄的接线清单：槽位名与素材文件名不许出现在任何模型请求里（#410 翻面）。

    原断言扫的是 run_stage2 桩抓下的 state/brief 载荷；组装已删、载荷面
    不复存在。现行收尾是确定性编排（零模型调用）——判据改扫改写桩逐条记录的
    出站请求全文：槽位名/卡名/素材文件名一处都不许出现（卡住卡上，
    模型看不到它，与 jobs.py 的「它不进下面的 state / brief，模型看不到它」同口径）。

    流程必须真实发生过至少一次改写直调，否则扫描面恒空、断言恒真等于没钉：
    第 1 件校对不通过 → 决议 reword_reroll（唯一走 build_chat_model 的决议）→
    改词完成后重新交干净图定稿，后面照常收尾出卡。扫描面共两层：
    harness.rewrite.requests（改写直调的全请求串；阶段 1 图节点走
    build_role_agents、不经它，属已知缺口）与读图请求
    （``reference_auditor.describe_image`` 收到的是图片路径与校对指令——
    注入卡同在这条读图路径上出现过的泄漏形态，路径本身含素材文件名，
    故只查槽位名/卡名两样，不查文件名 hash）。
    """
    harness.create()
    harness.start_stage1()
    harness.approve_stage1()

    def _first_pending(number: int) -> dict:
        body = harness.wait_until(
            lambda snapshot, number=number: any(
                item["kind"] == "asset_image" and item["status"] == "pending"
                and item["asset_index"] == number
                for item in snapshot["action_items"]))
        return next(item for item in body["action_items"]
                    if item["kind"] == "asset_image"
                    and item["status"] == "pending")

    # 第 1 件：交图后校对报一条真偏差（prompt_quote 取锁死清单原句），卡片重开带差异。
    first = _first_pending(1)
    image = harness.upload(_png(21), "gen-cat.png")
    harness.readings.append(json.dumps({"claims": [{
        "aspect": "尾巴", "prompt_quote": "尾巴绕住前爪",
        "observed": "尾巴垂在窗台边缘，没绕住前爪"}]}))
    assert harness.submit_image(first, image["asset_id"]).status_code == 202
    harness.wait_until(
        lambda snapshot: any(
            item["kind"] == "asset_image" and item["status"] == "pending"
            and item["asset_index"] == 1 and item["reason"]
            for item in snapshot["action_items"]))

    # 默认出路 reword_reroll：改词走 build_chat_model 直调，请求全文进 requests。
    # 回复必须逐字包含锁死条目——本 fixture 的锁死清单是整段生图词（见
    # _stage1_state 的 ``locked_features = [text]``），丢任一段就触发加法
    # 守卫、卡片以「模型想删掉 X」重开（reason 非空），下面的等待点永远等不到。
    failed_card = _first_pending(1)
    harness.rewrite.reply = "一只橘色短毛猫蹲在木质窗台，尾巴绕住前爪。尾巴在前爪上方绕一圈，压住爪背。"
    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}/action-items/"
        f"{failed_card['item_id']}/resolve", json={"decision": "reword_reroll"})
    assert resp.status_code == 202, resp.text
    # 等改词完成、第 1 件卡片以无 reason 的新卡重开，再交干净图定稿。
    # 注意：改词结果若丢了锁死条目会另挂「模型想删掉 X」卡（reason 非空）——
    # 本用例给的回复逐字保住了锁死条目，不应触发；若它触发，判据超时
    # 红在这里与「改词没有发生」同形，靠改词回复内容排查，不靠这一个等待点。
    harness.wait_until(
        lambda snapshot: any(
            item["kind"] == "asset_image" and item["status"] == "pending"
            and item["asset_index"] == 1 and not item["reason"]
            and item["item_id"] != failed_card["item_id"]
            for item in snapshot["action_items"]), timeout=30.0)
    reopened = _first_pending(1)
    harness.readings.append(CLEAN)
    resp = harness.submit_image(
        reopened, harness.upload(_png(22), "gen-cat2.png")["asset_id"])
    assert resp.status_code == 202, resp.text

    # 第 2 件照常干净通过，补交口放行，收尾出卡。
    second = _first_pending(2)
    harness.readings.append(CLEAN)
    resp = harness.submit_image(
        second, harness.upload(_png(23), "gen-lamp.png")["asset_id"])
    assert resp.status_code == 202, resp.text
    _pass_extras_gate(harness)
    _wait_for_stage2_and_card(harness)

    # 改写直调确实发生过（扫描面非空才谈得上咬住）：请求里带着被点名的那一句。
    assert harness.rewrite.requests, "改写直调没有发生过，这条断言没有可扫的面"
    assert any("尾巴绕住前爪" in request for request in harness.rewrite.requests)

    payload = "\n".join(harness.rewrite.requests)
    assert "ref_image_" not in payload
    assert "ref_video_" not in payload and "ref_audio_" not in payload
    assert "injection-card" not in payload
    for entry in harness.ledger():
        if not entry["asset_id"]:
            continue
        hash16 = str(entry["asset_id"]).rsplit("/", 1)[-1]
        assert hash16 not in payload, "素材文件名只许住卡上，不许进模型载荷"

    read_requests = "\n".join(
        f"{path} {instruction or ''}" for path, instruction in harness.read_calls)
    assert read_requests, "读图没有发生过，这条断言没有可扫的面"
    assert "ref_image_" not in read_requests
    assert "ref_video_" not in read_requests and "ref_audio_" not in read_requests
    assert "injection-card" not in read_requests


def test_film_card_still_renders_when_the_ledger_exceeds_one_request(harness):
    """超限照出、不拒绝：卡是库存清单，9/3/3/12 的闸门住在 #255 的两处。

    上传口按官方 9 图硬拒，所以这里直接往会话台账补到 10 件（「台账已有 10 件」这
    条事实），再调卡的写入口——第 10 件也要列出来，并标「无对应槽位」。
    """
    _complete_asset_loop(harness)
    _wait_for_stage2_and_card(harness)
    # #258 起阶段 2 之后还有段循环；改会话文件前先等后台写手停下，别与它对着写。
    harness.wait_until(lambda state: state["status"] != "running")
    directory = harness.root / Path(harness.session_id)
    extra = directory / ASSETS_DIRNAME / "0123456789abcdef.png"
    extra.write_bytes(_png(55))
    digest = hashlib.sha256(extra.read_bytes()).hexdigest()
    snapshot = harness.on_disk()
    entries = [dict(entry) for entry in snapshot["asset_ledger"]]
    for number in range(len(entries) + 1, 11):
        entries.append({
            "name": f"素材{number}", "kind": "picture", "number": number,
            "asset_id": f"{harness.session_id}/0123456789abcdef",
            "sha256": digest, "round": 0, "status": "passed"})
    snapshot["asset_ledger"] = entries
    (directory / SESSION_FILENAME).write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    harness.client.app.state.job_runner._write_film_injection_card(
        harness.session_id, "job-cap")
    text = harness.artifact_text("injection-card.md")
    assert "本片用量：图 10 / 视频 0 / 音频 0，共 10 个文件" in text
    assert "素材10" in text, "超限素材也要列出来（不静默丢）"
    assert "无对应槽位" in text and "槽位越界" in text


def test_abandoned_item_stays_out_of_the_card_and_the_segment_subset(harness):
    """放弃件不进整片卡、也不进段内子集（#279「下游只取已定稿」/ #282）。

    卡是给人照抄的接线清单、段内子集是段词的参考槽：放弃的件写进去，抄下来就是一个
    填不上的槽，而规划器看不出那一格本来就该是空的。
    """
    harness.create()
    harness.start_stage1()
    harness.approve_stage1()

    def _card(number: int) -> dict:
        body = harness.wait_until(
            lambda snapshot: any(entry["kind"] == "asset_image"
                                 and entry["status"] == "pending"
                                 and entry["asset_index"] == number
                                 for entry in snapshot["action_items"]))
        return [entry for entry in body["action_items"]
                if entry["kind"] == "asset_image"
                and entry["status"] == "pending"][0]

    resp = harness.client.post(
        f"/api/v1/sessions/{harness.session_id}"
        f"/action-items/{_card(1)['item_id']}/resolve",
        json={"decision": "abandon_asset"})
    assert resp.status_code == 202, resp.text
    second = _card(2)
    harness.readings.append(CLEAN)
    harness.submit_image(second, harness.upload(_png(91), "gen-lamp.png")["asset_id"])
    _pass_extras_gate(harness)

    _wait_for_stage2_and_card(harness)
    text = harness.artifact_text("injection-card.md")
    assert LAMP in text, "定稿的那一件要照常进卡"
    assert CAT not in text, "放弃的那一件不许出现在接线清单里"
    assert "本片用量：图 1 / 视频 0 / 音频 0，共 1 个文件" in text

    # 段内子集：阶段 2 之后才规划，等段表落盘再读（读盘，不读私有属性）。
    plan_path = harness.root / Path(harness.session_id) / "segments" / "plan.json"
    harness.wait_until(lambda _snapshot: plan_path.is_file())
    plans = json.loads(plan_path.read_text(encoding="utf-8"))
    names = [item["name"] for plan in plans
             for item in (plan.get("assets_in_segment") or {}).get("pictures", [])]
    assert names == [LAMP]


# ---------------------------------------------------------------------------
# 段级卡（能力在本票，接线在 #258）
# ---------------------------------------------------------------------------

class _StubRefJob:
    """段级卡写入口只需要 ``segment_asset_card``；#258 传的是真的 RefSegmentJob。"""

    def __init__(self, text: str) -> None:
        self.text = text
        self.positions: list[int] = []

    def segment_asset_card(self, position: int) -> str:
        self.positions.append(position)
        return self.text


def test_segment_card_writer_persists_and_registers_the_exact_text(harness):
    """写入口把**同一份**文本落盘、登记成 ``segment_injection_card``，content 可读。"""
    harness.create()
    text = "# 第 1 段接线卡\n\n| ref_image_0 | 橘猫 |\n"
    job = _StubRefJob(text)
    info = harness.client.app.state.job_runner._write_segment_injection_card(
        harness.session_id, 1, job, job_id="job-seg-card")

    assert job.positions == [1], "文本必须取自 segment_asset_card(position)"
    assert info is not None
    assert info.name == "segments/injection-card-01.md"
    assert info.kind == "segment_injection_card"
    path = (harness.root / Path(harness.session_id)
            / "segments" / "injection-card-01.md")
    assert path.read_text(encoding="utf-8") == text
    detail = harness.detail()
    assert any(item["name"] == "segments/injection-card-01.md"
               and item["kind"] == "segment_injection_card"
               for item in detail["artifacts"])

    resp = harness.client.get(
        f"/api/v1/artifacts/{harness.session_id}"
        "/segments/injection-card-01.md/content")
    assert resp.status_code == 200, resp.text
    assert resp.text == text


def test_segment_without_a_card_has_no_artifact(harness):
    """段循环没跑到时该段没有卡——不是空卡（空文本不落盘、不登记）。"""
    harness.create()
    runner = harness.client.app.state.job_runner
    assert runner._write_segment_injection_card(
        harness.session_id, 1, _StubRefJob(""), job_id="job-empty") is None
    assert not (harness.root / Path(harness.session_id)
                / "segments" / "injection-card-01.md").exists()
    assert [item for item in harness.detail()["artifacts"]
            if item["kind"] == "segment_injection_card"] == []


def test_both_cards_are_registered_by_the_single_table():
    """两种卡都走 ``artifact_spec``：文本形态；编号两位、目录不对就不算产物。"""
    card = artifact_spec("injection-card.md")
    assert card is not None and card.kind == "injection_card"
    assert card.media_type is None
    segment = artifact_spec("segments/injection-card-01.md")
    assert segment is not None and segment.kind == "segment_injection_card"
    assert segment.media_type is None
    assert artifact_spec("segments/injection-card-1.md") is None
    assert artifact_spec("segments/injection-card-001.md") is None
    assert artifact_spec("assets/injection-card-01.md") is None

