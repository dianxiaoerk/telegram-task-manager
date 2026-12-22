import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Session, Task } from '../../src/types'

// This suite uses the running demo API through Vite; no route interception or API mocks.
async function login(page: Page) {
  await page.goto('/')
  const health = await (await page.request.get('/api/health')).json()
  expect(health.mode, '只允许连接 demo 后端').toBe('demo')
  await page.getByRole('button', { name: '进入演示工作台' }).click()
  await expect(page.getByRole('heading', { level: 1, name: '工作概览', exact: true })).toBeVisible()
  await expect(page.locator('.topbar').getByText('演示环境')).toBeVisible()
}
async function overflow(page: Page) {
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  ).toBeLessThanOrEqual(1)
  const openDialog = page.locator('dialog[open]')
  if (await openDialog.count())
    expect(
      await openDialog.evaluate((element) => element.scrollWidth - element.clientWidth),
    ).toBeLessThanOrEqual(1)
}
async function createAccount(page: Page, name: string) {
  await page.goto('/accounts')
  await page.getByRole('button', { name: '添加演示账号', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '添加演示账号' })
  await dialog.getByLabel('账号名称').fill(name)
  await dialog.getByRole('button', { name: '添加演示账号', exact: true }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}
async function beginTask(
  page: Page,
  name: string,
  account: string,
  kind: 'sign' | 'monitor' | 'reply' = 'sign',
) {
  await page.goto('/tasks')
  await page.getByRole('button', { name: '新建任务', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '自定义任务' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('任务名称 *').fill(name)
  if (kind !== 'sign')
    await dialog.getByRole('radio', { name: kind === 'monitor' ? /消息监听/ : /自动回复/ }).check()
  await dialog.getByLabel('执行账号 *').selectOption({ label: account })
  await dialog.getByLabel('目标对话 *').fill(`@e2e_${kind}_bot`)
  return dialog
}
async function saveTask(page: Page) {
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: '预览任务摘要' }).click()
  await expect(dialog.getByText(/保存后任务即为启用状态/)).toBeVisible()
  await dialog.getByRole('button', { name: '确认保存', exact: true }).click()
  await expect(dialog).not.toBeVisible()
  await expect(page.locator('.task-detail')).toBeVisible()
  const url = new URL(page.url())
  expect(url.pathname).toBe('/tasks')
  expect(url.hash).toBe('')
  const taskId = url.searchParams.get('task')!
  expect(taskId).toBeTruthy()
  return taskId
}

test('真实后端：创建、编辑、revision 冲突、toggle、预览执行与逐步动作', async ({
  page,
}, testInfo) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await login(page)
  const suffix = `${testInfo.project.name}-${Date.now()}`
  const accountName = `E2E 账号 ${suffix}`
  await createAccount(page, accountName)
  const name = `E2E 签到 ${suffix}`
  const dialog = await beginTask(page, name, accountName)
  await dialog.getByLabel('消息内容', { exact: true }).fill('/checkin')
  await overflow(page)
  const taskId = await saveTask(page)
  await page.goto(`/tasks/${taskId}`)
  expect((await page.reload())?.status()).toBe(200)
  await expect(page.locator('#task-detail-title')).toHaveText(name)
  await expect(page.locator('link[rel="icon"]')).toHaveAttribute('href', '/favicon.svg')
  let detail = page.locator('.task-detail')
  await detail.getByRole('switch', { name: `停用任务 ${name}` }).click()
  await expect(detail.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
  await detail.getByRole('switch', { name: `启用任务 ${name}` }).click()
  await expect(detail.getByRole('switch')).toHaveAttribute('aria-checked', 'true')
  await detail.getByRole('button', { name: '编辑配置' }).click()
  const editor = page.getByRole('dialog')
  const edited = `${name} · 已编辑`
  await editor.getByLabel('任务名称 *').fill(edited)
  // Create a real concurrent revision on the same demo backend while inputs remain open.
  const session: Session = await (await page.request.get('/api/session')).json()
  const tasks = (await (await page.request.get('/api/tasks')).json()) as { items: Task[] }
  const current = tasks.items.find((item) => item.id === taskId)!
  const changed = await page.request.patch(`/api/tasks/${taskId}`, {
    headers: { 'X-CSRF-Token': session.csrf_token!, Origin: new URL(page.url()).origin },
    data: { revision: current.revision, name: `${name} · 外部更新` },
  })
  expect(changed.ok()).toBeTruthy()
  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/tasks' && response.request().method() === 'GET',
  )
  await expect(editor.getByLabel('任务名称 *')).toHaveValue(edited)
  await editor.getByRole('button', { name: '预览任务摘要' }).click()
  await editor.getByRole('button', { name: '确认保存', exact: true }).click()
  await expect(editor.getByText('数据已发生变化')).toBeVisible()
  await editor.getByRole('button', { name: '重新加载版本，保留我的输入' }).click()
  await expect(editor.getByLabel('任务名称 *')).toHaveValue(edited)
  await editor.getByRole('button', { name: '预览任务摘要' }).click()
  await editor.getByRole('button', { name: '确认保存', exact: true }).click()
  await expect(editor).not.toBeVisible()
  detail = page.locator('.task-detail')
  await expect(detail.getByRole('heading', { name: edited, exact: true }).first()).toBeVisible()
  await expect(page).toHaveURL(`/tasks?task=${taskId}`)
  await page.reload()
  await expect(page.locator('#task-detail-title')).toHaveText(edited)
  await detail.getByRole('button', { name: '执行一次' }).click()
  const confirmation = page.getByRole('dialog', { name: '确认本次执行' })
  await expect(
    confirmation.getByText('演示环境：只调用虚拟客户端，不发送真实 Telegram 消息。'),
  ).toBeVisible()
  await overflow(page)
  await confirmation.getByRole('button', { name: '确认执行', exact: true }).click()
  const run = page.getByRole('dialog', { name: '执行详情' })
  await expect(run.getByText('逐步动作')).toBeVisible()
  await expect(run.locator('.run-detail-status').getByText('已提交')).toBeVisible({
    timeout: 12_000,
  })
  await expect(
    run.locator('.action-timeline').getByText('发送消息', { exact: false }).first(),
  ).toBeVisible()
  const runId = new URL(page.url()).searchParams.get('run')
  expect(runId).toBeTruthy()
  await page.goto(`/runs/${runId}`)
  expect((await page.reload())?.status()).toBe(200)
  await expect(run.getByText('逐步动作')).toBeVisible()
  await overflow(page)
  await page.screenshot({ path: testInfo.outputPath('run-detail.png'), fullPage: true })
  await page.keyboard.press('Escape')
  await expect(run).not.toBeVisible()
  await page.goto('/overview')
  await expect(page.getByRole('heading', { name: '最近的执行' })).toBeVisible()
  if (testInfo.project.name === 'mobile')
    await expect(
      page
        .getByRole('navigation', { name: '移动端主导航' })
        .getByRole('link', { name: '概览', exact: true }),
    ).toHaveAttribute('aria-current', 'page')
  await page.screenshot({ path: testInfo.outputPath('overview.png'), fullPage: true })
  await overflow(page)
  expect(errors).toEqual([])
})

