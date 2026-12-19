---
name: verify-workbench
description: 在本仓的工作台（Workbench，FastAPI + Vue 会话工作台，默认 http://127.0.0.1:8140）上做真实验收：用隔离数据根起真实服务、真实浏览器走用户路径、保全证据、只清理自己起的实例。用户说「验收 base 文生/图生/首尾帧/多参、导演台 t2v/i2v/fl2v/r2v」「真实验收某条工作台路线」「检查某个会话流程走不走得通」时用本 skill。
---

# 验收工作台（verify-workbench）

被测面是会话工作台（web UI + 其背后的 HTTP API），入口 `http://127.0.0.1:<port>/`。它不调 ComfyUI 出图/出片：图与视频由用户自己生成后用界面交回，所以本 skill 里凡是要交图/交视频/交包的步骤，都用**真实媒体文件**经上传端点提交，就像用户自己上传一样。

八条路线的逐步配方在 [`features/README.md`](features/README.md)。先读那个索引再开跑。本文件是纪律与命令清单。

下文用 `$RUN` 表示这次验收的 run-id（例：`20261217-base-t2va`），`$SID` 表示 `create` 打印出来的 `session_id`（含中文与 `/`，所有命令里都要加双引号）。命令都在仓库根目录执行。

## Launch

前置条件（缺一项就停，不要拿半截环境开跑）：

- 仓库根目录有 `.venv/Scripts/python.exe`，里面能 import `httpx` 与 `playwright`（Playwright 自带 chromium 或设了 `PW_CHANNEL=chrome`）。
- `frontend/dist/index.html` 已经由当前分支的前端源码构建好。没构建就停下来要用户构建，不擅自装依赖或下载。
- `config/agent.yaml` 存在、仓库根目录 `.env` 有真实密钥；`launch` 会断言 `missing_keys=[]`、主模型/视觉模型的 provider/model/base_url 非空，并打印配置绝对路径、字节数与 `sha256`。
- 用户当前工作台若占着 8140，改 `--port` 或用别的 run-id；不杀不是本次起的进程。

起服务（隔离数据根）：

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py launch --run-id "$RUN"
```

`launch` 做四件事：

1. 读仓库 `config/agent.yaml` 与 `.env`，打印来源事实（不含任何密钥值）并写 `evidence/config-source.json`；缺密钥直接 FAIL。
2. 把仓库 `config/` 整树复制到隔离数据根 `.scratch/verify-workbench/$RUN/data-root/config/`，断言复制后的 `agent.yaml` sha256 与源相同。密钥仍由仓库根 `.env` 提供（开发态的固定读法），所以真实模型可用，但会话/产物都落在隔离目录里，不碰主树 `output/sessions/`。
3. 起 `.venv` 的 `python -m minimax_h3_prompt.api --port <port> --data-root <隔离数据根>`（`PYTHONPATH=src`），并**剥掉** `MINIMAX_FAKE_PIPELINE`、`PYTHONIOENCODING`、`H3_PORT`、`H3_DATA_ROOT`。服务日志写 `output/verify-workbench/$RUN/service.log`。
4. 在 90s 内轮询 `/api/v1/health`；可用时打印 `[launch] PASS http://127.0.0.1:<port> pid=<launcher pid>`、`[launch] 数据根：...`、`[launch] 证据：...`，并写 `state.json` 与 `evidence/launch.json`。

就绪判据是「可用」，不只是一个进程活着：`doctor` 要看到真实管线日志行 `[管线] 真实阶段 1/2`，不是桩管线的 `[桩管线]`。

拆服务（任何失败尝试之后也要跑，见 Cleanup）：

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
```

同一台机器上并行跑多次验收：每次用不同的 `--run-id` 与 `--port`；同一个 run-id 不要重复 `launch`（脚本会拒绝并提示先 cleanup）。

## Doctor

只读体检，回答「这个实例值不值得驱动」。任何时候觉得服务不对劲先跑它，不要凭 health 200 就开车：

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py doctor --run-id "$RUN"
```

