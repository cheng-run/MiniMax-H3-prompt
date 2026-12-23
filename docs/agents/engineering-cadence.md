# 工程化常态（2026-11-02，体检 P6）

体检结论（`docs/research/2026-11-02-项目体检.md` §7）：代码质量比文档给人的印象好，
短板集中在**可验证性**与**可导航性**。这份文件是把体检里剩下的「常态动作」写成人
能照着做、机器能照着跑的一页，不重复 ADR 的内容。

## 一条命令看到全部守卫

```bash
scripts/check.sh fast       # 提交前：结构守卫 + 改动文件 lint + 秒级用例
                            #   + 改动 src/契约/前端生成链时自动查契约漂移
                            #   + 前端有改动时跑 eslint/vue-tsc
scripts/check.sh full       # 交验收/推送前：全量测试 + docstring 守卫 + lint + mypy（含改动的 scripts）
                            #   + 前端（eslint/prettier/vue-tsc + e2e 类型）+ 契约漂移 + 变异检验
scripts/check.sh lint       # 全量 src/tests/scripts 的 ruff（装了才跑）
scripts/check.sh mutate     # 守卫变异检验（无额外依赖；实测耗时见 AGENTS.md「守卫」节，full 已含）
scripts/check.sh types      # mypy 全仓（装了才跑）
scripts/check.sh coverage   # 分支覆盖度量（装了才跑，不设门槛）
scripts/check.sh frontend   # 强制跑 eslint + prettier --check + vue-tsc + e2e 类型（依赖不完整时跳过并提示）
scripts/check.sh clean      # 干净环境（无 .env）跑全量 + 契约漂移，模拟 CI
scripts/check.sh worktree   # 工作树生命周期冒烟（add/remove）
scripts/check.sh rehash     # 打印关键帧角色提示词的 sha256，供更新基线
```

- **判据是最后一行**：`[check] <档位>: PASS` / `FAIL（退出码 N）`。管道随便接，
  `| tail -3` 也不会把红显示成绿（脚本自己保证，不用记 `PIPESTATUS`）。
- **后台跑长检查要重定向到文件**：`| tail` 会等进程结束才吐行，等待期看不到任何
  进度，判不了「慢」还是「卡住」（2026-11-13 实测：三次 full 都接了 `| tail`，用户
  问「为什么 10 分钟」时只能去查进程表）。写法：`bash scripts/check.sh full > /tmp/full.log 2>&1`，
  读 `/tmp/full.log` 的尾部看阶段；上一句只保证判据不被管道伪装，不保证可见性。
- **pre-commit 扫的是整棵工作区**：结构守卫（ADR 引用、术语表等）会把无关的未提交
  文件一起算进去。主树里躺着一份引用了「尚未落地的 ADR/文档」的草稿时，任何提交都
  会红。改法不是跳过钩子，而是把那一份先 `git stash push -- <路径>`，提交完再
  `git stash pop`（2026-11-11 实测：未提交的 handoff 引用尚未创建的 ADR 0034，
  挡住了 D4 的每一次提交）。
- **跑动时机**（规则本身住 AGENTS.md「守卫」节，这里只记来由）：一轮全量以十分钟计
  （实测数字住 AGENTS.md「守卫」节），
  复审一改就作废。2026-11-10 连踩两次：`/implement` 的步骤串是「实现 → 全量 → 复审」，
  #224 照它跑了一遍；#225 又白跑 129 秒——上一版把规则只写在本节，实现代理读的是
  AGENTS.md 与 skill，根本没到这一页。**规则要放在决策点读得到的文件里，细节才放这里。**
- **提验证跑先算耗时、复用现成产物**：用户不接受为验证单独做一轮**耗时的**最小真实跑
  （耗时短可接受）。给方案时先报预计耗时，压到「几分钟＋不花生图时间」，或直接拿第一个
  真实小片当验证（2026-12-09 用户口述，单次复现；生图/生成是分钟级成本，验证方案本身
  要先证明划算）。
- **派发复审时让 Spec 轴按小节核对**：要求它先列出规格的小节表，逐节标「做了／缺／
  超出」。2026-11-10 #224 漏掉一整行需求（`audio` 素材），是实现者按行数分片读票面
  造成的，靠 Spec 轴自己重取全文才抓到——复核规格不能让实现者的读法说了算。
