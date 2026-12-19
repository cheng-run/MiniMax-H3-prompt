import type {
  ActionItemOut,
  ArtifactInfo,
  PipelineNode,
  RefOut,
  SegmentOut,
  SessionDetail,
} from '@/api/client'

import type { NodeLabelLookup } from './nodeLabels'

// 概览分区顶部的步骤带（#272）：把「这条路线一共要经过哪些步骤、现在到哪一步」
// 从快照与流上进度算成一份**纯数据**。没有 DOM、没有定时器、没有全局状态——
// 输入全在参数里，所以短视频/长片/15 段/失败态都能直接用单测钉住。
//
// 数据来源只有两处（与 #271 的实时接入约定一致）：
//   - 快照：状态、人工待办、产物、段列表、**进度完成态**——业务事实；
//   - 流：`job.progress` 的 stage/node/时间——纯展示，不写快照。
// 步骤状态是这两处的**推导结果**，不是新的业务状态。
//
// 为什么完成态要读快照（#416）：事件补发只给「游标之前最近一条进度」，刷新时靠它
// 猜，跑过的节点会全丢；后端把逐节点状态落进快照（`SessionProgressOut`），这里照读。

export type StepState = 'done' | 'current' | 'pending' | 'skipped'

/** 进度节点的六个状态（spec #414 共享章）；「未开始」＝快照里没有这一格。 */
export type NodeRunState = 'started' | 'done' | 'skipped' | 'waiting_checkpoint' | 'failed'

/** 逐节点格的六态（#417）：在事件五态之上补「未开始」——清单里的格子还没跑到时
 * 就该显示这一态，而不是消失或留空。清单由契约节点清单现推（见 `buildNodeSteps`），
 * 前端不自建节点序表。 */
export type NodeStepState = NodeRunState | 'pending'

/** 一格逐节点进度：节点名、中文名、六态；并行组合节点另带子项两态计数。 */
export interface NodeStep {
  /** 进度事件里的节点代码名（带段号的为完整名，如 `segment_write-02`）。 */
  code: string
  label: string
  state: NodeStepState
  /** 并行组合节点的子项格（展开行）；非组合节点为空。子项状态优先取快照里同代码名
   * 的记录；没有记录且组合节点已是终态（done/skipped）时继承组合节点状态（#437 retro：
   * 组合节点只发自己的进度事件、子项代码从不单独发，原先子项恒显「未开始」与父格
   * 「已完成」打架——用户 2026-12-19 实跑截图可见 人物与场景设计已完成、人物设计未开始）。 */
  children: NodeStep[]
  /** 素材循环整档的「第几件／共几件」（#423）：只挂在素材循环那一格上，由台账
   * 现算（refs 的 Picture 行数＋pass 态行数），不进节点分母、也不进百分比。
   * 其余节点格恒为 undefined，界面据此决定要不要画这一句。 */
  assetProgress?: { passed: number; total: number }
}

/** 快照里的逐节点完成态（`SessionDetail.progress` 的最小切片）。
 *
 * `nodes` 可缺省：生成契约里它是可选字段（旧会话没有逐节点表），消费侧按空表处理，
 * 让刷新后的旧会话走「无进度信号」而不是类型裂缝（#416）。 */
export interface SnapshotProgressView {
  total: number
  nodes?: { code: string; state: string }[]
}

export interface ProgressStep {
  key: string
  label: string
  state: StepState
  /** 附加说明（今天只有分段循环的 `x/y`）；空串表示不显示。 */
  detail: string
}

export interface ProgressView {
  steps: ProgressStep[]
  /** 当前节点的中文名（未知回退原名）；没有进度信号时为 null。 */
  nodeLabel: string | null
  /** 最近一条 `done` 事件的节点中文名——「上一步」。 */
  previousLabel: string | null
  /** 当前节点的六态之一（开始/失败/等待检查点/已跳过）；没有信号时为 null。 */
  nodeState: NodeRunState | null
  /** 当前节点 started 事件到 `now` 的毫秒数；不在跑或没有起点时为 null。 */
  elapsedMs: number | null
  /** 逐节点六态格（#417）：按节点清单与快照现推；没有进度信号时为空表。 */
  nodeSteps?: NodeStep[]
  /** 应跑总数分母（#417）：只取快照 `progress.total`，前端不自算链长。 */
  nodeTotal?: number
  /** 已完成节点数（#417）：完成态格子数，分母同样只读快照。 */
  nodeDoneCount?: number
  /** 可点名截断重试的节点代码集（#417）：只含阶段 1 链前缀里的节点（见
   * `retryableChainPrefix`）；失败格不在此集合里就不渲染重试按钮——点了必
   * 409 或被默认步进吞掉的按钮不许出现。 */
  retryableNodes?: ReadonlySet<string>
}

/** 流上 `job.progress` 的展示切片（由 useSessionStream 汇总，不进快照）。 */
export interface JobProgressView {
  stage: string | null
  node: string | null
  status: NodeRunState | null
  /** 当前节点 started 事件的时刻（epoch ms）。 */
  startedAt: number | null
  /** 最近一条 done 事件的节点名。 */
  previousNode: string | null
}

