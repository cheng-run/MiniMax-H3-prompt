import type { RouteCapability } from '@/api/client'

/**
 * 路线能力表测试夹具：逐字段照后端 ``route_capabilities.py`` 的九行表抄一份，
 * 只用于 MSW 默认桩与组件/纯函数用例。
 *
 * 为什么不直接从后端导入：前端测试跑在 jsdom 里，拿不到 Python 真源；这份夹具的
 * 值由后端九行表人工核对（#456/#462 的等价测试已钉住后端表本身）。组件若再自己
 * 抄一份路线常量，就会与这里和端点两头漂移——本票删除的正是那些副本。
 */
export function makeRouteCapability(overrides: Partial<RouteCapability> = {}): RouteCapability {
  return {
    mode: 'base',
    variant: 'T2VA',
    director_mode: '',
    selectable: true,
    post_stage1_flow: 'base_complete',
    stage1_mainstream_surface: true,
    requires_opening_still: false,
    segment_prompt_family: 'base',
    emits_asset_prompts: false,
    uses_asset_ledger: false,
    frame_variant: 'T2VA',
    emits_frame_prompts: false,
    emits_per_shot_first_frames: false,
    root_frame_redo_frames: [],
    shot_prompt_frame_variant: 'T2VA',
    uses_refs: false,
    min_refs: 0,
    ...overrides,
  }
}

/**
 * 九行能力表（八条现行路线 + 一行旧兼容 base L2VA），每次调用返回新数组与新对象，
 * 免得某个用例 server.use 覆盖后污染后续用例的默认桩。
 */
export function routeCapabilityRows(): RouteCapability[] {
  return [
    // base T2VA：纯文字，无帧无参考。
    makeRouteCapability(),
    // base I2VA：仅首帧，首帧词走逐镜首帧词。
    makeRouteCapability({
      variant: 'I2VA',
      frame_variant: 'I2VA',
      emits_frame_prompts: true,
      emits_per_shot_first_frames: true,
      shot_prompt_frame_variant: 'I2VA',
      uses_refs: true,
      min_refs: 1,
    }),
    // base FL2VA：首尾帧，根帧词有首尾两份。
    makeRouteCapability({
      variant: 'FL2VA',
      frame_variant: 'FL2VA',
      emits_frame_prompts: true,
      root_frame_redo_frames: ['first', 'last'],
      shot_prompt_frame_variant: 'FL2VA',
      uses_refs: true,
      min_refs: 2,
    }),
    // ref：多参六段式，走素材循环与段循环，不走阶段 1 主流面。
    makeRouteCapability({
      mode: 'ref',
      post_stage1_flow: 'ref_asset_segment',
      stage1_mainstream_surface: false,
      segment_prompt_family: 'ref',
      emits_asset_prompts: true,
      uses_asset_ledger: true,
      uses_refs: true,
      min_refs: 1,
    }),
    // 导演台 t2v：无参考、无帧词。
    makeRouteCapability({
      mode: 'director',
      director_mode: 't2v',
      post_stage1_flow: 'director_stage2_pack',
      segment_prompt_family: 'director',
      frame_variant: '',
      shot_prompt_frame_variant: '',
    }),
    // 导演台 i2v：默认需要开场静帧；根首帧词可单帧重出。
    makeRouteCapability({
      mode: 'director',
      director_mode: 'i2v',
      post_stage1_flow: 'director_stage2_pack',
      requires_opening_still: true,
      segment_prompt_family: 'director',
      frame_variant: 'I2VA',
      emits_frame_prompts: true,
      root_frame_redo_frames: ['first'],
      shot_prompt_frame_variant: '',
    }),
    // 导演台 fl2v：默认需要开场静帧；根首尾帧词可单帧重出。
    makeRouteCapability({
      mode: 'director',
      director_mode: 'fl2v',
      post_stage1_flow: 'director_stage2_pack',
      requires_opening_still: true,
      segment_prompt_family: 'director',
      frame_variant: 'FL2VA',
      emits_frame_prompts: true,
      root_frame_redo_frames: ['first', 'last'],
      shot_prompt_frame_variant: '',
    }),
    // 导演台 r2v：参考图路线，产资产词并登记素材台账。
    makeRouteCapability({
      mode: 'director',
      director_mode: 'r2v',
      post_stage1_flow: 'director_stage2_pack',
      segment_prompt_family: 'ref',
      emits_asset_prompts: true,
      uses_asset_ledger: true,
      frame_variant: '',
      shot_prompt_frame_variant: '',
      uses_refs: true,
    }),
    // base L2VA：旧兼容行，仍可被旧会话读入，但新向导不提供（selectable=False）。
    makeRouteCapability({
      variant: 'L2VA',
      selectable: false,
      frame_variant: 'L2VA',
      emits_frame_prompts: true,
      root_frame_redo_frames: ['last'],
      shot_prompt_frame_variant: 'L2VA',
      uses_refs: true,
      min_refs: 1,
    }),
  ]
}
