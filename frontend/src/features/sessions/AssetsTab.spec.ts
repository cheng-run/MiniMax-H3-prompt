import { enableAutoUnmount, flushPromises } from '@vue/test-utils'
import { mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken, uploadSessionAsset } from '@/api/client'
import { routeCapabilityRows } from '@/test/routeCapabilities'
import { server } from '@/test/server'
import type { ActionItemOut, Asset, RefOut } from '@/api/client'

import AssetsTab from './AssetsTab.vue'
import {
  ROUTE_FLOW_DIRECTOR_STAGE2_PACK,
  ROUTE_FLOW_REF_ASSET_SEGMENT,
  findRouteCapability,
} from './routeCapabilities'

// 素材分区的用例只关心「渲染出什么、点了发什么」；依赖的 API 用 MSW 逐条注入。
enableAutoUnmount(afterEach)

const uploadUrl = 'http://localhost/api/v1/sessions/sess-1/assets'

function makeAsset(overrides: Partial<Asset> = {}): Asset {
  return {
    asset_id: 'sess-1/aaaaaaaaaaaaaaaa',
    name: '素材.png',
    kind: 'image',
    bytes: 1024,
    created_at: '2026-11-11T00:00:00Z',
    ...overrides,
  }
}

function makeRef(overrides: Partial<RefOut> = {}): RefOut {
  return {
    name: '橘猫',
    kind: 'picture',
    number: 1,
    asset_id: 'sess-1/aaaaaaaaaaaaaaaa',
    status: 'pending',
    source: 'derived',
    ...overrides,
  }
}

/** 未交图的派生行：台账里有名字与编号，但还没有正本（asset_id 为空）。 */
function derivedRef(number: number, name: string, overrides: Partial<RefOut> = {}): RefOut {
  return makeRef({ number, name, asset_id: '', status: 'pending', source: 'derived', ...overrides })
}

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

// 容量四档来自契约（#423）：夹具给定下发数，组件只渲染、不镜像字面量。
const CAPACITY = { picture: 9, video: 3, audio: 3, files: 12 }

// #463：素材台账与替换入口只看端点下发的路线能力描述符；这里用测试桩行表按
// 路线身份取回描述符，避免再把 mode/directorMode 字面量塞进组件当第二份口径。
function capabilityFor(route: string, variant = 'T2VA', directorMode = '') {
  const capability = findRouteCapability(routeCapabilityRows(), { route, variant, directorMode })
  if (capability === null) {
    throw new Error(`测试夹具缺少路线描述符：${route}/${variant}/${directorMode}`)
  }
  return capability
}

beforeEach(() => resetSessionToken())

describe('AssetsTab 素材列表与预览', () => {
  it('按类型渲染预览：图片 <img>、视频 <video>、音频 <audio>，且不提供删除', async () => {
    const assets = [
      makeAsset({ asset_id: 'sess-1/img000000000000', name: 'first.png', kind: 'image' }),
      makeAsset({ asset_id: 'sess-1/vid000000000000', name: 'clip.webm', kind: 'video' }),
      makeAsset({ asset_id: 'sess-1/aud000000000000', name: 'voice.mp3', kind: 'audio' }),
    ]
    const wrapper = mount(AssetsTab, {
      props: { sessionId: 'sess-1', assets },
    })
    await settle()

    // 媒体请求走 Cookie 认证的媒体端点；src 里只带素材标识，不带令牌（ADR 0033）。
    const image = wrapper.find('img')
    expect(image.exists()).toBe(true)
    expect(image.attributes('src')).toBe('http://localhost/api/v1/media/sess-1/img000000000000')
    expect(image.attributes('alt')).toBe('first.png')

    const video = wrapper.find('video')
    expect(video.exists()).toBe(true)
    expect(video.attributes('src')).toBe('http://localhost/api/v1/media/sess-1/vid000000000000')

    const audio = wrapper.find('audio')
    expect(audio.exists()).toBe(true)
    expect(audio.attributes('src')).toBe('http://localhost/api/v1/media/sess-1/aud000000000000')

    // 三种素材名都在列表里；D4-AC13 明确不提供删除。
    for (const name of ['first.png', 'clip.webm', 'voice.mp3']) {
      expect(wrapper.text()).toContain(name)
    }
    expect(wrapper.findAll('button').some((button) => button.text().includes('删除'))).toBe(false)
  })

  it('空列表给出提示，不渲染媒体元素', async () => {
    const wrapper = mount(AssetsTab, {
      props: { sessionId: 'sess-1', assets: [] },
    })
    await settle()

    expect(wrapper.text()).toContain('还没有素材')
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('video').exists()).toBe(false)
    expect(wrapper.find('audio').exists()).toBe(false)
  })
})

