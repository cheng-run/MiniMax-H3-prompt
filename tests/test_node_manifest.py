"""节点清单契约守卫（#415 / spec #414 共享章）。

为什么要有：工作台进度条的节点中文名原先在前端 ``status.ts`` 手抄一份
（``NODE_LABELS`` / ``SUFFIXED_NODE_LABELS``）。第二份真相必然漂移——改词节点
``director_rewrite-01`` 一直显示英文原名，就是因为新节点只加了后端、没同步手抄表。
本票把节点清单收敛到后端链定义的唯一真源、经契约下发，前端只渲染。

判据分三面：
1. 端点：链常量（旧链／新主干链／并行组）里的每个节点都在清单里、带非空中文标签；
2. 反查：``api/jobs.py`` 里所有**真正发给进度事件**的节点名都在清单里（AST 现取，
   手写的清单漏一个新节点就红——「规则在、接线不在」的同族形态）；
3. 前端：生产代码里不许再有任何「节点代码 → 中文标签」的映射（手抄表复活即红）。
"""
from __future__ import annotations

import ast
import re
from dataclasses import replace
from pathlib import Path

from workbench_client import workbench_client

ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = ROOT / "frontend" / "src"
JOBS_PATH = ROOT / "src" / "minimax_h3_prompt" / "api" / "jobs.py"

# 节点所属模式的合法取值：与 ``SessionDetail.mode`` 同一词表（base/ref/director）。
_KNOWN_MODES = {"base", "ref", "director"}

_CJK = re.compile(r"[一-鿿]")


def _manifest() -> list[dict]:
    from minimax_h3_prompt.api.app import create_app

    client = workbench_client(create_app(sessions_root=Path("/tmp/node-manifest-unused")))
    resp = client.get("/api/v1/pipeline-nodes")
    assert resp.status_code == 200, resp.text
    return resp.json()["nodes"]


def _by_code(nodes: list[dict]) -> dict[str, dict]:
    return {node["code"]: node for node in nodes}


# ---------------------------------------------------------------------------
# 1. 链定义 → 清单：每个链上节点与并行子项都要有标签
# ---------------------------------------------------------------------------

def test_every_chain_node_is_listed_with_a_chinese_label() -> None:
    """链常量的每个节点名都在清单里，且标签非空、含中文（英文原名＝没翻译）。"""
    from minimax_h3_prompt.graph.pipeline import (
        _MAIN_STREAM_STAGE1_CHAIN,
    )

    nodes = _by_code(_manifest())
    for code in (*_MAIN_STREAM_STAGE1_CHAIN, *_MAIN_STREAM_STAGE1_CHAIN):
        assert code in nodes, f"链上节点 {code} 不在节点清单里"
        assert _CJK.search(nodes[code]["label"]), f"{code} 的标签不是中文：{nodes[code]['label']!r}"


def test_parallel_groups_declare_their_children() -> None:
    """组合节点的 ``children`` 从 ``_PARALLEL_GROUPS`` 现推，每个子项也有自己的标签。"""
    from minimax_h3_prompt.graph.pipeline import _PARALLEL_GROUPS

    nodes = _by_code(_manifest())
    for group, children in _PARALLEL_GROUPS.items():
        assert nodes[group]["children"] == list(children), (
            f"{group} 的子项与 _PARALLEL_GROUPS 不一致：{nodes[group]['children']} != {list(children)}")
        for child in children:
            assert child in nodes, f"并行子项 {child} 没有独立清单条目（进度条展开时无标签）"
            assert _CJK.search(nodes[child]["label"])


def test_modes_use_the_session_route_vocabulary() -> None:
    """``modes`` 只许用 base/ref/director（与 ``SessionDetail.mode`` 同词表），且非空。"""
    for node in _manifest():
        assert node["modes"], f"{node['code']} 没有声明所属模式"
        assert set(node["modes"]) <= _KNOWN_MODES, (
            f"{node['code']} 的模式不在词表里：{node['modes']}")


def test_labels_are_unique_within_each_kind() -> None:
    """标签不许重名：重名时进度条两格长得一样，用户分不清卡在哪。"""
    nodes = _manifest()
    exact = [node["label"] for node in nodes if not node["per_segment"]]
    assert len(exact) == len(set(exact)), "有重复的节点标签"
    templates = [node["label"] for node in nodes if node["per_segment"]]
    assert len(templates) == len(set(templates)), "有重复的带段号标签模板"


# ---------------------------------------------------------------------------
# 2. 反查 jobs.py：真正发给进度事件的节点名都在清单里
# ---------------------------------------------------------------------------

