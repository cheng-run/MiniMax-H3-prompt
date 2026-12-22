import type { RouteCapability } from '@/api/client'

/**
 * 当前会话身份：路线与表单/简报里的变体、导演台模式，用来在能力表里挑一行。
 * 只负责寻址，不做能力判断——能力字段一律读挑出来的描述符。
 */
export interface RouteIdentity {
  route?: string
  variant?: string
  directorMode?: string
}

/**
 * 从端点下发的能力表里挑当前会话对应的一行（#463 / spec #455）。
 *
 * 优先精确身份匹配：base 按 variant，director 按 director_mode，ref 固定一行。
 * 旧会话可能出现表外组合（拼写大小写、空变体等），此时按同一 mode 的第一行回落，
 * 与后端 `route_capabilities(brief)` 的保守默认同精神；表里没有该 mode 时返回 null，
 * 由调用方显示错误/重试，绝不从本地常量拼一份描述符顶上。
 */
export function findRouteCapability(
  routes: readonly RouteCapability[],
  identity: RouteIdentity,
): RouteCapability | null {
  const mode = (identity.route ?? '').trim()
  const variant = (identity.variant ?? '').trim().toUpperCase()
  const directorMode = (identity.directorMode ?? '').trim().toLowerCase()

  if (mode === 'director') {
    return (
      routes.find(
        (route) => route.mode === 'director' && route.director_mode.toLowerCase() === directorMode,
      ) ??
      routes.find((route) => route.mode === 'director') ??
      null
    )
  }

  // base 与未知 route 都按 base 侧读：旧判据里只有精确 ref/director 走专用分支，
  // 其余都落 base 流程。按变体优先匹配，找不到再取表内第一行 base。
  const baseMatchesVariant = routes.find(
    (route) => route.mode === 'base' && route.variant.toUpperCase() === variant,
  )
  if (mode === 'ref') {
    return routes.find((route) => route.mode === 'ref') ?? null
  }
  return baseMatchesVariant ?? routes.find((route) => route.mode === 'base') ?? null
}
