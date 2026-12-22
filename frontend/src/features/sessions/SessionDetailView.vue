<script setup lang="ts">
import { ArrowLeft } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import {
  ApiError,
  cancelSessionJob,
  getSession,
  listPipelineNodes,
  listRefCapacity,
  listRouteCapabilities,
  startSessionJob,
  type ActionItemOut,
  type ArtifactInfo,
} from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'
import LoadingState from '@/components/ui/LoadingState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import { useUiStore, type WorkbenchTab } from '@/stores/ui'

import AssetsTab from './AssetsTab.vue'
import ArtifactsTab from './ArtifactsTab.vue'
import AssetExtraCard from './AssetExtraCard.vue'
import AssetImageCard from './AssetImageCard.vue'
import DeleteSessionConfirm from './DeleteSessionConfirm.vue'
import DeliveryTab from './DeliveryTab.vue'
import DirectorFirstframeReviewCard from './DirectorFirstframeReviewCard.vue'
import DirectorTailframeReviewCard from './DirectorTailframeReviewCard.vue'
import MainstreamPromptReviewCard from './MainstreamPromptReviewCard.vue'
import MainstreamShotReviewCard from './MainstreamShotReviewCard.vue'
import DirectorSegmentImageCard from './DirectorSegmentImageCard.vue'
import DirectorStartImageCard from './DirectorStartImageCard.vue'
import { directorFirstFramePromptName, directorTailframePromptName } from './artifactKinds'
import { canvasFact, filmSizeFact } from './facts'
import FrameSubmissionCard from './FrameSubmissionCard.vue'
import FrameSubmissionReceipt from './FrameSubmissionReceipt.vue'
import { newIdempotencyKey } from './keys'
import { createNodeLabel } from './nodeLabels'
import {
  buildProgress,
  pendingAction,
  pendingCountsByTarget,
  type JobProgressView,
  type ProgressView,
} from './progress'
import ProgressBand from './ProgressBand.vue'
import { isRefSettled } from './refCapacity'
import { findRouteCapability } from './routeCapabilities'
import ReviewTab from './ReviewTab.vue'
import SegmentsTab from './SegmentsTab.vue'
import { canDeleteSession, statusLabel, statusTone, stepLabel } from './status'
import { SESSION_STREAM_FETCH, useSessionStream } from './useSessionStream'

// 工作台单页（D4 spec §4）：四分区是页内 tab、不进 URL，刷新回概览。
// 壳与分区切换、实时失效订阅与运行控制（#231）；审查与修订（#232）；
// 素材与帧提交（#233）；产物与交付（#234）。
//
// 会话标识本身含斜杠（`<slug>/GEN001`），路由参数用 `:id(.*)` 承接；这里把它原样
// 交给生成客户端，URL 编码由 openapi-fetch 负责。
const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const queryClient = useQueryClient()

const sessionId = computed(() => {
  const id = route.params.id
  return Array.isArray(id) ? (id[0] ?? '') : (id ?? '')
})

// 快照是唯一数据源（spec §6.1）：刷新即重拉，不做事件投影。
const { data, isPending, isError, error } = useQuery({
  queryKey: computed(() => ['session', sessionId.value]),
  queryFn: () => getSession(sessionId.value),
  enabled: computed(() => sessionId.value.length > 0),
  retry: false,
})

// 节点清单来自契约（#415）：进度条的节点中文名只从这里翻译，前端没有手抄表。
// 清单是全局常量、与会话无关，和详情分开查——它在没拉到会话时也能先把标签备好。
const { data: pipelineNodes } = useQuery({
  queryKey: ['pipeline-nodes'],
  queryFn: listPipelineNodes,
})
const nodeLabels = computed(() => createNodeLabel(pipelineNodes.value?.nodes ?? []))

// 参考素材容量四档（#423）：数字只读契约，前端不再镜像一份字面量；与节点清单同
// 形分开查（全局常量、与会话无关）。还没拉到时容量条不渲染，不拿旧数顶替。
const { data: refCapacity } = useQuery({
  queryKey: ['ref-capacity'],
  queryFn: listRefCapacity,
})

// 路线能力描述符（#463 / spec #455）：步骤带、分区、素材台账与根帧重出矩阵都只读
// GET /api/v1/route-capabilities 下发的当前行。失败时显示错误与重试，不拿本地常量
// 猜一条路线继续渲染或提交。
const {
  data: routeCapabilities,
  error: routeCapabilitiesError,
  isPending: routeCapabilitiesPending,
  isFetching: routeCapabilitiesFetching,
  refetch: refetchRouteCapabilities,
} = useQuery({
  queryKey: ['route-capabilities'],
  queryFn: listRouteCapabilities,
  retry: false,
})
const routeCapability = computed(() => {
  const detail = data.value
  if (!detail || !routeCapabilities.value) {
    return null
  }
  return findRouteCapability(routeCapabilities.value.routes, {
    route: detail.mode,
    variant: detail.brief.variant,
    directorMode: detail.brief.director_mode ?? '',
  })
})
const routeCapabilitiesUnavailable = computed(
  () =>
    routeCapabilitiesError.value !== null ||
    (routeCapabilities.value !== undefined && routeCapability.value === null),
)
const routeCapabilityErrorText = computed(() =>
  routeCapabilitiesError.value
    ? errorMessageOf(routeCapabilitiesError.value, '路线能力加载失败，请重试。')
    : '当前会话没有匹配的路线能力描述符，请重试。',
)
async function retryRouteCapabilities(): Promise<void> {
  if (routeCapabilitiesFetching.value) {
    return
  }
  await refetchRouteCapabilities()
}

const BASE_TABS: { id: WorkbenchTab; label: string }[] = [
  { id: 'overview', label: '概览与进度' },
  { id: 'review', label: '审查与待办' },
  { id: 'assets', label: '素材' },
  { id: 'artifacts', label: '产物' },
]

