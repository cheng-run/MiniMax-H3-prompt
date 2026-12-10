import { flushPromises, mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken, type ActionItemOut, type ArtifactInfo } from '@/api/client'
import { server } from '@/test/server'

import DirectorFirstframeReviewCard from './DirectorFirstframeReviewCard.vue'
import { FIRSTFRAME_REVISION_LAYER } from './reviewLayers'

// i2v 多段的段首帧词审批卡（#386）：显示本段词正文，通过＝挂段图待办，
// 修改＝只重出本段。`layer` 只收内部档名（服务端按它判画面级修订），常量从
// reviewLayers 取——前端不再另写一个 'frame' 字面量。
const item: ActionItemOut = {
  item_id: 'item-ff-review',
  kind: 'director_firstframe_review',
  status: 'pending',
  created_at: '2026-12-10T00:00:00Z',
  resolved_at: '',
  reason: '',
  segment_index: 2,
}

const artifact: ArtifactInfo = {
  artifact_id: 'sess-1/director/firstframe-02.md',
  name: 'director/firstframe-02.md',
  kind: 'director_first_frame_prompt',
  bytes: 128,
  created_at: '2026-12-10T00:00:00Z',
}

const resolveUrl = 'http://localhost/api/v1/sessions/sess-1/action-items/item-ff-review/resolve'
// 产物 id 里的斜杠会被客户端编成单段路径（`sess-1%2Fdirector%2F...`），MSW 按路径
// 字面匹配——不编码就匹配不上，GET 落空、界面显示「网络错误」（#379 复审实测，
// 这条不改，下面「提交意见」的 payload 断言永远跑不到）。
const contentUrl = `http://localhost/api/v1/artifacts/${encodeURIComponent(artifact.artifact_id)}/content`

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

function mountCard(withArtifact = true) {
  return mount(DirectorFirstframeReviewCard, {
    props: { sessionId: 'sess-1', item, artifact: withArtifact ? artifact : null },
  })
}

function button(wrapper: ReturnType<typeof mountCard>, label: string) {
  return wrapper.findAll('button').find((entry) => entry.text() === label)!
}

beforeEach(() => {
  resetSessionToken()
  server.use(
    http.get(contentUrl, () =>
      HttpResponse.text('第 2 段首帧词：雨夜街口，撑黑伞的成年女性，中景。', {
        headers: { 'Content-Type': 'text/plain' },
      }),
    ),
  )
})

describe('DirectorFirstframeReviewCard', () => {
  it('点名第 2 段并显示本段首帧词正文', async () => {
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('第 2 段')
    expect(wrapper.text()).toContain('雨夜街口')
    expect(wrapper.text()).toContain('只重出本段')
  })

  it('没有词文件时卡仍在，只提示还没登记', async () => {
    const wrapper = mountCard(false)
    await settle()

    expect(wrapper.find('[data-director-firstframe-review]').exists()).toBe(true)
    expect(wrapper.text()).toContain('词文件还没登记')
    expect(button(wrapper, '通过').exists()).toBe(true)
  })

  it('通过只发 decision=approve', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mountCard()
    await settle()

    await button(wrapper, '通过').trigger('click')
    await settle()

    expect(bodies).toEqual([{ decision: 'approve' }])
    expect(wrapper.emitted('resolved')).toHaveLength(1)
  })

  it('修改意见按画面级提交：layer=frame + 原文', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mountCard()
    await settle()

    await wrapper.find('textarea').setValue('把黑伞换成红伞')
    // jsdom 里点 type=submit 的按钮不会真的提交表单，直接派发 submit 事件走
    // `@submit.prevent` 那条路（#379 复审实测：原先点按钮，bodies 永远为空）。
    await wrapper.find('form').trigger('submit')
    await settle()

    expect(bodies).toEqual([
      {
        decision: 'revise',
        revisions: [{ layer: FIRSTFRAME_REVISION_LAYER, text: '把黑伞换成红伞' }],
      },
    ])
    expect(wrapper.emitted('resolved')).toHaveLength(1)
  })

  it('空意见即时拦下，不发请求', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post(resolveUrl, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(null, { status: 202 })
      }),
    )
    const wrapper = mountCard()
    await settle()

    await wrapper.find('form').trigger('submit')
    await settle()

    expect(bodies).toEqual([])
    expect(wrapper.text()).toContain('修订内容不能为空')
  })
})
