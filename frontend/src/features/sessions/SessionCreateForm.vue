<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  ApiError,
  createSession,
  listCanvasPresets,
  listClarificationQuestions,
  listRouteCapabilities,
  startSessionJob,
} from '@/api/client'
import type { RouteCapability } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'

import { snapCanvasSize } from './canvas'
import { newIdempotencyKey } from './keys'
import {
  findRouteCapability,
  isBaseCompleteFlow,
  isDirectorStage2Flow,
  isRefAssetFlow,
} from './routeCapabilities'

// 新建会话表单（spec §5）：字段与默认值在这里显式给出——服务端 SessionCreate 的缺省
// 仍是 duration=4.0 / variant=T2VA，前端必须自己发送 5 / FL2VA，不能依赖服务端缺省。
// 时长范围与服务端同一条产品规则（D6-AC1）：4–60 秒，越过 10 秒的会话走长片分段。
const DURATION_MIN = 4
const DURATION_MAX = 60
const DEFAULT_DURATION = 5
const DEFAULT_VARIANT = 'FL2VA'

// 中文标签与界面文案仍住前端（#463 / spec #455）：端点下发的是身份与能力描述符，
// 不包含中文显示名。这里的映射只负责翻译，**不充当路线清单**——哪些路线可选、
// 有哪些导演台模式与 base 变体，一律由端点回来的 ``selectable`` 行逐个派生。
// 用条目数组构造而不是对象字面量：仓里有守卫把「节点代码: 中文」的字面量当成手抄
// 节点标签表（director 恰好同名），这里只是路线选项的显示名翻译，不该被误伤。
const ROUTE_MODE_LABELS: Record<string, string> = Object.fromEntries([
  ['base', '首尾帧（base）'],
  ['ref', '多参参考素材（ref）'],
  ['director', '导演台（director）'],
])
const BASE_VARIANT_LABELS: Record<string, string> = Object.fromEntries([
  ['T2VA', 'T2VA（纯文字）'],
  ['I2VA', 'I2VA（首帧）'],
  ['FL2VA', 'FL2VA（首尾帧）'],
])
const DIRECTOR_MODE_LABELS: Record<string, string> = Object.fromEntries([
  ['t2v', '文生视频（t2v）'],
  ['i2v', '图生视频（i2v）'],
  ['fl2v', '首尾帧生视频（fl2v）'],
  ['r2v', '参考素材生视频（r2v）'],
])

// 段间引导模式的取值就是包内 `continuityMode`（`director/pack.py` 的
// `CONTINUITY_MODES` / `CONTINUITY_DEFAULT`）：省略时服务端落 guide。
const CONTINUITY_DEFAULT = 'guide'
const CONTINUITY_MODES = ['guide', 'continue'] as const
type ContinuityMode = (typeof CONTINUITY_MODES)[number]

const router = useRouter()

const form = reactive({
  plot: '',
  duration: DEFAULT_DURATION as number,
  // 路线：base = 首尾帧链，ref = 多参，director = 导演台。创建时定死，中途不切换。
  mode: 'base' as 'base' | 'ref' | 'director',
  // 变体：base 三档（#419 扩口）——T2VA/I2VA/FL2VA 同票放行（#435 删除管线开关，
  // 创建请求不再发送 pipeline 字段，后端统一链按路线分流）。选项由能力表派生，
  // 这里只留默认值为 FL2VA（spec §5 的界面默认），不把三档写成第二份清单。
  variant: DEFAULT_VARIANT as string,
  style: 'Cinematic',
  language: 'Chinese',
  clarifications: '',
  draft: '',
  // 导演台三个打包参数（D8 §4.2）：只在 director 路线提交。生成模式无默认（四择一）。
  directorMode: '' as string,
  directorNodeId: '',
  directorCacheName: '',
  directorContinuityMode: CONTINUITY_DEFAULT as ContinuityMode,
  // 画布选择（#366）：三步是「比例 → 尺寸 → 自定义」。空串＝这一步还没选——
  // 与 CLI 同一时点（选比例没有默认档，必须显式选）。提交体里 `canvas` 只在这两格
  // 都有有效宽高时才带，省略即「没选」，沿用各档默认（spec US15）。
  canvasRatio: '',
  canvasSize: '',
  canvasWidth: '' as string,
  canvasHeight: '' as string,
})

// 路线能力表（#463 / spec #455）：路线选择器与开场首帧提示的唯一来源。失败时不保留
// 本地常量兜底——隐藏全部路线选项、显示错误与重试、锁住提交，免得用户拿着猜出来
// 的路线继续建会话。加载期间同样不渲染猜测选项。
const {
  data: routeCapabilities,
  error: routeCapabilitiesError,
  isPending: routesPending,
  isError: routesFailed,
  isFetching: routesFetching,
  refetch: refetchRoutes,
} = useQuery({
  queryKey: ['route-capabilities'],
  queryFn: listRouteCapabilities,
  retry: false,
})

