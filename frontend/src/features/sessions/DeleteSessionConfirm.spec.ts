import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetSessionToken } from '@/api/client'
import { server } from '@/test/server'

import DeleteSessionConfirm from './DeleteSessionConfirm.vue'

// 会话删除的内联确认块（#391 / spec #388）：列表行与详情页共用同一组件。
// 判据以 msw 桩服务器**实际拦截到的请求**为准——确认块出现、点取消都不该产生
// DELETE；只有点「确认删除」才发，而且进行中重复点击不会发第二条。
const deleteUrl = 'http://localhost/api/v1/sessions/sess-1'

// 焦点断言要求元素真的在 document 里（jsdom 对分离节点调用 focus() 是空操作）。
enableAutoUnmount(afterEach)

async function settle(): Promise<void> {
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 10))
  await flushPromises()
}

function mountConfirm() {
  return mount(DeleteSessionConfirm, {
    props: { sessionId: 'sess-1' },
    attachTo: document.body,
  })
}

function buttonByText(wrapper: ReturnType<typeof mountConfirm>, text: string) {
  return wrapper.findAll('button').find((button) => button.text() === text)!
}

beforeEach(() => resetSessionToken())

describe('DeleteSessionConfirm 文案与语义', () => {
  it('渲染 alertdialog，点名删什么、不删什么，并给取消/确认两个原生按钮', () => {
    const wrapper = mountConfirm()

    const dialog = wrapper.find('[role="alertdialog"]')
    expect(dialog.exists()).toBe(true)
    // 确认文案必须点名「整个会话目录」与「素材库副本、段缓存保留」（票面硬判据）。
    expect(dialog.text()).toContain('删除整个会话目录（含全部产物）')
    expect(dialog.text()).toContain('长期素材库副本与导演台段缓存')
    expect(buttonByText(wrapper, '取消').element.tagName).toBe('BUTTON')
    expect(buttonByText(wrapper, '确认删除').element.tagName).toBe('BUTTON')
  })

  it('打开即把焦点移进对话框，键盘不至于落在背后的列表里', async () => {
    const wrapper = mountConfirm()
    // 焦点在挂载后的 nextTick 里移动（等 DOM 落地才有可聚焦元素）。
    await flushPromises()
    expect(document.activeElement).toBe(wrapper.find('[role="alertdialog"]').element)
  })
})

describe('DeleteSessionConfirm 请求时机', () => {
  it('点取消不发 DELETE，只通知父组件收起', async () => {
    let calls = 0
    server.use(
      http.delete(deleteUrl, () => {
        calls += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const wrapper = mountConfirm()

    await buttonByText(wrapper, '取消').trigger('click')
    await settle()

    expect(calls).toBe(0)
    expect(wrapper.emitted('cancelled')).toHaveLength(1)
    expect(wrapper.emitted('deleted')).toBeUndefined()
  })

  it('点「确认删除」才发请求，成功后通知父组件', async () => {
    let calls = 0
    server.use(
      http.delete(deleteUrl, () => {
        calls += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const wrapper = mountConfirm()

    // 出现确认块本身不触发请求。
    await settle()
    expect(calls).toBe(0)

    await buttonByText(wrapper, '确认删除').trigger('click')
    await settle()

    expect(calls).toBe(1)
    expect(wrapper.emitted('deleted')).toHaveLength(1)
  })

  it('删除进行中重复点击不重复发请求（防连点）', async () => {
    let calls = 0
    server.use(
      http.delete(deleteUrl, async () => {
        calls += 1
        // 拉长一点，让第二次点击落在第一次请求进行中。
        await new Promise((resolve) => setTimeout(resolve, 20))
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const wrapper = mountConfirm()

    const confirm = buttonByText(wrapper, '确认删除')
    await confirm.trigger('click')
    await confirm.trigger('click')
    // 第一次请求还没回来：按钮应处于禁用态，第二次点击不能发出第二条请求。
    expect(confirm.attributes('disabled')).toBeDefined()
    await new Promise((resolve) => setTimeout(resolve, 40))
    await settle()

    expect(calls).toBe(1)
    expect(wrapper.emitted('deleted')).toHaveLength(1)
  })
})

describe('DeleteSessionConfirm 错误处理', () => {
  it('409 忙碌按问题详情文案显示，不通知删除完成（会话原样保留）', async () => {
    server.use(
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
    const wrapper = mountConfirm()

    await buttonByText(wrapper, '确认删除').trigger('click')
    await settle()

    expect(wrapper.text()).toContain('会话有任务在跑，暂时不能删除')
    expect(wrapper.emitted('deleted')).toBeUndefined()
    // 失败后确认块仍在，用户可再试或取消。
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(true)
  })

  it('404 视为目标已达成：不弹错，照样通知父组件刷新', async () => {
    server.use(
      http.delete(deleteUrl, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: '会话不存在',
            status: 404,
            detail: '会话不存在',
            instance: deleteUrl,
          },
          { status: 404, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    )
    const wrapper = mountConfirm()

    await buttonByText(wrapper, '确认删除').trigger('click')
    await settle()

    expect(wrapper.emitted('deleted')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('会话不存在')
  })
})
