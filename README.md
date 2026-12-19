# MiniMax-H3 Prompt

为 **MiniMax-H3** 生成高质量视频提示词、并把长视频拆成可逐段执行的工具。

**2026-12-18 现行口径：八条路线并存，默认与验收入口是 Web 工作台**（`start_web.cmd` 或
`scripts/start_web.py`）。旧终端向导 `uv run launch.py` 的流程只作历史；旧验收 skill
错误流程跑出的历史 run 不作现行流程物证；用户亲验基线只有 base T2VA 与 base I2VA。

| 路线 | 现行流程（一句话） |
|---|---|
| **base T2VA** | 统一阶段 1 → 逐镜写词 `shots/shot-NN.md` → 两张主流卡终审即 `completed`（无阶段 2/无帧词/无段循环） |
| **base I2VA** | 同 T2VA + 逐镜首帧词 `shots/firstframe-NN.md`（无尾帧词）；镜头表审可写「第 N 镜首帧重出：…」 |
| **base FL2VA** | 同 T2VA + 仅整片根 `first-frame-prompt.md` / `last-frame-prompt.md`（无逐镜/逐段首帧词）；终审可写「首帧重出：…」/「尾帧重出：…」 |
| **base ref** | 阶段 1 → 素材循环 → 注入卡 → 段循环 `segments/segment-NN.md` → 全段 `passed` 自动拼 `final.mp4` |
| **director t2v** | 两张主流卡 → 图外阶段 2 规划 `director/plan.json`/写词 → 打包 → 段循环 → `director_delivery` → `completed` |
| **director i2v** | 同 t2v + **开场首帧闸** `director_start_image`；根 `first-frame-prompt.md` + `index>1 hard_cut` 的 `director/firstframe-NN.md`；多段先图后词 |
| **director fl2v** | 同 t2v + 开场首帧闸；根 `first-frame-prompt.md`+`last-frame-prompt.md` + `index>1 camera_cut` 的 `firstframe-NN.md` + 尾帧槽段 `tailframe-NN.md` |
| **director r2v** | 同 t2v（零素材起跑，不走预上传/无开场首帧闸）；r2v 无帧词 |

**逐路线流程、Q1–Q4 核实（首尾帧提示词有无、开场首帧闸门、`identity_break` 重复重出、改词入口）
与已报告未修的代码缺陷**唯一汇总在
[docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md)；
领域术语与流程索引见 [CONTEXT.md](CONTEXT.md)「项目流程总览」节；验收配方见
`.cursor/skills/verify-workbench/`。旧首尾帧链（L2VA、>10s 长片拆段、剥尾帧桥接、
`video-prompt.md`）已退役，只对旧会话盘面成立。

**旧入口（历史）**：终端两阶段向导 `uv run launch.py` 仍可作脚本/排障残留入口，但不再是现行
路线口径或验收入口；其状态名与续跑函数只属历史文档。

## 当前状态（2026-12-18）

