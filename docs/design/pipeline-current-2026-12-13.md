# 现行管线流程图（供改图重构）

> 基于当前代码实测绘制：主管线节点列表在 `src/minimax_h3_prompt/graph/pipeline.py` 的 `_STAGE1_CHAIN` / `_STAGE2_CHAIN`，条件产出判据在 `brief_parser`，节点请求拼装在 `graph/nodes.py`。改图时直接改本文件下方 Mermaid 图与注释即可；结构改完后，另行确认再动代码（本文件只是底稿，不入库、不触发重构）。

## 一、Mermaid 图（可修改版）

```mermaid
flowchart TD
    A[起步澄清 + 主题] --> B[制片<br/>production_plan]
    A --> B[导演<br/>director_brief]
    A --> B[编剧<br/>script 分场剧本]
    B --> C{创意圆桌<br/>制片‖导演‖编剧 persona<br/>含质量判据门}
    E --> F{设计三并行<br/>人物‖背景‖道具}
    F --> G[美术统筹<br/>art_design + 全片锁定卡]
    G --> H{资产图提示词三并行<br/>人物‖道具‖场景<br/>仅产资产图路线}
    H --> I[分镜<br/>shot_table]
    I --> J{镜头评审会 ‖ 身份一致性会}
    J --> K{摄影指导 ‖ 参考一致性<br/>参考一致性仅产资产图路线}
    K --> L{关键帧生图提示词<br/>首/尾帧<br/>仅要关键帧路线}
    L --> M[声音设计 ‖ 配乐]
    M --> N[阶段1 生图常识 QA<br/>有界]
    N --> O[阶段2 组装<br/>prompt_engineer]
    O --> P[质检精修环<br/>有界 Python 层]
    P --> Q[终检收尾<br/>确定性格式修复]
    Q --> R[三路分叉<br/>base 首尾帧链 / ref 多参 / director 导演台]

    classDef rt fill:#fff3cd,stroke:#d9a400;
    classDef par fill:#d4edda,stroke:#28a745;
    classDef cond fill:#e2e3e5,stroke:#6c757d;
    class D,J rt;
    class F,H,K,M par;
    class H,K,L cond;
```

## 二、节点清单（与代码对应）

阶段 1 主链在 `_STAGE1_CHAIN`，阶段 2 在 `_STAGE2_CHAIN`；三条路线共用同一条链，差异只在条件产出与阶段 2 之后的组装方式。

