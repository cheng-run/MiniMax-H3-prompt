"""verify-workbench helper 证据命名守卫（retro 2026-12-17）。

为什么单测这个私有函数：2026-12-17 base-fl2va 实跑同一审查卡连续改两轮时，
``review`` 的固定证据名被后一轮覆盖，前一轮 before/after 截图静默消失（证据
路径会被同一流程再写一次，旧轮次就被顶掉）。修复用 ``_free_stem`` 递增
``-r2``/``-r3`` 轮次后缀；helper 在 ``tests`` 之外没有别的守卫，故钉在这里并挂快档。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / ".cursor" / "skills" / "verify-workbench" / "scripts" / "wb_verify.py"


def _load_helper():
    spec = importlib.util.spec_from_file_location("wb_verify_under_test", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # 同 ``tests/test_mutation_anchors.py``：dataclass 解析模块时回查 sys.modules。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_free_stem_advances_round_suffix_instead_of_overwriting(tmp_path: Path):
    """同名证据已存在时依次换成 -r2、-r3；前一轮文件不得被覆盖。"""
    helper = _load_helper()
    evidence = tmp_path
    assert helper._free_stem(evidence, "wait-abc", (".json",)) == "wait-abc"

    (evidence / "wait-abc.json").write_text("first", encoding="utf-8")
    stem2 = helper._free_stem(evidence, "wait-abc", (".json",))
    assert stem2 == "wait-abc-r2"
    (evidence / f"{stem2}.json").write_text("second", encoding="utf-8")

    assert helper._free_stem(evidence, "wait-abc", (".json",)) == "wait-abc-r3"
    assert (evidence / "wait-abc.json").read_text(encoding="utf-8") == "first"


def test_free_stem_checks_every_tail_for_the_round_name(tmp_path: Path):
    """轮次判据看整组后缀：只撞了 before 截图也要换名，否则 after/json 也会被覆盖。"""
    helper = _load_helper()
    evidence = tmp_path
    tails = ("-before.png", "-before.aria.txt", "-after.png", "-after.aria.txt", ".json")
    (evidence / "review-shot-revise-ab12cd34-before.png").write_bytes(b"old")
    stem = helper._free_stem(
        evidence, "review-shot-revise-ab12cd34", tails)
    assert stem == "review-shot-revise-ab12cd34-r2"


def test_free_stem_covers_artifact_text_and_meta_pair(tmp_path: Path):
    """artifact 的 .txt 与 .txt.meta.json 成对占名：任一存在就换轮次。"""
    helper = _load_helper()
    evidence = tmp_path
    tails = (".txt", ".txt.meta.json")
    (evidence / "artifact-shots__shot-01.txt.meta.json").write_text(
        "{}", encoding="utf-8")
    stem = helper._free_stem(evidence, "artifact-shots__shot-01", tails)
    assert stem == "artifact-shots__shot-01-r2"
