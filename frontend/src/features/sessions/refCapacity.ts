// 参考素材的官方容量上限（D7 spec §8 / #255）。9+3+3 = 15 > 12，所以「12 文件」是
// **独立**上限，不是前三者之和。
//
// 数字的唯一真源是 Python 侧的 `src/minimax_h3_prompt/ref_capacity.py`
// （MAX_PICTURES / MAX_VIDEOS / MAX_AUDIOS / MAX_FILES，外部契约、不是本仓调参），
// 经 `GET /api/v1/ref-capacity`（#423）下发 = 契约 `RefCapacityOut`。前端只渲染下发数：
// 原先按原值镜像一份字面量，改那边不会跟着变；镜像删掉后容量条读契约，还没拉到时
// 不渲染（不拿旧数顶替）。服务端仍会在超限时回 422 `ref_capacity_exceeded`。
import type { RefCapacity } from '@/api/client'

export type { RefCapacity }

// 官方三型的显示名；key 与契约里的 `brief.refs[].kind` 同词表。
export const REF_KIND_LABELS = {
  picture: '图',
  video: '视频',
  audio: '音频',
} as const

export type RefKind = keyof typeof REF_KIND_LABELS

// 台账四态的显示名（#279）：`pending` 是「阶段 1 派生了这一件、还没交回来」，
// `registered` 是「交回了、还没校对过」（校对没过会回 `pending` 等重交，不是一个
// 长期态）——两件事不能都说成「已登记」。
export const REF_STATUS_LABELS: Record<string, string> = {
  pending: '待交',
  registered: '校对中',
  passed: '已定稿',
  abandoned: '已放弃',
}

// 素材分区的三态（#283）：清单还没派生 / 循环里逐件交 / 循环走完。
// 三个状态不是新增的业务状态，而是「台账 + 阶段 1 是否收尾」的推导结果。
export type AssetPhase = 'created' | 'asset_loop' | 'after'

/** 这一行还会不会再变成一张图：定稿与放弃都不会。 */
export function isRefSettled(ref: { status: string }): boolean {
  return ref.status === 'passed' || ref.status === 'abandoned'
}

export interface CapacityRow {
  kind: RefKind | 'files'
  label: string
  used: number
  cap: number
  over: boolean
}

/** 按台账算四档用量；任一档超过上限即 `over`（素材分区据此变红）。
 *
 * 上限只读契约下发的 `capacity`（#423）：没拉到时返回空表，调用方据此不渲染容量条，
 * 不拿任何前端默认数顶替。调用方负责先滤掉**已放弃**的行：它们永远不会交出正本，
 * 算进用量会让容量条凭空变红。
 */
export function capacityRows(
  refs: ReadonlyArray<{ kind: string }>,
  capacity?: RefCapacity,
): CapacityRow[] {
  if (!capacity) {
    return []
  }
  const kinds: RefKind[] = ['picture', 'video', 'audio']
  const rows: CapacityRow[] = kinds.map((kind) => {
    const used = refs.filter((ref) => ref.kind === kind).length
    const cap = capacity[kind]
    return { kind, label: REF_KIND_LABELS[kind], used, cap, over: used > cap }
  })
  const total = refs.length
  rows.push({
    kind: 'files',
    label: '文件',
    used: total,
    cap: capacity.files,
    over: total > capacity.files,
  })
  return rows
}
