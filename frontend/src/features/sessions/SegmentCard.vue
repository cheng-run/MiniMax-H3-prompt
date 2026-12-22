<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import {
  ApiError,
  artifactContentUrl,
  assetMediaUrl,
  getArtifactContent,
  reopenSegment,
  resolveActionItem,
  uploadSessionAsset,
  type ActionItemOut,
  type ArtifactInfo,
  type Asset,
  type JobSummary,
  type RouteCapability,
  type SegmentOut,
} from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'
import MarkdownBlock from '@/components/ui/MarkdownBlock.vue'

import DirectorPromptBlock from './DirectorPromptBlock.vue'
import { newIdempotencyKey } from './keys'
import {
  capabilityCanResubmitSegments,
  isDirectorI2vCapability,
  isDirectorStage2Flow,
  isRefAssetFlow,
} from './routeCapabilities'
import { useClipboardCopy } from './useClipboardCopy'

// 单个执行段的展示（D6 spec §4.2 / §4.3）：段状态、提示词查看/复制、已交视频回看，
// 以及本段 `segment_video` 待办的回交表单。提示词正文不在快照里，点开才经 content
// 端点读一次（与产物分区同一判据）。
const props = defineProps<{
  sessionId: string
  segment: SegmentOut
  item: ActionItemOut | null
  assets: Asset[]
  // 本段的段级注入卡（D7 §9 / #257）：产物清单里有它才传，没有就不显示卡块。
  cardArtifact: ArtifactInfo | null
  // 本段的按需词（D8 §8.3 / #264）：切镜段的首帧词、运镜/收尾段的尾帧词。产物
  // 清单里有才传——词是按段产出的，还没轮到的段没有这两份文件。
  firstFramePromptArtifact?: ArtifactInfo | null
  tailframePromptArtifact?: ArtifactInfo | null
  // 本段起点图（#277）：第 N 段（N ≥ 2）传上一段剥出的尾帧。产物清单里有这张图
  // 才传——它还没落盘时不渲染空卡（与按需词、注入卡同一条约定）。属旧链 legacy
  // 产物（spec #437 / #446）：现行段循环不剥尾帧，只有旧会话盘面才有这张图。
  startFrameArtifact?: ArtifactInfo | null
  // 路线能力描述符（#455 复审意见 7）：换段准入、ref 意见入口与导演台 i2v 级联
  // 文案判据全都从描述符字段派生，组件不再对 mode/directorMode 字符串分叉。
  capability: RouteCapability | null
  // 会话快照里的 job 列表（#398）：带意见改词是后台 job，失败原因只在该 job 的
  // `detail` 里。卡片按提交时拿到的 job_id 认领，失败时原样显示服务端那句。
  jobs?: JobSummary[]
}>()

const emit = defineEmits<{ refresh: [] }>()

// 换一段能力、ref 意见入口与导演台级联文案（#455 复审意见 7）：判据与后端同一份
// 描述符字段（流 + 帧变体），不再由父组件递 mode/directorMode 布尔值副本。
const canResubmit = computed(() => capabilityCanResubmitSegments(props.capability))
const isRef = computed(() => isRefAssetFlow(props.capability))
const isDirector = computed(() => isDirectorStage2Flow(props.capability))
const isDirectorI2v = computed(() => isDirectorI2vCapability(props.capability))

// 状态文案集中一处：未知状态原样显示，不猜一个更好看的词。
const STATUS_LABELS: Record<string, string> = {
  pending: '待开始',
  waiting_video: '等待交视频',
  validating: '校验中',
  passed: '已通过',
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status
}

// 导演台的段事实（D8 §6.1 / #262）：段类型与给图清单都是**规划产物的派生值**，
// 页面上只读展示。没有 ``segment_type`` 的段（base/ref）整块不渲染。
const SEGMENT_TYPE_LABELS: Record<string, string> = {
  opening: '开场',
  // i2v 多段（#380 / ADR 0043）：第 2..N 段是硬切段，每段各带首帧图。
  hard_cut: '硬切',
  continue: '续接',
  camera_same: '运镜（同机位）',
  camera_cut: '切镜',
  ending: '收尾',
}

