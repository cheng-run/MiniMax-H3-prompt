# 编码与协作规范（Coding Standards）

`/code-review` 的 Standards 轴会扫全仓找「代码该怎么写」的文档，`CODING_STANDARDS.md` 存在就必须在列——本文件就是喂给那条轴的。

**本文件不发明判据。** 每条都标了真源：真源改了改真源，这里只做同步；仓内已经写下的规矩（ADR、守卫测试、`AGENTS.md`）不在这里重抄，只列指针。

## 一、仓内已有的规范载体（先读这些）

- **`CONTEXT.md`** — 术语与 `_Avoid_`。产出里命名域概念时用它定义的词，别漂到它明确避免的同义词；概念不在表里，是要么你在自造语言、要么真缺一条。
- **`docs/adr/`** — 架构决策。产出与既有 ADR 冲突要**显式提出**（「与 ADR-NNNN 冲突，但值得重开，因为…」），不静默覆盖。
- **`AGENTS.md`** — 票据工作流（何时开工作树 / 在哪提交 / 何时推送 / `PYTHONPATH` / 逐票全量）与产物落点。
- **`pyproject.toml`** — pytest `testpaths`，注释写了为什么。
- **`tests/test_context_glossary.py`** — `CONTEXT.md` 的结构守卫。

## 二、语言与产出

| 判据 | 真源 |
| --- | --- |
| 注释与 docstring 一律简体中文，写**为什么**（引 issue 号 / ADR / 实测现场 / 反例），不复述代码在做什么；标识符仍用英文 | 全局 `~/.claude/AGENTS.md`「代码注释」（2026-09-25 用户确认） |
| 英文产出的例外：H3 提示词正文、edge-stability 句必须逐字符英文 | 同上；另见 ADR 0004（该句为仓内增补，非上游原文，见 `references/README.md` 账本） |
| 代码标识不裸跑当主语——中文描述词在前、标识括注在后 | 全局 `~/.claude/AGENTS.md` |

## 三、证据与断言

| 判据 | 真源 |
| --- | --- |
| 报 bug、下结论必须附可复现证据（命令、输出、错误原文）；给不出证据的断言标**「未经证实」**，不得当已确认事实陈述 | 全局 `~/.claude/AGENTS.md`「Bug 报告证据规则」 |
| 证据只写实测能证的增量：先跑「改前」臂再写证据；票面的问题陈述是**假设**，实测推翻就地更正票面 | auto memory `evidence-scope-claims`（#31/#33） |
| 物证必须与出货代码对应：物证落盘后再改出站文本或文档措辞，等式会**静默变假** → 重跑那一臂，不加豁免 | auto memory `evidence-must-match-shipped-code`（#33） |
| 标「官方原话」就给全，不截后半句；计数写清单位；度量类数字**先落脚本再抄** | auto memory `evidence-quotes-and-counts-precision`（#30/#33） |
| 「路径＝证据」的路径必须带轮次，否则被同流程再写一次后旧行静默指向新内容 | auto memory `evidence-paths-need-round-suffix`（#56） |
| **票面里「现有产物是什么样」的事实断言，动手前先用真实产物复验一次**；与票面不符就地更新票面，再按更新后的前提设计。前提会随上游模板演化过期，而票面不会自己更新 | 2026-11-20 spec #349 实测：#353 票面写「base 的分镜表输出没有『用意』字段」，据此做了弱化版；验收跑到新会话 `GEN004` 时该字段**存在**（`shot-table.md` 有 5 处 `这镜揭示了什么`）——旧会话 GEN001–003 确实没有，所以票面当时是对的，只是**过期**了。两轮实测段词动机 0/20 |
| **画质／听感结论必须同时写明 steps 档位与分辨率**：采样是独立变量，缺了它两次结论不可比。三套口径各自给出处——①**导演包控件默认 25 步**（`director.pack.PACK_WIDGETS`，取自插件节点的控件默认值，导入后可在 UI 改，包不替用户猜）；②**仓内真实产物不是一个固定数字**，以产物 PNG 元数据为准（`scripts/loadout_manifest.py` 读；2026-11-19 本机 72 份实测 4/8/14/24/32/33 步都有，G6 与票面点名的 24 步只是其中一对样本）；③**ADR 0003 的闪动 A/B 用 8 步**（该 ADR 记「A/B 的 PNG 元数据均核实为 8 steps」）。首次应用见 #296 的 F3（2026-11-18 验货跑 25 步／864×480）。与 #332 的「验收物证必须带 steps」是同一条判据，第一处消费者是验收票 #341 | #296 F3／G6；`CODING_STANDARDS.md` 本节（首落 #336）；守卫 `tests/test_quality_claim_steps_guard.py` |

