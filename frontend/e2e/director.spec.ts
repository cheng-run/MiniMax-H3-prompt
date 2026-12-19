import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { skipClarifications } from './clarification'

// #437 / #444：导演台路线的浏览器证据。
//
// 真实浏览器 + 真实 FastAPI + 确定性桩管线（serve-e2e.mjs 注入 MINIMAX_FAKE_PIPELINE=1）。
// fl2v 走现行统一主干：阶段 1 两主流卡 → 阶段 2 规划与首批写词 → 开场首帧 → 段循环
// 双门（第 2 段首帧词审批卡、段图卡、段尾帧词审批）→ 三段落盘 → 初始包下载 → 交付归档。
// r2v 复用 D7 素材台账与素材循环，经素材循环后进入导演台规划/交付。
//
// 造件一律调仓库 `.venv` 里的桩函数：帧数从桩计划现算，不在 TS 里重写一套 ffmpeg
// 逻辑，也不手抄「第几段多少帧」。
const here = dirname(fileURLToPath(import.meta.url))
const repoRoot = resolve(here, '..', '..')
const python = resolve(
  repoRoot,
  '.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
)

const PLOT = 'E2E 导演台三段闭环与交付'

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

/** 等文件落盘并返回正文（导演台阶段 2 / 段循环各步都是异步 job，不能凭固定睡眠）。 */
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

interface DirectorItem {
  item_id: string
  kind: string
  status: string
  segment_index?: number | null
}

async function sessionActionItems(page: Page, rawSessionPath: string): Promise<DirectorItem[]> {
  const response = await page.request.get(`/api/v1/sessions/${rawSessionPath}`)
  if (!response.ok()) {
    return []
  }
  const detail = (await response.json()) as { action_items?: DirectorItem[] }
  return detail.action_items ?? []
}

async function pendingDirectorItemId(
  page: Page,
  rawSessionPath: string,
  kind: string,
): Promise<string> {
  const items = await sessionActionItems(page, rawSessionPath)
  return items.find((item) => item.kind === kind && item.status === 'pending')?.item_id ?? ''
}

/** 等某类待办出现并返回 item_id（空串表示还没出现）。 */
async function waitForPendingDirectorItem(
  page: Page,
  rawSessionPath: string,
  kind: string,
): Promise<string> {
  let itemId = ''
  await expect
    .poll(
      async () => {
        itemId = await pendingDirectorItemId(page, rawSessionPath, kind)
        return itemId
      },
      { timeout: 30_000 },
    )
    .not.toBe('')
  return itemId
}

/** 等某段某类待办出现并返回 item_id（导演台帧词审批按段挂，可能多段同 kind）。 */
async function waitForPendingSegmentDirectorItem(
  page: Page,
  rawSessionPath: string,
  kind: string,
  segmentIndex: number,
): Promise<string> {
  let itemId = ''
  await expect
    .poll(
      async () => {
        const items = await sessionActionItems(page, rawSessionPath)
        itemId =
          items.find(
            (item) =>
              item.kind === kind &&
              item.status === 'pending' &&
              Number(item.segment_index) === segmentIndex,
          )?.item_id ?? ''
        return itemId
      },
      { timeout: 30_000 },
    )
    .not.toBe('')
  return itemId
}

/**
 * 段尾帧词审批（主流 fl2v 双批准门的第二道）：界面已有 DirectorTailframeReviewCard.vue
 * 审批卡（#452）；这条 E2E 为了速度与隔离直接走生产 API 的同一 resolve 端点批准
 * 「文字裁定事实」，界面卡本身由 DirectorTailframeReviewCard.spec.ts 覆盖。
 * 这里只做生产接口调用，不绕过任何门——待办必须真的 pending 才发请求。
 */