test('真实后端：监听试算、带 sender 的虚拟消息、回复立即撤回、删除保护', async ({
  page,
}, testInfo) => {
  await login(page)
  const suffix = `${testInfo.project.name}-${Date.now()}`
  const account = `E2E 事件账号 ${suffix}`
  await createAccount(page, account)
  const monitor = await beginTask(page, `E2E 监听 ${suffix}`, account, 'monitor')
  await monitor.getByLabel('正文包含', { exact: true }).fill('开始领取')
  await monitor.getByLabel('指定发送者').fill('@example_bot')
  await monitor.getByLabel('消息内容', { exact: true }).fill('收到事件')
  await saveTask(page)
  const detail = page.locator('.task-detail')
  await expect(detail.getByRole('button', { name: '执行一次' })).toHaveCount(0)
  await detail.getByRole('button', { name: '匹配试算' }).click()
  const simulator = page.getByRole('dialog', { name: '消息匹配实验室' })
  await simulator.getByLabel('消息正文').fill('现在开始领取')
  await simulator.getByLabel('发送者（可选）').fill('@example_bot')
  await simulator.getByRole('button', { name: '只试算匹配' }).click()
  await expect(simulator.getByText('匹配成功', { exact: true })).toBeVisible()
  await simulator.getByRole('button', { name: '投递虚拟消息' }).click()
  await expect(simulator.getByText('虚拟消息已匹配，服务已返回执行记录。')).toBeVisible()
  await overflow(page)
  await page.keyboard.press('Escape')
  const reply = await beginTask(page, `E2E 回复 ${suffix}`, account, 'reply')
  await reply.getByLabel('回复内容 *').fill('自动回复测试')
  await reply.getByLabel('自动撤回（秒）').fill('0')
  await reply.getByRole('button', { name: '预览任务摘要' }).click()
  await expect(reply.getByText(/0 秒后撤回（立即撤回）/)).toBeVisible()
  await reply.getByRole('button', { name: '确认保存' }).click()
  await expect(reply).not.toBeVisible()
  await expect(detail.locator('#task-detail-title')).toHaveText(`E2E 回复 ${suffix}`)
  await detail.getByRole('button', { name: '匹配试算' }).click()
  await simulator.getByLabel('消息正文').fill('模拟来信')
  await simulator.getByRole('button', { name: '投递虚拟消息' }).click()
  await simulator.getByRole('button', { name: '查看本次执行' }).click()
  const receipt = page.getByRole('dialog', { name: '执行详情' })
  await expect(receipt.getByText('已撤回', { exact: true })).toBeVisible({ timeout: 12_000 })
  await expect(receipt.getByText(/计划撤回时间/)).toBeVisible()
  await overflow(page)
  await receipt.screenshot({ path: testInfo.outputPath('retraction.png') })
  await receipt.getByRole('button', { name: '关闭', exact: true }).last().click()
  await page.goto('/accounts')
  await page.getByRole('button', { name: `删除账号 ${account}`, exact: true }).click()
  const protect = page.getByRole('dialog', { name: '删除账号' })
  await expect(protect.getByText('这个账号受到删除保护')).toBeVisible()
  await expect(protect.getByRole('button', { name: '确认删除账号' })).toBeDisabled()
  await overflow(page)
})

