# base 图生视频（base + I2VA）

base 路线的 I2VA（首帧）变体不走 ComfyUI 出图：它的产出是**逐镜首帧提示词**，供用户后续拿去生成各镜首帧。阶段 1 在镜头表审之前就生成逐镜首帧词 `shots/firstframe-NN.md`（同时写入 `session-state.json` 的 `stage_state.shot_first_frame_bundles`）。镜头表审卡（PRE 报告）通过后进入逐镜词终审，再通过即 `completed`。镜头表审阶段可写「第 N 镜首帧重出：…」只重出该镜首帧词；**普通按镜意见（「第 N 镜：…」）只重写被点名镜的 `shot-table.md` 条目并重算 PRE 预检，仍回到镜头表审卡**（#450，与 base T2VA 同语义；逐镜词与终审卡等 approve 后才出现）。

## Sub-features

- `BI-1` 创建 base I2VA 会话并起跑（起步澄清可跳过）。
- `BI-2` 阶段 1 逐镜首帧词：`shots/firstframe-NN.md` 与 `stage_state.shot_first_frame_bundles`。
- `BI-3` 镜头表审 `mainstream_shot_review`：通过，或「第 N 镜首帧重出：…」只重出该镜首帧词（普通按镜意见只改被点名镜的 `shot-table.md` 条目、重算预检并仍挂回本卡；#450）。
- `BI-4` 逐镜词终审 `mainstream_prompt_review` 与完成态（QC 阻断时按镜修订）。

## How to get to it (user POV)

1. 工作台首页点「新建会话」。
2. 填「剧情」；路线选「首尾帧（base）」；「生成方式」下拉选「I2VA（首帧）」；时长填 5；点「创建并开始」。
3. 出现「起步澄清」面板时点「跳过」→ 跳到 `/sessions/<会话 id>`。
4. 「审查与待办」tab 的「审查镜头表（逐镜写词前）」卡：直接「通过，开始逐镜写词」（PRE 有阻断时 approve 会 422「QC 阻断项未清」）；或写「第 N 镜首帧重出：把俯拍改成平视……」让这一镜的首帧词重新出一份（一轮只重出一镜，不与该轮其他意见混写）。普通按镜意见（「第 N 镜：……」）提交「提交意见并重写镜头表条目」后只重写被点名镜的镜头表条目并重算预检，仍停在本卡（#450）；确认镜头表后再通过，才会写逐镜词并进入终审卡。
5. 下一张「终审逐镜词（语义项由你裁定）」卡：有 QC 阻断项就按镜修订，没有就点「通过，交付」。
6. 状态变已完成，在「产物」tab 看 `shots/shot-NN.md` 与逐镜首帧词 `shots/firstframe-NN.md`；也可以看会话状态里的 `shot_first_frame_bundles`。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe`、`frontend/dist/index.html`、真实 `config/agent.yaml` + `.env` 齐备。
- 本次用新 run-id：`RUN=20261217-base-i2va`；`$SID` 在 `create` 后赋值。

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

- **创建并起跑**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route base --variant I2VA --duration 5
  ```
  期望 `[create] PASS session_id=...`；赋值给 `$SID`。
- **等镜头表审**（阶段 1 已经写好逐镜首帧词）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  ```
  期望 `[wait] PASS status=awaiting_human pending=['mainstream_shot_review']`。
- **验证逐镜首帧词真实存在**（侧证）：在 approve 之前先抓两份首帧词：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name shots/firstframe-01.md
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  ```
  期望 `[artifact] PASS name=shots/firstframe-01.md bytes=... sha256=...`；`evidence/session-<短哈希>-session-state.json` 里 `stage_state.shot_first_frame_bundles` 非空（逐镜一条；`shots/firstframe-02.md` 等也应在 `session-<短哈希>-artifacts.json` 的清单里）。
- **单镜首帧重出**（可选；只在镜头表审阶段做）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action revise --text "第 3 镜首帧重出：把俯拍改成平视，人物再近一些，构图更紧。"
  ```
  期望 `[review] PASS kind=mainstream_shot_review action=revise`（界面提交意见后被点名镜重出首帧词；其他镜不动）。重出完成后一般会再挂一张 `mainstream_shot_review` 待办，重跑 `wait --kind mainstream_shot_review`。要证明「只重出目标镜」就再抓一次上一次的 `artifact`，比较 `.meta.json` 里的 sha256：目标镜的变了、未点名镜的未变。
- **通过镜头表审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  ```
  期望 `[review] PASS`。
- **等并处理逐镜词终审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  ```
  期望 `[wait] PASS status=awaiting_human pending=['mainstream_prompt_review']`。卡上若列 QC 阻断项，按镜修订（同 base T2VA：`review --kind mainstream_prompt_review --action revise --text "第 N 镜：……"`，再回 `wait` 直到阻断清空）：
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

- 表单路线单选标签仍是「首尾帧（base）」，必须用「生成方式」下拉显式选 `I2VA（首帧）`；helper 的 `--variant I2VA` 就是做这件事。
- 「首帧重出」只在 `mainstream_shot_review` 阶段被识别；意见文本必须同时满足：含「重出/重掷/重做」之一、写「首帧」（带「尾帧」不会被判成首帧重出）、点名且只点名一个镜号。到 `mainstream_prompt_review` 阶段再写首帧重出会被拒。
- 同一轮意见里不能把「第 N 镜：……」的普通按镜修订（改镜头表条目）和「第 N 镜首帧重出：……」混在一起，接口会回 422 要你拆轮提交。
- 逐镜首帧词是提示词文本，不是图片；本路线不调 ComfyUI、不上传图片素材。
- 会话状态里没有 `shot_first_frame_bundles` 的旧会话（修复前的已完成会话）会回退读根目录 `first-frame-prompt.md`，没有逐镜首帧词，也没有单镜重出入口——别拿旧会话当 `BI-3` 的证明。
- 镜头表审卡的说明与输入框占位没提「首帧重出」写法（前端未露出该提示），但后端识别这个句式；「看不到提示」不等于功能没有。镜头表审卡的普通「第 N 镜：…」意见**只改写被点名镜的 `shot-table.md` 条目并重算 PRE、仍挂回 `mainstream_shot_review`**（#450），未点名镜逐字不变，逐镜词与 `mainstream_prompt_review` 等通过后才出现。
- 达标判据以 `evidence/session-*-detail.json`、`session-state.json` 与 `artifact` 的 sha256 为准，别只看截图上的文字。
- **用户实跑基线**：用户本人实跑过本路线，主树真实会话 `output/sessions/卜算子-我住长江头-李之仪李之仪-宋代-f24befff/GEN001`：`status=completed`、`brief mode=base, variant=I2VA, duration=60.0`、11 镜 `per_shot_prompts` 与 11 份 `shot_first_frame_bundles`、`film_lock.appearance=0`、post `blocked=False`，前 3 镜词首行为 I2VA 首行锚 `For the target video, at 0.00 seconds into the target video,`；用户确认该路线问题已解决。该次证据在主树 `output/sessions/`，不在 `output/verify-workbench/`（无 `20261217-base-i2va` 目录）。