export interface ProgressInput {
  /** 路线：`base` / `ref` / `director`（与 `SessionDetail.mode` 同源）。 */
  route: string
  variant: string
  duration: number
  /** 导演台的生成模式（`brief.director_mode`）：`t2v` / `i2v` / `fl2v` / `r2v`。 */
  directorMode: string
  status: SessionDetail['status']
  actionItems: ActionItemOut[]
  artifacts: ArtifactInfo[]
  segments: SegmentOut[]
  /** 参考素材台账摘要（`brief.refs`）：素材循环的 `n` 从这里数 Picture。 */
  refs: RefOut[]
  progress: JobProgressView | null
  /** 快照里的进度完成态（`SessionDetail.progress`，#416）：刷新后由此恢复。 */
  snapshotProgress?: SnapshotProgressView | null
  /** 节点名 → 中文标签的查询口（来自契约 `/api/v1/pipeline-nodes`，见 nodeLabels.ts）。 */
  nodeLabels: NodeLabelLookup
  /** 节点清单（契约 ``GET /api/v1/pipeline-nodes`` 的条目，#417）：逐节点六态格
   * 按它现推；缺省（旧调用方、清单未加载）时逐节点区为空，前端不自建节点序表。 */
  nodeManifest?: PipelineNode[]
  /** 计算已耗时的「现在」（epoch ms）；由调用方给，保持函数纯。 */
  now: number
}

// 长片判据与后端 `step_machine.LONG_FORM_MIN_SECONDS` 同值（>10 秒，D6 §3）。
// 步骤带只判「要不要列分段三步」，真正的路线判据仍由后端给。
export const LONG_FORM_SECONDS = 10
// 帧链变体集合与后端 `brief_parser.FRAME_VARIANTS` 同源（契约允许这三档）。
// base 的创建界面只开 T2VA/FL2VA，但 I2VA/L2VA 是导演台 i2v/fl2v 的帧变体，
// 会话读回时会出现在 `brief.variant` 上——判据不能只认 FL2VA。
export const FRAME_VARIANTS = ['I2VA', 'FL2VA', 'L2VA'] as const
const FRAME_VARIANT_SET: ReadonlySet<string> = new Set(FRAME_VARIANTS)
// 导演台里需要开场首帧（i2v 首帧 / fl2v 首尾帧）的模式；t2v/r2v 没有这一格的
// 真实收图，但步骤带恒列（#427）：文生模式显式「已跳过」，消失会让用户分不清
// 「本模式不需要」和「忘跑了」。这一份模式集是呈现面（哪一格显示已跳过），
// 不是选链面——放行哪一格仍只由后端 `is_mainstream_brief` 一份说了算。
const DIRECTOR_START_FRAME_MODES: ReadonlySet<string> = new Set(['i2v', 'fl2v'])
// 素材循环只逐件处理 Picture（视频/音频没有 `assets/picture-NN.md`），
// 与后端 `kinds.KIND_PICTURE` 同值。
const KIND_PICTURE = 'picture'

interface StepDefinition {
  key: string
  label: string
}

// 每条路线各一份步骤定义，集中在这一个模块：新增路线时只加一条链，状态推导
// 仍走同一套（比较 key 的顺序），不会出现第二份步骤表。
const BASE_SHORT_STEPS: StepDefinition[] = [
  { key: 'stage1', label: '阶段 1' },
  { key: 'review', label: '审查' },
  { key: 'frame', label: '帧提交' },
  { key: 'stage2', label: '阶段 2' },
  { key: 'complete', label: '完成' },
]

const BASE_LONG_STEPS: StepDefinition[] = [
  { key: 'stage1', label: '阶段 1' },
  { key: 'review', label: '审查' },
  { key: 'frame', label: '帧提交' },
  { key: 'stage2', label: '阶段 2' },
  { key: 'segment_plan', label: '分段规划' },
  { key: 'segment_loop', label: '分段循环' },
  { key: 'assemble', label: '拼接' },
  { key: 'complete', label: '完成' },
]

// ref：审查通过后先逐件定稿资产图（素材循环），再问一次要不要补交视频/音频
// （补交档，#284），然后进阶段 2；分段循环一律存在（单段也走同一套待办与拼接），
// 拼接是段循环的内部收尾、不单独占一格。
const REF_STEPS: StepDefinition[] = [
  { key: 'stage1', label: '阶段 1' },
  { key: 'review', label: '审查' },
  { key: 'asset_loop', label: '素材循环' },
  { key: 'asset_extra', label: '素材补交' },
  { key: 'stage2', label: '阶段 2' },
  { key: 'segment_loop', label: '分段循环' },
  { key: 'complete', label: '完成' },
]

// 导演台里走素材台账、要逐件定稿的模式（r2v）：素材格与 ref 章同一格定义
// （#432，复用 #423 整档件数口径），只在该模式下出现，不另立第二份格。
const DIRECTOR_ASSET_MODES: ReadonlySet<string> = new Set(['r2v'])

// 导演台：审查后可能先收开场首帧（r2v 先走素材循环），阶段 2 之后是打包，段循环走完停在交付闸门。
const DIRECTOR_STEPS: StepDefinition[] = [
  { key: 'stage1', label: '阶段 1' },
  { key: 'review', label: '审查' },
  { key: 'start_frame', label: '开场帧' },
  { key: 'asset_loop', label: '素材循环' },
  { key: 'stage2', label: '阶段 2' },
  { key: 'pack', label: '打包' },
  { key: 'segment_loop', label: '段循环' },
  { key: 'delivery', label: '交付' },
  { key: 'complete', label: '完成' },
]

const STAGE_RANK: Record<string, number> = {
  stage1: 0,
  asset_loop: 1,
  // 补交档夹在两者之间（#284）；用小数是为了不动既有的整数比较（它们问的是
  // 「阶段 2 开始了吗 / 阶段 1 结束了吗」，两者都不该被这一档改变）。
  asset_extra: 1.5,
  stage2: 2,
  packing: 3,
  segmenting: 4,
}

function rankOf(stage: string | null): number {
  return stage === null ? -1 : (STAGE_RANK[stage] ?? -1)
}

function isPending(items: ActionItemOut[], kind: string): boolean {
  return items.some((item) => item.kind === kind && item.status === 'pending')
}

