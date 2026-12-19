import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

import { skipClarifications } from './clarification'

// #437 / #444：旧 base 的 `stage1_review` 审查卡已被统一主干两卡取代；`stage1_review`
// 如今只属于 ref（多参参考素材）路线。本文件改成 ref 路线的真实浏览器回归，覆盖
// 「审查 → 修订一轮 → 新待办回闸门 → 通过进入素材循环」的现行回路：
// 中间产物可见、单条意见提交、重跑后新待办回到同一闸门、历史累积。
//
// 真实浏览器 + 真实 FastAPI + 确定性桩管线（serve-e2e.mjs 注入 MINIMAX_FAKE_PIPELINE=1）。
const PLOT = 'E2E 现行审查修订回路（ref）'

async function createRefSession(page: Page, plot: string): Promise<void> {
  await page.goto('/')
  await page.getByRole('button', { name: '新建会话' }).click()
  await page.locator('textarea[name="plot"]').fill(plot)
  await page.getByRole('radio', { name: /多参参考素材/ }).check()
  await page.locator('input[name="duration"]').fill('10')
  await page.getByRole('button', { name: '创建并开始' }).click()
  // 起步澄清（#339）：桩管线也会问，面板展开后跳过，创建照旧一步到位。
  await skipClarifications(page)
  await expect(page).toHaveURL(/\/sessions\/.+/)
}

async function pendingStage1ReviewId(page: Page): Promise<string> {
  const raw = new URL(page.url()).pathname.replace(/^\/sessions\//, '')
  const response = await page.request.get(`/api/v1/sessions/${raw}`)
  if (!response.ok()) {
    return ''
  }
  const detail = (await response.json()) as {
    action_items?: { item_id: string; kind: string; status: string }[]
  }
  return (
    detail.action_items?.find((item) => item.kind === 'stage1_review' && item.status === 'pending')
      ?.item_id ?? ''
  )
}

test('ref 审查 → 修订一轮 → 新待办回闸门，通过后进入素材循环，历史累积', async ({ page }) => {
  await createRefSession(page, PLOT)

  // 桩阶段 1 跑完即停在人工闸门。
  await expect(page.getByText('等待人工').first()).toBeVisible({ timeout: 20_000 })
  await page.getByRole('tab', { name: '审查与待办' }).click()

  // ref 仍走旧审查卡（不属于统一主干两卡）：base 的主流卡不应出现。
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(page.locator('[data-mainstream-prompt-review]')).toHaveCount(0)
  const reviewCard = page.locator('.review-card')
  await expect(reviewCard).toBeVisible({ timeout: 20_000 })
  await expect(reviewCard.getByRole('heading', { name: '阶段 1 中间产物' })).toBeVisible()

  // 中间产物分文件可见：剧本与分镜表来自 content 端点（ref 没有旧帧链的根帧词）。
  await expect(page.getByText('分场剧本（桩管线第 1 稿）')).toBeVisible()
  await expect(page.getByText('分镜镜头表（桩管线第 1 稿）')).toBeVisible()
  await expect(page.getByText('参考素材：', { exact: false })).toBeVisible()
  await expect(page.getByText('桩管线第 1 稿的开场画面', { exact: false })).toHaveCount(0)
  await expect(page.getByText('桩管线第 1 稿的收束画面', { exact: false })).toHaveCount(0)

  // 提意见：四档层次 + 一条文本，单条提交（对齐向导一轮一条）。
  await page.locator('select[name="revision-layer"]').selectOption('剧情分镜')
  await page.locator('textarea[name="revision-text"]').fill('结局需要更克制的收束')
  await page.getByRole('button', { name: '提交意见' }).click()

  // 重跑完成：新待办（新 item_id）回到同一闸门，产物更新到第 2 稿。
  await expect(page.getByText('分场剧本（桩管线第 2 稿）')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('分镜镜头表（桩管线第 2 稿）')).toBeVisible()
  await expect(page.getByRole('button', { name: '通过' })).toBeVisible()

  // 修订历史从已决议待办重建：层次按中文展示，意见原文在。
  const history = page.getByRole('region', { name: '修订历史' })
  await expect(history).toContainText('剧情分镜')
  await expect(history).toContainText('结局需要更克制的收束')

  // 再审查通过：阶段 1 闸门关闭并进入素材循环第一件；修订历史保留。
  await page.getByRole('button', { name: '通过' }).click()
  await expect(page.getByText('当前没有待审查的待办。')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('heading', { name: /第 1 件素材图 · 桩素材1/ })).toBeVisible({
    timeout: 30_000,
  })
  await expect(page.getByRole('region', { name: '修订历史' })).toContainText('结局需要更克制的收束')
})

test('ref 审查空意见即时提示且不发请求', async ({ page }) => {
  await createRefSession(page, `${PLOT} 空意见`)

  await expect(page.getByText('等待人工').first()).toBeVisible({ timeout: 20_000 })
  await page.getByRole('tab', { name: '审查与待办' }).click()
  await expect(page.getByText('分场剧本（桩管线第 1 稿）')).toBeVisible()

  const pendingBefore = await pendingStage1ReviewId(page)
  expect(pendingBefore.length).toBeGreaterThan(0)

  // 不填意见直接提交：前端即时提示，会话仍停在同一个闸门（第 1 稿没变、待办未换）。
  await page.getByRole('button', { name: '提交意见' }).click()
  await expect(page.getByText('修订内容不能为空。')).toBeVisible()
  await expect(page.getByText('分场剧本（桩管线第 1 稿）')).toBeVisible()
  await expect(page.getByText('等待人工').first()).toBeVisible()
  expect(await pendingStage1ReviewId(page)).toBe(pendingBefore)
})
