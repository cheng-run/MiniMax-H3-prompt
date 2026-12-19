# 导演台图生视频（director + i2v）

导演台（`director`）路线的图生视频（`i2v`）模式：两张主流审查卡通过后，后端**立刻**跑阶段 2 规划（写 `director/plan.json`；多段则批量生成第 2..N 段 `hard_cut` 的段首帧词 `director/firstframe-NN.md`、先写第 1 段词），随后才挂「开场首帧」卡（`director_start_image`），由用户上传一张真实图作为全片开场首帧。提交后：单段计划直接打包、挂段视频卡；多段计划先逐段过「段首帧词审批卡」（`director_firstframe_review`）→「段首帧图卡」（`director_segment_image`），**全部硬切段都批词+交图齐了**才一次性补写第 2..N 段运动词、打包并进入段循环。然后逐段交视频、全段通过后交付归档，同 t2v。**i2v 不是每段都有段首帧提示词**：第 1 段 `opening` 没有 `director/firstframe-NN.md`（起点是用户交的 `director/assets/01/start.*`，由根 `first-frame-prompt.md` 生成）；只有 `index>1` 的 `hard_cut` 段有段首帧词；无 `last-frame-prompt.md`、无尾帧词。整片根 `first-frame-prompt.md` 可在词终审卡 `mainstream_prompt_review` 写「首帧重出：……」单帧重出（同轮只许一帧；只换根首帧词、不重写逐镜词；i2v 没有根尾帧词，写「尾帧重出」会被 422 拒）。

## Sub-features

- `DI-1` 创建 director i2v 会话（生成方式 i2v、节点 id、段间引导模式、成片画布）。
- `DI-2` 两主流审查卡 `mainstream_shot_review` → `mainstream_prompt_review`。
- `DI-3` 开场首帧 `director_start_image`：必填 `start_asset_id`（可选全片尾帧 `end_asset_id`），画幅不符要显式确认。
- `DI-4` 多段：段首帧词审批 `director_firstframe_review`（通过/修订）→ 段首帧图 `director_segment_image`（`submit_segment_image` + `asset_id`）。
- `DI-5` 段循环 `segment_video` 与交付 `director_delivery`（成片 mp4 + 最终包 zip）→ `completed`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「导演台（director）」；「导演台生成方式」选「图生视频（i2v）」；填「导演台节点 id」；选段间引导模式与成片画布；点「创建并开始」；起步澄清出现点「跳过」。
2. 「审查与待办」tab 过两张主流卡（同 base/T2VA 口径）。
3. 随后出现「开场首帧」卡：`#director-start-upload` 上传开场首帧图片，或 `#director-start-asset` 选已传素材；可选 `#director-film-end-upload` / `#director-film-end-asset` 交全片尾帧；点「提交开场首帧并继续」。若提示画幅不一致，勾 `input[name="confirm-aspect-mismatch"]` 再点「确认比例并提交」。
4. 单段：等「审查与待办」出段视频卡（[data-segment-index="N"]）→ 逐段上传视频点「提交视频」。
5. 多段：先出现「第 N 段的段首帧词」卡（`section[data-director-firstframe-review]`）：点「通过」，或在 `#firstframe-revision-text` 写意见点「提交意见并重出本段」；随后出现「第 N 段的段首帧」卡（`#director-segment-image-upload` 上传图或 `#director-segment-image` 选素材）→ 点「提交段首帧并继续」。几段就重复几次，然后才轮到段视频卡。
6. 全段通过后到「交付」tab：`#delivery-film-upload` 成片、`#delivery-pack-upload` 最终包、「提交成片与最终包并归档」→ `[data-delivery-result]` 显示已交付。
7. 「产物」tab 看产物；详情状态已完成。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-director-i2v`；`$SID` 在 `create` 后赋值。
- 用户侧真实媒体文件：开场首帧 `$OPENING_PNG`（真实图片，尺寸尽量与成片画幅一致以减少画幅确认）；多段时每段首帧图 `$SEG_PNG`；每段真实段视频 `$SEG_MP4`；整片成片 `$FILM_MP4`。段帧图、视频不带语义名上传；最终包取会话盘上真实的 `director/initial.mmxpack.zip`。
- 段数取决于真实规划：用 `wait`（不带 kind）停在任一 pending 后读 `pending`/`evidence` 的 `segments` 判断走单段还是多段分支。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**（要看到多段 `hard_cut` 双门必须 `--duration` >15s，如 24，并写多场题面——≤15s 会被判 `单段`；画布必给，画幅要与真实媒体一致否则成片核对 422）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode i2v --duration 24 --canvas-ratio 16:9 --canvas-size 1280x720 --plot "清晨的竹林石阶上，橘猫醒来伸懒腰；上午它穿过街道走进咖啡店的玻璃窗前坐下；傍晚回到竹林石阶，安静地望向镜头"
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
- **交开场首帧**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_start_image --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$OPENING_PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_start_image --decision submit_start_image --start-asset-id "$OPENING"
  ```
  `$OPENING` 是 `upload-asset` PASS 行的 `asset_id`（不带 `--name`）。期望 `[resolve] PASS`。若服务端回 `409 aspect_mismatch_unconfirmed`，在 `resolve` 末尾加 `--confirm-aspect-mismatch` 重发（等价界面勾「确认画幅」）；有全片尾帧才加 `--end-asset-id <素材 id>`，没有就不传。**开场首帧提交前阶段 2 已跑完**（`plan.json` 与本段词已在盘上）；提交后单段直接打包进段循环，多段先进入段首帧双门，不重跑规划。起跑回执后看停点：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  ```
  停点看 `pending`：若只有 `segment_video` 是单段；若先出 `director_firstframe_review` 是多段，走下一段。`session-<短哈希>-detail.json` 的 `segments` 给出段数与每段 `export_frames`。
- **多段分支：段首帧词审批 → 段首帧图**（每段切镜一次；`pending` 的 `segment_index` 指明段号；多个同 kind 待办时按 `--item` 逐条处理）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind director_firstframe_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_segment_image --timeout 600
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_segment_image --decision submit_segment_image --asset-id "$SEG_IMG"
  ```
  期望每条 `[review] PASS kind=director_firstframe_review action=approve`、`[wait] PASS ... pending=['director_segment_image']`、`[resolve] PASS`。要改段首帧词用 `--action revise --text "……"`（对应界面 `#firstframe-revision-text` +「提交意见并重出本段」，只收画面级 `layer=frame` 意见，重出本段词后重挂同一审批卡，不级联、不删已交图、不改段词）。`$SEG_IMG` 是该次 `upload-asset` 的 `asset_id`。**该段交图后不立刻写出该段运动词**：必须所有硬切段都批词+交图齐了，系统才一次性补写第 2..N 段 `director/segment-NN.md`、打包并进入段循环；还有切镜段就再 `wait --kind director_firstframe_review` 重复；全部段首帧图交完即停到第 1 段的 `segment_video`。
