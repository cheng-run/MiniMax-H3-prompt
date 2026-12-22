import { flushPromises, mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  resetSessionToken,
  type ActionItemOut,
  type ArtifactInfo,
  type Asset,
  type JobSummary,
  type RouteCapability,
  type SegmentOut,
} from '@/api/client'
import { routeCapabilityRows } from '@/test/routeCapabilities'
import { server } from '@/test/server'

import {
  FRAME_VARIANT_FL2VA,
  FRAME_VARIANT_I2VA,
  ROUTE_FLOW_BASE_COMPLETE,
  ROUTE_FLOW_REF_ASSET_SEGMENT,
  findRouteCapability,
} from './routeCapabilities'
import SegmentsTab from './SegmentsTab.vue'

// 分段分区（D6-1 只读展示 + D6-4 段视频回交）：段号、时间区间、覆盖镜头、摘要、
// 状态与「x / y」进度都直接来自快照；回交只发 resolve，之后由快照（SSE 失效信号）
// 把新状态拉回来，组件不自己轮询。
function makeSegment(overrides: Partial<SegmentOut> = {}): SegmentOut {
  return {
    index: 1,
    start_s: 0,
    end_s: 6,
    shots_in_segment: [1, 2],
    summary: '开场：雨夜街口',
    end_hook: '人物停在旧楼门口',
    status: 'pending',
    prompt_artifact_id: '',
    video_asset_id: '',
    semantic_warning: '',
    cache_notice: '',
    assets: [],
    ...overrides,
  }
}

function makeItem(overrides: Partial<ActionItemOut> = {}): ActionItemOut {
  return {
    item_id: 'item-seg-1',
    kind: 'segment_video',
    status: 'pending',
    created_at: '2026-11-11T00:00:00Z',
    resolved_at: '',
    reason: '',
    segment_index: 1,
    ...overrides,
  }
}

function makeArtifact(name: string, kind: string): ArtifactInfo {
  return {
    artifact_id: `sess-1/${name}`,
    name,
    kind,
    bytes: 128,
    created_at: '2026-11-11T00:00:00Z',
  }
}

// 改词 job 的摘要（#398）：只用到 job_id / kind / status / detail，其余字段照契约补齐。
function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    job_id: 'job-rewrite-1',
    kind: 'director_rewrite',
    status: 'running',
    detail: '',
    error_code: null,
    started_at: '2026-12-12T00:00:00Z',
    finished_at: '',
    cancel_requested: false,
    ...overrides,
  }
}

// 测试用 route/directorMode 只是身份寻址（#455 复审意见 7）：组件收到的是能力描述符，
// 不再收 mode/directorMode 字符串自行判断；测试 helper 从默认九行夹具解析描述符传入。
function capabilityFor(route: string, directorMode = ''): RouteCapability {
  const capability = findRouteCapability(routeCapabilityRows(), {
    route,
    variant: 'T2VA',
    directorMode,
  })
  if (capability === null) {
    throw new Error(`测试夹具缺少路线描述符：${route}/${directorMode}`)
  }
  return capability
}

function mountTab(
  overrides: {
    mode?: string
    segments?: SegmentOut[]
    assets?: Asset[]
    actionItems?: ActionItemOut[]
    artifacts?: ArtifactInfo[]
    directorNotes?: string[]
    directorMode?: string
    capability?: RouteCapability | null
    jobs?: JobSummary[]
  } = {},
) {
  const { mode = 'base', directorMode = '', capability, ...rest } = overrides
  return mount(SegmentsTab, {
    props: {
      sessionId: 'sess-1',
      capability: capability !== undefined ? capability : capabilityFor(mode, directorMode),
      segments: [makeSegment()],
      assets: [],
      actionItems: [],
      artifacts: [],
      ...rest,
    },
  })
}

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

function stubClipboard(writeText: ReturnType<typeof vi.fn>): void {
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
}

beforeEach(() => resetSessionToken())

