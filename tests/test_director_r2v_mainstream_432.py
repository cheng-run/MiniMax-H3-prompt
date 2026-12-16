"""导演台多参 r2v 入链最后一格与素材循环进度格同格定义（#432 / spec #414 导演台多参章）。

判据面钉三件事，不新增平行接缝：
- 选链放行面：``DIRECTOR_MAINSTREAM_MODES`` 一处集四格全放行（#430 扩 fl2v、
  本票 #432 扩 r2v，汇合后并集），创建口拦截只拒不存在组合，拦截文案清单从
  同一集派生；
- 素材进度格同格：节点清单里 ``chain="asset"`` 的格与 ref 章共用同一份定义
  （复用 #423 的格条目与 ``api.jobs`` 常量），r2v 会话能看到素材格，图外步不进主链；
- 步骤带当前步分支：前端 ``progress.ts`` 的导演台分支认 ``asset_loop`` 阶段与
  ``asset_image`` 待办，r2v 的素材格出现在步骤带上且整档件数只挂 asset 链格。
"""
from __future__ import annotations

import pytest

from minimax_h3_prompt.brief_parser import Brief, is_mainstream_brief
from minimax_h3_prompt.graph import pipeline


def _brief(director_mode: str) -> Brief:
    return Brief(mode="director", variant="T2VA", director_mode=director_mode,
                 duration=14.0, plot="雨夜街口的多参追逐")


@pytest.mark.parametrize("director_mode,expected", [
    ("r2v", True),
    ("t2v", True),
    ("i2v", True),
    ("fl2v", True),
])
def test_mainstream_brief_releases_r2v_last_cell_only(director_mode, expected):
    """唯一判据放行面（#432 扩 r2v，#430 扩 fl2v）：汇合后导演台四格全入链。"""
    assert is_mainstream_brief(_brief(director_mode)) is expected


def test_r2v_mainstream_stage1_chain_is_new_trunk_without_asset_steps_on_graph():
    """r2v+mainstream 走新主干链；素材循环图外步不进主链图（分母不被图外步污染）。"""
    from minimax_h3_prompt.api.jobs import ASSET_WRITE_NODE, ASSET_PROOFREAD_NODE

    chain = list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert ASSET_WRITE_NODE not in chain
    assert ASSET_PROOFREAD_NODE not in chain
    assert is_mainstream_brief(_brief("fl2v")) is True


def test_asset_progress_cells_same_definition_for_ref_and_director_r2v():
    """素材格同格定义：``chain="asset"`` 格的 modes 同时含 ref 与 director。

    与 ref 章同一格定义（#423 已定版）——若清单只给 ref 留格、r2v 看不到素材格，
    步骤带就回退到阶段名；若另立第二份格定义，两份标签与件数口径必然漂移。
    """
    from minimax_h3_prompt.node_manifest import build_node_manifest

    manifest = {spec.code: spec for spec in build_node_manifest()}
    for code in ("asset_write", "asset_proofread", "asset_reword", "asset_restore"):
        spec = manifest[code]
        assert spec.chain == "asset", code
        assert spec.modes == ("ref", "director"), code


def test_create_director_modes_without_switch_and_removed_switch_rejected(workbench=None):
    """#435 收口：导演台四格创建不再需要开关，旧 pipeline 字段显式 422。"""
    from minimax_h3_prompt.api.app import create_app
    from test_director_t2v_mainstream_426 import RUNTIME, _director_body
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sessions"
        app = create_app(sessions_root=root, runtime_config=RUNTIME)
        from workbench_client import workbench_client
        with workbench_client(app) as client:
            for mode in ("r2v", "fl2v", "t2v", "i2v"):
                resp = client.post("/api/v1/sessions", json=_director_body(mode))
                assert resp.status_code == 201, (mode, resp.text)
            # 旧开关字段已删：带它来的请求显式 422，不静默忽略。
            body_payload = _director_body("r2v")
            body_payload["pipeline"] = "mainstream"
            resp = client.post("/api/v1/sessions", json=body_payload)
            assert resp.status_code == 422, resp.text
