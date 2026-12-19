# 导演台首尾帧（director + fl2v）

导演台（`director`）路线的首尾帧（`fl2v`）模式：两张主流审查卡通过后，后端**立刻**跑阶段 2 规划（写 `director/plan.json`，为 `index>1` 且首帧槽的段——`camera_cut`——批量写 `director/firstframe-NN.md`，写可落盘的段词），随后挂「开场首帧」卡，用户交开场首帧图（必填），可再交全片尾帧图。**不是每段都有段首帧提示词**：整片根帧词 `first-frame-prompt.md` + `last-frame-prompt.md` 在阶段 1 产出（用来生成开场首帧图/全片尾帧图）；第 1 段 `opening` 没有 `director/firstframe-NN.md`（起点是用户交的 `director/assets/01/start.*`），也没有 `director_firstframe_review`；`continue`/`camera_same`/`ending` 无首帧词；只有 `camera_cut`（且 `index>1`）有段首帧词审批与段首帧图双门；有尾帧槽的段（`camera_cut`/`camera_same`/`ending`，`ending` 已交全片尾帧则跳过）才有 `director/tailframe-NN.md`。已知形态（测试桩三段 opening / camera_cut / ending）里：第 1 段 opening 先挂段视频卡；切镜段先挂「第 N 段的段首帧词」审批（`director_firstframe_review`），批准后交该段首帧图（`director_segment_image`），交图后写该段运动词并出尾帧词、挂「段尾帧词」审批（`director_tailframe_review`，界面卡），批准后才挂该段的段视频卡。所有段通过后交付归档，同 t2v/i2v。旧 run `20261217-director-fl2v` 是旧错误流程产物，只作历史现场、不作现行流程物证。

## Sub-features

- `DT-1` 创建 director fl2v 会话（生成方式 fl2v、节点 id、段间引导模式、成片画布）。
- `DT-2` 两主流审查卡 `mainstream_shot_review` → `mainstream_prompt_review`。
- `DT-3` 开场首帧 `director_start_image`：必填 `start_asset_id`，可选 `end_asset_id`（全片尾帧）；画幅不符要显式确认。
- `DT-4` 段首帧词审批 `director_firstframe_review` → 段首帧图 `director_segment_image`（`submit_segment_image`）。
- `DT-5` 段尾帧词审批 `director_tailframe_review`（界面卡「第 N 段的段尾帧词」`section[data-director-tailframe-review]`；approve / revise，revise 只收 `layer=frame`）。
- `DT-6` 段循环 `segment_video` 与交付 `director_delivery`（成片 mp4 + 最终包 zip）→ `completed`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「导演台（director）」；「导演台生成方式」选「首尾帧生视频（fl2v）」；填「导演台节点 id」；选段间引导模式与成片画布；点「创建并开始」；起步澄清出现点「跳过」。
2. 「审查与待办」tab 过两张主流卡（同 base 口径）。
3. 「开场首帧」卡：`#director-start-upload` 上传开场首帧（或 `#director-start-asset` 选已传素材），可选 `#director-film-end-upload` / `#director-film-end-asset` 交全片尾帧；点「提交开场首帧并继续」；画幅不一致时勾 `confirm-aspect-mismatch` 再点「确认比例并提交」。
4. 随后按会话停点操作「审查与待办」：
   - 第 1 段：段视频卡 `[data-segment-index="N"]` 上传视频点「提交视频」。
   - 切镜段的「第 N 段的段首帧词」卡（`section[data-director-firstframe-review]`）：点「通过」，或在 `#firstframe-revision-text` 写意见点「提交意见并重出本段」。
   - 「第 N 段的段首帧」卡：`#director-segment-image-upload` 上传图 / `#director-segment-image` 选素材，点「提交段首帧并继续」。
   - 「第 N 段的段尾帧词」卡（`section[data-director-tailframe-review]`）：点「通过」，或在 `#tailframe-revision-text` 写意见点「提交意见并重出本段」；重出后重挂同卡。
   - 之后该段段视频卡才出现，逐段交视频。