describe('SegmentsTab 分段分区', () => {
  it('逐段显示段号、时间区间、覆盖镜头、摘要与状态，并给出「已通过 / 总数」', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment(),
        makeSegment({
          index: 2,
          start_s: 6,
          end_s: 12,
          shots_in_segment: [3],
          summary: '收束：抬头看向楼内',
          end_hook: '灯亮起',
          status: 'passed',
        }),
      ],
    })

    const text = wrapper.text()
    expect(text).toContain('第 1 段')
    expect(text).toContain('0–6 秒')
    expect(text).toContain('镜头 1、镜头 2')
    expect(text).toContain('开场：雨夜街口')
    expect(text).toContain('待开始')
    expect(text).toContain('第 2 段')
    expect(text).toContain('6–12 秒')
    expect(text).toContain('已通过')
    expect(text).toContain('已通过 1 / 总数 2')
  })

  it('段循环的四种状态都有中文文案，未知状态原样显示', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment({ status: 'pending' }),
        makeSegment({ index: 2, status: 'waiting_video' }),
        makeSegment({ index: 3, status: 'validating' }),
        makeSegment({ index: 4, status: 'passed' }),
        makeSegment({ index: 5, status: 'unknown-status' }),
      ],
    })

    const text = wrapper.text()
    expect(text).toContain('待开始')
    expect(text).toContain('等待交视频')
    expect(text).toContain('校验中')
    expect(text).toContain('已通过 1 / 总数 5')
    expect(text).toContain('unknown-status')
  })

  it('段通过后仍显示语义提示（计划末态 / 实际尾帧 / 差异点），不阻断流程', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment({
          status: 'passed',
          semantic_warning:
            '语义检查提示：脚步没入画，计划要求双脚一前一后｜计划末态：人物停在门口，双脚一前一后｜尾帧画面：中景，脚未入画',
        }),
      ],
    })

    const warning = wrapper.find('[data-semantic-warning]')
    expect(warning.exists()).toBe(true)
    expect(warning.text()).toContain('语义检查提示')
    expect(warning.text()).toContain('脚步没入画')
    expect(warning.text()).toContain('计划末态')
    expect(warning.text()).toContain('尾帧画面')
    // 段已通过、没有重交表单：提示只是让人自行判断要不要重生成。
    expect(wrapper.text()).toContain('已通过')
    expect(wrapper.text()).not.toContain('提交本段视频')
  })

  it('无提示的段不渲染提示块', () => {
    const wrapper = mountTab({ segments: [makeSegment({ status: 'passed' })] })

    expect(wrapper.find('[data-semantic-warning]').exists()).toBe(false)
  })

  it('打包核验删了本段时段卡点名留痕（段号 + 原因由服务端给全）（#396）', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment({
          index: 2,
          start_s: 6,
          end_s: 12,
          cache_notice: '第 2 段：打包时核验删除（段缓存与本片不符（起始帧对不上），已整套删除）。',
        }),
      ],
    })

    const notice = wrapper.find('[data-cache-notice]')
    expect(notice.exists()).toBe(true)
    expect(notice.text()).toContain('第 2 段')
    expect(notice.text()).toContain('打包时核验删除')
    expect(notice.text()).toContain('已整套删除')
  })

  it('没删本段的段卡不渲染核验留痕块（#396）', () => {
    const wrapper = mountTab({ segments: [makeSegment()] })

    expect(wrapper.find('[data-cache-notice]').exists()).toBe(false)
  })

  it('当前段高亮落在第一个未通过的段上；没有覆盖镜头时显示占位', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment({ status: 'passed' }),
        makeSegment({ index: 2, start_s: 6, end_s: 12, shots_in_segment: [] }),
      ],
    })

    expect(wrapper.find('[data-segment-index="1"]').classes()).not.toContain('segment--current')
    expect(wrapper.find('[data-segment-index="2"]').classes()).toContain('segment--current')
    expect(wrapper.find('[data-segment-index="2"]').text()).toContain('—')
  })

  it('段通过后当前段高亮右移到下一段（完全由快照驱动）', async () => {
    const wrapper = mountTab({
      segments: [makeSegment(), makeSegment({ index: 2, start_s: 6, end_s: 12 })],
    })

    expect(wrapper.find('[data-segment-index="1"]').classes()).toContain('segment--current')
    expect(wrapper.find('[data-segment-index="2"]').classes()).not.toContain('segment--current')

    await wrapper.setProps({
      segments: [
        makeSegment({ status: 'passed' }),
        makeSegment({ index: 2, start_s: 6, end_s: 12, status: 'waiting_video' }),
      ],
    })

    expect(wrapper.find('[data-segment-index="1"]').classes()).not.toContain('segment--current')
    expect(wrapper.find('[data-segment-index="2"]').classes()).toContain('segment--current')
  })

  it('规划未完成时显示「规划中」占位与 0 / 0 进度，而不是空分区', () => {
    const wrapper = mountTab({ segments: [] })

    expect(wrapper.text()).toContain('规划中')
    expect(wrapper.text()).toContain('已通过 0 / 总数 0')
    expect(wrapper.find('ol').exists()).toBe(false)
  })
})