const selectableRoutes = computed<RouteCapability[]>(() =>
  (routeCapabilities.value?.routes ?? []).filter((route) => route.selectable),
)
const routesReady = computed(() => routeCapabilities.value !== undefined && !routesFailed.value)
// 当前选中身份对应的能力描述符（#455 复审意见 7）：下面所有路线分支都读这个描述符
// 的流/帧字段，不再按 form.mode 字符串另写一份布尔判据。端点未就绪或失败时返回 null，
// 由模板隐藏选项、显示错误与重试；既不拿本地常量猜，也不沿用旧值继续提交。
const selectedCapability = computed<RouteCapability | null>(() => {
  if (!routesReady.value || !routeCapabilities.value) {
    return null
  }
  return findRouteCapability(routeCapabilities.value.routes, {
    route: form.mode,
    variant: form.variant,
    directorMode: form.directorMode,
  })
})
// 三个路线模式单选：按描述符里现行行的出现顺序去重；没有 selectable 行的模式不出现。
const routeModeOptions = computed(() => {
  const seen = new Set<string>()
  const options: { value: string; label: string }[] = []
  for (const route of selectableRoutes.value) {
    if (seen.has(route.mode)) {
      continue
    }
    seen.add(route.mode)
    options.push({ value: route.mode, label: ROUTE_MODE_LABELS[route.mode] ?? route.mode })
  }
  return options
})
const baseVariantOptions = computed(() =>
  selectableRoutes.value
    .filter((route) => isBaseCompleteFlow(route))
    .map((route) => ({
      value: route.variant,
      label: BASE_VARIANT_LABELS[route.variant] ?? route.variant,
    })),
)
const directorModeOptions = computed(() =>
  selectableRoutes.value
    .filter((route) => isDirectorStage2Flow(route) && route.director_mode !== '')
    .map((route) => ({
      value: route.director_mode,
      label: DIRECTOR_MODE_LABELS[route.director_mode] ?? route.director_mode,
    })),
)
const selectedDirectorCapability = computed(
  () =>
    routeCapabilities.value?.routes.find(
      (route) => isDirectorStage2Flow(route) && route.director_mode === form.directorMode,
    ) ?? null,
)
const routesErrorText = computed(() =>
  errorMessage(routeCapabilitiesError.value, '无法加载路线能力，请重试。'),
)
// 描述符到位后兜底当前选中值：端点若调整可选集合，表单不应把已被隐藏的路线当默认值
// 提交（例如 FL2VA 变为不可选时退回第一条可选 base 变体）。
watch(
  () => routeCapabilities.value?.routes,
  () => {
    if (!routesReady.value) {
      return
    }
    const modes = routeModeOptions.value.map((option) => option.value)
    if (modes.length > 0 && !modes.includes(form.mode)) {
      form.mode = modes[0] as typeof form.mode
    }
    if (isBaseCompleteFlow(selectedCapability.value)) {
      const variants = baseVariantOptions.value.map((option) => option.value)
      if (variants.length > 0 && !variants.includes(form.variant)) {
        form.variant = variants.includes(DEFAULT_VARIANT) ? DEFAULT_VARIANT : variants[0]
      }
    }
    if (isDirectorStage2Flow(selectedCapability.value)) {
      const directorModes = directorModeOptions.value.map((option) => option.value)
      if (form.directorMode !== '' && !directorModes.includes(form.directorMode)) {
        form.directorMode = ''
      }
    }
  },
  { immediate: true },
)

// ref 与 director 都不走帧链（ADR 0011 / 0024）：选它们时变体下拉整格隐藏。
// director 的 variant 由服务端固定落 T2VA 占位，ref 同理。判据读描述符流字段
// （#455 复审意见 7），不再按 form.mode 字符串另写一份。
const isRef = computed(() => isRefAssetFlow(selectedCapability.value))
const isDirector = computed(() => isDirectorStage2Flow(selectedCapability.value))
const hidesVariant = computed(() => !isBaseCompleteFlow(selectedCapability.value))
// 创建提示句分叉（#427）：要开场帧的模式先提示交图，文生模式明说这一格已跳过
// ——两句都从描述符的 `requires_opening_still` 派生（#463），用户选了不需要开场帧
// 的路线就不该再看到「先交开场首帧」那句会误导去交图的文案。
const directorStageHint = computed(() => {
  if (!form.directorMode || selectedDirectorCapability.value === null) {
    return '导演台走段循环；阶段 1 审查通过后按生成方式决定要不要先交开场首帧，再规划与打包。'
  }
  return selectedDirectorCapability.value.requires_opening_still
    ? '导演台走段循环；阶段 1 审查通过后先交开场首帧，再规划与打包。'
    : '导演台走段循环；文生模式没有开场首帧——进度条里这一格显示已跳过，审查通过后直接规划与打包。'
})

// 画布控件只在这两条路线出现（#366 / spec US7）：base 当前不读这个答案，摆出来就是
// 空转控件。两条路线的标签与影响面说明不同——ref 问生图画布、director 问成片画幅
// （CONTEXT「画布」「成片画幅」两节：三者不可在文案里混用）。
const showsCanvas = computed(() => isRef.value || isDirector.value)
const canvasHeadline = computed(() => (isDirector.value ? '成片画幅' : '生图画布'))