5. 全段通过后到「交付」tab：`#delivery-film-upload` 成片 + `#delivery-pack-upload` 最终包 →「提交成片与最终包并归档」→ `[data-delivery-result]` 已交付。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-director-fl2v`；`$SID` 在 `create` 后赋值。
- 用户侧真实媒体文件：开场首帧 `$OPENING_PNG`、可选全片尾帧 `$FILM_END_PNG`、切镜段首帧图 `$SEG_PNG`、每段真实段视频 `$SEG_MP4`、整片成片 `$FILM_MP4`。帧图/视频不带语义名上传；最终包取会话盘上 `director/initial.mmxpack.zip`。
- 段数与段型由真实规划决定（桩测试的 opening / camera_cut / ending 是参考形态）；每到一个停点先用 `pending` 或 `wait`（不带 kind）看 pending 里有什么再走。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode fl2v --duration 24 --canvas-ratio 16:9 --canvas-size 1280x720 --plot "清晨的竹林石阶上，橘猫醒来伸懒腰；上午它穿过街道走进咖啡店的玻璃窗前坐下；傍晚回到竹林石阶，安静地望向镜头"
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`。
  **段数与 `--duration`**（#437 retro 修正）：screenwriter 首行 `形式：` 由时长决定——≤15s 判「单段」（只出 1 段 `opening`），要覆盖切镜段 `director_firstframe_review` / `director_segment_image` 双门与 `director_tailframe_review` 尾帧审批卡必须给 >15s（本例 24s）并写**多场**题面；只验单段流程时可改回 `--duration 14`，但必须接受本 run 不覆盖双门。
- **两审查卡**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action approve
  ```
  有 QC 阻断先按镜 `--action revise --text "第 N 镜：……"`，再 `wait` 回来直到通过。
- **交开场首帧（+可选全片尾帧）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_start_image --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$OPENING_PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_start_image --decision submit_start_image --start-asset-id "$OPENING"
  ```
  `$OPENING` 是该次 `upload-asset` 的 `asset_id`。要同时交全片尾帧：先 `upload-asset --file "$FILM_END_PNG"` 得到 `$END`，再在 `resolve` 末尾加 `--end-asset-id "$END"`；不交就不传。画幅超差回 409 `aspect_mismatch_unconfirmed` 时，在 `resolve` 末尾加 `--confirm-aspect-mismatch` 重发。
- **第 1 段交视频**（开场首帧提交后，opening 段直接挂视频卡；阶段 2 规划已在开场首帧卡之前落盘，不重跑规划）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py pending --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  期望 `[wait] PASS ... pending=['segment_video']`、`[resolve] PASS`。`$VID` 为该次 `upload-asset` 的 `asset_id`。若有多段，先确认 `pending` 的 `segment_index` 是 1 再交 `$SEG_MP4`（别把第 2 段的视频交给第 1 段）。
- **切镜段：段首帧词审批 → 段首帧图**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_firstframe_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind director_firstframe_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_segment_image --timeout 600
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_segment_image --decision submit_segment_image --asset-id "$SEG_IMG"
  ```
  期望 `[review] PASS kind=director_firstframe_review action=approve`、`[wait] ... pending=['director_segment_image']`、`[resolve] PASS`。审批卡 `reason` 点名「段首帧词批准门」；未批准前该段运动词不落盘。要改段首帧词用 `--action revise --text "……"`（界面卡会按画面级 `frame` 提交修订）。段首帧图不带语义名，`$SEG_IMG` 为该次 `upload-asset` 的 `asset_id`。
- **段尾帧词审批（界面卡）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_tailframe_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind director_tailframe_review --action approve
  ```
  期望 `[wait] PASS ... pending=['director_tailframe_review']` 与 `[review] PASS kind=director_tailframe_review action=approve`。界面卡是「第 N 段的段尾帧词」（`DirectorTailframeReviewCard.vue`，正文读 `director/tailframe-NN.md`），`reason` 点名「段尾帧词批准门」；尾帧词未批准前不挂 `segment_video`。要重出尾帧词是在同一张卡写画面级意见（界面自动按 `layer=frame` 提交）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind director_tailframe_review --action revise --text "第 2 段尾帧：……"
  ```
  等价的生产 API 用法仍是 `resolve --kind director_tailframe_review --decision revise --layer 只改画面 --text "……"`（必须显式给 `--layer 只改画面`，默认「剧情分镜」会被拒）。之后会重出词并重新挂一张 `director_tailframe_review`，回到 `wait`。段首帧图交回后步进机补写该段运动词、出尾帧词并挂这张审批卡；尾帧词批准后才出现该段的 `segment_video` 待办：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  对所有切镜段重复「段首帧词审批 → 段首帧图 → 段尾帧词审批 → 段视频」直到全段通过；有尾帧槽的后续段也会挂 `director_tailframe_review`，同样用 `review --kind director_tailframe_review --action approve`（多个同 kind 待办时先看卡面段号）。
- **交付归档**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_delivery --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$FILM_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file ".scratch/verify-workbench/$RUN/data-root/output/sessions/$SID/director/initial.mmxpack.zip"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_delivery --decision submit_delivery --video-asset-id "$FILM" --pack-asset-id "$PACK"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 300
  ```
  期望 `[wait] PASS pending=['director_delivery']`、两次 `[upload-asset] PASS`（`$FILM` / `$PACK`）、`[resolve] PASS`、`[wait] PASS status=completed pending=[]`。