describe('SegmentsTab 段内参考素材（#258）', () => {
  it('ref 段显示本段只读参考素材：段内重编号 Picture 号 + 语义名', () => {
    const wrapper = mountTab({
      segments: [
        makeSegment({
          assets: [
            { number: 1, name: '橘猫', original_number: 2 },
            { number: 2, name: '台灯', original_number: 5 },
          ],
        }),
      ],
    })

    const text = wrapper.text()
    expect(text).toContain('本段参考素材')
    expect(text).toContain('Picture 1 橘猫')
    expect(text).toContain('Picture 2 台灯')
    // 只读：子集由系统算，界面没有任何手改入口。
    expect(wrapper.find('[data-segment-assets] input').exists()).toBe(false)
    expect(wrapper.find('[data-segment-assets] select').exists()).toBe(false)
  })

  it('没有段内子集的段（base）不显示这一行', () => {
    const wrapper = mountTab({ segments: [makeSegment({ assets: [] })] })

    expect(wrapper.find('[data-segment-assets]').exists()).toBe(false)
  })
})

describe('SegmentsTab 换一段（#258）', () => {
  function hasReopenButton(wrapper: ReturnType<typeof mountTab>): boolean {
    return wrapper.findAll('button').some((button) => button.text() === '换一段')
  }

  function reopenButton(wrapper: ReturnType<typeof mountTab>) {
    return wrapper.findAll('button').find((button) => button.text() === '换一段')!
  }

  it('ref 的已通过段显示「换一段」', () => {
    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })

    expect(hasReopenButton(wrapper)).toBe(true)
  })

  it('base 的已通过段不显示「换一段」', () => {
    const wrapper = mountTab({
      mode: 'base',
      segments: [makeSegment({ status: 'passed' })],
    })

    expect(hasReopenButton(wrapper)).toBe(false)
  })

  it('换段准入只看描述符 post_stage1_flow，不认身份字段（#455 复审意见 7）', () => {
    // 同一行 base 身份把流翻成 ref_asset_segment：按钮与意见入口跟着描述符打开；
    // 反过来导演台行翻成 base_complete 时两者都收掉——判据住在描述符字段上。
    const baseTurnedRef = mountTab({
      capability: {
        ...capabilityFor('base'),
        post_stage1_flow: ROUTE_FLOW_REF_ASSET_SEGMENT,
      },
      segments: [makeSegment({ status: 'passed' })],
    })
    expect(hasReopenButton(baseTurnedRef)).toBe(true)
    expect(baseTurnedRef.find('[data-feedback]').exists()).toBe(true)

    const directorTurnedBase = mountTab({
      capability: {
        ...capabilityFor('director'),
        post_stage1_flow: ROUTE_FLOW_BASE_COMPLETE,
      },
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    expect(hasReopenButton(directorTurnedBase)).toBe(false)
    expect(directorTurnedBase.find('[data-feedback]').exists()).toBe(false)

    // 描述符缺席同样不打开换段（不靠剩余身份字符串猜路线）。
    const noCapability = mountTab({
      capability: null,
      segments: [makeSegment({ status: 'passed' })],
    })
    expect(hasReopenButton(noCapability)).toBe(false)
  })

  it('ref 未通过的段不显示「换一段」', () => {
    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'waiting_video' })],
    })

    expect(hasReopenButton(wrapper)).toBe(false)
  })

  it('点「换一段」发 reopen 请求（带幂等键）并通知父组件刷新', async () => {
    const headers: (string | null)[] = []
    server.use(
      http.post(reopenUrl, ({ request }) => {
        headers.push(request.headers.get('Idempotency-Key'))
        return HttpResponse.json(makeItem({ status: 'pending', segment_index: 1 }))
      }),
    )

    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()

    expect(headers).toHaveLength(1)
    expect(headers[0]).toBeTruthy()
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })

  it('导演台的已通过段也显示「换一段」', () => {
    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })

    expect(hasReopenButton(wrapper)).toBe(true)
  })

  it('导演台换段成功后提示正在准备本段按需词，并通知父组件刷新', async () => {
    server.use(http.post(reopenUrl, () => HttpResponse.json(null)))

    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()

    // 级联换段没有待办可回：响应体是 null，不等于失败。
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.text()).toContain('正在准备本段按需词')
  })

  it('i2v 多段重跑说明只作废本段（#386）：不沿用 fl2v 的级联口吻', async () => {
    server.use(http.post(reopenUrl, () => HttpResponse.json(null)))

    const wrapper = mountTab({
      mode: 'director',
      directorMode: 'i2v',
      segments: [makeSegment({ status: 'passed', segment_type: 'hard_cut' })],
    })
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()

    expect(wrapper.emitted('refresh')).toHaveLength(1)
    // 文案必须与后端 `affected_segments(follow_downstream=False)` 同口径：只废本段。
    expect(wrapper.text()).toContain('只会作废本段')
    expect(wrapper.text()).not.toContain('正在准备本段按需词')
  })

  it('导演台级联文案读描述符 frame_variant，不读 director_mode 字面量（#455 复审意见 7）', async () => {
    server.use(http.post(reopenUrl, () => HttpResponse.json(null)))

    // fl2v 身份 + I2VA 帧变体：描述符说这是 i2v 口径，就必须说「只作废本段」；
    // 反转（i2v 身份 + FL2VA 帧变体）则回到级联口吻。
    const i2vByDescriptor = mountTab({
      capability: {
        ...capabilityFor('director', 'fl2v'),
        frame_variant: FRAME_VARIANT_I2VA,
      },
      segments: [makeSegment({ status: 'passed', segment_type: 'hard_cut' })],
    })
    await i2vByDescriptor
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()
    expect(i2vByDescriptor.text()).toContain('只会作废本段')

    const cascadeByDescriptor = mountTab({
      capability: {
        ...capabilityFor('director', 'i2v'),
        frame_variant: FRAME_VARIANT_FL2VA,
      },
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    // 上面 capabilityFor 的 i2v 行在默认夹具里有 I2VA；这里显式翻成 FL2VA。
    await cascadeByDescriptor
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()
    expect(cascadeByDescriptor.text()).toContain('正在准备本段按需词')
    expect(cascadeByDescriptor.text()).not.toContain('只会作废本段')
  })

  // 意见入口（#398 导演台；#425 ref）：挂在已通过段，空意见走「换一段」、带意见走改词。
  // #425 之前 ref 只换视频、后端对带意见回 409，界面不摆入口；本票起 ref 两档同端点分流。
  it('导演台与 ref 的已通过段出现意见输入框，未通过段与 base 不出现', () => {
    const passed = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    expect(passed.find('[data-feedback]').exists()).toBe(true)

    const waiting = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'waiting_video', segment_type: 'ending' })],
    })
    expect(waiting.find('[data-feedback]').exists()).toBe(false)

    const ref = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })
    expect(ref.find('[data-feedback]').exists()).toBe(true)

    const base = mountTab({
      mode: 'base',
      segments: [makeSegment({ status: 'passed' })],
    })
    expect(base.find('[data-feedback]').exists()).toBe(false)
  })

  it('ref 带意见提交走改词路径：请求体带 feedback，提示只废本段（#425）', async () => {
    let body: unknown = null
    server.use(
      http.post(reopenUrl, async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(makeJob({ kind: 'ref_rewrite' }))
      }),
    )

    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })
    await wrapper.find('[data-feedback]').setValue('把猫改成伸懒腰')
    await reopenButton(wrapper).trigger('click')
    await settle()

    expect(body).toEqual({ feedback: '把猫改成伸懒腰' })
    expect(wrapper.text()).toContain('正在按你的意见改写本段提示词')
    expect(wrapper.text()).toContain('只换画面正文')
    // ref 改词不重打包、不级联：文案绝不能出现导演台那套「重新打包」。
    expect(wrapper.text()).not.toContain('重新打包')
  })

  it('ref 空意见提交只换视频：不带请求体（#425 第二档）', async () => {
    let body = 'unset'
    server.use(
      http.post(reopenUrl, async ({ request }) => {
        body = await request.text()
        return HttpResponse.json(makeItem({ status: 'pending', segment_index: 1 }))
      }),
    )

    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })
    await reopenButton(wrapper).trigger('click')
    await settle()

    expect(body).toBe('')
    expect(wrapper.text()).not.toContain('按意见改写')
  })

  it('空意见提交走现行换一段：不带请求体，提示沿用现行准备文案', async () => {
    let body = 'unset'
    server.use(
      http.post(reopenUrl, async ({ request }) => {
        body = await request.text()
        return HttpResponse.json(null)
      }),
    )

    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    await reopenButton(wrapper).trigger('click')
    await settle()

    // 空意见必须与 #398 之前的请求逐字一致：没有 feedback 请求体，服务端走原级联。
    expect(body).toBe('')
    expect(wrapper.text()).toContain('正在准备本段按需词')
    expect(wrapper.text()).not.toContain('按意见改写')
  })

  it('带意见提交走改词路径：请求体带 feedback，卡片显示按意见改写', async () => {
    let body: unknown = null
    server.use(
      http.post(reopenUrl, async ({ request }) => {
        body = await request.json()
        return HttpResponse.json(makeJob())
      }),
    )

    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    await wrapper.find('[data-feedback]').setValue('  画面糊，人物脸崩  ')
    await reopenButton(wrapper).trigger('click')
    await settle()

    // 意见两端空白由前端收掉（与后端受理时的 strip 同口径），正文原样进入 feedback。
    expect(body).toEqual({ feedback: '画面糊，人物脸崩' })
    expect(wrapper.text()).toContain('正在按你的意见改写本段提示词')
    expect(wrapper.text()).toContain('按意见改写')
  })

  it('改词提交中重复点击只发一次请求', async () => {
    let calls = 0
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    server.use(
      http.post(reopenUrl, async () => {
        calls += 1
        await gate
        return HttpResponse.json(makeJob())
      }),
    )

    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    await wrapper.find('[data-feedback]').setValue('按意见改')
    const button = reopenButton(wrapper)
    await button.trigger('click')
    await button.trigger('click')
    // 第一发请求还在门后挂着：等它到达 handler，再断言第二下没有多发。
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(calls).toBe(1)

    release()
    await settle()
    expect(calls).toBe(1)
  })

  it('改词失败时错误原样呈现，段状态仍为已通过', async () => {
    const detail = '改词产出未通过校验（重写预算 3 次已用尽）；本段提示词保持原样'
    server.use(http.post(reopenUrl, () => HttpResponse.json(makeJob())))

    const wrapper = mountTab({
      mode: 'director',
      segments: [makeSegment({ status: 'passed', segment_type: 'ending' })],
    })
    await wrapper.find('[data-feedback]').setValue('画面糊')
    await reopenButton(wrapper).trigger('click')
    await settle()
    expect(wrapper.text()).toContain('正在按你的意见改写本段提示词')

    // 失败发生在后台 job 里：快照把该 job 标成 failed，卡片按 job_id 认领并显示原话。
    await wrapper.setProps({
      jobs: [makeJob({ status: 'failed', detail, error_code: 'SegmentRewriteFailed' })],
    })
    await settle()

    expect(wrapper.find('[role="alert"]').text()).toContain(detail)
    expect(wrapper.text()).not.toContain('正在按你的意见改写本段提示词')
    // 前端不自行改段状态：快照仍说 passed，卡片就仍显示已通过、入口仍可重提。
    expect(wrapper.text()).toContain('已通过')
    expect(wrapper.find('[data-feedback]').exists()).toBe(true)
  })

  it('reopen 被拒时原样呈现服务端原因', async () => {
    const detail = '会话有任务在跑，等它停下再换段。'
    server.use(
      http.post(reopenUrl, () =>
        HttpResponse.json(
          { type: 'about:blank', title: '冲突', status: 409, detail },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const wrapper = mountTab({
      mode: 'ref',
      segments: [makeSegment({ status: 'passed' })],
    })
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '换一段')!
      .trigger('click')
    await settle()

    expect(wrapper.text()).toContain(detail)
    // 失败后按钮仍可用：状态没变，用户可以再点一次。
    expect(hasReopenButton(wrapper)).toBe(true)
  })
})