async function approveDirectorSegmentReview(
  page: Page,
  rawSessionPath: string,
  kind: string,
  segmentIndex: number,
): Promise<void> {
  const itemId = await waitForPendingSegmentDirectorItem(page, rawSessionPath, kind, segmentIndex)
  const response = await page.request.post(
    `/api/v1/sessions/${rawSessionPath}/action-items/${itemId}/resolve`,
    {
      data: { decision: 'approve' },
      headers: {
        'Idempotency-Key': `e2e-${kind}-${segmentIndex}-${Date.now()}`,
      },
    },
  )
  expect(response.status(), await response.text()).toBe(202)
}

interface Assets {
  exports: number[]
  merged: number[]
}

/** 用桩函数的真实计划造件：两张图 + 三段单段视频 + 一条整片成片。 */
function buildAssets(outDir: string): Assets {
  mkdirSync(outDir, { recursive: true })
  const code = [
    'import json, sys',
    'from pathlib import Path',
    'from PIL import Image',
    'from minimax_h3_prompt.api.fake_pipeline import director_plan, write_director_segment_video',
    'out = Path(sys.argv[1])',
    'plan = director_plan("fl2v", 14.0)',
    'segs = plan.segments',
    'Image.new("RGB", (736, 1280), (30, 40, 60)).save(out / "start.png")',
    'Image.new("RGB", (736, 1280), (60, 30, 40)).save(out / "cut.png")',
    'write_director_segment_video(out / "seg1.mp4", segs[0].export_frames)',
    'write_director_segment_video(out / "seg2.mp4", segs[1].export_frames)',
    'write_director_segment_video(out / "seg3.mp4", segs[2].export_frames)',
    'write_director_segment_video(out / "film.mp4", plan.total_frames)',
    'print(json.dumps({',
    '    "exports": [s.export_frames for s in segs],',
    '    "merged": [s.end_frame for s in segs],',
    '}))',
  ].join('\n')
  const stdout = execFileSync(python, ['-c', code, outDir], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: resolve(repoRoot, 'src') },
    encoding: 'utf-8',
  })
  return JSON.parse(stdout.trim()) as Assets
}

/** 从下载到的初始包复制一份最终包：改第 index 段的 prompt（交付时应补一条 rewrite）。 */
function makeFinalPack(source: string, target: string, index = 1): void {
  const code = [
    'import json, sys, zipfile',
    'src, dst, index = sys.argv[1], sys.argv[2], int(sys.argv[3])',
    'with zipfile.ZipFile(src) as archive:',
    '    members = {name: archive.read(name) for name in archive.namelist()}',
    'data = json.loads(members["timeline.json"].decode("utf-8"))',
    'rows = data["segments"]',
    'rows[index]["prompt"] = str(rows[index].get("prompt") or "") + " 用户在导演台补了一句：雨更大了。"',
    'members["timeline.json"] = json.dumps(data, ensure_ascii=False).encode("utf-8")',
    'with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as archive:',
    '    for name, blob in members.items():',
    '        archive.writestr(name, blob)',
  ].join('\n')
  execFileSync(python, ['-c', code, source, target, String(index)], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: resolve(repoRoot, 'src') },
  })
}

async function submitSegmentVideo(
  page: import('@playwright/test').Page,
  index: number,
  file: string,
): Promise<void> {
  await page.getByRole('tab', { name: '分段' }).click()
  // 级联换段后按需词要重写、再挂待办：等本段的上传槽出现（不是凭固定睡眠）。
  await expect(page.locator(`#segment-video-upload-${index}`)).toBeVisible({
    timeout: 30_000,
  })
  await page.locator(`#segment-video-upload-${index}`).setInputFiles(file)
  const picker = page.locator('select[name="segment-video"]')
  await expect(picker).not.toHaveValue('')
  await page.getByRole('button', { name: '提交视频' }).click()
}