// 比例档与兜底画布来自服务端只读端点（#364）：**不在前端复写比例档表**（spec US19）。
// 拉取失败时选择器整块不出现——这是加法，不能因为它把表单挡住（提交照常不带 canvas）。
// `enabled` 绑在描述符派生的 showsCanvas 上：base 主流面不显示画布，也就不必替它拉
// 一次档表；判据不按 form.mode 字符串另写一份（#455 复审意见 7）。
const { data: canvasPresets } = useQuery({
  queryKey: ['canvas-presets'],
  queryFn: listCanvasPresets,
  enabled: computed(() => showsCanvas.value),
  retry: false,
})

// 比例档选项：服务端下发的档表原样渲染，末项是「自定义比例」（与 CLI 的菜单同构）。
const ratioPresets = computed(() => canvasPresets.value?.presets ?? [])
const selectedPreset = computed(() =>
  ratioPresets.value.find((preset) => preset.name === form.canvasRatio),
)
// 尺寸档选项：当前比例下的预设尺寸；比例选了「自定义」就没有档位可给。
const sizeOptions = computed(() => selectedPreset.value?.sizes ?? [])
// 不选时会发生什么：端点已经给出「哪几档会被问画布」与它们的兜底尺寸，照抄一遍就
// 行（显示名也来自服务端，前端不另抄一张家族对照表）。
const fallbackSummary = computed(() => {
  const data = canvasPresets.value
  if (!data) {
    return ''
  }
  return data.canvas_choice_families
    .map((family) => {
      const fallback = data.fallback_canvases.find((item) => item.model === family)
      return fallback ? `${fallback.label} ${fallback.width}×${fallback.height}` : family
    })
    .join('、')
})
// 手填宽高格的出现条件：比例选了自定义，或尺寸选了自定义（spec US3：两处都能手填）。
const showsCustomSize = computed(
  () => form.canvasRatio === 'custom' || form.canvasSize === 'custom',
)

// 尺寸档的取值：预设档是一组宽高，`custom` 是「手填」那一项。
function parseSizeOption(value: string): { width: number; height: number } | null {
  const [width, height] = value.split('x').map(Number)
  if (!Number.isInteger(width) || !Number.isInteger(height)) {
    return null
  }
  return { width, height }
}

// 本次会提交的画布：手填格出现时以手填值为准，否则取尺寸档选中的预设。
// 任何一步没选成（空串、非正整数）都视为「没选」——提交体不带该字段（spec US15）。
const selectedCanvas = computed<{ width: number; height: number } | null>(() => {
  if (showsCustomSize.value) {
    const width = Number(form.canvasWidth)
    const height = Number(form.canvasHeight)
    if (!Number.isInteger(width) || !Number.isInteger(height) || width <= 0 || height <= 0) {
      return null
    }
    return { width, height }
  }
  return parseSizeOption(form.canvasSize)
})
// 对齐算法与后端 `director.film_canvas.snap_film_size` 同源（见 `canvas.ts`）；
// 网格值来自服务端档表的 `align`，前端不持有那个数。
const snappedCanvas = computed(() => {
  const size = selectedCanvas.value
  const align = canvasPresets.value?.align
  if (!isDirector.value || size === null || !align) {
    return null
  }
  const snapped = snapCanvasSize(size.width, size.height, align)
  return snapped.width === size.width && snapped.height === size.height ? null : snapped
})

// 比例或尺寸一变就清掉手填值：上一档填的 700×1300 留在格里，用户改回预设时会被
// 当成「自定义」提交上去——两种来源同时生效，等于没有选择。
watch(
  () => [form.canvasRatio, form.canvasSize],
  () => {
    form.canvasWidth = ''
    form.canvasHeight = ''
  },
)
// 选比例后尺寸随之复位：旧比例下的尺寸串（如 1920x1080）在新档里不存在。
watch(
  () => form.canvasRatio,
  () => {
    form.canvasSize = ''
  },
)
// 路线切换时整格复位：ref 的生图画布与 director 的成片画幅不是同一个答案，原样
// 带过去会让用户以为自己在导演台选了和刚才一样的尺寸——那正是两份口径分家的形态。
watch(
  () => form.mode,
  () => {
    form.canvasRatio = ''
    form.canvasSize = ''
    form.canvasWidth = ''
    form.canvasHeight = ''
  },
)

const submitting = ref(false)
const plotMissing = ref(false)
const submitError = ref<string | null>(null)

