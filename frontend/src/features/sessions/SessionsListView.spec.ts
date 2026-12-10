import { flushPromises } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSessionToken } from '@/api/client'
import { mountWithPlugins } from '@/test/mount'
import { makeSummary } from '@/test/sessionFixtures'
import { server } from '@/test/server'

import { SESSION_STATUSES, statusLabel } from './status'
import SessionsListView from './SessionsListView.vue'

const listUrl = 'http://localhost/api/v1/sessions'
const healthUrl = 'http://localhost/api/v1/health'

function healthBody(overrides: Record<string, unknown> = {}) {
  return {
    status: 'ok',
    service: 'minimax-h3-prompt',
    version: '0.1.0',
    data_root: 'D:/app/data',
    config_path: 'D:/app/data/config/agent.yaml',
    env_path: 'C:/Users/tester/AppData/Roaming/MiniMax-H3-prompt/.env',
    missing_keys: [],
    // 空串 = 未知（测试直接 create_app / 未按入口启动），与契约的口径一致。
    base_url: '',
    ...overrides,
  }
}

async function settle() {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await flushPromises()
}

beforeEach(() => resetSessionToken())

describe('SessionsListView 列表与徽标', () => {
  it('渲染七态徽标与深链，简介与状态文字都可见', async () => {
    const items = SESSION_STATUSES.map((status, index) =>
      makeSummary({ session_id: `sess-${index}`, status, plot: `剧情-${index}` }),
    )
    server.use(http.get(listUrl, () => HttpResponse.json({ items })))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    for (const status of SESSION_STATUSES) {
      expect(wrapper.text()).toContain(statusLabel(status))
    }
    expect(wrapper.text()).toContain('剧情-0')
    expect(wrapper.find('a[href="/sessions/sess-0"]').exists()).toBe(true)
  })

  it('分页：下一页带游标，上一页回到首页', async () => {
    const requestedCursors: (string | null)[] = []
    server.use(
      http.get(listUrl, ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor')
        requestedCursors.push(cursor)
        if (cursor === null) {
          return HttpResponse.json({
            items: [makeSummary({ session_id: 'page-1', plot: '第一页' })],
            next_cursor: 'cursor-2',
          })
        }
        return HttpResponse.json({
          items: [makeSummary({ session_id: 'page-2', plot: '第二页' })],
          next_cursor: null,
        })
      }),
    )

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.text()).toContain('第一页')
    const next = wrapper.findAll('button').find((b) => b.text().includes('下一页'))!
    await next.trigger('click')
    await settle()

    expect(requestedCursors).toContain('cursor-2')
    expect(wrapper.text()).toContain('第二页')

    const prev = wrapper.findAll('button').find((b) => b.text().includes('上一页'))!
    expect(prev.attributes('disabled')).toBeUndefined()
    await prev.trigger('click')
    await settle()
    expect(wrapper.text()).toContain('第一页')
  })

  it('空列表给出提示而不是一片空白', async () => {
    server.use(http.get(listUrl, () => HttpResponse.json({ items: [] })))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.text()).toContain('还没有会话')
  })

  it('加载失败显示 role=alert 并可重试', async () => {
    let calls = 0
    server.use(
      http.get(listUrl, () => {
        calls += 1
        if (calls === 1) {
          return HttpResponse.json(
            {
              type: 'about:blank',
              title: '服务器内部错误',
              status: 500,
              detail: 'boom',
              instance: listUrl,
            },
            { status: 500, headers: { 'Content-Type': 'application/problem+json' } },
          )
        }
        return HttpResponse.json({ items: [makeSummary({ session_id: 'sess-1', plot: '恢复' })] })
      }),
    )

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
    const retry = wrapper.findAll('button').find((b) => b.text().includes('重试'))!
    await retry.trigger('click')
    await settle()

    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('恢复')
  })
})