- **逐段交视频**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  每段一次（`$VID` 为 `upload-asset` 的 `asset_id`），段序串行。要重来时 `reopen --segment N --feedback "……"`。
- **交付归档**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_delivery --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$FILM_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file ".scratch/verify-workbench/$RUN/data-root/output/sessions/$SID/director/initial.mmxpack.zip"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_delivery --decision submit_delivery --video-asset-id "$FILM" --pack-asset-id "$PACK"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 300
  ```
  期望 `[wait] PASS pending=['director_delivery']` → `[resolve] PASS` → `[wait] PASS status=completed pending=[]`。
- **保全证据并清理**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name director/initial.mmxpack.zip
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[artifact] PASS`、`[cleanup] PASS 证据仍在：...`。

## Gotchas

- 开场首帧待办 `director_start_image` 只收 `decision=submit_start_image` + `start_asset_id`（必填）；`end_asset_id` 可选；用 `asset_id` 提交会被拒（会提示用 `start_asset_id`）。helper 的 `--start-asset-id` 对应它。画幅超差时没带 `confirm_aspect_mismatch` 会回 409 `aspect_mismatch_unconfirmed`，要显式 `--confirm-aspect-mismatch` 重发。
- 多段的顺序：阶段 2（终审 approve 时）已预生成全部硬切段首帧词与第 1 段词；开场首帧提交后进入「逐段审批段首帧词（`director_firstframe_review`）→ 交该段首帧图（`director_segment_image`）」双门；**全部硬切段都批词+交图齐了**才一次性补写第 2..N 段 `director/segment-NN.md`、打包、出段视频待办。不是「先审批 → 交图 → 马上写该段」，也不是先出段视频；`director_firstframe_review` 的 approve 在界面有卡（`section[data-director-firstframe-review]`），helper `review` 支持它。多段时先处理完全部 `director_firstframe_review` / `director_segment_image`，再去等 `segment_video`。
- **Q1 每段首帧词**：第 1 段 `opening` 无 `director/firstframe-NN.md`（开场起点图由根 `first-frame-prompt.md` 生成并交 `director_start_image`）；第 2..N 段 `hard_cut` 有 `director/firstframe-NN.md`；i2v 没有尾帧词、没有 `last-frame-prompt.md`。**Q4 段词与根首帧词**：`director/segment-NN.md` 只对已通过段走 `reopen --segment N --feedback`（空 feedback 只作废本段重跑；带 feedback 走 `director_rewrite` 改词再打包），非 passed 409 `SegmentNotPassed`；段首帧词在 `director_firstframe_review` 卡用 `review --action revise --text`（自动按画面级 `layer=frame`）；**整片根首帧词** `first-frame-prompt.md` 在终审卡 `mainstream_prompt_review` 用 `review --action revise --text "首帧重出：……」"` 单帧重出（只换根首帧词、逐镜词不动；i2v 无尾帧根词，写「尾帧重出」会被 422 拒；失败不落半成品，原根词与逐镜词保持原样）。
- `director_segment_image` 的决议是 `--decision submit_segment_image --asset-id`（不是 `--start-asset-id`）；交的图不带语义名。段首帧图在盘上落到 `director/assets/NN/start.*` 的证据从 `evidence` 的 `manifest.json` 看。
- `director_delivery` 必须同时带 `--video-asset-id`（成片）与 `--pack-asset-id`（最终包）；成片宽高、最终包 `timeline.json` 段数都有真实核对，随便造的媒体过不了。交付入口界面在「交付」tab（`#delivery-film-upload` / `#delivery-pack-upload` /「提交成片与最终包并归档」），`resolve` 走同一生产端点。
- 没有 `director_tailframe_review`（i2v 不要求段尾帧词审批）；`stage1_review` 也不出现在导演台路线（导演台用两张主流卡）。
- 真实规划决定段数；screenwriter 首行 `形式：` 由时长决定（≤15s 单段、15–60s 短叙事），`--duration 24` + 多场题面才可能出多段。段数/时长/导出帧数以 `detail.segments` 与 `director/plan.json` 为准。

