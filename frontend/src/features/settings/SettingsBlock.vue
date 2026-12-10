<script setup lang="ts">
import { ref } from 'vue'

import {
  ApiError,
  listSettings,
  saveSetting,
  type RollbackItem,
  type SettingsFile,
} from '@/api/client'
import Button from '@/components/ui/Button.vue'
import ErrorNotice from '@/components/ui/ErrorNotice.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'

import { fileBaseName, rollbackActionLabel, settingsMeta } from './settingsMeta'

// 一份设置的原文编辑块（#392 / spec #388）：四块各是一个实例，草稿、保存中、错误、
// 冲突状态全部住在实例里——这正是「四块独立保存、互不干扰」的实现口径。
// 不把草稿提升到页面级，是因为页面级草稿会让「离开再回来丢弃未保存修改」需要额外
// 的清空逻辑，且一块的失败会污染另一块的渲染。
const props = defineProps<{ file: SettingsFile }>()

const name = props.file.name
const meta = settingsMeta(name)
const fileName = fileBaseName(props.file.path)

// 保存成功与 409 重载都会改写路径/存在状态/版本/正文，因此拷贝成组件内状态；
// 直接改 prop 会向父组件反向写，违反单向数据流。
const path = ref(props.file.path)
const exists = ref(props.file.exists)
const version = ref(props.file.version)
const draft = ref(props.file.content)

const saving = ref(false)
// 重载与保存分开记：两者都禁用按钮，但按钮文案必须各说各话——重载时显示「正在保存…」
// 会让用户以为自己的草稿被写了出去。
const reloading = ref(false)
const error = ref<string | null>(null)
// 冲突按钮只在 409 后出现：422/507 重载磁盘内容并不能让保存成功，摆出来只会误导。
const conflict = ref(false)
// 成功提示带版本号（#388 US32）：用户要核对的不只是「写到哪个文件」，还有「写成了
// 哪一版」——版本就是下一次保存要带的乐观锁凭据，显示出来才能解释后来的 409。
const saved = ref<{ path: string; version: string; rollbacks: RollbackItem[] } | null>(null)

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.problem?.detail ?? err.message
  }
  return '保存失败，请稍后重试。'
}

async function save(): Promise<void> {
  if (saving.value || reloading.value) {
    return
  }
  saving.value = true
  error.value = null
  conflict.value = false
  saved.value = null
  try {
    const result = await saveSetting(name, draft.value, version.value)
    // 以服务端回传的**最终落盘文本**为准刷新编辑区：排除字段回滚发生在这里，
    // 继续显示草稿会让用户以为改值真的写进去了（#392 AC 的回滚点名同源）。
    version.value = result.version
    path.value = result.path
    exists.value = true
    draft.value = result.content
    saved.value = {
      path: result.path,
      version: result.version,
      rollbacks: result.rollbacks ?? [],
    }
  } catch (err) {
    error.value = errorMessage(err)
    conflict.value = err instanceof ApiError && err.status === 409
  } finally {
    saving.value = false
  }
}

// 409 的出口：丢弃本块草稿，重读全部四份并只替换本块——只重拉本块是因为契约只有
// 一个整体读取端点；其余块的草稿是它们的本地状态，不能被这次重载顺手清掉。
async function reload(): Promise<void> {
  if (saving.value || reloading.value) {
    return
  }
  reloading.value = true
  error.value = null
  conflict.value = false
  try {
    const latest = (await listSettings()).files.find((item) => item.name === name)
    if (latest === undefined) {
      error.value = '服务端没有返回这份配置文件，请刷新页面后重试。'
      return
    }
    path.value = latest.path
    exists.value = latest.exists
    version.value = latest.version
    draft.value = latest.content
    saved.value = null
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    reloading.value = false
  }
}
</script>