- **full 单红三步协议**（判「真回归」还是「顺序竞态」，别拿单跑绿就宣布误报）：
  1. **单跑该用例**——绿说明不是用例自身的确定性断言失败；
  2. **整文件跑**——绿说明污染不在同文件内；
  3. **按 pytest 收集顺序带前缀重跑**：把排在它前面的测试文件按收集序一起跑、
     目标用例放最后，前缀组合至少跑 3 次看频率（3 红/1 绿 这类中间频率，
     更是竞态不是噪声）。
  2026-12-22 #455 收尾实测：`test_film_end_description_does_not_leak_across_sessions`
  单跑绿、整文件绿、带前缀组合才复现 `409 action_item_pending` → `KeyError: job_id`；
  根因是交图后等了收尾、没等收尾派生的 `segment` 子任务停稳就手改盘面被覆写
  （修法记在 `CODING_STANDARDS.md` 第五节「经待办决议……先等会话停稳」）。
  单跑绿只排除「用例本身写错」，不能排除「前置用例留下的后台任务/共享状态污染」。
- **契约漂移比的是工作区文件，不是 HEAD**：`check.sh` 导出到临时文件再与
  `contracts/openapi.json` / `generated.ts` 逐字节比，所以契约改动**未提交时也能跑**
  （与 HEAD 比会把「未提交」误报成「漂移」）。「提交后的文件与代码一致」由 CI 的
  `git diff --exit-code` 负责。
- **本机中文输出**：Git Bash 的控制台默认 cp936，pytest/mypy 的中文失败信息会乱码；
  `check.sh` 已设 `PYTHONIOENCODING=utf-8`，手跑 `pytest` 时自己带上。
- **前端守卫的「装了」判据是 `node_modules/.bin/eslint` 与 `.bin/vue-tsc`**，不是目录
  存在——空/半装目录按「未安装」跳过，不误报成代码坏了（2026-11-10 实测）。
- **工作树借用前端依赖**只能走 `scripts/worktree.sh link-frontend NN` /
  `unlink-frontend NN`（目录联接）；`remove` 删树前会先安全摘联接。`rm -rf` 联接会
  穿透清空主树依赖（2026-11-10 实测）。
- `PYTHONPATH` 由脚本自己指向**本树**的 `src`，工作树里跑也是测工作树。
- 单条用例超时 300 秒（`pyproject.toml`），卡死时以「哪个用例超时」收场；要
  `pytest-timeout` 才生效（安装由用户执行）。
- 结构守卫：`scripts/check_docstring_shape.py`（docstring 不许写成 f-string）、
  `tests/test_adr_guard.py`（`ADR NNNN` 必须指向真实文件；每份 ADR 有且只有一行状态
  行）、`scripts/check_commit_msg.sh`（提交信息格式）。`scripts/ac_trace.py` 只做
  追溯、不是门禁。
- 新机器跑一次 `scripts/bootstrap-dev.sh` 装回 `pre-commit` / `commit-msg` 钩子
  （`.git/hooks/` 不随 clone 走）。

CI（`.github/workflows/ci.yml`）跑的是同一套：docstring 守卫 → ruff（`src tests scripts`）→
mypy → 全量测试 → 变异检验。**CI 与本机同源**，否则「本机绿」又会变回唯一证据。

### 改工作流时的两条约定

1. **actions 一律钉精确版本**，不写 `@v7`/`@v10` 这类移动主版本标签——有些仓库
   不发主版本标签（`astral-sh/setup-uv` 只有 `v10.3.3` 这种），`@v10` 会当场
   "unable to find version"（2026-11-02 首跑 6 秒失败）。推送前验一次：

   ```bash
   gh api repos/<owner>/<repo>/git/matching-refs/tags/<tag> --jq '.[].ref'
   ```

   本地无法复现任何工作流错误，这一验是唯一能提前发现的手段；`actionlint` 只查
   语法与表达式，查不了标签存在。
2. **Windows runner 的控制台是 cp1252**：脚本里 `print` 中文会 `UnicodeEncodeError`，
   整个步骤以崩溃收场。工作流已设 `PYTHONIOENCODING: utf-8`，新脚本入口也自己
   `sys.stdout.reconfigure(encoding="utf-8")` 兜一道。

## 装了才跑的工具

安装一律由用户执行（全局规则：下载由用户本人做）：