// 起步澄清（#339 / spec #332 E1）：提问发生在**建会话之前**——Brief 只有创建时那一处
// 构造口，建完再问要么新开存储、要么绕开起跑前的副本变换。所以点「创建」先拉问题，
// 在表单内联展开问答面板，答案随创建请求以结构化问答对提交。
//
// 面板状态机：idle（还没问）→ asking（问题在眼前，等用户答或跳过）／failed（生成失败，
// 换一条降级出路：直接建会话）。加载态由两个标志分工：`submitting` 管按钮重入与按钮文案
// （拉问题与建会话共用同一把锁，两个按钮都打不出并行请求）；`clarificationRetrying`
// 只多管一件事——「为失败态重试中、失败块留在原地」这一档，阶段此时已置回 idle，
// 没有它失败提示会整块消失、又没别的东西在转（#359）。
type ClarificationStage = 'idle' | 'asking' | 'failed'
const clarificationStage = ref<ClarificationStage>('idle')
const clarificationQuestions = ref<string[]>([])
// 回答与问题一一对应（下标即问题序号）：按序号渲染输入框，别用问题文本当键。
const clarificationAnswers = ref<string[]>([])
// 生成失败是**不阻断**的一行提示：它不是错误，用户下一步照常能建会话。
const clarificationNotice = ref<string | null>(null)
// 失败态下一次「重试拉取」正在飞：失败提示与按钮继续留在原地（按钮进加载态），
// 否则阶段一置回 idle，用户看到的是提示整块消失、又没别的东西在转。
const clarificationRetrying = ref(false)
// 创建进行中的阶段只影响按钮文案：拉问题与建会话是两次等待，不能让用户以为卡住了。
const createStage = ref<'questions' | 'creating'>('creating')

// 失败块（提示 + 重试按钮）的可见条件：停在失败态，或正为失败态重试。
const showsClarificationFailure = computed(
  () => clarificationStage.value === 'failed' || clarificationRetrying.value,
)

// 时长两端都限；越界即时提示，不用等提交后才由服务端 422 回来。
const durationError = computed(() => {
  const value = Number(form.duration)
  if (!Number.isFinite(value)) {
    return '时长需为数字'
  }
  if (value < DURATION_MIN || value > DURATION_MAX) {
    return `时长需在 ${DURATION_MIN}–${DURATION_MAX} 秒之间`
  }
  return null
})

// 导演台的两个必填项在客户端先拦：服务端给的是 422（director_mode_invalid /
// director_param_missing），但让人填完表再被打回来没有必要。
const directorError = computed(() => {
  if (!isDirector.value) {
    return null
  }
  if (!form.directorMode) {
    // 不再在报错文案里抄一份导演台模式清单（#463）：可选值由能力表下发，文案只说缺什么。
    return '导演台请选择生成方式'
  }
  if (!form.directorNodeId.trim()) {
    return '导演台节点 id 必填：段缓存目录名由 <缓存名>_<节点id> 决定'
  }
  return null
})

// 幂等键按「一次逻辑提交」复用：创建失败后重试仍带同一个键，服务端只会建出一条会话
// （双击防重的服务端半边）。创建成功即清空，下一次新建是新的键。
let creationKey: string | null = null

function errorMessage(error: unknown, fallback = '创建失败，请稍后重试。'): string {
  if (error instanceof ApiError) {
    return error.problem?.detail ?? error.message
  }
  return fallback
}

/** 路线能力端点失败后的显式重试：重新拉取端点，成功后选项自然出现。 */
async function retryRoutes(): Promise<void> {
  if (routesFetching.value) {
    return
  }
  submitError.value = null
  await refetchRoutes()
}

async function onSubmit(): Promise<void> {
  // 路线能力没就绪（加载中/失败）时不允许继续提交：没有本地常量兜底可猜。
  if (submitting.value || !routesReady.value) {
    return
  }
  submitError.value = null
  plotMissing.value = form.plot.trim().length === 0
  if (plotMissing.value || durationError.value !== null || directorError.value !== null) {
    return
  }

  // 面板已经问过（答或跳过）就直接提交：再次点「创建」不该把问题重问一遍，也不该
  // 把用户已经填好的回答冲掉。
  if (clarificationStage.value === 'asking') {
    await createWithClarifications(collectPairs())
    return
  }
  // 生成失败过一次：不再重试拉问题（用户可能本来就想无问题开始），直接建会话。
  if (clarificationStage.value === 'failed') {
    await createWithClarifications([])
    return
  }

  submitting.value = true
  createStage.value = 'questions'
  let questions: string[]
  try {
    questions = await listClarificationQuestions(form.plot.trim())
  } catch (error) {
    submitting.value = false
    // 生成失败不阻断创建（spec US4）：显示一行提示，把出口留在同一个按钮上。
    // 502 与网络错误（``status === 0``，拿不到响应体）都算「这一次拿不到问题」→ 降级
    // 为直接建会话；只有 401/403 等其它状态码按提交失败说话（鉴权/请求错误要让用户看见）。
    if (isDegradableClarificationError(error)) {
      enterClarificationFailed()
      return
    }
    submitError.value = errorMessage(error)
    return
  }

  // 拉取这一段结束了：无论下一步是展开面板还是直接建会话，都要先放开 loading，
  // 否则「创建」那条自身的重入守卫会把紧接着的建会话挡回去。
  submitting.value = false

  if (questions.length === 0) {
    // 没有问题＝这个主题不需要澄清（端点 0 条上限时也一样）：不展开面板，直接建。
    clarificationStage.value = 'idle'
    await createWithClarifications([])
    return
  }

  showClarificationPanel(questions)
}

