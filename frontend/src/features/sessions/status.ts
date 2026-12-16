import type { SessionSummary } from '@/api/client'

// 会话状态的七态展示（spec §4）：状态值来自契约，徽标文案与色调在这里集中，
// 列表与详情共用，避免两处各写一张表悄悄漂移。
export type SessionStatus = SessionSummary['status']
// `attention` 是「要你做事」这一档（2026-11-21 critique：等待人工此前用 neutral，
// 与「已创建」「已取消」像素级同貌，20 行列表里那一行扫视时读起来像「没状态」）。
// 用 accent 蓝而不是新颜色——The One Accent Rule 只允许一个强调色。
export type StatusTone = 'ok' | 'error' | 'neutral' | 'attention'

const LABELS: Record<SessionStatus, string> = {
  created: '已创建',
  running: '运行中',
  awaiting_human: '等待人工',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
}

const TONES: Record<SessionStatus, StatusTone> = {
  created: 'neutral',
  running: 'neutral',
  // 等待人工是本产品的常态，也是唯一「必须由你动手」的状态：它要在列表里跳出来。
  awaiting_human: 'attention',
  completed: 'ok',
  failed: 'error',
  cancelled: 'neutral',
  // 中断与失败**不是**同一档（2026-11-21 复审：曾把 interrupted 映射成 error，
  // 与 failed 像素级同貌，也与 rail-contract 冲突——那里 interrupted 是中灰斜划，
  // failed 才是红）。中断是「被打断」，不是「出错了」，用 neutral。
  interrupted: 'neutral',
}

/** 全部七态，顺序固定；用例据此断言没有漏掉徽标分支。 */
export const SESSION_STATUSES: SessionStatus[] = [
  'created',
  'running',
  'awaiting_human',
  'completed',
  'failed',
  'cancelled',
  'interrupted',
]

export function statusLabel(status: SessionStatus): string {
  return LABELS[status]
}

export function statusTone(status: SessionStatus): StatusTone {
  return TONES[status]
}

/**
 * 会话能否删除（#391 / spec #388）：只有运行中的会话不可删。
 *
 * 运行中的会话被服务端会话锁护着，删目录会让正在跑的任务踩空，服务端也回 409
 * `session_busy`；界面因此不摆这个必然失败的键。其余六态（含等待人工、失败、
 * 历史只读）都可删。列表行与详情页**共用这一个判据**——两处各写一份
 * `status === 'running'` 时，改一处忘另一处就会出现「列表禁用、详情可点」的
 * 互斥界面。
 */
export function canDeleteSession(status: SessionStatus): boolean {
  return status !== 'running'
}

// 步骤标签（`job.progress` 的 stage，D7 §5.2 增 `asset_loop`）：只给「正在执行」
// 那一行做说明，**不是**会话状态——会话仍是七态，状态徽章不因它长分支。
// 取值与后端 `step_machine.STEPS` 同源（契约里的进度事件），前端只负责翻译。
const STEP_LABELS: Record<string, string> = {
  stage1: '阶段 1',
  asset_loop: '素材循环',
  asset_extra: '素材补交',
  stage2: '阶段 2',
  packing: '打包',
  segmenting: '分段循环',
}

/** 进度阶段 → 给人看的步骤名；未知/缺席返回 null（不猜）。 */
export function stepLabel(step: string | null | undefined): string | null {
  if (!step) {
    return null
  }
  return STEP_LABELS[step] ?? null
}

// 内节点名 → 中文标签的那张手抄表已删除（#415 / spec #414 共享章）：节点清单的唯一
// 真源在后端链定义（``node_manifest``），经 ``GET /api/v1/pipeline-nodes`` 下发进契约，
// 前端只渲染（见 ``nodeLabels.ts``）。手抄表必然漂移——改词节点 ``director_rewrite-NN``
// 一直显示英文原名就是因为它只加进了后端、没同步这张表。