test('导演台 fl2v 现行三段：两主流卡 → 开场首帧 → 双门段循环 → 打包下载 → 交付归档', async ({
  page,
}, testInfo) => {
  // 这条闭环长：四个桩视频 + 两张图 + 三阶段审批与回交 + 打包 + 交付，60 秒默认值不够。
  test.setTimeout(300_000)
  const outDir = testInfo.outputPath('assets')
  const assets = buildAssets(outDir)
  // 桩计划固定是 107/107/119：前两段无引导、收尾有引导（导出 119）。
  expect(assets.exports).toEqual([107, 107, 119])
  expect(assets.merged).toEqual([107, 214, 333])

  // --- 建会话 ---
  await page.goto('/')
  await page.getByRole('button', { name: '新建会话' }).click()
  await page.locator('textarea[name="plot"]').fill(PLOT)
  await page.getByRole('radio', { name: '导演台（director）' }).check()
  await page.locator('select[name="director_mode"]').selectOption('fl2v')
  await page.locator('input[name="director_node_id"]').fill('e2e-node-444')
  await page.locator('input[name="duration"]').fill('14')
  await page.getByRole('button', { name: '创建并开始' }).click()
  // 起步澄清（#339）：桩管线也会问，面板展开后跳过，创建照旧一步到位。
  await skipClarifications(page)
  await expect(page).toHaveURL(/\/sessions\/.+/)
  await expect(page.getByText('等待人工').first()).toBeVisible({ timeout: 20_000 })

  const raw = rawSessionPathFromUrl(page.url())
  const decoded = decodedSessionIdFromUrl(page.url())

  // --- 阶段 1 现行两主流卡：镜头审 → 词终审 → 转阶段 2 ---
  await page.getByRole('tab', { name: '审查与待办' }).click()
  const shotCard = page.locator('[data-mainstream-shot-review]')
  await expect(shotCard).toBeVisible({ timeout: 20_000 })
  await expect(shotCard).toContainText('分镜镜头表（桩管线第 1 稿）')
  await expect(page.locator('.review-card')).toHaveCount(0)
  await shotCard.getByRole('button', { name: '通过，开始逐镜写词' }).click()

  const promptCard = page.locator('[data-mainstream-prompt-review]')
  await expect(promptCard).toBeVisible({ timeout: 30_000 })
  await expect(promptCard).toContainText('终审逐镜词（语义项由你裁定）')
  await expect(promptCard).toContainText('（桩管线第 1 稿逐镜词）')
  await promptCard.getByRole('button', { name: '通过，交付' }).click()

  // --- 阶段 2 已落规划与首批词，开场图缺失先停交图卡 ---
  await expect(page.getByRole('heading', { name: '提交开场首帧' })).toBeVisible({
    timeout: 30_000,
  })
  const planText = await waitForSessionFile(decoded, 'director/plan.json')
  expect(planText).toContain('"opening"')
  expect(planText).toContain('"camera_cut"')
  expect(planText).toContain('"ending"')
  const firstframe2 = await waitForSessionFile(decoded, 'director/firstframe-02.md')
  expect(firstframe2).toContain('第 2 段段首帧（桩管线）')
  // 未过段首帧词审批门前：第 2 段运动词与尾帧词都不得落盘（先图后词闸）。
  expect(readSessionText(decoded, 'director/segment-02.md')).toBeNull()
  expect(readSessionText(decoded, 'director/tailframe-02.md')).toBeNull()

  await page.locator('#director-start-upload').setInputFiles(resolve(outDir, 'start.png'))
  // 上传是异步的：选中值落进下拉之后才算交得上（不然点提交只会被客户端拦成「请先选」）。
  await expect(page.locator('#director-start-asset')).not.toHaveValue('')
  await page.getByRole('button', { name: '提交开场首帧并继续' }).click()

  // --- 段表就位：三段，第 1 段等视频；阶段 2 已写第 1/3 段运动词、第 2 段仍缺 ---
  await page.getByRole('tab', { name: '分段' }).click()
  await expect(page.getByText('已通过 0 / 总数 3')).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-segment-index="1"]')).toContainText('等待交视频')
  expect(
    (await waitForSessionFile(decoded, 'director/segment-01.md')).trim().length,
  ).toBeGreaterThan(0)
  expect(
    (await waitForSessionFile(decoded, 'director/segment-03.md')).trim().length,
  ).toBeGreaterThan(0)
  expect(readSessionText(decoded, 'director/segment-02.md')).toBeNull()

  // --- 第 1 段：单段导出 107 → 挂第 2 段首帧词审批卡 ---
  await submitSegmentVideo(page, 1, resolve(outDir, 'seg1.mp4'))
  await expect(page.getByText('已通过 1 / 总数 3')).toBeVisible({ timeout: 30_000 })

  await page.getByRole('tab', { name: '审查与待办' }).click()
  const firstframeCard = page.locator('[data-director-firstframe-review]')
  await expect(firstframeCard).toBeVisible({ timeout: 30_000 })
  await expect(firstframeCard.getByRole('heading', { name: '第 2 段的段首帧词' })).toBeVisible()
  await expect(firstframeCard).toContainText('第 2 段段首帧（桩管线）')
  // 未批首帧词前不挂段图卡、不写第 2 段运动词。
  await expect(page.locator('#director-segment-image-upload')).toHaveCount(0)
  expect(readSessionText(decoded, 'director/segment-02.md')).toBeNull()
  await firstframeCard.getByRole('button', { name: '通过', exact: true }).click()

  // --- 第 2 段（切镜）：先交本段首帧图 → 段尾帧词写盘并挂审批（E2E 走生产 resolve；界面卡另有 spec 覆盖） ---
  await expect(page.getByRole('heading', { name: '第 2 段的段首帧', exact: true })).toBeVisible({
    timeout: 30_000,
  })
  await page.locator('#director-segment-image-upload').setInputFiles(resolve(outDir, 'cut.png'))
  await expect(page.locator('#director-segment-image')).not.toHaveValue('')
  await page.getByRole('button', { name: '提交段首帧并继续' }).click()

  const tail2 = await waitForSessionFile(decoded, 'director/tailframe-02.md')
  expect(tail2).toContain('变换指令（第 2 段，桩管线）')
  // 尾帧词未批前挂审批待办、不得挂第 2 段交视频待办（双批准门第二道）。
  await waitForPendingSegmentDirectorItem(page, raw, 'director_tailframe_review', 2)
  expect(
    (await sessionActionItems(page, raw)).filter(
      (item) => item.kind === 'segment_video' && item.status === 'pending',
    ),
  ).toEqual([])
  await approveDirectorSegmentReview(page, raw, 'director_tailframe_review', 2)

  const seg2Text = await waitForSessionFile(decoded, 'director/segment-02.md')
  expect(seg2Text.trim().length).toBeGreaterThan(0)
  // 批准尾帧词后才挂第 2 段交视频待办：交该段单段导出 107。
  await submitSegmentVideo(page, 2, resolve(outDir, 'seg2.mp4'))
  await expect(page.getByText('已通过 2 / 总数 3')).toBeVisible({ timeout: 30_000 })

  // --- 第 3 段（收尾）：尾帧词审批（E2E 走生产 resolve；界面卡另有 spec 覆盖）→ 交单段导出 119 ---
  const tail3 = await waitForSessionFile(decoded, 'director/tailframe-03.md')
  expect(tail3).toContain('变换指令（第 3 段，桩管线）')
  await waitForPendingSegmentDirectorItem(page, raw, 'director_tailframe_review', 3)
  expect(
    (await sessionActionItems(page, raw)).filter(
      (item) => item.kind === 'segment_video' && item.status === 'pending',
    ),
  ).toEqual([])
  await approveDirectorSegmentReview(page, raw, 'director_tailframe_review', 3)
  await submitSegmentVideo(page, 3, resolve(outDir, 'seg3.mp4'))
  await expect(page.getByText('已通过 3 / 总数 3')).toBeVisible({ timeout: 30_000 })

  // 三段全通过：挂出唯一一道交付待办，初始包产物就绪。
  const deliveryPending = await waitForPendingDirectorItem(page, raw, 'director_delivery')
  expect(deliveryPending.length).toBeGreaterThan(0)

  // --- 打包下载：把初始包下载下来，改一段 prompt 造成最终包 ---
  await page.getByRole('tab', { name: '产物' }).click()
  await expect(page.locator('[data-download="director/initial.mmxpack.zip"]')).toBeVisible({
    timeout: 30_000,
  })
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('[data-download="director/initial.mmxpack.zip"]').click(),
  ])
  const initialPack = testInfo.outputPath('initial.mmxpack.zip')
  await download.saveAs(initialPack)
  const finalPack = testInfo.outputPath('final.mmxpack.zip')
  makeFinalPack(initialPack, finalPack, 1)

  // --- 交付归档：成片 + 最终包 ---
  await page.getByRole('tab', { name: '交付' }).click()
  await expect(page.getByText('初始包＝计划，最终包＝结论', { exact: false })).toBeVisible()
  await page.locator('#delivery-film-upload').setInputFiles(resolve(outDir, 'film.mp4'))
  // 卡内一次只允许一个上传在进行：等成片上完再交包，否则第二个 change 会被丢掉。
  await expect(page.getByText('已选：').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('#delivery-film-upload')).toBeEnabled()
  await page.locator('#delivery-pack-upload').setInputFiles(finalPack)
  await expect(page.getByText('已选：')).toHaveCount(2, { timeout: 30_000 })
  const submitDelivery = page.getByRole('button', {
    name: '提交成片与最终包并归档',
  })
  await expect(submitDelivery).toBeEnabled({ timeout: 30_000 })
  await submitDelivery.click()

  // 归档完成：三件齐备 + 改写条数可见。
  await expect(page.getByText('已交付').first()).toBeVisible({ timeout: 30_000 })
  const result = page.locator('[data-delivery-result]')
  await expect(result).toContainText('final.mmxpack.zip')
  await expect(result).toContainText('final-film.json')
  await expect(result.locator('[data-delivery-detail]')).toContainText('改写账')
  await expect(result.locator('[data-delivery-detail]')).toContainText('1 行')

  // 产物分区：最终包可下载、成片记录是文本。
  await page.getByRole('tab', { name: '产物' }).click()
  await expect(page.locator('[data-download="director/final.mmxpack.zip"]')).toBeVisible()
  await expect(page.locator('[data-download="director/final-film.json"]')).toBeVisible()
})