```bash
uv add --dev ruff             # 改动文件的 lint；check.sh 用 "$PY" -m ruff，不走 PATH
uv add --dev mypy             # 全仓类型；配置见 pyproject [tool.mypy]
uv add --dev coverage         # 只度量、不设 fail_under，见 pyproject [tool.coverage.*]
uv add --dev pytest-timeout   # 单条用例 300 秒超时；未装时 check.sh 会提示
cd frontend && npx pnpm@11.7.0 install   # eslint / vue-tsc / 契约 TS 生成
```

缺装时守卫按「跳过并提示」处理，不会把缺依赖误报成代码坏了。

- **mypy**：2026-11-02 分六批从 4 个叶子模块推到**全仓 72 个文件零错误**，`files`
  现在就是整个包（白名单会漏掉新增文件）。推进纪律保留：一次一批、修到绿再加下一批；
  新错误不会淹在历史债里，因为历史债已经清零。
- **coverage**：本仓没有历史基线，设 `fail_under` 只会逼人写凑数用例。改动了哪几行、
  哪几行没测到，才是评审要看的东西（`coverage report` 的 `Missing` 列）。
- **变异检验**：`scripts/mutation_check.py` 把关键实现改坏、跑指定守卫用例、再还原。
  用例必须变红。新加守卫时往 `MUTATIONS` 里补一条——**没有变异检验的守卫不算守卫**
  （「永不为红＝没有」）。**新增 `writing_disciplines` 公开常量的票自带该常量的变异**，
  别留给收口票统一登记：`test_mutation_anchors` 要求每个公开常量都有锚点，把登记推给
  后来的票会让该票的提交必红，只能跳钩子（2026-11-19 #342 实测两处 `--no-verify`；
  收口票仍然负责其余变异与快档挂载，并在合入时吸收 `MUTATIONS` 的冲突）。
  **跑 `mutate` 前先把实现切片提交**：它会改源码再还原，工作区有未提交改动时直接拒跑
  （`scripts/check.sh:178` 的 dirty 自检，retro 2026-11-27 加）。顺序是「写完 → 提交 →
  跑 `mutate --only`」，不是「写完 → 跑」。撞到那条「工作区在 src/ 下有未提交改动」
  不是工具坏了，是漏了这一步（2026-12-01 #374 实测）。
  **按目标文件反查变异用 `--path`**：`mutate --path <片段>` 只跑目标源码路径含该片段的
  变异，与 `--only <name>` 同给时取交集（`scripts/mutation_check.py` 的 `main()`），
  滤不到任何条目返回退出码 2 并列出可用路径。改了哪个模块就只重跑它名下的变异——
  full 里存活的那条要跑到第 369/476 条才暴露（2026-12-22 #455 收尾）。

## 工具的坑：本机环境的静默失败

这几条都是**环境**问题，不是仓库代码的问题；写在这里是因为它们静默且磨损排查时间。

- **`grep` / `rg` 在 Bash 里不可信**（`AGENTS.md` 的首要指针指向本节）。本机 shell 的
  `rg` 是落到 `rtk` 的函数，真正调用报 not found（2026-11-17 实测）；`rtk` 会把多命中
  结果摘要化成「N matches + 剩余见某个 log 文件」（2026-11-19 实测，单文件
  `grep -n '^def '` 也被截断）；`grep -r` 另有中文路径或中文模式下静默 0 命中
  （2026-11-15 实测）。查代码、读日志（check 输出、full 日志判据行）都**用 Grep／Read 工具**——它不经过这层 shim（2026-12-22 #465 收尾：Bash `grep` 对含转义与中文的模式读 full 日志两次
  静默零命中，改 Grep 工具即命中）。
- **裸 `python` / `python3` 落到 WindowsApps 商店存根**：报 `Python was not found`
  （退出码 49），看着像没装 Python，其实只是 PATH 先命中了存根。所有探针、定向
  pytest 与子代理脚本一律用主树 `.venv\Scripts\python.exe` 绝对路径（2026-12-22 #465
  复审两轴各撞一次，靠改走该路径恢复）。
- **`npx vitest` 在本机跑不起来**：本机的 `npx` 先落到一个包 `pnpm` 的 shim，而 pnpm
  不在 PATH 上，报 `Failed to run vitest: program not found`，看着像依赖没装
  （2026-11-27 实测）。带 `--no-install` 即跳过解析、直接执行 `node_modules` 那份；
  或在仓库根跑 `bash scripts/check.sh frontend`。
