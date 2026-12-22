import createClient from 'openapi-fetch'
import type { Middleware } from 'openapi-fetch'

import type { components, paths } from './generated'

// 从 OpenAPI 契约导出的类型，不手写第二份模型（D1 spec §7.2）。
export type Health = components['schemas']['HealthResponse']
export type ProblemDetail = components['schemas']['ProblemDetail']
export type ProblemFieldError = components['schemas']['ProblemFieldError']
export type AuthToken = components['schemas']['AuthTokenResponse']
// 会话资源（D4-3）：列表/详情/创建/起任务全部走生成契约，组件不手写模型。
export type SessionSummary = components['schemas']['SessionSummary']
export type SessionDetail = components['schemas']['SessionDetail']
export type SessionPage = components['schemas']['SessionPage']
export type SessionCreate = components['schemas']['SessionCreate']
export type JobSummary = components['schemas']['JobSummary']
// 审查面（D4-5）与素材（D4-6）：形状都从契约导出，组件不手写模型。
export type ActionItemOut = components['schemas']['ActionItemOut']
export type ArtifactInfo = components['schemas']['ArtifactInfo']
// 长片分段（D6）：段列表形状同样来自契约，组件不手写模型。
export type SegmentOut = components['schemas']['SegmentOut']
export type ActionItemResolve = components['schemas']['ActionItemResolve']
export type RevisionIn = components['schemas']['RevisionIn']
export type Asset = components['schemas']['Asset']
// 素材台账摘要（D7）：语义名 / 类型 / 编号 / 素材标识，形状来自契约。
export type RefOut = components['schemas']['RefOut']
// 画布比例档（#364 / spec #363）：形状同样来自契约，选择器不手写第二份模型。
export type CanvasPresets = components['schemas']['CanvasPresetsOut']
export type CanvasRatioPreset = components['schemas']['RatioPresetOut']
export type CanvasSize = components['schemas']['CanvasSizeOut']
// 设置页（#392 / spec #388 设置端点）：四份非密钥配置的原文读写形状全部来自契约。
export type SettingsFile = components['schemas']['SettingsFile']
export type SettingsList = components['schemas']['SettingsList']
export type SettingsPutResponse = components['schemas']['SettingsPutResponse']
export type RollbackItem = components['schemas']['RollbackItem']
// 节点清单（#415 / spec #414）：进度条节点名、中文标签、所属模式、并行子项与条件
// 跳过判据全部来自后端链定义，前端只渲染、不手抄（形状同样来自契约）。
export type PipelineNode = components['schemas']['PipelineNodeOut']
export type PipelineNodes = components['schemas']['PipelineNodesOut']
// 进度完成态（#416 / spec #414 共享章）：后端快照的逐节点状态与应跑总数。
// 刷新页面从这份快照恢复，不靠事件流补发的「最近一条进度」猜。
export type SessionProgress = components['schemas']['SessionProgressOut']
export type ProgressNodeState = components['schemas']['ProgressNodeOut']
// 参考素材容量四档（#423）：数字只读契约下发的 ``RefCapacityOut``，前端不再镜像
// 一份字面量——镜像那份改常量时不会跟着变，容量条会显示过期的上限。
export type RefCapacity = components['schemas']['RefCapacityOut']
// 路线能力表（#463 / spec #455）：五处消费方都只读端点下发的描述符，不再各自
// 维护导演台模式清单、开场首帧集合、mode 判断副本或根帧重出 JSON 表。
export type RouteCapability = components['schemas']['RouteCapabilityOut']
export type RouteCapabilities = components['schemas']['RouteCapabilitiesOut']

/**
 * 统一 API 错误。组件只处理这一种错误，不各自识别 FastAPI 默认的 ``detail``。
 * ``status = 0`` 表示网络层失败（连不上服务），此时 ``problem`` 为 ``null``。
 */
export class ApiError extends Error {
  readonly status: number
  readonly problem: ProblemDetail | null

  constructor(status: number, problem: ProblemDetail | null) {
    super(problem?.title ?? (status === 0 ? '网络错误，无法连接服务' : '请求失败'))
    this.name = 'ApiError'
    this.status = status
    this.problem = problem
  }
}

