# MiniMax-H3 Prompt

为 **MiniMax-H3** 生成高质量视频提示词、并把需要成片的路线拆成可逐段执行的工具。

**现行入口是 Web 工作台**（根目录 `start_web.cmd` 或 `scripts/start_web.py`）。八条路线并存：
base 四档（T2VA / I2VA / FL2VA / ref）与导演台四模式（t2v / i2v / fl2v / r2v），共用统一阶段 1 链、按路线进入不同收尾
（`ref` 在阶段 1 节点内早退、审查卡为 `stage1_review`）。
用户本人实跑确认的基线仍是 base T2VA 与 base I2VA；其余六条路线已于 2026-12-19 按现行验收配方完成真实模型端到端重验（六条均有 `completed` 记录，未覆盖分支见 `.cursor/skills/verify-workbench/features/README.md`「2026-12-19 六路线实跑记录与验收 skill 评估」）。

逐路线流程、帧词矩阵与流程缺陷修复状态唯一汇总在
[docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md)；
领域术语与流程索引见 [CONTEXT.md](CONTEXT.md)「项目流程总览」节；
验收配方见 `.cursor/skills/verify-workbench/`。

**历史兼容说明**：旧终端向导已冻结，仅作历史与脚本残留入口（启动时提示退役），不作现行流程或验收入口，本文不再展示其命令。

## 当前状态（2026-12-19）

| 项 | 状态 |
|---|---|
| 八条路线 | base 四档与导演台四模式共用统一阶段 1 链；`is_mainstream_brief = not is_ref_mode`（ref 在阶段 1 节点内早退、审查卡不同） |
| 用户亲验基线 | base T2VA 与 base I2VA；其余六条路线已于 2026-12-19 按现行配方完成真实模型端到端实跑（六条 `completed`，fl2v 为单段 completed，多段双门与尾帧审批卡仍未实跑）；旧 `20261217-*` run 只作历史现场 |
| Web 工作台 | 建会话（含建前澄清）、两张主流卡、素材循环、段循环、导演台双门与交付闸门、设置页、SSE 实时进度、诊断包下载；桌面 EXE 复用同一套页面 |
| 路线收尾差异 | base 主流三档终审即 `completed`；base ref 全段通过自动拼 `final.mp4`；导演台全部段 `passed` 停 `director_delivery`，交成片与最终包后才归档 |
| 工程守卫 | `scripts/check.sh fast` / `full` / `clean` / `mutate` / `frontend`；`full` 另跑前端守卫、契约漂移与变异检验 |

## 八路线概要

| 路线 | 现行流程（一句话） |
|---|---|
| base T2VA | 统一阶段 1 → 逐镜写词 `shots/shot-NN.md` → 两张主流卡终审即 `completed`（无帧词、无段循环） |
| base I2VA | 同 T2VA + 逐镜首帧词 `shots/firstframe-NN.md`（无尾帧词）；镜头表审可写「第 N 镜首帧重出：…」 |
| base FL2VA | 同 T2VA + 仅整片根 `first-frame-prompt.md` / `last-frame-prompt.md`（无逐镜/逐段首帧词）；终审可写「首帧重出：…」/「尾帧重出：…」 |
| base ref | 阶段 1 → 素材循环 → 注入卡 → 段循环 `segments/segment-NN.md` → 全段 `passed` 自动拼 `final.mp4`（每段产品硬上限 4 图、超限先舍道具（#448），单次请求仍守官方容量上限 9 图 + 3 视频 + 3 音频、总文件 ≤12） |
| director t2v | 两张主流卡 → 图外阶段 2 规划 `director/plan.json` 与逐段写词 → 打包 → 段循环 → `director_delivery` → `completed` |
| director i2v | 同 t2v + 开场首帧闸 `director_start_image`；根 `first-frame-prompt.md` + `index>1 hard_cut` 的 `director/firstframe-NN.md`；多段先图后词 |
| director fl2v | 同 t2v + 开场首帧闸；根 `first-frame-prompt.md` + `last-frame-prompt.md` + `index>1 camera_cut` 的 `firstframe-NN.md` + 尾帧槽段 `tailframe-NN.md` |
| director r2v | 同 t2v（零素材起跑，不走预上传、无开场首帧闸）；无帧词，有素材图提示词 `assets/picture-NN.md`（人物/场景/道具） |

