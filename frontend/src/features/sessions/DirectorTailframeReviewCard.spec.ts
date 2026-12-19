import { flushPromises, mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken, type ActionItemOut, type ArtifactInfo } from '@/api/client'
import { server } from '@/test/server'

import DirectorTailframeReviewCard from './DirectorTailframeReviewCard.vue'
import { TAILFRAME_REVISION_LAYER } from './reviewLayers'

// 导演台 fl2v 的段尾帧词审批卡（#452 / #430）：显示本段词正文，通过＝挂本段段视频待办，
// 修改＝只重出本段。`layer` 只收内部档名（服务端按它判画面级修订），常量从
// reviewLayers 取——前端不再另写一个 'frame' 字面量。
const item: ActionItemOut = {
  item_id: 'item-tf-review',
  kind: 'director_tailframe_review',
  status: 'pending',
  created_at: '2026-12-19T00:00:00Z',
  resolved_at: '',
  reason: '段尾帧词批准门未通过：本段尾帧词未经人批准（文字裁定事实），批准后才允许交该段成片。',
  segment_index: 2,
}

const artifact: ArtifactInfo = {
  artifact_id: 'sess-1/director/tailframe-02.md',
  name: 'director/tailframe-02.md',
  kind: 'director_tailframe_prompt',
  bytes: 128,
  created_at: '2026-12-19T00:00:00Z',
}

const resolveUrl = 'http://localhost/api/v1/sessions/sess-1/action-items/item-tf-review/resolve'
// 产物 id 里的斜杠会被客户端编成单段路径（`sess-1%2Fdirector%2F...`），MSW 按路径
// 字面匹配——不编码就匹配不上，GET 落空、界面显示「网络错误」（与段首帧词卡同一条纪律）。
const contentUrl = `http://localhost/api/v1/artifacts/${encodeURIComponent(artifact.artifact_id)}/content`

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

function mountCard(withArtifact = true) {
  return mount(DirectorTailframeReviewCard, {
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
      HttpResponse.text('第 2 段尾帧词：雨夜街口尽头，她站在旧楼门前回望，中景。', {
        headers: { 'Content-Type': 'text/plain' },
      }),
    ),
  )
})

describe('DirectorTailframeReviewCard', () => {
  it('点名第 2 段并显示本段尾帧词正文与批准门原因', async () => {
    const wrapper = mountCard()
    await settle()

    expect(wrapper.find('[data-director-tailframe-review]').exists()).toBe(true)
    expect(wrapper.text()).toContain('第 2 段的段尾帧词')
    expect(wrapper.text()).toContain('旧楼门前回望')
    expect(wrapper.text()).toContain('只重出本段')
    expect(wrapper.find('[data-tailframe-reason]').text()).toContain('段尾帧词批准门')
  })

  it('没有词文件时卡仍在，只提示还没登记', async () => {
    const wrapper = mountCard(false)
    await settle()

    expect(wrapper.find('[data-director-tailframe-review]').exists()).toBe(true)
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

    await wrapper.find('textarea').setValue('把回望改成撑伞走远')
    // jsdom 里点 type=submit 的按钮不会真的提交表单，直接派发 submit 事件走
    // `@submit.prevent` 那条路（与段首帧词卡同一条纪律）。
    await wrapper.find('form').trigger('submit')
    await settle()

    // 期望值钉服务端的线缆契约（内部档名 frame），不拿被测常量自比：否则常量被
    // 改成别的层时卡与断言一起变，修层变异永远存活（#437 复审实测）。
    expect(TAILFRAME_REVISION_LAYER).toBe('frame')
    expect(bodies).toEqual([
      {
        decision: 'revise',
        revisions: [{ layer: 'frame', text: '把回望改成撑伞走远' }],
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