function hasItem(items: ActionItemOut[], kind: string): boolean {
  return items.some((item) => item.kind === kind)
}

function hasResolved(items: ActionItemOut[], kind: string): boolean {
  return items.some((item) => item.kind === kind && item.status === 'resolved')
}

/** 从快照与流上进度抽出三条路线共用的判定事实（不猜业务状态，只做分类）。 */
interface RouteFacts {
  completed: boolean
  /** 流上进度只有「正在跑」时才算当前步骤：等待人工/失败后服务端补发的最后一条
   *  往往是 done（节点已经跑完），照它走会把步骤带钉在上一跳，与快照事实打架。 */
  progressActive: boolean
  stage: string | null
  node: string
  stageRank: number
  pendingReview: boolean
  pendingFrame: boolean
  pendingSegmentVideo: boolean
  pendingAsset: boolean
  pendingExtra: boolean
  hasExtraItem: boolean
  pendingStart: boolean
  pendingSegmentImage: boolean
  pendingDelivery: boolean
  hasStage1Review: boolean
  hasResolvedReview: boolean
  hasResolvedStart: boolean
  scriptArtifact: boolean
  // 阶段 2 已发生的产物事实：旧整片词（#410 已删出口，只作旧会话兼容）与
  // 现行段词（``segment_prompt``，段规划/写段后落盘）同属这一档——新会话
  // 永远没有整片词那一件，主锚点仍是段词与 ``totalSegments``；整片词只兜
  // 旧盘面的「阶段 2 已发生」读数，不因它在而假装整片词还在产（#412）。
  stage2Artifact: boolean
  directorPackArtifact: boolean
  totalSegments: number
  passedSegments: number
}

function routeFacts(input: ProgressInput): RouteFacts {
  const stage = input.progress?.stage ?? null
  const node = input.progress?.node ?? ''
  const completed = input.status === 'completed'
  const progressActive =
    input.progress !== null && (input.status === 'running' || input.progress.status === 'started')
  return {
    completed,
    progressActive,
    stage,
    node,
    stageRank: rankOf(stage),
    pendingReview: isPending(input.actionItems, 'stage1_review'),
    pendingFrame: isPending(input.actionItems, 'frame_submission'),
    pendingSegmentVideo: isPending(input.actionItems, 'segment_video'),
    pendingAsset: isPending(input.actionItems, 'asset_image'),
    pendingExtra: isPending(input.actionItems, 'asset_extra'),
    hasExtraItem: hasItem(input.actionItems, 'asset_extra'),
    pendingStart: isPending(input.actionItems, 'director_start_image'),
    pendingSegmentImage: isPending(input.actionItems, 'director_segment_image'),
    pendingDelivery: isPending(input.actionItems, 'director_delivery'),
    hasStage1Review: hasItem(input.actionItems, 'stage1_review'),
    hasResolvedReview: hasResolved(input.actionItems, 'stage1_review'),
    hasResolvedStart: hasResolved(input.actionItems, 'director_start_image'),
    scriptArtifact: input.artifacts.some((artifact) => artifact.kind === 'script'),
    stage2Artifact: input.artifacts.some(
      (artifact) => artifact.kind === 'video_prompt' || artifact.kind === 'segment_prompt',
    ),
    directorPackArtifact: input.artifacts.some((artifact) => artifact.kind === 'director_pack'),
    totalSegments: input.segments.length,
    passedSegments: input.segments.filter((segment) => segment.status === 'passed').length,
  }
}

/** base 的当前步骤：由流上 stage/node 优先，其次由快照事实推。 */
function baseCurrentKey(input: ProgressInput, facts: RouteFacts): string | null {
  if (facts.completed) {
    return null // 全部 done，没有当前步骤
  }
  const { progressActive, stage, node, stageRank } = facts
  const longForm = input.duration > LONG_FORM_SECONDS
  const hasFrameStep = FRAME_VARIANT_SET.has(input.variant.toUpperCase())
  const { totalSegments: total, passedSegments: passed } = facts

  if (progressActive && stageRank >= 0) {
    if (stage === 'stage1') {
      return 'stage1'
    }
    if (stage === 'stage2') {
      return 'stage2'
    }
    if (stage === 'segmenting') {
      if (node === 'segment_plan') {
        return 'segment_plan'
      }
      if (node === 'segment_assemble') {
        return 'assemble'
      }
      return 'segment_loop'
    }
  }

  const stage1Done =
    stageRank >= 2 ||
    facts.hasStage1Review ||
    facts.scriptArtifact ||
    facts.pendingFrame ||
    total > 0
  const reviewDone =
    stage1Done &&
    !facts.pendingReview &&
    (stageRank >= 2 ||
      facts.hasResolvedReview ||
      facts.pendingFrame ||
      facts.pendingSegmentVideo ||
      total > 0 ||
      facts.stage2Artifact)
  const stage2Done = stageRank >= 4 || total > 0 || facts.stage2Artifact

  if (facts.pendingReview) {
    return 'review'
  }
  if (hasFrameStep && facts.pendingFrame) {
    return 'frame'
  }
  if (facts.pendingSegmentVideo) {
    return 'segment_loop'
  }
  if (total > 0) {
    return passed === total ? (longForm ? 'assemble' : 'stage2') : 'segment_loop'
  }
  if (!reviewDone) {
    return 'stage1'
  }
  if (longForm && stage2Done) {
    return 'segment_plan'
  }
  // running 且审查已过、段表还没落盘：多半在阶段 2（规划要等阶段 2 收尾）。
  return 'stage2'
}