describe('SegmentsTab 段提示词与已交视频', () => {
  it('提示词可查看、可复制，已通过段的视频可在页内播放', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('第 1 段提示词：雨夜街口，镜头缓推。', {
          headers: { 'Content-Type': 'text/plain' },
        }),
      ),
    )
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)

    const wrapper = mountTab({
      segments: [
        makeSegment({
          status: 'passed',
          prompt_artifact_id: 'sess-1/segments/shot-01.md',
          video_asset_id: 'sess-1/aaaaaaaaaaaaaaaa',
        }),
        makeSegment({ index: 2, start_s: 6, end_s: 12, status: 'waiting_video' }),
      ],
    })

    // 查看提示词：点开才读正文（content 端点），点开前不请求。
    expect(wrapper.text()).not.toContain('镜头缓推')
    const viewButton = wrapper.findAll('button').find((button) => button.text() === '查看提示词')!
    await viewButton.trigger('click')
    await settle()
    expect(wrapper.text()).toContain('第 1 段提示词：雨夜街口，镜头缓推。')

    const copyButton = wrapper.findAll('button').find((button) => button.text() === '复制提示词')!
    await copyButton.trigger('click')
    await settle()
    expect(writeText).toHaveBeenCalledWith('第 1 段提示词：雨夜街口，镜头缓推。')
    expect(wrapper.findAll('button').some((button) => button.text() === '已复制')).toBe(true)

    // 已交视频在页内播放（媒体元素由浏览器自己取，走素材媒体地址）。
    const video = wrapper.find('video')
    expect(video.exists()).toBe(true)
    expect(video.attributes('src')).toContain('/api/v1/media/sess-1/')
    expect(video.attributes('src')).toContain('aaaaaaaaaaaaaaaa')
  })

  it('未写词的段没有提示词入口', () => {
    const wrapper = mountTab({ segments: [makeSegment({ prompt_artifact_id: '' })] })

    expect(wrapper.findAll('button').some((button) => button.text() === '查看提示词')).toBe(false)
  })
})

