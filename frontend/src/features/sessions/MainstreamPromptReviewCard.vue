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
import { FIRSTFRAME_REVISION_LAYER } from './reviewLayers'
import rootFrameRedoFramesTable from './rootFrameRedoFrames.json'

// 新主干逐镜词终审卡（#407 / ADR 0045）：逐镜词写完并过 POST/SEQUENCE 门
// （确定性项）之后的语义终审——人是语义项的最后一道决定，分数与阻断项
// 都在待办 reason（POST 报告渲染）里先摆明。approve＝交付收尾（新链没有
// 阶段 2）；有阻断项时服务端以 qc_blocked 422 拦下并逐条点名。
// revise＝提意见点名镜号，服务端只重写被点名镜并重挂本卡。
const props = defineProps<{
  sessionId: string
  item: ActionItemOut
  // 逐镜词产物（shots/shot-NN.md）：只认 kind=per_shot_prompt，顺序由父组件按
  // 产物名排好；一张没登记时只显示状态行，卡仍留在（approve/revise 入口不消失）。
  artifacts: ArtifactInfo[]
  // 会话变体与导演台模式（#422 / #452）：由父组件从 ``data.brief`` 传入——卡本身
  // 不另读会话快照。整片根帧词改词入口的可用帧按**路线**判断：导演台的
  // ``variant`` 是服务端固定的 T2VA 占位（ADR 0024），照读它会漏掉 i2v/fl2v 的
  // 根帧词改词提示；base FL2VA/L2VA 则仍按变体判（base I2VA 走逐镜首帧词，无根词）。
  variant?: string
  directorMode?: string
}>()

type RootFrameRedo = 'first' | 'last'

// 提示矩阵的数据源是 `rootFrameRedoFrames.json`，不是这里手抄的字面量（#437 复审）：
// 后端 `brief_parser.root_frame_redo_frames` 的路线矩阵由
// `tests/test_root_frame_prompt_revision_452.py` 跨端 parity 守卫逐项比对，改任一端
// 都会红。导演台 fl2v=首尾两帧、i2v=仅首帧，t2v/r2v 无根帧词；base 仅 FL2VA（双帧）
// 与 L2VA（仅尾帧）有根帧词，I2VA/T2VA 与 ref 没有。
const DIRECTOR_ROOT_FRAMES = rootFrameRedoFramesTable.director as Record<string, RootFrameRedo[]>
const BASE_ROOT_FRAMES = rootFrameRedoFramesTable.base as Record<string, RootFrameRedo[]>

function rootFrameRedoFrames(
  variant: string | undefined,
  directorMode: string | undefined,
): RootFrameRedo[] {
  const mode = (directorMode ?? '').trim().toLowerCase()
  if (mode in DIRECTOR_ROOT_FRAMES) {
    return DIRECTOR_ROOT_FRAMES[mode]
  }
  const normalized = (variant ?? '').trim().toUpperCase()
  return BASE_ROOT_FRAMES[normalized] ?? []
}

const frameRedoHint = computed<string | null>(() => {
  const frames = rootFrameRedoFrames(props.variant, props.directorMode)
  if (frames.length === 2) {
    return (
      '单帧定向重出：意见写「首帧重出：…」或「尾帧重出：…」时只重那一帧、另一帧原文不动；' +
      '同轮只许一帧，双帧都要改请走画面层整包修订。'
    )
  }
  if (frames.length === 1 && frames[0] === 'first') {
    return (
      '单帧定向重出：意见写「首帧重出：…」时只重整片根首帧词（first-frame-prompt.md）、' +
      '不重写逐镜词；本路线没有尾帧根词，同轮只许一帧。'
    )
  }
  if (frames.length === 1 && frames[0] === 'last') {
    return (
      '单帧定向重出：意见写「尾帧重出：…」时只重整片根尾帧词（last-frame-prompt.md）、' +
      '不重写逐镜词；本路线没有首帧根词，同轮只许一帧。'
    )
  }
  return null
})

const emit = defineEmits<{ resolved: [] }>()

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? (error.problem?.detail ?? error.message) : fallback
}

/** 从产物名读镜号（``shots/shot-NN.md``）：只读不拼，拼名仍从 artifactKinds 一处。 */
function shotNumberOf(name: string): number | null {
  const hit = /shot-(\d+)\.md$/.exec(name)
  return hit ? Number.parseInt(hit[1], 10) : null
}

interface ShotView {
  key: string
  label: string
  text: string | null
  error: string | null
}

const shots = ref<ShotView[]>([])
const shotsLoading = ref(false)

