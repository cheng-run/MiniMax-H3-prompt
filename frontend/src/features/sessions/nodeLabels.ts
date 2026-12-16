import type { PipelineNode } from '@/api/client'

// 进度节点名 → 中文标签的唯一翻译口（#415 / spec #414 共享章）。
//
// 标签**不再住前端**：后端 ``node_manifest`` 是节点清单的唯一真源，经
// ``GET /api/v1/pipeline-nodes`` 下发进契约；这里只把契约条目编成查询函数。
// 手抄一份标签表必然漂移（改词节点 ``director_rewrite-NN`` 曾长期显示英文原名），
// 所以这个模块里不许出现任何「代码名 → 中文」的字面量。
export type NodeLabelLookup = (node: string) => string

// 带段号的进度节点名：后端拼成 ``<前缀>-NN``（两位段号），清单里该前缀的条目
// ``per_segment`` 为真、标签用 ``{n}`` 占位。这个约定只住在这里一处。
const SEGMENT_SUFFIX = /^(.+)-(\d+)$/

/** 用契约里的节点清单编出一个「节点名 → 中文标签」查询函数。 */
export function createNodeLabel(nodes: PipelineNode[]): NodeLabelLookup {
  const exact = new Map<string, string>()
  const perSegment = new Map<string, string>()
  for (const node of nodes) {
    if (node.per_segment) {
      perSegment.set(node.code, node.label)
    } else {
      exact.set(node.code, node.label)
    }
  }
  return (node: string): string => {
    const hit = exact.get(node)
    if (hit) {
      return hit
    }
    const match = SEGMENT_SUFFIX.exec(node)
    if (match) {
      const template = perSegment.get(match[1]!)
      if (template) {
        // 段号去掉前导零：事件里是 ``02``，界面要「第 2 段」而不是「第 02 段」。
        return template.replace('{n}', String(Number(match[2])))
      }
    }
    // 未知节点回退原名：隐藏它会让界面看起来卡死了。
    return node
  }
}
