# 导演台参考素材（director + r2v）

导演台（`director`）路线的参考素材生视频（`r2v`）模式：创建会话时必须选成片画布，且起跑前至少要先传一张带语义名的 Picture 参考素材（零素材能建会话但不能起跑，起跑会被 `AssetRequired` 拒并提示「先上传参考素材：导演台 r2v 至少要有一张 Picture 才能起跑」）。起跑后先过两张主流审查卡；素材台账循环（`asset_image` 逐件交图并校对）走完自动进阶段 2 规划、预算、打包，再逐段交视频，全段通过交成片与最终包归档。r2v 没有开场首帧待办（开场图来自台账），也没有 ref 的补交口 `asset_extra`。

## Sub-features

- `DR-1` 创建 director r2v 会话（零素材也先建会话，`created` 状态）+ 预传带语义名的参考素材 +「开始」起跑。
- `DR-2` 两主流审查卡 `mainstream_shot_review` → `mainstream_prompt_review`。
- `DR-3` 素材循环 `asset_image`：逐件交图（`asset_id`）并读图校对，不通过同一件重开再交。
- `DR-4` 阶段 2：规划/英文定义块/段内素材预算/打包（`director/plan.json`、`director/initial.mmxpack.zip`）。
- `DR-5` 段循环 `segment_video`（`video_asset_id`）与交付 `director_delivery`（成片 mp4 + 最终包 zip）→ `completed`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「导演台（director）」；「导演台生成方式」选「参考素材生视频（r2v）」；填「导演台节点 id」；选段间引导模式与成片画布；点「创建并开始」；起步澄清出现点「跳过」。
2. 跳到会话页后若停在未起跑（自动起跑被拒），先到「素材」tab：填语义名（`#asset-semantic-name`）并选图片文件到 `#asset-upload` 上传参考素材（至少一张 Picture）。然后点「开始」起跑（helper 对应 `start`）。
3. 「审查与待办」tab 过两张主流卡：先「审查镜头表（逐镜写词前）」→「通过，开始逐镜写词」，再「终审逐镜词（语义项由你裁定）」→（有 QC 阻断先按镜修订）→「通过，交付」。
4. 素材循环：「审查与待办」里逐件出现「第 N 件素材图 · <语义名>」卡（同 ref 的 AssetImageCard）：上传图（`#asset-image-file`）→「提交并校对」；校对不通过会显示「校对结论：不通过」与出路按钮（改词强化原意再掷（默认）/ 原词再掷 / 按图改文案 / 明知故犯保留原描述 / 放弃这一件）。
5. 素材全定稿后自动规划、写段、打包，挂段视频卡：逐段上传真实段视频并「提交视频」。
6. 全段通过后到「交付」tab：`#delivery-film-upload` 成片 mp4 + `#delivery-pack-upload` 最终包（从「产物」tab 下载的 `director/initial.mmxpack.zip`）→「提交成片与最终包并归档」→ `[data-delivery-result]` 已交付。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-director-r2v`；`$SID` 在 `create` 后赋值。
- 用户侧真实媒体文件：带语义名的参考素材图 `$REF_PNG_A`（至少一张，可多张如 `$REF_PNG_B`）、素材循环里交回的真实素材图 `$ASSET_PNG`（每件不同）、每段真实段视频 `$SEG_MP4`、整片成片 `$FILM_MP4`。参考素材上传要带 `--name "语义名"`；循环里交回的素材图、段视频、成片不带语义名。最终包取会话盘上 `director/initial.mmxpack.zip`。
- 段数由真实规划决定；用 `detail.segments` 或 `pending` 的 `segment_index` 看。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑（r2v 必须先预传素材）**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode r2v --duration 5 --canvas-ratio 9:16 --canvas-size 720x1280
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`。新会话在界面上会停在未起跑（状态 `created`；起跑缺素材会被拒，界面可看到提示）。接着上传语义名参考素材并起跑：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$REF_PNG_A" --name "橘猫"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py start --run-id "$RUN" --session "$SID"
  ```
  期望第一次 `upload-asset` 打印 `[upload-asset] PASS asset_id=... kind=image name='橘猫'`，`start` 打印 `[start] PASS ...`（若会话不是 `created` 则按它报的状态处置）。`name` 的语义名越具体越好（如角色名/道具名），阶段 1 会按它列素材。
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

- 起跑门槛只在导演台 r2v：至少一张 `Picture` 参考素材且**带语义名**（`--name`）。零素材 `create` 能建会话但 `start` 会被 `AssetRequired` 拒；界面自动起跑失败会留在会话页（`created`），在素材 tab 补传后再「开始」即可。helper `create` 照样打印 PASS，是因为会话已建出并跳转。
- 参考素材（带语义名）是台账行；素材循环 `asset_image` 交回的图**不带语义名**（是生成结果），只收 `--asset-id`；不接受 `revisions` / `frames` / `video_asset_id`。每件要真实不同的图，校对不通过时同件重开再用新图重交。
- r2v **没有** `director_start_image`（开场首帧来自台账里的参考素材）、**没有** `asset_extra`（补交口只在 ref 路线）；别等这两个待办。r2v 的阶段 1 审的是 `mainstream_shot_review` → `mainstream_prompt_review`（不是旧 `stage1_review`）。
- 阶段 2 的初始包挂的是台账正本素材、按段预算子集；段表 `assets` 只读展示重编号后的槽号与语义名。成片交付核对（画幅、最终包 `timeline.json` 段数）与 t2v/i2v/fl2v 同口径；段视频必须按该段时长/导出帧数准备真实文件。
- r2v 的 `asset_image` 与 ref 的情况不同：没有后续补交口，全部素材定稿后直接进规划/打包，不需要 `resolve --kind asset_extra`。
- 画布必选；缺了会在交付核对停。画布 `720x1280` 与实际成片宽高按对齐档走（界面可能有 `canvas-snapped` 提示），以计划/交付核对为准。

实跑记录（2026-12-17，run `20261217-director-r2v-r4`）：上传语义名参考素材「虚构科技公司CEO」→ 真实阶段 1（两审查卡走界面）→ 素材循环 1 件（交回旧会话真实图，校对报发型/外套等 3 处差异，按合法出口 `keep_description` 定稿）→ 规划/写段/打包 → 单段 `opening`（export 107 帧）交真实视频 → `director_delivery` 交成片与包（走生产决议接口 `resolve`）→ `completed`；证据 45 个文件，cleanup PASS。本轮暴露并已修的两条：①阶段 1 看不到上传语义名（`brief_uses_refs` 漏 director r2v）导致设计师自造资产名、素材循环 `AssetPromptMissing`；②镜头表正文内联提到的 `[Shot 1]` 被切行当第二个镜头块、QC PRE 误报镜号重复。未覆盖分支：多段（本轮 `duration 4.5` 只规划单段）、片段替换 `reopen`。
