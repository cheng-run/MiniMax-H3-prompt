import { describe, expect, it } from 'vitest'

import type { PipelineNode } from '@/api/client'

import { createNodeLabel } from './nodeLabels'

// 节点清单来自契约 `/api/v1/pipeline-nodes`（#415）：前端不再持有标签表，这里用一份
// 与契约同形的夹具验证「精确名 → 标签、带段号 → 模板展开、未知 → 原名」三条行为。
function node(
  overrides: Partial<PipelineNode> & Pick<PipelineNode, 'code' | 'label'>,
): PipelineNode {
  return {
    modes: ['base'],
    chain: 'stage1_mainstream',
    children: [],
    per_segment: false,
    skip_when: '',
    director_modes: [],
    ...overrides,
  }
}

const nodes: PipelineNode[] = [
  node({ code: 'producer', label: '制片' }),
  node({ code: 'director_rewrite', label: '第 {n} 段改词', per_segment: true }),
]

describe('createNodeLabel：契约节点清单 → 进度节点标签', () => {
  it('精确节点名取清单里的中文标签', () => {
    expect(createNodeLabel(nodes)('producer')).toBe('制片')
  })

  it('带段号的节点按模板展开，段号去掉前导零（第 2 段，不是第 02 段）', () => {
    const label = createNodeLabel(nodes)
    expect(label('director_rewrite-02')).toBe('第 2 段改词')
    expect(label('director_rewrite-11')).toBe('第 11 段改词')
  })

  it('清单里没有的节点回退原名，不隐藏（否则界面像卡死）', () => {
    const label = createNodeLabel(nodes)
    expect(label('mystery_node')).toBe('mystery_node')
    // 带段号但前缀不在清单里的同样回退，不误展开。
    expect(label('mystery_node-03')).toBe('mystery_node-03')
  })

  it('空清单（端点还没回来）时全部回退原名', () => {
    expect(createNodeLabel([])('producer')).toBe('producer')
  })
})