const GIVE_IMAGE_LABELS: Record<string, string> = {
  first: '首帧',
  end: '尾帧（终点画面）',
  assets: '本段参考素材',
}

function segmentTypeLabel(type: string | null | undefined): string {
  return type ? (SEGMENT_TYPE_LABELS[type] ?? type) : ''
}

function giveImagesLabel(images: string[] | undefined): string {
  if (!images || images.length === 0) {
    return '无（纯文字）'
  }
  return images.map((token) => GIVE_IMAGE_LABELS[token] ?? token).join('、')
}

function shotsLabel(shots: number[] | undefined): string {
  return shots && shots.length > 0 ? shots.map((shot) => `镜头 ${shot}`).join('、') : '—'
}

// 换一段（D7 §5.5 / #258；D8 §11 / #265；#398 意见入口）：两条新路线能力不同构——
// ref 只换视频，段词与段内参考素材子集一个字都不动；导演台是级联，第 N..末段一起
// 作废。重交后照样重过双闸门。base 走不到这里（按钮不渲染，服务端也会 409）。
const reopening = ref(false)
const reopenError = ref<string | null>(null)
// 意见原话（#398 导演台；#425 ref）：已通过段出现。留空＝现行原词重掷；
// 填写＝带意见改词（只换画面正文、保留面逐字保留）。导演台只废波及段、ref 只废本段，
// 文案按路线分开（``isRef``）——两档在同一端点上，后端按 feedback 是否非空分流。
const feedback = ref('')
// 改词是后台 job：POST 只拿到 job 摘要，成败要等后续快照里的同一 job_id。这两个
// 本地量只做「自己提交的那轮 job 的认领与提示」，不是新的业务状态——段状态仍只
// 来自快照，失败时前端不改它（spec #394「段保持已通过」）。
const rewriteJobId = ref<string | null>(null)
const rewriting = ref(false)
// 导演台换段没有立刻返回的待办：段任务在后台重生成按需词，然后才挂视频待办。
// 待办出现（或段进入等视频）就收起这句提示，刷新本身仍由快照/SSE 驱动。
const preparing = ref(false)
// i2v 多段的重跑不级联（#384 / #386）：第 k 段重出只作废自己，后面的段保持通过。
// 改词轮（#398）复用同一个「准备中」提示通道，文案点名正在按意见改写——两句都
// 是展示层文字，背后没有第二套状态机。
const preparingHint = computed(() => {
  if (rewriting.value) {
    // 票面字面「正在按你的意见改写本段提示词」原样给用户；后半句让「按意见改写」
    // 这个短语也出现在文案里（AC 明确要求含这四个字），并说明这段时间在干什么。
    // ref 改词不重打包、不级联（#425）：完成后只废本段并挂新视频待办，文案据此分开。
    return isRef.value
      ? '正在按你的意见改写本段提示词…按意见改写需要几分钟，只换画面正文，完成后只重交本段视频。'
      : '正在按你的意见改写本段提示词…按意见改写需要几分钟，完成后会重新打包并挂出本段视频待办。'
  }
  return isDirectorI2v.value
    ? '正在重出本段按需词…只会作废本段，其余段仍算通过。完成后会挂出本段视频待办。'
    : '正在准备本段按需词…完成后会挂出本段视频待办。'
})

async function reopen(): Promise<void> {
  if (reopening.value) {
    return
  }
  reopening.value = true
  reopenError.value = null
  // 两端空白由前端先收掉（与后端受理时的 strip 同口径）：空/纯空白一律按空意见
  // 走现行级联，只有真有内容才进 feedback 请求体。
  const opinion = feedback.value.trim()
  rewriting.value = opinion !== ''
  rewriteJobId.value = null
  try {
    const result = await reopenSegment(
      props.sessionId,
      props.segment.index,
      newIdempotencyKey(),
      opinion,
    )
    if (rewriting.value && result !== null && 'job_id' in result) {
      // 带意见走改词 job：响应是 job 摘要（ActionItemOut 带 item_id，不会混淆）。
      rewriteJobId.value = result.job_id
    }
    // 导演台空意见也要等段任务重生成按需词（提示「正在准备」）；ref 带意见改词的
    // 后台 job 结束前段保持已通过，也要挂改写提示——两条都是 rewriting 驱动，
    // preparing 只管空意见那条路（#425：ref 意见入口放开后同口径）。
    preparing.value = isDirector.value || rewriting.value
    emit('refresh')
  } catch (error) {
    rewriting.value = false
    // 服务端原因原样呈现：会话忙、段未通过、路线不支持、路径越界各有各的话。
    reopenError.value = errorMessage(error, '换一段失败，请稍后重试。')
  } finally {
    reopening.value = false
  }
}

