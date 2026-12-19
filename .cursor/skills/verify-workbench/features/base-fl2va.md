# base 首尾帧（base + FL2VA）

base 路线的 FL2VA（首尾帧）变体同样是提示词产出，不调 ComfyUI 出图：阶段 1 生成**整片**的两份帧词——首帧提示词 `first-frame-prompt.md` 与尾帧提示词 `last-frame-prompt.md`；**没有逐镜或逐段首帧词**（逐回产物是 `shots/shot-NN.md` 逐镜全量描述词）。用户过两张主流审查卡；在「终审逐镜词（语义项由你裁定）」卡上，除了按镜修订逐镜词，还能要求只重出首帧词或只重出尾帧词（意见写「首帧重出：…」或「尾帧重出：…」，一轮只许一帧）。通过后 `completed`。`20261217-base-fl2va` 旧 run 是旧验收 skill 流程驱动的历史现场（修前阻断），不作现行正确流程物证；用户未把它列为实跑基线。

## Sub-features

- `BF-1` 创建 base FL2VA 会话并起跑（起步澄清可跳过）。
- `BF-2` 镜头表审 `mainstream_shot_review`：通过，或按镜提修订意见（普通意见只重写被点名镜的 `shot-table.md` 条目、重算 PRE 预检，仍挂回镜头表审卡；#450）。
- `BF-3` 终审卡单帧重出：`首帧重出：…` 或 `尾帧重出：…` 只重出对应那一帧的词（同轮只许一帧）。
- `BF-4` 终审 `mainstream_prompt_review` 通过、QC 阻断项按镜修订，及完成态产物 `first-frame-prompt.md` / `last-frame-prompt.md`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」。
2. 路线选「首尾帧（base）」；「生成方式」选「FL2VA（首尾帧）」（表单默认值也是它，仍请显式选）；时长 5；点「创建并开始」；起步澄清出现点「跳过」。
3. 「审查与待办」tab 的「审查镜头表（逐镜写词前）」卡：点「通过，开始逐镜写词」，或写「第 N 镜：……」提交意见（只重写被点名镜的 `shot-table.md` 条目并重算预检，仍停在本卡；#450。确认后再点「通过，开始逐镜写词」，才会写逐镜词并改挂终审卡）。
4. 随后「终审逐镜词（语义项由你裁定）」卡：可见 QC 阻断项；想换掉首帧或尾帧提示词时，在意见框写「首帧重出：……」或「尾帧重出：……」，点「提交意见并重写被点名镜」；否则直接点「通过，交付」。
5. 状态变已完成，在「产物」tab 看 `first-frame-prompt.md` 与 `last-frame-prompt.md`。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-base-fl2va`；`$SID` 在 `create` 后赋值。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route base --variant FL2VA --duration 5
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`。
- **镜头表审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  ```
  期望 `[wait] PASS status=awaiting_human pending=['mainstream_shot_review']` 与 `[review] PASS`。
- **等终审（含两张帧词）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name first-frame-prompt.md
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name last-frame-prompt.md
  ```
  期望 `[artifact] PASS name=first-frame-prompt.md bytes=... sha256=...` 与 `name=last-frame-prompt.md` 两条落盘。记下首帧那份的 sha256。
- **单帧重出**（可选；在终审卡上做）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action revise --text "首帧重出：把起幅改成雪夜街口的中景，人物撑黑伞站在左侧，画面更冷。"
  ```
  期望 `[review] PASS kind=mainstream_prompt_review action=revise`；之后可能再挂一张 `mainstream_prompt_review` 待办，重跑 `wait --kind mainstream_prompt_review`。用 `artifact` 再抓 `first-frame-prompt.md`：sha256 应变化；`last-frame-prompt.md` 的 sha256 应不变（证明只重出了一帧）。要换尾帧把文本改成 `尾帧重出：……`。
- **处理 QC/终审通过**（卡上若有 QC 阻断项先按镜修订，同 base T2VA）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 120
  ```
  期望 `[review] PASS`、`[wait] PASS status=completed pending=[]`。
