import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken, type ActionItemOut, type ArtifactInfo } from '@/api/client'
import { routeCapabilityRows } from '@/test/routeCapabilities'
import { server } from '@/test/server'

import MainstreamPromptReviewCard from './MainstreamPromptReviewCard.vue'
import MainstreamShotReviewCard from './MainstreamShotReviewCard.vue'
import { findRouteCapability } from './routeCapabilities'
import { FIRSTFRAME_REVISION_LAYER } from './reviewLayers'

// 新主干两处人工检查点卡（#407 / ADR 0045）：两个新 kind 必须同票有卡——
// 没有卡的 awaiting_human 在浏览器里是无入口的死端（workbench 不变量）。
// 报告走待办 reason（后端渲染 PRE/POST 报告文本），卡上只呈现不重判。
const QC_REASON = 'QC PRE（镜头表检查）：通过\n- 第 1 镜：脸部风险，结论 pass'

const shotItem: ActionItemOut = {
  item_id: 'item-ms-shot',
  kind: 'mainstream_shot_review',
  status: 'pending',
  created_at: '2026-12-13T00:00:00Z',
  resolved_at: '',
  reason: QC_REASON,
}

const promptItem: ActionItemOut = {
  item_id: 'item-ms-prompt',
  kind: 'mainstream_prompt_review',
  status: 'pending',
  created_at: '2026-12-13T00:00:00Z',
  resolved_at: '',
  reason: QC_REASON,
}

const tableArtifact: ArtifactInfo = {
  artifact_id: 'sess-1/shot-table.md',
  name: 'shot-table.md',
  kind: 'shot_table',
  bytes: 128,
  created_at: '2026-12-13T00:00:00Z',
}

function shotArtifact(number: number): ArtifactInfo {
  return {
    artifact_id: `sess-1/shots/shot-0${number}.md`,
    name: `shots/shot-0${number}.md`,
    kind: 'per_shot_prompt',
    bytes: 128,
    created_at: '2026-12-13T00:00:00Z',
  }
}

const shotResolveUrl = 'http://localhost/api/v1/sessions/sess-1/action-items/item-ms-shot/resolve'
const promptResolveUrl =
  'http://localhost/api/v1/sessions/sess-1/action-items/item-ms-prompt/resolve'
// 产物内容按编码后的 artifact_id 走（与段首帧词卡规格同一条纪律）。
const tableContentUrl = `http://localhost/api/v1/artifacts/${encodeURIComponent(tableArtifact.artifact_id)}/content`
const shotOneUrl = `http://localhost/api/v1/artifacts/${encodeURIComponent(shotArtifact(1).artifact_id)}/content`
const shotTwoUrl = `http://localhost/api/v1/artifacts/${encodeURIComponent(shotArtifact(2).artifact_id)}/content`

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

// #463：根帧词重出提示只读端点描述符；夹具按路线身份从测试桩行表取描述符，
// 不再把旧 variant/directorMode 字面量当组件的第二份口径。
function capabilityFor(route: string, variant = 'T2VA', directorMode = '') {
  const capability = findRouteCapability(routeCapabilityRows(), { route, variant, directorMode })
  if (capability === null) {
    throw new Error(`测试夹具缺少路线描述符：${route}/${variant}/${directorMode}`)
  }
  return capability
}

function buttonByText<T extends object>(wrapper: VueWrapper<T>, label: string) {
  return wrapper.findAll('button').find((entry) => entry.text() === label)!
}

beforeEach(() => {
  resetSessionToken()
  server.use(
    http.get(tableContentUrl, () =>
      HttpResponse.text('[Shot 1] At 00:00.000, a close-up，撑伞走过积水。', {
        headers: { 'Content-Type': 'text/plain' },
      }),
    ),
    http.get(shotOneUrl, () =>
      HttpResponse.text('第 1 镜逐镜词：雨夜撑伞走过积水。', {
        headers: { 'Content-Type': 'text/plain' },
      }),
    ),
    http.get(shotTwoUrl, () =>
      HttpResponse.text('第 2 镜逐镜词：收伞抬头看灯。', {
        headers: { 'Content-Type': 'text/plain' },
      }),
    ),
  )
})

