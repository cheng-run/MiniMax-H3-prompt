"""#368：工作台交帧图的尺寸回执（票面 Testing Decisions 缝 3）。

测点是最外层的工作台决议缝：交帧图后**待办回执里能读到**尺寸提示，且帧照常收下、
阶段 2 照常推进——提示不改变任何通过的结论。判据本身是 #365 的
``segment_validation.frame_canvas_warning_text``（三种结论已在
``tests/test_frame_canvas_hint.py`` 钉住），这里只测「它有没有被接上工作台」以及
「接上之后流程有没有被改变」。

期望画布钉成字面量（``aspect_flow.frame_canvas`` 打桩）：用例不随
``config/image.yaml`` 的 ``frame:`` 档漂。

#435 翻面（本棒 #438 分类修复）：工作台交帧纵切随 ``stage1_review`` 一卡
删除整体退役——``frame_submission`` 卡生产者只剩旧臂（``jobs.py``
``_decide``），统一两卡批完直接 ``completed``，不再有帧待办回执位。本文件
五条翻为墓碑面：两卡终点 completed + 零帧卡 + 无回执位（``frame_images``
不落键）。判据本体 ``frame_canvas_warning_text`` 的三种结论仍由
``tests/test_frame_canvas_hint.py`` 钉住，不在此重钉；回执面退役的物证是
「生产者缺席」——探针实测 FL2VA 两卡后零 ``frame_submission`` 条目。
"""
from __future__ import annotations

import io

import pytest
from PIL import Image

from minimax_h3_prompt.director import aspect_flow

from test_api_frame_submission import (
    _advance_to_gate,
    _events,
    _state,
    _upload,
    workbench_client,
)
# 复用同一条会话纵切的夹具。ruff 的 F811 会把「同名导入 + 函数参数」当成重复定义，
# 所以这里用 pytest 的按名取用口包一层，参数名换成本文件的 ``frame_session``。
from test_api_frame_submission import workbench as _workbench_session  # noqa: F401


@pytest.fixture
def frame_session(request):
    return request.getfixturevalue('_workbench_session')


EXPECTED = (640, 1280)


def _png_bytes(size: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _broken_png_bytes() -> bytes:
    """魔数对、内容坏：上传口只认魔数，读图判据才量得出「量不出来」。"""
    return b"\x89PNG\r\n\x1a\nnot-really-a-png"


@pytest.fixture
def frame_canvas(monkeypatch):
    monkeypatch.setattr(aspect_flow, "frame_canvas", lambda canvases=None: EXPECTED)
    return EXPECTED


def _to_frame_gate(client) -> tuple[str, dict]:
    """#435 翻面：旧「批审查卡 → 同步挂帧卡」helper 退役为终点取数件。

    同步决议已改异步 job；统一两卡批完直接 completed、零帧卡。本 helper
    收成「两卡批完取终点详情」供墓碑条复用——生产者缺席由每条断言钉死
    （终点 completed + 零帧卡 + 无 frame_images 键），不靠 helper 名义。
    返回 (session_id, 终点详情) 保持调用点签名不变。
    """
    from test_api_frame_submission import _approve_gates

    detail, review = _advance_to_gate(client, variant="FL2VA")
    session_id = detail["session_id"]
    _approve_gates(client, session_id, review)
    final = client.get(f"/api/v1/sessions/{session_id}").json()
    assert final["status"] == "completed", final
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])
    return session_id, final


def _assert_no_receipt_surface(final: dict) -> None:
    """墓碑面共用断言：两卡在册、零帧卡、终点 completed——回执位随帧卡退役。"""
    assert final["status"] == "completed"
    assert [entry["kind"] for entry in final["action_items"]] == [
        "mainstream_shot_review", "mainstream_prompt_review"]
    assert not any(entry["kind"] == "frame_submission"
                   for entry in final["action_items"])