- **保全证据并清理**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py shot --run-id "$RUN" --session "$SID" --tab 产物 --name final-artifacts-tab
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[cleanup] PASS 证据仍在：...（N 个文件）`。

## Gotchas

- 单帧重出只在 `mainstream_prompt_review` 卡上做（不是镜头表审阶段），意见文本要写「首帧重出：…」或「尾帧重出：…」；同一轮只允许重出一帧，一轮里同时要首帧和尾帧会被拒。
- 写了「尾帧」的请求不会被识别成首帧重出；要换哪一帧就在那一条意见里写清「首帧」或「尾帧」。
- FL2VA 的产物在**根目录**：`first-frame-prompt.md` / `last-frame-prompt.md`，不是 I2VA 的逐镜 `shots/firstframe-NN.md`；别按错产物名抓 `artifact`。**没有逐段/逐镜首帧词**：FL2VA 的帧词只有整片这两份；也没有阶段 2 或段循环。
- 镜头表审阶段的普通「第 N 镜：…」意见（#450）只重写被点名镜的 `shot-table.md` 条目并重算 PRE 预检、仍挂回 `mainstream_shot_review`；逐镜词与 `mainstream_prompt_review` 等 approve 后才出现。终审阶段的普通「第 N 镜：…」意见才改写被点名镜的逐镜词。
- 统一链里旧 `frame_submission` 卡已退役，不再出现在新主流 FL2VA 会话的待办里；看不到它是对的。
- QC 阻断项、按镜修订意见（「第 N 镜：……」，不是「首帧/尾帧重出」句式）与单帧重出是不同的修订类型：写混了会被拒绝或不起作用。
- 和 base 其它变体一样，通过终审后直接 `completed`，没有段循环、没有导演台交付卡。
- **2026-12-17 实跑阻断（run `20261217-base-fl2va`，已修）**：QC POST 在第 1 镜报 `rendered_text`（「第 1 镜的词要求画面里出现可读文字」），但第 1 镜正文并没有要求渲染文字——触发器是全片锁定句 `No other animal, no human and no visible text appears anywhere in the film.`（在 `session-state.json` 的 `stage_state.film_lock.appearance[14]`）。旧 `_asks_for_rendered_text()` 用子串 `text appears` 命中 `visible text appears`，而旧否定词表匹配不到 `no visible text`。现已改为逐处命中、按命中词所在分句的前文判断否定（`src/minimax_h3_prompt/qc_gates.py` 的 `_negated_rendered_text` / `_asks_for_rendered_text`），同一镜里否定锁句不再吞掉别处的正向要求；回归用例在 `tests/test_qc_gates_407.py`，两条守卫变异 `qc_rendered_text_negation_matches_whole_text` 与 `qc_rendered_text_negation_disabled` 均能杀死。旧阻断证据仍保留：`output/verify-workbench/20261217-base-fl2va/evidence/shot-final-prompt-review-blocked.png` 与同目录 `session-fac44328-*.json`（那是修前现场）。
- 同一次实跑验证了单帧重出（BF-3）：`review --kind mainstream_prompt_review --action revise --text "首帧重出：……"` 通过卡片生效，`first-frame-prompt.md` 的 sha256 `d4c1b635…` → `bb083cd5…`，`last-frame-prompt.md` 仍是 `2df75a76…`（只重出了首帧）。helper 的 `wait` / `review` / `artifact` 证据同名时现在自动换 `-r2`、`-r3` 轮次后缀（`wb_verify.py` 的 `_free_stem`），不再覆盖前一轮 before/after 截图与 JSON。

现行流程实跑记录（2026-12-19，run `20261219-base-fl2va`，真实模型、主树分支 `integration/spec-437`、证据 `output/verify-workbench/20261219-base-fl2va/evidence/` 60 个文件、cleanup PASS）：
- 结果：**流程走通到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`，状态见 `session-fac44328-session-state.json`）。launch/doctor PASS；两主流卡走界面 `review`：事件 `#29 shot_review created → #31 approve`；`#42 prompt_review created` → `#44 revise`（第 1 镜）→ `#55 created / #57 revise`（第 1、2 镜）→ `#68 created / #70 revise`（`首帧重出：把起幅改成清晨竹林石阶的远景……`）→ `#83 created / #85 approve` → `#88 completed`。
- **BF-3 单帧重出失败现场（已由 #454 `d286196` 修，本 run 是修前现场）**：`#70` 的「首帧重出」提交后（证据 `review-mainstream_prompt_review-revise-fac44328-r3.json`），`first-frame-prompt.md` 的 sha256 仍是 `93669ebea1b0155c61b059e140df65b3c5939e8d2c16f33564ee34a97bef2e81`（3034 bytes，与 r2 的 `artifact-first-frame-prompt.md*.txt.meta.json` 相同，**没随意见变化**）；`last-frame-prompt.md` `44fc84fddd890c5202f880ab67d50fb617eda6ad3995d2ec7072efc49d93a176`（2924 bytes）不变；`shots/shot-01.md` `af47159e215064109e0b0ebc9596b05e04574bf9315598f58b25d993812786ea`（2768 bytes）。根因是帧节点没收到本轮修订（`frame-rounds.jsonl` 的 `active_revisions` 记成 `[]`），#454 把本轮 `revisions` 注入帧节点并让台账记 `feedback_this_round` / `active_revisions`。本 run 的产物与证据只作修前现场；#454 修复后的单帧重出复验见本节末尾 / `README.md` 评估节。
- 注册回归用例：`tests/test_single_frame_redo_feedback_454.py`。

