import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { PipelineNode } from '@/api/client'

import ProgressBand from './ProgressBand.vue'
import {
  buildNodeSteps,
  buildProgress,
  progressPercent,
  retryableChainPrefix,
  type ProgressView,
} from './progress'

// 逐节点六态与双真按钮（#417）：清单按契约形状给夹具，状态只从快照取——
// 前端不自建节点序表、不自算分母，这两条是本票的硬口径，用例就钉这两处。
function node(
  overrides: Partial<PipelineNode> & Pick<PipelineNode, 'code' | 'label'>,
): PipelineNode {
  return {
    modes: ['base'],
    chain: 'stage1_mainstream',
    children: [],
    skip_when: '',
    per_segment: false,
    ...overrides,
  }
}

const manifest: PipelineNode[] = [
  node({ code: 'producer', label: '制片' }),
  node({ code: 'director', label: '导演' }),
  node({
    code: 'parallel_designers',
    label: '人物与场景设计',
    children: ['character_designer', 'background_designer'],
  }),
  node({ code: 'character_designer', label: '人物设计' }),
  node({ code: 'background_designer', label: '背景设计' }),
  node({ code: 'storyboard', label: '分镜' }),
]

const snapshot = {
  total: 4,
  nodes: [
    { code: 'producer', state: 'done' },
    { code: 'director', state: 'done' },
    { code: 'parallel_designers', state: 'done' },
    { code: 'character_designer', state: 'done' },
    { code: 'storyboard', state: 'failed' },
  ],
}

describe('buildNodeSteps：逐节点六态按清单与快照现推（#417）', () => {
  it('清单里的每一格都建成，状态只按快照，未开始的保留为 pending', () => {
    const steps = buildNodeSteps(manifest, snapshot)
    const byCode = new Map(steps.map((step) => [step.code, step]))

    expect(byCode.get('producer')?.state).toBe('done')
    expect(byCode.get('storyboard')?.state).toBe('failed')
    // background_designer 没有快照记录：显示未开始，而不是消失（US6）。
    expect(byCode.get('background_designer')?.state).toBe('pending')
    expect(byCode.get('storyboard')?.label).toBe('分镜')
  })

  it('并行组合节点展开子项格，子项状态同样只看快照记录', () => {
    const steps = buildNodeSteps(manifest, snapshot)
    const group = steps.find((step) => step.code === 'parallel_designers')!

    expect(group.children.map((child) => child.code)).toEqual([
      'character_designer',
      'background_designer',
    ])
    expect(group.children[0]?.state).toBe('done')
    expect(group.children[1]?.state).toBe('pending')
  })

  it('清单未加载时为空表：没有清单就画不出格，不自建节点序表兜底', () => {
    expect(buildNodeSteps([], snapshot)).toEqual([])
  })

  it('素材循环格带整档件数（台账现算），不进节点分母（#423）', () => {
    // 夹具刻意混入非 Picture 行与已放弃行：总数只数 Picture、已过只数 passed——
    // 与后端台账口径一致；件数挂在 asset 链那格上，其余格不得携带。
    const withAsset = [
      ...manifest,
      node({ code: 'asset_write', label: '素材出词', chain: 'asset' }),
      node({ code: 'asset_proofread', label: '素材校对', chain: 'asset' }),
    ]
    const refs = [
      { kind: 'picture', status: 'passed' },
      { kind: 'picture', status: 'pending' },
      { kind: 'video', status: 'passed' },
      { kind: 'picture', status: 'abandoned' },
    ] as never[]
    const steps = buildNodeSteps(withAsset, snapshot, refs)
    const write = steps.find((step) => step.code === 'asset_write')!

    expect(write.assetProgress).toEqual({ passed: 1, total: 2 })
    expect(steps.find((step) => step.code === 'producer')?.assetProgress).toBeUndefined()
  })

  it('百分比只由已完成÷应跑总数派生，分母为 0 时是 0', () => {
    expect(progressPercent(2, 4)).toBe(50)
    expect(progressPercent(1, 3)).toBe(33)
    expect(progressPercent(0, 0)).toBe(0)
    expect(progressPercent(9, 4)).toBe(100)
  })
})

describe('buildProgress：逐节点字段只从快照取（#417）', () => {
  it('nodeTotal 只读快照 total，nodeDoneCount 只数快照里的 done 格子', () => {
    const view = buildProgress({
      route: 'base',
      variant: 'T2VA',
      duration: 5,
      directorMode: '',
      status: 'failed',
      actionItems: [],
      artifacts: [],
      segments: [],
      refs: [],
      progress: null,
      snapshotProgress: snapshot,
      nodeLabels: (code: string) => code,
      nodeManifest: manifest,
      now: Date.UTC(2026, 10, 14),
    })

    expect(view.nodeTotal).toBe(4)
    expect(view.nodeDoneCount).toBe(4)
    expect(view.nodeSteps?.length).toBe(manifest.length)
  })
})