它查 17 项并写 `evidence/doctor.json`：`pid-alive`、`port-owned-by-us`（端口监听 PID 必须是本次记录的 launcher 或其子进程）、`health-200`、`health-status-ok`、`health-data-root`、`health-config-path`、`health-env-path`、`health-no-missing-keys`、`health-base-url`、`health-version`、`config-sha256`、`log-no-fake-pipeline`、`log-real-pipeline`、`log-startup-line`、`auth-token-200`、`auth-api-200`、`auth-unauth-401`。后三项用真实令牌走 `/api/v1/auth/token` 与 `/api/v1/sessions`，并用独立的无 cookie 客户端确认未授权请求得到 401。

判据行：`[doctor] PASS（17 项）url=... version=...`；若有失败项，逐行打印 `[doctor] FAIL <项> <细节>` 并汇总，此时**不要驱动**，先 `cleanup` 再重 `launch`。

## Drive

浏览器驱动全部走 helper：Playwright 打开真实页面、按 ARIA 角色/稳定 selector 点按，并在每个动作前后保存截图与 ARIA 快照。子命令：

```bash
H=".venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py"
$H create        --run-id "$RUN" --route <base|ref|director> [--variant T2VA|I2VA|FL2VA] [--director-mode t2v|i2v|fl2v|r2v] [--canvas-ratio 9:16 --canvas-size 720x1280] [--duration 5] [--plot "..."] [--headed]
$H wait          --run-id "$RUN" --session "$SID" [--kind <pending 种类>] [--status completed] [--timeout 1800]
$H pending       --run-id "$RUN" --session "$SID"
$H review        --run-id "$RUN" --session "$SID" --kind <mainstream_shot_review|mainstream_prompt_review|stage1_review|director_firstframe_review|director_tailframe_review> --action <approve|revise> [--text "..."] [--layer "..."]
$H upload-asset  --run-id "$RUN" --session "$SID" --file <本地文件> [--name <语义名>]
$H resolve       --run-id "$RUN" --session "$SID" [--item <item_id>] [--kind <pending 种类>] --decision <...> [--asset-id ...] [--start-asset-id ...] [--end-asset-id ...] [--video-asset-id ...] [--pack-asset-id ...] [--confirm-aspect-mismatch]
$H start         --run-id "$RUN" --session "$SID"
$H reopen        --run-id "$RUN" --session "$SID" --segment <N> [--feedback "..."]
$H artifact      --run-id "$RUN" --session "$SID" --name <产物名> [--artifact-id <id>]
$H evidence      --run-id "$RUN" --session "$SID"
$H shot          --run-id "$RUN" --session "$SID" [--tab 产物] --name <名字>
```

说明（写进命令里的佐证口径）：