| 项 | 状态 |
|---|---|
| 八条路线 | base 四档（T2VA / I2VA / FL2VA / ref）与导演台四模式（t2v / i2v / fl2v / r2v）共用统一阶段 1 链（`_MAIN_STREAM_STAGE1_CHAIN`，#435 已删旧 `_STAGE1_CHAIN`）；`is_mainstream_brief = not is_ref_mode` |
| 用户亲验基线 | 仅 base T2VA（proof run `20261217-base-t2va-proof`）与 base I2VA（主树真实会话 `...f24befff/GEN001` `completed`）；旧 base-fl2va / base-ref / director-* run 全是旧验收 skill 错误流程产物，只作历史现场，需按修正后的 `.cursor/skills/verify-workbench/` 重验 |
| Web 工作台 | 建会话（含建前澄清）、两张主流卡（`mainstream_shot_review` → `mainstream_prompt_review`）、素材循环、段循环、导演台双门与交付闸门、SSE 实时进度、诊断包下载；桌面 EXE 复用同一套页面 |
| 路线收尾差异 | base 主流三档终审即 `completed`（无阶段 2、无段循环）；base ref 全段通过自动拼 `final.mp4`；导演台全部段 `passed` 停 `director_delivery` 交付成片与最终包后才归档 |
| 已知未修缺陷（只报告） | ① `h3_validator._find_sections`/`film_lock._section_span` 只认行首裸节头，markdown 装饰节头致 `identity_break` 误报与锁定句注入失效；② `evaluate_post` 每镜要求全量锁定句、无逐条去重；③ 镜头表审普通 revise 不改 `shot-table.md`；④ `director_tailframe_review` 前端无卡（只能生产 API resolve）。详见研究文档与 [docs/agents/workbench.md](docs/agents/workbench.md)「验收」节 |
| 工程守卫 | `scripts/check.sh fast` / `full` / `clean`、`CONTEXT.md` 结构守卫、ADR 引用守卫、提交信息守卫；`full` 另跑前端 eslint/prettier/vue-tsc/vitest、契约漂移与守卫变异检验（前端单独档：`scripts/check.sh frontend`） |

## 快速开始

**日常用：Web 工作台。** Windows 双击根目录 `start_web.cmd`，或 `uv run python scripts/start_web.py`。
缺前端产物会按源码 mtime 自动重建，服务起来后自动开浏览器；已在跑就直接开页面。

**旧终端向导（历史，不作现行流程/验收口径）：**

```powershell
uv sync

uv run launch.py                          # 旧两阶段向导（只作历史与脚本残留入口）
uv run launch.py --brief examples/brief_fl2va.md
uv run launch.py --brief your.md --dry-run
uv run launch.py --brief your.md --variant FL2VA

uv run python -m pytest tests -q          # 全量测试（Python）
bash scripts/check.sh fast                # 结构守卫 + 改动文件 lint + 测试
bash scripts/check.sh full                # 另跑 mypy、全量测试、前端守卫、契约漂移与变异检验
bash scripts/check.sh clean               # 模拟干净检出（摘掉本机 .env）
```

**前端工程单独跑**（只在改 `frontend/` 时需要）：

```bash
cd frontend
npx pnpm@11.7.0 install                   # 装依赖（下载由你本人执行；一律用这个版本）
npx --no-install vitest run               # 组件单测
npx --no-install vite build               # 构建产物 → frontend/dist（工作台同源托管）
PW_CHANNEL=chrome npx --no-install playwright test   # E2E，复用系统 Chrome 免下载
```

Node 版本见 `frontend/.node-version`（24）。`PW_CHANNEL`、`E2E_PORT`、工作树借 `.venv` 等本地坑见 [docs/agents/frontend.md](docs/agents/frontend.md)。

项目唯一**命令行**启动入口是 [launch.py](launch.py)，包内 `main()` 只由它调用；不再提供 `uv run minimax-h3-prompt` 或 `python -m minimax_h3_prompt`。

## Web 工作台

Vue 3 + TypeScript + Vite 前端，由 FastAPI 同源托管构建产物（`frontend/dist`）；桌面 EXE 用同一个本地服务加载同一套页面（`python -m minimax_h3_prompt.api` 起服务，`-m minimax_h3_prompt.desktop` 带窗口）。**业务状态全部在服务端**，前端只持有服务端视图、SSE 进度与局部 UI 状态。

**列表页**是「谱线导轨」：每条会话在左侧导轨上刻一道横线，状态靠**线型**表达——实线在跑、双线钠黄是「等待人工」、半高是已完成、斜划是中断/取消/失败。上方一条**波长轴**把本页会话压成一行刻度，扫一眼就知道这一页有几条等你动手；页眉那句「N 条记录 · M 条要你动手」是同一事实的文字版。

**详情页**顶上是**步骤带**（本路线一共几步、现在第几步、当前节点与已耗时，由服务端
`/api/v1/pipeline-nodes` 的节点清单按路线派生）和一行**「等待你操作」**（有若干件就直说哪一件可点，点过去落在能处理它的分区）；下面分区按路线出现（**base 主流三档**四个，
`ref`/`director` 多「分段」，导演台再加「交付」）：

