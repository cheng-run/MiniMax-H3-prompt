# 工作台真实验收地图

这是 `verify-workbench` skill 的维护源：先读本索引，再按路线的 feature 文件逐步驱动工作台。每份 feature 都按真实用户路径列出检查点、helper 命令与可观察结果。

**本轮验证状态（2026-12-17）**：`base-t2va` 已端到端实跑（run `20261217-base-t2va-proof`，真实服务 + 真实模型 + 真实浏览器 + 证据 + cleanup，证据在 `output/verify-workbench/20261217-base-t2va-proof/evidence/`，40 个文件）。`base-fl2va` 也实跑了（run `20261217-base-fl2va`，36 个证据文件）：launch/doctor、两审查卡、镜头表通过、终审按镜修订、单帧重出（只有首帧 sha 变、尾帧 sha 不变）与 cleanup 都通，那次**终审被 QC `rendered_text` 假阳性阻断，未到 `completed`**（根因与证据在 `base-fl2va.md` 的 Gotchas）。该误判与 helper 多轮证据覆盖两处缺陷已修（`qc_gates.py` 按命中词所在分句判否定、`wb_verify.py` 同名证据自动换 `-r2/-r3` 轮次后缀；定向用例 51 passed，两条守卫变异均杀死），但修后端到端复跑到 `completed` 尚未重跑。其余 6 条路线（`base-i2va`、`base-ref`、`director-t2v`、`director-i2v`、`director-fl2v`、`director-r2v`）的配方按当前代码（main `26f686b`）和对应测试写就，本轮未实跑；第一次真跑时若与配方不符，以实测为准并把差异记进对应 feature 的 Gotchas。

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
- 能在真实 UI 卡片上点的走 `review`（`mainstream_shot_review`、`mainstream_prompt_review`、`stage1_review`、`director_firstframe_review`）；没有 UI 卡片的待办走 `resolve`（生产决议 API，载荷见 SKILL.md「Drive」）。
- 上传真实文件走 `upload-asset`（`asset_id` 从它的 PASS 行取）；参考素材带 `--name` 语义名，用户交回的产物图/视频/包不带语义名。
- 所有命令、selector、ARIA 名字都当作字面量，不改写；`--headed` 只排障用。
- 证据统一落 `output/verify-workbench/$RUN/evidence/`，cleanup 后仍在。

## Proof and skip reporting

- 抓用户动作和结果状态，不只抓最后一张图：`review` 自带 before/after 截图与 ARIA；`evidence` 抓 API 详情与盘面 `session-state.json`/`events.jsonl`/`manifest.json`。
- 界面可见结果与副作用互相印证：`wait` 的状态/待办、`evidence` 的产物清单、`artifact` 的正文 sha256。
- 报告分「已验证（附命令/输出/证据文件）」与「未验证（点名哪一跳没验）」；跳过或前端缺卡导致的停在 `awaiting_human` 用 `resolve` 接过去时，要在报告里点名这是生产 API 驱动的，不冒充界面已验。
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
- [导演台图生视频（director + i2v）](./director-i2v.md)：开场首帧 → 规划 → （多段：段首帧词审批 + 段首帧图）→ 段视频 → 交付。
- [导演台首尾帧（director + fl2v）](./director-fl2v.md)：开场首帧（+全片尾帧）→ 段首帧词审批 → 段首帧图 → 段尾帧词审批 → 段视频 → 交付。
- [导演台参考素材（director + r2v）](./director-r2v.md)：预传语义名参考素材 → 起跑 → 两审查卡 → 素材循环 → 规划/打包 → 段视频 → 交付。
