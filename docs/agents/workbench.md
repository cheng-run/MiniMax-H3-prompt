# 工作台会话与 Headless API（D2–D7）

> 入口：`python -m minimax_h3_prompt.api`（开发形态只绑 `127.0.0.1:8000`）；冻结形态见下文「冻结形态（EXE）」。
> spec #214 / #227 / #235 / #243 / #252，ADR 0032、0033、0034、0035、0036、0037；
> 本地鉴权见 #222 §4 与 ADR 0033。
> 这张表是导航与不变量，不是教程；实现细节以代码注释为准。
>
> **读取口径（retro 2026-12-10）**：本文约 50KB，按 `##` 节名定位后只读命中节。
> 首次接手先读「模块地图」「不变量」；动端点/契约再读「契约链」；改前端联调读「桩管线」。别为找一条术语整读全文。

## 模块地图

| 模块 | 职责 |
|---|---|
| `workbench_store.py` | 会话仓库：`workbench.v1` 快照、原子写、每会话线程锁、`mutate`、事件日志 `EventLog`、幂等登记表、产物登记 |
| `api/jobs.py` | `JobRunner`：每会话 asyncio 锁、`to_thread` 跑 LangGraph、节点边界取消、`active-job.json`、启动对账、阶段 1/2 执行 |
| `api/routes/sessions.py` | `/api/v1` 全部会话端点；**路由顺序即契约**：`{session_id:path}` 会吞斜杠，`/jobs`、`/events`、`/action-items` 必须注册在详情路由之前 |
| `api/routes/clarification.py` | `GET /api/v1/clarification-questions`：建会话**之前**按主题现生成起步澄清问题（#338）。路径独立于会话资源——提问发生在会话还没有标识的时候；上限缺省取 `pipeline.max_clarification_rounds`，`<= 0` 直接返回空表且不建模型，生成失败回 502 `clarification_generation_failed` |
| `api/routes/canvas.py` | `GET /api/v1/canvas-presets`：比例档表、会被问画布的家族、各生图模型的兜底画布与插件网格对齐（#364）。数据全部从 `generation` / `director.pack` 的常量现取，前端渲染选择器与算「实际执行尺寸」都只读这一份，不复制档表；只读、不建会话 |
| `api/routes/pipeline_nodes.py` | `GET /api/v1/pipeline-nodes`：进度节点清单——代码名、中文标签、所属模式、并行子项与条件跳过判据（#415 / spec #414 共享章）。唯一真源是 `node_manifest.build_node_manifest()`（链上/并行节点从 `graph.pipeline` 链常量现推、图外步取 `api.jobs` 节点常量、标签只住在 `_LABELS`），前端进度条只渲染这份清单，不再手抄标签表；只读、不建会话 |
| `api/routes/route_capabilities.py` | `GET /api/v1/route-capabilities`：路线能力表只读投影（#462 / spec #455 交付切片 3）。响应 `{"routes":[...]}` 为九行完整 `RouteCapability` 描述符（17 字段与描述符同形，含旧兼容 base L2VA 行及其 `selectable=false`）。唯一真源是 `route_capabilities.all_route_capabilities()`，端点只做投影、不另写规则；只读、不建会话、不落盘、不依赖请求状态 |
| `api/routes/settings.py` | `GET /api/v1/settings` 与 `PUT /api/v1/settings/{name}`：四份非密钥配置的原文读写、SHA-256 版本保护、排除字段回滚、覆盖前时间戳备份与原子写（#390 / ADR 0044）。白名单与路径解析从同一张 `_SETTINGS_SOURCES` 表派生；校验复用启动口径（`config.validate_agent_semantics` 与三份读取口），不在路由层另抄判据 |
| `api/routes/assets.py` | 上传素材的收、列与删除（`POST/GET/DELETE /sessions/{id}/assets`）；整只路由器在 `create_app` 里排在 `sessions` 之前，顺序不靠人记 |
| `api/routes/media.py` | 素材字节读取（`GET/HEAD /media/{asset_id:path}`）；同样排在 `sessions` 之前 |
| `api/media.py` | 单段 Range 解析、416 与字节流响应；素材与成片的 content 端点**共用这一份** |
| `diagnostics.py` | 诊断包组装（manifest/环境/脱敏配置/日志窗口/会话/文本产物）；纯文件与字典操作，不依赖 FastAPI |
| `api/routes/diagnostics.py` | `GET /api/v1/diagnostics/bundle`：唯一新增的 D5 端点，`application/zip` + `attachment`，不在鉴权豁免面上 |
| `logging_setup.py` | 服务进程日志：`logs/app-YYYYMMDD.log` 按日滚动、保留 N 天（`logging.retention_days`）、写入前按值脱敏 |
| `api/auth.py` | 本地访问控制：Host/Origin 白名单、每进程启动令牌、`LocalAccessMiddleware`（纯 ASGI，最外层） |
| `api/routes/auth.py` | `GET /api/v1/auth/token`：返回令牌并下发 `wb_session` Cookie |
| `api/app.py` | 工厂、lifespan（启动对账）、注入 `sessions_root` / `runtime_config` / `local_access` |
| `bootstrap.py` | 首次启动把内置配置模板复制进 `<数据根>/config/`（#238）；只由启动入口在 import `api.app` **之前**调用，已存在不覆盖，开发形态是空操作 |
| `paths.py` | 唯一路径解析口（#237）：只读资源（`_MEIPASS` / 仓库根）与可写数据（`data/` / 仓库根）分行；密钥文件按形态分流（冻结态 `%APPDATA%\MiniMax-H3-prompt\.env`，开发态仓库 `.env`，#238） |
| `api/problems.py` | RFC 9457 problem+json；所有错误都走这里（中间件用 `build_problem_response`） |
| `step_machine.py` | 状态/触发/闸门的单一声明；续跑起点；`resolve` 的 approve/revise 去向与 approve 按变体分叉（ref 走 `asset_loop`） |
| `session_store.py` | 快照文件读写、`atomic_write_text`、向导续接状态与 `RESUMABLE_STATUSES` |
| `api/fake_pipeline.py` | 确定性桩管线：固定阶段 1/2（含 ref 的资产图词与校对结论）、假读图与假段提示词/段判据/段视频造件，**只认环境变量 `MINIMAX_FAKE_PIPELINE`**（默认关、无 HTTP 入口），真实/桩互斥 |
| `segment_validation.py` | 段交接的两道判据：同步提交自检（段号/技术档，`segment_submission_problems`）与语义判据（尾帧描述 vs `end_hook`，`judge_end_hook`）；另有交回关键帧图的尺寸提示（`frame_canvas_warning_text`，#365，只提示不阻断）；读图与模型调用在 `api/jobs.py` |
| `ref_segments.py` | 多参分段：`prepare_ref_segmentation`（切点/闭包/重编号/段表/顺序卡/四列分镜表）、`RefSegmentJob.write_segment`（单段落盘 + 段级注入卡）、`is_single_segment_route`（≤ `MAX_SEG_S` 即「1 段」） |
| `segment_refs.py` | 段内参考素材子集：`compute_segment_scope` → `compute_asset_closure` → `demote_consistency_anchors`，结果随段只读回显 |
| `injection_card.py` | 注入卡渲染（整片 / 段级）：给人照抄的接线清单，只显示用量、不做容量拒绝 |
| `ref_capacity.py` | 多参容量外部契约 9/3/3/12；`asset_ledger.py` / `asset_loop.py` / `asset_proofread.py` 是 CLI 侧台账、循环与校对实现——工作台复用校对判据，不读 CLI 的 `asset-ledger.json` |
| `frontend/src/features/sessions/` | 工作台五分区：`SessionDetailView`（壳/SSE/运行控制）、`ReviewTab`（审查与修订）、`AssetsTab` + `FrameSubmissionCard` + `FrameSubmissionReceipt` + `DirectorStartImageCard` / `DirectorSegmentImageCard`（素材与帧/段首图提交；`FrameSubmissionReceipt` 把已决议 `frame_submission` 待办的 `reason` 常驻在审查分区——帧卡提交后即消失，尺寸提示需要提交后仍可见的落点，#368）、`SegmentsTab` + `SegmentCard` + `DirectorPromptBlock`（长片分段只读展示、`segment_video` 回交、按需词复制、ref 段内素材只读回显与「换一段」）、`ArtifactsTab`（产物查看/复制/下载/通用媒体播放） |
| `frontend/src/api/client.ts` | 生成契约的类型出口与唯一 API 门面：令牌注入、媒体/产物 URL、错误归一成 `ApiError` |
| `scripts/accept_d3.py` | 媒体与素材的真实验收驱动器（手动；真实照片上传 + 真实 `final.mp4` 的 Range 与字节核对，报告落 `output/accept-d3/`）；旧 `accept_d2/d4/d5/d6/accept_138` 已随 #443 退役 |
| `.cursor/skills/verify-workbench/SKILL.md` | 八条路线现行真实验收 skill（纪律 + helper 命令 + 八份 `features/` 配方），默认验收入口；旧脚本步骤不再当现行流程（#442） |

## 不变量（改这些之前先读）

- 事件类型是**十种闭合集合**；加字段可以，改语义不行。`seq` 会话内从 1 严格单调，只在会话锁内分配。
  **D4 之后仍然闭合**：帧提交复用 `action_item.created`，approve 按变体分叉也不新增类型。
