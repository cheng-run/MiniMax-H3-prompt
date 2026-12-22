#!/usr/bin/env bash
# 仓内统一检查入口（retro 2026-10-30 候选 1；2026-10-31 补出网守卫与 lint）。
#
# 为什么要有这个文件：本仓原先没有任何自动守卫——无 CI、无 git 钩子、无 lint/typecheck，
# 全部规矩靠人读 CODING_STANDARDS.md 加复审子代理。复审子代理不跑代码，机械错误（导入
# 形状、出网、提交信息格式）因此没有确定性拦截。
#
# 为什么分两级：全量约 1700+ 条、跑一轮以分钟计，挂在每次提交上会逼人 `--no-verify`；
# 而 `--no-verify` 一旦成为习惯，守卫就等于不存在（「永不为红＝没有」的同族）。所以
# 提交只跑秒级的结构守卫，全量留给推送前或合并前。
#
# 用法：
#   scripts/check.sh          # 快档（默认）：结构守卫 + 改动文件的 lint
#   scripts/check.sh fast
#   scripts/check.sh full     # 全量测试 + 前端守卫（lint/类型/vitest）+ 契约 + 变异（交验收、推送前跑）
#   scripts/check.sh frontend # 强制跑 eslint + prettier --check + vue-tsc + e2e 类型 + vitest
#   scripts/check.sh lint     # 全量 src 的 ruff（装了才跑）
#   scripts/check.sh mutate   # 守卫变异检验（不需要额外依赖）
#   scripts/check.sh mutate --only <name>   # 只跑一条；`--` 可有可无
#   scripts/check.sh mutate --path <片段>   # 只跑目标文件名下（含该片段）的变异
#   scripts/check.sh full --only <name>     # 全量，但变异只跑一条（改守卫时最常用）
#   scripts/check.sh types    # mypy（装了才跑；先只查叶子模块）
#   scripts/check.sh coverage # 分支覆盖度量（装了才跑；不设门槛）
#   scripts/check.sh clean    # 干净环境（无 .env）跑全量，模拟 CI
#   scripts/check.sh worktree # 工作树生命周期冒烟（add/remove）
#   scripts/check.sh rehash   # 打印关键帧角色提示词的 sha256，供更新基线
set -Eeuo pipefail

cd "$(dirname "$0")/.." || exit 1

# Windows 控制台默认 cp936：pytest/mypy 的中文输出会变乱码，失败时连断言里的
# 中文片段都读不出来（2026-11-10 实测）。CI 已设同一个变量。
export PYTHONIOENCODING="${PYTHONIOENCODING:-utf-8}"

# 本树的 src 必须排在 PYTHONPATH 最前。工作树里没有自己的 .venv，解释器回落到**主树**
# 的 .venv，而那是 editable 安装（指向主树）——不显式指定，就会出现「变异打在 A 树、
# 用例读的是 B 树」，绿得毫无意义（2026-11-08 #199 实测：mutation_check 因此把两条
# 真守卫报成「摆设」）。主树里这行是恒等变换。
SRC_DIR="$(pwd -W 2>/dev/null || pwd)/src"
export PYTHONPATH="$SRC_DIR${PYTHONPATH:+:$PYTHONPATH}"

# 解释器回落链：环境变量 → 本地 .venv → **主工作树**的 .venv → PATH 上的 python。
# 为什么要有第三档：工作树里没有 .venv，而本机 ``python`` 是 ComfyUI 的内嵌解释器
# （/d/Comfyui/python_embeded/python）。不回落主树时，工作树里的 pre-commit 会跑在
# 错的解释器上（2026-11-01 retro 实测；主树路径的取法与 worktree.sh 相同）。
MAIN_ROOT=$(git worktree list --porcelain | awk '/^worktree /{print substr($0,10); exit}')
PY=${PYTHON:-.venv/Scripts/python.exe}
if [ ! -x "$PY" ] && [ -n "$MAIN_ROOT" ]; then
  PY="$MAIN_ROOT/.venv/Scripts/python.exe"
fi
[ -x "$PY" ] || PY=python

# ruff 走 ``python -m ruff``，不用 ``command -v ruff``：本仓把 ruff 装在 .venv 里
# （[dependency-groups].dev），而 .venv/Scripts 不在 PATH 上——旧写法因此每次都打印
# 「未安装，跳过」，lint 从来没真正跑过（2026-11-01 retro 扩开后有 6 条真错误，
# 含 main.py 的 F821 未定义名）。
ruff_available() { "$PY" -m ruff --version >/dev/null 2>&1; }

# 超时保护：pyproject 的 ``timeout = 300`` 只在 pytest-timeout 装着时生效，插件不在时
# 那条配置静默无效——「规则在、接线不在」的老形态。装没装都照跑，但要说一声：
# 2026-11-08 实测一条卡死的全量吃到 24 GB 工作集 / 95 GB 私有提交，机器只剩 1.4 GB。
report_timeout_guard() {
  if "$PY" -c "import pytest_timeout" >/dev/null 2>&1; then
    return 0
  fi
  echo "[check] timeout: pytest-timeout 未安装，本次全量没有单条用例超时保护" \
       "（安装由用户执行：uv add --dev pytest-timeout）"
}