async function readProblem(response: Response): Promise<ProblemDetail | null> {
  const contentType = response.headers.get('content-type') ?? ''
  // 只有 JSON 形态（含 application/problem+json）才解析；其他一律安全兜底为 null。
  if (!contentType.includes('json')) {
    return null
  }
  try {
    return (await response.json()) as ProblemDetail
  } catch {
    return null
  }
}

// 在 fetch 层统一拦截失败：非 2xx 解析 problem+json 抛 ApiError；网络失败抛
// status=0。成功响应原样交给 openapi-fetch 解析（类型来自契约）。这样错误处理只
// 有一处，组件拿到的永远是 ApiError。
const errorHandlingFetch: typeof fetch = async (input, init) => {
  let response: Response
  try {
    response = await fetch(input, init)
  } catch {
    throw new ApiError(0, null)
  }
  if (!response.ok) {
    throw new ApiError(response.status, await readProblem(response))
  }
  return response
}

// 浏览器里同源访问，baseUrl 留空；调用使用生成文件里的完整路径（含 /api/v1）。
// vitest（jsdom）里没有同源 origin，相对 URL 无法解析，因此仅在测试模式给一个固定
// base——生产构建 MODE 不是 'test'，baseUrl 仍为空。
const baseUrl = import.meta.env.MODE === 'test' ? 'http://localhost' : ''

// 启动令牌（D3-1）：每进程一份，只存在服务端内存里；页面打开后取一次，缓存在模块内。
// 它挡的是跨站页面，不是本机进程（ADR 0033）——所以这里不做「保密」，只做「自动带上」。
let sessionToken: string | null = null
let tokenInFlight: Promise<string> | null = null

async function fetchSessionToken(): Promise<string> {
  // 引导端点走裸 fetch：它自己不需要令牌，走 errorHandlingFetch 只会绕回来。
  const response = await fetch(`${baseUrl}/api/v1/auth/token`, { cache: 'no-store' })
  if (!response.ok) {
    throw new ApiError(response.status, await readProblem(response))
  }
  const body = (await response.json()) as Partial<AuthToken>
  if (typeof body.token !== 'string' || body.token.length === 0) {
    throw new ApiError(0, null)
  }
  return body.token
}

/**
 * 取（或复用）本页面的启动令牌。并发调用共享同一次请求，成功后一直复用。
 *
 * 注意：服务重启后旧令牌失效，而缓存里仍是**成功取到的**旧值——页面需要刷新
 * （或由调用方 `resetSessionToken()`）才会重新引导。失败不缓存，下一次调用重试。
 */
export function ensureSessionToken(): Promise<string> {
  if (sessionToken !== null) {
    return Promise.resolve(sessionToken)
  }
  if (tokenInFlight === null) {
    tokenInFlight = fetchSessionToken()
      .then((token) => {
        sessionToken = token
        return token
      })
      .finally(() => {
        tokenInFlight = null
      })
  }
  return tokenInFlight
}

/** 清掉模块内缓存；用例用它模拟「新页面」或「服务重启」，生产代码不调用。 */
export function resetSessionToken(): void {
  sessionToken = null
  tokenInFlight = null
}

// 所有 API 调用自动带凭据（fetch / SSE 走请求头；媒体元素靠引导端点下发的 Cookie）。
const attachToken: Middleware = {
  async onRequest({ request }) {
    request.headers.set('X-Workbench-Token', await ensureSessionToken())
  },
}

export const apiClient = createClient<paths>({ baseUrl, fetch: errorHandlingFetch })
// 本仓锁的 openapi-fetch 0.13 不接受构造参数里的 middleware，只能事后注册。
apiClient.use(attachToken)

