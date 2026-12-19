<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import {
  ApiError,
  getArtifactContent,
  resolveActionItem,
  type ActionItemOut,
  type ArtifactInfo,
} from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'
import MarkdownBlock from '@/components/ui/MarkdownBlock.vue'

import { newIdempotencyKey } from './keys'
import { FIRSTFRAME_REVISION_LAYER, TAILFRAME_REVISION_LAYER } from './reviewLayers'

// 导演台逐段帧词审批卡的共享实现（#386 段首帧词 / #452 段尾帧词；#437 复审抽共享）：
// 两张卡只有「审首帧还是尾帧」的文案与数据属性不同，行为完全一致——通过只是
// 「词对了」并挂出下游待办，不调模型；要改就提一条**画面级**意见，服务端只把本段
// 重出一遍（`layer` 只收内部档名 `frame`）。整份复制时两边各修各的，一处补了竞态
// 或载荷字段另一处继续漏；差异集中到下面的变体表，薄壳只保留语义名。
type FrameWordKind = 'firstframe' | 'tailframe'

interface FrameWordVariant {
  sectionClass: string
  sectionAttr: string
  reasonAttr: string
  headingSuffix: string
  description: string
  readError: string
  emptyHint: string
  placeholder: string
  layer: string
}

const VARIANTS: Record<FrameWordKind, FrameWordVariant> = {
  firstframe: {
    sectionClass: 'firstframe-review-card',
    sectionAttr: 'data-director-firstframe-review',
    reasonAttr: 'data-firstframe-reason',
    headingSuffix: '段首帧词',
    description:
      '这一段是硬切段，生成视频前需要一张自己的起点图。先确认本段首帧生图词——通过后会挂出段图待办；' +
      '要改就提一条画面级意见，系统只重出本段。',
    readError: '段首帧词读取失败。',
    emptyHint: '词文件还没登记，可先点「通过」或提意见让系统补齐。',
    placeholder: '一轮提一条：说清这一段的首帧画面要改什么',
    layer: FIRSTFRAME_REVISION_LAYER,
  },
  tailframe: {
    sectionClass: 'tailframe-review-card',
    sectionAttr: 'data-director-tailframe-review',
    reasonAttr: 'data-tailframe-reason',
    headingSuffix: '段尾帧词',
    description:
      '有尾帧槽的段，交本段视频前需要先确认本段尾帧生图词——通过后会挂出本段视频待办；' +
      '要改就提一条画面级意见，系统只重出本段。',
    readError: '段尾帧词读取失败。',
    emptyHint: '尾帧词文件还没登记，可先点「通过」或提意见让系统补齐。',
    placeholder: '一轮提一条：说清这一段的尾帧画面要改什么',
    layer: TAILFRAME_REVISION_LAYER,
  },
}

const props = defineProps<{
  kind: FrameWordKind
  sessionId: string
  item: ActionItemOut
  // 本段词文件（`director/firstframe-NN.md` 或 `director/tailframe-NN.md`）：还没登记时
  // 不渲染正文，但卡本身仍在——否则 approve 入口会随产物清单一起消失。
  artifact: ArtifactInfo | null
}>()

const emit = defineEmits<{ resolved: [] }>()

const variant = computed(() => VARIANTS[props.kind])
const sectionAttrs = computed(() => ({ [variant.value.sectionAttr]: '' }))
const reasonAttrs = computed(() => ({ [variant.value.reasonAttr]: '' }))
const textId = computed(() => `${props.kind}-revision-text`)
const errorId = computed(() => `${props.kind}-revision-error`)

function segmentLabel(): string {
  return props.item.segment_index ? `第 ${props.item.segment_index} 段` : '本段'
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? (error.problem?.detail ?? error.message) : fallback
}

const promptText = ref<string | null>(null)
const promptError = ref<string | null>(null)
const promptLoading = ref(false)

async function loadPrompt(): Promise<void> {
  const artifact = props.artifact
  if (!artifact) {
    promptText.value = null
    promptError.value = null
    return
  }
  promptLoading.value = true
  promptError.value = null
  try {
    promptText.value = await getArtifactContent(artifact.artifact_id)
  } catch (error) {
    promptError.value = errorMessage(error, variant.value.readError)
  } finally {
    promptLoading.value = false
  }
}