## 四、口径与接线

| 判据 | 真源 |
| --- | --- |
| **同一契约不许两处口径**：凡按时长/数量核对，先问「同一个来源吗、允不允许不等」 | auto memory `one-validator-two-totals`（#56 假 `SEGMENT_TIMELINE_MISSING`、#57 末段余量） |
| 新增规则要回答「**谁调用它**」；守卫形态**从常量派生**，不许字面重抄一份（常量一改就静默失效） | auto memory `rule-exists-plumbing-missing`、`guard-shape-must-derive-from-constants` |
| 经 LangGraph 图传的 state 键必须在 `StateGraph` schema 里声明，否则到节点手上静默没有 | auto memory `langgraph-drops-undeclared-state-keys`（#28） |
| 删参数要追传递闭包 | auto memory `rule-exists-plumbing-missing` |
| 官方文本只有一个可写源 | ADR 0008 |
| 契约的**媒体类型**要与运行时同口径（OpenAPI 声明哪种、服务端就返回哪种）；不一致会在生成类型里分叉 | D1 #205：FastAPI `responses={model}` 默认写 `application/json`，`api/problems.py` 改写为 `problem+json` |
| **边界只做判定**：中间件、头/Cookie 解析这类安全边界对任何输入都落到「放行 / 拒绝」，畸形值不抛异常（它在异常处理器外层，一抛就是 500） | 2026-11-10 #223 复审：非 ASCII 凭据头让 `hmac.compare_digest` 抛 `TypeError`，401 变 500 |
| **跨 spec 的行为变更以原 spec 为准**：为「统一口径」改另一条已验收路线的错误码/语义，先改对应 spec，不在本 spec 里顺手改 | 2026-11-13 #252 复审：修复代理把 D4 帧槽的 422 `frame_invalid` 改成 404，协调会话回退并保留两套码 |

## 五、测试

| 判据 | 真源 |
| --- | --- |
| 守卫/钉合测试要做**变异检验**：扰动来源必须变红（永不为红＝没有守卫） | auto memory `guard-tests-need-mutation-check`（#56 复审硬条） |
| 守卫声称钉 **N 节**，就要能对**任意一节单独变红**：切节按整行精确等于标题（`^### X$`）而非子串包含——文档用「合并标题」`### A / B` 时，两个子串常量会切出同一块正文，删光 B 节守卫仍绿（假绿） | auto memory `merged-heading-guard-splits-same-block`（2026-12-01 spec #374/#376：两轴复审独立报到，实测 `强项块==弱项块`） |
| 环境类守卫要断言**机制**（fixture 真的跑了 / 标记存在），不能只断言结果——干净检出（无 `.env`、无本机状态）上「结果」恒真，守卫永不为红 | 2026-11-13 #252 实测：`tests_do_not_isolate_host_env` 在无 `.env` 的工作树存活；修法是 fixture 留 `H3_TEST_ENV_ISOLATED` 标记 |
| 断言钉**静态产物**（表格、提示词文案、清单）时，要实测「改坏即红」——对调两档、删一个字——并把实跑写进报告；咬不住的断言不算守卫 | 2026-11-08 #199 复审：给图表守卫对调两档仍绿、i2v 用例用产线不可达的 5 段表 |
| 会真建 LLM 客户端的用例一律打桩（暗读 `.env` 真 key 的用例只在本机能过）。**已由 `tests/conftest.py` 的 `no_real_network` 强制：漏打桩即红，确需联网标 `@pytest.mark.allow_network`** | auto memory `h3-ticket-workflow` |
| 加新环节后要跑**受影响的旧用例文件**并看耗时：接线变更会让旧用例开始走新路真发网络请求（信号＝CPU 时间远低于墙钟） | auto memory `wiring-change-makes-old-tests-hit-network`（#56：80s→145s） |
| 给向导加新问答别动用例输入表**末尾**（会被上游队列菜单吃掉、把流程挪一步）；在 `fake_prompt` 里只对那道新题作答 | auto memory `wizard-new-step-breaks-old-tests`（#57：2.25s→249s） |
| 工作树内跑测试先设 `PYTHONPATH=<工作树>\src` 再用主仓 `.venv`，否则测的是主树 | `AGENTS.md`「票据工作流」 |
| 改 action kind / 路线分派 / 阶段 1 产物契约前，用 Grep 搜全部测试引用（含不在快档的文件）并随票同步断言 | #450 实测：改镜头表审 `revise` 语义后 `tests/test_api_action_items.py`、`tests/test_api_stage1_artifacts.py` 的 4 条旧断言收尾全量才红；两份已入 `FAST_TESTS`（#437 retro 2026-12-19） |
| **横切公共形状，首票就钉死唯一住户**：一张能力表/常量表/描述符被多条路线或多模块共用时，第一张动它的票就要把形状收进一个模块并让消费者只引用它，别让各票各带一份副本再在收口票统一——副本一旦漂移，复审只能靠人逐处对，且迁移晚做会连带把变异锚点留在旧位置上变成哑变异 | 2026-12-22 spec #455 收尾实测：路线能力表首票（#456）先落了描述符与查询口，后续 #457–#463 各票迁移消费者、复审又补了内部查询适配层（`route_query`）；迁移离开的旧配对表只剩拼错误文案，变异锚点留在那张表上**存活**（`director_i2v_swap_segment_tail_slot_accepted`，full 第 369/476 条才暴露、白跑约 12 分钟变异段） |
| **经待办决议起了后台任务后，改盘面 / 断言终态前先等会话停稳**：交图、批准这类动作 resolve 待办后，后台收尾还会派生子任务继续写盘；此时手改状态文件会被收尾覆写、拿中间态断言终态会得 `409 action_item_pending`——等到会话回到空闲（无 running 子任务）再动手 | 2026-12-22 #455 收尾实测：`test_film_end_description_does_not_leak_across_sessions` 交图后只等了收尾、没等收尾派生的 `segment` 子任务停稳，手动把三待办改成 `interrupted` 被覆写回 `awaiting_human`，续跑 POST 得 409 `action_item_pending`、`KeyError: job_id`；补两处「交图后等停稳」后 3 跑全绿（main `71012e0`） |
| 已知的环境性失败一句话带过并点名失败项，不反复归因；已知项不再当新发现陈述 | 全局 `~/.claude/AGENTS.md`「测试基线的报告纪律」 |
| 前端覆盖率 `include` 必须排除 `*.spec.ts`——测试文件跑一遍就 100% 行，混进去等于拿测试自身凑覆盖 | D1 #205：`vitest.config.ts` exclude `src/**/*.spec.ts` |