// 「分段」分区（D6 spec §4.2 / D7 §5.4 / D8 §6.1；#446 改判据）：看路线与旧盘面事实，
// 不按时长。导演台**恒有**这一格（这条路线永远有段表，哪怕只有一段；段数是规划
// 产物）；ref 一律走段循环，同样恒有。base 主流现行不进段循环、无阶段 2，旧的
// 「>10 秒就出一格」判据已废——只有旧会话盘面里实际有段数据（快照的段列表非空）
// 时才给一块兼容分区，让旧段表仍可读；新 base 会话不再显示无实际用途的空分区。
const tabs = computed(() => {
  const entries = [...BASE_TABS]
  const detail = data.value
  const capability = routeCapability.value
  const hasLegacySegments = (detail?.segments?.length ?? 0) > 0
  // 分段分区按描述符的阶段 1 后流判定（#463）：不是 base_complete 的路线都走段循环，
  // 不再在组件里抄一份 mode 名单；旧 base 会话仍按实际段数据给兼容分区。
  if (
    capability !== null &&
    (capability.post_stage1_flow !== 'base_complete' || hasLegacySegments)
  ) {
    entries.splice(2, 0, { id: 'segments', label: '分段' })
  }
  // 交付分区（D8 §4.7 / #266）：只有导演台恒有——成片与最终包都由导演台导出、再交回。
  // base/ref 的交付形态是「拼接成片/交付文本」，没有这一格。
  if (capability?.post_stage1_flow === 'director_stage2_pack') {
    entries.push({ id: 'delivery', label: '交付' })
  }
  return entries
})

// 事件流只作失效信号：事件、断线重同步都走同一个口——重拉详情与列表两处快照。
// 详情 query 是活动查询，失效后会立刻重拉；列表不活动时只是标记过期。
const streamFetch = inject(SESSION_STREAM_FETCH, undefined)
const {
  connection,
  currentNode,
  currentStage,
  currentNodeStartedAt,
  currentNodeState,
  lastDoneNode,
  start: startStream,
  stop: stopStream,
} = useSessionStream({
  sessionId: () => sessionId.value,
  snapshotCursor: () => data.value?.last_event_seq ?? null,
  onInvalidate: async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['session', sessionId.value] }),
      queryClient.invalidateQueries({ queryKey: ['sessions'] }),
    ])
  },
  fetchImpl: streamFetch,
})

// 快照优先（spec §6.2）：第一次拿到详情之后才订阅，补发起点用快照的 last_event_seq。
let streamArmed = false
function armStream(): void {
  if (streamArmed || !data.value) {
    return
  }
  streamArmed = true
  startStream()
}
watch(data, armStream, { immediate: true })

// 同组件承接不同会话（路由参数变化）时：断掉旧订阅、清掉旧节点、分区回概览。
// 不在这里立刻重置订阅：此时 data 可能还是上一个会话的快照，等新快照落地后
// data 的 watch 再按**新会话**的 last_event_seq 起订阅。
watch(sessionId, () => {
  streamArmed = false
  stopStream()
  currentNode.value = null
  currentStage.value = null
  currentNodeState.value = null
  ui.selectWorkbenchTab('overview')
})

function selectTab(tab: WorkbenchTab): void {
  ui.selectWorkbenchTab(tab)
}

// 页标题（2026-11-21 critique）：这是「跑十几分钟 → 停下 → 人接手」的工具，最关键
// 那一跳发生在用户切到别的标签页的时候，而此前 `document.title` 全仓零写入，标题
// 恒为「MiniMax H3 工作台」——切走就再也收不到任何信号。
// 只在「要人动手」的三态改标题：等待人工 / 失败 / 中断。切回默认态、换会话或离开
// 本页时一律还原，免得把上一个会话的待办留在标签上。
const DEFAULT_TITLE = 'MiniMax H3 工作台'
const ATTENTION_STATUSES: ReadonlySet<string> = new Set(['awaiting_human', 'failed', 'interrupted'])
const pageTitle = computed(() => {
  const detail = data.value
  if (!detail || !ATTENTION_STATUSES.has(detail.status)) {
    return DEFAULT_TITLE
  }
  // 剧情常上百字，标签页只放得下前一小截；取首个换行/标点前的一段。
  const head = (detail.plot || detail.session_id).trim().split(/[\n。，、；]/)[0] ?? ''
  const short = head.length > 20 ? `${head.slice(0, 20)}…` : head
  return `${statusLabel(detail.status)} · ${short} — ${DEFAULT_TITLE}`
})
watch(
  pageTitle,
  (value) => {
    document.title = value
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  document.title = DEFAULT_TITLE
})

// 键盘切换沿用 WAI-ARIA tabs 的 roving tabindex：方向键/Home/End 换分区并移焦点。
// jsdom 不实现 Enter→click，所以真实按键由 Playwright 验证（frontend.md 的坑）。
function onTabKeydown(event: KeyboardEvent): void {
  const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End']
  if (!keys.includes(event.key)) {
    return
  }
  event.preventDefault()
  const index = tabs.value.findIndex((tab) => tab.id === ui.workbenchTab)
  let next = index
  if (event.key === 'ArrowRight') {
    next = (index + 1) % tabs.value.length
  } else if (event.key === 'ArrowLeft') {
    next = (index - 1 + tabs.value.length) % tabs.value.length
  } else if (event.key === 'Home') {
    next = 0
  } else if (event.key === 'End') {
    next = tabs.value.length - 1
  }
  ui.selectWorkbenchTab(tabs.value[next]!.id)
  const buttons = (
    event.currentTarget as HTMLElement
  ).parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')
  buttons?.[next]?.focus()
}

const status = computed(() => data.value?.status)

// 步骤带（#272）：快照 + 流上进度 → 有序步骤。纯函数在 progress.ts，这里只负责
// 喂参数与一个只在 running 时走动的秒表（已耗时是流上事件时间与「现在」的差）。
const now = ref(Date.now())
let clock: ReturnType<typeof setInterval> | null = null
function startClock(): void {
  if (clock === null) {
    clock = setInterval(() => {
      now.value = Date.now()
    }, 1000)
  }
}
function stopClock(): void {
  if (clock !== null) {
    clearInterval(clock)
    clock = null
  }
}
onBeforeUnmount(stopClock)
watch(
  status,
  (value) => {
    if (value === 'running') {
      startClock()
    } else {
      stopClock()
    }
  },
  { immediate: true },
)

// 流上进度只在有节点/上一步时才成立；done 之后节点名还在、但 started 时刻已清空，
// 所以「status」由计时是否存在反推——不再另加一份业务状态。
const streamProgress = computed<JobProgressView | null>(() => {
  if (currentNode.value === null && lastDoneNode.value === null) {
    return null
  }
  const state = currentNodeState.value as JobProgressView['status']
  return {
    stage: currentStage.value,
    node: currentNode.value,
    // 六态以流上事件为准（#416）：没有节点状态时退回「有计时＝在跑」的老判据。
    status:
      currentNode.value !== null
        ? (state ?? (currentNodeStartedAt.value !== null ? 'started' : 'done'))
        : 'done',
    startedAt: currentNodeStartedAt.value,
    previousNode: lastDoneNode.value,
  }
})

