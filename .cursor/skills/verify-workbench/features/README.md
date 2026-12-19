# 工作台真实验收地图

这是 `verify-workbench` skill 的维护源：先读本索引，再按路线的 feature 文件逐步驱动工作台。每份 feature 都按真实用户路径列出检查点、helper 命令与可观察结果。

**验证状态（2026-12-19 更新，承 2026-12-18 用户更正）**：用户本人实跑并确认正确的基线仍是 **`base-t2va`**（run `20261217-base-t2va-proof`，40 个证据文件）与 **`base-i2va`**（用户主树真实会话 `卜算子-我住长江头-李之仪李之仪-宋代-f24befff/GEN001`，completed；仓内无 `20261217-base-i2va` run 目录）。其余六条路线（`base-fl2va`、`base-ref`、`director-t2v`、`director-i2v`、`director-fl2v`、`director-r2v`）已于 2026-12-19 按本版修正后的配方、在含 #454 修复的 `integration/spec-437` 代码上重验，**六条均已有现行流程走到 `completed` 的端到端实跑记录**（run-id、证据与绕行见下文「2026-12-19 六路线实跑记录与验收 skill 评估」；未覆盖分支也列在该节：`director-fl2v` 只跑到单段 `opening`，多段双门 + 尾帧审批卡仍未实跑）。旧 `20261217-*` 各 run（`base-fl2va`、`base-ref`、`director-t2v`、`director-i2v`、`director-fl2v`、`director-r2v` 及轮次 run）**全部不作现行流程正确性物证**，只作历史现场保留在 `output/verify-workbench/`；`20261219-director-fl2v`（原模型周限额 429）、`20261219-director-fl2v-r3`（多段尝试被语义自评阻断）、`20261219-base-fl2va`（修前 BF-3 单帧重出失效现场）与 `20261219-director-i2v`（修前混形状 QC 假阳性现场）同样保留为现场，不作通过物证。真实用户 `director r2v` 会话 `a550f421` 未到 `completed`，其 `identity_break` 根因见 `docs/research/2026-12-18-工作台八条验收路线流程.md` 的 Q3（该会话不因本次 20261219 重验改变状态）。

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
- 素材规则（#448）：ref 与 director r2v 每段参考素材硬上限 4 张（更低目标推荐 2 张），选图优先级 人物 > 场景 > 道具，超预算或超限先舍道具、人物/场景仍超限才硬失败，道具非必要不立；官方 9 图（≤9/3/3/12）仅外部容量契约，不是产品每段上限。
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

## 2026-12-19 六路线实跑记录与验收 skill 评估

本轮按 #453 在含 #454 修复（`0dcd39d` 混形状 QC 逐镜锁定范围、`d286196` 单帧重出本轮反馈注入）的 `integration/spec-437` 主树上用本 skill 驱动真实服务与真实模型，六条路线均已有现行流程 `completed` 记录（真实模型、未设 `MINIMAX_FAKE_PIPELINE`；每条 `cleanup` PASS、无残留监听进程）。证据统一在 `output/verify-workbench/<run-id>/evidence/`。

### 六条路线结果