- **裸 `import minimax_h3_prompt` / `uv run launch.py` 报 `ModuleNotFoundError`**：
  `.venv` 里的 editable 指针 `Lib/site-packages/minimax_h3_prompt.pth` 指向了别处——
  本仓历史上工作树用过 `uv sync`，`.pth` 写的是**那个工作树的 `src`**，工作树删掉后
  指针悬空，主树从未被重装（2026-12-01 #374 实测：`.pth` 指向已删的
  `worktree/ticket-d6fix/src`，整轮会话只能手动加 `PYTHONPATH=$(pwd -W)/src` 兜）。
  **先跑一次 `uv sync`**（README 的启动流程第一步就是指它）：它把包从当前检出重装回来，
  `.pth` 改成主树 `src`，裸 import 即通。判据：`.venv/Scripts/python.exe -c
  "import minimax_h3_prompt"` 不报错，或 `cat` 那个 `.pth` 指向 `…\src` 而非某个
  `worktree/…`。**刚删过工作树之后尤其要查这条**。

## 并行拆票前的对票

`/implement-spec` 按文件簇分组是手工动作，手工分组会漏票：2026-11-03 实测 12 张子票
分三组，漏了 #150，直到文档阶段读「已知缺口」才发现。漏一张票的代价不是少写一段
代码——它可能完全不出现在任何工作树里，直到某个下游文档引用它才暴露。

派发前先对一次集合，**差集非空不许开工**：

```bash
# 全票：父 spec 下 ready-for-agent 的子票（按需替换 label / spec 号）
gh issue list --state open --label ready-for-agent --json number --jq '.[].number' | sort -n > /tmp/all-tickets
# 已映射：把「票号 → 组」写完后，只填票号
printf '%s\n' 145 146 147 148 149 150 151 152 153 154 155 156 | sort -n > /tmp/assigned-tickets
comm -23 /tmp/all-tickets /tmp/assigned-tickets   # 必须为空
```

## 拆票按文件簇串行，大票拆小（retro 2026-12-19，#437 实测）

并行的成本来自文件重叠，不是票之间的依赖。拆票时按文件簇排调度：

- **同文件簇的票串行做**：共享同一份文档或同一核心模块的票（#440/#441/#442 都改
  README/CONTEXT/workbench；#450/#452 都改 `CONTEXT.md`）并行会并发冲突，按票拆回 main
  时需手工取最终文本并用树哈希复核内容保真；改为前一票合入、后一票只读前票产物。
- **文档/配方不跟代码抢同一张票**：超大实现票（#448 一个代理 37 文件/+1599 行、625 次
  工具）在实现期耗尽工具预算、拖长反馈环；新 spec 拆票时把「代码 + 文档/配方」拆成先后
  两半或单独一票。
- **实现代理按文件簇派活**，而不是「一张票一个代理」照抄依赖图：没有任何文件交集的票才并行。

**Why:** 2026-12-19 #437 收尾时 17 张票并行实现，三张文档票与两张数据契约票在
`CONTEXT.md`/`workbench.md` 上互相叠写，按票重放需逐处解冲突并复核树哈希；最大实现票
单个代理跑了 625 次工具调用。

## 子代理 403 恢复（retro 2026-12-13，#400 实测）

子代理出现区域性 403（原文称未计费、其它模型不受影响）时按四步走，不凭失败通知猜进度：

1. **先核工作树**：`git -C worktree/ticket-NN status --short` ＋ `git log --oneline -3`
   ——看未提交改动与分支顶端到底落到哪一步；
2. **再按符号查在跑代理**：同票已有代理在跑就不要重派一份；
3. **恢复原代理续跑**：把 403 原文与「从断点继续、不要重做已完成部分」一并送回同一代理；
4. **恢复后先要状态回报**再继续（已完成什么、还剩什么），再放行后续步骤。

**Why:** 2026-12-12 #400 实测两次 403（`claude-opus-5`、`claude-sonnet-5`）——工作树干净、代理
实际只完成了只读探索；若直接重派新代理会重复烧同一段探索，还可能与在跑代理改同一批文件。

## 拒绝类判据：先问「产生方」知不知道