**帧词与改词口径要点**（详见研究汇总 Q1–Q4 与 2026-12-19 更新）：只有 director i2v/fl2v 有开场首帧硬闸，它不是阶段 1 起跑门槛；
段首帧词走 `director_firstframe_review` revise，尾帧词审批有界面卡 `DirectorTailframeReviewCard.vue`，整片根首/尾帧词可
在界面里单帧重出改词（#452）。原 2026-12-18 报告的流程缺陷已全部修复：markdown 装饰节头容忍与锁定句去重（#449）、
镜头表审普通 revise 只重写被点名镜的 `shot-table.md` 条目并回挂镜头表审（#450）、导演台阶段 2 注入终审逐镜词（#451）、
单帧重出反馈落帧节点与混形状 QC 锁范围（#454）。详见研究文档与
[docs/agents/workbench.md](docs/agents/workbench.md)「验收」节。

## 快速开始

**日常用：Web 工作台。** Windows 双击根目录 `start_web.cmd`，或运行 `uv run python scripts/start_web.py`。
缺前端产物会按源码 mtime 自动重建，服务起来后自动开浏览器；已在跑就直接开页面。

**前端工程单独跑**（只在改 `frontend/` 时需要）：

```bash
cd frontend
npx pnpm@11.7.0 install                   # 装依赖（下载由你本人执行；一律用这个版本）
npx --no-install vitest run               # 组件单测
npx --no-install vite build               # 构建产物 → frontend/dist（工作台同源托管）
PW_CHANNEL=chrome npx --no-install playwright test   # E2E，复用系统 Chrome 免下载
```

Node 版本见 `frontend/.node-version`（24）。`PW_CHANNEL`、`E2E_PORT`、工作树借 `.venv` 等本地坑见 [docs/agents/frontend.md](docs/agents/frontend.md)。

## Web 工作台

Vue 3 + TypeScript + Vite 前端，由 FastAPI 同源托管构建产物（`frontend/dist`）；桌面 EXE 用同一个本地服务加载同一套页面。
**业务状态全部在服务端**，前端只持有服务端视图、SSE 进度与局部 UI 状态。

**列表页**是「谱线导轨」：每条会话在左侧导轨上刻一道横线，状态靠**线型**表达——实线在跑、双线钠黄是「等待人工」、半高是已完成、斜划是中断/取消/失败。上方一条**波长轴**把本页会话压成一行刻度，扫一眼就知道这一页有几条等你动手；页眉那句「N 条记录 · M 条要你动手」是同一事实的文字版。

**详情页**顶上是**步骤带**（本路线一共几步、现在第几步、当前节点与已耗时，由服务端节点清单按路线派生）和一行**「等待你操作」**（有若干件就直说哪一件可点，点过去落在能处理它的分区）；下面分区按路线出现：

| 分区 | 内容 |
|---|---|
| 概览与进度 | 会话元信息、步骤带、当前状态与中断原因 |
| 审查与待办 | 阶段 1 产物审查与分层修订；全部人工待办卡：素材交图/校对四选/放弃/换图、补交口、导演台开场首帧与段首帧/尾帧词审批、段视频回交 |
| 素材 | 素材台账（编号、语义名、四态、生图档位）与素材视频/音频的字节数与时长；已定稿的 Picture 可「换一张图」，起跑前可删行 |
| 分段 | 仅 `ref` 与导演台恒有：段表、段词、按需词（导演台首帧词/尾帧词）、段级注入卡；段视频回交与「换一段」 |
| 产物 | 登记表里的全部产物，按 kind 分组；文本按 Markdown 排版，媒体可播放（Range）、包可下载 |
| 交付 | 仅导演台：交回成片与最终包，归档交付记录 |

base 主流三档不进段循环、两张主流卡终审即 `completed`；`ref` 段视频回交判技术档，全段通过自动拼 `final.mp4`；
导演台段视频回交判帧，全部通过后停 `director_delivery` 待交成片与最终包才归档。**没有 URL 里的分区状态**
（刷新回概览），深链 `/sessions/<id>` 可分享给自己另开一个标签页。

设计系统见 [DESIGN.md](DESIGN.md)（令牌、线型语言、动效与无障碍约束），产品事实见 [PRODUCT.md](PRODUCT.md)，后端会话/事件/鉴权/冻结形态见 [docs/agents/workbench.md](docs/agents/workbench.md)。