- 驱动顺序按 `features/` 的路线文件走：`create` → `wait` 等检查点 → `review`（在真实 UI 审查卡上点，五张现行卡均支持）→ `resolve`（`upload-asset` 之后的交图/交视频/交付/开场首帧等生产决议，与页面操作等价；现行待办均已接界面卡）→ `evidence` → `cleanup`。
- `create` 用真实浏览器从首页点「新建会话」：填 `textarea[name='plot']`、勾路线 `input[name='mode']`、选 base 变体 `select[name='variant']` 或导演台 `select[name='director_mode']` + `input[name='director_node_id']`（helper 默认填 `verify-$RUN`）、可选画布 `select[name='canvas_ratio']` / `select[name='canvas_size']`（或自定义宽高），点「创建并开始」。起步澄清面板 `[data-panel='clarification']` 出现时按用户路径点「跳过」（`data-action='clarification-skip'`）；面板不来且主按钮重新可用时重点一次走「直接创建」出口。它从 URL 解析会话 id 并打印 `[create] PASS session_id=...`。
- `wait` 支持四种条件：`--kind` 等某 pending 待办出现，`--status` 等某会话状态（如 `completed`），两者都不给则等任一 pending 或终态（completed/failed/interrupted/cancelled）。它把最新详情写进 `evidence/wait-<短哈希>.json`（同名文件已存在时自动依次换成 `-r2`、`-r3`… 轮次后缀；`review` 的 before/after 截图与 JSON、`artifact` 抓取也同一规则，避免同一天同一待办多轮修订时后一轮覆盖前一轮的证据），打印 `[wait] PASS status=... pending=[...]` 或 `[wait] FAIL 未达到条件：...`。默认超时 1800s、轮询 5s；不要在 `wait` 外自己 `sleep` 循环。
- `review` 只认 UI 上确有卡片的五张现行审查卡：`mainstream_shot_review`（`section[data-mainstream-shot-review]`，approve 按钮「通过，开始逐镜写词」，意见框 `#mainstream-shot-revision-text`，提交按钮「提交意见并重写镜头表条目」）、`mainstream_prompt_review`（`section[data-mainstream-prompt-review]`，approve「通过，交付」，意见框 `#mainstream-prompt-revision-text`，提交按钮「提交意见并重写被点名镜」）、`stage1_review`（`section[aria-label='阶段 1 审查']`，approve「通过」，修订层 `select[name='revision-layer']` + 意见框 `textarea[name='revision-text']` +「提交意见」）、`director_firstframe_review`（`section[data-director-firstframe-review]`，approve「通过」，意见框 `#firstframe-revision-text` +「提交意见并重出本段」）、`director_tailframe_review`（`section[data-director-tailframe-review]`，approve「通过」，意见框 `#tailframe-revision-text` +「提交意见并重出本段」；界面自动按画面级 `layer=frame` 提交）。它点完等待原待办不再是 pending，动作前后都存截图/ARIA/JSON；没决议则 FAIL。
- 其余待办（`director_start_image`、`director_segment_image`、`segment_video`、`asset_image`、`asset_extra`、`director_delivery` 等）**前端都有可点的卡**（`DirectorStartImageCard.vue`、`DirectorSegmentImageCard.vue`、`SegmentCard.vue`、`AssetImageCard.vue`、`AssetExtraCard.vue`、`DeliveryTab.vue` 等），用 `resolve` 是脚本驱动的生产决议方式（先 `upload-asset` 拿到 `asset_id`，再提交生产决议，与页面点按等价）。`--kind` 取当前 pending 的第一条，或用 `--item` 指定 `pending` 打出的 item_id。载荷字段对应后端契约：`segment_video` 带 `--video-asset-id`；`director_start_image` 带 `--decision submit_start_image --start-asset-id`（可选 `--end-asset-id`）；`director_segment_image` 带 `--decision submit_segment_image --asset-id`；`asset_image` 带 `--asset-id`；`asset_extra` 带 `--decision no_extras`（或 `submit_extras --asset-id`）；`director_tailframe_review` / `director_firstframe_review` 也可走 `resolve` 带 `--decision approve` 或 `revise --text`（`director_tailframe_review` 直接走 API 给 revise 时须带 `--layer 只改画面`；界面卡已自动发 `frame`，优先用 `review`）；`director_delivery` 带 `--decision submit_delivery --video-asset-id --pack-asset-id`。
- `upload-asset` 用 multipart 向 `POST /api/v1/sessions/{id}/assets` 传真实文件，打印 `[upload-asset] PASS asset_id=... kind=... name=...`，并把上传凭据（文件名、大小、sha256、响应）存进 evidence。**语义名** `--name` 只给 ref 补交口 `asset_extra` 的 Video/Audio 补交素材用；ref 与导演台 r2v 的素材集合由阶段 1 派生（零素材起跑，起跑前不上传带语义名的素材），素材循环 `asset_image` / `director_segment_image` / 段视频 / 成片 / 最终包这些「用户交回的产物」上传时不带语义名。
- 会话 id、产物 id 都含中文与 `/`，helper 内部按段 `encodeURIComponent`；手写命令时务必保留双引号。令牌只进内存，不打印、不落盘。
- `--headed` 只用于排障；证据以 headless 跑出来的为准。
- 真实模型调用会真花钱、真耗时（起步澄清、阶段 1、阶段 2 规划/写段、校对等），不要并发狂刷；每个路线一次验收只建一条会话。

## Evidence