/** ref 的当前步骤：阶段 1 → 审查 → 素材循环 → 阶段 2 → 分段循环 → 完成。 */
function refCurrentKey(input: ProgressInput, facts: RouteFacts): string | null {
  if (facts.completed) {
    return null
  }
  const { progressActive, stage, stageRank } = facts
  if (progressActive) {
    if (stage === 'stage1') {
      return 'stage1'
    }
    if (stage === 'asset_loop') {
      return 'asset_loop'
    }
    if (stage === 'asset_extra') {
      return 'asset_extra'
    }
    if (stage === 'stage2') {
      return 'stage2'
    }
    if (stage === 'segmenting') {
      return 'segment_loop'
    }
  }
  if (facts.pendingReview) {
    return 'review'
  }
  if (facts.pendingAsset) {
    return 'asset_loop'
  }
  if (facts.pendingExtra) {
    return 'asset_extra'
  }
  if (facts.pendingSegmentVideo || facts.totalSegments > 0) {
    return 'segment_loop'
  }
  // 阶段 2 已经开始（产物或流上最后一条阶段标签都算）。
  if (facts.stage2Artifact || stageRank >= 2) {
    return 'stage2'
  }
  // 补交待办出现过且已不在等（不 pending）＝循环走完、补交也落定了：下一步就是
  // 阶段 2，即便阶段 2 的产物还没落盘。没有这一条会退回「素材循环」，看起来像
  // 循环又活过来了。
  if (facts.hasExtraItem) {
    return 'stage2'
  }
  // 素材循环动过（有件待办或已产出资产图词）同样证明阶段 1 与审查都已过去。
  const assetLoopStarted =
    input.actionItems.some((item) => item.kind === 'asset_image') ||
    input.artifacts.some((artifact) => artifact.kind === 'asset_prompt')
  const stage1Done =
    stageRank >= 1 || facts.hasStage1Review || facts.scriptArtifact || assetLoopStarted
  if (!stage1Done) {
    return 'stage1'
  }
  return 'asset_loop'
}

/** 导演台的当前步骤：阶段 1 → 审查 → 开场帧 → 阶段 2 → 打包 → 段循环 → 交付 → 完成。 */
function directorCurrentKey(
  facts: RouteFacts,
  hasStartFrame: boolean,
  hasAssetLoop = false,
): string | null {
  if (facts.completed) {
    return null
  }
  const { progressActive, stage, node, stageRank } = facts
  if (progressActive) {
    if (stage === 'stage1') {
      return 'stage1'
    }
    // 素材循环图外步的阶段标签（#432）：与 ref 章同一标签，当前步落到素材格而不是阶段 1。
    if (hasAssetLoop && stage === 'asset_loop') {
      return 'asset_loop'
    }
    if (stage === 'stage2') {
      return 'stage2'
    }
    if (stage === 'packing') {
      return 'pack'
    }
    if (stage === 'segmenting') {
      // 交付归档 job 也记 `segmenting` 阶段标签，用节点名分开。
      return node === 'director_delivery' ? 'delivery' : 'segment_loop'
    }
  }
  if (facts.pendingReview) {
    return 'review'
  }
  if (hasStartFrame && facts.pendingStart) {
    return 'start_frame'
  }
  // 素材待办在等交图时当前步就是素材格（#432）：与 ref 章 asset_image 待办同口径，
  // 放在段图/交付待办之前，免得素材还没走完就跳到段循环格。
  if (hasAssetLoop && facts.pendingAsset) {
    return 'asset_loop'
  }
  if (facts.pendingSegmentImage || facts.pendingSegmentVideo) {
    return 'segment_loop'
  }
  if (facts.pendingDelivery) {
    return 'delivery'
  }
  if (facts.totalSegments > 0) {
    // 全部段通过后只剩交付闸门（归档 job 跑的时候流上进度已经把它标成 delivery）。
    return facts.passedSegments === facts.totalSegments ? 'delivery' : 'segment_loop'
  }
  if (facts.directorPackArtifact) {
    // 打包已落盘、段表还没进快照：段循环马上开始。
    return 'segment_loop'
  }
  const stage1Done = stageRank >= 1 || facts.hasStage1Review || facts.scriptArtifact
  if (!stage1Done) {
    return 'stage1'
  }
  // 审查已过、阶段 2 未开始：r2v 落在素材格（审查决议在素材循环之前，#432）。
  if (hasAssetLoop && facts.hasResolvedReview && stageRank < 2) {
    return 'asset_loop'
  }
  if (!facts.hasResolvedReview) {
    return 'review'
  }
  if (hasStartFrame && !facts.hasResolvedStart) {
    return 'start_frame'
  }
  return 'stage2'
}

/** ref 的素材循环进度：n 只数 Picture（素材循环只逐件处理 Picture）。 */
function refAssetProgress(
  input: ProgressInput,
  facts: RouteFacts,
): { passed: number; total: number } {
  const total = input.refs.filter((ref) => ref.kind === KIND_PICTURE).length
  const items = input.actionItems.filter((item) => item.kind === 'asset_image')
  const pending = items.find((item) => item.status === 'pending')
  const lastResolved = items.reduce(
    (max, item) => (item.status === 'resolved' ? Math.max(max, item.asset_index ?? 0) : max),
    0,
  )
  let passed: number
  if (pending) {
    // 等待的这件还没交：已过件数就是它前面那几件。
    passed = (pending.asset_index ?? 1) - 1
  } else if (facts.stage2Artifact || facts.totalSegments > 0) {
    // 已进阶段 2／段循环：素材循环整个收尾了。
    passed = total
  } else if (facts.progressActive && facts.node === 'asset_proofread') {
    // 正在校对刚交的这一件：它已 resolve 但还没定稿，别算作已通过。
    passed = Math.max(0, lastResolved - 1)
  } else {
    passed = lastResolved
  }
  return { passed: Math.min(passed, total), total }
}