## 八条路线怎么走（工作台现行）

> 逐步验收配方在 `.cursor/skills/verify-workbench/`，完整流程见
> [docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md)。

### base T2VA / I2VA / FL2VA

```text
起步澄清 → 统一阶段 1 → 停 mainstream_shot_review 镜头表审 → 逐镜写词 → qc_post/qc_sequence
→ 停 mainstream_prompt_review 逐镜词终审 → approve 即 completed（无段循环）
```

- **T2VA**：产物 `shots/shot-NN.md`，无任何帧词。
- **I2VA**：另有逐镜首帧词 `shots/firstframe-NN.md`（无尾帧词）；镜头表审写「第 N 镜首帧重出：…」可重出该镜首帧词（一轮一镜）。
- **FL2VA**：仅整片根 `first-frame-prompt.md` + `last-frame-prompt.md`，无逐镜/逐段首帧词；终审写「首帧重出：…」/「尾帧重出：…」重出整片帧词（一轮一帧，不改逐镜词/不复算 QC）。

### base ref

```text
起步澄清 → 统一阶段 1 → 素材循环（一次一件，asset_image 待办）
→ 注入卡 → 规划 segments/plan.json → 段循环 segments/segment-NN.md
→ 每段 segment_video 回交（同步技术档校验）→ 全段 passed → 自动拼 final.mp4 → completed
```

已通过段「换一段」：空反馈只换视频；带反馈只改段词 `detailed_description` 并逐字保留其余节。
容量：每段产品硬上限 4 图（#448；超限按「人物＞场景＞道具」先舍道具，人物/场景仍超限才硬失败）；单次请求仍守官方容量：≤9 图 + ≤3 视频 + ≤3 音频、总文件 ≤12。
改资产图词走 `asset_image` 待办的改词重出/恢复原文等决议。

### 导演台（director 四模式）

```text
起步澄清 → 统一阶段 1 → mainstream_shot_review → mainstream_prompt_review
→ 终审 approve → 图外阶段 2：规划 director/plan.json + 写第 1 段词 + 批产首帧词
→ 打包 director/initial.mmxpack.zip → 段循环（段词 / 首帧词审批 / 尾帧词审批 / segment_video 判帧）
→ 全段 passed → director_delivery（用户交回成片+最终包）→ completed
```

- 模式：`t2v` / `i2v` / `fl2v` / `r2v`。`r2v` 零素材起跑（台账派生），无开场首帧闸、无首尾帧提示词。
- 开场首帧闸只在 `i2v`/`fl2v`：缺开场首帧图时挂 `director_start_image` 待办并停 `awaiting_human`，不是阶段 1 起跑门槛。
- 帧词矩阵：t2v/r2v 无帧词；i2v 根 `first-frame-prompt.md` + `index>1 hard_cut` 的 `director/firstframe-NN.md`（无尾帧词）；
  fl2v 根 `first-frame-prompt.md` + `last-frame-prompt.md` + `index>1 camera_cut` 的 `firstframe-NN.md` + 尾帧槽段 `tailframe-NN.md`。
- 改词：段首帧词走 `director_firstframe_review` revise（不级联）；尾帧词走 `director_tailframe_review`（界面卡为 `DirectorTailframeReviewCard.vue`，#452）；
  段运动词只对已通过段「换一段」（空反馈级联，带反馈改词并强制重打导演包）；整片根首/尾帧词可在界面里单帧重出改词（#452）。
- 其余细节（给图分支、尾帧词参考图分流、导出帧 = 声明帧 + 12、krea2 无编辑通路）见 [CONTEXT.md](CONTEXT.md)「导演台生成路线」节。

## 配置

| 文件 | 管什么 |
|---|---|
| `config/agent.yaml` | 模型（`models.primary` / `models.vision`）、成本单价、生成参数、`sessions_root`、导演台打包参数（画布/参考图尺寸/ComfyUI 输出目录/帧容差） |
| `config/workflow.yaml` | 多参登记工作流名（`59-(多Lora改)MiniMax-H3 ref2va 多参生视频 V2`）与槽位数（V2：图 9 / 视频 3 / 音频 3）；`refs_per_segment`（每段真正喂几张参考图，与槽位是两件事） |
| `config/library.yaml` | 多参素材库根目录（默认 `D:\素材库`，必须是绝对路径） |
| `config/image.yaml` | 资产图四档生图模型（人物 `qwen`、道具/场景 `z_image`，另有 `moss` / `krea2` 可选）＋关键帧档 `frame`（默认 `qwen`） |

