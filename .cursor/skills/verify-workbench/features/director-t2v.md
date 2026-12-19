# 导演台文生视频（director + t2v）

导演台（`director`）路线的文生视频（`t2v`）模式：阶段 1 与 base 一样要过两张主流审查卡；两卡通过后进入阶段 2——真实模型规划导演台段表、写各段词并打初始包 `director/initial.mmxpack.zip`。随后按段挂「段视频」卡，用户逐段交回真实视频；全段通过后挂「交付」（`director_delivery`），用户在「交付」tab 交成片 mp4 与最终包 zip 归档，会话转 `completed`。t2v 没有开场首帧，也没有段帧词审批。

## Sub-features

- `DF-1` 创建 director t2v 会话：填导演台生成方式 t2v、节点 id、段间引导模式、成片画布（比例/尺寸或自定义宽高）。
- `DF-2` 镜头表审 `mainstream_shot_review` 与逐镜词终审 `mainstream_prompt_review`（通过或按镜修订）。
- `DF-3` 阶段 2：规划与初始包（`director/plan.json`、`director/segment-NN.md`、`director/initial.mmxpack.zip`）。
- `DF-4` 段循环 `segment_video`：每段交视频 `video_asset_id`（可 `reopen` 换一段）。
- `DF-5` 交付 `director_delivery`：成片 mp4 + 最终包 zip 归档；「交付」tab 显示已交付；会话 `completed`、盘面 `final.mp4`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「导演台（director）」。
2. 「导演台生成方式」选「文生视频（t2v）」；填「导演台节点 id」（必填）；「段缓存名」可空；「段间引导模式」选 guide 或 continue。
3. 画布三步（比例 → 尺寸，或自定义宽高）选成片画幅（如比例 `9:16`、尺寸 `720 × 1280`）；点「创建并开始」；起步澄清出现点「跳过」。
4. 两张主流审查卡按 base 同样操作：先「审查镜头表（逐镜写词前）」→「通过，开始逐镜写词」，再「终审逐镜词（语义项由你裁定）」→（如有 QC 阻断先按镜修订）→「通过，交付」。
5. 等阶段 2 跑完，「审查与待办」tab 出现「段视频」卡：每段上传视频，选/传后点「提交视频」；可点「换一段」重来。进度处显示「已通过 0 / 总数 N」。
6. 全段通过后到「交付」tab：`#delivery-film-upload` 上传成片 mp4、`#delivery-pack-upload` 上传最终包 zip（从「产物」tab 下载的 `director/initial.mmxpack.zip`），点「提交成片与最终包并归档」；看到 `[data-delivery-result]`「已交付」、会话变已完成。
7. 「产物」tab 看初始包与产物；盘面 `final.mp4` 归档。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-director-t2v`；`$SID` 在 `create` 后赋值。
- 准备用户侧的真实视频文件：每段的段视频（按该段导出帧数/时长，用户在 ComfyUI 导演台插件出片）`$SEG_MP4_1`、`$SEG_MP4_2` 等，以及整片成片 mp4 `$FILM_MP4`（画幅与所选画布一致、帧数/时长与全片相符）。最终包直接用会话产出的 `director/initial.mmxpack.zip`（与用户从产物页下载的同一份文件）。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**（带画布、导演台参数）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route director --director-mode t2v --duration 5 --canvas-ratio 9:16 --canvas-size 720x1280
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`；画布 `720 × 1280` 在成片画幅上会按档对齐（界面可能提示 `canvas-snapped`）。
- **两审查卡**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action approve
  ```
  期望每次 `[wait] PASS` 与 `[review] PASS`。有 QC 阻断就先把终审的 `--action approve` 换成 `--action revise --text "第 N 镜：……"`，再 `wait` 回来直到通过。
- **等阶段 2 出段视频待办**（真实规划 + 写段 + 打包，耗时）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  ```
  期望 `[wait] PASS status=awaiting_human pending=['segment_video']`；`session-<短哈希>-detail.json` 有 `segments` 列表（每段 `export_frames` 等）；`session-state.json` 同目录有 `director/plan.json`、`director/initial.mmxpack.zip`（`manifest.json` 里可见）。
- **逐段交视频**（每段一次；段数看 `detail.segments`，按段序串行；用 `pending` 看当前 `segment_index`）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$SEG_MP4_1"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  `$VID` 是 `upload-asset` PASS 行的 `asset_id`。多段就重复 `wait --kind segment_video` → `upload-asset` → `resolve`。段真出了问题想重来时有 `reopen`：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py reopen --run-id "$RUN" --session "$SID" --segment 1 --feedback "……"
  ```
  期望 `[reopen] PASS segment=1`，之后该段重新等待交视频。
- **等交付待办**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind director_delivery --timeout 1800
  ```
  期望 `[wait] PASS status=awaiting_human pending=['director_delivery']`（全段 passed 后自动挂）。
- **交付归档**（成片 + 最终包）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$FILM_MP4"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file ".scratch/verify-workbench/$RUN/data-root/output/sessions/$SID/director/initial.mmxpack.zip"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind director_delivery --decision submit_delivery --video-asset-id "$FILM" --pack-asset-id "$PACK"
  ```
  `$FILM` 与 `$PACK` 是两次 `upload-asset` PASS 行的 `asset_id`。期望 `[resolve] PASS ...`、随后：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 300
  ```
  期望 `[wait] PASS status=completed pending=[]`。可观察结果：`evidence` 重抓后 `session-state.json` 旁有 `final.mp4`，`detail.artifacts` 含交付产物，`evidence/session-*-artifacts.json` 列出。