- **base-fl2va**：
  - `20261219-base-fl2va`（`completed`，60 个证据文件）：launch/doctor PASS；两主流卡界面 approve、按镜修订两轮；终审卡做「首帧重出：…」后 **BF-3 失败现场**——`first-frame-prompt.md` sha256 `93669ebe…`（3034 bytes）与上一轮相同未变，`last-frame-prompt.md` `44fc84fd…`（2924 bytes）不变。根因：帧节点未收到本轮修订（`frame-rounds.jsonl` `active_revisions=[]`），#454 `d286196` 已修（回归 `tests/test_single_frame_redo_feedback_454.py`）。本 run 只作修前现场。
  - `20261219-base-fl2va-r2`（**#454 修复后复验，`completed`**，64 个证据文件，DeepSeek 官方 `deepseek-flash`，配置 sha256 `0e831aae…`，69 条事件）：`#29 → #31` 镜头表通过；`#40` 终审；`#42 revise`＝「首帧重出：…」→ `#53` 重挂终审；`#55 revise`（点名第 1 镜清掉无关通用句与 `Picture 2` 指代）→ `#64/#66 approve` → `#69 completed`。**`first-frame-prompt.md` 重出前 `f64183c5…`（3018 bytes）→ 重出后 `51ec66c2…`（3194 bytes）已变化；`last-frame-prompt.md` 始终 `1bd7d414…`（2798 bytes）不变**（`artifact-first-frame-prompt.md*.txt.meta.json` 与 `artifact-last-frame-prompt.md*.txt.meta.json`）。绕行：首轮 QC POST 报第 1 镜 `identity_break` + 语义分 0.68（正文夹带 `clothing edges...` 通用尾句和不存在的 `Picture 2` 指代，确定性锁定句检查未报缺），按镜 `revise` 删掉后 QC 通过；单帧重出在 QC 阻断状态下仍被接受且只换首帧词。未单独前后对照 `shots/shot-01.md`（重出前未抓；#55 后 `bd264903…` 与 #42 后 `81c03840…` 不同属按镜修订正常变化）。