- **保全证据并清理**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name director/initial.mmxpack.zip
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[artifact] PASS ...` 与 `[cleanup] PASS 证据仍在：...`。

## Gotchas

- **尾帧词审批卡**：`director_tailframe_review` 的界面卡在「审查与待办」tab（`DirectorTailframeReviewCard.vue`，`section[data-director-tailframe-review]`、意见框 `#tailframe-revision-text`），`wb_verify.py review` 已把它列为五张现行审查卡之一。卡面段号来自待办 `segment_index`（同 kind 多条时逐张按段号处理）；重出后重挂新卡、不级联。
- `director_tailframe_review` 的 `approve` 不接受 `revisions`；`revise` 只收画面级层 `layer=frame`（界面卡自动按 `frame` 提交，helper `review --action revise --text` 即可；直接走 `resolve` 时须带 `--layer 只改画面`，带默认「剧情分镜」会被拒并提示设定问题回阶段 1 重跑）。`director_firstframe_review` 的界面卡已按 `frame` 提交意见，用 `review --action revise` 即可。
- `director_segment_tailframe` / `director_segment_firstframe`（用户主动换某段尾帧/首帧图，`decision=submit_segment_tailframe` / `submit_segment_firstframe`）仍没有挂卡入口，不在本路线正常验收流程里；别把它与已落地的 `director_tailframe_review` 审批卡混为一谈。
- `director_start_image` 对 fl2v 必交 `start_asset_id`，`end_asset_id` 可选（全片尾帧）；画幅超差要 `--confirm-aspect-mismatch`；交图时画幅尽量选与计划一致的素材。
- **Q4 四类提示词改法（#452 现状）**：段首帧词在 `director_firstframe_review` 卡用 `--action revise --text`（只收画面级 `layer=frame`；重出本段词重挂同卡，不级联、不删已交图、不改段词）；段尾帧词用 `review --kind director_tailframe_review --action revise --text`（界面卡自动按 `frame` 提交；直接 API 时 `resolve --decision revise --layer 只改画面`）；段运动词无独立改词卡，只对**已通过**段用 `reopen --segment N --feedback "……"` 走 `director_rewrite`（空 feedback 级联重跑；fl2v/r2v 默认作废第 N..末段，i2v 只废本段）；**整片根帧词** `first-frame-prompt.md` / `last-frame-prompt.md` 在终审卡 `mainstream_prompt_review` 写 `review --kind mainstream_prompt_review --action revise --text "尾帧重出：……"`（或「首帧重出：……」）：只重对应根文件、另一根文件与逐镜词（`shots/shot-NN.md`）逐字节不动，同轮只许一帧、两帧都要改走画面层整包修订；失败不落半成品，原根词与逐镜词保持原样（job/session 按既有失败收口）。
- **Q1**：整片根帧词 `first-frame-prompt.md` / `last-frame-prompt.md` 是整片级、不是逐段；逐段 `director/firstframe-NN.md` 只给 `index>1` 的 `camera_cut`；第 1 段 opening 与 continue/camera_same/ending 无段首帧词。
- **Q2**：fl2v 与 i2v 仍受开场首帧硬闸（`opening_start_still_missing` / `_require_start_still`）；阶段 1 两主流卡不要求开场图，词终审 approve 后先阶段 2 规划、再挂 `director_start_image`；缺开场图不能打包/进段循环。
- 第 1 段 opening 的段首帧由开场首帧承接，没有 `director_firstframe_review` / `director_segment_image`；`director_firstframe_review` 从切镜段（`camera_cut`，且 `index>1`）才开始，**不是每段都有段首帧词**。fl2v 不是 i2v：不要漏掉 `director_tailframe_review` 这步直接等 `segment_video`；但只有带尾帧槽的段才有尾帧词审批，`ending` 已交全片尾帧时跳过。
- 旧 run `20261217-director-fl2v` 的「单段 opening 到 completed」记录属于旧验收 skill 错误流程产物（只作历史现场），**不能当现行正确流程物证**。

