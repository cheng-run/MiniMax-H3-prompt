<script setup lang="ts">
import { computed } from 'vue'

import type { ActionItemOut, ArtifactInfo, Asset, JobSummary, SegmentOut } from '@/api/client'

import {
  bridgeFrameName,
  directorFirstFramePromptName,
  directorTailframePromptName,
  segmentInjectionCardName,
} from './artifactKinds'
import SegmentCard from './SegmentCard.vue'

// 「分段」分区（D6 spec §4.2）：规划结果**只读**——不提供编辑、合并/拆分，也没有
// 「确认分段」按钮（Q4）。段进度用「已通过 x / 总数 y」表达，不用百分比（§4.3）。
const props = defineProps<{
  sessionId: string
  // 路线决定段分区的能力（D7 §5.5 / #258；D8 §11 / #265）：ref 与导演台的已通过段
  // 都能「换一段」（前者只换视频、后者级联作废其后），base 不能。
  mode: string
  segments: SegmentOut[]
  assets: Asset[]
  actionItems: ActionItemOut[]
  artifacts: ArtifactInfo[]
  // 导演台的总长落位说明（D8 §6.1 / #262）：目标帧不可达时点名「目标 / 实际 / 差」。
  // 服务端从 director/plan.json 现读派生，base/ref 恒为空表。
  directorNotes?: string[]
  // 导演台生成模式（#386）：i2v 多段重跑只作废本段，段落文案要按模式区分。
  directorMode?: string
  // 会话快照里的 job 列表（#398）：段卡按提交时拿到的 job_id 认领改词 job，失败时
  // 原样显示服务端原因。可选——既有 base/ref 用例与调用方不传它。
  jobs?: JobSummary[]
}>()

const passedCount = computed(
  () => props.segments.filter((segment) => segment.status === 'passed').length,
)

// 当前段＝第一个还没通过的段。高亮刷新完全由快照驱动，不靠本地进度：段通过后
// SSE 失效信号重拉详情，新的段状态让高亮自然右移。
const currentIndex = computed(() => {
  const segment = props.segments.find((entry) => entry.status !== 'passed')
  return segment?.index ?? null
})
const emit = defineEmits<{ refresh: [] }>()

const isRef = computed(() => props.mode === 'ref')
const isDirector = computed(() => props.mode === 'director')
// 「换一段」的能力判据（D8 §11 / #265）：两条新路线都有，但语义不同构——ref 只换
// 本段视频，导演台是级联（第 N..末段作废并删缓存）。base 结构性禁止。
const canResubmit = computed(() => isRef.value || isDirector.value)
// 可选 prop：既有 base/ref 用例不传它；导演台详情总会传（可能为空表）。
const notes = computed(() => props.directorNotes ?? [])

// 待办与段按段号配对：每段最多一个 pending 的 segment_video 待办，表单只挂在对应
// 那一段上；待办属于哪段由服务端给（`segment_index`），前端不按顺序猜。
const pendingItem = computed(
  () =>
    props.actionItems.find((item) => item.kind === 'segment_video' && item.status === 'pending') ??
    null,
)

function itemFor(index: number): ActionItemOut | null {
  return pendingItem.value?.segment_index === index ? pendingItem.value : null
}

// 段级注入卡按「产物在不在」显示（D7 §9）：段循环没跑到该段就没有这份文件，
// 组件不做空卡，也不在快照里另记一份状态。
const artifactsByName = computed(() => new Map(props.artifacts.map((item) => [item.name, item])))

function cardFor(index: number): ArtifactInfo | null {
  return artifactsByName.value.get(segmentInjectionCardName(index)) ?? null
}

// 按需词同样按「产物在不在」显示（D8 §8.3）：没轮到的那一段没有文件，组件不做空卡。
function firstFramePromptFor(index: number): ArtifactInfo | null {
  return artifactsByName.value.get(directorFirstFramePromptName(index)) ?? null
}

function tailframePromptFor(index: number): ArtifactInfo | null {
  return artifactsByName.value.get(directorTailframePromptName(index)) ?? null
}

// 本段起点图（#277）：第 N 段（N ≥ 2）的起点就是第 N−1 段视频剥出的尾帧。产物名的
// 段号是**剥帧段号**，这个「差一位」只在这里折算一次；第 1 段的起点是用户自己交的
// 开场帧，没有这张图。**仅旧会话兼容**（spec #437 / #446）：现行段循环不剥尾帧，
// 桥接帧只在旧 base 长片链的盘面上存在。
function startFrameFor(index: number): ArtifactInfo | null {
  if (index < 2) {
    return null
  }
  return artifactsByName.value.get(bridgeFrameName(index - 1)) ?? null
}
</script>

<template>
  <section class="segments" aria-label="分段">
    <ul v-if="notes.length" class="notes" data-director-notes role="status">
      <li v-for="(note, index) in notes" :key="index">{{ note }}</li>
    </ul>
    <p class="progress" role="status">已通过 {{ passedCount }} / 总数 {{ segments.length }}</p>

    <p v-if="!segments.length" class="muted" role="status">
      规划中：分段还没落盘，完成后这里会逐段列出。
    </p>

    <ol v-else class="segment-list">
      <li
        v-for="segment in segments"
        :key="segment.index"
        class="segment"
        :class="{ 'segment--current': segment.index === currentIndex }"
        :data-segment-index="segment.index"
      >
        <SegmentCard
          :session-id="sessionId"
          :segment="segment"
          :item="itemFor(segment.index)"
          :assets="assets"
          :card-artifact="cardFor(segment.index)"
          :first-frame-prompt-artifact="firstFramePromptFor(segment.index)"
          :tailframe-prompt-artifact="tailframePromptFor(segment.index)"
          :start-frame-artifact="startFrameFor(segment.index)"
          :can-resubmit="canResubmit"
          :is-director="isDirector"
          :is-ref="isRef"
          :director-mode="directorMode ?? ''"
          :jobs="jobs ?? []"
          @refresh="emit('refresh')"
        />
      </li>
    </ol>
  </section>
</template>

<style scoped>
.segments {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
/* 进度一句是这一格的主结论：正文墨色 + 中等字重，不靠字号。 */
.progress {
  margin: 0;
  color: var(--color-ink);
  font-weight: 500;
}
.notes {
  margin: 0;
  padding-left: var(--space-4);
  color: var(--color-ink-soft);
}
/* 段与段之间靠一道 1px 发光线，不套卡片。 */
.segment-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  margin: 0;
  padding: 0;
  list-style: none;
}
.segment {
  padding-top: var(--space-4);
  border-top: 1px solid var(--color-rule);
}
/* 当前段：上缘换成钠黄，点名「就是这一段」。 */
.segment--current {
  border-top-color: var(--color-signal);
}
.muted {
  margin: 0;
  color: var(--color-ink-soft);
}
</style>
