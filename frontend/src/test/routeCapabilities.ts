import type { RouteCapability } from '@/api/client'

import generatedRoutes from './routeCapabilities.generated.json'

// 路线能力表测试夹具（#455 复审意见 8）：九行×17 字段不再手抄第二份——JSON 由
// `scripts/export_route_capabilities_fixture.py` 从后端 `all_route_capabilities()`
// 生成，跨端逐行逐字段 parity 由 `tests/test_api_route_capabilities.py` 钉住。
const GENERATED_ROWS = generatedRoutes as unknown as RouteCapability[]

/** 复制一行描述符，数组字段也换新引用，避免某个用例原地改动污染后续用例。 */
function cloneRow(row: RouteCapability): RouteCapability {
  return {
    ...row,
    root_frame_redo_frames: [...row.root_frame_redo_frames],
  }
}

/**
 * 以生成表第一行（base T2VA）为底构造一条覆盖测试用的描述符。
 * 只保留 override 便捷形态给组件测试造非法/边角描述符，不再维护默认值字面量表。
 */
export function makeRouteCapability(overrides: Partial<RouteCapability> = {}): RouteCapability {
  return {
    ...cloneRow(GENERATED_ROWS[0]),
    ...overrides,
  }
}

/**
 * 九行能力表的运行副本（八条现行路线 + 一行旧兼容 base L2VA），每次调用返回新数组
 * 与新对象，免得某个用例 server.use 覆盖后污染后续用例的默认桩。
 */
export function routeCapabilityRows(): RouteCapability[] {
  return GENERATED_ROWS.map(cloneRow)
}