describe('AssetsTab 上传（不走台账）', () => {
  it('选文件即上传到 D3 端点，成功后通知父组件刷新快照', async () => {
    let uploads = 0
    server.use(
      http.post(uploadUrl, () => {
        uploads += 1
        return HttpResponse.json(makeAsset({ name: '新素材.png' }), { status: 201 })
      }),
    )
    const wrapper = mount(AssetsTab, {
      props: { sessionId: 'sess-1', assets: [] },
    })

    const input = wrapper.find('input[type="file"]')
    const file = new File([new Uint8Array([1, 2, 3])], '新素材.png', { type: 'image/png' })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await settle()

    expect(uploads).toBe(1)
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })

  it('上传失败显示 role=alert 且不通知刷新', async () => {
    server.use(
      http.post(uploadUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '不支持的素材类型',
            status: 415,
            detail: '魔数不在白名单',
            instance: uploadUrl,
          },
          { status: 415, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )
    const wrapper = mount(AssetsTab, {
      props: { sessionId: 'sess-1', assets: [] },
    })

    const input = wrapper.find('input[type="file"]')
    const file = new File([new Uint8Array([9, 9, 9])], 'bad.bin', {
      type: 'application/octet-stream',
    })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await settle()

    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
    expect(wrapper.emitted('refresh')).toBeUndefined()
  })
})

describe('AssetsTab ref 三态（#283）', () => {
  it('created：没有上传框与语义名输入，只写「阶段 1 完成后会列出 N 件」', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'created',
        phase: 'created',
        assets: [],
        refs: [],
      },
    })
    await settle()

    expect(wrapper.find('[data-testid="assets-guidance"]').text()).toContain(
      '阶段 1 完成后这里会列出本片需要的',
    )
    // 起跑前不收图（#279）：上传框、语义名输入、容量条都不该出现。
    expect(wrapper.find('input[type="file"]').exists()).toBe(false)
    expect(wrapper.find('input[name="name"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="参考素材容量"]').exists()).toBe(false)
  })

  it('asset_loop：列出全部 N 行，当前件指向待办卡，放弃件没有图', async () => {
    const refs = [
      derivedRef(1, '红裙女孩', { asset_id: 'sess-1/pass000000000001', status: 'passed' }),
      derivedRef(2, '旧木船', { status: 'abandoned' }),
      derivedRef(3, '码头'),
      derivedRef(4, '海雾'),
    ]
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        currentNumber: 3,
        assets: [makeAsset({ asset_id: 'sess-1/pass000000000001', name: '红裙女孩.png' })],
        refs,
      },
    })
    await settle()

    const rows = wrapper.findAll('.asset-list .asset')
    expect(rows).toHaveLength(4)
    expect(rows.map((row) => row.attributes('data-number'))).toEqual(['1', '2', '3', '4'])

    // 已定稿：缩略图 + 「已定稿」。
    expect(rows[0]!.attributes('data-status')).toBe('passed')
    expect(rows[0]!.find('img').exists()).toBe(true)
    expect(rows[0]!.text()).toContain('已定稿')

    // 已放弃：显示「已放弃」，且不画缩略图（这一件永远不会有正本）。
    expect(rows[1]!.attributes('data-status')).toBe('abandoned')
    expect(rows[1]!.text()).toContain('已放弃')
    expect(rows[1]!.find('img').exists()).toBe(false)

    // 当前件：既没定稿也没放弃的第一件，且能直接跳到待办卡。
    expect(rows[2]!.attributes('data-current')).toBe('true')
    expect(rows[2]!.text()).toContain('正在等你交图')
    expect(rows[3]!.attributes('data-current')).toBeUndefined()
    expect(rows[3]!.text()).toContain('还没轮到')
    expect(wrapper.findAll('.asset__goto')).toHaveLength(1)

    await wrapper.find('.asset__goto').trigger('click')
    expect(wrapper.emitted('gotoReview')).toHaveLength(1)
  })

  it('当前件带着上轮差异时，说的是「校对没过」而不是「等你交图」', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        currentNumber: 1,
        currentReason: '[偏差] 1 处：灯罩颜色不符',
        assets: [],
        refs: [derivedRef(1, '红裙女孩')],
      },
    })
    await settle()

    const row = wrapper.find('.asset-list .asset')
    expect(row.text()).toContain('校对没过，等你重交')
    expect(row.text()).not.toContain('正在等你交图')
  })

  it('已交图待校对的那件显示「校对中」，且不再算「在等你交」', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'asset_loop',
        assets: [],
        refs: [
          derivedRef(1, '红裙女孩', { status: 'registered', asset_id: 'sess-1/a000000000000001' }),
          derivedRef(2, '码头'),
        ],
      },
    })
    await settle()

    const rows = wrapper.findAll('.asset-list .asset')
    expect(rows[0]!.text()).toContain('校对中')
    expect(rows[0]!.attributes('data-current')).toBeUndefined()
    expect(wrapper.find('.asset__goto').exists()).toBe(false)
  })

  it('asset_loop：放弃件不算「当前件」，指针落在它后面那件上', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        currentNumber: 3,
        assets: [],
        refs: [
          derivedRef(1, '红裙女孩', { status: 'passed', asset_id: 'sess-1/a000000000000001' }),
          derivedRef(2, '旧木船', { status: 'abandoned' }),
          derivedRef(3, '码头'),
        ],
      },
    })
    await settle()

    const rows = wrapper.findAll('.asset-list .asset')
    expect(rows[1]!.attributes('data-current')).toBeUndefined()
    expect(rows[2]!.attributes('data-current')).toBe('true')
    expect(rows[2]!.text()).toContain('正在等你交图')
  })

  it('整个 ref 分区没有任何改名改号入口（只读）', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        assets: [],
        refs: [derivedRef(1, '红裙女孩')],
      },
    })
    await settle()

    // 语义名与编号由资产图词决定：不给输入框、不给改号按钮、不给上传口。
    expect(wrapper.findAll('input')).toHaveLength(0)
    expect(wrapper.find('[data-testid="assets-readonly"]').text()).toContain('只读')
    for (const forbidden of ['改名', '重命名', '改编号', '删除']) {
      expect(wrapper.findAll('button').some((button) => button.text().includes(forbidden))).toBe(
        false,
      )
    }
  })

  it('循环结束：列出 N 行与容量条，不再有当前件', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'after',
        capacity: CAPACITY,
        assets: [],
        refs: [
          derivedRef(1, '红裙女孩', { status: 'passed', asset_id: 'sess-1/a000000000000001' }),
          derivedRef(2, '旧木船', { status: 'passed', asset_id: 'sess-1/a000000000000002' }),
          makeRef({
            kind: 'video',
            number: 1,
            name: '运镜参考',
            asset_id: 'sess-1/v000000000000001',
            status: 'registered',
            source: 'uploaded',
          }),
        ],
      },
    })
    await settle()

    expect(wrapper.find('[data-testid="assets-summary"]').text()).toContain('本片共 2 件参考素材')
    expect(wrapper.find('[data-testid="assets-summary"]').text()).toContain('已定稿 2 件')
    expect(wrapper.find('.asset__goto').exists()).toBe(false)
    expect(wrapper.findAll('.asset[data-current="true"]')).toHaveLength(0)
    expect(wrapper.find('[aria-label="参考素材容量"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('运镜参考')
  })

  it('零资产：循环结束态说明本片没有参考素材，不报没有素材', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'after',
        assets: [],
        refs: [],
      },
    })
    await settle()

    expect(wrapper.find('[data-testid="assets-summary"]').text()).toContain('本片没有参考素材')
    expect(wrapper.text()).not.toContain('本会话还没有素材')
  })
})

