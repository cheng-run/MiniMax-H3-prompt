# 前端工程（`frontend/`）

Vue 3 + TypeScript + Vite 单包，与 Python 后端同仓。这里记**环境里查不到、只能踩出来**的东西；
能靠 `frontend/package.json` 的 scripts / 配置文件读到的，不在这里重复。

## 版本矩阵（2026-11-09 实测可用）

| 项 | 值 | 约束 |
|---|---|---|
| Node | 24（`frontend/.node-version`） | CI 用 24；本机 25.x 也能跑 |
| pnpm | 11.7.0（`package.json` 的 `packageManager`） | **一律 `npx pnpm@11.7.0`**，别裸 `npx pnpm`（会去解析不存在的 12.x） |
| Vite / Vitest | Vite **5.4** + Vitest **2.1** | **必须同一 vite 主版本**：vitest@2.1 依赖 `vite ^5`，若应用侧再声明 `vite ^6`，树里会并存 vite5+vite6，`vitest/config` 的 `defineConfig` 与插件类型互斥，`vue-tsc` 报一屏 plugin 类型错 |
| TypeScript / vue-tsc | TS 5.7 + vue-tsc 2.1.10 | 兼容 |
| ESLint | flat config，只取 `pluginVue.configs['flat/essential']` | 排版交给 Prettier；用 `flat/recommended` 会与 Prettier 互相改写（样式类规则） |
| Playwright | 自带 chromium（CI）；本机可 `PW_CHANNEL=chrome` 复用系统 Chrome 免下载 | `playwright.config.ts` 读 `PW_CHANNEL` |

## 本地命令

```bash
cd frontend
npx pnpm@11.7.0 install        # 装依赖（下载由用户执行）
npx --no-install vite build    # 或 npm script: build
npx --no-install vitest run --coverage            # 全量前端用例
npx --no-install vitest run src/path/to/x.spec.ts # 单个文件（改完先跑这个）
PW_CHANNEL=chrome npx --no-install playwright test   # 本机免下载 chromium 跑 E2E
E2E_PORT=8123 PW_CHANNEL=chrome npx --no-install playwright test   # 并行会话各用各的端口
```

- **裸 `npx vitest` 在本机跑不起来**（retro 2026-11-27 实测）：本机的 `npx` 会先落到
  一个包 `pnpm`/`vitest` 的 shim，而 pnpm 不在 PATH 上，结果是
  `rtk: Failed to run vitest: program not found`——看起来像 vitest 没装，其实装了。
  **一律带 `--no-install`**，它跳过解析、直接执行 `frontend/node_modules` 里的那份。
  更省事的入口是仓库根的 `bash scripts/check.sh frontend`（它自己找 node_modules）。

- **端口默认 8000、可用 `E2E_PORT` 覆盖**（retro 2026-11-14）：本仓常并行开多个会话，
  两个 E2E 同时默认 8000 时，后跑的那个会复用别人的服务（错的数据根/桩开关），
  测试挂住且零输出。`serve-e2e.mjs` 把 `E2E_PORT` 透传给 API 的 `H3_PORT`；
  `reuseExistingServer` 恒为 false，端口被占用时当场报错并点名。

纯 Python 提交不跑前端：`scripts/check.sh frontend` 单独跑
`eslint + prettier --check + vue-tsc + e2e 类型`，`scripts/check.sh fast` 只在「前端有改动」时
自动带上它（见 AGENTS.md）。Prettier 那一步与 CI 的 `format:check` 同一条命令
（2026-11-10 #225 retro 补：CI 有、本地没有，main 因此红过好几次）。e2e 的类型
走独立的 `tsconfig.e2e.json`（主 tsconfig 只 include `src/`），Playwright 只转译不查类型，
不补这一层 e2e 就是类型盲区（retro 2026-11-10）。

### EXE 打包与冻结自检（D5-6 / #241）

一条命令完成「前端构建 → PyInstaller 打包 → 产出 zip」（仓库根、Windows）：

```bash
uv run python scripts/build_exe.py
```

产物：`build-exe/MiniMax-H3-prompt/`（onedir）与 `build-exe/MiniMax-H3-prompt.zip`。
**输出目录不叫 `dist/`**——Vite 的产物就在 `frontend/dist`，同名会互相覆盖（spec #235 §9）。

冻结后自检（交付形态是 `--windowed`，没有控制台，报告落文件；退出码即判据）：