/** 把「当前步骤」翻译成有序步骤上的三种状态；当前步骤之后（含）按顺序铺开。
 *
 * ``skippedKeys``（#427）：恒列但本模式跳过的格子显式标 skipped（开场帧对
 * t2v/r2v）——排在当前步之前也不能标 done，标 done 会把「没跑」说成「跑完」；
 * 排在当前步之后同样是 skipped 而不是 pending，两态在读屏与刻度上要分得清。
 */
function applyStates(
  steps: StepDefinition[],
  currentKey: string | null,
  detailOf: (key: string) => string,
  skippedKeys: ReadonlySet<string> = new Set(),
): ProgressStep[] {
  const currentIndex =
    currentKey === null ? steps.length : steps.findIndex((step) => step.key === currentKey)
  return steps.map((step, index) => ({
    key: step.key,
    label: step.label,
    state: skippedKeys.has(step.key)
      ? 'skipped'
      : currentIndex === steps.length || index < currentIndex
        ? 'done'
        : index === currentIndex
          ? 'current'
          : 'pending',
    detail: detailOf(step.key),
  }))
}

/** 仍算「当前步骤」的节点状态：跑着、失败未处置、停在检查点。 */
const ACTIVE_NODE_STATES: ReadonlySet<string> = new Set(['started', 'waiting_checkpoint', 'failed'])

/** 快照里最后一个满足判据的节点及其下标；没有返回 -1。 */
function lastNodeIndex(
  nodes: { code: string; state: string }[],
  predicate: (state: string) => boolean,
): number {
  for (let index = nodes.length - 1; index >= 0; index -= 1) {
    if (predicate(nodes[index]!.state)) {
      return index
    }
  }
  return -1
}

/** 当前节点的一句话前缀（#416）：失败/等待检查点/已跳过要照实说，别一律叫「当前」。 */
export function nodeHeadline(state: NodeRunState | null, label: string): string {
  switch (state) {
    case 'failed':
      return `失败：${label}`
    case 'waiting_checkpoint':
      return `等待检查点：${label}`
    case 'skipped':
      return `已跳过：${label}`
    default:
      return `当前：${label}`
  }
}

/** 步骤的「当前节点 + 已耗时 + 上一步」：三条路线共用同一份出口。 */
function finishView(input: ProgressInput, steps: ProgressStep[]): ProgressView {
  const progress = input.progress
  const running = input.status === 'running'
  const elapsedMs =
    running && progress?.status === 'started' && progress.startedAt !== null
      ? Math.max(0, input.now - progress.startedAt)
      : null

  // 完成态以快照为准（#416）：流上进度只说明「此刻在跑哪一格」，刷新后没有它时
  // 读完快照里最后一个进行中/失败/等待检查点的节点，以及它之前最后一个已跑完的节点。
  const nodes = input.snapshotProgress?.nodes ?? []
  const activeIndex = lastNodeIndex(nodes, (state) => ACTIVE_NODE_STATES.has(state))
  const active = activeIndex >= 0 ? nodes[activeIndex]! : null
  // 「上一步」只取当前节点之前的：并排事件里排在后面的 done 不是它。
  const previousIndex = lastNodeIndex(
    nodes.slice(0, activeIndex >= 0 ? activeIndex : nodes.length),
    (state) => state === 'done' || state === 'skipped',
  )
  const previous = previousIndex >= 0 ? nodes[previousIndex]! : null

  // 流上进度比快照新（正在跑的那一刻）：节点与状态以流为准，快照只补「上一步」。
  const streamNode = progress?.node ?? null
  const nodeCode = streamNode ?? active?.code ?? null
  const nodeState: NodeRunState | null =
    streamNode !== null
      ? (progress?.status ?? 'started')
      : active !== null
        ? (active.state as NodeRunState)
        : null
  const previousCode = progress?.previousNode ?? previous?.code ?? null

  // 完成态没有「当前步骤」：刷新时补发的最后一条 done 进度不能变成一句
  // 「当前：终检」挂在一个已经交付的会话上。
  const completed = input.status === 'completed'
  // 逐节点六态（#417 / #437 retro）：清单按路线与导演台生成模式过滤后现推。
  // 分母/分子取自过滤后的格子（完成格数 ÷ 本会话适用的格子数）——原口径分母读
  // 快照 total（那是「最近一次 run 计划长度」，跨 job 累计后与格子数对不上，终态
  // 快照里只剩一个 job 的节点时显示过 `1/0 · 0%`）；清单契约本身就是适用节点的
  // 唯一真源，按它计数不会另生一份链长。
  // 素材整档件数（#423）单独现算：只数台账 Picture 行（已放弃不算），只挂在
  // asset 链那一组格上，不进 nodeTotal/nodeDoneCount 的分母与分子。
  const nodeSteps = buildNodeSteps(input.nodeManifest ?? [], input.snapshotProgress, input.refs, {
    route: input.route,
    directorMode: input.directorMode,
  })
  const nodeTotal = nodeSteps.length
  const nodeDoneCount = nodeSteps.filter((step) => step.state === 'done').length
  return {
    steps,
    nodeState: !completed ? nodeState : null,
    nodeLabel: !completed && nodeCode ? input.nodeLabels(nodeCode) : null,
    previousLabel: !completed && previousCode ? input.nodeLabels(previousCode) : null,
    elapsedMs,
    nodeSteps,
    nodeTotal,
    nodeDoneCount,
    retryableNodes: retryableChainPrefix(input.nodeManifest ?? []),
  }
}

/** 段循环的 `x/y`（三条路线同一口径；没有段表时不显示）。 */
function segmentDetail(facts: RouteFacts): string {
  return facts.totalSegments > 0 ? `${facts.passedSegments}/${facts.totalSegments}` : ''
}

