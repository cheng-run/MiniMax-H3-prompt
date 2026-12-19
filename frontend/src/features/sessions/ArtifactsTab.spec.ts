import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSessionToken, type ArtifactInfo } from '@/api/client'
import { server } from '@/test/server'

import ArtifactsTab from './ArtifactsTab.vue'

// D4-7（#234）：产物分区。产物正文走 content 端点，复制走剪贴板，下载走
// `<a download>` 的 content 地址；媒体产物用通用 `<video>`（不按文件名特判）。
enableAutoUnmount(afterEach)

function makeArtifact(name: string, kind: string): ArtifactInfo {
  return {
    artifact_id: `sess-1/${name}`,
    name,
    kind,
    bytes: 128,
    created_at: '2026-11-11T00:00:00Z',
  }
}

// video_prompt 与摘要两件是**旧会话兼容夹具**（#412）：当前管线自 #410 起
// 不再生产它们，但旧盘面文件仍要能列出与复制——留夹具是验这条读路径，
// 不是暗示它们还在产出（无生产者断言在后端用例里）。
const ARTIFACTS: ArtifactInfo[] = [
  makeArtifact('script.md', 'script'),
  makeArtifact('shot-table.md', 'shot_table'),
  makeArtifact('video-prompt.md', 'video_prompt'),
  makeArtifact('summary-zh.md', 'summary_markdown'),
  makeArtifact('summary-zh.json', 'summary_json'),
]

const CONTENT: Record<string, string> = {
  'script.md': '分场剧本正文',
  'shot-table.md': '分镜表正文',
  'video-prompt.md': '# H3 视频提示词\n[Shot 1] At 00:00.000, a medium shot.',
  'summary-zh.md': '中文摘要正文',
  'summary-zh.json': '{"title":"摘要"}',
}

const writeText = vi.fn<(text: string) => Promise<void>>()

function serveContent(): void {
  server.use(
    http.get(/\/api\/v1\/artifacts\/.+\/content$/, ({ request }) => {
      // 产物标识可能整段被编码成 `sess-1%2Fscript.md`，也可能保留斜杠：
      // 都按「最后一段是文件名」取。
      const encodedId = new URL(request.url).pathname.split('/').at(-2) ?? ''
      const id = decodeURIComponent(encodedId)
      const name = id.split('/').at(-1) ?? ''
      return HttpResponse.text(CONTENT[name] ?? '')
    }),
  )
}

async function mountTab(artifacts: ArtifactInfo[] = ARTIFACTS) {
  const wrapper = mount(ArtifactsTab, { props: { sessionId: 'sess-1', artifacts } })
  await flushPromises()
  return { wrapper }
}

beforeEach(() => {
  resetSessionToken()
  writeText.mockReset()
  writeText.mockResolvedValue(undefined)
  // jsdom 不实现剪贴板；组件只认 navigator.clipboard.writeText 这一条路。
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText },
    configurable: true,
  })
  serveContent()
})

