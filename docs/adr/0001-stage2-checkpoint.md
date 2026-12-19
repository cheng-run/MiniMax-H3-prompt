# 阶段 2 组装后落盘断点（stage2-checkpoint.json）

> **状态（2026-11-02 复核）**：仍生效。证据：`stage2_checkpoint.py:11`（`FILENAME`）、`graph/pipeline.py:396`（阶段 2 真接 load/save/clear）。
> **状态（2026-12-18 追加）**：已被取代——上行「仍生效」的证据已不存在：`stage2_checkpoint` 模块已从代码删除（#410/#436，全仓代码零命中），`graph/pipeline.py:396` 现是统一链 `_MAIN_STREAM_STAGE1_CHAIN` 的截断行。旧阶段 2 的「组装后落盘断点」随整片组装出口删除（#410）与旧链删除（#435）一并消亡；现行 base 主流三档没有阶段 2（逐镜文件即交付、终审即终态），导演台阶段 2 是规划＋逐段写词，续跑靠盘面判据 `director/plan.json` 已在就不重规划、`director/segment-NN.md` 已在就不重写（`_execute_director_stage2`），不用这份断点（见 ADR 0045 与 `CONTEXT.md`「项目流程总览」）。

阶段 2（最终提示词组装+质检）中，组装是最贵的一步（LLM 大上下文一次调用，实测可超 10 分钟）。崩溃后重跑要全部重来成本太高。决定在 `run_stage2` 组装完成后立刻把 `prompt_draft` 落盘为 `stage2-checkpoint.json`，质检循环每轮也更新；完整跑完即删除。崩溃后的重跑检测到该断点，直接跳过组装进入质检精修。

**考虑过并放弃**：

- **ETag 每 5 秒存一次 input/output**：测不出边际（崩溃点在 LLM 网络等待，不在进度计算），且写盘频率高但价值低。
- **把 prompt_engineer 拆成 shot_planner + 纯 Python 装配**：设计评审中被采纳过，但实现复杂度>收益——后续若拆分会单独出 ADR。
- **用数据库/SQLite 存进度**：杀鸡用牛刀，JSON 文件足够。

**_status 字段值**：`assemble_done`（组装完）→ `qa_round_N`（质检第 N 轮精修完）→ 文件删除（完整结束）。
