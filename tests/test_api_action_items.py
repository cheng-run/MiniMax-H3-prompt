"""D2-5（#219）：人工待办决议与修订回路的对外面（D2-AC6 / AC15）。

三件事在这里被钉住：**决议驱动真实阶段 2**、**修订跨轮累积并产生新待办**、
**同一 Idempotency-Key 不重复重跑**。错误面按 spec §7 的稳定错误码分类。
模型桩仍走 ``workbench_deterministic``——图、节点、步骤机都是真的，只换模型回复。
"""
from __future__ import annotations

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
from minimax_h3_prompt.workbench_store import EVENTS_FILENAME
from workbench_client import workbench_client
from workbench_deterministic import DEFAULT_REPLIES, DeterministicChatModel

# 阶段 2 也要跑：``max_qa_iterations=0`` 关掉质检精修轮，只验组装与落盘。
RUNTIME = SimpleNamespace(
    common_sense_qa=False, max_qa_iterations=0)

# I2VA 的关键帧回复必须是合法 bundle：节点解析失败会走「转 JSON」重试并最终抛错。
# 主题「雨夜旧信」不命中地点词表，因此 scene_anchor 只需自洽。
FRAME_BUNDLE = {
    "prompt_node_id": "187",
    "scene_anchor": "雨夜老城街口，霓虹灯在积水里反光",
    "continuity_constraints": ["人物服装与道具在画面内保持一致"],
    "first": {
        "positive_prompt": (
            "雨夜老城街口，一位撑黑伞的成年女性身穿米色风衣走过积水，"
            "霓虹灯反光，中景，冷蓝主调"),
        "composition": "中景，人物居中偏左",
        "lighting": "冷蓝霓虹侧逆光",
    },
}


def _brief_body(plot: str = "雨夜旧信", variant: str = "I2VA") -> dict:
    return {
        "mode": "base",
        "variant": variant,
        "duration": 4.0,
        "style": "写实",
        "language": "Chinese",
        "plot": plot,
    }


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    """临时会话根 + 确定性桩模型；节点落盘也改到临时目录，不碰仓库 output/。"""
    monkeypatch.setattr(pipeline.stage_saver, "base", tmp_path / "stages")
    model = DeterministicChatModel(replies={
        **DEFAULT_REPLIES,
        "frame_prompt_engineer": json.dumps(FRAME_BUNDLE, ensure_ascii=False),
    })
    monkeypatch.setattr(model_factory, "build_chat_model", lambda: model)
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    return app, model, root


def _create_session(client: TestClient, **kwargs) -> dict:
    resp = client.post("/api/v1/sessions", json=_brief_body(**kwargs))
    assert resp.status_code == 201, resp.text
    return resp.json()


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
    """建会话并推进到人工闸门，返回 ``(会话详情, 唯一那条待办)``。

    #435 翻面：闸门是统一链两卡（镜头审 ``mainstream_shot_review`` ＋ 词终审
    ``mainstream_prompt_review``），第一卡即镜头审——推进件停点不变（唯一
    pending），断言面按现行卡名钉（旧单卡 ``stage1_review`` 已删）。
    """
    session = _create_session(client, **kwargs)
    resp = client.post(f"/api/v1/sessions/{session['session_id']}/jobs")
    assert resp.status_code == 202, resp.text
    _wait_job(client, session["session_id"], resp.json()["job_id"])
    detail = client.get(f"/api/v1/sessions/{session['session_id']}").json()
    assert detail["status"] == "awaiting_human"
    pending = [item for item in detail["action_items"] if item["status"] == "pending"]
    assert len(pending) == 1
    return detail, pending[0]