| 分区 | 内容 |
|---|---|
| 概览与进度 | 会话元信息、步骤带、当前状态与中断原因 |
| 审查与待办 | 阶段 1 产物审查与分层修订；**所有人工待办卡**：帧提交、素材交图/校对四选/放弃/换一张图、补交口、导演台开场首帧与段首帧 |
| 素材 | 素材台账（编号、语义名、四态、生图档位）与素材视频/音频的字节数与时长；已定稿的 Picture 可「换一张图」，起跑前可删行 |
| 分段 | 段表、段词、按需词（导演台首帧词/尾帧词）、段级注入卡、桥接帧；段视频回交与「换一段」 |
| 产物 | 登记表里的全部产物，按 kind 分组；文本按 Markdown 排版（`<Picture N>` 等占位符保持字面），媒体可播放（Range）、包可下载 |
| 交付 | 仅导演台：交回成片与最终包，归档交付记录 |

`ref` 段循环与导演台交付都在页面里闭环：段视频交回时同步判技术档/判帧（ref 不剥尾帧、
不读图；导演台 `companion.judge_video_evidence`），判过才落 `passed`；全部通过后**仅 ref**
服务端自动拼 `final.mp4`，**导演台**挂 `director_delivery` 待办、交成片+最终包才归档；
base 主流三档不进段循环、两张主流卡终审即 `completed`。**没有 URL 里的分区状态**（刷新回
概览），深链 `/sessions/<id>` 可分享给自己另开一个标签页。

设计系统见 [DESIGN.md](DESIGN.md)（令牌、线型语言、动效与无障碍约束），产品事实见 [PRODUCT.md](PRODUCT.md)，后端会话/事件/鉴权/冻结形态见 [docs/agents/workbench.md](docs/agents/workbench.md)。

## 八条路线怎么走（工作台现行，2026-12-18）

> 逐步验收配方在 `.cursor/skills/verify-workbench/`，完整流程与本轮四问核实见
> [docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md)。
> 下面只给最短流程骨架。

### base T2VA / I2VA / FL2VA

```text
起步澄清 → 统一阶段 1（… → mainstream_shots → parallel_visual → fl2va_frame_prompts
→ qc_pre → 停 mainstream_shot_review 镜头表审 → per_shot_prompts → qc_post → qc_sequence
→ 停 mainstream_prompt_review 逐镜词终审）→ approve 即 completed（无阶段 2、无段循环）
```

- **T2VA**：产物 `shots/shot-NN.md`，无任何帧词。
- **I2VA**：另有逐镜首帧词 `shots/firstframe-NN.md`（无尾帧词）；镜头表审写「第 N 镜首帧重出：…」
  可重出该镜首帧图（一轮一镜），终审阶段不接受该句式。
- **FL2VA**：仅整片根 `first-frame-prompt.md` + `last-frame-prompt.md`，无逐镜/逐段首帧词；
  终审写「首帧重出：…」/「尾帧重出：…」重出整片帧词（一轮一帧，不改逐镜词/不复算 QC）。
- 旧 `L2VA`、`video-prompt.md`、>10 秒拆段、剥尾帧桥接与 `segments/shot-NN.md` 已退役，只属旧会话。

### base ref

```text
起步澄清 → 统一阶段 1 → 素材循环（一次一件，asset_image 待办）
→ 注入卡 → 规划 segments/plan.json → 段循环 segments/segment-NN.md
→ 每段 segment_video 回交（同步技术档；不剥尾帧/不读图/不判 end_hook）
→ 全段 passed → 自动拼 final.mp4（STREAM_COPY_FIRST）→ completed
```

换一段 `POST /sessions/{id}/segments/{index}/reopen`：空 feedback=只换视频；带 feedback
（#425）=只改段词 `detailed_description` 并逐字保留其余节。容量按官方单次请求：≤9 图 +
≤3 视频 + ≤3 音频、总文件 ≤12。改资产图词走 `asset_image` 待办（`reword_reroll` /
`restore_prompt` 等）。