- **新增人工待办 kind 必须同票接前端卡**：`SessionDetailView` 的 pending 判据 + 一个组件 + vitest。
  没有卡的 `awaiting_human` 在浏览器里是无入口的死端——后端验收全绿、用户却无处交东西。
  #261 的 `director_start_image` 就这样被复审抓回过一次；复审 Standards 轴按这条查。
  还要接 `frontend/src/features/sessions/progress.ts` 的「等待你操作」提示
  （`pendingActionHint`）：未知 kind 只会退化成一句通用文案，说清「哪一段、哪一步」的精确
  文案必须同票补上，否则细节静默丢失。
- **`stage_state` 不出 API**（D4）：阶段 1 的中间产物落成登记表里的产物，前端经 content 端点读正文；
  快照、待办载荷与错误体都不带 state 内部键。revise 重跑原地更新文件，产物清单是「显示哪些文件」的唯一事实。
- **产物分区不按变体判断**：登记表里有哪几件就显示哪几件（旧 T2VA 两件、帧链多两帧词、新主流逐镜词与 base I2VA 逐镜首帧词）；
  复制/下载都走 content 端点（下载是 `<a download>` + Cookie），媒体按 `kind` 通用渲染，
  不按文件名特判成片。**收尾分支（2026-12-18 现状，旧「阶段 2 成功即 `completed`，没有交付确认闸门」是旧链口径，ADR 0034 已追加注记）**：
  base 主流（T2VA/I2VA/FL2VA）两张主流卡终审 approve 即 `completed`（无阶段 2、无模型调用，靠盘上逐镜产物）；
  base ref 素材循环→注入卡→段循环→全部段 `passed` 自动拼 `final.mp4` 后 `completed`；
  导演台阶段 2 打包→段循环→全部段 `passed` 停 `director_delivery` 交付闸门，用户交成片与最终包才归档 `completed`。
  逐镜/逐段/根帧提示词的现行清单见 `docs/research/2026-12-18-工作台八条验收路线流程.md`。
- **澄清答案只在后端渲染**（#338）：创建请求收自由文本 `clarifications` 或结构化
  `clarification_pairs`（二选一，同给内容的回 422 `clarification_conflict`，空串与空表
  都算「没提供」）。问答对由 `clarification.render_clarification_block` 落成
  `Brief.clarifications`，与 CLI 逐字同形——前端不拼「1. Q → A」文本，同一个格式不许
  两处实现。提问发生在**建会话之前**：`Brief` 只有创建时那一处构造口。
- **先写事件、后写快照**；快照 `last_event_seq` 落后时按 `seq > last_event_seq` 重放，重放幂等。
- **SSE 新订阅补发两条**（#271）：先补 `seq > 游标` 的事件，再补游标之前最近一条
  `job.progress`。刷新后快照序号就是游标、节点只住在旧事件里，没有第二条就只剩
  「等待进度…」。补发的旧事件序号小于游标：客户端 `lastEventId` 只升不降（下限是快照游标），
  节点/stage 同样只认更新的进度；`resync` 路径（游标超出尾号）一条都不补。
- 每会话**单写入者**：任何「读 → 改 → 写」都走 `WorkbenchSessionStore.mutate`（锁在存储层，别在调用方自己拼）。
- **删除会话的锁内例外**（#389）：`WorkbenchSessionStore.delete_session` 在**同一把会话锁**内完成「重放补齐状态 → 判 running → 删整目录」，与 `advance` 写 running 互斥。删目录后**不摘锁条目**——同一受保护资源的锁对象必须稳定；持锁时 pop 会让排队者继续等旧锁、新调用者拿到新锁同时进临界区。字典按会话标识缓存，增长以会话数为界，不回收。
- `session_id` = `sessions_root` 下的相对路径；`_resolve` 拒绝绝对路径、`..` 与根外路径。
- legacy（`wizard_session.v1` 或无 `session_id`）只读：可列/可查/可列产物，起 job 回 409 `session_legacy`。
- 取消是协作式：只在节点边界生效，job 记 `cancelled_at_node`；**不要承诺立即停止**。
- 启动对账只把 `running` 收成 `interrupted`，**不自动续跑**。
- 阶段 2 中断后再 `advance`：按盘上事实续跑阶段 2（`_resume_step`），不回人工闸门。
  **2026-12-18 现状**：阶段 1 审查卡按路线分流——base 主流三档与导演台四模式走两张主流卡
  （`mainstream_shot_review` → `mainstream_prompt_review`）；**ref 现行走 `stage1_review` 一张卡**
  （`_finish_succeeded` 在 `_mainstream_checkpoint_kind` 返回 `None` 时回退挂出，**不是旧会话残留**）。
  base 主流终审即终态（无阶段 2）；ref 的现行顺序是 `stage1_review` → 素材循环 → 补交口 →
  注入卡 → 段循环；导演台终审后进阶段 2 规划与写段（r2v 先过素材循环再规划打包），
  i2v/fl2v 再按开场首帧卡等人工待办推进。
- **长片的段状态住快照**（`session.segments`，D6 §10）：段号、状态、提示词产物 id 与已交
  视频素材 id 都是快照字段，**每次段落定（通过/被拒/重建待办）立刻落盘**；事件重放不补它。
  重启后从第一条未通过的段继续——已通过段不重跑、不重收视频，`validating` 重跑校验
  （素材不重交），`pending` 重起写词 job，`waiting_video` 的待办本就在快照里、
  重启后重新呈现（不新建）。
- 工作台**不读也不写** CLI 的段产出账 `segments/shot-ledger.jsonl`（D6-AC12）：同一会话
  目录曾被 CLI 跑过时，进度只以工作台自己的段状态为准。
- **全部段通过后的收尾按路线分流（2026-12-18 现状）**：
  - **base 主流不走段循环、无阶段 2**：`_needs_segment_loop` 对 `is_mainstream_brief` 返回 False
    （`api/jobs.py`）；旧「>10 秒分段、阶段 2 产 `video-prompt.md`、裁第 2..N 段首帧/桥接帧」是已删旧链
    （#435 统一阶段 1 链）的产物，只对旧会话仍可见。
  - **ref** 全部段通过后自动 `assemble_film` 拼 `final.mp4` → `completed`（无交付闸门）；
    缺段则 `failed`，`assemble_film` 的 reason（已点名第几段）原样进 `job.failed` 的 `detail`，
    补齐后 `advance` 续拼，已通过段不重收。拼接口径是 `STREAM_COPY_FIRST`（多参段彼此独立，
    裁首帧只会吃掉用户交的帧）。
  - **导演台**不自动拼片：全部段 `passed` 后停 `director_delivery`（见「导演台交付」）。
- 产物 content **按登记表的形态分支**（#225）：`_FIXED_ARTIFACT_SPECS` 里的固定名分
  两态——**文本**（`video-prompt.md`（**2026-12-18 现状：已退役，仅旧会话还有**） / `script.md` / `shot-table.md` / 两个帧提示词（base FL2VA 与导演台的整片根词） /
  两份摘要 / `injection-card.md` / `segments/order-card.md` /
  `segments/ref-shot-table.md`，D4 §7 / D7 §9 / §11；加交付的成片记录
  `director/final-film.json`，D8 §12），共用纯文本 + 1 MiB 上限（超出 413）；**媒体**
  ——成片 `final.mp4`（`video/mp4`）、导演台初始包 `director/initial.mmxpack.zip` 与
  最终包 `director/final.mmxpack.zip`（`application/zip`，即 `archive` 形态）。媒体
  都给字节 + 单段 Range，文本与媒体**共用同一个 content 端点**、都答 `HEAD`（同头、
  无体）：「按什么形态读」只看登记表里的 media_type，端点不分叉。另有**模式**条目：
  现行逐镜词 `shots/shot-NN.md`（base 主流三档）与逐镜首帧词 `shots/firstframe-NN.md`（仅 base I2VA）、
  导演台 `director/segment-NN.md`、`director/firstframe-NN.md`、`director/tailframe-NN.md`；
  旧链/ref：`segments/shot-NN.md`（旧 base 长片）与 `segments/segment-NN.md`（ref）→ kind `segment_prompt`、
  `assets/picture-NN.md` → kind `asset_prompt`、`segments/injection-card-NN.md` → kind
  `segment_injection_card`（D6 §7 / D7 §7 / D7 §9 / D7 §10），以及导演台逐段简报；
  桥接帧 `segments/bridge_frames/shot-NN-start.png` → kind `bridge_frame`、
  `image/png`（#277）同样是模式条目（每段一张）——**2026-12-18 现状：仅旧 base 长片链/旧会话有**，
  现行 base 主流不进段循环；并且是模式条目里**唯一带 media_type
  的一种**——其余模式条目都是纯文本。
  桥接帧与段级注入卡同组（`artifactKinds.ts` 的 `SEGMENT_LOCAL_KINDS`）：**只住分段分区、
  不进产物分区**——同一张图若在两个分区各出现一次，就有了两个来源。
  「算不算产物」「按什么形态读」「清单从哪来」三个判断只有一个入口
  `workbench_store.artifact_spec`，端点与清单都不抄第二份白名单。
