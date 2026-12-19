"""#455 无冒号 Markdown 节头与存量逐镜词锁定自愈回归。

2026-12-19 真实会话（卜算子…-52a9cc0c/GEN001）第 9 镜写成
``## integrated_multimodal_description``（无冒号），共享节头正则只认冒号：
``film_lock._section_span`` 返回 None → ``apply_film_lock`` 静默不注入 →
逐镜词缺锁定句、``resolve_entry_shape`` 误判 ``shot``，词终审被 identity_break 拦死。
本文件钉三件事：
1. 三处共享口径（``_find_sections`` / ``film_lock._section_span`` /
   ``qc_gates.resolve_entry_shape``）都认无冒号 Markdown 标题，注入全量锁定句且幂等；
2. 存量会话在词终审复算（approve）与定向返工（revise）入口都会重走
   ``apply_film_lock`` 并把修复后的逐镜词写回 state 与 ``shots/shot-NN.md``；
3. 逐镜写词提示词与只读卡文案统一多对象指代口径（避免“对面碗不端起”又写
   “both bowls rise”的自相矛盾）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from minimax_h3_prompt import film_lock, qc_gates
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.film_lock import FilmLockCard, apply_film_lock, render_readonly_block
from minimax_h3_prompt.session_store import SESSION_FILENAME
from minimax_h3_prompt.tools.h3_validator import BASE_SECTIONS, _find_sections
from workbench_client import workbench_client

ENV = "MINIMAX_FAKE_PIPELINE"
RUNTIME = SimpleNamespace(common_sense_qa=False, max_qa_iterations=0)

# 真实会话 52a9cc0c/GEN001 stage_state.film_lock.appearance（14 条，逐字）。
APPEARANCE = (
    "The woman keeps a plain low bun tied with a plain hemp ribbon and a single wooden hairpin fixed on the right side.",
    "She wears a moon-white cross-collar short jacket over a blue-grey ankle-length skirt, with a plain cloth belt and no pattern, embroidery, or jewelry.",
    "Her sleeves stay slightly narrowed and expose her wrists throughout the film.",
    "The plain coarse-hemp token stays folded inside her sleeve until it is released into the river; it is a cold grey-white hand-stitched square with fold creases and no writing, and it never reappears afterward.",
    "The two coarse pottery bowls at the river head stay in their fixed positions: the opposite bowl is empty before the shared-drinking scene, then stays filled with water and is never lifted or drunk from.",
    "All three coarse pottery bowls, two at the river head and one at the river tail, share the same open flared shape, curved body, foot ring, matte grey-brown clay, and no decoration or text.",
    "The man keeps a dark ink-blue hemp cloth wrapped around his bun and a dark ink-blue cross-collar long gown with sleeves that expose his wrists.",
    "The man appears only as an indistinct silhouette, side figure, or distant window contour, with his face never clearly readable; he never shares one scene space with the woman.",
    "The far-bank wooden lattice window at the river tail stays dark and unlit, and the distant sails stay low-contrast and never approach the bank.",
    "The wooden house lamp stays on the inner windowsill beside the door, is lit only in the time-folding lamp beat, and remains unlit in all later scenes.",
    "The river water always flows downstream toward the east and never reverses direction.",
    "The skirt hem stays ankle length and never trails; the plain cloth shoes and hem keep faint water stains from the riverside steps onward.",
    "Warm tones appear only as the single lamp flame, the held bowls' one shared muted warm rim highlight in the shared-drinking scene, and the single hand accent when the token is released; all other surfaces stay low-saturation and cool-neutral.",
    "No visible text appears on clothing, props, architecture, or water surfaces.",
)

# 真实第 9 镜形态：无冒号 Markdown 三节头；模型把锁定句 0 改写成了 “She keeps …”。
STALE_SHOT9 = (
    "## integrated_multimodal_description\n\n"
    "[Shot 9] At 00:00.000, a medium close-up on the woman seated on the riverside "
    "stone steps at the river head in dusk haze. She keeps a plain low bun tied with "
    "a plain hemp ribbon and a single wooden hairpin fixed on the right side. "
    "Then she raises her head and the camera pushes in slowly toward her face.\n\n"
    "## overall_soundscape\n\n"
    "Steady river water moving over gravel and stone, close and continuous.\n\n"
    "## non_diegetic_music\n\n"
    "N/A\n"
)

TABLE9 = (
    "[Shot 9] At 00:00.000, a medium close-up of the woman on the riverside stone "
    "steps as she raises her head.\n"
)


def _card() -> FilmLockCard:
    return FilmLockCard(appearance=APPEARANCE)


# ---------------------------------------------------------------------------
# 单位回归：共享口径认无冒号标题、注入全量锁定句、POST 放行
# ---------------------------------------------------------------------------

def test_markdown_heading_without_colon_is_recognized_by_shared_parser():
    sections = _find_sections(STALE_SHOT9, list(BASE_SECTIONS))
    assert set(sections) == set(BASE_SECTIONS)
    visual, _line = sections["integrated_multimodal_description"]
    assert "She keeps a plain low bun" in visual
    span = film_lock._section_span(STALE_SHOT9, "integrated_multimodal_description")
    assert span is not None
    section = STALE_SHOT9[span[0]:span[1]]
    assert "overall_soundscape" not in section
    assert qc_gates.resolve_entry_shape(STALE_SHOT9) == "base_segment"


def test_stale_shot9_lock_injection_is_complete_idempotent_and_passes_post():
    out = apply_film_lock(STALE_SHOT9, _card(), route="base", segment_index=8)
    for clause in APPEARANCE:
        assert clause in out, f"第 9 镜仍缺锁定句：{clause}"
    # 写词器改写的 “She keeps …” 不能替代逐字锁句；锁句必须在画面描述节内。
    scope = qc_gates._base_segment_lock_scope(out)
    for clause in APPEARANCE:
        assert clause in scope
    # 幂等：重审/返工多次重走注入不叠第二份。
    assert apply_film_lock(out, _card(), route="base", segment_index=8) == out
    assert all(out.count(clause) == 1 for clause in APPEARANCE)

    report = qc_gates.evaluate_post(
        TABLE9, [{"number": 9, "prompt": out}],
        lock_clauses=APPEARANCE,
        entry_shape="base_segment", segment_duration_s=6.0)
    identity = [i for i in report.issues if i.code == "identity_break"]
    assert identity == [], identity


def test_prompt_and_readonly_block_agree_on_collective_reference_and_verbatim_quote():
    from minimax_h3_prompt.agents import load_role_prompt

    prompt = load_role_prompt("per_shot_writer")
    for needle in ("the two bowls", "both", "never lifted", "逐字"):
        assert needle in prompt, f"逐镜写词提示词缺多对象指代约束关键句：{needle}"
    block = render_readonly_block(FilmLockCard(appearance=(APPEARANCE[0],)))
    assert "只读" in block
    assert "不要在正文里重写" not in block
    assert "逐字照抄" in block


# ---------------------------------------------------------------------------
# 工作台闭环（桩管线，真实 API/落盘路径）：存量会话自愈
# ---------------------------------------------------------------------------

def _wait_job(client, session_id: str, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/v1/sessions/{session_id}/jobs/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job_id}")


def _create_session(client) -> str:
    resp = client.post("/api/v1/sessions", json={
        "mode": "base", "variant": "T2VA", "duration": 4.0,
        "style": "写实", "language": "Chinese", "plot": "雨夜旧信",
    })
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


def _pending(client, session_id: str, kind: str) -> dict:
    detail = client.get(f"/api/v1/sessions/{session_id}").json()
    pending = [i for i in detail["action_items"]
               if i["kind"] == kind and i["status"] == "pending"]
    assert len(pending) == 1, detail
    return pending[0]


def _advance_to_prompt_review(client, session_id: str) -> None:
    started = client.post(f"/api/v1/sessions/{session_id}/jobs")
    assert started.status_code == 202, started.text
    _wait_job(client, session_id, started.json()["job_id"])
    first = _pending(client, session_id, "mainstream_shot_review")
    resp = client.post(
        f"/api/v1/sessions/{session_id}/action-items/{first['item_id']}/resolve",
        json={"decision": "approve"})
    assert resp.status_code == 202, resp.text
    _wait_job(client, session_id, resp.json()["job_id"])
    assert _pending(client, session_id, "mainstream_prompt_review")


def _make_stale_lock_session(root: Path, session_id: str) -> None:
    """把已达词终审的会话改成真实第 9 镜形态：无冒号节头 + 缺锁定句。"""
    state_path = root / session_id / SESSION_FILENAME
    data = json.loads(state_path.read_text(encoding="utf-8"))
    stage = data["stage_state"]
    stage["film_lock"] = {
        "music_intent": "", "exclusions": [],
        "appearance": list(APPEARANCE), "defects": []}
    rows = list(stage.get("per_shot_prompts") or [])
    first = next(r for r in rows if int(r.get("number") or 0) == 1)
    first["prompt"] = STALE_SHOT9
    # 第二镜保留冒号节头，但同样缺锁句——验证存量修复对两类节头都生效。
    state_path.write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    artifact = root / session_id / "shots" / "shot-01.md"
    artifact.write_text(STALE_SHOT9.strip() + "\n", encoding="utf-8")


def test_prompt_review_approve_repairs_stale_locks_on_disk_and_artifact(
        tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create_session(client)
        _advance_to_prompt_review(client, session_id)
        _make_stale_lock_session(root, session_id)
        item = _pending(client, session_id, "mainstream_prompt_review")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "approve"})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        artifact = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text

    assert detail["status"] == "completed", detail
    disk = json.loads(
        (root / session_id / SESSION_FILENAME).read_text(encoding="utf-8"))
    row = next(r for r in disk["stage_state"]["per_shot_prompts"]
               if int(r["number"]) == 1)
    for clause in APPEARANCE:
        assert clause in row["prompt"], f"state 里第 1 镜仍缺锁定句：{clause}"
        assert clause in artifact, f"产物仍缺锁定句：{clause}"
    assert "## integrated_multimodal_description" in row["prompt"]
    assert "## integrated_multimodal_description" in artifact


def test_prompt_review_revise_repairs_untouched_stale_shot_and_rewrites_artifact(
        tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, "1")
    root = tmp_path / "sessions"
    app = create_app(sessions_root=root, runtime_config=RUNTIME)
    with workbench_client(app) as client:
        session_id = _create_session(client)
        _advance_to_prompt_review(client, session_id)
        _make_stale_lock_session(root, session_id)
        item = _pending(client, session_id, "mainstream_prompt_review")
        resp = client.post(
            f"/api/v1/sessions/{session_id}/action-items/{item['item_id']}/resolve",
            json={"decision": "revise",
                  "revisions": [{"layer": "frame",
                                 "text": "第 2 镜：伞收慢一点"}]})
        assert resp.status_code == 202, resp.text
        _wait_job(client, session_id, resp.json()["job_id"])
        artifact_one = client.get(
            f"/api/v1/artifacts/{session_id}/shots/shot-01.md/content").text

    disk = json.loads(
        (root / session_id / SESSION_FILENAME).read_text(encoding="utf-8"))
    rows = {int(r["number"]): r["prompt"]
            for r in disk["stage_state"]["per_shot_prompts"]}
    for clause in APPEARANCE:
        assert clause in rows[1]
        assert clause in rows[2]
        assert clause in artifact_one
    assert "伞收慢一点" in rows[2]
    assert "伞收慢一点" not in rows[1]
