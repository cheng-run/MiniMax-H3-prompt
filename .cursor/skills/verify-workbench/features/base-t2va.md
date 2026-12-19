# base 文生视频（base + T2VA）

用户从「新建会话」选 base 路线的 T2VA（纯文字）变体并跳到会话页。起步澄清可跳过；随后阶段 1 生成剧本、镜头表，普通镜头表审通过后再逐镜写提示词，人工过两张主流审查卡——「审查镜头表（逐镜写词前）」与「终审逐镜词（语义项由你裁定）」。终审卡上展示 QC 问题（如阻断项 `identity_break` 与不阻断的待改项 `low_semantic_score`：终审放行只拦阻断项与 `sequence_drift`）；要改就在卡上按镜写意见重写被点名镜（只重写被点名镜），阻断清空后点「通过，交付」即 `completed`。完成态产物含 `script.md`、`shot-table.md`、`shots/shot-NN.md`。

## Sub-features

- `BT-1` 创建 base T2VA 会话并起跑（真实浏览器表单 + 起步澄清点「跳过」）。
- `BT-2` 镜头表审查 `mainstream_shot_review`：通过，或写「第 N 镜：…」意见只重写被点名镜的 `shot-table.md` 条目并重算 PRE 预检，仍回到镜头表审卡（#450；逐镜词与终审卡等通过后才出现）。
- `BT-3` 逐镜词终审 `mainstream_prompt_review`：QC 阻断项呈现、按镜修订、重审通过后「通过，交付」。
- `BT-4` 完成态：`completed`、产物清单 `script.md` / `shot-table.md` / `shots/shot-NN.md` 与证据保全。
- `BT-5` 清理本次实例并确认证据仍在。

## How to get to it (user POV)

1. 打开工作台首页 `http://127.0.0.1:<port>/`，点「新建会话」。
2. 填「剧情（必填）」文本域；路线单选选「首尾帧（base）」（base 三档变体共用这个入口）；「生成方式」下拉选「T2VA（纯文字）」；时长填 5；点「创建并开始」。
3. 若出现「起步澄清」面板（真实模型出的问题），点「跳过」；页面跳转到 `/sessions/<会话 id>`。
4. 在「审查与待办」tab 遇到「审查镜头表（逐镜写词前）」卡：直接点「通过，开始逐镜写词」；若提意见（「第 2 镜：……」）再点「提交意见并重写镜头表条目」，系统只重写被点名镜的 `shot-table.md` 条目并重算 PRE 预检，**仍停在镜头表审卡**（不会提前写逐镜词或挂终审卡）；确认镜头表后再点「通过，开始逐镜写词」。
5. 随后在「审查与待办」tab 遇到「终审逐镜词（语义项由你裁定）」卡：卡上 `[data-qc-report]` 列出 QC 结论与阻断项。需要修就在意见框写「第 N 镜：…」并提交；阻断清掉后再点「通过，交付」。
6. 状态显示已完成（`completed`）后，切到「产物」tab 看 `script.md`、`shot-table.md`、`shots/shot-NN.md`。

## Driving it with wb_verify.py

Preconditions:

- 仓库根目录；`.venv/Scripts/python.exe` 可 import `httpx` 与 `playwright`；`frontend/dist/index.html` 已构建；`config/agent.yaml` 与仓库根 `.env` 有真实密钥。
- `RUN=20261217-base-t2va`；`$SID` 在 `create` 之后由 `[create] PASS session_id=...` 赋值。

先起隔离实例并体检：

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
# 期望末尾：[launch] PASS http://127.0.0.1:8140 pid=...
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
# 期望末尾：[doctor] PASS（17 项）url=... version=...
```

- **创建并起跑**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py create --run-id "$RUN" --route base --variant T2VA --duration 5
  ```
  期望 `[create] PASS session_id=<中文 slug>/GEN001`；把引号内整个 id 设为 `$SID`。可观察结果：`evidence/create-<短哈希>.json` 记了 route/variant/session_id/url，截图在「概览与进度」tab。
- **等镜头表审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --timeout 1800
  ```
  期望 `[wait] PASS status=awaiting_human pending=['mainstream_shot_review']`。可观察结果：`pending` 可看到 reason 里 QC PRE 通过与镜头数量；证据 `evidence/wait-<短哈希>.json`。
- **通过镜头表审**（真实审查卡）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_shot_review --action approve
  ```
  期望 `[review] PASS kind=mainstream_shot_review action=approve`；`evidence/review-mainstream_shot_review-approve-*-before/after.png` 与同名 `.json` 记 `resolved: true`。若要先按镜提修订意见（可选），把 `--action approve` 换成 `--action revise --text "第 2 镜：……"`：期望 `[review] PASS kind=mainstream_shot_review action=revise`，之后会再挂一张 `mainstream_shot_review` 待办，重跑 `wait --kind mainstream_shot_review`。要证明只改了被点名镜，用 `artifact` 再抓 `shot-table.md` 比较 sha256：该文件已变、其余镜条目逐字不变；此时 `shots/shot-NN.md` 尚未出现（逐镜词等 approve 后才写）。