现行流程实跑记录（2026-12-19，run `20261219-director-i2v`，真实模型、主树分支 `integration/spec-437`、证据 `output/verify-workbench/20261219-director-i2v/evidence/` 49 个文件、cleanup PASS）：
- 结果：**已到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`，`--duration 9.4`）。launch/doctor PASS；两主流卡走界面：`#28 shot_review created → #30 approve`；`#40 prompt_review created`；**混形状 QC 假阳性现场（已由 #454 `0dcd39d` 修）**：`#42 revise` 提交的意见要求第 1 镜改三字段冒号节头并逐字引用 `film_lock.appearance` 全句——此时第 1 镜 Markdown 节头 `## ` 被判成 `shot` 形状，第 2/3 镜冒号三字段判成 `base_segment` 形状，整组按 `base_segment` 取锁定范围时 `_base_segment_lock_scope(shot1)` 得空串，误报 `identity_break`；真实首轮数据已钉为 `tests/fixtures/mixed_shape_454/director_i2v_first_round.json`，修复是逐镜按自身形状取锁定范围（`tests/test_mixed_shape_identity_break_454.py`）。修订后 `#52 prompt_review created → #54 approve`。
- 阶段 2：`#60 director/segment-01.md` → `#62 director_start_image created → #64 submit_start_image`（上传真实 `shot-01-start.png` 1280×736，asset `2fbdc842ea7c533a`，无 409）→ `#66 director/initial.mmxpack.zip`（1016905 bytes，sha256 `58f4e54f981dd906e8a23862e38b7787b096bd614481d87ee0d1ebd3ccf918ab`）；`first-frame-prompt.md` `a75f29793577b15bf74a89930a4c5c83a09da42a288638e4725353926f1a6a34`（3194 bytes）。
- 段视频 `#72 created → #74 submit_video`（真实 `2ce25bf796f36116`，9.4167s/226 帧/1280×736，与单段 `opening` `export_frames=226` 一致）；交付 `#78 director_delivery created → #80 submit_delivery`（成片同文件 + 最终包 zip）→ `#83 final.mp4`、`#84 final.mmxpack.zip`、`#85 final-film.json` → `completed`（事件 86 条）。
- 绕行/说明：本 run 是单段 `opening`（`--duration 9.4` 落 `单段`），未触发多段 `hard_cut` 的 `director_firstframe_review` / `director_segment_image` 双门；修好的混形状 QC 路径由「修订第 1 镜后重评通过」真实走过。未覆盖：多段双门（仅桩用例）。

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-director-i2v-r3`，**仅历史现场，不作现行正确流程物证**）：当时只走了单段 `opening`（export 107 帧）到 `completed`（43 文件，cleanup PASS）；多段 `director_firstframe_review` / `director_segment_image` **未覆盖**，仅桩用例覆盖。同日 `-r2` 因语义自评阻断留证，同样是旧流程现场。用户 2026-12-18 更正旧 run 是旧流程产物；本配方已按阶段 2 时序与 Q1 对齐，**按现行流程重验待做**（尤其多段双门）。
