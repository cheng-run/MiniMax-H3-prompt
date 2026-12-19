# base 多参（ref）

base 路线的多参参考素材（`ref`）会话零素材即可起跑：阶段 1 先列出本片需要的参考素材并挂「阶段 1 审查」卡；通过后进入素材台账循环，按件挂「第 N 件素材图 · <语义名>」卡让用户交回生成的素材图，系统读图校对，不通过就同一件重开再交。全部素材定稿后到「补交口」问一次要不要补交视频/音频（「没有，就这样」是一个明确决定），随后写段并逐段挂「段视频」卡，全段交视频通过后系统自动拼接成 `final.mp4` 并转 `completed`。这条路没有导演台的交付卡，也没有两张主流审查卡。

## Sub-features

- `BR-1` 创建 ref 会话（零素材即可起跑，无变体选择；表单不显示生成方式下拉，但显示生图画布选项）。
- `BR-2` 阶段 1 审查 `stage1_review`：通过，或选修订层（只改画面 / 人物设定 / 美术场景道具 / 剧情分镜）写意见后「提交意见」。
- `BR-3` 素材台账循环 `asset_image`：逐件交素材图，校对通过才定稿；不通过重开同一件再交；`abandon_asset` 是放弃这一件的出口。
- `BR-4` 补交口 `asset_extra`：`no_extras`（没有，就这样）或 `submit_extras` 带补交文件素材 id。
- `BR-5` 段循环 `segment_video`：逐段交视频，全段通过自动拼接 `final.mp4` 并转 `completed`。
- `BR-6` 产物：`assets/picture-NN.md`、`injection-card.md`、`segments/segment-NN.md`、`final.mp4`。

## How to get to it (user POV)

1. 工作台首页点「新建会话」，填「剧情」；路线选「多参参考素材（ref）」（零素材起跑，提示句写明阶段 1 会列出参考素材）；可选填生图画布（比例/尺寸/自定义）；点「创建并开始」；出现「起步澄清」面板点「跳过」。
2. 「审查与待办」tab 的「阶段 1 审查」卡：点「通过」；要改就选修订层、写意见，点「提交意见」。
3. 随后在「审查与待办」里逐件出现「第 N 件素材图 · <语义名>」卡：上传图片文件，点「提交并校对」。校对不通过会显示「校对结论：不通过」与出路按钮（「改词强化原意再掷（默认）」「原词再掷」「按图改文案（只改描述）」「明知故犯保留原描述」「放弃这一件」，放弃时再「确认放弃」）；改词后同一件重开再交图，直到通过。
4. 素材全定稿后出现补交卡片：没有补充就选「没有，就这样」。
5. 「审查与待办」（或「分段」tab）的段视频卡：每段上传一个视频文件并点「提交视频」；**已通过段**可点「换一段」：意见留空＝原段词不动、只重交本段视频；填意见＝按意见改段词（只替换 `detailed_description`，其余定义块/摘要/音轨/锁死声明逐字保留）后重交本段。全段通过后会话自动拼出 `final.mp4` 并变已完成。
6. 「产物」tab 查看产物。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 新 run-id：`RUN=20261217-base-ref`；`$SID` 在 `create` 后赋值。
- 准备用户侧的真实媒体文件路径（例：ComfyUI 导出的素材图 png、该段成片 mp4）：命令里的 `$PNG`（PNG 文件）与 `$VIDEO`（MP4 文件）指这些文件的路径。每件素材图要不同的真实图片；每段视频时长按段表（`evidence/session-*-detail.json` 的 `segments[].start_s/end_s`）准备。素材图**不带语义名**上传（它是用户生成的产物图，不进台账）；段视频也不带语义名。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route ref --duration 5
  ```
  期望 `[create] PASS session_id=...`，赋值给 `$SID`。
- **阶段 1 审查**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind stage1_review --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind stage1_review --action approve
  ```
  期望 `[wait] PASS status=awaiting_human pending=['stage1_review']` 与 `[review] PASS kind=stage1_review action=approve`。要改阶段 1 就换 `--action revise --layer 剧情分镜 --text "……"`（层选项：`只改画面` / `人物设定` / `美术场景道具` / `剧情分镜`）；修订后会再挂新待办，回到 `wait`。
- **素材台账循环**（一件一件来；`pending` 可看当前件号与 reason）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind asset_image --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$PNG"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind asset_image --asset-id "$ASSET_ID"
  ```
  `upload-asset` 打印 `[upload-asset] PASS asset_id=... kind=image name=None`，把 `asset_id` 的值赋给 `$ASSET_ID`。`resolve` 打印 `[resolve] PASS ...` 并保存回执 `evidence/resolve-asset_image-*.json`。若校对不通过，待办会以同一件重开且 reason 含「差异」：再 `wait --kind asset_image`，换另一张真实图再 `upload-asset` + `resolve`，直到通过并自动出下一件的 `asset_image`。全部素材定稿后进入补交口。
- **补交口**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind asset_extra --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind asset_extra --decision no_extras
  ```
  期望 `[wait] PASS status=awaiting_human pending=['asset_extra']` 与 `[resolve] PASS`。要补交就换成 `--decision submit_extras --asset-id <已上传素材的 asset_id>`。
- **段循环**（每段一张 `segment_video`；先看 `evidence/session-*-detail.json` 或 `pending` 的 `segment_index` 与 `segments` 的时长）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind segment_video --timeout 1800
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py upload-asset --run-id "$RUN" --session "$SID" --file "$VIDEO"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py resolve --run-id "$RUN" --session "$SID" --kind segment_video --video-asset-id "$VID"
  ```
  `$VID` 是 `upload-asset` PASS 行的 `asset_id`。每段通过后自动挂下一段；最后一段通过会自动拼接，直接等完成：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 1800
  ```
  期望 `[wait] PASS status=completed pending=[]`。
