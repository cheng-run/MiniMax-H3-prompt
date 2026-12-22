"""路线能力表只读端点契约测试（#462 / spec #455 交付切片 3）。

判据全在 HTTP 与契约面，不读端点内部结构：
1. 响应形状 ``{"routes":[...]}`` 与九行完整描述符——字段集必须与 ``RouteCapability``
   逐字同形（三组共 17 字段一个不漏），值必须与 ``all_route_capabilities()`` 逐项相等；
   旧兼容 base L2VA 行必须在表里且 ``selectable=False``，其余八条现行路线可选。
2. 只读不落盘：调用前后会话根目录逐项不变、会话列表为空、重复调用响应一致
   （不建会话、不写磁盘、不依赖请求状态）。
3. 契约链：应用 OpenAPI、入库 ``contracts/openapi.json`` 与前端生成类型都带该端点；
   期望值从 ``route_capabilities`` 真源现取，端点若另抄一份表这里就红。
"""
from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from fastapi.testclient import TestClient
from workbench_client import workbench_client

from minimax_h3_prompt.route_capabilities import RouteCapability, all_route_capabilities

ROOT = Path(__file__).resolve().parents[1]
_ENDPOINT = "/api/v1/route-capabilities"
# 描述符字段名从真源现取（不手抄 17 个名字）：route_capabilities 增删字段时，
# 以下断言自动跟着变严，不会拿一份过期字面量放行。
_DESCRIPTOR_FIELDS = tuple(field.name for field in fields(RouteCapability))


def _client(tmp_path: Path) -> TestClient:
    from minimax_h3_prompt.api.app import create_app

    return workbench_client(create_app(sessions_root=tmp_path))


def _expected_row(capability: RouteCapability) -> dict:
    """把描述符按字段现取成 JSON 等值形态（元组 → 数组，与 JSON 往返一致）。"""
    row: dict = {}
    for field in fields(capability):
        value = getattr(capability, field.name)
        row[field.name] = list(value) if isinstance(value, tuple) else value
    return row


def _routes(tmp_path: Path) -> list[dict]:
    resp = _client(tmp_path).get(_ENDPOINT)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"routes"}, f"响应外层形状应为只含 routes 的对象，实际 {sorted(body)}"
    return body["routes"]


# ---------------------------------------------------------------------------
# 1. 响应形状、九行内容与旧 L2VA 兼容行
# ---------------------------------------------------------------------------

def test_response_is_the_routes_envelope_with_nine_rows(tmp_path):
    """``{"routes":[...]}`` 且恰好九行：八条现行路线＋旧兼容 base L2VA。"""
    routes = _routes(tmp_path)

    assert len(routes) == 9
    assert routes == [_expected_row(capability) for capability in all_route_capabilities()]


def test_every_row_carries_exactly_the_descriptor_fields(tmp_path):
    """每行字段集与 ``RouteCapability`` 逐字同形：不遗漏三组事实，也不多出字段。"""
    routes = _routes(tmp_path)

    expected_fields = set(_DESCRIPTOR_FIELDS)
    assert len(expected_fields) == 17
    for row in routes:
        assert set(row) == expected_fields, (
            f"{row.get('mode')}/{row.get('variant')}/{row.get('director_mode')} 行的字段"
            f"与 RouteCapability 不同形：{sorted(set(row) ^ expected_fields)}")


def test_legacy_base_l2va_row_is_present_and_not_selectable(tmp_path):
    """旧兼容 base L2VA 留在表里供旧会话读入，但前端不可选（``selectable=False``）。"""
    routes = _routes(tmp_path)

    legacy = [row for row in routes
              if row["mode"] == "base" and row["variant"] == "L2VA"]
    assert len(legacy) == 1, "旧兼容 base L2VA 行必须保留在九行表里"
    assert legacy[0]["director_mode"] == ""
    assert legacy[0]["selectable"] is False, "旧 L2VA 行必须标不可选，前端据此隐藏"
    selectable = [row for row in routes if row["selectable"]]
    assert len(selectable) == 8, "除旧 L2VA 外八条现行路线都应可选"
    assert all(row["selectable"] is True for row in routes if row is not legacy[0])


# ---------------------------------------------------------------------------
# 2. 只读：不建会话、不落盘、不依赖请求状态
# ---------------------------------------------------------------------------

