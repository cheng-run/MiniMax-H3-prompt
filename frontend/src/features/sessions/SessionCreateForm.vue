<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  ApiError,
  createSession,
  listCanvasPresets,
  listClarificationQuestions,
  startSessionJob,
} from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'

import { snapCanvasSize } from './canvas'
import { newIdempotencyKey } from './keys'

// 新建会话表单（spec §5）：字段与默认值在这里显式给出——服务端 SessionCreate 的缺省
// 仍是 duration=4.0 / variant=T2VA，前端必须自己发送 5 / FL2VA，不能依赖服务端缺省。
// 时长范围与服务端同一条产品规则（D6-AC1）：4–60 秒，越过 10 秒的会话走长片分段。
const DURATION_MIN = 4
const DURATION_MAX = 60
const DEFAULT_DURATION = 5
const DEFAULT_VARIANT = 'FL2VA'

// 导演台生成模式（D8 §4.1）。服务端 `brief_parser.DIRECTOR_MODES` 是唯一真源，
// 前端只是同一份四选一的界面镜像；v2v / rv2v / mixed 已取消（#170），不留墓碑。
const DIRECTOR_MODES = [
  { value: 't2v', label: '文生视频（t2v）' },
  { value: 'i2v', label: '图生视频（i2v）' },
  { value: 'fl2v', label: '首尾帧生视频（fl2v）' },
  { value: 'r2v', label: '参考素材生视频（r2v）' },
] as const
type DirectorMode = (typeof DIRECTOR_MODES)[number]['value']
// 需要开场首帧的导演台模式（#427 创建提示句分叉的呈现面）：与进度条步骤带
// 同一份口径（`progress.ts` 的 DIRECTOR_START_FRAME_MODES 同值）——提示句说
// 「先交开场首帧」还是「开场帧已跳过」都从这一份集派生，不另写一份模式名单。
// 这是呈现面不是选链面：放行哪一格仍只由后端 `is_mainstream_brief` 说了算。
const DIRECTOR_NEEDS_OPENING_FRAME: ReadonlySet<string> = new Set(['i2v', 'fl2v'])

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
  // 变体：base 三档（#419 扩口）——T2VA 已跑通，I2VA 首帧与 FL2VA 首尾帧同票放行；
  // pipeline 开关恒随三档一起发（见提交处），后端 ``MAINSTREAM_VARIANTS`` 是同一份集。
  variant: DEFAULT_VARIANT as 'T2VA' | 'I2VA' | 'FL2VA',
  style: 'Cinematic',
  language: 'Chinese',
  clarifications: '',
  draft: '',
  // 导演台三个打包参数（D8 §4.2）：只在 director 路线提交。生成模式无默认（四择一）。
  directorMode: '' as DirectorMode | '',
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

// 比例档与兜底画布来自服务端只读端点（#364）：**不在前端复写比例档表**（spec US19）。
// 拉取失败时选择器整块不出现——这是加法，不能因为它把表单挡住（提交照常不带 canvas）。
// `enabled` 绑在路线判据上：base 路线不显示画布，也就不必替它拉一次档表。
const { data: canvasPresets } = useQuery({
  queryKey: ['canvas-presets'],
  queryFn: listCanvasPresets,
  enabled: computed(() => form.mode !== 'base'),
  retry: false,
})

// ref 与 director 都不走帧链（ADR 0011 / 0024）：选它们时变体下拉整格隐藏。
// director 的 variant 由服务端固定落 T2VA 占位，ref 同理。
const isRef = computed(() => form.mode === 'ref')
const isDirector = computed(() => form.mode === 'director')
const hidesVariant = computed(() => isRef.value || isDirector.value)
// 创建提示句分叉（#427）：要开场帧的模式先提示交图，文生模式明说这一格已跳过
// ——两句都从 DIRECTOR_NEEDS_OPENING_FRAME 一份集派生，用户选了 t2v 就不该再
// 看到「先交开场首帧」那句会误导去交图的文案。
const directorStageHint = computed(() => {
  if (!form.directorMode) {
    return '导演台走段循环；阶段 1 审查通过后按生成方式决定要不要先交开场首帧，再规划与打包。'
  }
  return DIRECTOR_NEEDS_OPENING_FRAME.has(form.directorMode)
    ? '导演台走段循环；阶段 1 审查通过后先交开场首帧，再规划与打包。'
    : '导演台走段循环；文生模式没有开场首帧——进度条里这一格显示已跳过，审查通过后直接规划与打包。'
})

// 画布控件只在这两条路线出现（#366 / spec US7）：base 当前不读这个答案，摆出来就是
// 空转控件。两条路线的标签与影响面说明不同——ref 问生图画布、director 问成片画幅
// （CONTEXT「画布」「成片画幅」两节：三者不可在文案里混用）。
const showsCanvas = computed(() => isRef.value || isDirector.value)
const canvasHeadline = computed(() => (isDirector.value ? '成片画幅' : '生图画布'))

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
    return '导演台请选择生成方式（t2v / i2v / fl2v / r2v）'
  }
  if (!form.directorNodeId.trim()) {
    return '导演台节点 id 必填：段缓存目录名由 <缓存名>_<节点id> 决定'
  }
  return null
})

// 幂等键按「一次逻辑提交」复用：创建失败后重试仍带同一个键，服务端只会建出一条会话
// （双击防重的服务端半边）。创建成功即清空，下一次新建是新的键。
let creationKey: string | null = null

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.problem?.detail ?? error.message
  }
  return '创建失败，请稍后重试。'
}

async function onSubmit(): Promise<void> {
  if (submitting.value) {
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
  if (submitting.value) {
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
        // 新主干开关（#419）：base 三档都在同一份 ``MAINSTREAM_VARIANTS`` 集里，
        // 选了任一档就带开关走新主干；ref/director 不带（后端校验对它们拒绝）。
        ...(!hidesVariant.value ? { pipeline: 'mainstream' as const } : {}),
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

    <div class="field">
      <span class="field-label">路线</span>
      <div class="mode-options" role="radiogroup" aria-label="路线">
        <label>
          <input v-model="form.mode" type="radio" name="mode" value="base" />
          首尾帧（base）
        </label>
        <label>
          <input v-model="form.mode" type="radio" name="mode" value="ref" />
          多参参考素材（ref）
        </label>
        <label>
          <input v-model="form.mode" type="radio" name="mode" value="director" />
          导演台（director）
        </label>
      </div>
      <p v-if="isRef" class="field-hint">
        多参会话不选帧变体；零素材就能开始——阶段 1 会列出本片需要的参考素材，建好后在
        素材循环的待办卡上逐件交回（系统读图校对，通过才定稿）。
      </p>
      <p v-if="isDirector" class="field-hint">
        {{ directorStageHint }}
      </p>
    </div>

    <div v-if="isDirector" class="field director-settings">
      <div class="field-row">
        <div class="field">
          <label for="session-director-mode">导演台生成方式</label>
          <select id="session-director-mode" v-model="form.directorMode" name="director_mode">
            <option value="" disabled>请选择（t2v / i2v / fl2v / r2v）</option>
            <option v-for="mode in DIRECTOR_MODES" :key="mode.value" :value="mode.value">
              {{ mode.label }}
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
      <div v-if="!hidesVariant" class="field">
        <label for="session-variant">生成方式</label>
        <select id="session-variant" v-model="form.variant" name="variant">
          <option value="T2VA">T2VA（纯文字）</option>
          <option value="I2VA">I2VA（首帧）</option>
          <option value="FL2VA">FL2VA（首尾帧）</option>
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
      <Button type="submit" :disabled="submitting">
        {{
          submitting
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