def test_mismatch_lands_in_the_receipt_and_stage2_still_runs(frame_session, frame_canvas):
    """#435 翻面（墓碑）：尺寸不符回执位随帧卡退役。

    原断言钉「两张不符数值落进帧待办 reason 且阶段 2 照常完成」——帧卡无
    生产者后回执无处落。改钉：两卡批完 completed、零帧卡、``frame_images``
    不落键（上传动作保留，只证「素材存在」不触发任何入账/回执副作用）。
    """
    app, _model, root = frame_session
    with workbench_client(app) as client:
        session_id, _final = _to_frame_gate(client)
        _upload(client, session_id, "first.png", _png_bytes((320, 240)))
        _upload(client, session_id, "last.png", _png_bytes((641, 1281)))

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    _assert_no_receipt_surface(final)
    assert "frame_images" not in _state(root, session_id)["stage_state"]


def test_matching_sizes_keep_the_receipt_quiet(frame_session, frame_canvas):
    """#435 翻面（墓碑）：相符静默面随回执位退役；改钉终点同口径。

    原断言钉「相符时 reason 为空」——无帧卡即无 reason 位。改钉两卡
    completed + 零帧卡（任何尺寸组合都不产生回执条目）。
    """
    app, _model, root = frame_session
    with workbench_client(app) as client:
        session_id, _final = _to_frame_gate(client)
        _upload(client, session_id, "first.png", _png_bytes(EXPECTED))

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    _assert_no_receipt_surface(final)
    assert "frame_images" not in _state(root, session_id)["stage_state"]


def test_unreadable_image_is_measured_not_mismatched(frame_session, frame_canvas):
    """#435 翻面（墓碑）：量不出面随回执位退役。

    原断言钉「坏图回执写量不出、不写不符」——没有回执位后该区分无处落。
    改钉：坏图上传后终点仍 completed + 零帧卡（坏图不再进任何回执路径，
    上传面本身只验魔数，与旧口径一致）。
    """
    app, _model, root = frame_session
    with workbench_client(app) as client:
        session_id, _final = _to_frame_gate(client)
        _upload(client, session_id, "first.png", _broken_png_bytes())

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    _assert_no_receipt_surface(final)
    assert "frame_images" not in _state(root, session_id)["stage_state"]


def test_each_frame_gets_its_own_line(frame_session, frame_canvas):
    """#435 翻面（墓碑）：逐帧点名面随回执位退役。

    原断言钉「只提不符帧、点名首帧」——无多行回执后逐帧区分无处落。
    保留部分：``_frame_submission`` 交接键不落（阶段状态无此键），与终点
    墓碑面同钉（防交接语义悄悄复活）。
    """
    app, _model, root = frame_session
    with workbench_client(app) as client:
        session_id, _final = _to_frame_gate(client)
        _upload(client, session_id, "first.png", _png_bytes((320, 240)))
        _upload(client, session_id, "last.png", _png_bytes(EXPECTED))

        final = client.get(f"/api/v1/sessions/{session_id}").json()

    _assert_no_receipt_surface(final)
    assert "_frame_submission" not in _state(root, session_id)["stage_state"]


def test_hint_rides_the_resolve_event_too(frame_session, frame_canvas):
    """#435 翻面（墓碑）：决议事件回执字段随帧卡退役。

    原断言钉「回执 reason 随 action_item.resolved 事件落盘」——帧卡无
    决议事件后无处落。改钉：事件流仍闭合（类型 ⊆ EVENT_TYPES）且两张
    决议 payload 只带 approve（不带 reason/frames）——强度：事件闭合面
    与「无回执字段」面同钉。
    """
    app, _model, root = frame_session
    with workbench_client(app) as client:
        session_id, _final = _to_frame_gate(client)
        _upload(client, session_id, "first.png", _png_bytes((320, 240)))

    resolved = [event for event in _events(root, session_id)
                if event["type"] == "action_item.resolved"]
    assert len(resolved) == 2
    for event in resolved:
        assert event["payload"]["decision"] == "approve"
        assert "reason" not in event["payload"]
        assert "frames" not in event["payload"]
    from minimax_h3_prompt.workbench_store import EVENT_TYPES

    assert {event["type"] for event in _events(root, session_id)} <= set(EVENT_TYPES)