- **段数与 `--duration`（实跑缺口）**：screenwriter 首行 `形式：` 由时长决定——≤15s 判 `单段`（1 段）、15–60s 判 `短叙事`（2–6 段）、>60s 判 `长叙事`（≥5 段）。配方示例的 `--duration 14` 必然只规划 1 段 `opening`，**触发不了**切镜段的 `director_firstframe_review` / `director_segment_image` 双门和 `director_tailframe_review` 尾帧审批卡；要实跑这些门必须给 >15s（如 24s）并写多场题面，让规划出多段。当前免费模型在 `短叙事` 下还会在逐镜词里夹带 `### 解题步骤` / `### 最终答案` 包装、语义自评波动报 `identity_break`（见 `-r3` 现场），多段实跑建议用稳定模型。

- **无引导段帧数精确匹配**：单段 `opening`（无引导）要求段视频实际帧数精确等于 `plan.json` 的 `declared_frames`（fl2v-r2 为 328），现有真实 mp4 常不匹配；在 `.scratch/verify-workbench/$RUN/derived/` 用 ffmpeg 裁剪派生出精确帧数版本并记录派生 sha256，原文件不动（r2v 124、i2v 226 同口径）。

现行流程实跑记录（2026-12-19，真实模型 `stealth/crux-alpha:free`、主树分支 `integration/spec-437`；先前 `output/verify-workbench/20261219-director-fl2v/` 因原模型周限额 429 `You've reached your weekly usage limit... resets at 2026-12-20T08:27:59.043Z` 失败，仅留 15 个失败现场文件，已 cleanup，不作通过物证）：
- **run `20261219-director-fl2v-r2`：已到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`，证据 `output/verify-workbench/20261219-director-fl2v-r2/evidence/` 45 个文件，cleanup PASS）。create 参数：`--director-mode fl2v --duration 14 --canvas-ratio 16:9 --canvas-size 1280x720`。
  - 事件链（`session-fac44328-events.jsonl`）：launch/doctor PASS → `review` 两主流卡 approve（无 QC 阻断，QC POST/SEQUENCE 通过、语义分 1=0.95 / 2=0.90）→ `#49` 阶段 2 先写 `director/segment-01.md`，随后挂 `#51 director_start_image` → `resolve submit_start_image`（真实 1920×1088 `1874c17184ea2210.png`，asset `…/1874c17184ea2210`，sha256 `1874c17184ea22106cef3c990f9a36b7469810b7d11c5b27113abc79679584ed`，无 409）→ 打包 `director/initial.mmxpack.zip`（`#55/#56`，3567000 bytes，sha256 `3ddbfcc857922bf3b22f49b73ad74624b168f471f9bb9eeddb4c069608c1f4ed`）→ `#61 segment_video`（`#63` submit）→ `#67 director_delivery`（`#69` submit）→ `#75 completed`。`director/plan.json`：`mode=fl2v`、`total_frames=328`、单段 `opening`（`export_frames=328`、`declared_frames=328`、`give_images=["first"]`，**无 `camera_cut`/`ending`**）。
  - **本轮未触发** `director_firstframe_review` / `director_segment_image` / `director_tailframe_review`：`--duration 14` ≤ 15s，screenwriter 首行判 `形式：单段`，segment planner 只规划 1 段 `opening`。双门与尾帧审批卡仍只由桩用例覆盖（见下 `-r3` 与 README 评估节的缺口）。
  - 绕行：单段 `opening` 无引导，`companion.py` 要求实际帧数**精确等于** `declared_frames=328`，现有真实 mp4 无 328 帧；在 `.scratch/verify-workbench/20261219-director-fl2v-r2/derived/seg-01-328f.mp4` 用 ffmpeg 从真实 `3952fa822f4cf599.mp4`（原 372 帧，15.498s）裁剪派生 328 帧/13.6667s/1280×736（原文件不动；派生 sha256 `7fb3ae01db3ce885528d28b663391131e928cc5450a7aaad5f2e8e661478cf92`，上传 asset `…/7fb3ae01db3ce885`，scratch 已随 cleanup 删除）；成片交真实 `5544bfebd0a7c588.mp4`（30.29s/727 帧/1280×736）。最终包取自会话盘 `director/initial.mmxpack.zip`。
  - 证据/helper 观察：`artifact-first-frame-prompt.md` sha256 `004cb2b90c59cf4a8c9ea6c1b903600fcd1292aaffafeddd48da7e212cf5f05a`（2879 bytes）、`artifact-last-frame-prompt.md` `c71c2847b74a16407664f54ec1b0f3c59a7728a227e644e89ab36d2367e98bf5`（3021 bytes）；免费模型每节点 2–8 分钟，首个 `wait --kind mainstream_shot_review --timeout 1800` 超时 FAIL（`wait-fac44328.json`）但会话仍 running，再次 `wait` 成功（`wait-*-r2..r7`）；`upload-asset` 同秒上传成片与最终包时证据文件按秒命名相撞，成片那份 `upload-*.json` 被包上传覆盖丢失（只剩 `upload-fac44328-20261219T063200Z.json` 是包），见 README 评估节需再修项。