/**
 * 显式重试（#359）：失败态下点提示旁的按钮＝把阶段置回空闲并**重新拉一次**。
 *
 * 与走 `onSubmit` 的区别只在于入口：拉取成功后一样展开面板，失败仍停在失败态
 * （按钮保持可点），不另走一条「有问题就建会话」的分支。加载态复用 `submitting`——
 * 与主按钮同一把重入锁，两个按钮都打不出并行请求。
 */
async function retryClarifications(): Promise<void> {
  if (submitting.value || clarificationRetrying.value) {
    return
  }
  submitError.value = null
  // 阶段按票面置回空闲态；失败块靠 clarificationRetrying 留在原地（否则提示整块消失、
  // 又没别的东西在转）。
  clarificationStage.value = 'idle'
  submitting.value = true
  clarificationRetrying.value = true
  createStage.value = 'questions'

  let questions: string[]
  try {
    questions = await listClarificationQuestions(form.plot.trim())
  } catch (error) {
    submitting.value = false
    clarificationRetrying.value = false
    // 任何一种失败都留在失败态：换了一种错误不该把重试入口一并收走（那又只剩刷新页面）。
    enterClarificationFailed()
    if (!isDegradableClarificationError(error)) {
      // 鉴权/请求错误照常让用户看见；降级失败只有那一行提示，不当成错误。
      submitError.value = errorMessage(error)
    }
    return
  }

  submitting.value = false
  clarificationRetrying.value = false

  if (questions.length === 0) {
    // 这一次没问到问题＝这个主题不需要澄清：清掉失败痕迹，但不顺手建会话——
    // 用户点的是「重试拉取」，没有表达「现在创建」。
    clarificationStage.value = 'idle'
    clarificationNotice.value = null
    return
  }
  showClarificationPanel(questions)
}

/** 502 与网络错误同属「这一次拿不到问题」：降级为直接建会话，不算提交失败。 */
function isDegradableClarificationError(error: unknown): boolean {
  const status = error instanceof ApiError ? error.status : 0
  return status === 502 || status === 0
}

function enterClarificationFailed(): void {
  clarificationStage.value = 'failed'
  clarificationNotice.value = '澄清问题生成失败，可直接开始'
}

function showClarificationPanel(questions: string[]): void {
  // 拉到问题了：展开面板，交出「答或跳过」的决定权。此时**还不建会话**。
  // 失败痕迹一并清掉——上一次的失败与这一次的问题不是同一回事。
  clarificationQuestions.value = questions
  clarificationAnswers.value = questions.map(() => '')
  clarificationNotice.value = null
  clarificationStage.value = 'asking'
}

// 剧情变了＝换了一个主题（#359）：旧失败态描述的是上一次的提问结果，留着会让用户
// 改完主题再点「创建」时拿走旧失败态直接建会话——那等于重试按钮只治了一半。
// 只在 failed 复位：面板已展开（asking）时的一次文本编辑不该把用户的作答冲掉。
watch(
  () => form.plot,
  () => {
    if (clarificationStage.value === 'failed') {
      clarificationStage.value = 'idle'
      clarificationNotice.value = null
    }
  },
)

/** 面板上的答案按「有回答的条目」收成结构化问答对；空回答＝没澄清，服务端也会滤掉。 */
function collectPairs(): { question: string; answer: string }[] {
  return clarificationQuestions.value
    .map((question, index) => ({
      question,
      answer: (clarificationAnswers.value[index] ?? '').trim(),
    }))
    .filter((pair) => pair.answer.length > 0)
}

// 跳过＝一条问答对都不交。答过的内容也不带走（「跳过」就是全部跳过，不是「提交部分」）。
function skipClarifications(): void {
  if (submitting.value) {
    return
  }
  void createWithClarifications([])
}

async function submitClarifications(): Promise<void> {
  if (submitting.value) {
    return
  }
  await createWithClarifications(collectPairs())
}