- **保全证据并清理**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name director/initial.mmxpack.zip
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py shot --run-id "$RUN" --session "$SID" --tab 产物 --name final-artifacts-tab
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[artifact] PASS ...`（初始包字节数与 sha256 入 `.meta.json`）与 `[cleanup] PASS 证据仍在：...（N 个文件）`。

## Gotchas

- 导演台创建时 `--director-mode` 必填且只能给 director 路线（helper 对两者都校验）；`director_node_id` helper 默认填 `verify-$RUN`，在界面上必须非空。**画布校验只对 r2v 强拦**：t2v 前端缺画布会显示 `[data-notice="canvas-missing"]` 警告，但后端 `_validate_final_film`/`film_size_verdict` 只对 `DIRECTOR_ASSET_MODES=("r2v",)` 生效，t2v 交付核对直接放行（旧文案「缺了会在交付停」对 t2v 不准确）；验收仍一律给出画布。`720x1280` 与 `736x1280` 的档差会触发对齐提示 `canvas-snapped`，以实际 `detail` 计划里的宽高为准。
- **Q1**：t2v 没有任何首帧/尾帧提示词，也没有帧槽或帧审批卡（`give_images_for(..., "t2v")==()`）。
- **Q4 段词**：没有独立改词卡；已通过段的「换一段」带 `--feedback` 走 `JOB_KIND_DIRECTOR_REWRITE` 改 `director/segment-NN.md`（空 feedback 只级联重跑并重交视频）；非通过段不可 reopen。
- `segment_video` 收 `video_asset_id`（`--video-asset-id`），不是 `asset_id`；段视频必须按该段导出的帧数/时长准备，闸门看真实视频。全段通过后才挂 `director_delivery`。
- `director_delivery` 必须带 `decision=submit_delivery` 且同时给 `video_asset_id`（成片）与 `pack_asset_id`（最终包 zip）；缺项会被拒。最终包要含 `timeline.json`、段数与计划一致、可安全解；成片宽高要与计划画幅一致、且是真实可解码的视频。随便造的 mp4/zip 过不了这道核对——成片、段视频由用户侧 ComfyUI/导演台导出，验收如实上传。
- 交付前界面「交付」tab 的入口是 `#delivery-film-upload` / `#delivery-pack-upload` /「提交成片与最终包并归档」；本路线在 `resolve` 走同一生产端点后界面会显示已交付。helper 没有单独的「下载产物」命令，最终包取会话盘上真实产出文件（与产物页下载同字节）。
- 阶段 2（规划 + 写段 + 打包）会真实调用模型并消耗时间；`wait` 超时给足。
- 两审查卡与 base 同 selector、同轮按镜修订；t2v 没有 `director_start_image`，也没有 `director_firstframe_review` / `director_segment_image` / `director_tailframe_review`，别等错 kind。

现行流程实跑记录（2026-12-19，run `20261219-director-t2v`，真实模型、主树分支 `integration/spec-437`、证据 `output/verify-workbench/20261219-director-t2v/evidence/` 40 个文件、cleanup PASS）：
- 结果：**已到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`），`--duration 4.5`，未给画布（按默认画布 qwen 1280×736 落计划）。launch/doctor PASS；两主流卡走界面：`#27 shot_review created → #29 approve`，`#36 prompt_review created → #38 approve`（无 QC 阻断）。
- 阶段 2：`#45 director/segment-01.md` → `#49 director/initial.mmxpack.zip`（6469 bytes，sha256 `714213848fbc43f46a85dd9b5e030f42e3c409d45309ded234bad5e41d6ccdff`）→ `#50` 打包完成；单段 `opening`，`export_frames=107`。
- 段视频：`#55 segment_video created → #57 submit_video`（真实 `f7237fbd03a9015c`，4.456s/107 帧/1280×736）；交付：`#61 director_delivery created → #63 submit_delivery`（成片 `5544bfebd0a7c588` 真实 30.29s/727 帧/1280×736 + 最终包 zip，走 `resolve`）→ `#66 final.mp4`、`#67 final.mmxpack.zip`、`#68 final-film.json` → `completed`（事件共 69 条，见 `session-fac44328-events.jsonl`）。
- 绕行/说明：本 run 用 `resolve` 走交付（未在界面点交付 tab 上传）；成片用 727 帧真实素材（≥ 段导出 107 帧，t2v 成片不做画幅强拦）；单段 `opening`，未覆盖多段。未覆盖：多段、界面交付上传。

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-director-t2v`，**仅历史现场，不作现行正确流程物证**）：当时真实服务/模型，两卡走界面、阶段 2 规划/打包、单段 `opening`（export 107 帧）交视频、`director_delivery` 走生产决议接口 `resolve`，到 `completed`；证据 41 个文件，cleanup PASS。用户 2026-12-18 更正该 run 是旧错误流程产物；本配方已按源码（阶段 2 时序、画布校验只对 r2v）对齐，**按现行流程重验待做**。画布 `1280x720` 对齐到 `1280x736` 与 107 帧视频一致。未覆盖：多段、导演台交付 UI 上传（当时用 `resolve` 见证）。