# 快档只放「秒级 + 结构性强」的几条：词条形态、配置解析、直呼覆盖、出网守卫。
# 刻意不按文件大小自动挑——那会让档位随仓库演化和意图脱钩。
# test_network_guard 是守卫本身的变异检验：谁把 conftest 的 no_real_network 删了，
# 这两条会当场变红，而不是等全量里被其他红淹没（2026-10-31 实测基线因此常红）。
FAST_TESTS=(
  tests/test_context_glossary.py
  tests/test_config.py
  tests/test_direct_call_coverage.py
  tests/test_network_guard.py
  # 「从此节点重试」截断续跑（#417）：假管线驱动的 HTTP 接缝约 2 秒，放全量等于让
  # 按钮假接线在 fast 里绿着过、全量才炸。
  tests/test_node_retry_417.py
  tests/test_mutation_anchors.py
  # 变异器的 vitest 目标本身要有守卫（#278）：命令拼错或把缺依赖误报成存活，
  # 前端行为变异就会静默失效。
  tests/test_mutation_vitest.py
  # 变更集本身是守卫的守卫（retro 2026-11-14）：它错了，mypy/前端/契约三条会静默跳过。
  tests/test_check_changed_paths.py
  tests/test_script_line_endings.py
  tests/test_start_web_freshness.py
  tests/test_adr_guard.py
  tests/test_doc_pointer_shape.py
  # 配置构造期的报错时点（retro 2026-12-10，spec #388）：#390 把导演台/数值校验
  # 提前到 ``Config()`` 构造期，两条既有用例仍断言「构造后调用才炸」——实现期 fast
  # 全绿，收尾 full 第 7 分钟才红，白跑一轮 11 分钟全量。两条合计 0.17s，当场红。
  tests/test_errors.py::test_config_layer_raises_config_error
  tests/test_director_companion.py::test_bad_frame_tolerance_is_refused
  # 模块地图：新端点漏登记 `docs/agents/workbench.md` 不报错，只是下一个人要多绕
  # 一圈找它（retro 2026-11-27；#363 复审时 `routes/canvas.py` 就是这样漏的）。
  tests/test_module_map_guard.py
  # 文档引用与根路径推导、向导体量：都是「读文件做断言」的秒级守卫，放全量等于让
  # `fast` 绿着过、全量才炸（2026-11-17 #297 实测：wizard.py 长过 6267 只在 full 露头，
  # 白跑一轮全量）。
  tests/test_doc_references_tracked.py
  # 死规则检测（2026-11-27 /evolve 首轮）：活文档引用的路径与记忆名必须存在。
  # 手工扫查出 15 处——`ui/menu.py` 删了还被 6 处记忆引用、`tools/flicker_metric.py`
  # 实际在 `scripts/`。这类规则不报错，只是悄悄变成噪音，所以做成秒级守卫。
  tests/test_dangling_refs_guard.py
  # 历史文档边界横幅与伪现行底稿删除（#438）：三类日期文档缺横幅即红，
  # 已删底稿在任何 tracked 文本里复活引用即红——都是读文件断言的秒级守卫。
  tests/test_history_banner_guard.py
  tests/test_path_root_guard.py
  tests/test_wizard_size.py
  tests/test_spike_exe.py
  # 三族纪律的单源与跨路线守卫（#316）：真源一清空，这两处要当场红，不等全量。
  tests/test_writing_disciplines.py
  tests/test_writing_disciplines_guard.py
  # 质量判据清单的前置（#402）：七项判据/结构四条原文、导演提示词占位符——秒级守卫。
  # 圆桌子图本体与两份守卫已随 #435 删除，退役守卫另挂 test_roundtable_retired_435.py。
  tests/test_creative_criteria_guard.py
  # 不可达语句与函数内重复导入（#333）：都是「读 src 做 AST 断言」的秒级结构守卫，
  # 放进全量等于让 fast 绿着过、全量才炸（同 test_wizard_size 的教训）。
  tests/test_unreachable_code.py
  tests/test_duplicate_function_imports.py
  # 画质结论必须带 steps 档位与分辨率（#336）：规则行落在 CODING_STANDARDS.md，
  # 数字要对得上 ``PACK_WIDGETS`` 与 ADR 0003 的出处——两处任一漂走，这条当场红。
  tests/test_quality_claim_steps_guard.py
  # base 长片分段规划与写段兜底（#343/#344/#346）：切点判据（纯函数）、两条 base
  # 调用点的接线、长片验收取数脚本（tmp_path 造最小会话）都是秒级守卫；放全量等于
  # 让 fast 绿着过、全量才炸（同 test_wizard_size 的教训）。三份合计约 2s。
  tests/test_segment_planner.py
  tests/test_wizard_segment_cuts.py
  tests/test_acceptance_report.py
  # 共享函数的**真实调用点接线**（#342 复审 retro）：向导把修订/切点交给分段规划、
  # API 侧把切点交给规划层。2026-11-19 实测：给 plan_segments 加 shot_cuts 后，
  # 这里的桩没接住，fast 绿着过、全量跑到第 7 分钟才红——两份合计 5 秒就能拦住。
  tests/test_wizard_segment_revisions.py
  tests/test_api_segment_planning.py
  # 提示词「## 输入」声明的来源必须真的进了节点请求（retro 2026-11-20）。#351 的悬空输入
  # 是靠人读代码发现的，两轴复审都报了它、仓里却零机检；约 1.4s。
  tests/test_role_prompt_inputs.py
  # #348 的 5xx 日志守卫（约 0.9s）：原先只在全量跑，改坏 _log_server_fault 时
  # 提交仍然绿，要等 14 分钟才响——正是「新守卫没挂快档」的老毛病。
  tests/test_api_problems.py
  # #382 逐段起点画面接线（约 1.2s）：默认请求字节基线、hard_cut 缺描述点名报错、
  # 四个写段/改词出口的透传——都是「读请求文本做断言」的秒级守卫；漏挂则新形参
  # 默认值或接线改坏时 fast 绿着过、全量才炸（同上面几条的教训）。
  tests/test_director_segment_start_stills.py
  # i2v 每段交图的画幅核对（#379 复审补，约 3s）：判据短路、CLI 拒绝却没停——
  # 这些都要当场红，不等全量；变异 director_segment_still_aspect_skipped 打这组用例。
  tests/test_director_segment_still_aspect.py
  # 导演台阶段 2 漏读逐镜词（#451，约 2s）：终审修订后的 per_shot_prompts 必须进
  # 写段请求与导演包——端到端走真实 API + 组装口窗口切片/四出口透传，秒级守卫；
  # 不挂快档就退化成「全量才跑到」（#370）。
  tests/test_director_stage2_per_shot_451.py
  # 新增测试文件必须当场表态归属快档（#370）：上面那几条漏挂都是事后逐个补的，
  # 没有任何机制阻止下一条重犯。这条读 git 变更集＋check.sh 文本，秒级零白跑。
  tests/test_fast_tier_coverage.py
  # retro 2026-12-10（spec #379 复审善后）：桩形状与单源字面量两条秒级结构守卫。
  # 桩缺字段（``fake_pipeline``）只在 full 第 7 分钟才炸、层次档名字面量双写靠复审
  # 人肉抓——同属「放进全量等于没守卫」的老形态，故当场挂快档。
  tests/test_jobrunner_stub_shape_guard.py
  tests/test_single_source_literal_guard.py
  tests/test_line_endings_guard.py
  # 段缓存三字段核验（#396，约 0.5s）：提示词/起始帧/结束帧三扰动各一例的秒级纯函数
  # 守卫——声明坐标与导出坐标差 12 帧、三字段任一错位都须当场红（#396 合并裁定：
  # 三模式同口径核提示词全文，曾有 fl2v 豁免说法无插件源码依据、已删）；漏挂则
  # fast 绿着过、全量才炸（同上面几条的教训）。
  tests/test_director_cache_verify.py
  # 编剧「骨架异议清单」解析与接线（#401，约 1.5s）：块摘除、缺块不报错、异议落
  # script_objections、剧情层重跑回灌——都是纯文本/打桩 run_agent 的秒级守卫，
  # 不进快档就退化成「全量才跑到」（#370）。
  tests/test_script_objections.py
  # 常识质检的合法来源口径（#401 AC3）：上游产物进判官请求、无依据新增仍判 error。
  # 旧文件不在快档，但这两条是本票的核心守卫，约 0.3s，当场红比等全量便宜。
  tests/test_frame_sanity.py
  # 全片锁定卡透传通道（#404，约 1s）：登记/去重、三条路线真实写段入口逐字注入、
  # 无配乐置 N/A、缺陷按段轮转、只读请求块与常识质检合法来源——都是读产物/请求文本
  # 的秒级守卫；三条变异 film_lock_* 也打这组用例，漏挂就退化成「全量才跑到」。
  tests/test_film_lock.py
  # 新主干平行链（#406，约 3s）：链序/逐镜产物/开关校验/旧链不断的端到端口径——
  # 慢一档就退化成「全量才跑到」（#370 同族）。
  tests/test_mainstream_pipeline_406.py
  # 文生写词口径切换（#408，约 3s）：锁定句逐字注入、声音进逐镜、整片停用与
  # 旧链不变的端到端口径——与 #406 同族，慢一档就退化成「全量才跑到」（#370）。
  tests/test_mainstream_per_shot_408.py
  # 任务编排路线能力表迁移的等价回归（#457，约 2s）：描述符字段扰动证明
  # `api.jobs` 的分支真的从 `route_capabilities` 读数、九路线矩阵钉住行为不变；
  # 不挂快档就退化成「全量才跑到」（#370 同族）。
  tests/test_api_jobs_route_capabilities_457.py
  # 主流面×帧变体复合谓词矩阵与未知组合回落（#466，约 0.3s）：手写九行字面期望钉住
  # `route_query` 两谓词与读取的两个字段（主流面/帧变体）——任一格漂移即红（其余
  # 字段漂移不触此矩阵）；秒级纯函数守卫，不挂快档会退化成全量才跑到（#370 同族）。
  tests/test_route_query_predicates_466.py
  # QC 三门与人工卡口（#407，约 5s）：判定层纯函数 + 检查点停顿/阻断拦截/
  # 定向返工走工作台最高接缝——与 #406/#408 同族，慢一档就退化成「全量才跑到」。
  # 本票新增的六段式分流与双向对账登记用例同住此文件（#424），已有登记一并覆盖。
  tests/test_qc_gates_407.py
  # 六段式分段校验与单段直出双口径（#424 登记用例所在文件，实测约 1.5s）：
  # 双口径判定点「不改来源」这条边界新登记在此，整文件是秒级纯函数守卫，
  # 不挂快档就退化成「全量才跑到」（#370 同族）——故整文件挂入而非只挑一例。
  tests/test_ref_segments.py
  # ref 带意见改词与保留面断言（#425）：纯函数逐节拒写（五节＋锁死声明各钉一例）
  # 与工作台两档端到端——变异 ref_rewrite_* 两条打这两个文件，漏挂则退化成
  # 「全量才跑到」（#370 同族）。
  tests/test_ref_segment_revision.py
  tests/test_api_segment_ref_loop.py
  tests/test_mainstream_qc_checkpoints_407.py
  # 圆桌与声音下线（#409，约 4s）：链面/盘面/出站三面机检——与 #406 同族。
  # ref 与 r2v 共用素材规则（#448）：硬上限 4/更低推荐目标/优先级排序/先舍道具与
  # 官方 9 图外部契约独立——纯函数秒级守卫，不挂快档就退化成全量才跑到（#370 同族）；
  # 两条变异 material_hard_limit_widened_to_official_nine / material_priority_order_swapped
  # 也打这组用例。
  tests/test_material_rules.py
  tests/test_mainstream_roundtable_sound_retired_409.py
  # 整片组装出口删除（#410，约 3s）：链面/盘面/出站三面机检——与 #406 同族，
  # 慢一档就退化成「全量才跑到」（#370）。含旧链收尾代理这条最贵接缝同一条断言，
  # 不在这里挂就是给禅意留后门（2026-12-13 #410 收口复审同形）。
  tests/test_mainstream_whole_film_retired_410.py
  # 状态单边字段契约（#334/#410 复审）：两条墓碑用例保证已删字段与已删工厂
  # 不复活——原先只在 full 跑，#410 删符号后 fast 全绿、full 才炸（复审阻断项）。
  tests/test_state_single_sided_fields.py
  # 已删符号墓碑扫描（retro 2026-12-14）：#405 八票删符号后残引用在 full 才爆的
  # 同形事故从秒级拦——本条考的是「扫描器坏了也不红」自检，不是全量条目。
  tests/test_retired_symbol_guard.py
  tests/test_roundtable_retired_435.py
  # 旧链整链/开关/状态镜像键/旧角色配置/前端旧链面退役守卫（#435）：与圆桌退役守卫同批挂快档。
  tests/test_legacy_chain_retired_435.py
  # 阶段二墓碑删净与向导文案退役守卫（#436）：run_stage2/stage2_checkpoint 缺席、
  # 向导 STRING 面零禁字、NODE_LABELS 零死标签——漏挂只在全量才炸（#370 同族）。
  tests/test_tombstone_retired_436.py
  # 节点清单契约（#415 / spec #414 共享章）：链常量→清单覆盖、jobs 发出节点反查、
  # 前端不许手抄标签表三面——都是读源码/端点的秒级守卫，前端手抄表复活这里当场红。
  tests/test_node_manifest.py
  # 路线能力表只读端点契约（#462 / spec #455 交付切片 3）：响应形状、九行描述符
  # 字段同形（含旧 L2VA selectable=false）、只读不落盘与契约/生成类型同步——纯
  # TestClient 秒级守卫（约 1s），漏挂则端点契约漂移退化成全量才跑到（#370 同族）。
  tests/test_api_route_capabilities.py
  # #437 retro：动作类契约与阶段 1 产物契约的旧断言曾在收尾全量才炸出 4 条
  # （#450 改镜头表审 revise 语义后），两份合计实测约 10 秒，进快档当场红。
  tests/test_api_action_items.py
  tests/test_api_stage1_artifacts.py
  # 进度事件字段与完成态快照（#416 / spec #414 共享章）：事件面（新计数/三新状态）、
  # 快照面（折叠投影＋跨 job 累计＋重放补齐）、发射点（序号/总数现推自本次计划的
  # 链、skipped/failed/waiting_checkpoint 真信号）三面都是走假管线的秒级守卫——
  # #418 切「所选链」后如果这里钉死链常量，这条当场红。
  tests/test_progress_nodes.py
  # 重跑计划与节点截断续跑切链（#418 / spec #414 共享章）：计划面（所选链现推、无判据
  # 回退旧链、落链外拒绝）、续跑面（stage1_resume 链外 unknown_node）与执行面
  # （假管线 revise 的应跑总数取重跑切片）——#416 的跨票约束在这里兑现，慢一档就
  # 退化成「全量才跑到」（#370 同族）。
  tests/test_chain_cut_rerun_418.py
  # I2VA 入链（#419 / spec #414 base 首帧章）：选链扩口（base 三档唯一判据）、
  # 帧词条件节点位置与条件判据、步进机两档帧待办、开场/桥接两处读图关闭与官方
  # 段锚行逐字保留——都是秒级纯函数与节点工厂守卫，放行面慢一档就退化成全量才跑到。
  tests/test_i2va_mainstream_419.py
  # base I2VA 逐镜首帧词与帧锚归一化（2026-12-16 验收缺陷修复）：归一/检查纯函数、
  # QC 锚行阻断、逐镜节点请求与消息、桩管线闭环与「第 N 镜首帧重出」——约 2 秒，
  # 放全量会让真实会话混出无锚行却到验收才露头。
  tests/test_i2va_per_shot_firstframe.py
  # 导演台文生入链（#426）：选链只放行 t2v 一格（创建口/链现推/清单 modes 三面）
  # 与图外规划写段幂等两跳——与 #406/#415 同族，慢一档就退化成「全量才跑到」。
  tests/test_director_t2v_mainstream_426.py
  # 导演台图生双门与读图两关（#428）：选链放行 i2v 一格、帧词批准门/先图后词闸
  # 分列点名、硬切起点以首帧词文本为准——都是秒级纯函数与假管线守卫。
  tests/test_director_i2v_mainstream_428.py
  # 导演台首尾帧双批准门与读图三关（#430）：选链放行 fl2v 一格、段首帧词/段尾帧词
  # 两门分列点名、尾帧词生产读图关闭——秒级判据与假管线守卫（#370 同族）。
  tests/test_director_fl2v_mainstream_430.py
  # 导演台 fl2v 打包验收面、两档重出与换图三档（#431）：打包只带开场双图与缺图
  # 点名、段首帧/段尾帧两档重出只动本段、换图三档半径双向钉（新鲜审批卡＋段行
  # 推离 passed＋未动段逐字不变）与旧批 supersede——端到端守卫，慢一档就退化成
  # 全量才跑到（#370 同族），故整文件挂入。
  tests/test_director_fl2v_image_swap_redo_431.py
  # 导演台 i2v 换图两档与首帧词定向重出（#429）：两档半径双向钉（只废本段＋
  # 未动段逐字不变）、准入拒绝三面、旧批 supersede 与真实重出带底稿语义——
  # 端到端守卫，慢一档就退化成全量才跑到（#370 同族），故整文件挂入。
  tests/test_director_i2v_image_swap_firstframe_429.py
  # 导演台多参入链最后一格与素材格同格（#432）：选链放行 r2v、拦截只拒不存在
  # 组合且文案从放行集派生、素材格与 ref 同一格定义——秒级判据守卫（#370 同族）。
  tests/test_director_r2v_mainstream_432.py
  # r2v 素材替换只废引用段（#434）：假管线三段现场钉「引用集 == 作废集」双向、
  # 未引用段段文件/子集/段行逐字节不变、失败文案点名——端到端守卫，慢一档就退化
  # 成全量才跑到（#370 同族），故整文件挂入而非只挑一例。
  tests/test_api_director_r2v_replace_asset.py
  # FL2VA 双帧收敛（#421 / spec #414 base 首尾帧章）：双帧齐备一处显式查（构造/
  # 建包/结果层三面）、末段尾帧读图关闭与落点承诺、降级矩阵纯函数逐格——都是
  # 秒级守卫且配三条专属变异（dual_frame_*/final_segment_*/downgrade_matrix_*），
  # 放行面慢一档就退化成全量才跑到（#370 同族）。
  tests/test_fl2va_dual_frame_421.py
  # FL2VA 单帧定向重出纯逻辑（#422）：合并只换一侧（引用不换的结构保证）与帧词意见
  # 拦截（点名归属唯一判据）两面都是秒级纯函数守卫——放行面慢一档就退化成
  # 全量才跑到（#370 同族）。
  tests/test_fl2va_single_frame_422.py
  # FL2VA 单帧定向重出接线（#422）：检查点两档触发面与续段合并面走真实/桩两条端到端
  # 路径（秒级假模型/假管线）——放行面慢一档就退化成全量才跑到（#370 同族）。
  tests/test_fl2va_single_frame_redo_422.py
  # 整片根帧词改词入口（#452）：导演台 i2v/fl2v 与 base FL2VA/L2VA 的单帧重出矩阵、
  # 真实/桩路径只换点名根文件、单帧变体拒绝另一帧、失败保留原根词与逐镜词——端到端
  # 用例约数秒（假模型/假管线），漏挂则导演台根帧词入口回退只能在实跑时撞见。
  tests/test_root_frame_prompt_revision_452.py
  # 单帧重出反馈进帧节点（#454）：真实 base FL2VA 现场触发语句走真图真落盘，钉住
  # 帧节点请求逐字带本轮修订、只换一帧与定向台账 active_revisions——端到端约秒级，
  # 漏挂则反馈丢失只能等真实验收才露头（#370 同族）。
  tests/test_single_frame_redo_feedback_454.py
  # 混形状逐镜词身份破裂误报（#454）：真实 director i2v 首轮现场数据（3341 字节
  # shot1 + 真 shot2/3 + 24 条锁定句）纯函数毫秒级守卫——混形状逐条按自身形状
  # 取锁定范围、在场句不误报、缺句仍拦与段条目不放宽（#370 同族）。
  tests/test_mixed_shape_identity_break_454.py
  # verify-workbench helper 证据轮次命名（retro 2026-12-17）：同名证据换 -r2/-r3
  # 不覆盖前一轮——纯函数毫秒级守卫，漏挂则旧证据被覆盖的老缺陷只能靠实跑撞见。
  tests/test_verify_workbench_helper.py
  # identity_break 装饰节头与重复锁定句（#449 硬核 bug 回归）：纯函数毫秒级，
  # 钉住真实 r2v 会话的装饰节头定位、确定性注入、逐条去重与全量锁定句硬要求；
  # 漏挂则修复回退只能等真实验收会话才露头（#370 同族）。
  tests/test_identity_break_decorated_headers_449.py
  # 无冒号 Markdown 节头与存量逐镜词锁定自愈（#455）：真实第 9 镜形态纯函数
  # 守卫＋桩管线真实 API/落盘自愈闭环——毫秒到秒级，漏挂则旧会话第 9 镜仍被
  # identity_break 拦死且无回归（#370 同族）。
  tests/test_lock_repair_markdown_heading_455.py
  # 旧终端向导退役提示（#447）：无参向导 / --brief / 子命令三面启动 stdout 冒烟+
  # 退役提示变异专属用例所在文件——毫秒级，漏挂则提示被删只能在全量才露头（#370 同族）。
  tests/test_legacy_wizard_retirement_447.py
  # 路线能力表迁移等价回归（#459）：AST 裸模式比较守卫与创建/假管线/台账/会话
  # 读回等价均为秒级，漏挂则判据漂移只在全量才露头（#370 同族）。
  tests/test_route_capability_migration_459.py
  # 工作台活跃源码裸路线 mode AST 守卫（#464，父规格 #455）：注入裸比较报红、豁免
  # 路径不报、基线增加失败、跳过/未安装显式不计 PASS，全为毫秒级纯 AST/临时仓库
  # 用例——漏挂则新写回 mode == "ref" 只能等人工复审撞见（#370 同族）。
  tests/test_route_mode_ast_guard.py
)