- **base-ref**：`20261219-base-ref`（`completed`，48 个证据文件）：`stage1_review` 界面通过（`#24 → #26 submit_image`）；零素材起跑派生素材 3 件，素材循环 3 件真实不同 1920×1088 PNG 全部校对报偏差后走合法出口 `keep_description` 定稿（`#31/#33→#39`、`#44/#46→#52`、`#57/#59→#65`）；`#67 asset_extra → #69 no_extras`；单段 4.0s `#84 → #86 submit_video`（真实 `f7237fbd03a9015c` 4.456s/107 帧/1280×736）→ 自动拼 `final.mp4` sha256 `f7237fbd03a9015cc07a7eea75d64afebde622014b73bec672d417a3035c6e58`（与上传视频同字节）；`segments/segment-01.md` sha256 `10688151…`（40893 bytes）。未覆盖：带 feedback 的改段词、校对通过分支（仅代码/测试）。
- **director-t2v**：`20261219-director-t2v`（`completed`，40 个证据文件）：两主流卡界面通过（`#27/#29`、`#36/#38`，无 QC 阻断）；`--duration 4.5` 未给画布，按默认画布 1280×736 规划单段 `opening`（`export_frames=107`）；`#45 segment-01.md`、`#49 initial.mmxpack.zip`（6469 bytes，sha256 `714213848fbc43f46a85dd9b5e030f42e3c409d45309ded234bad5e41d6ccdff`）；`#55 → #57 submit_video` 真实 `f7237fbd03a9015c`（107 帧）；`#61 → #63 submit_delivery`（成片真实 `5544bfebd0a7c588` 30.29s/727 帧 + 最终包，走 `resolve`）→ `#66 final.mp4`、`#67 director/final.mmxpack.zip`、`#68 director/final-film.json` → `#69 completed`。未覆盖：多段、界面交付上传（交付走 `resolve`）。
- **director-i2v**：`20261219-director-i2v`（`completed`，49 个证据文件）：两主流卡界面；**混形状 QC 假阳性现场**——`#40 prompt_review` 首轮报第 1 镜 `identity_break`（第 1 镜 `## ` 节头判 `shot` 形状、第 2/3 镜冒号三字段判 `base_segment` 形状，整组按 `base_segment` 取锁定范围时第 1 镜范围为空串误报），真实首轮数据钉为 `tests/fixtures/mixed_shape_454/director_i2v_first_round.json`，#454 `0dcd39d` 已修（逐镜按自身形状取锁定范围，回归 `tests/test_mixed_shape_identity_break_454.py`）；`#42 revise`（第 1 镜改三字段冒号节头并逐字引用锁定句）→ `#52/#54 approve`。阶段 2：`#60 segment-01.md`、`#62 director_start_image → #64 submit_start_image`（真实 `shot-01-start.png` 1280×736 asset `2fbdc842ea7c533a`）、`#66 initial.mmxpack.zip`（1016905 bytes，sha256 `58f4e54f981dd906e8a23862e38b7787b096bd614481d87ee0d1ebd3ccf918ab`）、`first-frame-prompt.md` sha256 `a75f2979…`（3194 bytes）；`#72/#74 submit_video` 真实 `2ce25bf796f36116`（9.4167s/226 帧，匹配单段 `opening export_frames=226`）；`#78/#80 submit_delivery` → `#83-85` 三产物 → `#86 completed`。未覆盖：多段 `hard_cut` 的 `director_firstframe_review` / `director_segment_image` 双门（本 run `--duration 9.4` 落单段，仅桩用例覆盖）。
- **director-fl2v**：
  - `20261219-director-fl2v`（原模型周限额 429 `You've reached your weekly usage limit... resets at 2026-12-20T08:27:59.043Z`，`failed`，15 个现场文件，已 cleanup）——不作通过物证。
  - `20261219-director-fl2v-r2`（**`completed`**，45 个证据文件，免费模型 `stealth/crux-alpha:free`）：`--duration 14 --canvas-ratio 16:9 --canvas-size 1280x720`；两主流卡界面 approve（QC POST/SEQUENCE 通过，语义分 1=0.95/2=0.90）；阶段 2 `#49 director/segment-01.md` → `#51 director_start_image → #53 submit_start_image`（真实 1920×1088 `1874c17184ea2210.png`，sha256 `1874c171…`，无 409）；`#55 director/initial.mmxpack.zip`（3567000 bytes，sha256 `3ddbfcc857922bf3b22f49b73ad74624b168f471f9bb9eeddb4c069608c1f4ed`）、`#56 briefing-01`；`#61 segment_video → #63 submit_video` 派生 328 帧（计划 `total_frames=328`，单段 `opening` `export_frames=declared_frames=328`；从真实 `3952fa822f4cf599.mp4` 372 帧裁剪派生 328 帧/13.6667s/1280×736，sha256 `7fb3ae01db3ce885…`，upload 得 asset `…/7fb3ae01db3ce885`）；`#67 director_delivery → #69 submit_delivery`（成片真实 `5544bfebd0a7c588.mp4` 30.29s/727 帧/1280×736 + 会话盘 `director/initial.mmxpack.zip`）→ `#72-74` 交付产物 → `#75 completed`。`first-frame-prompt.md` sha256 `004cb2b90c59cf4a8c9ea6c1b903600fcd1292aaffafeddd48da7e212cf5f05a`（2879 bytes）、`last-frame-prompt.md` `c71c2847b74a16407664f54ec1b0f3c59a7728a227e644e89ab36d2367e98bf5`（3021 bytes）。**未触发** `director_firstframe_review` / `director_segment_image` / `director_tailframe_review`（`--duration 14` ≤15s 落 `形式：单段`，规划只有 1 段 `opening`）。
  - `20261219-director-fl2v-r3`（**未通过的多段额外尝试，`awaiting_human`，36 个证据文件，已 cleanup）**：`--duration 24` + 多场题面，stage1 判 `形式：短叙事`、5 镜；免费模型逐镜词夹带 `### 解题步骤` / `### 最终答案` / `写作步骤：` 包装；首轮 QC 报第 3 镜低语义分 0.78（其余 0.80–0.89）；按镜 `revise` 清 shot-03 包装（sha256 `d2740482…`，3098 bytes）后重评反报 shot 1–4 `identity_break` 阻断且分数降到 0.45/0.62/0.64/0.78（第 5 镜 0.92），而确定性锁定句检查全过——免费模型语义自评噪声与确定性检查矛盾，未再耗轮。多段双门 + 尾帧审批卡仍未被任何真实 run 覆盖。
