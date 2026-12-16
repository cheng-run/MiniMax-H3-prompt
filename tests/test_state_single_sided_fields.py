"""状态里的单边字段：删掉的要有会变红的证明，剩下的行为不许丢（#334）。

#334 删掉三处「看着有用其实没有」的字段：

- ``qa_issues``：只有读者没有写者——自首个提交起就没人写过它，两处读者拿到的永远是空；
- ``shot_duration_warning``：只有写者没有读者——唯一消费是 ``output/stages/*.txt``
  里抄成一段文本，控制台本来就有 ``[警告]`` 行；
- ``final_report``：只有写者没有读者——``finalize`` 写进 state，唯一「读」它的是
  阶段 2 的两处剔除集合（``k not in (...)``），那不是消费。

本文件的用例分两类：

1. **契约不回头**：三个键不许重新出现在 ``PipelineState`` / 白名单 / 排除表里。
   变异检验：往 schema 加回任一键（不登记出处）→ 红。
2. **删除没带走行为**：storyboard 在均分重试仍失败时仍把警告打到控制台、且
   **不**往 state 里塞字段。变异检验：把 storyboard 的警告打印删掉 → 红。

#410 退役处理（2026-12-13 复审点名）：原第 2 类里还有两条行为钉——finalize 写回复
``final_prompt``、阶段 2 精修循环续跑同一对校验器。#410 整片出口删除后两者工厂与
精修循环已不存在，两条翻转为墓碑断言（``test_finalize_is_gone_since_410`` /
``test_stage2_refine_loop_is_gone_since_410``，同 ``test_frame_sanity.py`` 形态）：
断言「被复活」即红。原删除保留的行为由替代面钉住——组装器修复在落盘点
``output.assembler.assemble_and_repair``（各写词路径调用）、校验由新主干 QC 三门
（#407/#413）与各路径落盘前确定性校验承接，不再靠 finalize 与整片精修环。
"""
from __future__ import annotations

from minimax_h3_prompt import session_store
from minimax_h3_prompt.brief_parser import Brief
from minimax_h3_prompt.graph import nodes, pipeline
from minimax_h3_prompt.graph.state import PipelineState

REMOVED_KEYS = ("qa_issues", "shot_duration_warning", "final_report")

# 分镜节点要的 agent 名只需存在；节点只把 agent 对象原样传给 ``run_agent``。
_STORYBOARD_AGENTS = {"storyboard": object()}

# 三镜均分（每镜 5s）→ 首次就判均分 → 重试一次 → 仍均分。
_UNIFORM_TABLE = (
    "[Shot 1] opens.\n"
    "[Shot 2] At 00:05.000, mid.\n"
    "[Shot 3] At 00:10.000, close-up.\n"
)


def test_removed_keys_stay_out_of_the_state_contract():
    """三个键不许重新出现在 schema、白名单或排除表里（剔除键「复活」＝契约回头）。"""
    assert not set(REMOVED_KEYS) & set(PipelineState.__annotations__), (
        "这三个键在 #334 已删：qa_issues 无写者、shot_duration_warning 与 final_report "
        "无读者。要加回来，先给出那个「另一端」是谁")
    assert not set(REMOVED_KEYS) & set(session_store._STATE_KEYS)
    assert not set(REMOVED_KEYS) & set(session_store.PERSISTENCE_EXCLUSIONS)


def test_finalize_is_gone_since_410():
    """整片终检 ``finalize`` 已随 #410 删除——断言它不再被造出来（墓碑翻转）。

    原用例 ``test_finalize_still_repairs_the_prompt_it_writes_back`` 钉的是
    「finalize 抽围栏、补段头、写回 final_prompt」；整片出口删除后该工厂不存在，
    继续调它等于钉一个已删行为。修复行为本身未消失：``assemble_and_repair``
    在各写词路径落盘点调用（见文件头 #410 退役说明）。
    """
    assert not hasattr(nodes, "_make_finalize_node"), (
        "_make_finalize_node 复活了：整片终检已于 #410 删除（ADR 0045），"
        "修复走 assemble_and_repair 落盘点，不许再立一个图节点版本")


def test_storyboard_warns_on_console_and_writes_no_warning_field(monkeypatch, capsys):
    """均分重试仍失败：警告打到控制台，state 里不许再出现 ``shot_duration_warning``。

    #435 旧 ``_make_storyboard_node`` 已删，同一警告行为由统一链 ``mainstream_shots`` 承接。

    变异检验：删掉 ``print`` 那一行 → 控制台断言的红色；把字段塞回返回值 →
    「更新里只有 shot_table」的红色。
    """
    replies = iter([_UNIFORM_TABLE, _UNIFORM_TABLE])
    monkeypatch.setattr(nodes, "run_agent", lambda agent, message: next(replies))
    brief = Brief(mode="base", duration=15.0, plot="庭院里的橘猫")

    # #435 旧 storyboard 节点删除，均分重试与警告行为收编进统一链镜头表节点。
    update = nodes._make_mainstream_shots_node(_STORYBOARD_AGENTS)({"brief": brief})

    assert set(update) == {"shot_table"}, f"分镜节点写了多余字段：{sorted(update)}"
    out = capsys.readouterr().out
    assert "SHOT_DURATIONS_UNIFORM" in out, f"均分警告没有打到控制台：\n{out}"