API key 只放项目根 `.env`，不写 YAML、不入库。`provider` 不限于内置值：任何 OpenAI 兼容网关写网关名 + `base_url` + `api_key_env` 即可。⚠ Qwen-Image 2.1 是 Qwen Research License，**仅限非商用**；商用前把相关档切到 `z_image` 或 `moss`。

## 目录结构

```text
src/minimax_h3_prompt/
├── main.py                  # 旧终端入口（已冻结，历史残留）
├── config.py                # YAML + .env 统一配置
├── brief_parser.py          # brief 解析、路线与模式判据（唯一真源）
├── model_factory.py         # LLM 客户端、流式与等待判定
├── observability.py         # 进度、成本表、结构化日志
├── session_store.py         # 会话持久化与续跑状态
├── topic_generation.py      # 主题 → 提示词单入口
├── generation.py            # 生成结果模型、提示词渲染与校验
├── summary.py               # 视频提示词中文摘要
├── agents/                  # 角色装配 + run_agent / run_direct_call
├── graph/                   # state / pipeline（统一阶段 1 链）/ nodes
├── prompts/                 # 角色 system prompt 与直调写手提示词
├── references/              # 官方格式文本（给人读的对照副本）
├── knowledge/               # 电影语言词表（视频/生图/尾帧三份真源）
├── tools/                   # h3_validator / frame_auditor / preflight / theme_guard 等
├── ui/                      # 终端侧展示与向导装配（随旧向导冻结，历史残留）
├── api/                     # 工作台服务端：app/routes/jobs/auth/spa/桩管线
├── workbench_store.py       # 工作台会话真源：快照、事件流、产物登记、单写入者
├── step_machine.py          # 工作台步骤/触发/闸门的单一声明与续跑起点
├── paths.py                 # 唯一根路径解析口（只读资源 vs 可写数据、冻结形态）
├── desktop.py               # 桌面外壳（WebView2 开本地服务页面）
├── output/                  # 组装器 assembler（确定性格式保障）
├── asset_ledger.py          # 素材台账与素材库解析
├── asset_loop.py            # 多参素材循环
├── asset_manifest.py        # 素材台账派生与合并
├── asset_proofread.py       # 读图校对与偏差裁决
├── injection_card.py        # 多参注入卡
├── segment_planner.py       # 整数秒分段规划（ref 方言）
├── segment_prompts.py       # 写段（v2 规划式 + 回退式）与交付校验
├── segment_refs.py          # 段内参考素材子集与重编号
├── ref_segments.py          # 多参拆段、按需写段、陪跑账、成片
├── shot_ledger.py           # base 旧段产出账与旧进度兼容读
├── final_film.py            # 成片拼接核心
├── director/                # 导演台路线：planning / prompts / pack / cache /
│                            #   ledger / companion / cascade / delivery / frames
├── image_config.py          # 四档资产图模型 + 关键帧档
├── image_routing.py         # 按张路由（文字→MOSS、人物→Qwen、风格→Krea 2、兜底配置默认；手动覆盖优先）
├── workflow_config.py       # 工作流登记与槽位
├── library_config.py        # 素材库根目录
└── task_package.py          # 受控导入
```

前端（`frontend/`）是独立的单包，不进 Python 包：

```text
frontend/
├── src/
│   ├── api/                 # client.ts（唯一 API 门面 + 错误归一）+ generated.ts（契约生成，勿手改）
│   ├── app/                 # 应用壳、主题（深/浅/跟随系统）、404
│   ├── components/ui/       # AppShell / Button / StatusBadge / MarkdownBlock 等通用件
│   ├── features/sessions/   # 列表页、详情页、按路线派生的分区、待办卡、步骤带推导
│   ├── features/diagnostics/ # 诊断页（服务器健康 + 诊断包下载）
│   ├── features/settings/   # 设置页（四份非密钥配置原文编辑）
│   ├── router/              # 会话列表 / 会话详情 / 诊断 / 设置（深链刷新由服务端 SPA fallback 承接）
│   ├── stores/              # 仅客户端 UI 状态（分区、主题）；业务状态不进 Pinia
│   ├── styles/              # tokens.css（设计令牌唯一真源）、reset、fonts.css
│   ├── assets/              # 自托管字体（Archivo，随包分发，EXE 不依赖网络）
│   └── test/                # 挂载工具、MSW server、会话夹具
├── e2e/                     # Playwright E2E（桩管线跑现行闭环）
├── scripts/                 # generate-api.mjs（契约 → TS）、serve-e2e.mjs（起真实 API）
├── dist/                    # 构建产物（工作台同源托管它；gitignore）
└── *.config.ts              # vite / vitest / playwright 配置；eslint 在 eslint.config.mjs
```

