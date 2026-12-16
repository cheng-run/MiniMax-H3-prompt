<script setup lang="ts">
import { computed } from 'vue'

import {
  formatElapsed,
  nodeHeadline,
  progressPercent,
  type NodeStep,
  type NodeStepState,
  type ProgressStep,
  type ProgressView,
} from './progress'

// 详情页顶部的步骤带（#272）：只负责把纯函数算好的步骤铺成一条刻度线，不做状态推导。
// 未知节点名已经在 progress/status 里回退成原名，这里不再兜底。
//
// 逐节点区（#417）与两个真按钮同住这一层：失败格给「从此节点重试」（回调父层
// POST /jobs 带 retry_from）、等待检查点格给「查看并裁定后放行」（回调父层切到
// 审查分区走既有 resolve 卡）。按钮只在对应六态格上出现，不凭空渲染——没有
// 失败/检查点格就没有按钮，禁��按钮与落点脱节。
const props = defineProps<{
  view: ProgressView
  onRetryFrom?: (node: string) => void
  onReviewCheckpoint?: () => void
}>()

// 当前节点跑完（done）后只剩「上一步」：这一行不能因此整行消失，否则刷新后
// 服务端补发的那条 done 就什么都看不到了（#272）。失败/等待检查点/已跳过按六态
// 各自前缀照实说（#416）——一律叫「当前」会把「卡在等人裁定」说成「还在跑」。
const summary = computed(() => {
  const parts: string[] = []
  if (props.view.nodeLabel) {
    let current = nodeHeadline(props.view.nodeState, props.view.nodeLabel)
    if (props.view.elapsedMs !== null) {
      current += ` · 已耗时 ${formatElapsed(props.view.elapsedMs)}`
    }
    parts.push(current)
  }
  if (props.view.previousLabel) {
    parts.push(`上一步：${props.view.previousLabel}`)
  }
  return parts.join(' · ')
})

// 每格的读屏标签（2026-11-21 layout）：视觉上 done 是一根中灰短线、current 是双线
// 钠黄，读屏只听到一串光秃秃的步骤名，无从知道自己在第几步、哪一步是当前的。
const STATE_TEXT: Record<ProgressStep['state'], string> = {
  done: '已完成',
  current: '进行中',
  pending: '未开始',
  // 恒列但跳过的格子（#427 开场帧对 t2v）：读屏要能分清「已跳过」和「未开始」，
  // 两者视觉都是灰的（见样式），文字是唯一区分口。
  skipped: '已跳过',
}
function stepLabelText(step: ProgressStep, index: number): string {
  const position = `第 ${index + 1} 步（共 ${props.view.steps.length} 步）`
  const detail = step.detail ? `，${step.detail}` : ''
  return `${position} ${step.label}${detail}，${STATE_TEXT[step.state]}`
}

// 进度概览一句：不靠读屏用户逐个听刻度才知道整体走到哪。
const position = computed(() => {
  const total = props.view.steps.length
  const index = props.view.steps.findIndex((step) => step.state === 'current')
  if (index >= 0) {
    return `第 ${index + 1} / ${total} 步：${props.view.steps[index]!.label}`
  }
  const done = props.view.steps.filter((step) => step.state === 'done').length
  return done === total && total > 0 ? `全部 ${total} 步已完成` : `${done} / ${total} 步已完成`
})

// 位置与「当前/上一步」合成一行（2026-11-21 layout）：420 宽下两块 13px 灰字各占
// 一行读起来很碎，它们说的本来就是同一件事——走到哪了。合并后只有一个 live region，
// 读屏也不会被两段同时更新的文字打断两次。
const line = computed(() => [position.value, summary.value].filter(Boolean).join(' · '))

