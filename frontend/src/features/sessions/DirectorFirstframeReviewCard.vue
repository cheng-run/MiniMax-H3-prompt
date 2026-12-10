<script setup lang="ts">
import { ref, watch } from 'vue'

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
import { FIRSTFRAME_REVISION_LAYER } from './reviewLayers'

// i2v 多段的段首帧词审批卡（#386 / ADR 0043）：第 2..N 段的词一次挂出，逐段可审。
// 通过只是「词对了」——随后挂出本段的段图待办，不调模型；要改就提一条**画面级**
// 意见，服务端只把本段重出一遍（`layer` 只收内部档名 `frame`，见
// `director.firstframe.FIRSTFRAME_REVISION_LAYER`），不会牵动别的段。
const props = defineProps<{
  sessionId: string
  item: ActionItemOut
  // 本段词文件（`director/firstframe-NN.md`）：还没登记时不渲染正文，但卡本身仍在
  // ——否则 approve 入口会随产物清单一起消失。
  artifact: ArtifactInfo | null
}>()

const emit = defineEmits<{ resolved: [] }>()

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
    promptError.value = errorMessage(error, '段首帧词读取失败。')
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
      { decision: 'revise', revisions: [{ layer: FIRSTFRAME_REVISION_LAYER, text }] },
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
  <section class="firstframe-review-card" data-director-firstframe-review>
    <h2>{{ segmentLabel() }}的段首帧词</h2>
    <p class="muted">
      这一段是硬切段，生成视频前需要一张自己的起点图。先确认本段首帧生图词——通过后会挂出段图待办；
      要改就提一条画面级意见，系统只重出本段。
    </p>

    <p v-if="item.reason" class="muted" data-firstframe-reason>{{ item.reason }}</p>
    <p v-if="promptLoading" role="status" class="muted">加载中…</p>
    <p v-else-if="promptError" class="file-error">{{ promptError }}</p>
    <MarkdownBlock v-else-if="promptText !== null" class="prompt-text" :text="promptText" />
    <p v-else role="status" class="muted">词文件还没登记，可先点「通过」或提意见让系统补齐。</p>

    <ErrorNotice v-if="actionError" :message="actionError" />

    <div class="decision">
      <Button :disabled="resolving || revising" @click="approve">
        {{ resolving ? '正在提交…' : '通过' }}
      </Button>

      <form class="revision-form" novalidate @submit.prevent="submitRevision">
        <label for="firstframe-revision-text">修改意见（只改画面）</label>
        <textarea
          id="firstframe-revision-text"
          v-model="revisionText"
          name="firstframe-revision-text"
          rows="3"
          :disabled="revising"
          :aria-invalid="revisionError !== null"
          :aria-describedby="revisionError ? 'firstframe-revision-error' : undefined"
          placeholder="一轮提一条：说清这一段的首帧画面要改什么"
        />
        <p v-if="revisionError" id="firstframe-revision-error" class="field-error">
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
/* 段首帧词审批卡：与开场首帧、段图卡同一语法——整块 tint 浮起，底部一条全宽钠黄
   基线点名「这一件在等你」，方角、不进白卡。 */
.firstframe-review-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate-raised);
  border-bottom: 1px solid var(--color-signal);
}
.firstframe-review-card h2 {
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