describe('产物分区', () => {
  it('按中间产物与交付文本分组，并从 content 端点读回正文', async () => {
    const { wrapper } = await mountTab()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('分场剧本正文')
      expect(wrapper.text()).toContain('分镜表正文')
      expect(wrapper.text()).toContain('H3 视频提示词')
      expect(wrapper.text()).toContain('中文摘要正文')
    })

    expect(wrapper.get('[data-group="intermediate"]').text()).toContain('分场剧本')
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('最终提示词')
  })

  it('video_prompt 的展示标签明确标为旧会话兼容（legacy）', async () => {
    const { wrapper } = await mountTab([makeArtifact('video-prompt.md', 'video_prompt')])
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('最终提示词')
    })
    // #446：整片最终提示词已无现行生产者，标签必须点破它是旧会话兼容读，
    // 不能让人误以为现行路线仍产出这一份。
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('旧会话兼容')
  })

  it('复制交付文本写入剪贴板并给出成功反馈（旧整片词夹具仍可复制）', async () => {
    const { wrapper } = await mountTab()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('H3 视频提示词')
    })

    const copyButton = wrapper.get('[data-copy="video-prompt.md"]')
    await copyButton.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith(CONTENT['video-prompt.md'])
    expect(copyButton.text()).toContain('已复制')
  })

  it('下载链接指向 content 端点并带 download 文件名', async () => {
    const { wrapper } = await mountTab()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('H3 视频提示词')
    })

    const link = wrapper.get('[data-download="video-prompt.md"]')
    expect(link.attributes('href')).toBe(
      'http://localhost/api/v1/artifacts/sess-1/video-prompt.md/content',
    )
    expect(link.attributes('download')).toBe('video-prompt.md')

    // 下载由浏览器接管，前端只承诺「点击后给出成功反馈」。
    // jsdom 不实现导航：先挂一个 preventDefault，避免用例打出一屏 NotFound 噪声。
    link.element.addEventListener('click', (event) => event.preventDefault())
    await link.trigger('click')
    expect(wrapper.text()).toContain('已开始下载')
  })

  it('按 kind 分组：登记表换了文件名也照常显示，不抄文件名白名单', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () => HttpResponse.text('换名后的剧本正文')),
    )
    const { wrapper } = await mountTab([
      makeArtifact('draft-notes.md', 'script'),
      makeArtifact('summary-final.md', 'summary_markdown'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('换名后的剧本正文')
    })
    expect(wrapper.get('[data-group="intermediate"]').text()).toContain('剧本')
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('中文摘要')
  })

  it('媒体产物通用播放：按 kind 渲染 video，不按文件名特判', async () => {
    const { wrapper } = await mountTab([...ARTIFACTS, makeArtifact('any-name.mov', 'video')])
    await flushPromises()

    const video = wrapper.get('video')
    expect(video.attributes('controls')).toBeDefined()
    expect(video.attributes('src')).toBe(
      'http://localhost/api/v1/artifacts/sess-1/any-name.mov/content',
    )
  })

  it('段提示词（segment_prompt）有分组有标签，不许静默消失', async () => {
    // D6-AC8：新 kind 若不在分组表里，`artifactGroup` 返回 null，整件产物从界面上消失。
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () => HttpResponse.text('第 1 段：雨夜街口')),
    )
    const { wrapper } = await mountTab([
      ...ARTIFACTS,
      makeArtifact('segments/shot-01.md', 'segment_prompt'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('第 1 段：雨夜街口')
    })
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('段提示词')
    expect(wrapper.find('[data-copy="segments/shot-01.md"]').exists()).toBe(true)
  })

  it('整片注入卡（injection_card）进交付文本，只读可复制、没有编辑入口', async () => {
    // D7-4（#257）：卡是产物分区里的一件参考文本，随流程自动产出——页面上没有
    // 「生成卡片」按钮，也不提供编辑控件。
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('# 注入卡\n| ref_image_0 | 橘猫 |'),
      ),
    )
    const { wrapper } = await mountTab([makeArtifact('injection-card.md', 'injection_card')])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ref_image_0')
    })
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('注入卡')
    expect(wrapper.find('[data-copy="injection-card.md"]').exists()).toBe(true)
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.find('[contenteditable="true"]').exists()).toBe(false)
  })

  it('ref 三件只读产物各有分组：资产图词、多参分镜表、拼接顺序卡都不静默消失', async () => {
    // D7 §11 / §19：登记表新增三类 kind 后，分组表漏登记 → `artifactGroup` 返回 null，
    // 整件产物从产物分区消失（用户拿不到资产图词、分镜表与拼接顺序卡）。
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () => HttpResponse.text('只读产物正文')),
    )
    const { wrapper } = await mountTab([
      makeArtifact('assets/picture-01.md', 'asset_prompt'),
      makeArtifact('segments/ref-shot-table.md', 'ref_shot_table'),
      makeArtifact('segments/order-card.md', 'concat_order_card'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.findAll('.markdown-block.file-text')).toHaveLength(3)
    })
    expect(wrapper.get('[data-group="intermediate"]').text()).toContain('资产图词')
    expect(wrapper.get('[data-group="intermediate"]').text()).toContain('多参分镜表')
    // 拼接顺序卡是交付前必须照做的清单，与注入卡同类，归交付文本（见 artifactKinds 注释）。
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('拼接顺序卡')
  })

  it('阅读顺序把 ref 两件插在阶段 1 相邻位置：分镜表 → 多参分镜表 → 帧词 → 资产图词', async () => {
    server.use(http.get(/\/api\/v1\/artifacts\/.+\/content$/, () => HttpResponse.text('正文')))
    // 故意打乱传入顺序：排序必须由 kind 顺序决定，不是「传入的先后」。
    const { wrapper } = await mountTab([
      makeArtifact('assets/picture-01.md', 'asset_prompt'),
      makeArtifact('first-frame-prompt.md', 'frame_prompt'),
      makeArtifact('segments/ref-shot-table.md', 'ref_shot_table'),
      makeArtifact('shot-table.md', 'shot_table'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.findAll('.markdown-block.file-text')).toHaveLength(4)
    })
    const names = wrapper
      .findAll('[data-group="intermediate"] article .file-name')
      .map((node) => node.text())
    expect(names).toEqual([
      'shot-table.md',
      'segments/ref-shot-table.md',
      'first-frame-prompt.md',
      'assets/picture-01.md',
    ])
  })

  it('没有产物时显示空态', async () => {
    const { wrapper } = await mountTab([])
    expect(wrapper.text()).toContain('暂无产物')
  })
})