- **director-r2v**：`20261219-director-r2v`（**`completed`**，46 个证据文件，96 条事件）：`--duration 5 --canvas-ratio 16:9 --canvas-size 1280x720` 零素材起跑；`#29 → #31`、`#36 → #38` 两主流卡界面通过；素材循环 2 件：`#43 picture-01.md`（橘猫综合母版）→ `#46 asset_image(1)` 交真实 `2cb20e5afb88597c.png` → `#52` 校对偏差 5 处（图中是石阶上女子）→ `#54 keep_description` 定稿；`#56 picture-02.md`（竹林石阶清晨母版）→ `#59 asset_image(2)` 交真实 `d8711c10c5e1434a.png` → `#66` 读图校对调用失败（`role_vision` APIError/Connection error，模型 `stealth/crux-alpha:free`），系统按「校对未完成，本件已定稿」定稿继续；无 `asset_extra`、无 `director_start_image`、无根首/尾帧提示词（符合 Q1）。阶段 2：`plan.json` `total_frames=124` 单段 `opening`（`declared_frames=export_frames=124`，5.166667s，`give_images=["assets"]`）；`#72 segment-01.md`、`#76 initial.mmxpack.zip`（6543381 bytes，sha256 `60ec10d74e5c8f0551226e123fb2952b599e2510170d1da1ca52502682578d64`）、`#77 briefing-01` → `#82 segment_video(1)`。段视频：从真实 `89c07b808dad8eae.mp4`（153 帧）裁剪派生 124 帧/5.166667s/1280×736（sha256 `4b9bf7ff…`，asset `…/4b9bf7ffcf0fb8df`）→ `#84 submit_video` → `#88 director_delivery`；成片真实 `5544bfebd0a7c588.mp4`（1280×736）+ 会话盘最终包（asset `…/60ec10d74e5c8f05`）→ `#90 submit_delivery` → `#93 final.mp4`、`#94 director/final.mmxpack.zip`、`#95 final-film.json` → `#96 completed`（r2v 成片画幅强制核对通过）。**配置切换续跑**：前半（两卡、素材循环、阶段 2）跑在 Crux Alpha（config sha256 `943c7097…`，留档 `config-source-crux.json` / `launch-crux.json`）；用户裁定太慢后停旧服务（pid 18264 / listener 7564，只杀 `state.json` 记录的进程），把隔离 `data-root/config/agent.yaml` 换成主树 DeepSeek 配置（sha256 `0e831aae964627c61e19f6c8d0f3940511f2bfb17c750e8049a6c5be769e6944`，`provider=deepseek model=deepseek-flash base_url=https://api.deepseek.com/v1`）同端口同 data-root 重启（pid 18008 / listener 20248），`state.json`、`evidence/config-source.json`、`launch.json` 更新并留 `restart` 记录，`doctor` 17 项 PASS；重启后会话仍 `awaiting_human` 待 `segment_video(1)`（未变 `interrupted`，未调 `start`）。`director/plan.json` 不在产物索引，`artifact` 报错后手工从会话盘复制为 `evidence/plan.json`；成片与包上传间隔 2 秒避开同秒证据覆盖。

### 发现的 skill 缺口、错时序与需再修项

> **2026-12-19 #437 retro 修复状态**：第 1、2、3、5、6、7 条已修（配方命令改 >15s 多场题面 + 画布 `16:9 1280x720`；`wb_verify.py` 新增 `evidence_stem` 走 `_free_stem`、`wait` 超时提示「会话仍在跑，可再 wait」、`doctor` 增 `llm-probe` 提前暴露 429/401；`plan.json` 读取与无引导段帧数精确派生已写入对应配方 Gotcha；node 面板按 route/director_mode 过滤并跨 job 累计状态已实现在工作台）。第 4、8 条仍为环境/未覆盖风险。

