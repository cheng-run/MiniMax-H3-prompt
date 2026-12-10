import type { RollbackItem } from '@/api/client'

/**
 * 设置页四块的人读名称与主模型专属提示开关（#392 / spec #388）。
 *
 * 服务端只回短键（``agent`` / ``image`` / ``workflow`` / ``library``），中文名是
 * **页面层**的展示口径——把它放在这里而不是散进模板，是为了四块的顺序文案只认
 * 一份映射；契约里新加一个短键时，页面直接回落显示短键本身，不会整页崩。
 */
export interface SettingsBlockMeta {
  label: string
  /** 主模型配置独有的三点提示：重启生效 / 环境变量覆盖 / 路径字段回滚。 */
  agent: boolean
}

const META: Record<string, SettingsBlockMeta> = {
  agent: { label: '主模型配置', agent: true },
  image: { label: '生图模型分配', agent: false },
  workflow: { label: '工作流登记', agent: false },
  library: { label: '素材库根', agent: false },
}

export function settingsMeta(name: string): SettingsBlockMeta {
  return META[name] ?? { label: name, agent: false }
}

/**
 * 从绝对路径取文件名。后端在 Windows 上给反斜杠、POSIX 上给斜杠，
 * 页面只关心「这份配置叫什么」，所以两种分隔符都要认，不能只 `split('/')`。
 */
export function fileBaseName(path: string): string {
  return path.split(/[\\/]/).pop() || path
}

/**
 * 回滚动作的人读措辞。后端只回枚举（ADR 0044 决定 4），措辞住在页面层：
 * ``restored`` = 原行被改值后改回原值；``inserted`` = 行或节被删后按原值补回；
 * ``removed`` = 原文件本无此字段、提交新增后被移除。三种动作都要点名出来，
 * 否则用户只知道「回滚了」，不知道回滚对他那份文本做了什么。
 */
export function rollbackActionLabel(action: RollbackItem['action']): string {
  switch (action) {
    case 'restored':
      return '已改回原值'
    case 'inserted':
      return '已按原值补回'
    case 'removed':
      return '已移除新增项'
  }
}