export function buildProgress(input: ProgressInput): ProgressView {
  const facts = routeFacts(input)

  if (input.route === 'ref') {
    const currentKey = refCurrentKey(input, facts)
    const asset = refAssetProgress(input, facts)
    const detailOf = (key: string): string => {
      if (key === 'asset_loop') {
        return asset.total > 0 ? `${asset.passed}/${asset.total}` : ''
      }
      return key === 'segment_loop' ? segmentDetail(facts) : ''
    }
    return finishView(input, applyStates(REF_STEPS, currentKey, detailOf))
  }

  if (input.route === 'director') {
    // 开场帧步恒列（#427）：DIRECTOR_STEPS 全列、不按模式过滤掉这一格。需要
    // 真实收图的模式（i2v/fl2v，或快照里还留着这条待办的旧会话）走既有当前步
    // 推导；文生模式（t2v/r2v）这一格显式已跳过，分清「没跑」和「忘跑」。
    const needsStartFrame =
      DIRECTOR_START_FRAME_MODES.has(input.directorMode.toLowerCase()) ||
      hasItem(input.actionItems, 'director_start_image')
    const skippedKeys = needsStartFrame ? new Set<string>() : new Set(['start_frame'])
    // 素材格只在 r2v 出现（与 ref 章同一格定义，#432）：按契约模式面过滤，
    // 前端只渲染不自建节点表；开场帧格（#427）恒列不进这份过滤——文生模式
    // 显式已跳过，素材格才按模式出现，两条恒列口径互不覆盖。
    const hasAssetLoop =
      DIRECTOR_ASSET_MODES.has(input.directorMode.toLowerCase()) ||
      hasItem(input.actionItems, 'asset_image')
    const definitions = DIRECTOR_STEPS.filter((step) => step.key !== 'asset_loop' || hasAssetLoop)
    const currentKey = directorCurrentKey(facts, needsStartFrame, hasAssetLoop)
    // 素材格整档件数与 ref 章同口径（台账现算，不进节点计数分母，#423/#432）。
    const asset = hasAssetLoop ? refAssetProgress(input, facts) : null
    const detailOf = (key: string): string => {
      if (key === 'asset_loop' && asset) {
        return asset.total > 0 ? `${asset.passed}/${asset.total}` : ''
      }
      return key === 'segment_loop' ? segmentDetail(facts) : ''
    }
    return finishView(input, applyStates(definitions, currentKey, detailOf, skippedKeys))
  }

  const longForm = input.duration > LONG_FORM_SECONDS
  const hasFrameStep = FRAME_VARIANT_SET.has(input.variant.toUpperCase())
  const definitions = (longForm ? BASE_LONG_STEPS : BASE_SHORT_STEPS).filter(
    (step) => step.key !== 'frame' || hasFrameStep,
  )
  const currentKey = baseCurrentKey(input, facts)
  const detailOf = (key: string): string => (key === 'segment_loop' ? segmentDetail(facts) : '')
  return finishView(input, applyStates(definitions, currentKey, detailOf))
}

/** 待办的入口分区：卡片实际挂在哪一格，就指哪一格。 */
export type PendingTarget = 'review' | 'segments' | 'delivery'

interface PendingKindSpec {
  /** 「等待你操作」那一行的中文说明。 */
  text: (item: ActionItemOut, refs: RefOut[]) => string
  /** 真正能处理它的分区——文案与入口必须出自同一条待办，否则会各指一处。 */
  target: PendingTarget
}

// 待办 kind → 文案与入口（#276 / 2026-11-21 layout）。它和步骤带同层常驻，判据与
// 步骤带用同一份 pending 事实（`status === 'pending'` + kind），不新增业务状态。
// **一张表**而不是文案表加一张入口表：两张表会在加 kind 时只补一张，提示说「在哪
// 处理」而按钮指向另一格。需要段号/件号的 kind 从待办自带的索引取；素材的 Picture
// 语义名从 refs 台账取。入口按卡片实际所在分区填（AssetExtraCard / AssetImageCard /
// 帧卡都挂在「审查与待办」，段视频表单在「分段」，交付卡在「交付」）。
const PENDING_KINDS: Record<string, PendingKindSpec> = {
  stage1_review: { text: () => '审查阶段 1 结果', target: 'review' },
  frame_submission: { text: () => '提交首帧/尾帧素材', target: 'review' },
  segment_video: {
    text: (item) => (item.segment_index ? `提交第 ${item.segment_index} 段视频` : '提交段视频'),
    target: 'segments',
  },
  asset_image: {
    text: (item, refs) => {
      const number = item.asset_index ?? 0
      if (!number) {
        return '交回素材图'
      }
      const name = refs.find((ref) => ref.kind === KIND_PICTURE && ref.number === number)?.name
      return name ? `交回第 ${number} 件素材图 · ${name}` : `交回第 ${number} 件素材图`
    },
    target: 'review',
  },
  // 补交口（#284）：循环之后的阻塞决定点，两句答案都在卡片上。
  asset_extra: { text: () => '确认要不要补交素材视频/音频', target: 'review' },
  director_start_image: { text: () => '提交开场首帧', target: 'review' },
  // i2v 多段的段首帧词审批（#386）：可能同时挂着多条，文案必须点名是哪一段。
  director_firstframe_review: {
    text: (item) =>
      item.segment_index ? `审批第 ${item.segment_index} 段段首帧词` : '审批段首帧词',
    target: 'review',
  },
  // fl2v 有尾帧槽段的尾帧词审批（#452 / #430）：与段首帧词同形，同样可能多条，
  // 文案必须点名是哪一段——否则用户不知道界面停在哪一段的批准门。
  director_tailframe_review: {
    text: (item) =>
      item.segment_index ? `审批第 ${item.segment_index} 段段尾帧词` : '审批段尾帧词',
    target: 'review',
  },
  director_segment_image: {
    text: (item) => (item.segment_index ? `提交第 ${item.segment_index} 段首帧图` : '提交段首帧图'),
    target: 'review',
  },
  director_delivery: { text: () => '交付成片与最终包', target: 'delivery' },
  // 新主干两处检查点（#407）：镜头表审在逐镜写词前，词终审在 POST/SEQUENCE
  // 门之后——文案要点名是哪一处停顿，别让用户以为还是阶段 1 那张审查卡。
  mainstream_shot_review: { text: () => '审查镜头表（逐镜写词前）', target: 'review' },
  mainstream_prompt_review: { text: () => '终审逐镜词', target: 'review' },
}