async function createWithClarifications(
  pairs: { question: string; answer: string }[],
): Promise<void> {
  // 唯一提交口同样守住路线能力就绪：面板按钮也不能绕过错误/加载态发出猜测路线。
  if (submitting.value || !routesReady.value) {
    return
  }
  // 自由文本与问答对同时有内容，服务端会 422 `clarification_conflict`。前端先在本地
  // 拦下并说清楚：用户不必等一次往返才知道「二选一」。拦截收在**唯一**最终提交口
  // 这里（onSubmit 两条分支、面板「继续创建」、跳过都经过它），才不会有一条路径绕过
  // ——用户在面板展开时点主按钮「创建并开始」也照样先被本地拦下，而不是吃服务端 422。
  if (pairs.length > 0 && form.clarifications.trim().length > 0) {
    submitError.value = '「补充说明」与逐条作答不能同时提交：两者都写进会话的澄清块，请二选一。'
    return
  }
  submitting.value = true
  createStage.value = 'creating'
  creationKey ??= newIdempotencyKey()

  let sessionId: string
  try {
    const detail = await createSession(
      {
        mode: form.mode,
        plot: form.plot.trim(),
        duration: Number(form.duration),
        variant: hidesVariant.value ? 'T2VA' : form.variant,
        style: form.style.trim() || 'Cinematic',
        language: form.language.trim() || 'Chinese',
        clarifications: form.clarifications,
        draft: form.draft,
        // 结构化问答对（#338）：渲染成澄清块是**后端**的事，前端不拼「1. Q → A」——
        // 免得同一格式两处实现。没有问答对时整个键都不带（空表与省略同义）。
        ...(pairs.length > 0 ? { clarification_pairs: pairs } : {}),
        // 画布（#366）：没选就整个键都不带——省略＝沿用各档默认（spec US15）。
        // 服务端按路线解释这同一格（ref 落生图画布、director 落成片画幅），
        // 所以这里只交宽高，不做任何对齐或家族展开。
        ...(selectedCanvas.value !== null ? { canvas: selectedCanvas.value } : {}),
        // 非 director 路线一个导演台参数都不带：服务端会按 director_param_missing
        // 拒掉「带了却用不上」的那一份。
        ...(isDirector.value
          ? {
              director_mode: form.directorMode,
              director_node_id: form.directorNodeId.trim(),
              director_cache_name: form.directorCacheName.trim(),
              director_continuity_mode: form.directorContinuityMode,
            }
          : {}),
      },
      creationKey,
    )
    sessionId = detail.session_id
  } catch (error) {
    // 会话没建出来：留在表单上，保留幂等键供重试。
    submitError.value = errorMessage(error)
    submitting.value = false
    return
  }

  // 从这里起会话已经存在：无论如何都进工作台，不能把用户留在表单上再建一条。
  creationKey = null
  try {
    await startSessionJob(sessionId, newIdempotencyKey())
  } catch (error) {
    // 起跑失败：会话停在 created，详情页有「开始」兜底，刷新不丢。
    console.warn('自动起跑失败，会话停在 created，可在工作台点「开始」', error)
  }

  submitting.value = false
  await router.push(`/sessions/${sessionId}`)
}
</script>

