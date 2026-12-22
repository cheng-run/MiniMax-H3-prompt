"""主流面×帧变体复合谓词矩阵（#466 / #465 spec）。

为什么期望值手写字面而不从能力表字段现场推导：谓词如果被写成同源重算，
能力表的 ``stage1_mainstream_surface`` 或 ``frame_variant`` 漂移时测试仍会
跟着漂、永不为红。这里逐行钉住输入字段与两个谓词的真假（九行来自 #456
规格字面），表源一改就红；另设未知组合三例钉住保守回落两谓词均假。
"""
from __future__ import annotations

import pytest

from minimax_h3_prompt.route_query import (
    is_mainstream_fl2va,
    is_mainstream_i2va,
    lookup_route,
)

# (模式, 变体, 导演台模式, 主流面, 帧变体, is_mainstream_fl2va, is_mainstream_i2va)
# 前五列字段字面来自 #456 九行规格；后两列是两个谓词的期望真假，不从表反算。
_MATRIX = (
    ("base", "T2VA", "", True, "T2VA", False, False),
    ("base", "I2VA", "", True, "I2VA", False, True),
    ("base", "FL2VA", "", True, "FL2VA", True, False),
    ("base", "L2VA", "", True, "L2VA", False, False),
    ("ref", "T2VA", "", False, "T2VA", False, False),
    ("director", "T2VA", "t2v", True, "", False, False),
    ("director", "T2VA", "i2v", True, "I2VA", False, True),
    ("director", "T2VA", "fl2v", True, "FL2VA", True, False),
    ("director", "T2VA", "r2v", True, "", False, False),
)


@pytest.mark.parametrize(
    ("mode", "variant", "director_mode", "mainstream", "frame_variant",
     "expected_fl2va", "expected_i2va"),
    _MATRIX,
    ids=[
        f"{mode}-{variant}-{director_mode or 'none'}"
        for mode, variant, director_mode, *_rest in _MATRIX
    ],
)
def test_mainstream_frame_variant_predicates_match_literal_matrix(
    mode, variant, director_mode, mainstream, frame_variant,
    expected_fl2va, expected_i2va,
):
    """九行逐行钉住：谓词读数来自描述符，主流面或帧变体任一格漂移都要报红。"""
    descriptor = lookup_route(mode, variant, director_mode)
    # 先钉住输入字段：只比较谓词返回值时，某些路线的字段扰动不改变合取结果，
    # 矩阵会假绿；字段字面一起钉住，任一行的主流面/帧变体被扰动都当场红。
    assert descriptor.stage1_mainstream_surface is mainstream
    assert descriptor.frame_variant == frame_variant
    assert is_mainstream_fl2va(descriptor) is expected_fl2va
    assert is_mainstream_i2va(descriptor) is expected_i2va


@pytest.mark.parametrize(
    ("mode", "variant", "director_mode"),
    (
        ("director", "T2VA", "unknown-mode"),
        ("ref", "FL2VA", ""),
        ("", "T2VA", ""),
    ),
    ids=("unknown-director-mode", "ref-with-fl2va-variant", "empty-mode"),
)
def test_unknown_combinations_are_false_for_both_predicates(
    mode, variant, director_mode,
):
    """未知组合走能力表保守回落，三例各让至少一个字段不命中（两谓词均假）：
    unknown-mode 帧变体为空、ref+FL2VA 主流面为假、空模式两项都不命中
    （主流面为真、帧变体为 T2VA）。"""
    descriptor = lookup_route(mode, variant, director_mode)
    assert is_mainstream_fl2va(descriptor) is False
    assert is_mainstream_i2va(descriptor) is False