```bash
build-exe/MiniMax-H3-prompt/MiniMax-H3-prompt.exe --self-check --data-root build-exe/selfcheck-data
cat build-exe/selfcheck-data/selfcheck.log
```

自检依次验证：冻结环境与包内资源 → ffmpeg 可执行 → 桩管线阶段 1/2（`MINIMAX_FAKE_PIPELINE=1`，
全程真实 HTTP）。CI 的 `exe-build` job 跑的就是这两条命令，并把 zip 传成 artifact。

## 坑（都实测踩过）

- **双 vite 主版本 = 类型灾难**：见上表。修法是把应用侧 vite 降到 `^5.4.0`，**不要**靠 upgrade vitest 硬凑；且 `tsconfig.json` 只 `include` `src/`，让 `vite.config.ts` / `vitest.config.ts` 不参与 `vue-tsc`（跨 vite 副本的类型冲突是假阳性，运行期没问题）。
- **`frontend/pnpm-workspace.yaml` 是 pnpm 11 的构建批准表，不是二级 workspace**：`allowBuilds` 下 `esbuild` / `msw` / `vue-demi` 必须显式为 `true`，否则干净安装不跑它们的 postinstall（esbuild 缺二进制、vue-demi 不切 Vue 版本）。它是单包，不是 `apps/`/`packages/` workspace。
- **jsdom 两处不模拟真实浏览器**：① 不解析相对 URL（`fetch('/api/...')` 在 Node 下报 URL 解析错）——所以 `client.ts` 仅在 `import.meta.env.MODE === 'test'` 给 `baseUrl='http://localhost'`，生产恒为空（同源）；② 不实现 button 的「Enter→click」默认行为——键盘切换用 Playwright E2E 的真实按键验证，组件测试只断言原生 `button` 且 `tabIndex===0`。
- **覆盖率 `include` 必须排除 `*.spec.ts`**：测试文件「跑了就 100% 行覆盖」，混进去等于拿测试自身凑数（`vitest.config.ts` 的 `exclude` 已含 `src/**/*.spec.ts`）。
- **契约媒体类型**：错误响应运行时是 `application/problem+json`，FastAPI 的 `responses={model:...}` 默认却生成 `application/json`——`api/problems.py` 的 `apply_problem_media_type_openapi` 在 app 层改写成 problem+json，使 `/openapi.json` 与入库 `contracts/openapi.json` 同口径。
- **Windows 检出的 `.vue`/`.html` 曾是 CRLF，Prettier 判 LF 必红**：`.gitattributes`
  原先只声明了 `*.ts`/`*.css`/`*.mjs`，`core.autocrlf=true` 下 `.vue`/`.html` 检出成
  CRLF——`prettier --check` 在这 10 个文件上必报，`git status` 还会把它们报成改动而
  `git diff` 为空（2026-11-10 #225 retro 实测）。现已补 `*.vue`/`*.html` 的 `eol=lf`；
  老工作区要 `git add --renormalize .` 或重新检出才会换成 LF。
- **`openapi-fetch` 0.13 的中间件只能事后注册**：`createClient({ middleware: [...] })` 不报错也不生效（被当作 fetch 选项透传），必须 `client.use(middleware)`。2026-11-10 #223 实测：中间件写好、用例照红，翻 `node_modules/openapi-fetch/dist/index.js` 才定位。
- **拉下前端改动后直接一键启动会静默复用旧产物**（#251 的 18 秒 FL2V 验收现场；#275 修复）：
  `frontend/dist`
  落后于源码时，浏览器加载的是上一次构建的界面，脚本一声不吭——对着旧页面排查一个已经
  修掉的 bug。`scripts/start_web.py` 现已按 mtime 自检：源码（入口 HTML、构建配置、包清单、
  依赖清单 `pnpm-lock.yaml` / `pnpm-workspace.yaml`、`tsconfig*.json`、`src/**/*`）比
  `frontend/dist/index.html` 新或产物缺失就重建并打印一行
  原因；`--rebuild` 仍强制重建；依赖缺失只提示 `cd frontend && npx pnpm@11.7.0 install` 并
  非零退出，不自动下载。冻结打包（`scripts/build_exe.py`）**不**接入这套判断，始终从当前
  源码构建。
- **工作树里 vitest 报 `Vitest failed to find the current suite`**：工作树的
  `frontend/node_modules` 是指向主树的目录联接，`node_modules/.vite` 缓存因此两棵树
  共用——一个根跑过之后另一个根再用会拿到错的分析结果，全部用例 0 test 失败。清掉
  `frontend/node_modules/.vite` 再跑即可（缓存会重建；2026-11-11 #232 实测 69 条
  用例全挂、清缓存后全过）。