def _approve_all_gates(client: TestClient, session_id: str) -> dict:
    """统一链两卡逐张批准（#435 翻面共用推进件）。

    镜头审 approve 后会话停在词终审卡（``mainstream_prompt_review``），再批
    一张才进收尾（base 直达 completed / 导演台转图外阶段 2）。按 pending
    种类逐张批、不硬编轮数，语义强度与旧「一卡 approve 直达」等价。
    """
    for _round in range(4):
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        pending = [item for item in detail["action_items"]
                   if item["status"] == "pending"
                   and item["kind"] in ("mainstream_shot_review",
                                        "mainstream_prompt_review")]
        if not pending:
            return detail
        started = _resolve(client, session_id, pending[0]["item_id"],
                           {"decision": "approve"})
        assert started.status_code == 202, started.text
        if started.json() is not None:
            _wait_job(client, session_id, started.json()["job_id"])
    raise AssertionError(
        f"统一链两卡四轮还没批完：{client.get(f'/api/v1/sessions/{session_id}').json()['action_items']}")


def _resolve(client: TestClient, session_id: str, item_id: str, body: dict,
             headers: dict[str, str] | None = None):
    return client.post(
        f"/api/v1/sessions/{session_id}/action-items/{item_id}/resolve",
        json=body, headers=headers or {})