# 变更集＝「工作区 ∪ 本分支相对 main 的已提交改动」（retro 2026-11-14）。
# 为什么不能只看工作区：**提交后再跑 fast 是验收前的常见动作**，`git diff HEAD` 此时
# 为空，类型/前端/契约守卫会静默跳过。#253 的复审代理因此拿到假绿，拆回 main 后 full
# 才炸出 3 个 mypy 错。三点差集把本分支的提交也算进来；在 main 上它为空，只退化成
# 工作区（与旧行为逐位相同）。CI 的浅检出可能没有 main 引用，同样回落。
changed_paths() {
  local base
  base=$(git merge-base HEAD main 2>/dev/null || true)
  {
    if [ -n "$base" ]; then
      git diff --name-only --diff-filter=ACMR "$base" HEAD -- "$@"
    fi
    git diff --name-only --diff-filter=ACMR HEAD -- "$@"
    git ls-files --others --exclude-standard -- "$@"
  } | sort -u
}

# lint 只查**改动过的** src/*.py：ruff 未入库，且全仓历史告警会一次性刷屏；
# 改动文件的范围在提交/合并时最相关，也足以拦住新引入的机械错误。
# ruff 未安装时打印提示并放行——安装由用户本人执行（uv add --dev ruff）。
lint_changed() {
  if ! ruff_available; then
    echo "[check] lint: ruff 未安装，跳过（安装由用户执行：uv add --dev ruff）"
    return 0
  fi
  local files
  # tests/ 也查：2026-11-02 扩到全仓时，tests 里还躺着 34 条（含一条 F821
  # 「赋值前引用」）。只查 src 等于把一半代码排除在机械检查之外。
  # scripts/ 也查（retro 2026-11-10）：#226 里 accept_d3.py 带着 F541 进了提交，
  # 因为验收驱动器不在任何 lint 范围；只查改动文件，历史告警（accept_140、
  # measure_seam_motion 各一条）不会一次性刷屏。
  # 未跟踪文件也算「改动」（retro 2026-11-13）：`git diff HEAD` 看不见新建文件，
  # 于是每一个新加的 .py 都从 lint 与 mypy 底下溜过去，直到提交之后才第一次被看见
  # （实测：新建的 scripts/start_web.py 在盘上，check.sh fast 打印「没有改动」）。
  files=$(changed_paths src tests scripts | grep -E '\.py$' || true)
  if [ -z "$files" ]; then
    echo "[check] lint: 没有改动的 src/tests/scripts 下的 .py，跳过"
    return 0
  fi
  echo "[check] lint: ruff check（改动文件）"
  # shellcheck disable=SC2086 - 文件名按行拆分是刻意的（路径不含空格是本仓约定）
  "$PY" -m ruff check $files
}