判据本体已升格到全局 `~/.claude/AGENTS.md`「并行与判据的两条」，本节只留本仓实例：
2026-11-19 #343 —— 解析器加了「base 段边界不得落在镜头切点上」，但 base 规划指令没有
对应句（多参那份反而明写「边界落在切点」），规划几乎必被拒、回退机械拆分又按切点切；
补上指令与出站请求级守卫后才成立。`/implement-spec` 的实现简报里值得带这一句。

## 规格自相矛盾：先停下裁定，别自己选边

票面/spec 内部打架时（2026-11-12 D5 实测两处）：§7 要求概览页显示密钥文件路径并给
「打开目录」入口，§13 又规定只新增一个端点、其余端点不变；「打开目录」在浏览器与
WebView 里都做不到。这类冲突**不要**在实现里自行挑一边，也不要默默扩契约：

1. 用 `AskUserQuestion` 给出 2–3 个具体落法（各自代价写清），让用户裁定；
2. 裁定结果写进代码注释（点名日期与「用户裁定」）与票面证据评论；
3. 复审会把偏离 spec 的地方当缺陷报——裁定记录是它的唯一豁免依据。

## 验收驱动器必须断言「配置来源」

判据本体已升格到全局 `~/.claude/AGENTS.md`「验收脚本必须断言生效配置的来源」，本节只留
本仓实例：2026-11-12 实测 —— `accept_d5.py` 把打包内置模板（旧端点 `api.minimax.cn`）
当成用户配置，白跑一轮真实调用，唯一线索是日志里的 402 端点；事后每条验收脚本
（`scripts/accept_d*.py`）都补了这条断言。

## 集成分支按票拆回 main（/implement-spec 收尾）

集成分支上的提交是「按票陆续合入」的形状（一票可能有多条：实现 + 复审修复），
而 main 要求**一票一次**。拆法是按票分组重放，不是把集成分支整条 ff 过去：

1. `git log --graph --oneline <base>..<integration>` 先认一遍：**跳过合并提交**
   （工作树分支并进来的那个 `Merge branch ...`）；它带进来的另一票改动，在那一票
   自己的分组里重放。
2. `git switch main`，按票的依赖顺序逐组 `git cherry-pick -n <该票的提交...>`，
   再一次性 `git commit -m "type(scope): 摘要（#N）"`。**手动解冲突并 commit 之后，
   先 `git cherry-pick --quit` 再继续下一组**——否则下一条 cherry-pick 直接报
   `cherry-pick is already in progress`（2026-11-13 D7 实测）。
3. 复审修复若落在集成分支末尾（时间上晚于后面的票），仍归到它修的票：作为该票的
   第二提交（`fix(...): ...（#N）`）放在组内，不要改挂到别的票上。
4. 收尾必须内容保真，但**判据只比本 spec 触碰的文件**：先记集成分支的基线提交，
   `git diff --name-only <基线>..<集成分支>` 得到本 spec 的文件清单，逐文件
   `git diff <集成分支> main -- <文件>` 应为空。**不要拿整棵
   `git diff --stat main <集成分支>` 判**——main 在实现期间可能前进（别人合了别的票），
   那个 diff 永远非空（2026-11-13 D7 实测 main 前进两次）。非空说明漏了提交或解冲突
   改坏了内容——停下，不要 push。**比对要排在所有修复提交之后做**：全量炸出一条
   守卫后补的修复提交如果晚于比对，此前「逐字节一致」的结论当场作废，先重做比对
   再删集成分支（2026-11-17 #297 实测：保真比对通过后又落了 wizard 体量修复）。
5. main 上再跑 `scripts/check.sh full` 与 `scripts/check.sh clean`；绿后 push。
   这是整条 spec 的**唯一一次全量**——集成分支上逐票合并只跑 `fast`（2026-11-12 用户
   裁定，旧「每合一张票跑全量」已废）。合并/解冲突的兜底是「第 4 条的逐文件比对」
   ＋跑受影响测试文件。
   删分支时注意：`git branch --merged main` 只覆盖真祖先，cherry-pick 出来的分支
   不是祖先；先用 `git merge-base --is-ancestor <branch> <integration>` 确认它的
   历史已包含在集成分支里，再 `-D`。