const progressView = computed<ProgressView>(() => {
  const detail = data.value
  const capability = routeCapability.value
  if (!detail || !capability) {
    return {
      steps: [],
      nodeLabel: null,
      previousLabel: null,
      nodeState: null,
      elapsedMs: null,
    }
  }
  return buildProgress({
    capability,
    duration: detail.brief.duration,
    status: detail.status,
    actionItems: detail.action_items ?? [],
    artifacts: detail.artifacts ?? [],
    segments: detail.segments ?? [],
    refs: detail.brief.refs ?? [],
    progress: streamProgress.value,
    // 刷新后没有流上进度时，完成态从快照恢复（#416）：不靠事件补发的最近一条进度猜。
    snapshotProgress: detail.progress ?? null,
    nodeLabels: nodeLabels.value,
    // 逐节点六态格按节点清单现推（#417）：清单只从契约读，前端不自建节点序表。
    nodeManifest: pipelineNodes.value?.nodes ?? [],
    now: now.value,
  })
})

// 失败/取消/中断后步骤带仍按快照事实保留「走到了哪一步」（pure 函数里同一套推导），
// 不在组件里另立第二份状态：状态徽章已经说明成败，步骤带只负责最后到达的位置。

// 「等待你操作」常驻行（#276）：与步骤带同层常驻，判据是快照里是否有待处理的人工
// 待办——与步骤带同一份事实，不新增业务状态。真正带副作用的操作仍在各分区，所以这
// 一行只负责把话说到「去哪一格」，点击由上面的按钮完成（2026-11-21 layout：此前它
// 是一行灰字，等待人工的会话在概览分区里全屏没有一个可点的入口）。
// 概览事实表的两行派生文案（#367）：值与措辞都由 `facts.ts` 的纯函数给，组件只渲染。
// 空表（未选画布 / 拿不出声明值）由负责那一行的人自己说清楚——前端不重算尺寸。
const canvasRow = computed(() => (data.value ? canvasFact(data.value) : null))
const filmSizeRow = computed(() => (data.value ? filmSizeFact(data.value) : null))

const pendingActionView = computed(() =>
  pendingAction(data.value?.action_items ?? [], data.value?.brief.refs ?? []),
)

// 分区 tab 上的待办计数（2026-11-21 layout）：让「哪一格在等你」在切过去之前就可见。
// 只给真实挂着卡片的几格计数；未知 kind 不计入——那类卡片前端还没有。
const pendingCounts = computed(() => pendingCountsByTarget(data.value?.action_items ?? []))
const TAB_TARGETS: Partial<Record<WorkbenchTab, 'review' | 'segments' | 'delivery'>> = {
  review: 'review',
  segments: 'segments',
  delivery: 'delivery',
}
function tabPendingCount(tab: WorkbenchTab): number {
  const target = TAB_TARGETS[tab]
  return target ? (pendingCounts.value[target] ?? 0) : 0
}

// 待办行是不是可点的：未知待办没有入口分区，那一行只能是只读文字。
const pendingTarget = computed(() => pendingActionView.value?.target ?? null)
function gotoPending(): void {
  if (pendingTarget.value) {
    selectTab(pendingTarget.value)
  }
}

// 素材分区的三态（#283）：清单还没派生 / 循环里逐件交 / 循环走完。判据全是快照事实，
// 不新增业务状态——阶段 1 审查待办（旧链 `stage1_review` 或统一主干两张卡）与派生落行
// 是同一次写入（#279），它出现即「清单已派生」；剩下的只看台账还有没有既没定稿也没
// 放弃的 Picture。r2v 与 ref 同口径（2026-12-17 修正），两路线共用这一份判据。
// 「空台账 + 未派生」与「本片确实 0 件」因此能分开（#279 的唯一分界）。
const STAGE1_REVIEW_KINDS = new Set([
  'stage1_review',
  'mainstream_shot_review',
  'mainstream_prompt_review',
])
const assetPhase = computed<'created' | 'asset_loop' | 'after'>(() => {
  const detail = data.value
  if (!detail || detail.status === 'created') {
    return 'created'
  }
  const refs = detail.brief.refs ?? []
  const derived =
    refs.length > 0 ||
    (detail.action_items ?? []).some((item) => STAGE1_REVIEW_KINDS.has(item.kind))
  if (!derived) {
    return 'created'
  }
  const unsettled = refs.some((ref) => ref.kind === 'picture' && !isRefSettled(ref))
  return unsettled ? 'asset_loop' : 'after'
})

// 帧提交卡只在 frame_submission 待办仍 pending 时出现；决议后由快照移除。
const pendingFrameItem = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'frame_submission' && item.status === 'pending',
    ) ?? null,
)
// 素材待办卡（D7 §4.4）：ref 会话在阶段 1 之后逐件等「交这张生成结果」，同样一次只一张。
const pendingAssetItem = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'asset_image' && item.status === 'pending',
    ) ?? null,
)
// 素材视频/音频补交待办卡（#279 §补交口 / #284）：循环走完之后的阻塞决定点，
// 「没有，就这样」也是能点下去的答案。它排在素材图卡之后、阶段 2 之前。
const pendingAssetExtraItem = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'asset_extra' && item.status === 'pending',
    ) ?? null,
)
// 素材分区要指出「就是这一件在等你」（#283）：件号取待办本身，不从台账反推——
// 审查还没通过、正在读图校对时台账里也有未定稿行，但那两种情况都没有卡片可指。
const pendingAssetNumber = computed(() => pendingAssetItem.value?.asset_index ?? null)
// 同 kind 的待办可能同时挂多条（#386 段首帧词、#452 尾帧词），必须全部取出逐条给
// 入口；只取第一条会让后面的段停在无卡死端。抽成一处，两个同形过滤器不再各抄一份
// （#437 复审）。
function pendingActionItemsOfKind(kind: string): ActionItemOut[] {
  return (
    data.value?.action_items?.filter((item) => item.kind === kind && item.status === 'pending') ??
    []
  )
}
// 导演台开场首帧卡（D8 §4.4 / §7.1）：i2v / fl2v 审查通过后一个待办收两张图。
// 它不是 base 的 frame_submission——两条路线各自一个 kind，界面也各一张卡。
const pendingDirectorStartItem = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'director_start_image' && item.status === 'pending',
    ) ?? null,
)
// i2v 多段的段首帧词审批（#386）：第 2..N 段的词一次挂出，因此**可能同时有多条**。
// 只取第一条会让后面的段没有审批入口（服务端却允许逐段改），这里必须全部渲染。
const pendingDirectorFirstframeReviews = computed(() =>
  pendingActionItemsOfKind('director_firstframe_review'),
)
// fl2v 有尾帧槽段的尾帧词审批（#452 / #430）：与段首帧词同形，可能同时挂多条；
// 每段都要有独立审批入口，只取第一条会让后面的段停在无卡死端。
const pendingDirectorTailframeReviews = computed(() =>
  pendingActionItemsOfKind('director_tailframe_review'),
)
// 切镜段的段首图（D8 §5.6 / #264）：逐段出现，不是开场首帧的别名。
// i2v 打包前允许任意待交段的段图交回（#386），所以同样可能同时挂多条。
const pendingDirectorSegmentImageItems = computed(
  () =>
    data.value?.action_items?.filter(
      (item) => item.kind === 'director_segment_image' && item.status === 'pending',
    ) ?? [],
)

