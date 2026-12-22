import type { RouteCapability } from '@/api/client'

// 描述符分类字段的唯一字面量住户（#455 复审意见 4）：后端 route_query 从能力表派生
// 同值常量，前端组件、夹具与测试都只用这里的常量或谓词，不逐个手写字符串、也不按
// mode/directorMode 猜路线能力（#463）。
export const ROUTE_FLOW_BASE_COMPLETE = 'base_complete'
export const ROUTE_FLOW_REF_ASSET_SEGMENT = 'ref_asset_segment'
export const ROUTE_FLOW_DIRECTOR_STAGE2_PACK = 'director_stage2_pack'
export const FRAME_VARIANT_I2VA = 'I2VA'
export const FRAME_VARIANT_FL2VA = 'FL2VA'

/** 是否 base 主流路线（阶段 1 后不另起段循环）。 */
export function isBaseCompleteFlow(capability: RouteCapability | null | undefined): boolean {
  return capability?.post_stage1_flow === ROUTE_FLOW_BASE_COMPLETE
}

/** 是否多参路线（ref 素材台账 + 分段循环）。 */
export function isRefAssetFlow(capability: RouteCapability | null | undefined): boolean {
  return capability?.post_stage1_flow === ROUTE_FLOW_REF_ASSET_SEGMENT
}

/** 是否导演台路线（阶段 2 规划/打包/交付）。 */
export function isDirectorStage2Flow(capability: RouteCapability | null | undefined): boolean {
  return capability?.post_stage1_flow === ROUTE_FLOW_DIRECTOR_STAGE2_PACK
}

/** 分段分区「换一段」的路线能力（D8 §11 / #265）：不过 base_complete 主流面即可。
 *  描述符缺席直接返回 false，绝不靠身份字段猜一条路线打开按钮。 */
export function capabilityCanResubmitSegments(
  capability: RouteCapability | null | undefined,
): boolean {
  return capability != null && capability.post_stage1_flow !== ROUTE_FLOW_BASE_COMPLETE
}

/** 导演台 i2v（多段硬切、重跑只废本段）：与后端级联纯函数同源判据，读描述符的流
 *  与帧变体两个字段（#384 / #386），不比较 director_mode 字面量。 */
export function isDirectorI2vCapability(capability: RouteCapability | null | undefined): boolean {
  return isDirectorStage2Flow(capability) && capability?.frame_variant === FRAME_VARIANT_I2VA
}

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