- **注入卡是只读产物、绝不进模型载荷**（D7 §9 / #257）：整片卡 `injection-card.md`
  （kind `injection_card`）在素材循环全部定稿之后、阶段 2 开始之前由
  `JobRunner._write_film_injection_card` 自动产出（入口只有 `_execute_stage2` 一处，
  不单独占 step；写失败即 job 失败）。段级卡走唯一入口
  `JobRunner._write_segment_injection_card`（接线在 #258），落 `segments/injection-card-NN.md`
  → kind `segment_injection_card`，在分段分区与段词同屏；没有该文件就没有卡块。
  卡面只显示用量、不做容量拒绝（闸门仍只有 §8 的两处）；页面没有编辑入口，重跑直接重算。
- **媒体读取**（#225 / D3-3）：`GET` 与 `HEAD` 分开注册——HEAD 的**成功**响应在契约里
  不声明响应体（错误响应两条路径同形，都是 problem+json）；
  固定带 `Accept-Ranges: bytes`、`ETag`、`Last-Modified`、`Content-Length`、`Content-Type`
  与 `Content-Disposition: inline; filename*=UTF-8''…`。Range 只支持**单段**
  （`a-b` / `a-` / `-n`）：越界、语法非法、多段一律 416 problem+json，并带
  `Content-Range: bytes */<len>`；`Range` 的单位不是 `bytes` 时按 RFC 忽略、回整份。
  素材标识只认 `<会话标识>/<16 位内容哈希>`（无扩展名，见 §5.4），扩展名是落盘形态。
  成片的 `ETag` 取 `mtime_ns-大小`：为一次请求去哈希几百 MiB 不值（素材侧才是内容哈希）。
- **上传素材**（D3-2）是 `<会话目录>/assets/<sha256 前 16 位>.<嗅探扩展名>` 加一份
  `.json` 边车（显示名、类型、字节、首次创建时间），清单靠目录现扫 + 命名规则——
  `.tmp-*` 不是素材，列表看不见，只在启动时删；同内容不写第二份。上传**不改会话
  状态、不发事件**，残片由启动清理收拾（`store.cleanup_assets`）。
- **参考素材台账**（D7-2 / #255；D7 修订 #279）住 `SessionState.asset_ledger`（会话文件是
  唯一真源，ADR 0032），不另写 `asset-ledger.json`：`name / kind / number / asset_id /
  sha256 / round / status / source / image_model`。
  - **生图档位**（`image_model`，#292）只在**派生行**上：值是档位键（`qwen` / `moss` /
    `z_image`），源自阶段 1 条目上的同名判定（`image_routing` 是唯一事实源）。它和 state
    条目上是同名**不同层**的字段——条目上存 `{model, source, keyword, evidence}` 对象，
    台账行上只存键；别把台账行交给 `model_of`。显示名不在台账里存第二份：详情响应按
    `image_config.IMAGE_MODEL_LABELS` 现渲染成 `RefOut.image_model_label`，卡片与素材
    分区都读这一个字段。没有这个键的旧行（含早期版本遗留的 r2v 行）**回落到阶段 1 条目**
    （同一份 `generation.asset_image_models`）：验收现场整批旧会话的台账行都缺这个字段，
    只读台账会让 12 件全显示「未知」（#294）。两处都没有记录才读成「未知」，不编造一档。
  - **三档/四档**（`image_model_label`）在卡片上显示为「生图档：<显示名>」。想在工作台
    **界面**上看到某个非默认档（如 `krea2`「Krea 2 Turbo」）的卡片，需要一条该档的台账
    样本——**旧会话里通常没有**（2026-12-01 #374 实测：28 个旧会话判定全落在 `moss`/`qwen`，
    0 条 krea2），得走真实生成产新会话（要 LLM 出词，属真实生成范围）。**只验呈现**、
    不跑生成时，直接调 `workbench_store._ref_out(entry)` 两条分支（台账带键 / 旧行靠
    `fallback_model` 回落）看 `image_model_label` 即可，这是卡片读的同一个渲染口。
    四档是否都注册了看 `GET /api/v1/canvas-presets` 的 `fallback_canvases`（各档兜底画布，
    数据现取 `generation` 常量，含 `krea2` 即说明第四档已接）。
  - **四态**（`status`）：`pending`（已派生、还没交图，**没有正本**）/ `registered`
    （交回了、还没校对过）/ `passed`（定稿）/ `abandoned`（显式放弃，永远没有图）。
    四选里的前两选（改词再掷、原词再掷）退回 `pending`，后两选（按图改文案、保留原描述）
    与校对通过转 `passed`；读图不可用也转 `passed` 并附注原因。恢复与改词不改台账状态。
  - **派生与对账是同一处**：阶段 1 收尾的写入里按资产图词落齐 N 行（`derived_asset_rows`
    → `merge_derived_rows`），清单与词缺件、多件、改名都硬失败并点名（仍是
    `AssetPromptMissing`）。**阶段 1 每次成功收尾都重新派生**（修订重跑会换掉清单，
    不重派生会让台账停在旧集合上）；「按标记补齐」那一档（续跑 / 恢复 / 重进页面）
    仍是幂等的，标记本身只回答「本片清单算不算数」。
  - **「资产清单已派生」是会话顶层字段**（`SessionState.asset_manifest_derived`）：
    空台账 + 未派生 ＝ 阶段 1 没走完；空台账 + 已派生 ＝ 本片确实没有素材。两者不是
    一回事，混成一个状态会让一次漏落盘静默跳过整条素材循环。
  - 同一上传端点的两种用法只差一个判据：**带语义名 = 登记参考素材**——会话内唯一、
    类型由嗅探定、同类编号从 1 起、容量按台账同步判 9 图 / 3 视频 / 3 音频 / 12 文件
    （422 `ref_capacity_exceeded`）；**不带语义名 = 普通素材**——ref 与 base 一致，
    不记账、不编号、不占容量、不受登记锁（它就是素材图与段视频回交的通道）。
    base 会话带语义名 → 422 `asset_name_invalid`（没有台账可登记）。
  - **登记锁是位置锁，不是时间锁**（#279 / #282 / #284）：起跑后带语义名的 **Picture**
    一律 409 `asset_locked`，文案指向**素材待办卡**（交图只能走那条路：它会置校对键并
    触发读图校对，从这里进来的图没人校过）；**Video / Audio** 只在补交待办未落定时
    放行，循环中与落定后都拒。不带语义名的普通上传不受影响。撤销仍是**时间锁**：
    起跑后不许删行（`DELETE /sessions/{id}/assets/{asset_id}`，台账外 → 404
    `asset_not_found`，base 调用 → 409 `route_mismatch`）——删行会与阶段 1 写下的清单
    对不上。详情里的 `brief.refs` 就是台账摘要（含 `status` 与 `source`）。
  - **换一张图**：`POST /sessions/{id}/assets/{asset_id}/reopen` 把一件已定稿的 ref 素材
    退回 `pending` 并重挂同件号 `asset_image` 待办。三道判据——只对 ref、只在素材循环
    没走完时、只对 `passed` 行（`abandoned` / 未定稿 → 409 `asset_not_reopenable`，
    路线或时机不对 → 409 `asset_reopen_unsupported`）；会话有任务在跑时 409
    `session_busy`。重开不改写词、保留轮次。

## 素材循环（D7-3，ADR 见 D7 的「ref 多参进工作台」）

`ref` 在阶段 1 与阶段 2 之间多两档阶段标签：`asset_loop`（逐件交图/校对）与
`asset_extra`（循环走完后的补交口）。两者都是阶段标签，不是会话状态。

| 步骤 | 类型 | 阶段标签 | 产物/状态 |
|---|---|---|---|
| 阶段 1 | job | `stage1` | `script.md` / `shot-table.md`；审查待办 `stage1_review`；**同一次收尾写入派生台账 N 行**（`pending` / `derived`），并置会话「资产清单已派生」 |
| 第 N 件出词 | job `asset_loop` | `asset_loop` | `assets/picture-NN.md`（kind `asset_prompt`）；挂 `asset_image` 待办 |
| 第 N 件交图 | 待办 `asset_image` | — | 载荷 `asset_id`；会话 `awaiting_human` |
| 第 N 件放弃 | 待办 `asset_image` | — | `decision=abandon_asset`（不带 `asset_id`）：该行转 `abandoned`，不落图 |
| 第 N 件校对 | job `asset_loop` | `asset_loop` | 读图（`describe_image`）对照这一件的词；**只有偏差**决定通过（补漏不阻断）：无偏差转 `passed`，有偏差回 `pending` 并重开同件卡。卡片带人读报告 `reason`、结构化清单 `proofread` 与并列字段 `vision_model`（#292） |
| 第 N 件改词再掷 | job `asset_reword` | `asset_loop` | `decision=reword_reroll`（默认）：按结构化偏差做加法改写，锁死条目缺失即不落盘；成功落 `assets/picture-NN.md` 与一行资产轮次账。台账仍 `pending`，重开同件卡 |
| 第 N 件原词再掷 | job `asset_loop` | `asset_loop` | `decision=reroll`：词与描述都不动，台账退回 `pending`；作业按 `round>0` 只重开同件卡，不重出初稿 |
| 第 N 件按图改文案 | job `asset_loop`（末件接 `advance`） | `asset_loop` | `decision=accept_image_facts`：偏差定点替换＋补漏并入**素材画面事实**，生图词逐字不动，台账转 `passed`；接着出下一件的词（或补交口／阶段 2） |
| 第 N 件保留原描述 | job `asset_loop`（末件接 `advance`） | `asset_loop` | `decision=keep_description`：偏差一处不动、只并入补漏，台账转 `passed`；接着出下一件的词（或补交口／阶段 2） |
| 第 N 件恢复原文 | job `asset_restore` | `asset_loop` | `decision=restore_prompt`：阶段 1 原文覆盖写回，diff 进任务详情；台账与轮次账都不动 |
| 补交口 | 待办 `asset_extra` | `asset_extra` | 循环结束后、阶段 2 之前：`submit_extras`（载荷 `asset_id`）或 `no_extras`（「没有，就这样」） |
| 阶段 2 | job | `stage2` | 补交口落定后自动接上（注入卡是 #257） |