describe('AssetsTab 生图档位（#292）', () => {
  it('台账每一行显示自己的档位；旧行缺字段时说「未知」', async () => {
    const refs = [
      derivedRef(1, '红裙女孩', {
        image_model: 'qwen',
        image_model_label: 'Qwen-Image 2.1',
      }),
      derivedRef(2, '旧木船', { image_model: 'moss', image_model_label: 'MOSS-Image' }),
      derivedRef(3, '码头'), // #292 之前落的行：没有档位字段。
    ]
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        assets: [],
        refs,
      },
    })
    await settle()

    const labels = wrapper.findAll('[data-testid="asset-model-label"]')
    expect(labels.map((label) => label.text())).toEqual([
      '生图档：Qwen-Image 2.1',
      '生图档：MOSS-Image',
      '生图档：未知',
    ])
  })

  it('视频/音频行没有「生图档」这回事，不摆这一行', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'awaiting_human',
        phase: 'after',
        assets: [],
        refs: [
          derivedRef(1, '红裙女孩', { image_model: 'qwen', image_model_label: 'Qwen-Image 2.1' }),
          makeRef({ kind: 'video', number: 1, name: '片头', status: 'passed' }),
          makeRef({ kind: 'audio', number: 1, name: '旁白', status: 'passed' }),
        ],
      },
    })
    await settle()

    expect(wrapper.findAll('[data-testid="asset-model-label"]')).toHaveLength(1)
  })
})

