import { http, HttpResponse } from 'msw'
import { setupServer } from 'msw/node'

import { routeCapabilityRows } from './routeCapabilities'

// 默认放行引导端点：D3-1 起客户端在第一次 API 调用前会取一次启动令牌并缓存，
// 每个用例都重声明一遍只会把真正想测的请求淹没。
const tokenHandler = http.get('http://localhost/api/v1/auth/token', () =>
  HttpResponse.json({ token: 'test-session-token' }),
)

// 首页即会话列表（D4-3）：挂载 App 的用例都会打到列表端点。给一个空列表的默认桩，
// 让「只想测壳」的用例不必各自声明；想测具体数据仍用 server.use 覆盖（优先级更高）。
const emptySessionsHandler = http.get('http://localhost/api/v1/sessions', () =>
  HttpResponse.json({ items: [] }),
)

// 健康资源（D5-3 / #238 起概览页也读它：missing_keys 非空就显示配密钥提示；
// #237 起还读 base_url 显示本地地址，空串 = 未知，默认桩按「未知」给）。
// 默认桩是「密钥齐全」形态；缺密钥的用例自己 server.use 覆盖。
const healthHandler = http.get('http://localhost/api/v1/health', () =>
  HttpResponse.json({
    status: 'ok',
    service: 'minimax-h3-prompt',
    version: '0.1.0',
    data_root: 'D:/app/data',
    config_path: 'D:/app/data/config/agent.yaml',
    env_path: 'C:/Users/tester/AppData/Roaming/MiniMax-H3-prompt/.env',
    missing_keys: [],
    base_url: '',
  }),
)

// 起步澄清问题（#339）：创建表单在提交前总会先问一次。默认桩给空列表——「这个主题
// 不需要澄清」是不展开问答面板的那条路，既有创建用例的行为因此与加澄清之前一致；
// 要测面板的用例自己 server.use 覆盖（优先级更高）。
const emptyClarificationsHandler = http.get('http://localhost/api/v1/clarification-questions', () =>
  HttpResponse.json([]),
)

// 画布比例档（#366）：新建表单选 ref/director 时会拉一次。默认桩给最小一档，
// 只为「不关心画布的用例」放行；选择器用例自己 server.use 覆盖成别的档表，以此
// 证明界面渲染的是服务端数据而不是前端常量。
const minimalCanvasPresetsHandler = http.get('http://localhost/api/v1/canvas-presets', () =>
  HttpResponse.json({
    presets: [
      {
        name: '16:9',
        w_ratio: 16,
        h_ratio: 9,
        sizes: [{ width: 1920, height: 1080 }],
      },
    ],
    canvas_choice_families: ['z_image'],
    fallback_canvases: [{ model: 'z_image', label: 'Z-Image', width: 640, height: 1280 }],
    align: 32,
  }),
)

// 设置页（#392）：挂载 App 并导航到 /settings 的用例会拉一次四份配置。默认桩给
// 「四份都在」的最小形态，让只关心壳或导航的用例不必各自声明；具体内容（缺失文件、
// 保存冲突）由设置页用例自己 server.use 覆盖。
const settingsHandler = http.get('http://localhost/api/v1/settings', () =>
  HttpResponse.json({
    files: [
      {
        name: 'agent',
        path: 'D:/app/config/agent.yaml',
        exists: true,
        content: 'gateway:\n  base_url: http://127.0.0.1:8188\n',
        version: 'sha-agent',
      },
      {
        name: 'image',
        path: 'D:/app/config/image.yaml',
        exists: true,
        content: 'providers:\n  z_image: comfyui\n',
        version: 'sha-image',
      },
      {
        name: 'workflow',
        path: 'D:/app/config/workflow.yaml',
        exists: true,
        content: 'slots:\n  base: base.json\n',
        version: 'sha-workflow',
      },
      {
        name: 'library',
        path: 'D:/app/config/library.yaml',
        exists: true,
        content: 'root: D:/素材库\n',
        version: 'sha-library',
      },
    ],
  }),
)

// 节点清单（#415 / spec #414）：详情页每次挂载都会拉一次，用来把 `job.progress.node`
// 翻成中文。默认桩只放几枚进度用例会打到的节点，其余用例需要具体节点时自己
// server.use 覆盖成更全的表——**标签只在服务端**，前端不再有第二份。
const minimalPipelineNodesHandler = http.get('http://localhost/api/v1/pipeline-nodes', () =>
  HttpResponse.json({
    nodes: [
      {
        code: 'producer',
        label: '制片',
        modes: ['base', 'ref', 'director'],
        chain: 'stage1_mainstream',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'director',
        label: '导演',
        modes: ['base', 'ref', 'director'],
        chain: 'stage1_mainstream',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'screenwriter',
        label: '编剧',
        modes: ['base', 'ref', 'director'],
        chain: 'stage1_mainstream',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'mainstream_shots',
        label: '镜头表定版',
        modes: ['base', 'ref', 'director'],
        chain: 'stage1_mainstream',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'parallel_visual',
        label: '视听设计',
        modes: ['base', 'ref', 'director'],
        chain: 'stage1_mainstream',
        children: ['cinematographer', 'reference_consistency'],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'segment_write',
        label: '第 {n} 段写词',
        modes: ['base', 'ref'],
        chain: 'segment',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
      {
        code: 'segment_validate',
        label: '第 {n} 段校验',
        modes: ['base', 'ref'],
        chain: 'segment',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
      {
        code: 'director_plan',
        label: '段规划',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'director_segment_write',
        label: '段写词',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: false,
        director_modes: [],
      },
      {
        code: 'director_firstframe',
        label: '第 {n} 段首帧词',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
      {
        code: 'director_tailframe',
        label: '第 {n} 段尾帧词',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
      {
        code: 'director_finalize',
        label: '第 {n} 段收尾',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
      {
        code: 'director_rewrite',
        label: '第 {n} 段改词',
        modes: ['director'],
        chain: 'director',
        children: [],
        skip_when: '',
        per_segment: true,
        director_modes: [],
      },
    ],
  }),
)

// 参考素材容量四档（#423）：详情页挂载就拉，默认桩返回官方四数；容量条只读这一份。
const minimalRefCapacityHandler = http.get('http://localhost/api/v1/ref-capacity', () =>
  HttpResponse.json({ picture: 9, video: 3, audio: 3, files: 12 }),
)

// 路线能力表（#463）：新建表单与详情页挂载都会拉一次，默认桩给九行标准表；
// 要测失败/重试、selectable 驱动或描述符字段改值的用例自己 server.use 覆盖。
const routeCapabilitiesHandler = http.get('http://localhost/api/v1/route-capabilities', () =>
  HttpResponse.json({ routes: routeCapabilityRows() }),
)

// MSW 服务器：默认只放行引导端点、空会话列表、健康资源、空澄清问题、最小画布档表、
// 四份设置配置与路线能力表，其余请求由测试用 server.use(...) 逐条注入。
export const server = setupServer(
  tokenHandler,
  emptySessionsHandler,
  healthHandler,
  emptyClarificationsHandler,
  minimalCanvasPresetsHandler,
  settingsHandler,
  minimalPipelineNodesHandler,
  minimalRefCapacityHandler,
  routeCapabilitiesHandler,
)