- **ref 通过审查不直接进阶段 2**：`resolve` 的 approve 分支按 `brief.is_ref` 分叉，
  `_resume_step` 在「阶段 1 已 approve」与「阶段 2」之间插入 `asset_loop`，循环走完
  再插一档 `asset_extra`；base 一字不变。
- **素材集合是产出，不是输入**（#279；导演台 r2v 2026-12-17 同口径）：起跑前不收图，
  件数 / 语义名 / 编号都来自阶段 1 的资产图词；零资产合法（派生 0 行、循环空转、直接到补交口）。
- **严格串行、一次一件**：当前件＝台账里**第一条既未定稿也未放弃的 Picture**
  （`unsettled_picture_entries`，与推进度同一份；位置锁也用它判「循环走完没有」）；
  每件同时最多一个未决
  `asset_image`。已放弃的行被跳过——否则放弃一件会把循环永远停在那件上。
- **校对不通过是裁决，不是闸门**（ADR 0040）：`asset_image` 卡按件给一次四选——
  `reword_reroll`（默认）／`reroll`／`accept_image_facts`／`keep_description`；前两选
  退回 `pending` 并重开同件卡，后两选转 `passed` 并接下一件（或补交口／阶段 2）。四条
  都不带图，同一张卡一次只认一个动作。**校对作业不再改写生图词**：词是指令、图是既成
  事实；读图结论只产出人读报告与结构化清单。四选与恢复都落在既有
  `action_item.resolved` 上，重开卡仍用 `action_item.created`，事件类型保持十种闭合。
  工作台默认与 CLI **有意不同**（CLI 默认「按图改文案」），别把 CLI 的默认搬过来。
- **放弃是独立出口，不属于四选**（#279 / #282）：`abandon_asset` 把该行标 `abandoned`、
  不落图、不进注入卡与段内子集，并在待办 `reason` 与事件里点名后果（分镜表与段词里的
  指称变成无图指称）；**不自动改写已定稿的文本**。台账只记轮次与状态，历史不靠多份文件。
- **改词是加法改写，落痕在轮次账**（#288）：`reword_reroll` 起 `asset_reword` 作业，
  按卡片上的结构化偏差清单（`ActionItemOut.proofread`）改写，**不从 `reason` 反解析**；
  产出必须逐字包含**锁死清单**每一条，任一条缺失即整次不落盘、卡片挂「模型想删掉 X」
  待裁项。成功才写 `assets/picture-NN.md` 并追加一行 `asset-rounds.jsonl`
  （`trigger=regen_ai_reword`，改前改后全文）。失败/取消不落成会话 `failed`，
  词保持原样、卡片重开写明原因。
- **补漏只在定稿那一刻并入、按观察去重**（#289）：`accept_image_facts` 在素材画面事实里
  做定点替换（`merge_asset_description`；失锚/多处命中不猜，列入「没有落笔」），
  `keep_description` 只并补漏；两者都不碰生图词。校对通过（无偏差）同样在收尾时并入。
  重掷中途的图不并入——那些细节还没定下来。去重判据是观察文本逐字已在描述里；
  条数不设上限，补漏永不阻断。
- **恢复阶段 1 原文只修无账差异**（#291）：详情读取现算 `asset_restore_candidate`——
  这一件未定稿＋盘上词与阶段 1 原文不一致＋轮次账里没有这一件的记录，三条同时成立才给
  `ActionItemOut.restore_available` 与 `restore_diff`；`restore_prompt` 起
  `asset_restore` 作业，覆盖写回并打印 diff，台账状态与轮次账都不动。有账＝合法改写，
  不出现这个动作；作业按盘复算同一份判据，不满足就一个字节都不写。
- **读图不可用照常定稿**（#290）：视觉客户端不可用、`describe_image` 抛错、结论解析失败
  三种形态都转 `passed`，卡片与任务详情写「校对未完成：环节——原因」；不重试、不挂新卡、
  不改写、不写轮次账。`vision_model` 能读到配置时照常带上。
- **交图标识住台账条目**（`proofread_asset_id`）：崩在「已交图、未校对」之间时，
  恢复跑校对而不是要求重交；判过即清。
- **补交口是阻塞决定点**（#279 / #284）：循环走完后、阶段 2 之前挂 `asset_extra`
  待办。视频/音频走既有上传端点但**必须带用户起的语义名**（设计师只给 Picture 命名），
  编号按 kind 分桶（`<Video N>` / `<Audio N>`，不占 Picture 号段）；两种答案都要能
  点下去——`submit_extras`（载荷 `asset_id`，指认最后交的那一件）与 `no_extras`
  （「没有，就这样」）。未落定时 `_resume_step` 停在 `asset_extra`（不是复用的 `asset_loop`：进度条要能看出
  循环已走完），进不了阶段 2；
  落定后容量按当时台账现算，注入卡与段内子集以这份快照为准，此后不再接受增补。
- **注入卡只取已定稿**：`_write_film_injection_card` 只收 `passed` 的 Picture 行
  （被放弃或还没交的图写进去，抄下来就是一个填不上的槽）；视频/音频原样保留。
- **资产图词按语义名取**（`generation.asset_prompt_for` → 阶段 1 的
  `asset_prompts_for`）：名字对不上是硬失败（`AssetPromptMissing`），不拿相邻件的词顶替。
  派生的清单与词在同一处对账，缺件 / 多件 / 改名都当场点名。
- **台账 → 管线的 brief.refs 只有一处**（`JobRunner._ref_brief`）：工作台的参考素材不在
  brief 文件里，阶段 2 与修订重跑交给管线的 `brief.refs` 都由台账现造（只收 Picture、
  且**只收已定稿**，`path` 留空）。阶段 1 **不注入 refs**（派生已经取代了「用户登记为
  准」那一支；ref 与导演台 r2v 同口径都派生，不再有例外）。漏接一处，
  分镜表 Subject 标签与资产图提示词命名就与台账语义名脱钩。派生出来的 refs **不写回
  会话文件**（台账是唯一真源）；base 会话原样返回。
- 桩管线**覆盖到 ref 素材循环**（#259 / #279；导演台 r2v 同口径派生）：`MINIMAX_FAKE_PIPELINE=1` 下阶段 1 用
  `MINIMAX_FAKE_ASSET_COUNT`（默认 2、0 合法）按编号造 `桩素材N` 与资产图词，
  `MINIMAX_FAKE_ASSET_DROP` 让出词节点故意漏件（清单还在、词里没有 → 对账硬失败）；
  校对 job 伪造结论（不调 `describe_image`、不建模型）——第 1 件的第一轮固定不通过、
  其余通过（判据是台账轮次，重跑不换结论）。桩只换「谁写/谁判」，产物落盘、台账转移
  与待办重开都走真实那一份代码。开关关掉时没有任何一条路径会伪造结论：出词走
  `asset_prompt_for`，名字对不上就硬失败。

## 长片分段陪跑（D6，ADR 0036）——旧链历史

> **2026-12-18 现状**：D6 描述的「base 长片 >10 秒进分段循环、阶段 2 产 `video-prompt.md` +
> 摘要、`segments/shot-NN.md`、剥尾帧桥接帧、自动拼片」是 **#435 统一阶段 1 链已删旧链**的
> 行为，只对旧会话盘面与历史报告成立。**base 主流三档（T2VA/I2VA/FL2VA）现行没有阶段 2、
> 不进段循环**（`JobRunner._needs_segment_loop` 对 `is_mainstream_brief` 返回 False，
> `api/jobs.py`）：阶段 1 终审即终态，逐镜词 `shots/shot-NN.md`（与 base I2VA 逐镜首帧词
> `shots/firstframe-NN.md`）就是最终产物。现行分段只属于 **ref 段循环**（下节）与
> **导演台段循环**（再下节）；旧 D6 验收器与 `output/accept-d6/` 只作历史现场，
> 不作现行验收配方（现行八条路线见 `.cursor/skills/verify-workbench/` 与
> `docs/research/2026-12-18-工作台八条验收路线流程.md`）。旧链细节不再作为现行判据复述。