# 跑长检查之前先确认工作区干净（retro 2026-11-27）：变异检验的做法是「改一行源码
# → 跑用例 → 还原」，`finally` 只在进程能走完时成立。上一次会话进程被整体杀掉，
# 一行变体就留在了 `director/prompts.py` 里，一个小时后才在下一次全量里炸出来，
# 而且报的是另一条不相干的锚点失败——排查绕了一大圈。锁文件同理记下「上一档没跑完」。
run_workspace_guard() {
  local dirty lock
  dirty=$(git status --porcelain -- src/ 2>/dev/null || true)
  if [ -n "$dirty" ]; then
    echo "[check] 工作区在 src/ 下有未提交改动——可能是上次变异检验被中断留下的" >&2
    printf '  %s\n' $dirty >&2
    echo "  确认这些改动是有意的（那就先提交/stash），或 \`git checkout -- <path>\` 还原后重跑。" >&2
    return 1
  fi
  lock="$(git rev-parse --git-dir 2>/dev/null)/check-incomplete"
  if [ -f "$lock" ]; then
    echo "[check] 上一次长检查没有正常收尾（$(cat "$lock" 2>/dev/null)），先确认工作区干净。" >&2
    rm -f "$lock"
  fi
}

# f-string 冒充 docstring：ruff 的 F 规则不抓（2026-11-01 实测 All checks passed），
# 而全量测试也照绿——``__doc__`` 变 None 没有任何现有守卫会报。见脚本自己的 docstring。
run_docstring_guard() {
  echo "[check] 结构守卫：文档字符串不许写成 f-string"
  "$PY" scripts/check_docstring_shape.py src
}

