# 导演台参考素材（director + r2v）

导演台（`director`）路线的参考素材生视频（`r2v`）模式：创建会话时必须选成片画布；和 ref 同口径，**零素材即可起跑**，素材集合是阶段 1 的产出而不是输入——阶段 1 收尾按资产图词自动派生素材台账，起跑前没有上传入口、也没有门槛（旧「先上传参考素材再起跑」口径已废除并回归零素材派生口径）。起跑后先过两张主流审查卡；素材台账循环（`asset_image` 逐件交图并校对）走完自动进阶段 2 规划、预算、打包，再逐段交视频，全段通过交成片与最终包归档。r2v 没有开场首帧待办（开场图来自台账），也没有 ref 的补交口 `asset_extra`。

## Sub-features

- `DR-1` 创建 director r2v 会话并直接起跑（零素材起跑，无上传门槛；素材清单由阶段 1 派生）。
- `DR-2` 两主流审查卡 `mainstream_shot_review` → `mainstream_prompt_review`。
- `DR-3` 素材循环 `asset_image`：逐件交图（`asset_id`）并读图校对，不通过同一件重开再交。
- `DR-4` 阶段 2：规划/英文定义块/段内素材预算/打包（`director/plan.json`、`director/initial.mmxpack.zip`）。
- `DR-5` 段循环 `segment_video`（`video_asset_id`）与交付 `director_delivery`（成片 mp4 + 最终包 zip）→ `completed`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「导演台（director）」；「导演台生成方式」选「参考素材生视频（r2v）」；填「导演台节点 id」；选段间引导模式与成片画布；点「创建并开始」；起步澄清出现点「跳过」。**不需要先传参考素材**，会话直接起跑；素材 tab 不提供上传框。
2. 「审查与待办」tab 过两张主流卡：先「审查镜头表（逐镜写词前）」→「通过，开始逐镜写词」，再「终审逐镜词（语义项由你裁定）」→（有 QC 阻断先按镜修订）→「通过，交付」；通过后阶段 1 派生素材台账（每件来源 `derived`、状态 `pending`）。
3. 素材循环：「审查与待办」里逐件出现「第 N 件素材图 · <语义名>」卡（同 ref 的 AssetImageCard）：上传图（`#asset-image-file`）→「提交并校对」；校对不通过会显示「校对结论：不通过」与出路按钮（改词强化原意再掷（默认）/ 原词再掷 / 按图改文案 / 明知故犯保留原描述 / 放弃这一件）。
4. 素材全定稿后自动规划、写段、打包，挂段视频卡：逐段上传真实段视频并「提交视频」。
5. 全段通过后到「交付」tab：`#delivery-film-upload` 成片 mp4 + `#delivery-pack-upload` 最终包（从「产物」tab 下载的 `director/initial.mmxpack.zip`）→「提交成片与最终包并归档」→ `[data-delivery-result]` 已交付。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-director-r2v`；`$SID` 在 `create` 后赋值。
- 用户侧真实媒体文件：素材循环里交回的真实素材图 `$ASSET_PNG`（每件不同）、每段真实段视频 `$SEG_MP4`、整片成片 `$FILM_MP4`。零素材起跑，无需先上传参考素材；循环里交回的素材图、段视频、成片都不带语义名。最终包取会话盘上 `director/initial.mmxpack.zip`。
- 段数由真实规划决定；用 `detail.segments` 或 `pending` 的 `segment_index` 看。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑（零素材，无上传门槛）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode r2v --duration 5 --canvas-ratio 9:16 --canvas-size 720x1280
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`，会话直接起跑（界面不出现上传框 `#asset-upload` / 语义名 `#asset-semantic-name`）。素材清单等阶段 1 通过后由系统派生，不要先 `upload-asset` / `start`。
- **两审查卡**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action approve
  ```
  有 QC 阻断先按镜 `--action revise --text "第 N 镜：……"`，再 `wait` 回来直到通过。
- **素材循环**（逐件 `asset_image`；每件交回一张真实图并校对，通过后自动出下一件）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind asset_image --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$ASSET_PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind asset_image --asset-id "$ASSET"
  ```
  `$ASSET` 为该次 `upload-asset` 的 `asset_id`（不带 `--name`）。期望 `[resolve] PASS`。不通过时待办以同件重开且 `reason` 含「差异」：再 `wait --kind asset_image`，换一张真实图重交，直到该件通过并出下一件。全部定稿后自动进阶段 2（**没有 `asset_extra` 补交口**）。