// ---------------------------------------------------------------------------
// D8-8（#268）：r2v 复用 D7 的素材台账与素材循环
// ---------------------------------------------------------------------------

// 1×1 透明 PNG：服务端按魔数嗅探成 Picture（桩不读图）；每次追加一个唯一尾字节，
// 否则台账按内容判重、第 2 件会以 asset_duplicate 被拒——那不是被测的东西。
const R2V_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
)

function r2vPng(seed: number, filename: string) {
  return {
    name: filename,
    mimeType: 'image/png',
    buffer: Buffer.concat([R2V_PNG, Buffer.from([seed % 256])]),
  }
}

/** r2v 桩件：本段导出视频 + 整片视频，帧数从真实段表现算（单段 r2v 计划）。 */
function buildR2vVideos(outDir: string): { export: number; total: number } {
  mkdirSync(outDir, { recursive: true })
  const code = [
    'import json, sys',
    'from pathlib import Path',
    'from minimax_h3_prompt.api.fake_pipeline import director_plan, write_director_segment_video',
    'out = Path(sys.argv[1])',
    'plan = director_plan("r2v", 4.0)',
    'write_director_segment_video(out / "seg1.mp4", plan.segments[0].export_frames)',
    'write_director_segment_video(out / "film.mp4", plan.total_frames)',
    'print(json.dumps({"export": plan.segments[0].export_frames, "total": plan.total_frames}))',
  ].join('\n')
  const stdout = execFileSync(python, ['-c', code, outDir], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: resolve(repoRoot, 'src') },
    encoding: 'utf-8',
  })
  return JSON.parse(stdout.trim()) as { export: number; total: number }
}