### 导演台（director 四模式）

```text
起步澄清 → 统一阶段 1 → mainstream_shot_review → mainstream_prompt_review
→ 终审 approve → 图外阶段 2：规划 director/plan.json + 写第 1 段词 + 批产首帧词
   ├─ i2v/fl2v：缺 director/assets/01/start.* → 挂 director_start_image（t2v/r2v 跳过此闸）
   └─ 双门（director_firstframe_review → director_segment_image）未齐则停 awaiting_human
→ 打包 director/initial.mmxpack.zip → 段循环（段词 / 首帧词审批 / 尾帧词审批 / segment_video 判帧）
→ 全段 passed → director_delivery（用户交回成片+最终包）→ completed
```

- 模式：`t2v` / `i2v` / `fl2v` / `r2v`（`v2v` / `rv2v` / `mixed` 已取消 #170）。
  `r2v` 零素材起跑（`96981ed`，台账派生），无开场首帧闸。
- **帧词矩阵（题目 Q1）**：t2v/r2v 无帧词；i2v 根 `first-frame-prompt.md` + `index>1 hard_cut`
  的 `director/firstframe-NN.md`（无尾帧词）；fl2v 根 `first-frame-prompt.md` + `last-frame-prompt.md`
  + `index>1 camera_cut` 的 `firstframe-NN.md` + 尾帧槽段 `tailframe-NN.md`（opening/continue/
  camera_same/ending 没有首帧词；ending 已有全片尾帧则跳过尾词）。
- **改词（题目 Q4）**：段首帧词走 `director_firstframe_review` revise（`layer=frame`，
  不级联）；尾帧词走 `director_tailframe_review`（**前端暂无卡**，生产 API resolve）；
  段运动词只对已通过段 `reopen`（空 feedback 级联；带 feedback `JOB_KIND_DIRECTOR_REWRITE`
  改词并强制重打导演包，失败回滚保持 passed；i2v 只废本段，fl2v/r2v 第 N..末段）；
  整片根帧词当前工作台无改词入口（静态读码，未实跑）。
- 其余细节（给图分支、尾帧词参考图分流、导出帧 = 声明帧 + 12、`krea2` 无编辑通路）见
  `CONTEXT.md`「导演台生成路线」节；`i2v` 已放开多段硬切（ADR 0043），不再只是单段模式。

## `--brief` 与 CLI 子命令（历史入口）

> **2026-12-18 现状**：以下是旧终端链/脚本残留入口，**不作现行流程或验收口径**；现行入口是
> Web 工作台与 `.cursor/skills/verify-workbench/` 的路线配方。

`--brief` 是非交互快路径：解析 brief → 跑管线 → 把最终提示词写到 `config/agent.yaml` 的 `output_path`（默认 `output/final_prompt.txt`）。它**不**建完整生成目录、不建素材台账、不陪跑；需要这些请用工作台。`--brief` 不支持导演台路线。

```powershell
uv run launch.py create-video --topic "雨夜行人" --variant FL2VA
uv run launch.py generate-prompts --brief examples/brief_fl2va.md
uv run launch.py ledger rebuild <会话目录> --output-dir <ComfyUI 输出目录>
uv run launch.py audit run <会话目录> --output-dir <ComfyUI 输出目录>
uv run launch.py preflight --input-frame <桥接帧.png> --prev-video <上一段.mp4> --session <会话目录>
uv run launch.py ref-concat <生成目录>                          # 多参：按段账重新拼成片
uv run launch.py ref-concat <生成目录> --replace 3 <新视频.mp4>  # 换掉第 3 段后再拼
```

`--model` 当前只接受 `fl2va`，`--mode` 只接受 `base`（旧选项保留兼容，不扩展路线）；路线由 brief 的 `输入` 键或向导选择决定。

## brief 格式

