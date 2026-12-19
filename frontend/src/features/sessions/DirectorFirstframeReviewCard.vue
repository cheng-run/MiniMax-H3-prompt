<script setup lang="ts">
import type { ActionItemOut, ArtifactInfo } from '@/api/client'

import DirectorFrameWordReviewCard from './DirectorFrameWordReviewCard.vue'

// i2v 多段的段首帧词审批卡（#386 / ADR 0043）的语义薄壳：卡片行为与尾帧词卡共用
// `DirectorFrameWordReviewCard`（#437 复审抽共享），这里只保留调用方沿用的文件名；
// 第 2..N 段的词一次挂出，逐段可审。
defineProps<{
  sessionId: string
  item: ActionItemOut
  artifact: ArtifactInfo | null
}>()

const emit = defineEmits<{ resolved: [] }>()
</script>

<template>
  <DirectorFrameWordReviewCard
    kind="firstframe"
    :session-id="sessionId"
    :item="item"
    :artifact="artifact"
    @resolved="emit('resolved')"
  />
</template>