describe('AssetsTab ref 容量条（#283 AC4）', () => {
  it('任一档超限即红，并点名超的是哪一档', async () => {
    const pictures = Array.from({ length: 10 }, (_, index) =>
      derivedRef(index + 1, `图${index}`, {
        asset_id: `sess-1/p${index}`,
        status: 'passed',
      }),
    )
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'after',
        capacity: CAPACITY,
        assets: [],
        refs: pictures,
      },
    })

    const picture = wrapper.find('[data-kind="picture"]')
    expect(picture.attributes('data-over')).toBe('true')
    expect(picture.classes()).toContain('capacity__over')
    expect(picture.text()).toContain('10/9')
    // 总文件 10/12 仍未超：12 是独立上限，不是三型之和。
    expect(wrapper.find('[data-kind="files"]').attributes('data-over')).toBe('false')
    const hint = wrapper.find('.capacity-hint')
    expect(hint.text()).toContain('图 10/9')
    // 只说超的那一档：没超的档不该出现在点名文案里。
    expect(hint.text()).not.toContain('视频')
  })

  it('已放弃的行不计入用量（它们永远不会有正本）', async () => {
    const refs = Array.from({ length: 9 }, (_, index) =>
      derivedRef(index + 1, `图${index}`, { asset_id: `sess-1/p${index}`, status: 'passed' }),
    )
    refs.push(derivedRef(10, '画不出的猫', { status: 'abandoned' }))
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'after',
        capacity: CAPACITY,
        assets: [],
        refs,
      },
    })

    const picture = wrapper.find('[data-kind="picture"]')
    expect(picture.text()).toContain('9/9')
    expect(picture.attributes('data-over')).toBe('false')
    expect(wrapper.find('.capacity-hint').exists()).toBe(false)
  })

  it('容量契约未拉到时容量条不渲染（#423：不拿前端默认数顶替）', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('ref'),
        status: 'running',
        phase: 'after',
        assets: [],
        refs: [makeRef({ number: 1 })],
      },
    })

    expect(wrapper.find('.capacity').exists()).toBe(false)
  })
})

