import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken, type ActionItemOut, type ArtifactInfo } from '@/api/client'
import { server } from '@/test/server'

import MainstreamPromptReviewCard from './MainstreamPromptReviewCard.vue'
import MainstreamShotReviewCard from './MainstreamShotReviewCard.vue'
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
})
