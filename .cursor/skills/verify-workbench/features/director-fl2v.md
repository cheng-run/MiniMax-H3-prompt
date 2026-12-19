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
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode fl2v --duration 14 --canvas-ratio 9:16 --canvas-size 720x1280
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`。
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

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-director-fl2v`，**仅历史现场，不作现行正确流程物证**）：当时两张主流卡走界面，开场首帧 `director_start_image` + 单段 `opening`（export 107 帧）交真实视频并走 `director_delivery` 到 `completed`；证据 44 个文件，cleanup PASS。本轮只规划出单段，**没有触发** `director_tailframe_review`、多段 `director_firstframe_review` / `director_segment_image`；多段尾帧审批卡路径仍未实跑。用户 2026-12-18 更正该 run 是旧错误流程产物；本配方已按 Q1/Q2/Q4 与阶段 2 时序对齐，**按现行流程重验待做**（必须覆盖多段双门+尾帧审批卡）。