// 改词 job 的结果只认自己提交的那一个：job 摘要里没有段号，按 job_id 认领最稳。
// 失败显示该 job 的 `detail` 原文（服务端给全的校验/调用原因）；成功收起提示并清空
// 意见——这一段已经按它改过了，留着会让下一轮误以为是新意见。
const rewriteJob = computed(() => {
  if (rewriteJobId.value === null) {
    return null
  }
  return (props.jobs ?? []).find((job) => job.job_id === rewriteJobId.value) ?? null
})

watch(rewriteJob, (job) => {
  if (job === null) {
    return
  }
  if (job.status === 'succeeded') {
    rewriting.value = false
    preparing.value = false
    feedback.value = ''
    return
  }
  if (job.status === 'failed' || job.status === 'cancelled' || job.status === 'interrupted') {
    rewriting.value = false
    preparing.value = false
    // 服务端原话原样呈现；没记 detail 时退回错误码，不留一块空白装成界面漏了。
    reopenError.value = job.detail?.trim() || job.error_code || '改词失败，服务端未记录原因。'
  }
})

watch(
  () => [props.segment.status, props.item?.item_id] as const,
  ([status, itemId]) => {
    if (itemId || status === 'waiting_video') {
      preparing.value = false
    }
    // 改词成功时段会离开 passed（回 pending，随后挂新待办）。即便快照里还没出现
    // 那条 succeeded 的 job，也不能继续挂着「正在改写」；空意见换段的旧路径不变。
    if (rewriting.value && props.segment.status !== 'passed') {
      rewriting.value = false
      preparing.value = false
    }
  },
)

const promptOpen = ref(false)
const promptText = ref<string | null>(null)
const promptLoading = ref(false)
const promptError = ref<string | null>(null)
const copy = useClipboardCopy('复制提示词')

async function togglePrompt(): Promise<void> {
  promptOpen.value = !promptOpen.value
  // 只在第一次点开时读：段正文落盘后同一 artifact_id 可能被 revise 重写，但当前
  // 段通过前不会再写，重复请求只是浪费。
  if (!promptOpen.value || promptText.value !== null || promptLoading.value) {
    return
  }
  promptLoading.value = true
  promptError.value = null
  try {
    promptText.value = await getArtifactContent(props.segment.prompt_artifact_id)
  } catch {
    promptError.value = '提示词读取失败。'
  } finally {
    promptLoading.value = false
  }
}

async function copyPrompt(): Promise<void> {
  if (promptText.value === null) {
    return
  }
  await copy.copy(promptText.value)
}

// 段级注入卡与段词同屏（D7 §9）：卡是给人照抄的接线清单，进入这一段就自动读回，
// 不藏在按钮后面；只读展示，没有编辑控件。
const cardText = ref<string | null>(null)
const cardError = ref<string | null>(null)

async function loadCard(): Promise<void> {
  const artifact = props.cardArtifact
  cardText.value = null
  cardError.value = null
  if (!artifact) {
    return
  }
  try {
    cardText.value = await getArtifactContent(artifact.artifact_id)
  } catch {
    cardError.value = '注入卡读取失败。'
  }
}

watch(
  () => props.cardArtifact?.artifact_id,
  () => void loadCard(),
  { immediate: true },
)