// 重出之后产物 id 与待办 id 都会变（词文件原地重写 + 新审批项），两者都是
// 「内容可能变了」的信号。
watch(
  () => [props.artifact?.artifact_id ?? '', props.item.item_id] as const,
  () => void loadPrompt(),
  { immediate: true },
)

const resolving = ref(false)
const actionError = ref<string | null>(null)

async function approve(): Promise<void> {
  if (resolving.value) {
    return
  }
  resolving.value = true
  actionError.value = null
  try {
    // 「通过」就是通过：不带 revisions（服务端也会拒）。
    await resolveActionItem(
      props.sessionId,
      props.item.item_id,
      { decision: 'approve' },
      newIdempotencyKey(),
    )
    emit('resolved')
  } catch (error) {
    actionError.value = errorMessage(error, '提交失败，请稍后重试。')
  } finally {
    resolving.value = false
  }
}

const revisionText = ref('')
const revisionError = ref<string | null>(null)
const revising = ref(false)

async function submitRevision(): Promise<void> {
  if (revising.value) {
    return
  }
  actionError.value = null
  const text = revisionText.value.trim()
  revisionError.value = text ? null : '修订内容不能为空。'
  if (!text) {
    return
  }
  revising.value = true
  try {
    await resolveActionItem(
      props.sessionId,
      props.item.item_id,
      { decision: 'revise', revisions: [{ layer: variant.value.layer, text }] },
      newIdempotencyKey(),
    )
    revisionText.value = ''
    emit('resolved')
  } catch (error) {
    actionError.value = errorMessage(error, '提交失败，请稍后重试。')
  } finally {
    revising.value = false
  }
}
</script>

<template>
  <section :class="['frame-word-review-card', variant.sectionClass]" v-bind="sectionAttrs">
    <h2>{{ segmentLabel() }}的{{ variant.headingSuffix }}</h2>
    <p class="muted">{{ variant.description }}</p>

    <p v-if="item.reason" class="muted" v-bind="reasonAttrs">{{ item.reason }}</p>
    <p v-if="promptLoading" role="status" class="muted">加载中…</p>
    <p v-else-if="promptError" class="file-error">{{ promptError }}</p>
    <MarkdownBlock v-else-if="promptText !== null" class="prompt-text" :text="promptText" />
    <p v-else role="status" class="muted">{{ variant.emptyHint }}</p>

    <ErrorNotice v-if="actionError" :message="actionError" />

    <div class="decision">
      <Button :disabled="resolving || revising" @click="approve">
        {{ resolving ? '正在提交…' : '通过' }}
      </Button>

      <form class="revision-form" novalidate @submit.prevent="submitRevision">
        <label :for="textId">修改意见（只改画面）</label>
        <textarea
          :id="textId"
          v-model="revisionText"
          :name="textId"
          rows="3"
          :disabled="revising"
          :aria-invalid="revisionError !== null"
          :aria-describedby="revisionError ? errorId : undefined"
          :placeholder="variant.placeholder"
        />
        <p v-if="revisionError" :id="errorId" class="field-error">
          {{ revisionError }}
        </p>
        <div class="actions">
          <Button type="submit" variant="secondary" :disabled="revising">
            {{ revising ? '正在提交…' : '提交意见并重出本段' }}
          </Button>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
/* 段首/段尾帧词审批卡：与开场首帧、段图卡同一语法——整块 tint 浮起，底部一条全宽
   钠黄基线点名「这一件在等你」，方角、不进白卡。 */
.frame-word-review-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate-raised);
  border-bottom: 1px solid var(--color-signal);
}
.frame-word-review-card h2 {
  margin: 0;
  font-size: var(--text-lead);
  font-weight: 500;
}
.prompt-text {
  margin: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
  background: var(--color-plate);
  max-height: 20rem;
  overflow-y: auto;
}
.decision {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-rule);
}
.decision > .btn {
  align-self: flex-start;
}
.revision-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  max-width: 32rem;
}
.actions {
  display: flex;
  justify-content: flex-end;
}
.field-error,
.file-error {
  margin: 0;
  color: var(--color-error);
}
.muted {
  margin: 0;
  color: var(--color-ink-soft);
}
</style>