- **等逐镜词终审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --timeout 1800
  ```
  期望 `[wait] PASS status=awaiting_human pending=['mainstream_prompt_review']`。可观察结果：卡上 `[data-qc-report]` 的内容可从 `evidence/review-...-before.aria.txt` 或 `evidence/wait-<短哈希>.json` 的 `reason` 读出。常见问题：`identity_break`（阻断项，没逐字引用全片锁定句）、`low_semantic_score`（语义自评低于门槛，**不阻断**，只是待改项）。
- **按 QC 阻断项修订**（真实审查卡；卡上有阻断才做，修完会再挂一张终审卡，回到上一条 `wait --kind mainstream_prompt_review`）：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action revise --text "第 1 镜：逐字引用全片锁定句 The cat stays a medium-build adult orange tabby with a lean, sturdy body and is never overweight.，不要另立第二份身份设定。"
  ```
  期望 `[review] PASS kind=mainstream_prompt_review action=revise` 且 after 截图/JSON 里 `resolved: true`。该条是本次实测（run `20261217-base-t2va-proof`）修 `identity_break` 时用过的原文；下一次以卡上实际锁定句与镜号为准。修 `low_semantic_score` 的意见则把动作写具体（伸懒腰、坐下、尾巴收好、看向镜头），再重跑 `wait --kind mainstream_prompt_review`，直到 `pending` 的 reason 显示 POST+SEQUENCE 通过。空意见会被拒（`revise` 需要 `--text`）。
- **通过终审**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py review --run-id "$RUN" --session "$SID" --kind mainstream_prompt_review --action approve
  ```
  期望 `[review] PASS`。若仍有阻断，界面会返回 422 `qc_blocked`，`review` 会 FAIL 并留 after 截图；按提示继续修订，不绕过。base 路线通过后无模型调用、直接完成：`wait` 可看到 `status=completed`：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py wait --run-id "$RUN" --session "$SID" --status completed --timeout 120
  ```
  期望 `[wait] PASS status=completed pending=[]`。
- **保全证据与产物**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py evidence --run-id "$RUN" --session "$SID"
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py artifact --run-id "$RUN" --session "$SID" --name shots/shot-01.md
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py shot --run-id "$RUN" --session "$SID" --tab 产物 --name final-artifacts-tab
  ```
  期望 `[artifact] PASS name=shots/shot-01.md bytes=... sha256=...`，落盘 `evidence/artifact-shots__shot-01.md.txt` + `.meta.json`；`evidence` 写 `session-<短哈希>-detail.json`、`action-items.json`、`artifacts.json`、`session-state.json`、`events.jsonl`、`manifest.json`（本次实测 40 个 evidence 文件）。
- **清理并确认证据仍在**：
  ```bash
  .venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
  ```
  期望 `[cleanup] PASS 证据仍在：output/verify-workbench/$RUN/evidence（N 个文件）`；`service.log` 已复制进 evidence，隔离数据根已删。

## Gotchas

- 路线单选的标签写的是「首尾帧（base）」，但它是 base 三档变体（T2VA / I2VA / FL2VA）的总入口；T2VA 一定要在「生成方式」下拉显式选 `T2VA（纯文字）`（前端表单默认值是 FL2VA）。
- QC 报告在两张卡上都可见（镜头表审卡显示 PRE 报告；PRE 若有阻断同样会拦 approve 并 422）；终审卡显示 POST+SEQUENCE 报告。`approve` 前服务端按当前词面重算确定性项，POST 有**阻断项**（`blocking=true`，如 `identity_break`）或 SEQUENCE `sequence_drift` 时会被拒（`qc_blocked`）；`low_semantic_score` **不阻断** approve，只作待改项。先按镜修订、重等一张终审卡、确认阻断清空再通过。不要以为前面镜头审通过就代表终审能过。
- 修订文本必须带「第 N 镜：…」句式和具体意见；未点名镜保持不变。空 `--text` 直接 FAIL。两张卡的 revise 语义不同（#450）：镜头表审阶段的普通 revise **只重写被点名镜的 `shot-table.md` 条目并重算 PRE 预检**，仍挂回镜头表审卡，逐镜词与终审卡等 approve 后才出现；终审阶段的 revise 才重写被点名镜的逐镜词。I2VA 的「第 N 镜首帧重出」是镜头表审阶段另一条专用入口。
- base 路线通过终审后直接 `completed`：没有段循环、没有 `director_delivery`、没有整片 `video-prompt.md`/summary；不要去找这些产物。
- 起步澄清走真实模型，可能等几十秒；`create` 在面板出现后按用户路径点「跳过」，面板超时不来时会用主按钮再提交一次走「直接创建」出口。
- 真实模型输出每次不同：锁定句、镜号、语义分都可能变；修订意见示例只是形态参考，以卡上实际阻断项为准。
- 不要给服务进程设 `MINIMAX_FAKE_PIPELINE` 或 `PYTHONIOENCODING`；helper 已剥掉这两个变量。
- 本轮实测记录（用户实跑基线）：run `20261217-base-t2va-proof`，真实服务（`version=0.1.0`、`[管线] 真实阶段 1/2`）、clarify 跳过、按镜修订处理 `identity_break` 阻断与 `low_semantic_score` 待改项、终态 `completed`、`shots/shot-01.md` sha256 `ca089db0dbe3bc85ca8e1367d0bca30beacfd66e48b5002c3d55eeb8a7ec1a8`、cleanup 后 evidence 40 个文件。