// 逐节点六态（#417）：格子由纯函数按节点清单与快照现推；百分比只读快照分母，
// 前端不自算链长。没有进度信号（清单未加载 / 快照为空）时整区不渲染。
const NODE_STATE_TEXT: Record<NodeStepState, string> = {
  started: '进行中',
  done: '已完成',
  skipped: '已跳过',
  waiting_checkpoint: '等待检查点',
  failed: '失败',
  pending: '未开始',
}
const nodeSteps = computed<NodeStep[]>(() => props.view.nodeSteps ?? [])
const hasNodeSteps = computed(() => nodeSteps.value.length > 0)
const nodePercent = computed(() =>
  progressPercent(props.view.nodeDoneCount ?? 0, props.view.nodeTotal ?? 0),
)
function nodeStepText(step: NodeStep): string {
  const childNote = step.children.length
    ? `，含 ${step.children.length} 个子项：${step.children
        .map((child) => `${child.label}（${NODE_STATE_TEXT[child.state]}）`)
        .join('、')}`
    : ''
  // 素材整档件数（#423）：读屏句与可见角标同一份数据，别让两个入口各算一遍。
  const assetNote = step.assetProgress?.total
    ? `，第 ${Math.min(step.assetProgress.passed + 1, step.assetProgress.total)} 件／共 ${step.assetProgress.total} 件`
    : ''
  return `${step.label}${childNote}${assetNote}，${NODE_STATE_TEXT[step.state]}`
}
function retryFromNode(code: string): void {
  props.onRetryFrom?.(code)
}
function reviewCheckpoint(): void {
  props.onReviewCheckpoint?.()
}

// 横向滚动的提示只在步骤真的多到要滚时才画（>7 步）：少步骤时那条渐隐是纯噪声，
// 还会把最后一格的标签压暗。
const scrollable = computed(() => props.view.steps.length > 7)
</script>

<template>
  <nav class="band" aria-label="步骤带">
    <!-- 滚动区：步骤多到放不下时横向滚；基线放在内层「轨道」里，随内容一起滚。 -->
    <div class="band__frames">
      <div class="track">
        <!-- 贯穿的 1px 基线：纯装饰，读屏不该读到它。 -->
        <span class="baseline" aria-hidden="true"></span>
        <ol class="steps" aria-label="步骤进度">
          <li
            v-for="(step, index) in view.steps"
            :key="step.key"
            :data-step="step.key"
            :data-state="step.state"
            class="step"
            :class="`step--${step.state}`"
            :aria-current="step.state === 'current' ? 'step' : undefined"
          >
            <!-- 读屏读这一句（位置 + 状态），可见的刻度与标签只是它的视觉缩写。 -->
            <span class="sr-only">{{ stepLabelText(step, index) }}</span>
            <!-- 当前步的三角指示器：占位常驻，只切可见性——否则标签会随状态左右跳一格。 -->
            <span class="tri" aria-hidden="true"></span>
            <!-- 刻度线：挂在基线上的那一段。 -->
            <span class="tick" aria-hidden="true"></span>
            <span class="step-label" aria-hidden="true">{{ step.label }}</span>
            <span v-if="step.detail" class="step-detail" aria-hidden="true">{{ step.detail }}</span>
          </li>
        </ol>
      </div>
      <!-- 右缘渐隐：步骤多到要横向滚动时，让人看得出右边还有内容。 -->
      <span v-if="scrollable" class="scroll-hint" aria-hidden="true"></span>
    </div>
    <p class="current" role="status">{{ line }}</p>
    <!-- 逐节点六态（#417）：按节点清单渲染全部格子，未开始的也留格子（不消失）；
         失败格给「从此节点重试」、等待检查点格给「查看并裁定后放行」，都接真实
         后端入口（父层回调），不渲染点不动的假按钮。 -->
    <div v-if="hasNodeSteps" class="nodes" data-testid="node-steps">
      <p class="nodes__meta">
        节点进度 {{ view.nodeDoneCount ?? 0 }}/{{ view.nodeTotal ?? 0 }} · {{ nodePercent }}%
      </p>
      <ol class="nodes__list" aria-label="节点进度">
        <li
          v-for="node in nodeSteps"
          :key="node.code"
          class="node"
          :data-node="node.code"
          :data-state="node.state"
          :aria-label="nodeStepText(node)"
        >
          <span class="node__label">{{ node.label }}</span>
          <span class="node__state">{{ NODE_STATE_TEXT[node.state] }}</span>
          <!-- 素材整档件数（#423）：图外步的「第几件／共几件」由台账现算挂在格上，
               与节点百分比（nodeTotal 分母）严格分开显示，别让用户把件数读成节点数。 -->
          <span v-if="node.assetProgress?.total" class="node__asset" data-asset-progress>
            第 {{ Math.min(node.assetProgress.passed + 1, node.assetProgress.total) }} 件／共
            {{ node.assetProgress.total }} 件
          </span>
          <ul v-if="node.children.length" class="node__children" aria-label="子项">
            <li
              v-for="child in node.children"
              :key="child.code"
              class="node-child"
              :data-node="child.code"
              :data-state="child.state"
            >
              <span class="node-child__label">{{ child.label }}</span>
              <span class="node-child__state">{{ NODE_STATE_TEXT[child.state] }}</span>
            </li>
          </ul>
          <button
            v-if="
              node.state === 'failed' &&
              props.onRetryFrom &&
              (props.view.retryableNodes?.has(node.code) ?? false)
            "
            type="button"
            class="node__action"
            :data-retry-from="node.code"
            @click="retryFromNode(node.code)"
          >
            从此节点重试
          </button>
          <button
            v-if="node.state === 'waiting_checkpoint' && props.onReviewCheckpoint"
            type="button"
            class="node__action"
            data-review-checkpoint
            @click="reviewCheckpoint"
          >
            查看并裁定后放行
          </button>
        </li>
      </ol>
    </div>
  </nav>