// 未知 kind 的兜底文案：后端先加了一种人工待办、前端这版还不认识时，「等待你操作」
// 整行不能消失——那会让用户以为无事可做，而会话其实正卡在一个没有入口的待办上。
const UNKNOWN_PENDING_HINT = '有新的待办需要处理'

export interface PendingAction {
  text: string
  /** 入口分区；未知 kind 为 null（那类卡片前端还没有，指过去只会是个空分区）。 */
  target: PendingTarget | null
}

/**
 * 当前待办的中文说明与入口；没有任何待处理的人工待办时为 null。
 *
 * 优先精确文案：任一已知 kind 处于 pending 就按它翻译；全是未知 kind 时回退一句
 * 通用说明，**不返回 null**——未知待办同样是「等你操作」，整行消失等于静默丢提示。
 */
export function pendingAction(actionItems: ActionItemOut[], refs: RefOut[]): PendingAction | null {
  const known = actionItems.find(
    (entry) => entry.status === 'pending' && entry.kind in PENDING_KINDS,
  )
  if (known) {
    const spec = PENDING_KINDS[known.kind]!
    return { text: spec.text(known, refs), target: spec.target }
  }
  const unknown = actionItems.find((entry) => entry.status === 'pending')
  return unknown ? { text: UNKNOWN_PENDING_HINT, target: null } : null
}

/** 每个入口分区各有多少条待处理——给分区 tab 上的计数徽标用。 */
export function pendingCountsByTarget(
  actionItems: ActionItemOut[],
): Partial<Record<PendingTarget, number>> {
  const counts: Partial<Record<PendingTarget, number>> = {}
  for (const item of actionItems) {
    if (item.status !== 'pending') {
      continue
    }
    const spec = PENDING_KINDS[item.kind]
    if (!spec) {
      continue
    }
    counts[spec.target] = (counts[spec.target] ?? 0) + 1
  }
  return counts
}

/** 已耗时的中文写法：秒级直接给秒，分钟级补两位秒。 */
export function formatElapsed(ms: number): string {
  const totalSeconds = Math.floor(Math.max(0, ms) / 1000)
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  if (minutes === 0) {
    return `${seconds} 秒`
  }
  return `${minutes} 分 ${String(seconds).padStart(2, '0')} 秒`
}

/** 六态事件值是否合法：快照里的状态是后端写入的，这里只做防御性过滤，
 * 不认的值按「未开始」处理，而不是让它在界面上变成一个不存在的格子。 */
const NODE_RUN_STATES: ReadonlySet<string> = new Set([
  'started',
  'done',
  'skipped',
  'waiting_checkpoint',
  'failed',
])

function nodeRunStateOf(code: string, byCode: ReadonlyMap<string, string>): NodeStepState {
  const state = byCode.get(code)
  return state !== undefined && NODE_RUN_STATES.has(state) ? (state as NodeRunState) : 'pending'
}

/** 一条清单条目在该会话的路线/生成模式下是否可能出现（#437 retro）。
 *
 * 先按路线 ``modes`` 过滤（base/ref/director），导演台再按 ``director_modes`` 细分：
 * 空数组＝四种导演台模式都列；非空＝只列其中的模式（r2v 不列首帧词/尾帧词，
 * i2v/fl2v 不列素材循环）。判据来源是后端节点清单契约，前端不另抄一份模式表。 */
function nodeApplies(node: PipelineNode, route?: string, directorMode?: string): boolean {
  if (route && !node.modes.includes(route)) {
    return false
  }
  const directorModes = node.director_modes ?? []
  if (route === 'director' && directorModes.length > 0) {
    return directorModes.includes((directorMode ?? '').toLowerCase())
  }
  return true
}

/** 按段号模板展开标签：``第 {n} 段写词`` + 2 → ``第 2 段写词``；无段号形态
 * （阶段 2 整表写段事件不带后缀）去掉「第 {n} 段」前缀留「写词」，不留空段号。 */
function segmentLabel(template: string, suffix: string | null): string {
  if (suffix === null) {
    return template.replace(/第\s*\{n\}\s*段/, '').trim() || template.replace('{n}', '').trim()
  }
  return template.replace('{n}', String(Number(suffix)))
}

export interface NodeStepScope {
  /** 路线：base/ref/director；缺省时不做路线过滤（旧调用方/单测夹具）。 */
  route?: string
  /** 导演台生成模式：t2v/i2v/fl2v/r2v；缺省按空串参与 director_modes 过滤。 */
  directorMode?: string
}