describe('AssetsTab 导演台 r2v：与 ref 同口径的派生台账（2026-12-17 修正）', () => {
  it('created：零素材即可起跑，没有上传框/语义名/容量条，只给阶段 1 派生引导', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('director', 'T2VA', 'r2v'),
        status: 'created',
        phase: 'created',
        capacity: CAPACITY,
        assets: [],
        refs: [],
      },
    })
    await settle()

    expect(wrapper.find('[data-testid="assets-guidance"]').text()).toContain(
      '阶段 1 完成后这里会列出本片需要的',
    )
    expect(wrapper.find('input[type="file"]').exists()).toBe(false)
    expect(wrapper.find('input[name="name"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="参考素材容量"]').exists()).toBe(false)
  })

  it('asset_loop：列出阶段 1 派生的行，当前件指到待办卡，不摆上传与删除', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('director', 'T2VA', 'r2v'),
        status: 'awaiting_human',
        phase: 'asset_loop',
        currentNumber: 1,
        capacity: CAPACITY,
        assets: [],
        refs: [derivedRef(1, '桩素材1'), derivedRef(2, '桩素材2')],
      },
    })
    await settle()

    expect(wrapper.find('input[type="file"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="参考素材容量"]').exists()).toBe(true)
    const rows = wrapper.findAll('.asset-list .asset')
    expect(rows).toHaveLength(2)
    expect(rows[0]!.text()).toContain('桩素材1')
    expect(rows[0]!.attributes('data-current')).toBe('true')
    expect(rows[0]!.text()).toContain('正在等你交图')
    expect(rows[1]!.text()).toContain('picture 2')
    expect(wrapper.findAll('button').some((button) => button.text().includes('删除'))).toBe(false)
    expect(wrapper.findAll('button').some((button) => button.text().includes('替换素材'))).toBe(
      false,
    )
  })

  it('after 零素材：说明本片没有参考素材', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        capability: capabilityFor('director', 'T2VA', 'r2v'),
        status: 'running',
        phase: 'after',
        capacity: CAPACITY,
        assets: [],
        refs: [],
      },
    })
    await settle()

    expect(wrapper.find('[data-testid="assets-summary"]').text()).toContain('本片没有参考素材')
    expect(wrapper.text()).not.toContain('本会话还没有素材')
  })

  it('t2v/i2v/fl2v 没有台账：不显示语义名输入与容量条', async () => {
    for (const directorMode of ['t2v', 'i2v', 'fl2v']) {
      const wrapper = mount(AssetsTab, {
        props: {
          sessionId: 'sess-1',
          capability: capabilityFor('director', 'T2VA', directorMode),
          status: 'created',
          assets: [makeAsset({ name: '镜头.png' })],
          refs: [],
        },
      })
      await settle()

      expect(wrapper.find('input[name="name"]').exists()).toBe(false)
      expect(wrapper.find('[aria-label="参考素材容量"]').exists()).toBe(false)
      expect(wrapper.text()).toContain('镜头.png')
    }
  })
})

describe('AssetsTab 上传客户端（语义名随 multipart 发出）', () => {
  it('语义名随 multipart 一起发出（FormData 层）', async () => {
    // jsdom 的 FormData 与 Node fetch 的 undici 不是同一个实现，请求体在 MSW 里读不
    // 出来；这里拦 fetch 直接看最终交给它的 FormData，判据仍在客户端行为上。
    const original = globalThis.fetch
    const bodies: FormData[] = []
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/api/v1/auth/token')) {
        return new Response(JSON.stringify({ token: 'token' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      bodies.push(init?.body as FormData)
      return new Response(JSON.stringify(makeAsset({ name: '橘猫.png' })), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      })
    }) as typeof fetch
    try {
      await uploadSessionAsset(
        'sess-1',
        new File([new Uint8Array([1])], '橘猫.png', { type: 'image/png' }),
        '橘猫',
      )
    } finally {
      globalThis.fetch = original
    }

    expect(bodies).toHaveLength(1)
    expect(bodies[0].get('name')).toBe('橘猫')
    expect((bodies[0].get('file') as File).name).toBe('橘猫.png')
  })
})