const mp4Asset: Asset = {
  asset_id: 'sess-1/aaaaaaaaaaaaaaaa',
  name: 'shot-01.mp4',
  kind: 'video',
  bytes: 1024,
  created_at: '2026-11-11T00:00:00Z',
}
const mpegAsset: Asset = {
  asset_id: 'sess-1/bbbbbbbbbbbbbbbb',
  name: 'shot-01.mpeg',
  kind: 'video',
  bytes: 2048,
  created_at: '2026-11-11T00:00:00Z',
}
const mp4Asset2: Asset = {
  asset_id: 'sess-1/ffffffffffffffff',
  name: 'shot-01-retry.mp4',
  kind: 'video',
  bytes: 3072,
  created_at: '2026-11-11T00:00:00Z',
}
const webmAsset: Asset = {
  asset_id: 'sess-1/cccccccccccccccc',
  name: 'clip.webm',
  kind: 'video',
  bytes: 4096,
  created_at: '2026-11-11T00:00:00Z',
}
const imageAsset: Asset = {
  asset_id: 'sess-1/dddddddddddddddd',
  name: 'photo.png',
  kind: 'image',
  bytes: 128,
  created_at: '2026-11-11T00:00:00Z',
}

const resolveUrl = 'http://localhost/api/v1/sessions/sess-1/action-items/item-seg-1/resolve'
const reopenUrl = 'http://localhost/api/v1/sessions/sess-1/segments/1/reopen'
const uploadUrl = 'http://localhost/api/v1/sessions/sess-1/assets'