// 新主干两处检查点（#407）：镜头审卡看镜头表正文，词终审卡看逐镜词正文。
// 两个 kind 各一张卡，都只在 pending 时出现——没有卡的 awaiting_human 在
// 浏览器里是无入口的死端（workbench 不变量）。逐镜词按产物名升序：镜号
// 两位，字典序即镜序。
const pendingMainstreamShotReview = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'mainstream_shot_review' && item.status === 'pending',
    ) ?? null,
)
const pendingMainstreamPromptReview = computed(
  () =>
    data.value?.action_items?.find(
      (item) => item.kind === 'mainstream_prompt_review' && item.status === 'pending',
    ) ?? null,
)
// 按 kind 取镜头表（#412）：文件名住在后端登记表，前端按名字找等于第二份
// 契约，改名时这里会静默取空（守卫 ``test_frontend_artifact_names`` 钉此）。
const mainstreamShotTableArtifact = computed(
  () => (data.value?.artifacts ?? []).find((artifact) => artifact.kind === 'shot_table') ?? null,
)
const perShotPromptArtifacts = computed(() =>
  (data.value?.artifacts ?? [])
    .filter((artifact) => artifact.kind === 'per_shot_prompt')
    .sort((a, b) => a.name.localeCompare(b.name)),
)

// 审批卡要显示本段词正文。产物清单是唯一事实：没有登记就不渲染正文块，但卡仍留
// approve/revise 两个出口（词文件缺失时服务端会给出明确 422）。
function firstframePromptArtifactFor(index: number | null | undefined): ArtifactInfo | null {
  if (!index) {
    return null
  }
  const name = directorFirstFramePromptName(index)
  return (data.value?.artifacts ?? []).find((artifact) => artifact.name === name) ?? null
}
// 尾帧词审批卡同样按产物清单找本段词文件（`director/tailframe-NN.md`）：名字拼接
// 只在 artifactKinds 一处，组件里不另抄文件名模板。
function tailframePromptArtifactFor(index: number | null | undefined): ArtifactInfo | null {
  if (!index) {
    return null
  }
  const name = directorTailframePromptName(index)
  return (data.value?.artifacts ?? []).find((artifact) => artifact.name === name) ?? null
}
const isCreated = computed(() => status.value === 'created')
const canRetry = computed(
  () => status.value === 'failed' || status.value === 'cancelled' || status.value === 'interrupted',
)
// 当前节点只是「最后一条进度信号」：快照里没有节点字段，断线后暂时没有它也不影响
// 业务状态（业务状态永远来自快照）。节点名翻成中文再显示（#272），与步骤带同一份
// 映射；未知节点回退原名，不隐藏。
const runningNode = computed(() =>
  status.value === 'running' && currentNode.value ? nodeLabels.value(currentNode.value) : null,
)
// 步骤标签来自同一条进度事件（stage）：素材循环期间这里显示「素材循环」，
// 而状态徽章仍是七态之一（D7 §5.1：SSE 与徽章都不新增分支）。
const runningStep = computed(() =>
  status.value === 'running' ? stepLabel(currentStage.value) : null,
)
const cancelRequested = computed(() => data.value?.current_job?.cancel_requested === true)
const canCancel = computed(
  () => status.value === 'running' && Boolean(data.value?.current_job?.job_id),
)

// 失败/取消/中断的诊断（2026-11-21 layout）：徽标只说成败，用户看不出「为什么停的、
// 现在重试会从哪接着跑」。两条都从快照里已有的字段推，不新增业务状态：
// 原因来自最近一次跑砸的那个 job（`error_code` / `cancelled_at_node` / `detail`），
// 后果来自服务端的续跑语义（阶段 1 从最后一个已完成节点之后接着跑，见 `stage1_resume`）。
const lastStoppedJob = computed(() => {
  if (!canRetry.value) {
    return null
  }
  const jobs = data.value?.jobs ?? []
  for (let index = jobs.length - 1; index >= 0; index -= 1) {
    const job = jobs[index]!
    if (job.status === 'failed' || job.status === 'cancelled' || job.status === 'interrupted') {
      return job
    }
  }
  return null
})

// 原因：能说清就说清。失败有 `detail`/`error_code`；取消有「停在哪一节点」；中断是
// 服务端重启对账补的标记，`job.interrupted` 的载荷是空的——这时**明说没有记录**，
// 不留一个空白让用户以为界面漏了。
const stopReason = computed(() => {
  if (!canRetry.value) {
    return null
  }
  const job = lastStoppedJob.value
  if (status.value === 'failed') {
    const detail = job?.detail?.trim()
    if (detail) {
      return `原因：${detail}`
    }
    return job?.error_code
      ? `原因：${job.error_code}（服务端未记录详细说明）`
      : '原因：服务端未记录失败原因。'
  }
  if (status.value === 'cancelled') {
    const node = job?.cancelled_at_node
    return node
      ? `原因：你在「${nodeLabels.value(node)}」这一步之后取消了它。`
      : '原因：你取消了这次运行。'
  }
  return '原因：服务重启或连接中断导致这次运行被标记为中断，服务端没有记录具体原因。'
})