# 行尾：变更集里的 Python 文件不许新引入 CRLF（retro 2026-12-12，spec #394）：
# patch 往返把新增行翻成 CRLF 写进提交，混合行尾后续一路假改。判据是索引 blob 与
# HEAD blob 的 CRLF 行数差，只查变更集——存量整篇 CRLF、autocrlf 检出都不误伤。
# 变更集为空时脚本直接放行（无参数即零 offenders）。
run_line_ending_guard() {
  echo "[check] 结构守卫：变更集 Python 文件不许新引入 CRLF 行尾"
  # shellcheck disable=SC2086 —— 文件名按行拆分是刻意的（仓约定路径不含空格）。
  local files
  files=$(changed_paths src tests scripts | grep -E '\.py$' || true)
  [ -n "$files" ] || return 0
  "$PY" scripts/check_line_endings.py $files
}

# mypy：2026-11-02 起覆盖全仓（72 个文件零错误）。未安装时提示并放行——安装由
# 用户本人执行（全局规则：下载一律由用户做）。**full 档必须跑它**：类型守卫不进
# full 就等于没有（CI 也一样，见 .github/workflows/ci.yml）。
run_types() {
  if ! "$PY" -m mypy --version >/dev/null 2>&1; then
    echo "[check] types: mypy 未安装，跳过（安装由用户执行：uv add --dev mypy）"
    return 0
  fi
  echo "[check] types: mypy（全仓）"
  "$PY" -m mypy
  # scripts/ 走「改动的文件」（retro 2026-11-10）：验收驱动器原先完全在 mypy 之外，
  # #226 里 accept_d3.py 的 arg-type 错误只能靠复审手跑才发现。历史脚本还有存量
  # 错误，所以只查改动过的，不把整目录并进配置。
  local script_files
  # 同样要带上未跟踪文件（retro 2026-11-13）：新建的脚本在提交前也得过一遍类型。
  script_files=$(changed_paths scripts | grep -E '\.py$' || true)
  if [ -n "$script_files" ]; then
    echo "[check] types: mypy（改动的 scripts）"
    # shellcheck disable=SC2086 - 文件名按行拆分是刻意的（路径不含空格是本仓约定）
    "$PY" -m mypy $script_files
  fi
}

