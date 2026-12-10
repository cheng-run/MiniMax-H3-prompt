import { enableAutoUnmount, flushPromises } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken } from '@/api/client'
import { mountWithPlugins } from '@/test/mount'
import { server } from '@/test/server'

import SettingsView from './SettingsView.vue'

// 设置页（#392 / spec #388）：四块原文编辑，判据一律以 msw 桩服务器**实际拦截到的
// 请求**与页面上看得见的文字为准——不断言组件内部草稿变量，否则实现一换测试就假红。
const settingsUrl = 'http://localhost/api/v1/settings'
const putUrl = (name: string) => `${settingsUrl}/${name}`

// 四份配置的读回形态（顺序即服务端固定顺序）：library 故意缺失，覆盖「将新建此文件」。
// 路径用 Windows 反斜杠形态，顺带钉住文件名提取要同时认两种分隔符。
const FILES = [
  {
    name: 'agent',
    path: 'D:\\app\\config\\agent.yaml',
    exists: true,
    content: 'gateway:\n  base_url: http://127.0.0.1:8188\n',
    version: 'sha-agent-1',
  },
  {
    name: 'image',
    path: 'D:\\app\\config\\image.yaml',
    exists: true,
    content: 'providers:\n  z_image: comfyui\n',
    version: 'sha-image-1',
  },
  {
    name: 'workflow',
    path: 'D:\\app\\config\\workflow.yaml',
    exists: true,
    content: 'slots:\n  base: base.json\n',
    version: 'sha-workflow-1',
  },
  {
    name: 'library',
    path: 'D:\\app\\config\\library.yaml',
    exists: false,
    content: '',
    version: '',
  },
]

function filesBody(overrides: Partial<Record<string, Partial<(typeof FILES)[number]>>> = {}) {
  return {
    files: FILES.map((file) => ({ ...file, ...(overrides[file.name] ?? {}) })),
  }
}

function problem(status: number, detail: string, code = 'settings_invalid') {
  return HttpResponse.json(
    { type: 'about:blank', title: '请求失败', status, detail, instance: settingsUrl, code },
    { status, headers: { 'Content-Type': 'application/problem+json' } },
  )
}

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

// 页面根是组件包装器、单个设置块是 DOM 包装器；两个定位辅助都要能接住后者，
// 否则 TypeScript 会把 findAll 的结果当成 VueWrapper 而报类型不兼容。
type PageWrapper = ReturnType<typeof mountWithPlugins>['wrapper']
type ElementWrapper = ReturnType<PageWrapper['find']>

function blockByLabel(wrapper: PageWrapper, label: string): ElementWrapper {
  const block = wrapper
    .findAll('section')
    .find((section) => section.find('h2').exists() && section.find('h2').text() === label)
  if (!block) {
    throw new Error(`没有找到设置块：${label}`)
  }
  return block
}

function buttonByText(scope: ElementWrapper, text: string) {
  return scope.findAll('button').find((button) => button.text() === text)
}

beforeEach(() => resetSessionToken())
enableAutoUnmount(afterEach)