def _events(root: Path, session_id: str) -> list[dict]:
    path = root / Path(session_id) / EVENTS_FILENAME
    return [json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _state(root: Path, session_id: str) -> dict:
    path = root / Path(session_id) / SESSION_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 待办列表
# ---------------------------------------------------------------------------

def test_action_items_lists_the_pending_review(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)

        resp = client.get(
            f"/api/v1/sessions/{detail['session_id']}/action-items")

    assert resp.status_code == 200
    assert resp.json() == [item]
    # #435 翻面：统一链第一卡是镜头审（旧单卡 stage1_review 已删）。
    assert item["kind"] == "mainstream_shot_review"
    assert item["status"] == "pending"
    assert item["decision"] is None


def test_action_items_of_an_unknown_session_is_problem_404(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        resp = client.get("/api/v1/sessions/不存在/GEN001/action-items")

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "session_not_found"


# ---------------------------------------------------------------------------
# approve：进入阶段 2 直到 completed（D2-AC6 后半）
# ---------------------------------------------------------------------------

def test_resolve_approve_runs_stage2_to_completed(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]

        # #435 翻面：镜头审 approve 后落词终审卡，两卡都批才进收尾 completed
        # （旧单卡「一卡 approve 直达」已删）。先量第一卡决议面，再批第二卡。
        started = _resolve(client, session_id, item["item_id"], {"decision": "approve"})
        assert started.status_code == 202, started.text
        job = started.json()
        assert job["status"] == "running"
        done = _wait_job(client, session_id, job["job_id"])
        assert done["status"] == "succeeded"

        mid = client.get(f"/api/v1/sessions/{session_id}").json()
        assert mid["status"] == "awaiting_human"
        second = [entry for entry in mid["action_items"]
                  if entry["status"] == "pending"][0]
        assert second["kind"] == "mainstream_prompt_review"
        started2 = _resolve(client, session_id, second["item_id"],
                            {"decision": "approve"})
        assert started2.status_code == 202, started2.text
        done2 = _wait_job(client, session_id, started2.json()["job_id"])
        assert done2["status"] == "succeeded"

        final = client.get(f"/api/v1/sessions/{session_id}").json()
        assert final["status"] == "completed"
        # #419 翻面：I2VA 已纳入帧提交链（``FRAME_CHAIN_VARIANTS``），不再降级
        # T2VA——旧「无首尾帧自动降级」断言随扩面翻为「变体保持 I2VA」。
        assert final["brief"]["variant"] == "I2VA"
        state = _state(root, session_id)
        assert not state.get("variant_downgraded")
        assert state["status"] == "completed"

        # #410 后工作台收尾是纯编排落盘（无整片、无段写词）：4s 短片在
        # approve 后直接 completed，交付物就是阶段 1 既有产物（分镜表/剧本/
        # 首帧词），段规划只在长片（>10s）接管。整片/short 底本名都是墓碑。
        gen_dir = root / Path(session_id)
        assert not (gen_dir / "video-prompt.md").exists(), \
            "已删整片底本又落盘了（#410 墓碑）"
        assert not (gen_dir / "video-prompt-short.md").exists(), \
            "向导短片底本借道进了工作台收尾（两条链的交付面必须分开）"
        assert (gen_dir / "shot-table.md").read_text(encoding="utf-8").strip(), \
            "阶段 1 产物丢了——收尾的交接面断了"

        resolved = [entry for entry in final["action_items"]
                    if entry["item_id"] == item["item_id"]][0]
        assert resolved["status"] == "resolved"
        assert resolved["decision"] == "approve"

        # 收尾取材是确定性拼装（#410）：不再起整片 LLM 节点——「unknown」
        # 角色计数钉的是已删的整片组装调用面，翻钉反面：组装角色不该出现。
        assert "prompt_engineer" not in model.calls, \
            "已删的整片组装角色又被调用了（#410 墓碑）"

        types = [event["type"] for event in _events(root, session_id)]
        # #435 两卡：阶段 1 一次、镜头审续段一次、词终审收尾一次
        # （``mainstream_continue`` 起两个后台 job），job.started 共 3 次。
        assert types.count("job.started") == 3
        assert "job.progress" in types
        assert "action_item.resolved" in types
        succeeded = [event for event in _events(root, session_id)
                     if event["type"] == "job.succeeded"][-1]
        assert succeeded["payload"]["next"] == "completed"


def test_stage2_no_longer_writes_the_summary_trio(workbench, monkeypatch):
    """摘要三件套已随整片出口删除（#410）：approve 直达 completed，不再产摘要。

    原两条用例（``test_stage2_writes_the_summary_artifacts_beside_the_prompt``
    与 ``test_stage2_survives_a_summary_failure``）钉的是整片三件套的落盘；
    出口删除后收尾确定性拼装短片底本落 video-prompt-short.md，摘要生产面
    （``summary.summarize_prompt_zh``）在收尾路径上已无调用方——保留一条
    墓碑面：三件套文件名绝不出现，摘要桩不被调用。
    """
    from minimax_h3_prompt import summary as summary_module

    app, _model, _root = workbench
    calls: list[str] = []
    monkeypatch.setattr(
        summary_module, "summarize_prompt_zh",
        lambda prompt, _llm: calls.append(prompt))

    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]
        # #435 翻面：两卡都批才 completed（镜像 approve 用例同口径）。
        _approve_all_gates(client, session_id)

        final = client.get(f"/api/v1/sessions/{session_id}").json()
        names = {entry["name"] for entry in final["artifacts"]}

    assert final["status"] == "completed"
    assert not calls, "摘要生产面又被收尾调用了——已删三件套借道回生产面"
    assert not (names & {"summary-zh.md", "summary-zh.json"}), \
        "摘要文件又登记进产物了（#410 墓碑）"
    assert not (names & {"video-prompt.md", "video-prompt-short.md"}), \
        "已删整片/short 底本又登记进产物了（#410 墓碑）"


def test_resolve_on_a_session_not_awaiting_human_is_conflict(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        session = _create_session(client)

        resp = _resolve(client, session["session_id"], "whatever",
                        {"decision": "approve"})

    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "action_item_pending"


def test_resolve_unknown_item_is_problem_404(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, _item = _advance_to_gate(client)

        resp = _resolve(client, detail["session_id"], "nope", {"decision": "approve"})

    assert resp.status_code == 404
    assert resp.json()["code"] == "action_item_not_found"


def test_resolve_item_of_another_session_is_problem_404(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        _first, foreign = _advance_to_gate(client)
        second, _item = _advance_to_gate(client, plot="另一个主题")

        resp = _resolve(client, second["session_id"], foreign["item_id"],
                        {"decision": "approve"})

    assert resp.status_code == 404
    assert resp.json()["code"] == "action_item_not_found"


def test_resolving_an_already_resolved_item_is_conflict(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]
        # 走 revise：会话跑完会回到同一个闸门，旧待办保持已决议——这正是「拿旧 id
        # 再提交一次」真正会发生的场景（approve 之后会话已完成，先撞状态闸门）。
        started = _resolve(client, session_id, item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "画面", "text": "把雨改成雪"}],
        })
        _wait_job(client, session_id, started.json()["job_id"])

        again = _resolve(client, session_id, item["item_id"], {"decision": "approve"})

    assert again.status_code == 409
    assert again.json()["code"] == "action_item_resolved"


# ---------------------------------------------------------------------------
# revise：旧项 resolved、新项 pending、修订累积（D2-AC6 前半）
# ---------------------------------------------------------------------------

def test_resolve_revise_creates_a_new_pending_item(workbench):
    app, model, root = workbench
    model.replies["frame_prompt_engineer"] = json.dumps(FRAME_BUNDLE, ensure_ascii=False)
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]

        # 中文层名（spec §7 的写法）也要被接受并归一。
        started = _resolve(client, session_id, item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "画面", "text": "把雨改成雪"}],
        })

        assert started.status_code == 202, started.text
        done = _wait_job(client, session_id, started.json()["job_id"])
        assert done["status"] == "succeeded"

        final = client.get(f"/api/v1/sessions/{session_id}").json()
        assert final["status"] == "awaiting_human"
        old = [entry for entry in final["action_items"]
               if entry["item_id"] == item["item_id"]][0]
        assert old["status"] == "resolved"
        assert old["decision"] == "revise"
        pending = [entry for entry in final["action_items"]
                   if entry["status"] == "pending"]
        assert len(pending) == 1
        assert pending[0]["item_id"] != item["item_id"]
        # #450 翻面：镜头审普通 revise 只改镜头表条目并复算 PRE 门，仍挂回
        # 镜头表审卡——逐镜写词与词终审卡不得提前发生（#435 曾把这里翻成
        # 词终审卡，但那样会跳过「改完镜头表再看一眼」）；修订累积量仍从
        # 决议事件载荷读（统一链 revise 走定向台账不写整片 ``user_revisions``
        # 清单，见 ``jobs.py`` 排除款），语义强度不变（仍钉归一后的层名与文本）。
        assert pending[0]["kind"] == "mainstream_shot_review"

        events = _events(root, session_id)
        created = [event["payload"]["item_id"] for event in events
                   if event["type"] == "action_item.created"]
        assert created == [item["item_id"], pending[0]["item_id"]]
        resolutions = [event for event in events
                       if event["type"] == "action_item.resolved"]
        assert resolutions[-1]["payload"] == {
            "item_id": item["item_id"], "decision": "revise",
            # D4 起决议事件带着当时的修订载荷：快照落后时要靠它补回历史。
            "revisions": [{"layer": "frame", "text": "把雨改成雪"}]}
        succeeded = [event for event in events
                     if event["type"] == "job.succeeded"][-1]
        assert succeeded["payload"]["next"] == "awaiting_human"