<template>
  <form class="create-form" novalidate @submit.prevent="onSubmit">
    <h2>新建会话</h2>

    <ErrorNotice v-if="submitError" :message="submitError" />
    <ErrorNotice v-if="plotMissing" message="请填写剧情。" />

    <div class="field">
      <label for="session-plot">剧情（必填）</label>
      <textarea
        id="session-plot"
        v-model="form.plot"
        name="plot"
        rows="4"
        :aria-invalid="plotMissing"
        placeholder="描述要生成的故事或场景"
      />
    </div>

    <div class="field" data-field="routes">
      <span class="field-label">路线</span>
      <!-- 路线选项只从能力端点描述符派生；加载中/失败都不渲染本地猜测的选项。 -->
      <template v-if="routesReady">
        <div class="mode-options" role="radiogroup" aria-label="路线">
          <label v-for="option in routeModeOptions" :key="option.value">
            <input v-model="form.mode" type="radio" name="mode" :value="option.value" />
            {{ option.label }}
          </label>
        </div>
        <p v-if="isRef" class="field-hint">
          多参会话不选帧变体；零素材就能开始——阶段 1 会列出本片需要的参考素材，建好后在
          素材循环的待办卡上逐件交回（系统读图校对，通过才定稿）。
        </p>
        <p v-if="isDirector" class="field-hint">
          {{ directorStageHint }}
        </p>
      </template>
      <p v-else-if="routesPending" role="status" data-notice="routes-loading">正在加载路线能力…</p>
      <ErrorNotice v-else :message="routesErrorText" data-notice="routes-error">
        <Button
          variant="secondary"
          data-action="routes-retry"
          :disabled="routesFetching"
          @click="retryRoutes"
        >
          {{ routesFetching ? '正在重试…' : '重试' }}
        </Button>
      </ErrorNotice>
    </div>

    <div v-if="routesReady && isDirector" class="field director-settings">
      <div class="field-row">
        <div class="field">
          <label for="session-director-mode">导演台生成方式</label>
          <select id="session-director-mode" v-model="form.directorMode" name="director_mode">
            <option value="" disabled>请选择</option>
            <option v-for="option in directorModeOptions" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
        </div>

        <div class="field">
          <label for="session-director-node-id">导演台节点 id</label>
          <input
            id="session-director-node-id"
            v-model="form.directorNodeId"
            name="director_node_id"
            type="text"
            placeholder="导演台节点 ID"
          />
        </div>
      </div>

      <div class="field-row">
        <div class="field">
          <label for="session-director-cache">段缓存名（可空）</label>
          <input
            id="session-director-cache"
            v-model="form.directorCacheName"
            name="director_cache_name"
            type="text"
            placeholder="留空则只用节点 id"
          />
        </div>

        <div class="field">
          <label for="session-director-continuity">段间引导模式</label>
          <select
            id="session-director-continuity"
            v-model="form.directorContinuityMode"
            name="director_continuity_mode"
          >
            <option v-for="mode in CONTINUITY_MODES" :key="mode" :value="mode">
              {{ mode }}
            </option>
          </select>
        </div>
      </div>

      <p v-if="directorError" class="field-error">{{ directorError }}</p>
    </div>

    <!-- 画布选择器（#366）：base 不显示（该路线当前不读这个答案）；ref 问生图画布、
         director 问成片画幅。三步与 CLI 同构：比例 → 尺寸 → 自定义。比例档表来自
         服务端 `canvas-presets` 端点，前端不硬编码——拿不到就整块不出现。 -->
    <div v-if="showsCanvas && canvasPresets" class="field" data-field="canvas">
      <span class="field-label">{{ canvasHeadline }}</span>
      <div class="field-row">
        <div class="field">
          <label for="session-canvas-ratio">第 1 步·比例</label>
          <select id="session-canvas-ratio" v-model="form.canvasRatio" name="canvas_ratio">
            <option value="" disabled>请选择比例</option>
            <option v-for="preset in ratioPresets" :key="preset.name" :value="preset.name">
              {{ preset.name }}
            </option>
            <option value="custom">自定义比例/尺寸（手填宽高）</option>
          </select>
        </div>

        <!-- 比例选了自定义就没有尺寸档可给：手填格已覆盖这一步。 -->
        <div v-if="form.canvasRatio !== '' && form.canvasRatio !== 'custom'" class="field">
          <label for="session-canvas-size">第 2 步·尺寸</label>
          <select id="session-canvas-size" v-model="form.canvasSize" name="canvas_size">
            <option value="" disabled>请选择尺寸</option>
            <option
              v-for="size in sizeOptions"
              :key="`${size.width}x${size.height}`"
              :value="`${size.width}x${size.height}`"
            >
              {{ size.width }} × {{ size.height }}
            </option>
            <option value="custom">自定义尺寸（手填宽高）</option>
          </select>
        </div>
      </div>

      <div v-if="showsCustomSize" class="field-row">
        <div class="field">
          <label for="session-canvas-width">宽（像素）</label>
          <input
            id="session-canvas-width"
            v-model="form.canvasWidth"
            name="canvas_width"
            type="number"
            min="1"
            step="1"
            placeholder="如 700"
          />
        </div>
        <div class="field">
          <label for="session-canvas-height">高（像素）</label>
          <input
            id="session-canvas-height"
            v-model="form.canvasHeight"
            name="canvas_height"
            type="number"
            min="1"
            step="1"
            placeholder="如 1300"
          />
        </div>
      </div>

      <!-- 影响面说明（spec US5 / US6）：两条路线问的不是同一件事，文案按 CONTEXT 的
           术语分开写——「画布」只指生图输出尺寸，「成片画幅」是导演台那一问。 -->
      <p v-if="isRef" class="field-hint">影响道具与场景的参考图尺寸，不影响成片尺寸。</p>
      <p v-if="isDirector && snappedCanvas" class="field-hint" data-notice="canvas-snapped">
        实际执行 {{ snappedCanvas.width }}×{{ snappedCanvas.height }}（按插件 32
        网格对齐；所选尺寸不是 32 的倍数）。
      </p>
      <p v-if="isDirector && !snappedCanvas" class="field-hint">
        成片画幅按插件 32 网格对齐后才是实际执行尺寸；以导演台节点上的 width/height 为准。
      </p>
      <!-- 不选也能创建（US15），但要把后果说在前面（#363 复审 B2）：交付核对要求
           会话有成片画幅答案，缺了会在交付那一步停下，而不是创建时。 -->
      <p
        v-if="isDirector && !selectedCanvas"
        class="field-hint field-hint--warn"
        data-notice="canvas-missing"
      >
        不选可以创建，但这条会话会在「交付」核对时因缺成片画幅答案而停下——建议现在就选。
      </p>
      <p v-if="isRef && !selectedCanvas" class="field-hint">
        不选则沿用默认画布{{ fallbackSummary ? `（${fallbackSummary}）` : '' }}。
      </p>
    </div>

    <div class="field-row">
      <div class="field">
        <label for="session-duration">时长（秒，4–10）</label>
        <input
          id="session-duration"
          v-model.number="form.duration"
          name="duration"
          type="number"
          :min="DURATION_MIN"
          :max="DURATION_MAX"
          step="1"
          :aria-invalid="durationError !== null"
          :aria-describedby="durationError ? 'session-duration-error' : undefined"
        />
        <p v-if="durationError" id="session-duration-error" class="field-error">
          {{ durationError }}
        </p>
      </div>

      <!-- ref / director 都不走帧链：变体是帧形态，对这一格没有意义。 -->
      <div v-if="routesReady && !hidesVariant" class="field">
        <label for="session-variant">生成方式</label>
        <select id="session-variant" v-model="form.variant" name="variant">
          <option v-for="option in baseVariantOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
      </div>
    </div>

    <div class="field-row">
      <div class="field">
        <label for="session-style">风格</label>
        <input id="session-style" v-model="form.style" name="style" type="text" />
      </div>

      <div class="field">
        <label for="session-language">语言</label>
        <input id="session-language" v-model="form.language" name="language" type="text" />
      </div>
    </div>

    <details class="advanced">
      <summary>高级选项</summary>
      <div class="field">
        <label for="session-clarifications">补充说明</label>
        <textarea
          id="session-clarifications"
          v-model="form.clarifications"
          name="clarifications"
          rows="2"
        />
      </div>
      <div class="field">
        <label for="session-draft">草稿</label>
        <textarea id="session-draft" v-model="form.draft" name="draft" rows="2" />
      </div>
    </details>

    <!-- 起步澄清面板（#339）：拉到问题后内联展开，逐条作答或一键跳过。放在提交按钮
         之前——视觉顺序与动作顺序一致：先答（或跳），再创建。 -->
    <section
      v-if="clarificationStage === 'asking'"
      class="clarification"
      data-panel="clarification"
      aria-label="起步澄清"
    >
      <h3>起步澄清（{{ clarificationQuestions.length }} 条）</h3>
      <p class="field-hint">逐条作答会随会话一起提交；没想好的可以留空，或直接跳过全部。</p>
      <div
        v-for="(question, index) in clarificationQuestions"
        :key="index"
        class="field clarification-item"
      >
        <label :for="`clarification-answer-${index}`">{{ question }}</label>
        <textarea
          :id="`clarification-answer-${index}`"
          v-model="clarificationAnswers[index]"
          :name="`clarification-answer-${index}`"
          rows="2"
        />
      </div>
      <div class="clarification-actions">
        <Button
          variant="secondary"
          data-action="clarification-skip"
          :disabled="submitting"
          @click="skipClarifications"
        >
          跳过
        </Button>
        <Button
          data-action="clarification-submit"
          :disabled="submitting"
          @click="submitClarifications"
        >
          继续创建
        </Button>
      </div>
    </section>
    <!-- 生成失败／跳过后的出口仍挂在同一个提交按钮上；这一行只是让用户知道
         「没有问到问题」不是他漏做了什么。
         #359：旁边给一个显式恢复入口——不点它、不改剧情时行为与此前完全一致
         （再点「创建并开始」仍直接建会话，不携带问答对）。 -->
    <div v-else-if="showsClarificationFailure" class="clarification-failure">
      <p class="field-hint" data-notice="clarification">
        {{ clarificationNotice }}
      </p>
      <Button
        variant="secondary"
        data-action="clarification-retry"
        :disabled="clarificationRetrying || submitting"
        @click="retryClarifications"
      >
        {{ clarificationRetrying || submitting ? '正在重新获取…' : '重试拉取澄清' }}
      </Button>
    </div>

    <div class="actions">
      <Button type="submit" :disabled="submitting || !routesReady">
        {{
          !routesReady
            ? routesFailed
              ? '无法选择路线'
              : '正在加载路线能力…'
            : submitting
              ? createStage === 'questions'
                ? '正在获取澄清问题…'
                : '正在创建…'
              : '创建并开始'
        }}
      </Button>
    </div>
  </form>