test('导演台 r2v：零素材起跑 → 派生台账 → 素材循环（被拒重开）→ 规划/打包 → 段视频 → 交付', async ({
  page,
}, testInfo) => {
  // 素材循环 + 规划 + 打包 + 交付，比单页交互长得多。
  test.setTimeout(300_000)
  const outDir = testInfo.outputPath('r2v-assets')
  const frames = buildR2vVideos(outDir)
  expect(frames.total).toBe(frames.export)

  // --- 建会话：零素材直接起跑（2026-12-17 修正：与 ref 同口径，不再预上传）---
  await page.goto('/')
  await page.getByRole('button', { name: '新建会话' }).click()
  await page.locator('textarea[name="plot"]').fill('E2E 导演台 r2v 参考素材闭环')
  await page.getByRole('radio', { name: '导演台（director）' }).check()
  await page.locator('select[name="director_mode"]').selectOption('r2v')
  await page.locator('input[name="director_node_id"]').fill('e2e-node-268')
  await page.locator('input[name="duration"]').fill('4')
  // 成片画幅（#369）：r2v 在画布入口之后建的会话必须在建会话时就有答案，否则交付
  // 核对会按「读不到成片画幅」停下。9:16 的 720×1280 按 32 网格对齐后正是桩视频的
  // 736×1280（表单会当场说破这一点），对齐前后都不需要确认。
  await page.locator('select[name="canvas_ratio"]').selectOption('9:16')
  await page.locator('select[name="canvas_size"]').selectOption('720x1280')
  await expect(page.locator('[data-notice="canvas-snapped"]')).toContainText('736×1280')
  await page.getByRole('button', { name: '创建并开始' }).click()
  // 起步澄清（#339）：桩管线也会问，面板展开后跳过，创建照旧一步到位。
  await skipClarifications(page)
  await expect(page).toHaveURL(/\/sessions\/.+/)

  // --- 节点面板按导演台生成模式过滤（#437 retro / 用户 2026-12-19 实跑当场指出）---
  // r2v 不该出现首帧词/尾帧词那几格；r2v 自己的素材循环格必须在。
  const nodePanel = page.getByTestId('node-steps')
  await expect(nodePanel).toBeVisible({ timeout: 30_000 })
  await expect(nodePanel).not.toContainText('首尾帧提示词')
  await expect(nodePanel).not.toContainText('段首帧词')
  await expect(nodePanel).not.toContainText('段尾帧词')
  await expect(nodePanel.locator('[data-node="asset_write"]')).toHaveCount(1)

  // --- 素材分区：起跑前后都不该出现预上传框（旧方案已废弃）---
  await page.getByRole('tab', { name: '素材' }).click()
  await expect(page.locator('#asset-semantic-name')).toHaveCount(0)
  await expect(page.locator('#asset-upload')).toHaveCount(0)

  // --- 统一主干两卡：镜头审 → 词终审 → 派生素材清单直接进素材循环（无开场首帧待办）---
  await page.getByRole('tab', { name: '审查与待办' }).click()
  const shotApprove = page.getByRole('button', { name: '通过，开始逐镜写词' })
  await expect(shotApprove).toBeVisible({ timeout: 30_000 })
  await shotApprove.click()
  const promptApprove = page.getByRole('button', { name: '通过，交付' })
  await expect(promptApprove).toBeVisible({ timeout: 30_000 })
  await promptApprove.click()

  await expect(page.getByRole('heading', { name: /第 1 件素材图 · 桩素材1/ })).toBeVisible({
    timeout: 30_000,
  })
  await expect(page.getByRole('heading', { name: '提交开场首帧' })).toHaveCount(0)

  // 跨 job 累计（#437 retro）：续段/素材循环 job 开跑后，阶段 1 跑完的格子仍显示已完成
  // （旧口径每个 job.started 清零，面板只剩「续段执行」一格、进度 1/0 · 0%）。
  await expect(nodePanel.locator('[data-node="producer"]')).toHaveAttribute('data-state', 'done')
  await expect(nodePanel.locator('[data-node="mainstream_continue"]')).toHaveAttribute(
    'data-state',
    'done',
  )

  // 第 1 件被拒 → 同一位置重开 → 重交通过 → 第 2 件自动出现。
  await page.locator('#asset-image-file').setInputFiles(r2vPng(21, 'cat-try-1.png'))
  await page.getByRole('button', { name: '提交并校对' }).click()
  await expect(page.getByRole('heading', { name: '校对结论：不通过' })).toBeVisible({
    timeout: 30_000,
  })
  await page.locator('#asset-image-file').setInputFiles(r2vPng(22, 'cat-try-2.png'))
  await page.getByRole('button', { name: '提交并校对' }).click()
  await expect(page.getByRole('heading', { name: /第 2 件素材图 · 桩素材2/ })).toBeVisible({
    timeout: 30_000,
  })
  await page.locator('#asset-image-file').setInputFiles(r2vPng(23, 'lamp-try-1.png'))
  await page.getByRole('button', { name: '提交并校对' }).click()

  // --- 规划 / 打包：单段，段内素材子集只读可见（重编号后的 Picture 号 + 语义名）---
  await page.getByRole('tab', { name: '分段' }).click()
  await expect(page.getByText('已通过 0 / 总数 1')).toBeVisible({ timeout: 60_000 })
  await expect(page.locator('[data-segment-index="1"]')).toContainText('等待交视频')
  await expect(page.locator('[data-segment-index="1"] [data-segment-assets]')).toContainText(
    '桩素材1',
  )
  // 只读：段表里没有任何手填素材的入口。
  await expect(
    page
      .locator('[data-segment-index="1"] [data-segment-assets]')
      .locator('input, textarea, select'),
  ).toHaveCount(0)

  // --- 交本段视频 → 只剩交付 ---
  await submitSegmentVideo(page, 1, resolve(outDir, 'seg1.mp4'))
  await expect(page.getByText('已通过 1 / 总数 1')).toBeVisible({ timeout: 30_000 })

  // --- 打包下载 → 改一段 prompt 造成最终包 → 交付归档 ---
  await page.getByRole('tab', { name: '产物' }).click()
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('[data-download="director/initial.mmxpack.zip"]').click(),
  ])
  const initialPack = testInfo.outputPath('r2v-initial.mmxpack.zip')
  await download.saveAs(initialPack)
  const finalPack = testInfo.outputPath('r2v-final.mmxpack.zip')
  makeFinalPack(initialPack, finalPack, 0)

  await page.getByRole('tab', { name: '交付' }).click()
  await page.locator('#delivery-film-upload').setInputFiles(resolve(outDir, 'film.mp4'))
  await expect(page.getByText('已选：').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('#delivery-film-upload')).toBeEnabled()
  await page.locator('#delivery-pack-upload').setInputFiles(finalPack)
  await expect(page.getByText('已选：')).toHaveCount(2, { timeout: 30_000 })
  const submitDelivery = page.getByRole('button', {
    name: '提交成片与最终包并归档',
  })
  await expect(submitDelivery).toBeEnabled({ timeout: 30_000 })
  await submitDelivery.click()
  await expect(page.getByText('已交付').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-delivery-result]')).toContainText('final.mmxpack.zip')
})