**段循环共用不变量（ref / 导演台）**：`segmenting` 是阶段标签、不是会话状态（等用户交视频仍是
`awaiting_human`）；`segment_video` 是人工待办，resolve 只收 `video_asset_id`，与
`decision`/`frames` 错配 422 `segment_video_invalid`；`session.segments[]` 的
`status`（`pending`/`waiting_video`/`validating`/`passed`）/`prompt_artifact_id`/
`video_asset_id` 每段落定立刻落盘，重启从第一条未通过段继续；不读也不写 CLI 的
`segments/shot-ledger.jsonl`；7–10 秒档不在 `H3_TIER_FRAMES` 实测表只报
`segment_video_duration_unknown_tier` warning，不阻断。

## ref 段循环（D7-5，#258）

分段门槛是**路线属性**（spec §5.4）：`ref` 一律进段循环，`duration` 超过单次生成上限
（`ref_segments.is_single_segment_route`，从 `MAX_SEG_S` 派生、不写字面 15）才真拆段；
≤ 上限的会话就是「1 段」直出——页面显示 1 段，走同一套段循环（待办、双闸门、拼接），
不是长片。`JobRunner._needs_segment_loop` 的判据（`api/jobs.py`）：
`brief.is_director` → False；`is_mainstream_brief(brief)` → False；否则
`brief.is_ref or step_machine.is_long_form(brief.duration)`（后一支只兜旧会话）。

| 步骤 | 现行口径（2026-12-18） |
|---|---|
| 分段规划 | `_plan_ref_segments` 走 `prepare_ref_segmentation`（切点/闭包/重编号），`segments/plan.json` 落盘但**不是产物**（已由 `SegmentOut` 表达）；`segments/order-card.md`（kind `concat_order_card`，段序唯一依据）与 `segments/ref-shot-table.md`（kind `ref_shot_table`，四列分镜表）登记进产物表 |
| 写段 | `_write_ref_segment` 从盘上 `plan.json` + `_ref_material_text` 现场拼（`load_ref_segments_for_resume` 只保留旧会话兼容读；`video-prompt.md` 现行已无生产者），**不重新规划**——段边界一变，已通过段就对不上了；段词落 `segments/segment-NN.md`（kind `segment_prompt`） |
| 段校验 | **不建桥接帧、不剥尾帧、不调 `describe_image`、不判 `end_hook`**（ADR 0011）：段尾语义在写段时由段内注记判；提交时只确认技术档（resolve 已判）与段词仍在 |
| 换一段 | `POST /sessions/{id}/segments/{index}/reopen`：**空 feedback** 时 ref 上 `passed → waiting_video`、清 `video_asset_id`、重建同段 `segment_video` 待办，**只换视频，段词与段内子集不动**；**带 feedback**（#425）走 `JOB_KIND_REF_REWRITE`（`_execute_ref_rewrite`），只换段词 `detailed_description`、`assert_ref_rewrite_preserved` 校验其余节逐字保留，成功后才作废本段并清视频（失败保持 `passed`）。导演台同一端点走**级联**（见下节）。未通过 → 409 `segment_not_passed`；base 主流 → 409 `segment_resubmit_unsupported`；段号不存在 → 404 `segment_not_found` |

- **段内参考素材只读**（spec §10）：`SegmentOut.assets` 回显规划期算好的子集（段内重编号
  Picture 号 + 语义名 + 整片原号）；链条是分镜表标签 → 闭包 → 撤一致性锚 → 从 1 重编号。
  没有任何手改入口——逐段手填等于把闭包算法搬到前端。

## 导演台段循环（D8-4，#264 / #428 / #430，2026-12-18 现状）

导演台与前两条路线不同：**阶段 1 终审通过后先进阶段 2（图外线程体）做规划与写词，再按
待办闸门推进，打包后进入段循环**；复用段状态四态与 `segment_video` 待办（不新造第二套）。
判据全部读盘：`director/plan.json`、`director/firstframe-NN.md`、`director/tailframe-NN.md`
与段首图 sidecar。

| 阶段 | 类型 | 产物/状态 |
|---|---|---|
| 阶段 2 规划 + 写词 | job `mainstream_continue` 的导演台分支 | `director/plan.json`（非产物）；先写第 1 段词`director/segment-NN.md`；i2v/fl2v 为 `index>1` 的对应段型批量产 `director/firstframe-NN.md`（按盘跳过已有）；有首帧槽段须该词获批后才写运动词；打包前置双门未齐则停待办 |
| 开场首帧闸 | 待办 `director_start_image`（仅 i2v/fl2v；t2v/r2v 无此闸） | `_finish_mainstream_continue` 在终审通过后查 `opening_start_still_missing`；缺 `director/assets/01/start.*` 即挂卡停 `awaiting_human`。resolve：`decision=submit_start_image` + 必填 `start_asset_id`（fl2v 可带 `end_asset_id` 全片尾帧），**拒 `revisions`**；画幅超差 409 `aspect_mismatch_unconfirmed`（可用 `confirm_aspect_mismatch` 确认）。`advance`/段循环入口另由 `_ensure_director_start_image` 复核，缺图 409 `StartImageRequired`；打包侧 `_require_start_still` 硬拒。**不是阶段 1 起跑门槛** |
| 切镜段首帧词审批 | 待办 `director_firstframe_review`（可同时多条） | 词审批关口：approve 不调模型、挂本段 `director_segment_image`（并满足运动词起点门）；revise 只收 `layer=frame` 的意见，`_run_director_firstframe_redo` 重出**本段**词后重挂同卡；不级联、不删已交图、不重写段词 |
| 交段首图 | 待办 `director_segment_image` | 载荷 `asset_id` + `decision=submit_segment_image`；落 `director/assets/NN/start.*` 并记首帧词 sidecar |
| 打包 | job `pack` | zip 与逐段简报齐了才通过；缺件回 `packing` 补 |
| 尾帧词审批 | 待办 `director_tailframe_review`（仅 fl2v 有尾帧槽的段；**前端有卡**：`DirectorTailframeReviewCard.vue` / `section[data-director-tailframe-review]`，五张审查卡之一） | 尾帧词 `director/tailframe-NN.md`（kind `director_tailframe_prompt`）；approve＝挂本段 `segment_video`；revise 只收 `layer=frame`，`_execute_director_tailframe_redo` 重出后重挂同卡。`ending` 段若已有作者给的全片尾帧则不写尾帧词 |
| 段视频回交 | 待办 `segment_video` | **同步** `cache.actual_frames` + `companion.judge_video_evidence`；读不出 422 `video_unreadable`，判不过 422 `frame_mismatch`；有尾帧槽的段须先过尾帧词审批 |
| 慢收尾 | job `segment` | `ledger.log_director_output` 追加 `event=output`；段转 `passed`，接下一段 / 全部通过后挂 `director_delivery` |

- **按需词与槽位**（`director/frames.py`）：i2v 只有 `index>1` 的 `hard_cut` 需首帧词；
  fl2v 只有 `index>1` 且 `give_images_for` 含 `IMAGE_FIRST` 的 `camera_cut` 段需首帧词
  ；`opening`/`continue`/`camera_same`/`ending` 没有首帧词。尾帧词只给有尾帧槽段
  （`camera_cut`/`camera_same`/`ending`），由段循环轮到该段时写。整片根 `first-frame-prompt.md`
  /`last-frame-prompt.md` 属于阶段 2 的整包入口，不是逐段按需词。
- 尾帧词的起点画面：切镜段用**自己的**首帧图；引导段用上一段通过行的 `end_image`，
  没有才取上一段成片视频末帧（`cache.export_last_frame`）——不拿段缓存当参考。
- 判帧**只有一份判据**（companion）：合并导出（前 N 段/整片）与单段导出都认；有引导段
  允许少 ≤ `DIRECTOR_FRAME_TOLERANCE`，无引导段必须等于声明帧。
- 被拒的段回到 `waiting_video`、同一待办保持，**绝不落 passed**。
- **容量在规划期硬失败**（spec §8）：每段产品硬上限 4 张（#448，共用 `material_rules.py` 的
  `SEGMENT_PICTURE_HARD_LIMIT = 4`；超限按「人物＞场景＞道具」先舍道具，人物/场景仍超限才报错并
  点名），官方单次请求 9 图 / 3 视频 / 3 音频 / 总文件 12 仍是外部容量契约
  （`ref_segments._check_segment_capacity`；工作台把 `SessionState.asset_ledger` 当另一个台账来源
  传进去，9/3/3/12 的判据只有一份）。
- **路线错配 409**（spec §13）：ref 会话带 `frames` 或 `frame_submission` →
  `route_mismatch`（ref 不走帧链，ADR 0011）。
- **r2v 零素材起跑**（`96981ed`）：r2v 没有开场首帧待办，也不要求先上传参考素材；规划走台账
  派生路径，段循环与 t2v 同形；`DIRECTOR_ASSET_MODES=("r2v",)` 才走素材台账。
- **base 主流不进此段循环**：`_needs_segment_loop` 对 `is_mainstream_brief` 返回 False；
  桥接帧/尾帧剥取/`end_hook` 只属于旧链与旧会话盘面。

### i2v 多段 / fl2v 有槽段的先图后词（#386 / ADR 0043；#428 / #430 双门）

i2v 规划出 N≥2 段时，第 2..N 段是 `hard_cut`、各自需要一张起点图；**第 1 段之外
的段词要等各自的图交回并读图后才写**（单段 N=1 走原阶段 2 路径）。fl2v 的有首帧槽段同样
要先过“首帧词审批 + 交图”两道门，尾帧槽段的尾帧词审批发生在段循环里。

