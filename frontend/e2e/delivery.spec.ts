import { readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

import { skipClarifications } from './clarification'

// #437 / #444：base 三变体按现行统一主干（ADR 0045）走完整闭环的浏览器证据。
//
// 旧 `stage1_review` 审查与「阶段 2 交付」已经下线：base 会话只剩两张主流卡
// （镜头审 → 词终审），终审通过即 `completed`，没有阶段 2、分段与交付确认闸门。
// 这里用真实浏览器 + 真实 FastAPI + 确定性桩管线（serve-e2e.mjs 注入
// MINIMAX_FAKE_PIPELINE=1）覆盖三条最小回归：
// 1. T2VA 两卡终审即完成，产物可复制/下载，交付文本组不出现；
// 2. I2VA 镜头审「第 N 镜首帧重出」只换目标镜首帧词，词终审点名镜只换目标逐镜词；
// 3. FL2VA 词终审「首帧重出」只换首帧词（第 2 稿），尾帧词与逐镜词逐字节不变。
//
// 盘面断言直接读会话目录而不是只看卡片文案：卡片只展示镜头表/逐镜词，首帧词与
// 「另一镜/另一帧没动」必须靠落盘产物逐字节比较才有物证。
const here = dirname(fileURLToPath(import.meta.url))
const repoRoot = resolve(here, '..', '..')

const ANCHOR_I2VA =
  'For the target video, at 0.00 seconds into the target video, ' +
  '<Picture 1> (from [Shot 1]) is fully referenced.'

test.use({ permissions: ['clipboard-read', 'clipboard-write'] })

type BaseVariant = 'T2VA' | 'I2VA' | 'FL2VA'

/** 深链里的会话路径段（保持百分号编码）：API 路径参数要用它逐字拼。 */
function rawSessionPathFromUrl(rawUrl: string): string {
  return new URL(rawUrl).pathname.replace(/^\/sessions\//, '')
}

/** 会话标识的解码形态：目录名按逐段解码拼回，含 `/` 的标识也不丢段。 */
function decodedSessionIdFromUrl(rawUrl: string): string {
  return rawSessionPathFromUrl(rawUrl).split('/').map(decodeURIComponent).join('/')
}

/** 会话目录：数据根（``H3_DATA_ROOT``，未设则仓库根）下的 ``output/sessions/<标识>``。 */
function sessionDirectory(sessionId: string): string {
  const root = process.env.H3_DATA_ROOT ? resolve(process.env.H3_DATA_ROOT) : repoRoot
  return join(root, 'output', 'sessions', sessionId)
}

/** 读会话盘面文本；文件尚未落盘时返回 null，交给 expect.poll 等到出现。 */
function readSessionText(sessionId: string, relativePath: string): string | null {
  try {
    return readFileSync(join(sessionDirectory(sessionId), relativePath), 'utf-8')
  } catch {
    return null
  }
}

/** 等文件落盘，并返回其当前正文（桩管线 202 后异步落盘，不能凭固定睡眠）。 */
async function waitForSessionFile(sessionId: string, relativePath: string): Promise<string> {
  await expect
    .poll(() => readSessionText(sessionId, relativePath), { timeout: 30_000 })
    .not.toBeNull()
  const text = readSessionText(sessionId, relativePath)
  if (text === null) {
    throw new Error(`会话文件未落盘：${relativePath}`)
  }
  return text
}

/** 等文件被异步重写（正文离开旧值）再返回新正文。 */
async function waitForSessionFileChange(
  sessionId: string,
  relativePath: string,
  before: string,
): Promise<string> {
  await expect
    .poll(() => readSessionText(sessionId, relativePath) ?? '', { timeout: 30_000 })
    .not.toBe(before)
  return waitForSessionFile(sessionId, relativePath)
}

interface PendingItem {
  item_id: string
  kind: string
  status: string
}

async function pendingItemId(page: Page, rawSessionPath: string, kind: string): Promise<string> {
  const response = await page.request.get(`/api/v1/sessions/${rawSessionPath}`)
  if (!response.ok()) {
    return ''
  }
  const detail = (await response.json()) as { action_items?: PendingItem[] }
  return (
    detail.action_items?.find((item) => item.kind === kind && item.status === 'pending')?.item_id ??
    ''
  )
}

/** 等某类待办出现并返回 item_id（空串表示还没出现）。 */
async function waitForPendingItem(
  page: Page,
  rawSessionPath: string,
  kind: string,
): Promise<string> {
  let itemId = ''
  await expect
    .poll(
      async () => {
        itemId = await pendingItemId(page, rawSessionPath, kind)
        return itemId
      },
      { timeout: 30_000 },
    )
    .not.toBe('')
  return itemId
}

/**
 * 等同一类待办换成一个**新** item_id：修订后服务端重挂新待办，旧 id 不复用是
 * 「重跑完成且回到同一闸门」的判据，只看卡片在不在会立刻假绿（卡一直留着）。
 */
async function waitForNewPendingItem(
  page: Page,
  rawSessionPath: string,
  kind: string,
  previousId: string,
): Promise<string> {
  let itemId = ''
  await expect
    .poll(
      async () => {
        itemId = await pendingItemId(page, rawSessionPath, kind)
        return itemId !== '' && itemId !== previousId
      },
      { timeout: 30_000 },
    )
    .toBe(true)
  return itemId
}

/** 表单创建（自动起跑）：变体显式选，不依赖服务端缺省。 */
async function createSession(page: Page, plot: string, variant: BaseVariant): Promise<void> {
  await page.goto('/')
  await page.getByRole('button', { name: '新建会话' }).click()
  await page.locator('textarea[name="plot"]').fill(plot)
  await page.locator('select[name="variant"]').selectOption(variant)
  await page.getByRole('button', { name: '创建并开始' }).click()
  // 起步澄清（#339）：桩管线也会问，面板展开后跳过，创建照旧一步到位。
  await skipClarifications(page)
  await expect(page).toHaveURL(/\/sessions\/.+/)
  await expect(page.getByText('等待人工').first()).toBeVisible({ timeout: 20_000 })
}

test('T2VA 两卡终审即完成：镜头审 → 词终审 → 通过交付，无交付文本分区', async ({ page }) => {
  const plot = 'E2E T2VA 主流两卡交付闭环'
  await createSession(page, plot, 'T2VA')

  const raw = rawSessionPathFromUrl(page.url())
  expect(raw.length).toBeGreaterThan(0)
  const decoded = decodedSessionIdFromUrl(page.url())

  await page.getByRole('tab', { name: '审查与待办' }).click()
  const shotCard = page.locator('[data-mainstream-shot-review]')
  await expect(shotCard).toBeVisible({ timeout: 20_000 })
  await expect(shotCard.getByRole('heading', { name: '审查镜头表（逐镜写词前）' })).toBeVisible()
  await expect(shotCard).toContainText('分镜镜头表（桩管线第 1 稿）')
  await expect(shotCard).toContainText('[Shot 2]')
  // 旧界面入口必须彻底消失：不再有阶段 1 审查卡，也不再直接挂终审卡。
  await expect(page.locator('.review-card')).toHaveCount(0)
  await expect(page.locator('[data-mainstream-prompt-review]')).toHaveCount(0)

  await shotCard.getByRole('button', { name: '通过，开始逐镜写词' }).click()

  const promptCard = page.locator('[data-mainstream-prompt-review]')
  await expect(promptCard).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(promptCard).toContainText('终审逐镜词（语义项由你裁定）')
  await expect(promptCard).toContainText('第 1 镜')
  await expect(promptCard).toContainText('第 2 镜')
  await expect(promptCard).toContainText('（桩管线第 1 稿逐镜词）')
  // T2VA 不是双帧会话：只显示点名镜返工提示，不教用户写单帧重出。
  await expect(promptCard.locator('[data-frame-redo-hint]')).toHaveCount(0)
  await expect(promptCard.locator('[data-shot-rework-hint]')).toBeVisible()

  // 逐镜词已按现行产物名落盘（两镜各一份），而不是旧的整片提示词。
  const shot1 = await waitForSessionFile(decoded, 'shots/shot-01.md')
  const shot2 = await waitForSessionFile(decoded, 'shots/shot-02.md')
  expect(shot1).toContain('[Shot 1]')
  expect(shot1).toContain('（桩管线第 1 稿逐镜词）')
  expect(shot2).toContain('[Shot 2]')
  expect(shot2).toContain('（桩管线第 1 稿逐镜词）')
  expect(readSessionText(decoded, 'video-prompt.md')).toBeNull()

  await promptCard.getByRole('button', { name: '通过，交付' }).click()

  // 终审通过即 completed：没有阶段 2、没有旧的交付确认闸门。
  await expect(page.getByText('已完成').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(page.locator('[data-mainstream-prompt-review]')).toHaveCount(0)
  await expect(page.getByRole('tab', { name: '交付' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /确认交付|交付确认/ })).toHaveCount(0)

  await page.getByRole('tab', { name: '产物' }).click()
  const intermediate = page.locator('[data-group="intermediate"]')
  await expect(intermediate).toContainText('分场剧本（桩管线第 1 稿）', { timeout: 20_000 })
  await expect(intermediate).toContainText('分镜镜头表（桩管线第 1 稿）')

  const shots = page.locator('[data-group="shots"]')
  await expect(shots).toContainText('逐镜全量描述词')
  await expect(shots).toContainText('shots/shot-01.md')
  await expect(shots).toContainText('shots/shot-02.md')
  await expect(shots).toContainText('（桩管线第 1 稿逐镜词）')
  // 新链没有阶段 2 交付文本；旧产物（video-prompt/summary/摘要数据）不许偷偷出现。
  await expect(page.locator('[data-group="deliverable"]')).toHaveCount(0)
  await expect(page.locator('[data-group="media"]')).toHaveCount(0)

  const downloadPromise = page.waitForEvent('download')
  await page.locator('[data-download="shots/shot-01.md"]').click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toContain('shot-01.md')

  const copyButton = page.locator('[data-copy="shots/shot-02.md"]')
  await expect(copyButton).toBeEnabled()
  await copyButton.click()
  await expect(copyButton).toHaveText('已复制')
  const clipboard = await page.evaluate(() => navigator.clipboard.readText())
  expect(clipboard).toContain('[Shot 2]')
  expect(clipboard).toContain('（桩管线第 1 稿逐镜词）')
})

test('I2VA 现行改词：镜头审第 2 镜首帧重出只换该镜，词终审点名第 2 镜只改该镜', async ({
  page,
}) => {
  const plot = 'E2E I2VA 现行逐镜改词'
  await createSession(page, plot, 'I2VA')

  const raw = rawSessionPathFromUrl(page.url())
  const decoded = decodedSessionIdFromUrl(page.url())

  await page.getByRole('tab', { name: '审查与待办' }).click()
  const shotCard = page.locator('[data-mainstream-shot-review]')
  await expect(shotCard).toBeVisible({ timeout: 20_000 })
  await expect(shotCard).toContainText('分镜镜头表（桩管线第 1 稿）')

  // I2VA 每镜一份首帧生图词，标题标出镜号（Root 单份首帧词已不再写）。
  const ff1Before = await waitForSessionFile(decoded, 'shots/firstframe-01.md')
  const ff2Before = await waitForSessionFile(decoded, 'shots/firstframe-02.md')
  expect(ff1Before).toContain('第 1 镜')
  expect(ff1Before).toContain('桩管线第 1 稿的开场画面')
  expect(ff1Before).not.toContain('第 2 镜')
  expect(ff2Before).toContain('第 2 镜')
  expect(ff2Before).toContain('桩管线第 1 稿的开场画面')
  expect(readSessionText(decoded, 'first-frame-prompt.md')).toBeNull()

  // 空意见即时拦下：不发请求，仍停镜头审、首帧词原样。
  await shotCard.getByRole('button', { name: '提交意见并重写镜头表条目' }).click()
  await expect(shotCard.getByText('修订内容不能为空。')).toBeVisible()
  expect(readSessionText(decoded, 'shots/firstframe-02.md')).toBe(ff2Before)

  const shotPendingBefore = await waitForPendingItem(page, raw, 'mainstream_shot_review')
  await shotCard.locator('#mainstream-shot-revision-text').fill('第 2 镜首帧重出：把光调暖')
  await shotCard.getByRole('button', { name: '提交意见并重写镜头表条目' }).click()
  const shotPendingAfter = await waitForNewPendingItem(
    page,
    raw,
    'mainstream_shot_review',
    shotPendingBefore,
  )
  expect(shotPendingAfter).not.toBe(shotPendingBefore)

  const ff2After = await waitForSessionFileChange(decoded, 'shots/firstframe-02.md', ff2Before)
  expect(ff2After).not.toBe(ff2Before)
  expect(ff2After).toContain('桩管线第 1 稿的开场画面')
  expect(ff2After).toContain('返工：第 2 镜首帧重出：把光调暖')
  // 其余镜逐字节不动：诊断闭包若改成整表重写会当场红。
  expect(readSessionText(decoded, 'shots/firstframe-01.md')).toBe(ff1Before)
  // 镜头审还在时逐镜词不该提前落盘（写词发生在通过之后）。
  expect(readSessionText(decoded, 'shots/shot-01.md')).toBeNull()
  expect(readSessionText(decoded, 'shots/shot-02.md')).toBeNull()

  // 修订历史从已决议待办重建：层次按中文展示，意见原文在。
  const history = page.getByRole('region', { name: '修订历史' })
  await expect(history).toContainText('只改画面', { timeout: 20_000 })
  await expect(history).toContainText('第 2 镜首帧重出：把光调暖')

  // 镜头审通过：写逐镜词并挂词终审卡。
  await shotCard.getByRole('button', { name: '通过，开始逐镜写词' }).click()
  const promptCard = page.locator('[data-mainstream-prompt-review]')
  await expect(promptCard).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(promptCard).toContainText('终审逐镜词（语义项由你裁定）')
  await expect(promptCard).toContainText('第 1 镜')
  await expect(promptCard).toContainText('第 2 镜')
  await expect(promptCard).toContainText('（桩管线第 1 稿逐镜词）')
  // I2VA 是单帧变体：不出现 FL2VA 的单帧重出提示。
  await expect(promptCard.locator('[data-frame-redo-hint]')).toHaveCount(0)
  await expect(promptCard.locator('[data-shot-rework-hint]')).toBeVisible()

  const shot1Before = await waitForSessionFile(decoded, 'shots/shot-01.md')
  const shot2Before = await waitForSessionFile(decoded, 'shots/shot-02.md')
  expect(shot1Before).toContain('[Shot 1]')
  expect(shot1Before).toContain('（桩管线第 1 稿逐镜词）')
  expect(shot2Before).toContain('[Shot 2]')
  expect(shot2Before).toContain('（桩管线第 1 稿逐镜词）')
  // I2VA 逐镜词首行必须带官方锚行（两镜同锚，由真实锚定器写入）。
  expect(shot1Before.split('\n')[0]).toBe(ANCHOR_I2VA)
  expect(shot2Before.split('\n')[0]).toBe(ANCHOR_I2VA)
  // 镜头审通过后的首帧词盘面作为基线：逐镜词终审返工不得牵动帧词。
  const ff1AtPrompt = await waitForSessionFile(decoded, 'shots/firstframe-01.md')
  const ff2AtPrompt = await waitForSessionFile(decoded, 'shots/firstframe-02.md')

  const promptPendingBefore = await waitForPendingItem(page, raw, 'mainstream_prompt_review')
  await promptCard.locator('#mainstream-prompt-revision-text').fill('第 2 镜：伞收慢一点')
  await promptCard.getByRole('button', { name: '提交意见并重写被点名镜' }).click()
  const promptPendingAfter = await waitForNewPendingItem(
    page,
    raw,
    'mainstream_prompt_review',
    promptPendingBefore,
  )
  expect(promptPendingAfter).not.toBe(promptPendingBefore)

  const shot2After = await waitForSessionFileChange(decoded, 'shots/shot-02.md', shot2Before)
  expect(shot2After).not.toBe(shot2Before)
  expect(shot2After).toContain('返工：第 2 镜：伞收慢一点')
  expect(shot2After.split('\n')[0]).toBe(ANCHOR_I2VA)
  // 未点名的第 1 镜、首帧词文件都逐字节不变。
  expect(readSessionText(decoded, 'shots/shot-01.md')).toBe(shot1Before)
  expect(readSessionText(decoded, 'shots/firstframe-01.md')).toBe(ff1AtPrompt)
  expect(readSessionText(decoded, 'shots/firstframe-02.md')).toBe(ff2AtPrompt)

  // 卡片按新待办 id 重新读取产物：界面正文里看得到返工标记。
  await expect(promptCard).toContainText('返工：第 2 镜：伞收慢一点', { timeout: 20_000 })
  await expect(history).toContainText('第 2 镜：伞收慢一点')
  await expect(history).toContainText('只改画面')

  await promptCard.getByRole('button', { name: '通过，交付' }).click()
  await expect(page.getByText('已完成').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(page.locator('[data-mainstream-prompt-review]')).toHaveCount(0)

  await page.getByRole('tab', { name: '产物' }).click()
  const shots = page.locator('[data-group="shots"]')
  await expect(shots).toContainText('逐镜首帧生图词', { timeout: 20_000 })
  await expect(shots).toContainText('逐镜全量描述词')
  await expect(shots).toContainText('shots/firstframe-01.md')
  await expect(shots).toContainText('shots/firstframe-02.md')
  await expect(shots).toContainText('shots/shot-01.md')
  await expect(shots).toContainText('shots/shot-02.md')
  await expect(shots).toContainText('返工：第 2 镜：伞收慢一点')

  const intermediate = page.locator('[data-group="intermediate"]')
  await expect(intermediate).toContainText('分场剧本（桩管线第 1 稿）')
  await expect(intermediate).toContainText('分镜镜头表（桩管线第 1 稿）')
  // I2VA 不再写根目录单份首/尾帧词，也不产出阶段 2 交付文本。
  await expect(page.locator('[data-download="first-frame-prompt.md"]')).toHaveCount(0)
  await expect(page.locator('[data-download="last-frame-prompt.md"]')).toHaveCount(0)
  await expect(page.locator('[data-group="deliverable"]')).toHaveCount(0)
})

test('FL2VA 现行改词：词终审首帧重出只换首帧词，尾帧词与逐镜词逐字节不变', async ({ page }) => {
  const plot = 'E2E FL2VA 现行单帧改词'
  await createSession(page, plot, 'FL2VA')

  const raw = rawSessionPathFromUrl(page.url())
  const decoded = decodedSessionIdFromUrl(page.url())

  const shotCard = page.locator('[data-mainstream-shot-review]')
  await page.getByRole('tab', { name: '审查与待办' }).click()
  await expect(shotCard).toBeVisible({ timeout: 20_000 })
  await expect(shotCard).toContainText('分镜镜头表（桩管线第 1 稿）')
  await shotCard.getByRole('button', { name: '通过，开始逐镜写词' }).click()

  const promptCard = page.locator('[data-mainstream-prompt-review]')
  await expect(promptCard).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(promptCard).toContainText('终审逐镜词（语义项由你裁定）')
  await expect(promptCard).toContainText('第 1 镜')
  await expect(promptCard).toContainText('第 2 镜')
  await expect(promptCard).toContainText('（桩管线第 1 稿逐镜词）')
  // 双帧会话才显示单帧定向重出的两档提示；点名镜返工提示两种变体都有。
  const frameHint = promptCard.locator('[data-frame-redo-hint]')
  await expect(frameHint).toContainText('首帧重出')
  await expect(frameHint).toContainText('尾帧重出')
  await expect(promptCard.locator('[data-shot-rework-hint]')).toBeVisible()

  const firstBefore = await waitForSessionFile(decoded, 'first-frame-prompt.md')
  const lastBefore = await waitForSessionFile(decoded, 'last-frame-prompt.md')
  const shot1Before = await waitForSessionFile(decoded, 'shots/shot-01.md')
  const shot2Before = await waitForSessionFile(decoded, 'shots/shot-02.md')
  expect(firstBefore).toContain('FL2VA 首帧生图提示词')
  expect(firstBefore).toContain('桩管线第 1 稿的开场画面')
  expect(firstBefore).not.toContain('收束画面')
  expect(lastBefore).toContain('FL2VA 尾帧生图提示词')
  expect(lastBefore).toContain('桩管线第 1 稿的收束画面')
  expect(lastBefore).not.toContain('开场画面')
  expect(readSessionText(decoded, 'shots/firstframe-01.md')).toBeNull()
  expect(readSessionText(decoded, 'shots/firstframe-02.md')).toBeNull()

  // 空意见即时拦下：不发请求，待办仍是同一条 pending。
  const promptPendingBefore = await waitForPendingItem(page, raw, 'mainstream_prompt_review')
  await promptCard.getByRole('button', { name: '提交意见并重写被点名镜' }).click()
  await expect(promptCard.getByText('修订内容不能为空。')).toBeVisible()
  expect(await pendingItemId(page, raw, 'mainstream_prompt_review')).toBe(promptPendingBefore)

  await promptCard
    .locator('#mainstream-prompt-revision-text')
    .fill('首帧重出：把开场改成她站在旧楼门前')
  await promptCard.getByRole('button', { name: '提交意见并重写被点名镜' }).click()
  const promptPendingAfter = await waitForNewPendingItem(
    page,
    raw,
    'mainstream_prompt_review',
    promptPendingBefore,
  )
  expect(promptPendingAfter).not.toBe(promptPendingBefore)

  const firstAfter = await waitForSessionFileChange(decoded, 'first-frame-prompt.md', firstBefore)
  expect(firstAfter).toContain('FL2VA 首帧生图提示词')
  expect(firstAfter).toContain('桩管线第 2 稿的开场画面')
  expect(firstAfter).not.toContain('收束画面')
  // 另一帧逐字节不动（单帧合并口的结构保证），逐镜词也不被单帧重出牵动。
  expect(readSessionText(decoded, 'last-frame-prompt.md')).toBe(lastBefore)
  expect(readSessionText(decoded, 'shots/shot-01.md')).toBe(shot1Before)
  expect(readSessionText(decoded, 'shots/shot-02.md')).toBe(shot2Before)

  // 修订历史按中文层次回显本轮意见。
  const history = page.getByRole('region', { name: '修订历史' })
  await expect(history).toContainText('只改画面', { timeout: 20_000 })
  await expect(history).toContainText('首帧重出：把开场改成她站在旧楼门前')
  await expect(promptCard).toContainText('第 1 镜')
  await expect(promptCard).toContainText('第 2 镜')

  await promptCard.getByRole('button', { name: '通过，交付' }).click()
  await expect(page.getByText('已完成').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-mainstream-shot-review]')).toHaveCount(0)
  await expect(page.locator('[data-mainstream-prompt-review]')).toHaveCount(0)
  await expect(page.getByRole('tab', { name: '交付' })).toHaveCount(0)

  await page.getByRole('tab', { name: '产物' }).click()
  const intermediate = page.locator('[data-group="intermediate"]')
  await expect(intermediate).toContainText('首帧提示词', { timeout: 20_000 })
  await expect(intermediate).toContainText('尾帧提示词')
  await expect(intermediate).toContainText('first-frame-prompt.md')
  await expect(intermediate).toContainText('last-frame-prompt.md')
  await expect(intermediate).toContainText('桩管线第 2 稿的开场画面')
  await expect(intermediate).toContainText('桩管线第 1 稿的收束画面')
  await expect(intermediate).not.toContainText('桩管线第 2 稿的收束画面')

  const shots = page.locator('[data-group="shots"]')
  await expect(shots).toContainText('逐镜全量描述词')
  await expect(shots).toContainText('shots/shot-01.md')
  await expect(shots).toContainText('shots/shot-02.md')
  await expect(shots).toContainText('（桩管线第 1 稿逐镜词）')
  await expect(page.locator('[data-group="deliverable"]')).toHaveCount(0)
})