// 后果：重试不是「从头再来」。阶段 1 已过闸门就接着跑阶段 2，否则从最后一个已完成
// 节点之后接着跑（`JobRunner._resume_step` / `step_machine.stage1_resume`）。
// 后果：重试不是「从头再来」。服务端按已落盘的事实续跑——阶段 1 已过闸门就接着跑
// 阶段 2，否则从最后一个已完成节点之后接着跑（`JobRunner._resume_step` /
// `step_machine.stage1_resume`）。两种情况的说法本来就一样，不按闸门分叉：分开写
// 只会在后端续跑语义变化时多一句假话。
const retryOutcome = computed(() =>
  canRetry.value ? '重试会从上次停下的地方接着跑，已经跑完的步骤不会重做。' : null,
)

const busy = ref(false)
const runError = ref<string | null>(null)

function errorMessageOf(err: unknown, fallback: string): string {
  return err instanceof ApiError ? (err.problem?.detail ?? err.message) : fallback
}

async function invalidateSnapshot(): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: ['session', sessionId.value] })
  await queryClient.invalidateQueries({ queryKey: ['sessions'] })
}

// created 兜底 / 失败重试都是同一个动作：再 POST 一次 /jobs（ADVANCEABLE_STATUSES）。
async function runJob(): Promise<void> {
  if (busy.value || !sessionId.value) {
    return
  }
  busy.value = true
  runError.value = null
  try {
    await startSessionJob(sessionId.value, newIdempotencyKey())
    await invalidateSnapshot()
  } catch (err) {
    runError.value = errorMessageOf(err, '起跑失败，请稍后重试。')
  } finally {
    busy.value = false
  }
}

// 失败节点格的「从此节点重试」（#417）：带上失败点 POST /jobs，服务端从该节点
// 截断续跑（已完成不重跑）。链外落点由服务端 409 点名拒绝，错误原样显示在
// 运行控制区——不能在这里先猜链、悄悄改成普通重试（那等于按钮没接上）。
async function retryFromNode(node: string): Promise<void> {
  if (busy.value || !sessionId.value) {
    return
  }
  busy.value = true
  runError.value = null
  try {
    await startSessionJob(sessionId.value, newIdempotencyKey(), node)
    await invalidateSnapshot()
  } catch (err) {
    runError.value = errorMessageOf(err, '从此节点重试失败，请稍后重试。')
  } finally {
    busy.value = false
  }
}

// 等待检查点格的「查看并裁定后放行」（#417）：裁定入口是既有的决议端点
// （POST .../action-items/{item}/resolve），卡面挂在审查分区——这里只把人带到
// 卡面前，不在这里另发一份放行请求（放行的载荷口径只住在各卡片里）。
function reviewCheckpoint(): void {
  ui.selectWorkbenchTab('review')
}

// 取消是协作式：只登记请求，任务在当前节点跑完后才停（ADR 0032）。
async function cancelRun(): Promise<void> {
  const jobId = data.value?.current_job?.job_id
  if (busy.value || !jobId) {
    return
  }
  busy.value = true
  runError.value = null
  try {
    await cancelSessionJob(sessionId.value, jobId)
    await invalidateSnapshot()
  } catch (err) {
    runError.value = errorMessageOf(err, '取消失败，请稍后重试。')
  } finally {
    busy.value = false
  }
}

const errorMessage = computed(() =>
  error.value instanceof ApiError ? error.value.message : '加载失败，请稍后重试。',
)

// 会话删除（#391 / spec #388）：入口是页眉状态行右端的一枚幽灵按钮，**不放进运行
// 控制区**——那块区域的语义是「推进或取消本次运行」，删除整个会话是另一回事。
// 成功后回列表页：留在已删会话的详情页只会撞 404；顺手失效列表缓存，回去即是新快照。
const confirmingDelete = ref(false)

async function onSessionDeleted(): Promise<void> {
  confirmingDelete.value = false
  await queryClient.invalidateQueries({ queryKey: ['sessions'] })
  await router.push('/')
}
</script>