前端约定：**设计令牌只住 `src/styles/tokens.css`**（与 [DESIGN.md](DESIGN.md) 同一份口径），组件里不写裸色值；**状态与文字的映射集中在一处**（`status.ts` 的七态、`progress.ts` 的步骤与待办文案）；**产物分组按契约 kind 派生**（`artifactKinds.ts`），不抄文件名白名单。

## 输出与会话目录

```text
output/
└── sessions/
    └── <主题slug>-<hash8>/GEN001/
        ├── session-state.json       # 工作台快照（workbench.v1）
        ├── events.jsonl             # 工作台事件流（只追加，seq 严格单调）
        ├── shots/                   # base 主流逐镜词 shot-NN.md；base I2VA 另有 firstframe-NN.md
        ├── first-frame-prompt.md / last-frame-prompt.md # base FL2VA / 导演台整片根帧词（按路线）
        ├── assets/                  # 上传素材 + ref/r2v 资产图词 picture-NN.md
        ├── frame-rounds.jsonl       # base FL2VA 整片帧词重出台账
        ├── asset-rounds.jsonl       # 资产图改写轮次（台账住 session-state.json）
        ├── injection-card.md / segments/injection-card-NN.md  # 多参接线清单
        ├── segments/                # ref：plan.json、segment-NN.md、段账、注入卡
        ├── director/                # 导演台：plan.json、segment/firstframe/tailframe、initial/final 包、交付
        └── final.mp4                # ref 自动拼 / 导演台交付归档（base 主流不产成片）
```

根目录可用 `config/agent.yaml` 的 `defaults.sessions_root` 修改（默认 `output/sessions`）。工作台是**以文件为真源**的：一个会话一个目录，快照 + 事件流 + 产物登记都在目录里，服务重启后照旧能读。

## brief 格式

`examples/` 里有示例（模板 `examples/brief_template.md`）。**`输入` 键决定路线/参考方式**：

```markdown
输入: 首尾帧     # 首帧 | 尾帧 | 首尾帧 | 多参（ref2va）
时长: 6          # 秒（整数执行段）
风格: Cinematic 武侠电影质感
语言: Chinese

## 剧情
一段话描述创意……（核心输入）

## 参考图
# 首帧/尾帧=1 张；首尾帧=2 张（Picture1=首帧、Picture2=尾帧）；多参=N 张参考素材
- Picture 1: 首帧 — 白发仙师在竹林缓抬手  (D:\Comfyui\ComfyUI\output\图片\你的图.png)
- Picture 2: 尾帧 — 青衫青年落地向仙师行礼

## 草稿提示词      # 可选；写了即进入 polish（润色）流程
```

参考图路径在 Windows 下写本机路径；在 WSL 下用 `/mnt/d/...`。图片会自动压缩（≤1024px）再送视觉模型。画布可写成 `画布 z_image: 736x1280`（画布键只认生图档表里的家族，当前登记为 `z_image` / `qwen` / `moss` / `krea2`；旧键 `zimage` 仍可读；裸 `画布: WxH` 写全部家族），缺省按配置。

## 测试与守卫

