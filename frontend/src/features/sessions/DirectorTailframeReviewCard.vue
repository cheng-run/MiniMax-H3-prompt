<script setup lang="ts">
import type { ActionItemOut, ArtifactInfo } from '@/api/client'

import DirectorFrameWordReviewCard from './DirectorFrameWordReviewCard.vue'

// 导演台 fl2v 的段尾帧词审批卡（#452 / #430）的语义薄壳：卡片行为与段首帧词卡共用
// `DirectorFrameWordReviewCard`（#437 复审抽共享），这里只保留调用方沿用的文件名；
// 有尾帧槽的段交视频前逐段可审。
defineProps<{
  sessionId: string
  item: ActionItemOut
  artifact: ArtifactInfo | null
}>()

const emit = defineEmits<{ resolved: [] }>()
</script>

<template>
  <DirectorFrameWordReviewCard
    kind="tailframe"
    :session-id="sessionId"
    :item="item"
    :artifact="artifact"
    @resolved="emit('resolved')"
  />
</template>