| # | 节点（中文） | 代码名 | 产物字段 | 说明 |
|---|---|---|---|---|
| 1 | 制片 | `producer` | `production_plan` | 读简报，给制作计划 |
| 2 | 导演 | `director` | `director_brief` | 读简报＋制作计划，给导演阐述 |
| 3 | 创意圆桌 | `creative_rt` | `creative_lock` | 制片‖导演‖编剧讨论 persona 发言，主持人收束；唯一开质量判据门（#402），未到最后一轮缺项则续轮并点名缺项 |
| 4 | 编剧 | `screenwriter` | `script` | 在圆桌**之后**才写分场剧本；异议块单独落 `script_objections` 后剥离 |
| 5 | 设计三并行 | `parallel_designers` | `character_design` / `background_design` / `prop_design` | 三设计师并发，各读同一份剧情约束（导演阐述＋创意锁定＋分场剧本）；产资产图路线额外切资产清单 |
| 6 | 美术统筹 | `art_director` | `art_design` ＋ `film_lock` | 单遍裁决；回复末尾机器可读块登记全片锁定卡的造型锁定与缺陷词表 |
| 7 | 资产图提示词三并行 | `parallel_image_prompts` | `character_image_prompts` / `prop_image_prompts` / `scene_image_prompts` | 条件节点：仅产资产图的路线（ref 与导演台 r2v）执行；按清单逐资产出词 |
| 8 | 分镜 | `storyboard` | `shot_table` | 读剧本＋美术设计＋三份设计，出镜头表；均分时长退回重试一次 |
| 9 | 镜头评审会 ‖ 身份一致性会 | `parallel_decisions`（`shot_rt` ‖ `identity_rt`） | `shot_review_lock` / `identity_lock` | 两场圆桌并发；镜头评审会三方为分镜/摄影/可生成性评审，身份会两方为美术统筹/参考一致性；均不带判据门 |
| 10 | 摄影指导 ‖ 参考一致性 | `parallel_visual`（`cinematographer` ‖ `reference_consistency`） | `visual_design` / `reference_lock` | 并发；参考一致性仅产资产图路线执行 |
| 11 | 关键帧生图提示词 | `fl2va_frame_prompts` | `fl2va_prompt_bundle` | 条件节点：仅要关键帧的路线（base 按变体、导演台 i2v/fl2v），ref 恒不产；内含自带质检重试环 |
| 12 | 声音设计 ‖ 配乐 | `parallel_sound` | `sound_design` / `music_design` | 并发 |
| 13 | 阶段 1 生图常识 QA | （Python 层有界环，图外） | 修订后的关键帧提示词 | 确定性校验驱动，最多 `max_qa_iterations` 轮；合法来源清单与修复环同源（导演阐述＋创意锁定＋全片锁定卡） |
| 14 | 阶段 2 组装 | `prompt_engineer` | `final_prompt` | 按路线模式组装最终 H3 提示词 |
| 15 | 质检精修环 | （Python 层有界环） | 修订后的 `final_prompt` | qa 角色给建议、组装器修正，最多 `max_qa_iterations` 轮；断点落 `stage2-checkpoint.json`；这是图外环不是图内节点 |
| 16 | 终检收尾 | `finalize` | 写回 `final_prompt` | 只做确定性格式修复，不产新报告 |

## 三、并行与条件细节（改图时注意）

- **并行只在组合节点内发生**：图本身保持线性，`parallel_designers`、`parallel_image_prompts`、`parallel_decisions`、`parallel_visual`、`parallel_sound` 五个组合节点内部并发，整图每个逻辑节点恰好执行一次。
- **三场圆桌**：创意圆桌（制片‖导演‖编剧，带判据门）、镜头评审会（分镜‖摄影‖可生成性评审）、身份一致性会（美术统筹‖参考一致性）；后两场在同一组合节点并发。三场发言者都是轻量讨论 persona（一句定位），不是真代理；收束产物都是锁定决策文本，不改动上游原文字段。
- **条件产出三判据**：资产图提示词、参考一致性只在产资产图路线执行；关键帧生图提示词只在要关键帧路线执行。节点在链上 ≠ 一定产出，判据唯一真源是 `brief_parser` 的三个函数，不要在改图时把它们写成裸模式比较。
- **全片锁定卡**在美术统筹节点建一次（造型锁定、排除清单、缺陷词表按段轮转、音乐意图），三条路线共用；写段时只读不写、逐字注入官方字段。改图若动美术统筹位置或改其产物形态，这张卡的登记与注入两端都要跟着动。
- **图外两环**（阶段 1 生图常识 QA、阶段 2 质检精修）都是 Python 层有界循环，不在 LangGraph 图内；图内另有两个内嵌小环：分镜均分时长重试、关键帧质检重试。重构时注意别把图外环误画成图内节点。
- **阶段 2 之后分三路**：base 走首尾帧链（组装三段式→逐段陪跑→拼片）、ref 走多参六段式（素材循环→逐段陪跑→拼片）、director 走导演台包（打包→逐段陪跑→交付包）。

## 四、改图说明

你改本文件第三节之上的 Mermaid 图即可，下面这些约定是为了改完后能无歧义地反推重构范围：

- 节点框改名、增删、改连线都算改动；虚线箭头表示"回改/回退"（当前图里没有回改边，圆桌只产锁定决策不回改上游）。
- 黄色是圆桌节点，绿色是并行组合，灰色是条件节点（按路线跳过时画虚线或标注"仅X路线"）。
- 改完后保留本文件原路径回供应商即可，不需要另附说明——我按你改后的图重新梳理节点顺序、输入口径与产物字段，再报重构方案等你批准。