# 类型守卫进快档（retro 2026-11-13）：#252 七张票逐票 `fast` 全绿，拆回 main 跑
# `full` 才炸出三处 `ActionItemOut | None`——类型错误在实现切片里本可以当场红。
# mypy 全仓热缓存约 2.5s，只在 src 有改动时跑，其余提交不被拖慢。
run_types_if_src_changed() {
  local files
  files=$(changed_paths src | grep -E '\.py$' || true)
  [ -n "$files" ] || return 0
  run_types
}

# 前端守卫（retro 2026-11-09）：前端原先只在 CI 有 lint/typecheck，本地提交坏 TS 不会红。
# 装了依赖才跑（未装像 ruff 一样提示跳过）；fast 档只在「前端有改动」时触发，其余提交
# 不被拖慢。用 frontend/node_modules/.bin 直调，绕开 npx pnpm 解析错版本（实测会去拉 12.x）。
#
# Prettier --check 是 2026-11-10 #225 retro 补的：CI 的 frontend-quality 一直有
# `format:check`，本地没有——main 因此红了好几次而没人看见。它与 eslint 不同：
# 只判格式，秒级，所以放在同一档。
frontend_ready() {
  local frontend=$1
  # 判据是**可执行入口**而不是目录存在：目录联接被误删后会留下一个空的
  # `node_modules`，`-d` 仍为真，守卫会跑进 `./node_modules/.bin/eslint` 并报
  # "No such file or directory"——把「依赖没装」误报成代码坏了（2026-11-10 实测）。
  [ -e "$frontend/node_modules/.bin/eslint" ] \
      && [ -e "$frontend/node_modules/.bin/vue-tsc" ] \
      && [ -e "$frontend/node_modules/.bin/prettier" ] \
      && [ -e "$frontend/node_modules/.bin/tsc" ] \
      && [ -e "$frontend/node_modules/.bin/vitest" ]
}