// D8-2（#262）：导演台段词是交付文本，按 kind 自动进产物分区，不需要前端抄文件名。
describe('ArtifactsTab 导演台段词（#262）', () => {
  it('director_segment_prompt 归到交付文本并显示中文标签', async () => {
    const { wrapper } = await mountTab([
      makeArtifact('director/segment-01.md', 'director_segment_prompt'),
    ])

    expect(wrapper.text()).toContain('导演台段词')
    expect(wrapper.text()).toContain('director/segment-01.md')
  })
})

// D8-3（#263）：导演包是归档（下载），简报是可复制文本。
describe('ArtifactsTab 导演包与简报（#263）', () => {
  it('director_pack 不塞进 <video>：媒体分区给 content 端点的下载链接', async () => {
    const { wrapper } = await mountTab([
      makeArtifact('director/initial.mmxpack.zip', 'director_pack'),
    ])
    await flushPromises()

    expect(wrapper.find('video').exists()).toBe(false)
    const link = wrapper.get('[data-download="director/initial.mmxpack.zip"]')
    expect(link.text()).toContain('下载导演包')
    expect(link.attributes('href')).toBe(
      'http://localhost/api/v1/artifacts/sess-1/director/initial.mmxpack.zip/content',
    )
    expect(link.attributes('download')).toBe('initial.mmxpack.zip')
  })

  it('director_briefing 归交付文本，可复制正文', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('用 runSelection 只勾第 1 段；导出 192 帧。'),
      ),
    )
    const { wrapper } = await mountTab([
      makeArtifact('director/briefing-01.md', 'director_briefing'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('只勾第 1 段')
    })
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('导演台简报')
    const copyButton = wrapper.get('[data-copy="director/briefing-01.md"]')
    await copyButton.trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('用 runSelection 只勾第 1 段；导出 192 帧。')
  })
})

