"""配置 schema（体检 §4.4，P3）：未知键报错、节形状、视觉档 provider 退役。

反例都是真实踩过的形态：

- ``provider`` 拼成 ``provder`` → 旧实现静默回落到环境探测，用户以为换了网关；
- ``models.vision.provider`` 写成 ``anthropic`` → 客户端仍是 ChatOpenAI，
  只有报错文案会说错（2026-10-24 视觉网关事故的同族）。

变异检验：把 ``validate_schema`` 从 ``Config.__init__`` 里摘掉，
``test_construction_fails_loudly`` 当场红。
"""
from __future__ import annotations

import json

import pytest
import yaml

from minimax_h3_prompt import config as config_module
from minimax_h3_prompt.config import (
    CONFIG_PATH, Config, validate_agent_semantics, validate_schema)
from minimax_h3_prompt.errors import ConfigError


def test_unknown_top_level_key_is_rejected_with_a_suggestion():
    with pytest.raises(ConfigError, match="pipelin") as excinfo:
        validate_schema({"pipelin": {"default_duration": 5}})
    assert "pipeline" in str(excinfo.value), "报错要给最接近的候选键"


def test_typo_inside_a_section_is_rejected():
    with pytest.raises(ConfigError, match="max_qa_iteration"):
        validate_schema({"pipeline": {"max_qa_iteration": 2}})


def test_typo_in_model_block_suggests_provider():
    with pytest.raises(ConfigError) as excinfo:
        validate_schema({"models": {"primary": {"provder": "deepseek"}}})
    assert "provider" in str(excinfo.value)


def test_vision_provider_is_retired_with_an_explanation():
    with pytest.raises(ConfigError, match="models.vision.provider 已退役"):
        validate_schema({"models": {"vision": {"provider": "dashscope"}}})


@pytest.mark.parametrize("raw", [{"pipeline": []}, {"director": "736x1280"},
                                 {"models": {"primary": []}}])
def test_sections_must_be_mappings(raw):
    with pytest.raises(ConfigError, match="必须是映射"):
        validate_schema(raw)


def test_empty_sections_and_none_values_are_allowed():
    """``pipeline:`` 留空是仓库出货形态之外但合法的写法，不该因为「没写」报错。"""
    validate_schema({})
    validate_schema(None)
    validate_schema({"pipeline": None, "models": {}})


def test_shipped_config_passes_validation():
    """盘点一遍出货文件：schema 改了漏改 ``config/agent.yaml`` 必须在这里先红。

    2026-12-16 实测：``roundtable_max_rounds`` 已从 ``_KNOWN_SECTIONS`` 删掉但
    ``config/agent.yaml`` 仍留着它，``start_web.py`` 在 import 期就抛
    ``ConfigError``、工作台打不开。这里直接对出货文件跑 ``validate_agent_semantics``
    （与 ``Config.__init__`` 构造期同口径，不只 schema），把漂移钉在用例层。
    """
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    validate_agent_semantics(raw)
    assert "provider" not in (raw.get("models", {}).get("vision") or {}), (
        "出货 agent.yaml 又写回了视觉档 provider：它已退役，写了会报错")


def test_construction_fails_loudly_on_unknown_key(tmp_path, monkeypatch):
    yaml_path = tmp_path / "agent.yaml"
    yaml_path.write_text("pipeline:\n  max_qa_iteration: 2\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_PATH", yaml_path)
    monkeypatch.setattr(config_module, "load_dotenv", lambda *a, **k: None)

    with pytest.raises(ConfigError, match="max_qa_iteration"):
        Config()


# ---------------------------------------------------------------------------
# 日志保留天数（#239 / spec #235 §8.1）：默认 7，老配置缺这一节也不许报错。
# ---------------------------------------------------------------------------

def _config_from_yaml(tmp_path, monkeypatch, text: str) -> Config:
    yaml_path = tmp_path / "agent.yaml"
    yaml_path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_PATH", yaml_path)
    monkeypatch.setattr(config_module, "load_dotenv", lambda *a, **k: None)
    return Config()


def test_logging_section_defaults_to_seven_days(tmp_path, monkeypatch):
    """老配置没有 ``logging:`` 节 → 取默认 7，不报「未知键」/不崩。"""
    cfg = _config_from_yaml(tmp_path, monkeypatch, "pipeline:\n  default_duration: 5\n")
    assert cfg.log_retention_days == 7


def test_logging_retention_days_is_read_from_yaml(tmp_path, monkeypatch):
    cfg = _config_from_yaml(
        tmp_path, monkeypatch, "logging:\n  retention_days: 3\n")
    assert cfg.log_retention_days == 3


def test_logging_section_rejects_a_typo_key():
    with pytest.raises(ConfigError, match="retention_day"):
        validate_schema({"logging": {"retention_day": 7}})


@pytest.mark.parametrize("value", [0, -1, "7", True])
def test_logging_retention_days_must_be_a_positive_int(tmp_path, monkeypatch, value):
    with pytest.raises(ConfigError, match="retention_days"):
        _config_from_yaml(
            tmp_path, monkeypatch,
            f"logging:\n  retention_days: {json.dumps(value)}\n")


# ---------------------------------------------------------------------------
# 构造期会 float()/int() 的数值字段（#388 复审）：设置端点与启动共用这一份判据，
# 否则 "abc" 能保存成功、下次启动才炸。
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    'pipeline:\n  default_duration: "abc"\n',
    "pipeline:\n  max_qa_iterations: true\n",
    "cost:\n  price_per_m_input: abc\n",
])
def test_numeric_fields_are_checked_at_construction(tmp_path, monkeypatch, text):
    with pytest.raises(ConfigError, match="实际类型"):
        _config_from_yaml(tmp_path, monkeypatch, text)