describe('AssetsTab 换一张图（#279 US11 / #282）', () => {
  // 生成客户端把素材标识里的斜杠编码成 %2F（服务端解码后再按 {asset_id:path} 路由），
  // MSW 的 `:assetId` 正好匹配这一整段；这里连带钉住「发出去的是哪个标识」。
  const reopenUrl = 'http://localhost/api/v1/sessions/sess-1/assets/:assetId/reopen'

  function makeReopenedItem(overrides: Partial<ActionItemOut> = {}): ActionItemOut {
    return {
      item_id: 'item-reopen',
      kind: 'asset_image',
      status: 'pending',
      created_at: '2026-11-15T00:00:00Z',
      resolved_at: '',
      reason: '',
      asset_index: 1,
      ...overrides,
    }
  }

  it('循环中已定稿行提供「换一张图」，POST 打回端点并通知刷新', async () => {
    const calls: { url: string; key: string | null; body: string }[] = []
    server.use(
      http.post(reopenUrl, async ({ request }) => {
        calls.push({
          url: request.url,
          key: request.headers.get('idempotency-key'),
          body: await request.text(),
        })
        return HttpResponse.json(makeReopenedItem())
      }),
    )
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'asset_loop',
        refs: [
          derivedRef(1, '橘猫', { asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' }),
          derivedRef(2, '台灯'),
        ],
      },
    })

    // 只有已定稿那一行有出口：还没轮到的那件没有可换的图。
    const buttons = wrapper.findAll('button').filter((button) => button.text() === '换一张图')
    expect(buttons).toHaveLength(1)
    await buttons[0].trigger('click')
    await settle()

    expect(calls).toHaveLength(1)
    expect(calls[0].url).toContain('/assets/sess-1%2Faaaaaaaaaaaaaaaa/reopen')
    expect(calls[0].key).toBeTruthy()
    expect(calls[0].body).toBe('')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })

  it('循环结束后不再提供换图入口（后端也会拒）', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'after',
        refs: [derivedRef(1, '橘猫', { asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' })],
      },
    })

    expect(wrapper.findAll('button').some((button) => button.text() === '换一张图')).toBe(false)
  })

  it.each([
    [
      'asset_reopen_unsupported',
      '素材循环已经结束：换图会让注入卡与段内子集和这份台账对不上，那属于循环之外的动作。',
    ],
    [
      'asset_not_reopenable',
      '第 1 件已经放弃：放弃件没有图可换，要么在修订里改词重跑，要么让它保持无图。',
    ],
  ])('%s 的拒绝把后端原因原样显示出来', async (code, detail) => {
    server.use(
      http.post(reopenUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '不能换图',
            status: 409,
            code,
            detail,
            instance: '',
          },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'asset_loop',
        refs: [derivedRef(1, '橘猫', { asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' })],
      },
    })

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '换一张图')!
      .trigger('click')
    await settle()

    expect(wrapper.find('[data-testid="reopen-error"]').text()).toContain(detail)
    // 两种拒绝各有出路，不许统一成「操作失败」。
    expect(wrapper.text()).not.toContain('请求失败，请稍后重试。')
    expect(wrapper.emitted('refresh')).toBeUndefined()
  })
})