def test_endpoint_is_read_only_and_stateless(tmp_path):
    """调用前后磁盘逐项不变、不建会话；重复调用响应一致（无请求状态依赖）。"""
    client = _client(tmp_path)
    before = sorted(
        str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    assert before == [], "夹具前提：调用前会话根应为空"

    first = client.get(_ENDPOINT)
    second = client.get(_ENDPOINT)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json(), "能力表端点响应不该随请求次数/状态变化"
    after = sorted(
        str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    assert after == before, f"只读端点不该写磁盘，实际新增：{sorted(set(after) - set(before))}"
    assert client.get("/api/v1/sessions").json()["items"] == []


# ---------------------------------------------------------------------------
# 3. 契约：应用 OpenAPI（入库契约与前端生成类型另由独立用例钉住）
# ---------------------------------------------------------------------------

def test_app_openapi_declares_endpoint_and_full_descriptor_schema():
    """应用 OpenAPI 里有路径与两个投影模型；投影字段覆盖描述符 17 字段。"""
    from minimax_h3_prompt.api.app import create_app

    schema = create_app().openapi()
    assert _ENDPOINT in schema["paths"]
    assert "get" in schema["paths"][_ENDPOINT]

    schemas = schema["components"]["schemas"]
    assert "RouteCapabilitiesOut" in schemas
    assert "RouteCapabilityOut" in schemas
    out_props = schemas["RouteCapabilitiesOut"]["properties"]
    assert set(out_props) == {"routes"}
    assert out_props["routes"]["items"]["$ref"].endswith("/RouteCapabilityOut")
    assert set(schemas["RouteCapabilityOut"]["properties"]) == set(_DESCRIPTOR_FIELDS)

    ok_schema = schema["paths"][_ENDPOINT]["get"]["responses"]["200"]["content"][
        "application/json"]["schema"]
    assert ok_schema["$ref"].endswith("/RouteCapabilitiesOut")


def test_committed_contract_declares_endpoint_and_full_schema():
    """入库 ``contracts/openapi.json`` 已随导出同步：路径、投影模型与 17 字段齐全。"""
    import json

    contract = json.loads(
        (ROOT / "contracts" / "openapi.json").read_text(encoding="utf-8"))
    assert _ENDPOINT in contract["paths"], "契约未重导：缺路线能力表端点"
    assert "get" in contract["paths"][_ENDPOINT]
    schemas = contract["components"]["schemas"]
    assert "RouteCapabilitiesOut" in schemas
    assert "RouteCapabilityOut" in schemas
    assert set(schemas["RouteCapabilityOut"]["properties"]) == set(_DESCRIPTOR_FIELDS)


def test_frontend_generated_types_include_endpoint_and_models():
    """前端生成类型 ``generated.ts`` 已随契约重新生成（#462 交付面，前端消费在 #463）。"""
    generated = (
        ROOT / "frontend" / "src" / "api" / "generated.ts").read_text(encoding="utf-8")
    assert f'"{_ENDPOINT}"' in generated
    assert "RouteCapabilitiesOut" in generated
    assert "RouteCapabilityOut" in generated


# ---------------------------------------------------------------------------
# 4. 跨端夹具一致性：前端 MSW 消费的生成 JSON 不得与后端表漂移
# ---------------------------------------------------------------------------

_FRONTEND_ROUTE_FIXTURE = (
    ROOT / "frontend" / "src" / "test" / "routeCapabilities.generated.json")


def test_frontend_route_capability_fixture_matches_every_backend_row_and_field():
    """前端 MSW 的 JSON 夹具必须与能力表逐行、逐字段同值（#455 复审意见 8）。

    为什么需要这条跨端守卫：前端测试跑在 jsdom 里拿不到 Python 真源，原先
    ``frontend/src/test/routeCapabilities.ts`` 手抄九行×17 字段；后端改一行、漏改
    手抄副本时组件测试仍全绿。夹具改由 ``scripts/export_route_capabilities_fixture.py``
    从 ``all_route_capabilities()`` 生成，本用例逐行逐字段（含字段声明顺序）钉住
    两端的同一份事实，任何一边单独改动都会当场报红。
    """
    import json

    fixture = json.loads(_FRONTEND_ROUTE_FIXTURE.read_text(encoding="utf-8"))
    expected = [_expected_row(capability) for capability in all_route_capabilities()]

    assert isinstance(fixture, list), "夹具应是九行描述符的数组"
    assert len(fixture) == len(expected) == 9
    assert fixture == expected
    for index, (row, expected_row) in enumerate(zip(fixture, expected)):
        assert list(row) == list(_DESCRIPTOR_FIELDS), (
            f"第 {index} 行字段集合/顺序应与 RouteCapability 声明同形："
            f"{list(row)} != {list(_DESCRIPTOR_FIELDS)}")
        assert row == expected_row