export async function getHealth(): Promise<Health> {
  const { data } = await apiClient.GET('/api/v1/health')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/** 会话列表分页参数（服务端默认 limit=50，上限 200）。 */
export interface ListSessionsParams {
  limit?: number
  cursor?: string | null
}

/**
 * 取一页会话。分页游标由服务端下发的不透明串持有，前端只原样回传。
 *
 * 只把有值的键放进查询串：不传参数时不应出现 `?limit=undefined`（服务端会 422）。
 */
export async function listSessions(params: ListSessionsParams = {}): Promise<SessionPage> {
  const query: { limit?: number; cursor?: string } = {}
  if (params.limit !== undefined) {
    query.limit = params.limit
  }
  if (params.cursor !== undefined && params.cursor !== null) {
    query.cursor = params.cursor
  }
  const { data } = await apiClient.GET('/api/v1/sessions', { params: { query } })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 建会话。`idempotencyKey` 必传：同一个键配同一个请求体只会建出一条会话（防双击）。
 */
export async function createSession(
  body: SessionCreate,
  idempotencyKey: string,
): Promise<SessionDetail> {
  const { data } = await apiClient.POST('/api/v1/sessions', {
    body,
    params: { header: { 'Idempotency-Key': idempotencyKey } },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 会话事件的流地址（D4 spec §6.2）。事件流不走生成客户端（它只管 JSON 请求/响应），
 * 但同源前缀与测试 base 必须与 API 客户端同一份约定，所以 URL 在这里拼。
 *
 * 会话标识含斜杠（`<slug>/GEN001`），逐段编码后仍保留路径分隔——与 `:path` 参数一致。
 */
export function sessionEventsUrl(sessionId: string): string {
  const encoded = encodeSessionPath(sessionId)
  return `${baseUrl}/api/v1/sessions/${encoded}/events`
}

/** 取会话快照：工作台唯一的数据源（spec §6.1），刷新即重拉。 */
export async function getSession(sessionId: string): Promise<SessionDetail> {
  const { data } = await apiClient.GET('/api/v1/sessions/{session_id}', {
    params: { path: { session_id: sessionId } },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 删掉整个会话目录（#389 端点 / spec #388 会话删除）。
 *
 * 成功 204 空体；404 表示会话已不存在（调用方按「目标已达成」处理，不弹错），
 * 409 表示会话有任务在跑（problem+json 的 detail 直接展示）。方法与路径形状都来自
 * 生成契约，不手写第二份请求模型；会话标识含斜杠，编码交给 openapi-fetch。
 */
export async function deleteSession(sessionId: string): Promise<void> {
  await apiClient.DELETE('/api/v1/sessions/{session_id}', {
    params: { path: { session_id: sessionId } },
  })
}

/**
 * 读四份设置文件原文（#390 端点 / spec #388 设置页）。
 *
 * 页面只经契约里的 `name` 取块键与保存路径，不自己拼文件路径；顺序由服务端固定，
 * 前端不重排——重排会让四块的位置随实现漂移。单份缺失也在列表里（exists=false、
 * 空内容、空版本），页面据此显示「将新建此文件」。
 */
export async function listSettings(): Promise<SettingsList> {
  const { data } = await apiClient.GET('/api/v1/settings')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 保存一份设置原文（#390 端点 / ADR 0044）。
 *
 * `version` 是读回时的 SHA-256 内容版本：与服务端现盘不一致会回 409 且一字不写，
 * 页面据此提供「重新加载磁盘内容」。错误统一由 `ApiError` 抛出，组件按
 * `err.status`（409 / 422 / 507）与 `err.problem?.detail` 分流——不在这里提前
 * 分类，否则错误文案会在客户端与服务端各有一份口径。
 */
export async function saveSetting(
  name: string,
  content: string,
  version: string,
): Promise<SettingsPutResponse> {
  const { data } = await apiClient.PUT('/api/v1/settings/{name}', {
    params: { path: { name } },
    body: { content, version },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 起一次 `advance` 任务。幂等键挡住重复点击产生的第二条任务；重复提交同键只会重放。
 *
 * `retryFrom`（#417「从此节点重试」）：非空时请求带 `{"retry_from": …}`，落点就是
 * 失败节点本身——服务端从该节点截断续跑（已完成不重跑），链外回 409
 * `retry_node_not_in_chain`。不传时不带 body，与既有 advance 逐字一致。
 */
export async function startSessionJob(
  sessionId: string,
  idempotencyKey: string,
  retryFrom?: string,
): Promise<JobSummary> {
  const trimmed = (retryFrom ?? '').trim()
  const { data } = await apiClient.POST('/api/v1/sessions/{session_id}/jobs', {
    params: {
      path: { session_id: sessionId },
      header: { 'Idempotency-Key': idempotencyKey },
    },
    ...(trimmed ? { body: { retry_from: trimmed } } : {}),
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 请求取消（D4 spec §6.3）：**协作式**——接口 202 只表示「已登记」，任务要在当前
 * 节点跑完后才停。界面文案不许承诺立即停止（ADR 0032）。
 */
export async function cancelSessionJob(sessionId: string, jobId: string): Promise<JobSummary> {
  const { data } = await apiClient.POST('/api/v1/sessions/{session_id}/jobs/{job_id}/cancel', {
    params: { path: { session_id: sessionId, job_id: jobId } },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 取起步澄清问题（#339 / spec #332 E1）。
 *
 * 提问发生在**建会话之前**——会话还没有标识，所以端点是独立路径而不是会话子资源。
 * `limit` 省略时服务端回落到 `pipeline.max_clarification_rounds`；这里不给默认值，
 * 否则前端会成为条数配置的第二处口径。生成失败回 502 problem+json，由统一错误拦截
 * 抛 `ApiError`——前端靠状态码区分「没有问题」（空数组）与「生成失败」（降级提示）。
 */
export async function listClarificationQuestions(topic: string, limit?: number): Promise<string[]> {
  const query: { topic: string; limit?: number } = { topic }
  if (limit !== undefined) {
    query.limit = limit
  }
  const { data } = await apiClient.GET('/api/v1/clarification-questions', {
    params: { query },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 取画布比例档与兜底画布（#364 / spec #363）：只读，不建会话。
 *
 * 表单渲染选择器只用这一份数据，不复制比例档表——否则以后加一档比例时界面与后端
 * 推导就会分家（spec US19）。`canvas_choice_families` 说明哪几档会被问画布。
 */
export async function listCanvasPresets(): Promise<CanvasPresets> {
  const { data } = await apiClient.GET('/api/v1/canvas-presets')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 取节点清单（#415 / spec #414）：进度条节点名与中文标签的唯一来源。
 *
 * 只读、与会话无关；前端据它把 `job.progress.node` 翻成中文，不再维护手抄标签表。
 */
export async function listPipelineNodes(): Promise<PipelineNodes> {
  const { data } = await apiClient.GET('/api/v1/pipeline-nodes')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 取参考素材容量四档（#423）：只读、与会话无关。
 *
 * 容量数字的唯一真源是后端 ``ref_capacity`` 四个常量；前端只渲染下发数、不镜像
 * 字面量（镜像改常量不会跟）。整片层与逐段层两层判定仍在后端，本端点只下发数字。
 */
export async function listRefCapacity(): Promise<RefCapacity> {
  const { data } = await apiClient.GET('/api/v1/ref-capacity')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 取路线能力表（#463 / spec #455）：九行描述符的唯一来源。
 *
 * 只读、与会话无关；路线选择器、进度判断、素材台账判断与根帧重出矩阵都从这里取，
 * 不保留本地常量兜底——端点失败时由调用方显示错误与重试，而不是猜一份路线表继续。
 */
export async function listRouteCapabilities(): Promise<RouteCapabilities> {
  const { data } = await apiClient.GET('/api/v1/route-capabilities')
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/** 会话标识本身含斜杠（`<slug>/GEN001`）：逐段编码后仍保留路径分隔。 */
function encodeSessionPath(identifier: string): string {
  return identifier.split('/').map(encodeURIComponent).join('/')
}

/**
 * 素材的媒体地址（D3 §4.5）：`<img>` / `<video>` / `<audio>` 由浏览器自己发请求，
 * 挂不上自定义头，只认 `/auth/token` 顺带下发的 `wb_session` Cookie。
 * 凭据不进 URL；URL 与测试 base 跟其余端点共用同一份约定。
 */
export function assetMediaUrl(assetId: string): string {
  return `${baseUrl}/api/v1/media/${encodeSessionPath(assetId)}`
}

/**
 * 产物的下载地址（D4 spec §10）：下载 = content 端点原样落盘。
 *
 * `<a download>` 由浏览器自己发请求，挂不上自定义头，只能靠 `/auth/token` 顺带下发的
 * `wb_session` Cookie（与素材媒体同一份约定，ADR 0033）；URL 里也不放凭据。
 * 产物标识同样带会话斜杠，逐段编码后保留路径分隔（端点参数是 `{artifact_id:path}`）。
 */
export function artifactContentUrl(artifactId: string): string {
  return `${baseUrl}/api/v1/artifacts/${encodeSessionPath(artifactId)}/content`
}

/**
 * 诊断包的下载地址（D5-4 / #239，spec #235 §8.2）。
 *
 * 与 `artifactContentUrl` 同一份约定：`<a download>` 由浏览器自己发请求、挂不上自定义
 * 头，只能靠 `/auth/token` 顺带下发的 `wb_session` Cookie（ADR 0033）；URL 里不放凭据。
 * 文件名由服务端的 `Content-Disposition` 给（版本 + 生成时刻），前端不自己拼。
 */
export function diagnosticsBundleUrl(): string {
  return `${baseUrl}/api/v1/diagnostics/bundle`
}

/**
 * 上传一份素材（复用 D3 端点，D4-AC13 / D7 §4.2）。
 *
 * 走裸 fetch 而不是 `apiClient.POST`：生成的 multipart 类型把 `file` 声明成字符串
 * （format: binary），真正要发的是 `FormData`；用 openapi-fetch 得靠一个占位 body
 * 加 bodySerializer 绕过类型。这里复用同一份错误拦截与令牌注入，返回形状仍由契约
 * 类型约束。
 *
 * `name` 带上即登记参考素材（会话内唯一、起跑后拒绝）；不传则按普通素材上传
 * （素材图与段视频回交走这条）。
 */
export async function uploadSessionAsset(
  sessionId: string,
  file: File,
  name?: string,
): Promise<Asset> {
  const form = new FormData()
  form.append('file', file)
  if (name !== undefined) {
    form.append('name', name)
  }
  const response = await errorHandlingFetch(
    `${baseUrl}/api/v1/sessions/${encodeSessionPath(sessionId)}/assets`,
    {
      method: 'POST',
      headers: { 'X-Workbench-Token': await ensureSessionToken() },
      body: form,
    },
  )
  return (await response.json()) as Asset
}

/**
 * 删掉一条参考素材（D7 §4.2）。`assetId` 与媒体地址同形（`<会话标识>/<哈希>`），
 * 端点因此是 `/sessions/{会话}/assets/{素材标识}`，两段都保留路径分隔。
 * 成功是 204 空体；失败由统一错误拦截抛 `ApiError`。
 */
export async function deleteSessionAsset(sessionId: string, assetId: string): Promise<void> {
  await errorHandlingFetch(
    `${baseUrl}/api/v1/sessions/${encodeSessionPath(sessionId)}/assets/${encodeSessionPath(assetId)}`,
    {
      method: 'DELETE',
      headers: { 'X-Workbench-Token': await ensureSessionToken() },
    },
  )
}

/**
 * 读文本产物全文（D4 spec §7）。端点按产物形态分流：文本走 ``text/plain``（1 MiB 上限），
 * 媒体走字节 + Range；审查面只读文本，所以这里显式要 ``text``——生成客户端默认按
 * JSON 解析，纯文本会被当成坏 JSON 直接抛错。
 */
export async function getArtifactContent(artifactId: string): Promise<string> {
  const { data } = await apiClient.GET('/api/v1/artifacts/{artifact_id}/content', {
    params: { path: { artifact_id: artifactId } },
    parseAs: 'text',
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}
/**
 * 提交人工决定（D4 spec §8 / §9）。审查待办收 `decision`，帧待办收 `frames`；
 * 帧链通过审查时服务端不建任务，202 的响应体因此可能是 `null`（不是错误）。
 * 幂等键可选：审查卡带键挡双击，帧提交卡自身已禁用重复提交。
 */
export async function resolveActionItem(
  sessionId: string,
  itemId: string,
  body: ActionItemResolve,
  idempotencyKey?: string,
): Promise<JobSummary | null> {
  const { data } = await apiClient.POST(
    '/api/v1/sessions/{session_id}/action-items/{item_id}/resolve',
    {
      params: {
        path: { session_id: sessionId, item_id: itemId },
        ...(idempotencyKey ? { header: { 'Idempotency-Key': idempotencyKey } } : {}),
      },
      body,
    },
  )
  return data ?? null
}

/**
 * 把一条**已通过**的段打回，重建下一步（D7 §5.5 / #258；D8 §11 / #265）。
 *
 * 两条路线语义不同构：ref 空意见只换本段视频（段词与段内参考素材子集不动，重交后重过
 * 双闸门），返回新挂出的 `segment_video` 待办；ref 带意见（#425）只换画面正文、保留面
 * 逐字断言，成功后只废本段并挂新待办，响应是改词 job 摘要（``ref_rewrite`` kind）；
 * 导演台是级联（第 N..末段作废并删缓存），按需词由服务端随后的段任务重生成，所以**没有待办可立刻返回**——响应体是
 * `null`，刷新交给快照/SSE。幂等键挡双击。带意见改词（#397 后端 / #398 前端；#425 ref）时
 * `feedback` 进请求体，响应体是改词 job 摘要（失败原因在该 job 的 ``detail`` 里）；`feedback` 为空时**不带请求体**，与 #397 之前的请求逐字
 * 一致（空意见＝原词重掷）。base 会话请求这个端点会得到 409
 * `segment_resubmit_unsupported`，级联路径越界是 400 `cache_out_of_root`，都由统一
 * 错误拦截抛 `ApiError`。
 */
export async function reopenSegment(
  sessionId: string,
  index: number,
  idempotencyKey: string,
  feedback = '',
): Promise<ActionItemOut | JobSummary | null> {
  // 用户原话进请求前只收两端空白：后端受理时同样 strip，空/纯空白一律按空意见走原级联。
  const trimmed = feedback.trim()
  const { data } = await apiClient.POST('/api/v1/sessions/{session_id}/segments/{index}/reopen', {
    params: {
      path: { session_id: sessionId, index },
      header: { 'Idempotency-Key': idempotencyKey },
    },
    // 只有非空意见才带 body：这是「空意见行为与本票前一致」的唯一判据。
    ...(trimmed ? { body: { feedback: trimmed } } : {}),
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data ?? null
}

/**
 * 把一件**已定稿**的参考素材打回，重挂这一件的交图待办（#279 US11 / #282）。
 *
 * 只在素材循环进行中、且这一件已经定稿时才成立：路线不是 ref（导演台 r2v 的件是
 * 起跑前传的参考图）、循环已结束、已放弃或还没定稿，服务端一律 409
 * （`asset_reopen_unsupported` / `asset_not_reopenable`），由统一错误拦截抛
 * `ApiError`，组件按 `problem.detail` 说话。`assetId` 与媒体地址同形
 * （`<会话标识>/<哈希>`），生成客户端会把斜杠编码成 `%2F`，服务端解码后按
 * `{asset_id:path}` 路由。返回按这一件重挂出的 `ActionItemOut`。
 */
export async function reopenSessionAsset(
  sessionId: string,
  assetId: string,
  idempotencyKey?: string,
): Promise<ActionItemOut> {
  const { data } = await apiClient.POST('/api/v1/sessions/{session_id}/assets/{asset_id}/reopen', {
    params: {
      path: { session_id: sessionId, asset_id: assetId },
      ...(idempotencyKey ? { header: { 'Idempotency-Key': idempotencyKey } } : {}),
    },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}

/**
 * 把一件已定稿的 r2v 参考素材换成新正本，只废引用它的段（#434）。
 *
 * 新正本先走普通素材上传（``uploadSessionAsset`` 不带语义名），这里只收它的
 * ``asset_id``；完整哈希由服务端按盘上正本算，客户端不带——两条路各算一份
 * 就分家了。替换是循环**之外**的粗动作，与循环内的「换一张图」
 * （``reopenSessionAsset``）分码：路线不对（非导演台 r2v）、循环没走完、这一件
 * 还没定稿一律 409（``asset_replace_unsupported``），新正本不是图片或与现行
 * 同内容 422（``asset_image_invalid``），文案全部来自 `problem.detail`、点名
 * 这件语义名。响应是替换作业摘要；补写与重打的进度看 job/SSE。
 */
export async function replaceDirectorAsset(
  sessionId: string,
  assetId: string,
  newAssetId: string,
  idempotencyKey?: string,
): Promise<JobSummary> {
  const { data } = await apiClient.POST('/api/v1/sessions/{session_id}/assets/{asset_id}/replace', {
    params: {
      path: { session_id: sessionId, asset_id: assetId },
      ...(idempotencyKey ? { header: { 'Idempotency-Key': idempotencyKey } } : {}),
    },
    body: { new_asset_id: newAssetId },
  })
  if (data === undefined) {
    throw new ApiError(0, null)
  }
  return data
}