run_frontend_guard() {
  local force=${1:-false}
  local root frontend
  root=$(git rev-parse --show-toplevel)
  frontend="$root/frontend"
  if ! frontend_ready "$frontend"; then
    echo "[check] frontend: 跳过（前端依赖未安装或不完整：cd frontend && npx pnpm@11.7.0 install）"
    return 0
  fi
  if [ "$force" != true ] && [ -z "$(changed_paths frontend)" ]; then
    echo "[check] frontend: 没有前端改动，跳过"
    return 0
  fi
  echo "[check] frontend: eslint + prettier --check + vue-tsc + e2e 类型"
  ( cd "$frontend" && ./node_modules/.bin/eslint . )
  # 与 CI 的 `pnpm run format:check` 同一条命令（`.prettierignore` 已排除 generated.ts
  # 与构建产物）。
  ( cd "$frontend" && ./node_modules/.bin/prettier --check . )
  ( cd "$frontend" && ./node_modules/.bin/vue-tsc --noEmit )
  # e2e 不在主 tsconfig 的 include 里（配置/规格文件的类型由 Playwright 转译，不做
  # 类型检查）：retro 2026-11-10 补独立 tsconfig.e2e.json，别让 e2e 成为类型盲区。
  ( cd "$frontend" && ./node_modules/.bin/tsc --noEmit -p tsconfig.e2e.json )
}

# 前端单测（retro 2026-11-15）：CI 的 frontend-quality 跑 `pnpm run coverage`（含 vitest），
# 本地 `full` 原先只做 lint/typecheck——组件用例红着，`full` 仍会绿。2026-11-15 spec #274
# 的 217 条前端用例就是人工另跑才看到的。vitest 约 3 秒，只放进 full/frontend 档；
# fast 档留在秒级且避开工作树共用 `node_modules/.vite` 缓存的已知坑。
run_frontend_tests() {
  local root frontend
  root=$(git rev-parse --show-toplevel)
  frontend="$root/frontend"
  if ! frontend_ready "$frontend"; then
    echo "[check] frontend-tests: 跳过（前端依赖未安装或不完整：" \
         "cd frontend && npx pnpm@11.7.0 install）"
    return 0
  fi
  echo "[check] frontend-tests: vitest run（与 CI 的 pnpm run coverage 同一批用例）"
  ( cd "$frontend" && ./node_modules/.bin/vitest run )
}

# 契约守卫（retro 2026-11-10）：OpenAPI 与前端生成类型的 drift 原先只在 CI 有，
# D2 验收时还要手跑两条命令才拿得到 AC14 的证据。这里把同一套判据搬进本地：
# 导出/生成必须与**工作区里的文件**逐字节一致；装了前端依赖再生成 TS 并比。
# 生成失败/漂移都算红——契约是类型链的源头，看着绿而实际分叉比直接报错更贵。
#
# 为什么比工作区文件、不比 HEAD（2026-11-10 #223 实测）：开发期契约改动还没提交时，
# `git diff --exit-code` 必然红，把「未提交」误报成「漂移」，白跑一轮全量。
# 「提交后的文件是否与代码一致」由 CI 的 git diff --exit-code 负责（ci.yml 已有）。
run_contract_guard() {
  local root frontend git_dir exported generated
  root=$(git rev-parse --show-toplevel)
  frontend="$root/frontend"
  # 临时文件放 git 目录：不在工作区，不会被别的守卫或 git status 看见。
  # 取 ``--absolute-git-dir`` 而不是 ``$root/.git``：工作树里的 ``.git`` 是
  # **一个文件**（指向主仓 gitdir 的链接），在它下面 mkdir 会直接 FileExistsError。
  # 也不能用 ``--git-dir``：主树里它返回相对的 ``.git``，而下面两个消费者
  # （python 导出 / frontend 下的 node 生成器）工作目录不同，相对路径会各自解析到
  # 错误位置（2026-11-11 #228 复审实测：主树契约守卫报 frontend/.git/... 不存在）。
  git_dir=$(git rev-parse --absolute-git-dir)
  exported="$git_dir/contract-check.$$.json"
  generated="$git_dir/generated-check.$$.ts"
  echo "[check] contracts: 重新导出 OpenAPI 并与工作区文件比对"
  "$PY" "$root/scripts/export_openapi.py" --out "$exported"
  if ! cmp -s "$exported" "$root/contracts/openapi.json"; then
    echo "[check] contracts: 导出结果与 contracts/openapi.json 不一致（改了契约没重导）：" >&2
    diff -u "$root/contracts/openapi.json" "$exported" | head -40 >&2 || true
    rm -f "$exported"
    return 1
  fi
  rm -f "$exported"
  if ! command -v node >/dev/null 2>&1 \
      || [ ! -e "$frontend/node_modules/openapi-typescript" ] \
      || ! frontend_ready "$frontend"; then
    echo "[check] contracts: 跳过 TS 生成（node 或前端依赖未就绪）"
    return 0
  fi
  ( cd "$frontend" && node scripts/generate-api.mjs "$generated" >/dev/null )
  if ! cmp -s "$generated" "$frontend/src/api/generated.ts"; then
    echo "[check] contracts: frontend/src/api/generated.ts 与契约不一致（重新生成后有差异）：" >&2
    diff -u "$frontend/src/api/generated.ts" "$generated" | head -40 >&2 || true
    rm -f "$generated"
    return 1
  fi
  rm -f "$generated"
}

# 守卫变异检验（2026-11-10 #225 retro）：CI 的 check job 一直跑它，本地 `full` 没跑。
# 后果实测：main 上 `cancel_ignored_at_node_boundary` 的锚点从 #219 起出现 3 次，
# 变异静默失效、CI 连红数次，本地毫无感知。它慢（约 2 分钟），所以只进 full。
run_mutations() {
  echo "[check] mutate: 守卫变异检验${MUTATION_ARGS:+（参数：${MUTATION_ARGS[*]}）}"
  # 变异会改源码再还原：跑之前确认工作区干净，并留一个「没跑完」的标记（retro
  # 2026-11-27）。标记在正常收尾时删掉；进程被杀就留在那，下一次任何一档都会提醒。
  run_workspace_guard
  local lock
  lock="$(git rev-parse --git-dir)/check-incomplete"
  echo "mutate（pid $$，$(date '+%Y-%m-%d %H:%M:%S')）" > "$lock"
  # ``-u``：重定向到文件时 Python 默认块缓冲，等待期只能看到「开始」一行（2026-11-13
  # 实测：用户问「为什么 10 分钟」时没有任何进度可读）。脚本自己逐条打印耗时。
  #
  # 参数必须透传（retro 2026-11-27）：``mutation_check.py`` 自带 ``--only <name>``，
  # 但这一档原先把它吞了——想单验一条守卫却起了全套 238 条，占满十分钟、被当成长
  # 检查后台化，随后与别的检查并行跑，两个进程同时改源码并各自还原，撞出假红与脏
  # 工作区。``--`` 分隔符去掉后再传，``mutate --only x`` 与 ``mutate -- --only x`` 同义。
  local rc=0
  "$PY" -u scripts/mutation_check.py "${MUTATION_ARGS[@]}" || rc=$?
  rm -f "$lock"
  return "$rc"
}