describe('SegmentsTab 段视频回交', () => {
  it('素材选择只列本会话的 mp4；提交 body 带 video_asset_id 并通知父组件刷新', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )

    const wrapper = mountTab({
      segments: [makeSegment({ status: 'waiting_video' })],
      assets: [mp4Asset, mpegAsset, webmAsset, imageAsset],
      actionItems: [makeItem()],
    })

    const select = wrapper.find('select[name="segment-video"]')
    expect(select.exists()).toBe(true)
    const optionTexts = select.findAll('option').map((option) => option.text())
    expect(optionTexts).toContain('shot-01.mp4')
    // 只有 mp4 容器能作为段视频（服务端按 media_type 硬判）；图片/音频与其他容器不列。
    expect(optionTexts).not.toContain('shot-01.mpeg')
    expect(optionTexts).not.toContain('clip.webm')
    expect(optionTexts).not.toContain('photo.png')

    await select.setValue(mp4Asset.asset_id)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '提交视频')!
      .trigger('click')
    await settle()

    expect(bodies).toEqual([{ video_asset_id: mp4Asset.asset_id }])
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.text()).toContain('已提交，正在校验')
  })

  it('也可以直接上传一个新的 mp4：上传后自动选中，再提交走同一条 resolve', async () => {
    const uploaded: Asset = {
      asset_id: 'sess-1/eeeeeeeeeeeeeeee',
      name: 'fresh.mp4',
      kind: 'video',
      bytes: 8192,
      created_at: '2026-11-11T00:00:00Z',
    }
    const bodies: unknown[] = []
    server.use(
      http.post(uploadUrl, () => HttpResponse.json(uploaded)),
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )

    const wrapper = mountTab({
      segments: [makeSegment({ status: 'waiting_video' })],
      assets: [],
      actionItems: [makeItem()],
    })

    const input = wrapper.find('input[type="file"]')
    const file = new File(['video-bytes'], 'fresh.mp4', { type: 'video/mp4' })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await settle()

    // 上传成功即选中（不必回头再挑一次）；父组件刷新后素材列表里也会有它。
    expect((wrapper.find('select[name="segment-video"]').element as HTMLSelectElement).value).toBe(
      uploaded.asset_id,
    )
    expect(wrapper.emitted('refresh')).toHaveLength(1)

    await wrapper
      .findAll('button')
      .find((button) => button.text() === '提交视频')!
      .trigger('click')
    await settle()

    expect(bodies).toEqual([{ video_asset_id: uploaded.asset_id }])
  })

  it('422 原样呈现服务端原因，表单保留可直接换素材重交', async () => {
    const detail = '本段视频不合格：帧数 90 不在 4 秒档（107 帧）允许的范围内。'
    const bodies: unknown[] = []
    server.use(
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        if (bodies.length === 1) {
          return HttpResponse.json(
            { type: 'about:blank', title: '段视频不合格', status: 422, detail },
            { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
          )
        }
        return HttpResponse.json(null, { status: 202 })
      }),
    )

    const wrapper = mountTab({
      segments: [makeSegment({ status: 'waiting_video' })],
      assets: [mp4Asset, mp4Asset2],
      actionItems: [makeItem()],
    })

    await wrapper.find('select[name="segment-video"]').setValue(mp4Asset.asset_id)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '提交视频')!
      .trigger('click')
    await settle()

    // 服务端给的 422 原因原样显示，不翻译成笼统文案。
    expect(wrapper.text()).toContain(detail)

    // 会话仍停在该待办：选择器还在，换一个素材可以立刻重交。
    const select = wrapper.find('select[name="segment-video"]')
    expect(select.exists()).toBe(true)
    await select.setValue(mp4Asset2.asset_id)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === '提交视频')!
      .trigger('click')
    await settle()

    expect(bodies).toHaveLength(2)
    expect(bodies[1]).toEqual({ video_asset_id: mp4Asset2.asset_id })
    expect(wrapper.text()).toContain('已提交，正在校验')
  })
})