describe('SessionsListView 会话删除（#391 / spec #388）', () => {
  const deleteUrl = 'http://localhost/api/v1/sessions/sess-1'

  function mountList() {
    return mountWithPlugins(SessionsListView, { withRouter: true })
  }

  it('每行删除按钮是跳转链接的兄弟节点；运行中禁用，其余状态可点', async () => {
    const items = [
      makeSummary({ session_id: 'run-1', status: 'running', plot: '运行中的' }),
      makeSummary({ session_id: 'done-1', status: 'completed', plot: '已完成的' }),
      makeSummary({ session_id: 'legacy-1', status: 'completed', legacy: true, plot: '历史只读' }),
    ]
    server.use(http.get(listUrl, () => HttpResponse.json({ items })))

    const { wrapper, router } = mountList()
    await router!.isReady()
    await settle()

    const rows = wrapper.findAll('.session-item')
    const runningDelete = rows[0]!.find('.session-delete')
    expect(runningDelete.attributes('disabled')).toBeDefined()
    expect(rows[1]!.find('.session-delete').attributes('disabled')).toBeUndefined()
    expect(rows[2]!.find('.session-delete').attributes('disabled')).toBeUndefined()

    // 兄弟节点而不是嵌在 <a> 里：点删除不应先触发跳转。
    expect(rows[1]!.find('.session-link .session-delete').exists()).toBe(false)
    expect(rows[1]!.find('.session-delete').element.parentElement?.className).toContain(
      'session-row',
    )
  })

  it('点删除先展开确认块且不发请求；取消收起仍不发；确认后才删并刷新掉该行', async () => {
    let items = [
      makeSummary({ session_id: 'sess-1', status: 'completed', plot: '待删除会话' }),
      makeSummary({ session_id: 'sess-2', status: 'completed', plot: '留下的会话' }),
    ]
    let deletes = 0
    server.use(
      http.get(listUrl, () => HttpResponse.json({ items })),
      http.delete(deleteUrl, () => {
        deletes += 1
        items = items.filter((item) => item.session_id !== 'sess-1')
        return new HttpResponse(null, { status: 204 })
      }),
    )

    const { wrapper, router } = mountList()
    await router!.isReady()
    await settle()

    const row = wrapper
      .findAll('.session-item')
      .find((candidate) => candidate.text().includes('待删除会话'))!
    await row.find('.session-delete').trigger('click')
    await settle()

    // 确认块出现，但还没有任何 DELETE 到达桩服务器。
    const dialog = wrapper.find('[role="alertdialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('删除整个会话目录（含全部产物）')
    expect(deletes).toBe(0)

    const cancel = dialog.findAll('button').find((button) => button.text() === '取消')!
    await cancel.trigger('click')
    await settle()
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false)
    expect(deletes).toBe(0)

    // 重新打开并确认：这一次才真正发请求，成功后该行从列表消失。
    await row.find('.session-delete').trigger('click')
    await settle()
    await wrapper
      .find('[role="alertdialog"]')
      .findAll('button')
      .find((button) => button.text() === '确认删除')!
      .trigger('click')
    await settle()

    expect(deletes).toBe(1)
    expect(wrapper.text()).not.toContain('待删除会话')
    expect(wrapper.text()).toContain('留下的会话')
  })

  it('重复删除回 404 时按已达成处理：不弹错，刷新后该行消失', async () => {
    let items = [
      makeSummary({ session_id: 'sess-1', status: 'completed', plot: '已被别处删掉' }),
      makeSummary({ session_id: 'sess-2', status: 'completed', plot: '留下的会话' }),
    ]
    server.use(
      http.get(listUrl, () => HttpResponse.json({ items })),
      http.delete(deleteUrl, () => {
        // 另一个标签页已经删完：服务端回 404，但列表刷新后该行本就该消失。
        items = items.filter((item) => item.session_id !== 'sess-1')
        return HttpResponse.json(
          {
            type: 'about:blank',
            title: '会话不存在',
            status: 404,
            detail: '会话不存在',
            instance: deleteUrl,
          },
          { status: 404, headers: { 'Content-Type': 'application/problem+json' } },
        )
      }),
    )

    const { wrapper, router } = mountList()
    await router!.isReady()
    await settle()

    await wrapper
      .findAll('.session-item')
      .find((candidate) => candidate.text().includes('已被别处删掉'))!
      .find('.session-delete')
      .trigger('click')
    await settle()
    await wrapper
      .find('[role="alertdialog"]')
      .findAll('button')
      .find((button) => button.text() === '确认删除')!
      .trigger('click')
    await settle()

    expect(wrapper.text()).not.toContain('会话不存在')
    expect(wrapper.text()).not.toContain('已被别处删掉')
    expect(wrapper.text()).toContain('留下的会话')
  })

  it('删除失败（409 忙碌）留在原页显示问题详情，会话行保留', async () => {
    const items = [makeSummary({ session_id: 'sess-1', status: 'completed', plot: '忙碌会话' })]
    server.use(
      http.get(listUrl, () => HttpResponse.json({ items })),
      http.delete(deleteUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '会话忙',
            status: 409,
            detail: '会话有任务在跑，暂时不能删除',
            instance: deleteUrl,
            code: 'session_busy',
          },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )

    const { wrapper, router } = mountList()
    await router!.isReady()
    await settle()

    await wrapper.find('.session-delete').trigger('click')
    await settle()
    await wrapper
      .find('[role="alertdialog"]')
      .findAll('button')
      .find((button) => button.text() === '确认删除')!
      .trigger('click')
    await settle()

    expect(wrapper.text()).toContain('会话有任务在跑，暂时不能删除')
    // 会话原样保留：行仍在，确认块也仍开着可再试。
    expect(wrapper.text()).toContain('忙碌会话')
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(true)
  })
})