run_fast() {
  echo "[check] fast: ${#FAST_TESTS[@]} 个结构守卫文件"
  report_timeout_guard
  "$PY" -m pytest -q "${FAST_TESTS[@]}"
  run_docstring_guard
  run_line_ending_guard
  lint_changed
  run_types_if_src_changed
  run_frontend_guard false
  # 只有改了契约相关路径才跑：每次提交都导出会把快档拖慢，而契约漂移只可能由
  # src/契约/生成链的改动引入（整个 src 都算：路由的 schema 也可能来自 store 模型）。
  if [ -n "$(changed_paths src/minimax_h3_prompt contracts frontend/src/api frontend/scripts)" ]; then
    run_contract_guard
  fi
}

# 基线哈希重算（retro 2026-11-03）：`tests/test_base_prompt_bytes.py` 的常量在并行
# 分支上会各改各的，合并时必冲突，冲突后方要手跑一段带导入路径的 python 才能拿到
# 合并后的真实值。一个子命令把这段查表变成一条命令——基线仍要人显式更新。
run_rehash() {
  local role=${1:-frame_prompt_engineer}
  local src_dir
  src_dir="$(pwd -W 2>/dev/null || pwd)/src"
  echo "[check] rehash: $role 的 sha256（更新基线用）"
  PYTHONPATH="$src_dir${PYTHONPATH:+:$PYTHONPATH}" "$PY" -c \
    'import hashlib, sys; from minimax_h3_prompt.agents import load_role_prompt; print(hashlib.sha256(load_role_prompt(sys.argv[1]).encode("utf-8")).hexdigest())' \
    "$role"
}

# 唯一的结论行：`| tail -N` 这类管道会把退出码吞掉，曾经把红的检查显示成绿
# （2026-11-01 漏看一次 collection error，AGENTS.md 因此留了一段 PIPESTATUS 咒语）。
# 结论行让「最后一行」自己就是判据，不用再让每个人记那串咒语。
MODE="${1:-fast}"
shift || true
# 档位之后的多余参数只给变异那一档用（``--only <name>``）；``--`` 分隔符去掉，
# 好让 ``mutate --only x`` 与 ``mutate -- --only x`` 同义（retro 2026-11-27）。
MUTATION_ARGS=()
for arg in "$@"; do
  [ "$arg" = "--" ] && continue
  MUTATION_ARGS+=("$arg")
done
trap 'rc=$?; echo "[check] ${MODE}: FAIL（退出码 ${rc}）" >&2; exit "$rc"' ERR

case "$MODE" in
  fast)
    run_fast
    ;;
  full)
    echo "[check] full: 全量测试"
    run_workspace_guard
    report_timeout_guard
    "$PY" -m pytest -q
    run_docstring_guard
  run_line_ending_guard
    lint_changed
    run_types
    # full 是交验收/推送前的最后一关：前端与契约漂移必须在这里一起看到，不能留着
    # 等 CI 才红（2026-11-10 实测：full 绿而 CI 的前端/契约 job 红）。
    run_frontend_guard true
    run_frontend_tests
    run_contract_guard
    # 变异放最后：它最慢，前面的红先停，不白等两分钟。
    run_mutations
    ;;
  frontend)
    run_frontend_guard true
    run_frontend_tests
    ;;
  lint)
    if ! ruff_available; then
      echo "[check] lint: ruff 未安装，跳过（安装由用户执行：uv add --dev ruff）"
      exit 0
    fi
    echo "[check] lint: ruff check src tests scripts"
    "$PY" -m ruff check src tests scripts
    ;;
  clean)
    # 干净环境（retro 2026-11-02）。2026-11-12 起测试**默认**就隔离本机 .env，
    # 这一档因此与 full 等价；保留它是因为推送前的习惯命令与 CI 口径都指向这里，
    # 也保留 H3_TEST_NO_ENV 这个兼容别名（现在与默认行为相同）。
    echo "[check] clean: 干净环境（无 .env / 无模型环境变量）下跑全量"
    run_workspace_guard
    report_timeout_guard
    H3_TEST_NO_ENV=1 "$PY" -m pytest -q
    run_docstring_guard
  run_line_ending_guard
    run_contract_guard
    ;;
  mutate)
    # 变异检验（体检 P6）：守卫测试必须真的会咬人。不需要额外依赖。
    run_mutations
    ;;
  types)
    run_types
    ;;
  coverage)
    if ! "$PY" -m coverage --version >/dev/null 2>&1; then
      echo "[check] coverage: coverage 未安装，跳过（安装由用户执行：uv add --dev coverage）"
      echo "[check] ${MODE}: SKIP"
      exit 0
    fi
    echo "[check] coverage: 全量测试 + 分支覆盖（只度量，不设门槛）"
    report_timeout_guard
    "$PY" -m coverage run -m pytest -q
    "$PY" -m coverage report
    ;;
  worktree)
    # 2026-11-04 #157 实测：add 产生 docs/docs、remove 被自己的刷新拦住——脚本是
    # /implement-spec 并行的骨架，却没有会跑的用例。全量测试也会收这条（tests/）。
    echo "[check] worktree: 工作树生命周期冒烟"
    "$PY" -m pytest -q tests/test_worktree_script.py
    ;;
  rehash)
    run_rehash "${2:-frame_prompt_engineer}"
    ;;
  *)
    echo "用法: $0 [fast|full|lint|frontend|mutate|types|coverage|clean|worktree|rehash [角色名]]" >&2
    printf '[check] %s: SKIP（无此档位）\n' "$MODE" >&2
    exit 2
    ;;
esac

trap - ERR
echo "[check] ${MODE}: PASS"