test('真实后端：模拟扫码、五项移动导航、暗色主题、可见页布局与 reduced motion', async ({
  page,
}, testInfo) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await login(page)
  await page.goto('/accounts')
  await page.getByRole('button', { name: '模拟扫码连接', exact: true }).click()
  const qr = page.getByRole('dialog', { name: '模拟扫码连接' })
  await expect(qr.getByText(/不生成真实二维码/)).toBeVisible()
  await expect(qr.locator('img')).toHaveCount(0)
  await expect(qr.getByRole('heading', { name: '虚拟账号，已准备就绪' })).toBeVisible({
    timeout: 12_000,
  })
  await overflow(page)
  await qr.getByRole('button', { name: '完成', exact: true }).click()
  for (const route of ['tasks', 'accounts', 'runs', 'settings']) {
    await page.goto(`/${route}`)
    await expect(page.locator('.page-heading h1')).toBeVisible()
    if (testInfo.project.name === 'mobile') {
      await expect
        .poll(async () => (await page.locator('.page-heading h1').boundingBox())?.y ?? 0)
        .toBeGreaterThanOrEqual(56)
    }
    await overflow(page)
  }
  // Toggle dark theme and verify persistence & clean rendering
  await page.getByRole('button', { name: '切换暗色主题' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await overflow(page)
  await page.getByRole('button', { name: '切换浅色主题' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
  if (testInfo.project.name === 'mobile') {
    const navigation = page.getByRole('navigation', { name: '移动端主导航' })
    await expect(navigation.locator('a')).toHaveCount(5)
    for (const element of await navigation.locator('a').all()) {
      const rect = await element.boundingBox()
      expect(rect!.height).toBeGreaterThanOrEqual(44)
      expect(rect!.width).toBeGreaterThanOrEqual(44)
    }
    await navigation.getByRole('link', { name: '记录', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: '运行记录' })).toBeVisible()
    await navigation.getByRole('link', { name: '设置', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: '工作空间设置' })).toBeVisible()
    await page.setViewportSize({ width: 375, height: 812 })
    await overflow(page)
    await page.screenshot({ path: testInfo.outputPath('mobile-settings-375.png'), fullPage: true })
    await page.setViewportSize({ width: 812, height: 375 })
    await overflow(page)
  }
  await page.goto('/tasks')
  await page.screenshot({ path: testInfo.outputPath('tasks.png'), fullPage: true })
})