describe('MainstreamShotReviewCard', () => {
  it('呈现 QC 报告（含脸部风险行）与镜头表正文', async () => {
    const wrapper = mount(MainstreamShotReviewCard, {
      props: { sessionId: 'sess-1', item: shotItem, artifact: tableArtifact },
    })
    await settle()

    expect(wrapper.find('[data-mainstream-shot-review]').exists()).toBe(true)
    expect(wrapper.find('[data-qc-report]').text()).toContain('脸部风险')
    expect(wrapper.text()).toContain('撑伞走过积水')
  })

  it('没有镜头表时卡仍在，approve 与 revise 入口都在', async () => {
    const wrapper = mount(MainstreamShotReviewCard, {
      props: { sessionId: 'sess-1', item: shotItem, artifact: null },
    })
    await settle()

    expect(wrapper.text()).toContain('镜头表还没登记')
    expect(buttonByText(wrapper, '通过，开始逐镜写词').exists()).toBe(true)
  })

  // #450：普通 revise 只改镜头表条目、重算预检并仍停在这张卡；逐镜词等通过后才写。
  // 旧文案「只重写被点名的镜」虽字面不假，却把「改镜头表」与「写逐镜词」混为一谈，
  // 用户会以为提交意见就写完词并跳终审。逐个钉住会误导的句子与按钮原文。
  it('卡面文案讲清 revise 只改镜头表并留在本卡，按钮标明重写镜头表条目', async () => {
    const wrapper = mount(MainstreamShotReviewCard, {
      props: { sessionId: 'sess-1', item: shotItem, artifact: tableArtifact },
    })
    await settle()

    const copy = wrapper.find('[data-shot-review-copy]').text()
    expect(copy).toContain('通过后系统才开始逐镜写全量描述词')
    expect(copy).toContain('只重写被点名镜的镜头表条目')
    expect(copy).toContain('仍停在这张卡')
    expect(copy).not.toContain('系统只重写被点名的镜。')
    expect(buttonByText(wrapper, '提交意见并重写镜头表条目').exists()).toBe(true)
  })

  it('通过只发 decision=approve；revision 点名镜号原样提交', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(shotResolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mount(MainstreamShotReviewCard, {
      props: { sessionId: 'sess-1', item: shotItem, artifact: tableArtifact },
    })
    await settle()

    await buttonByText(wrapper, '通过，开始逐镜写词').trigger('click')
    await settle()
    expect(bodies).toEqual([{ decision: 'approve' }])

    await wrapper.find('textarea').setValue('第 2 镜：镜头太远，推近一点')
    await wrapper.find('form').trigger('submit')
    await settle()
    expect(bodies).toEqual([
      { decision: 'approve' },
      {
        decision: 'revise',
        revisions: [{ layer: FIRSTFRAME_REVISION_LAYER, text: '第 2 镜：镜头太远，推近一点' }],
      },
    ])
    expect(wrapper.emitted('resolved')).toHaveLength(2)
  })

  it('空意见即时拦下，不发请求', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(shotResolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mount(MainstreamShotReviewCard, {
      props: { sessionId: 'sess-1', item: shotItem, artifact: tableArtifact },
    })
    await settle()

    await wrapper.find('form').trigger('submit')
    await settle()

    expect(bodies).toEqual([])
    expect(wrapper.text()).toContain('修订内容不能为空')
  })
})

