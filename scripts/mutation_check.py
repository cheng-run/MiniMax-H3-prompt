"""变异检验：守卫测试真的会咬人吗（体检 §9 未验证项 / P6）。

「永不为红＝没有」。一条守卫用例在**没有实现**时照样绿，说明它守的不是它声称
的那件事；本仓已经吃过一次（``check.sh`` 的输出接 ``| tail``，红的检查显示成绿）。

做法很小：登记一组「把关键实现改坏」的变异，逐个应用 → 跑指定用例 → 还原。
用例必须红（=变异被杀死）；用例仍绿＝这条守卫是摆设。

```bash
uv run python scripts/mutation_check.py            # 全部
uv run python scripts/mutation_check.py --only ffmpeg_shell
uv run python scripts/mutation_check.py --path route_query   # 只跑该目标文件名下的变异（retro 2026-12-22）
```

约束：

- 还原用**字节**写回（原文 ``read_bytes`` → ``write_bytes``），不走 ``git checkout``：
  脏工作区与未跟踪文件都能跑（``check.sh full`` 现在会跑它），未提交的改动不受影响；
- 每条变异都声明 ``old`` 在文件里**恰好出现一次**（多处出现说明锚点选错了，
  会用错地方）；锚点会随重构复制而失效——失效时报「出现 N 次」，就是这条变异
  已经不再守任何东西的信号；
- 无论用例结果如何都还原（``finally``），还原后逐字节核对与原文相同。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Mutation:
    name: str
    path: str
    old: str
    new: str
    tests: tuple[str, ...]
    why: str
    # 行尾本身就是被测对象时置 False。默认会先把锚点按 LF 归一、写完再补回 CRLF，
    # 那会把「CRLF → LF」这类变异当场抵消掉，变异报「存活」而守卫其实好好的。
    normalize_newlines: bool = True
    # 运行目标：默认 pytest；``vitest`` 时 ``tests`` 写
    # ``<spec 相对 frontend/ 的路径>::<测试名>``，由前端 node_modules 里的 vitest 执行。
    runner: str = "pytest"


class MutationSkipped(RuntimeError):
    """运行环境缺失（例如前端依赖未安装）：既不算杀死也不算存活。"""


MUTATIONS: tuple[Mutation, ...] = (
    Mutation(
        "changed_paths_ignores_branch_commits",
        "scripts/check.sh",
        '    if [ -n "$base" ]; then\n'
        '      git diff --name-only --diff-filter=ACMR "$base" HEAD -- "$@"\n'
        '    fi',
        '    if false; then\n'
        '      git diff --name-only --diff-filter=ACMR "$base" HEAD -- "$@"\n'
        '    fi',
        ("tests/test_check_changed_paths.py"
         "::test_committed_changes_on_a_branch_are_in_scope",),
        "变更集漏掉已提交的改动＝提交后跑 fast 静默跳过 mypy/前端/契约守卫"
        "（2026-11-14，#253 复审拿到假绿）",
    ),
    Mutation(
        "ref_stage1_brief_injects_ledger_refs",
        "src/minimax_h3_prompt/api/jobs.py",
        "        return session.brief\n"
        "\n    def _execute_stage1",
        "        return self._ref_brief(session)\n"
        "\n    def _execute_stage1",
        ("tests/test_api_asset_loop.py::"
         "test_ref_stage1_never_sees_the_ledger_as_brief_refs",),
        "阶段 1 拿回注入的 refs ＝ ``ref_asset_registry`` 走「用户登记为准」，"
        "设计师清单被绕过、素材集合退回用户预置（D7 修订 #279 的死锁原形）",
    ),
    Mutation(
        "usage_off",
        "src/minimax_h3_prompt/model_factory.py",
        "        ),\n        max_retries=_LLM_MAX_RETRIES,\n        streaming=True,\n"
        "        stream_usage=True,\n    )",
        "        ),\n        max_retries=_LLM_MAX_RETRIES,\n        streaming=True,\n"
        "        stream_usage=False,\n    )",
        ("tests/test_external_contracts.py::test_gateway_client_asks_for_streaming_and_usage_together",),
        "关掉 usage 上报会让成本表记 0 且不报错（2026-10-21 实测）",
    ),
    Mutation(
        "artifact_size_limit_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "ARTIFACT_MAX_BYTES = 1024 * 1024",
        "ARTIFACT_MAX_BYTES = 64 * 1024 * 1024",
        ("tests/test_api_artifacts.py::test_text_artifact_over_one_mib_is_413",),
        "文本读取上限失守＝大产物把内存与响应体一起拖爆，413 专用码永不出现",
    ),
    Mutation(
        "artifact_segment_pattern_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "_SEGMENT_PROMPT_FILENAME = r\"(?:shot|segment)-\\d{2}\\.md\"",
        "_SEGMENT_PROMPT_FILENAME = r\"(?:shot|segment)-\\d{2}\\.txt\"",
        ("tests/test_artifact_registry.py::test_segment_prompt_is_listed_and_readable",),
        "模式失效＝段提示词既不出现在清单里也读不出来，#245 的整条链静默归零",
    ),
    Mutation(
        "artifact_scan_skips_the_resolver",
        "src/minimax_h3_prompt/workbench_store.py",
        "            if artifact_spec(name) is not None:\n"
        "                names.add(name)",
        "            names.add(name)",
        ("tests/test_artifact_registry.py::"
         "test_files_outside_the_pattern_are_neither_listed_nor_readable",),
        "清单扫描绕开解析函数＝segments/ 下 plan.json、shot-ledger.jsonl 一并当成产物，"
        "「算不算产物」出现第二份判据",
    ),
    Mutation(
        "artifact_bridge_frame_pattern_off",
        "src/minimax_h3_prompt/workbench_store.py",
        '_BRIDGE_FRAME_SUFFIX = "-start.png"',
        '_BRIDGE_FRAME_SUFFIX = "-begin.png"',
        ("tests/test_artifact_registry.py::test_bridge_frame_is_listed_with_its_kind",
         "tests/test_artifact_registry.py::"
         "test_bridge_frame_content_returns_png_bytes_and_supports_range"),
        "桥接帧模式失效＝剥出的尾帧既不出现在清单里也读不出来，"
        "段卡片按产物名永远取不到本段起点图（#277）",
    ),
    # 下面两条仍是 pytest 源码守卫（#278）：前者是前后端**跨语言**命名一致，
    # vitest 读不到后端的 Python 常量；后者钉的是「有意不进产物分区」的意图，
    # 现有组件用例对未分组 kind 默认通过、杀不死它。
    Mutation(
        "frontend_bridge_frame_name_drifts",
        "frontend/src/features/sessions/artifactKinds.ts",
        "padStart(2, '0')}-start.png`",
        "padStart(2, '0')}-begin.png`",
        ("tests/test_frontend_bridge_frame.py::"
         "test_frontend_bridge_frame_name_matches_the_backend",),
        "前端桥接帧名与后端登记表漂移＝段卡片按名字永远取不到起点图，"
        "两端各自绿着（#277 复审 F5）",
    ),
    Mutation(
        "frontend_bridge_frame_leaves_the_segment_panel",
        "frontend/src/features/sessions/artifactKinds.ts",
        "const SEGMENT_LOCAL_KINDS = new Set(['segment_injection_card', 'bridge_frame'])",
        "const SEGMENT_LOCAL_KINDS = new Set(['segment_injection_card'])",
        ("tests/test_frontend_bridge_frame.py::"
         "test_bridge_frame_is_registered_as_a_segment_local_kind",),
        "桥接帧不再被标成分段本地 kind＝同一张图同时出现在分段与产物两个分区，"
        "现有组件用例仍绿（#277 复审 F6）",
    ),
    Mutation(
        "frontend_segment_start_frame_off_by_one",
        "frontend/src/features/sessions/SegmentsTab.vue",
        "bridgeFrameName(index - 1)",
        "bridgeFrameName(index)",
        ("src/features/sessions/SegmentsTab.spec.ts"
         "::按剥帧段号差一位取图：第 3 段取 shot-02，不取 shot-03",),
        "段卡片取本段尾帧而不是上一段剥帧＝第 N 段的起点图错一位（segment-NN-start.png 的"
        "语义就是这样断的；#277 复审 F7 / #278 改成真实组件用例）",
        runner="vitest",
    ),
    Mutation(
        "frontend_clarification_retry_does_not_refetch",
        "frontend/src/features/sessions/SessionCreateForm.vue",
        # 锚点只圈**守卫本身**，不带函数签名：给这个函数加注释、改签名或调折行时，
        # 锚点不该跟着 0 命中（收窄前是全函数头 4 行；这只守重入守卫这一件事，
        # 签名那半行不承载「点了不重拉」这个行为）。
        "  if (submitting.value || clarificationRetrying.value) {\n"
        "    return\n"
        "  }",
        "  if (true) {\n"
        "    return\n"
        "  }",
        ("src/features/sessions/SessionCreateForm.spec.ts"
         "::点重试会重新拉取澄清问题并展开面板",),
        "重试按钮点了不重拉＝失败态仍然只有一个出口（刷新整页重填表单），"
        "按钮成了摆设（spec #356 缝 4）",
        runner="vitest",
    ),
    Mutation(
        "frontend_clarification_failure_survives_plot_edit",
        "frontend/src/features/sessions/SessionCreateForm.vue",
        "    if (clarificationStage.value === 'failed') {\n"
        "      clarificationStage.value = 'idle'\n"
        "      clarificationNotice.value = null\n"
        "    }",
        "    if (clarificationStage.value === 'failed') {\n"
        "      clarificationNotice.value = null\n"
        "    }",
        ("src/features/sessions/SessionCreateForm.spec.ts"
         "::失败态下改剧情复位到空闲态：再点创建会重新拉问题而不是直接建会话",),
        "改剧情不复位失败态＝用户改了主题再点创建仍带着旧失败态直接建会话，"
        "重试按钮只治了一半（spec #356 缝 4 的隐藏出口）",
        runner="vitest",
    ),
    Mutation(
        "frontend_canvas_snap_truncates_instead_of_rounding",
        "frontend/src/features/sessions/canvas.ts",
        "  const snapped = Math.floor((Math.trunc(value) + align / 2) / align) * align",
        "  const snapped = Math.trunc(value / align) * align",
        ("src/features/sessions/canvas.spec.ts"
         "::snapCanvasSide 与后端 snap_film_size 同一组数字",),
        "前端改成向下截断＝界面说「实际执行 1920×1056」，服务端落 1920×1088，"
        "用户按界面看到的数字去核对节点永远对不上（spec #363 US4）",
        runner="vitest",
    ),
    Mutation(
        "session_detail_leaks_stage_state",
        "src/minimax_h3_prompt/workbench_store.py",
        "    artifacts: list[ArtifactInfo] = Field(default_factory=list)\n"
        "    # 素材是目录现扫的结果，与产物同款（#222 §5.3）：不进快照、不占会话状态写入。\n",
        "    artifacts: list[ArtifactInfo] = Field(default_factory=list)\n"
        "    stage_state: dict[str, Any] = Field(default_factory=dict)\n"
        "    # 素材是目录现扫的结果，与产物同款（#222 §5.3）：不进快照、不占会话状态写入。\n",
        ("tests/test_api_action_items.py::test_stage_state_never_crosses_the_api_boundary",),
        "详情快照把 stage_state 带出去＝内部 state 键变成对外契约，产物白名单与 1 MiB 边界一起失效",
    ),
    Mutation(
        "range_end_not_clamped",
        "src/minimax_h3_prompt/api/media.py",
        "    return start, min(end, size - 1)",
        "    return start, end",
        ("tests/test_api_media.py::test_single_range_forms_return_206",),
        "结束位置不截到文件尾＝Content-Range 与 Content-Length 声称的字节数多于实际发出的",
    ),
    Mutation(
        "range_416_without_content_range",
        "src/minimax_h3_prompt/api/media.py",
        '    response.headers["Content-Range"] = f"bytes */{size}"',
        '    response.headers["X-File-Size"] = f"bytes */{size}"',
        ("tests/test_api_media.py::test_unsatisfiable_or_malformed_ranges_are_416",),
        "416 少了 Content-Range: bytes */len＝客户端拿不到文件多大，没法重新挑范围",
    ),
    Mutation(
        "continuity_cut_true",
        "src/minimax_h3_prompt/director/pack.py",
        '        "refVideos": [],\n        "continuityFromPrev": segment.guided,\n'
        '        "refImageSize": settings.ref_image_size,',
        '        "refVideos": [],\n        "continuityFromPrev": True,\n'
        '        "refImageSize": settings.ref_image_size,',
        ("tests/test_director_pack.py::test_camera_cut_segment_ships_continuity_from_prev_false",),
        "切镜段被写成续接＝插件导入后静默续上上一段（#142 的真身）",
    ),
    Mutation(
        "director_frame_tolerance_zero",
        "src/minimax_h3_prompt/director/companion.py",
        "DIRECTOR_FRAME_TOLERANCE = 5",
        "DIRECTOR_FRAME_TOLERANCE = 0",
        ("tests/test_api_director_segments.py::"
         "test_default_tolerance_comes_from_the_constant",),
        "容差归零＝相位对齐裁尾的合法形态被当成贴错段（2026-10-31 现场 226 帧）",
    ),
    Mutation(
        "director_visual_decision_not_injected",
        "src/minimax_h3_prompt/director/prompts.py",
        "    return _context_block(ctx.visual_decision)",
        '    return ""',
        ("tests/test_director_prompts.py::"
         "test_visual_decision_reaches_batch_first_write_and_rewrite_requests",),
        "画面决策块不注入＝阶段 1 的镜头评审锁定与画面细化回不到写段请求"
        "（#297 缺口的原形：模型只剩分镜表摘要）",
    ),
    Mutation(
        "director_revision_context_not_wired",
        "src/minimax_h3_prompt/ui/wizard_director.py",
        '        "revision_context": render_revision_context(state),',
        '        "revision_context": "",',
        ("tests/test_director_prompts.py::"
         "test_wizard_director_flow_passes_revision_context_into_write_requests",),
        "修订块不接线＝用户在对话里提的累积要求到不了导演台写段请求"
        "（组装会拼、调用方没传，本仓反复栽的那一处）",
    ),
    Mutation(
        "director_shot_table_not_sliced",
        "src/minimax_h3_prompt/director/prompts.py",
        "    excerpt, sliced = window_shot_excerpt(\n"
        "        ctx.shot_table, ctx.start_s, ctx.start_s + ctx.duration_s)\n",
        "    excerpt, sliced = ctx.shot_table, True\n",
        ("tests/test_director_prompts.py::"
         "test_shot_table_block_carries_only_the_shots_inside_the_segment_window",),
        "分镜表不切片＝整张表原样下发，模型要自己找时间窗、窗口外的镜头细节"
        "串进本段（#301 缺口的原形）",
    ),
    Mutation(
        "director_context_block_empty_leaks_blank_lines",
        "src/minimax_h3_prompt/director/prompts.py",
        '    return f"\\n{body}\\n" if body else ""',
        '    return f"\\n{body}\\n"',
        ("tests/test_director_prompts.py::"
         "test_context_block_returns_nothing_for_blank_input",),
        "空值契约失效＝空串/纯空白也渲染成块，请求里多出空块与空行"
        "（请求字节随阶段 1 有没有产物漂，#298 AC2 消失）",
    ),
    Mutation(
        "director_request_block_order_swapped",
        "src/minimax_h3_prompt/director/prompts.py",
        "    _request_revision_block,\n"
        "    _request_film_end_block,\n"
        "    _request_story_block,\n",
        "    _request_film_end_block,\n"
        "    _request_story_block,\n"
        "    _request_revision_block,\n",
        ("tests/test_director_prompts.py::"
         "test_segment_request_places_revision_after_images_and_before_story",),
        "块的唯一顺序真源被改坏＝用户累积修订跑到剧情概述之后，"
        "「越靠近产出的越靠后」这条顺序约束消失（#297 AC 的顺序断言变摆设）",
    ),
    Mutation(
        "director_visual_decision_not_threaded",
        "src/minimax_h3_prompt/api/jobs.py",
        "                revision_context=context.revision_context,\n"
        "                visual_decision=context.visual_decision,\n",
        "                revision_context=context.revision_context,\n"
        '                visual_decision="",\n',
        ("tests/test_api_director_planning.py::"
         "test_director_write_context_threads_the_two_request_blocks",),
        "写段出口不取上下文的画面决策块＝阶段 1 的镜头评审锁定与画面细化"
        "回不到续跑补写的请求（「会拼、没传」本仓反复栽的那一处）",
    ),
    Mutation(
        "director_visual_decision_ignores_window_shots",
        "src/minimax_h3_prompt/director/prompts.py",
        "    return lambda segment: _visual_decision_block_for_request(\n"
        "        state, window_shot_numbers(shot_table, segment.start_s, segment.end_s))\n",
        "    return lambda segment: _visual_decision_block_for_request(state)\n",
        ("tests/test_director_prompts.py::"
         "test_visual_decision_source_renders_the_block_per_segment_window",),
        "不喂本段窗口镜头号＝块首纪律退回「本段时间窗内的镜头」，"
        "请求里不再点名本段该写哪几镜（#299 的按段约束消失）",
    ),
    Mutation(
        "asset_modes_drop_r2v",
        # #456：九行表是路线能力唯一住户，r2v 行的 emits_asset_prompts 直接声明事实。
        "src/minimax_h3_prompt/route_capabilities.py",
        '        emits_asset_prompts=True, uses_asset_ledger=True, frame_variant="",\n',
        '        emits_asset_prompts=False, uses_asset_ledger=True, frame_variant="",  '
        "# 变异：r2v 不产资产图提示词\n",
        ("tests/test_route_matrix.py",),
        "r2v 不再产出资产图提示词＝导演台 r2v 段没有参考素材",
    ),
    Mutation(
        "route_capabilities_imports_brief_parser",
        # #456：能力表必须是最底层纯模块，反向 import brief_parser 会把环换个方向
        # 并把模型/磁盘依赖拖进查询；放 TYPE_CHECKING 里只为让运行时能正常导入。
        "src/minimax_h3_prompt/route_capabilities.py",
        "from typing import Protocol\n",
        "from typing import TYPE_CHECKING, Protocol\n"
        "if TYPE_CHECKING:  # 变异：反向 import brief_parser\n"
        "    from .brief_parser import Brief\n",
        ("tests/test_import_boundaries.py::"
         "test_route_capabilities_is_a_pure_leaf_module",),
        "route_capabilities 反向 import brief_parser＝纯 module 边界被打破",
    ),
    Mutation(
        "director_rewrite_scope_not_threaded",
        "src/minimax_h3_prompt/director/prompts.py",
        '        label=f"第 {segment.index} 段导演台改词", registry=registry,\n'
        '        budget=budget, kinds=kinds, film_lock=film_lock)',
        '        label=f"第 {segment.index} 段导演台改词", registry=(),\n'
        '        budget=None, kinds=None, film_lock=film_lock)',
        ("tests/test_director_prompts.py::"
         "test_r2v_rewrite_recomputes_segment_subset_and_returns_record",
         "tests/test_director_prompts.py::"
         "test_r2v_rewrite_rejects_out_of_budget_picture_by_slot"),
        "改词器不接台账与预算＝子集不重裁、预算外引用直通（#433 堵洞的原形："
        "改词路径没有把事实递进循环）",
    ),
    Mutation(
        "director_rewrite_reconcile_disabled",
        "src/minimax_h3_prompt/director/prompts.py",
        '                              if int(row["original"]) not in registered]',
        '                              if False]',
        ("tests/test_director_prompts.py::"
         "test_r2v_rewrite_rejects_broken_picture_reconciliation",),
        "台账对账被关＝模型编的悬空槽号被当未登记素材收进子集静默放行（#433）",
    ),
    Mutation(
        "director_rewrite_preserve_disabled",
        "src/minimax_h3_prompt/director/prompts.py",
        '            if actual.get(name, "") != expected.get(name, "")]',
        '            if False]',
        ("tests/test_director_prompts.py::"
         "test_r2v_rewrite_rejects_tampered_preserved_sections",),
        "保留面逐字断言被关＝定义块与保留分析被顺手改掉也照样落盘（#433）",
    ),
    Mutation(
        "schema_key_removed",
        "src/minimax_h3_prompt/graph/state.py",
        "    asset_proofreads: dict\n",
        "",
        ("tests/test_state_contract.py",),
        "state 键漏声明＝节点读不到它（LangGraph 只搬声明过的键）",
    ),
    Mutation(
        "user_error_not_value_error",
        "src/minimax_h3_prompt/errors.py",
        "class UserInputError(ValueError, H3Error):",
        "class UserInputError(H3Error):",
        ("tests/test_errors.py::test_classified_errors_stay_catchable_as_builtin_types",),
        "新异常不继承 ValueError＝存量 except ValueError 静默漏掉它",
    ),
    Mutation(
        "parallel_overwrite_allowed",
        "src/minimax_h3_prompt/graph/nodes.py",
        '        if key in merged and not _same_value(merged[key], value):',
        '        if False and key in merged and not _same_value(merged[key], value):',
        ("tests/test_parallel_merge.py::test_parallel_nodes_may_not_silently_overwrite_a_shared_key",),
        "撤掉并行组共享键守卫＝后写者静默覆盖（2026-10-25 探针形态）",
    ),
    Mutation(
        "adr_ref_dangling",
        "src/minimax_h3_prompt/asset_loop.py",
        "# 直调路径的角色名（issue #71 / ADR 0019）",
        "# 直调路径的角色名（issue #71 / ADR 0099）",
        ("tests/test_adr_guard.py::test_every_referenced_adr_exists",),
        "引用不存在的 ADR 号＝悬空指针，没有任何守卫会报（#143 抓到过三处）",
    ),
    Mutation(
        "dangling_ref_ignores_missing_path",
        "scripts/check_dangling_refs.py",
        "        if not _resolve(cited, tracked):\n            bad.append(f\"{relative} -> 路径不存在: {cited}\")",
        "        if False:\n            bad.append(f\"{relative} -> 路径不存在: {cited}\")",
        ("tests/test_dangling_refs_guard.py::test_scan_catches_a_missing_path",),
        "路径存在性判定恒真＝死规则守卫永不报红，"
        "规范指着已删模块也不会有人知道（2026-11-27 手工查出 15 处即此形态）",
    ),
    Mutation(
        "adr_status_missing",
        "docs/adr/0001-stage2-checkpoint.md",
        "> **状态（2026-11-02 复核）**：",
        "> 状态：",
        ("tests/test_adr_guard.py::test_every_adr_has_a_well_formed_status_line",),
        "删掉状态行＝「哪份还被取代」再也机读不出来",
    ),
    Mutation(
        "first_frame_slot_ignored",
        "src/minimax_h3_prompt/director/frames.py",
        "    return IMAGE_FIRST in give_images_for(segment_type, mode)",
        "    return False",
        ("tests/test_director_first_frame_slot.py",),
        "首帧槽判据恒假＝fl2v 切镜段不再产首帧词，r2v 的误触也被掩盖（#145）",
    ),
    Mutation(
        "frame_meta_model_dropped",
        "src/minimax_h3_prompt/director/tailframe.py",
        '            "model": model,\n',
        '            "model": "",\n',
        ("tests/test_director_tailframe.py::test_tailframe_sidecar_records_model_segment_and_input_fingerprints",),
        "sidecar 不记模型＝换 frame: 后旧尾帧词被静默复用（#153）",
    ),
    Mutation(
        "static_branch_disabled",
        "src/minimax_h3_prompt/director/tailframe.py",
        '    return bool(_STATE_CHANGE.search(str(end_hook or "")))',
        "    return False",
        ("tests/test_director_tailframe.py::test_static_segment_accepts_state_change_plus_a_named_relation",),
        "静态分支永不生效＝静态 ending 仍被逼写 A→B 位移（#150）",
    ),
    Mutation(
        "blocked_by_rejected",
        "src/minimax_h3_prompt/director/tailframe.py",
        '    r"blocked by|occluded by|obscured by|hidden behind|"',
        '    r"occluded by|obscured by|hidden behind|"',
        ("tests/test_director_tailframe.py::test_displacement_accepts_blocked_by_in_both_languages",),
        "位移锚点不认 blocked by＝合法的遮挡写法被重写（#150）",
    ),
    Mutation(
        "legacy_zimage_alias_dropped",
        "src/minimax_h3_prompt/image_config.py",
        "    return LEGACY_IMAGE_MODEL_ALIASES.get(key, key)",
        "    return key",
        ("tests/test_canvas.py::test_legacy_zimage_canvas_key_still_reads",),
        "别名归一失效＝旧画布键 zimage 读不出，旧会话的画布静默回落默认表（#144 D）",
    ),
    Mutation(
        "krea2_edit_route_claimed",
        # #375：把 krea2 冒充成「有参考图编辑通路」，尾帧就会给它发一份它做不到的编辑
        # 纪律（或读到不存在的 krea2_edit.md 才报「缺少文件」）——拒绝必须来自
        # EDIT_CAPABLE_MODELS 这一处显式声明，而不是等到下一跳缺文件。
        "src/minimax_h3_prompt/tools/image_prompt_discipline.py",
        'EDIT_CAPABLE_MODELS = frozenset({"z_image", "qwen", "moss"})',
        'EDIT_CAPABLE_MODELS = frozenset({"z_image", "qwen", "moss", "krea2"})',
        ("tests/test_image_model_discipline.py::test_krea2_has_no_edit_discipline_and_says_why",),
        "krea2 被当成有编辑通路＝给一个没有图生图链路的模型发编辑纪律，"
        "拒绝退化成「缺少文件」（#375）",
    ),
    Mutation(
        "edit_capable_hint_hardcodes_the_list",
        # #374 复审（2026-12-01）：拒绝文案一度字面写「（z_image / qwen / moss）」。
        # 退回字面清单时，守卫必须红——增删有编辑通路的档位后，报错行会继续推荐一份
        # 过期名单，而它看上去完全正常。
        "src/minimax_h3_prompt/tools/image_prompt_discipline.py",
        '        choices = " / ".join(sorted(EDIT_CAPABLE_MODELS))',
        '        choices = "z_image / qwen / moss"',
        ("tests/test_image_model_discipline.py::"
         "test_the_edit_capable_hint_is_derived_from_the_constant",),
        "编辑档拒绝文案重抄档位清单＝增删档位后推荐一份过期名单（#374 复审）",
    ),
    Mutation(
        "krea2_family_label_dropped",
        # #375：家族标签表少一条不是静默回落而是 KeyError——画布行/帧请求/概览行
        # 都直接索引这张表。删掉 krea2 行，画布端点那条用例必须红。
        "src/minimax_h3_prompt/generation.py",
        '    "krea2": "Krea 2 Turbo",\n}',
        "}",
        ("tests/test_api_canvas.py::test_canvas_presets_include_every_family_including_krea2",),
        "家族标签表漏 krea2＝画布行/帧请求渲染 krea2 时 KeyError（#375）",
    ),
    Mutation(
        "draft_tier_note_key_typo",
        # #374 复审（2026-12-01）：草稿档警示表按模型查，键写错（krea2 → krea_2）时
        # ``described`` 永远查不到警示，终端行看上去完全正常——与 LICENSE_NOTES 的
        # 「加第二档受限模型时静默不再提示」是同一形态。键必须落在 IMAGE_MODEL_KEYS 里。
        "src/minimax_h3_prompt/image_routing.py",
        'DRAFT_TIER_NOTES: Mapping[str, str] = {"krea2": KREA2_DRAFT_WARNING}',
        'DRAFT_TIER_NOTES: Mapping[str, str] = {"krea_2": KREA2_DRAFT_WARNING}',
        ("tests/test_image_model_routing.py::"
         "test_every_draft_tier_note_points_at_a_real_model",),
        "草稿档警示表的键写错＝警示静默消失、表看起来还在（#374 复审）",
    ),
    Mutation(
        "capability_dimension_evidence_blanked",
        # #374 复审（2026-12-01）：能力表每行的 evidence 是「这一档为什么最强」的唯一
        # 记录，空字段分不清「没查到」与「忘了写」。清空文字行那一格，守卫必须红——
        # 该字段只在文档与守卫里被读，删掉它产线行为完全不变，守卫是它唯一的看门人。
        "src/minimax_h3_prompt/image_routing.py",
        '        "官方：MOSS 技术报告 LLTB 96.3、布局 mIoU 0.88 / AUC 0.70",',
        '        "",',
        ("tests/test_image_model_routing.py::"
         "test_every_capability_dimension_declares_official_evidence",),
        "能力表某一维度丢了官方依据＝分不清「没查到」与「忘了写」（#377 AC）",
    ),
    Mutation(
        "capability_dimension_dead_label_returns",
        # #374 复审（2026-12-01）：``label`` 是零读取点的死字段，删掉后守卫钉「不许
        # 加回来」——加回一个没人读的字段会让后来者以为改它能改呈现。
        "src/minimax_h3_prompt/image_routing.py",
        "    keywords: tuple[str, ...]\n    evidence: str\n",
        # 必须放在最后且带默认值：CapabilityDimension 四处用四位置参数构造，
        # 插在中间或有默认后接无默认字段都会在 import 期 TypeError，变成收集
        # 错而不是断言红（变异无效）。
        "    keywords: tuple[str, ...]\n    evidence: str\n    label: str = \"\"\n",
        ("tests/test_image_model_routing.py::"
         "test_capability_dimension_has_no_dead_label_field",),
        "能力表行加回没人读的 label＝改了它呈现不变，误导读代码的人（#374 复审）",
    ),
    Mutation(
        "discipline_strength_section_dropped",
        # #376：纪律文件里的「本档强项」「本档弱项」两节是写词时先看倾向、再读条目的入口。
        # 把某一档的节标题改名（模拟有人在重构里把节删掉或挪走），守卫必须当场红——
        # 只按「文件存在且以标题起头」判的读取口对新加的节一无所知，静默就少一段提示。
        # #374 复审 2026-12-01：两节由合并标题拆成两个独立三级标题，锚点随之从
        # 「### 本档强项 / 本档弱项」改成独立的强项标题——旧锚点在新文件里出现 0 次，
        # 留着它会让变异被报成「锚点失效」而不再守任何东西。
        "src/minimax_h3_prompt/prompts/image_prompt_disciplines/moss.md",
        "### 本档强项\n",
        "### 档位强项\n",
        ("tests/test_image_model_discipline.py::"
         "test_every_literal_text_discipline_has_strengths_and_weaknesses_with_sources",
         "tests/test_image_model_discipline.py::"
         "test_every_discipline_header_sits_before_the_numbered_rules",
         "tests/test_image_model_discipline.py::"
         "test_strength_and_weakness_sections_do_not_reprint_a_capability_table"),
        "某档纪律少了强项节＝写词时看不到该档的倾向与来源等级（#376）",
    ),
    Mutation(
        "discipline_weakness_section_dropped",
        # #374 复审（2026-12-01）：原守卫按「标题行含 heading」切节，两节共用一个合并
        # 标题时切到同一块正文，删光弱项条目仍绿。拆标题后单给弱项一条变异：只杀强项
        # 那条变异的话，弱项标题再被合并/改名时没有任何判据会红。
        "src/minimax_h3_prompt/prompts/image_prompt_disciplines/moss.md",
        "### 本档弱项\n",
        "### 档位弱项\n",
        ("tests/test_image_model_discipline.py::"
         "test_every_literal_text_discipline_has_strengths_and_weaknesses_with_sources",),
        "某档纪律少了弱项节＝用户看不到该档的短板与来源等级（#374 复审）",
    ),
    Mutation(
        "doc_pointer_line_number",
        "docs/film-language-playbook.md",
        "| 不写 video 镜头运动 / 剪辑 / 时间码 / H3 三段式 | `image_prompt_engineer.md` 的「内容要求」、`frame_prompt_engineer.md` 的「内容规则」 |",
        "| 不写 video 镜头运动 / 剪辑 / 时间码 / H3 三段式 | `image_prompt_engineer.md` 的「内容要求」、`frame_prompt_engineer.md:69` |",
        ("tests/test_doc_pointer_shape.py",),
        "活文档指针退回行号＝提示词一插行就静默漂移（retro 2026-11-03）",
    ),
    Mutation(
        "glossary_merges_the_two_first_frames",
        "CONTEXT.md",
        "**段首帧图（segment first frame）**:",
        "**首帧图（first frame）**:",
        ("tests/test_context_glossary.py::"
         "test_opening_and_segment_first_frames_stay_distinct_terms",),
        "两张「首帧图」并成一条＝开场段与切镜段的起点画面重新混用，"
        "「切镜段首帧也要在写段时读」这类错误方案又会有人推出来（#320）",
    ),
    Mutation(
        "glossary_merges_the_two_spatial_relations",
        # #335：两类空间关系并成一条，C1 事故里「改的是朝向、接触关系没变」这句关键事实
        # 就再也说不清。锚点取**标题整行**（与 #320 那条同一口径）。
        "CONTEXT.md",
        "**接触关系（contact relation）**:",
        "**空间关系（spatial relation）**:",
        ("tests/test_context_glossary.py::"
         "test_orientation_and_contact_relations_stay_distinct_terms",),
        "两类空间关系并成一条＝「窗在身后」是一类、「她靠着窗」是另一类这件事重新被读成同一件事，"
        "C1 那句「接触关系没变」失去可指的名字（#335）",
    ),
    Mutation(
        "glossary_frame_description_priority_unbounded",
        # #335：把「守卫对这两类关系都看不见」这句改反，读图结果就会被读成「已经有守卫盯着
        # 朝向/接触」，N6 那类读偏再发生时没人会回头查上游。锚点取整句（全仓恰好一处）。
        "CONTEXT.md",
        "**现有守卫对朝向/接触这两类关系都看不见**：",
        "**现有守卫能看见朝向/接触这两类关系**：",
        ("tests/test_context_glossary.py::"
         "test_frame_description_states_its_layer_boundary",),
        "把「现有守卫两类关系都看不见」改反＝读者以为朝向被读反时机检会响，"
        "于是照旧只看绿灯出片（#335；N6 正是这么一路绿到成片）",
    ),
    Mutation(
        "glossary_n6_ruling_dropped",
        # #335：删掉延后方向那句，「明确不做」就只剩现象、没有归宿——下一轮照旧会把它
        # 当成「还没排期」重新开一遍讨论。锚点取整句（全仓恰好一处）。
        "CONTEXT.md",
        # 2026-11-19（#352）换成**现行**那句：旧锚点是「实现留到共享编剧层那批…」，
        # 而 #349 已把 N6 的延后方向改指向自己的批次——锚点留在旧措辞上，咬的就是一句
        # 已被收回的墓碑，真正的归宿被删也不会响（本仓「永不为红＝没有」的同族）。
        "**归 N6 自己的批次**，**不**并入共享编剧层那批（本 spec #349 只做动机，不碰 N6），",
        "",
        ("tests/test_context_glossary.py::test_n6_ruling_is_recorded_as_not_done_yet",),
        "N6 的延后方向没落档＝「归 N6 自己的批次」这句失传，读者只看到一个已知现象、"
        "不知道它归哪一层，下一轮重新讨论一遍要不要改优先级（#335 / #349）",
    ),
    Mutation(
        "glossary_historical_terms_reintroduced",
        # #441：把一条已迁出的历史词条（段产出账）贴回主文件。结构判据只检查术语体，
        # 不会发现旧链词条重新冒充现行口径，只有迁出清单守卫会红。
        "CONTEXT.md",
        "**总时长（total duration）**:",
        "**段产出账（segment ledger）**:",
        ("tests/test_context_glossary.py::test_historical_terms_are_moved_out_of_context",),
        "历史词条重新贴回主文件＝旧段账等旧链术语再次冒充现行口径，读者按主文件"
        "会以为旧链仍在使用（#441）",
    ),
    Mutation(
        "glossary_ref_early_exit_token_dropped",
        # #441：把总览里「ref 在节点内早退」的明确说法换掉。只留「统一链」会让读者以为
        # ref 与主流两卡同路，正是本次要修正的错误概括。
        "CONTEXT.md",
        "节点内早退",
        "阶段内跳过",
        ("tests/test_context_glossary.py::test_ref_early_exit_and_review_card_difference_are_stated",),
        "总览不再写明 ref 节点内早退＝「ref 与主流共用统一阶段 1 链」的旧误解回潮，"
        "读者以为 ref 也产逐镜词/帧词、也走主流两卡（#441）",
    ),
    Mutation(
        "glossary_unified_chain_fork_claim_restored",
        # #441：把「分叉不只在阶段 1 之后」改回旧的「分叉只在阶段 1 之后」，钉住禁止句。
        "CONTEXT.md",
        "但分叉不只在阶段 1 之后",
        "但分叉只在阶段 1 之后",
        ("tests/test_context_glossary.py::test_no_unified_chain_fork_after_stage1_claim",),
        "旧的「分叉只在阶段 1 之后」错误概括复现＝忽略 ref 节点内早退与单卡审查差异（#441）",
    ),
    Mutation(
        "aspect_check_inverted",
        "src/minimax_h3_prompt/director/aspect.py",
        "        exceeds=relative_delta > tolerance + _TOLERANCE_EPSILON,",
        "        exceeds=relative_delta <= tolerance + _TOLERANCE_EPSILON,",
        ("tests/test_director_canvas_aspect.py",
         "tests/test_director_companion.py::test_handoff_rejects_a_video_whose_aspect_misses_its_anchor"),
        "画幅判定反了＝2% 的正常取整差被当成事故、218% 的锚点裁切被放行（#158）",
    ),
    Mutation(
        "size_check_disabled",
        "src/minimax_h3_prompt/director/aspect.py",
        "        exceeds=(\n"
        "            width_delta > tolerance + _TOLERANCE_EPSILON\n"
        "            or height_delta > tolerance + _TOLERANCE_EPSILON\n"
        "        ),",
        "        exceeds=False,",
        ("tests/test_director_canvas_aspect.py::test_size_check_flags_864x480_against_1920x1088",
         "tests/test_director_canvas_aspect.py::test_size_check_boundary_is_strictly_greater_than_the_tolerance"),
        "尺寸判据恒不超差＝864×480 对 1920×1088 被放行，2.2 倍的尺寸差看不见（#176）",
    ),
    Mutation(
        "film_end_sidecar_never_hits",
        # 判据自 #318 起住共享读图实现（全片尾帧与开场首帧同一份）。锚点跟着挪，
        # 用例同时挂两条：共享实现自己的契约，以及全片尾帧改造后仍不变的行为。
        "src/minimax_h3_prompt/director/still_description.py",
        '    if not fingerprint or meta.get("image_sha256") != fingerprint:\n'
        "        return None",
        "    if True:\n        return None",
        ("tests/test_director_film_end.py::test_matching_fingerprint_reuses_the_sidecar_without_reading_again",
         "tests/test_director_still_description.py::test_matching_fingerprint_reuses_the_sidecar_without_reading_again"),
        "尾帧 sidecar 永不命中＝图没换也重读，续跑重复付费且不报错（#160／#318）",
    ),
    Mutation(
        "still_description_kind_check_dropped",
        # #318 把 ``kind`` 从写死字面量改成参数：去掉这条比较，全片尾帧就会把开场
        # 首帧留下的 sidecar 当成自己的缓存——「同一张图在不同用途下各自读」失守。
        "src/minimax_h3_prompt/director/still_description.py",
        '    if meta.get("kind") != kind:\n        return None\n',
        "",
        ("tests/test_director_still_description.py::test_sidecar_written_for_another_kind_is_not_reused",),
        "用途标记比较被去掉＝别的用途写的 sidecar 被当成自己的缓存，段词拿着另一张图"
        "的描述约束画面（#318）",
    ),
    Mutation(
        "doc_reference_untracked",
        "src/minimax_h3_prompt/tools/frame_match.py",
        '"""帧数 / fps / 宽高 / 时长。读不到时返回空 dict。"""',
        '"""帧数 / fps / 宽高 / 时长。见 docs/research/2099-01-01-不存在.md。'
        '读不到时返回空 dict。"""',
        ("tests/test_doc_references_tracked.py",),
        "引用未入库的 docs 路径＝干净检出丢掉证据（#157 复审）",
    ),
    Mutation(
        "history_banner_mark_ignored",
        "tests/test_history_banner_guard.py",
        'BANNER_MARK = "历史快照，不代表现行流程"',
        'BANNER_MARK = "历史快照，不存在横幅标记"',
        ("tests/test_history_banner_guard.py"
         "::test_history_docs_carry_boundary_banner",),
        "横幅机读标记改错＝守卫永远找不到横幅、要么全红要么被下一步放宽成"
        "恒真——#438 横幅守卫必须咬住标记本身",
    ),
    Mutation(
        "history_draft_reference_reintroduced",
        "src/minimax_h3_prompt/tools/frame_match.py",
        '"""帧数 / fps / 宽高 / 时长。读不到时返回空 dict。"""',
        '"""帧数 / fps / 宽高 / 时长。见 docs/design/pipeline'
        '-current-2026-12-13.md。读不到时返回空 dict。"""',
        ("tests/test_history_banner_guard.py"
         "::test_deleted_pipeline_draft_has_no_residual_reference",),
        "已删伪现行底稿的路径重新出现在源码里＝断链复活，"
        "#438 的残留引用守卫必须当场红",
    ),
    Mutation(
        "sidecar_merge_dropped",
        "src/minimax_h3_prompt/director/frame_meta.py",
        "    merged: dict[str, object] = dict(read_frame_meta(prompt_path) or {})",
        "    merged: dict[str, object] = {}",
        ("tests/test_director_cut_firstframe.py::test_rewriting_the_firstframe_prompt_keeps_the_recorded_image_path",
         "tests/test_frame_meta.py::test_merge_keeps_unknown_fields_and_overwrites_named_keys"),
        "sidecar 合并退化成整份覆盖＝重写正文抹掉别的写口字段（#157 复审）",
    ),
    Mutation(
        "film_settings_ignores_the_answer",
        "src/minimax_h3_prompt/director/film_canvas.py",
        "    film = film_size_for(brief, frame_model=frame_model)\n"
        "    if film is None:\n        return settings",
        "    film = None\n"
        "    if film is None:\n        return settings",
        ("tests/test_director_film_canvas.py::test_film_settings_takes_width_height_from_the_answer_only",
         "tests/test_director_pack.py::test_wizard_packs_the_answered_film_size_and_tells_the_node"),
        "包参数不取成片画幅＝用户答了也不生效，包与节点又是两套口径（#161）",
    ),
    Mutation(
        "film_snap_dropped",
        "src/minimax_h3_prompt/director/film_canvas.py",
        "    return _snap(width), _snap(height)",
        "    return int(width), int(height)",
        ("tests/test_director_film_canvas.py::test_snap_rounds_to_the_plugin_grid_half_up",),
        "不对齐 32 网格＝1920×1080 这类尺寸到插件后端点运行才炸（#161）",
    ),
    Mutation(
        "language_slip_never_fires",
        "src/minimax_h3_prompt/asset_proofread.py",
        '    if body_language(body) != "en":\n        return None',
        "    return None",
        ("tests/test_asset_proofread.py::test_language_slip_judges_against_the_body_language",
         "tests/test_wizard_asset_proofread.py::test_chinese_observed_in_an_english_body_gets_one_more_ask"),
        "语言判据失效＝中文整句照旧嵌进英文正文，链上一处都不会响（#162）",
    ),
    Mutation(
        "proofread_request_drops_language_rule",
        "src/minimax_h3_prompt/asset_proofread.py",
        '        "**observed 用与【生图提示词】相同的语言写**（正文英文就写英文，正文中文就写"\n'
        '        "中文），补漏的 observed 同理——两条事实会原样并进正文。",',
        '        "",',
        ("tests/test_asset_proofread.py::test_proofread_request_asks_observed_in_the_body_language",),
        "请求不再要求 observed 跟正文同语言＝治本那一侧失效，只剩事后告警（#162）",
    ),
    Mutation(
        "replacement_language_gate_off",
        "src/minimax_h3_prompt/ui/wizard_proofread.py",
        "    text = str(candidate)\n    if language_slip(text, body=body) is None:\n        return text",
        "    text = str(candidate)\n    return text",
        ("tests/test_wizard_asset_proofread.py::test_chinese_observed_in_an_english_body_gets_one_more_ask",),
        "交互处不再给改成英文的机会＝#162 的现场原样复现（回车即混排）",
    ),
    Mutation(
        "manifest_set_check_off",
        "src/minimax_h3_prompt/graph/nodes.py",
        "            if mismatch:\n",
        "            if False:\n",
        ("tests/test_asset_manifests.py",),
        "清单集合校验失效＝清单 2 条产出 3 条照旧进台账，错位无声带进素材循环（#173）",
    ),
    Mutation(
        "negated_clause_switches_the_kind",
        "src/minimax_h3_prompt/image_routing.py",
        "            if _is_negated(body, position):\n                continue",
        "            if False:\n                continue",
        ("tests/test_image_model_routing.py::test_chinese_negations_suppress_the_hit",
         "tests/test_image_routing_wiring.py::test_a_negated_design_sentence_does_not_reroute_the_kind"),
        "否定判定被摘掉＝「不得出现现代塑料包装」把整类道具切到 MOSS（#167 的现场）",
    ),
    Mutation(
        "grain_gate_disabled",
        # #377 第二轮（2026-12-01）：把「颗粒感」的同句成像语境门关掉（被门控的词集变空），
        # 材质句「表面有风化颗粒感」「花岗岩…颗粒感与裂纹」与空气句「盐雾和轻微颗粒感」
        # 就会重新整类切到 Krea 2——正是这一轮要修的误切。锚点取那一行 frozenset 定义：
        # 它在文件里只出现一次（使用处是 ``not in`` 判断，形态不同）。
        "src/minimax_h3_prompt/image_routing.py",
        '_IMAGING_CONTEXT_GATED_KEYWORDS = frozenset({"颗粒"})',
        "_IMAGING_CONTEXT_GATED_KEYWORDS = frozenset()",
        ("tests/test_image_model_routing.py::"
         "test_grain_needle_needs_imaging_context_in_the_same_sentence",),
        "成像语境门被关＝材质/空气语境的「颗粒感」重新被切到 Krea 2（这一轮修的误切复现）",
    ),
    Mutation(
        "grain_gate_skips_the_whole_sentence",
        # 把「按候选词筛」误写成「句里有被门控的词且无成像语境就整句跳过」：同句里的
        # 「胶片」命中会被一起丢掉（「film grain … graininess」变成 None）。这条钉住
        # 门只管「颗粒」、不误杀同句其他风格词。
        "src/minimax_h3_prompt/image_routing.py",
        '    candidates = [\n'
        '        (position, order, word)\n'
        '        for position, order, word in candidates\n'
        '        if word not in _IMAGING_CONTEXT_GATED_KEYWORDS or _has_imaging_context(sentence)\n'
        '    ]',
        '    if any(word in _IMAGING_CONTEXT_GATED_KEYWORDS for _p, _o, word in candidates) '
        'and not _has_imaging_context(sentence):\n'
        '        candidates = []',
        ("tests/test_image_model_routing.py::"
         "test_grain_gate_does_not_kill_a_film_hit_in_the_same_sentence",),
        "门误写成整句跳过＝同句「film grain … graininess」里的「胶片」命中被一起丢掉",
    ),
    Mutation(
        "style_strongpoint_never_checked",
        # #377：把风格维度从自动判定里摘掉（文字之后直接回落配置默认），风格诉求就不
        # 再切到 Krea 2——条目仍记 source=config、终端也不报命中，产物照常出图、只是按
        # 别档纪律写。锚点取 ``_auto_assignment`` 里那一行 `hit = style_capability_hit`：
        # 它在文件里恰好出现一次（函数体里），不像纯函数名那样会出现多处。
        "src/minimax_h3_prompt/image_routing.py",
        "    hit = style_capability_hit(*texts)\n"
        "    if hit is not None:\n"
        "        return _record(_dimension_model(\"style\"), hit)\n",
        "",
        ("tests/test_image_model_routing.py::test_style_strongpoint_routes_to_krea2",
         "tests/test_image_routing_wiring.py::test_style_hit_reroutes_that_asset_to_krea2"),
        "风格维度不参与判定＝「风格板/胶片颗粒」永远走配置默认，Krea 2 的强项路由静默失效"
        "（#377：能力表第三行形同虚设，终端也不报命中）",
    ),
    Mutation(
        "enumeration_breaks_the_negation",
        "src/minimax_h3_prompt/image_routing.py",
        '_SENTENCE_BREAKS = re.compile(r"[。！？.!?\\n\\r]+")',
        '_SENTENCE_BREAKS = re.compile(r"[。，、；：！？,.;:!?\\n\\r]+")',
        ("tests/test_image_model_routing.py::test_an_enumeration_after_a_negation_inherits_it",
         "tests/test_image_model_routing.py::"
         "test_a_comma_separated_english_enumeration_inherits_the_negation"),
        "顿号/逗号重新当句边界＝枚举里第二项起脱离否定词，整类又被误切到 MOSS（#177）",
    ),
    Mutation(
        "wu_before_hit_ignored",
        "src/minimax_h3_prompt/image_routing.py",
        '    if position > 0 and body[position - 1] == "无":\n        return True',
        '    if position > 0 and body[position - 1] == "有":\n        return True',
        ("tests/test_image_model_routing.py::test_wu_immediately_before_the_hit_suppresses_it",),
        "「无X」不被认成否定＝「无文字／无包装」整句照旧切到 MOSS（#177 补充裁定）",
    ),
    Mutation(
        "settled_review_skipped",
        "src/minimax_h3_prompt/ui/wizard.py",
        "    review_settled(state, brief, generation_dir, queue, abandoned, _settled, _prompt, _confirm)",
        "    pass  # 变异：撤掉已裁决项复查",
        ("tests/test_wizard_asset_fix.py::test_settled_record_with_chinese_reminder_is_flagged_on_read",
         "tests/test_wizard_asset_fix.py::test_settled_description_edit_updates_record_without_reread"),
        "撤掉已裁决项复查＝存量混排不告警、没有就地改写入口，只能手改会话文件（#174）",
    ),
    Mutation(
        "manifest_duplicate_guard_off",
        "src/minimax_h3_prompt/asset_manifest.py",
        "        if len(found) > 1\n",
        "        if False\n",
        ("tests/test_asset_manifest_duplicates.py",),
        "清单级跨类重名守卫失效＝跨类同名要到交回第一张图才在台账入库时报（#175）",
    ),
    Mutation(
        "manifest_parser_accepts_duplicate_names",
        "src/minimax_h3_prompt/asset_manifest.py",
        "    duplicates = tuple(sorted({name for name in names if names.count(name) > 1}))\n",
        "    duplicates = ()\n",
        ("tests/test_asset_manifests.py",),
        "解析器放行类内重复名＝同名清单被当合法，重问不点名、报错也不点名，"
        "「一个人两张板」静默退化成一张（#178）",
    ),
    Mutation(
        "legacy_session_check_disabled",
        "src/minimax_h3_prompt/director/film_canvas.py",
        "    if moment is None or moment < FILM_ASPECT_QUESTION_SINCE:\n"
        '        return "legacy"\n'
        '    return "pre_entry" if moment < FILM_CANVAS_ENTRY_SINCE else "current"',
        '    return "legacy"',
        ("tests/test_director_legacy_aspect_session.py::test_legacy_session_zimage_canvas_is_not_compared_as_a_film_aspect",
         "tests/test_director_legacy_aspect_session.py::test_missing_creation_time_is_treated_as_a_legacy_session",
         "tests/test_director_legacy_aspect_session.py::test_cutoff_is_the_161_commit_time_in_any_equivalent_spelling"),
        "旧会话判据失效＝帧模型切回 z_image 时旧画布被当成成片画幅，比例误判硬停（#179）",
    ),
    Mutation(
        "canvas_entry_cutoff_disabled",
        "src/minimax_h3_prompt/director/film_canvas.py",
        '    return "pre_entry" if moment < FILM_CANVAS_ENTRY_SINCE else "current"',
        '    return "pre_entry"',
        ("tests/test_director_legacy_aspect_session.py"
         "::test_session_after_the_canvas_entry_without_an_answer_fails",
         "tests/test_director_legacy_aspect_session.py"
         "::test_canvas_entry_cutoff_splits_the_permitted_generations"),
        "第二个截止点失效＝入口之后建的会话缺画布答案仍被静默放行（#369）",
    ),
    Mutation(
        "interaction_log_drops_answer_len",
        "src/minimax_h3_prompt/observability.py",
        '            "answer_len": length,\n',
        '            "answer_len": 0,\n',
        ("tests/test_interactions.py::test_prompt_question_and_answer_are_recorded",),
        "交互日志只记摘要不记长度＝事后查不出「他到底答了多少字」，长正文类答案"
        "（内容被故意丢弃）就彻底失去可核对的量（#171）",
    ),
    Mutation(
        "anchor_pattern_blind",
        "src/minimax_h3_prompt/segment_refs.py",
        're.compile(r"must\\s+agree\\s+with", re.IGNORECASE),',
        're.compile(r"must\\s+disagree\\s+with", re.IGNORECASE),',
        ("tests/test_segment_refs.py::test_closure_marks_edges_that_hit_the_consistency_anchor_sentence",
         # #183 起这条常量还决定「降不降级」：句式失效时锚会重新占槽（第 5 段 10 张
         # 直接超限），所以降级用例也必须跟着变红。
         "tests/test_segment_refs.py::test_scope_demotes_a_picture_pulled_in_only_by_an_anchor_sentence"),
        "一致性锚句式失效＝该占槽的锚照样占槽，而身份来源图会被误降级（#180 用户故事 9）",
    ),
    Mutation(
        "budget_guard_off",
        "src/minimax_h3_prompt/director/planning.py",
        "        if entry is not None and entry.slot_count > SEGMENT_PICTURE_HARD_LIMIT:\n",
        "        if False:\n",
        ("tests/test_director_asset_budget.py::test_over_budget_segment_is_fed_back_and_the_redrawn_plan_is_used",
         "tests/test_director_asset_budget.py::test_two_requeues_then_a_named_error_names_the_segment_and_every_picture"),
        "规划期预算守卫恒假＝11 张的段直接落盘，打包期才发现（#180 事故原样复现，#187）",
    ),
    Mutation(
        "write_budget_guard_off",
        "src/minimax_h3_prompt/director/prompts.py",
        "    permitted = {item.number for item in entry.pictures}\n",
        "    return None\n",
        ("tests/test_director_write_budget.py::test_budget_violation_is_written_back_and_the_fix_lands",),
        "写段预算守卫恒不触发＝预算外的图照写，规划与写段各推一套（#180 事故形态，#188）",
    ),
    Mutation(
        "writing_discipline_placeholders_not_applied",
        "src/minimax_h3_prompt/director/prompts.py",
        "        text = text.replace(placeholder, value)\n",
        "        text = text\n",
        ("tests/test_writing_disciplines.py::"
         "test_every_write_mode_receives_the_three_disciplines_without_placeholders",),
        "占位符不替换＝模型收到 {{...}} 字面量，三族纪律在四条模式里全部缺席（#312）",
    ),
    Mutation(
        "anaphora_discipline_not_wired_into_write_requests",
        # 锚点取**不带 import 的**用法行：两条纪律族的票各加一行 import 时会在同一处
        # 汇合，拿 import 行当锚点会在合票后变成 0 次（锚点失效＝变异已不守任何东西）。
        "src/minimax_h3_prompt/segment_prompts.py",
        "  {ANAPHORA_DISCIPLINE}；\n",
        "\n",
        ("tests/test_segment_prompts.py::"
         "test_all_four_python_write_requests_carry_the_anaphora_discipline",),
        "纪律常量不接线＝首尾帧与多参四条写段请求一起失去这句纪律，"
        "写段器照抄「如前所述」再被校验器判死，白耗一轮有界重写（#315）",
    ),
    Mutation(
        "camera_speed_discipline_cleared",
        # 锚点取常量赋值**整行**（并行票已证明 import 行会在汇合处失效）；清空后
        # 五条写段路径同时失去这条纪律，守卫必须先自证真源非空才会红。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'CAMERA_SPEED_DISCIPLINE = "**机位速度按剧情选**：静场、克制段落才用 `Static Shot`；'
        '有动作的段写完整的「运动类型 + 幅度 + 速度」自然句，不要把「静态/慢速中景」当默认'
        '——全片默认静态会把动作摊平，成片像慢放"',
        'CAMERA_SPEED_DISCIPLINE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_every_write_route_sends_the_family_discipline",),
        "清空机位速度真源＝五条写段路径同时失去这条纪律；守卫若不自证真源非空，"
        "``\"\" in text`` 恒真就会永远不红（#316）",
    ),
    Mutation(
        "future_events_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次）；清空后五条写段路径（含画面决策块的
        # 插值）同时失去这条纪律，守卫必须先自证真源非空才会红。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'FUTURE_EVENTS_DISCIPLINE = "其他镜头的事件、构图与机位一个字都不能写进正文"',
        'FUTURE_EVENTS_DISCIPLINE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_every_write_route_sends_the_family_discipline",),
        "清空时间窗外剧情禁区真源＝五条写段路径同时失去这条纪律；守卫若不自证真源非空，"
        "``\"\" in text`` 恒真就会永远不红（#316）",
    ),
    Mutation(
        "frame_consistency_discipline_cleared",
        # 锚点取常量赋值**整段**（含隐式拼接的各行，全仓恰好一次）：只改其中一行字面量
        # 杀不死守卫——真源自己就是被测断言的那份文本，改词后「含真源全文」照样成立。
        # 清空后首尾帧两条写段请求整族失去这条纪律，守卫必须先自证真源非空才会红。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'FRAME_CONSISTENCY_DISCIPLINE = (\n'
        '    "本段开场状态必须与这张图逐项一致，双向对齐："\n'
        '    "**图中已有的事物绝不可写成不存在、尚未出现或「等它登场」**"\n'
        '    "（例如图中猫已站在店内，就不能写「空店」「无猫」「No cat is visible in the frame」"\n'
        '    "或让它在本段才推门进来）；"\n'
        '    "**图中没有的事物也绝不可写成已经存在或正在入场**"\n'
        '    "（例如图中门是关着的、没有猫，就不能写「门被推开」「猫冲进店内」"\n'
        '    "或「clerk swings into frame」这类与首帧矛盾的开场）。"\n'
        '    "分镜表、上文「本段剧情概述」与这张图冲突时，一律以画面为准。"\n'
        ')',
        'FRAME_CONSISTENCY_DISCIPLINE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_frame_consistency_discipline_reaches_both_base_route_write_requests",),
        "清空帧一致性真源＝首尾帧 v2 与回退两条写段请求同时失去这条纪律，"
        "写段器照剧本推断写开场状态（GEN004 段 2 原样复发）；"
        "守卫若不自证真源非空，``\"\" in text`` 恒真就会永远不红（#319）",
    ),
    Mutation(
        "frame_consistency_discipline_second_copy",
        # 把整句抄进另一个写段路径模块：出站文本仍旧含它，只有「源码里只许一份」那条
        # 会红。锚点取**使用行**（本票独有、别族不会在同一处汇合，且不随 import 增删漂）。
        "src/minimax_h3_prompt/segment_prompts.py",
        "    lines.append(FRAME_CONSISTENCY_DISCIPLINE)\n",
        '    _second_copy = (\n'
        '        "本段开场状态必须与这张图逐项一致，双向对齐："\n'
        '        "**图中已有的事物绝不可写成不存在、尚未出现或「等它登场」**"\n'
        '        "（例如图中猫已站在店内，就不能写「空店」「无猫」"\n'
        '        "「No cat is visible in the frame」或让它在本段才推门进来）；"\n'
        '        "**图中没有的事物也绝不可写成已经存在或正在入场**"\n'
        '        "（例如图中门是关着的、没有猫，就不能写「门被推开」「猫冲进店内」"\n'
        '        "或「clerk swings into frame」这类与首帧矛盾的开场）。"\n'
        '        "分镜表、上文「本段剧情概述」与这张图冲突时，一律以画面为准。"\n'
        '    )\n'
        "    lines.append(FRAME_CONSISTENCY_DISCIPLINE)\n",
        ("tests/test_writing_disciplines_guard.py::"
         "test_frame_consistency_discipline_has_no_second_copy_in_source",),
        "第二份整句硬拷贝＝两条路线看着同一句话、实际各改各的；出站断言杀不死它"
        "（请求里照样含这句），只有源码扫描那条会红（#319）",
    ),
    Mutation(
        "music_guided_segment_writes_na",
        # #328 把配乐纪律从指令文件搬进真源，锚点跟着搬家：指令文件里只剩
        # ``{{MUSIC_CUE_DISCIPLINE}}``，再把锚点留在那里就是 0 次（变异已不守任何东西）。
        # 锚点取**强化版独有的一小段**：``**不许写 `N/A`**`` 现在导演台与 base 两个
        # 版本各有一处，用短句会命中两次。
        "src/minimax_h3_prompt/writing_disciplines.py",
        "配器与力度如何变化，**不许写 `N/A`**；",
        "配器与力度如何变化，**无声写 `N/A`**；",
        ("tests/test_director_prompts.py::test_music_rule_continues_one_cue_across_segments",),
        "引导段配乐退回「无声写 N/A」＝段间持续曲重新断开（#194，实测 −9.8/+26.6 dB 台阶）",
    ),
    Mutation(
        "director_prop_ownership_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次，同 ``camera_speed_discipline_cleared``）：
        # 只改其中几个字不会让「出站文本含真源全文」那条红——真源自己就是被测断言的那份
        # 文本。清空后指令文件里的 ``{{PROP_OWNERSHIP_DISCIPLINE}}`` 才真的把整条纪律
        # 换成了空串，守卫的先自证非空那一句必须响。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'PROP_OWNERSHIP_DISCIPLINE = "**同一件穿戴物或道具，一段里只写一处归属**：帽子、头盔、背包、箱子、手机这类一眼能数清的物件，全段只写一次「在谁身上／在谁手里」；后文不要再把它改写成「放在某处」或「另一个人拿着」——两处归属会让成品长出两件。正例：`The helmet stays on his head; the box beside him holds no second helmet.`"',
        'PROP_OWNERSHIP_DISCIPLINE = ""',
        ("tests/test_writing_disciplines.py::"
         "test_three_disciplines_reach_every_director_mode_from_the_source_module",
         # 常量级守卫：清空后 ``assert value.strip()`` 直接响，别再让它无变异覆盖。
         "tests/test_writing_disciplines.py::"
         "test_three_discipline_constants_are_non_empty_text"),
        "清空道具归属真源＝导演台四条模式的出站系统提示里整条纪律变成空串（占位符照替、"
        "纪律内容没了）；守卫若不自证真源非空，``\"\" in text`` 恒真就会永远不红（#328）",
    ),
    Mutation(
        "base_music_cue_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次，同 ``camera_speed_discipline_cleared``）：
        # 只改其中几个字不会让「出站文本含真源全文」那条红——真源自己就是被测断言的那份
        # 文本。清空后 base 两条写段路径的 f-string 才真的把整条配乐纪律换成了空串，
        # 守卫的先自证非空那一句必须响。导演台吃的是强化版，不受这条变异影响。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'MUSIC_CUE_DISCIPLINE_BASE = "**配乐按「同一支 cue 延续」写，不按「本段各写各的」写**：`non_diegetic_music` 写观众能听到、角色听不到的那支配乐；本段与相邻段是同一支 cue——乐器与速度一致，只允许力度与织体变化，写清本段里力度与织体的变化。**不许写 `N/A`**，只有用户明确要求全片静音时才写 `N/A`。"',
        'MUSIC_CUE_DISCIPLINE_BASE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_music_cue_discipline_reaches_base_but_not_ref",
         # 常量级守卫：清空后 ``assert text`` 直接响，别再让它无变异覆盖。
         "tests/test_writing_disciplines_guard.py::"
         "test_base_music_discipline_keeps_silence_exception_only"),
        "清空配乐弱化版真源＝base 两条写段路径同时失去 cue 延续纪律，接缝电平台阶原样复发"
        "（#194 实测 −9.8/+26.6 dB）；守卫若不自证真源非空，``\"\" in text`` 恒真就会永远不红（#330）",
    ),
    Mutation(
        "base_music_asks_for_orchestration_again",
        # 要求句改回「配器与力度如何变化」＝同句前半句已经禁止的那件事又被要求一遍，
        # 模型同时收到两条打架的要求（spec #356 的 N7）。这条变异专门杀「矛盾以另一种
        # 措辞回来」：静音例外、同一支 cue、段类型词三条既有断言都会照绿，只有
        # ``test_base_music_discipline_never_asks_for_orchestration_changes`` 的
        # 「配器…变化」反向断言会响，所以目标用例点它。
        # 锚点取改后那句要求的小半句（不再含「配器」，与上面清空变异的整行锚点互不遮蔽）。
        "src/minimax_h3_prompt/writing_disciplines.py",
        "写清本段里力度与织体的变化",
        "写清本段里配器与力度如何变化",
        ("tests/test_writing_disciplines_guard.py::"
         "test_base_music_discipline_never_asks_for_orchestration_changes",),
        "弱化版重新要求写「配器…变化」＝与同句「只允许力度与织体变化」自相矛盾，"
        "模型只能二选一（spec #356 的 N7）；既有三条反向断言全绿，只有这条新反证会响（#357）",
    ),
    Mutation(
        "base_prop_ownership_discipline_cleared",
        # 锚点与 ``director_prop_ownership_discipline_cleared`` 是同一行常量赋值：两条
        # 变异各跑各的目标用例（一条钉导演台、一条钉 base 两条写段路径），清空后两边
        # 都该红。锚点判据 ``anchor_problems`` 只看**单条变异内部** ``old`` 出现几次，
        # 跨变异共用同一锚点不会报错（2026-11-18 读 ``_anchor_occurrences`` 复核）。
        # 为什么不是「把值改成别的文本」：真源自己就是被测断言的那份文本，改词后出站
        # 文本跟着变，「出站含真源全文」照样成立——只有清空能让「先自证非空」那句响。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'PROP_OWNERSHIP_DISCIPLINE = "**同一件穿戴物或道具，一段里只写一处归属**：帽子、头盔、背包、箱子、手机这类一眼能数清的物件，全段只写一次「在谁身上／在谁手里」；后文不要再把它改写成「放在某处」或「另一个人拿着」——两处归属会让成品长出两件。正例：`The helmet stays on his head; the box beside him holds no second helmet.`"',
        'PROP_OWNERSHIP_DISCIPLINE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_detail_disciplines_reach_only_the_routes_that_should_carry_them",),
        "清空道具归属真源＝base 的 v2 与回退两条写段请求同时失去这条纪律"
        "（一段里长出两个头盔的实测形态原样复发）；守卫若不自证真源非空，"
        "``\"\" in text`` 恒真就会永远不红（#329）",
    ),
    Mutation(
        "base_threshold_crossing_discipline_cleared",
        # 干净的新常量，锚点全仓恰好一次：清空后 base 两条写段路径失去弱化版门槛纪律，
        # 导演台仍拿强化版（它走另一个常量），正好证明两版没有互相顶替。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'THRESHOLD_CROSSING_DISCIPLINE_BASE = "**跨门槛／门口／门洞的动作，逐人写清门内门外与移动方向**：写到的每个人都要交代他此刻在门内还是门外、朝哪边移动，同段里提到位置的人彼此不得自相矛盾（不要一句写他在屋内、另一句又让他从门外进来）——里外不分会让屋里屋外的人一起跟着进门。正例：`The father is already inside the house, the mother stands one step behind him, and the man outside steps across the threshold into the room.`"',
        'THRESHOLD_CROSSING_DISCIPLINE_BASE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_detail_disciplines_reach_only_the_routes_that_should_carry_them",),
        "清空门槛弱化版真源＝base 两条写段请求失去「门内门外逐人交代」纪律"
        "（屋里的人跟着一起进门的实测形态原样复发）；守卫若不自证真源非空，"
        "``\"\" in text`` 恒真就会永远不红（#329）",
    ),
    Mutation(
        "director_threshold_crossing_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次）：真源自己就是被测断言的那份文本，
        # 只改其中几个字不会让「出站文本含真源全文」那条红——只有清空才让
        # 「先自证非空」那句响。retro 2026-11-18 补：真源里每个公开常量都要有变异。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'THRESHOLD_CROSSING_DISCIPLINE_DIRECTOR = "**跨门槛／门口／门洞的动作，逐人写清门内门外与移动方向**：任何一人跨门槛、穿门口或进门洞，都在同一句里写死他**此刻在门内还是门外**、**朝哪边移动**；同段里没动的人也要交代相对位置（谁在屋内、谁在谁身后一步）——只写「走进门」而不写谁已经在里面，成品会让屋外的人跟着一起进来。正例：`The father is already inside the house, the mother stands one step behind him, and the man outside steps across the threshold into the room.`"',
        'THRESHOLD_CROSSING_DISCIPLINE_DIRECTOR = ""',
        (
         "tests/test_writing_disciplines_guard.py::test_detail_disciplines_reach_only_the_routes_that_should_carry_them",
        ),
        "清空门槛强化版真源＝导演台四条模式的出站系统提示里那条纪律变成空串（段类型分叉版只此一份）；导演台吃的是这一个常量，base 走弱化版不受影响（#328）",
    ),
    Mutation(
        "director_music_cue_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次）：真源自己就是被测断言的那份文本，
        # 只改其中几个字不会让「出站文本含真源全文」那条红——只有清空才让
        # 「先自证非空」那句响。retro 2026-11-18 补：真源里每个公开常量都要有变异。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'MUSIC_CUE_DISCIPLINE_DIRECTOR = "**配乐按「同一支 cue 延续」写，不按「本段各写各的」写**：`non_diegetic_music` 写观众能听到、角色听不到的那支配乐。**引导段**（续接 continue / 运镜·同场景 camera_same / 收尾定格 ending）的音画已被段间引导钉在上一段上，配乐必须写成同一支 cue 在本段的延续——写清配器与力度如何变化，**不许写 `N/A`**；**切镜段**（运镜·切镜 camera_cut）与相邻段写同一支 cue——乐器与速度一致，只允许力度与织体变化；**开场段**（开场 opening）确立全片那支 cue，后面的段都延续它。"',
        'MUSIC_CUE_DISCIPLINE_DIRECTOR = ""',
        (
         "tests/test_writing_disciplines_guard.py::test_music_cue_discipline_reaches_base_but_not_ref",
        ),
        "清空配乐强化版真源＝导演台四条模式的出站系统提示里配乐分档纪律整条消失，接缝电平台阶原样复发（#194 实测 −9.8/+26.6 dB）；base 走弱化版不受影响（#328）",
    ),
    Mutation(
        "future_events_title_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次）：真源自己就是被测断言的那份文本，
        # 只改其中几个字不会让「出站文本含真源全文」那条红——只有清空才让
        # 「先自证非空」那句响。retro 2026-11-18 补：真源里每个公开常量都要有变异。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'FUTURE_EVENTS_TITLE = "【时间窗外剧情禁区】以下事件属于其他视频段，本段绝对不能出现其中任何一个："',
        'FUTURE_EVENTS_TITLE = ""',
        (
         "tests/test_writing_disciplines_guard.py::test_every_write_route_sends_the_family_discipline",
        ),
        "清空时间窗外标题句＝三条块形态路线的请求只剩清单、没有「以下事件属于其他视频段」这句前置约束，模型会把清单读成剧情素材（#314）",
    ),
    Mutation(
        "context_unmigration_list_renamed",
        # retro 2026-11-18：三处代码注释写着「见 CONTEXT.md 的「不迁清单」」。把 CONTEXT.md
        # 里那一节的标题改名，名字就从全文消失——注释不改、文件不改别的行，任何既有检查
        # 都不报错，只有「指名指针必须能解析」那条会红。这正是 #328 当初踩的形态
        # （注释指向一份当时根本不存在的清单）。
        "CONTEXT.md",
        "## 不迁清单（刻意不搬的导演台纪律）",
        "## 迁移决定（刻意不搬的导演台纪律）",
        ("tests/test_doc_pointer_shape.py::test_context_md_named_pointers_resolve",),
        "CONTEXT.md 的节名被改＝代码与活文档里指名它的指针集体悬空，读的人按名字找不到东西"
        "（#327 实测：三处注释指向一份不存在的清单，靠人工 grep 才发现）",
    ),
    Mutation(
        "writing_discipline_constant_without_mutation",
        # retro 2026-11-18：往真源模块加一个公开常量**而不给它变异**，正是「新加守卫必须
        # 补一条变异」要防的形态。锚点取唯一的一行注释，插在它后面（模块级赋值，合法位置）。
        "src/minimax_h3_prompt/writing_disciplines.py",
        "# 配乐纪律的**base 弱化版**（已由 #330 接进 base 的两条写段路径）：",
        "# 配乐纪律的**base 弱化版**（已由 #330 接进 base 的两条写段路径）："
        "\n"
        'UNGUARDED_PROBE_DISCIPLINE = "探针：没有任何变异清空它"',
        ("tests/test_mutation_anchors.py::"
         "test_every_writing_discipline_constant_has_a_mutation",),
        "真源里多一个没人管的常量＝那条纪律没有任何「会红」的证明；2026-11-18 spec #327 "
        "交付时就漏了两条（导演台门槛与配乐强化版），两轴复审都没抓到",
    ),
    # ------------------------------------------------------------------
    # #334 三处单边字段的删除证据（票面 AC「每处删除配一条能变红的用例」）
    # ------------------------------------------------------------------
    Mutation(
        "qa_issues_field_resurrected",
        # 把删掉的 ``qa_issues`` 加回 schema 而**不**登记出处：状态契约双向核对当场红。
        # 这就是「删除必须同步三处」的机读证明——只加声明不加白名单/排除表就是删了一半。
        "src/minimax_h3_prompt/graph/state.py",
        "    iterations: int",
        "    qa_issues: list[str]\n    iterations: int",
        ("tests/test_state_contract.py"
         "::test_every_schema_key_is_persisted_or_explicitly_excluded",),
        "qa_issues 复活且没有持久化归属＝契约本体又一次对不上（#334 删它的理由是"
        "「自首个提交起就没有写者」，不是「暂时不用」）",
    ),
    Mutation(
        "persistence_pointer_back_to_line_number",
        # 把持久化表的理由改回行号：指针守卫必须红。行号会随重构漂移且没有任何检查会
        # 报错——#334 之前全表 8 个行号没有一个指得到它声称的那行。
        "src/minimax_h3_prompt/session_store.py",
        "阶段 1 断点书签：ui.wizard._progress_saver 写、ui.wizard._resume_stage1 读",
        "阶段 1 断点书签：wizard.py:477 写、:1846 读",
        ("tests/test_state_contract.py"
         "::test_persistence_reasons_point_at_symbols_not_line_numbers",),
        "理由写回行号＝读的人按注释找代码会扑空（#334 票面点名的形态），"
        "而文件本身还在、任何检查都不会报错",
    ),
    Mutation(
        "persistence_whitelist_keeps_a_removed_key",
        # 反向：白名单里留着已删的键（删除时忘了同步持久化表）。反向核对当场红——
        # 这正是票面 AC「若删除字段，状态声明与持久化契约同步更新」的机读证明。
        "src/minimax_h3_prompt/session_store.py",
        '"final_prompt", "_progress",',
        '"final_prompt", "final_report", "_progress",',
        ("tests/test_state_contract.py"
         "::test_every_persisted_key_is_in_the_schema_or_runs_outside_the_graph",),
        "白名单留着一个 schema 里没有、也没登记成「图外」的键＝保存时把它当产物写盘，"
        "而状态契约上它根本不存在（#334 删除 final_report 时忘了同步就是这种形态）",
    ),

    Mutation(
        "persistence_pointer_names_missing_symbol",
        # 指针写成真模块 + 不存在的符号：解析守卫必须红（模块名对、符号错了也要抓）。
        "src/minimax_h3_prompt/session_store.py",
        "ui.wizard._progress_saver 写",
        "ui.wizard._no_such_saver 写",
        ("tests/test_state_contract.py::test_persistence_reason_pointers_resolve",),
        "指针解析不到＝「模块.符号」退化成一句安慰；符号被重命名时这条守卫是唯一会响的"
        "（行号时代的等价缺陷没有任何检查能报）",
    ),
    Mutation(
        "removed_keys_survive_a_resave",
        # 白名单里加回任一已删键：旧会话再保存时它会被**留在文件里**（而不是静默收敛）。
        # 这条钉住「删除也要能续跑」的另一半——残留读回来无害，但必须被后续保存淘汰。
        "src/minimax_h3_prompt/session_store.py",
        '"final_prompt", "_progress",',
        '"final_prompt", "shot_duration_warning", "_progress",',
        ("tests/test_state_single_sided_fields.py"
         "::test_old_session_files_with_removed_keys_still_resume",),
        "已删键留在白名单＝旧会话里的残留每次保存都被原样抄回去，删了等于没删",
    ),
    Mutation(
        "storyboard_uniform_warning_silenced",
        # 警告只剩控制台这一个出口（state 字段已删）：把这个出口也掐掉就彻底静默了。
        "src/minimax_h3_prompt/graph/nodes.py",
        '                print(f"[警告] SHOT_DURATIONS_UNIFORM: 重试后分镜时长仍是均分（"\n'
        '                      f"{durations[0]:.1f}s × {len(durations)}），请人工检查节奏", flush=True)',
        '                pass',
        ("tests/test_state_single_sided_fields.py"
         "::test_storyboard_warns_on_console_and_writes_no_warning_field",),
        "均分重试仍失败却没有警告＝用户拿到节奏平的分镜且不知情；该字段删掉后控制台是"
        "唯一出口（#334）",
    ),
    Mutation(
        "end_hook_placement_guard_off",
        "src/minimax_h3_prompt/director/planning.py",
        "    text = str(end_hook or \"\")\n"
        "    if not any(word in text for word in END_HOOK_STILL_WORDS):\n"
        "        return False",
        "    text = str(end_hook or \"\")\n"
        "    if True:\n"
        "        return False",
        ("tests/test_director_plan.py::test_real_end_hooks_are_judged_by_the_narrow_placement_criterion",),
        "摆位判据恒假＝「摆好位置站定、画面静止」的段尾原样落盘，接缝照样停顿（#196）。"
        "真实样本第 9 条必须变红",
    ),
    Mutation(
        "first_shot_disconnect_never_fires",
        "src/minimax_h3_prompt/director/prompts.py",
        "        if _first_shot_disconnected(body, segment, previous_text):\n",
        "        if False and _first_shot_disconnected(body, segment, previous_text):\n",
        ("tests/test_director_prompts.py::test_guided_segment_first_shot_with_no_overlap_is_flagged",
         "tests/test_director_prompts.py::test_disconnected_first_shot_goes_through_the_rewrite_loop"),
        "首镜承接守卫恒不触发＝凭空重新起势的开头照落盘，写段期毫无信号（#197）",
    ),
    Mutation(
        "r2v_start_block_dropped",
        "src/minimax_h3_prompt/director/prompts.py",
        '    if plan.mode not in ("fl2v", "r2v", "t2v", "i2v"):',
        '    if plan.mode != "fl2v":',
        ("tests/test_director_prompts.py::"
         "test_r2v_guided_and_opening_requests_state_the_segment_start",),
        "起点事实块退回只认 fl2v＝r2v 引导段拿不到上一段落定画面（#192）",
    ),
    Mutation(
        "t2v_start_block_gate_dropped",
        "src/minimax_h3_prompt/director/prompts.py",
        '    if plan.mode not in ("fl2v", "r2v", "t2v", "i2v"):',
        '    if plan.mode not in ("fl2v", "r2v"):',
        ("tests/test_director_prompts.py::"
         "test_t2v_start_block_states_the_previous_settled_frame_without_a_first_frame_image",),
        "模式闸退回只认 fl2v/r2v＝t2v 的引导段拿不到上一段落定画面、切镜段也不会"
        "被写成硬切（#302 的起点事实缺口原形）",
    ),
    Mutation(
        "end_hook_request_reads_as_a_held_endpoint",
        "src/minimax_h3_prompt/director/prompts.py",
        r'f"本段最后一帧的画面（end_hook）：{segment.end_hook}。{END_HOOK_CUT_CLAUSE}\n"',
        r'f"本段落定的画面（end_hook，正文必须落到这个状态）：{segment.end_hook}\n"',
        ("tests/test_director_prompts.py::test_segment_request_reads_end_hook_as_the_cut_point",),
        "请求行退回「落到终点」口径＝模型又去追静止构图，切点纪律在最近处被反着说（#193）",
    ),
    Mutation(
        "designer_visible_text_follows_working_language",
        "src/minimax_h3_prompt/prompts/character_designer.md",
        "画面内可见文字的语言由故事发生地/时代决定，不跟随工作语言",
        "画面内可见文字的语言跟随工作语言",
        ("tests/test_designer_visible_text_language.py::"
         "test_designers_set_visible_text_language_from_the_story_not_the_working_language",),
        "可见文字语言跟随工作语言＝美国故事里烧进中文角标（#191 实测形态，#195）",
    ),
    Mutation(
        "t2v_segments_ask_for_images",
        "src/minimax_h3_prompt/director/frames.py",
        '    if mode == "t2v":\n        return ()\n',
        "",
        ("tests/test_director_plan.py::test_give_images_follow_type_and_mode",
         "tests/test_director_tailframe.py::"
         "test_tailframe_triggers_only_for_moving_and_ending_segments"),
        "删掉 t2v 早返回＝t2v 的运镜/收尾段重新索要终点画面：白费一次生图调用、"
        "写段请求里还会点名一张不存在的图（#199 实测 established by Picture 2，#200）",
    ),
    Mutation(
        "t2v_picture_guard_off",
        "src/minimax_h3_prompt/director/prompts.py",
        '    if not mode_has_image_slots(mode):\n        picture = _PICTURE_REFERENCE_RE.search(body)',
        '    if False and not mode_has_image_slots(mode):\n        picture = _PICTURE_REFERENCE_RE.search(body)',
        ("tests/test_director_prompts.py::"
         "test_t2v_segment_naming_a_picture_without_angle_brackets_is_flagged",
         "tests/test_director_prompts.py::"
         "test_t2v_segment_naming_a_picture_in_angle_brackets_is_flagged"),
        "关掉这条判据，t2v 段词里会重新出现 Picture N（指一张不存在的图），"
        "贴给导演台即污染执行（#201）",
    ),
    Mutation(
        "cancel_ignored_at_node_boundary",
        "src/minimax_h3_prompt/api/jobs.py",
        # 锚点必须带上下文：这三行（12 空格缩进的 if + raise）在 #219 之后被复制进
        # 阶段 2 的回调，裸锚点当场变成「出现 3 次」，变异静默失效（2026-11-10 实测）。
        "            # 先看取消再报下一节点开始：取消后那个节点根本不会跑，先发 started\n"
        "            # 会让界面显示一个从未执行过的节点（文案必须诚实）。\n"
        "            if cancel_event.is_set():\n"
        "                raise JobCancelled(node_name)",
        "            # 先看取消再报下一节点开始：取消后那个节点根本不会跑，先发 started\n"
        "            # 会让界面显示一个从未执行过的节点（文案必须诚实）。\n"
        "            if False and cancel_event.is_set():\n"
        "                raise JobCancelled(node_name)",
        ("tests/test_api_jobs.py::"
         "test_cancel_stops_after_the_current_node_and_advance_resumes",),
        "取消标记不在节点边界生效＝点了取消仍跑到闸门，job 记成功（#217 / D2-AC8）",
    ),
    Mutation(
        "startup_reconcile_off",
        "src/minimax_h3_prompt/api/jobs.py",
        "            if isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid):\n"
        "                # 另一个还活着的服务进程在持有这个会话：不动它，避免双写。\n"
        "                continue",
        "            if True:\n"
        "                continue",
        ("tests/test_api_jobs.py::"
         "test_startup_reconciliation_marks_interrupted_and_advance_resumes",),
        "关掉启动对账＝强杀后会话永远停在 running，再也不能推进（#217 / D2-AC9）",
    ),
    Mutation(
        "single_writer_gate_off",
        "src/minimax_h3_prompt/api/jobs.py",
        "                self.store.ensure_can_advance(current)",
        "                pass  # self.store.ensure_can_advance(current)",
        ("tests/test_api_jobs.py::"
         "test_concurrent_advance_is_rejected_with_session_busy",),
        "去掉单写入者闸门＝并发 advance 各自起一个 job，同一会话被两个任务同时写（#217 / D2-AC3）",
    ),
    Mutation(
        "session_lock_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "        lock = self._lock_for(session_id)\n"
        "        with lock:",
        "        lock = self._lock_for(session_id)\n"
        "        if True:",
        ("tests/test_workbench_store.py::"
         "test_concurrent_updates_do_not_lose_each_others_fields",),
        "去掉会话锁＝进度写与取消写互相覆盖、revision 丢更新（#217 复审）",
    ),
    Mutation(
        "session_delete_running_guard_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "            if not legacy and session.status == \"running\":",
        "            if False:  # 变异：放行运行中会话删除",
        ("tests/test_api_session_delete.py::"
         "test_delete_running_session_is_409_and_keeps_the_directory",
         "tests/test_api_session_delete.py::"
         "test_delete_and_advance_only_one_wins_when_advance_starts_first"),
        "删掉运行中拦截＝正在跑的会话目录被整删、任务写回已删目录（#389 AC1）",
    ),
    Mutation(
        "auth_host_check_off",
        "src/minimax_h3_prompt/api/auth.py",
        "        if host is None or _host_header_hostname(host) not in LOOPBACK_HOSTNAMES:",
        "        if False:",
        ("tests/test_api_auth.py::test_non_loopback_host_is_forbidden",),
        "去掉 Host 校验＝跨站页面换一个 Host 头就能读本机响应（#223 / D3-AC1）",
    ),
    Mutation(
        "auth_origin_check_off",
        "src/minimax_h3_prompt/api/auth.py",
        "        if origin is not None and _origin_hostname(origin) not in LOOPBACK_HOSTNAMES:",
        "        if False:",
        ("tests/test_api_auth.py::test_cross_site_origin_is_forbidden",),
        "去掉 Origin 校验＝同机其它 origin 的脚本可以带凭据打进来（#223 / D3-AC1）",
    ),
    Mutation(
        "auth_token_compare_off",
        "src/minimax_h3_prompt/api/auth.py",
        "    return hmac.compare_digest(presented.encode(\"utf-8\"), expected.encode(\"utf-8\"))",
        "    return True",
        ("tests/test_api_auth.py::test_wrong_header_credential_is_rejected",),
        "不比令牌＝任何字符串都能通过，启动令牌变成装饰（#223 / D3-AC2）",
    ),
    Mutation(
        "auth_cookie_credential_off",
        "src/minimax_h3_prompt/api/auth.py",
        "        if _matches(_cookie_token(headers), self.token):\n            return None",
        "        if False:\n            return None",
        ("tests/test_api_auth.py::test_cookie_credential_passes",),
        "只认请求头＝<video>/<img> 由浏览器自己发请求、挂不上头，媒体永远 401（#223 / D3-AC3）",
    ),
    Mutation(
        "auth_exempt_surface_off",
        "src/minimax_h3_prompt/api/auth.py",
        "        if is_exempt(method, path):\n            return None",
        "        if False:\n            return None",
        ("tests/test_api_auth.py::test_health_endpoint_is_exempt",),
        "豁免面失守＝健康检查被令牌挡住，排障入口先于业务不可用（#223 / D3-AC2）",
    ),
    Mutation(
        "own_module_pointer_scan_off",
        "tests/test_doc_pointer_shape.py",
        '    return re.compile(r"(?:" + "|".join(map(re.escape, names)) + r")\\.py:\\d+")',
        '    return re.compile(r"(?!)")',
        ("tests/test_doc_pointer_shape.py::test_own_module_scan_recognises_only_own_modules",),
        "本仓模块名的扫描式退化成永不命中＝活文档里的行号指针一路绿（#224 复审实测）",
    ),
    Mutation(
        "module_map_guard_accepts_anything",
        "tests/test_module_map_guard.py",
        '        if path.stem not in text:\n            missing.append(path.name)',
        '        if False:\n            missing.append(path.name)',
        ("tests/test_module_map_guard.py::test_every_route_module_is_in_the_module_map",
         "tests/test_module_map_guard.py::test_undocumented_routes_reports_a_new_module"),
        "模块地图守卫退化成全放行＝新端点漏登记不会被发现，下一个人找它要多绕一圈"
        "（#363 复审：`routes/canvas.py` 就是这样漏的）",
    ),
    Mutation(
        "context_heading_guard_ignores_renames",
        # Q20：节标题是 agent grep 163KB 全文的唯一入口（实测整读:局部≈1:23）。
        # 变异把「清单里找不到」那半边判据短路掉——改名/删除都变成静默通过，
        # 而四条词条判据是节内结构、一个字都不会响。
        "tests/test_context_glossary.py",
        '    renamed_or_removed = [heading for heading in pinned if heading not in live]',
        '    renamed_or_removed = [heading for heading in () if heading not in live]',
        ("tests/test_context_glossary.py::test_level_two_headings_are_pinned",
         "tests/test_context_glossary.py::"
         "test_heading_guard_reports_a_rename_and_an_addition"),
        "节标题改名/删除不再报＝按旧措辞 grep 的那一节整节检索不到，"
        "表现是「agent 说没有这条约束」（Q20，2026-11-29）",
    ),
    Mutation(
        "adr_malformed_status_unchecked",
        "tests/test_adr_guard.py",
        "                 if _STATUS_LIKE.match(line) and not _STATUS_VALID.match(line)]",
        "                 if False and _STATUS_LIKE.match(line) and not _STATUS_VALID.match(line)]",
        ("tests/test_adr_guard.py::test_a_malformed_status_label_is_rejected",),
        "只数合规行、不拒绝畸形状态行＝「状态（…验收）」静默放行（#226 实测）",
    ),
    Mutation(
        "duration_scope_unchecked",
        "src/minimax_h3_prompt/api/routes/sessions.py",
        "    _validate_duration(payload.duration)\n",
        "    pass  # 变异：跳过时长校验\n",
        ("tests/test_api_sessions.py::test_create_session_rejects_duration_out_of_scope",),
        "不校验时长＝短表单收下 30 秒与 0 秒，duration_out_of_scope 永不出现（#228 / D4-AC1）",
    ),
    Mutation(
        "stage1_artifacts_not_written",
        "src/minimax_h3_prompt/api/jobs.py",
        "        self._write_stage1_artifacts(session_id, job_id, final_state)\n"
        "        return final_state\n"
        "\n"
        "    def _execute_stage1_fake",
        "        return final_state\n"
        "\n"
        "    def _execute_stage1_fake",
        ("tests/test_api_stage1_artifacts.py"
         "::test_text_route_writes_script_and_shot_table_artifacts",),
        "阶段 1 收尾不落产物＝审查面只剩 stage_state，用户没有任何可看可复制的东西"
        "（#228 / D4-AC7）",
    ),
    Mutation(
        "resolved_revisions_not_echoed",
        "src/minimax_h3_prompt/api/jobs.py",
        '                resolved_update: dict[str, Any] = {\n'
        '                    "status": "resolved", "decision": recorded_decision,\n'
        '                    "resolved_at": now,\n'
        '                    "revisions": recorded_revisions,\n'
        '                }',
        '                resolved_update: dict[str, Any] = {\n'
        '                    "status": "resolved", "decision": recorded_decision,\n'
        '                    "resolved_at": now,\n'
        '                }',
        ("tests/test_api_action_items.py"
         "::test_resolved_item_echoes_the_revisions_it_was_resolved_with",),
        "待办不记决议载荷＝修订历史被静默丢掉，用户看不到自己上一轮说过什么"
        "（#228 / D4-AC8）",
    ),
    Mutation(
        "frontend_hardcodes_artifact_name",
        "frontend/src/features/sessions/ArtifactsTab.vue",
        "const byName = computed(() => new Map(props.artifacts.map((item) => [item.name, item])))\n",
        "const byName = computed(() => new Map(props.artifacts.map((item) => [item.name, item])))\n"
        "const _MUTATED_ARTIFACT = 'video-prompt.md'\n",
        ("tests/test_frontend_artifact_names.py"
         "::test_frontend_does_not_hardcode_artifact_names",),
        "组件抄产物文件名＝后端登记表改名后前端静默少显示（ADR 0034；2026-11-12 retro）",
    ),
    Mutation(
        "frontend_progress_band_inside_overview",
        "frontend/src/features/sessions/SessionDetailView.vue",
        # #463 给进度区加了加载/失败分支，整段文本不再是稳定锚点；直接钉住
        # 「步骤带在所有分区都渲染」这条条件，省得每次改外层模板都要重抄一大段。
        '''            v-if="progressView.steps.length"''',
        '''            v-if="ui.workbenchTab === 'overview' && progressView.steps.length"''',
        ("src/features/sessions/SessionDetailView.spec.ts"
         "::切到任一分区，步骤带仍然渲染且当前步骤正确",),
        "步骤带移回概览 panel 内部＝切到分段/产物/审查就看不到当前进度"
        "（spec #274 复检的直接成因；#251 真实验收实测 / #278 改成真实组件用例）",
        runner="vitest",
    ),
    Mutation(
        "node_retry_truncation_ignored",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if retry_node:\n            resume_from = retry_node",
        "        if retry_node:\n            pass  # MUTATED: 点名落点被无视，退回盘上断点续跑",
        ("tests/test_node_retry_417.py::test_real_executor_honours_the_named_retry_node",),
        "「从此节点重试」无视点名落点＝退回普通续跑，按盘上断点从下一格跑，"
        "失败点本身永远不重试（#417）",
    ),
    Mutation(
        "node_retry_unknown_node_silently_accepted",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if node not in chain:\n            raise RetryNodeNotInChain(",
        "        if node not in chain:\n            return  # MUTATED: 链外落点静默放行",
        ("tests/test_node_retry_417.py::test_retry_from_unknown_node_is_refused_loudly",),
        "链外重试落点静默放行＝起了一次语义不明的任务，而不是 409 点名拒绝（#417/#418）",
    ),
    Mutation(
        "node_steps_percent_denominator_self_computed",
        "frontend/src/features/sessions/progress.ts",
        "export function progressPercent(done: number, total: number): number {\n  if (total <= 0) {",
        "export function progressPercent(done: number, total: number): number {\n  total = done + 1  // MUTATED: 前端自造分母\n  if (total <= 0) {",
        ("src/features/sessions/nodeSteps.spec.ts::百分比只由已完成÷应跑总数派生，分母为 0 时是 0",),
        "百分比改吃前端自造分母＝与发射点现推的应跑总数漂移，对错数（#417）",
        runner="vitest",
    ),
    Mutation(
        "node_retry_cross_step_silently_ignored",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if retry_node and step != step_machine.STEP_STAGE1:",
        "        if retry_node and step == step_machine.STEP_STAGE1:  # MUTATED: 总闸方向反了，跨步进落点被静默吞掉",
        ("tests/test_node_retry_417.py::test_run_gate_refuses_cross_step_retry_without_executing",),
        "``_run`` 总闸失效＝带落点的任务在非阶段 1 步进里无声按默认步进执行，"
        "「从此节点重试」退化成假按钮（#417）",
    ),
    Mutation(
        "fake_switch_ignored",
        "src/minimax_h3_prompt/api/app.py",
        "    fake = fake_pipeline_enabled()\n",
        "    fake = False\n",
        ("tests/test_api_fake_pipeline.py"
         "::test_fake_pipeline_runs_both_stages_without_building_any_model",),
        "环境变量开着也照跑真实管线＝CI 的 E2E 会去打真实模型（#228 / D4-AC15 前提）",
    ),
    Mutation(
        "spike_add_data_dropped",
        "scripts/build_spike_exe.py",
        '        f"{SCRIPTS_DIR / PAGE_NAME};.",\n',
        '        f"{SCRIPTS_DIR / PAGE_NAME}.missing;.",\n',
        ("tests/test_spike_exe.py::test_pyinstaller_args_shape",),
        "本地页面不进包＝窗口起来一片空白，而构建照样报 PASS（#236）",
    ),
    Mutation(
        "spike_copy_metadata_dropped",
        "scripts/build_spike_exe.py",
        '        "--copy-metadata",\n        "pywebview",\n',
        "",
        ("tests/test_spike_exe.py::test_pyinstaller_args_shape",),
        "dist-info 不进包＝冻结后 importlib.metadata 读不到版本号，EXE 自报「未安装」，"
        "证据静默断掉（#236 首次构建实测）",
    ),
    Mutation(
        "spike_dist_dir_named_dist",
        "scripts/build_spike_exe.py",
        '    return str(Path(args.build_root) / "spike")',
        '    return str(Path(args.build_root) / "dist")',
        ("tests/test_spike_exe.py::test_build_output_dir_is_not_named_dist",),
        "输出目录改回 dist＝和 Vite 的 frontend/dist 同名互相覆盖（spec #235 §9）",
    ),
    Mutation(
        "path_root_derivation_reintroduced",
        "src/minimax_h3_prompt/config.py",
        "CONFIG_PATH = paths.config_path()\n",
        'CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "agent.yaml"\n',
        ("tests/test_path_root_guard.py::test_source_only_paths_module_derives_roots",),
        "根路径推导重新散落回业务模块＝冻结后静默指向不存在的解包路径，"
        "dist/数据根/配置一起失效且不报错（#237 / spec #235 §6）",
    ),
    Mutation(
        "log_redaction_off",
        "src/minimax_h3_prompt/logging_setup.py",
        "        text = text.replace(value, REDACTION_PLACEHOLDER)\n",
        "        text = text\n",
        ("tests/test_logging_setup.py::test_secret_values_are_redacted_before_write",),
        "脱敏失效＝密钥值原样写进 data/logs/ 并随诊断包外发（#239 / spec §8.1）",
    ),
    Mutation(
        "log_retention_off",
        "src/minimax_h3_prompt/logging_setup.py",
        "        if day is None or day >= cutoff:\n            continue\n",
        "        if day is None:\n            continue\n",
        ("tests/test_logging_setup.py::test_retention_keeps_last_n_days",),
        "保留窗口失效＝日志无限增长，N 天配置写了也不生效（#239 / spec §8.1）",
    ),
    Mutation(
        "log_dir_empty_switch_off",
        "src/minimax_h3_prompt/logging_setup.py",
        "        return Path(raw).expanduser() if raw else None\n",
        "        return Path(raw).expanduser() if raw else paths.logs_dir()\n",
        ("tests/test_logging_setup.py::test_empty_log_dir_env_means_no_file_logging",),
        "「空串＝不落盘」失效＝全量用例往仓库 logs/ 写文件，干净检出被污染（#239）",
    ),
    Mutation(
        "bundle_redaction_off",
        "src/minimax_h3_prompt/diagnostics.py",
        "    archive.writestr(name, logging_setup.redact_text(text, secrets))\n",
        "    archive.writestr(name, text)\n",
        ("tests/test_api_diagnostics.py::test_bundle_never_contains_secret_values",),
        "诊断包脱敏失效＝导出即泄密，假 key 自检这条硬条当场失守（#239 / spec §8.2）",
    ),
    # D5-6（#241）打包流水线：这四处漏了 PyInstaller 都不报错，只会「静默少东西」。
    Mutation(
        "exe_package_data_dropped",
        "src/minimax_h3_prompt/selfcheck.py",
        'PACKAGE_DATA_DIRS: tuple[str, ...] = ("prompts", "knowledge", "references")',
        'PACKAGE_DATA_DIRS: tuple[str, ...] = ("knowledge", "references")',
        ("tests/test_build_exe.py::test_pyinstaller_args_shape",),
        "漏收包内资源＝冻结后 prompts/knowledge 读不到，白屏或升版即挂（#241）",
    ),
    Mutation(
        "exe_own_dist_info_dropped",
        "scripts/build_exe.py",
        'METADATA_PACKAGES: tuple[str, ...] = (\n'
        '    "minimax-h3-prompt", "pywebview", "pythonnet", "clr-loader",\n)',
        'METADATA_PACKAGES: tuple[str, ...] = (\n'
        '    "pywebview", "pythonnet", "clr-loader",\n)',
        ("tests/test_build_exe.py::test_pyinstaller_args_shape",),
        "漏自己的 dist-info＝_resolve_version 抛 PackageNotFoundError，EXE 起不来（#241）",
    ),
    Mutation(
        "exe_output_dir_named_dist",
        "scripts/build_exe.py",
        "    return str(Path(args.build_root) / DIST_NAME)\n",
        '    return str(Path(args.build_root) / "dist")\n',
        ("tests/test_build_exe.py::test_pyinstaller_args_shape",),
        "输出目录叫 dist＝与 frontend/dist 互相覆盖（spec §9 的改名裁定）",
    ),
    Mutation(
        "exe_ffmpeg_dropped",
        "scripts/build_exe.py",
        '        "--add-binary",\n'
        '        f"{ffmpeg_path}{os.pathsep}imageio_ffmpeg/binaries",\n',
        "        #（变异：漏收 ffmpeg 二进制）\n",
        ("tests/test_build_exe.py::test_pyinstaller_args_shape",),
        "漏 ffmpeg＝冻结后接缝审计/拼接全挂，而构建不会报错（spec §9）",
    ),
    # D5 两轴复审（#243）：同一条事实被抄成多份时的守卫——改一处，另一处不许静默过时。
    Mutation(
        "credential_suffix_dropped",
        "src/minimax_h3_prompt/logging_setup.py",
        '    "_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIAL")\n',
        '    "_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")\n',
        ("tests/test_api_diagnostics.py::test_credential_suffix_is_redacted_in_logs_and_bundle",),
        "密钥后缀表少了 _CREDENTIAL＝日志与诊断包对同一环境变量一半判一半不判（#243 复审）",
    ),
    Mutation(
        "selfcheck_template_names_copied",
        "src/minimax_h3_prompt/selfcheck.py",
        "from .bootstrap import CONFIG_TEMPLATE_NAMES\n",
        'CONFIG_TEMPLATE_NAMES = ("agent.yaml", "image.yaml", "workflow.yaml", "library.yaml")\n',
        ("tests/test_selfcheck.py::test_config_template_names_come_from_bootstrap",),
        "模板清单抄第二份＝bootstrap 加一份模板时自检永远查不到（#243 复审）",
    ),
    Mutation(
        "verify_bundle_ignores_package_data_dirs",
        "scripts/build_exe.py",
        '        **{\n'
        '            f"包内资源 {name}": internal / "minimax_h3_prompt" / name\n'
        '            for name in PACKAGE_DATA_DIRS\n'
        '        },\n',
        '        "角色提示词": internal / "minimax_h3_prompt" / "prompts",\n'
        '        "领域知识": internal / "minimax_h3_prompt" / "knowledge",\n'
        '        "参考资料": internal / "minimax_h3_prompt" / "references",\n',
        ("tests/test_build_exe.py::test_verify_bundle_checks_every_package_data_dir",),
        "核对项写死三处＝新增资源目录时打包收了但校验不查（#243 复审）",
    ),
    Mutation(
        "env_port_beats_cli",
        "src/minimax_h3_prompt/api/__main__.py",
        "    if requested is not None:\n        return requested\n",
        "    if requested is None:\n        return requested\n",
        ("tests/test_api_entry.py::test_cli_port_beats_env",),
        "命令行不再压过 H3_PORT＝显式 `--port` 被环境变量静默盖掉（spec §5.2 的优先级）",
    ),
    Mutation(
        "appdata_dir_not_created",
        "src/minimax_h3_prompt/bootstrap.py",
        "        target.mkdir(parents=True, exist_ok=True)\n",
        "        pass\n",
        ("tests/test_config_bootstrap.py::test_frozen_start_creates_the_appdata_dir_without_an_env_file",),
        "不建 %APPDATA% 目录＝缺密钥提示让人复制的路径在干净机器上不存在（#243 复审）",
    ),
    Mutation(
        "missing_key_message_copied",
        "src/minimax_h3_prompt/model_factory.py",
        "        raise ConfigError(config_module.missing_api_key_message(\n"
        '            settings, context=f"LLM_PROVIDER={settings.provider}")) from exc\n',
        "        raise ConfigError(\n"
        '            f"缺失 {settings.api_key_env}：请在 {settings.purpose} 中配置"\n'
        '            f"（LLM_PROVIDER={settings.provider}）。") from exc\n',
        ("tests/test_model_config.py::test_missing_key_message_comes_from_one_builder",),
        "缺 key 文案各拼一份＝改落点只改一处，另一处把用户指到旧路径（#243 复审）",
    ),
    Mutation(
        "remove_path_skips_junction_guard",
        "scripts/worktree.sh",
        '    _unlink_worktree_deps "$target" 0 || exit 1\n'
        '    _refuse_top_level_junctions "$target" || exit 1\n',
        "    : # mutation: 跳过联接守卫\n",
        ("tests/test_worktree_script.py::test_remove_path_unlinks_frontend_junction_in_self_made_tree",),
        "自建工作树删前不摘联接＝git worktree remove 穿透删进主树依赖（2026-11-12 实测）",
    ),
    Mutation(
        "tests_do_not_isolate_host_env",
        "tests/conftest.py",
        '    allowed = os.getenv("H3_TEST_USE_ENV", "").strip().lower() in {"1", "true", "yes"}\n'
        "    if allowed:\n"
        "        yield\n"
        "        return\n",
        "    yield\n    return\n",
        ("tests/test_clean_env.py::test_default_mode_really_removes_the_api_keys",),
        "测试默认不隔离本机 .env＝同一条用例在开发机绿、干净检出红（2026-11-12 实测）",
    ),
    Mutation(
        "git_env_guard_detector_blind",
        "tests/test_git_subprocess_env.py",
        "            offenders.append(node.lineno)\n",
        "            pass  # mutation: 检测器看不见裸继承\n",
        ("tests/test_git_subprocess_env.py::test_detector_flags_bare_inheritance",),
        "检测器对裸继承不报＝git 用例裸继承 GIT_DIR 也过门，临时仓库写进外部库、建不出来"
        "（#373 实测：受害库被灌测试文件）",
    ),
    Mutation(
        "machine_path_sneaks_into_scripts",
        "scripts/ab_b_arm.py",
        '    PYTHONPATH="$(pwd -W)/src" <主树>/.venv/Scripts/python.exe \\\n',
        # 故意拼出本机路径，但**不在源码里写成连续字面量**：否则 test_no_machine_paths
        # 会咬到这条变异自己的夹具（守卫咬夹具不是守卫咬缺陷）。运行时仍是完整路径。
        '    PYTHONPATH="$(pwd -W)/src" '
        + "D:" + "/项目/python/MiniMax-H3-prompt/.venv/Scripts/python.exe \\\n",
        ("tests/test_no_machine_paths.py::test_no_machine_specific_paths_in_shipped_code",),
        "随仓脚本写死本机绝对路径＝换机器即错（accept_d5 复审曾抓到同款）",
    ),
    Mutation(
        "progress_stages_not_derived",
        "src/minimax_h3_prompt/workbench_store.py",
        "_PROGRESS_STAGES = frozenset(step_machine.STEPS)",
        "_PROGRESS_STAGES = frozenset("
        "{step_machine.STEP_STAGE1, step_machine.STEP_STAGE2})",
        ("tests/test_step_machine.py::test_progress_stages_derive_from_the_step_labels",),
        "进度取值另抄一份＝新加的 segmenting 只写到一半才在运行期炸（守卫形态要从常量派生）",
    ),
    # segment_tail_anchor_dropped 已退役（retro 2026-12-16）：锚点 jobs.py
    # ``_finish_segment_validation`` 的尾帧锚写入只在 description 非空时执行；
    # #435 后 base 不进机械段循环、导演台走自己的收尾，唯一进这里的 ref 路
    # ``_validate_ref_segment`` 恒返回空 description（ref 没有下段帧锚，见
    # test_api_segment_ref_loop 的 ``bridge_frame_descriptions`` 不落键断言）。
    # 该写入无活路可达＝永不为红，故退役；ref 段校验不写锚仍由上面那条用例钉住。
    Mutation(
        "segment_assembly_never_starts",
        "src/minimax_h3_prompt/api/jobs.py",
        "        return (SEGMENT_STEP_ASSEMBLE, 0)",
        "        return (SEGMENT_STEP_DONE, 0)",
        ("tests/test_api_fake_pipeline_ref.py::"
         "test_fake_ref_closed_loop_rejects_then_settles",),
        "末段通过后不自动拼接＝成片永远不产出、会话停在 awaiting_human"
        "（D6-AC9 静默失守，#248；ref 段循环仍活，目标自 #440 迁到桩管线 ref 闭环）",
    ),
    Mutation(
        "segment_assembly_reason_generalised",
        "src/minimax_h3_prompt/api/jobs.py",
        "            raise SegmentAssemblyRefused(film.reason)",
        '            raise SegmentAssemblyRefused("拼接失败")',
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_missing_segment_assembly_failure_names_segment",),
        "把 reason 改写成泛泛的「拼接失败」＝用户不知道补哪一段（D6-AC9 的点名要求，"
        "#248；ref 段循环仍活，目标自 #440 迁到 ref 缺段用例）",
    ),
    Mutation(
        "segment_resume_rewrites_validating",
        "src/minimax_h3_prompt/api/jobs.py",
        "            if status == SEGMENT_STATUS_VALIDATING:\n"
        "                return (SEGMENT_STEP_VALIDATE, number)\n",
        "            if status == SEGMENT_STATUS_VALIDATING:\n"
        "                return (SEGMENT_STEP_WRITE, number)\n",
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_resume_validating_segment_revalidates_instead_of_rewriting",),
        "重启把「已交视频、待校验」的段当成没写过＝重试丢掉用户交的素材、要求重交"
        "（D6-AC11 断点续跑失守，#249；ref 段循环仍活，目标自 #440 迁到 ref 续跑用例）",
    ),
    Mutation(
        "segment_resume_skips_unwritten",
        "src/minimax_h3_prompt/api/jobs.py",
        "            if status == SEGMENT_STATUS_PENDING:\n"
        "                return (SEGMENT_STEP_WRITE, number)\n",
        "            if status == SEGMENT_STATUS_PENDING:\n"
        "                return (SEGMENT_STEP_DONE, number)\n",
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_resume_pending_segment_rewrites_instead_of_skipping",),
        "重启不给「未写词」的段重起写词 job＝重试空转收尾、会话卡在没有待办的半截"
        "（spec §10 恢复失守，#249；ref 段循环仍活，目标自 #440 迁到 ref 续跑用例）",
    ),
    Mutation(
        "fake_segment_frames_ignore_the_tier_table",
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "    return H3_TIER_FRAMES[tier]",
        "    return int(round(seconds * H3_VIDEO_FPS))",
        ("tests/test_api_fake_pipeline_segments.py"
         "::test_stub_segment_video_passes_the_real_gate",),
        "桩造件绕开实测帧数表＝6 秒档造出 144 帧，真实闸门只报「无法确证档位」而不报错，"
        "CI 会静默变假绿（D6-AC13，#250）",
    ),
    Mutation(
        "fake_segment_video_accepts_unknown_tiers",
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "    if tier not in H3_TIER_FRAMES or abs(seconds - tier) > 1e-6:\n",
        "    if False:\n",
        ("tests/test_api_fake_pipeline_segments.py"
         "::test_stub_segment_video_refuses_unknown_tiers",),
        "档外秒数也静默造件＝8 秒件只拿到 unknown tier warning，CI 误以为档位已验证"
        "（D6-AC13，#250）",
    ),
    Mutation(
        "fake_segment_plan_ignores_tiers",
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "    return best[total_s]",
        "    return None",
        ("tests/test_api_fake_pipeline_segments.py"
         "::test_stub_segment_plan_uses_only_h3_tier_lengths",),
        "桩规划退回按 10 秒上限等分＝18 秒拆成 2×9 秒，段长不再是 H3 可生成档位（#250）",
    ),
    Mutation(
        "end_hook_reply_negation_first",
        "src/minimax_h3_prompt/segment_validation.py",
        "    if any(marker in head for marker in _NO_CONFLICT_MARKERS):\n"
        "        return \"\"\n"
        "    if any(marker in head for marker in _CONFLICT_MARKERS):\n"
        "        return detail or lines[0]\n",
        "    if any(marker in head for marker in _CONFLICT_MARKERS):\n"
        "        return detail or lines[0]\n"
        "    if any(marker in head for marker in _NO_CONFLICT_MARKERS):\n"
        "        return \"\"\n",
        ("tests/test_segment_validation.py::test_parse_end_hook_reply",),
        "无冲突类后判＝「无冲突」里含「冲突」，一致的尾帧被读成冲突，"
        "每段都挂一条假提示（#270；ADR 0039 起语义检查只提示、不阻断）",
    ),
    Mutation(
        "end_hook_difference_becomes_a_blocking_path",
        # spec #356 缝 3 的新用例钉「差异说明仍不阻断」：判据返回非空差异时**抛错**，
        # 就重新长出一条能把段判死的分支（ADR 0039／0040 已封口）。锚点取 ``judge_end_hook``
        # 返回前那一段（全仓恰好一次）。
        "src/minimax_h3_prompt/segment_validation.py",
        '    warning = parse_end_hook_reply(result.text)\n'
        "    if warning is None:\n"
        '        raise ValueError(f"语义判据回复不可解析：{result.text!r}")\n'
        "    return warning",
        '    warning = parse_end_hook_reply(result.text)\n'
        "    if warning is None:\n"
        '        raise ValueError(f"语义判据回复不可解析：{result.text!r}")\n'
        "    if warning:\n"
        '        raise ValueError(f"尾帧与本段末态冲突：{warning}")\n'
        "    return warning",
        ("tests/test_segment_validation.py"
         "::test_semantic_difference_reaches_the_three_part_review_notice",),
        "差异说明变成阻断路径＝判据重新长出「能把段判死」的分支，一次读图说不准就让"
        "整条长片卡死，而提示文案与载荷形状照旧（spec #356 缝 3；ADR 0039／0040）",
    ),
    Mutation(
        "end_hook_prompt_drops_support_surface",
        "src/minimax_h3_prompt/segment_validation.py",
        '        "只判断**关键事实**是否冲突：场景/地点（含人物所坐或所靠的支撑面，"\n'
        '        "如堤顶还是矮墙、桥面还是台阶）、主体是否在场、本段的大动作是否发生、"\n',
        '        "只判断**关键事实**是否冲突：场景/地点、主体是否在场、'
        '本段的大动作是否发生、"\n',
        ("tests/test_segment_validation.py"
         "::test_build_prompt_only_checks_key_facts_and_excludes_unobservable_details",),
        "「场景/地点」类丢掉「人物所坐或所靠的支撑面」＝坐在矮墙而计划是堤顶这类偏离"
        "重新看不见，判据退回 #360 之前的口径",
    ),
    Mutation(
        "end_hook_prompt_excludes_support_surface",
        "src/minimax_h3_prompt/segment_validation.py",
        '        "以下情况不算不符：人物自身的左右、具体是哪只手、视线朝向、'
        '描述里没有覆盖到的内容、"\n',
        '        "以下情况不算不符：人物自身的左右、具体是哪只手、视线朝向、'
        '人物所坐或所靠的支撑面、描述里没有覆盖到的内容、"\n',
        ("tests/test_segment_validation.py"
         "::test_build_prompt_only_checks_key_facts_and_excludes_unobservable_details",),
        "把「支撑面」塞进排除清单＝同一件事既要求核又说不算不符，判据自相矛盾且"
        "那条区分句被架空（#360 明确要求「不在排除清单内」）",
    ),
    Mutation(
        "event_log_latest_of_type_takes_the_first_match",
        "src/minimax_h3_prompt/workbench_store.py",
        "        return matches[-1] if matches else None\n",
        "        return matches[0] if matches else None\n",
        ("tests/test_event_log.py"
         "::test_latest_of_type_picks_the_last_match_at_or_before_the_cursor",),
        "补发「游标之前最近一条进度」取成最早一条＝刷新后节点停在旧节点（#271）",
    ),
    Mutation(
        "segment_out_legacy_key_ignored",
        "src/minimax_h3_prompt/workbench_store.py",
        '        if isinstance(data, dict) and "semantic_warning" not in data:\n'
        "            legacy = semantic_warning_of(data)\n"
        "            if legacy:\n"
        '                data = {**data, "semantic_warning": legacy}\n',
        '        if isinstance(data, dict) and "semantic_warning" not in data:\n'
        "            legacy = semantic_warning_of(data)\n"
        "            if False:\n"
        '                data = {**data, "semantic_warning": legacy}\n',
        ("tests/test_workbench_store.py"
         "::test_segment_out_reads_legacy_rejection_reason_as_semantic_warning",),
        "旧快照的 rejection_reason 读不出来＝已有会话的语义提示整段消失、且不报错（#270）",
    ),
    Mutation(
        "batch_crlf_guard_off",
        "start_web.cmd",
        "setlocal\r\n",
        "setlocal\n",
        ("tests/test_script_line_endings.py::test_batch_files_have_crlf_line_endings",),
        "批处理落成裸 LF＝cmd.exe 把命令劈开执行，双击一闪就关（2026-11-13 实测）",
        normalize_newlines=False,
    ),
    Mutation(
        "replay_drops_segment_index",
        "src/minimax_h3_prompt/workbench_store.py",
        '_ACTION_ITEM_INDEX_KEYS: tuple[str, ...] = ("segment_index", "asset_index")',
        '_ACTION_ITEM_INDEX_KEYS: tuple[str, ...] = ("asset_index",)',
        ("tests/test_api_events.py::test_action_item_payload_survives_snapshot_replay",),
        "重放不还原段号＝崩溃补齐后待办又说不出「在等第几段」，"
        "段循环的恢复只能靠人去翻产物名（#254）",
    ),
    Mutation(
        "ref_capacity_gate_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "        check_reference_capacity(items, where=where)",
        "        return",
        ("tests/test_api_ref_assets.py::"
         "test_tenth_picture_is_refused_and_names_the_picture_bucket",),
        "同步容量闸失效＝第 10 张图在上传时就放行，直到真跑起来在文本编码器上"
        "OOM（2026-10-22 实测 232 GiB）才炸（#255）",
    ),
    Mutation(
        "ref_asset_delete_lock_off",
        "src/minimax_h3_prompt/workbench_store.py",
        '        if (route_capabilities(session.brief).uses_asset_ledger\n'
        '                and session.status != "created"):',
        '        if (False and route_capabilities(session.brief).uses_asset_ledger\n'
        '                and session.status != "created"):',
        ("tests/test_api_ref_assets.py::test_delete_after_start_is_locked",),
        "撤销锁失效＝素材循环开始后还能删台账行，已写好的资产图词与图脱钩，"
        "派生清单也少一件（#255 / #282）",
    ),
    Mutation(
        "asset_loop_stalls_on_an_abandoned_item",
        "src/minimax_h3_prompt/workbench_store.py",
        '             and str(entry.get("status")) not in (\n'
        "                 ASSET_LEDGER_STATUS_PASSED, ASSET_LEDGER_STATUS_ABANDONED))),",
        '             and str(entry.get("status")) != ASSET_LEDGER_STATUS_PASSED)),',
        ("tests/test_api_asset_loop.py::"
         "test_abandoning_an_item_skips_it_and_lets_the_next_one_proceed",),
        "放弃行仍算「当前件」＝放弃之后进度永远停在那件上，放弃键成了第二种死锁"
        "（#282，spec #279「跳过 abandoned 行」）",
    ),
    Mutation(
        "asset_position_lock_off",
        "src/minimax_h3_prompt/workbench_store.py",
        "        if (not route_capabilities(session.brief).uses_asset_ledger\n"
        "                or session.status == \"created\"):\n"
        "            return",
        "        if True:\n"
        "            return",
        ("tests/test_api_ref_assets.py::"
         "test_registration_after_start_refuses_named_pictures",),
        "位置锁整体失效＝起跑后带语义名的图能绕过待办卡直接登记，台账上出现没人校过的正本"
        "（#279 复审，spec §12「ref 的上传口只剩视频/音频补交」）",
    ),
    Mutation(
        "asset_extra_gate_not_blocking",
        "src/minimax_h3_prompt/api/jobs.py",
        "            if (session.brief.is_ref\n"
        "                    and not asset_extras_settled(session.action_items)):",
        "            if False:",
        ("tests/test_api_asset_extra.py::"
         "test_restart_keeps_the_gate_and_rehangs_it_after_a_crash_like_snapshot",),
        "补交口不拦＝循环走完（含零资产）直接进阶段 2，视频/音频补交这一步被静默跳过"
        "（#284，spec #279「它是阻塞的：不解掉就不进阶段 2」）",
    ),
    Mutation(
        "asset_extra_step_reused_as_loop",
        "src/minimax_h3_prompt/api/jobs.py",
        "                return step_machine.STEP_ASSET_EXTRA",
        "                return step_machine.STEP_ASSET_LOOP",
        ("tests/test_api_asset_extra.py::"
         "test_the_extras_gate_is_its_own_step_between_loop_and_stage2",),
        "补交档复用素材循环＝进度条在补交口仍写「素材循环」，用户看不出循环已走完"
        "（#279 §步骤机）",
    ),
    Mutation(
        "asset_extra_capacity_not_recomputed",
        "src/minimax_h3_prompt/api/jobs.py",
        '                    self.store.ensure_ref_capacity(usable, where="补交素材")',
        "                    pass",
        ("tests/test_api_asset_extra.py::"
         "test_capacity_is_recomputed_when_the_gate_settles",),
        "落定不再现算容量＝注入卡与段内子集用的快照合法性只剩上传时那一半保证"
        "（#284，spec #279「补交口落定之后，容量闸门按当时台账现算」）",
    ),
    Mutation(
        "asset_loop_settles_a_rejected_item",
        "src/minimax_h3_prompt/api/jobs.py",
        "            row[\"status\"] = (ASSET_LEDGER_STATUS_PASSED if passed\n"
        "                             else ASSET_LEDGER_STATUS_PENDING)",
        "            row[\"status\"] = ASSET_LEDGER_STATUS_PASSED",
        ("tests/test_api_asset_loop.py::"
         "test_proofread_failure_reopens_the_same_item_and_leaves_the_prompt_untouched",),
        "不通过也落定＝校对结论只是建议，下一件会照样推进，差异清单永远无人处理（#256）",
    ),
    Mutation(
        "asset_loop_submit_not_marked_registered",
        "src/minimax_h3_prompt/api/jobs.py",
        '                        current_entry["status"] = ASSET_LEDGER_STATUS_REGISTERED',
        "                        pass",
        ("tests/test_api_asset_loop.py::"
         "test_submitting_an_image_marks_the_row_registered_until_proofread",),
        "交图不置 registered＝「交回了、还没校对」那一段在台账上看不见，"
        "与「还没交」混成同一个状态（#279 复审，spec「台账与进度」）",
    ),
    Mutation(
        "asset_capacity_counts_abandoned_rows",
        "src/minimax_h3_prompt/workbench_store.py",
        "        for entry in entries\n"
        "        if str(entry.get(\"status\")) != ASSET_LEDGER_STATUS_ABANDONED\n"
        "    ]",
        "        for entry in entries\n"
        "    ]",
        ("tests/test_api_ref_assets.py::"
         "test_abandoned_rows_do_not_count_against_ref_capacity",),
        "放弃件算进容量＝界面显示 7/9 全绿、上传却 422，同一份台账在两处读出两个数字"
        "（#279 复审）",
    ),
    Mutation(
        "asset_manifest_derived_only_once",
        "src/minimax_h3_prompt/api/jobs.py",
        "        derive = route_uses_asset_ledger(session.brief)",
        "        derive = (not session.asset_manifest_derived) and session.brief.is_ref",
        ("tests/test_api_ref_assets.py::"
         "test_revise_reruns_stage1_and_the_ledger_follows_the_new_manifest",),
        "修订重跑不重派生＝台账停在旧清单上，对账硬失败失效，退化成出词时"
        "「阶段 1 没有为「旧名」写提示词」（#279 复审）",
    ),
    Mutation(
        "asset_loop_reopens_the_wrong_number",
        "src/minimax_h3_prompt/api/jobs.py",
        "                status=\"pending\", created_at=_now(), asset_index=number,\n"
        "                reason=reason,\n",
        "                status=\"pending\", created_at=_now(), asset_index=number + 1,\n"
        "                reason=reason,\n",
        ("tests/test_api_asset_loop.py::"
         "test_proofread_failure_reopens_the_same_item_and_leaves_the_prompt_untouched",),
        "重开的件号错位＝用户被要求交下一件的图，而第 N 件永远定不了稿（#256）",
    ),
    Mutation(
        "proofread_vision_model_not_replayed",
        "src/minimax_h3_prompt/workbench_store.py",
        "                    for key in _ACTION_ITEM_PROOFREAD_KEYS:\n"
        "                        if isinstance(payload.get(key), str):\n"
        "                            item[key] = payload[key]",
        "                    for key in ():\n"
        "                        if isinstance(payload.get(key), str):\n"
        "                            item[key] = payload[key]",
        ("tests/test_api_asset_loop.py::"
         "test_the_proofread_report_survives_snapshot_replay",),
        "重放不补读图模型名＝刷新一次，校对结论那一行的模型就退回「未知」（#292）",
    ),
    Mutation(
        "r2v_stage1_derivation_skipped",
        "src/minimax_h3_prompt/api/jobs.py",
        "        derive = route_uses_asset_ledger(session.brief)\n",
        "        derive = session.brief.is_ref\n",
        ("tests/test_api_fake_pipeline_director_r2v.py::"
         "test_fake_r2v_asset_manifest_mismatch_fails_stage1_before_review",),
        "r2v 阶段 1 收尾不派生素材清单＝对账在阶段 1 收尾不跑、审查卡照常挂出"
        "（闭环会靠后续入口补派生，但阶段 1 硬失败的契约已被绕开；2026-12-17 修正："
        "r2v 与 ref 同口径零素材起跑）",
    ),
    Mutation(
        "r2v_zero_start_gate_reintroduced",
        "src/minimax_h3_prompt/workbench_store.py",
        "    def ensure_can_advance(self, detail: SessionDetail) -> None:\n"
        "        \"\"\"推进前的闸门（#217 的作业入口复用这一处判定）。\"\"\"\n",
        "    def ensure_can_advance(self, detail: SessionDetail) -> None:\n"
        "        \"\"\"推进前的闸门（#217 的作业入口复用这一处判定）。\"\"\"\n"
        "        if detail.brief.director_mode == \"r2v\" and not detail.brief.refs:\n"
        "            raise ActionItemPending(\"变异：零素材 r2v 仍被挡\")\n",
        ("tests/test_api_ref_assets.py::"
         "test_director_r2v_starts_with_zero_pictures",),
        "把 r2v 起跑门槛加回去＝零素材 r2v 又被 409 拦在阶段 1 之前（已废弃的预上传方案）",
    ),
    Mutation(
        "film_injection_card_never_written",
        "src/minimax_h3_prompt/api/jobs.py",
        "        # 整片注入卡是进收尾前的最后一件产物（D7 §9 / #257）：入口只此一处，\n"
        "        # 写失败即本 job 失败。它不进下面的 state / brief，模型看不到它。\n"
        "        self._write_film_injection_card(session_id, job_id)",
        "        pass  # 变异：整片注入卡漏产出（#257 的锚随 #410 收尾改形同步）",
        ("tests/test_api_injection_card.py::"
         "test_film_card_is_written_between_the_asset_loop_and_stage2",),
        "整片卡漏产出＝素材循环结束到阶段 2 之间少一件产物，用户进 ComfyUI 时"
        "没有接线清单且不报错（#257，spec §9）",
    ),
    Mutation(
        "film_injection_card_paths_not_anchored",
        "src/minimax_h3_prompt/injection_card.py",
        "resolve_asset_path(ledger, entry, session_dir=session_dir)",
        "resolve_asset_path(ledger, entry)",
        ("tests/test_api_injection_card.py::"
         "test_film_card_is_written_between_the_asset_loop_and_stage2",),
        "卡上只写相对路径＝工作台会话的素材在会话目录里，用户照卡找不到正本（#257）",
    ),
    Mutation(
        "segment_injection_card_pattern_off",
        "src/minimax_h3_prompt/workbench_store.py",
        '_SEGMENT_INJECTION_CARD_FILENAME = r"injection-card-\\d{2}\\.md"',
        '_SEGMENT_INJECTION_CARD_FILENAME = r"injection-card-\\d{3}\\.md"',
        ("tests/test_api_injection_card.py::"
         "test_segment_card_writer_persists_and_registers_the_exact_text",),
        "段级卡模式失效＝写入口落盘后产物清单看不到、content 端点也读不出（#257）",
    ),
    Mutation(
        "ref_planning_falls_back_to_base",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if session.brief.is_ref:\n"
        "            plans = self._plan_ref_segments(session_id, job_id, directory, session)",
        "        if False:\n"
        "            plans = self._plan_ref_segments(session_id, job_id, directory, session)",
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_planning_uses_ref_route_and_writes_segment_product",),
        "路线分叉恒假＝ref 按 base 规划并写 shot-NN.md，段内子集、顺序卡与分镜表整条"
        "静默消失（#258，spec §10）",
    ),
    Mutation(
        "reopen_clears_the_asset_subset",
        "src/minimax_h3_prompt/api/jobs.py",
        "                    target[\"status\"] = SEGMENT_STATUS_WAITING_VIDEO\n"
        "                    target[\"video_asset_id\"] = \"\"",
        "                    target[\"status\"] = SEGMENT_STATUS_WAITING_VIDEO\n"
        "                    target[\"video_asset_id\"] = \"\"\n"
        "                    target[\"assets\"] = []",
        ("tests/test_api_segment_ref_loop.py::test_ref_passed_segment_can_be_reopened",),
        "换一段顺手清子集＝用户只想换视频，段内参考素材被悄悄推倒重算（#258，"
        "spec §5.5「只换视频」）",
    ),
    Mutation(
        "ref_validation_falls_back_to_frame_chain",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if session.brief.is_ref:\n"
        "            # ref 没有桥接帧、也没有「尾帧对照末态」这一道（ADR 0011）：段尾语义在",
        "        if False:\n"
        "            # ref 没有桥接帧、也没有「尾帧对照末态」这一道（ADR 0011）：段尾语义在",
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_segment_validation_skips_bridge_frame_and_vision",),
        "ref 校验退回帧链＝多参段开始剥尾帧读图判 end_hook，ADR 0011 明令不做的"
        "那一道又接回来（#258）",
    ),
    Mutation(
        "fake_asset_proofread_never_rejects",
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "    if number != first_number or round_no > 0:\n        return True, \"\"",
        "    if True:\n        return True, \"\"",
        ("tests/test_api_fake_pipeline_ref.py::"
         "test_fake_ref_closed_loop_rejects_then_settles",),
        "桩校对永远通过＝CI 里「不通过重开」那条路从未被走到，票面要求的第二条分支"
        "静默缺席（#259）",
    ),
    Mutation(
        "ref_rewrite_preservation_skipped",
        # 带意见改词的保留面断言被摘掉（#425）：断言函数里「changed 非空就抛」
        # 这条条件被改成恒不抛——模型顺手改锁死末态时改词仍会落盘记账，
        # 纯函数用例与工作台用例两条守卫面同时红（打在被测断言面本身）。
        "src/minimax_h3_prompt/ref_segments.py",
        "    if changed:\n"
        "        raise RefRewritePreservationError(changed)",
        "    if False:  # 变异：保留面断言恒不抛（#425）\n"
        "        raise RefRewritePreservationError(changed)",
        ("tests/test_ref_segment_revision.py::"
         "test_preserved_assertion_rejects_a_tampered_locked_declaration",
         "tests/test_api_segment_ref_loop.py::"
         "test_ref_feedback_rewrite_preservation_failure_keeps_the_word_and_segment"),
        "保留面断言摘掉＝模型改掉定义块/锁死声明静默落盘，段间衔接的对照物"
        "与正文失同步无人拦（#425）",
    ),
    Mutation(
        "ref_rewrite_feedback_entry_closed",
        # ref 带意见入口被关回去（#425）：受理面把非空意见又打回 409，
        # 「补带意见改词入口」这条守卫当场红（应返回 ref_rewrite job 得 409）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                if is_ref_mode(mode):\n"
        "                    if feedback:",
        "                if is_ref_mode(mode):\n"
        "                    if False:  # 变异：ref 带意见入口关回（#425）",
        ("tests/test_api_segment_ref_loop.py::"
         "test_ref_feedback_rewrite_changes_only_the_body_and_wastes_only_this_segment",),
        "ref 带意见入口关回＝用户有意见时只能整段重掷、画面正文改不动（#425）",
    ),
    Mutation(
        "mutation_anchor_drift_detected",
        "src/minimax_h3_prompt/workbench_store.py",
        '_ACTION_ITEM_INDEX_KEYS: tuple[str, ...] = ("segment_index", "asset_index")',
        '_ACTION_ITEM_INDEX_KEYS: tuple[str, ...] = ("segment_index",)',
        ("tests/test_mutation_anchors.py::test_every_mutation_anchor_is_unique",),
        "锚点随重构漂走＝这条变异静默变成摆设，只有在 full 里被报成「存活」；"
        "快档必须当场红（retro 2026-11-13）",
    ),
    Mutation(
        "mutation_test_node_drift_detected",
        "tests/test_api_asset_loop.py",
        "def test_proofread_failure_reopens_the_same_item_and_leaves_the_prompt_untouched(",
        "def test_proofread_failure_reopens_the_same_item_renamed(",
        ("tests/test_mutation_anchors.py::test_every_referenced_test_node_exists",),
        "用例改名而锚点没跟＝pytest 以「收集失败」收场、脚本却记「杀死」，"
        "守卫早没了、报表仍全绿（retro 2026-11-15，#287 实测）",
    ),
    Mutation(
        "decision_whitelist_inlined_again",
        "src/minimax_h3_prompt/api/jobs.py",
        "                    elif decision in step_machine.EXPLICIT_ASSET_DECISIONS:",
        "                    elif decision in (\n"
        "                            step_machine.DECISION_REWORD_REROLL,\n"
        "                            step_machine.DECISION_REROLL,\n"
        "                            step_machine.DECISION_ACCEPT_IMAGE_FACTS,\n"
        "                            step_machine.DECISION_KEEP_DESCRIPTION,\n"
        "                            step_machine.DECISION_RESTORE_PROMPT):",
        ("tests/test_decision_whitelists.py::"
         "test_decision_whitelists_are_named_constants",),
        "决议白名单写回表达式＝同一张表出现第二份副本，改一处漏一处不会报错"
        "（retro 2026-11-15；#286 复审的事件/快照两处口径）",
    ),
    Mutation(
        "ref_concat_trims_first_frame",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if session.brief.is_ref:\n"
        "            strategy = ConcatStrategy.STREAM_COPY_FIRST\n"
        "        else:\n"
        "            strategy = ConcatStrategy.TRIM_FIRST_FRAME",
        "        strategy = ConcatStrategy.TRIM_FIRST_FRAME",
        ("tests/test_api_fake_pipeline_ref.py::"
         "test_fake_ref_closed_loop_rejects_then_settles",),
        "ref 套用首尾帧链的裁首帧＝用户交回的帧被吃掉一帧，多参成片比段之和短"
        "（#259，D7 §10 复用拼接件但路线口径不同）",
    ),
    Mutation(
        "director_frame_gate_reads_variant",
        "src/minimax_h3_prompt/step_machine.py",
        "    if is_director_mode(brief.mode):\n"
        "        return director_frame_variant(brief) in FRAME_VARIANTS\n"
        "    return needs_frame_submission(brief.variant)",
        "    if False:\n"
        "        return director_frame_variant(brief) in FRAME_VARIANTS\n"
        "    return needs_frame_submission(brief.variant)",
        ("tests/test_step_machine.py::"
         "test_frame_submission_predicate_reads_the_director_frame_variant",),
        "帧待办判据退回读 brief.variant（导演台恒 T2VA 占位）＝ i2v/fl2v 静默不出"
        "开场首帧待办，用户导入导演包才发现段里没图（#261，D8 §6.4）",
    ),
    Mutation(
        "reopen_cache_root_check_off",
        "src/minimax_h3_prompt/director/cache.py",
        "        Path(directory).resolve().relative_to(Path(root).resolve())",
        "        Path(directory).resolve()",
        ("tests/test_api_director_segments.py::"
         "test_cache_directory_outside_the_configured_root_is_rejected_by_itself",
         "tests/test_api_director_segments.py::"
         "test_reopen_refuses_a_cache_directory_linked_outside_the_root",
         # #394 复审 B1：目录级判据搬进 director.cache 后，CLI 删缓存也走这一份——
         # 钉上它的用例，守卫失效时两侧一起红。
         "tests/test_api_director_segments.py::"
         "test_cli_rewrite_cache_delete_refuses_a_cache_directory_linked_outside_the_root"),
        "缓存目录级判据失效＝目录被链接到根外时逐文件校验的基准也跟着跑出去，"
        "级联删的是别人的文件（#265，D8 §11）",
    ),
    Mutation(
        "reopen_cache_file_check_off",
        "src/minimax_h3_prompt/director/cache.py",
        "            Path(path).resolve().relative_to(base)",
        "            Path(path)",
        ("tests/test_api_director_segments.py::"
         "test_reopen_refuses_a_cache_file_symlinked_outside_the_root",),
        "逐文件越界校验失效＝符号链接指向的段文件被当成缓存删掉，"
        "「一个文件都不删」的语义失守（#265，D8 §11）",
    ),
    Mutation(
        "reopen_keeps_downstream_todos",
        "src/minimax_h3_prompt/api/jobs.py",
        "                    return (existing.segment_index is not None\n"
        "                            and int(existing.segment_index) >= int(index))",
        "                    return False",
        ("tests/test_api_director_segments.py::"
         "test_reopen_drops_pending_todos_of_later_segments",),
        "换段不清下游待办＝界面同时挂着第 1、2 段的表单，第 2 段的待办是旧锚点算的"
        "（#265，D8 §11「每段恰好一个待办」）",
    ),
    Mutation(
        "delivery_skips_final_film_verdict",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if not ok:\n"
        "            raise FinalFilmMismatch(",
        "        if False:\n"
        "            raise FinalFilmMismatch(",
        ("tests/test_api_director_delivery.py::"
         "test_final_film_mismatch_uses_the_shared_verdict",),
        "交付不调 final_film_verdict＝画幅不符的片子被归档成「已交付」，"
        "`deliver` 自己根本不查宽高（#266，spec §12.3）",
    ),
    Mutation(
        "stub_director_plan_falls_back_to_single_segment",
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "    if _is_fl2v and float(total_s) > 10:",
        "    if _is_fl2v and float(total_s) > 100:",
        ("tests/test_api_director_delivery.py::"
         "test_default_stub_plan_reaches_the_delivery_todo",),
        "桩计划退回单段＝E2E 再走不到切镜段图槽与两种按需词，却仍然全绿"
        "（#266，spec §19「桩管线覆盖到导演台」）",
    ),
    Mutation(
        "frontend_freshness_never_rebuilds",
        "scripts/start_web.py",
        "    if newest is None or newest > dist_index.stat().st_mtime:\n"
        "        return BUILD_REASON_SOURCE_NEWER\n",
        "    if False:\n        return BUILD_REASON_SOURCE_NEWER\n",
        ("tests/test_start_web_freshness.py::"
         "test_source_newer_than_the_build_triggers_a_rebuild",),
        "新鲜度判据恒不重建＝源码改了照样复用旧界面，对着已不存在的 bug 排查"
        "（#275 / #274 §A 的现场）",
    ),
    Mutation(
        "proofread_omissions_block_settling",
        "src/minimax_h3_prompt/asset_proofread.py",
        "        return not self.deviations",
        "        return not self.deviations and not self.omissions",
        ("tests/test_asset_proofread.py::"
         "test_omissions_alone_do_not_make_the_report_dirty",
         "tests/test_api_asset_loop.py::"
         "test_omissions_without_deviations_settle_the_item_and_stay_visible"),
        "补漏重新参与通过判定＝细节密集的身份板永远定不了稿，素材循环在结构上"
        "死锁（#286 事故 2 / #287）",
    ),
    Mutation(
        "reword_locked_feature_guard_off",
        "src/minimax_h3_prompt/asset_loop.py",
        "    if missing:\n"
        "        raise LockedFeaturesLost(",
        "    if False:\n"
        "        raise LockedFeaturesLost(",
        ("tests/test_api_asset_loop.py::"
         "test_reword_that_drops_a_locked_feature_is_not_written",),
        "撤掉加法守卫＝删掉锁死条目的改写照样落盘，判偏差的锚点当场失效，"
        "而卡片上不会有任何待裁项（#288）",
    ),
    Mutation(
        "reword_round_not_logged",
        "src/minimax_h3_prompt/api/jobs.py",
        "        log_asset_round(\n"
        "            directory, name=name, kind=variant.kind,\n"
        "            trigger=TRIGGER_REGEN_AI_REWORD,\n"
        "            feedback=_reword_feedback(deviations),\n"
        "            prompt_before=current, prompt_after=new_prompt)",
        "        pass  # 变异：改完不记账",
        ("tests/test_api_asset_loop.py::"
         "test_reword_reroll_runs_as_a_background_job_and_only_adds",),
        "改词不落轮次账＝「这条词什么时候被谁改过」永久无据可查，恢复动作也"
        "分不清合法改写与坏词（#288 / spec #286 US21）",
    ),
    Mutation(
        "proofread_unavailable_hangs_instead_of_settling",
        "src/minimax_h3_prompt/api/jobs.py",
        '                    "passed": True, "reason": _unproofread_reason(exc),\n'
        '                    "vision_model": vision_model}',
        '                    "passed": False, "reason": _unproofread_reason(exc),\n'
        '                    "vision_model": vision_model}',
        ("tests/test_api_asset_loop.py::"
         "test_a_failed_reading_call_settles_the_item_and_names_the_step",
         "tests/test_api_asset_loop.py::"
         "test_an_unparsable_reading_settles_the_item_and_names_the_step",
         "tests/test_api_asset_loop.py::"
         "test_an_unavailable_vision_client_settles_the_item_and_names_the_step"),
        "读图不可用改回挂卡＝一次服务波动就把这一件打回重交，用户白等一轮且"
        "「没交图」与「没校对」混成同一个状态（#290，spec #286「读图不可用」）",
    ),
    Mutation(
        "facts_merged_mid_flight",
        "src/minimax_h3_prompt/api/jobs.py",
        "_SETTLING_ASSET_DECISIONS = frozenset({\n"
        "    step_machine.DECISION_ACCEPT_IMAGE_FACTS,\n"
        "    step_machine.DECISION_KEEP_DESCRIPTION,\n"
        "})",
        "_SETTLING_ASSET_DECISIONS = frozenset({\n"
        "    step_machine.DECISION_ACCEPT_IMAGE_FACTS,\n"
        "    step_machine.DECISION_KEEP_DESCRIPTION,\n"
        "    step_machine.DECISION_REROLL,\n"
        "})",
        ("tests/test_api_asset_loop.py::test_rerolling_does_not_merge_the_facts",),
        "重掷中途也并入补漏＝还没定下来的图把细节写进描述，下一轮按新图重交时"
        "描述里留着上一张图的事实（#289，spec #286「并入发生在定稿那一刻」）",
    ),
    Mutation(
        "facts_not_deduped",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if not fact or fact in merged or fact in facts:\n"
        "            continue",
        "        if not fact:\n"
        "            continue",
        ("tests/test_api_asset_loop.py::"
         "test_a_fact_observed_again_is_not_merged_twice",),
        "补漏不去重＝同一件反复校对把同一句话并进描述十遍（#289，"
        "spec #286「去重判据：观察文本已逐字出现则跳过」）",
    ),
    Mutation(
        "proofread_conclusion_shape_unchecked",
        "src/minimax_h3_prompt/workbench_store.py",
        "    if value is None:\n"
        "        return\n"
        "    if not isinstance(value, dict):",
        "    if True:\n"
        "        return\n"
        "    if not isinstance(value, dict):",
        ("tests/test_event_log.py::test_proofread_conclusion_must_be_well_shaped",),
        "校对结论形状不校验＝半截结论照旧进事件流，重放后改词作业读到空串/非列表"
        "就静默改错方向（#288，spec #286「结构化偏差清单」）",
    ),
    Mutation(
        "decision_whitelist_drops_settling_exits",
        "src/minimax_h3_prompt/api/jobs.py",
        "                    if decision in step_machine.EXPLICIT_ASSET_DECISIONS",
        "                    if decision in (step_machine.DECISION_REWORD_REROLL,\n"
        "                                    step_machine.DECISION_REROLL,\n"
        "                                    step_machine.DECISION_RESTORE_PROMPT)",
        ("tests/test_api_asset_loop.py::"
         "test_settling_exits_record_their_real_decision_in_events_and_replay",),
        "事件侧白名单漏掉两条定稿出路＝真实决议被记成 submit_image，"
        "快照与事件流/重放从那一刻分家（#286 复审 A 的原样复现）",
    ),
    Mutation(
        "asset_receipt_takes_any_kind",
        "frontend/src/features/sessions/AssetsTab.vue",
        "    if (item.kind !== 'asset_image' || item.status !== 'resolved') {\n"
        "      continue\n"
        "    }",
        "    if (item.status !== 'resolved') {\n"
        "      continue\n"
        "    }",
        ("src/features/sessions/AssetsTab.spec.ts"
         "::没有已决议回执（只有待决卡或空 reason）时不显示",),
        "回执不认待办种类＝补交口的「交完了」会被当成素材卡回执印在素材分区，"
        "而那张卡说的是另一件事（#286 复审 F）",
        runner="vitest",
    ),
    Mutation(
        "asset_receipt_takes_the_first_card",
        "frontend/src/features/sessions/AssetsTab.vue",
        "    if (latest === null || (item.resolved_at ?? '') >= (latest.resolved_at ?? '')) {",
        "    if (latest === null) {",
        ("src/features/sessions/AssetsTab.spec.ts"
         "::换件之后回执跟着最新一张走，不把上一件的说明串到这一件上",),
        "回执停在第一张已决议卡上＝换件后显示上一件的结果，用户以为这一件也是那样定的"
        "（#286 复审 F：按 resolved_at 取最新一张）",
        runner="vitest",
    ),
    Mutation(
        "restore_ignores_the_round_log",
        "src/minimax_h3_prompt/workbench_store.py",
        "        if read_asset_rounds(directory, name=name):\n"
        '            return "", ""',
        "        if False:\n"
        '            return "", ""',
        ("tests/test_api_asset_loop.py::"
         "test_restore_action_hides_when_the_round_log_has_a_record",),
        "恢复不看资产轮次账＝用户认可的合法改写会被一键抹成阶段 1 初稿，"
        "而卡片上没有任何提示（#291，spec #286 US23「无账差异」判据）",
    ),
    Mutation(
        "director_common_section_dropped_from_instruction",
        "src/minimax_h3_prompt/director/prompts.py",
        "    return _apply_writing_discipline_placeholders(\n"
        "        f\"{sections['common']}\\n\\n{sections[mode]}\")",
        "    return _apply_writing_discipline_placeholders(\n"
        "        f\"{sections[mode]}\")",
        ("tests/test_director_prompts.py::"
         "test_action_motivation_rule_reaches_first_write_and_rewrite_in_every_mode",),
        "加载口只取模式小节、丢掉 common＝动作动机（连同时间窗、门槛、道具归属）到不了"
        "模型眼前，「规则在、接线不在」（#303）",
    ),
    Mutation(
        "director_dump_segment_filter_ignored",
        "scripts/director_request_dump.py",
        "        if segment is not None and item.index != segment:\n"
        "            continue",
        "        if False:\n"
        "            continue",
        ("tests/test_director_request_dump.py::"
         "test_segment_filter_exports_only_the_requested_segment",),
        "段过滤失效＝`--segment N` 照样导出全部段，改前/改后对照的根本不是同一段"
        "（#306 AC4）",
    ),
    Mutation(
        "director_dump_opening_still_sidecar_miss_silently_skipped",
        "scripts/director_request_dump.py",
        "    if cached is None:\n"
        "        raise DumpError(\n"
        '            f"{image_label}在盘上（{image}），但读图描述 sidecar 缺失或已过期："',
        "    if cached is None:\n"
        '        return ""\n'
        "    if False:\n"
        "        raise DumpError(\n"
        '            f"{image_label}在盘上（{image}），但读图描述 sidecar 缺失或已过期："',
        ("tests/test_director_request_dump.py::"
         "test_missing_or_stale_opening_sidecar_fails_with_the_image_path",),
        "有图但 sidecar 缺失/过期时静默少一块＝改前/改后对照少一块而没人发现，"
        "正是 #325 存在的理由（票面 AC2）",
    ),
    Mutation(
        "director_dump_opening_still_ignores_the_giving_contract",
        "scripts/director_request_dump.py",
        "    start_frame_image = (start_still(session_dir, 1)\n"
        "                         if needs_first_frame_image(FIRST_SEGMENT_TYPE, plan.mode)\n"
        "                         else None)",
        "    start_frame_image = start_still(session_dir, 1)",
        ("tests/test_director_request_dump.py::"
         "test_modes_without_a_first_frame_slot_ignore_a_stray_image",),
        "判据不看给图契约＝t2v/r2v 盘上残留一张 start 图就让离线导出为不存在的首帧槽"
        "要 sidecar（#325：判据问给图契约，不写模式字面量）",
    ),
    Mutation(
        "opening_still_injection_criterion_dropped",
        "src/minimax_h3_prompt/director/prompts.py",
        "    if not needs_first_frame_image(segment.type, plan.mode):\n"
        "        return \"\"",
        "    if False:\n"
        "        return \"\"",
        ("tests/test_director_opening_still_request.py::"
         "test_injection_matrix_covers_four_modes_by_five_segment_types",),
        "注入判据改宽＝t2v（一个图槽都没有）与 r2v（画面来源是参考素材）的开场段也"
        "拿到「本段起点画面」，模型会照一张不存在的开场首帧图写第一拍（#326）",
    ),
    Mutation(
        "opening_still_block_not_registered",
        "src/minimax_h3_prompt/director/prompts.py",
        "    _request_start_still_block,\n",
        "",
        ("tests/test_opening_still_wiring.py::"
         "test_cli_entry_sends_the_opening_block_only_on_the_opening_segment",),
        "块 provider 没排进请求清单＝组装函数还在、矩阵用例照绿（它直接调 "
        "provider），但模型眼前的请求里永远没有这块——本仓咬过六次的「规则在、接线不在」（#326）",
    ),
    Mutation(
        "rewrite_feedback_never_reaches_the_request",
        "src/minimax_h3_prompt/director/prompts.py",
        '    opinion_block = f"用户意见：{opinion}\\n\\n" if opinion else ""',
        '    opinion_block = ""',
        ("tests/test_director_prompts.py::"
         "test_rewrite_request_with_feedback_carries_the_users_words_and_locks_hold",),
        "意见拼装被拆＝带意见调用照样产出合格的词（校验不看请求里有没有意见），"
        "用的是模型自作主张的重写（#395）——spec #394 US3 的「按我的原话改词」静默归零",
    ),
    Mutation(
        "rewrite_delete_cache_keeps_the_old_frames",
        "src/minimax_h3_prompt/ui/wizard_director.py",
        "        deleted = director_cache.delete_segment_cache(\n"
        "            cache_directory, segment_index)",
        "        deleted = ()  # 变异：删缓存步被短路（#395 守卫须咬住）",
        ("tests/test_director_companion.py::"
         "test_rewrite_round_without_feedback_deletes_only_that_segments_cache",),
        "删缓存步被短路＝改词照常落账、旧帧整套还在，下一次插件运行拿旧帧拼新词"
        "（#395），且用例只看账行时全绿——这正是「新词 + 旧帧指纹冲突」的半成品形态",
    ),
    Mutation(
        "director_rewrite_failure_overwrites_the_original_segment",
        "src/minimax_h3_prompt/api/jobs.py",
        "        if outcome.errors:\n"
        "            issues = \"；\".join(\n"
        "                f\"[{issue.severity.upper()}] {issue.code}: {issue.message}\"\n"
        "                for issue in outcome.errors)\n"
        "            raise RuntimeError(\n"
        "                f\"改词产出未通过校验（重写预算 {MAX_SEGMENT_ATTEMPTS} 次已用尽）：\"\n"
        "                f\"{issues}；本段提示词保持原样\")",
        "        if outcome.errors:\n"
        "            pass  # 变异：校验失败也落盘（#397 守卫须咬住：原词必须逐字不动）",
        ("tests/test_api_director_rewrite_feedback.py::"
         "test_director_feedback_rewrite_validation_failure_has_zero_side_effects",),
        "校验失败照样写回段文件＝用坏词覆盖原词，用户拿着未过校验的新词去重跑，"
        "且「失败零副作用」的 AC 静默归零（#397）；盘面三处断言必须同时红",
    ),
    Mutation(
        "director_rewrite_pack_failure_keeps_the_new_segment",
        "src/minimax_h3_prompt/api/jobs.py",
        "        # ② 先落盘再重打（反过来包里是旧词）。\n"
        "        after = outcome.text.rstrip() + \"\\n\"\n"
        "        path.write_text(after, encoding=\"utf-8\")",
        "        # ② 先落盘再重打（反过来包里是旧词）。\n"
        "        after = outcome.text.rstrip() + \"\\n\"\n"
        "        path.write_text(before, encoding=\"utf-8\")  # 变异：新词不落盘（#397 守卫须咬住）",
        ("tests/test_api_director_rewrite_feedback.py::"
         "test_director_feedback_rewrite_pack_failure_rolls_back_the_segment",),
        "新词不落盘＝打包失败的「回滚」断言无从区分真回滚与压根没写：段文件在变异"
        "前后都与改前逐字节相同、整轮照常失败，用例全绿——守卫是摆设（#397）",
    ),
    Mutation(
        "pack_wording_reverts_to_no_rewrite_repack",
        "src/minimax_h3_prompt/api/jobs.py",
        '                    "续跑不重打包；改词必重打包（#397）。本次只补缺失的简报。",',
        '                    "初始包是计划、改词不重打包；本次只补缺失的简报。",',
        ("tests/test_api_director_rewrite_feedback.py::"
         "test_rewrite_pack_wording_is_narrowed_to_resume_vs_rewrite",),
        "收窄文案被改回旧句＝「改词不重打包」与「改词必重打包」两个相反口径同时"
        "挂在系统里各自为真（spec #394 US20 / #397），续跑报告会误导改词路径",
    ),
    Mutation(
        "resume_pack_rebuilds_existing_zip",
        # 续跑跳过被摘掉：zip 在也重打——「续跑跳过重打」这条触发事实当场红
        # （zip 内容逐字节不动的断言挂）（#427）。
        "src/minimax_h3_prompt/api/jobs.py",
        "            if zip_file.is_file():\n"
        "                report = \"\\n\".join([\n"
        "                    f\"导演包已存在，跳过重建：{zip_file}\",\n"
        "                    \"续跑不重打包；改词必重打包（#397）。本次只补缺失的简报。\",\n"
        "                ])\n"
        "                skipped = True\n",
        "            if False:  # 变异：zip 在也重打（#427）\n"
        "                skipped = True\n",
        ("tests/test_api_director_pack.py::"
         "test_resume_pack_skips_rebuild_when_zip_exists_on_disk",),
        "续跑也重打＝用户看过的初始包被换一版、简报清单漂移——"
        "「续跑跳过重打」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "rewrite_pack_skips_when_zip_exists",
        # 改词强制重打被摘掉：zip 在就跳过、包里留旧词——
        # 「改词强制重打」这条触发事实当场红（#427）。
        "src/minimax_h3_prompt/api/jobs.py",
        "            _pack_job, _report = prepare_director_pack(\n"
        "                directory, plan,\n"
        "                settings=film_settings(self.config.director_settings(), session.brief),\n"
        "                continuity_mode=str(\n"
        "                    session.brief.director_continuity_mode or \"\"))\n",
        "            _pack_job, _report = _pack_job, _report if zip_path_for(directory).is_file() else prepare_director_pack(  # 变异：改词跳重打（#427）\n"
        "                directory, plan,\n"
        "                settings=film_settings(self.config.director_settings(), session.brief),\n"
        "                continuity_mode=str(\n"
        "                    session.brief.director_continuity_mode or \"\"))\n",
        ("tests/test_api_director_rewrite_feedback.py::"
         "test_rewrite_forces_repack_when_user_lands_new_wording",),
        "改词跳重打＝新词落了段文件、包里还是旧词冒充新词——"
        "「改词强制重打」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "director_rewrite_failure_keeps_the_feedback_key",
        "src/minimax_h3_prompt/api/jobs.py",
        "                self._finish_failed, session_id, job_id, error_code(exc), str(exc),\n"
        "                rewrite_segment=number)",
        "                self._finish_failed, session_id, job_id, error_code(exc), str(exc))",
        ("tests/test_api_director_rewrite_feedback.py::"
         "test_director_feedback_rewrite_validation_failure_has_zero_side_effects",),
        "失败收尾不摘交接键＝旧意见留在 stage_state，下一次无关唤醒会把它当新意见再"
        "改一轮（原词重掷），与「成功失败都摘」的承诺相反（#397 复审 S1）",
    ),
    Mutation(
        "director_report_renders_only_six_conclusions",
        "src/minimax_h3_prompt/director/pack.py",
        "                 for number, constraint in enumerate(ASSEMBLY_CONSTRAINTS, 1))",
        "                 for number, constraint in enumerate(ASSEMBLY_CONSTRAINTS[:6], 1))",
        ("tests/test_director_pack.py::"
         "test_report_lists_both_totals_constraints_and_the_handoff_line",),
        "报告只渲染注册表前六项＝两条看不见的校验又回来了（#308 修的正是这个形态），"
        "用户会拿到「6 条全绿但打包被拒」",
    ),
    Mutation(
        "director_conclusion_stops_recomputing_canvas",
        "src/minimax_h3_prompt/director/pack.py",
        '            f"{_pass_fail(_canvas_is_aligned(width) and _canvas_is_aligned(height))}")',
        '            f"{_pass_fail(True)}")',
        ("tests/test_director_pack.py::"
         "test_every_conclusion_recomputes_its_own_criterion",),
        "结论不再独立重算判据（写死通过）＝校验器被架空时报告仍全绿，正是 #308 要防"
        "的形态：报告是用户判断「能不能导入」的唯一依据",
    ),
    Mutation(
        "director_i2v_mounts_only_the_opening_segment",
        "src/minimax_h3_prompt/director/pack.py",
        "        for segment in plan.segments:\n"
        "            folder = f\"asset_groups/{segment.index:02d}\"\n"
        "            start_path = _require_start_still(\n"
        "                session_dir, segment.index,",
        "        for segment in plan.segments[:1]:\n"
        "            folder = f\"asset_groups/{segment.index:02d}\"\n"
        "            start_path = _require_start_still(\n"
        "                session_dir, segment.index,",
        ("tests/test_director_pack.py::"
         "test_i2v_multi_segment_mounts_each_segments_own_start_image",),
        "i2v 只给开场段挂图＝第 2 段起没有源图，插件建计划阶段就拒整段"
        "（Segment #N has no source image）——#383 修的正是这个单段遗留形态",
    ),
    Mutation(
        "director_hard_cut_missing_start_still_silently_skipped",
        # 缺项不出块是 #428 的新口径（删缺描述抛错）：把判据摘掉、缺项改走
        # 开场描述兜底渲染——用例当场红（断言缺项时开场描述不进请求）。
        # 锚随判据迁移（旧锚在已删的 ``raise ValueError`` 上）。
        "src/minimax_h3_prompt/director/prompts.py",
        "    if not raw.strip():\n"
        "        # 缺描述不再抛错（#428「连带删缺描述抛错判据」）：齐不齐由先图后词闸与\n",
        "    if not raw.strip():\n"
        "        raw = ctx.start_frame_description  # 变异：缺项回退开场描述（复审点名）\n"
        "    if not raw.strip():\n"
        "        # 缺描述不再抛错（#428「连带删缺描述抛错判据」）：齐不齐由先图后词闸与\n",
        ("tests/test_director_segment_start_stills.py::"
         "test_missing_hard_cut_description_names_the_segment",),
        "硬切段缺本段起点文本时回退开场描述＝每段都与自己的首帧词矛盾"
        "（#382 / ADR 0043 决定 5；#428 改新口径后由本变异继续咬）",
    ),
    Mutation(
        "director_i2v_allows_guidance_segment_types",
        "src/minimax_h3_prompt/director/frames.py",
        '    "i2v": ("opening", "hard_cut"),',
        '    "i2v": ("opening", "hard_cut", "continue"),',
        ("tests/test_director_i2v_contract.py::"
         "test_i2v_segment_types_are_opening_and_hard_cut",),
        "i2v 段类型不收窄＝引导型段（continue/camera/ending）混进允许清单，规划与"
        "读回都放行它们，模型按「接上一段终点」写词，插件却因带首帧强制关引导，"
        "整段静默变硬切（ADR 0043 决定 4；2026-10-30 真实跑现场的反面）",
    ),
    Mutation(
        "director_i2v_rerun_cascades_to_downstream",
        "src/minimax_h3_prompt/api/jobs.py",
        '        follow_downstream = (\n'
        '            director_mode_capability(brief.director_mode).frame_variant != FRAME_VARIANT_I2VA)\n',
        "        follow_downstream = True  # 变异：i2v 重跑误级联下游\n",
        ("tests/test_api_fake_pipeline_director_i2v_multi.py::"
         "test_fake_i2v_multi_firstframe_gate_images_pack_and_rerun_only_this_segment",),
        "i2v 重跑一段仍作废下游＝用户只换第 1 段却要把第 2..N 段全部重跑重付；"
        "硬切段段间零依赖（ADR 0043 决定 3 / #384）",
    ),
    # 上一条锚在调用处（``jobs`` 传 ``follow_downstream``）；这条锚在级联**纯函数**
    # 决定波及区间的地方（复审 S4）：调用处口径写对了，纯函数却仍返回整条尾巴时，
    # 下游照样被作废、删缓存——改词路径的「只废本段」断言必须咬得住这一层。
    Mutation(
        "director_i2v_feedback_rewrite_cascades_to_downstream",
        "src/minimax_h3_prompt/director/cascade.py",
        "        return (from_segment,)\n",
        "        return tuple(range(from_segment, total_segments + 1))\n",
        ("tests/test_api_fake_pipeline_director_i2v_multi.py::"
         "test_fake_i2v_multi_feedback_rewrite_only_invalidates_this_segment",),
        "不追随下游的分支照样返回整条尾巴＝i2v 只换第 1 段却把第 2..N 段的缓存"
        "一并删掉、通过行一并作废，用户重跑重付（ADR 0043 决定 3 / #384）",
    ),
    # 改词收尾 ``_drop`` 按波及区间滤掉下游未决视频待办后，段行仍 waiting_video；
    # 步进机没有补挂分支时下游段永远无入口（#394 真实验收：第 6 段）。本变异把
    # 「无 pending 待办也当 DONE」短路掉，补挂用例必须咬住这一判定。
    Mutation(
        "director_wait_video_todo_not_rehung",
        "src/minimax_h3_prompt/api/jobs.py",
        "            if has_pending_video:\n"
        "                return (DIRECTOR_STEP_DONE, number)\n"
        "            return (DIRECTOR_STEP_WAIT_VIDEO, number)\n",
        "            if True:  # 变异：假设视频待办恒在、永不补挂（#394）\n"
        "                return (DIRECTOR_STEP_DONE, number)\n"
        "            return (DIRECTOR_STEP_WAIT_VIDEO, number)\n",
        ("tests/test_api_fake_pipeline_director_i2v_multi.py::"
         "test_fake_i2v_rewrite_rehangs_downstream_waiting_video_todo",),
        "waiting_video 当前段无待办时仍 DONE 收尾＝改词滤掉的下游待办永不长回，"
        "前端无交视频入口（#394 真实验收第 6 段）",
    ),
    Mutation(
        # 对账补挂（#394 真实验收第 6 段）：死局盘面下段 job 不自启，启动对账是
        # 唯一唤醒点；此变异把「无 pending 待办」判据改成恒假（永不触发补挂支），
        # 对应新用例 test_fake_i2v_startup_reconcile_rehangs_stranded_waiting_video_todo。
        "director_reconcile_rehang_skipped",
        "src/minimax_h3_prompt/api/jobs.py",
        "                if (not session.brief.is_director\n"
        "                        or any(str(item.get(\"status\")) == \"pending\"\n"
        "                               for item in session.action_items)):\n"
        "                    continue\n",
        "                if True:  # 变异：对账永不补挂，死局盘面重启也救不回（#394）\n"
        "                    continue\n",
        ("tests/test_api_fake_pipeline_director_i2v_multi.py::"
         "test_fake_i2v_startup_reconcile_rehangs_stranded_waiting_video_todo",),
        "awaiting_human 无待办死局重启仍无待办＝第 6 段交视频入口永不恢复",
    ),
    Mutation(
        # 行尾守卫（retro 2026-12-12，spec #394）：判据恒假＝新引入 CRLF 永远不报，
        # patch 往返把新增行翻成 CRLF 写进提交的事故形态无人拦。
        "line_endings_guard_never_reports",
        "scripts/check_line_endings.py",
        "        if now > base:",
        "        if now > base + 10 ** 9:  # 变异：判据恒假，新引入的 CR 永不报",
        ("tests/test_line_endings_guard.py::"
         "test_new_crlf_lines_are_reported",),
        "新引入 CRLF 永不报＝patch 往返混合行尾写进提交、后续拆分带假改（#394）",
        normalize_newlines=False,
    ),
    Mutation(
        # provider 兜底（#393）：期望字面量漂回旧的 dashscope 时，旧用例在主树 YAML
        # 有 provider 的盘面照绿、测不到兜底分支；新用例用缺 provider 的临时 YAML
        # 真跑兜底（期望与 _detect_provider() 同源），扰动期望必红。锚在用例侧而非
        # 实现侧——同源派生下改实现回落期望会跟随、不会红（2026-12-12 实测存活）。
        "primary_provider_fallback_expectation_drifts",
        "tests/test_config.py",
        "    assert cfg.primary_model.provider == config_module._detect_provider()\n    assert cfg.primary_model.model ==",
        '    assert cfg.primary_model.provider == "dashscope"  # 变异：期望漂回旧字面量\n    assert cfg.primary_model.model ==',
        ("tests/test_config.py::"
         "test_primary_provider_falls_back_to_detected_when_yaml_omits_it",),
        "期望字面量与实现兜底不一致时照绿＝YAML 缺 provider 的真实实例走错网关名而无人知",
        normalize_newlines=False,
    ),
    Mutation(
        "director_segment_still_aspect_skipped",
        "src/minimax_h3_prompt/director/aspect_flow.py",
        "    if actual_size is None or declared is None:\n"
        "        return None\n"
        "    return precheck_message(mode, frame_canvas=actual_size, declared=declared)",
        "    if True:\n"
        "        return None\n"
        "    return precheck_message(mode, frame_canvas=actual_size, declared=declared)",
        ("tests/test_director_segment_still_aspect.py::"
         "test_cli_refuses_a_mismatch_when_user_stops",
         "tests/test_api_fake_pipeline_director_i2v_multi.py::"
         "test_fake_i2v_segment_image_aspect_mismatch_needs_explicit_confirmation"),
        "每段交图的画幅核对被整条短路（永远返 None）＝横竖颠倒的段首帧图直接收下，"
        "成片画幅与段图比例不符、裁切或黑边只能到出片才发现（spec #379 US18 的"
        "复审缺口；开场首帧早已有这条判据，段图漏了）",
    ),
    Mutation(
        "director_firstframe_revisions_leak_across_segments",
        "src/minimax_h3_prompt/director/firstframe.py",
        "    return [dict(entry) for entry in _segment_entries(store, position)\n"
        "            if not entry.get(\"revoked\")]",
        "    return [dict(entry) for group in store[\"segments\"].values() for entry in group\n"
        "            if not entry.get(\"revoked\")]",
        ("tests/test_director_firstframe_multi.py::"
         "test_revisions_are_stored_per_segment_and_only_open_frame_level",
         "tests/test_director_firstframe_multi.py::"
         "test_redo_feeds_that_segments_opinions_into_the_request_and_logs_it"),
        "按段修订台账串段＝重出第 2 段的首帧词会吃进第 3 段甚至其它段的意见，"
        "用户改一条、别的段跟着变（ADR 0043 决定 6 / US15）",
    ),
    # director_api_start_frame_fact_not_passed 已退役（retro 2026-12-16）：#428 起
    # 统一链导演台的规划/写段读图注入已关闭——所有导演台会话都命中
    # ``is_mainstream_brief``（mode == director 不是 ref），该支恒给空描述
    # （``context_start_description=""``）且不调 ``prepare_director_still_facts``；
    # ``_opening_still_block`` 在描述为空时恒返空串，``start_frame=True/False``
    # 无任何可观测差异，旧链 ``else`` 分支不可达。变异永不为红故退役。
    Mutation(
        "wizard_start_frame_fact_not_passed",
        "src/minimax_h3_prompt/ui/wizard.py",
        "                # （同一个缓存口取回），首写与规划不会各说一套（#322 的注入判据在\n"
        "                # 请求组装里按段类型与给图契约再守一道）。\n"
        "                start_frame=facts.start_frame,",
        "                # （同一个缓存口取回），首写与规划不会各说一套（#322 的注入判据在\n"
        "                # 请求组装里按段类型与给图契约再守一道）。\n"
        "                start_frame=False,",
        ("tests/test_wizard_opening_still.py::"
         "test_wizard_flow_reads_the_opening_still_before_planning_on_resume",),
        "CLI 首写调用点丢掉「盘上真有首帧图」＝续跑形态下开场段的起点画面块静默消失，"
        "规划期看到图、写段期不看图，两条口径当场分家（#323／#326）",
    ),
    Mutation(
        "unreachable_return_after_return",
        "src/minimax_h3_prompt/brief_parser.py",
        "    return route_capabilities(brief).uses_asset_ledger\n",
        "    return route_capabilities(brief).uses_asset_ledger\n"
        "    return route_capabilities(brief).uses_asset_ledger\n",
        ("tests/test_unreachable_code.py::"
         "test_src_has_no_statements_after_return_or_raise",),
        "把不可达的重复 return 加回去＝#333 的结构守卫应当当场红；ruff 的可达性规则"
        "不报这种形态（实测 All checks passed），这条用例是唯一证据",
    ),
    Mutation(
        "function_reimports_module_level_symbol",
        "src/minimax_h3_prompt/ui/wizard.py",
        "    # 延迟导入（入口期不拉起生成栈的其余符号）；``canvas_display`` 模块顶层已导入，\n"
        "    # 函数内再导一次没有延迟效果（#333）。\n"
        "    from ..generation import (\n"
        "        CANVAS_RATIO_PRESETS,\n"
        "        canvas_family,",
        "    # 延迟导入（入口期不拉起生成栈的其余符号）；``canvas_display`` 模块顶层已导入，\n"
        "    # 函数内再导一次没有延迟效果（#333）。\n"
        "    from ..generation import (\n"
        "        CANVAS_RATIO_PRESETS,\n"
        "        canvas_display,\n"
        "        canvas_family,",
        ("tests/test_duplicate_function_imports.py::"
         "test_no_function_reimports_a_module_level_symbol",),
        "把与模块顶层重复的导入加回函数内＝#333 的重复导入守卫应当当场红；"
        "ruff 的 F811/F401 对这种形态全绿（实测 All checks passed），别无其它抓手",
    ),
    Mutation(
        "quality_claim_rule_drops_resolution",
        "CODING_STANDARDS.md",
        "**画质／听感结论必须同时写明 steps 档位与分辨率**",
        "**画质／听感结论必须同时写明 steps 档位**",
        ("tests/test_quality_claim_steps_guard.py::"
         "test_quality_claims_rule_requires_steps_and_resolution",),
        "规则只剩采样档位、丢了分辨率＝两次画质结论仍不可比（同一档步数配不同画布），"
        "而没有任何检查会报（#336）",
    ),
    Mutation(
        "clarifier_orientation_dimension_dropped",
        # 锚点取整个维度小句（含「人物朝向与空间站位」起头到收尾括号）：提示词是
        # 一整行七项清单，只删半句「左／右／前／后」不够——「朝向」「站位」两词还在，
        # 模型仍被告知要问一遍，出站断言照绿。必须把小句整段摘掉，四个锚词一起消失，
        # 守卫才有「被删掉该维度」的真实形态可咬。
        "src/minimax_h3_prompt/prompts/clarifier.md",
        "人物朝向与空间站位（主要人物与关键环境物——窗、门、桌、床——各自在画面的"
        "左／右／前／后，人物面朝哪个方向、身体朝向哪一面）。",
        "。",
        ("tests/test_clarification.py::"
         "test_outbound_request_asks_for_orientation_and_spatial_placement",),
        "删掉朝向与空间站位维度＝模型不再被告知问人物面朝哪边、窗门桌床在左还是右，"
        "C1 事故的编造形态（窗被编到身后）从提示词一侧重新打开（#332 E2／#337）",
    ),
    Mutation(
        "clarifier_topic_constraint_dropped",
        # 锚点只取那条约束的标题半句（全仓恰好一次）：去掉「不得推翻」后模型仍会
        # 被告知「只能细化」，但「问出来会和主题打架」这层禁止没了——用户答「改到
        # 庭院」时地点守卫仍要求 forest，答案在首帧节点被打回重试（模块 docstring
        # 记的已知残余风险就是这样被重新打开的）。守卫断言三个锚词，缺一即红。
        "src/minimax_h3_prompt/prompts/clarifier.md",
        "- **只能细化，不得推翻**：",
        "- **只能细化**：",
        ("tests/test_clarification.py::"
         "test_outbound_request_keeps_the_do_not_overturn_the_topic_rule",),
        "丢掉「不得推翻主题」约束＝澄清问题会去问「要不要换个地点」，答案与主题打架、"
        "首帧节点被地点守卫打回重试，用户的回答在此处失效（#337 票面「既有约束必须仍在」）",
    ),
    Mutation(
        "clarification_route_drops_generation",
        # 摘掉新端点里那一行生成调用（改成直接返回空列表）：路由照常 200、契约照常
        # 声明 200，返回体却永远是「这个主题不需要澄清」。接线守卫断言两件事——返回
        # 的问题等于桩模型给的那几句、桩模型收到的出站请求带主题与上限——任何一件
        # 失守都会红，所以这行被摘掉时不会静默绿（spec #332 US15「规则在、接线不在」
        # 不能第七次重演）。
        "src/minimax_h3_prompt/api/routes/clarification.py",
        "        return generate_clarifying_questions(topic, jobs.build_chat_model(), limit)\n",
        "        return []\n",
        ("tests/test_api_clarification_questions.py::"
         "test_endpoint_returns_the_stub_questions_and_sends_the_full_request",),
        "新端点摘掉生成调用＝前端永远拿到空问题列表，用户在建会话前一条澄清都问不到，"
        "而端点、契约与鉴权全都照常（#338 接线守卫）",
    ),
    # ------------------------------------------------------------------
    # #332 复审补齐的五条变异（「新加守卫必须有变异」，否则守卫不算守卫）
    # ------------------------------------------------------------------
    Mutation(
        "qa_loop_input_key_renamed_to_removed_field",
        # 把阶段 1 质检循环的真入参键改回 #334 已删的 ``qa_issues``：入参键与「已删键」
        # 混成一处，``test_qa_loops_use_their_own_input_key_not_a_state_field`` 的
        # ``"qa_issues" not in source`` 当场红（docstring 自述过这条变异，此前没登记）。
        "src/minimax_h3_prompt/graph/pipeline.py",
        '        state["frame_prompt_issues"] = [it.message for it in errors]\n',
        '        state["qa_issues"] = [it.message for it in errors]\n',
        ("tests/test_state_single_sided_fields.py::"
         "test_qa_loops_use_their_own_input_key_not_a_state_field",),
        "质检循环的入参键被改回已删的 qa_issues＝「删了一半」的形态复活，"
        "两处读者分不清哪个才是真入参（#334 的裁定依据失效）",
    ),
    Mutation(
        "clarification_pairs_bypass_the_shared_renderer",
        # 把后端唯一渲染口换成前端拼接形态（缺效力说明那行）：逐字同形断言当场红。
        # spec #332「变异检验」第三条正是「把渲染换成前端拼接 → 逐字同形断言变红」。
        "src/minimax_h3_prompt/api/routes/sessions.py",
        '    return render_clarification_block(pairs)\n',
        '    return "\\n".join(f"{i}. {q} → {a}" for i, (q, a) in enumerate(pairs, 1))\n',
        ("tests/test_api_clarification_questions.py::"
         "test_creating_a_session_with_pairs_renders_the_cli_identical_block",),
        "后端绕开共享渲染器、自己拼一份＝CLI 与工作台的澄清块逐字不同形，"
        "同一格式两处口径且不报错（#338 / spec #332「渲染只在后端一处」）",
    ),
    Mutation(
        "removed_state_keys_are_still_read",
        # 在分镜节点里加回一句读 ``qa_issues``（赋给一个不使用的局部变量，不改变行为）：
        # 锚必须带到设定级修订行（#406）：新链分镜节点与旧节点同形，单行 ``shot_table = run_agent(...)`` 已经不唯一。
        # 纯源码 AST 守卫 ``test_removed_keys_are_not_read_or_written_anywhere_in_the_pipeline``
        # 当场红——它按 AST 找字符串常量，不看这段代码有没有副作用。
        "src/minimax_h3_prompt/graph/nodes.py",
        '                   设定级修订=setting_revision_block(state, LAYER_STORY),\n'
        '                   人物设计=state.get("character_design", ""),\n'
        '                   背景设计=state.get("background_design", ""),\n'
        '                   道具设计=state.get("prop_design", ""))\n'
        '        )\n'
        '        shot_table = run_agent(agents["storyboard"], msg)\n',
        '                   设定级修订=setting_revision_block(state, LAYER_STORY),\n'
        '                   人物设计=state.get("character_design", ""),\n'
        '                   背景设计=state.get("background_design", ""),\n'
        '                   道具设计=state.get("prop_design", ""))\n'
        '        )\n'
        '        _stale_qa = state.get("qa_issues")\n'
        '        shot_table = run_agent(agents["storyboard"], msg)\n',
        ("tests/test_state_single_sided_fields.py::"
         "test_removed_keys_are_not_read_or_written_anywhere_in_the_pipeline",),
        "已删键重新长出读者＝「删了一半」的形态；行为上看不出，只有 AST 守卫会红"
        "（#334 的删除证据必须能咬住这类静默复活）",
    ),
    Mutation(
        "fake_pipeline_skips_clarification_shortcut",
        # 删掉桩管线的澄清接管分支：桩下澄清端点会去建真模型（test 里把 build_chat_model
        # 打成 _forbidden，一建就抛 AssertionError），「桩下不建任何模型」这条不变量失守。
        "src/minimax_h3_prompt/api/routes/clarification.py",
        "    if request.app.state.job_runner.fake_pipeline:\n"
        "        # 桩管线（D4 §11）：澄清与阶段 1/2 同属「桩下不建任何模型」这条判据。创建表单\n"
        "        # 每次提交前都会问一次，桩若不接管，这里就会去建真模型——CI 无密钥当场 502、\n"
        "        # 本机有密钥则真调网关（#339 实测）。\n"
        "        from ..fake_pipeline import clarification_questions\n"
        "\n"
        "        return clarification_questions(topic, limit)\n",
        "",
        ("tests/test_api_fake_pipeline.py::"
         "test_fake_pipeline_answers_clarifications_without_building_a_model",),
        "桩管线不接管澄清端点＝CI（无密钥）当场 502、本机（有密钥）真调网关，"
        "「桩管线跑完整个闭环不建任何模型」被新接线打破（#339）",
    ),
    # ------------------------------------------------------------------
    # #342 base 段边界避开镜头切点（#343）＋段首机位承接与动作分拍（#344）
    # 的守卫变异（#347 收口）。锚点都取「被删掉就会静默失效」的那一处：
    # 删掉判据、让切点抽取恒空、摘掉纪律注入、把 base 判据翻成多参同向、
    # 删掉规划指令——每条都必须让对应守卫当场红。
    # ------------------------------------------------------------------
    Mutation(
        "base_boundary_check_dropped",
        # 删掉 base 的「边界不得落在切点」判据：少了这一支，落在切点上的规划照样
        # 被接受，下一段开场就是一次硬换镜头（spec #342 的问题陈述原样复发）。
        # 锚点取整个 elif 分支（含缩进，全仓恰好一次）；if 主体不受影响，语法仍成立。
        "src/minimax_h3_prompt/segment_planner.py",
        "        elif is_base_descriptor(descriptor) and not _base_boundaries_off_cuts(plans, shot_cuts):\n"
        "            return None\n",
        "",
        ("tests/test_segment_planner.py::"
         "test_base_plan_rejects_internal_boundary_on_shot_cut",),
        "base 边界落在切点上也被接受＝段间接缝成了一次硬换镜头，桥接帧当 first_frame "
        "却与段词打架，而解析器一声不响（#343 / spec #342 主修静默失效）",
    ),
    Mutation(
        "shot_cuts_extraction_always_empty",
        # 锚点取构造 starts 的那一行：改成空表后 len(starts) < 2 立判 None，切点表
        # 永远抽不出来。这条钉的是「约束真的依赖切点」——抽取失效时判据不会恰好通过，
        # 而是整条降级（spec #342：抽不出时按「没有约束」处理，但绝不能悄悄变成
        # 「恒通过」或「恒不通过」）。
        "src/minimax_h3_prompt/segment_planner.py",
        "    starts = sorted({int(round(at)) for _n, at, _t in blocks if 0 <= int(round(at)) < total_int})\n",
        "    starts = []\n",
        ("tests/test_segment_planner.py::test_shot_cuts_from_table_reads_shot_timestamps",
         "tests/test_wizard_segment_cuts.py::test_segmented_flow_hands_shot_cuts_to_planner"),
        "切点抽取恒返回空＝base 的边界约束整条降级成「没有约束」，两条 base 调用点"
        "传进去的永远是 None，规则在、接线却静默断开（#343）",
    ),
    Mutation(
        "opening_camera_discipline_not_injected",
        # 锚点取 v2 指令里那一行（缩进 3 空格，全仓恰好一次；回退指令里同一纪律是
        # 2 空格缩进，拿裸常量名当锚点会命中两处）。old 含常量名，快档那条
        # ``test_every_writing_discipline_constant_has_a_mutation`` 靠它认出已有变异。
        "src/minimax_h3_prompt/segment_prompts.py",
        "   - {OPENING_CAMERA_CONTINUITY_DISCIPLINE}\n",
        "",
        ("tests/test_writing_disciplines_guard.py::"
         "test_opening_and_action_disciplines_reach_base_only",),
        "段首沿用机位纪律不进 v2 写段请求＝规划器避不开切点时再没有兜底，段 2 的首帧"
        "与上一段末帧落在不同机位，接缝成硬切且不报错（#344 / spec #342 US4）",
    ),
    Mutation(
        "support_shift_action_discipline_not_injected",
        # 同上的 v2 注入行（缩进 3 空格，全仓恰好一次）：摘掉后「改变支撑面的动作必须
        # 分拍」这条兜底纪律在 v2 路径消失，落座又会被压成一个拍点。
        "src/minimax_h3_prompt/segment_prompts.py",
        "   - {SUPPORT_SHIFT_ACTION_DISCIPLINE}\n",
        "",
        ("tests/test_writing_disciplines_guard.py::"
         "test_opening_and_action_disciplines_reach_base_only",),
        "动作分拍纪律不进 v2 写段请求＝落座／起身这类动作又被压成一个拍点，模型按最快"
        "插值补完，成片像自由落体（#344 / spec #342 US5）",
    ),
    Mutation(
        "base_boundary_check_switched_to_cut_aligned",
        # 把 base 的判据换成与多参同向（_boundaries_on_cuts）：两条路线方向相反的约定
        # 被抹平成一条，base 反过来要求边界落在切点上——串线守卫当场红。
        # 锚点只圈 elif 那一行（全仓恰好一次；两条 base 用例一起变红，证明结论确实相反）。
        "src/minimax_h3_prompt/segment_planner.py",
        "        elif is_base_descriptor(descriptor) and not _base_boundaries_off_cuts(plans, shot_cuts):\n",
        "        elif is_base_descriptor(descriptor) and not _boundaries_on_cuts(plans, shot_cuts):\n",
        ("tests/test_segment_planner.py::test_base_plan_rejects_internal_boundary_on_shot_cut",
         "tests/test_segment_planner.py::test_base_plan_accepts_internal_boundary_off_shot_cut"),
        "base 判据与多参同向＝落在切点上的规划被放行、避开切点的反而被拒，两条路线"
        "口径串成一条（spec #342「两套判据各自只在自己的模式里生效」失守）",
    ),
    Mutation(
        "base_boundary_rule_applies_to_unknown_mode",
        # 把精确 base 身份判据改回按提示词族兜底：未知 mode 会被静默套上 base 边界
        # 纪律（#455 复审意见 1 的旧缺陷），独立回归用例必须当场红。
        "src/minimax_h3_prompt/segment_planner.py",
        "        elif is_base_descriptor(descriptor) and not _base_boundaries_off_cuts(plans, shot_cuts):\n",
        '        elif family == "base" and not _base_boundaries_off_cuts(plans, shot_cuts):\n',
        ("tests/test_segment_planner.py::"
         "test_unknown_mode_does_not_inherit_base_boundary_rule",),
        "未知/非法 mode 静默继承 base 边界纪律＝两段 0–5/5–10 只因回落族被拒收，"
        "与迁移前的精确 mode 判据不等价（#455 复审意见 1）",
    ),
    Mutation(
        "fallback_boundary_record_silent",
        # 关掉「回复不合格回退机械拆分」的可见记录：规划回复不合格（含内部边界仍落在
        # 切点）时用户只看到机械拆分，而机械拆分恰恰按镜头切点切——接缝可能换机位这件
        # 事被静默藏起来（spec #342 US10）。
        "src/minimax_h3_prompt/ui/wizard.py",
        "    if not planning_crashed and shot_cuts is not None:\n",
        "    if False:  # 变异：可见记录被静默\n",
        ("tests/test_wizard_segment_cuts.py::"
         "test_segmented_flow_hands_shot_cuts_to_planner",),
        "规划回复不合格回退机械拆分不留可见记录＝「边界仍落切点、接缝可能换机位」"
        "被静默吞掉（spec #342 US10 的可见记录形同虚设）",
    ),
    Mutation(
        "base_planner_instruction_drops_off_cut_rule",
        # 删掉规划指令里的整条「内部段边界不得落在镜头切点上」（含解释段，全仓恰好
        # 一次）：模型眼前的请求里不再有这条硬规则，只能凭自身偏好收口到切点，
        # 合规规划全被拒、回退机械拆分（它恰恰按切点切）——主修静默失效。
        "src/minimax_h3_prompt/prompts/segment_planner.md",
        "- **内部段边界不得落在镜头切点上**（首尾帧链专用）：分镜表里每个 `[Shot N]` 的 `At MM:SS.mmm`\n"
        "  时刻都是一次镜头切换，而段与段之间靠**上一段剥出的尾帧**作为下一段首帧接着演——\n"
        "  边界落在切点时刻上，下一段开场就是一次硬切，桥接帧与段词互相打架。\n"
        "  所以段的结尾／下一段的开头必须落在某个镜头的**内部**（切点在 3 / 8 / 14 秒时，边界就不能取 8 或 14 秒）。\n"
        "  把边界放在**镜内、动作落定的剧情节拍处**——这两件事是同一件事：先按动作与剧情节拍找落点，\n"
        "  再确认这个整数秒不在切点时刻上；与切点冲突时把边界挪进镜头内部（前后 1-2 秒），\n"
        "  不要为了对齐切点牺牲动作完整。\n",
        "",
        ("tests/test_segment_planner.py::"
         "test_base_planner_request_states_boundaries_off_shot_cuts",),
        "规划指令删掉「内部段边界不得落在镜头切点上」＝模型只被告知选剧情节拍，很容易"
        "正落在切点上，解析器拒收后回退机械拆分又按切点切，主修静默失效（#343）",
    ),
    Mutation(
        "screenwriter_motive_source_dropped",
        # 摘掉「允许短题面自补事件/动作/动机」那句（全仓恰好一次）：#401 把旧禁令
        # 「不得为动机发明」删掉后，编剧层的价值全系于这一句——去掉它，短题面又退回
        # 「只写摄入状态、不加动作」的流水账，而没有任何出站断言会报红。
        # 动机来源从「三处取不到就写无动作」改成「允许补全、逐条标注来源」（票面 AC4）。
        "src/minimax_h3_prompt/prompts/screenwriter.md",
        "允许你按人物与故事逻辑补全事件、动作与动机",
        "只能照搬输入里已有的事件、动作与动机",
        ("tests/test_role_prompts.py::"
         "test_screenwriter_actions_carry_their_motive",),
        "编剧层丢掉「允许自补」＝短题面（只给标题）又被压回停顿式流水账，"
        "与「标题输入→管线自补」的产品目标相反（#401 / spec #400 Q14）",
    ),
    Mutation(
        "screenwriter_objections_block_dropped",
        # 摘掉骨架异议清单的机器可读围栏行（``skeleton-objections`` 在提示词里恰好
        # 一次）：解析器按同一常量找块，围栏没了就永远收不到东西，异议字段恒为空，
        # 而节点照常返回、没有任何运行时错误——「留痕」静默消失。
        "src/minimax_h3_prompt/prompts/screenwriter.md",
        "```skeleton-objections\n"
        '{"objections": [{"scene": "场次或位置", "problem": "骨架问题", "source": "补全来源"}]}\n'
        "```\n",
        "",
        ("tests/test_role_prompts.py::"
         "test_screenwriter_declares_the_skeleton_objections_block",),
        "编剧提示词缺机器可读异议块＝解析器永远收不到条目，script_objections 恒空，"
        "留痕只存在于纸面（#401 AC2）",
    ),
    Mutation(
        "qa_upstream_legal_sources_dropped",
        # 摘掉判官请求里的上游登记产物块（``_upstream_line`` 的调用行，全仓恰一次）：
        # 规则文字里仍写着「上游登记产物是合法来源」，但判官看不到导演阐述/创意锁定的
        # 正文，核实不了补全的来源，短题面自补又被判成无中生有删回流水账。
        "src/minimax_h3_prompt/tools/frame_sanity.py",
        "        + _upstream_line(upstream_sources)\n",
        "",
        ("tests/test_frame_sanity.py::"
         "test_common_sense_judge_sees_upstream_registered_products_as_legal_sources",),
        "判官看不到上游登记产物＝「补全开关」装了、「删除开关」没拆，"
        "短题面补全被 UNSOURCED_DETAIL 删回流水账（#401 AC3 / spec #400 Q19）",
    ),
    # ------------------------------------------------------------------
    # 叙事弧正交开关（#403 / spec #400）：关档豁免「每场转向」「价值反转次数」
    # 两条，开档照常。三条变异分别钉「豁免句真的在导演提示里」「规划师取段不读
    # 开关」「分镜师抄写不丢开关」——提示词是这三条契约的唯一载体，删任一处
    # 都不会有代码报红，只有 tests/test_role_prompts.py 的守卫会咬。
    # ------------------------------------------------------------------
    Mutation(
        "narrative_arc_off_exemption_dropped",
        # 把「叙事弧：关」的豁免句改成「照常生效」（全仓恰好一次）：观察流题材又回到
        # 每场必有转向、按体裁给反转次数的硬要求，正是 spec #400 US13 要治的反噬。
        "src/minimax_h3_prompt/prompts/director.md",
        "这两条**豁免**——观察流题材不硬拗成弧光故事；",
        "这两条照常生效；",
        ("tests/test_role_prompts.py::"
         "test_narrative_arc_off_exempts_turn_and_reversal_only",),
        "导演提示词的关档豁免句消失＝观察流题材重新被硬拗成弧光故事，"
        "而没有任何代码校验器会拦（#403 AC2）",
    ),
    Mutation(
        "narrative_arc_planner_reads_switch",
        # 把规划师的「不参与段数判定」反成「参与」（全仓恰好一次）：段数会随开关漂，
        # 破坏「不改体裁三档与规划师取段逻辑」的承诺（#403 AC1）。
        "src/minimax_h3_prompt/prompts/segment_planner_director.md",
        "**不参与**段数判定，不要据此加减段数；",
        "**参与**段数判定，据此加减段数；",
        ("tests/test_role_prompts.py::"
         "test_narrative_arc_switch_sits_outside_the_genre_line",),
        "规划师把叙事弧开关读进段数判定＝同一体裁档因开关不同拆出不同段数，"
        "正交承诺失效（#403 AC1）",
    ),
    Mutation(
        "narrative_arc_storyboard_copy_dropped",
        # 删掉分镜师的整条「原样抄写叙事弧行」要求（全仓恰好一次）：开关到分镜表这一跳
        # 断掉，规划师拿不到它、下游也就无从知道本片是不是观察流（#403 AC3）。
        "src/minimax_h3_prompt/prompts/storyboard.md",
        "紧随其后另起一行**原样抄写**剧本的 `叙事弧：开／关` 行：不要并进 `形式：` 行、"
        "不要改写、不要省略；剧本没有这一行就如实不写。这一行与体裁正交，"
        "分段规划师取段不读它。",
        "",
        ("tests/test_role_prompts.py::"
         "test_narrative_arc_switch_sits_outside_the_genre_line",),
        "分镜师不再抄叙事弧开关＝开关在第二跳丢失，分镜表与剧本不一致且无物报红"
        "（#403 AC3）",
    ),
    # ------------------------------------------------------------------
    # 动作动机纪律的 base 弱化版（#353）：
    # 清空真源 / 只删 v2 注入 / 只删回退注入 / 误注入 ref——前三条钉「这条纪律真的
    # 送到了」，第四条钉「没送到不该去的地方」。两条注入行缩进不同（v2 是 ``   - {…}``
    # 三空格、回退是 ``  {…}`` 两空格），拿裸常量名当锚点会命中两处。
    # ------------------------------------------------------------------
    Mutation(
        "base_motive_discipline_cleared",
        # 锚点取常量赋值**整行**（全仓恰好一次）：真源自己就是被测断言的那份文本，
        # 只改几个字不会让「出站文本含真源全文」那条红——只有清空才让守卫的
        # 「先自证非空」那句响。
        "src/minimax_h3_prompt/writing_disciplines.py",
        'MOTIVE_DISCIPLINE_BASE = "**动作必须带动机**：分镜表里「这一镜揭示…」这类说明是**要落进画面的意图**，不是给你看的元信息——要把这层意图**写进动作句本身**（观众从动作与画面的选择里读出人物**想要什么、为什么此刻做**），不要只写成一句旁白式的说明、也不要把动机推给声音或环境。动机只许取自请求里已经写出的剧情事实——**本段剧情概述**、**分镜表**，或回退写段路径上的**完整提示词**——里写明的用意／事件，这些事实里都读不出来，就说明此刻本来没有动机，不要自行补一个理由。**不得**为动机发明这些事实里没有的动作、道具或事件——宁可少一个动作，也不要多一个观众看不懂的操作。所有事实都取不到动机时，写无动作状态（停顿、视线、呼吸），**不加一个小动作**。"',
        'MOTIVE_DISCIPLINE_BASE = ""',
        ("tests/test_writing_disciplines_guard.py::"
         "test_motive_discipline_reaches_base_only",),
        "清空动机弱化版真源＝base 两条写段路径同时失去动机纪律，动作句退回「只写做什么」"
        "（#350 基线：base 戏剧动机 0/9）；守卫若不自证真源非空，``\"\" in text`` 恒真"
        "就会永远不红（#353 / spec #349）",
    ),
    Mutation(
        "base_motive_discipline_shape_clamp_dropped",
        # 摘掉弱化版里「不加一个小动作」这条钳制（带粗体标记的整段在本文件恰好一次；
        # 上方注释里那句不带 ``**``，不会撞）。出站断言只证明「漂过的那份确实送到了」，
        # 常量少了钳制它照样绿——只有形态守卫钉住这一条。清空整条的那条变异也杀不到
        # 这种「常量还在、少了一个要素」的退化形态。
        "src/minimax_h3_prompt/writing_disciplines.py",
        "，**不加一个小动作**。",
        "。",
        ("tests/test_writing_disciplines_guard.py::"
         "test_base_motive_discipline_names_only_sources_base_paths_really_have",),
        "弱化版丢掉「不加一个小动作」＝取不到动机时模型被默许硬塞小动作，"
        "正是 US3/US4 要防的那一侧（#350 基线：缺的是动机表述、不是动作数量）"
        "（#353 复审 / spec #349）",
    ),
    Mutation(
        "base_motive_discipline_not_injected_v2",
        # v2 的注入行（缩进 3 空格，全仓恰好一次）：删掉后回退路径仍带、v2 不带，
        # 证明两条路径各自接线，不是「插了一次就以为两条都有」。
        "src/minimax_h3_prompt/segment_prompts.py",
        "   - {MOTIVE_DISCIPLINE_BASE}\n",
        "",
        ("tests/test_writing_disciplines_guard.py::"
         "test_motive_discipline_reaches_base_only",),
        "动机弱化版不进 v2 写段请求＝规划式长片（默认路径）的段词又只剩动作没有动机，"
        "而回退路径仍带——「规则在、接线不在」的静默形态（#353 / spec #349 C2-3）",
    ),
    Mutation(
        "base_motive_discipline_not_injected_fallback",
        # 回退的注入行（缩进 2 空格，全仓恰好一次）：这条路径只在规划失败时才走，
        # 漏了要等规划真的失败才现形——正是 #26 一类「只在回退路径上掉档次」的坑。
        "src/minimax_h3_prompt/segment_prompts.py",
        "  {MOTIVE_DISCIPLINE_BASE}\n",
        "",
        ("tests/test_writing_disciplines_guard.py::"
         "test_motive_discipline_reaches_base_only",),
        "动机弱化版不进回退写段请求＝规划一失败，段词就掉回「只写做什么」，而这条路径"
        "恰恰是规划失败时唯一在跑的（#353 / spec #349 C2-3）",
    ),
    Mutation(
        "base_motive_discipline_leaked_into_ref",
        # 把弱化版插进多参的纪律块（``## 机位速度`` 那一对行全仓恰好一次）：
        # 正向断言照旧全绿，只有「ref 一个字都不含」的反向断言能当场报红。
        "src/minimax_h3_prompt/segment_prompts.py",
        "## 机位速度\n- {CAMERA_SPEED_DISCIPLINE}",
        "## 机位速度\n- {CAMERA_SPEED_DISCIPLINE}\n- {MOTIVE_DISCIPLINE_BASE}",
        ("tests/test_writing_disciplines_guard.py::"
         "test_motive_discipline_reaches_base_only",),
        "动机弱化版误注入多参段写纪律块＝已验收的多参产物措辞被动过（2026-11-18／19 两次"
        "裁定 ref 不做段写层动机），而 base 侧的守卫全部照绿（#353 / spec #349）",
    ),
    # ------------------------------------------------------------------
    # #348：5xx 才记 error 日志（父 #296 的 F5）
    # ------------------------------------------------------------------
    Mutation(
        "problem_server_fault_not_logged",
        # 锚点取那行提前返回（全仓恰好一次）：整个日志调用变成死代码，5xx 又回到
        # 「服务端日志毫无记录」的原始缺陷（2026-11-19 #340 那次 502 就是这样丢的）。
        "src/minimax_h3_prompt/api/problems.py",
        "    if status < _SERVER_ERROR_THRESHOLD:\n        return\n",
        "    return\n",
        ("tests/test_api_problems.py::"
         "test_server_error_domain_fault_is_logged_with_code_and_path",),
        "5xx 不留痕＝服务端故障在 logs/app-*.log 里查不到，病因只能靠复现猜"
        "（2026-11-19 #340 的 502 原样复发，#348）",
    ),
    # ------------------------------------------------------------------
    # retro 2026-11-20：提示词声明的输入必须真的进了节点请求
    # ------------------------------------------------------------------
    Mutation(
        "role_prompt_declares_an_input_the_node_lacks",
        # 把编剧提示词的「## 输入」改回 #351 之前的错措辞（声明制作计划与分场剧本，
        # 而节点一个都不传）。这正是 #351 被两轴复审抓到的形态，只是当时没有机检。
        "src/minimax_h3_prompt/prompts/screenwriter.md",
        "导演阐述 + 原始剧情 + 起步澄清（+ 创意锁定）。",
        "导演阐述 + 制作计划 + 分场剧本。",
        ("tests/test_role_prompt_inputs.py::"
         "test_declared_inputs_reach_the_node_request",),
        "提示词声明了节点拿不到的输入＝模型被要求引用看不见的事实，只能编（#351 复审"
        "两轴都报过；retro 2026-11-20 补机检）",
    ),
    Mutation(
        "problem_log_threshold_widened_to_4xx",
        # 把下界放宽到 400：4xx 也记 error。反向断言（409/404 静默）当场红。
        # 锚点取赋值整行（全仓恰好一次）。
        "src/minimax_h3_prompt/api/problems.py",
        "_SERVER_ERROR_THRESHOLD = 500",
        "_SERVER_ERROR_THRESHOLD = 400",
        ("tests/test_api_problems.py::test_client_error_domain_fault_stays_silent",
         "tests/test_api_problems.py::test_not_found_stays_silent"),
        "判据放宽到 ≥400＝正常客户端错误也记 error，日志被刷屏、真故障被淹没（#348）",
    ),
    # ------------------------------------------------------------------
    # #363 复审（Standards 轴 A1）：交回帧图尺寸判据的两条新变异
    # ------------------------------------------------------------------
    Mutation(
        "frame_canvas_hint_never_silent",
        # 相符那一支改成永远返回提示：相符时也制造噪声，「没有差异就没有声音」当场失效。
        "src/minimax_h3_prompt/segment_validation.py",
        '    if (actual_width, actual_height) == (expected_width, expected_height):\n'
        '        return ""\n',
        '    if (actual_width, actual_height) == (expected_width, expected_height):\n'
        '        return "尺寸相符"\n',
        ("tests/test_frame_canvas_hint.py::test_matching_size_is_silent",),
        "相符时不再沉默＝每次交图都冒出假提示，用户学会无视它，真不符也就跟着被忽略了"
        "（#363 复审 A1）",
    ),
    Mutation(
        "frame_canvas_unreadable_reported_as_mismatch",
        # 「读不出宽高」改写成「尺寸不符」：把坏图说成尺寸错了，排查方向被带偏。
        "src/minimax_h3_prompt/segment_validation.py",
        '    if actual is None:\n'
        '        return (f"{FRAME_CANVAS_HINT_PREFIX}：读不出{label}图的宽高"\n'
        '                f"（文件损坏或不是图片），量不出来；{label}图照常收下。")\n',
        '    if actual is None:\n'
        '        return (f"{FRAME_CANVAS_HINT_PREFIX}：{label}图尺寸不符"\n'
        '                f"（文件损坏或不是图片）；{label}图照常收下。")\n',
        ("tests/test_frame_canvas_hint.py::test_unreadable_image_is_measured_not_mismatched",),
        "读不出宽高被当成尺寸不符＝用户去改生成尺寸，实际要修的是那张坏图（#363 复审 A1）",
    ),
    # frame_canvas_hint_not_wired_into_the_receipt 已退役（retro 2026-12-16）：#435
    # 删掉 stage1_review 卡与帧提交纵切后，``_frame_canvas_hint`` 的唯一调用方
    # ``_frame_hint_preview`` 挡在 ``branch == _BRANCH_FRAMES and frames`` 上，
    # 而该分支要求待办表上真有 pending ``frame_submission`` 卡——统一链没有任何
    # 生产者（base/director 走两卡或导演台卡，ref 固定 T2VA 不走帧链），HTTP 到不了；
    # 唯一曾钉它回执面的用例已按 #435 翻成墓碑。变异永不为红故退役。
    # ---- 零变异模块补牙（#372）：挑「秒级、结构化、已有用例能咬住」的纯函数不变式 ----
    Mutation(
        "ref_capacity_counts_pictures_on_a_multi_segment_film",
        # 去掉「>15 秒只判视频/音频、图留给每段」的过滤：整片库存的 24 张图被当单次
        # 请求去判，合法片子被整片拦死（spec #84 D5 的正用法）。
        "src/minimax_h3_prompt/ref_capacity.py",
        '    if not single_request:\n'
        '        items = [item for item in items if item.kind != KIND_PICTURE]\n',
        '    if not single_request:\n'
        '        items = list(items)\n',
        ("tests/test_ref_capacity.py::"
         "test_film_gate_leaves_pictures_to_the_per_segment_check_on_a_multi_segment_film",),
        "多段整片按单次请求判图数＝24 张素材、每段 ≤9 的片子被整片拦死（spec #84 D5）",
    ),
    Mutation(
        "resume_answer_value_type_check_dropped",
        # 只查键、不查值：``{"k": 1}`` 这种错形账被放行，续跑读回一个非字符串答案冒充事实
        # （本仓「falsy 错形不许洗成空表」的统一口径）。
        "src/minimax_h3_prompt/resume_point.py",
        '        if not isinstance(key, str) or not isinstance(value, str):\n',
        '        if not isinstance(key, str):\n',
        ("tests/test_resume_point.py::test_wrong_shaped_answers_are_loud",),
        "答案账只查键不查值＝错形条目静默通过，续跑读回非字符串答案（#51 严格读回）",
    ),
    Mutation(
        "workflow_slot_bool_guard_dropped",
        # YAML 的 ``yes`` 解析成 True（bool 是 int 子类）：不单独挡 bool，``picture: yes``
        # 会被当成 1 个合法端口，笔误被藏起来。
        "src/minimax_h3_prompt/workflow_config.py",
        '    if isinstance(value, bool) or not isinstance(value, int) or value < 1:\n',
        '    if not isinstance(value, int) or value < 1:\n',
        ("tests/test_workflow_config.py::test_invalid_slot_counts_are_loud",),
        "bool 是 int 子类：不挡 True/False，``picture: yes`` 被当合法端口、笔误静默成 1（#65）",
    ),
    Mutation(
        "library_config_unknown_key_check_dropped",
        # 拼错的键（roooot）不报错＝用户以为改了库根、实际仍落默认目录，且不报错。
        "src/minimax_h3_prompt/library_config.py",
        '    unknown = set(raw) - {"root"}\n    if unknown:\n',
        '    unknown = set(raw) - {"root"}\n    if False:\n',
        ("tests/test_asset_library.py::test_written_but_broken_library_config_is_loud",),
        "配置未知键静默略过＝库根拼错却回落默认，用户以为改了实际写进旧目录（#85 / spec #84 D1）",
    ),
    Mutation(
        "theme_guard_qualifier_whitelist_emptied",
        # 「窗外/透过/背景」这类限定词表清空：合理的远景背景（窗外森林）被误判成场景漂移，
        # 有界修复循环去改一段本就没跑题的正文。
        "src/minimax_h3_prompt/tools/theme_guard.py",
        '        if not any(marker in context for marker in '
        '("window", "through", "outside", "beyond", "seen from")):\n',
        '        if not any(marker in context for marker in ()):\n',
        ("tests/test_theme_guard.py::test_qualified_window_reference_is_allowed",),
        "限定词表清空＝窗外远景被当成场景漂移，误触有界修复（主题忠实度守卫）",
    ),
    Mutation(
        "assembler_director_branch_falls_through",
        # 去掉导演台早返回：逐段方言的产物落进 base 分支被补上三节，产物形状当场错位
        # （issue #103 的原形）。
        "src/minimax_h3_prompt/output/assembler.py",
        '    if family == "director":\n'
        '        notes.append("导演台路线不补段头：交付物是逐段方言（director/prompts.py）")\n'
        '        return prompt, "；".join(notes)\n',
        '    if family == "director":\n'
        '        notes.append("导演台路线不补段头：交付物是逐段方言（director/prompts.py）")\n',
        ("tests/test_director_prompts.py::"
         "test_assembler_does_not_append_base_sections_for_director",),
        "导演台产物落进 base 分支被补三节＝逐段方言的产出被判缺段、产物形状错位（#103）",
    ),
    Mutation(
        "leading_timestamp_accepts_indentation",
        # 「剥前缀」那条允许了前导空白 → 与「判断整行只有时间戳」那条同名同义，正是
        # ``text_patterns`` 头注释里记的「同名不同义被顺手统一」陷阱；剥前缀时空白行留痕。
        "src/minimax_h3_prompt/text_patterns.py",
        'LEADING_TIMESTAMP = re.compile(\n'
        '    r"^At\\s+(\\d{2}):(\\d{2})\\.(\\d{3}),?\\s*", re.IGNORECASE)',
        'LEADING_TIMESTAMP = re.compile(\n'
        '    r"^\\s*At\\s+(\\d{2}):(\\d{2})\\.(\\d{3}),?\\s*", re.IGNORECASE)',
        ("tests/test_text_patterns.py::"
         "test_the_two_bare_timestamp_predicates_stay_distinct",),
        "剥前缀那条接受前导空白＝与「整行只有时间戳」那条合并同义，静默改掉剥段路径（P0-4）",
    ),
    # ---- 新守卫补变异（retro 2026-11-27，#370/#371 的两条守卫原为零登记） ----
    Mutation(
        "module_guard_package_import_matches_every_module",
        # 把「imported 是 target 或 target 的子模块」反过来：裸 ``import pkg`` 撞上
        # 反方向匹配后，每个子模块都被算成「被引用」，宽口径层退化成噪声本身
        # （实测 131/238 假命中）。导航工具算错 → 它给的两张清单就都不可信。
        "scripts/module_guards.py",
        '    return imported == target or imported.startswith(target + ".")\n',
        '    return target.startswith(imported + ".") or imported == target\n',
        ("tests/test_module_guards.py::"
         "test_a_bare_package_import_does_not_match_every_module",),
        "反方向匹配＝裸包 import 把每个子模块都算命中，宽口径层成噪声（131/238 假命中）",
    ),
    Mutation(
        "fast_tier_guard_lets_every_new_file_through",
        # 守卫的判定退化成「什么都不缺」：新增的无声明测试文件不再被要求表态，
        # #370 要堵的形态（新守卫没挂快档、悄悄退化成全量才跑）就此复活。
        "tests/test_fast_tier_coverage.py",
        "        missing.append(relative)\n",
        "        pass\n",
        ("tests/test_fast_tier_coverage.py::"
         "test_detects_new_files_and_requires_a_declaration",),
        "守卫放行一切＝新增守卫不再被要求表态归属快档（#370 真事故形态）",
    ),
    # ------------------------------------------------------------------
    # retro 2026-12-10（spec #379 复审善后）：两条新守卫各一条变异
    # ------------------------------------------------------------------
    Mutation(
        "jobrunner_stub_guard_drops_fake_pipeline_check",
        # 守卫的必备字段集里漏掉 ``fake_pipeline``：自检用例当场红（断言形态
        # 已变），缺字段的桩也不再被报——#379 的断裂形态就此复活。
        "tests/test_jobrunner_stub_shape_guard.py",
        '    assert "fake_pipeline" in required["_director_resume_context"], (\n',
        '    assert "fake_pipeline_X" in required["_director_resume_context"], (\n',
        ("tests/test_jobrunner_stub_shape_guard.py::"
         "test_stub_guard_reports_a_missing_field",),
        "桩形状守卫漏查 fake_pipeline＝桩缺字段要等 full 才炸（spec #379 实测）",
    ),
    Mutation(
        "layer_literal_guard_ignores_second_definition",
        # 守卫只认一处定义：第二处同值字面量不再报，``FIRSTFRAME_REVISION_LAYER
        # = \"frame\"`` 的双写形态（#379 复审 Standards 抓到）就此复活。
        "tests/test_single_source_literal_guard.py",
        "        if len(owners) > 1:\n",
        "        if len(owners) > 999:\n",
        ("tests/test_single_source_literal_guard.py::"
         "test_layer_guard_reports_a_second_definition",),
        "字面量双写放行＝两个入口对同一档名各认一份，改一份漏一份结论分叉（#379）",
    ),
    # ------------------------------------------------------------------
    # #390 设置端点：四条变异各钉一条行为（删版本校验/跳过校验口/放开回滚/删备份保留）
    # ------------------------------------------------------------------
    Mutation(
        "settings_version_check_removed",
        "src/minimax_h3_prompt/api/routes/settings.py",
        "        if payload.version != current_version:\n",
        "        if False:  # 变异：删掉版本校验（#390）\n",
        ("tests/test_api_settings.py::test_version_conflict_is_409_and_file_untouched",),
        "删掉版本校验＝过期草稿静默覆盖外部编辑器的手改（#390 AC：版本冲突回 409）",
    ),
    Mutation(
        "settings_image_validation_skipped",
        "src/minimax_h3_prompt/api/routes/settings.py",
        "            loader(tmp_path)\n",
        "            pass  # 变异：跳过生图读取口校验（#390）\n",
        ("tests/test_api_settings.py::test_image_invalid_model_value_is_422",),
        "跳过生图校验口＝坏档位值落盘，下次启动读取才炸（#390 AC：422 不落盘）",
    ),
    Mutation(
        "settings_excluded_rollback_skipped",
        "src/minimax_h3_prompt/api/routes/settings.py",
        "            final_text, rollbacks = _rollback_excluded_fields(\n"
        "                original_for_rollback, payload.content)\n",
        "            final_text, rollbacks = payload.content, []  # 变异：放开回滚（#390）\n",
        ("tests/test_api_settings.py::"
         "test_rollback_changed_value_restores_original_token",),
        "放开排除字段回滚＝用户在页面上把会话根改到别处静默生效（ADR 0044 决定 4）",
    ),
    Mutation(
        "settings_backup_retention_removed",
        "src/minimax_h3_prompt/api/routes/settings.py",
        "    for stale in existing[:-BACKUP_LIMIT] if len(existing) > BACKUP_LIMIT else []:\n",
        "    for stale in []:  # 变异：删掉备份保留淘汰（#390）\n",
        ("tests/test_api_settings.py::test_backups_keep_only_latest_five",),
        "删掉备份保留＝同目录备份无限堆积（#390 AC：每份只留最近 5 份）",
    ),
    Mutation(
        "settings_backup_failure_swallowed",
        "src/minimax_h3_prompt/api/routes/settings.py",
        "            except OSError as exc:\n"
        "                raise SettingsBackupFailed(\n"
        "                    \"覆盖备份写失败，已中止保存（原文件未动）。\") from exc\n",
        "            except OSError:\n"
        "                pass  # 变异：备份失败继续落盘（#390）\n",
        ("tests/test_api_settings.py::test_backup_failure_aborts_save",),
        "吞掉备份失败＝无备份落盘，ADR 0044 决定 5 的兜底承诺落空（#390 AC 507）",
    ),
    # ------------------------------------------------------------------
    # #396 段缓存三字段核验：三字段任一扰动须变红（票面 AC「核验件补变异」）。
    # 锚点取 _mismatched_fields 的比较式——三条变异各放行一字段，守卫用例
    # test_each_field_disturbance_is_deleted 必须逐条变红；另有一条 passed 段豁免
    # 与一条留痕文案同源，守「已通过不核验」与「删了要点名」两条口径不被静默放开。
    # 目标写成整个用例名（带三个参数跑）而不是 ``[prompt]`` 这类参数化节点：
    # 变异锚点守卫 test_mutation_anchors 用 ``def <name>(`` 查用例存在，参数化节点
    # 的 ``[prompt]`` 后缀它认不出、会被判「文件里没有这个用例」——被放行的那一字段
    # 对应的参数仍是红的，整份用例照样以失败收场，变异照杀。
    # ------------------------------------------------------------------
    Mutation(
        "cache_verify_prompt_off",
        "src/minimax_h3_prompt/director/cache_verify.py",
        '    return tuple(name for name in ("prompt", "start", "end") if meta.get(name) != expected[name])',
        '    return tuple(name for name in ("prompt", "start", "end")\n                   if name != "prompt" and meta.get(name) != expected[name])  # 变异：提示词全文不核（#396）',
        ("tests/test_director_cache_verify.py::test_each_field_disturbance_is_deleted",),
        "提示词全文不核＝异片残留词的缓存整段放行、被拼进成片（#396 三扰动之一）",
    ),
    Mutation(
        "cache_verify_start_off",
        "src/minimax_h3_prompt/director/cache_verify.py",
        '    return tuple(name for name in ("prompt", "start", "end") if meta.get(name) != expected[name])',
        '    return tuple(name for name in ("prompt", "start", "end")\n                   if name != "start" and meta.get(name) != expected[name])  # 变异：起始帧不核（#396）',
        ("tests/test_director_cache_verify.py::test_each_field_disturbance_is_deleted",),
        "起始帧不核＝声明坐标错位一帧的残留放行（#396 三扰动之一）",
    ),
    Mutation(
        "cache_verify_end_off",
        "src/minimax_h3_prompt/director/cache_verify.py",
        '    return tuple(name for name in ("prompt", "start", "end") if meta.get(name) != expected[name])',
        '    return tuple(name for name in ("prompt", "start", "end")\n                   if name != "end" and meta.get(name) != expected[name])  # 变异：结束帧不核（#396）',
        ("tests/test_director_cache_verify.py::test_each_field_disturbance_is_deleted",),
        "结束帧不核＝末帧错位一帧的残留放行（#396 三扰动之一）",
    ),
    Mutation(
        "cache_verify_passed_off",
        "src/minimax_h3_prompt/director/cache_verify.py",
        "        if segment.index in passed_segments:\n            continue",
        "        if False:  # 变异：已通过段也核（#396）\n            continue",
        ("tests/test_director_cache_verify.py::test_passed_segment_is_never_verified_or_deleted",),
        "已通过段被核＝成片证据已交回后缓存被动（#396 AC：已通过段不核验）",
    ),
    Mutation(
        "cache_verify_notice_off",
        "src/minimax_h3_prompt/director/cache_verify.py",
        '            return f"第 {item.segment} 段：打包时核验删除（{item.reason}）。"',
        '            return ""  # 变异：段卡留痕清空（#396）',
        ("tests/test_api_director_segments.py::test_pack_verifies_segment_cache_and_names_deletions",),
        "段卡留痕清空＝删了哪段为什么删无处可查（#396 AC：被删段点名留痕）",
    ),
    # ------------------------------------------------------------------
    # #402 质量判据清单：真源删词、导演提示词占位符、圆桌 persona/主持人接线、
    # 缺项续轮与【判据核对】——每条只打坏一处，对应守卫必须单独变红。
    # ------------------------------------------------------------------
    Mutation(
        "quality_criteria_structure_turn_removed",
        "src/minimax_h3_prompt/quality_criteria.py",
        '        "每一场都要有转向：写清这一场结束时谁的想法、处境或关系变了；说不出变化的场删掉或与相邻场合并",\n',
        "        # 变异：删掉「每一场都要有转向」条目（#402）\n",
        ("tests/test_creative_criteria_guard.py::"
         "test_checklist_covers_the_seven_ticket_criteria",),
        "结构判据缺「每场转向」＝导演定骨架与圆桌核对同时漏掉票面 AC 的第一条（#402）",
    ),
    Mutation(
        "quality_criteria_director_placeholder_not_applied",
        "src/minimax_h3_prompt/agents/__init__.py",
        '        prompt = prompt.replace("{{QUALITY_CRITERIA}}", render_checklist())\n',
        "        prompt = prompt  # 变异：占位符不替换（#402）\n",
        ("tests/test_creative_criteria_guard.py::"
         "test_director_prompt_carries_the_checklist_from_the_single_source",),
        "占位符不替换＝导演角色提示词收到 {{QUALITY_CRITERIA}} 字面量，清单到不了模型眼前（#402）",
    ),
    # --- 全片锁定卡透传（#404）：每处变异都让一条「真实写段路径」的用例变红 ---
    Mutation(
        "film_lock_music_na_not_forced",
        "src/minimax_h3_prompt/film_lock.py",
        "    if card.music_intent == NO_MUSIC:\n"
        "        out = _force_music_na(out)",
        "    if card.music_intent == NO_MUSIC:\n"
        "        out = out  # 变异：无配乐不强制置 N/A（#404）",
        ("tests/test_film_lock.py"
         "::test_base_write_six_segments_force_na_and_inject_lock",),
        "登记了无配乐却不覆盖 non_diegetic_music＝写段器写的配乐把整片锁死的静音吞掉"
        "（#404 AC1）",
    ),
    Mutation(
        "film_lock_appearance_not_injected",
        "src/minimax_h3_prompt/film_lock.py",
        "    parts = list(card.appearance) + _visual_exclusions(card)",
        "    parts = _visual_exclusions(card)  # 变异：造型锁定不注入（#404）",
        ("tests/test_film_lock.py"
         "::test_appearance_lock_is_byte_present_and_precedes_writer_drift",),
        "锁句不进官方字段＝裙长/花位/朝向逐段重写漂走且无断言（#404 AC2/AC3）",
    ),
    Mutation(
        "film_lock_defect_not_rotated",
        "src/minimax_h3_prompt/film_lock.py",
        "        return self.defects[int(segment_index) % len(self.defects)]",
        "        return self.defects[0]  # 变异：缺陷不按段轮转（#404）",
        ("tests/test_film_lock.py"
         "::test_defects_rotate_per_segment_and_never_stack_all",),
        "每段都写同一个缺陷＝全片同一特效重复叠加，不是设备真实手感（#404 AC5）",
    ),
    Mutation(
        "film_lock_readonly_block_dropped",
        "src/minimax_h3_prompt/film_lock.py",
        "    if card.empty:\n"
        "        return \"\"\n"
        "    # 只说「只读」而不说「不要写」：组装器会逐字注入权威事实，写词器可以\n"
        "    # 在正文里引用，但必须逐字照抄，不能自己改写或另立第二份（#455 文案冲突）。\n"
        "    lines = [\"\\n【全片锁定卡（只读",
        "    if True:  # 变异：只读块永远为空（#404）\n"
        "        return \"\"\n"
        "    lines = [\"\\n【全片锁定卡（只读",
        ("tests/test_film_lock.py"
         "::test_readonly_block_carries_the_locks_and_the_segment_defect",),
        "写段请求不带只读卡＝写段器不知道有锁，自行重写漂移（#404 AC2 的请求侧）",
    ),
    # --- #400 双轴复审修复：配乐 N/A 只换本字段（非官方尾字段不吞、跨行值不留残行） ---
    Mutation(
        "film_lock_music_na_swallows_following_field",
        "src/minimax_h3_prompt/film_lock.py",
        "    boundary = _music_value_end(text, start)\n",
        "    boundary = len(text)  # 变异：按整段吞到文末（#400 复审）\n",
        ("tests/test_film_lock.py"
         "::test_music_na_keeps_fields_after_a_non_last_music_field",),
        "配乐字段非末位时把 ``continuity_and_negative:`` 整段吞掉＝无配乐锁把尾字段"
        "连同正文一起删掉（#400 复审实测，旧 ``_section_span`` 整段替换的同族形态）",
    ),
    Mutation(
        "film_lock_music_na_leaves_multiline_residue",
        "src/minimax_h3_prompt/film_lock.py",
        "    boundary = _music_value_end(text, start)\n",
        # 变异：只替换字段头同行那一行——值跨行时残行留进配乐字段，但官方字段头
        # 仍是最近界标，所以非末位那条仍绿；只有跨行用例会红。
        "    boundary = (text.index(\"\\n\", start) + 1\n"
        "                if \"\\n\" in text[start:] else len(text))  # 变异：只换首行（#400 复审）\n",
        ("tests/test_film_lock.py"
         "::test_music_na_replaces_only_the_multiline_value_of_its_own_field",),
        "跨行配乐值只换首行＝残留行还留在 ``non_diegetic_music`` 字段里，N/A 形同虚设"
        "同时看起来像替换成功（#400 复审）",
    ),
    # --- #400 双轴复审修复：阶段 2 修复环的合法来源与 frame_sanity 同源 ---
    Mutation(
        "stage2_repair_rule_reverts_to_the_old_list",
        "src/minimax_h3_prompt/graph/pipeline.py",
        "    if not rule:\n"
        "        raise RuntimeError(",
        "    if False:  # 变异：缺规则不报错，退回旧来源清单（#400 复审）\n"
        "        raise RuntimeError(",
        ("tests/test_frame_sanity.py"
         "::test_stage2_repair_fails_loudly_when_the_rule_source_is_broken",),
        "真源缺条时不报错＝修复环悄悄退回第二份旧清单，两处来源口径就此分叉"
        "且没人报错（#400 复审追加裁定）",
    ),
    Mutation(
        "stage2_repair_drops_upstream_bodies",
        "src/minimax_h3_prompt/graph/pipeline.py",
        "    upstream = _upstream_source_lines(state)\n",
        "    upstream = []  # 变异：不递上游登记正文（#400 复审）\n",
        ("tests/test_frame_sanity.py"
         "::test_stage2_repair_loop_carries_upstream_sources_and_new_rule",),
        "不递上游登记正文＝修复环只认来源名单却看不到登记内容，补全照样被删回"
        "（#400 复审）",
    ),
    # --- #400 验收探针：排除词表覆盖「绝非/不要有/不要出现」等常见否定形态 ---
    Mutation(
        "film_lock_exclusion_wordlist_narrows",
        "src/minimax_h3_prompt/film_lock.py",
        "    (r\"禁字幕|不要(?:有|出现)?字幕|无字幕|不加字幕|no\\s+subtitles?|without\\s+subtitles?\",",
        "    (r\"禁字幕|无字幕|不加字幕|no\\s+subtitles?|without\\s+subtitles?\",  # 变异：去掉「不要（有/出现）字幕」形态\n",
        ("tests/test_film_lock.py"
         "::test_exclusion_wordlist_covers_common_chinese_negations",),
        "「不要有字幕/画面里不要出现字幕」漏登记＝排除项根本没上卡，模型照常加字幕"
        "（2026-12-12 验收探针实测漏登记）",
    ),
    # --- retro 2026-12-13：钩子 GIT_* 泄漏必须被 git_env() 摘掉（#403/#401 复发） ---
    Mutation(
        "git_env_leaks_hook_location_vars",
        # git_env 是真源：_GIT_ENV_VARS 里删掉 GIT_DIR 等于钩子导出的（含用户 shell
        # export 的）定位变量原样透传给测试子进程——git -C <临时仓库> init/add 会被
        # 劫持到指向的真实库（2026-12-12 #373 同型：临时库一个 .git 都没建、受害库
        # 被灌进测试文件并多出提交）。新用例断言两层：字典里九个变量全被摘掉 +
        # 进程级 init 落临时目录；本变异把摘除判据改恒假，两层必红。
        "tests/conftest.py",
        "    env = {key: value for key, value in os.environ.items() if key not in _GIT_ENV_VARS}",
        "    env = dict(os.environ)  # 变异：定位变量透传不摘（retro 2026-12-13）",
        ("tests/test_line_endings_guard.py::"
         "test_git_env_strips_hook_leaked_location_vars",),
        "git_env 透传泄漏变量＝钩子/用户 shell 导出的 GIT_DIR 劫持测试里所有 "
        "git -C 临时仓库的操作（幻影 tracked.py 进真提交、真仓被写裸，#373 同型）",
    ),
    # --- #406 新主干平行链：逐镜产物的模式登记 ---
    Mutation(
        "per_shot_prompt_filename_pattern_broken",
        # 把逐镜文件名模式改坏一个字：登记表就认不出 shots/shot-NN.md，
        # 产物清单里没有刚落的逐镜词——真实图用例断言 kind 当场红。
        "src/minimax_h3_prompt/workbench_store.py",
        "_PER_SHOT_PROMPT_FILENAME = r\"shot-\\d{2}\\.md\"\n",
        "_PER_SHOT_PROMPT_FILENAME = r\"shotX-\\d{2}\\.md\"  # 变异：模式坏一字（#406）\n",
        ("tests/test_mainstream_pipeline_406.py"
         "::test_mainstream_t2va_real_graph_produces_per_shot_files",),
        "逐镜文件名模式坏一字＝落盘的逐镜词不在清单里（kind 认不出）——"
        "「逐镜产物登记」这条守卫必须咬住（#406）",
    ),
    # --- #408 文生写词口径切换：锁定注入 / 整片停用二守卫 ---
    Mutation(
        "per_shot_lock_injection_skipped",
        # 逐镜节点跳过锁定确定性注入：身份句只剩模型复读——逐字机检当场红。
        "src/minimax_h3_prompt/graph/nodes.py",
        "            prompt = apply_film_lock(\n"
        "                raw, card, route=\"base\", segment_index=number - 1)",
        "            prompt = raw  # 变异：跳过锁定注入（#408）",
        ("tests/test_mainstream_per_shot_408.py"
         "::test_per_shot_prompts_carry_lock_sentence_verbatim",),
        "跳过锁定注入＝锁定条目不逐字出现在逐镜词里——"
        "「身份句逐字一致」这条守卫必须咬住（#408）",
    ),
    Mutation(
        "mainstream_stage2_finish_bypassed",
        # 新主干长片排除款失效（#411 第二次重锚；#457 改读能力描述符后第三次重锚）：
        # 整片组装已于 #410 全删，旧锚「把新主干分叉改恒假」在现行收尾上不再有任何
        # 盘面后果——正确分叉与绕开它都落「完成且无 video-prompt.md」，变异实测存活。
        # 现行可达后果只剩一处：``_needs_segment_loop`` 对新主干 brief 的
        # 排除款——放宽流派判断，长片新主干会落进机械拆段规划、盘面长出 segments/
        # 且不 completed。目标用例直调判据真函数双向钉（长片新主干为假、
        # 长片旧链为真）——不走 HTTP 闭环：新主干两卡 approve 走续段收尾
        # （``_finish_mainstream_continue``）直落 completed，根本不经
        # ``_finish_stage2`` 的段循环分叉，HTTP 闭环上该变异无从咬人
        # （#411 三次存活实测，见用例 docstring）。
        "src/minimax_h3_prompt/api/jobs.py",
        '        return route_capabilities(brief).post_stage1_flow == REF_ASSET_SEGMENT_FLOW\n',
        '        return route_capabilities(brief).post_stage1_flow in (\n'
        '            "ref_asset_segment", "base_complete")  # 变异：新主干长片排除失效\n',
        ("tests/test_mainstream_per_shot_408.py"
         "::test_mainstream_long_form_needs_no_segment_loop",),
        "排除款失效＝长片新主干落进机械拆段、盘面长段词且不完成——"
        "「逐镜即交付」这条守卫必须咬住（#411 重锚）",
    ),
    Mutation(
        "qc_blocking_gate_bypassed",
        # 检查点 approve 的阻断复核被绕开：有阻断项也能点通过——
        # 「阻断项不论分数拦截」当场红（approve 应为 422 qc_blocked，变异后得 202）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                        if blocking:\n"
        "                            detail = \"；\".join(\n"
        "                                f\"第 {i.get('shot')} 镜（{i.get('code')}）：\"\n"
        "                                f\"{i.get('message')}\" for i in blocking)\n",
        "                        if False:  # 变异：阻断复核旁路（#407）\n"
        "                            pass\n",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_approve_with_pre_blocking_is_rejected",),
        "阻断复核旁路＝有阻断项仍能通过检查点——"
        "「阻断项不论分数拦截」这条守卫必须咬住（#407）",
    ),
    # --- #409 圆桌与声音下线：链面/折叠组三处零残留守卫 ---
    Mutation(
        "retired_sound_group_reintroduced",
        # 把已下线的独立声音折叠组塞回 _PARALLEL_GROUPS：_FOLDED_NODES 由它现推，
        # 也会跟着长出 sound_designer/composer——「链位、折叠组、产物标签三处都不许
        # 残留圆桌/声音面」的守卫当场红（两处断言同时红）。
        "src/minimax_h3_prompt/graph/pipeline.py",
        '    "parallel_visual": ("cinematographer", "reference_consistency"),\n}',
        '    "parallel_visual": ("cinematographer", "reference_consistency"),\n'
        '    "parallel_sound": ("sound_designer", "composer"),  # 变异：声音组回流（#409）\n}',
        ("tests/test_mainstream_roundtable_sound_retired_409.py"
         "::test_mainstream_chain_has_no_roundtable_or_sound_nodes",),
        "独立声音折叠组回流＝旧链的圆桌/声音口径复活（两套口径）——"
        "「链面零残留」这条守卫必须咬住（#409）",
    ),
    # --- #411 守卫同步：新链序 / 阻断拦截 / 旧链链位三条新守卫的变异 ---
    Mutation(
        "mainstream_chain_grows_assembly_node",
        # 把已删的整片组装节点塞回新链尾：链序钉合用例当场红（元组逐字比对）。
        "src/minimax_h3_prompt/graph/pipeline.py",
        '    "qc_sequence",         # SEQUENCE 门：拼装前序列检查\n)',
        '    "qc_sequence",         # SEQUENCE 门：拼装前序列检查\n'
        '    "prompt_engineer",  # 变异：整片组装回流新链（#411）\n)',
        ("tests/test_mainstream_pipeline_406.py"
         "::test_mainstream_chain_order_is_the_adr0045_order",),
        "整片组装节点回流新链＝ADR 0045 删除清单被破——"
        "「新链序钉合」这条守卫必须咬住（#411）",
    ),
    Mutation(
        "qc_blocked_ignores_blocking_issues",
        # blocked 属性第一分支恒假：阻断项不论分数拦截当场失效——
        # 纯函数层用例断言 blocked 为真，变异后得假必红。
        "src/minimax_h3_prompt/qc_gates.py",
        "        if any(issue.blocking for issue in self.issues):\n"
        "            return True\n",
        "        if False:  # 变异：阻断项不拦截（#411）\n"
        "            return True\n",
        ("tests/test_qc_gates_407.py"
         "::test_blocking_item_overrides_a_high_semantic_score",),
        "阻断项被分数盖过＝「阻断项不论分数拦截」被破——"
        "这条守卫必须咬住（#411）",
    ),
    Mutation(
        "qc_rendered_text_negation_matches_whole_text",
        # 否定判据退回全文：锁定句 no visible text appears 会让同一镜别处的正向
        # 要求也被一并放行——「否定只按命中词所在分句就近判」这条守卫当场红
        # （2026-12-17 base-fl2va 实跑暴露：全局否定会把招牌写字一起吞）。
        "src/minimax_h3_prompt/qc_gates.py",
        "            if not _negated_rendered_text(lowered[:index]):\n"
        "                return True\n",
        "            # 变异：全文见否定就整条放行（旧口径）\n"
        "            if not any(neg in lowered for neg in (\n"
        "                    \"no visible text\", \"no readable\", \"没有可读\")):\n"
        "                return True\n",
        ("tests/test_qc_gates_407.py"
         "::test_post_still_blocks_positive_text_request_next_to_a_negated_clause",),
        "否定按全文判＝锁定句的 no visible text appears 吞掉同一镜的招牌写字，"
        "rendered_text 漏放——「逐处命中就近判否定」这条守卫必须咬住",
    ),
    Mutation(
        "qc_rendered_text_negation_disabled",
        # 否定结构不再识别：no visible text appears / 没有可读的文字 又被当成
        # 正向要求，整镜误杀——「否定句不命中」这条守卫当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "    if _RENDERED_TEXT_NEG_ZH_RE.search(segment):\n"
        "        return True\n"
        "    words = re.findall(r\"[a-z']+\", segment.lower())\n"
        "    return any(word in _RENDERED_TEXT_NEG_EN_WORDS for word in words)\n",
        "    return False  # 变异：否定结构不识别，否定句照旧命中\n",
        ("tests/test_qc_gates_407.py"
         "::test_post_accepts_negated_text_mentions_around_the_locked_sentence",),
        "否定不识别＝no visible text appears 与「没有可读的文字」被当成渲染文字要求，"
        "整镜误杀——「否定句不命中」这条守卫必须咬住",
    ),
    Mutation(
        "qc_rendered_text_sentence_scope_back_to_comma",
        # 否定作用域退回逗号切分：with no cables, packaging, price card, or
        # readable text 只剩 "or readable text"，前面的 no 丢失（director-i2v
        # 实跑暴露），列表否定句被误判成要求渲染文字。
        "src/minimax_h3_prompt/qc_gates.py",
        "_RENDERED_TEXT_SENTENCE_BREAK_RE = re.compile(r\"[;；。.!?！？\\n]\")",
        "_RENDERED_TEXT_SENTENCE_BREAK_RE = re.compile(r\"[,，;；。.!?！？\\n]\")",
        ("tests/test_qc_gates_407.py"
         "::test_post_accepts_negated_text_in_comma_list",),
        "否定按逗号切分＝否定清单里的 readable text 被误杀，"
        "「否定跨逗号列举仍覆盖命中词」这条守卫必须咬住",
    ),
    Mutation(
        "qc_rendered_text_contrast_reset_disabled",
        # 去掉转折词重置：前半句的否定会吞掉 but 后的正向要求（sign reads OPEN），
        # 该拦不拦。
        "src/minimax_h3_prompt/qc_gates.py",
        "    segment = _RENDERED_TEXT_CONTRAST_RE.split(sentence)[-1].strip()",
        "    segment = sentence  # 变异：转折词不再另起正向小句",
        ("tests/test_qc_gates_407.py"
         "::test_post_blocks_positive_text_after_contrast_word_in_same_sentence",),
        "转折词不重置否定＝前半句 no 吞掉 but 后的 sign reads OPEN，rendered_text 漏放，"
        "「转折小句正向要求仍要拦」这条守卫必须咬住",
    ),
    Mutation(
        "qc_row_split_back_to_line_start_only",
        # 切行换回只认行首裸标记：列表粗体形的真实镜头表（分镜师提示词定的
        # 形态，#413 实跑暴露）整份切不到，用例当场红（动作全缺、风险全假阴性）。
        "src/minimax_h3_prompt/qc_gates.py",
        "    starts = list(shot_block_matches(text))\n",
        "    starts = list(  # 变异：切行退回行首裸标记（#413，2026-12-17 锚点随共享判据更新）\n"
        "        re.finditer(r\"(?m)^\\[Shot\\s+(\\d+)\\]\", text)\n"
        "    )\n",
        ("tests/test_qc_gates_407.py"
         "::test_pre_reads_bold_list_markers_like_the_real_storyboard_reply",),
        "切行退回行首裸标记＝真实镜头表整份切不到、三镜误杀——"
        "「判据层与生产侧同一标记口径」这条守卫必须咬住（#413）",
    ),
    Mutation(
        "qc_ref_lock_scope_checks_whole_text",
        # 六段式锁定句查面被改成整条：定义节里出现锁定句也会放行——
        # 「锁定句只查正文节」这条守卫当场红（#424 立样板；验收修正后查面
        # 改认组装器注入口节 detailed_description，反面用例为锁句只在定义节、须红）。
        "src/minimax_h3_prompt/qc_gates.py",
        "            scope_fn = _LOCK_SCOPE_BY_SHAPE.get(row_shape)\n"
        "            check_text = scope_fn(text) if scope_fn is not None else text",
        "            check_text = text  # 变异：查面退回整条（#424/#420/#427）",
        ("tests/test_qc_gates_407.py"
         "::test_ref_segment_lock_clause_must_be_in_detail_section",),
        "查面退回整条＝定义节复读锁定句蒙混过关、正文被改写无人拦——"
        "「锁定句只查正文节」这条守卫必须咬住（#424/#420 修正）",
    ),
    Mutation(
        "qc_base_lock_scope_checks_whole_text",
        # base 段条目锁定句查面被改成整条：声音节里出现锁定句也会放行——
        # 「锁定句只查描述节」这条守卫当场红（#420）。锚与 #424 变异同一行：
        # 改查面入口一份既红两处，新增段形状的查面一并被这条钉住。
        "src/minimax_h3_prompt/qc_gates.py",
        "            scope_fn = _LOCK_SCOPE_BY_SHAPE.get(row_shape)\n"
        "            check_text = scope_fn(text) if scope_fn is not None else text",
        "            check_text = text  # 变异：查面退回整条（#420）",
        ("tests/test_qc_gates_407.py"
         "::test_base_segment_lock_clause_must_be_in_description_section",),
        "base 查面退回整条＝声音节复读锁定句蒙混过关——"
        "「锁定句只查描述节」这条守卫必须咬住（#420）",
    ),
    Mutation(
        "qc_ref_tier_bounds_detach_from_planner",
        # 段档边界脱钩规划真源、写回字面量：规划常量被改时档表不再跟随——
        # 「边界从规划真源派生」这条守卫当场红（#424）。
        "src/minimax_h3_prompt/qc_gates.py",
        "_REF_SEG_TIERS: tuple[tuple[float, int], ...] = (\n"
        "    (float(_MIN_SEG_S), 40),\n"
        "    (float(_BASE_MAX_SEG_S), 80),\n"
        "    (float(_MAX_SEG_S), 120),\n"
        ")",
        "_REF_SEG_TIERS: tuple[tuple[float, int], ...] = (  # 变异：边界写回字面量（#424）\n"
        "    (4.0, 40),\n"
        "    (999.0, 80),\n"
        "    (15.0, 120),\n"
        ")",
        ("tests/test_qc_gates_407.py"
         "::test_ref_segment_tiers_derive_from_planner_bounds",),
        "段档边界写回字面量＝规划档改动时 QC 静默漂、两处口径分家——"
        "「边界从规划真源派生」这条守卫必须咬住（#424）",
    ),
    Mutation(
        "qc_t2v_lock_scope_checks_whole_text",
        # 文生段条目查面被改成整条：声音节复读锁定句也会放行——
        # 「锁定句只查画面描述节」这条守卫当场红（#427）。
        "src/minimax_h3_prompt/qc_gates.py",
        "            scope_fn = _LOCK_SCOPE_BY_SHAPE.get(row_shape)\n"
        "            check_text = scope_fn(text) if scope_fn is not None else text",
        "            check_text = text  # 变异：查面退回整条（#427）",
        ("tests/test_qc_gates_407.py"
         "::test_t2v_segment_lock_clause_must_be_in_description_section",),
        "查面退回整条＝声音节复读锁定句蒙混过关、画面描述被改写无人拦——"
        "「锁定句只查画面描述节」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "qc_mixed_shape_rows_share_group_scope",
        # 混形状条目查面仍按整组形状套用（#454 修复前形态）：真实验收 director i2v
        # 首轮第 1 镜是 Markdown ``## `` 节头（shot 形状）、第 2/3 镜是冒号三字段
        # （base_segment 形状），整组套 base_segment 后第 1 镜切不出节返回空串、
        # 字面在场的锁定句被误报 identity_break——混形状回归用例当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "        row_shape = entry_shape\n"
        "        if entry_shape in SEGMENT_ENTRY_SHAPES:\n"
        "            row_shape = resolve_entry_shape(text)\n",
        "        row_shape = entry_shape  # 变异：整组套首个段形状（#454）\n"
        "        if False:\n"
        "            row_shape = resolve_entry_shape(text)\n",
        ("tests/test_mixed_shape_identity_break_454.py"
         "::test_mixed_shape_shot_row_checked_against_whole_text",),
        "整组套首个段形状＝混形状里 shot 条目被当 base 切空查面、在场锁句误报破裂——"
        "「每条按自身形状取锁定范围」这条守卫必须咬住（#454）",
    ),
    Mutation(
        "qc_t2v_segment_tiers_detach",
        # 文生段条目解析口脱钩段档集：t2v 段时长不再走段档下限——
        # 「长度按段档（与 ref 共用档表）」这条守卫当场红（#427）。
        "src/minimax_h3_prompt/qc_gates.py",
        "    if entry_shape not in SEGMENT_ENTRY_SHAPES:\n"
        "        return thresholds.min_prompt_chars\n",
        "    if entry_shape != \"ref_segment\":  # 变异：t2v 脱钩段档（#427）\n"
        "        return thresholds.min_prompt_chars\n",
        ("tests/test_qc_gates_407.py"
         "::test_t2v_segment_length_floor_uses_the_same_segment_tiers",),
        "t2v 脱钩段档＝文生段条目按单镜固定下限判长、残句漏放——"
        "「长度按段档」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "director_opening_skipped_not_emitted",
        # 开场帧步不再恒列：文生模式这一格从进度事件里消失（既有形态「说要先交
        # 开场首帧、实际根本不列」）——「开场帧恒列、t2v 已跳过」这条守卫当场红。
        "src/minimax_h3_prompt/api/jobs.py",
        "        if not step_machine.needs_frame_submission_for_brief(session.brief):\n"
        "            if cancel_event.is_set():\n"
        "                raise JobCancelled(DIRECTOR_OPENING_NODE)\n"
        "            self._emit_progress(\n"
        "                session_id, job_id, DIRECTOR_OPENING_NODE, \"skipped\",\n"
        "                stage=step_machine.STEP_STAGE2)\n",
        "        if False:  # 变异：开场帧步不再恒列（#427）\n"
        "            pass\n",
        ("tests/test_node_manifest.py"
         "::test_director_opening_node_is_emitted_as_skipped_for_t2v",),
        "开场帧步不再恒列＝文生进度条这一格消失、分不清没跑与忘跑——"
        "「开场帧恒列」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "t2v_opening_step_filtered_out",
        # 前端又把开场帧步按模式过滤掉：文生模式步骤带少一格——
        # 「开场帧恒列」这条前端守卫当场红（#427）。
        "frontend/src/features/sessions/progress.ts",
        "    const skippedKeys = needsStartFrame ? new Set<string>() : new Set(['start_frame'])",
        "    const skippedKeys = new Set<string>()  // MUTATED: 已跳过集清空（#427）",
        ("src/features/sessions/progress.spec.ts"
         "::t2v 开场帧恒列：这一格已跳过而非消失（#427）",),
        "已跳过集清空＝文生开场帧显未开始而非已跳过——"
        "「开场帧恒列且标已跳过」这条守卫必须咬住（#427）",
        runner="vitest",
    ),
    Mutation(
        "qc_t2v_wiring_fact_ignored",
        # 文生接线被切断：派生口不再认 director_t2v 事实——导演台 t2v 三段条目
        # 恒定 base_segment 形状，文生分流在生产面断链（判定层有形状、调用层
        # 没人传的那种缺口）。锚在派生口的事实支判定行上，打的是真实路径：
        # 桩管线 stage1_state 同走这一支，文生事实被吞后形状回落 base——但查面
        # 拦截结果同形（都只认描述节），故判据测试钉派生口本体那一跳（后半断言
        # shape_t2v==t2v_segment），变异吞掉事实后那跳当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "    if director_t2v and shape == \"base_segment\":",
        "    if False and director_t2v and shape == \"base_segment\":  # 变异：文生事实被吞（#427）",
        ("tests/test_director_t2v_mainstream_426.py"
         "::test_director_t2v_post_gate_uses_description_scope",),
        "文生事实被吞＝导演台 t2v 条目恒按 base 形状过门、分流在生产面断链——"
        "「文生分流只经派生口一份接线」这条守卫必须咬住（#427）",
    ),
    Mutation(
        "qc_segment_tier_ignores_base_segment",
        # 段档解析只认 ref_segment 形状：base 段条目落回固定下限（200）——
        # 同一条偏短条目在最短档本应放行、变异后报残句当场红（#420）。
        "src/minimax_h3_prompt/qc_gates.py",
        "    if entry_shape not in SEGMENT_ENTRY_SHAPES:",
        "    if entry_shape != \"ref_segment\":  # 变异：段档只认 ref 形状（#420）",
        ("tests/test_qc_gates_407.py"
         "::test_base_segment_length_floor_rises_with_segment_tier",),
        "段档解析漏 base 形状＝base 短条目被固定下限误杀——"
        "「长度按段档」这条守卫必须咬住（#420）",
    ),
    Mutation(
        "qc_pose_words_removed_from_action_table",
        # 位姿词从动作表整段删掉（只剩一个不可能命中的占位词）：纯姿态条目
        # （端坐/面朝/stands facing）被判 missing_action——「位姿类词才算有
        # 动作」这条守卫当场红（#420）。
        "src/minimax_h3_prompt/qc_gates.py",
        "ACTION_WORDS: tuple[str, ...] = (\n"
        "    _ACTION_WORDS + _POSE_ACTION_WORDS + _INFRAME_MOTION_WORDS)",
        "ACTION_WORDS: tuple[str, ...] = (\n"
        "    _ACTION_WORDS + _INFRAME_MOTION_WORDS)  # 变异：位姿词出表（#420）",
        ("tests/test_qc_gates_407.py"
         "::test_pose_words_count_as_action_in_pre_and_post",),
        "位姿词出表＝纯姿态合法条目整类误杀——"
        "「位姿类词在表内才算有动作」这条守卫必须咬住（#420）",
    ),
    Mutation(
        "qc_camera_motion_not_action",
        # 运镜分支关掉：真实第 4 镜「Pan Right…摇向…进入画面」又被判静态阻断——
        # 2026-12-19 第三次复发回归用例当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "    if _CAMERA_MOTION_RE.search(lowered):\n"
        "        return True",
        "    if False:  # 变异：运镜词不算动作（2026-12-19）\n"
        "        return True",
        ("tests/test_qc_gates_407.py"
         "::test_camera_motion_counts_as_action_and_static_compounds_do_not",),
        "运镜分支关掉＝纯运镜镜头判静态阻断——"
        "「运镜也算这一镜在动什么」这条守卫必须咬住（2026-12-19）",
    ),
    Mutation(
        "qc_static_compounds_not_stripped",
        # 不再剥「保持」这类静态合成词：单字「持」把纯静态句误判成有动作——
        # 反例当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "    stripped = lowered\n"
        "    for compound in _NON_ACTION_COMPOUNDS:\n"
        "        stripped = stripped.replace(compound, \"□\" * len(compound))",
        "    stripped = lowered  # 变异：静态合成词不再剥离（2026-12-19）",
        ("tests/test_qc_gates_407.py"
         "::test_camera_motion_counts_as_action_and_static_compounds_do_not",),
        "不剥静态合成词＝「保持」里的「持」把静态句判成有动作——"
        "「静态合成词不算动作」这条守卫必须咬住（2026-12-19）",
    ),
    Mutation(
        "storyboard_motion_requirement_dropped",
        # 分镜提示词丢掉「每镜写清在动什么」这条铁律：产出端又不知道判据——
        # 判据/产出端口径一致守卫当场红。
        "src/minimax_h3_prompt/prompts/storyboard.md",
        "**每镜必须写清「这一镜在动什么」**",
        "**镜头要求**",
        ("tests/test_qc_gates_407.py"
         "::test_storyboard_prompt_states_shot_motion_requirement",),
        "提示词丢动作要求＝产出端不知道判据、静态镜反复被拦返工——"
        "「产出端与判据同口径」这条守卫必须咬住（2026-12-19）",
    ),
    Mutation(
        "qc_downstream_invalidation_disabled",
        # 下游失效半径被摘掉：改第 1 镜后第 2 镜结论仍停在 pass（已通过）——
        # 「本段之后全部段回待写词状态」这条守卫当场红（#420）。
        "src/minimax_h3_prompt/api/jobs.py",
        "        if number > from_shot:\n"
        "            row = {**row, \"verdict\": \"revise\"}",
        "        if False:  # 变异：下游不失效（#420）\n"
        "            row = {**row, \"verdict\": \"revise\"}",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_single_segment_rerun_with_feedback_invalidates_downstream_only",),
        "下游失效被摘＝改上游后下游仍锚旧画面放行——"
        "「失效半径回待写词」这条守卫必须咬住（#420）",
    ),
    # --- 2026-12-16 实跑误报修正：终态词表/逐镜对表/终审卡呈现三处守卫 ---
    Mutation(
        "qc_final_state_motion_phrase_regrows",
        # 把普通运动短语「continues to」塞回终态词表：最后一镜「江面 continues to
        # flow」被按子串当未完待续误拦——合法尾镜回归用例当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "_UNFINISHED_WORDS: tuple[str, ...] = (\n"
        "    \"未完待续\", \"待续\", \"to be continued\",\n"
        ")",
        "_UNFINISHED_WORDS: tuple[str, ...] = (\n"
        "    \"未完待续\", \"待续\", \"to be continued\", \"continues to\","
        "  # 变异：普通运动词回流（2026-12-16）\n"
        ")",
        ("tests/test_qc_gates_407.py"
         "::test_post_does_not_treat_motion_continues_to_as_unfinished_ending",),
        "普通运动短语回流终态词表＝合法尾镜被误拦成未完待续——"
        "「终态只认明确未完结标记」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_final_state_markers_emptied",
        # 终态词表清空：真的写「to be continued」也不再拦——未完结结尾守卫必须红。
        "src/minimax_h3_prompt/qc_gates.py",
        "_UNFINISHED_WORDS: tuple[str, ...] = (\n"
        "    \"未完待续\", \"待续\", \"to be continued\",\n"
        ")",
        "_UNFINISHED_WORDS: tuple[str, ...] = ()  # 变异：终态词表清空（2026-12-16）",
        ("tests/test_qc_gates_407.py"
         "::test_post_blocks_a_real_unfinished_ending_in_the_final_shot",),
        "终态词表清空＝真未完待续结尾放行——"
        "「明确未完结标记仍要拦」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_sequence_compares_to_previous_table_row",
        # 逐镜对表退回「拿上一镜表行」比对：双人交替叙事每一处正常换人都会判成
        # 人称漂移——逐镜对表回归用例当场红。
        "src/minimax_h3_prompt/qc_gates.py",
        "        actual_markers = _subject_markers(by_number.get(number, \"\"))\n"
        "        expected_markers = _subject_markers(row_texts.get(number, \"\"))",
        "        actual_markers = _subject_markers(by_number.get(number, \"\"))\n"
        "        expected_markers = _subject_markers("
        "row_texts.get(number - 1, \"\"))  # 变异：拿上一镜表行比对（2026-12-16）",
        ("tests/test_qc_gates_407.py"
         "::test_sequence_checks_each_shot_against_its_shot_table_row",),
        "逐镜对表退回相邻比对＝双人交替叙事每处换人都误报人称漂移——"
        "「主体以本镜镜头表行为准」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_sequence_expected_check_disabled",
        # 主体标签交集比较恒不触发：表里写男子、词里写女子也不报——漂移拦截失效。
        "src/minimax_h3_prompt/qc_gates.py",
        "        if expected_markers.isdisjoint(actual_markers):",
        "        if False:  # 变异：主体漂移比较关闭（2026-12-16）",
        ("tests/test_qc_gates_407.py"
         "::test_sequence_checks_each_shot_against_its_shot_table_row",),
        "主体漂移比较关闭＝表里男子词里女子也放行——"
        "「逐镜主体对不上要报漂移」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_prompt_review_reason_omits_sequence_gate",
        # 词终审卡理由只印 POST、不拼 SEQUENCE 报告：序列阻断项又要等点击
        # 「通过」撞 422 才现身——终审卡提前呈现回归用例当场红。
        "src/minimax_h3_prompt/api/jobs.py",
        "        gates = (gate, \"sequence\") if gate == \"post\" else (gate,)",
        "        gates = (gate,)  # 变异：词终审卡不印 SEQUENCE 报告（2026-12-16）",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_prompt_review_reason_shows_sequence_gate_before_approve",),
        "终审卡只印 POST 不印 SEQUENCE＝序列阻断项点通过才现身——"
        "「两门报告都在卡上提前可见」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_prompt_review_uses_stale_report",
        # 批准门退回只读落盘旧报告：旧规则误报的会话文件永远过不去——旧会话
        # 自愈回归用例当场红（2026-12-16 实跑盘面）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                        if (_qc_session is not None\n"
        "                                and target.kind\n"
        "                                == step_machine.ACTION_MAINSTREAM_PROMPT_REVIEW):\n"
        "                            _before_prompts = list(\n"
        "                                _qc_state.get(\"per_shot_prompts\") or [])\n"
        "                            reports = self._fresh_prompt_review_reports(\n"
        "                                _qc_session, _qc_state)\n"
        "                            report = reports.get(gate) or {}",
        "                        if False:  # 变异：词终审读旧报告（2026-12-16）\n"
        "                            _before_prompts = list(\n"
        "                                _qc_state.get(\"per_shot_prompts\") or [])\n"
        "                            reports = self._fresh_prompt_review_reports(\n"
        "                                _qc_session, _qc_state)\n"
        "                            report = reports.get(gate) or {}",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_prompt_review_approve_recomputes_stale_qc_report",),
        "批准门读旧报告＝代码已修的旧会话仍被过期误报拦死——"
        "「词终审按当前词面重算」这条守卫必须咬住（2026-12-16）",
    ),
    Mutation(
        "qc_shot_review_uses_stale_pre_report",
        # 镜头审批准退回只读落盘旧 PRE 快照：旧规则误报的会话永远过不去——
        # 镜头审现算 PRE 守卫当场红（2026-12-19 第三次复发后补）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                        if (_qc_session is not None\n"
        "                                and target.kind\n"
        "                                == step_machine.ACTION_MAINSTREAM_SHOT_REVIEW):\n"
        "                            _record_fresh_pre_report(\n"
        "                                _qc_state,\n"
        "                                str(_qc_state.get(\"shot_table\") or \"\"))\n"
        "                            reports = dict(_qc_state.get(\"qc_reports\") or {})\n"
        "                            report = reports.get(gate) or {}",
        "                        if False:  # 变异：镜头审读旧 PRE（2026-12-19）\n"
        "                            _record_fresh_pre_report(\n"
        "                                _qc_state,\n"
        "                                str(_qc_state.get(\"shot_table\") or \"\"))\n"
        "                            reports = dict(_qc_state.get(\"qc_reports\") or {})\n"
        "                            report = reports.get(gate) or {}",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_approve_recomputes_stale_pre_qc_report",),
        "镜头审读旧 PRE＝判据修好后旧会话仍被过期误报拦死——"
        "「镜头审按当前镜头表现算 PRE」这条守卫必须咬住（2026-12-19）",
    ),
    Mutation(
        "director_r2v_asset_cells_drop_director_mode",
        # 素材格 modes 摘掉 director：r2v 会话看不到素材格、步骤带回退阶段名——
        # 「素材格与 ref 同格定义」这条守卫必须咬住（#432，复用 #423 格条目）。
        "src/minimax_h3_prompt/node_manifest.py",
        '    modes_asset = _route_modes(lambda cap: cap.uses_asset_ledger)\n',
        '    modes_asset = _route_modes(lambda cap: cap.uses_asset_ledger and cap.post_stage1_flow == REF_ASSET_SEGMENT_FLOW)  # 变异：素材格摘掉 director（#432 点名）\n',
        ("tests/test_director_r2v_mainstream_432.py"
         "::test_asset_progress_cells_same_definition_for_ref_and_director_r2v",),
        "素材格摘掉 director＝r2v 进度条藏掉素材格——"
        "「与 ref 同一格定义」这条守卫必须咬住（#432）",
    ),
    Mutation(
        "r2v_asset_replace_inverts_reference_set",
        # 子集反查等式取反（raw == original → !=）：替换废掉的恰好是**不**引用
        # 该素材的段——「引用集 == 作废集」双向等式这条守卫必须咬住（#434）。
        # old 串在 cascade.py 恰出现一次（referencing_segments 的判据行）。
        "src/minimax_h3_prompt/director/cascade.py",
        "            if raw == original:",
        "            if raw != original:  # 变异：反查取反（#434 点名）",
        ("tests/test_api_director_r2v_replace_asset.py"
         "::test_r2v_asset_replace_invalidates_exactly_the_referencing_segments",),
        "反查取反＝废掉不引用该素材的段、引用段原样不动——"
        "「只废引用段」这条守卫必须咬住（#434）",
    ),
    Mutation(
        "director_i2v_firstframe_approval_gate_bypassed",
        # 帧词批准门判定摘掉（恒通过）：未批准时硬切段运动词落盘——「帧词经人
        # 批准才允许写该段运动词」这条硬门必须咬住（#428）。
        "src/minimax_h3_prompt/api/jobs.py",
        "    def _director_firstframe_approved(",
        "    def _director_firstframe_approved_disabled(",
        ("tests/test_director_i2v_mainstream_428.py"
         "::test_fake_director_i2v_mainstream_both_gates_and_firstframe_text_start",),
        "批准门旁路＝未批先写运动词——"
        "「帧词经人批准才允许写」这条硬门必须咬住（#428）",
    ),
    Mutation(
        "director_i2v_mainstream_reads_still_text_again",
        # 起点映射改回读图描述（不再取首帧词正文）：写段请求带回读图描述、
        # 不带首帧词原文——「硬切起点以首帧词文本为准、读图两关」必须咬住（#428）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                descriptions[segment.index] = text",
        "                descriptions[segment.index] = get_segment_first_frame_description(directory, segment.index, image_path=still) or text  # 变异：起点改回读图描述（#428 点名）",
        ("tests/test_director_i2v_mainstream_428.py"
         "::test_fake_director_i2v_mainstream_both_gates_and_firstframe_text_start",),
        "起点改回读图描述＝主流链读图复活——"
        "「以首帧词文本为准」这条口径必须咬住（#428）",
    ),
    Mutation(
        "director_fl2v_frame_approvals_bypassed",
        # fl2v 双批准门步进拦截摘掉（恒批准）：未批先写运动词/先挂视频待办——
        # 「帧词经人批准才允许写」这条硬门必须咬住（#430）。
        "src/minimax_h3_prompt/api/jobs.py",
        "    def _director_frame_prompt_approved(",
        "    def _director_frame_prompt_approved_disabled(",
        ("tests/test_director_fl2v_mainstream_430.py"
         "::test_fake_director_fl2v_mainstream_both_frame_approvals_gate",),
        "批准门旁路＝未批先写运动词/先交视频——"
        "「帧词经人批准才允许写」这条硬门必须咬住（#430）",
    ),
    Mutation(
        "director_fl2v_tailframe_reads_still_again",
        # 尾帧词生产改回直调读图（prepared 描述被读图结果覆盖）：写尾帧请求带回
        # 桩读图描述、不带已批首帧词文本——「读图三关」必须咬住（#430）。
        "src/minimax_h3_prompt/director/tailframe.py",
        "            descriptions[(image, static)] = str(prepared)",
        "            descriptions[(image, static)] = describe_image(image, instruction=_reading_instruction(static))  # 变异：读图复活（#430 点名）",
        ("tests/test_director_fl2v_mainstream_430.py"
         "::test_mainstream_tailframe_start_uses_frame_prompt_text",),
        "起点改回读图描述＝主流链读图复活——"
        "「以帧词文本为准」这条口径必须咬住（#430）",
    ),
    Mutation(
        "director_fl2v_swap_guided_carry_dropped",
        # fl2v 换某段尾帧图的引导连带被摘掉（只废本段）：seg3（引导段）的段词
        # 与新鲜审批卡不会出现，本票「换图第二档连带紧邻下一引导段」用例当场红。
        "src/minimax_h3_prompt/director/cascade.py",
        "    if nxt_type is not None and is_guided(nxt_type):",
        "    if False and nxt_type is not None and is_guided(nxt_type):  # 变异：连带引导段被摘（#431 点名）",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_image_swap_segment_tail_invalidates_owner_and_guided_next",),
        "连带引导段被摘＝seg3 拿旧锚点继续出片——"
        "「换尾帧图连带紧邻下一引导段」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_fl2v_swap_derived_keeps_segment_prompt",
        # fl2v 换图派生件收录摘掉段词（只删帧词留段词）：段词文件还在盘上，
        # 步进机下一判直接放行——本票「作废等于没发生」用例当场红。
        # 锚点选三行连文（#429 汇合修订）：i2v 档同名收录行出现后单行锚双命中，
        # 锚点唯一性守卫要求恰好 1 次——连文锚被测面仍是同一条收录行不跳段
        # （见 cascade.py 注释）。
        "src/minimax_h3_prompt/director/cascade.py",
        "        paths.append(segment_path(directory, segment))\n"
        "        if needs_first_frame_image(segment_type, mode):\n"
        "            paths.append(firstframe_path(directory, segment))\n"
        "        if needs_tailframe(segment_type, mode):",
        "        pass  # 变异：段词不收录（#431 点名）\n"
        "        if needs_first_frame_image(segment_type, mode):\n"
        "            paths.append(firstframe_path(directory, segment))\n"
        "        if needs_tailframe(segment_type, mode):",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_image_swap_segment_tail_invalidates_owner_and_guided_next",),
        "段词留盘＝作废落空（步进机跳过重产）——"
        "「换图必须删段词文件」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_fl2v_swap_pack_before_delete",
        # fl2v 换图执行体次序颠倒（先打包后删词）：打包时旧 zip 还在盘上，
        # ``_execute_pack`` 当作「已存在跳过重建」吃掉旧包——本票「旧 zip
        # 必删待重打」用例当场红（zip 还在即红）。变异把删 zip 两行挪到删词
        # 之后不可达位置（替换为 no-op），等价于「次序颠倒后根本没删」。
        "src/minimax_h3_prompt/api/jobs.py",
        "        zip_file = zip_path_for(directory)\n        if zip_file.is_file():\n            zip_file.unlink()\n        pack_error: str | None = None",
        "        pass  # 变异：旧 zip 不删（次序颠倒等价面，#431 点名）\n        pack_error: str | None = None",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_image_swap_segment_tail_invalidates_owner_and_guided_next",),
        "旧 zip 不删＝拿旧包冒充新图——"
        "「换图先删旧 zip 再重打」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_fl2v_swap_fresh_review_dropped",
        # fl2v 换图收尾不挂新鲜 pending 审批卡（旧批残留）：新帧词会被旧
        # resolved approve 放行——本票 supersede 用例当场红。
        "src/minimax_h3_prompt/api/jobs.py",
        "            items.extend(item.model_dump(mode=\"json\") for item in review_items)",
        "            pass  # 变异：新鲜审批卡不挂（#431 点名）",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_image_swap_supersedes_stale_approval",),
        "新鲜卡不挂＝旧批放行新词、本票双批门被绕过去——"
        "「换图必须 supersede 旧批」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_fl2v_opening_firstframe_leak",
        # fl2v 换开场图半径外泄到第 1 段首帧词面（开场本无独立首帧词文件）：
        # 把开场纯函数改回多段命中——本票「开场档只废 seg1」用例的余段逐字
        # 断言当场红（半径越界）。
        "src/minimax_h3_prompt/director/cascade.py",
        "    return (first,) if first == 1 else ()",
        "    return tuple(sorted(segment_types))  # 变异：开场半径泄全表（#431 点名）",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_image_swap_opening_invalidates_only_opening",),
        "开场半径泄全表＝余段段词被误删——"
        "「换开场图只废开场段」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_fl2v_pack_multi_tail_included",
        # fl2v 打包媒体规划把多段尾帧槽排进包（验收面扩打包范围）：多段末段
        # 也挂媒体——本票打包验收面用例当场红（zip 多出终点图媒体）。
        "src/minimax_h3_prompt/director/pack.py",
        "        empty[opening.index] = SegmentMedia(",
        "        empty[plan.segments[-1].index] = SegmentMedia(  # 变异：多段尾帧排进包（#431 点名）\n            start=PackedMedia(source=start_path, pack_rel=f\"asset_groups/{plan.segments[-1].index:02d}/{START_STEM}{start_path.suffix.lower()}\"),\n            end=(PackedMedia(source=end_path, pack_rel=f\"asset_groups/{plan.segments[-1].index:02d}/{END_STEM}{end_path.suffix.lower()}\") if end_path is not None else None),\n        )\n        empty[opening.index] = SegmentMedia(",
        ("tests/test_director_fl2v_image_swap_redo_431.py"
         "::test_fl2v_pack_carries_only_opening_media",),
        "多段尾帧排进包＝验收面破口（用户在 UI 挂的图被预置覆盖）——"
        "「只带开场段双图」这条守卫必须咬住（#431）",
    ),
    Mutation(
        "director_i2v_swap_segment_first_leaks_downstream",
        # i2v 换某段首帧图半径外泄到下游（效仿 fl2v 尾帧档连带）：把只本段
        # 改成连带下一段——本票三段计划 seg3 逐字节不动用例当场红（硬切不级联）。
        # 两段计划下「只本段」与「本段起全部」在 seg2 上同值、用例观测不到
        # 差异（#429 变异存活实测），故用例走三段。
        "src/minimax_h3_prompt/director/cascade.py",
        "    return (segment,)",
        "    return tuple(sorted(s for s in segment_types if s >= segment))  # 变异：i2v 半径泄下游（#429 点名）",
        ("tests/test_director_i2v_image_swap_firstframe_429.py"
         "::test_i2v_swap_segment_first_invalidates_only_owner",),
        "半径泄下游＝硬切级联、为整条尾巴重付——"
        "「换段首帧图只废本段」这条守卫必须咬住（#429）",
    ),
    Mutation(
        "director_i2v_swap_opening_keeps_segment_row",
        # i2v 换开场图收尾不推废段行回 pending：段行还顶 passed——本票
        # 「开场段行非 passed」断言当场红。原锚（派生件段词收录行）存活
        # 实测（#429）：开场档词文件被步进机一跳补回盘面，摘收录行与
        # 重写在文件存在性上同值；段行状态是唯一可观测面，故锚改收尾处
        # （与 #431 同一执行面同一收尾，锚带 affected 上下文唯一命中）。
        "src/minimax_h3_prompt/api/jobs.py",
        '                if int(row["index"]) in affected:\n                    row["status"] = SEGMENT_STATUS_PENDING',
        '                if int(row["index"]) in affected:  # 变异：废段行不推 pending（#429 点名）\n                    pass',
        ("tests/test_director_i2v_image_swap_firstframe_429.py"
         "::test_i2v_swap_opening_invalidates_only_opening",),
        "废段行留 passed＝用户以为已换、实则旧段词顶着——"
        "「换开场图必须推废开场段行」这条守卫必须咬住（#429）",
    ),
    Mutation(
        "director_i2v_swap_segment_tail_slot_accepted",
        # i2v 会话接受 segment_tail 槽位（模式错配放行）：扰动真实的槽位准入谓词——
        # 本票「槽位错配 409」用例当场红。旧锚（jobs.py 的 _slot_modes 配对表）在
        # #455 迁移后只用于错误文案拼标签、已不参与准入，改它仍全绿（2026-12-22
        # full 实测存活的第 1 条），故锚改到 route_query 的准入判断本身。
        "src/minimax_h3_prompt/route_query.py",
        "        return descriptor.frame_variant == FRAME_VARIANT_FL2VA",
        "        return True  # 变异：尾帧/终帧槽不看模式帧变体（#429/#455 点名）",
        ("tests/test_director_i2v_image_swap_firstframe_429.py"
         "::test_i2v_swap_rejections",),
        "槽位错配放行＝拿错模式半径套段删词——"
        "「槽位只对对应模式开放」这条守卫必须咬住（#429）",
    ),
    Mutation(
        "director_i2v_swap_fresh_review_dropped",
        # i2v 换图收尾不挂新鲜 pending 审批卡（旧批残留）：新首帧词会被旧
        # resolved approve 放行直接写段词——本票 supersede 用例当场红。
        # 锚点与 #431 同一行（同执行面同一行，两票共用同一条落点——锚点
        # 唯一性要求全表恰好命中一次，这里命中同一行即被测面同一行，
        # 扰动面是同一条收尾语句，两个用例各钉一面）。
        "src/minimax_h3_prompt/api/jobs.py",
        "            items.extend(item.model_dump(mode=\"json\") for item in review_items)",
        "            pass  # 变异：新鲜审批卡不挂（#429 点名）",
        ("tests/test_director_i2v_image_swap_firstframe_429.py"
         "::test_i2v_swap_supersedes_stale_approval",),
        "新鲜卡不挂＝旧批放行新词、帧词批准门被绕过去——"
        "「换图必须 supersede 旧批」这条守卫必须咬住（#429）",
    ),
    Mutation(
        "director_i2v_firstframe_redo_drops_baseline",
        # i2v 首帧词重出摘掉底稿（请求不再带上一版正文）：模型从白纸重写、
        # 上一版正确部分全丢——本票真实重出语义用例当场红（底稿块不在请求里）。
        "src/minimax_h3_prompt/director/firstframe.py",
        '    baseline_section = ""\n    if baseline_text and str(baseline_text).strip():',
        '    baseline_section = ""\n    if False and baseline_text and str(baseline_text).strip():  # 变异：底稿块摘掉（#429 点名）',
        ("tests/test_director_i2v_image_swap_firstframe_429.py"
         "::test_redo_firstframe_prompt_keeps_baseline_and_history",),
        "底稿块摘掉＝重出从白纸重写、上一版满意部分全丢——"
        "「首帧词重出带基线」这条守卫必须咬住（#429）",
    ),
    Mutation(
        "director_out_steps_smuggled_into_main_chain",
        # 图外步被塞进主链图（把 director_plan/director_segment_write 追加到
        # 新主干链尾）：链断言与图外步不在链上的断言当场红——「规划写段不收进
        # 主链图、只在进度清单呈现」这条守卫必须咬住（#426）。
        "src/minimax_h3_prompt/graph/pipeline.py",
        '    "qc_sequence",         # SEQUENCE 门：拼装前序列检查\n)',
        '    "qc_sequence",         # SEQUENCE 门：拼装前序列检查\n    "director_plan",       # 变异：图外规划步混入主链（复审点名）\n    "director_segment_write",  # 变异：图外写段步混入主链（复审点名）\n)',
        ("tests/test_director_t2v_mainstream_426.py"
         "::test_stage1_chain_for_t2v_mainstream_is_new_trunk_without_director_out_steps",),
        "图外步混入主链图＝进度分母与阶段 1 截断语义一起错位——"
        "「图外步不进主链图」这条守卫必须咬住（#426）",
    ),
    # stage2_tombstone_revived 已退役（#436）：run_stage2 存根随墓碑删净一并
    # 删除，锚点（raise 行）已不存在；复活面改由 #436 段的
    # stage2_tombstone_stub_regrows 钉住（种定义即红）。
    Mutation(
        "finalize_factory_revived",
        # finalize 工厂复活：_make_finalize_node 重新可调时墓碑断言当场红。
        # 实现面：把工厂从 nodes 摘除注释行改回真实导出需要整段函数——本变异
        # 只在 make_nodes 定义前注入一个模块级同名工厂（墓碑断言钉的是
        # hasattr 模块属性面——注入返回字典键面够不着它，首轮即因此存活），
        # 断言「属性不存在」被打破即红，钉的是「不许复活」而非复活后的行为。
        "src/minimax_h3_prompt/graph/nodes.py",
        "def make_nodes(agents: dict, model, brief: Brief, config: Config) -> dict[str, Callable]:",
        "def _make_finalize_node():  # 变异：工厂复活（复审补）\n    return lambda state: state\n\n\ndef make_nodes(agents: dict, model, brief: Brief, config: Config) -> dict[str, Callable]:",
        ("tests/test_state_single_sided_fields.py"
         "::test_finalize_is_gone_since_410",),
        "finalize 工厂复活＝已删整片终检链位回流——"
        "「墓碑断言」这条守卫必须咬住（#405 复审补）",
    ),
    Mutation(
        "retired_symbol_guard_disabled",
        # 符号表清空＝扫描开关关：主用例的非空断言必须红（「扫描器坏了也不红」
        # 在这里露头）。锚在元组声明首字，只改声明首行、其余四行符号条目留着——
        # 清空到 () 可达 _WORD 的 zip 构造也安全（构建期不炸，炸只该在守卫上炸）。
        "tests/test_retired_symbol_guard.py",
        'RETIRED_SYMBOLS: tuple[str, ...] = (',
        'RETIRED_SYMBOLS: tuple[str, ...] = ()  # 变异：扫描开关关（retro 补）\n_ = (',
        ("tests/test_retired_symbol_guard.py"
         "::test_no_retired_symbol_outside_tombstone_files",),
        "符号表清空后主用例仍绿＝守卫是摆设（扫描器坏了也不红的 sibling）——"
        "retro 2026-12-14 补",
    ),
    # #435 收口：旧链/开关专属变异（pipeline_switch_accepts_*、director_*_mainstream_*、
    # old_chain/linear_chain/rerun_*_pins_legacy_chain、mainstream_variants_*）锚点与
    # 被测符号已随旧链整链删除，故退役；新退役守卫另配专属变异见文件末尾 #435 段。
    Mutation(
        "roundtable_body_regrows",
        # 复活本体工厂名：退役符号扫描（retired_symbol_guard）必须红——
        # build_roundtable 已进 RETIRED_SYMBOLS（#435），在 src 种一个 NAME
        # 引用即「残接线」。锚自 #436 起改挂 _execute_pipeline 定义行
        #（原锚 run_stage2 存根定义行随墓碑删净消失，#436）。目标取本体
        # 退役守卫的符号面用例：它扫 src 全部 NAME，不依赖本行改动，故红点在
        # retired_symbol_guard 主用例上（同文件扫描）。
        "src/minimax_h3_prompt/graph/pipeline.py",
        "def _execute_pipeline(brief: Brief, config: Config, *, frame_descriptions: list[dict] | None = None) -> tuple[dict, Brief]:",
        "def _revived_roundtable_body():  # 变异：圆桌本体复活（#435）\n    return build_roundtable\n\n\ndef _execute_pipeline(brief: Brief, config: Config, *, frame_descriptions: list[dict] | None = None) -> tuple[dict, Brief]:",
        ("tests/test_retired_symbol_guard.py"
         "::test_no_retired_symbol_outside_tombstone_files",),
        "build_roundtable 在 src 复活仍绿＝退役扫描摆设——圆桌本体删了又长回来"
        "没人拦（#435）",
    ),
    Mutation(
        "roundtable_criteria_exports_regrow",
        # 把圆桌专属导出名加回判据模块：本体退役守卫的导出面断言当场红。
        "src/minimax_h3_prompt/quality_criteria.py",
        "def render_checklist() -> str:",
        "PERSONA_CRITERIA: dict = {}  # 变异：圆桌导出复活（#435）\n\n\ndef render_checklist() -> str:",
        ("tests/test_roundtable_retired_435.py"
         "::test_quality_criteria_roundtable_exports_stay_deleted",),
        "PERSONA_CRITERIA 复活仍绿＝#435 瘦身面没被钉住，死出口悄悄长回来（#435）",
    ),
    Mutation(
        "node_manifest_drops_emitted_node",
        # 清单漏一个真正会发给进度事件的节点名：前端又只剩英文原名（#415 的原始缺陷）。
        "src/minimax_h3_prompt/node_manifest.py",
        '    "asset_write": "素材出词",\n',
        '    "asset_writ": "素材出词",\n',
        ("tests/test_node_manifest.py"
         "::test_every_emitted_progress_node_is_in_the_manifest",),
        "清单漏登记 jobs 真正发出的节点＝进度条又显示英文原名——"
        "「发出节点反查」这条守卫必须咬住（#415）",
    ),
    Mutation(
        "node_manifest_per_segment_flag_off",
        # 带段号节点没标 per_segment：前端不展开模板，进度条显示 ``segment_write-02``。
        "src/minimax_h3_prompt/node_manifest.py",
        '    add(_spec(jobs.SEGMENT_WRITE_NODE, modes_segment, "segment", per_segment=True))\n',
        '    add(_spec(jobs.SEGMENT_WRITE_NODE, modes_segment, "segment", per_segment=False))\n',
        ("tests/test_node_manifest.py"
         "::test_per_segment_nodes_are_flagged_for_template_expansion",),
        "带段号节点漏标 per_segment＝段号模板不展开、进度条又回英文原名（#415）",
    ),
    Mutation(
        "node_manifest_handcopies_asset_modes",
        # 素材链 modes 改回手抄常量：能力表里 ref 的 uses_asset_ledger 一改，清单不跟。
        "src/minimax_h3_prompt/node_manifest.py",
        '    modes_asset = _route_modes(lambda cap: cap.uses_asset_ledger)\n',
        '    modes_asset = ("ref", "director")  # 变异：手抄素材链模式（#461）\n',
        ("tests/test_node_manifest.py"
         "::test_manifest_route_visibility_is_derived_from_route_capability_facts",),
        "素材链模式手抄＝扰动 ref 的素材台账能力后资产节点仍显示 ref（#461）",
    ),
    Mutation(
        "node_manifest_handcopies_frame_modes",
        # 导演台帧词模式改回手抄常量：给 t2v 开 emits_frame_prompts，首帧词节点不跟。
        "src/minimax_h3_prompt/node_manifest.py",
        '    director_modes_frames = _director_modes(lambda cap: cap.emits_frame_prompts)\n',
        '    director_modes_frames = ("i2v", "fl2v")  # 变异：手抄导演台帧模式（#461）\n',
        ("tests/test_node_manifest.py"
         "::test_manifest_director_visibility_is_derived_from_director_capability_facts",),
        "导演台帧模式手抄＝扰动 t2v 的帧词能力后首帧词节点仍不显示 t2v（#461）",
    ),
    Mutation(
        "node_manifest_drops_director_mode_split",
        # 删掉 fl2va_frame_prompts 的导演台模式细分：r2v 节点面板又列出首尾帧提示词
        # （用户 2026-12-19 实跑当场指出「导演台 r2v 要什么首帧词」）。
        "src/minimax_h3_prompt/node_manifest.py",
        '        "fl2va_frame_prompts": director_modes_frames,\n',
        '        "fl2va_frame_prompts": (),  # 变异：不按导演台模式细分（#437 retro）\n',
        ("tests/test_node_manifest.py"
         "::test_r2v_never_lists_frame_prompt_nodes_but_keeps_asset_loop",),
        "导演台模式细分丢失＝r2v 面板重新列出首帧/尾帧词并永远显示未开始（#437 retro）",
    ),
    Mutation(
        "frontend_regrows_handwritten_node_labels",
        # 在前端生产代码里塞回一张「节点代码 → 中文标签」的手抄表：标签双写复活。
        "frontend/src/features/sessions/status.ts",
        "/** 进度阶段 → 给人看的步骤名；未知/缺席返回 null（不猜）。 */",
        "const NODE_LABELS = { producer: '制片' }\n\n"
        "/** 进度阶段 → 给人看的步骤名；未知/缺席返回 null（不猜）。 */",
        ("tests/test_node_manifest.py"
         "::test_frontend_has_no_handwritten_node_label_table",),
        "前端重新手抄节点标签表＝两份真相必然漂移（改词节点显示英文原名的成因）——"
        "「前端零手写节点表」这条守卫必须咬住（#415）",
    ),
    Mutation(
        "progress_event_drops_new_statuses",
        # 闭合集合漏掉 #416 新增的状态：事件面校验会把 skipped 当未知状态拒掉。
        "src/minimax_h3_prompt/workbench_store.py",
        '    "started", "done", "failed", "skipped", "waiting_checkpoint"})',
        '    "started", "done", "failed"})',
        ("tests/test_progress_nodes.py"
         "::test_progress_event_accepts_the_three_new_states",),
        "闭合集合漏掉 skipped/waiting_checkpoint＝发射点报「已跳过/等待检查点」被校验"
        "拒绝、事件静默丢失——「三新状态可写」这条守卫必须咬住（#416）",
    ),
    Mutation(
        "progress_new_job_clears_snapshot",
        # 反方向变异（#437 retro 改写）：续段 job 一开又清零完成态——用户 2026-12-19
        # 实跑 r2v 现场「阶段 1 早就跑完，终审卡上节点进度 1/0 · 0%」就是这条旧口径。
        "src/minimax_h3_prompt/workbench_store.py",
        '        if event.type == "job.started":\n'
        '            for entry in updated:\n'
        '                if entry.get("state") == "waiting_checkpoint":\n'
        '                    entry["state"] = "done"\n'
        '            continue\n',
        '        if event.type == "job.started":\n'
        '            updated = []\n'
        '            result_total = 0\n'
        '            continue\n',
        ("tests/test_progress_nodes.py"
         "::test_new_job_keeps_prior_states_and_latest_state_wins",),
        "续段 job 开跑清零＝跨 job 会话里阶段 1 的完成态被抹成未开始、"
        "节点进度退化成 1/0（#437 retro 用户实跑 r2v 现场）",
    ),
    Mutation(
        "mutation_classify_collection_error_as_killed",
        # 把「非断言失败」的拒判拆掉（#437 retro）：收集/编译失败又会被记成「杀死」，
        # 守不住的变异在报表上仍是绿。
        "scripts/mutation_check.py",
        "        if code in _PYTEST_INVALID_CODES:\n",
        "        if False:  # 变异：收集错误不再判无效（#437 retro）\n",
        ("tests/test_mutation_vitest.py"
         "::test_pytest_collection_error_is_invalid_not_killed",),
        "pytest 收集失败被当杀死＝变异体没跑用例也报绿（#437 retro 复审现场）",
    ),
    Mutation(
        "progress_plan_pins_legacy_chain",
        # 应跑总数钉死在旧链常量上（跨票约束的反例写法）：主流链停在 qc_pre 时
        # 分母会变成 9 而不是本次真正会跑的 7，qC 检查点之后的节点数静默说错。
        "src/minimax_h3_prompt/api/jobs.py",
        "        self._set_run_plan(job_id, chain_names)\n",
        "        self._set_run_plan(job_id, _STAGE1_CHAIN)  # 变异：钉死旧链（#416）\n",
        ("tests/test_progress_nodes.py"
         "::test_mainstream_stage1_reports_index_and_total_from_the_selected_chain",),
        "序号/总数不从本次真正会跑的序列现推＝#418 切「所选链」后分母静默说错数——"
        "「发射点现推」这条守卫必须咬住（#416 跨票约束）",
    ),
    Mutation(
        "asset_payload_taints_node_total",
        # 删掉图外步计数键拒绝：素材循环事件误带 node_total 时折叠层会把它接成
        # 分母，节点百分比随素材件数漂移（第几件只能由台账现算，不进分母 #423）。
        "src/minimax_h3_prompt/workbench_store.py",
        "        if node_code in off_chain_codes:\n"
        "            raise InvalidEventPayload(\n",
        "        if False:  # 变异：放行图外步计数键（#423）\n"
        "            raise InvalidEventPayload(\n",
        ("tests/test_progress_nodes.py"
         "::test_asset_loop_progress_never_enters_the_node_total_denominator",),
        "图外步事件带 node_total 不拒＝分母被素材件数污染——"
        "「素材件数不进节点分母」这条守卫必须咬住（#423）",
    ),
    Mutation(
        "asset_progress_counts_non_pictures",
        # 整档件数改数全部台账行：视频/音频混进总数，界面「共几件」与后端
        # Picture 口径分家（只逐件处理 Picture #130/#423）。
        "frontend/src/features/sessions/progress.ts",
        "  const pictureRefs = refs.filter((ref) => ref.kind === KIND_PICTURE && ref.status !== 'abandoned')",
        "  const pictureRefs = refs.filter((ref) => ref.status !== 'abandoned')  // MUTATED: 数全部行",
        ("src/features/sessions/nodeSteps.spec.ts"
         "::素材循环格带整档件数（台账现算），不进节点分母（#423）",),
        "整档件数混数视频/音频＝「共几件」虚高、与台账 Picture 口径分家（#423）",
        runner="vitest",
    ),
    Mutation(
        "node_steps_skip_director_mode_filter",
        # 把导演台生成模式过滤短路掉：r2v 面板又会列出首帧词/尾帧词（#437 retro）。
        "frontend/src/features/sessions/progress.ts",
        "  if (route === 'director' && directorModes.length > 0) {\n"
        "    return directorModes.includes((directorMode ?? '').toLowerCase())\n"
        "  }\n",
        "  if (false && route === 'director' && directorModes.length > 0) {\n"
        "    return directorModes.includes((directorMode ?? '').toLowerCase())  // MUTATED\n"
        "  }\n",
        ("src/features/sessions/nodeSteps.spec.ts"
         "::r2v 不列首帧词/尾帧词，列 r2v 的素材循环与资产图提示词",),
        "导演台模式过滤被短路＝r2v 面板重现首帧/尾帧词未开始格（#437 retro）",
        runner="vitest",
    ),
    Mutation(
        "node_steps_children_never_inherit",
        # 子项不再继承组合节点终态：面板出现「组合已完成、子项三行未开始」自相矛盾。
        "frontend/src/features/sessions/progress.ts",
        "        const inherited =\n"
        "          own === undefined && (state === 'done' || state === 'skipped') ? state : undefined\n",
        "        const inherited = undefined  // MUTATED: 子项不继承组合终态（#437 retro）\n",
        ("src/features/sessions/nodeSteps.spec.ts"
         "::组合节点已完成而子项无记录时，子项继承已完成而不是未开始",),
        "组合子项不继承终态＝面板父格已完成、子项恒未开始（#437 retro 用户截图现场）",
        runner="vitest",
    ),
    Mutation(
        "node_steps_ignore_suffixed_segment_codes",
        # 带段号模板不按 -NN 快照代码展开：导演台段收尾格整族消失或不显示状态。
        "frontend/src/features/sessions/progress.ts",
        "      if (suffixed.length > 0) {\n",
        "      if (false && suffixed.length > 0) {  // MUTATED: 不展开 -NN 段号（#437 retro）\n",
        ("src/features/sessions/nodeSteps.spec.ts"
         "::带段号模板按快照里实际出现的 -NN 代码逐段展开，未被展开的模板格不画",),
        "段号后缀不匹配快照代码＝director_finalize-01 等格子永远显示未开始（#437 retro）",
        runner="vitest",
    ),
    Mutation(
        "execute_stage1_downgrades_unknown_node",
        # 执行面把链外断点降级成从头跑（协调验收抓到的越权假设③形态）：删掉拒绝，
        # unknown_node 与 no_checkpoint 同路——已完成节点整链重付且无错误留痕。
        "src/minimax_h3_prompt/api/jobs.py",
        "        if planned.reason == step_machine.RESUME_UNKNOWN_NODE:\n"
        "            raise ValueError(\n"
        '                f"阶段 1 断点节点 {last_completed!r} 不在所选链上"\n',
        "        if planned.reason == step_machine.RESUME_UNKNOWN_NODE:\n"
        "            pass  # 变异：链外断点降级从头跑（#418）\n"
        "        if False:\n"
        '            f"阶段 1 断点节点 {last_completed!r} 不在所选链上"\n',
        ("tests/test_chain_cut_rerun_418.py"
         "::test_execute_stage1_refuses_a_checkpoint_outside_the_selected_chain",),
        "链外断点被降级成从头跑＝US10「已完成不重跑」在链外断点处失效、整链重付——"
        "「执行面拒绝」这条守卫必须咬住（#418）",
    ),
    Mutation(
        "wizard_resume_downgrades_unknown_node",
        # 向导把链外断点降级成从头跑（旧形态：打印提示后 _phase1_new）：删掉拒绝抛错，
        # 链外断点与空断点同路，已完成节点被悄悄重付。
        "src/minimax_h3_prompt/ui/wizard.py",
        "        raise ValueError(\n"
        '            f"统一链断点节点 {last_node!r} 不在所选链上"\n',
        "        return _phase1_new(config)  # 变异：链外断点降级从头跑（#418）\n"
        "        raise ValueError(\n"
        '            f"统一链断点节点 {last_node!r} 不在所选链上"\n',
        ("tests/test_chain_cut_rerun_418.py"
         "::test_wizard_resume_refuses_a_checkpoint_outside_the_selected_chain",),
        "向导链外断点被降级成从头跑＝整链重付且只留一句提示——"
        "「向导拒绝」这条守卫必须咬住（#418）",
    ),
    Mutation(
        "frame_anchor_note_reinjects_readings",
        # 开场/桥接两处读图重新注入写段请求（#419 关回写的反面）：读图描述回到
        # 模型载荷，破坏 ADR 0045「读图只供人判」——「两处关闭」这条守卫必须咬住（#419）。
        "src/minimax_h3_prompt/segment_prompts.py",
        '    if is_first:\n'
        '        lines.append("Picture 1 是用户提交的首帧图（图片是唯一事实源）")\n'
        '    else:\n'
        '        lines.append("Picture 1 是上一段剥出的桥接帧（上一段末尾画面），图片是唯一事实源")\n',
        '    descriptions = real_frame_descriptions(state)  # 变异：重注读图（#419）\n'
        '    if is_first and descriptions.get("first"):\n'
        '        lines.append(f"Picture 1 是用户提交的首帧图，它的实际画面（读图结果，**唯一事实源**）：\\n{descriptions[\'first\']}")\n'
        '    elif is_first:\n'
        '        lines.append("Picture 1 是用户提交的首帧图（图片是唯一事实源）")\n'
        '    else:\n'
        '        lines.append("Picture 1 是上一段剥出的桥接帧（上一段末尾画面），图片是唯一事实源")\n',
        ("tests/test_i2va_mainstream_419.py"
         "::test_opening_and_bridge_readings_stay_out_of_segment_requests",),
        "开场首帧读图重注＝读图描述回流写段请求、破坏 ADR 0045 决定 4——"
        "「开场读图关闭」这条守卫必须咬住（#419）",
    ),
    Mutation(
        "dual_frame_variant_inference_restored",
        # 双帧齐备改回从帧存在性反推（#421 收敛的反面）：构造处缺变体不再大声拒，
        # 缺一帧的 FL2VA 会被反推成 I2VA 静默放行、出片才发现（spec #414 US12）。
        "src/minimax_h3_prompt/generation.py",
        '        if variant not in _FRAME_NAMES_BY_VARIANT:\n'
        '            raise ValueError(f"FL2VA 帧包必须带显式变体（I2VA/FL2VA/L2VA 之一）：{self.variant!r}")',
        '        if variant not in _FRAME_NAMES_BY_VARIANT:\n'
        '            variant = _infer_frame_variant(self.first, self.last)  # 变异：反推复活（#421）',
        ("tests/test_fl2va_dual_frame_421.py"
         "::test_fl2va_bundle_without_variant_is_refused_at_construction",),
        "构造处退回反推变体＝缺变体/缺帧被吞成单帧变体静默放行——"
        "「双帧齐备一处显式查」这条守卫必须咬住（#421）",
    ),
    Mutation(
        "final_segment_tail_promise_dropped",
        # 末段尾帧落点承诺消失（#421 关闭面的另一半）：承诺删掉后末段不再声明必须
        # 落到尾帧图，终态无人罩着——关闭读图≠删承诺，两半各钉一条（#421）。
        "src/minimax_h3_prompt/segment_prompts.py",
        "    if is_last:\n",
        "    if False:  # 变异：末段承诺消失（#421）\n",
        ("tests/test_fl2va_dual_frame_421.py"
         "::test_final_segment_promise_survives_without_any_reading",),
        "末段尾帧承诺被删＝视频收尾不再被段计划文本罩着——"
        "「末段落点承诺保留」这条守卫必须咬住（#421）",
    ),
    Mutation(
        "downgrade_matrix_i2va_upgrades_on_extra_frame",
        # 显式 I2VA 因多余尾帧升级成 FL2VA（#421 保全条的反面）：交帧降级矩阵
        # 「显式变体不因多余帧升级」被改一格，纯函数矩阵用例必须当场红（#421）。
        "src/minimax_h3_prompt/ui/wizard.py",
        '    if requested == "I2VA":\n'
        '        return "I2VA" if have_first else "T2VA"',
        '    if requested == "I2VA":\n'
        '        return "FL2VA" if (have_first and have_last) else ("I2VA" if have_first else "T2VA")  # 变异：多余帧升级（#421）',
        ("tests/test_fl2va_dual_frame_421.py::test_downgrade_matrix_is_unchanged",),
        "显式 I2VA 多一帧就升级＝用户选的变体被交帧事实改口——"
        "「交帧降级矩阵原样保留」这条守卫必须咬住（#421）",
    ),
    Mutation(
        "single_frame_merge_replaces_whole_bundle",
        # 单帧合并改双侧（#422）：合并口若把整包新稿原样返回，未点名帧也被新稿换掉
        # ——「另一帧逐字不动」的契约靠引用不换在结构上保证，改成 return fresh 后
        # 两条 `is` 钉（换 first 时 last is 原对象、换 last 时 first is 原对象）当场红（#422）。
        "src/minimax_h3_prompt/generation.py",
        "    return replace(bundle, **{frame_name: getattr(fresh, frame_name)})",
        "    return fresh  # 变异：单帧合并改双侧（#422）",
        ("tests/test_fl2va_single_frame_422.py"
         "::test_merge_replaces_only_first_and_keeps_last_object",
         "tests/test_fl2va_single_frame_422.py"
         "::test_merge_replaces_only_last_and_keeps_first_object"),
        "合并口退回整包替换＝未点名帧被新稿静默换掉——"
        "「另一帧引用不换」这条守卫必须咬住（#422）",
    ),
    Mutation(
        "single_frame_redo_decide_bypassed",
        # 决议侧单帧拦截摘除（#422）：holder 不再把单帧目标交出去，续段执行侧读到
        # 空档位——「尾帧重出只重一帧」的真实路径端到端用例当场红（首帧文件被换
        # 或逐镜请求增量），钉的正是中间这根线不断（#422）。
        "src/minimax_h3_prompt/api/jobs.py",
        '                            holder["mainstream_frame_redo"] = next(iter(redo_targets))',
        '                            holder["mainstream_frame_redo"] = ""  # 变异：决议侧单帧拦截摘除（#422）',
        ("tests/test_fl2va_single_frame_redo_422.py"
         "::test_prompt_review_single_frame_redo_replaces_only_last_frame",),
        "决议侧单帧档位被吞＝续段无从分流单帧重出——"
        "「单帧经 holder 交续段」这条守卫必须咬住（#422）",
    ),
    Mutation(
        "frame_redo_round_revisions_not_injected",
        # 单帧重出分支不把本轮修订写进帧节点入参（#454 修复前形态）：真实验收
        # 「首帧重出：…」revise 后根帧词与上一轮逐字节相同，帧节点请求里没有
        # 用户意见——真实触发语句回归用例在请求断言处当场红。
        "src/minimax_h3_prompt/api/jobs.py",
        "            for revision in (revisions or []):\n"
        "                revision_text = str(revision.get(\"text\") or \"\").strip()\n"
        "                if not revision_text:\n"
        "                    continue\n"
        "                round_revisions.append(record_user_revision(\n"
        "                    frame_state,\n"
        "                    layer=str(revision.get(\"layer\") or LAYER_FRAME),\n"
        "                    text=revision_text))\n",
        "            for revision in ():  # 变异：本轮修订不进帧节点（#454）\n"
        "                revision_text = str(revision.get(\"text\") or \"\").strip()\n"
        "                if not revision_text:\n"
        "                    continue\n"
        "                round_revisions.append(record_user_revision(\n"
        "                    frame_state,\n"
        "                    layer=str(revision.get(\"layer\") or LAYER_FRAME),\n"
        "                    text=revision_text))\n",
        ("tests/test_single_frame_redo_feedback_454.py"
         "::test_first_frame_redo_feedback_reaches_frame_node_request",),
        "本轮修订不进帧节点＝单帧重出请求里没有用户修改意见、根帧词原地重掷——"
        "「单帧重出反馈必达帧节点」这条守卫必须咬住（#454）",
    ),
    Mutation(
        "root_frame_redo_frames_reads_placeholder",
        # 导演台 i2v 根帧词矩阵在九行表里是显式声明；摘成空表等价于照 T2VA 占位变体
        # 判，终审卡的「首帧重出」入口整条被拒——真实路径用例当场红（#452 / #456）。
        "src/minimax_h3_prompt/route_capabilities.py",
        '        root_frame_redo_frames=("first",), shot_prompt_frame_variant="",\n',
        '        root_frame_redo_frames=(), shot_prompt_frame_variant="",  '
        "# 变异：丢掉导演台 i2v 根首帧（#452）\n",
        ("tests/test_root_frame_prompt_revision_452.py"
         "::test_director_fl2v_tailframe_redo_replaces_only_last_root_prompt",
         "tests/test_root_frame_prompt_revision_452.py"
         "::test_director_i2v_firstframe_redo_replaces_only_root_first_prompt",),
        "根帧词矩阵丢掉导演台 i2v 的根首帧（等价于照占位变体判）＝i2v 改词入口被拒——"
        "「导演台根帧词按路线可用帧放行」这条守卫必须咬住（#452）",
    ),
    Mutation(
        "frame_redo_gate_ignores_route_frames",
        # 决议门不查路线放行帧：i2v 写「尾帧重出」被放行，单帧变体没有尾帧根词，
        # 异步 job 才炸成一轮失败而不是在决议入口 422——拒绝用例当场红（#452）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                            unsupported = sorted(redo_targets - set(allowed_redo))",
        "                            unsupported = []  # 变异：不查路线可用帧（#452）",
        ("tests/test_root_frame_prompt_revision_452.py"
         "::test_director_i2v_rejects_tailframe_redo_and_keeps_card_pending",),
        "决议入口不拒本路线没有的帧＝i2v 写尾帧重出也能发出去，失败时卡已离开"
        "待办——「单帧变体只认自己那一帧」这条守卫必须咬住（#452）",
    ),
    Mutation(
        "single_frame_merge_only_fl2va",
        # 合并口退回只认 FL2VA：i2v 的根首帧词与 base L2VA 的根尾帧词重出在收尾
        # 合并时炸 ValueError，原词不落盘且卡不重挂——I2VA 合并用例当场红（#452）。
        "src/minimax_h3_prompt/generation.py",
        "    if variant not in _FRAME_NAMES_BY_VARIANT:\n"
        "        raise ValueError(\n"
        "            f\"单帧定向重出只对帧变体会话开放，收到变体 {bundle.variant!r}\")",
        "    if variant != \"FL2VA\":  # 变异：只认双帧变体（#452）\n"
        "        raise ValueError(\n"
        "            f\"单帧定向重出只对帧变体会话开放，收到变体 {bundle.variant!r}\")",
        ("tests/test_fl2va_single_frame_422.py"
         "::test_merge_i2va_replaces_first_and_refuses_last",
         "tests/test_root_frame_prompt_revision_452.py"
         "::test_director_i2v_firstframe_redo_replaces_only_root_first_prompt",),
        "合并口退回只认 FL2VA＝i2v 根首帧词与 L2VA 根尾帧词重出无法落盘——"
        "「单帧变体只认自己那一帧语义」这条守卫必须咬住（#452）",
    ),
    Mutation(
        "frontend_tailframe_revision_layer_story",
        # 段尾帧词修订层写死成故事层：服务端只收 ``layer=frame``，提交会被判非法——
        # 尾帧词卡载荷用例当场红（#452）。
        "frontend/src/features/sessions/reviewLayers.ts",
        "export const TAILFRAME_REVISION_LAYER = REVIEW_LAYERS[0].internal",
        "export const TAILFRAME_REVISION_LAYER = 'story'  // 变异：发错修订层（#452）",
        ("src/features/sessions/DirectorTailframeReviewCard.spec.ts"
         "::修改意见按画面级提交：layer=frame + 原文",),
        "尾帧词卡修订层写成 story＝服务端只收 frame 会拒掉用户每次提交——"
        "「尾帧词修订按画面级提交」这条守卫必须咬住（#452）",
        runner="vitest",
    ),
    Mutation(
        "frontend_frame_redo_hint_ignores_capability_frames",
        # 终审卡忽略端点描述符里的可用帧：根帧重出提示整条失效，即使描述符下发
        # 首尾两帧也不显示——路线分流用例当场红（#452/#463）。
        "frontend/src/features/sessions/MainstreamPromptReviewCard.vue",
        "  const frames = props.capability?.root_frame_redo_frames ?? []",
        "  const frames: string[] = []  // 变异：无视描述符可用帧（#463）",
        ("src/features/sessions/MainstreamReviewCards.spec.ts"
         "::根帧词重出说明按路线可用帧分流（#452）",),
        "终审卡不看描述符可用帧＝导演台 i2v/fl2v 看不到根帧词重出入口说明——"
        "「根帧词重出提示按路线可用帧分流」这条守卫必须咬住（#452/#463）",
        runner="vitest",
    ),
    Mutation(
        "frontend_tailframe_pending_hint_generic",
        # 待办行去掉段号：多条尾帧词审批同时挂着时看不出停在哪一段——进度文案
        # 用例当场红（#452）。
        "frontend/src/features/sessions/progress.ts",
        "      item.segment_index ? `审批第 ${item.segment_index} 段段尾帧词` : '审批段尾帧词',",
        "      '审批段尾帧词',  // 变异：不点名段号（#452）",
        ("src/features/sessions/progress.spec.ts"
         "::尾帧词审批待办点名段号并指向审查与待办分区",),
        "尾帧词待办行不点名段号＝用户不知道先处理哪一段的批准门——"
        "「待办文案点名段号」这条守卫必须咬住（#452）",
        runner="vitest",
    ),
    Mutation(
        "verify_helper_tailframe_review_selector_dropped",
        # 从 helper 审查卡表删掉尾帧词卡：真实验收 review 点不到该卡，只能退回生产
        # API——五张现行审查卡守卫当场红（#452）。
        ".cursor/skills/verify-workbench/scripts/wb_verify.py",
        "    \"director_tailframe_review\": {\n"
        "        \"section\": \"section[data-director-tailframe-review]\",\n"
        "        \"approve_button\": \"通过\",\n"
        "        \"textarea\": \"#tailframe-revision-text\",\n"
        "        \"revise_submit\": \"提交意见并重出本段\",\n"
        "    },\n",
        "    # 变异：删掉尾帧词审批卡选择器（#452）\n",
        ("tests/test_verify_workbench_helper.py"
         "::test_review_selectors_cover_the_five_live_review_cards",),
        "helper 审查卡表缺尾帧词卡＝真实验收点不到 DirectorTailframeReviewCard——"
        "「helper 选择器覆盖五张现行审查卡」这条守卫必须咬住（#452）",
    ),
    Mutation(
        "verify_workbench_docs_restore_tailframe_no_card",
        # fl2v 配方把尾帧词卡写回「前端无卡」＝用户以为界面缺卡只能生产 API——
        # #452 配方/手册现状守卫当场红。
        ".cursor/skills/verify-workbench/features/director-fl2v.md",
        "- `DT-5` 段尾帧词审批 `director_tailframe_review`（界面卡「第 N 段的段尾帧词」"
        "`section[data-director-tailframe-review]`；approve / revise，revise 只收 `layer=frame`）。",
        "- `DT-5` 段尾帧词审批 `director_tailframe_review`（前端无卡，用生产 API 决议）。",
        ("tests/test_verify_workbench_helper.py"
         "::test_verify_workbench_docs_state_tailframe_card_and_root_frame_redo_live",),
        "配方回退「尾帧词前端无卡」＝验收按生产 API 绕开界面卡、漏验新卡——"
        "「现行手册/配方口径与 #452 交付一致」这条守卫必须咬住（#452）",
    ),
    Mutation(
        "verify_workbench_docs_restore_root_frame_no_entry",
        # 手册把整片根帧词写回「无改词入口」＝用户不知道终审卡已有单帧重出入口——
        # #452 配方/手册现状守卫当场红。
        "docs/agents/workbench.md",
        "**有单帧重出/改词入口**（#452）",
        "**无改词/重出入口**（#452）",
        ("tests/test_verify_workbench_helper.py"
         "::test_verify_workbench_docs_state_tailframe_card_and_root_frame_redo_live",),
        "手册回退「根帧词无改词入口」＝根帧词改词入口交付又被文档说成缺口——"
        "「现行手册/配方口径与 #452 交付一致」这条守卫必须咬住（#452）",
    ),
    # ------------------------------------------------------------------
    # #450 镜头表审普通 revise：只改 shot-table.md、复算 PRE、仍挂镜头表审。
    # ------------------------------------------------------------------
    Mutation(
        "shot_review_revise_falls_into_prompt_branch",
        # 把分流旗标写死 false：镜头审普通 revise 落回旧 else（重写逐镜词、直接
        # 挂终审卡）——三条真实路径用例当场红（逐镜词提前出现、停在终审卡）。
        "src/minimax_h3_prompt/api/jobs.py",
        "        shot_table_revise = bool(",
        "        shot_table_revise = False and bool(  # 变异：新分流旗标旁路（#450）",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_revise_rewrites_shot_table_only_and_stays",
         "tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_revise_recomputes_pre_qc_and_blocks_approve",
         "tests/test_mainstream_qc_checkpoints_407.py"
         "::test_fake_shot_review_revise_rewrites_shot_table_and_stays"),
        "分流旗标旁路＝镜头表审 revise 又走逐镜写词并提前挂终审卡——"
        "「只改镜头表且仍挂回本卡」这条守卫必须咬住（#450）",
    ),
    Mutation(
        "shot_table_splice_replaces_whole_table",
        # 单镜拼接改为整表只剩新条目：未点名镜被静默删掉/改写，真实路径用例
        # 断言「第 1 镜逐字不变」与第 2 镜在表必红。
        "src/minimax_h3_prompt/graph/nodes.py",
        "    return raw_table[:start] + block + trailing + raw_table[end:]",
        "    return block  # 变异：单镜拼接丢其余镜（#450）",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_revise_rewrites_shot_table_only_and_stays",),
        "单镜拼接不保留其余镜＝一次 revise 抹掉整张镜头表——"
        "「未点名镜逐字节不变」这条守卫必须咬住（#450）",
    ),
    Mutation(
        "shot_review_revise_skips_pre_qc_recompute",
        # 重算 PRE 改为沿用旧报告：修订把镜头改成无动作词，approve 不被
        # 422 qc_blocked 拦下——「复算 PRE 一门」这条守卫必须咬住（#450）。
        "src/minimax_h3_prompt/api/jobs.py",
        '    reports["pre"] = evaluate_pre(table_text).to_dict()',
        '    reports["pre"] = dict(reports.get("pre") or {})  # 变异：沿用旧 PRE（#450）',
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_shot_review_revise_recomputes_pre_qc_and_blocks_approve",),
        "不重算 PRE＝修订后阻断项仍显示旧报告的通过，approve 被放行——"
        "「重算 PRE 门」这条守卫必须咬住（#450）",
    ),
    Mutation(
        "fake_stage1_approve_overwrites_revised_shot_table",
        # 桩管线批准写词时丢掉 shot_table_override：stage1_state 按第 1 稿重出，
        # 用户刚改的镜头表被静默覆盖——桩端到端用例断言两表相等必红。
        "src/minimax_h3_prompt/api/jobs.py",
        '            shot_table_override=str(previous.get("shot_table") or ""))',
        '            shot_table_override="")  # 变异：桩批准丢修订镜头表（#450）',
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_fake_shot_review_revise_rewrites_shot_table_and_stays",),
        "桩批准丢修订镜头表＝通过后写词读回旧表，修订白改——"
        "「修订后的镜头表带进写词」这条守卫必须咬住（#450）",
    ),
    Mutation(
        "frontend_shot_review_revise_copy_stale",
        # 卡片文案退回「只重写被点名的镜」式含糊说法：前端行为用例断言新文案
        # 关键句（只改镜头表条目、仍停在这张卡）当场红。
        "frontend/src/features/sessions/MainstreamShotReviewCard.vue",
        "系统只重写被点名镜的镜头表条目并重算预检，仍停在这张卡，直到你通过。",
        "系统只重写被点名的镜，提交后直接进入终审。",
        ("src/features/sessions/MainstreamReviewCards.spec.ts"
         "::卡面文案讲清 revise 只改镜头表并留在本卡，按钮标明重写镜头表条目",),
        "卡面文案说不清 revise 只改镜头表＝用户误以为提交意见即写好逐镜词——"
        "「卡片文案与实际语义一致」这条守卫必须咬住（#450）",
        runner="vitest",
    ),
    # ------------------------------------------------------------------
    # #435 收口：旧链整链/选链开关/旧状态镜像键/旧角色与配置/前端旧链展示面
    # 退役守卫的专属变异——每条只打新守卫对应的一条断言，复活形态必须当场红。
    # ------------------------------------------------------------------
    Mutation(
        "legacy_chain_symbol_regrows",
        # 旧链常量复活：退役守卫的「旧链符号缺席」断言当场红。
        "src/minimax_h3_prompt/graph/pipeline.py",
        "def build_pipeline_graph(model, brief: Brief, config: Config, *, stage: int = 0,",
        "_STAGE1_CHAIN = list(_MAIN_STREAM_STAGE1_CHAIN)  # 变异：旧链常量复活（#435）\n\n\n"
        "def build_pipeline_graph(model, brief: Brief, config: Config, *, stage: int = 0,",
        ("tests/test_legacy_chain_retired_435.py"
         "::test_old_chain_symbols_stay_deleted",),
        "旧链常量回流＝两链并存局面重新长出——「旧链符号缺席」守卫必须咬住（#435）",
    ),
    Mutation(
        "pipeline_switch_field_regrows",
        # 旧开关字段加回创建表单：字段缺席断言当场红。
        "src/minimax_h3_prompt/api/routes/sessions.py",
        "    director_continuity_mode: str | None = None\n",
        "    director_continuity_mode: str | None = None\n"
        "    pipeline: str = ''  # 变异：旧选链开关字段复活（#435）\n",
        ("tests/test_legacy_chain_retired_435.py"
         "::test_legacy_pipeline_switch_is_gone",),
        "旧 pipeline 字段回流＝创建契约重新承认选链开关——「旧开关已删」守卫必须咬住（#435）",
    ),
    Mutation(
        "mainstream_shot_table_regrows",
        # 旧镜像键加回状态 schema：单键断言当场红。
        "src/minimax_h3_prompt/graph/state.py",
        "    shot_table: str  # 分镜\n",
        "    shot_table: str  # 分镜\n"
        "    mainstream_shot_table: str  # 变异：旧镜像状态键复活（#435）\n",
        ("tests/test_legacy_chain_retired_435.py"
         "::test_snapshot_state_keys_have_no_legacy_mirror",),
        "mainstream_shot_table 回流＝同一镜头表重新长出两个快照键——"
        "「单键口径」守卫必须咬住（#435）",
    ),
    Mutation(
        "retired_chain_role_regrows",
        # 已删独立声音角色回流装配清单：退役角色与提示词归属断言当场红。
        "src/minimax_h3_prompt/agents/__init__.py",
        '    "storyboard",\n',
        '    "storyboard",\n'
        '    "sound_designer",  # 变异：已删角色回流装配（#435）\n',
        ("tests/test_legacy_chain_retired_435.py"
         "::test_prompt_roster_has_no_retired_roles_or_orphans",),
        "退役角色回流＝旧链声音步角色白构建、提示词面缺口回流——"
        "「提示词消费面零孤儿」守卫必须咬住（#435）",
    ),
    Mutation(
        "roundtable_pipeline_config_key_regrows",
        # 旧圆桌配置键加回已知 schema：配置面断言当场红。
        "src/minimax_h3_prompt/config.py",
        '        "output_path", "save_stages", "stages_path",\n',
        '        "output_path", "save_stages", "stages_path",\n'
        '        "roundtable_max_rounds",  # 变异：旧圆桌配置键回流（#435）\n',
        ("tests/test_legacy_chain_retired_435.py"
         "::test_pipeline_config_has_no_roundtable_key",),
        "旧圆桌配置键回流＝配置 schema 重新承认死键——"
        "「配置面零旧圆桌键」守卫必须咬住（#435）",
    ),
    Mutation(
        "shipped_config_roundtable_key_regrows",
        # 出货 agent.yaml 写回旧圆桌死键：导入期 Config 构造即 ConfigError，
        # 出货配置漂移守卫（test_shipped_config_passes_validation）必须当场红。
        "config/agent.yaml",
        "  max_clarification_rounds: 3  # 起步前置澄清最多问几个问题（0 = 关闭澄清）\n",
        "  max_clarification_rounds: 3  # 起步前置澄清最多问几个问题（0 = 关闭澄清）\n"
        "  roundtable_max_rounds: 2   # 变异：旧圆桌配置键回流出货配置（2026-12-16）\n",
        # 不投 test_shipped_config_passes_validation：坏配置在 import 期就让
        # pytest 收集失败（退出码 4），变异检查判「无效」；改由静态读 yaml 文本
        # 的守卫断言报红，才是真正的「杀死」。
        ("tests/test_legacy_chain_retired_435.py"
         "::test_shipped_config_has_no_roundtable_key",),
        "出货 config 留旧圆桌死键＝start_web 启动 import 期就 ConfigError、"
        "工作台打不开（2026-12-16 实测）——出货配置漂移守卫必须咬住",
    ),
    Mutation(
        "legacy_frontend_chain_label_regrows",
        # 前端生产代码重新认旧链链名：前端旧链展示面扫描当场红。
        "frontend/src/features/sessions/progress.ts",
        "    if (node.chain !== 'stage1_mainstream') {\n",
        "    if (node.chain !== 'stage1_mainstream' && node.chain !== 'stage1_legacy') {  # 变异：旧链名回流（#435）\n",
        ("tests/test_legacy_chain_retired_435.py"
         "::test_frontend_production_has_no_legacy_chain_surface",),
        "前端重新认 stage1_legacy＝旧链专属步骤带/标签面回流——"
        "「前端零旧链展示面」守卫必须咬住（#435）",
    ),
    # ------------------------------------------------------------------
    # #436 收口 B：阶段二墓碑删净与向导文案退役守卫的专属变异——每条只打
    # test_tombstone_retired_436.py 对应的一条断言，复活形态必须当场红。
    # ------------------------------------------------------------------
    Mutation(
        "stage2_tombstone_stub_regrows",
        # 整片出口存根复活：在 unified 链工厂前种一个同名存根定义——
        # 「run_stage2 缺席」属性断言 + NAME 面扫描当场红。
        "src/minimax_h3_prompt/graph/pipeline.py",
        "def _execute_pipeline(brief: Brief, config: Config, *, frame_descriptions: list[dict] | None = None) -> tuple[dict, Brief]:",
        "def run_stage2(state: dict, brief: Brief, config: Config, **kwargs):  # 变异：存根复活（#436）\n    return state, ''\n\n\ndef _execute_pipeline(brief: Brief, config: Config, *, frame_descriptions: list[dict] | None = None) -> tuple[dict, Brief]:",
        ("tests/test_tombstone_retired_436.py"
         "::test_stage2_tombstone_symbols_stay_deleted",),
        "run_stage2 存根复活仍绿＝#436 墓碑删净面没被钉住，影子管线可悄悄接回（#436）",
    ),
    Mutation(
        "wizard_banned_stage_word_regrows",
        # 向导可见面回流阶段笼统字样：把收帧横幅改回 [阶段 2]——
        # STRING 面扫描当场红。
        "src/minimax_h3_prompt/ui/wizard.py",
        'print("\\n[收帧] 请提交生成好的关键帧图片（回车=跳过该项）。")',
        'print("\\n[阶段 2] 请提交生成好的关键帧图片（回车=跳过该项）。")  # 变异：阶段字样回流（#436）',
        ("tests/test_tombstone_retired_436.py"
         "::test_wizard_visible_strings_have_no_banned_words",),
        "向导字符串面回流「阶段 2」仍绿＝#436 文案同步面没被钉住，统一链口径可悄悄退回旧两阶段叙事（#436）",
    ),
    Mutation(
        "finalize_label_regrows",
        # 已删 finalize 节点标签回流展示表：NODE_LABELS 断言当场红。
        "src/minimax_h3_prompt/ui/wizard_display.py",
        '    "qc_sequence": "QC 序列检",\n',
        '    "qc_sequence": "QC 序列检",\n    "finalize": "终检收尾",  # 变异：已删标签回流（#436）\n',
        ("tests/test_tombstone_retired_436.py"
         "::test_node_labels_have_no_retired_entries",),
        "finalize 标签回流仍绿＝#436 死标签摘除面没被钉住，已删环节重新长出可达显示口（#436）",
    ),
    Mutation(
        "retired_whole_film_artifact_regrows_as_producer",
        # 退役整片产物复活为生产者：在唯一带注释的登记调用后
        # 追加一行退役整片登记——AST 生产者扫描认调用节点当场红（#437）。
        "src/minimax_h3_prompt/api/jobs.py",
        "        # ③ 刷新产物登记（强制重打包的包要能被列表读到，与续跑打包同一口径）。\n"
        "        self.store.register_artifact(\n"
        "            session_id, ARTIFACT_DIRECTOR_PACK, job_id=job_id)\n",
        "        # ③ 刷新产物登记（强制重打包的包要能被列表读到，与续跑打包同一口径）。\n"
        "        self.store.register_artifact(\n"
        "            session_id, ARTIFACT_DIRECTOR_PACK, job_id=job_id)\n"
        "        self.store.register_artifact(session_id, ARTIFACT_VIDEO_PROMPT, job_id=job_id)  # 变异：退役整片登记复活（#437）\n",
        ("tests/test_tombstone_retired_436.py"
         "::test_retired_artifact_constants_have_no_current_producer",),
        "退役整片常量被重新登记仍绿＝#437「三常量无当前生产者」面没被钉住，"
        "已删整片出口可悄悄接回生产面（#437）",
    ),
    # --- base I2VA 逐镜首帧词与帧锚行归一化（2026-12-16 验收缺陷修复） ---
    Mutation(
        "i2va_anchor_not_injected",
        # 归一器不给 I2VA 注入官方首行：模型自写锚行被剥后整篇没有对齐行，
        # 逐镜词丢失首帧参考承诺——注入面守卫必须红。
        "src/minimax_h3_prompt/shot_frame_anchor.py",
        "        return f\"{I2VA_SHOT_ANCHOR}\\n\\n{body}\" if body else I2VA_SHOT_ANCHOR\n",
        "        return body  # 变异：I2VA 不注入官方锚行（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_i2va_anchor_is_injected_once_and_meta_lines_are_stripped",),
        "I2VA 不注入锚行＝归一器清掉模型自写后没人补官方首行，逐镜词变成 T2VA 形态（2026-12-16）",
    ),
    Mutation(
        "t2va_anchor_strip_skipped",
        # T2VA 归一直接返回原文：模型误写的对齐行留在词里，无参考帧却写锚定承诺。
        "src/minimax_h3_prompt/shot_frame_anchor.py",
        "    if normalized == \"T2VA\":\n"
        "        return _clean_body(text)\n",
        "    if normalized == \"T2VA\":\n"
        "        return text  # 变异：T2VA 不剥锚行（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_t2va_strips_every_align_line_and_i2va_meta",),
        "T2VA 不剥锚行＝无参考帧的词仍带对齐指令，QC 与归一器口径分叉（2026-12-16）",
    ),
    Mutation(
        "i2va_wrong_shot_number_not_flagged",
        # 错镜号不判错：真实会话 shot-09 的 from [Shot 9] 放进逐镜词也会放行。
        "src/minimax_h3_prompt/shot_frame_anchor.py",
        "            if match and int(match.group(1)) != 1:\n",
        "            if False:  # 变异：错镜号不报（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_anchor_issue_checker_reds_on_each_forbidden_shape",),
        "错镜号不报＝逐镜词每镜都从 0s 起，from [Shot N] N≠1 指到不存在的镜头却过门（2026-12-16）",
    ),
    Mutation(
        "qc_frame_anchor_check_skipped",
        # QC POST 不传 frame_variant 时整段锚行检查被跳过：缺锚/重复/自述都能过门。
        "src/minimax_h3_prompt/qc_gates.py",
        "        if frame_variant:\n"
        "            from .shot_frame_anchor import shot_frame_anchor_issues\n",
        "        if False:  # 变异：QC 锚行检查旁路（2026-12-16）\n"
        "            from .shot_frame_anchor import shot_frame_anchor_issues\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_evaluate_post_frame_variant_blocks_bad_anchor_with_blocking_code",),
        "QC 锚行检查旁路＝真实会话的错镜号/无锚/T2VA 自述形态都能通过终审（2026-12-16）",
    ),
    Mutation(
        "shot_first_frame_failure_drops_shot_number",
        # 并发生成失败不点名镜号，用户无法定位重试。
        "src/minimax_h3_prompt/graph/nodes.py",
        "            raise ValueError(\n"
        "                f\"第 {shot_number} 镜首帧提示词生成失败：{exc}\") from exc\n",
        "            raise ValueError(\n"
        "                f\"首帧提示词生成失败：{exc}\") from exc  # 变异：不点名镜号（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_i2va_frame_node_failure_names_the_shot_number",),
        "生成失败不点名镜号＝并发下坏的是哪一镜说不清，用户无从定位重试（2026-12-16）",
    ),
    Mutation(
        "shot_first_frame_filename_pattern_broken",
        # 产物登记正则坏一字：shots/firstframe-NN.md 落盘了但清单认不出 kind。
        "src/minimax_h3_prompt/workbench_store.py",
        "_SHOT_FIRST_FRAME_PROMPT_FILENAME = r\"firstframe-\\d{2}\\.md\"\n",
        "_SHOT_FIRST_FRAME_PROMPT_FILENAME = r\"firstframeX-\\d{2}\\.md\"  # 变异：模式坏一字（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_fake_i2va_first_frame_per_shot_to_anchor_post_and_targeted_redo",),
        "逐镜首帧文件名模式坏一字＝产物清单里没有刚落的首帧词，前端镜头表分区看不到（2026-12-16）",
    ),
    Mutation(
        "shot_first_frame_redo_rewrites_wrong_target",
        # 单镜首帧重出改错目标镜（改到非点名镜、目标不动）：E2E 双侧断言必红。
        "src/minimax_h3_prompt/api/fake_pipeline.py",
        "        if not isinstance(entry, dict) or int(entry.get(\"number\") or 0) != wanted:\n",
        "        if not isinstance(entry, dict) or int(entry.get(\"number\") or 0) == wanted:  # 变异：目标镜外改词（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_fake_i2va_first_frame_per_shot_to_anchor_post_and_targeted_redo",),
        "逐镜首帧重出改错目标镜＝点名第 2 镜却改到第 1 镜/第 2 镜不变，用户会拿旧首帧图（2026-12-16）",
    ),
    Mutation(
        "shot_first_frame_state_not_persisted",
        # 新键不进续跑白名单：中断续跑后逐镜写词请求静默缺本镜首帧词。
        "src/minimax_h3_prompt/session_store.py",
        "    \"shot_first_frame_bundles\",\n",
        "    # 变异：逐镜首帧词不进续跑白名单（2026-12-16）\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_new_state_key_is_declared_and_persisted_and_route_gate_is_narrow",),
        "逐镜首帧词不进持久化白名单＝续跑后请求静默缺本镜首帧词，模型只能猜锚行（2026-12-16）",
    ),
    Mutation(
        "per_shot_first_frame_route_admits_ref",
        # 路线门漏排 ref：ref I2VA 也被认为产逐镜首帧词，返工入口放行后找不到目标镜。
        "src/minimax_h3_prompt/route_capabilities.py",
        "    emits_per_shot = (\n"
        "        not is_ref\n"
        "        and not is_director\n"
        "        and str(variant or \"\").upper() == \"I2VA\"\n"
        "    )\n",
        "    emits_per_shot = (\n"
        "        not is_director  # 变异：漏排 ref（2026-12-16）\n"
        "        and str(variant or \"\").upper() == \"I2VA\"\n"
        "    )\n",
        ("tests/test_i2va_per_shot_firstframe.py"
         "::test_new_state_key_is_declared_and_persisted_and_route_gate_is_narrow",),
        "路线门漏排 ref＝多参 I2VA 会话被当成产逐镜首帧词，返工入口与产物面口径分叉（2026-12-16）",
    ),
    Mutation(
        "r2v_brief_uses_refs_hidden",
        # r2v 摘出 brief_uses_refs：生产人/设计师看不到上传素材语义名，阶段 1 自造
        # 另一套资产名，素材循环按名字取词 AssetPromptMissing（2026-12-17 实跑）。
        "src/minimax_h3_prompt/route_capabilities.py",
        "        uses_refs=True, min_refs=0,\n",
        "        uses_refs=False, min_refs=0,  "
        "# 变异：导演台 r2v 参考素材对阶段 1 不可见（2026-12-17）\n",
        ("tests/test_director_prompts.py"
         "::test_r2v_uploaded_semantic_names_reach_stage1_prompts",),
        "导演台 r2v 参考素材对阶段 1 不可见＝设计师自造资产名、素材循环 AssetPromptMissing——"
        "「上传语义名要进制作人/设计师请求」这条守卫必须咬住（2026-12-17）",
    ),
    Mutation(
        "shot_markers_inline_mentions_counted",
        # 去掉行首前缀过滤：正文里提到的 `[Shot 1]` 也当块首，第 1 镜被算两次、
        # 生产侧也会把表格正文切成两段（2026-12-17 director-r2v 实跑）。
        "src/minimax_h3_prompt/text_patterns.py",
        "        if not _SHOT_LINE_PREFIX_RE.match(prefix):\n"
        "            continue\n",
        "        pass  # 变异：正文内联 [Shot N] 也当块首（2026-12-17）\n",
        ("tests/test_qc_gates_407.py"
         "::test_pre_ignores_inline_shot_tag_mentions_in_body_text",),
        "正文内联 [Shot 1] 被当成第二个镜头块＝QC PRE 误报镜号出现两次、生产侧也切错——"
        "「只有行首标记才是镜头块」这条守卫必须咬住（2026-12-17）",
    ),
    Mutation(
        "single_regen_manifest_anchor_off",
        # 单条重出请求丢掉【资产清单】锚（2026-12-17 r2v 实跑）：模型按设计正文裸名
        # 回复，`names != [only]` 严格相等校验炸穿阶段 1，重试每次同红。
        "src/minimax_h3_prompt/graph/nodes.py",
        "    elif only:\n",
        "    elif False:  # 变异：单条重出不带清单锚（2026-12-17）\n",
        ("tests/test_asset_manifests.py"
         "::test_single_regeneration_puts_the_manifest_anchor_in_the_request",),
        "单条重出不带清单锚＝模型从设计正文猜名字（清单名带「道具·」前缀时回裸名），"
        "严格相等校验重试永红——「名字逐字照抄」锚必须咬住（2026-12-17）",
    ),
    Mutation(
        "frontend_shot_first_frame_kind_not_grouped",
        # 前端分组表漏登记新 kind：逐镜首帧词整件从产物分区消失（artifactGroup 返回 null）。
        "frontend/src/features/sessions/artifactKinds.ts",
        "const SHOTS_KINDS = new Set(['per_shot_prompt', 'shot_first_frame_prompt'])",
        "const SHOTS_KINDS = new Set(['per_shot_prompt'])",
        ("src/features/sessions/ArtifactsTab.spec.ts"
         "::shot_first_frame_prompt 也在镜头表分区显示，不与逐镜词互相冒充",),
        "逐镜首帧词 kind 不在镜头表分区＝用户看不到每镜首帧生图词，产物分区守卫必须咬住（2026-12-16）",
        runner="vitest",
    ),
    Mutation(
        "validator_only_line_start_shot_markers_counted",
        # 段提示词验证器套用镜头表的行首过滤＝官方同句内联的 [Shot 2] 不被数成块。
        "src/minimax_h3_prompt/tools/h3_validator.py",
        "    shot_nums = {int(m.group(1)) for m in _SHOT_RE.finditer(text)}\n",
        "    shot_nums = {int(m.group(1)) for m in _SHOT_RE.finditer(text) "
        "if m.start() == 0 or text[m.start() - 1] == \"\\n\"}  "
        "# 变异：只认行首块首（2026-12-17）\n",
        ("tests/test_h3_validator.py",),
        "段提示词同句内联 [Shot N] 被行首过滤漏数＝MULTI_SHOT_SEGMENT 误放——"
        "「官方段提示词里凡 [Shot N] 都是结构标记」这条守卫必须咬住（2026-12-17）",
    ),
    Mutation(
        "legacy_wizard_retirement_notice_off",
        # 旧终端向导的退役提示被摘掉＝向导重新冒充现行入口（#447）。
        "src/minimax_h3_prompt/main.py",
        "    _print_retirement_notice()\n"
        "\n"
        '    if args.command == "create-video":',
        "    pass  # 变异：退役提示不打了（#447）\n"
        "\n"
        '    if args.command == "create-video":',
        ("tests/test_legacy_wizard_retirement_447.py"
         "::test_brief_dry_run_prints_retirement_notice_and_keeps_semantics",
         "tests/test_legacy_wizard_retirement_447.py"
         "::test_no_args_wizard_entry_prints_notice_before_handoff",
         "tests/test_legacy_wizard_retirement_447.py"
         "::test_subcommand_entry_prints_notice_and_keeps_semantics",
         "tests/test_legacy_wizard_retirement_447.py"
         "::test_machine_readable_json_stdout_stays_clean_with_notice_on_stderr"),
        "退役提示被删除＝旧终端向导启动面不再说破「只作历史、现行入口是工作台」、"
        "重新冒充现行流程——「启动时输出退役提示」这条守卫必须咬住（#447）",
    ),
    Mutation(
        "verify_helper_evidence_stem_overwrites_previous_round",
        # 同名证据不换轮次后缀＝同一审查卡第二轮覆盖第一轮 before/after（实跑缺陷）。
        ".cursor/skills/verify-workbench/scripts/wb_verify.py",
        "        if not any((evidence_dir / f\"{candidate}{tail}\").exists() for tail in tails):\n"
        "            return candidate\n",
        "        return base  # 变异：同名证据永远覆盖前一轮（2026-12-17 实跑缺陷）\n",
        ("tests/test_verify_workbench_helper.py"
         "::test_free_stem_advances_round_suffix_instead_of_overwriting",),
        "证据轮次后缀失效＝同一天多轮修订只留最后一轮物证——"
        "「同名证据自动换 -r2/-r3」这条守卫必须咬住（2026-12-17）",
    ),
    Mutation(
        "verify_helper_upload_evidence_overwrites_same_second",
        # upload/resolve 证据名不走轮次后缀＝同一秒两次上传互相覆盖（2026-12-19 实跑缺陷）。
        ".cursor/skills/verify-workbench/scripts/wb_verify.py",
        "    return _free_stem(evidence_dir, f\"{prefix}-{_stamp()}\", (\".json\",))\n",
        "    return f\"{prefix}-{_stamp()}\"  # 变异：不走轮次名（#437 retro）\n",
        ("tests/test_verify_workbench_helper.py"
         "::test_upload_and_resolve_evidence_stems_never_overwrite_within_same_second",),
        "upload/resolve 证据同秒覆盖＝前一份回执静默丢失（#437 retro 2026-12-19 实跑缺陷）",
    ),
    Mutation(
        "verify_helper_stage1_review_selector_dropped",
        # 删掉 ref 现行阶段 1 审查卡选择器＝``review`` 点不到 ref 的现行卡（#442）。
        ".cursor/skills/verify-workbench/scripts/wb_verify.py",
        "    \"stage1_review\": {\n"
        "        \"section\": \"section[aria-label='阶段 1 审查']\",\n"
        "        \"approve_button\": \"通过\",\n"
        "        \"textarea\": \"textarea[name='revision-text']\",\n"
        "        \"revise_submit\": \"提交意见\",\n"
        "    },\n",
        "    # 变异：把 ref 现行 stage1_review 当作旧会话残留删掉（#442）\n",
        ("tests/test_verify_workbench_helper.py"
         "::test_review_selectors_cover_the_five_live_review_cards",),
        "把 ref 现行 ``stage1_review`` 从 helper 审查卡表删掉＝真实验收点不到现行卡；"
        "「五张现行审查卡」守卫必须咬住（#442）",
    ),
    Mutation(
        "workbench_manual_restores_stage1_review_legacy_contradiction",
        # 把「ref 现行 stage1_review」改回「只存在于旧会话」＝手册自相矛盾回归（#442）。
        "docs/agents/workbench.md",
        "（`_finish_succeeded` 在 `_mainstream_checkpoint_kind` 返回 `None` 时回退挂出，**不是旧会话残留**）。",
        "（`stage1_review` 只存在于旧会话）。  # 变异：回退旧口径矛盾（#442）\n",
        ("tests/test_verify_workbench_helper.py"
         "::test_workbench_manual_states_ref_stage1_review_is_live",),
        "手册把 ``stage1_review`` 说回「只存在于旧会话」＝手册自相矛盾；"
        "「ref 现行卡」守卫必须咬住（#442）",
    ),
    Mutation(
        "workbench_manual_restores_creative_lock_acceptance",
        # 已删的 ``creative_lock`` 核对段回到验收表＝验收项又指向不可达产物（#442）。
        "docs/agents/workbench.md",
        "剧本正文与 `shot_table` 非空；编剧异议条目逐条带来源且异议块不混入正文；"
        "派生台账与 `shot-table.md` 的资产图词对账一致（名字逐字对得上） |",
        "剧本正文含 `creative_lock` 末尾判据核对段；核对段七项齐；"
        "派生台账与 `shot-table.md` 的资产图词对账一致（名字逐字对得上） |",
        ("tests/test_verify_workbench_helper.py"
         "::test_workbench_manual_drops_unreachable_creative_lock_acceptance",),
        "验收表重新把 ``creative_lock`` 核对段当现行可核项＝用户照表验不到；"
        "「已删核对段不进验收表」守卫必须咬住（#442）",
    ),
    Mutation(
        "workbench_manual_points_acceptance_back_at_legacy_scripts",
        # 验收入口改回旧脚本步骤＝手册又教人跑已退役的 ``accept_d2.py``（#442）。
        "docs/agents/workbench.md",
        "真实跑按 `.cursor/skills/verify-workbench/SKILL.md` 的现行八路线流程：先读",
        "真实跑：主树、`python -m minimax_h3_prompt.api` 另开终端，再跑 `scripts/accept_d2.py`"
        "（变异：回退旧脚本步骤；#442）",
        ("tests/test_verify_workbench_helper.py"
         "::test_workbench_manual_points_acceptance_at_live_skill_not_legacy_scripts",),
        "手册验收入口回到旧脚本步骤＝用户照手册找不到现行 helper 流程；"
        "「验收入口指向现行 skill」守卫必须咬住（#442）",
    ),
    Mutation(
        "verify_workbench_recipe_restores_pre_upload_residue",
        # 配方重新出现「预上传门槛」＝r2v 零素材起跑口径回归（#442）。
        ".cursor/skills/verify-workbench/features/director-r2v.md",
        "（零素材起跑，无上传门槛；素材清单由阶段 1 派生）。",
        "（零素材起跑，保留预上传门槛；素材清单由阶段 1 派生）。",
        ("tests/test_verify_workbench_helper.py"
         "::test_verify_workbench_docs_drop_pre_upload_residue",),
        "配方残留「预上传」旧口径＝验收按错流程先上传素材；"
        "「配方无预上传残句」守卫必须咬住（#442）",
    ),
    Mutation(
        "verify_workbench_recipe_restores_stale_stage2_timing",
        # 把阶段 2 写回「开场首帧之后才跑」＝旧阶段 2 时序表述回归（#442）。
        ".cursor/skills/verify-workbench/features/director-fl2v.md",
        "（开场首帧提交后，opening 段直接挂视频卡；阶段 2 规划已在开场首帧卡之前落盘，不重跑规划）：",
        "（开场首帧提交后，opening 段直接挂视频卡；阶段 2 规划在开场首帧之后才跑）：",
        ("tests/test_verify_workbench_helper.py"
         "::test_verify_workbench_docs_pin_zero_asset_start_and_stage2_timing",),
        "配方把阶段 2 时序写回「开场首帧之后才跑」＝用户按错顺序空等；"
        "「阶段 2 先于开场首帧卡」守卫必须咬住（#442）",
    ),
    # --- #449 硬核 bug：装饰节头定位、逐条去重与全量锁定句硬要求 ---
    Mutation(
        "identity_break_decorated_header_not_recognized",
        # 节头识别退回「不认 markdown 装饰包边」的旧口径：``_find_sections`` 与
        # ``film_lock._section_span`` 共用这一份正则，两边同时退回只认行首裸节头。
        "src/minimax_h3_prompt/tools/h3_validator.py",
        "_MD_WRAP = r\"[`*_~]*\"\n",
        "_MD_WRAP = \"\"  # 变异：不认 markdown 装饰节头（#449）\n",
        ("tests/test_identity_break_decorated_headers_449.py"
         "::test_find_sections_and_section_span_locate_markdown_decorated_headers",),
        "装饰节头识别失效＝切节为空 scope_len=0、组装器注入落空、真实 r2v 会话"
        "第 7/10 镜误报 identity_break——「同一份装饰容忍口径」必须咬住（#449）",
    ),
    Mutation(
        "identity_break_lock_clauses_stacked_when_model_wrote_them",
        # 去重退回「整句未命中也照注」：目标节已有条目仍被注入叠第二份。
        "src/minimax_h3_prompt/film_lock.py",
        "        if text and text not in section:\n"
        "            missing.append(text)\n",
        "        if text:  # 变异：目标节已有条目也再注入（#449）\n"
        "            missing.append(text)\n",
        ("tests/test_identity_break_decorated_headers_449.py"
         "::test_film_lock_does_not_stack_clauses_the_model_already_wrote",),
        "锁定句不去重＝模型自写条目与注入整句叠两份（真实会话 clause 0 出现两次）"
        "——「重复锁定句逐条去重」这条守卫必须咬住（#449）",
    ),
    Mutation(
        "identity_break_post_checks_only_first_clause",
        # POST 锁定句判据退回只查首条：缺后面的锁定句也放行，把全量硬要求降级。
        "src/minimax_h3_prompt/qc_gates.py",
        "            if clause and clause not in check_text:\n",
        "            if clause == lock_clauses[0] and clause not in check_text:  "
        "# 变异：只查首条锁定句（#449）\n",
        ("tests/test_identity_break_decorated_headers_449.py"
         "::test_post_still_requires_every_clause_under_decorated_header",),
        "锁定句只查首条＝缺任意后面的全量锁定句也放行，身份破裂硬要求被降级成"
        "相关性子集——「每镜逐字含全量锁定句」这条守卫必须咬住（#449）",
    ),
    # --- #455 无冒号 Markdown 节头 + 存量逐镜词锁定注入自愈 ---
    Mutation(
        "identity_break_markdown_heading_colon_required",
        # 无冒号 Markdown 标题重新退回必须带冒号：真实第 9 镜的
        # ``## integrated_multimodal_description`` 切节失败、锁定注入落空。
        "src/minimax_h3_prompt/tools/h3_validator.py",
        '        rf"(?:[:：]{_MD_WRAP_TAIL}|(?=[ \\t\\r]*(?:\\r?\\n|$)))")',
        '        rf"(?:[:：]{_MD_WRAP_TAIL})")  # 变异：标题必须带冒号（#455）',
        ("tests/test_lock_repair_markdown_heading_455.py"
         "::test_markdown_heading_without_colon_is_recognized_by_shared_parser",
         "tests/test_lock_repair_markdown_heading_455.py"
         "::test_stale_shot9_lock_injection_is_complete_idempotent_and_passes_post"),
        "无冒号标题不被识别＝第 9 镜切节为空、注入静默落空、POST 误报缺锁定句——"
        "「三处共享节头口径认 Markdown 标题」这条守卫必须咬住（#455）",
    ),
    Mutation(
        "prompt_revise_semantic_eval_uses_stale_prompts",
        "src/minimax_h3_prompt/api/jobs.py",
        "            # 语义自评必须读返工后的逐镜词（#455）：graph_state 是进入循环前的\n"
        "            # 快照，不刷新它，被点名镜改完自评仍按旧词报阻断，返工等于白跑。\n"
        "            graph_state[\"per_shot_prompts\"] = state[\"per_shot_prompts\"]\n",
        "            pass  # 变异：自评读返工前旧词（#455）\n",
        ("tests/test_mainstream_qc_checkpoints_407.py"
         "::test_prompt_revise_semantic_self_eval_sees_rewritten_prompt",),
        "语义自评读旧词＝被点名镜改完仍报旧阻断，定向返工永远过不了终审（#455）",
    ),
    Mutation(
        "prompt_review_recompute_skips_stale_lock_repair",
        # 词终审复算入口不重走 apply_film_lock：存量第 9 镜仍缺锁句，批准被
        # identity_break 422 拦死，旧会话无法自愈。
        "src/minimax_h3_prompt/api/jobs.py",
        "        JobRunner._repair_per_shot_prompt_locks(state)\n",
        "        pass  # 变异：复算入口不补存量逐镜词锁句（#455）\n",
        ("tests/test_lock_repair_markdown_heading_455.py"
         "::test_prompt_review_approve_repairs_stale_locks_on_disk_and_artifact",),
        "复算不复核存量词＝第 9 镜缺锁定句旧会话批准仍被 POST 拦、state/产物"
        "都无法自愈——「复算入口重走注入并落盘」这条守卫必须咬住（#455）",
    ),
    Mutation(
        "prompt_revise_skips_stale_lock_repair",
        # 定向返工只重写点名镜、不补其他存量镜：未点名的第 9 镜仍缺锁句，
        # 复算 POST 继续误报 identity_break。
        "src/minimax_h3_prompt/api/jobs.py",
        "                # 返工复算同样先补存量逐镜词锁句（#455）：未被点名镜若因旧节头\n"
        "                # 漏注入，不补齐会在这里被 POST 误拦成 identity_break。\n"
        "                self._repair_per_shot_prompt_locks(state)\n",
        "                # 变异：返工复算不补存量逐镜词锁句（#455）\n"
        "                pass\n",
        ("tests/test_lock_repair_markdown_heading_455.py"
         "::test_prompt_review_revise_repairs_untouched_stale_shot_and_rewrites_artifact",),
        "返工不补未点名存量词＝只改第 2 镜后第 1 镜仍缺锁句、POST 复算继续拦——"
        "「定向返工同样回填存量锁句」这条守卫必须咬住（#455）",
    ),
    Mutation(
        "per_shot_writer_multi_object_rule_removed",
        # 逐镜写词提示词删掉多对象唯一定语约束：模型仍会写“the two bowls rise”
        # 与锁定句“opposite bowl never lifted”自相矛盾（第 6 镜语义阻断现场）。
        "src/minimax_h3_prompt/prompts/per_shot_writer.md",
        "某对象 `never lifted` / `never drunk from` / `stays in place` 时",
        "某对象静止不动时",
        ("tests/test_lock_repair_markdown_heading_455.py"
         "::test_prompt_and_readonly_block_agree_on_collective_reference_and_verbatim_quote",),
        "删掉多对象唯一定语约束＝第 6 镜式“both bowls rise”自相矛盾无提示词可依——"
        "「逐镜写词必须点名单对象、锁定否定不得并入合称」这条守卫必须咬住（#455）",
    ),
    Mutation(
        "material_hard_limit_widened_to_official_nine",
        # 每段硬上限退回官方 9：#448 把产品口径从 9 收窄到 4，放宽回 9 会让每段
        # 又能挂 5–9 张——「超限」守卫必须咬住（官方 9 只是外部容量契约）。
        "src/minimax_h3_prompt/material_rules.py",
        "SEGMENT_PICTURE_HARD_LIMIT = 4\n",
        "SEGMENT_PICTURE_HARD_LIMIT = 9\n",
        ("tests/test_material_rules.py::test_hard_limit_is_four_not_the_official_nine",
         "tests/test_material_rules.py::test_prompt_recommends_a_lower_target_than_the_hard_limit",
         "tests/test_material_rules.py::test_over_limit_drops_props_first_and_keeps_character_scene"),
        "每段硬上限放宽回官方 9＝#448 AC3 的产品 4 张口径失守，"
        "超预算不再先舍道具、规划与写段预算校验一起放行 5–9 张",
    ),
    Mutation(
        "material_priority_order_swapped",
        # 顺序扰动：把道具提到最高优先级，人物排末位——「超限先舍道具、保留人物与场景」
        # 的判据从 ASSET_PRIORITY 末位派生，顺序一变，保护/舍图一起翻转，守卫必须红。
        "src/minimax_h3_prompt/material_rules.py",
        'ASSET_PRIORITY: tuple[str, ...] = ("character", "scene", "prop")\n',
        'ASSET_PRIORITY: tuple[str, ...] = ("prop", "scene", "character")\n',
        ("tests/test_material_rules.py::test_priority_order_is_character_then_scene_then_prop",
         "tests/test_material_rules.py::test_only_prop_is_droppable_while_character_and_scene_are_protected",
         "tests/test_material_rules.py::test_over_limit_drops_props_first_and_keeps_character_scene",
         "tests/test_material_rules.py::test_rules_text_carries_limit_target_priority_and_drop_order"),
        "优先级顺序扰动＝「人物 > 场景 > 道具」与「超限先舍道具」同时翻转，"
        "#448 AC2 的顺序守卫必须红（否则规则只是一句无人守的文案）",
    ),
    Mutation(
        "pack_slot_limit_not_from_shared_hard_limit",
        # 打包硬闸改回官方 9：规划/写段收窄到 4、打包却放行 5 张，同一规则三处口径分裂。
        "src/minimax_h3_prompt/director/pack.py",
        "PICTURE_SLOT_LIMIT = SEGMENT_PICTURE_HARD_LIMIT\n",
        "PICTURE_SLOT_LIMIT = 9  # 变异：打包硬闸不回共用素材规则（#448）\n",
        ("tests/test_material_rules.py::test_pack_slot_limit_derives_from_the_shared_hard_limit",
         "tests/test_director_pack.py::test_constraint_5_reference_capacity_and_slot_continuity"),
        "打包硬闸不取共用硬上限 4＝每段 5–9 张仍能进包，"
        "#448 AC4「打包硬闸同源」与 AC3 的每段 4 张口径失守",
    ),
    Mutation(
        "material_rules_missing_from_ref_planner_prompt",
        # ref 规划提示词里的规则句漂回旧上限：模型看到的目标与代码校验不一致。
        "src/minimax_h3_prompt/prompts/segment_planner_ref.md",
        "每段参考素材硬上限 4 张，按更低目标推荐控制在 2 张以内；"
        "选图顺序遵循 人物 > 场景 > 道具；超预算或超上限时先舍道具、保留人物与场景。",
        "每段参考素材硬上限 9 张，按更低目标推荐控制在 9 张以内；"
        "选图顺序遵循 道具 > 人物 > 场景；超预算时不自动舍图。",
        ("tests/test_material_rules.py"
         "::test_prompt_docs_carry_rule_text_derived_from_shared_constants",),
        "静态提示词的规则句与共用常量分家＝提示词按官方 9 张推荐、优先级也写反，"
        "#448 AC3/AC4/AC5 的提示词同源守卫必须红",
    ),
    Mutation(
        "context_material_rules_hard_limit_rewritten",
        # 术语文档把产品硬上限写回 9：读文档的人/代理会按外部契约而不是产品规则行事。
        "CONTEXT.md",
        "① **每段素材硬上限 4 张**（",
        "① **每段素材硬上限 9 张**（",
        ("tests/test_material_rules.py::test_context_documents_the_shared_material_rules",),
        "CONTEXT 把每段素材硬上限写回官方 9＝#448 AC3/AC5 的术语文档口径失守，"
        "文档守卫必须红",
    ),
    Mutation(
        "r2v_api_planning_kinds_not_threaded",
        # API 规划入口漏传类别表：规则模块再全，规划请求也只剩编号与名字，优先级静默失效。
        "src/minimax_h3_prompt/api/jobs.py",
        "                kinds=kinds or None,\n"
        "            )\n"
        "            plan = result.plan\n",
        "                kinds=None,  # 变异：规划入口漏接类别表（#448）\n"
        "            )\n"
        "            plan = result.plan\n",
        ("tests/test_api_director_r2v.py"
         "::test_planner_request_and_context_carry_shared_material_kinds",),
        "r2v API 规划入口不把资产类别交给规划请求＝清单不带人物/场景/道具标签、"
        "模型不知道优先级，规则「在、接线不在」（#448 AC4）",
    ),
    Mutation(
        "r2v_scope_budget_not_threaded",
        # 写段子集不把本段预算原号传下去：预算外道具不会先舍，反而被当成普通超限图。
        "src/minimax_h3_prompt/director/prompts.py",
        "    budget_numbers = (\n"
        "        {item.number for item in budget.pictures}\n"
        "        if budget is not None and budget.pictures else None)\n",
        "    budget_numbers = None  # 变异：预算原号不传给子集裁剪（#448）\n",
        ("tests/test_material_rules.py::test_r2v_scope_drops_out_of_budget_prop_and_keeps_character_scene",
         "tests/test_material_rules.py::test_r2v_write_validated_drops_out_of_budget_prop_without_requeue"),
        "r2v 写段子集不认本段预算＝预算外道具不会先舍、自动减图规则失效，"
        "与 ref 路线共用的先舍道具口径在 r2v 断裂（#448 AC2/AC4）",
    ),
    Mutation(
        "wizard_r2v_asset_kinds_dropped",
        # 向导侧类别表恒空：CLI 规划/写段与改词拿不到类别，共用规则静默退回旧行为。
        "src/minimax_h3_prompt/ui/wizard_director.py",
        "    return kinds_by_picture(ref_asset_registry(state, brief))\n",
        "    return {}  # 变异：向导类别表丢类别（#448）\n",
        ("tests/test_material_rules.py::test_api_and_wizard_take_the_same_r2v_asset_kinds_map",),
        "向导取类别表恒空＝CLI r2v 规划/写段/改词不按人物 > 场景 > 道具与先舍道具执行，"
        "API 与向导各走一套（#448 AC4）",
    ),
    Mutation(
        "material_rules_context_old_nine_residue_regrows",
        # 负向守卫的专属变异：只把流程总览那句写回旧「段内参考图 ≤9」，新「硬上限 4 张」
        # 仍在 CONTEXT 的素材取舍规则节——只钉新词存在的旧守卫照绿，负向守卫必红（#437 M1）。
        "CONTEXT.md",
        "段内参考图硬上限 4 张（#448 产品口径，人物 > 场景 > 道具、超限先舍道具；官方 9 图仅外部容量契约）、",
        "段内参考图 ≤9、",
        ("tests/test_material_rules.py"
         "::test_active_docs_do_not_restate_the_old_nine_per_segment_limit",),
        "CONTEXT 流程总览残留旧「段内参考图 ≤9」＝文档自相矛盾，"
        "「现行文档不得把旧 9 张当每段产品上限」这条负向守卫必须咬住（#448 AC5）",
    ),
    Mutation(
        "material_rules_research_nine_limit_regressed",
        # 研究汇总的阶段 2 句子退回旧 9 张：研究文档是现行权威（#441 收口），
        # 现状句写错会让读者按 9 张执行——负向与正向守卫同时必红（#437 M1）。
        "docs/research/2026-12-18-工作台八条验收路线流程.md",
        "（每段素材预算硬上限 4 张、更低目标推荐 2 张，按 人物 > 场景 > 道具、超限先舍道具、人物/场景仍超限才硬失败；官方 9 图仅外部容量契约，超限回灌规划师最多两次，仍超则停）",
        "（每段素材预算 ≤9 张，超限回灌规划师最多两次，仍超则停）",
        ("tests/test_material_rules.py"
         "::test_research_summary_states_four_limit_and_external_nine_contract",
         "tests/test_material_rules.py"
         "::test_active_docs_do_not_restate_the_old_nine_per_segment_limit"),
        "研究汇总现状句退回每段 ≤9＝现行权威文档把旧口径当规则，"
        "「研究汇总写硬上限 4 与官方 9 外部契约」守卫必须咬住（#448 AC5）",
    ),
    Mutation(
        "verify_workbench_docs_regress_ref_material_rules",
        # ref 验收配方把硬上限写回 9：按配方验收会以为每段可挂 5–9 张——
        # 「验收配方带共用素材规则」守卫当场红（#437 M2）。
        ".cursor/skills/verify-workbench/features/base-ref.md",
        "每段参考素材硬上限 **4 张**（更低目标推荐 2 张）",
        "每段参考素材硬上限 **9 张**（更低目标推荐 9 张）",
        ("tests/test_material_rules.py::test_acceptance_recipes_carry_shared_material_rules",),
        "ref 配方不写每段硬上限 4＝验收会按官方 9 张当产品上限，"
        "「验收配方带共用素材规则」守卫必须咬住（#448 AC5 / #437 M2）",
    ),
    Mutation(
        "verify_workbench_docs_regress_r2v_material_rules",
        # r2v 验收配方同理：段内预算误写 9 张会让验收在阶段 2 按错误口径核对——
        # 同一守卫当场红（#437 M2）。
        ".cursor/skills/verify-workbench/features/director-r2v.md",
        "每段参考素材硬上限 **4 张**（更低目标推荐 2 张）",
        "每段参考素材硬上限 **9 张**（更低目标推荐 9 张）",
        ("tests/test_material_rules.py::test_acceptance_recipes_carry_shared_material_rules",),
        "r2v 配方不写每段硬上限 4＝验收 guide 与产品规则分家，"
        "「验收配方带共用素材规则」守卫必须咬住（#448 AC5 / #437 M2）",
    ),
    Mutation(
        "director_stage2_per_shot_block_dropped",
        # 从请求块清单摘掉逐镜词块：组装口参数/上下文都还在，但出站请求从此不投料
        # ——「会拼」与「在清单里」两件事的接线守卫必须咬住（#451）。
        "src/minimax_h3_prompt/director/prompts.py",
        "    _request_per_shot_prompts_block,\n",
        "    lambda ctx: \"\",  # 变异：从块清单摘掉终审逐镜词（#451）\n",
        ("tests/test_director_stage2_per_shot_451.py"
         "::test_final_review_revision_reaches_director_stage2_and_pack",),
        "阶段 2 请求块清单漏掉终审逐镜词＝diagnosis 的漏读原形，终审修订回不到"
        "写段请求与导演包（#451）",
    ),
    Mutation(
        "director_stage2_per_shot_context_not_threaded",
        # 上下文里有这份逐镜词，但批量写段出口漏传：写段请求仍看不到终审定稿
        # ——「规则在、接线不在」的第 N 次同族形态（#451）。
        "src/minimax_h3_prompt/api/jobs.py",
        "                per_shot_prompts=context.per_shot_prompts,\n"
        "                # 续跑只补缺的段：已在盘上的段词是用户已经看过的产物，不重写、不重付。\n"
        "                only_missing=True,\n",
        "                per_shot_prompts=None,  # 变异：写段出口漏接上下文逐镜词（#451）\n"
        "                # 续跑只补缺的段：已在盘上的段词是用户已经看过的产物，不重写、不重付。\n"
        "                only_missing=True,\n",
        ("tests/test_director_stage2_per_shot_451.py"
         "::test_final_review_revision_reaches_director_stage2_and_pack",),
        "写段出口不把上下文里的终审逐镜词交给请求组装＝阶段 2 仍漏读 per_shot_prompts，"
        "终审修订不进导演包（#451）",
    ),
    Mutation(
        "jobs_bare_route_mode_comparison_reintroduced",
        # AC5 静态守卫只认语法树里的裸 mode/director_mode 比较；这条变异把
        # 硬切分流改回旧写法（行为逐路线等价），确保只有守卫咬得住退化（#457）。
        "src/minimax_h3_prompt/api/jobs.py",
        '        if director_mode_capability(plan.mode).frame_variant != FRAME_VARIANT_I2VA:\n',
        '        if plan.mode != "i2v":  # 变异：重新引入裸模式比较（#457）\n',
        ("tests/test_api_jobs_route_capabilities_457.py"
         "::test_jobs_api_has_no_bare_route_mode_comparisons",),
        "任务编排重新用裸 mode 比较代替路线能力描述符＝路线口径重新分叉到两处（#457）",
    ),
    Mutation(
        "route_mode_guard_misses_bare_comparison_in_active_source",
        # 活跃源码重新长出裸路线比较：行为也许逐路线等价，但 AST 守卫必须报红
        # ——证明「新增裸比较」判据真的咬得住，不是永绿摆设（#464）。
        "src/minimax_h3_prompt/output/assembler.py",
        '    family = lookup_route(mode).segment_prompt_family\n',
        '    if mode == "ref":  # 变异：重新引入裸路线模式比较（#464）\n'
        '        return prompt, ""\n'
        '    family = lookup_route(mode).segment_prompt_family\n',
        ("tests/test_route_mode_ast_guard.py"
         "::test_active_source_has_no_new_bare_route_mode_comparisons",),
        "活跃源码重新用裸 mode 比较分流＝路线能力表被旁路，"
        "AST 守卫的新增裸比较判据必须报红（#464）",
    ),
    Mutation(
        "route_mode_guard_scans_brief_parser_outside_cli_symbol",
        # #464 复审：brief_parser 从整文件豁免缩窄成单符号 parse_brief_text 豁免；
        # 兼容委托 is_ref_mode 写回旧裸比较（行为逐值等价）时，守卫必须仍能扫到并报红，
        # 否则缩窄豁免就只是换了张名单的整文件盲区。
        "src/minimax_h3_prompt/brief_parser.py",
        '    return (\n'
        '        route_capabilities(Brief(mode=mode)).post_stage1_flow\n'
        '        == REF_ASSET_SEGMENT_FLOW\n'
        '    )\n',
        '    return route_capabilities(Brief(mode=mode)).mode == "ref"'
        '  # 变异：兼容委托写回裸比较（#464）\n',
        ("tests/test_route_mode_ast_guard.py"
         "::test_active_source_has_no_new_bare_route_mode_comparisons",),
        "brief_parser 兼容委托重新写回裸 mode 比较＝缩窄后的符号豁免留下整文件盲区，"
        "AST 守卫必须证明同文件函数外仍被扫描（#464 复审）",
    ),
    Mutation(
        "migration_459_workbench_bare_mode_compare_reintroduced",
        # #459 保留逐文件静态断言的专属变异：断言已改用唯一守卫扫描器，把工作台存储
        # 改回裸 mode 比较（行为对九条合法路线等价）时必须被该断言咬住（#464 复审）。
        "src/minimax_h3_prompt/workbench_store.py",
        '    if route_capabilities(brief).post_stage1_flow == DIRECTOR_STAGE2_FLOW:\n',
        '    if brief.mode == "director":  # 变异：重新引入裸模式比较（#459）\n',
        ("tests/test_route_capability_migration_459.py"
         "::test_workbench_store_route_extraction_has_no_bare_route_mode_comparisons",),
        "工作台存储路线分流重新用裸 mode 比较＝#459 逐文件 AST 断言改接唯一扫描器后"
        "必须仍会报红，不能只是转发一个永绿函数（#464 复审）",
    ),
    Mutation(
        "route_capabilities_frontend_fixture_drifted_from_backend_table",
        # #455 复审意见 8：前端 MSW 的 JSON 夹具若被手改出与后端表的差异，跨端
        # parity 守卫必须当场报红，证明「不再手抄第二份表」真的有机检兜底。
        "frontend/src/test/routeCapabilities.generated.json",
        '    "frame_variant": "I2VA",\n'
        '    "emits_frame_prompts": true,\n'
        '    "emits_per_shot_first_frames": true,\n',
        '    "frame_variant": "I2VA",\n'
        '    "emits_frame_prompts": true,\n'
        '    "emits_per_shot_first_frames": false,\n',
        ("tests/test_api_route_capabilities.py"
         "::test_frontend_route_capability_fixture_matches_every_backend_row_and_field",),
        "前端路线夹具手改出与 all_route_capabilities() 不同的字段＝MSW/组件测试跑在"
        "假描述符上；跨端 parity 守卫必须报红（#455 复审意见 8）",
    ),
    Mutation(
        "route_capabilities_backend_table_drifted_from_frontend_fixture",
        # 反向一侧：后端表改了却忘记重导夹具，跨端 parity 守卫同样必须报红，
        # 把「改后端记得跑导出脚本」变成提交前的机检。
        "src/minimax_h3_prompt/route_capabilities.py",
        '        mode="base", variant="T2VA", director_mode="", selectable=True,\n'
        '        post_stage1_flow="base_complete", stage1_mainstream_surface=True,\n',
        '        mode="base", variant="T2VA", director_mode="", selectable=True,\n'
        '        post_stage1_flow="base_complete", stage1_mainstream_surface=False,\n',
        ("tests/test_api_route_capabilities.py"
         "::test_frontend_route_capability_fixture_matches_every_backend_row_and_field",),
        "后端能力表改动未同步生成前端夹具＝两端各持一份事实而测试仍绿；跨端 parity"
        "守卫必须报红（#455 复审意见 8）",
    ),
    Mutation(
        "route_predicates_matrix_catches_table_frame_variant_drift",
        # #466：谓词矩阵必须钉住能力表字段本身。把导演台 fl2v 行的帧变体改成 I2VA
        # （同结构补丁的另一个合法值）时，查找结果与手写字面期望分歧——矩阵守卫当场红；
        # 若期望从表字段推导则永远同源绿，这条变异会存活。
        "src/minimax_h3_prompt/route_capabilities.py",
        '        mode="director", variant="T2VA", director_mode="fl2v", selectable=True,\n'
        '        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,\n'
        '        requires_opening_still=True, segment_prompt_family="director",\n'
        '        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="FL2VA",\n',
        '        mode="director", variant="T2VA", director_mode="fl2v", selectable=True,\n'
        '        post_stage1_flow="director_stage2_pack", stage1_mainstream_surface=True,\n'
        '        requires_opening_still=True, segment_prompt_family="director",\n'
        '        emits_asset_prompts=False, uses_asset_ledger=False, frame_variant="I2VA",'
        '  # 变异：导演台 fl2v 帧变体漂移（#466）\n',
        ("tests/test_route_query_predicates_466.py"
         "::test_mainstream_frame_variant_predicates_match_literal_matrix",),
        "能力表导演台 fl2v 行的帧变体漂移＝主流 FL2VA 谓词漏认该路线；"
        "手写期望矩阵守卫必须报红（#466）",
    ),
)


def _anchor_occurrences(mutation: Mutation, root: Path) -> int:
    """``old`` 在目标文件里出现几次（按变异的换行口径归一）。"""
    path = root / mutation.path
    try:
        if mutation.normalize_newlines:
            text = path.read_text(encoding="utf-8")
        else:
            text = path.read_bytes().decode("utf-8")
    except OSError:
        return 0
    return text.count(mutation.old)


def anchor_problems(mutations: tuple[Mutation, ...], *, root: Path = ROOT) -> list[str]:
    """锚点失效清单：每条变异的 ``old`` 必须在目标文件里**恰好出现一次**。

    为什么要单独判：锚点 0 次（重构把那段代码挪走/改名）与「守卫是摆设」是两件事
    ——前者说明这条变异已经不再守任何东西，脚本却把它记成「存活」，看起来像守卫
    不够强，实际是锚点该更新（2026-11-13 #252 实测三条同时漂，其中两条 0 次）。
    ``fast`` 档由 ``tests/test_mutation_anchors.py`` 守着。
    """
    problems: list[str] = []
    for mutation in mutations:
        occurrences = _anchor_occurrences(mutation, root)
        if occurrences != 1:
            problems.append(
                f"{mutation.name}：锚点在 {mutation.path} 出现 {occurrences} 次"
                "（要求恰好 1 次）")
    return problems


def _vitest_argv(nodes: tuple[str, ...], *, node: str, vitest: str) -> list[str]:
    """把 ``<spec>::<测试名>`` 节点翻成 vitest 命令行。

    测试名走 ``-t``（按正则匹配），所以必须转义——用例名里有括号、点号之类的
    元字符时，不转义会匹配到别的用例或者干脆不匹配。
    """
    argv = [node, vitest, "run"]
    specs: list[str] = []
    names: list[str] = []
    for raw in nodes:
        spec, separator, name = raw.partition("::")
        specs.append(spec)
        if separator:
            names.append(name)
    if len(names) > 1:
        raise ValueError(
            "vitest 变异只支持一个 -t；要跑多条请拆成多条 Mutation")
    argv.extend(specs)
    if names:
        argv.extend(["-t", re.escape(names[0])])
    return argv


def _run_vitest(nodes: tuple[str, ...]) -> tuple[int, str]:
    """跑前端 vitest 用例；依赖缺失时抛 ``MutationSkipped``，不误报成存活。

    返回 ``(退出码, 合并输出)``：输出要留给判定层区分「断言变红」与「变异体编译不过」。
    """
    frontend = ROOT / "frontend"
    vitest = frontend / "node_modules" / "vitest" / "vitest.mjs"
    node = shutil.which("node")
    if node is None or not vitest.is_file():
        raise MutationSkipped(
            "前端依赖或 node 不可用：先 cd frontend && npx pnpm@11.7.0 install")
    proc = subprocess.run(
        _vitest_argv(nodes, node=node, vitest=str(vitest)),
        cwd=str(frontend), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        env=dict(os.environ))
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _run_tests(nodes: tuple[str, ...], runner: str = "pytest") -> tuple[int, str]:
    if runner == "vitest":
        return _run_vitest(nodes)
    if runner != "pytest":
        raise ValueError(f"未知的变异运行目标：{runner!r}")
    # PYTHONPATH 必须显式指向本次变异的那棵树的 ``src``：工作树里没有自己的 .venv，
    # 继承来的包路径指向主树，变异打在 A 树、用例读的却是 B 树——用例照绿，变异被
    # 报成「存活（守卫是摆设）」（2026-11-08 #199 复审实测）。主树里两者同一份，
    # 这一句不改变任何结果。
    env = dict(os.environ)
    # 变异期间不许写 .pyc：写下的缓存对应**改坏**的源码，而还原与变异常在同一秒内
    # 完成，Python 按「mtime（秒级）+ 大小」判有效，会把变异版字节码当成最新
    # （2026-11-10 #225 retro：`check.sh clean` 因此红了 9 条无关用例）。
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    src = str(ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"]
                               if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", env=env)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


# 退出码非 0 但**不是用例断言变红**的信号（#437 retro）：变异体把语法改坏了、
# 用例节点收集失败、测试框架自身报错——这些会被记成「杀死」，守卫其实从没断言过。
# 2026-12-19 #437 复审实测：两条 vitest 变异体把 TS 注释写成 `#`，编译失败却
# 被报成「用例变红（杀死）」。
_PYTEST_INVALID_CODES = frozenset({2, 3, 4, 5})  # 中断/内部错/用法错/没收集到用例
# vitest 编译/转换错误时退出码也是 1，只能从输出认。只认这几枚编译器专有短语，
# 不拿「test failed」之类泛词——断言信息里出现 SyntaxError 字样不算编译失败。
_VITEST_INVALID_MARKERS = ("Transform failed", "Failed to parse source",
                           "Pre-transform error", "Error: Parse failure",
                           "SyntaxError: ")


def classify_mutation_result(runner: str, code: int, output: str) -> tuple[bool, str]:
    """把一次变异跑的结果归成 ``(是否被杀死, 说明)``（#437 retro）。

    只有「用例真的变红」才算杀死：pytest 退出码 1（断言失败）才算；退出码 2/3/4/5
    （中断/内部错/用法错/没收集到用例）不算——否则收集失败会被记成杀死。vitest
    退出码 1 且输出含编译/转换失败标记时也不算（#437 复审实测：两条 TS 变异体把
    注释写成 `#`，编译失败却被报成「用例变红（杀死）」）。其余一律记「变异无效」——
    按未杀死上报让整轮变红，迫使改变异体，而不是把永不为红的守卫当绿。
    """
    if code == 0:
        return False, "用例仍然全绿（守卫是摆设）"
    if runner == "pytest":
        if code in _PYTEST_INVALID_CODES:
            return False, f"变异无效：用例收集/用法错误（退出码 {code}），不是断言变红"
        return True, "用例变红（杀死）"
    if any(marker in output for marker in _VITEST_INVALID_MARKERS):
        return False, "变异无效：前端测试编译/转换失败，不是断言变红"
    return True, "用例变红（杀死）"


def _drop_bytecode(path: Path) -> None:
    """删掉该模块的 .pyc：它可能是**变异期间**写下的那份缓存。

    双保险的第二道（第一道是 ``_run_tests`` 的 ``PYTHONDONTWRITEBYTECODE``）：历史
    上跑过的变异可能已经在盘上留下改坏版缓存，只靠不再写新的清不掉。
    """
    Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)


def check(mutation: Mutation) -> tuple[bool, str]:
    """应用变异、跑到红、还原。返回 (是否被杀死, 说明)。

    还原是**字节级**的：把 ``read_bytes`` 拿到的原文用 ``write_bytes`` 写回。这样
    它不再依赖 ``git checkout --``，脏工作区与未跟踪文件都能跑（``check.sh full``
    现在会跑它）；也不做文本写回——CRLF 文件经文本写回会与索引不一致，``git status``
    变脏、``git switch`` 被拦（2026-11-02 实测）。
    """
    path = ROOT / mutation.path
    raw = path.read_bytes()
    original = raw.decode("utf-8")
    # 与 ``read_text`` 的通用换行同口径：锚点一律按 LF 写，CRLF 文件也能命中。
    # 测行尾的变异显式关掉这一步（见 ``normalize_newlines``）。
    normalized = original.replace("\r\n", "\n") if mutation.normalize_newlines else original
    occurrences = _anchor_occurrences(mutation, ROOT)
    if occurrences != 1:
        return False, f"锚点在 {mutation.path} 出现 {occurrences} 次（要求恰好 1 次）"
    mutated = normalized.replace(mutation.old, mutation.new, 1)
    if mutation.normalize_newlines and "\r\n" in original:
        mutated = mutated.replace("\n", "\r\n")
    try:
        path.write_bytes(mutated.encode("utf-8"))
        code, output = _run_tests(mutation.tests, mutation.runner)
    finally:
        path.write_bytes(raw)
        _drop_bytecode(path)
    if path.read_bytes() != raw:
        return False, f"还原失败：{mutation.path} 与原文不一致，请手动 git checkout"
    return classify_mutation_result(mutation.runner, code, output)


def main(argv: list[str] | None = None) -> int:
    # Windows 的 CI runner 控制台是 cp1252：中文一 print 就 UnicodeEncodeError，
    # 整个变异检验会以「脚本崩溃」而不是「守卫存活」结束（2026-11-02 实测）。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="守卫测试的变异检验")
    parser.add_argument("--only", default=None, help="只跑指定的一条（按 name）")
    parser.add_argument("--path", default=None,
                        help="只跑目标源码路径含该片段的变异（按 path 子串，如 route_query）；与 --only 同给时取交集")
    args = parser.parse_args(argv)

    selected = list(MUTATIONS)
    if args.only is not None:
        selected = [m for m in selected if m.name == args.only]
    if args.path is not None:
        # 按目标文件反查：full 里存活的那条要跑到第 369/476 条才暴露
        # （2026-12-22 #455 收尾，存活哑变异
        # director_i2v_swap_segment_tail_slot_accepted 白跑约 12 分钟变异段），
        # 有了按文件过滤，改哪个模块就能只重跑它名下的变异，不必等全量跑到那条。
        needle = args.path.replace("\\", "/")
        selected = [m for m in selected
                    if needle in m.path.replace("\\", "/")]
    if not selected:
        # 与 --only 滤空同口径：参数写错是用法错误（返回 2），不是「守卫存活」（返回 1）。
        if args.only is not None and not any(m.name == args.only for m in MUTATIONS):
            print(f"没有名为 {args.only!r} 的变异；可用：{', '.join(m.name for m in MUTATIONS)}")
        elif args.path is not None and args.only is not None:
            target = next((m for m in MUTATIONS if m.name == args.only), None)
            if target is not None:
                print(f"变异 {args.only!r} 的目标文件是 {target.path!r}，不含 {args.path!r}；"
                      f"两个过滤取交集为空")
            else:  # pragma: no cover - 上面已排除 name 不存在的情形
                print(f"没有同时满足 --only={args.only!r} 与 --path={args.path!r} 的变异")
        elif args.path is not None:
            available = ", ".join(sorted({m.path for m in MUTATIONS}))
            print(f"没有目标文件含 {args.path!r} 的变异；可用路径：{available}")
        else:  # pragma: no cover - 两个参数都没给时 selected 不会为空
            print(f"没有名为 {args.only!r} 的变异；可用：{', '.join(m.name for m in MUTATIONS)}")
        return 2

    # 锚点失效是**脚本错误**，不是「守卫是摆设」：两者修法不同（更新锚点 vs 加强
    # 守卫），混在一个「存活」里会把人引去写更多用例。先单独报出来，且不跑它们。
    broken = anchor_problems(tuple(selected))
    if broken:
        print("锚点失效（变异已经不在守任何东西；更新锚点后再判定守卫）：")
        for line in broken:
            print(f"  - {line}")
        selected = [m for m in selected
                    if not any(line.startswith(f"{m.name}：") for line in broken)]

    survivors: list[str] = []
    invalid: list[str] = []
    skipped: list[str] = []
    total = len(selected)
    for index, mutation in enumerate(selected, start=1):
        started = time.monotonic()
        try:
            killed, note = check(mutation)
        except MutationSkipped as exc:
            # 缺前端依赖不是「守卫是摆设」，也不是「杀死」：单独记，不算失败。
            print(f"[{index}/{total}] [跳过] {mutation.name}: {exc}"
                  f"（{time.monotonic() - started:.1f}s）", flush=True)
            skipped.append(mutation.name)
            continue
        # 逐条打印序号与耗时（2026-11-13）：115 条串行约 8 分钟，没有进度只能靠
        # 查进程表猜「卡住还是慢」。
        tag = "杀死" if killed else ("无效" if note.startswith("变异无效") else "存活")
        print(f"[{index}/{total}] [{tag}] "
              f"{mutation.name}: {note}（{time.monotonic() - started:.1f}s）",
              flush=True)
        if not killed:
            (invalid if note.startswith("变异无效") else survivors).append(mutation.name)

    if broken:
        return 2
    if invalid:
        print(f"\n{len(invalid)} 条变异无效（编译/收集失败不是断言变红）："
              f"{', '.join(invalid)}")
    if survivors:
        print(f"\n{len(survivors)} 条变异没被杀死：{', '.join(survivors)}")
    if survivors or invalid:
        return 1
    if skipped:
        print(f"\n{len(selected)} 条变异中 {len(skipped)} 条因环境缺失跳过，"
              f"其余全部被杀死。")
        return 0
    print(f"\n{len(selected)} 条变异全部被杀死。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