<template>
  <section class="settings-block">
    <header class="settings-block__head">
      <h2>{{ meta.label }}</h2>
      <StatusBadge :tone="exists ? 'ok' : 'attention'" :label="exists ? '已存在' : '不存在'" />
    </header>

    <p class="settings-block__path">
      <span class="settings-block__file">{{ fileName }}</span>
      <code>{{ path }}</code>
    </p>

    <p v-if="!exists" class="settings-block__new">
      将新建此文件：保存后会按上面的绝对路径创建，仍走同一套校验。
    </p>

    <ul v-if="meta.agent" class="settings-block__tips">
      <li>主模型配置改完须<strong>重启程序后生效</strong>，当前运行中的进程不会热加载。</li>
      <li>
        存在<strong>环境变量覆盖层</strong>：设了对应环境变量时，文件里的值实际不生效
        （进程以环境变量为准）。
      </li>
      <li>
        三个路径字段（会话根、输出路径、阶段目录）保存时<strong>以原值为准</strong>：
        改动会被回滚，并在保存结果里点名。
      </li>
    </ul>
    <p v-else class="settings-block__tips settings-block__tips--plain">
      这块配置保存即生效，无需重启程序。
    </p>

    <textarea
      v-model="draft"
      class="settings-block__editor"
      :aria-label="`${meta.label}原文`"
      rows="14"
      spellcheck="false"
    ></textarea>

    <ErrorNotice v-if="error" :message="error" />

    <div class="settings-block__actions">
      <Button :disabled="saving || reloading" @click="save">
        {{ saving ? '正在保存…' : '保存' }}
      </Button>
      <Button v-if="conflict" variant="secondary" :disabled="saving || reloading" @click="reload">
        {{ reloading ? '正在重新加载…' : '重新加载磁盘内容' }}
      </Button>
    </div>

    <template v-if="saved">
      <p role="status" class="settings-block__saved">
        已保存到 <code>{{ saved.path }}</code
        >，版本 <code>{{ saved.version }}</code
        ><span v-if="meta.agent">，需重启程序后生效</span>。
      </p>
      <div v-if="saved.rollbacks.length > 0" class="settings-block__rollbacks">
        <p>以下字段已回滚：</p>
        <ul>
          <li v-for="item in saved.rollbacks" :key="`${item.field}-${item.action}`">
            <code>{{ item.field }}</code> —— {{ rollbackActionLabel(item.action) }}
          </li>
        </ul>
      </div>
    </template>
  </section>
</template>

<style scoped>
/* 四块纵向堆叠，靠 1px 线分隔而不是卡片：沿用「表面一律平、层次靠线」的语法。 */
.settings-block {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding-top: var(--space-4);
  border-top: 1px solid var(--color-rule);
}
.settings-block__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
}
.settings-block__head h2 {
  font-size: var(--text-lead);
  font-weight: 500;
}
/* 文件名与绝对路径同一行：先给短名让人认得出，再给全路径核对落点。 */
.settings-block__path {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-2) var(--space-3);
}
.settings-block__file {
  font-family: var(--font-data);
  color: var(--color-ink);
}
.settings-block__path code {
  font-family: var(--font-data);
  font-size: var(--text-micro);
  color: var(--color-ink-soft);
  /* 长路径在窄屏下任意断行，不把页面撑出横向滚动。 */
  overflow-wrap: anywhere;
}
.settings-block__new {
  font-size: var(--text-micro);
  color: var(--color-signal);
}
.settings-block__tips {
  margin: 0;
  padding-left: var(--space-4);
  font-size: var(--text-micro);
  color: var(--color-ink-soft);
  line-height: 1.9;
}
.settings-block__tips--plain {
  padding-left: 0;
  list-style: none;
}
.settings-block__tips strong {
  color: var(--color-ink);
  font-weight: 500;
}
/* 原文编辑区用等宽字：缩进与键值对齐本身就是 YAML 的语法信息。 */
.settings-block__editor {
  width: 100%;
  min-height: 240px;
  padding: var(--space-3);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  line-height: 1.6;
  resize: vertical;
  tab-size: 2;
}
.settings-block__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.settings-block__saved {
  font-size: var(--text-micro);
  color: var(--color-ink);
  overflow-wrap: anywhere;
}
.settings-block__saved code {
  font-family: var(--font-data);
}
.settings-block__rollbacks {
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-rule-strong);
  border-radius: var(--radius-sm);
  font-size: var(--text-micro);
  color: var(--color-ink-soft);
}
.settings-block__rollbacks ul {
  margin: var(--space-1) 0 0;
  padding-left: var(--space-4);
}
.settings-block__rollbacks code {
  font-family: var(--font-data);
  color: var(--color-ink);
}
</style>