def test_resolved_item_echoes_the_revisions_it_was_resolved_with(workbench):
    """D4 spec §7：决议时收到什么回显什么——层次按内部四档归一，顺序按提交顺序。

    历史从**待办列表**重建，不 dump ``user_revisions``：本用例只读详情里的待办，
    不碰 state。
    """
    app, _model, root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]

        started = _resolve(client, session_id, item["item_id"], {
            "decision": "revise",
            "revisions": [
                {"layer": "画面", "text": "把雨改成雪"},
                {"layer": "人物设定", "text": "改成短发，穿深色外套"},
            ],
        })
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    resolved = [entry for entry in final["action_items"]
                if entry["item_id"] == item["item_id"]][0]
    assert resolved["revisions"] == [
        {"layer": "frame", "text": "把雨改成雪"},
        {"layer": "character", "text": "改成短发，穿深色外套"},
    ]
    pending = [entry for entry in final["action_items"]
               if entry["status"] == "pending"][0]
    assert pending["revisions"] == []


def test_revisions_survive_snapshot_replay_from_the_event_log(workbench):
    """快照落后事件流时，修订历史由事件重放补回——不在快照里也不丢。"""
    app, _model, root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]
        started = _resolve(client, session_id, item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "剧情", "text": "改成雨夜重逢"}],
        })
        _wait_job(client, session_id, started.json()["job_id"])

        # 手工制造「事件已写、快照没跟上」：抹掉快照里的修订，把尾号退到决议事件之前。
        snapshot = _state(root, session_id)
        resolved_event = [event for event in _events(root, session_id)
                          if event["type"] == "action_item.resolved"][-1]
        snapshot["last_event_seq"] = resolved_event["seq"] - 1
        for entry in snapshot["action_items"]:
            entry.pop("revisions", None)
        (root / Path(session_id) / SESSION_FILENAME).write_text(
            json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")

        replayed = client.get(f"/api/v1/sessions/{session_id}").json()

    target = [entry for entry in replayed["action_items"]
              if entry["item_id"] == item["item_id"]][0]
    assert target["revisions"] == [{"layer": "story", "text": "改成雨夜重逢"}]


def test_stage_state_never_crosses_the_api_boundary(workbench):
    """D4 spec §7 的裁定：可审的是产物与待办，``stage_state`` 不是 API。"""
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, _item = _advance_to_gate(client)
        session_id = detail["session_id"]
        listed = client.get(f"/api/v1/sessions/{session_id}/action-items").json()

    assert "stage_state" not in detail
    assert all("stage_state" not in entry for entry in listed)


def test_resolve_revise_setting_layer_reruns_that_layer_and_marks_applied(workbench):
    app, model, root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]
        before = model.calls.count("character_designer")

        started = _resolve(client, session_id, item["item_id"], {
            "decision": "revise",
            # 向导屏幕上的标签也要认（与 spec §7 的中文别名同一张归一表）。
            "revisions": [{"layer": "人物设定", "text": "改成短发，穿深色外套"}],
        })
        assert started.status_code == 202, started.text
        _wait_job(client, session_id, started.json()["job_id"])

        # #450 翻面：镜头表审普通 revise 只重写镜头表条目（走 ``storyboard``
        # 角色，未点名镜号时整表逐镜重写），不提前写逐镜词（那是词终审
        # revise 的语义），也不按设定层截断重跑——人物设计师计数不变。
        # 本条钉现行面：镜头表重写被实际调用、``per_shot_writer`` 不触发，
        # 会话仍回到镜头表审卡；旧「applied」标记面随整片清单退役（统一链
        # 意见走定向台账，见 jobs.py 排除款）。
        assert model.calls.count("character_designer") == before
        assert model.calls.count("storyboard") >= 1
        assert model.calls.count("per_shot_writer") == 0
        final = client.get(
            f"/api/v1/sessions/{session_id}").json()
        assert final["status"] == "awaiting_human"
        pending = [entry for entry in final["action_items"]
                   if entry["status"] == "pending"]
        assert len(pending) == 1
        assert pending[0]["kind"] == "mainstream_shot_review"


