import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { server } from '@/test/server'

import {
  ApiError,
  artifactContentUrl,
  createSession,
  deleteSession,
  getHealth,
  getSession,
  listClarificationQuestions,
  listRouteCapabilities,
  listSessions,
  resetSessionToken,
  reopenSessionAsset,
  startSessionJob,
} from './client'
import type { SessionCreate, SessionDetail, SessionSummary } from './client'

// 测试模式下 baseUrl 固定为 http://localhost（见 client.ts）。
const url = 'http://localhost/api/v1/health'
const tokenUrl = 'http://localhost/api/v1/auth/token'

const okHealth = { status: 'ok', service: 'minimax-h3-prompt', version: '0.1.0' }

beforeEach(() => {
  // 令牌是模块级缓存：每个用例从「没取过」开始，才能数清引导端点被调了几次。
  resetSessionToken()
})

describe('api client', () => {
  it('每次 API 调用都自动带上启动令牌头', async () => {
    let seen: string | null = null
    server.use(
      http.get(url, ({ request }) => {
        seen = request.headers.get('x-workbench-token')
        return HttpResponse.json(okHealth)
      }),
    )

    await getHealth()

    expect(seen).toBe('test-session-token')
  })

  it('启动令牌只取一次，后续调用复用模块内缓存', async () => {
    let tokenCalls = 0
    server.use(
      http.get(tokenUrl, () => {
        tokenCalls += 1
        return HttpResponse.json({ token: 'cached-token' })
      }),
      http.get(url, () => HttpResponse.json(okHealth)),
    )

    await getHealth()
    await getHealth()

    expect(tokenCalls).toBe(1)
  })

  it('取令牌失败不缓存：下一次调用会重新取', async () => {
    let tokenCalls = 0
    server.use(
      http.get(tokenUrl, () => {
        tokenCalls += 1
        return HttpResponse.json(
          { title: '禁止访问', status: 403, detail: 'nope', instance: tokenUrl },
          { status: 403, headers: { 'Content-Type': 'application/problem+json' } },
        )
      }),
      http.get(url, () => HttpResponse.json(okHealth)),
    )

    await expect(getHealth()).rejects.toBeInstanceOf(ApiError)
    await expect(getHealth()).rejects.toBeInstanceOf(ApiError)

    expect(tokenCalls).toBe(2)
  })

  it('成功时解析健康资源', async () => {
    server.use(
      http.get(url, () =>
        HttpResponse.json({ status: 'ok', service: 'minimax-h3-prompt', version: '0.1.0' }),
      ),
    )

    const health = await getHealth()

    expect(health.status).toBe('ok')
    expect(health.service).toBe('minimax-h3-prompt')
    expect(health.version).toBe('0.1.0')
  })

  it('problem+json 错误解析为 ApiError（含 status 与 problem）', async () => {
    server.use(
      http.get(url, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '资源不存在',
            status: 404,
            detail: 'nope',
            instance: '/api/v1/health',
          },
          { status: 404, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const err = (await getHealth().catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(404)
    expect(err.problem?.status).toBe(404)
    expect(err.problem?.title).toBe('资源不存在')
  })

  it('非 JSON 错误兜底为 problem=null', async () => {
    server.use(
      http.get(
        url,
        () =>
          new HttpResponse('bad gateway', {
            status: 502,
            headers: { 'Content-Type': 'text/plain' },
          }),
      ),
    )

    const err = (await getHealth().catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(502)
    expect(err.problem).toBeNull()
  })

  it('网络错误兜底为 status=0、problem=null', async () => {
    server.use(http.get(url, () => HttpResponse.error()))

    const err = (await getHealth().catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(0)
    expect(err.problem).toBeNull()
  })
})

// 会话资源的端到端请求形状（#230）：list / create / get / start-job 都走生成客户端，
// 路径与查询、幂等头必须由这里钉住——组件不自己拼 URL。
const summaryFixture: SessionSummary = {
  session_id: 'sess-1',
  status: 'running',
  mode: 'base',
  variant: 'FL2VA',
  plot: '雨夜旧信',
  revision: 1,
  legacy: false,
  created_at: '2026-11-11T00:00:00Z',
  updated_at: '2026-11-11T00:01:00Z',
}

const detailFixture: SessionDetail = {
  session_id: 'sess-1',
  status: 'running',
  mode: 'base',
  variant: 'FL2VA',
  plot: '雨夜旧信',
  revision: 1,
  legacy: false,
  created_at: '2026-11-11T00:00:00Z',
  updated_at: '2026-11-11T00:01:00Z',
  last_event_seq: 3,
  brief: {
    mode: 'base',
    variant: 'FL2VA',
    duration: 5,
    style: 'Cinematic',
    language: 'Chinese',
    plot: '雨夜旧信',
    clarifications: '',
    draft: '',
    director_mode: 'off',
    director_node_id: '',
    director_cache_name: '',
    director_continuity_mode: '',
  },
}

const createBody: SessionCreate = {
  mode: 'base',
  plot: '雨夜旧信',
  duration: 5,
  variant: 'FL2VA',
  style: 'Cinematic',
  language: 'Chinese',
  clarifications: '',
  draft: '',
}

describe('api client 会话资源', () => {
  beforeEach(() => {
    resetSessionToken()
  })

  it('listSessions 传 limit/cursor 并解析分页', async () => {
    let query: URLSearchParams | null = null
    server.use(
      http.get('http://localhost/api/v1/sessions', ({ request }) => {
        query = new URL(request.url).searchParams
        return HttpResponse.json({ items: [summaryFixture], next_cursor: 'next-1' })
      }),
    )

    const page = await listSessions({ limit: 20, cursor: 'cursor-1' })

    expect(query!.get('limit')).toBe('20')
    expect(query!.get('cursor')).toBe('cursor-1')
    expect(page.items).toHaveLength(1)
    expect(page.items[0].session_id).toBe('sess-1')
    expect(page.next_cursor).toBe('next-1')
  })

  it('listSessions 不带参数时不发送查询串', async () => {
    let query: URLSearchParams | null = null
    server.use(
      http.get('http://localhost/api/v1/sessions', ({ request }) => {
        query = new URL(request.url).searchParams
        return HttpResponse.json({ items: [] })
      }),
    )

    const page = await listSessions()

    expect([...query!.keys()]).toEqual([])
    expect(page.items).toEqual([])
  })

  it('createSession 发送完整 brief 与 Idempotency-Key', async () => {
    let idempotencyKey: string | null = null
    let body: unknown = null
    server.use(
      http.post('http://localhost/api/v1/sessions', async ({ request }) => {
        idempotencyKey = request.headers.get('idempotency-key')
        body = await request.json()
        return HttpResponse.json(detailFixture, { status: 201 })
      }),
    )

    const created = await createSession(createBody, 'create-key-1')

    expect(idempotencyKey).toBe('create-key-1')
    expect(body).toMatchObject({
      mode: 'base',
      plot: '雨夜旧信',
      duration: 5,
      variant: 'FL2VA',
    })
    expect(created.session_id).toBe('sess-1')
  })

  it('getSession 走深链路径并解析详情', async () => {
    let pathname = ''
    server.use(
      http.get('http://localhost/api/v1/sessions/sess-1', ({ request }) => {
        pathname = new URL(request.url).pathname
        return HttpResponse.json(detailFixture)
      }),
    )

    const detail = await getSession('sess-1')

    expect(pathname).toBe('/api/v1/sessions/sess-1')
    expect(detail.status).toBe('running')
    expect(detail.brief.duration).toBe(5)
  })

  it('startSessionJob 投递 /jobs 并带幂等键', async () => {
    let idempotencyKey: string | null = null
    let method = ''
    server.use(
      http.post('http://localhost/api/v1/sessions/sess-1/jobs', ({ request }) => {
        idempotencyKey = request.headers.get('idempotency-key')
        method = request.method
        return HttpResponse.json(
          {
            job_id: 'job-1',
            status: 'running',
            kind: 'advance',
            started_at: '2026-11-11T00:00:00Z',
            finished_at: '',
            cancel_requested: false,
          },
          { status: 202 },
        )
      }),
    )

    const job = await startSessionJob('sess-1', 'job-key-1')

    expect(method).toBe('POST')
    expect(idempotencyKey).toBe('job-key-1')
    expect(job.job_id).toBe('job-1')
  })

  // 产物下载（D4-7）：下载走 content 端点原样落盘，`<a download>` 由浏览器自己发
  // 请求、只带 Cookie——所以 URL 必须与其它媒体同源约定，且**不带凭据**（ADR 0033）。
  // 产物标识含会话斜杠：逐段编码后仍保留路径分隔（与 {artifact_id:path} 一致）。
  it('artifactContentUrl 指向 content 端点并保留会话路径分隔', () => {
    expect(artifactContentUrl('sess-1/video-prompt.md')).toBe(
      'http://localhost/api/v1/artifacts/sess-1/video-prompt.md/content',
    )
    expect(artifactContentUrl('主题 摘要/GEN001/summary-zh.md')).toBe(
      'http://localhost/api/v1/artifacts/%E4%B8%BB%E9%A2%98%20%E6%91%98%E8%A6%81/GEN001/summary-zh.md/content',
    )
  })

  // 换一张图（#279 US11 / #282）：素材标识含会话斜杠，生成客户端把它编码成 %2F，
  // 服务端解码后按 {asset_id:path} 路由；幂等键挡双击。
  it('reopenSessionAsset 把素材标识编码进路径并带幂等键', async () => {
    let seenUrl = ''
    let seenKey: string | null = null
    server.use(
      http.post('http://localhost/api/v1/sessions/sess-1/assets/:assetId/reopen', ({ request }) => {
        seenUrl = request.url
        seenKey = request.headers.get('idempotency-key')
        return HttpResponse.json({
          item_id: 'item-reopen',
          kind: 'asset_image',
          status: 'pending',
          created_at: '2026-11-15T00:00:00Z',
          resolved_at: '',
          reason: '',
          asset_index: 1,
        })
      }),
    )

    const item = await reopenSessionAsset('sess-1', 'sess-1/aaaaaaaaaaaaaaaa', 'reopen-key-1')

    expect(seenUrl).toBe(
      'http://localhost/api/v1/sessions/sess-1/assets/sess-1%2Faaaaaaaaaaaaaaaa/reopen',
    )
    expect(seenKey).toBe('reopen-key-1')
    expect(item.asset_index).toBe(1)
  })
})

// 起步澄清问题（#339 / spec #332 E1）：提问发生在建会话之前，端点是独立路径。
// 这里钉住请求形状（topic 必带、limit 只在给了才发）与响应解析，组件不自己拼 URL。
describe('api client 澄清问题', () => {
  beforeEach(() => {
    resetSessionToken()
  })

  it('listClarificationQuestions 只发 topic 时查询串没有 limit', async () => {
    let query: URLSearchParams | null = null
    server.use(
      http.get('http://localhost/api/v1/clarification-questions', ({ request }) => {
        query = new URL(request.url).searchParams
        return HttpResponse.json(['窗在人物哪一侧？', '人物面朝哪边？'])
      }),
    )

    const questions = await listClarificationQuestions('雨夜旧信')

    expect(query!.get('topic')).toBe('雨夜旧信')
    // 省略 limit 时服务端回落到配置（pipeline.max_clarification_rounds）；
    // 带一个 `limit=undefined` 会被服务端 422。
    expect(query!.has('limit')).toBe(false)
    expect(questions).toEqual(['窗在人物哪一侧？', '人物面朝哪边？'])
  })

  it('listClarificationQuestions 显式 limit 时进查询串', async () => {
    let query: URLSearchParams | null = null
    server.use(
      http.get('http://localhost/api/v1/clarification-questions', ({ request }) => {
        query = new URL(request.url).searchParams
        return HttpResponse.json([])
      }),
    )

    await listClarificationQuestions('雨夜旧信', 0)

    expect(query!.get('limit')).toBe('0')
  })

  it('生成失败时透出 502 的 problem（前端据此降级而不是当成空列表）', async () => {
    server.use(
      http.get('http://localhost/api/v1/clarification-questions', () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '澄清问题生成失败',
            status: 502,
            detail: '网关超时',
            instance: '/api/v1/clarification-questions',
            code: 'clarification_generation_failed',
          },
          { status: 502, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const err = (await listClarificationQuestions('雨夜旧信').catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(502)
    expect(err.problem?.code).toBe('clarification_generation_failed')
  })
})

// 会话删除（#391 / spec #388）：DELETE 走 #389 已落地的生成契约，成功 204 空体。
// 服务端忙碌回 409 problem+json，客户端统一抛 ApiError——组件靠它显示问题详情。
describe('api client 会话删除', () => {
  const deleteUrl = 'http://localhost/api/v1/sessions/sess-1'

  it('DELETE 命中会话路径并带启动令牌，204 正常返回', async () => {
    let seen: string | null = null
    let method = ''
    server.use(
      http.delete(deleteUrl, ({ request }) => {
        seen = request.headers.get('x-workbench-token')
        method = request.method
        return new HttpResponse(null, { status: 204 })
      }),
    )

    await deleteSession('sess-1')

    expect(method).toBe('DELETE')
    expect(seen).toBe('test-session-token')
  })

  it('409 忙碌时抛 ApiError，问题详情可读', async () => {
    server.use(
      http.delete(deleteUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '会话忙',
            status: 409,
            detail: '会话有任务在跑，暂时不能删除',
            instance: deleteUrl,
            code: 'session_busy',
          },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const err = (await deleteSession('sess-1').catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(409)
    expect(err.problem?.detail).toBe('会话有任务在跑，暂时不能删除')
  })
})

// 路线能力表（#463 / spec #455）：前端五处消费方都靠这份只读描述符取值。
// 这里钉住请求路径、令牌注入与错误透出，组件不自己拼 URL 或复制路线表。
describe('api client 路线能力表', () => {
  const capabilitiesUrl = 'http://localhost/api/v1/route-capabilities'

  it('GET 命中只读端点并带启动令牌，响应原样返回九行描述符', async () => {
    let seen: string | null = null
    let method = ''
    server.use(
      http.get(capabilitiesUrl, ({ request }) => {
        seen = request.headers.get('x-workbench-token')
        method = request.method
        return HttpResponse.json({
          routes: [
            {
              mode: 'base',
              variant: 'T2VA',
              director_mode: '',
              selectable: true,
              post_stage1_flow: 'base_complete',
              stage1_mainstream_surface: true,
              requires_opening_still: false,
              segment_prompt_family: 'base',
              emits_asset_prompts: false,
              uses_asset_ledger: false,
              frame_variant: 'T2VA',
              emits_frame_prompts: false,
              emits_per_shot_first_frames: false,
              root_frame_redo_frames: [],
              shot_prompt_frame_variant: 'T2VA',
              uses_refs: false,
              min_refs: 0,
            },
          ],
        })
      }),
    )

    const body = await listRouteCapabilities()

    expect(method).toBe('GET')
    expect(seen).toBe('test-session-token')
    expect(body.routes).toHaveLength(1)
    expect(body.routes[0].post_stage1_flow).toBe('base_complete')
  })

  it('服务端失败时抛 ApiError，问题详情可读', async () => {
    server.use(
      http.get(capabilitiesUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '路线能力表读取失败',
            status: 503,
            detail: '服务暂时不可用',
            instance: '/api/v1/route-capabilities',
            code: 'route_capabilities_unavailable',
          },
          { status: 503, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const err = (await listRouteCapabilities().catch((e: unknown) => e)) as ApiError

    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(503)
    expect(err.problem?.detail).toBe('服务暂时不可用')
  })
})