`examples/` 里有示例（模板 `examples/brief_template.md`）。**`输入` 键决定路线/参考方式**：

```markdown
输入: 首尾帧     # 首帧 | 首尾帧 | 多参（ref2va）；尾帧 L2VA 已去除（旧值只作历史）
时长: 6          # 秒（整数执行段）
风格: Cinematic 武侠电影质感
语言: Chinese

## 剧情
一段话描述创意……（核心输入）

## 参考图
# 首帧/尾帧=1 张；首尾帧=2 张（Picture1=首帧、Picture2=尾帧）；多参=N 张参考素材
# 有路径 → 向导里运行前用视觉模型读图自动出描述，人工确认后进管线（--brief 快路径不读图）
- Picture 1: 首帧 — 白发仙师在竹林缓抬手  (D:\Comfyui\ComfyUI\output\图片\你的图.png)
- Picture 2: 尾帧 — 青衫青年落地向仙师行礼

## 草稿提示词      # 可选；写了即进入 polish（润色）流程
```

参考图路径在 Windows 下写本机路径；在 WSL 下用 `/mnt/d/...`。图片会自动压缩（≤1024px）再送视觉模型。画布可写成 `画布 z_image: 736x1280`（画布键只认生图档表里的家族，当前登记为 `z_image` / `qwen` / `moss`；旧键 `zimage` 仍可读；裸 `画布: WxH` 写全部家族），缺省按配置。

## 架构

> **2026-12-18 现状**：现行统一阶段 1 链（`_MAIN_STREAM_STAGE1_CHAIN`，base 三档 / ref /
> director 共用）与八路线索引见 [CONTEXT.md](CONTEXT.md)「项目流程总览」节；
> `docs/agents/workbench.md` 是工作台模块/不变量真源。下面「角色」「主管线」两节仍混有
> 旧链（`_STAGE1_CHAIN`，已于 #435 删除）与旧终端流程描述，**只作历史/兼容参考**。

### 角色（17 个 `create_agent` 角色 + 直调写手）

| 阶段 | 角色 | 产出 |
|---|---|---|
| 前期 | 制片 Producer | 制作计划 |
| 前期 | 导演 Director | 导演阐述 |
| 编剧 | 编剧 Screenwriter | 分场剧本 |
| 美术 | 美术指导 Art Director | 统一美术统筹与冲突裁决 |
| 美术 | 人物/背景/道具设计师 | 三类设计正文（生图设计的文字真源） |
| AIGC | 资产图提示词工程师 Image Prompt Engineer | 人物/道具/场景的**资产图提示词**（仅多参、导演台 r2v 等产资产图的路线） |
| 视觉 | 分镜师 Storyboard | `[Shot N]` 镜头表 |
| 视觉 | 摄影指导 Cinematographer | 每镜画面细化 |
| AIGC | 关键帧生图提示词工程师 Frame Prompt Engineer | 首帧/尾帧生图提示词（仅要关键帧的路线） |
| 声音 | 声音设计师 / 配乐师 | 对白、环境声 / `non_diegetic_music` |
| AIGC | 参考资产与一致性经理 Reference & Consistency | `subject_definitions` 等（仅产资产图的路线） |
| AIGC | 可生成性审查员 Feasibility Reviewer | 镜头评审会 |
| AIGC | 提示词工程师 Prompt Engineer | 按官方规范组装最终提示词 |
| 质检 | 质检员 QA | 质检建议（有界精修循环） |

另有**直调写手**（不是 `create_agent` 角色，由代码拼请求）：起步澄清问句、分段规划师（base / ref / director 三种方言）、写段手（base / ref）、尾帧变换提示词写手。

### 主管线（阶段 1 共用，阶段 2 分叉）