- `scripts/check.sh fast`：结构守卫 + 改动文件 lint + 快档测试（含文档指针/引用守卫）。
- `scripts/check.sh full`：全量测试 + mypy + 前端守卫（eslint/prettier/vue-tsc/vitest）+ 契约漂移 + 变异检验（交验收、推送前跑）。
- `scripts/check.sh clean`：摘掉本机 `.env` 模拟 CI 干净检出跑全量。
- `scripts/check.sh mutate`：守卫变异检验（关键实现改坏后用例必须变红）；`--only <name>` 只跑一条。
- `scripts/check.sh frontend`：只跑前端那一段（eslint + prettier --check + vue-tsc + e2e 类型 + vitest）；`frontend/` 有改动时 `fast`/`full` 会自动带上。
- `tests/test_context_glossary.py`：`CONTEXT.md` 词条结构守卫 ＋ `##` 节标题清单守卫（改节名会红——节名是 agent 检索全文的唯一入口）。
- `tests/test_adr_guard.py`：`ADR NNNN` 引用必须指向真实文件，状态行格式守卫。
- `scripts/ac_trace.py`：按 `#NNN` 汇总 issue → 代码 → 测试（不是门禁）。

**前端测试分两层**：`frontend/src/**/*.spec.ts`（Vitest + MSW）覆盖组件与纯函数；`frontend/e2e/*.spec.ts`（Playwright）对着真实构建产物 + 真实 FastAPI 跑，桩管线让现行闭环不花模型钱。**契约链**是 `FastAPI → scripts/export_openapi.py → contracts/openapi.json → frontend/scripts/generate-api.mjs → frontend/src/api/generated.ts`，`check.sh full` 与 CI 都逐字节比对，漂移即红。

## 文档地图

| 文档 | 内容 |
|---|---|
| [CONTEXT.md](CONTEXT.md) | **术语表 + 置顶的八路线流程总览**（开发前必读） |
| [docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md) | **八路线现行口径唯一汇总**：八路线逐步流程、帧词矩阵、缺陷修复状态与 2026-12-19 六路线实跑更新 |
| `.cursor/skills/verify-workbench/` | 真实验收配方（SKILL.md、features/README.md 与 8 个 feature） |
| [DESIGN.md](DESIGN.md) | **前端设计系统**：令牌、线型语言（七态）、步骤带/波长轴、动效与无障碍约束 |
| [PRODUCT.md](PRODUCT.md) | **前端产品事实**：用户、产品目的、能力与约束、验证优先级 |
| `docs/adr/` | 架构决策（路线边界、成片归系统、帧网格、容量上限、前端技术栈与工作台形态等） |
| `docs/agents/frontend.md` | 前端工程实操：版本矩阵、本地命令、E2E 端口、EXE 打包与自检、踩过的坑 |
| `docs/agents/workbench.md` | 工作台会话/Headless API：模块地图、事件/写入/产物不变量、契约链、冻结形态 |
| `docs/design/` | 设计与根因分析（含导演台路线实现设计） |
| `docs/research/` | 调研笔记（电影语言、导演台插件原生格式等） |
| `docs/agents/` | 工程常态、issue tracker、triage 标签等 agent 规约 |
| `CHANGELOG.md` | 变更记录 |

## 已知限制

- **导演台只支持四种模式**：`v2v` / `rv2v` / `mixed` 已取消，手写旧值会得到「模式无效」。
- **base 主流三档不产成片**：T2VA/I2VA/FL2VA 终审即 `completed`，只产逐镜词（I2VA 逐镜首帧词、FL2VA 整片根首尾帧词）；只有 ref 自动拼 `final.mp4`、导演台由用户合并导出后交付归档。
- **流程缺陷修复状态（#449–#452、#454 已修）**：markdown 装饰节头容忍与锁定句去重、镜头表审普通 revise 只重写被点名镜的 `shot-table.md` 条目并回挂镜头表审、导演台阶段 2 注入终审逐镜词、`DirectorTailframeReviewCard.vue` 界面卡与整片根首/尾帧词单帧重出改词入口、单帧重出反馈与混形状 QC 锁范围——详见研究文档与 `docs/agents/workbench.md`「验收」节。
- **成片实测时长只做「只报短」核对**：H3 产出从不是整数秒（4s 档恒 4.458s），严格相等会把真产物判成伪产物。
- **耗时与成本**：一次全流程是几十次 LLM 调用；ref 路线更重；读图与外部生成成本另计。
- **工作时只服务本机单人**：服务只绑 `127.0.0.1`，另有 Host/Origin 白名单与每进程随机令牌（不进 URL、不进日志）；没有多用户、权限或团队协作。桌面 EXE 需要系统装有 WebView2。
- **画布与模型许可**：Qwen-Image 2.1 仅限非商用；换生图模型时要连同 `prompts/image_prompt_disciplines/` 的纪律块一起换。