- **等段视频（阶段 2 规划/打包后）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  ```
  期望 `[wait] PASS status=awaiting_human pending=['segment_video']`；`session-<短哈希>-detail.json` 有 `segments`（含 `segment_type`、`export_frames`、`assets` 子集）；`manifest.json` 有 `director/plan.json` 与 `director/initial.mmxpack.zip`。r2v 不应出现 `director_start_image`。
- **逐段交视频**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  多段就重复 `wait --kind segment_video` → `upload-asset` → `resolve`；`$VID` 为该次 `asset_id`。需重来时 `reopen --segment N --feedback "……"`。
- **交付归档**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_delivery --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$FILM_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file ".scratch/verify-workbench/$RUN/data-root/output/sessions/$SID/director/initial.mmxpack.zip"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_delivery --decision submit_delivery --video-asset-id "$FILM" --pack-asset-id "$PACK"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 300
  ```
  期望 `[wait] PASS pending=['director_delivery']`、两次 `[upload-asset] PASS`、`[resolve] PASS`、`[wait] PASS status=completed pending=[]`。
- **保全证据并清理**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name director/initial.mmxpack.zip
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[artifact] PASS ...` 与 `[cleanup] PASS 证据仍在：...`。

## Gotchas

- 没有先上传门槛：零素材 `create` 即起跑，素材清单由阶段 1 派生（来源 `derived`、状态 `pending`）；素材 tab 只读显示派生台账，不给上传框。不要在任何地方教用户先上传参考素材。
- 素材循环 `asset_image` 交回的图**不带语义名**（是生成结果），只收 `--asset-id`；不接受 `revisions` / `frames` / `video_asset_id`。每件要真实不同的图，校对不通过时同件重开再用新图重交。
- r2v **没有** `director_start_image`（开场首帧来自台账里的参考素材）、**没有** `asset_extra`（补交口只在 ref 路线）；别等这两个待办。r2v 的阶段 1 审的是 `mainstream_shot_review` → `mainstream_prompt_review`（不是旧 `stage1_review`）。
- 阶段 2 的初始包挂的是台账正本素材、按段预算子集；段表 `assets` 只读展示重编号后的槽号与语义名。交付核对：最终包 `timeline.json` 段数＝计划段数对全部导演台模式都查；**成片画幅强制核对只对 r2v**（`DIRECTOR_ASSET_MODES=("r2v",)`，t2v/i2v/fl2v 的 `film_size_verdict` 放行），所以 r2v 缺画布/比例超差会在交付 422 `final_film_mismatch`；段视频必须按该段时长/导出帧数准备真实文件。
- **Q1**：r2v 没有任何首/尾帧提示词（无 `first-frame-prompt.md`/`last-frame-prompt.md`、无 `director/firstframe-NN.md`/`tailframe-NN.md`），每段只有参考素材槽。
- **Q4 改词**：素材图提示词 `assets/picture-NN.md` 在 `asset_image` 待办上走 `reword_reroll`（按偏差改词重出，追加 `asset-rounds.jsonl`）或 `restore_prompt`（无账差异时恢复阶段 1 原文）、`accept_image_facts` / `keep_description` 改描述并定稿；段运动词 `director/segment-NN.md` 只对已通过段用 `reopen --segment N --feedback "……"`（带意见走 `director_rewrite` 改词重打包，空意见级联重跑 N..末段）。
- r2v 的 `asset_image` 与 ref 的情况不同：没有后续补交口，全部素材定稿后直接进规划/打包，不需要 `resolve --kind asset_extra`。
- 画布必选；缺了会在交付核对停。画布 `720x1280` 与实际成片宽高按对齐档走（界面可能有 `canvas-snapped` 提示），以计划/交付核对为准。

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-director-r2v-r4`，**旧上传口径下的历史现场，不作现行正确流程物证**；用户 2026-12-18 更正它是旧错误流程产物）：上传语义名参考素材「虚构科技公司CEO」→ 两审查卡走界面 → 素材循环 1 件（交回旧会话真实图，校对报发型/外套等 3 处差异，按合法出口 `keep_description` 定稿）→ 规划/写段/打包 → 单段 `opening`（export 107 帧）交真实视频 → `director_delivery` 走生产决议接口 `resolve` → `completed`；证据 45 个文件，cleanup PASS。该轮暴露并已修两条：①`brief_uses_refs` 漏 director r2v 导致设计师自造资产名；②镜头表正文内联 `[Shot 1]` 被误当第二镜头块。**现行零素材口径真实用户现场**：`output/sessions/我住长江头-君住长江尾-日日思君不见君-a550f421/GEN001`（`director r2v`, 60s, 12 镜）零素材起跑已成功、两主流卡通过、写完 12 镜逐镜词并挂 `mainstream_prompt_review`，当前 `awaiting_human`（post 报 shot 7/shot 10 `identity_break`，根因见研究文档 Q3，代码未修）；此前两次「单条重出返回的不是被点名的资产：期望 ['道具·褪色红绳']，实际 ['褪色红绳']」失败已由 `47fdf52` 解决。该路线按现行流程的 `completed` 端到端验收仍待补。