```text
阶段 1（LangGraph 线性链，每个节点恰好一次；组合节点内并发）
制片 → 导演 → 创意圆桌 → 编剧
→ 设计三并行（人物‖背景‖道具）→ 美术统筹
→ [资产图提示词三并行]                       ← 仅产资产图的路线
→ 分镜 → [镜头评审会‖身份一致性会]
→ [摄影指导‖参考一致性]                      ← 后者的早期返回取决于路线
→ [关键帧生图提示词]                          ← 仅要关键帧的路线
→ [声音设计‖配乐] → 有界生图常识 QA

阶段 2（按路线分叉）
base：收帧图 → 读图 → base 三段式 → 质检精修 → 长片拆段与陪跑 → 成片
ref ：素材循环 → 注入卡 → ref 六段式 → 拆段/按需写段 → 陪跑 → 成片
director：帧网格段规划 → 导演包 → 逐段数帧验收 → 最终包交付
```

质检精修在 Python 层做**有界循环**：确定性校验 `h3_validator` + 主题守卫驱动，有 error 才让 `qa` 给建议、`prompt_engineer` 重出，最多 `max_qa_iterations` 轮。

## 配置

| 文件 | 管什么 |
|---|---|
| `config/agent.yaml` | 模型（`models.primary` / `models.vision`）、成本单价、`max_qa_iterations`、`max_clarification_rounds`、`sessions_root`、导演台打包参数（画布/参考图尺寸/ComfyUI 输出目录/帧容差） |
| `config/workflow.yaml` | 多参登记工作流名与槽位数（V2：图 9 / 视频 3 / 音频 3）；`refs_per_segment`（默认 9，且不会超过官方 9 图上限） |
| `config/library.yaml` | 多参素材库根目录（默认 `D:\素材库`，必须是绝对路径） |
| `config/image.yaml` | 资产图四档生图模型（人物 `qwen`、道具/场景 `z_image`，另有 `moss` / `krea2` 可选）＋关键帧档 `frame`（默认 `qwen`） |

API key 只放项目根 `.env`，不写 YAML、不入库。`provider` 不限于内置值：任何 OpenAI 兼容网关写网关名 + `base_url` + `api_key_env` 即可。⚠ Qwen-Image 2.1 是 Qwen Research License，**仅限非商用**；商用前把相关档切到 `z_image` 或 `moss`。

## 目录结构

```text
src/minimax_h3_prompt/
├── main.py                  # CLI 入口（向导 / --brief / 子命令）
├── config.py                # YAML + .env 统一配置
├── brief_parser.py          # brief 解析、路线与模式判据（唯一真源）
├── model_factory.py         # LLM 客户端、流式与等待判定
├── observability.py         # 进度、成本表、结构化日志
├── session_store.py         # 会话持久化与续跑状态
├── topic_generation.py      # 主题 → 提示词单入口（CLI 快路径）
├── generation.py            # 生成结果模型、提示词渲染与校验
├── summary.py               # 视频提示词中文摘要
├── agents/                  # 17 角色装配 + run_agent / run_direct_call
├── graph/                   # state / pipeline（阶段 1 链）/ nodes / roundtable
├── prompts/                 # 角色 system prompt 与直调写手提示词
├── references/              # 官方格式文本（给人读的对照副本）
├── knowledge/               # 电影语言词表（视频/生图/尾帧三份真源）
├── tools/                   # h3_validator / frame_auditor / preflight / theme_guard 等
├── ui/                      # 两阶段向导、进度与菜单（终端侧）
├── api/                     # 工作台服务端：app/routes/jobs/auth/spa/桩管线
├── workbench_store.py       # 工作台会话真源：快照、事件流、产物登记、单写入者
├── step_machine.py          # 工作台步骤/触发/闸门的单一声明与续跑起点
├── paths.py                 # 唯一根路径解析口（只读资源 vs 可写数据、冻结形态）
├── desktop.py               # 桌面外壳（WebView2 开本地服务页面）
├── output/                  # assembler（确定性格式保障）+ renderer
├── asset_ledger.py          # 素材台账与素材库解析
├── asset_loop.py            # 多参素材循环
├── asset_proofread.py       # 读图校对与偏差裁决
├── injection_card.py        # 多参注入卡
├── segment_planner.py       # 整数秒分段规划（base / ref 方言）
├── segment_prompts.py       # 写段（v2 规划式 + 回退式）与交付校验
├── segment_refs.py          # 段内参考素材子集与重编号
├── ref_segments.py          # 多参拆段、按需写段、陪跑账、成片
├── shot_ledger.py           # 首尾帧链段产出账与旧进度兼容
├── final_film.py            # 两条路线共用的成片拼接核心
├── director/                # 导演台路线：planning / prompts / pack / cache /
│                            #   ledger / companion / cascade / delivery / frames
├── image_config.py          # 四档资产图模型 + 关键帧档
├── image_routing.py         # 按张路由（能力表四维度：文字→MOSS、人物→Qwen、风格→Krea 2、兜底配置默认；手动覆盖优先）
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
│   ├── features/sessions/   # 列表页、详情页、按路线派生的分区、待办卡、步骤带推导（progress.ts）
│   ├── features/diagnostics/ # 诊断页（服务器健康 + 诊断包下载）
│   ├── router/              # 会话列表 / 会话详情 / 诊断（深链刷新由服务端 SPA fallback 承接）
│   ├── stores/              # 仅客户端 UI 状态（分区、主题）；业务状态不进 Pinia
│   ├── styles/              # tokens.css（设计令牌唯一真源）、reset、字体
│   └── test/                # 挂载工具、MSW server、会话夹具
├── e2e/                     # Playwright：13 条，桩管线跑三条路线闭环
├── scripts/                 # generate-api.mjs（契约 → TS）、serve-e2e.mjs（起真实 API）
├── dist/                    # 构建产物（工作台同源托管它；gitignore）
└── *.config.ts              # vite / vitest / playwright / eslint / tsconfig
```