describe('AssetsTab 素材替换（#434）', () => {
  // 生成客户端把素材标识里的斜杠编码成 %2F，MSW 的 `:assetId` 把这一整段吃下。
  const replaceUrl = 'http://localhost/api/v1/sessions/sess-1/assets/:assetId/replace'

  function r2vProps() {
    return {
      sessionId: 'sess-1',
      assets: [] as Asset[],
      capability: capabilityFor('director', 'T2VA', 'r2v'),
      status: 'awaiting_human',
      refs: [
        makeRef({ name: '橘猫', number: 1, asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' }),
        makeRef({ name: '台灯', number: 2, asset_id: 'sess-1/bbbbbbbbbbbbbbbb', status: 'passed' }),
      ],
    }
  }

  it('r2v 已定稿行提供「替换素材」，选文件后先上传新正本再调替换端点', async () => {
    const order: string[] = []
    let replaceBody = ''
    server.use(
      http.post(uploadUrl, () => {
        order.push('upload')
        return HttpResponse.json(makeAsset({ asset_id: 'sess-1/cccccccccccccccc' }), {
          status: 201,
        })
      }),
      http.post(replaceUrl, async ({ request }) => {
        order.push('replace')
        replaceBody = await request.text()
        return HttpResponse.json({
          job_id: 'job-replace',
          kind: 'asset_replace',
          status: 'running',
          started_at: '2026-12-14T00:00:00Z',
        })
      }),
    )
    const wrapper = mount(AssetsTab, { props: r2vProps() })

    const buttons = wrapper.findAll('button').filter((button) => button.text() === '替换素材')
    expect(buttons).toHaveLength(2)
    // 触发第一行的隐藏 input：jsdom 里点钮只是 click()，改走 change 事件直达处理函数。
    const input = wrapper.find('li.asset[data-number="1"] input[type="file"][hidden]')
    expect(input.exists()).toBe(true)
    const file = new File(['fake-png'], 'cat-new.png', { type: 'image/png' })
    Object.defineProperty(input.element as HTMLInputElement, 'files', { value: [file] })
    await input.trigger('change')
    await settle()

    // 两步顺序：先落普通素材拿到新正本标识，再同号替换（编号不动由后端保证）。
    expect(order).toEqual(['upload', 'replace'])
    expect(JSON.parse(replaceBody)).toEqual({ new_asset_id: 'sess-1/cccccccccccccccc' })
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })

  it('替换被拒时把后端点名文案原样显示出来', async () => {
    const detail = '「橘猫」（第 1 件，编号 <Picture 1>）当前是 registered，还没定稿。'
    server.use(
      http.post(uploadUrl, () =>
        HttpResponse.json(makeAsset({ asset_id: 'sess-1/cccccccccccccccc' }), { status: 201 }),
      ),
      http.post(replaceUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '不能替换',
            status: 409,
            code: 'asset_replace_unsupported',
            detail,
            instance: '',
          },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )
    const wrapper = mount(AssetsTab, { props: r2vProps() })

    const input = wrapper.find('li.asset[data-number="1"] input[type="file"][hidden]')
    const file = new File(['fake-png'], 'cat-new.png', { type: 'image/png' })
    Object.defineProperty(input.element as HTMLInputElement, 'files', { value: [file] })
    await input.trigger('change')
    await settle()

    expect(wrapper.find('[data-testid="replace-error"]').text()).toContain(detail)
    expect(wrapper.text()).not.toContain('请求失败，请稍后重试。')
    expect(wrapper.emitted('refresh')).toBeUndefined()
  })

  it('非 r2v 路线不摆替换入口', async () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('director', 'T2VA', 't2v'),
        status: 'awaiting_human',
        refs: [makeRef({ asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' })],
      },
    })
    expect(wrapper.findAll('button').some((button) => button.text() === '替换素材')).toBe(false)
  })
})

describe('AssetsTab 台账判断只读路线能力描述符（#463）', () => {
  it('uses_asset_ledger 翻转决定是否渲染派生台账与上传框', async () => {
    const withoutLedger = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: { ...capabilityFor('ref'), uses_asset_ledger: false },
        phase: 'asset_loop',
        capacity: CAPACITY,
        refs: [derivedRef(1, '橘猫')],
      },
    })
    await settle()
    // 描述符关掉台账后，组件不得再凭「ref 路线名」按老常量猜回台账形态。
    expect(withoutLedger.find('[aria-label="参考素材容量"]').exists()).toBe(false)
    expect(withoutLedger.find('input[type="file"]').exists()).toBe(true)

    const withLedger = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: { ...capabilityFor('director', 'T2VA', 't2v'), uses_asset_ledger: true },
        phase: 'asset_loop',
        capacity: CAPACITY,
        refs: [derivedRef(1, '橘猫')],
      },
    })
    await settle()
    expect(withLedger.find('[aria-label="参考素材容量"]').exists()).toBe(true)
    expect(withLedger.find('input[type="file"]').exists()).toBe(false)
  })

  it('换图与替换入口分别随 post_stage1_flow 翻转，不再看 route/directorMode 字面量', async () => {
    const reopen = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: {
          ...capabilityFor('director', 'T2VA', 'r2v'),
          post_stage1_flow: ROUTE_FLOW_REF_ASSET_SEGMENT,
        },
        phase: 'asset_loop',
        status: 'awaiting_human',
        capacity: CAPACITY,
        refs: [derivedRef(1, '橘猫', { asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' })],
      },
    })
    await settle()
    const reopenButtons = reopen.findAll('button').filter((button) => button.text() === '换一张图')
    expect(reopenButtons).toHaveLength(1)
    expect(reopen.findAll('button').some((button) => button.text() === '替换素材')).toBe(false)

    const replace = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: {
          ...capabilityFor('ref'),
          post_stage1_flow: ROUTE_FLOW_DIRECTOR_STAGE2_PACK,
        },
        phase: 'asset_loop',
        status: 'awaiting_human',
        capacity: CAPACITY,
        refs: [derivedRef(1, '橘猫', { asset_id: 'sess-1/aaaaaaaaaaaaaaaa', status: 'passed' })],
      },
    })
    await settle()
    expect(replace.findAll('button').some((button) => button.text() === '换一张图')).toBe(false)
    expect(replace.findAll('button').filter((button) => button.text() === '替换素材')).toHaveLength(
      1,
    )
  })
})