| 步骤 | 类型 | 产物/状态 |
|---|---|---|
| 批量段首帧词 | 阶段 2 的 advance job（节点 `director_firstframe_batch`） | 阶段 2 只写第 1 段后一次为 2..N（i2v `hard_cut`；fl2v `camera_cut` 且 index>1）产 `director/firstframe-NN.md`（已有跳过，不重付）；任一段失败整批报错并点名段号 |
| 审批段首帧词 | 待办 `director_firstframe_review`（**可能同时挂多条**） | approve＝挂本段 `director_segment_image`，不调模型；revise＝只收 `layer=frame` 的意见，专用作业 `director_firstframe` 重出**本段**词后重开同一段审批 |
| 交段图 | 待办 `director_segment_image` | 打包前允许任意待交段交图；图落 `director/assets/NN/start.*` 并把复制后的路径记进本段首帧词 sidecar |
| 读图 + 写有槽段词 | job `advance`（续跑回阶段 2） | 全部段图齐了才写第 2..N 段词（`segment_start_descriptions` 缺项在组装口点名 `ValueError`）；fl2v 还要等该段首帧词获批，随后打包 |

- **重跑只作废本段**：i2v 走 `cascade.affected_segments(..., follow_downstream=False)`，
  第 k+1..N 段的通过行与缓存原样保留；fl2v 仍按原级联口径（第 N..末段）。
  前端段卡的「正在准备」文案按 `brief.director_mode` 区分，两处必须同口径。
- 审批与交图都**不级联**：revise 只重写第 k 段的 `firstframe-NN.md` 并重开**本段**的
  审批卡，别的段一律不动。它**不删**已交的段图（`assets/NN/start.*`）、也**不重写**
  已落盘的段词——要换图请在本段图待办里重新交图，要换词就在审批卡里再审一次。

### 导演台改词入口（2026-12-18 现状，详见研究文档 Q4）

- **段首帧词 `director/firstframe-NN.md`**：只对存在该词的段（i2v `index>1 hard_cut` / fl2v
  `index>1 camera_cut`）在 `director_firstframe_review` 卡上提 `layer=frame` 意见 revise；
  approve 不重写，revise 只重出本段词并重挂同卡，不级联。
- **段尾帧词 `director/tailframe-NN.md`**：同上，`director_tailframe_review` 界面卡
  （`DirectorTailframeReviewCard.vue`，与段首帧词卡同形；`wb_verify.py review` 已覆盖五张
  现行审查卡）上提 `layer=frame` 意见重出并重挂；不级联。直接走生产 API `resolve` 时须显式
  `--layer 只改画面`（默认「剧情分镜」会被拒）。
- **段运动词 `director/segment-NN.md`**：无独立改词卡；只对已通过段
  `POST /sessions/{id}/segments/{index}/reopen`（非 passed 409 `SegmentNotPassed`；base 409
  `segment_resubmit_unsupported`）：**空 feedback** → 级联重跑（i2v 只废本段，fl2v/r2v 第 N..末）；
  **带 feedback** → `JOB_KIND_DIRECTOR_REWRITE`（`_run_director_rewrite`）改词、强制重打导演包，
  成功后才作废通过行/删缓存/记 rewrite 账，失败回滚保持 passed。前端已通过段 `SegmentCard`
  有「换一段」+ feedback 输入。
- **整片根 `first-frame-prompt.md` / `last-frame-prompt.md`**：**有单帧重出/改词入口**（#452）：
  在词终审卡 `mainstream_prompt_review` revise 写「首帧重出：…」或「尾帧重出：…」（卡片
  自动按 `layer=frame` 提交，也只用 `review --kind mainstream_prompt_review --action revise --text ...`；
  同轮只许一帧、两帧都要改走画面层整包修订）。后端决议门按 `brief_parser.root_frame_redo_frames`
  路线矩阵放行：base FL2VA 首尾双帧、base L2VA 仅尾帧、导演台 fl2v 首尾双帧、i2v 仅首帧；
  base T2VA/I2VA、导演台 t2v/r2v 与 ref 没有根帧词可重出（i2v 写「尾帧重出」等不合路线的帧在
  决议入口 422）。重出只跑帧节点并换取点名根文件，另一根文件与逐镜词 `shots/shot-NN.md` 逐字节
  不动；失败不落半成品、原根词与逐镜词保持原样（job/session 按既有失败收口）。`director_start_image`
  仍拒 `revisions`——根帧词改词不在开场首帧卡上。

**旧链 D6 验收器已退役（#443 / #444，不作现行流程配方）**：旧 base 长片的两阶段脚本流程
（`--prepare` / `--submit-dir`）与旧 base 长片 E2E 都属已删旧链，历史证据落 `output/accept-d6/`；
驱动器原本拒绝桩模式（`MINIMAX_FAKE_PIPELINE=1` / `--fake` 一律 FAIL），这一纪律由现行
verify-workbench skill 的 `launch` 继承（剥掉桩开关并断言配置来源）。**现行八条路线的验收配方
改走 `.cursor/skills/verify-workbench/`**，现行浏览器回归见 `frontend/e2e/`。

## 导演台换段（D8-5，#265；带 feedback 改词 #397/#425，2026-12-18 现状）

已通过的段在导演台上多一个「换一段」：**级联**，与 CLI 调同一份
`director.cascade` 的 `cascade_rerun`（`src/minimax_h3_prompt/director/cascade.py`）。
端点 `POST /sessions/{id}/segments/{index}/reopen`：非 `passed` 409 `SegmentNotPassed`；
base 主流 409 `segment_resubmit_unsupported`。

| 事 | 行为 |
|---|---|
| 作废区间 | 默认第 N..末段（`cascade.affected_segments`，**含第 N 段**——不作废 N 的通过行，陪跑会跳过它；不删 N 的缓存，重跑读到旧帧直接判通过）。**i2v 多段不追随下游**（#384 / #386）：只作废第 N 段，N+1..末段保持通过。只对「现在算通过」的段追加 `event=invalidate`，旧行原样保留 |
| 删什么 | 插件段缓存里 `seg_XXXX.*` 整套（`cache.segment_cache_files`）+ 项目侧派生件：`director/tailframe-NN.md`（N..末段）、`director/frame-KK-last.png`（N-1..末段-1）。根目录与非 `seg_XXXX.*` 文件永不删 |
| 快照 | 第 N..末段 → `pending`，清 `video_asset_id` / `semantic_warning`；第 1..N-1 段一行不动。下游段挂在待办里的旧锚点产物（`segment_video` / `director_segment_image`）一并收掉，由段 job 从第 N 段重挂 |
| 之后（空 feedback） | 端点返回 **`null`**（没有立刻可返回的待办）：先起一个 `segment` job，走 #264 的按盘判据——被级联删掉的 `tailframe-NN.md` 重写，再挂 `segment_video`。前端提示「正在准备本段按需词」，刷新由快照/SSE 驱动 |
| 之后（带 feedback） | `JOB_KIND_DIRECTOR_REWRITE`（`_run_director_rewrite`）：改本段运动词、强制重打导演包；**成功后才**作废通过行/删缓存/记 rewrite 账，**失败回滚保持 passed**。端点返回该 job 摘要（不是 `null`）。前端 `SegmentCard` 已通过段有「换一段」+ feedback 输入 |
| 缓存根 | 唯一读口 `Config.director_comfy_output_root()`，目录 `cache.cache_dir(...)`。**定位不到**（配置缺失/非法）→ 跳过删缓存、照常作废；**越界**（段文件符号链接、缓存目录本身是链接）→ 400 `cache_out_of_root`，一个文件都不删 |

两道路径判据各管一层：目录级 `_require_cache_inside_root`（`api/jobs.py`）先确认缓存
目录解析后仍在配置根内，逐文件 `cache.assert_files_inside` 再确认每个删除目标仍在
该目录之下——只留后者时，目录本身被链接出去会让它的基准跟着跑。

## 导演台交付（D8-6，#266，ADR 0038）

全部段 `passed` 之后，会话停在**唯一一道交付闸门** `director_delivery` 上：
成片与最终包都由用户在导演台导出、作为本会话素材交回，系统不拼片。

| 步骤 | 类型 | 产物/状态 |
|---|---|---|
| 最后一段通过 | job `segment` 收尾 | 段转 `passed`，挂 `director_delivery` 待办；会话 `awaiting_human` |
| 交成片 + 最终包 | 待办 `director_delivery` | 载荷 `decision=submit_delivery` + `video_asset_id`（mp4）+ `pack_asset_id`（zip） |
| 同步校验 | resolve 内 | 包可安全解、`timeline.json` 段数＝计划段数（否则 422 `archive_invalid`）；成片宽高走 `final_film_verdict`（否则 422 `final_film_mismatch`） |
| 交付归档 | job `delivery` | `final.mp4` / `director/final.mmxpack.zip` / `director/final.sha256` / `director/final-film.json`；`rewrite` 行补记；会话 `completed` |

- **`deliver` 不查成片宽高**：判据在 `director.aspect_flow.final_film_verdict`，工作台必须
  自己调（`ask=None`，尺寸差一档也按停止处理）。漏调不会报错，只会把画幅不符的片子
  归档成「已交付」。
