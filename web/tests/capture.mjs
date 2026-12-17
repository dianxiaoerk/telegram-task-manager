import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { chromium, expect } from '@playwright/test'

const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:20225'
if (new URL(baseURL).hostname !== '127.0.0.1') throw new Error('截图只允许连接本机演示服务')
const output = resolve('test-results/review')
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-gpu'] })
try {
  for (const [name, viewport] of [
    ['desktop', { width: 1440, height: 1000 }],
    ['mobile', { width: 375, height: 812 }],
  ]) {
    const context = await browser.newContext({
      baseURL,
      viewport,
      deviceScaleFactor: 1,
      reducedMotion: 'reduce',
      ...(name === 'mobile' ? { isMobile: true, hasTouch: true } : {}),
    })
    const page = await context.newPage()
    await page.goto('/')
    expect((await (await page.request.get('/api/health')).json()).mode).toBe('demo')
    const capture = async (label) => {
      await page.evaluate(async () => {
        await document.fonts.ready
        await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      })
      await page.mouse.move(1, 1)
      await page.screenshot({
        path: resolve(output, `${name}-${label}.png`),
        fullPage: false,
        animations: 'disabled',
        scale: 'css',
      })
    }
    await expect(page.getByRole('button', { name: '进入演示工作台' })).toBeVisible()
    await capture('login')
    await page.getByRole('button', { name: '进入演示工作台' }).click()
    await expect(page.locator('.activity-list')).toBeVisible()
    await capture('overview')
    await page.goto('/#/tasks')
    await expect(page.locator('.task-row').first()).toBeVisible()
    await capture('tasks')
    await page.locator('.task-open').first().click()
    await expect(page.locator('.task-detail h2').first()).toBeVisible()
    await capture('task-detail')
    await page.locator('.task-detail').getByRole('button', { name: '编辑配置' }).click()
    await expect(page.getByRole('dialog').getByLabel('任务名称 *')).toBeVisible()
    await capture('task-editor')
    await page.keyboard.press('Escape')
    await page.goto('/#/settings')
    await expect(page.locator('.settings-facts')).toBeVisible()
    await capture('settings')
    console.log(`${name}: 已保存 6 张视口截图`)
    await context.close()
  }
} finally {
  await browser.close()
}
console.log(output)
