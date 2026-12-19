"""旧链整链与选链开关退役守卫（#435 / 父 spec #414 / ADR 0045）。

为什么需要它：#435 把旧 ``_STAGE1_CHAIN`` 旧链、``pipeline`` 开关、旧状态镜像键
``mainstream_shot_table`` 与前端 ``stage1_legacy`` 展示面一次删净。删净的判据不是
「今天 grep 不到」，而是任何一处旧符号/旧字段/旧配置/旧标签被重新加回来时当场红；
每条断言都有 ``scripts/mutation_check.py`` 里 #435 段的专属变异钉住复活形态。
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = ROOT / "frontend" / "src"
SRC_DIR = ROOT / "src" / "minimax_h3_prompt"

# 旧链/圆桌下线后不许复活的角色与配置键（#409 已删、#435 收口再钉）。
_RETIRED_ROLES = {"sound_designer", "composer", "prompt_engineer", "roundtable_moderator"}
_RETIRED_PROMPTS = {"sound_designer", "composer", "prompt_engineer", "roundtable"}


def test_old_chain_symbols_stay_deleted() -> None:
    """旧链常量/选链函数/旧节点工厂与旧开关符号全部缺席（复活即红）。"""
    from minimax_h3_prompt import brief_parser
    from minimax_h3_prompt.api.routes import sessions as sessions_route
    from minimax_h3_prompt.graph import nodes, pipeline

    for name in ("_STAGE1_CHAIN", "_LINEAR_CHAIN", "_stage1_chain_for"):
        assert not hasattr(pipeline, name), f"旧链符号复活：pipeline.{name}"
    assert not hasattr(nodes, "_make_storyboard_node"), "旧链分镜节点工厂复活"
    chain = pipeline._MAIN_STREAM_STAGE1_CHAIN
    assert "storyboard" not in chain, "旧节点名回流统一链"
    assert chain[-1] == "qc_sequence" and "per_shot_prompts" in chain

    # 旧开关/旧变体白名单与校验器随 pipeline 字段删除，不留半套常量。
    for name in ("PIPELINE_MODES", "PIPELINE_MAINSTREAM", "MAINSTREAM_VARIANTS",
                 "DIRECTOR_MAINSTREAM_MODES", "validate_pipeline"):
        assert not hasattr(brief_parser, name), f"旧选链符号复活：{name}"
    assert not hasattr(sessions_route, "PipelineInvalid"), "旧开关异常类复活"
    field_names = {f.name for f in dataclasses.fields(brief_parser.Brief)}
    assert "pipeline" not in field_names, "Brief.pipeline 字段复活"


def test_legacy_pipeline_switch_is_gone() -> None:
    """创建表单不再接受旧 pipeline 字段：契约字段缺失且带它显式拒绝。"""
    from pydantic import ValidationError

    from minimax_h3_prompt.api.routes.sessions import SessionCreate
    from minimax_h3_prompt.workbench_store import BriefOut

    assert "pipeline" not in SessionCreate.model_fields, "SessionCreate.pipeline 复活"
    assert "pipeline" not in BriefOut.model_fields, "BriefOut.pipeline 复活"
    payload = {"mode": "base", "variant": "T2VA", "duration": 4.0,
               "plot": "雨夜旧信", "pipeline": "mainstream"}
    with pytest.raises(ValidationError, match="不再接受 pipeline"):
        SessionCreate.model_validate(payload)


def test_snapshot_state_keys_have_no_legacy_mirror() -> None:
    """快照/持久化只留 ``shot_table`` 一键，旧镜像键与旧开关持久化面不复活。"""
    from minimax_h3_prompt import session_store
    from minimax_h3_prompt.brief_parser import Brief
    from minimax_h3_prompt.graph.state import PipelineState

    annotations = PipelineState.__annotations__
    assert "mainstream_shot_table" not in annotations
    assert "shot_table" in annotations
    assert "mainstream_shot_table" not in session_store._STATE_KEYS
    assert "pipeline" not in session_store.PERSISTENCE_EXCLUSIONS

    brief = Brief(mode="base", variant="T2VA", duration=4.0, plot="雨夜旧信")
    assert "pipeline" not in session_store._brief_to_dict(brief)
    # 旧会话文件里残留的 pipeline 键读回时被忽略，不改写统一链判据。
    loaded = session_store._brief_from_dict({
        "mode": "base", "variant": "T2VA", "duration": 4.0,
        "plot": "雨夜旧信", "pipeline": "mainstream"})
    assert loaded.mode == "base" and loaded.variant == "T2VA"


def test_prompt_roster_has_no_retired_roles_or_orphans() -> None:
    """提示词文件全都有活消费者：没有旧链专供孤儿，也没有退役角色回流。"""
    from minimax_h3_prompt.agents import ROLE_KEYS

    assert not (_RETIRED_ROLES & set(ROLE_KEYS)), "已退役角色回流装配清单"
    prompts = sorted((SRC_DIR / "prompts").glob("*.md"))
    assert prompts, "提示词目录读不到"
    stems = {path.stem for path in prompts}
    assert not (stems & _RETIRED_PROMPTS), "旧链/圆桌专属提示词文件复活"
    source_text = "\n".join(
        path.read_text(encoding="utf-8") for path in SRC_DIR.rglob("*.py"))
    orphans = [stem for stem in sorted(stems)
               if stem not in ROLE_KEYS and stem not in source_text]
    assert not orphans, f"这些提示词没有任何源码消费者（旧链孤儿回流）：{orphans}"


def test_pipeline_config_has_no_roundtable_key() -> None:
    """配置 schema 不含已删圆桌键，旧键写回配置只该按未知键报错而非静默生效。"""
    from minimax_h3_prompt.config import _KNOWN_SECTIONS

    assert _KNOWN_SECTIONS["pipeline"].isdisjoint(
        {"roundtable_max_rounds", "roundtable_enabled"})
    source = (SRC_DIR / "config.py").read_text(encoding="utf-8")
    assert not re.search(r"self\.roundtable_", source), "旧圆桌配置属性回流"


def test_shipped_config_has_no_roundtable_key() -> None:
    """出货配置静态面不许写回旧圆桌键（#435；不经 Config 导入，收集期可测红）。

    ``test_shipped_config_passes_validation`` 走 import 期 Config 构造，坏配置
    会在 pytest 收集阶段抛 ConfigError（退出码 4），变异检验把它算作「无效」
    而不是断言变红；这里直接只读 yaml 文本，让复活键在断言处稳定报红。
    """
    text = (ROOT / "config" / "agent.yaml").read_text(encoding="utf-8")
    assert not re.search(
        r"(?m)^\s*roundtable_(?:max_rounds|enabled)\s*:", text), \
        "出货 config/agent.yaml 又写回了旧圆桌死键"


def test_node_manifest_has_no_legacy_chain_or_storyboard() -> None:
    """节点清单只描述统一链与图外步，旧链 chain 名和 storyboard 条目都不存在。"""
    from minimax_h3_prompt.node_manifest import build_node_manifest

    specs = build_node_manifest()
    chains = {spec.chain for spec in specs}
    assert "stage1_legacy" not in chains
    assert "stage1_mainstream" in chains
    codes = {spec.code for spec in specs}
    assert "storyboard" not in codes
    assert "mainstream_shots" in codes
    modes = {mode for spec in specs if spec.chain == "stage1_mainstream"
             for mode in spec.modes}
    assert {"base", "ref", "director"} <= modes


def test_frontend_production_has_no_legacy_chain_surface() -> None:
    """前端生产代码不留旧链链名/旧节点标签/旧 pipeline 发送面（夹具与契约除外）。"""
    production = [
        path for path in FRONTEND_SRC.rglob("*")
        if path.suffix in {".ts", ".vue"}
        and not path.name.endswith(".spec.ts")
        and "test" not in path.relative_to(FRONTEND_SRC).parts
        and path.name != "generated.ts"
    ]
    assert len(production) > 10, "前端生产源扫描面过小，守卫可能在空转"
    hits: list[str] = []
    banned = re.compile(
        r"stage1_legacy|\bstoryboard\b|\bpipeline\s*:\s*['\"]mainstream['\"]")
    for path in production:
        for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1):
            if banned.search(line):
                hits.append(f"{path.relative_to(FRONTEND_SRC).as_posix()}:{lineno}")
    assert not hits, f"前端生产代码出现旧链展示/开关残留：{hits}"
    # 节点标签表只许来自契约：生产代码不得出现节点代码到中文标签的映射。
    label_like = re.compile(
        r"['\"]?(mainstream_shots|per_shot_prompts|qc_pre|qc_post|qc_sequence)"
        r"['\"]?\s*:\s*['\"`][^'\"`]*[一-鿿]")
    for path in production:
        assert not label_like.search(path.read_text(encoding="utf-8")), (
            f"{path.name} 手写了节点中文标签表，标签只许从节点清单契约读")