<template>
  <section class="detail">
    <p class="back">
      <RouterLink to="/" class="back__link">
        <ArrowLeft class="back__icon" aria-hidden="true" />返回会话列表
      </RouterLink>
    </p>

    <LoadingState v-if="isPending" />

    <ErrorNotice v-else-if="isError" :message="errorMessage">
      <Button @click="invalidateSnapshot()">重试</Button>
    </ErrorNotice>

    <template v-else-if="data">
      <header class="head">
        <h1 class="detail-title" :title="data.plot || data.session_id">
          {{ data.plot || data.session_id }}
        </h1>
        <p class="status-line">
          <StatusBadge :tone="statusTone(data.status)" :label="statusLabel(data.status)" />
          <span class="meta">{{ data.session_id }}</span>
          <!-- 删除入口：幽灵变体，落在状态行右端；运行中禁用（票面：不摆必然失败的键）。 -->
          <Button
            variant="ghost"
            class="status-line__delete"
            :disabled="!canDeleteSession(data.status) || confirmingDelete"
            @click="confirmingDelete = true"
          >
            删除会话
          </Button>
        </p>
        <DeleteSessionConfirm
          v-if="confirmingDelete"
          :session-id="data.session_id"
          @deleted="onSessionDeleted"
          @cancelled="confirmingDelete = false"
        />
      </header>

      <!-- 步骤带与「等待你操作」（#276）：上移到分区 tab 之外，成为详情页常驻
           元素——切到分段/产物/审查等任一非概览分区都仍可见。取消按钮有副作用，
           仍留在概览分区（见下）。 -->
      <div class="progress-region">
        <ErrorNotice
          v-if="routeCapabilitiesUnavailable"
          :message="routeCapabilityErrorText"
          data-notice="routes-error"
        >
          <Button
            variant="secondary"
            data-action="routes-retry"
            :disabled="routeCapabilitiesFetching"
            @click="retryRouteCapabilities"
          >
            {{ routeCapabilitiesFetching ? '正在重试…' : '重试' }}
          </Button>
        </ErrorNotice>
        <p
          v-else-if="routeCapabilitiesPending"
          role="status"
          class="muted"
          data-notice="routes-loading"
        >
          正在加载路线能力…
        </p>
        <template v-else>
          <ProgressBand
            v-if="progressView.steps.length"
            :view="progressView"
            :on-retry-from="retryFromNode"
            :on-review-checkpoint="reviewCheckpoint"
          />
          <!-- 有可去的分区时是按钮，点了就切过去；未知待办没有入口，退回只读一行
             （不能渲染一个点了没反应的按钮）。整行仍是 live region：新待办出现时
             读屏要听到完整一句，只播报前缀等于没说清在等什么。 -->
          <p v-if="pendingActionView" role="status" class="pending-hint">
            等待你操作：<button
              v-if="pendingTarget"
              type="button"
              class="pending-hint__goto"
              @click="gotoPending"
            >
              {{ pendingActionView.text }}
            </button>
            <template v-else>{{ pendingActionView.text }}</template>
          </p>
        </template>
      </div>

      <template v-if="routeCapability && !routeCapabilitiesUnavailable">
        <div class="tabs" role="tablist" aria-label="工作台分区">
          <button
            v-for="tab in tabs"
            :id="`workbench-tab-${tab.id}`"
            :key="tab.id"
            type="button"
            role="tab"
            class="tab"
            :class="{ 'tab--active': ui.workbenchTab === tab.id }"
            :aria-selected="ui.workbenchTab === tab.id"
            :aria-controls="`workbench-panel-${tab.id}`"
            :tabindex="ui.workbenchTab === tab.id ? 0 : -1"
            :data-count="tabPendingCount(tab.id) || undefined"
            :aria-label="
              tabPendingCount(tab.id)
                ? `${tab.label}，${tabPendingCount(tab.id)} 项等待操作`
                : undefined
            "
            @click="selectTab(tab.id)"
            @keydown="onTabKeydown"
          >
            {{ tab.label }}
          </button>
        </div>

        <!-- 概览与进度 -->
        <section
          v-if="ui.workbenchTab === 'overview'"
          id="workbench-panel-overview"
          role="tabpanel"
          aria-labelledby="workbench-tab-overview"
          class="panel"
        >
          <ErrorNotice v-if="runError" :message="runError" />

          <p v-if="connection === 'reconnecting'" role="status" class="muted">
            实时连接中断，正在重连…
          </p>

          <div v-if="status === 'running'" class="run-controls">
            <p role="status" class="run-node">
              正在执行：<strong
                ><template v-if="runningStep">{{ runningStep }} · </template
                >{{ runningNode ?? '等待进度…' }}</strong
              >
            </p>
            <p v-if="cancelRequested" class="muted">已请求取消，当前步骤结束后停止。</p>
            <Button v-else-if="canCancel" variant="secondary" :disabled="busy" @click="cancelRun">
              {{ busy ? '正在请求取消…' : '取消' }}
            </Button>
          </div>

          <p v-else-if="isCreated" class="run-controls">
            <Button :disabled="busy" @click="runJob">{{ busy ? '正在开始…' : '开始' }}</Button>
          </p>

          <p v-else-if="canRetry" class="run-controls">
            <Button :disabled="busy" @click="runJob">{{ busy ? '正在重试…' : '重试' }}</Button>
          </p>

          <!-- 停下来的诊断：为什么停、重试会从哪接着跑。以前只有一句「失败」徽标与
             一个重试按钮，用户既不知道为什么，也不知道重试会不会白跑一遍。 -->
          <div v-if="canRetry" class="stop-report" data-stop-report>
            <p v-if="stopReason" class="stop-reason">{{ stopReason }}</p>
            <p v-if="retryOutcome" class="stop-outcome">{{ retryOutcome }}</p>
          </div>

          <dl class="facts">
            <dt>剧情</dt>
            <dd>{{ data.plot }}</dd>
            <dt>模式</dt>
            <dd>{{ data.brief.mode }}</dd>
            <dt>变体</dt>
            <dd>{{ data.brief.variant }}</dd>
            <dt>时长</dt>
            <dd>{{ data.brief.duration }} 秒</dd>
            <dt>风格</dt>
            <dd>{{ data.brief.style }}</dd>
            <dt>语言</dt>
            <dd>{{ data.brief.language }}</dd>
            <!-- 画布与成片尺寸（#367）：值来自服务端；下一行是「会跑多大」的声明值，
               不是实测值，文案里已标明（CONTEXT「成片画幅」「视频输出」）。 -->
            <template v-if="canvasRow">
              <dt>{{ canvasRow.label }}</dt>
              <dd>{{ canvasRow.value }}</dd>
            </template>
            <template v-if="filmSizeRow">
              <dt>{{ filmSizeRow.label }}</dt>
              <dd>
                {{ filmSizeRow.value
                }}<span v-if="filmSizeRow.note" class="fact-note"> · {{ filmSizeRow.note }}</span>
              </dd>
            </template>
            <template v-if="data.brief.clarifications">
              <dt>补充说明</dt>
              <dd>{{ data.brief.clarifications }}</dd>
            </template>
            <template v-if="data.brief.draft">
              <dt>草稿</dt>
              <dd>{{ data.brief.draft }}</dd>
            </template>
          </dl>
        </section>

        <!-- 审查与待办：审查卡（#232）与帧提交卡（#233）共用本分区 -->
        <section
          v-else-if="ui.workbenchTab === 'review'"
          id="workbench-panel-review"
          role="tabpanel"
          aria-labelledby="workbench-tab-review"
          class="panel"
        >
          <AssetExtraCard
            v-if="pendingAssetExtraItem"
            :session-id="data.session_id"
            :item="pendingAssetExtraItem"
            :refs="data.brief.refs ?? []"
            @submitted="invalidateSnapshot"
            @uploaded="invalidateSnapshot"
          />
          <AssetImageCard
            v-if="pendingAssetItem"
            :session-id="data.session_id"
            :item="pendingAssetItem"
            :refs="data.brief.refs ?? []"
            :artifacts="data.artifacts ?? []"
            @submitted="invalidateSnapshot"
          />
          <FrameSubmissionCard
            v-if="pendingFrameItem"
            :session-id="data.session_id"
            :item="pendingFrameItem"
            :assets="data.assets ?? []"
            :artifacts="data.artifacts ?? []"
            @submitted="invalidateSnapshot"
          />
          <!-- 交帧的尺寸回执（#368）：帧提交卡提交后卡片消失，而尺寸提示写在已决议
             待办的 reason 上——这里给它一个提交后仍可见的落点（与段卡片的语义提示
             同形）。只认 frame_submission，其余 kind 的 reason 有各自的落点。 -->
          <FrameSubmissionReceipt :action-items="data.action_items ?? []" />
          <DirectorStartImageCard
            v-if="pendingDirectorStartItem"
            :session-id="data.session_id"
            :item="pendingDirectorStartItem"
            :assets="data.assets ?? []"
            @uploaded="invalidateSnapshot"
            @submitted="invalidateSnapshot"
          />
          <DirectorSegmentImageCard
            v-for="item in pendingDirectorSegmentImageItems"
            :key="item.item_id"
            :session-id="data.session_id"
            :item="item"
            :assets="data.assets ?? []"
            @uploaded="invalidateSnapshot"
            @submitted="invalidateSnapshot"
          />
          <MainstreamShotReviewCard
            v-if="pendingMainstreamShotReview"
            :session-id="data.session_id"
            :item="pendingMainstreamShotReview"
            :artifact="mainstreamShotTableArtifact"
            @resolved="invalidateSnapshot()"
          />
          <MainstreamPromptReviewCard
            v-if="pendingMainstreamPromptReview"
            :session-id="data.session_id"
            :item="pendingMainstreamPromptReview"
            :artifacts="perShotPromptArtifacts"
            :capability="routeCapability"
            @resolved="invalidateSnapshot()"
          />
          <DirectorFirstframeReviewCard
            v-for="item in pendingDirectorFirstframeReviews"
            :key="item.item_id"
            :session-id="data.session_id"
            :item="item"
            :artifact="firstframePromptArtifactFor(item.segment_index)"
            @resolved="invalidateSnapshot()"
          />
          <DirectorTailframeReviewCard
            v-for="item in pendingDirectorTailframeReviews"
            :key="item.item_id"
            :session-id="data.session_id"
            :item="item"
            :artifact="tailframePromptArtifactFor(item.segment_index)"
            @resolved="invalidateSnapshot()"
          />
          <ReviewTab
            :session-id="sessionId"
            :action-items="data.action_items ?? []"
            :artifacts="data.artifacts ?? []"
            @resolved="invalidateSnapshot()"
          />
        </section>

        <!-- 分段（D6-1 只读规划 / D6-4 段视频回交 / D7 ref 段循环 / 旧会话 base 兼容表）：按路线或旧段数据出现 -->
        <section
          v-else-if="ui.workbenchTab === 'segments'"
          id="workbench-panel-segments"
          role="tabpanel"
          aria-labelledby="workbench-tab-segments"
          class="panel"
        >
          <SegmentsTab
            :session-id="data.session_id"
            :mode="data.mode"
            :segments="data.segments ?? []"
            :assets="data.assets ?? []"
            :action-items="data.action_items ?? []"
            :artifacts="data.artifacts ?? []"
            :director-notes="data.director_notes ?? []"
            :director-mode="data.brief.director_mode ?? ''"
            :jobs="data.jobs ?? []"
            @refresh="invalidateSnapshot"
          />
        </section>

        <!-- 素材（完整交互归 #233） -->
        <section
          v-else-if="ui.workbenchTab === 'assets'"
          id="workbench-panel-assets"
          role="tabpanel"
          aria-labelledby="workbench-tab-assets"
          class="panel"
        >
          <AssetsTab
            :session-id="data.session_id"
            :assets="data.assets ?? []"
            :capability="routeCapability"
            :refs="data.brief.refs ?? []"
            :status="data.status"
            :phase="assetPhase"
            :capacity="refCapacity"
            :current-number="pendingAssetNumber"
            :current-reason="pendingAssetItem?.reason ?? ''"
            :action-items="data.action_items ?? []"
            @refresh="invalidateSnapshot"
            @goto-review="selectTab('review')"
          />
        </section>

        <!-- 产物（D4-7）：中间产物与交付文本可看/复制/下载；媒体通用播放 -->
        <section
          v-else-if="ui.workbenchTab === 'artifacts'"
          id="workbench-panel-artifacts"
          role="tabpanel"
          aria-labelledby="workbench-tab-artifacts"
          class="panel"
        >
          <ArtifactsTab :session-id="data.session_id" :artifacts="data.artifacts ?? []" />
        </section>

        <!-- 交付（D8 §4.7 / #266）：非导演台会话没有这一格，走不到这里；用 v-else
           兜住「分区值来自持久化 UI 状态、但新会话不是导演台」的边界。 -->
        <section
          v-else
          id="workbench-panel-delivery"
          role="tabpanel"
          aria-labelledby="workbench-tab-delivery"
          class="panel"
        >
          <DeliveryTab
            :session-id="data.session_id"
            :status="data.status"
            :segments="data.segments ?? []"
            :action-items="data.action_items ?? []"
            :artifacts="data.artifacts ?? []"
            :jobs="data.jobs ?? []"
            @refresh="invalidateSnapshot"
          />
        </section>
      </template>
    </template>
  </section>