// 已选素材来自两处：父组件快照里的本会话素材，以及刚上传成功、快照还没刷回来的
// 那一份。合并去重后只留 mp4——服务端按嗅探到的 media_type 硬判容器，前端能拿到的
// 只有素材名，按扩展名先筛（嗅探结果不符的由服务端 422 兜底）。
const selectedAsset = ref('')
const uploadedAssets = ref<Asset[]>([])
const videoAssets = computed(() => {
  const seen = new Set<string>()
  return [...props.assets, ...uploadedAssets.value].filter((asset) => {
    if (seen.has(asset.asset_id)) {
      return false
    }
    seen.add(asset.asset_id)
    return asset.kind === 'video' && /\.mp4$/i.test(asset.name)
  })
})

const uploading = ref(false)
const uploadError = ref<string | null>(null)
const submitting = ref(false)
const submitError = ref<string | null>(null)
const submitted = ref(false)

// 待办换成下一段时，上一段的选择/错误不能带过来（否则第二段可能拿旧素材提交）。
watch(
  () => props.item?.item_id,
  () => {
    selectedAsset.value = ''
    uploadError.value = null
    submitError.value = null
    submitted.value = false
  },
)

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    // 422 的技术档/归属原因由服务端给全，原样呈现，前端不翻译成笼统文案。
    return error.problem?.detail ?? error.message
  }
  return fallback
}

async function onUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || uploading.value) {
    return
  }
  uploading.value = true
  uploadError.value = null
  try {
    const asset = await uploadSessionAsset(props.sessionId, file)
    uploadedAssets.value = [...uploadedAssets.value, asset]
    // 上传即选中：用户上传就是为了交这一段，不必再回下拉里找一次。
    selectedAsset.value = asset.asset_id
    emit('refresh')
  } catch (error) {
    uploadError.value = errorMessage(error, '上传失败，请稍后重试。')
  } finally {
    uploading.value = false
    // 清空选择：同一份文件再次选中时也会触发 change（重试不被吞掉）。
    input.value = ''
  }
}