// #406（ADR 0045 expand）：新主干逐镜词住**新增**的镜头表分区，旧三区文案与排序不变。
// 段词 ``segments/shot-01.md`` 按 kind 进交付区；逐镜词 ``shots/shot-01.md`` 同号不同
// 目录——靠 kind 分开，分区靠 data-group shots。分组表漏登记 per_shot_prompt 时整件
// 消失（artifactGroup 返回 null），这两条断言当场红。
describe('新主干逐镜词进镜头表分区（#406）', () => {
  it('per_shot_prompt 在镜头表分区显示，有标签且可复制', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('# 逐镜词\n[Shot 1] At 00:00.000, a medium shot.'),
      ),
    )
    const { wrapper } = await mountTab([
      makeArtifact('shots/shot-01.md', 'per_shot_prompt'),
      makeArtifact('shots/shot-02.md', 'per_shot_prompt'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('逐镜词')
    })
    const shots = wrapper.get('[data-group="shots"]').text()
    expect(shots).toContain('镜头表')
    expect(shots).toContain('逐镜全量描述词')
    expect(shots).toContain('shots/shot-01.md')
    expect(shots).toContain('shots/shot-02.md')
    expect(wrapper.find('[data-copy="shots/shot-01.md"]').exists()).toBe(true)
    // 旧分区在这批产物下不出场：没有逐镜词时三区原样，有逐镜词只多这一区。
    expect(wrapper.find('[data-group="deliverable"]').exists()).toBe(false)
    expect(wrapper.find('[data-group="intermediate"]').exists()).toBe(false)
  })

  it('shot_first_frame_prompt 也在镜头表分区显示，不与逐镜词互相冒充', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('# 逐镜首帧词\n第 1 镜：雨夜街口。'),
      ),
    )
    const { wrapper } = await mountTab([
      makeArtifact('shots/firstframe-01.md', 'shot_first_frame_prompt'),
      makeArtifact('shots/shot-01.md', 'per_shot_prompt'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('第 1 镜：雨夜街口')
    })
    const shots = wrapper.get('[data-group="shots"]').text()
    expect(shots).toContain('逐镜首帧生图词')
    expect(shots).toContain('逐镜全量描述词')
    expect(shots).toContain('shots/firstframe-01.md')
    expect(shots).toContain('shots/shot-01.md')
    // 逐镜首帧词不得被吞进交付或中间产物区
    expect(wrapper.find('[data-group="deliverable"]').exists()).toBe(false)
    expect(wrapper.find('[data-group="intermediate"]').exists()).toBe(false)
  })

  it('段词仍在交付区、逐镜词在镜头表区：同目录会话里两种词不冒充', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('段词正文 / 逐镜词正文'),
      ),
    )
    const { wrapper } = await mountTab([
      makeArtifact('segments/shot-01.md', 'segment_prompt'),
      makeArtifact('shots/shot-01.md', 'per_shot_prompt'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.get('[data-group="shots"]').text()).toContain('shots/shot-01.md')
    })
    expect(wrapper.get('[data-group="deliverable"]').text()).toContain('segments/shot-01.md')
    expect(wrapper.get('[data-group="deliverable"]').text()).not.toContain('shots/shot-01.md')
    expect(wrapper.get('[data-group="shots"]').text()).not.toContain('segments/shot-01.md')
  })

  // #408（写词口径切换）：新主干文生**最终态**的盘面长这样——只有逐镜词、
  // 没有整片 video-prompt（后端停用整片组装出口，前端不特判、不造假卡片）。
  // 分组全派生自 kind 登记表（workbench.md 不变量：有哪几件显示哪几件），
  // 所以这里断言的是「登记表里没有 video_prompt 时镜头表区原样、交付区不出场」：
  // 若哪天分组表误把 per_shot_prompt 吞进交付区或整片词按文件名补位，本条当场红。
  it('新主干最终态：逐镜词在镜头表区，交付区不出场（无整片词）', async () => {
    server.use(
      http.get(/\/api\/v1\/artifacts\/.+\/content$/, () =>
        HttpResponse.text('# 逐镜词\n[Shot 1] At 00:00.000, a medium shot.'),
      ),
    )
    const { wrapper } = await mountTab([
      makeArtifact('shot-table.md', 'shot_table'),
      makeArtifact('shots/shot-01.md', 'per_shot_prompt'),
      makeArtifact('shots/shot-02.md', 'per_shot_prompt'),
    ])

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('逐镜词')
    })
    const shots = wrapper.get('[data-group="shots"]').text()
    expect(shots).toContain('逐镜全量描述词')
    expect(shots).toContain('shots/shot-01.md')
    expect(wrapper.find('[data-group="deliverable"]').exists()).toBe(false)
    expect(wrapper.find('[data-copy="video-prompt.md"]').exists()).toBe(false)
  })
})

describe('产物分区不重复显示桥接帧（#277）', () => {
  it('bridge_frame 只住分段分区，不在产物分区出现', async () => {
    const { wrapper } = await mountTab([
      ...ARTIFACTS,
      makeArtifact('segments/bridge_frames/shot-01-start.png', 'bridge_frame'),
    ])

    // 同一张图在段卡片上已经有一份：这里再出现就成了两个来源。
    expect(wrapper.text()).not.toContain('shot-01-start.png')
    // 其余产物照常分组显示，没有被一起吞掉。
    expect(wrapper.get('[data-group="intermediate"]').text()).toContain('剧本')
  })
})