- **工作树跑 Playwright E2E 要借主树 `.venv`**：`frontend/scripts/serve-e2e.mjs` 按
  工作树根找 `.venv`，用 `scripts/worktree.sh link-venv NN` 建目录联接，收工用
  `unlink-venv` 摘掉；`remove` 会替你摘，但**不要 `rm -rf` 联接**（与 node_modules
  同坑）。

## 视觉改动走 Impeccable（2026-11-25 用户裁定）

前端界面的设计、评审与打磨用 `impeccable` skill，分三段走，**边界不越**：

1. **研究、查原因、出方案：可以调。** `context` / `critique` / `audit` / `shot` 取证、
   读 `PRODUCT.md` 与 `DESIGN.md` 都允许。产出是「**原因 + 办法**」，不是代码。
2. **写代码：必须先有方案且用户同意。** 方案写入（贴对话或进 spec）→ 用户审 →
   **用户手动** `/to-tickets` 拆票。
3. **实现期：前端票可以调 impeccable 改代码。** 方案本身按 impeccable 的语汇定的，
   此时 `/implement` 派出的票用 `polish` / `layout` / `clarify` / `adapt` 执行是合规的。

判「是不是研究」：只读工具、不改任何文件、不建分支；允许产出文档级方案（贴对话里），
不许落盘代码。2026-11-25 的教训——我用 impeccable 研究对了真因，转头就开分支改了
6 个文件（后端契约、新端点、前端生成物、测试），被用户中断并要求回退。

**命令用法**（2026-11-22 首次完整走 animate+polish 时总结）：

- `impeccable context --target <path>` 每会话一次，报 `CONTEXT_STALE` 也**不要重跑**，
  按它的指令走；报 `SURFACE_CONTEXT_AVAILABLE` 时用 `surface-brief read <源文件>` 读一次。
- `impeccable shot <url> --viewport WxH[,WxH] --out <dir>` 取证，桌面+移动两档、浅色深色
  两套主题都要看。**不靠印象判断字号与对比度**，用 `getComputedStyle` 量、WCAG 公式算。
- `impeccable detect --json --changed` 是机械检查，只跑一次，别在概念阶段跑。
- `impeccable motion-capture` **必须给 `--click` 或 `--steps`**，没有「纯页面加载」模式；
  入站动效要自己用 Playwright 逐帧量（`a.pause()` + 手动设 `currentTime`）。
- 详情页 `goto` 用 `waitUntil: "load"`，**不用 `networkidle`**——SSE 长连接让它永不触发。
- `@playwright/test` 只在 `frontend/` 下可解析，从仓库根跑 `node -e` 会 ERR_MODULE_NOT_FOUND。

设计**结论**（哪些动效形态不能做、令牌怎么定）记在根 `DESIGN.md`，别在这里重复。

## 本地跑前后端 + 关服务（Windows）

- **E2E 与已运行服务撞数据根会起不来**：`serve-e2e.mjs` 默认拿仓库根当数据根；本机已有服务占着同一个根时，会因 Windows 命名互斥体报 `[启动失败] 同一个数据目录已经有一个服务在运行`（退出码 3，2026-11-15 #274 实测）。不要杀别人的服务，给 E2E 一个独立数据根：`H3_DATA_ROOT=<仓内 .scratch 下绝对路径> E2E_PORT=8134 PW_CHANNEL=chrome npx --no-install playwright test`，跑完删掉该目录。
- 后端：`python -m minimax_h3_prompt.api` 绑 `127.0.0.1:8000`；前端 dev：`npx vite` 监听 `localhost:5173`（注意是 `::1`，直连 `127.0.0.1:5173` 会拒）。
- **`pkill -f` 杀不掉 uvicorn/node 子进程**（Git Bash 下只杀外壳）：用 `netstat -ano | grep ':8000 .*LISTENING'` 拿 PID，再 `powershell -Command "Stop-Process -Id <PID> -Force"`。杀不掉时对着**旧进程**的响应排错会得出假结论（实测被旧服务误导过一次）。


工作树联接形态下跑 vitest 必须在 `frontend/` 目录内用 `./node_modules/.bin/vitest run <spec>`——在工作树根用主树二进制加绝对 `--root` 会报 `Vitest failed to find the current suite`（`src/test/setup.ts` 的 beforeAll 解析口径问题，2026-12-14 #412 实测）。