describe('MainstreamPromptReviewCard', () => {
  it('逐镜并列呈现正文与 POST 报告', async () => {
    const wrapper = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1), shotArtifact(2)],
      },
    })
    await settle()

    expect(wrapper.find('[data-mainstream-prompt-review]').exists()).toBe(true)
    expect(wrapper.text()).toContain('第 1 镜逐镜词')
    expect(wrapper.text()).toContain('第 2 镜逐镜词')
    expect(wrapper.find('[data-qc-report]').text()).toContain('脸部风险')
  })

  it('通过只发 decision=approve，意见点名镜号提交', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(promptResolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1), shotArtifact(2)],
      },
    })
    await settle()

    await buttonByText(wrapper, '通过，交付').trigger('click')
    await settle()
    expect(bodies).toEqual([{ decision: 'approve' }])

    await wrapper.find('textarea').setValue('第 2 镜：结尾还没收完')
    await wrapper.find('form').trigger('submit')
    await settle()
    expect(bodies[1]).toEqual({
      decision: 'revise',
      revisions: [{ layer: FIRSTFRAME_REVISION_LAYER, text: '第 2 镜：结尾还没收完' }],
    })
    expect(wrapper.emitted('resolved')).toHaveLength(2)
  })

  // 两档入口文案（#422）：同一文本框两条路，文案先在提交前分清——单帧行只对
  // FL2VA 双帧会话出现（非双帧写了也会被后端拒，界面不教错的写法）；点名镜行
  // 恒在场（新主干任何变体都有点名返工这条路）。断言按数据属性定位、按原文子串
  // 核对，不靠整页 text 含糊带过（换一段文案就该红）。
  it('两档说明行在场，单帧行只对 FL2VA 双帧会话出现', async () => {
    const dualFrame = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1)],
        capability: capabilityFor('base', 'FL2VA'),
      },
    })
    await settle()

    expect(dualFrame.find('[data-frame-redo-hint]').text()).toContain('首帧重出')
    expect(dualFrame.find('[data-frame-redo-hint]').text()).toContain('另一帧原文不动')
    expect(dualFrame.find('[data-frame-redo-hint]').text()).toContain('同轮只许一帧')
    expect(dualFrame.find('[data-shot-rework-hint]').text()).toContain('第 N 镜')
    expect(dualFrame.find('[data-shot-rework-hint]').text()).toContain('待写词')

    const singleFrame = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1)],
        capability: capabilityFor('base', 'I2VA'),
      },
    })
    await settle()

    expect(singleFrame.find('[data-frame-redo-hint]').exists()).toBe(false)
    expect(singleFrame.find('[data-shot-rework-hint]').exists()).toBe(true)
  })

  // 整片根帧词改词入口（#452）：导演台 variant 是 T2VA 占位（ADR 0024），不能照
  // variant 判是否显示单帧提示；按路线可用根帧词分流——fl2v 双帧、i2v 仅首帧、
  // base L2VA 仅尾帧、t2v/r2v 与 base I2VA（逐镜首帧词）无整片根帧可重出。
  it('根帧词重出说明按路线可用帧分流（#452）', async () => {
    const mountCard = async (capability: ReturnType<typeof capabilityFor>) => {
      const wrapper = mount(MainstreamPromptReviewCard, {
        props: {
          sessionId: 'sess-1',
          item: promptItem,
          artifacts: [shotArtifact(1)],
          capability,
        },
      })
      await settle()
      return wrapper
    }

    const fl2v = await mountCard(capabilityFor('director', 'T2VA', 'fl2v'))
    const fl2vHint = fl2v.find('[data-frame-redo-hint]')
    expect(fl2vHint.exists()).toBe(true)
    expect(fl2vHint.text()).toContain('「首帧重出：…」或「尾帧重出：…」')
    expect(fl2vHint.text()).toContain('另一帧原文不动')
    expect(fl2vHint.text()).toContain('同轮只许一帧')

    const i2v = await mountCard(capabilityFor('director', 'T2VA', 'i2v'))
    const i2vHint = i2v.find('[data-frame-redo-hint]')
    expect(i2vHint.exists()).toBe(true)
    expect(i2vHint.text()).toContain('首帧重出：')
    expect(i2vHint.text()).toContain('first-frame-prompt.md')
    expect(i2vHint.text()).not.toContain('尾帧重出：')

    const t2v = await mountCard(capabilityFor('director', 'T2VA', 't2v'))
    expect(t2v.find('[data-frame-redo-hint]').exists()).toBe(false)

    const l2va = await mountCard(capabilityFor('base', 'L2VA'))
    const l2vaHint = l2va.find('[data-frame-redo-hint]')
    expect(l2vaHint.exists()).toBe(true)
    expect(l2vaHint.text()).toContain('尾帧重出：')
    expect(l2vaHint.text()).toContain('last-frame-prompt.md')
    expect(l2vaHint.text()).not.toContain('首帧重出：')
  })

  it('根帧提示随描述符 root_frame_redo_frames 翻转，不再读旧路线字面量（#463）', async () => {
    const descriptorDrivenFirst = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1)],
        capability: {
          ...capabilityFor('director', 'T2VA', 't2v'),
          root_frame_redo_frames: ['first'],
        },
      },
    })
    await settle()
    expect(descriptorDrivenFirst.find('[data-frame-redo-hint]').text()).toContain('首帧重出：')

    const descriptorDrivenEmpty = mount(MainstreamPromptReviewCard, {
      props: {
        sessionId: 'sess-1',
        item: promptItem,
        artifacts: [shotArtifact(1)],
        capability: {
          ...capabilityFor('base', 'FL2VA'),
          root_frame_redo_frames: [],
        },
      },
    })
    await settle()
    expect(descriptorDrivenEmpty.find('[data-frame-redo-hint]').exists()).toBe(false)
  })
})