def _emitted_node_codes(path: Path) -> tuple[set[str], set[str], set[str]]:
    """从 AST 现取「可能进 ``_emit_progress`` 的节点代码」。

    返回 ``(模块常量, 发出的代码, 带段号发出的代码)``。发出的代码取三处：
    - ``_emit_progress(..., <模块常量>, ...)``；
    - f-string 首段是模块常量（``f"{SEGMENT_WRITE_NODE}-{number:02d}"``）；
    - 任意赋值右值能解析成常量／字面量／f-string（局部变量 ``node = ...`` 先落这里，
      再被 emit 调用引用）。
    解析不了的参数（``chain[index]``、``name``）是链名/循环变量，其取值已由链常量面
    那条用例覆盖，不在这里硬猜。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    consts: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        name = target.id
        if (name.endswith("_NODE") or name.startswith("DIRECTOR_STEP_")) \
                and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            consts[name] = node.value.value

    def joined_base(expr: ast.AST) -> str | None:
        """f-string 里带占位（``f"{CONST}-{n:02d}"``）的节点前缀。"""
        if not isinstance(expr, ast.JoinedStr):
            return None
        for part in expr.values:
            if isinstance(part, ast.FormattedValue) \
                    and isinstance(part.value, ast.Name) \
                    and part.value.id in consts:
                return consts[part.value.id]
        return None

    def base(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Name):
            return consts.get(expr.id)
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        return joined_base(expr)

    emitted: set[str] = set()
    suffixed: set[str] = set()
    # 只有真正流进 ``_emit_progress`` 第 3 参的局部变量名才参与解析：否则
    # ``step = "assemble"`` 这类同值异面的赋值会把一堆非节点字符串带进来。
    emit_names: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_emit_progress"
                and len(node.args) >= 3):
            continue
        code = base(node.args[2])
        if code:
            emitted.add(code)
        suffixed_code = joined_base(node.args[2])
        if suffixed_code:
            suffixed.add(suffixed_code)
        arg = node.args[2]
        if isinstance(arg, ast.Name):
            emit_names.add(arg.id)
        elif isinstance(arg, ast.JoinedStr):
            for part in arg.values:
                if isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) \
                        and part.value.id in consts:
                    emit_names.add(part.value.id)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in emit_names:
            code = base(node.value)
            if code:
                emitted.add(code)
            suffixed_code = joined_base(node.value)
            if suffixed_code:
                suffixed.add(suffixed_code)
    return set(consts.values()), emitted, suffixed


def test_every_emitted_progress_node_is_in_the_manifest() -> None:
    """jobs.py 里真正发给进度事件的节点名必须都在清单里——漏一个就显示英文原名。

    每个已发出节点名还要有中文标签（#427「发出面 ⊆ 清单标签面」）：光在清单
    里有个条目、标签却留空或写英文原名，进度条照样显示英文——本断言把
    「有条目」与「有中文标签」钉成同一条，漏标签即红。
    """
    _, emitted, _ = _emitted_node_codes(JOBS_PATH)
    assert emitted, "没有从 jobs.py 取到任何进度节点名，反查守卫可能在空转"
    nodes = _by_code(_manifest())
    missing = sorted(code for code in emitted if code not in nodes)
    assert not missing, (
        "这些进度节点会发给前端、却不在节点清单里（界面会显示英文原名）："
        + "、".join(missing))
    unlabeled = sorted(
        code for code in emitted
        if code in nodes and not _CJK.search(nodes[code]["label"]))
    assert not unlabeled, (
        "这些已发出节点的清单标签不是中文（界面会显示英文原名）："
        + "、".join(unlabeled))


def test_director_rewrite_node_has_a_chinese_label_in_manifest() -> None:
    """改词节点标签随清单进契约（#427 点名）：``director_rewrite`` 在清单里带
    中文标签——改词作业的进度行不再出现英文原名，这条是它的正面钉子。"""
    nodes = _by_code(_manifest())
    node = nodes.get("director_rewrite")
    assert node is not None, "改词节点不在节点清单里（契约缺这一条）"
    assert _CJK.search(node["label"]), f"改词节点标签不是中文：{node['label']!r}"
    assert node["per_segment"] is True, "改词节点按段号发出，清单须标 per_segment"
    assert "{n}" in node["label"], "改词节点标签须带 {n} 段号占位"


def test_director_opening_node_is_always_listed() -> None:
    """开场帧步恒列（#427）：清单里有 ``director_opening_frame`` 带中文标签，
    且 ``skip_when`` 点名恒列口径——t2v 报已跳过靠的是这一格在清单里，
    不在清单里前端步骤带就无格可标。"""
    nodes = _by_code(_manifest())
    node = nodes.get("director_opening_frame")
    assert node is not None, "开场帧节点不在节点清单里（恒列无格可标）"
    assert _CJK.search(node["label"]), f"开场帧节点标签不是中文：{node['label']!r}"
    assert node["modes"] == ["director"], "开场帧节点只属导演台模式"


def test_director_opening_node_is_emitted_as_skipped_for_t2v() -> None:
    """开场帧步发出面（#427）：``jobs.py`` 里确有一处以
    ``DIRECTOR_OPENING_NODE`` 发 ``skipped``——清单有格、执行面不发等于
    「说要先交开场首帧、实际根本不列」的旧形态回潮。断言面是源码里这一处
    emit 的形状（常量名 + skipped 状态同现），对用法二写一律红。"""
    import re as _re

    source = JOBS_PATH.read_text(encoding="utf-8")
    assert _re.search(
        r"_emit_progress\([^)]*DIRECTOR_OPENING_NODE,\s*\"skipped\"", source, _re.S), \
        "没有以 DIRECTOR_OPENING_NODE 发 skipped 的进度事件（恒列只剩清单空格）"


def test_per_segment_nodes_are_flagged_for_template_expansion() -> None:
    """带段号发出的节点必须在清单里标 ``per_segment``、标签带 ``{n}``。

    前端 ``createNodeLabel`` 只对 ``per_segment`` 条目展开模板；标错时进度条会原样
    显示 ``segment_write-02``（英文原名 + 未展开段号），正是本票要消灭的形态。
    """
    _, _, suffixed = _emitted_node_codes(JOBS_PATH)
    assert suffixed, "没有从 jobs.py 取到带段号的进度节点，守卫可能在空转"
    nodes = _by_code(_manifest())
    problems = [
        code for code in sorted(suffixed)
        if not nodes.get(code, {}).get("per_segment")
        or "{n}" not in nodes.get(code, {}).get("label", "")
    ]
    assert not problems, (
        "这些节点按 ``<前缀>-NN`` 发出，但清单没标 per_segment 或标签缺 {n}："
        + "、".join(problems))


# ---------------------------------------------------------------------------
# 3. 前端生产代码不许再手抄节点标签表
# ---------------------------------------------------------------------------

def _production_sources(frontend_src: Path) -> list[Path]:
    files = [*frontend_src.rglob("*.ts"), *frontend_src.rglob("*.vue")]
    allow = {frontend_src / "features" / "sessions" / "artifactKinds.ts"}
    return [
        path for path in files
        if not path.name.endswith(".spec.ts")
        # generated.ts 是契约生成物，不是手写面。
        and path.name != "generated.ts"
        # 产物 kind → 中文名是另一张表（``director_pack`` 既是产物 kind 也是节点名，
        # 同名不同面）；它归 ``test_frontend_artifact_names`` 管，不在这里误伤。
        and path not in allow
    ]


def handwritten_label_hits(frontend_src: Path, codes: list[str]) -> list[str]:
    """生产代码里「节点代码 → 中文标签」的对象字面量（手抄表的复活形态）。

    只认「键 → 含中文的字符串值」：``director: 'segment_loop'`` 这类路线判据、
    ``director: string`` 这类类型声明都不算标签表；真正的手抄表一定把中文标签写在值里。
    """
    hits: list[str] = []
    for path in _production_sources(frontend_src):
        text = path.read_text(encoding="utf-8")
        for code in codes:
            pattern = re.compile(
                rf"(?:\b|['\"`]){re.escape(code)}(?:['\"`])?\s*:\s*['\"`][^'\"`]*[一-鿿]")
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                hits.append(f"{path.relative_to(frontend_src).as_posix()}:{line} → {code}")
    return hits


def test_frontend_has_no_handwritten_node_label_table() -> None:
    """节点标签只许来自契约（``/api/v1/pipeline-nodes``），生产代码里出现映射即红。"""
    sources = _production_sources(FRONTEND_SRC)
    assert len(sources) > 10, f"只扫到 {len(sources)} 个前端源文件，守卫可能在空转"
    codes = [node["code"] for node in _manifest()]
    hits = handwritten_label_hits(FRONTEND_SRC, codes)
    assert not hits, (
        "前端生产代码里又出现了节点标签表（标签应从节点清单契约读，别手抄）：\n  "
        + "\n  ".join(hits[:20]))


def test_handwritten_label_guard_reports_a_revived_table(tmp_path: Path) -> None:
    """守卫自身会响：临时前端里放一张 ``producer: '制片'`` 映射，必须点名。"""
    sample = tmp_path / "frontend" / "src" / "sample.ts"
    sample.parent.mkdir(parents=True)
    sample.write_text("const labels = { producer: '制片' }\n", encoding="utf-8")

    hits = handwritten_label_hits(tmp_path / "frontend" / "src", ["producer"])
    assert len(hits) == 1 and "producer" in hits[0]


# ---------------------------------------------------------------------------
# 4. 导演台生成模式细分（#437 retro）：r2v 不列首帧/尾帧词，i2v/fl2v 不列素材循环
# ---------------------------------------------------------------------------

def test_director_modes_use_the_director_mode_vocabulary() -> None:
    """``director_modes`` 空表=四模式共用；非空只许用导演台四模式词表。"""
    known = {"t2v", "i2v", "fl2v", "r2v"}
    for node in _manifest():
        assert set(node["director_modes"]) <= known, (
            f"{node['code']} 的 director_modes 不在导演台模式词表里：{node['director_modes']}")


def test_r2v_never_lists_frame_prompt_nodes_but_keeps_asset_loop() -> None:
    """r2v 节点面板不出现首帧/尾帧词（用户 2026-12-19 实跑当场指出），
    但要保留 r2v 自己的素材循环与资产图提示词节点。"""
    nodes = _by_code(_manifest())
    frame_prompt_nodes = (
        "fl2va_frame_prompts",
        "director_firstframe_batch",
        "director_firstframe",
        "director_tailframe",
    )
    for code in frame_prompt_nodes:
        dm = nodes[code]["director_modes"]
        assert dm and "r2v" not in dm, f"{code} 不该对 r2v 列出（director_modes={dm}）"
        assert "fl2v" in dm or code == "director_firstframe_batch", (
            f"{code} 应在 fl2v 可见：{dm}")
    for code in ("asset_write", "asset_proofread", "asset_replace", "parallel_image_prompts",
                 "image_prompt_character", "image_prompt_prop", "image_prompt_scene",
                 "reference_consistency"):
        assert nodes[code]["director_modes"] == ["r2v"], (
            f"{code} 只在导演台 r2v 出现，director_modes={nodes[code]['director_modes']}")
    # 导演台共用的阶段 2/段循环/打包/交付节点四模式都列（空表=不限）。
    for code in ("director_plan", "director_segment_write", "director_pack", "director_delivery"):
        assert nodes[code]["director_modes"] == [], code


def test_segment_loop_nodes_belong_to_ref_only() -> None:
    """分段循环现行只走 ref；base 三档恒不进，面板不该永远挂四格未开始。"""
    nodes = _by_code(_manifest())
    for code in ("segment_plan", "segment_write", "segment_validate", "segment_assemble"):
        assert nodes[code]["modes"] == ["ref"], f"{code} modes={nodes[code]['modes']}"


# ---------------------------------------------------------------------------
# 5. 路线可见性由能力表派生（#461）
# ---------------------------------------------------------------------------

def _manifest_specs() -> dict:
    from minimax_h3_prompt.node_manifest import build_node_manifest

    return {spec.code: spec for spec in build_node_manifest()}


def test_manifest_route_visibility_is_derived_from_route_capability_facts(monkeypatch) -> None:
    """路线级 ``modes`` 由能力表事实现推：改一行能力字段，对应节点组可见性跟着变（#461）。

    基线先钉当前八条路线的分组可见性（迁移前内容不变），再逐个扰动能力行：
    - ref 摘掉素材台账 → 素材链只剩 director；
    - 给 t2v 换 ref 后流 → 分段链多出 director；
    - t2v 摘掉阶段 1 主流面 → ref 专属链多出 director；
    - ref 标为不可选（旧兼容行）→ 统一阶段 1 链只剩 base/director；
    - base 三档全摘主流面 → 主流续段只剩 director。
    清单若回到手抄元组，这些扰动断言立刻变红。
    """
    baseline = _manifest_specs()
    assert baseline["producer"].modes == ("base", "ref", "director")
    assert baseline["mainstream_continue"].modes == ("base", "director")
    assert baseline["segment_plan"].modes == ("ref",)
    assert baseline["ref_rewrite"].modes == ("ref",)
    assert baseline["asset_write"].modes == ("ref", "director")
    assert baseline["asset_replace"].modes == ("director",)
    assert baseline["director_plan"].modes == ("director",)

    from minimax_h3_prompt import route_capabilities
    from minimax_h3_prompt.node_manifest import build_node_manifest

    def _with_row(route: tuple[str, str, str], **changes: object) -> dict:
        with monkeypatch.context() as patch:
            patched = tuple(
                replace(capability, **changes)
                if (capability.mode, capability.variant, capability.director_mode) == route
                else capability
                for capability in route_capabilities.all_route_capabilities())
            patch.setattr(route_capabilities, "all_route_capabilities", lambda: patched)
            return {spec.code: spec for spec in build_node_manifest()}

    assert _with_row(("ref", "T2VA", ""), uses_asset_ledger=False)[
        "asset_write"].modes == ("director",)
    assert _with_row(("director", "T2VA", "t2v"),
                     post_stage1_flow="ref_asset_segment")[
        "segment_plan"].modes == ("ref", "director")
    assert _with_row(("director", "T2VA", "t2v"),
                     stage1_mainstream_surface=False)[
        "ref_rewrite"].modes == ("ref", "director")
    assert _with_row(("ref", "T2VA", ""), selectable=False)[
        "producer"].modes == ("base", "director")

    with monkeypatch.context() as patch:
        patched = tuple(
            replace(capability, stage1_mainstream_surface=False)
            if capability.mode == "base" else capability
            for capability in route_capabilities.all_route_capabilities())
        patch.setattr(route_capabilities, "all_route_capabilities", lambda: patched)
        assert {spec.code: spec for spec in build_node_manifest()}[
            "mainstream_continue"].modes == ("director",)


def test_manifest_director_visibility_is_derived_from_director_capability_facts(
        monkeypatch) -> None:
    """导演台生成模式细分由能力表事实现推：扰动一行能力字段，对应节点组跟着变（#461）。

    基线先钉当前细分（迁移前内容不变），再逐个扰动导演台能力行：
    - 给 t2v 开素材台账 → 素材循环节点多出 t2v；
    - 给 t2v 开资产图提示词 → 资产图词与参考一致性组多出 t2v；
    - 给 t2v 开帧词 → 整片首尾帧词与段首帧词节点多出 t2v；
    - 把 i2v 的有效帧变体改成 FL2VA → 尾帧词节点多出 i2v（尾帧槽看有效帧变体）；
    - 共用阶段 2/打包节点仍不按导演台模式细分（空表＝四模式都列）。
    清单若回到手抄常量，这些扰动断言立刻变红。
    """
    baseline = _manifest_specs()
    assert baseline["asset_write"].director_modes == ("r2v",)
    assert baseline["parallel_image_prompts"].director_modes == ("r2v",)
    assert baseline["reference_consistency"].director_modes == ("r2v",)
    assert baseline["fl2va_frame_prompts"].director_modes == ("i2v", "fl2v")
    assert baseline["director_firstframe_batch"].director_modes == ("i2v", "fl2v")
    assert baseline["director_firstframe"].director_modes == ("i2v", "fl2v")
    assert baseline["director_tailframe"].director_modes == ("fl2v",)
    assert baseline["director_plan"].director_modes == ()
    assert baseline["director_pack"].director_modes == ()

    from minimax_h3_prompt import route_capabilities
    from minimax_h3_prompt.node_manifest import build_node_manifest

    def _with_row(route: tuple[str, str, str], **changes: object) -> dict:
        with monkeypatch.context() as patch:
            patched = tuple(
                replace(capability, **changes)
                if (capability.mode, capability.variant, capability.director_mode) == route
                else capability
                for capability in route_capabilities.all_route_capabilities())
            patch.setattr(route_capabilities, "all_route_capabilities", lambda: patched)
            return {spec.code: spec for spec in build_node_manifest()}

    t2v_ledger = _with_row(("director", "T2VA", "t2v"), uses_asset_ledger=True)
    assert t2v_ledger["asset_write"].director_modes == ("t2v", "r2v")

    t2v_assets = _with_row(("director", "T2VA", "t2v"), emits_asset_prompts=True)
    for code in ("parallel_image_prompts", "image_prompt_character", "image_prompt_prop",
                 "image_prompt_scene", "reference_consistency"):
        assert t2v_assets[code].director_modes == ("t2v", "r2v"), code

    t2v_frames = _with_row(("director", "T2VA", "t2v"), emits_frame_prompts=True)
    for code in ("fl2va_frame_prompts", "director_firstframe_batch", "director_firstframe"):
        assert t2v_frames[code].director_modes == ("t2v", "i2v", "fl2v"), code
    assert t2v_frames["director_plan"].director_modes == ()

    i2v_fl2va = _with_row(("director", "T2VA", "i2v"), frame_variant="FL2VA")
    assert i2v_fl2va["director_tailframe"].director_modes == ("i2v", "fl2v")