</template>

<style scoped>
.detail {
  max-width: 880px;
  /* 之前只设了上限没居中，1440 宽下右侧空出 536px（2026-11-21 critique）。 */
  margin-inline: auto;
}
/* 标题按四档刻度定档（此前实渲染成浏览器默认 32px，1440 下吃掉 96px、420 下
   吃掉 240px，把 tab 与步骤带挤出首屏），并用两行截断。中文不加字距。 */
.detail-title {
  font-size: var(--text-lead);
  font-weight: 500;
  line-height: 1.5;
  color: var(--color-ink);
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
}
/* 1440 下 880px 的内容区两侧各留 280px，读起来像一窄条。放宽到 1080px 让标题区
   不空；但**正文块自己再收窄**——1080 宽的中文正文约 90 字符，超出 65–75ch 的可读
   区间（2026-11-21 复审）。标题、步骤带、tab 栏仍吃满，只有长文正文收回 72ch。 */
@media (min-width: 1200px) {
  .detail {
    max-width: 1080px;
  }
}
.panel :is(p, pre),
.facts dd,
.file-text {
  max-width: 72ch;
}
/* 面包屑：一枚铭牌链接，不是一句带箭头符号的正文——箭头交给图标，字距走铭牌档。 */
.back {
  margin: 0 0 var(--space-4);
}
.back__link {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  transition: color var(--duration-fast) var(--ease-out);
}
.back__link:hover {
  color: var(--color-ink);
}
.back__icon {
  width: 1em;
  height: 1em;
  stroke-width: 2;
}
.head {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}
/* 元信息带：徽标 + 会话 ID，同一行且垂直居中。会话 ID 走等宽数据档。 */
.status-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.meta {
  color: var(--color-ink-soft);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  letter-spacing: var(--track-mid);
}
/* 删除入口推到状态行最右端（票面：页眉状态行右端）。窄屏换行后仍靠右，
   不压住徽标与会话 ID。 */