def test_revisions_accumulate_across_rounds(workbench):
    app, _model, root = workbench
    with workbench_client(app) as client:
        detail, first_item = _advance_to_gate(client)
        session_id = detail["session_id"]

        first = _resolve(client, session_id, first_item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "画面", "text": "把伞换成红色"}],
        })
        _wait_job(client, session_id, first.json()["job_id"])
        second_item = [entry for entry in client.get(
            f"/api/v1/sessions/{session_id}").json()["action_items"]
            if entry["status"] == "pending"][0]

        second = _resolve(client, session_id, second_item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "只改画面", "text": "把雨改成雪"}],
        })
        _wait_job(client, session_id, second.json()["job_id"])

        # #435 翻面：统一链两卡跨轮累积量在决议事件载荷（整片 user_revisions
        # 清单已退役，意见走定向台账，见 jobs.py 3396-3404 排除款）——两轮
        # 决议事件各带一轮修订，累积语义按事件序钉（旧 state 清单键已删）。
        events = _events(root, session_id)
        resolutions = [event["payload"] for event in events
                       if event["type"] == "action_item.resolved"]
        texts = [entry["text"] for payload in resolutions
                 for entry in payload.get("revisions") or []]
        assert texts == ["把伞换成红色", "把雨改成雪"]


# ---------------------------------------------------------------------------
# 幂等（D2-AC4 的同一条纪律）
# ---------------------------------------------------------------------------