// ---------------------------------------------------------------------------
// 已决议素材卡的回执（#286 复审 F）
// ---------------------------------------------------------------------------

function makeItem(overrides: Partial<ActionItemOut> = {}): ActionItemOut {
  return {
    item_id: 'item-1',
    kind: 'asset_image',
    status: 'resolved',
    created_at: '2026-11-15T00:00:00Z',
    resolved_at: '2026-11-15T00:01:00Z',
    reason: '',
    decision: 'accept_image_facts',
    asset_index: 1,
    ...overrides,
  }
}

describe('AssetsTab 已决议素材卡的回执', () => {
  it('最近一张已决议卡的非空 reason 带件号、语义名与决议标签显示出来', () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'asset_loop',
        refs: [derivedRef(1, '橘猫', { status: 'passed' }), derivedRef(2, '台灯')],
        actionItems: [
          makeItem({
            reason: '已按图改文案：1 处偏差按图中实见改在素材画面事实里；已按图补入 1 条。',
          }),
        ],
      },
    })

    const receipt = wrapper.find('[data-testid="asset-receipt"]')
    expect(receipt.exists()).toBe(true)
    expect(receipt.text()).toContain('第 1 件')
    expect(receipt.text()).toContain('「橘猫」')
    expect(receipt.text()).toContain('（按图改文案）')
    expect(receipt.text()).toContain('已按图补入 1 条')
  })

  it('没有已决议回执（只有待决卡或空 reason）时不显示', () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'asset_loop',
        refs: [derivedRef(1, '橘猫')],
        actionItems: [
          makeItem({ item_id: 'pending-1', status: 'pending', reason: '差异报告' }),
          makeItem({ item_id: 'empty-1', reason: '   ' }),
          // 别的种类的待办不提供回执：「补交口」说的是另一件事。
          makeItem({ item_id: 'extra-1', kind: 'asset_extra', reason: '交完了' }),
        ],
      },
    })

    expect(wrapper.find('[data-testid="asset-receipt"]').exists()).toBe(false)
  })

  it('换件之后回执跟着最新一张走，不把上一件的说明串到这一件上', () => {
    const wrapper = mount(AssetsTab, {
      props: {
        sessionId: 'sess-1',
        assets: [],
        capability: capabilityFor('ref'),
        phase: 'asset_loop',
        refs: [
          derivedRef(1, '橘猫', { status: 'passed' }),
          derivedRef(2, '台灯', { status: 'passed' }),
        ],
        actionItems: [
          makeItem({
            item_id: 'item-1',
            asset_index: 1,
            resolved_at: '2026-11-15T00:01:00Z',
            reason: '第 1 件的回执：已按图补入 1 条。',
          }),
          makeItem({
            item_id: 'item-2',
            asset_index: 2,
            decision: 'keep_description',
            resolved_at: '2026-11-15T00:05:00Z',
            reason: '第 2 件的回执：已按图补入 2 条。',
          }),
        ],
      },
    })

    const receipt = wrapper.find('[data-testid="asset-receipt"]')
    expect(receipt.text()).toContain('第 2 件')
    expect(receipt.text()).toContain('「台灯」')
    expect(receipt.text()).toContain('保留原描述')
    expect(receipt.text()).toContain('第 2 件的回执')
    expect(receipt.text()).not.toContain('第 1 件')
    expect(receipt.text()).not.toContain('第 1 件的回执')
  })
})