function bandView(overrides: Partial<ProgressView> = {}): ProgressView {
  return {
    steps: [],
    nodeLabel: null,
    previousLabel: null,
    nodeState: null,
    elapsedMs: null,
    nodeSteps: buildNodeSteps(manifest, snapshot),
    nodeTotal: 4,
    nodeDoneCount: 4,
    retryableNodes: retryableChainPrefix(manifest),
    ...overrides,
  }
}

describe('ProgressBand：逐节点区与双真按钮（#417）', () => {
  it('六态都渲染成格子，失败格给「从此节点重试」并带失败点', async () => {
    const onRetryFrom = vi.fn()
    const wrapper = mount(ProgressBand, {
      props: { view: bandView(), onRetryFrom },
    })

    expect(wrapper.find('[data-node="storyboard"]').attributes('data-state')).toBe('failed')
    expect(wrapper.text()).toContain('未开始')
    expect(wrapper.text()).toContain('4/4')
    const retry = wrapper.find('[data-retry-from="storyboard"]')
    expect(retry.exists()).toBe(true)
    expect(retry.text()).toBe('从此节点重试')
    await retry.trigger('click')
    expect(onRetryFrom).toHaveBeenCalledWith('storyboard')
  })

  it('等待检查点格给「查看并裁定后放行」，点了回调父层', async () => {
    const onReviewCheckpoint = vi.fn()
    const view = bandView()
    view.nodeSteps = view.nodeSteps!.map((step) =>
      step.code === 'storyboard' ? { ...step, state: 'waiting_checkpoint' as const } : step,
    )
    const wrapper = mount(ProgressBand, {
      props: { view, onReviewCheckpoint },
    })

    const review = wrapper.find('[data-review-checkpoint]')
    expect(review.exists()).toBe(true)
    expect(review.text()).toBe('查看并裁定后放行')
    expect(wrapper.find('[data-retry-from="storyboard"]').exists()).toBe(false)
    await review.trigger('click')
    expect(onReviewCheckpoint).toHaveBeenCalledTimes(1)
  })

  it('非阶段 1 失败格不渲染重试按钮：后端不支持点名截断，点了必 409（#417 补洞）', () => {
    const view = bandView()
    view.nodeSteps = [
      ...view.nodeSteps!,
      { code: 'segment_plan', label: '分段规划', state: 'failed', children: [] },
    ]
    view.retryableNodes = retryableChainPrefix(manifest)
    const wrapper = mount(ProgressBand, {
      props: { view, onRetryFrom: vi.fn() },
    })

    expect(wrapper.find('[data-node="segment_plan"]').attributes('data-state')).toBe('failed')
    expect(wrapper.find('[data-retry-from="segment_plan"]').exists()).toBe(false)
    // 阶段 1 链上的失败格仍给按钮（可见性收窄只动不支持的那一面）。
    expect(wrapper.find('[data-retry-from="storyboard"]').exists()).toBe(true)
  })

  it('没有失败格、没有检查点格时不渲染任何动作按钮（禁假按钮）', () => {
    const wrapper = mount(ProgressBand, {
      props: {
        view: bandView({
          nodeSteps: [
            { code: 'producer', label: '制片', state: 'done', children: [] },
            { code: 'storyboard', label: '分镜', state: 'done', children: [] },
          ],
        }),
        onRetryFrom: vi.fn(),
        onReviewCheckpoint: vi.fn(),
      },
    })

    expect(wrapper.find('[data-testid="node-steps"]').exists()).toBe(true)
    expect(wrapper.findAll('button').length).toBe(0)
  })

  it('没有逐节点信号时整区不渲染', () => {
    const wrapper = mount(ProgressBand, {
      props: { view: bandView({ nodeSteps: [], nodeTotal: 0, nodeDoneCount: 0 }) },
    })

    expect(wrapper.find('[data-testid="node-steps"]').exists()).toBe(false)
  })

  it('素材整档件数挂在素材格上，第几件／共几件可见（#423）', () => {
    const view = bandView()
    view.nodeSteps = [
      ...view.nodeSteps!,
      {
        code: 'asset_write',
        label: '素材出词',
        state: 'started',
        children: [],
        assetProgress: { passed: 1, total: 3 },
      },
    ]
    const wrapper = mount(ProgressBand, { props: { view } })

    const cell = wrapper.find('[data-node="asset_write"]')
    expect(cell.find('[data-asset-progress]').exists()).toBe(true)
    expect(cell.text()).toContain('第 2 件／共 3 件')
    expect(cell.attributes('aria-label')).toContain('第 2 件／共 3 件')
    // 节点百分比仍只读 nodeTotal 分母：件数不得混进节点进度行。
    expect(wrapper.find('.nodes__meta').text()).toContain('4/4')
  })
})