def test_same_idempotency_key_replays_the_first_resolve_without_rerunning(workbench):
    """同一 Idempotency-Key 第二次决议回放首次 job、不重跑收尾（D2-AC15）。

    原用例把闸门挂在整片组装的模型调用上（``unknown`` 角色）——组装已随
    #410 删除，approve 收尾是零模型调用的编排。窗口改用 job 本身的在跑态：
    第一次 approve 返回 202 后等 job 进入 running，第二次同 key 决议须回放
    同一 job_id 且不新起 job（jobs 表计数不变）；这条判据不依赖模型调用面。
    """
    app, model, _root = workbench
    headers = {"Idempotency-Key": "resolve-approve-1"}
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)
        session_id = detail["session_id"]

        first = _resolve(client, session_id, item["item_id"],
                         {"decision": "approve"}, headers)
        assert first.status_code == 202, first.text
        first_job_id = first.json()["job_id"]

        second = _resolve(client, session_id, item["item_id"],
                          {"decision": "approve"}, headers)

        assert second.status_code == 202
        assert second.headers["idempotency-replayed"] == "true"
        assert second.json()["job_id"] == first_job_id
        _wait_job(client, session_id, first_job_id)

        final = client.get(f"/api/v1/sessions/{session_id}").json()
        # 收尾只起一次 job：详情里 stage2 类 job 不超过两次（阶段 1 一次 + 收尾一次）。
        kinds = [entry.get("kind") for entry in final.get("jobs") or []]
        assert kinds.count("stage2") <= 1, f"同 key 决议重跑了收尾：{kinds}"
        # #435 翻面：第一卡（镜头审）approve 后会话停词终审卡、不 completed；
        # 幂等回放钉的是「同 key 不重跑第一卡 job」，第二卡另行批准后才 completed。
        assert final["status"] == "awaiting_human"
        _approve_all_gates(client, session_id)
        assert client.get(
            f"/api/v1/sessions/{session_id}").json()["status"] == "completed"


# ---------------------------------------------------------------------------
# 请求校验与契约
# ---------------------------------------------------------------------------

def test_revise_without_revisions_is_rejected(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)

        resp = _resolve(client, detail["session_id"], item["item_id"],
                        {"decision": "revise", "revisions": []})

    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("application/problem+json")


def test_unknown_layer_is_rejected(workbench):
    app, _model, _root = workbench
    with workbench_client(app) as client:
        detail, item = _advance_to_gate(client)

        resp = _resolve(client, detail["session_id"], item["item_id"], {
            "decision": "revise",
            "revisions": [{"layer": "调色", "text": "整体调暖"}],
        })

    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("application/problem+json")


def test_contract_declares_action_item_endpoints(workbench):
    app, _model, _root = workbench
    paths = app.openapi()["paths"]

    assert "get" in paths["/api/v1/sessions/{session_id}/action-items"]
    assert "post" in paths[
        "/api/v1/sessions/{session_id}/action-items/{item_id}/resolve"]