.status-line__delete {
  margin-left: auto;
  font-size: var(--text-micro);
}
.tabs {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  margin-bottom: var(--space-4);
  border-bottom: 1px solid var(--color-rule);
}
/* Tab：纯文字 + 底部 2px 指示线，没有白底盒子、没有三边框。 */
.tab {
  padding: var(--space-2) 0;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--color-ink-soft);
  font: inherit;
  font-size: var(--text-body);
  cursor: pointer;
  transition: color var(--duration-fast) var(--ease-out);
  /* 不换行 + 不压缩：窄屏下宁可折到第二行，也不能把「分段」压成单字一行
     （2026-11-21 critique：420 宽下曾各 57px 宽、单字一行）。 */
  white-space: nowrap;
  flex: 0 0 auto;
}
.tab:hover {
  color: var(--color-ink);
}
/* 按下时文字再压深一档——tab 是「换一块面板」，按下必须有回应。 */
.tab:active {
  color: var(--color-ink);
  opacity: 0.75;
}
.tab--active {
  color: var(--color-ink);
  font-weight: 500;
  border-bottom-color: var(--color-signal);
}
/* 待办计数徽标：用伪元素挂数字，这样它不进入 tab 的文本内容——读屏从 aria-label
   读「审查与待办，1 项等待操作」，可见文本仍是「审查与待办」。方括号写法，钠黄。 */
.tab[data-count]::after {
  content: '[' attr(data-count) ']';
  margin-left: var(--space-1);
  color: var(--color-signal);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  font-variant-numeric: tabular-nums;
}
.tab:focus-visible {
  outline: 2px solid var(--color-signal);
  outline-offset: 2px;
}
/* 内容区直接落在画布上，不进白卡；纵向节奏由各自的块间距给。 */
.panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  /* tab 栏自己的 24px 下边距已经把距离给够了，这里再叠一层会让分区首行离 tab
     有 48px 以上的空档（2026-11-21 目检：素材页首屏像没排完）。 */
  padding-top: 0;
  /* 分区切换的连续性：新面板从上方 4px 落定，只动 transform——**不动 opacity**。
     这是「替换型」内容（旧面板被 v-if 移走、新面板挂上来），若从 opacity:0 起播，
     切换那一帧整块区域是空的，读起来像闪白（2026-11-22 逐帧复审实测：
     animation-fill-mode: both 让首帧就应用 from 状态，region 全空）。
     改层的内容不该从「看不见」开始，它该从「差一点到位」开始。
     180ms 压在一档反馈时长内；用户逐次切分区会反复看到，所以必须短。 */
  animation: panel-in 180ms var(--ease-out) both;
}
@keyframes panel-in {
  from {
    transform: translateY(-4px);
  }
  to {
    transform: none;
  }
}
/* 步骤带与「等待你操作」常驻在标题之下、分区 tab 之上（#276）。 */
.progress-region {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  margin-bottom: var(--space-4);
}
/* 「要你动手」条（#276 / 2026-11-21 重做）：整块是一条**满幅横带**——方角、无圆角、
   无边框，靠底色与上下各一道 1px 钠黄线把它从板面上切出来。
   不用「圆角盒 + 左侧色条」：那是 craft floor 明令禁止的形态，读起来像卡片装饰而不是
   「整个流程在这里停住」。整宽横带更接近本世界的语言（一条基线被打亮）。 */
.pending-hint {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-1);
  margin: 0;
  padding: var(--space-2) var(--space-3);
  border-top: 1px solid var(--color-signal);
  border-bottom: 1px solid var(--color-signal);
  background: var(--color-plate-raised);
  color: var(--color-ink);
  font-size: var(--text-body);
  /* 这条横带是「现在轮到你」的信号：它出现时不该静悄悄地贴上去。
     上下两道钠黄线先亮、整带再落定——用 clip-path 从上下两端向中间揭开，
     正好呼应「一条被点亮的基线」。 */
  animation: band-reveal var(--duration-base) var(--ease-out) both;
}
@keyframes band-reveal {
  from {
    clip-path: inset(50% 0 50% 0);
    opacity: 0;
  }
  to {
    clip-path: inset(0 0 0 0);
    opacity: 1;
  }
}
/* 「等待你操作」的跳转按钮：视觉上仍是那行提示里的文字，但整句可点（有下划线
   与指针，键盘可聚焦）。此前它只是一段灰字，等待人工的会话在概览里无处可点。 */
.pending-hint__goto {
  padding: 0;
  border: 0;
  background: none;
  color: var(--color-signal);
  font: inherit;
  text-align: left;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
}
.pending-hint__goto:hover {
  text-decoration-thickness: 2px;
}
.run-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin: 0;
}
.run-node {
  margin: 0;
}
/* 停下来之后的诊断：两行说明，不做成卡片也不加单边色条——它解释上面那个按钮，
   不是并列的一块内容，靠缩进与字号分层就够了。 */
.stop-report {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  font-size: var(--text-micro);
}
.stop-report p {
  margin: 0;
}
.stop-reason {
  color: var(--color-ink);
}
.stop-outcome {
  color: var(--color-ink-soft);
}
.muted {
  margin: 0;
  color: var(--color-ink-soft);
}
/* 事实表：两列 grid，行间是 1px 发光线；标签走铭牌档（字距 + 次要墨色），值是正文。 */
.facts {
  display: grid;
  grid-template-columns: max-content 1fr;
  margin: 0;
}
.facts dt {
  padding: var(--space-2) var(--space-4) var(--space-2) 0;
  border-top: 1px solid var(--color-rule);
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
.facts dd {
  padding: var(--space-2) 0;
  border-top: 1px solid var(--color-rule);
  color: var(--color-ink);
  font-size: var(--text-body);
  overflow-wrap: anywhere;
}
/* 事实行附注（#367 的「推导源画布 / 说破行」）：退一档墨色，与值分开但不换行，
   既读得出是同一句补充，也不会被当成第二个值。 */
.fact-note {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}

/* 减少动效：分区切换与等待带都是「位置/揭开」型，关掉动画直接以终态出现；
   全局规则保留颜色与透明度的 100ms 过渡，反馈不至于是零。 */
@media (prefers-reduced-motion: reduce) {
  .panel,
  .pending-hint {
    animation: none;
  }
}
</style>