- **保全证据与产物**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name segments/segment-01.md
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name final.mp4
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望各 `[artifact] PASS ... bytes=... sha256=...` 与 `[cleanup] PASS 证据仍在：...`。

## Gotchas

- ref 与导演台 r2v 同口径零素材即可起跑：两者阶段 1 都会派生素材清单，起跑前不上传带语义名的素材。不要给 ref 或 r2v 用户路径加上「先上传素材」一步。
- `asset_image` 待办只收 `asset_id`（或 `decision` 为 `abandon_asset` / `reword_reroll` / `reroll` / `accept_image_facts` / `keep_description` / `restore_prompt` 等）；它不接受 `revisions` / `frames` / `video_asset_id`。交给它的图是不带语义名的「生成结果」；`--name` 语义名只用于 `asset_extra` 补交的视频/音频，不是这里的交图。
- 校对不通过只重开同一件的待办、不改词；下一轮要用新的真实图再交。`abandon_asset` 是放弃出口（会再确认）。
- 段视频待办收的是 `video_asset_id`（helper `--video-asset-id`），不是 `asset_id`；每段视频要有真实可播放时长，时长与段表不符会被技术闸门拒（`segment_video_invalid`）。段的时长/数量以 `detail.segments` 为准，不是常数。
- 换一段只对**已通过**段开放：`reopen --segment N` 不带 `--feedback` 只重置回交视频（段词不动）；带 `--feedback "……"` 走 `JOB_KIND_REF_REWRITE` 改词（#425），只换 `detailed_description` 并逐字保留其它节，成功后才只废本段；未通过段 409 `segment_not_passed`。base 主流三档不是段循环路线，调该端点 409 `segment_resubmit_unsupported`。
- `asset_extra` 只在 ref 路线出现；导演台 r2v 不会挂它。
- 全部段通过后自动拼 `final.mp4` 并转 `completed`，没有 `director_delivery` 卡；ref 也没有 `mainstream_shot_review` / `mainstream_prompt_review`（审的是 `stage1_review`），别等错待办 kind。
- 真实素材图和段视频由用户在 ComfyUI/剪辑侧产出；验收不得用桩管线生成数充作真实证据。
- 素材规则（#448）：每段参考素材硬上限 **4 张**（更低目标推荐 2 张），选图优先级 人物 > 场景 > 道具；超预算或超限先舍道具、保留人物与场景，人物/场景本身仍超限才硬失败；道具按动作/剧情必需才立（非必要不立）。官方 9 图（≤9 图 + ≤3 视频 + ≤3 音频、总文件 ≤12）只是外部容量契约，不是产品每段上限。

现行流程实跑记录（2026-12-19，run `20261219-base-ref`，真实模型、主树分支 `integration/spec-437`、证据 `output/verify-workbench/20261219-base-ref/evidence/` 48 个文件、cleanup PASS）：
- 结果：**已到 `completed`**（会话 `清晨的竹林里-一只橘猫从石阶上醒来-伸了-01f420e8/GEN001`）。launch/doctor PASS；`stage1_review` 走界面 `review approve`（事件 `#24 created → #26`，动作为 `submit_image`，是界面卡通过走的生产端点决议）。
- 素材循环 3 件全部真实不同 PNG（`1874c17184ea2210.png`、`2a1698c55d9af07c.png`、`46ec9d50982ff9b1.png`，均 1920×1088）：`#31/#33 submit_image → #37` 校对偏差 5 处 → `#39 keep_description` 定稿；`#44/#46 → #50` 偏差 → `#52 keep_description`；`#57/#59 → #63` 偏差 → `#65 keep_description`（三次都走合法出口「明知故犯保留原描述」）。`#67 asset_extra created → #69 no_extras`（没有补交素材）。
- 单段 4.0s：`#84 segment_video created → #86 submit_video`（`f7237fbd03a9015c`，真实 4.456s/107 帧/1280×736）→ 自动拼接 `final.mp4`，`#93` 产物 sha256 `f7237fbd03a9015cc07a7eea75d64afebde622014b73bec672d417a3035c6e58`（1165686 bytes，与上传视频同字节，见 `artifact-final.mp4.txt.meta.json`）；`segments/segment-01.md` `106881516dd937badf7a17047993933a8fe638fef6e5c04adb972ef084b4af8a`（40893 bytes）。
- 绕行/说明：本 run 素材循环的 3 次校对都因真实图与描述有偏差走 `keep_description` 定稿，未出现「校对通过」分支；段视频用真实资产 mp4（107 帧 ≥ `export_frames`）。未覆盖：带 feedback 的改段词（仅代码/测试）、真实 ComfyUI 出图/出片（归用户）。

旧验收 skill 流程的实跑记录（2026-12-17，run `20261217-base-ref`，**仅历史现场，不作现行正确流程物证**）：当时走到 `completed`、证据 49 个文件、cleanup PASS（素材 1/2 用旧会话真实图校对不通过，走 `keep_description` 定稿；素材 3 通过；全部段视频交回后自动拼接 `final.mp4`）。用户 2026-12-18 更正该 run 是旧错误流程产物；路线配方已按现行零素材口径与 #425 改词分支对齐，**按现行流程重验待做**。未覆盖分支：真实 ComfyUI 出图/出片（按验收边界归用户）、带 feedback 改段词（仅代码/测试）。