- **同步校验 + 异步归档**：段数/宽高在 resolve 里同步判（AC 要 422），复制成片、归档与
  现算摘要放在 `delivery` job——它们是长 I/O，不该占着决议请求。
- **产物三件**：`director/final.mmxpack.zip`（kind `director_final_pack`，归档）与
  `director/final-film.json`（kind `director_final_film`，文本）登记进产物表；
  `final.mp4` 是既有 `video` 产物。**`director/final.sha256` 不单独登记**——它随最终包
  显示（spec §13）。
- **宽高只在这一层追加**：`deliver` 的 `record_final_film` 不写 `width`/`height`，工作台
  克隆一份记录再合并写回，不改 CLI 的写入形状。
- **改词不重建初始包**：交付时逐段比对初始包与最终包（`segments[].id` 为 join 键，
  `fl2v` 另比 `shots[].prompt`，**不比帧数**），差异补成 `rewrite` 行；页面明写
  「初始包＝计划，最终包＝结论」，条数从 `delivery` job 的 `detail` 读。
- **换一段会收掉交付待办**：交付闸门建立在「全部段通过」上；重开某段后该前提不成立，
  悬念的 `director_delivery` 与下游段待办一起收掉，最后一段重跑完再挂一个新的。
- **段 DTO 的帧字段**（D8 §6.1，#262）只在导演台会话上出现：`start_frame` / `end_frame`
  / `declared_frames` / `export_frames` / `segment_type` / `guided` / `give_images`；
  `start_s` / `end_s` 仍是它们的向下截断。base/ref 这些字段为 `None`/空表。
- **导演台不产 base/ref 专属产物**（路线决定产物集，ADR 0020）：没有关键帧词、桥接帧、
  注入卡、`segments/plan.json`；`director/plan.json` 不是产物（段表已由 `SegmentOut`
  表达）。



媒体读取（素材 `GET/HEAD /media/{asset_id:path}` 与成片
`GET/HEAD /artifacts/{artifact_id:path}/content`）和本地鉴权共用一套边界：只服务
`sessions_root`，凭据「请求头或 Cookie」二选一。素材的标识是 `<会话标识>/<16 位
内容哈希>`（无扩展名），成片走登记表里的已知文件名；两者都按单段 Range 语义处理。

| 规则 | 位置 | 不变量 |
|---|---|---|
| Host | `api/auth.py` | 主机名 ∈ `127.0.0.1` / `localhost` / `[::1]`，**端口不限**；否则 403 `host_forbidden` |
| Origin | 同上 | 带 Origin 时主机名同样须回环，否则 403 `origin_forbidden`；无 Origin 放行 |
| 凭据 | 同上 | `X-Workbench-Token` 头**或** `wb_session` Cookie，任一有效即通过；否则 401 `auth_required` |
| 豁免面 | `auth.is_exempt` | 闭合三处：`GET /api/v1/health`、`GET /api/v1/auth/token`（仅 GET/HEAD）、不在 `/api` 下的一切 |
| 媒体根 | `workbench_store` | 只解析 `sessions_root` 之下；`asset_id` 拆出的会话必须已通过 `_resolve`，文件名必须是 `<16 位十六进制>.<已知扩展名>`；不接 `D:\素材库`、不直服 ComfyUI 输出 |
| Range | `api/media.py` | 单段 `a-b` / `a-` / `-n`；越界、语法非法、多段一律 416 + `Content-Range: bytes */<len>`；素材与成片共用这一份 |

- **令牌每进程随机、只存内存**（`create_app` 生成，`app.state.local_access`）。重启即换；
  测试里每个 app 各一份。
- **凭据绝不进证据**：URL、access log、错误体、`output/accept-*/` 报告里都不许出现。
  验收驱动器取令牌时只记状态码，不记响应体。
- **中间件在路由外层**：错误响应必须用 `problems.build_problem_response` 自己构造，
  抛 `HTTPException` 只会变成 500（异常处理器在它内层）。
- **测试入口统一用 `tests/workbench_client.py`**：`TestClient` 默认 base_url 是
  `http://testserver`，会被 Host 校验当成非回环；令牌又随 app 生成，手拼必漏。
- 新增任何「不走 `/api`」的端点等于自动豁免——加之前先想清楚它是不是该在豁免面上。

## 契约链

`FastAPI` → `scripts/export_openapi.py` → `contracts/openapi.json` →
`frontend/scripts/generate-api.mjs` → `frontend/src/api/generated.ts`。
`scripts/check.sh full` 会重导并 `git diff --exit-code`（`fast` 在改动 api/契约时同样跑）；CI 同口径。

## 桩管线（D4）

`MINIMAX_FAKE_PIPELINE=1` 让 `JobRunner` 用固定阶段 1/2 与假读图跑完整个闭环，**不建任何模型**。
它是 Playwright CI 与本地调试的开关：

- 只认这一个环境变量（`api/fake_pipeline.py` 的 `fake_pipeline_enabled`），默认关，没有任何 API 入口；
  启动日志会明确打印「桩管线已开启」。
- 真实与桩是**互斥的执行分支**（`JobRunner.fake_pipeline` 为真时根本不调 `run_stage1` / `run_stage2`），
  不是真实路径里换一段回复。桩产出的状态与产物仍走真实落盘路径，浏览器看到的形状一致。
- `frontend/scripts/serve-e2e.mjs` 在 `playwright test` 的 webServer 里注入它；真实验收
  必须对着**没有这个变量**的服务跑（现行 skill 的 `launch` 已剥掉桩开关并拒绝桩模式），
  桩模式不允许「自检通过」。

## 冻结形态（EXE）（D5，ADR 0035）

外壳只做三件事：等 `/api/v1/health` 就绪 → 建窗 → 关窗退出（`desktop.py`）；业务一行不改，
窗口地址与系统浏览器完全相同、**不带令牌**。冻结后只有下面这些位置与开关变了：

| 项 | 开发形态 | 冻结形态 |
|---|---|---|
| 启动入口 | `python -m minimax_h3_prompt.api`（或 `-m …desktop` 带窗口） | `MiniMax-H3-prompt.exe`（`scripts/exe_entry.py` 转发到 `desktop.main`；`--self-check` 走 `selfcheck`，不开窗） |
| 端口 | 固定 `8000`（Vite 代理写死，不能随机） | 默认随机空闲端口；`--port N` 显式、`--port 0` = 自动 |
| 数据根 | 仓库根 | EXE 同级 `data/`；`--data-root` 可覆盖（argv 必须先于任何业务 import 解析） |
| 只读资源 | 仓库根 | `sys._MEIPASS`（前端 `dist`、内置配置模板、提示词与知识库） |
| 会话 / 产物 | `output/sessions`、`output/` | `data/sessions`、`data/output`（**并列**，不叫 `data/output/sessions`） |
| 配置 | 仓库 `config/` | `data/config/{agent,image,workflow,library}.yaml`，首启从内置模板只补缺 |
| 密钥 | 仓库 `.env` | `%APPDATA%\MiniMax-H3-prompt\.env`，**不读** `data/` 下的 `.env`，不受 `--data-root` 影响 |
| 日志 | 同数据根 | `data/logs/app-YYYYMMDD.log`，按日滚动、保留 `logging.retention_days`（默认 7），写前脱敏 |
| 诊断包 | 同一端点 | `GET /api/v1/diagnostics/bundle`（`application/zip` + attachment，**不在**鉴权豁免面上） |

- **端口的事实只有一个来源**：`StartupInfo`（启动日志、窗口标题 `…（端口 N）`、概览页都读它）。显式端口被占用时**退出码 2 并点名端口**，不静默换；已有实例退出码 3，其余起不来是 1。
- **启动参数也认环境变量**（spec §5.2）：`--port` / `--data-root` 未传时读 `H3_PORT` / `H3_DATA_ROOT`，优先级 **命令行 > 环境变量 > 形态默认**。非法 `H3_PORT`（非整数、超出 0–65535）以「起不来」（退出码 1）收场并点名变量，不悄悄退回默认——双击启动的冻结形态没有命令行，这两个变量是唯一的改法。
- **单实例按数据根**：命名互斥体名由数据根绝对路径的哈希派生——随机端口让「双击两次」不再像冲突，不拦就会变成两个写入者。
- **`--data-root` 的时机是硬约束**：配置是 import 期单例，迟到的覆盖不生效；启动入口因此在业务 import 之前解析 argv。
- **根路径推导只许一处**：新增「项目根 / 资源根 / 数据根」推导走 `paths.py`，结构守卫会咬第二处。
- **CDP 调试端口**：`--debug-port N` → `webview.settings['REMOTE_DEBUGGING_PORT']`；环境变量 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 那条路**实测不通**（spike 第 6 节）。
- **WebView2 是运行前提**：缺失或主版本过旧时启动前拦下并给安装指引；版本不可判定只记警告、继续启动。
- **关窗即退出**：正在跑的任务按既有 `interrupted` 语义收尾，不常驻、无托盘；重启后会话与产物仍在。
- **构建与自检**命令、`build-exe/` 命名理由见 `docs/agents/frontend.md`，别在这里抄第二份。

## 验收

### 当前验收基线（2026-12-19 更新，承 2026-12-18 用户更正）