停工交接（retro 2026-12-14）：长 spec 跨天停工（用户说「明天再跑」类信号）时，
停工前在 `docs/handoffs/` 落一份交接（分支 tip、已验/未验分栏、续接命令、点名遗留），
不要只靠会话压缩摘要续接——摘要是二手快照，tip 与判据行以盘面实测为准，续接第一步
先 `git log/status` 复核再动。关票后顺带扫探针残留命名（`token.txt` 类会话令牌、
验收脚本的 session/job id 落盘文件）一并删，证据根里的真实会话盘面保留。

## ADR 的写法与引用

2026-11-02（#143 整顿）定下的三条，**新写或改 ADR 时一律遵守**：

| 约定 | 判据 | 守卫 |
|---|---|---|
| 状态行 | 标题下第一段必须是 `> **状态（YYYY-MM-DD 复核）**：…`；**只追加、不覆写**（旧行保留，标「已被下一条取代」）；**每一行** `> **状态（` 都必须是合规标签（复核 / 追加 / 当日 / 更新），其它标签直接红（2026-11-10 #226 实测：只数合规行会放行「状态（…验收）」） | `tests/test_adr_guard.py` |
| 引用写法 | 本仓引用写 `ADR 0019`（空格）或 `docs/adr/0019`；**外部项目的 ADR 写 `ADR-0006`（连字符）**，不参与本仓核对 | 同上 |
| 索引 | **不落静态清单**，需要时 `uv run python scripts/adr_index.py [--status]` 从状态行现生成 | — |

为什么状态行必须机读：27 份里哪份已被取代、哪份已撤除，只有这一行说得清；手写
索引与 27 份文件是同一事实的两处口径，改了 ADR 忘了改索引不会有任何东西报错
（issue #56 的同型）。

**写 ADR 的门槛**：只在「有一个被否决的有力方案」或「未来的读者会问为什么这样」
时写；纯执行细节进代码注释或 issue。ADR 记录的是**决定与为什么**，不是任务日志。

## 需求追溯

```bash
uv run python scripts/ac_trace.py               # 覆盖概览
uv run python scripts/ac_trace.py --issue 141   # 一张票落到哪些文件
```

真实来源是文件本身：本仓约定注释与测试 docstring 里写 `#NNN`。脚本只读注释与
docstring（tokenize + ast），不看普通字符串，因此提示词正文里的 `#1` 不会被当成票号。

它**不是门禁**：乱写票号照样能过。它解决的是「哪张票只有代码、没有测试」——
这类条目以前只能靠人记。

## 模块 → 守卫

```bash
uv run python scripts/module_guards.py src/minimax_h3_prompt/segment_planner.py
uv run python scripts/module_guards.py segment_planner   # 路径 / 点分名 / 裸词干都认
```

改一个模块前想知道「谁在守它、该跑哪些用例」，用它现查，**不建静态表**（#371 的
拷问结论：静态表会与 `MUTATIONS` / `FAST_TESTS` / 模块地图三处重复，且必过期）。
脚本输出两层：

- **高置信**：`scripts/mutation_check.py` 的 `MUTATIONS` 里 `path` 指向它的条目
  （源文件 → 咬它的用例）。这是有机读证据的「守卫」。
- **宽口径**：import 它的测试。**提到 ≠ 真在守**——import 过不代表用例咬得住某个
  改动点，这一层有噪声。

零变异模块的高置信层为空，脚本把它照成**覆盖缺口**；该不该补由 #372 量化，本脚本只
导航、不评判。同 `ac_trace.py`，它**不是门禁**。

## 发布管理

体检 §7 判本仓「发布管理 L1（无 tag / CHANGELOG / 回滚目标）」。补法是最小可用的一套：

| 动作 | 规则 |
|---|---|
| 版本号 | `pyproject.toml` 的 `version`；与 `CHANGELOG.md` 的最新条目一致 |
| 变更记录 | `CHANGELOG.md`（Keep a Changelog 形状）。**按「用户能感知的行为」写**，不抄提交列表 |
| 打标签 | `git tag -a vX.Y.Z -m "…"`，只在用户说「可以发布」之后；推送标签同样等验收 |
| 回滚目标 | 上一个 tag。README 里不写回滚步骤——`git checkout <上一个 tag>` 就是全部 |
| 发布前必过 | `scripts/check.sh full`（已含变异检验）+ `scripts/check.sh clean`；全绿只是前提，不是发布决定 |

用户验收前不 push、不打 tag：这是全局 `~/.claude/AGENTS.md` 的验收门，本文件不覆盖它。