describe('SessionsListView 新建入口', () => {
  it('点「新建会话」在列表页展开表单', async () => {
    server.use(http.get(listUrl, () => HttpResponse.json({ items: [] })))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.find('textarea[name="plot"]').exists()).toBe(false)
    const open = wrapper.findAll('button').find((b) => b.text().includes('新建会话'))!
    await open.trigger('click')
    await flushPromises()

    expect(wrapper.find('textarea[name="plot"]').exists()).toBe(true)
  })
})

describe('SessionsListView 缺密钥提示（#238）', () => {
  const envPath = 'C:/Users/tester/AppData/Roaming/MiniMax-H3-prompt/.env'
  const configPath = 'D:/app/data/config/agent.yaml'

  it('缺密钥时显示密钥文件绝对路径、格式示例、配置路径与重启提示', async () => {
    server.use(
      http.get(healthUrl, () =>
        HttpResponse.json(healthBody({ missing_keys: ['MINIMAX_API_KEY'] })),
      ),
    )

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    const hint = wrapper.find('.config-hint')
    expect(hint.exists()).toBe(true)
    const text = hint.text()
    expect(text).toContain(envPath)
    expect(text).toContain(configPath)
    // 格式示例要带真实键名（用户不知道该写什么变量）。
    expect(text).toContain('MINIMAX_API_KEY=')
    // 界面不承诺热重载（D5-AC9）。
    expect(text).toContain('重启')
  })

  it('「复制路径」把密钥文件绝对路径写进剪贴板', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    server.use(
      http.get(healthUrl, () =>
        HttpResponse.json(healthBody({ missing_keys: ['MINIMAX_API_KEY'] })),
      ),
    )

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    const copy = wrapper.findAll('button').find((b) => b.text().includes('复制路径'))!
    await copy.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith(envPath)
    expect(wrapper.find('.config-hint').text()).toContain('已复制')
  })

  it('密钥齐全时不显示提示', async () => {
    server.use(http.get(healthUrl, () => HttpResponse.json(healthBody())))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.find('.config-hint').exists()).toBe(false)
  })
})

describe('SessionsListView 本地地址（#237 / D5-AC2）', () => {
  const baseUrl = 'http://127.0.0.1:51234/'

  it('健康资源带实际地址时显示「本地地址」与地址本身', async () => {
    server.use(http.get(healthUrl, () => HttpResponse.json(healthBody({ base_url: baseUrl }))))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    const block = wrapper.find('.local-address')
    expect(block.exists()).toBe(true)
    expect(block.text()).toContain('本地地址')
    expect(block.text()).toContain(baseUrl)
  })

  it('「复制」把实际地址写进剪贴板', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    server.use(http.get(healthUrl, () => HttpResponse.json(healthBody({ base_url: baseUrl }))))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    const copy = wrapper.findAll('button').find((b) => b.text().includes('复制'))!
    await copy.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith(baseUrl)
    expect(wrapper.find('.local-address').text()).toContain('已复制')
  })

  it('地址未知（空串）时整块不显示', async () => {
    server.use(http.get(healthUrl, () => HttpResponse.json(healthBody({ base_url: '' }))))

    const { wrapper, router } = mountWithPlugins(SessionsListView, { withRouter: true })
    await router!.isReady()
    await settle()

    expect(wrapper.find('.local-address').exists()).toBe(false)
  })
})
