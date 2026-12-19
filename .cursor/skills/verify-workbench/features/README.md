# 工作台真实验收地图

这是 `verify-workbench` skill 的维护源：先读本索引，再按路线的 feature 文件逐步驱动工作台。每份 feature 都按真实用户路径列出检查点、helper 命令与可观察结果。

**验证状态（2026-12-18 用户更正）**：用户本人实跑并确认正确的基线只有 **`base-t2va`**（run `20261217-base-t2va-proof`，40 个证据文件）与 **`base-i2va`**（用户主树真实会话 `卜算子-我住长江头-李之仪李之仪-宋代-f24befff/GEN001`，completed；仓内无 `20261217-base-i2va` run 目录）。此前由验收 skill 按**错误流程**驱动的 `base-fl2va`、`base-ref`、`director-t2v`、`director-i2v`、`director-fl2v`、`director-r2v`（含 `20261217-*` 各 run）的实跑记录**全部不作现行流程正确性物证**，只作历史现场保留在 `output/verify-workbench/`；这些路线需按本版修正后的配方重验。真实用户 `director r2v` 会话 `a550f421` 当前停在词终审 `identity_break`（未到 `completed`，根因见 `docs/research/2026-12-18-工作台八条验收路线流程.md` 的 Q3）。

## Baseline preconditions

- 在仓库根目录工作；被测分支的代码在当前检出里（工作树用工作树自己的 `.cursor/` helper 与 `frontend/dist`）。
- `.venv/Scripts/python.exe` 里有 `httpx`、`playwright` 及可用浏览器（Playwright 自带 chromium 或 `PW_CHANNEL=chrome`）。
- `frontend/dist/index.html` 已由当前分支前端源码构建。缺了就停下让用户构建，不擅自装依赖。
- `config/agent.yaml` 与仓库根 `.env` 有真实密钥；`launch` 会打印并断言配置来源（绝对路径、sha256、模型/base_url）且 `missing_keys=[]`。
- 每次验收用一个新 run-id：`$RUN`（例 `20261217-base-i2va`）；`launch` 会把 `config/` 复制进隔离数据根 `.scratch/verify-workbench/$RUN/data-root/config/` 起真实服务，会话与产物都在隔离目录，不碰主树 `output/sessions/`。
- 开跑前 `launch` 与 `doctor` 必须 PASS；不要驱动不是本次 `launch` 起的实例，不要占用/杀掉别人的端口。
- 八条路线都会真实调用 LLM（澄清、阶段 1、导演台阶段 2 规划写段、校对等），有耗时与费用；`wait` 默认超时 1800s，耐心等，不并发重复建会话。
- 不设 `MINIMAX_FAKE_PIPELINE`；桩管线的数据不是真实验收证据。
- ComfyUI 出图/出片与成片观感归用户：工作台验收到「用户交图/交视频/交包后系统接住并推进」为止，输入用真实媒体文件。

## Driving conventions

- 命令都是仓库根目录的原文；`$RUN` 是本次 run-id，`$SID` 是 `create` 打印的 `[create] PASS session_id=...`（含中文与 `/`，始终加双引号）。
- 一份路线配方从 `launch` + `doctor` 开始，`create` 出 `$SID`，按配方 `wait`/`review`/`resolve` 推进，最后 `evidence`、`cleanup`。一个 run-id 只建一条会话。
- 有真实 UI 卡片的审查走 `review`（`mainstream_shot_review`、`mainstream_prompt_review`、`stage1_review`、`director_firstframe_review`、`director_tailframe_review` 五张现行审查卡）；交图/交视频/交付/开场首帧等有 UI 卡但需要先 `upload-asset` 的走 `resolve`（与页面点按等价的生产决议 API，载荷见 SKILL.md「Drive」）。现行待办均已接界面卡，不存在只能用生产 API 的审查卡。
- 上传真实文件走 `upload-asset`（`asset_id` 从它的 PASS 行取）；`--name` 语义名只给 ref 补交口 `asset_extra` 的 Video/Audio 补交素材用（ref/r2v 的参考素材由阶段 1 派生素材台账，零素材起跑、不上传带语义名的素材），用户交回的产物图/视频/包不带语义名。
- 所有命令、selector、ARIA 名字都当作字面量，不改写；`--headed` 只排障用。
- 证据统一落 `output/verify-workbench/$RUN/evidence/`，cleanup 后仍在。

## Proof and skip reporting

- 抓用户动作和结果状态，不只抓最后一张图：`review` 自带 before/after 截图与 ARIA；`evidence` 抓 API 详情与盘面 `session-state.json`/`events.jsonl`/`manifest.json`。
- 界面可见结果与副作用互相印证：`wait` 的状态/待办、`evidence` 的产物清单、`artifact` 的正文 sha256。
- 报告分「已验证（附命令/输出/证据文件）」与「未验证（点名哪一跳没验）」；现行审查卡走 `review`（界面点按），交图/交视频/交付/开场首帧等用 `resolve` 是生产决议脚本等价驱动，两者按实际驱动面如实标注（现行待办均已接界面卡）。
- 走不到的分支报失败与不满足的前置条件（命令 + 实际待办/状态），不得改走别的路径冒充已验。
- 本轮没实跑的路线在报告里只写「配方已写、未实跑」。

## Feature entry contract

每个 feature 文件以 H1 标题和一段用户可见行为说明开头，随后严格按顺序四个 H2：

1. `Sub-features`：短 ID 列表，每行一个行为。
2. `How to get to it (user POV)`：从用户视角列出入口。
3. `Driving it with wb_verify.py`：以 `Preconditions:` 开头，用带标签的条目把每个用户动作配一条精确命令与可观察结果。
4. `Gotchas`：会浪费或作废一次验收的坑。

地图里只写用户路径、稳定句柄、所需状态、命令与可观察证据，不写实现细节。

## Features

- [base 文生视频（base + T2VA）](./base-t2va.md)：两张主流审查卡、QC 阻断项与按镜修订、完成态产物。
- [base 图生视频（base + I2VA）](./base-i2va.md)：逐镜首帧词 `shots/firstframe-NN.md`、镜头审阶段单镜「首帧重出」。
- [base 首尾帧（base + FL2VA）](./base-fl2va.md)：整片首帧词/尾帧词、终审卡单帧重出。
- [base 多参（ref）](./base-ref.md)：`stage1_review` → 素材台账循环 → 补交口 → 段视频 → 自动拼接 `final.mp4`。
- [导演台文生视频（director + t2v）](./director-t2v.md)：两审查卡 → 规划/打包 → 段视频 → `director_delivery`。
- [导演台图生视频（director + i2v）](./director-i2v.md)：两审查卡（终审卡可「首帧重出」改根首帧词）→ 阶段 2 规划（多段先批 `hard_cut` 段首帧词）→ 开场首帧 →（多段：段首帧词审批 + 段首帧图）→ 段视频 → 交付。
- [导演台首尾帧（director + fl2v）](./director-fl2v.md)：两审查卡（终审卡可单帧重出根首/尾帧词）→ 阶段 2 规划 → 开场首帧（+全片尾帧）→ 切镜段首帧词审批 → 段首帧图 → 段尾帧词审批（界面卡）→ 段视频 → 交付。
- [导演台参考素材（director + r2v）](./director-r2v.md)：零素材起跑 → 两审查卡 → 素材循环 → 规划/打包 → 段视频 → 交付。