</template>

<style scoped>
.band {
  margin: 0;
}
/* 滚动容器与渐隐要叠在一起：渐隐不能跟着内容滚走，否则滚到中段就看不见了。 */
.band__frames {
  position: relative;
}
/* 轨道：基线与刻度同宽、一起横向滚——滚动容器放在这一层，基线才不会被截短。 */
.track {
  position: relative;
  overflow-x: auto;
  scrollbar-width: none;
}
.track::-webkit-scrollbar {
  display: none;
}
/* 贯穿的 1px 基线：一条与内容同宽的装饰线，绝对定位在轨道顶部。 */
.baseline {
  position: absolute;
  top: var(--space-3);
  left: 0;
  width: 100%;
  height: 1px;
  background: var(--color-rule);
}
.steps {
  position: relative;
  display: flex;
  margin: 0;
  padding: 0;
  list-style: none;
  /* 不换行：这是「一行刻度」，窄屏宁可横向滚动也不折成两行断开的基线。 */
  flex-wrap: nowrap;
  /* 每格至少占满自己的内容宽度，多余空间按份数分——基线因此是一条连续的线。 */
  justify-content: space-between;
}
.step {
  position: relative;
  /* 每格占满自己那份宽度：基线因此是一条连续的线，而不是左挤成一坨。 */
  flex: 1 0 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-2);
  /* 上内边距留给指示器与基线：基线在 16px 处，三角在它上方 4px。用内边距而不是
     负偏移——横向滚动容器会把溢出的绝对定位元素裁掉。 */
  padding: var(--space-3) var(--space-3) 0;
}
/* 刻度短线从基线向下伸出 12px。 */
.tick {
  width: 2px;
  height: 12px;
  background: var(--color-state-pending);
}
.step--done .tick {
  background: var(--color-state-done);
}
/* 已跳过（#427）：刻度画短缺口与 done 的满刻度分开——视觉上就是「这格在、
   但没跑」，读屏文案另有「已跳过」一词，不靠颜色单独区分。 */