def test_removed_keys_are_not_read_or_written_anywhere_in_the_pipeline():
    """三个键在管线代码里彻底消失：留着读者或写者就是「删了一半」。

    **按 AST 找字符串常量**，不扫源码文本：解释「为什么删」的注释里必然写着这些名字，
    文本扫描会被自己的注释绊倒（先例：``test_doc_pointer_shape`` 排除自己的断言消息）。
    剔一个不存在的键不会报错，所以「剔除集合里还留着它」也是这条要抓的形态。
    """
    import ast
    import inspect

    for module in (nodes, pipeline):
        tree = ast.parse(inspect.getsource(module))
        literals = {
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        leaked = sorted(literals & set(REMOVED_KEYS))
        assert not leaked, (
            f"{module.__name__} 里还把这些键当字符串用：{leaked}"
            "（#334 已删；留着读者或写者就是删了一半）")


def test_qa_loops_use_their_own_input_key_not_a_state_field():
    """质检循环的真入参是独立键 ``frame_prompt_issues`` / 局部变量，不是 ``qa_issues``。

    这条钉住 #334 的裁定依据：``qa_issues`` 之所以能整条删，是因为两条循环各自有
    真入参。变异检验：把 ``_stage1_frame_qa_loop`` 里的键名改成 ``qa_issues`` → 红。
    """
    import inspect

    source = inspect.getsource(pipeline._stage1_frame_qa_loop)

    assert '"frame_prompt_issues"' in source, "阶段 1 质检循环的入参键不见了"
    assert "qa_issues" not in source


def test_old_session_files_with_removed_keys_still_resume(tmp_path):
    """旧会话文件里留着已删的三个键：读得回来、续跑不炸、再保存即收敛。

    删 ``PipelineState`` 的键有两层后果，这条一次钉住：

    1. **读回**：``load_session`` 只按白名单收敛**保存**这一侧；文件里的残留键会原样
       进内存 state（它不影响任何读者——那三处读者已经删了）。这段是真机实测的行为，
       不是猜的：自己造一份带三键的会话文件，确认载入成功且产物键都在。
    2. **再保存**：白名单里没有它们，下一次 ``save`` 就把残留从文件里抹掉——**静默
       收敛**，与 ``_route_filtered_state`` 对跨路线残留的处理同一个口径。
    3. **进图**：LangGraph 只搬运 schema 声明过的键，未声明的残留到不了节点手上
       （``graph/state.py`` 顶部的注释与 issue #28 的实测），所以续跑照旧。
    """
    import json

    from minimax_h3_prompt.session_store import SESSION_FILENAME, load_session, save_session

    directory = tmp_path / "GEN001"
    save_session(directory, Brief(mode="base", duration=5.0, plot="庭院"), {"shot_table": "表"})
    path = directory / SESSION_FILENAME
    raw = json.loads(path.read_text(encoding="utf-8"))
    for key in REMOVED_KEYS:
        raw["stage_state"][key] = ["旧值"] if key != "final_report" else "旧报告"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    loaded = load_session(directory)

    assert loaded is not None, "带已删键的旧会话必须还能读回（否则续跑入口直接丢会话）"
    assert loaded.stage_state.get("shot_table") == "表", "真产物不该被连带丢掉"
    save_session(directory, loaded.brief, loaded.stage_state)
    after = json.loads(path.read_text(encoding="utf-8"))["stage_state"]
    assert not set(REMOVED_KEYS) & set(after), (
        f"再保存后文件里还留着已删的键：{sorted(set(REMOVED_KEYS) & set(after))}")


def test_stage2_refine_loop_is_gone_since_410():
    """阶段 2 精修环已随 #410 删除——原行为断言翻转为墓碑（见文件头说明）。

    原用例断言精修循环对同一对校验器各调一次并驱动重写；环删除后
    ``run_stage2`` 只剩墓碑存根，任何接线再调它当场大声失败。校验职责
    由 QC 三门与落盘前确定性校验承接（pipeline.py 文件头口径）。
    """
    import pytest
    from types import SimpleNamespace

    brief = Brief(mode="base", duration=5.0, plot="庭院里的橘猫")
    with pytest.raises(RuntimeError, match="run_stage2 已删除（#410）"):
        pipeline.run_stage2({"script": "s"}, brief, SimpleNamespace(), model=object())