前端约定：**设计令牌只住 `src/styles/tokens.css`**（与 [DESIGN.md](DESIGN.md) 同一份口径），组件里不写裸色值；**状态与文字的映射集中在一处**（`status.ts` 的七态、`progress.ts` 的步骤与待办文案）；**产物分组按契约 kind 派生**（`artifactKinds.ts`），不抄文件名白名单。

## 输出与会话目录

```text
output/
├── final_prompt.txt                 # --brief 快路径的最终提示词
├── stages/                          # 各角色/阶段产物（save_stages）
└── sessions/
    └── <主题slug>-<hash8>/GEN001/
        ├── session-state.json       # 工作台快照（workbench.v1）；CLI 会话同名文件是旧向导状态
        ├── events.jsonl             # 工作台事件流（只追加，seq 严格单调）
        ├── shots/                   # base 主流逐镜词 shot-NN.md；base I2VA 另有 firstframe-NN.md
        ├── first-frame-prompt.md / last-frame-prompt.md # base FL2VA / 导演台整片根帧词（按路线）
        ├── video-prompt.md          # 旧链整片提示词（已退役；仅旧会话）
        ├── summary-zh.md / .json    # 旧链中文摘要（仅旧会话）
        ├── assets/                  # 上传素材 + ref 资产图词 picture-NN.md
        ├── frame-rounds.jsonl       # base FL2VA 整片帧词重出台账
        ├── asset-rounds.jsonl       # 多参资产图改写轮次（台账住 session-state.json）
        ├── injection-card.md / segments/injection-card-NN.md  # 多参接线清单
        ├── frames/ / bridge_frames/ # 旧 base 链帧图与桥接帧（仅旧会话）
        ├── segments/                # ref：plan.json、segment-NN.md、段账、注入卡
        ├── director/                # 导演台：plan.json、segment/firstframe/tailframe、initial/final 包、交付
        └── final.mp4                # ref 自动拼 / 导演台交付归档（base 主流不产成片）
```

> 现行 base 主流（T2VA/I2VA/FL2VA）产物是 `shots/`（+ 根帧词仅 FL2VA）；`video-prompt.md`、
> 摘要、桥接帧、`segments/shot-NN.md` 只属已删旧链与旧会话。