证据根目录：`output/verify-workbench/$RUN/evidence/`（`launch` 创建，`cleanup` 不删）。运行态状态文件 `output/verify-workbench/$RUN/state.json` 记 pid、listener_pid、端口、隔离数据根、证据目录与是否已清理；服务日志先写 `output/verify-workbench/$RUN/service.log`，`cleanup` 会复制成 `evidence/service.log`。HTTP 端点材料（截图/正文/盘面）由 helper 自动落盘；单独抓产物用 `artifact --name <产物名>`，会把正文按名字存为 `evidence/artifact-<安全名>.txt` 并配 `.meta.json`（sha256、字节数、kind、artifact_id；同名产物再抓一次会自动存成 `-r2` 轮次文件，不覆盖上一份）；再用 `shot --tab 产物 --name <名字>` 留界面截图。

一次完整证明至少要有：

- 动作与结果两侧：`create-*.png/.aria.txt/.json`、`review-*-before/after.*` 与 `.json`、`wait-*.json`、`session-*-detail.json`、`session-*-action-items.json`、`session-*-artifacts.json`；
- 盘面副作用：`session-*-session-state.json`、`session-*-events.jsonl` 与 `manifest.json`（会话目录相对路径→大小/sha256）；`evidence` 子命令抓取；
- 产物正文：`artifact-*.txt` + `.meta.json`（如 base T2VA 的 `shots/shot-01.md`、I2VA 的 `shots/firstframe-NN.md`、base FL2VA 的 `first-frame-prompt.md`/`last-frame-prompt.md`、导演台的 `director/initial.mmxpack.zip` 等）；
- 配置来源：`config-source.json`（文件绝对路径、sha256、端点/模型；绝不含密钥值）、`doctor.json`、`launch.json`。

证明标准：

- 走真实用户路径（浏览器点按）或与用户页面等价的生产决议 API，不用内部 setter、测试专用端点、假管线。现行审查卡与交图/交视频/交付等都有界面卡：审查卡用 `review` 在真实页面点按，其余用 `resolve` 是生产决议脚本等价驱动（报告里按实际驱动面标注，不混淆两者）。**不设 `MINIMAX_FAKE_PIPELINE`**——桩数据不是真实验收证据。
- **基线口径（2026-12-18 用户更正）**：只有 `base-t2va` 与 `base-i2va` 是用户实跑过的正确基线；`20261217-*` 旧 run 里 `base-fl2va`、`base-ref` 与导演台四条都是旧版错误流程产物，只作历史现场，不能当现行流程通过证据。
- 截图/ARIA 要能看到应用身份（URL 在 `.json` 里）与动作前后状态；不能只留最终一张图。
- UI 可见结果与盘面/API 副作用要互相印证：例如终审后 `wait --status completed`、`evidence` 的 `session-*-detail.json` 里状态与 pending 为 0、盘面 `session-state.json` 有对应键、产物正文 sha256 记下。
- 真实媒体文件（png/mp4/zip）是用户在 ComfyUI 那侧产出的东西，验收时按用户路径上传，不能伪造后当「真出片」报告；成片画幅/帧数不满足交付闸门时，如实记 FAIL 与原因。
- 报告结论分「已验证（附命令/输出/`文件:行号` 或证据文件）」与「未验证（点名哪一跳没验）」。跳过/未安装/无改动不算通过。
- 这一轮的证据目录保留；证据路径若会被同流程重写，文件名带 run-id 或轮次。

## When a real run is blocked by a product bug

真实模型与八条路线的验收会暴露单测夹具覆盖不到的判据/接线缺口（2026-12-17 本轮遇到 `rendered_text` 否定句误判、导演台 r2v 参考素材名不可见、正文内联 `[Shot N]` 被误算成第二个镜头）。固定处置：

1. **先保全失败现场再动手**：截下阻断卡/待办原文与 `session-*-session-state.json` 对应字段，记下 run-id 与证据路径；失败尝试同样跑 `cleanup`，证据不删。
2. **不换路径冒充通过**：被阻断就如实报 FAIL，不改走别的接口/桩管线绕过；把阻塞原文（含实际提示词片段）连同复现命令报给用户，涉及产品代码修复先获批再改。
3. **把真实阻塞原文钉成回归用例**：从失败现场取出触发语句（不是另编简化夹具），补在对应判据测试里并加一条变异；修完跑定向用例、变异与 `scripts/check.sh fast`。
4. **重跑用新 run-id**：同一路线重试用 `-r2`、`-r3`… 后缀（保留旧 run 证据），从 `launch`/`doctor` 重新开始；通过后把实测差异、未覆盖分支与本次新坑补回对应 `features/*.md` 的 Gotchas/实跑记录，并在 `features/README.md` 更新本轮验证状态。