describe('SegmentsTab 段级注入卡（#257）', () => {
  it('有卡的段把卡面与段词同屏显示，只读、没有编辑入口', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, ({ request }) => {
        const path = new URL(request.url).pathname
        return HttpResponse.text(
          path.includes('injection-card')
            ? '# 第 1 段接线卡\n| ref_image_0 | 橘猫 |'
            : '第 1 段提示词：雨夜街口。',
        )
      }),
    )
    const wrapper = mountTab({
      segments: [makeSegment({ prompt_artifact_id: 'sess-1/segments/segment-01.md' })],
      artifacts: [makeArtifact('segments/injection-card-01.md', 'segment_injection_card')],
    })

    await settle()
    expect(wrapper.text()).toContain('第 1 段接线卡')
    expect(wrapper.text()).toContain('ref_image_0')
    // 只读：卡面不是可编辑控件，也没有「保存/生成卡片」之类的按钮。
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.find('[contenteditable="true"]').exists()).toBe(false)
    expect(wrapper.findAll('button').some((button) => button.text().includes('生成'))).toBe(false)
  })

  it('没有该段卡的段不显示卡块（按段号取产物，不做空卡）', async () => {
    const wrapper = mountTab({
      segments: [makeSegment()],
      artifacts: [makeArtifact('segments/injection-card-02.md', 'segment_injection_card')],
    })

    await settle()
    expect(wrapper.find('[data-injection-card]').exists()).toBe(false)
  })
})

describe('SegmentsTab 导演台段表（#262）', () => {
  function directorSegment(overrides: Partial<SegmentOut> = {}): SegmentOut {
    return makeSegment({
      segment_type: 'opening',
      guided: false,
      start_frame: 0,
      end_frame: 90,
      declared_frames: 90,
      export_frames: 90,
      give_images: [],
      ...overrides,
    })
  }

  it('按帧显示段类型、引导、声明帧 → 导出帧与给图清单', () => {
    const wrapper = mountTab({
      mode: 'director',
      directorNotes: ['总帧目标 96 帧，实际落位 90 帧（差 6 帧）：段表按 17k 网格执行'],
      segments: [directorSegment()],
    })

    const grid = wrapper.find('[data-director-grid]')
    expect(grid.exists()).toBe(true)
    expect(grid.text()).toContain('开场')
    expect(grid.text()).toContain('关')
    expect(grid.text()).toContain('90 → 90')
    expect(grid.text()).toContain('无（纯文字）')
    expect(grid.text()).toContain('0–90')
    // 总长说明进页面：目标 / 实际 / 差几帧。
    expect(wrapper.find('[data-director-notes]').text()).toContain('差 6 帧')
    // 导演台没有「换一段」（那是 D8-5 的级联；本票不开这条边）。
    expect(wrapper.findAll('button').some((button) => button.text().includes('换一段'))).toBe(false)
  })

  it('i2v 多段的硬切段显示「硬切」（#380 / #386）', () => {
    const wrapper = mountTab({
      mode: 'director',
      directorMode: 'i2v',
      segments: [
        directorSegment({ status: 'passed' }),
        directorSegment({
          index: 2,
          segment_type: 'hard_cut',
          guided: false,
          start_frame: 107,
          end_frame: 214,
          declared_frames: 107,
          export_frames: 107,
          give_images: ['first'],
        }),
      ],
    })

    const cards = wrapper.findAll('[data-segment-index]')
    expect(cards[1].find('[data-director-grid]').text()).toContain('硬切')
    expect(cards[1].find('[data-director-grid]').text()).toContain('首帧')
  })

  it('r2v 段内素材子集只读回显重编号后的 Picture 号与语义名', () => {
    const wrapper = mountTab({
      mode: 'director',
      segments: [
        directorSegment({
          give_images: ['assets'],
          assets: [
            { number: 1, name: '黑伞', original_number: 3 },
            { number: 2, name: '旧信', original_number: 5 },
          ],
        }),
      ],
    })

    const row = wrapper.find('[data-segment-assets]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('Picture 1 黑伞')
    expect(row.text()).toContain('Picture 2 旧信')
    // 没有手改入口：子集是系统算的，逐段手填等于把闭包算法搬到前端。
    expect(wrapper.find('input[type="text"]').exists()).toBe(false)
    expect(wrapper.find('textarea').exists()).toBe(false)
  })
})

describe('SegmentsTab 导演台按需词（#264）', () => {
  function cutSegment(overrides: Partial<SegmentOut> = {}): SegmentOut {
    return makeSegment({
      index: 2,
      segment_type: 'camera_cut',
      guided: true,
      start_frame: 107,
      end_frame: 214,
      declared_frames: 107,
      export_frames: 107,
      give_images: ['first', 'end'],
      ...overrides,
    })
  }

  it('显示本段预期帧数与两种按需词，正文可复制', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, ({ request }) => {
        const url = request.url
        if (url.includes('firstframe')) {
          return HttpResponse.text('第 2 段首帧词：雨夜街口，中景。', {
            headers: { 'Content-Type': 'text/plain' },
          })
        }
        return HttpResponse.text('第 2 段尾帧词：### 变换指令\n转向回望。', {
          headers: { 'Content-Type': 'text/plain' },
        })
      }),
    )
    const wrapper = mountTab({
      mode: 'director',
      segments: [cutSegment()],
      artifacts: [
        makeArtifact('director/firstframe-02.md', 'director_first_frame_prompt'),
        makeArtifact('director/tailframe-02.md', 'director_tailframe_prompt'),
      ],
    })
    await settle()

    const text = wrapper.text()
    expect(text).toContain('本段预期帧数（声明 → 导出）')
    expect(text).toContain('107 → 107')
    expect(text).toContain('本段首帧词（切镜段）')
    expect(text).toContain('第 2 段首帧词：雨夜街口，中景。')
    expect(text).toContain('本段尾帧词（终点画面）')
    expect(text).toContain('转向回望。')
    expect(wrapper.findAll('button').some((button) => button.text() === '复制提示词')).toBe(true)
  })

  it('没轮到该段时没有词文件，就不渲染空块', () => {
    const wrapper = mountTab({ mode: 'director', segments: [cutSegment()] })

    expect(wrapper.find('[data-prompt-kind]').exists()).toBe(false)
  })
})