根目录可用 `config/agent.yaml` 的 `defaults.sessions_root` 修改（默认 `output/sessions`）。工作台是**以文件为真源**的：一个会话一个目录，快照 + 事件流 + 产物登记都在目录里，服务重启后照旧能读。

## 测试与守卫

- `scripts/check.sh fast|full|clean`：结构守卫 + lint + 测试；`full` 另跑 mypy、全量测试、前端守卫（eslint/prettier/vue-tsc/vitest）、契约漂移与守卫变异，`clean` 摘掉本机 `.env` 模拟 CI 干净检出。
- `scripts/check.sh mutate`：守卫变异检验（关键实现改坏后用例必须变红）。
- `scripts/check.sh frontend`：只跑前端那一段（`frontend/` 有改动时 `fast`/`full` 会自动带上）。
- `tests/test_context_glossary.py`：`CONTEXT.md` 词条结构守卫 ＋ `##` 节标题清单守卫（改节名会红——节名是 agent 检索 163KB 全文的唯一入口）。
- `tests/test_adr_guard.py`：`ADR NNNN` 引用必须指向真实文件，状态行格式守卫。
- `scripts/ac_trace.py`：按 `#NNN` 汇总 issue → 代码 → 测试（不是门禁）。

**前端测试分两层**：`frontend/src/**/*.spec.ts`（Vitest + MSW，24 个）覆盖组件与纯函数；`frontend/e2e/*.spec.ts`（Playwright，13 个）对着真实构建产物 + 真实 FastAPI 跑，桩管线（`MINIMAX_FAKE_PIPELINE=1`）让三条路线的闭环不花模型钱。**契约链**是 `FastAPI → scripts/export_openapi.py → contracts/openapi.json → frontend/scripts/generate-api.mjs → frontend/src/api/generated.ts`，`check.sh full` 与 CI 都逐字节比对，漂移即红。

## 文档地图

| 文档 | 内容 |
|---|---|
| [CONTEXT.md](CONTEXT.md) | **术语表 + 置顶的八路线流程总览**（开发前必读） |
| [docs/research/2026-12-18-工作台八条验收路线流程.md](docs/research/2026-12-18-工作台八条验收路线流程.md) | **2026-12-18 现行口径唯一汇总**：八路线逐步流程、Q1–Q4 核实与未修缺陷 |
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

- **导演台只支持四种模式**：`v2v` / `rv2v` / `mixed` 已取消（#109／#110 not planned），菜单里没有它们；手写旧值会得到「模式无效」。
- **`--brief` 能力有限**：不建完整生成目录、不建素材台账、不陪跑、不支持导演台；需要这些用向导。
- **base 主流三档不产成片**：T2VA/I2VA/FL2VA 终审即 `completed`，只产逐镜词（FL2VA 另产整片根首尾帧词）；只有 ref 自动拼 `final.mp4`、导演台由用户合并导出后交付归档。
- **已知未修缺陷（只报告，未改代码）**：`identity_break` 判定受 markdown 装饰节头与全量锁定句要求影响、段词锁定句重复未去重、镜头表审普通 revise 不改 `shot-table.md`、`director_tailframe_review` 无前端卡——详见研究文档与 `docs/agents/workbench.md`「验收」节。
- **成片实测时长只做「只报短」核对**：H3 产出从不是整数秒（4s 档恒 4.458s），严格相等会把真产物判成伪产物。
- **耗时与成本**：一次全流程是几十次 LLM 调用；ref 路线更重。可减少圆桌轮数、换更快模型；读图与外部生成成本另计。
- **工作时只服务本机单人**：服务只绑 `127.0.0.1`，另有 Host/Origin 白名单与每进程随机令牌（不进 URL、不进日志）；没有多用户、权限或团队协作。桌面 EXE 需要系统装有 WebView2。
- **画布与模型许可**：Qwen-Image 2.1 仅限非商用；换生图模型时要连同 `prompts/image_prompt_disciplines/` 的纪律块一起换。