#454 修复后的单帧重出真实验收（2026-12-19，run `20261219-base-fl2va-r2`，**新 run，与上面的 `20261219-base-fl2va` 原 run 区分**；DeepSeek 官方接口 `deepseek-flash`，主树配置 sha256 `0e831aae964627c61e19f6c8d0f3940511f2bfb17c750e8049a6c5be769e6944`，证据 `output/verify-workbench/20261219-base-fl2va-r2/evidence/` 64 个文件，cleanup PASS）：
- 结果：**已到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`）。事件链（`session-fac44328-events.jsonl`，69 条）：`#29 shot_review created → #31 approve`；`#40 prompt_review created`；**`#42 revise`（`首帧重出：把起幅改成清晨竹林石阶的远景，薄雾里一只橘猫蜷在石阶上尚未醒来……`）**→ `#46-50` 重写产物 → `#53 prompt_review created` 重挂；`#55 revise`（`第 1 镜：…` 清掉与橘猫无关的 `clothing edges...` 句和 `Picture 2` 指代）→ `#57-61` → `#64 created → #66 approve` → `#69 completed`。
- **单帧重出物证（#454 `d286196` 在真实路径生效）**：重出前 `artifact-first-frame-prompt.md.txt`（3018 bytes）sha256 `f64183c5f2d8a664da550cdca897e556a3769bdc166212a30d542b9c5ffb0142`；`#42` 后 `artifact-first-frame-prompt.md-r2.txt`（3194 bytes）sha256 `51ec66c25668225d722a70831a435157ee4ea93abb70b90ee3c288059619f34a`（**已变化**）；`last-frame-prompt.md` 重出前后及 `#55` 后再抓均为 `1bd7d4145f60f590ed6502b92f0907e79daf88f6f5f0805c17b14b79f8fc28d4`（2798 bytes，见 `.txt` / `-r2` / `-r3` / `-r4` 的 meta，**不变**）；`shots/shot-01.md` `#55` 后 `bd26490344373955f2d55010e9bf144108f18081d6d63ea4646951eecea88135`（7255 bytes，与 `#42` 后 `81c03840…` 不同，是正常按镜修订；重出前未单独抓 shot-01，故「帧重出不动逐镜词」在本 run 未单独前后对照）。
- 附注（免费/DeepSeek 模型语义自评噪声）：本 run 终审首轮 QC POST 报第 1 镜 `identity_break` + 低语义分 0.68（镜头正文含通用尾句 `Keep every character's silhouette, facial outline, and clothing edges...` 与不存在的 `Picture 2` 指代，确定性锁定句检查并未报缺）；按镜 `revise` 删掉这两处后 QC POST 通过，语义自评恢复，无需改产品代码。单帧重出本身在 QC 阻断状态下仍被接受并只换了首帧词。

旧验收 skill 流程的实跑记录（run `20261217-base-fl2va`，**仅历史现场，不作现行正确流程物证**）：launch/doctor/两审查卡/镜头表 approve/终审按镜修订/单帧重出（BF-3；`first-frame-prompt.md` sha256 `d4c1b635…` → `bb083cd5…`，`last-frame-prompt.md` 仍是 `2df75a76…`）/证据/cleanup 都通，但那次终审被 QC `rendered_text` 假阳性阻断，没能到 `completed`（见上条 Gotchas）。QC 误判已修并过定向用例与变异；按用户 2026-12-18 更正，旧 run 是旧流程产物；**按现行正确流程重跑到 `completed` 的端到端验收尚待做**，做后把新 run-id 补到这里。