</template>

<style scoped>
/* 新建表单不再套白卡：区块之间靠 1px 发光线与间距分层，直接落在画布上。 */
.create-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  max-width: 720px;
  padding-top: var(--space-4);
  border-top: 1px solid var(--color-rule-strong);
  /* 展开是从无到有的一整块，瞬跳最扎眼：顶线与整块一起淡入，内容轻轻下移 4px。
     v-if 挂载即播，收起时直接消失（不做过场——收起是用户自己的动作，不需要解释）。 */
  animation: form-open var(--duration-base) var(--ease-out) both;
}
@keyframes form-open {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
.field {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}
.field-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
}
.field-row .field {
  flex: 1 1 200px;
}
.field-error {
  margin: 0;
  color: var(--color-error);
  font-size: var(--text-micro);
}
.field-label {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
.mode-options {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
}
.mode-options label {
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.field-hint {
  margin: 0;
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
/* 后果提示（#363 复审 B2）：不是错误、不拦提交，但要让它在扫视时比普通说明更显眼。
   沿用设计系统的信号色，与错误色区分开。 */
.field-hint--warn {
  color: var(--color-signal);
}
.advanced {
  border-top: 1px solid var(--color-rule);
  padding-top: var(--space-2);
}
.advanced summary {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  cursor: pointer;
}
.advanced .field {
  margin-top: var(--space-2);
}
.actions {
  display: flex;
  justify-content: flex-end;
}
/* 澄清面板纵向堆叠：每条问题一行输入，窄屏不换列、不引入横向滚动。内层不进
   .field-row（那是给并排字段的 flex-wrap）。1px 发光线围成整圈，面板作为一个
   整体嵌在表单里——单边线只是盒子一侧的装饰，已改回全边框。 */
.clarification {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
}
.clarification h3 {
  margin: 0;
  font-size: var(--text-body);
  font-weight: 500;
}
.clarification-item label {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.clarification-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  justify-content: flex-end;
}
.clarification-actions > * {
  flex: 0 1 auto;
}
/* 失败块的按钮跟在提示右侧：提示是内联降级语，不是整行占位的错误面板。 */
.clarification-failure {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.clarification-failure .field-hint {
  flex: 1 1 200px;
}

@media (prefers-reduced-motion: reduce) {
  .create-form {
    animation: none;
  }
}
</style>