/**
 * 按节点清单与快照现推逐节点六态格（#417 / #437 retro）。
 *
 * 清单来自契约 ``GET /api/v1/pipeline-nodes``（``PipelineNode[]``），顺序即展示
 * 顺序；先按路线与导演台生成模式过滤（不适用的节点不画，见 ``nodeApplies``），
 * 状态只从快照 ``progress.nodes`` 取（code → state）。没有状态记录的格子显示
 * 「未开始」而不是消失——「没跑」和「忘跑」必须能分清（US6）。并行组合节点
 * （``children`` 非空）展开子项格；带段号模板按快照里实际出现的 ``-NN`` 代码展开。
 * 清单未加载（空表）时返回空表：没有清单就画不出格，前端不自建节点序表兜底。
 */
export function buildNodeSteps(
  manifest: PipelineNode[],
  snapshot: SnapshotProgressView | null | undefined,
  refs: ReadonlyArray<{ kind: string; status: string }> = [],
  scope: NodeStepScope = {},
): NodeStep[] {
  if (!manifest.length) {
    return []
  }
  const entries = snapshot?.nodes ?? []
  const byCode = new Map<string, string>()
  for (const entry of entries) {
    byCode.set(entry.code, entry.state)
  }
  const labelOf = (node: PipelineNode): string => node.label.replace('{n}', '')
  // 素材整档件数（#423）：与后端台账同口径——只数 Picture，已放弃的行永远不会
  // 交出正本、不计总数；已过只数 passed。件数是展示量，现算现挂，不落任何状态。
  const pictureRefs = refs.filter((ref) => ref.kind === KIND_PICTURE && ref.status !== 'abandoned')
  const assetProgress = {
    passed: pictureRefs.filter((ref) => ref.status === 'passed').length,
    total: pictureRefs.length,
  }
  // 并行子项需要先建索引：清单条目按链顺序给出，子项（children 里的代码名）
  // 在清单里有独立条目（含中文名），展开时按代码名取那一条的标签，不另抄表。
  const bySpecCode = new Map<string, PipelineNode>()
  for (const node of manifest) {
    bySpecCode.set(node.code, node)
  }
  const applies = (node: PipelineNode): boolean =>
    nodeApplies(node, scope.route, scope.directorMode)
  const steps: NodeStep[] = []
  for (const node of manifest) {
    if (!applies(node)) {
      continue
    }
    // 带段号节点（#437 retro）：清单给的是模板（如 director_finalize），真实事件带
    // `-NN` 后缀（director_finalize-01）。按快照里实际出现的同前缀代码逐段展开；
    // 一个都没出现且没有无后缀记录时整族不画——模板格「第 段收尾」不是可执行的格。
    if (node.per_segment) {
      const suffixed = entries.filter(
        (entry) => entry.code.startsWith(`${node.code}-`) && /^[A-Za-z0-9_]+-\d+$/.test(entry.code),
      )
      if (suffixed.length > 0) {
        for (const entry of suffixed) {
          const suffix = entry.code.slice(node.code.length + 1)
          steps.push({
            code: entry.code,
            label: segmentLabel(node.label, suffix),
            state: nodeRunStateOf(entry.code, byCode),
            children: [],
          })
        }
        continue
      }
      if (!byCode.has(node.code)) {
        continue
      }
      steps.push({
        code: node.code,
        label: segmentLabel(node.label, null),
        state: nodeRunStateOf(node.code, byCode),
        children: [],
      })
      continue
    }
    const state = nodeRunStateOf(node.code, byCode)
    const children: NodeStep[] = (node.children ?? [])
      .filter((childCode) => {
        const childSpec = bySpecCode.get(childCode)
        return !childSpec || applies(childSpec)
      })
      .map((childCode) => {
        const childSpec = bySpecCode.get(childCode)
        const own = byCode.get(childCode)
        // 子项从不单发进度事件：组合节点已到终态而子项无记录时继承父格状态，
        // 否则「人物与场景设计已完成」下面挂着三行「未开始」自相矛盾。
        const inherited =
          own === undefined && (state === 'done' || state === 'skipped') ? state : undefined
        const childState = nodeRunStateOf(childCode, byCode)
        return {
          code: childCode,
          label: childSpec ? labelOf(childSpec) : childCode,
          state: inherited ?? childState,
          children: [],
        }
      })
    steps.push({
      code: node.code,
      label: labelOf(node),
      state,
      children,
      // 只挂在 asset 链那一组格上（清单 chain 字段是唯一判据）：件数是整档进度，
      // 不是节点进度的一部分，挂错链就会被进度条读成节点格的子计数。
      ...(node.chain === 'asset' ? { assetProgress } : {}),
    })
  }
  return steps
}

/** 进度百分比（#417）：已完成 ÷ 应跑总数。分母只取快照 ``progress.total``，
 * 前端不自算链长——自算一份分母与后端发射点现推的那份必然漂移（US4）。 */
export function progressPercent(done: number, total: number): number {
  if (total <= 0) {
    return 0
  }
  const clamped = Math.min(Math.max(done, 0), total)
  return Math.floor((clamped / total) * 100)
}

/** 可点名截断重试的节点集（#417）：节点清单开头的连续阶段 1 链条目。
 *
 * 后端「从此节点重试」只支持阶段 1 的所选链截断（`jobs._ensure_retry_node_in_chain`），
 * 且当前步进必须是阶段 1。前端按同一口径收窄按钮可见性——清单里排在统一
 * 阶段 1 链（``stage1_mainstream``）之后的图外步（分段/素材/导演台）失败时
 * 靠普通推进按盘面事实续跑，点名重试没有截断语义，渲染按钮只会点出一个必
 * 409 的假入口。此函数只做**可见性收窄**，合法性终审仍在后端入口。
 */
export function retryableChainPrefix(manifest: PipelineNode[]): ReadonlySet<string> {
  const codes = new Set<string>()
  for (const node of manifest) {
    if (node.chain !== 'stage1_mainstream') {
      break
    }
    codes.add(node.code)
  }
  return codes
}