async function loadShots(): Promise<void> {
  const artifacts = props.artifacts
  if (!artifacts.length) {
    shots.value = []
    return
  }
  shotsLoading.value = true
  try {
    shots.value = await Promise.all(
      artifacts.map(async (artifact) => {
        const number = shotNumberOf(artifact.name)
        const view: ShotView = {
          key: artifact.artifact_id,
          label: number ? `第 ${number} 镜` : artifact.name,
          text: null,
          error: null,
        }
        try {
          view.text = await getArtifactContent(artifact.artifact_id)
        } catch (error) {
          view.error = errorMessage(error, '逐镜词读取失败。')
        }
        return view
      }),
    )
  } finally {
    shotsLoading.value = false
  }
}

// 返工后产物原地重写、待办换新 id：artifact_id 不变时也要靠 item_id 重新读
// （文件内容已经不是上一轮那一份）。
watch(
  () => [props.item.item_id, props.artifacts.map((a) => a.artifact_id).join(',')] as const,
  () => void loadShots(),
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
  <section class="mainstream-prompt-review-card" data-mainstream-prompt-review>
    <h2>终审逐镜词（语义项由你裁定）</h2>
    <p class="muted">
      逐镜全量描述词已写完并过确定性三门。先看 POST 报告里的阻断项与每镜分数，
      再逐镜核对正文——通过即交付；要改就提意见并点名镜号，系统只重写被点名的镜。
    </p>

    <pre v-if="item.reason" class="qc-report" data-qc-report>{{ item.reason }}</pre>
    <p v-if="shotsLoading" role="status" class="muted">加载中…</p>
    <template v-else-if="shots.length">
      <div v-for="shot in shots" :key="shot.key" class="shot-block">
        <h3>{{ shot.label }}</h3>
        <p v-if="shot.error" class="file-error">{{ shot.error }}</p>
        <MarkdownBlock v-else-if="shot.text !== null" class="prompt-text" :text="shot.text" />
        <p v-else role="status" class="muted">词还没登记。</p>
      </div>
    </template>
    <p v-else role="status" class="muted">逐镜词还没登记，可先点「通过」或提意见让系统补齐。</p>

    <ErrorNotice v-if="actionError" :message="actionError" />

    <div class="decision">
      <Button :disabled="resolving || revising" @click="approve">
        {{ resolving ? '正在提交…' : '通过，交付' }}
      </Button>

      <form class="revision-form" novalidate @submit.prevent="submitRevision">
        <label for="mainstream-prompt-revision-text">修改意见（点名镜号）</label>
        <textarea
          id="mainstream-prompt-revision-text"
          v-model="revisionText"
          name="mainstream-prompt-revision-text"
          rows="3"
          :disabled="revising"
          :aria-invalid="revisionError !== null"
          :aria-describedby="revisionError ? 'mainstream-prompt-revision-error' : undefined"
          placeholder="点名要改的镜，如：第 2 镜结尾还没收完"
        />
        <p v-if="revisionError" id="mainstream-prompt-revision-error" class="field-error">
          {{ revisionError }}
        </p>
        <!-- 两档触发面（#422 / #452）：同一文本框、同一次 revise 提交，后端决议侧按
             classify_frame_redo 分流——写「首帧重出/尾帧重出」走帧节点单帧重出
             （只换那一帧、另一帧逐字不动；#452 起 base FL2VA/L2VA 与导演台
             i2v/fl2v 的整片根帧词都走这条，可用帧按路线分流），写「第 N 镜：…」
             走点名镜返工并失效下游。入口文案必须在提交前把两档的触发事实与级联
             范围分清，用户写错档时服务端文案才能点名是哪一档（同条同点两档会被拒）。 -->
        <p v-if="frameRedoHint" class="muted revision-hint" data-frame-redo-hint>
          {{ frameRedoHint }}
        </p>
        <p class="muted revision-hint" data-shot-rework-hint>
          点名镜返工：意见写「第 N 镜：…」只重被点名的镜，本段之后各段的结论会回「待写词」
          状态（词文本不删），须重新审过才能放行。
        </p>
        <div class="actions">
          <Button type="submit" variant="secondary" :disabled="revising">
            {{ revising ? '正在提交…' : '提交意见并重写被点名镜' }}
          </Button>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
/* 与镜头审卡、段首帧词卡同一语法：tint 整块浮起，底部钠黄基线点名「等你做决定」。 */
.mainstream-prompt-review-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  background: var(--color-plate-raised);
  border-bottom: 1px solid var(--color-signal);
}
.mainstream-prompt-review-card h2 {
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
.shot-block h3 {
  margin: 0 0 var(--space-1);
  font-size: var(--text-lead);
  font-weight: 500;
}
.prompt-text {
  margin: 0;
  padding: var(--space-3);
  border: 1px solid var(--color-rule);
  background: var(--color-plate);
  max-height: 16rem;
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