describe('SettingsView 四块原文与提示', () => {
  it('纵向渲染四块：文件名、绝对路径、存在状态，缺失块提示将新建', async () => {
    server.use(http.get(settingsUrl, () => HttpResponse.json(filesBody())))

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    for (const label of ['主模型配置', '生图模型分配', '工作流登记', '素材库根']) {
      expect(blockByLabel(wrapper, label).exists()).toBe(true)
    }

    const agent = blockByLabel(wrapper, '主模型配置')
    expect(agent.text()).toContain('agent.yaml')
    expect(agent.text()).toContain('D:\\app\\config\\agent.yaml')
    expect(agent.text()).toContain('已存在')

    const library = blockByLabel(wrapper, '素材库根')
    expect(library.text()).toContain('library.yaml')
    expect(library.text()).toContain('不存在')
    expect(library.text()).toContain('将新建此文件')
    expect((library.find('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('主模型块三点提示在场，其余三块提示保存即生效', async () => {
    server.use(http.get(settingsUrl, () => HttpResponse.json(filesBody())))

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const agent = blockByLabel(wrapper, '主模型配置').text()
    expect(agent).toContain('重启程序后生效')
    expect(agent).toContain('环境变量')
    expect(agent).toContain('文件里的值实际不生效')
    expect(agent).toContain('会话根')
    expect(agent).toContain('输出路径')
    expect(agent).toContain('阶段目录')
    expect(agent).toContain('以原值为准')
    expect(agent).toContain('回滚')

    for (const label of ['生图模型分配', '工作流登记', '素材库根']) {
      expect(blockByLabel(wrapper, label).text()).toContain('保存即生效')
    }
  })

  it('密钥不进页面：只有四块原文编辑区，没有密码输入，也不请求其它端点', async () => {
    const requested: string[] = []
    server.use(
      http.get(settingsUrl, ({ request }) => {
        requested.push(new URL(request.url).pathname)
        return HttpResponse.json(filesBody())
      }),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    expect(wrapper.findAll('textarea')).toHaveLength(4)
    expect(wrapper.findAll('input[type="password"]')).toHaveLength(0)
    expect(requested).toEqual(['/api/v1/settings'])
  })
})

describe('SettingsView 保存与独立草稿', () => {
  it('保存一块只发这一块的 PUT（正文与版本来自该块），其它块草稿不受影响', async () => {
    const puts: { name: string; body: { content: string; version: string } }[] = []
    server.use(
      http.get(settingsUrl, () => HttpResponse.json(filesBody())),
      http.put(putUrl('agent'), async ({ request }) => {
        const body = (await request.json()) as { content: string; version: string }
        puts.push({ name: 'agent', body })
        return HttpResponse.json({
          name: 'agent',
          path: FILES[0]!.path,
          content: body.content,
          version: 'sha-agent-2',
          rollbacks: [],
        })
      }),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const image = blockByLabel(wrapper, '生图模型分配')
    const imageTextarea = image.find('textarea')
    await imageTextarea.setValue('providers:\n  z_image: 手改但未保存\n')

    const agent = blockByLabel(wrapper, '主模型配置')
    const agentTextarea = agent.find('textarea')
    await agentTextarea.setValue('gateway:\n  base_url: http://192.0.2.10:8188\n')
    await buttonByText(agent, '保存')!.trigger('click')
    await settle()

    expect(puts).toHaveLength(1)
    expect(puts[0]!.name).toBe('agent')
    expect(puts[0]!.body.content).toContain('http://192.0.2.10:8188')
    // 版本必须是这一块读回时的版本，不是别的块或写死的常量。
    expect(puts[0]!.body.version).toBe('sha-agent-1')
    // 其它块的草稿与请求都保持原样。
    expect((imageTextarea.element as HTMLTextAreaElement).value).toContain('手改但未保存')
    expect(puts.some((put) => put.name === 'image')).toBe(false)
  })

  it('保存成功显示落点绝对路径与回滚点名清单，编辑区刷新为最终落盘内容', async () => {
    const finalContent =
      'gateway:\n  base_url: http://192.0.2.10:8188\n\ndefaults:\n  sessions_root: D:\\app\\data\\sessions\n'
    server.use(
      http.get(settingsUrl, () => HttpResponse.json(filesBody())),
      http.put(putUrl('agent'), () =>
        HttpResponse.json({
          name: 'agent',
          path: 'D:\\app\\config\\agent.yaml',
          content: finalContent,
          version: 'sha-agent-2',
          rollbacks: [
            { field: 'defaults.sessions_root', action: 'restored' },
            { field: 'pipeline.output_path', action: 'inserted' },
          ],
        }),
      ),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const agent = blockByLabel(wrapper, '主模型配置')
    await agent.find('textarea').setValue('gateway:\n  base_url: http://192.0.2.10:8188\n')
    await buttonByText(agent, '保存')!.trigger('click')
    await settle()

    // 落点路径、最新版本号与「已保存」可见；回滚清单逐项点名（#388 US32）。
    expect(agent.text()).toContain('已保存')
    expect(agent.text()).toContain('D:\\app\\config\\agent.yaml')
    expect(agent.text()).toContain('sha-agent-2')
    expect(agent.text()).toContain('defaults.sessions_root')
    expect(agent.text()).toContain('pipeline.output_path')
    // 编辑区换成服务端回传的最终文本（含被回滚补回的字段），而不是草稿。
    expect((agent.find('textarea').element as HTMLTextAreaElement).value).toBe(finalContent)
  })

  it('保存中禁用本块按钮，完成后恢复', async () => {
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    server.use(
      http.get(settingsUrl, () => HttpResponse.json(filesBody())),
      http.put(putUrl('agent'), async ({ request }) => {
        const body = (await request.json()) as { content: string; version: string }
        await gate
        return HttpResponse.json({
          name: 'agent',
          path: FILES[0]!.path,
          content: body.content,
          version: 'sha-agent-2',
          rollbacks: [],
        })
      }),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const agent = blockByLabel(wrapper, '主模型配置')
    const save = buttonByText(agent, '保存')!
    await save.trigger('click')

    expect(save.attributes('disabled')).toBeDefined()
    // 只禁本块：别块按钮不被牵连（四块独立）。
    expect(
      buttonByText(blockByLabel(wrapper, '生图模型分配'), '保存')!.attributes('disabled'),
    ).toBeUndefined()

    release()
    await settle()
    expect(save.attributes('disabled')).toBeUndefined()
  })

  it('缺失文件块保存时按空版本新建', async () => {
    const puts: { body: { content: string; version: string } }[] = []
    server.use(
      http.get(settingsUrl, () => HttpResponse.json(filesBody())),
      http.put(putUrl('library'), async ({ request }) => {
        const body = (await request.json()) as { content: string; version: string }
        puts.push({ body })
        return HttpResponse.json({
          name: 'library',
          path: FILES[3]!.path,
          content: body.content,
          version: 'sha-library-1',
          rollbacks: [],
        })
      }),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const library = blockByLabel(wrapper, '素材库根')
    await library.find('textarea').setValue('root: D:\\素材库\n')
    await buttonByText(library, '保存')!.trigger('click')
    await settle()

    expect(puts).toHaveLength(1)
    expect(puts[0]!.body.version).toBe('')
    expect(puts[0]!.body.content).toContain('D:\\素材库')
  })
})

describe('SettingsView 保存失败', () => {
  // 参数表只放用例真正会断言的东西：code 曾出现在表里却从未被断言（#388 复审），
  // 那种字段只会随实现漂移而无声过期。
  it.each([
    {
      status: 422,
      detail: '第 3 行：gateway.base_url 不是合法地址。',
    },
    {
      status: 507,
      detail: '覆盖备份写失败，已中止保存（原文件未动）。',
    },
  ])('$status 显示后端问题详情，且不出现重载按钮', async ({ status, detail }) => {
    server.use(
      http.get(settingsUrl, () => HttpResponse.json(filesBody())),
      http.put(putUrl('agent'), () => problem(status, detail)),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const agent = blockByLabel(wrapper, '主模型配置')
    await buttonByText(agent, '保存')!.trigger('click')
    await settle()

    expect(agent.find('[role="alert"]').exists()).toBe(true)
    expect(agent.text()).toContain(detail)
    // 只有 409 才给重载入口：422/507 重读磁盘并不能让这次保存成功。
    expect(buttonByText(agent, '重新加载磁盘内容')).toBeUndefined()
    // 草稿保留原处，用户可改完再存。
    expect((agent.find('textarea').element as HTMLTextAreaElement).value).toContain('base_url')
  })

  it('409 显示冲突详情并给重载按钮；点击后重发 GET、编辑区换为磁盘最新原文', async () => {
    let getCalls = 0
    server.use(
      http.get(settingsUrl, () => {
        getCalls += 1
        if (getCalls === 1) {
          return HttpResponse.json(filesBody())
        }
        return HttpResponse.json(
          filesBody({
            agent: {
              content: 'gateway:\n  base_url: http://磁盘最新:8188\n',
              version: 'sha-agent-9',
            },
          }),
        )
      }),
      http.put(putUrl('agent'), () =>
        problem(
          409,
          '磁盘内容已变化（版本冲突）：请重新加载后再保存。',
          'settings_version_conflict',
        ),
      ),
    )

    const { wrapper } = mountWithPlugins(SettingsView)
    await settle()

    const agent = blockByLabel(wrapper, '主模型配置')
    await agent.find('textarea').setValue('gateway:\n  base_url: http://我的草稿\n')
    await buttonByText(agent, '保存')!.trigger('click')
    await settle()

    expect(agent.text()).toContain('磁盘内容已变化（版本冲突）')
    const reload = buttonByText(agent, '重新加载磁盘内容')
    expect(reload).toBeTruthy()

    await reload!.trigger('click')
    await settle()

    // 重载重新读盘（GET 第二次），编辑区丢弃本块草稿、换成磁盘原文，冲突提示消失。
    expect(getCalls).toBe(2)
    expect((agent.find('textarea').element as HTMLTextAreaElement).value).toContain('磁盘最新')
    expect(agent.find('[role="alert"]').exists()).toBe(false)
    expect(buttonByText(agent, '重新加载磁盘内容')).toBeUndefined()

    // 重载后版本换成新的，下一次保存不会立刻再撞同一冲突。
    const puts: string[] = []
    server.use(
      http.put(putUrl('agent'), async ({ request }) => {
        const body = (await request.json()) as { content: string; version: string }
        puts.push(body.version)
        return HttpResponse.json({
          name: 'agent',
          path: FILES[0]!.path,
          content: body.content,
          version: 'sha-agent-10',
          rollbacks: [],
        })
      }),
    )
    await buttonByText(agent, '保存')!.trigger('click')
    await settle()
    expect(puts).toEqual(['sha-agent-9'])
  })
})

describe('SettingsView 草稿生命周期', () => {
  it('离开设置页再回来时草稿为磁盘原文（不在页面间保留未保存修改）', async () => {
    server.use(http.get(settingsUrl, () => HttpResponse.json(filesBody())))

    const first = mountWithPlugins(SettingsView)
    await settle()
    const agent = blockByLabel(first.wrapper, '主模型配置')
    await agent.find('textarea').setValue('gateway:\n  base_url: http://未保存的草稿\n')
    expect((agent.find('textarea').element as HTMLTextAreaElement).value).toContain('未保存的草稿')

    first.wrapper.unmount()

    const second = mountWithPlugins(SettingsView)
    await settle()
    const reopened = blockByLabel(second.wrapper, '主模型配置')
    expect((reopened.find('textarea').element as HTMLTextAreaElement).value).toBe(FILES[0]!.content)
  })
})
