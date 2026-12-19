"""旧终端向导退役提示冒烟守卫（#447）。

为什么要有：旧终端链（``launch.py`` 无参向导 / ``--brief`` 快路径 / 各子命令）
在 #437 起降格为历史兼容入口，但代码一行不删。删了「只作历史」的口径后，
剩下唯一防线是启动时亲口说破：旧链只作历史、现行入口是工作台
（``scripts/start_web.py`` / ``start_web.cmd``）——没有这句话，向导启动面与
现行流程无异，新读者会继续被冒充的现行入口带偏。

接缝：公开入口 ``minimax_h3_prompt.main.main`` 的 stderr/stdout——不碰 ``run_wizard``
内部；向导路径用桩替掉真实 ``run_wizard``（它要求交互终端），只验证「提示在
向导接管终端之前已打出」与「原分支返回值/语义不变」。提示走 stderr 而不是 stdout：
``ledger --json`` / ``generate-prompts --dry-run`` 的 stdout 是契约面（脚本整份取走，
``_run_cli`` 结果产出处明写），stdout 多两行提示等于把机器可读分支打坏（#447 实测
``test_ledger_rebuild_json_flag_emits_json`` 因 ``json.loads`` 撞上「[提示]」当场炸）。
"""
from __future__ import annotations

import json

from minimax_h3_prompt.main import main

# 退役提示的三个点名要素：旧链定位 / 工作台入口 / 历史兼容语义。
# 期望值来自 #447 票面与 #437 spec 第 16 条用户故事，独立于实现常量。
RETIREMENT_NEEDLES = ("只作历史", "start_web", "工作台")


def _assert_retirement_notice(err: str) -> None:
    for needle in RETIREMENT_NEEDLES:
        assert needle in err, f"启动 stderr 缺少退役提示要素「{needle}」：\n{err}"


def test_brief_dry_run_prints_retirement_notice_and_keeps_semantics(tmp_path, capsys):
    """``--brief`` 快路径 dry-run：提示出现，且解析面行为逐位不变（return 0）。"""
    brief_file = tmp_path / "brief.md"
    brief_file.write_text("## 剧情\n雨夜行人", encoding="utf-8")

    code = main(["--brief", str(brief_file), "--dry-run"])

    captured = capsys.readouterr()
    _assert_retirement_notice(captured.err)
    assert code == 0
    assert "[dry-run] 解析通过，未运行管线。" in captured.out


def test_no_args_wizard_entry_prints_notice_before_handoff(monkeypatch, capsys):
    """无参主入口（进交互向导那面）：提示须在 ``run_wizard`` 接管终端之前打出。

    ``run_wizard`` 要求真实交互终端，故用桩替掉它，只验两件事：桩被调用
    （分支语义没变）且桩返回码原样透传；提示序在桩调用之前由调用瞬间快照
    （``capsys`` 读不到未刷出的流，桩里用 ``sys.stderr`` 直写读回）。
    """
    import sys

    from minimax_h3_prompt.ui import wizard as wizard_module

    seen: dict = {}

    def fake_run_wizard(config):
        seen["err_at_handoff"] = sys.stderr.getvalue() \
            if hasattr(sys.stderr, "getvalue") else ""
        return 7

    monkeypatch.setattr(wizard_module, "run_wizard", fake_run_wizard)
    code = main([])

    captured = capsys.readouterr()
    _assert_retirement_notice(captured.err)
    assert code == 7  # 桩返回值原样透传：冻结不改语义
    # 调用瞬间 stderr 里已有退役提示要素（capsys 的 CaptureIO 有 getvalue）。
    _assert_retirement_notice(seen["err_at_handoff"])
    assert captured.out == ""  # 提示不许混进 stdout


def test_subcommand_entry_prints_notice_and_keeps_semantics(tmp_path, capsys):
    """子命令面（ledger 缺会话目录）：提示出现，缺目录的错误面与返回码不变。"""
    code = main(["ledger", "rebuild", str(tmp_path / "无"), "--output-dir", str(tmp_path)])

    captured = capsys.readouterr()
    _assert_retirement_notice(captured.err)
    assert code == 1
    assert "会话目录不存在" in captured.out


def test_machine_readable_json_stdout_stays_clean_with_notice_on_stderr(tmp_path, capsys):
    """机器可读分支契约：#447 不能把退役提示打进 ``--dry-run`` 的纯 JSON stdout。

    ``ledger --json`` 与 ``generate-prompts --dry-run`` 的 stdout 由脚本整份接走；
    提示只能走 stderr——否则下游 ``json.loads`` 崩在第一行（对照真实失败：
    ``test_ledger_cli.py`` 的 JSON 用例，故此处以 JSON 分支当快档替身钉同一判据）。
    """
    brief_file = tmp_path / "brief.md"
    brief_file.write_text("## 剧情\n雨夜行人", encoding="utf-8")

    code = main(["generate-prompts", "--brief", str(brief_file), "--dry-run"])

    captured = capsys.readouterr()
    _assert_retirement_notice(captured.err)
    assert code == 0
    payload = json.loads(captured.out)  # 提示若混入 stdout，这里当场 JSONDecodeError
    assert payload["dry_run"] is True
