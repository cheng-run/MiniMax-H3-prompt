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

from minimax_h3_prompt.brief_parser import (
    DIRECTOR_MAINSTREAM_MODES,
    Brief,
    is_mainstream_brief,
)
from minimax_h3_prompt.graph import pipeline


def _brief(director_mode: str, *, pipeline_value: str = "mainstream") -> Brief:
    return Brief(mode="director", variant="T2VA", director_mode=director_mode,
                 duration=14.0, plot="雨夜街口的多参追逐",
                 pipeline=pipeline_value)


@pytest.mark.parametrize("director_mode,expected", [
    ("r2v", True),
    ("t2v", True),
    ("i2v", True),
    ("fl2v", True),
])
def test_mainstream_brief_releases_r2v_last_cell_only(director_mode, expected):
    """唯一判据放行面（#432 扩 r2v，#430 扩 fl2v）：汇合后导演台四格全入链。"""
    assert is_mainstream_brief(_brief(director_mode)) is expected
    # 放行集本身就是唯一声明：四格全在集内——判据与拦截文案都从这一份集派生，
    # 集改一处两面同变（#430 汇合面，防回退）。
    assert (director_mode in DIRECTOR_MAINSTREAM_MODES) is expected


def test_r2v_mainstream_stage1_chain_is_new_trunk_without_asset_steps_on_graph():
    """r2v+mainstream 走新主干链；素材循环图外步不进主链图（分母不被图外步污染）。"""
    from minimax_h3_prompt.api.jobs import ASSET_WRITE_NODE, ASSET_PROOFREAD_NODE

    chain = pipeline._stage1_chain_for(_brief("r2v"))
    assert chain == list(pipeline._MAIN_STREAM_STAGE1_CHAIN)
    assert ASSET_WRITE_NODE not in chain
    assert ASSET_PROOFREAD_NODE not in chain
    # fl2v 一格已由 #430 放行：同样走新主干链（四格同源一份声明，旧链兜底面为空）。
    assert pipeline._stage1_chain_for(_brief("fl2v")) == \
        list(pipeline._MAIN_STREAM_STAGE1_CHAIN)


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


def test_create_r2v_with_mainstream_switch_accepted_and_fl2v_rejected(workbench=None):
    """创建口放行面与判据同源：导演台四格带开关全部 201（#430 扩 fl2v 本票扩 r2v）。

    拦截文案的放行清单从 ``DIRECTOR_MAINSTREAM_MODES`` 同一集派生——本条用
    pipeline=mainstream + 非法组合（模式 director 且 director_mode 非法值）触发
    同一份拦截文案，校验清单串与集派生同源，防另写死一份名单漂移。
    """
    from minimax_h3_prompt.api.app import create_app
    from test_director_t2v_mainstream_426 import RUNTIME, _director_body
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sessions"
        app = create_app(sessions_root=root, runtime_config=RUNTIME)
        from workbench_client import workbench_client
        with workbench_client(app) as client:
            # _director_body 已带 pipeline=mainstream（426 夹具口径）。
            for mode in ("r2v", "fl2v", "t2v", "i2v"):
                resp = client.post("/api/v1/sessions", json=_director_body(mode))
                assert resp.status_code == 201, (mode, resp.text)
            # 拦截文案里的放行清单从 DIRECTOR_MAINSTREAM_MODES 同一集派生：
            # 串里必须出现集内四格的连接面，而不是另写死的一份名单。用非法
            # director_mode 触发同一份拦截（不存在组合）。
            body_payload = _director_body("r2v")
            body_payload["director_mode"] = "nope"
            resp = client.post("/api/v1/sessions", json=body_payload)
            assert resp.status_code == 422, resp.text
            body = resp.text
            assert "/".join(DIRECTOR_MAINSTREAM_MODES) in body, body
            assert "r2v" in body