1. **`director-fl2v` 配方示例与段数规则矛盾（已在 #437 retro 修复）**：`--duration 14` ≤15s 被 screenwriter 判 `形式：单段`，segment planner 只出 1 段 `opening`，`director_firstframe_review` / `director_segment_image` / `director_tailframe_review` 永远到不了；配方却要求「必须覆盖多段双门 + 尾帧审批卡」。已把 fl2v 配方示例改成 `--duration 24` 多场题面，并加「段数与 `--duration`」说明（单段档不覆盖双门）。i2v 配方同步改为 `--duration 24` 多场题面并注明；t2v/r2v 配方示例本就是单段（5s），已在 Gotcha/尾注写明单段未覆盖多段。
2. **`wb_verify.py upload-asset` 同秒证据覆盖（已在 #437 retro 修复）**：上传证据名 `upload-<short>-<stamp>.json` 只用秒级时间戳、未走 `_free_stem`；fl2v-r2 连续上传成片与最终包落在同秒，成片那份 JSON 被包覆盖丢失（只剩 `upload-fac44328-20261219T063200Z.json` 是包）；r2v 改用 `sleep 2` 间隔绕开。现已新增 `evidence_stem(evidence_dir, prefix)` 走 `_free_stem`，`upload-asset` 与 `resolve` 均使用，同秒不覆盖（回归 `tests/test_verify_workbench_helper.py` + 变异 `verify_helper_upload_evidence_overwrites_same_second`）。
3. **`wait` 1800s 超时对慢模型不够（已在 #437 retro 修复）**：fl2v-r2 首个 `wait --timeout 1800` 在免费模型下单节点超时返回 FAIL，但会话仍在 running，再次 `wait` 才等到（写 `-r2..r7` 轮次文件）；`wait` 超时提示现追加 `wait_timeout_hint(status)`（running/awaiting_human → 「会话仍在跑，可再 wait（不要重启或重建）」）。
4. **免费模型噪声（环境/模型风险，非产品缺陷，但 skill 未提示）**：`stealth/crux-alpha:free` 单节点 2–8 分钟；在短叙事下逐镜词夹带 `### 解题步骤` / `### 最终答案` 包装；语义自评波动会把正常正文报 `identity_break`/低分（fl2v-r3、base-fl2va-r2 首轮），甚至与确定性锁定句检查矛盾（fl2v-r3）；读图校对还会 APIError/Connection error（r2v 素材 2，系统按「校对未完成·本件已定稿」继续）。建议在 skill 里写明慢/免费模型下的等待与恢复预期，或验收默认用稳定模型（本轮 base-fl2va-r2 切 DeepSeek 官方 `deepseek-flash` 后很快跑通）。已加 `doctor` 的 `llm-probe`（最小 chat 请求，提前暴露 429 限流/额度与 401 鉴权失败）。
5. **`director-r2v` 配方画布与现有真实媒体不匹配（已在 #437 retro 修复）**：示例 `--canvas-ratio 9:16 --canvas-size 720x1280` 与仓内多数 1280×736 真实成片冲突，r2v 成片画幅强制核对会 422 `final_film_mismatch`。配方示例已改为 `--canvas-ratio 16:9 --canvas-size 1280x720`，Gotchas 保留说明。
6. **`director/plan.json` 不是可 `artifact` 的产物（已在 #437 retro 配方说明）**：`wb_verify.py artifact --name director/plan.json` 报「产物里找不到」；配方已说明从会话盘/session-state 读或手工复制进证据，`initial.mmxpack.zip` 在产物索引。
7. **无引导段帧数精确匹配（已在 #437 retro 写入 fl2v 配方 Gotcha）**：单段 `opening`（无引导）要求视频实际帧数精确等于 `declared_frames`（fl2v-r2 328、i2v 226、r2v 124），现有真实 mp4 常不匹配，需在 `.scratch/verify-workbench/$RUN/derived/` 裁剪派生并记录派生 sha256，原文件不动。
8. **仍未覆盖的真实分支**：fl2v 多段 `director_firstframe_review` / `director_segment_image` 双门与 `director_tailframe_review` 尾帧审批卡（真实 run 未覆盖）、i2v / t2v / r2v 多段、界面「交付」tab 上传（本批走 `resolve` 生产决议）、ref 带 feedback 改段词与「校对通过」分支、真实 ComfyUI 出图/出片（按验收边界归用户）。另：`director-r2v` 真实用户会话 `a550f421` 的 `identity_break`（Q3）不在本轮单段 r2v 路径上，未因本轮重验而关闭。