- **额外尝试 `20261219-director-fl2v-r3`（为覆盖多段双门而加跑，未通过、已保全现场并 cleanup）**：会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸完-ee6a1432/GEN001`（`--duration 24` + 多场题面，stage1 首行 `形式：短叙事`、5 镜），证据 `output/verify-workbench/20261219-director-fl2v-r3/evidence/` 36 个文件、cleanup PASS，状态 `awaiting_human`。现场：①免费模型在逐镜词里夹带 `### 解题步骤` / `### 最终答案` / `## 解题步骤` / `写作步骤：` 包装（shot-02/03/04/05）；②QC POST 首轮拦截第 3 镜低语义分 0.78（阈值 0.80，其余 1=0.82/2=0.80/4=0.83/5=0.89，sequence 通过），按镜 `revise` 清理 shot-03 包装（3098 bytes sha256 `d2740482350964d781fbd6bcacf3f1a8ed1495ac950e840bd76c2c05dbbc2789`）后重评反而报 shot 1–4 `identity_break` 阻断且分数掉到 0.45/0.62/0.64/0.78（第 5 镜 0.92），而确定性锁定句检查全过（shot-01 `8d6e1591…`、shot-02 `30e8b3b6…`、shot-04 `ac826da2…`、shot-05 `f148a562…`）——免费模型语义自评噪声与确定性门矛盾，未再耗轮修订。本 run 未到阶段 2，故**多段双门 + 尾帧审批卡的真实端到端仍未跑通**。

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-director-fl2v`，**仅历史现场，不作现行正确流程物证**）：当时两张主流卡走界面，开场首帧 `director_start_image` + 单段 `opening`（export 107 帧）交真实视频并走 `director_delivery` 到 `completed`；证据 44 个文件，cleanup PASS。本轮只规划出单段，**没有触发** `director_tailframe_review`、多段 `director_firstframe_review` / `director_segment_image`；多段尾帧审批卡路径仍未实跑。用户 2026-12-18 更正该 run 是旧错误流程产物；本配方已按 Q1/Q2/Q4 与阶段 2 时序对齐，**按现行流程重验待做**（必须覆盖多段双门+尾帧审批卡）。