.step--skipped .tick {
  height: 6px;
  background: repeating-linear-gradient(
    to bottom,
    var(--color-state-pending) 0 2px,
    transparent 2px 4px
  );
}
.step--skipped .step-label {
  color: var(--color-ink-soft);
}
/* 当前步是双线 + 钠黄（与 rail-contract 的「等待人工」同一语法）：
   两根 2px 平行、间 2px，用渐变一次画完，不必新增 DOM。 */
.step--current .tick {
  width: 6px;
  background: linear-gradient(
    to right,
    var(--color-signal) 0 2px,
    transparent 2px 4px,
    var(--color-signal) 4px 100%
  );
}
/* 当前指示器：2px 边框转 45° 的小三角，落在基线上方。占位常驻（visibility 保
   布局），只切可见性——否则标签会随状态左右跳一格。 */
.tri {
  position: absolute;
  top: var(--space-1);
  width: 6px;
  height: 6px;
  border-right: 2px solid var(--color-signal);
  border-bottom: 2px solid var(--color-signal);
  transform: rotate(45deg);
  visibility: hidden;
}
.step--current .tri {
  visibility: visible;
}
.step-label {
  /* 需要读出来的文字走 ink-soft：ink-faint 对画布只有 3.94:1，不到 AA。
     极暗的区分交给刻度本身（state-pending），文字不承担那个职责。 */
  color: var(--color-ink-soft);
  font-size: var(--text-body);
  line-height: 1.2;
  white-space: nowrap;
}
.step--done .step-label {
  color: var(--color-ink-soft);
}
.step--current .step-label {
  color: var(--color-ink);
  font-weight: 500;
}
.step-detail {
  color: var(--color-ink-soft);
  font-family: var(--font-data);
  font-size: var(--text-micro);
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
  white-space: nowrap;
}
.step--current .step-detail {
  color: var(--color-ink);
}
.scroll-hint {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: 12px;
  background: linear-gradient(to right, transparent, var(--color-canvas));
  pointer-events: none;
}
/* 位置 + 当前节点的一句（见 `line`）：原来分成两块各占一行，420 宽下太碎。 */
.current {
  margin: var(--space-3) 0 0;
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
}
/* 逐节点六态区（#417）：格子按节点清单横向列开，未开始的保留占位（不消失）；
   六态只靠文字+既有状态色区分，不新增颜色令牌。 */
.nodes {
  margin-top: var(--space-3);
}
.nodes__meta {
  margin: 0 0 var(--space-2);
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  font-variant-numeric: tabular-nums;
}
.nodes__list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}
.node {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-rule);
  border-radius: var(--radius-2, 6px);
  min-width: 7rem;
}
.node[data-state='done'] {
  border-color: var(--color-state-done);
}
.node[data-state='started'] {
  border-color: var(--color-signal);
}
.node[data-state='failed'] {
  border-color: var(--color-state-failed, var(--color-signal));
}
.node[data-state='waiting_checkpoint'] {
  border-color: var(--color-signal);
}
.node__label {
  color: var(--color-ink);
  font-size: var(--text-body);
  line-height: 1.2;
}
.node__state {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  line-height: 1.2;
}
.node[data-state='failed'] .node__state,
.node[data-state='waiting_checkpoint'] .node__state {
  color: var(--color-ink);
  font-weight: 500;
}
.node__asset {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}
.node__children {
  margin: 0;
  padding: 0 0 0 var(--space-3);
  list-style: disc;
}
.node-child {
  color: var(--color-ink-soft);
  font-size: var(--text-micro);
  line-height: 1.4;
}
.node-child__state {
  font-variant-numeric: tabular-nums;
}
.node__action {
  align-self: flex-start;
  margin-top: var(--space-1);
  padding: var(--space-1) var(--space-2);
  border: 1px solid var(--color-signal);
  border-radius: var(--radius-2, 6px);
  background: transparent;
  color: var(--color-ink);
  font-size: var(--text-micro);
  cursor: pointer;
}
.node__action:hover {
  background: var(--color-signal);
}
</style>