- **用户亲验基线仍是两条**：base T2VA（proof run `20261217-base-t2va-proof`，40 件证据）与
  base I2VA（用户主树真实会话 `卜算子-我住长江头-李之仪李之仪-宋代-f24befff/GEN001`，
  11 镜 11 首帧词、`completed`）。
- **其余六条路线已于 2026-12-19 重验**：在含 #454 修复的 `integration/spec-437` 代码上按现行
  配方真实模型端到端实跑，base-fl2va / base-ref / director-t2v / director-i2v / director-fl2v /
  director-r2v 六条均有 `completed` 记录（run-id、证据与绕行见 `.cursor/skills/verify-workbench/features/README.md`
  「2026-12-19 六路线实跑记录与验收 skill 评估」与 #453 证据）。**仍未实跑的分支**：director-fl2v
  只跑到单段 `opening`，多段 `director_firstframe_review` / `director_segment_image` 双门与
  `director_tailframe_review` 尾帧审批卡未覆盖；i2v/t2v/r2v 多段、界面交付上传、ref 带反馈改段词
  与校对通过分支同样未覆盖。旧 `20261217-*` run 与 `20261219-director-fl2v`（429）/
  `director-fl2v-r3`（多段语义自评阻断）/ `base-fl2va`（修前 BF-3 现场）/ `director-i2v`（修前
  混形状 QC 现场）只作历史或失败现场，不作通过物证。
- 八条路线现行流程、四问核实（Q1 首尾帧提示词、Q2 开场首帧闸门、Q3 `identity_break` 重复重出、
  Q4 首帧图词/段词能否改）的唯一汇总：
  `docs/research/2026-12-18-工作台八条验收路线流程.md`。现行验收配方在
  `.cursor/skills/verify-workbench/SKILL.md`、`.cursor/skills/verify-workbench/features/README.md`
  与 8 个 feature；现行待办均已接界面卡（含 `director_tailframe_review` 的
  `DirectorTailframeReviewCard.vue`），五张审查卡由 `wb_verify.py review` 驱动、其余交图/视频/
  交付/开场首帧用 `resolve` 作脚本等价驱动。
- **流程缺陷修复状态（#449/#450/#451/#452/#454 已修，#437 收尾，2026-12-19）**：
  ① markdown 装饰节头（反引号/代码围栏/前置句）下 `tools/h3_validator.py` 的 `_find_sections`
  与 `film_lock.py` 的 `_section_span` 共用同一份装饰容忍节头定位，确定性锁定句注入恢复，
  `_missing_parts` 按目标节逐条去重；`evaluate_post` 仍保留「每镜逐字含全量锁定句」硬要求
  （#449）。② 镜头表审 `mainstream_shot_review` 的普通 revise 只重写被点名镜的
  `shot-table.md` 条目（未点名则整表逐镜重写）、复算 PRE 预检并仍挂回镜头表审，逐镜词与终审卡
  等 approve 后才出现（#450；`api/jobs.py`、`graph/nodes.py`）。③ 导演台阶段 2 写段请求
  注入终审定稿的逐镜词（#451）。④ 尾帧词审批界面卡 `DirectorTailframeReviewCard.vue` 与整片根
  首/尾帧词单帧重出改词入口已补齐（#452；见上文段循环表、改词入口节）。⑤ 单帧重出本轮反馈
  注入帧节点并落定向台账，混形状逐镜词 QC 按各自形状取锁定范围（#454；`tests/test_single_frame_redo_feedback_454.py`、
  `tests/test_mixed_shape_identity_break_454.py` 固化了 #453 真实失败现场）。

### 真实验收分工与阅读路径（retro 2026-12-13，#400 实测）

用户验收默认走前端工作台真实流程，不走终端向导。分工只有一句：ComfyUI 出图、出片
与成片观感归用户；其余全部由代理读盘核验，不请用户转述界面内容。

| 阶段 | 代理读什么（主树 `output/sessions/<会话>/GEN001/`） | 判据 |
|---|---|---|
| base 主流阶段 1（`mainstream_shot_review` → `mainstream_prompt_review`） | `shots/shot-NN.md`（+ base I2VA `shots/firstframe-NN.md`）、`film_lock`、`qc_reports`、`session-state.json`、`events.jsonl` | 逐镜词与锁定句/首帧锚一致；I2VA 每镜首帧词在卷；QC 非阻断项与阻断项分栏（#449/#454 修复后无已知假阳性） |
| ref 阶段 1 审查（`stage1_review` 待办；ref 现行卡） | `session-state.json` 的 `stage_state`（`script`/`script_objections`/`shot_table`/`film_lock` 登记）＋顶层派生台账（`asset_ledger` 每行 `source=derived`、`asset_manifest_derived=true`）＋`events.jsonl` 事件链 | 剧本正文与 `shot_table` 非空；编剧异议条目逐条带来源且异议块不混入正文；派生台账与 `shot-table.md` 的资产图词对账一致（名字逐字对得上） |
| 段首帧词审批（`director_firstframe_review` 待办） | `director/firstframe-NN.md`＋同名 `.meta.json`（`firstframe_prompt_sha256`）＋`director/plan.json` | 每段一张词、哈希与正文实算一致、只写本段起点一帧 |
| 提交视频（`segment_video` 待办） | `director/initial.mmxpack.zip`（`timeline.json`、`asset_groups/NN/group.json`+`start.png`）与盘上段词比对 | 帧数拼满时间线、包内提示词与段词逐字一致、图源哈希可追溯 |

工作台里看不到的、不要请用户截图验收的：阶段状态快照不出 API，`film_lock` 等登记只在
`session-state.json` 里——代理自己读盘即可；界面只承担流程推进（通过/修订/交图/提交）。

会话停滞排查（#394 真实验收第 6 段入口缺失沉淀）——「段等视频却没交件入口」时按序查：

1. 盘面先看三样：会话状态、段状态、待办项是否还有 pending（`session-state.json`）。死局形态＝`awaiting_human` + 当前段 `waiting_video` + 无任何 pending 待办。
2. 再看触发链：段步进只在段 job 里跑（`api/jobs.py` 的 `_director_segment_step`），段 job 只由收尾连锁启动；`advance` 接口在 `awaiting_human` 时被闸门拒（停在人工待办上），不会自启段 job。所以别指望「再推一次」或重启后进程自己补挂——启动对账（`lifespan` → `JobRunner.reconcile`）只处理 `running` 会话，`awaiting_human` 无待办是 #394 后才补的唤醒点。
3. 只读核快照：先 `GET /api/v1/auth/token` 取令牌，带 `X-Workbench-Token` 头调 `GET /api/v1/sessions/{id}`（id 为目录相对路径、需 URL 编码）。无头直调是 401。

真实跑按 `.cursor/skills/verify-workbench/SKILL.md` 的现行八路线流程：先读
`.cursor/skills/verify-workbench/features/README.md`，再用其 helper
`.cursor/skills/verify-workbench/scripts/wb_verify.py` 依次 `launch`（隔离数据根起真实服务、
断言配置来源）→ `doctor` → `create` → `wait` / `review` / `upload-asset` / `resolve` →
`artifact` / `evidence` / `shot` → `cleanup`；每条路线的停点与可观察结果见 feature 配方。
真实验收服务进程一律由 skill 的 `launch` 起（已剥 `MINIMAX_FAKE_PIPELINE` 与
`PYTHONIOENCODING`）；媒体专项的既有驱动 `scripts/accept_d3.py` 保留（真实照片上传 + 真实
`final.mp4` Range）。确定性全链路在 `tests/test_api_*.py` 与
`tests/workbench_deterministic.py`。

旧的交付/帧提交浏览器闭环（旧链口径）已随旧验收脚本退役（#443 / #444），只作历史现场；
现行浏览器回归见 `frontend/e2e/` 的现行路线用例（桩管线）。真实 LLM 不进 CI，由上面的
verify-workbench skill 手动跑；完成态还要读会话文件核对产物与状态，不以「页面显示已完成」
代替「真实验收过」。证据评论里**不出现令牌**。

D6 的旧 base 长片分段闭环（旧链历史，现行 ref/导演台段循环配方见 skill 的 `base-ref` 与
导演台四份 feature）只作历史现场；旧脚本与旧 E2E 已退役（#443 / #444），不再作现行验收配方。
现行验收驱动器在**起被测程序之前**断言配置来源（绝对路径、`sha256`、端点/模型），并拒绝
桩模式（`MINIMAX_FAKE_PIPELINE` 被剥掉、helper 不走桩管线）；这些纪律由 verify-workbench
skill 继续承担。

- **验收服务进程不继承 CLI 的编码环境**：服务按用户真实启动方式起（`python -m
  minimax_h3_prompt.api`），**不要**给它设 `PYTHONIOENCODING`——驱动脚本自己的环境变量
  只影响脚本进程。stdio 编码由入口自己负责（`api/__main__.py` 的 `_force_utf8_stdio`）。
  2026-11-10 #221 实测：阶段 1 打印 `▶` 横幅在 GBK 控制台会抛 `UnicodeEncodeError`，
  把整个后台 job 炸成 failed；只有「不设变量」的真 HTTP 服务进程才暴露它，把服务起在
  设了 UTF-8 的 shell 里会永久盖住这类缺陷。真实验收因此分两个终端，报告里分别写
  服务启动命令与驱动命令。