async function submitVideo(): Promise<void> {
  if (!props.item || !selectedAsset.value || submitting.value) {
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    // 幂等键挡双击：同一次回交重复发送时服务端按键重放，不会把第二段判成第一段。
    await resolveActionItem(
      props.sessionId,
      props.item.item_id,
      { video_asset_id: selectedAsset.value },
      newIdempotencyKey(),
    )
    submitted.value = true
    emit('refresh')
  } catch (error) {
    // 422 后会话仍停在该待办：保留选择与表单，用户换一个素材可直接重交。
    submitError.value = errorMessage(error, '提交失败，请稍后重试。')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <article class="segment-card">
    <header class="segment__head">
      <h2>第 {{ segment.index }} 段</h2>
      <span class="segment__time">{{ segment.start_s }}–{{ segment.end_s }} 秒</span>
      <span class="segment__status">{{ statusLabel(segment.status) }}</span>
      <!-- 换一段（D7 §5.5 / #258；D8 §11 / #265）：ref 与导演台的已通过段上出现，
           base 结构性禁止（按钮不渲染）。 -->
      <Button
        v-if="canResubmit && segment.status === 'passed'"
        variant="secondary"
        :disabled="reopening"
        @click="reopen"
      >
        {{ reopening ? '正在换段…' : '换一段' }}
      </Button>
    </header>
    <!-- 意见入口（#398 导演台；#425 ref）：在已通过段出现。留空＝现行「换一段」
         原词重掷；填写＝改词 job。ref 与导演台同端点、按 feedback 分流（#425）。 -->
    <label
      v-if="canResubmit && segment.status === 'passed' && (isDirector || isRef)"
      class="field feedback"
    >
      <span>对这段成片的意见（留空＝原词重掷，填写＝按意见改词）</span>
      <textarea
        v-model="feedback"
        data-feedback
        rows="2"
        :disabled="reopening"
        placeholder="例如：人物脸部糊、运镜太快、背景穿帮…"
      ></textarea>
    </label>
    <ErrorNotice v-if="reopenError" :message="reopenError" />
    <p v-if="preparing" role="status" class="muted">{{ preparingHint }}</p>
    <!-- 导演台的帧执行契约（#262）：声明帧 → 导出帧两个数都给；引导与给图清单都从
         段类型派生，界面没有任何修改入口。 -->
    <dl v-if="segment.segment_type" class="segment__grid" data-director-grid>
      <div class="segment__grid-item">
        <dt>段类型</dt>
        <dd>{{ segmentTypeLabel(segment.segment_type) }}</dd>
      </div>
      <div class="segment__grid-item">
        <dt>段间引导</dt>
        <dd>{{ segment.guided ? '开' : '关' }}</dd>
      </div>
      <div class="segment__grid-item">
        <dt>本段预期帧数（声明 → 导出）</dt>
        <dd>{{ segment.declared_frames }} → {{ segment.export_frames }}</dd>
      </div>
      <div class="segment__grid-item">
        <dt>给图清单</dt>
        <dd>{{ giveImagesLabel(segment.give_images) }}</dd>
      </div>
      <div class="segment__grid-item">
        <dt>成片帧区间</dt>
        <dd>{{ segment.start_frame }}–{{ segment.end_frame }}</dd>
      </div>
    </dl>
    <!-- 按需词（D8 §8.3 / #264）：轮到这一段才产出，产物分区里也有同一份。 -->
    <DirectorPromptBlock
      v-if="firstFramePromptArtifact"
      title="本段首帧词（切镜段）"
      :artifact="firstFramePromptArtifact"
    />
    <DirectorPromptBlock
      v-if="tailframePromptArtifact"
      title="本段尾帧词（终点画面）"
      :artifact="tailframePromptArtifact"
    />
    <p class="segment__shots">覆盖镜头：{{ shotsLabel(segment.shots_in_segment) }}</p>
    <p class="segment__summary">{{ segment.summary }}</p>

    <!-- 本段起点图（#277）：上一段视频剥出的尾帧就是本段的 <Picture 1>。缩略图与
         下载都由浏览器向 content 端点取（Cookie 鉴权，与产物分区同一约定）。
         #446：桥接帧是旧 base 长片链的 legacy 产物，文案显式标「旧会话兼容／旧链」，
         不让旧能力看起来像现行路线还在产出。 -->
    <section
      v-if="startFrameArtifact"
      class="start-frame"
      data-start-frame
      aria-label="本段起点图（旧链兼容）"
    >
      <h3>本段起点图（旧链兼容）</h3>
      <img
        class="start-frame__image"
        :src="artifactContentUrl(startFrameArtifact.artifact_id)"
        :alt="`第 ${segment.index} 段起点图（上一段尾帧，旧链兼容）`"
        loading="lazy"
      />
      <div class="start-frame__actions">
        <a
          class="start-frame__link"
          :href="artifactContentUrl(startFrameArtifact.artifact_id)"
          target="_blank"
          rel="noopener"
        >
          查看原图
        </a>
        <a
          class="start-frame__link"
          :href="artifactContentUrl(startFrameArtifact.artifact_id)"
          :download="startFrameArtifact.name.split('/').pop() ?? startFrameArtifact.name"
        >
          下载这张图
        </a>
      </div>
      <p class="start-frame__hint">
        旧会话兼容：这是旧 base 长片链剥出的上一段尾帧；把它接到 H3
        节点的首帧输入，就是本段提示词里的
        <code>&lt;Picture 1&gt;</code>。
      </p>
    </section>

    <!-- 段内参考素材（D7 §10 / #258）：只读回显段内重编号后的 Picture 号与语义名。
         子集由规划期算好（闭包 → 撤一致性锚 → 从 1 重编号），这里没有任何手改入口。 -->
    <p v-if="segment.assets?.length" class="segment__assets" data-segment-assets>
      本段参考素材：<span v-for="(asset, index) in segment.assets" :key="asset.number"
        ><template v-if="index > 0">、</template>Picture {{ asset.number }} {{ asset.name }}</span
      >
    </p>

    <!-- 段级注入卡（D7 §9 / #257）：与本段段词同屏、只读；没有这份产物就没有这一块。 -->
    <section v-if="cardArtifact" class="injection-card" data-injection-card aria-label="本段注入卡">
      <h3>本段注入卡</h3>
      <p v-if="cardError" class="file-error">{{ cardError }}</p>
      <MarkdownBlock v-else-if="cardText !== null" class="prompt__text" :text="cardText" />
      <p v-else role="status" class="muted">加载中…</p>
    </section>

    <div v-if="segment.prompt_artifact_id" class="prompt">
      <button type="button" class="toggle" @click="togglePrompt">
        {{ promptOpen ? '收起提示词' : '查看提示词' }}
      </button>
      <template v-if="promptOpen">
        <p v-if="promptLoading" role="status" class="muted">加载中…</p>
        <p v-else-if="promptError" class="file-error">{{ promptError }}</p>
        <template v-else>
          <MarkdownBlock class="prompt__text" :text="promptText ?? ''" />
          <div class="prompt__actions">
            <button type="button" class="copy" :disabled="promptText === null" @click="copyPrompt">
              {{ copy.label.value }}
            </button>
            <span v-if="copy.state.value === 'failed'" role="alert" class="file-error">
              复制失败，请手动选择文本后复制。
            </span>
          </div>
        </template>
      </template>
    </div>

    <!-- 已交视频回看：媒体元素由浏览器自己取（Cookie 鉴权），与素材分区同一约定。 -->
    <video
      v-if="segment.video_asset_id"
      class="segment__video"
      :src="assetMediaUrl(segment.video_asset_id)"
      controls
      preload="metadata"
    />

    <!-- 语义提示（#270 / ADR 0039）：计划末态 vs 实际尾帧的差异，或「语义检查未完成」。
         它不是闸门——段已通过，提示只是让人自行判断要不要重生成，所以段通过后仍展示。 -->
    <p
      v-if="segment.semantic_warning"
      class="segment__semantic-warning"
      data-semantic-warning
      role="status"
    >
      {{ segment.semantic_warning }}
    </p>

    <!-- 打包时段缓存核验删了本段的留痕（#396）：段号与原因由服务端 cache_verify
         统一渲染（与简报、打包报告同一句），这里只原样展示、不重写措辞——两份文案
         各写一遍就是「为什么删」对不上的老形态。 -->
    <p v-if="segment.cache_notice" class="segment__cache-notice" data-cache-notice role="status">
      {{ segment.cache_notice }}
    </p>

    <!-- 第三个人工待办（D6 §8）：本段唯一的 segment_video 待办。提交只发 resolve，
         之后由快照（SSE 失效信号）把段状态推进到 validating/passed。 -->
    <section v-if="item" class="submission" aria-label="提交本段视频">
      <h3>提交本段视频</h3>
      <label class="field">
        <span>本会话的 mp4 素材</span>
        <select v-model="selectedAsset" name="segment-video" :disabled="submitting">
          <option value="">（请选择）</option>
          <option v-for="asset in videoAssets" :key="asset.asset_id" :value="asset.asset_id">
            {{ asset.name }}
          </option>
        </select>
      </label>
      <p v-if="!videoAssets.length" class="muted">本会话还没有 mp4 素材，可在下方直接上传。</p>

      <div class="upload">
        <label :for="`segment-video-upload-${segment.index}`">上传新视频（mp4）</label>
        <input
          :id="`segment-video-upload-${segment.index}`"
          type="file"
          accept="video/mp4"
          :disabled="uploading || submitting"
          @change="onUpload"
        />
        <span v-if="uploading" role="status" class="muted">正在上传…</span>
      </div>

      <ErrorNotice v-if="uploadError" :message="uploadError" />
      <ErrorNotice v-if="submitError" :message="submitError" />

      <div class="submission__actions">
        <Button :disabled="submitting || !selectedAsset" @click="submitVideo">
          {{ submitting ? '正在提交…' : '提交视频' }}
        </Button>
        <span v-if="submitted" role="status" class="muted">已提交，正在校验…</span>
      </div>
    </section>
  </article>
</template>

<style scoped>
.segment-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
.segment__head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-3);
}
.segment__head h2 {
  margin: 0;
  font-size: var(--text-lead);
  font-weight: 500;
}
.segment__time {
  color: var(--color-ink-soft);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  letter-spacing: var(--track-mid);
}
.segment__status {
  margin-left: auto;
  color: var(--color-ink);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  letter-spacing: var(--track-mid);
}
.segment__shots,
.segment__summary,
.segment__assets {
  margin: 0;
}
.segment__assets {
  color: var(--color-ink-soft);
}
/* 段事实表：发光线围出的一块刻度板，不是卡片——零圆角、贴画布底。 */
.segment__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr));
  gap: var(--space-3);
  margin: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
  background: var(--color-plate);
}
.segment__grid-item dt {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
.segment__grid-item dd {
  margin: 0;
  color: var(--color-ink);
  font-variant-numeric: tabular-nums;
}
/* 语义提示是「你该自己判断」的一句话：整块 tint 浮起、底部一条全宽钠黄基线
   点名它是待读的，不是闸门。仍用方角、整块 flex 容器——信号不铺在某一侧。 */
.segment__semantic-warning {
  margin: 0;
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate-raised);
  border-bottom: 1px solid var(--color-signal);
  white-space: pre-wrap;
}
/* 打包核验删除留痕（#396）：与语义提示同为「已发生的事实」而非闸门——文案由服务端
   给全，这里只给它一张可读的底，不另起强调色（删除已由简报点名，这里不重复喊）。 */