## Cleanup

```bash
.venv/Scripts/python.exe .cursor/skills/verify-workbench/scripts/wb_verify.py cleanup --run-id "$RUN"
```

- 只杀本次记录的 `pid` 与 `listener_pid`（Windows venv 的 `python.exe` 是 launcher，真正监听的是它派生的子进程；listener 只在「端口当前 owner 仍是记录的 listener_pid」时才杀）。**绝不按进程名杀**。
- 等进程退出、端口释放；把 `service.log` 复制进 `evidence/`；只删除 `.scratch/verify-workbench/$RUN/`（脚本断言路径前缀，删不掉也如实报）。
- 保留 `output/verify-workbench/$RUN/evidence/`；清理后脚本统计文件数并打印 `[cleanup] PASS 证据仍在：<路径>（N 个文件）`；若证据目录不存在/为空或进程/端口没清干净则 FAIL。
- 失败的尝试同样要跑 `cleanup`；`state.json` 记 `cleaned: true`。收尾检查没有残留的 `.scratch/verify-workbench/$RUN` 与自己的进程。

## Helpers

唯一 helper：`.cursor/skills/verify-workbench/scripts/wb_verify.py`（可执行，shebang `#!/usr/bin/env python`；本仓统一用 `.venv/Scripts/python.exe` 调它）。它自己把仓库 `src/` 加进 `sys.path` 读配置来源，所以直接跑上面的调用就行，不必另设 `PYTHONPATH`。`ROOT` 由脚本位置算出（`Path(__file__).parents[4]`）——要验哪棵树，就用那棵树里的 helper（工作树/分支检出内的 `.cursor/...` 副本）；或者直接在被验分支的检出根目录跑本 skill 里的命令。

子命令一览（`--help` 可看全参数）：

| 子命令 | 干什么 |
|---|---|
| `launch --run-id` | 断言配置来源、复制 config 进隔离数据根、起真实服务、等 health、写 `state.json` 与 `evidence/config-source.json`/`launch.json` |
| `doctor --run-id` | 17 项只读体检，写 `evidence/doctor.json` |
| `cleanup --run-id` | 杀自己起的 PID、留证据、删隔离数据根 |
| `create --run-id --route ...` | Playwright 走「新建会话」，跳过澄清，打印 `session_id` |
| `wait --run-id --session ...` | 等某个 pending 待办或会话状态，写 `evidence/wait-*.json` |
| `pending --run-id --session ...` | 打印当前 pending 待办（kind/item_id/segment_index/asset_index/reason） |
| `review --run-id --session ... --kind ...` | 在真实审查卡上 approve 或 revise，前后截图/ARIA/JSON |
| `upload-asset --run-id --session ... --file` | multipart 上传真实文件到会话素材端点，打印 `asset_id` |
| `resolve --run-id --session ...` | 向人工待办提交生产决议载荷，存回执 |
| `start --run-id --session ...` | 对 created 会话起跑（或重试） |
| `reopen --run-id --session ... --segment N` | 换一段（`POST /segments/{index}/reopen`） |
| `artifact --run-id --session ... --name` | 抓产物正文与 sha256 到 evidence |
| `evidence --run-id --session ...` | 抓会话详情/待办/产物列表与盘面 `session-state.json`、`events.jsonl`、`manifest.json` |
| `shot --run-id --session ... [--tab]` | 保存任意会话页面截图、ARIA 快照与 JSON |

证据纪律：helper 只把令牌放进内存请求头（`X-Workbench-Token` 与 `wb_session` cookie），不写日志、不进 `state.json`、不进任何 evidence 文件；`config-source.json` 只记环境变量名（`api_key_env`）不记值。
