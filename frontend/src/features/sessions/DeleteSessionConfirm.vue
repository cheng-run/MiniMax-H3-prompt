<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'

import { ApiError, deleteSession } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'

// 会话删除的内联确认块（#391 / spec #388）：列表行与详情页**共用同一组件**，
// 形态沿用帧提交卡的既有先例（错误色描边的 role=alertdialog、取消/确认两按钮），
// 不新造浮层模态框。
//
// 请求归本组件发：两处入口的语义完全一致（同端点、同文案、同错误处理），把请求
// 留在父组件会让「409 按问题详情显示」「404 按已达成处理」各写一份、很快漂移。
// 父组件只关心结果：deleted（刷新/跳转）与 cancelled（收起）。
//
// 删除中禁用确认按钮防连点：请求没有幂等键，连点会打两次 DELETE——第二次通常
// 撞 404，虽然按「已达成」处理不会弹错，但没必要。
const props = defineProps<{ sessionId: string }>()

const emit = defineEmits<{ deleted: []; cancelled: [] }>()

const deleting = ref(false)
const error = ref<string | null>(null)
const dialog = ref<HTMLElement | null>(null)

// 打开即把焦点移进对话框：读屏会先播报这块确认，Tab 从「取消」开始；
// 否则焦点还留在背后的删除按钮上，键盘用户要摸一遍列表才走得到这里。
onMounted(() => {
  void nextTick(() => dialog.value?.focus())
})

async function confirmDelete(): Promise<void> {
  if (deleting.value) {
    return
  }
  deleting.value = true
  error.value = null
  try {
    await deleteSession(props.sessionId)
    emit('deleted')
  } catch (err) {
    // 404 = 别处已经删掉了：目标已达成，不弹错，按成功通知父组件刷新/跳转。
    if (err instanceof ApiError && err.status === 404) {
      emit('deleted')
      return
    }
    // 409（会话忙）等错误按问题详情说话，会话原样保留，确认块留在原处可再试。
    error.value =
      err instanceof ApiError ? (err.problem?.detail ?? err.message) : '删除失败，请稍后重试。'
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div
    ref="dialog"
    role="alertdialog"
    aria-label="删除会话确认"
    tabindex="-1"
    class="delete-confirm"
  >
    <p class="delete-confirm__text">
      将删除整个会话目录（含全部产物）。长期素材库副本与导演台段缓存不在此列，会原样保留。
    </p>
    <ErrorNotice v-if="error" :message="error" />
    <div class="delete-confirm__actions">
      <Button variant="secondary" :disabled="deleting" @click="emit('cancelled')">取消</Button>
      <Button :disabled="deleting" @click="confirmDelete">
        {{ deleting ? '正在删除…' : '确认删除' }}
      </Button>
    </div>
  </div>
</template>

<style scoped>
/* 二次确认沿用帧提交卡的语法：错误色描一道线，仍是线不是色块。
   flex-wrap 让窄屏下两个按钮先折行，不把文字挤出容器。 */
.delete-confirm {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--color-error);
  /* 对话框容器只作焦点落点，不画浏览器默认的焦点框（内容本身已有错误色描边）。 */
  outline: none;
}
.delete-confirm__text {
  margin: 0;
  color: var(--color-ink);
  font-size: var(--text-body);
  /* 会话标识与路径都可能很长：任意断行，窄屏不横向溢出。 */
  overflow-wrap: anywhere;
}
.delete-confirm__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}
</style>