describe('SegmentsTab 本段起点图（#277）', () => {
  function startFrameSegments(): SegmentOut[] {
    return [
      makeSegment({ index: 1, start_s: 0, end_s: 6 }),
      makeSegment({ index: 2, start_s: 6, end_s: 12 }),
      makeSegment({ index: 3, start_s: 12, end_s: 18 }),
    ]
  }

  it('第 2 段显示上一段尾帧的缩略图、打开/下载入口与 <Picture 1> 说明', async () => {
    const wrapper = mountTab({
      segments: startFrameSegments(),
      artifacts: [makeArtifact('segments/bridge_frames/shot-01-start.png', 'bridge_frame')],
    })
    await settle()

    const cards = wrapper.findAll('[data-segment-index]')
    const block = cards[1].find('[data-start-frame]')
    expect(block.exists()).toBe(true)
    expect(block.text()).toContain('把它接到 H3 节点的首帧输入')
    expect(block.text()).toContain('<Picture 1>')
    // 缩略图由浏览器直接向 content 端点取（Cookie 鉴权，与产物分区同一约定）。
    const image = block.find('img')
    expect(image.exists()).toBe(true)
    expect(image.attributes('src')).toContain('/artifacts/')
    // 打开 + 下载两个入口都在。
    const links = block.findAll('a')
    expect(links.length).toBeGreaterThanOrEqual(2)
    expect(links.some((link) => link.text().includes('下载'))).toBe(true)

    // 第 1 段的起点是用户自己交的开场帧，没有这一块。
    expect(cards[0].find('[data-start-frame]').exists()).toBe(false)
  })

  it('按剥帧段号差一位取图：第 3 段取 shot-02，不取 shot-03', async () => {
    const wrapper = mountTab({
      segments: startFrameSegments(),
      artifacts: [makeArtifact('segments/bridge_frames/shot-02-start.png', 'bridge_frame')],
    })
    await settle()

    const cards = wrapper.findAll('[data-segment-index]')
    expect(cards[1].find('[data-start-frame]').exists()).toBe(false) // 第 2 段要 shot-01
    expect(cards[2].find('[data-start-frame]').exists()).toBe(true) // 第 3 段要 shot-02
  })

  it('本段起点图文案明确标为旧链兼容（bridge_frame 是 legacy 产物）', async () => {
    // #446：桥接帧只是旧 base 长片链/旧会话的兼容展示，现行段循环不再剥尾帧；
    // 界面必须说清楚，不能把它当现行能力宣传。
    const wrapper = mountTab({
      segments: startFrameSegments(),
      artifacts: [makeArtifact('segments/bridge_frames/shot-01-start.png', 'bridge_frame')],
    })
    await settle()

    const block = wrapper.findAll('[data-segment-index]')[1].find('[data-start-frame]')
    expect(block.text()).toContain('旧会话兼容')
    expect(block.text()).toContain('旧链')
  })

  it('文件还没落盘时不渲染空卡', async () => {
    const wrapper = mountTab({ segments: startFrameSegments(), artifacts: [] })
    await settle()

    expect(wrapper.find('[data-start-frame]').exists()).toBe(false)
  })
})
