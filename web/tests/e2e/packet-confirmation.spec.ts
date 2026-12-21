import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function openFixture(page: Page) {
  const health = await (await page.request.get('/api/health')).json()
  expect(health.mode).toBe('demo')
  await page.goto('/#/tasks')
  await page.getByRole('button', { name: '进入演示工作台' }).click()
  await expect(page.getByRole('heading', { name: '任务中心' })).toBeVisible()
  // Test the live-only surfaces against fabricated capabilities and a local demo server.
  await page.route('**/api/session', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ json: { ...(await response.json()), mode: 'live' } })
  })
  await page.route('**/api/settings', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    await route.fulfill({
      json: {
        ...data,
        mode: 'live',
        capabilities: { ...data.capabilities, ai: true },
        ai: {
          host: 'quiz.example.invalid',
          model: 'test',
          configured: true,
          vision: true,
          timeout: 15,
        },
      },
    })
  })
}

test('AI 普通题按任务启用，修改领取按钮不清除答题方式，预览不调用模型', async ({ page }) => {
  await openFixture(page)
  const calls: string[] = []
  await page.route('**/api/ai/**', (route) => {
    calls.push(route.request().url())
    return route.abort()
  })
  await page.route('**/api/runs/pending-apps', (route) => route.fulfill({ json: { items: [] } }))
  await page.reload()
  await page.getByRole('button', { name: '新建任务', exact: true }).click()
  await page.getByRole('button', { name: '群组抢红包', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: /学习打卡群/ }).click()
  await dialog.getByRole('button', { name: '下一步' }).click()
  await dialog.getByRole('radio', { name: '自动识别' }).check()
  await expect(dialog.getByRole('radio', { name: '本地算术' })).toBeChecked()
  await dialog.locator('#task-packet_bot').fill('@test_packet_bot')
  await dialog.getByRole('radio', { name: 'AI 文字和图片题' }).check()
  await dialog.getByLabel('领取按钮文字 *', { exact: true }).fill('抢一个')
  await expect(dialog.getByText('quiz.example.invalid', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '预览任务摘要' }).click()
  await expect(dialog.getByText(/第三方 AI 将收到/)).toContainText('题图')
  await dialog.getByRole('button', { name: '返回编辑' }).click()
  await expect(dialog.getByRole('radio', { name: 'AI 文字和图片题' })).toBeChecked()
  expect(calls).toEqual([])
})

test('小程序须点确认才打开，延迟响应期间保留弹窗且不向真实站点发请求', async ({
  page,
  context,
}) => {
  await openFixture(page)
  let opened = 0
  let resolveRequest: () => void
  const wait = new Promise<void>((done) => {
    resolveRequest = done
  })
  const app = {
    run_id: 'test-run',
    request_id: 'test-confirm',
    task_name: '群活动',
    bot: '777',
    username: 'fixture_bot',
    origin: 'https://app.example.invalid',
    telegram: false,
    expires_at: '2030-01-01T00:00:00Z',
  }
  const run = {
    id: app.run_id,
    task_id: 'fixture-task',
    task_name: app.task_name,
    account_name: '测试账号',
    kind: 'monitor',
    trigger: 'event',
    status: 'running',
    created_at: '2026-12-18T00:00:00Z',
    target: '-1000000000123',
    task_revision: 1,
  }
  await page.route('**/api/runs/pending-apps', (route) =>
    route.fulfill({ json: { items: opened ? [] : [app] } }),
  )
  await page.route('**/api/runs/test-run', (route) =>
    route.fulfill({
      json: {
        run: { ...run, status: opened ? 'submitted' : 'running' },
        actions: [],
        retractions: [],
        mini_app: opened ? undefined : app,
      },
    }),
  )
  await page.route('**/api/runs/test-run/open-app', async (route) => {
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataJSON()).toEqual({ request_id: app.request_id })
    opened++
    await wait
    await route.fulfill({ json: { url: app.origin + '/test' } })
  })
  await context.route('https://app.example.invalid/**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: '<h1>Fixture mini app</h1>',
    }),
  )
  await page.reload()
  await page.getByRole('button', { name: /查看入口/ }).click()
  const dialog = page.getByRole('dialog', { name: '执行详情' })
  await expect(dialog.getByText(/@fixture_bot/)).toBeVisible()
  expect(opened).toBe(0)
  const openedTab = context.waitForEvent('page')
  await dialog.getByRole('button', { name: '确认打开小程序' }).click()
  const tab = await openedTab
  await expect.poll(() => opened).toBe(1)
  await expect(dialog.getByRole('button', { name: '关闭弹窗' })).toBeDisabled()
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')))
  resolveRequest!()
  await expect(tab.getByRole('heading', { name: 'Fixture mini app' })).toBeVisible()
  expect(await tab.evaluate(() => window.opener === null)).toBe(true)
  await tab.close()
  await expect(dialog.getByRole('button', { name: '确认打开小程序' })).toHaveCount(0)
  expect(opened).toBe(1)
})
