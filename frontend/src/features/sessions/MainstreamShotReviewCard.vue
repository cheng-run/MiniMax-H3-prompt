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

// 新主干镜头表审卡（#407 / ADR 0045）：镜头表定版、逐镜写词之前的人工停顿。
// 卡上先放 PRE 门报告（待办 reason：阻断项与镜头表风险列，含脸部风险只标
// 不拦），再放镜头表正文。approve＝规划认可，续段写词；有阻断项时服务端
// 以 qc_blocked 422 拦下——这里原样把 detail 摆出来，不吞成「提交失败」。
// revise＝提意见点名要改的镜（如「第 2 镜：…」），服务端只重写被点名镜的镜头表
// 条目并重算 PRE 门，仍停在这张卡（#450）——逐镜词与终审卡只在通过后才出现，
// 文案必须按这个真实语义写，否则用户以为提交意见就等于写好词并跳终审。
const props = defineProps<{
  sessionId: string
  item: ActionItemOut
  // 镜头表产物（shot-table.md）：还没登记时不渲染正文，但卡仍留在——
  // 否则 approve 入口会随产物清单一起消失（与段首帧词卡同一纪律）。
  artifact: ArtifactInfo | null
}>()

const emit = defineEmits<{ resolved: [] }>()

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? (error.problem?.detail ?? error.message) : fallback
}

const tableText = ref<string | null>(null)
const tableError = ref<string | null>(null)
const tableLoading = ref(false)

async function loadTable(): Promise<void> {
  const artifact = props.artifact
  if (!artifact) {
    tableText.value = null
    tableError.value = null
    return
  }
  tableLoading.value = true
  tableError.value = null
  try {
    tableText.value = await getArtifactContent(artifact.artifact_id)
  } catch (error) {
    tableError.value = errorMessage(error, '镜头表读取失败。')
  } finally {
    tableLoading.value = false
  }
}

// 续段重挂卡后待办 id 与产物 id 都可能变（镜头表原地重写 + 新待办），
// 两者都是「内容可能变了」的信号。
watch(
  () => [props.artifact?.artifact_id ?? '', props.item.item_id] as const,
  () => void loadTable(),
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
  <section class="mainstream-shot-review-card" data-mainstream-shot-review>
    <h2>审查镜头表（逐镜写词前）</h2>
    <p class="muted" data-shot-review-copy>
      镜头表已定版、先审规划再写词。通过后系统才开始逐镜写全量描述词；要改就提意见并点名镜号（如「第
      2 镜：…」），系统只重写被点名镜的镜头表条目并重算预检，仍停在这张卡，直到你通过。
    </p>

    <pre v-if="item.reason" class="qc-report" data-qc-report>{{ item.reason }}</pre>
    <p v-if="tableLoading" role="status" class="muted">加载中…</p>
    <p v-else-if="tableError" class="file-error">{{ tableError }}</p>
    <MarkdownBlock v-else-if="tableText !== null" class="table-text" :text="tableText" />
    <p v-else role="status" class="muted">镜头表还没登记，可先点「通过」或提意见让系统补齐。</p>

    <ErrorNotice v-if="actionError" :message="actionError" />

    <div class="decision">
      <Button :disabled="resolving || revising" @click="approve">
        {{ resolving ? '正在提交…' : '通过，开始逐镜写词' }}
      </Button>

      <form class="revision-form" novalidate @submit.prevent="submitRevision">
        <label for="mainstream-shot-revision-text">修改意见（点名镜号，改镜头表条目）</label>
        <textarea
          id="mainstream-shot-revision-text"
          v-model="revisionText"
          name="mainstream-shot-revision-text"
          rows="3"
          :disabled="revising"
          :aria-invalid="revisionError !== null"
          :aria-describedby="revisionError ? 'mainstream-shot-revision-error' : undefined"
          placeholder="点名要改的镜及改法，如：第 2 镜镜头太远，推近一点"
        />
        <p v-if="revisionError" id="mainstream-shot-revision-error" class="field-error">
          {{ revisionError }}
        </p>
        <div class="actions">
          <Button type="submit" variant="secondary" :disabled="revising">
            {{ revising ? '正在提交…' : '提交意见并重写镜头表条目' }}
          </Button>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
/* 与段首帧词审批卡同一语法：tint 整块浮起，底部钠黄基线点名「这一件在等你」。 */
.mainstream-shot-review-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate-raised);
  border-bottom: 1px solid var(--color-signal);
}
.mainstream-shot-review-card h2 {
  margin: 0;
  font-size: var(--text-lead);
  font-weight: 500;
}
.qc-report {
  margin: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
  background: var(--color-plate);
  font: inherit;
  white-space: pre-wrap;
  max-height: 16rem;
  overflow-y: auto;
}
.table-text {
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