## 六、文档

| 判据 | 真源 |
| --- | --- |
| 改 `src/minimax_h3_prompt/prompts/*.md` 优先**追加到列表末尾**（行号引用会集体漂且一处都不报错）；必须插中间就逐处挪指针 | auto memory `line-number-citations-drift`（#36 实测 15 处） |
| 改实现时**同一次提交内**修掉说反话的 docstring / 注释；代码与活文档里的提示词指针**一律不带行号**（真源行号会漂且不报错）；活文档用小节标题锚点，指向本仓模块写「模块名.符号名」，只有插件源码才用行号（插件不归本仓编辑，行号即版本合约）；`docs/research/` 与 `docs/adr/` 是历史记录除外 | 2026-11-01 code-review 实测：`frames.py` docstring 与 `optional_images_for` 相反、`refdefs.py:18` 过度声明、`image_routing.py` 引 `moss.md:11`；`tests/test_doc_pointer_shape.py`（retro 2026-11-03 迁移 26 处；retro 2026-11-10 扩到本仓模块名，咬住活文档） |
| 给模型读的 `.md` 里**不写 HTML 注释**（`load_role_prompt` 逐字读全文，注释会进系统提示词） | 同上 |
| `CONTEXT.md` 词条＝`**术语**:` + 正文 + `_Avoid_:`，标题行与正文不许错配 | `tests/test_context_glossary.py` |
| `CONTEXT.md` 的 `##` 节标题是检索键，改名/删除/新增都要同步测试里的清单（实测 agent 整读:grep 定位≈1:23，改节名会让那一节整节搜不到） | `tests/test_context_glossary.py::test_level_two_headings_are_pinned` |

## 七、提交

| 判据 | 真源 |
| --- | --- |
| 提交信息用中文，形如 `type(scope): 摘要（issue #N）`；复审采纳项单独一条并写明是哪条轴 | 仓内 git log 惯例 |
| 关票＝先发证据评论（`--body-file`）再 `close`；复审意见分列**采纳／不采纳＋理由** | 仓内票面惯例（#47/#54 关票评论） |

---

**auto memory 的位置**：`~/.claude/projects/d-----python-MiniMax-H3-prompt/memory/`（每条一个文件，索引在 `MEMORY.md`）。引用它们是因为这些判据目前只存在于那里——哪天某条进了 ADR 或守卫测试，就把这里的行删掉，让真源说话。
