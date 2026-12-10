<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { ApiError, listSettings, type SettingsFile } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'
import LoadingState from '@/components/ui/LoadingState.vue'

import SettingsBlock from './SettingsBlock.vue'

// 设置页（#392 / spec #388）：四份非密钥配置的原文编辑，四块纵向堆叠、不做页签。
//
// 草稿**不跨页保留**：拉取结果与草稿都住在本次挂载的组件里，离开页面即卸载，
// 回来重新 onMounted 拉盘——这是「离开再回来为磁盘原文」最省事的实现，也避免了
// 页面级缓存把外部编辑器刚改过的内容藏起来（版本冲突保护兜的是同一类问题）。
const files = ref<SettingsFile[]>([])
const loading = ref(true)
const error = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    files.value = (await listSettings()).files
  } catch (err) {
    error.value =
      err instanceof ApiError ? (err.problem?.detail ?? err.message) : '加载失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <section class="settings">
    <h1>设置</h1>
    <p class="settings__note">
      这里以原文方式编辑四份非密钥配置；保存前会走与程序启动相同的校验。密钥值不会出现在本页，
      缺失的变量名在概览页提示。
    </p>

    <LoadingState v-if="loading" />

    <ErrorNotice v-else-if="error" :message="error">
      <Button @click="load()">重试</Button>
    </ErrorNotice>

    <div v-else class="settings__blocks">
      <SettingsBlock v-for="file in files" :key="file.name" :file="file" />
    </div>
  </section>
</template>

<style scoped>
.settings {
  max-width: 900px;
}
.settings h1 {
  font-size: var(--text-display);
  font-weight: 500;
  letter-spacing: var(--track-tight);
}
.settings__note {
  margin-top: var(--space-2);
  font-size: var(--text-micro);
  color: var(--color-ink-soft);
}
.settings__blocks {
  display: flex;
  flex-direction: column;
  gap: var(--space-5);
  margin-top: var(--space-5);
}
</style>