.segment__cache-notice {
  margin: 0;
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate);
  border: 1px solid var(--color-rule);
  color: var(--color-ink-soft);
  white-space: pre-wrap;
}
.injection-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.injection-card h3 {
  margin: 0;
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  font-weight: 400;
}
.start-frame {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.start-frame h3 {
  margin: 0;
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  font-weight: 400;
}
/* 起点图是唯一必须纯黑的画片背板。 */
.start-frame__image {
  align-self: flex-start;
  max-width: 100%;
  max-height: 16rem;
  border: 1px solid var(--color-rule);
  background: var(--color-media-backdrop);
}
.start-frame__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
}
.start-frame__link {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  text-decoration: underline;
  text-underline-offset: 3px;
  transition: color var(--duration-fast) var(--ease-out);
}
.start-frame__link:hover {
  color: var(--color-ink);
}
.start-frame__hint {
  margin: 0;
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
.prompt {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
/* 提示词正文：发光线围出的一个面，等宽小字、可滚。 */
.prompt__text {
  margin: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
  background: var(--color-plate);
  max-height: 20rem;
  overflow-y: auto;
}
.prompt__actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
/* 查看/复制是铭牌按钮：低调描边，悬停才亮到墨色。 */
.toggle,
.copy {
  padding: var(--space-1) var(--space-3);
  border: 1px solid var(--color-rule-strong);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-ink-soft);
  font: inherit;
  font-size: var(--text-micro);
  letter-spacing: var(--track-mid);
  cursor: pointer;
  transition: color var(--duration-fast) var(--ease-out);
}
.toggle:hover,
.copy:hover {
  color: var(--color-ink);
  border-color: var(--color-ink-soft);
}
.copy:disabled {
  cursor: not-allowed;
}
.toggle:focus-visible,
.copy:focus-visible {
  outline: 2px solid var(--color-signal);
  outline-offset: 2px;
}
.segment__video {
  width: 100%;
  max-height: 22rem;
  background: var(--color-media-backdrop);
}
/* 本段待办表单：与正文之间一道发光线隔开。 */
.submission {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding-top: var(--space-4);
  border-top: 1px solid var(--color-rule-strong);
}
.submission h3 {
  margin: 0;
  font-size: var(--text-lead);
  font-weight: 500;
}
.field {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  max-width: 22rem;
}
/* 意见输入（#398）：与「换一段」同一条操作带；沿用 .field 的竖排标签，输入框用
   发光线描边而不是实底，与片段落的铭牌语法一致。 */
.feedback {
  max-width: 34rem;
}
.feedback textarea {
  padding: var(--space-2);
  border: 1px solid var(--color-rule-strong);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-ink);
  font: inherit;
  resize: vertical;
}
.feedback textarea:focus-visible {
  outline: 2px solid var(--color-signal);
  outline-offset: 2px;
}
.feedback textarea:disabled {
  opacity: 0.6;
}
.upload {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.submission__actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.file-error {
  margin: 0;
  color: var(--color-error);
}
.muted {
  margin: 0;
  color: var(--color-ink-soft);
}
</style>
