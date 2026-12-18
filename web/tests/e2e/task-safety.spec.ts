import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Account, Items, Session, Task } from '../../src/types'

async function setup(page: Page) {
  await page.goto('/#/tasks')
  expect((await (await page.request.get('/api/health')).json()).mode).toBe('demo')
  await page.getByRole('button', { name: '进入演示工作台' }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务中心' })).toBeVisible()
  const session: Session = await (await page.request.get('/api/session')).json()
  expect(session.authenticated).toBe(true)
  expect(session.csrf_token).toBeTruthy()
  const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': session.csrf_token! }
  const created = await page.request.post('/api/accounts/demo', {
    headers,
    data: { name: `任务回归 ${crypto.randomUUID()}` },
  })
  expect(created.status()).toBe(201)
  const account: Account = await created.json()
  const name = `测试任务 ${account.id}`
  const dialog = page.getByRole('dialog')
  const readTasks = async () => {
    const data: Items<Task> = await (await page.request.get('/api/tasks')).json()
    return data.items.filter((item) => item.account_id === account.id)
  }
  const openExisting = async (initial: Partial<Task> = {}) => {
    const response = await page.request.post('/api/tasks', {
      headers,
      data: {
        name,
        account_id: account.id,
        kind: 'sign',
        target: '@original_bot',
        steps: [{ type: 'send', text: '/start' }],
        ...initial,
      },
    })
    expect(response.status()).toBe(201)
    const task: Task = await response.json()
    await page.goto(`/#/tasks?task=${task.id}`)
    await page.reload()
    await expect(page.locator('#task-detail-title')).toHaveText(name)
    return async (changes: Partial<Task>) => {
      const update = await page.request.patch(`/api/tasks/${task.id}`, {
        headers,
        data: { revision: task.revision, ...changes },
      })
      expect(update.status()).toBe(200)
      task.revision = (await update.json()).revision
    }
  }
  const openNew = async () => {
    await page.reload()
    await page.getByRole('button', { name: '新建任务', exact: true }).click()
    await dialog.getByRole('button', { name: '自定义任务' }).click()
    await dialog.getByLabel('任务名称 *').fill(name)
    await dialog.getByLabel('执行账号 *').selectOption(account.id)
    await dialog.getByLabel('目标对话 *').fill('@original_bot')
    await dialog.getByLabel('消息内容', { exact: true }).fill('/start')
  }
  const preview = dialog.getByRole('button', { name: '预览任务摘要' })
  const save = dialog.getByRole('button', { name: '确认保存', exact: true })
  return { dialog, openExisting, openNew, preview, save, readTasks }
}

test('创建成功但响应断开时，重新确认只保存同一个任务', async ({ page }) => {
  const { dialog, openNew, preview, save, readTasks } = await setup(page)
  await openNew()
  await dialog.getByText('每天在指定时间运行').click()
  await preview.click()
  const keys: (string | undefined)[] = []
  // Forward the real write, then lose only its first response.
  await page.route('**/api/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length > 1) return route.continue()
    const response = await route.fetch({ maxRetries: 0 })
    expect(response.status()).toBe(201)
    await route.abort('connectionreset')
  })
  await save.click()
  await expect(dialog.getByRole('alert').first()).toBeVisible()
  const [created] = await readTasks()
  await save.click()
  await expect(dialog).toBeHidden()
  expect(keys[0]).toMatch(/^[a-zA-Z0-9_-]{8,128}$/)
  expect(keys).toEqual([keys[0], keys[0]])
  expect((await readTasks()).map((item) => item.id)).toEqual([created.id])
})

test('创建遭网关拒绝可以纠正目标，重新预览后使用新的幂等键', async ({ page }) => {
  const { dialog, openNew, preview, save, readTasks } = await setup(page)
  await openNew()
  const keys: (string | undefined)[] = []
  await page.route('**/api/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length > 1) return route.continue()
    await route.fulfill({
      status: 409,
      json: { error: { code: 'gateway_rejected', message: '无法访问目标对话' } },
    })
  })
  await preview.click()
  await save.click()
  await expect(dialog.getByRole('alert')).toContainText('无法访问目标对话')
  await expect(dialog).not.toContainText('数据已发生变化')
  await expect(dialog).not.toContainText('重新加载版本')
  await expect(dialog.getByLabel('目标对话 *')).toHaveValue('@original_bot')
  await dialog.getByLabel('目标对话 *').fill('@fixed_bot')
  await preview.click()
  await expect(dialog).not.toContainText('无法访问目标对话')
  await save.click()
  await expect(dialog).toBeHidden()
  expect(keys).toHaveLength(2)
  for (const key of keys) expect(key).toMatch(/^[a-zA-Z0-9_-]{8,128}$/)
  expect(keys[1]).not.toBe(keys[0])
  expect(await readTasks()).toMatchObject([{ target: '@fixed_bot' }])
})

test('HTTP 环境缺少 randomUUID 时仍能添加步骤、重试创建和编辑', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(crypto, 'randomUUID', { value: undefined })
  })
  const { dialog, openNew, preview, save, readTasks } = await setup(page)
  await openNew()
  await dialog.getByRole('button', { name: '添加步骤' }).click()
  await dialog.getByLabel('消息内容', { exact: true }).nth(1).fill('/second')
  await preview.click()
  const keys: (string | undefined)[] = []
  await page.route('**/api/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length === 1) return route.abort('connectionreset')
    await route.continue()
  })
  await save.click()
  await expect(dialog.getByRole('alert').first()).toBeVisible()
  await save.click()
  await expect(dialog).toBeHidden()
  expect(keys[0]).toMatch(/^[a-zA-Z0-9_-]{8,128}$/)
  expect(keys).toEqual([keys[0], keys[0]])
  expect(await readTasks()).toHaveLength(1)
  await page.getByRole('button', { name: '编辑配置' }).click()
  await dialog.getByRole('button', { name: '高级步骤' }).click()
  const messages = dialog.getByLabel('消息内容', { exact: true })
  await expect(messages.first()).toHaveValue('/start')
  await expect(messages.nth(1)).toHaveValue('/second')
})

test('断线后返回编辑再预览，相同请求体沿用原幂等键', async ({ page }) => {
  const { dialog, openNew, preview, save, readTasks } = await setup(page)
  await openNew()
  const keys: (string | undefined)[] = []
  await page.route('**/api/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length === 1) return route.abort('connectionreset')
    await route.continue()
  })
  await preview.click()
  await save.click()
  await expect(dialog.getByRole('alert').first()).toBeVisible()
  await dialog.getByRole('button', { name: '返回编辑' }).click()
  await dialog.getByLabel('目标对话 *').fill(' @original_bot ')
  await preview.click()
  await save.click()
  await expect(dialog).toBeHidden()
  expect(keys[0]).toMatch(/^[a-zA-Z0-9_-]{8,128}$/)
  expect(keys).toEqual([keys[0], keys[0]])
  expect(await readTasks()).toHaveLength(1)
})

test('改名冲突重新预览时保留另一窗口的停用、目标和步骤', async ({ page }) => {
  const { dialog, openExisting, preview, save, readTasks } = await setup(page)
  const change = await openExisting()
  await page.getByRole('button', { name: '编辑配置' }).click()
  await dialog.getByLabel('任务名称 *').fill('本地改名')
  const remote = {
    enabled: false,
    target: '@updated_bot',
    steps: [{ type: 'send' as const, text: '/updated' }],
  }
  await change(remote)
  await preview.click()
  await save.click()
  await dialog.getByRole('button', { name: '重新加载版本，保留我的输入' }).click()
  await expect(preview).toBeEnabled()
  await preview.click()
  await expect(dialog.getByText('@updated_bot', { exact: true })).toBeVisible()
  await expect(dialog.getByText('停用', { exact: true })).toBeVisible()
  const patch = page.waitForRequest((request) => request.method() === 'PATCH')
  await save.click()
  await expect(dialog).toBeHidden()
  expect((await patch).postDataJSON()).toEqual({ revision: 2, name: '本地改名' })
  expect((await readTasks())[0]).toMatchObject({ ...remote, revision: 3, name: '本地改名' })
})

test('编辑遇到网关拒绝可直接改，revision_conflict 则必须加载新版本', async ({ page }) => {
  const { dialog, openExisting, preview, save, readTasks } = await setup(page)
  const change = await openExisting()
  await page.getByRole('button', { name: '编辑配置' }).click()
  const target = dialog.getByLabel('目标对话 *')
  const reload = dialog.getByRole('button', { name: '重新加载版本，保留我的输入' })
  const rejectPatch = (code: string, message: string) =>
    page.route(
      '**/api/tasks/*',
      (route) => route.fulfill({ status: 409, json: { error: { code, message } } }),
      { times: 1 },
    )

  await target.fill('@rejected_bot')
  await rejectPatch('gateway_rejected', '请检查目标')
  await preview.click()
  await save.click()
  await expect(dialog.getByRole('alert')).toContainText('请检查目标')
  await expect(reload).toHaveCount(0)
  await expect(preview).toBeEnabled()
  await target.fill('@fixed_bot')
  await change({ enabled: false })
  await rejectPatch('revision_conflict', '请刷新版本')
  await preview.click()
  await save.click()
  await expect(preview).toBeDisabled()
  await reload.click()
  await preview.click()
  await expect(dialog.getByText('停用', { exact: true })).toBeVisible()
  await save.click()
  await expect(dialog).toBeHidden()
  expect((await readTasks())[0]).toMatchObject({
    target: '@fixed_bot',
    enabled: false,
    revision: 3,
  })
})

test('同字段冲突提示具体字段，连续冲突以最近加载的版本合并', async ({ page }) => {
  const { dialog, openExisting, preview, save, readTasks } = await setup(page)
  const change = await openExisting()
  await page.getByRole('button', { name: '编辑配置' }).click()
  await dialog.getByLabel('任务名称 *').fill('本地改名')
  await change({ name: '外部改名', target: '@second_bot' })
  const reload = dialog.getByRole('button', { name: '重新加载版本，保留我的输入' })
  await preview.click()
  await save.click()
  await reload.click()
  await expect(dialog.getByRole('alert')).toContainText('任务名称')
  await expect(dialog.getByLabel('任务名称 *')).toHaveValue('本地改名')
  await expect(dialog.getByLabel('目标对话 *')).toHaveValue('@second_bot')
  await dialog.getByLabel('任务名称 *').fill('外部改名')
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await expect(dialog).toContainText('已合并版本 2 的改动')
  await dialog.getByLabel('任务名称 *').fill('本地改名')
  await expect(dialog.getByRole('alert')).toContainText('任务名称')
  await expect(save).toHaveCount(0)
  await change({ enabled: false, target: '@third_bot' })
  await preview.click()
  await expect(dialog.getByRole('alert')).toContainText('任务名称')
  await save.click()
  await reload.click()
  await expect(dialog.getByLabel('目标对话 *')).toHaveValue('@third_bot')
  await preview.click()
  await expect(dialog.getByText('停用', { exact: true })).toBeVisible()
  await save.click()
  await expect(dialog).toBeHidden()
  expect((await readTasks())[0]).toMatchObject({
    revision: 4,
    name: '本地改名',
    target: '@third_bot',
    enabled: false,
  })
})

test('合并回复任务时保留匹配规则和回复设置中各自修改的子字段', async ({ page }) => {
  const { dialog, openExisting, preview, save, readTasks } = await setup(page)
  const change = await openExisting({
    kind: 'reply',
    steps: [],
    reply: { text: '原回复', daily_limit: 1, retract_after: null },
  })
  await page.getByRole('button', { name: '编辑配置' }).click()
  await dialog.getByLabel('回复内容 *').fill('新回复')
  await dialog.getByLabel('正文包含', { exact: true }).fill('开始')
  await change({
    reply: { text: '原回复', daily_limit: 3, retract_after: 0 },
    match: { include: [], exclude: ['停止'], buttons: [], sender: '@other_bot' },
  })
  await preview.click()
  await save.click()
  await dialog.getByRole('button', { name: '重新加载版本，保留我的输入' }).click()
  await expect(dialog.getByLabel('每日回复上限')).toHaveValue('3')
  await expect(dialog.getByLabel('正文排除')).toHaveValue('停止')
  await preview.click()
  await save.click()
  await expect(dialog).toBeHidden()
  expect((await readTasks())[0]).toMatchObject({
    reply: { text: '新回复', daily_limit: 3, retract_after: 0 },
    match: { include: ['开始'], exclude: ['停止'], buttons: [], sender: '@other_bot' },
  })
})

test('删除时后端返回版本冲突不能在原弹窗重试', async ({ page }) => {
  const { dialog, openExisting, readTasks } = await setup(page)
  const change = await openExisting()
  await page.getByRole('button', { name: '删除任务', exact: true }).click()
  const confirm = dialog.getByRole('button', { name: '确认删除', exact: true })
  await page.route('**/api/tasks/*', async (route) => {
    if (route.request().method() === 'DELETE') await change({ target: '@newer_bot' })
    await route.continue()
  })
  const pending = page.waitForRequest((request) => request.method() === 'DELETE')
  await confirm.click()
  expect((await pending).postDataJSON()).toEqual({ revision: 1 })
  await expect(dialog.getByRole('alert')).toBeVisible()
  await expect(confirm).toBeDisabled()
  await expect(dialog).toContainText('@original_bot')
  await dialog.getByRole('button', { name: '保留任务' }).click()
  expect((await readTasks())[0]).toMatchObject({ revision: 2, target: '@newer_bot' })
})

test('轮询发现删除对象变更时拒绝沿用旧确认，重新打开才可删新版', async ({ page }) => {
  const { dialog, openExisting, readTasks } = await setup(page)
  const change = await openExisting()
  const open = page.getByRole('button', { name: '删除任务', exact: true })
  const confirm = dialog.getByRole('button', { name: '确认删除', exact: true })
  await open.click()
  await change({ target: '@updated_bot' })
  await expect(page.locator('.detail-heading .badge').last()).toHaveText('版本 2', {
    timeout: 10_000,
  })
  await expect(confirm).toBeDisabled()
  await expect(dialog).toContainText('版本 1')
  await expect(dialog).toContainText('@original_bot')
  await dialog.getByRole('button', { name: '保留任务' }).click()
  expect((await readTasks())[0]).toMatchObject({ revision: 2, target: '@updated_bot' })
  await open.click()
  await expect(dialog).toContainText('版本 2')
  await expect(dialog).toContainText('@updated_bot')
  await confirm.click()
  await expect(dialog).toBeHidden()
  expect(await readTasks()).toEqual([])
})

test('同位置连续点按预览不会保存，仍可用键盘确认', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile', '需要触摸屏')
  await page.setViewportSize({ width: 390, height: 664 })
  const { dialog, openNew, preview, save, readTasks } = await setup(page)
  await openNew()
  await dialog.getByRole('radio', { name: /消息监听/ }).check()
  await preview.scrollIntoViewIfNeeded()
  const box = (await preview.boundingBox())!
  const tap = () => page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2)
  await tap()
  await expect(save).toBeVisible()
  await page.waitForTimeout(140)
  await tap()
  await expect(save).toBeEnabled()
  await expect(dialog.getByRole('status')).toContainText('连续点按已忽略')
  expect(await readTasks()).toEqual([])
  await save.focus()
  await page.keyboard.press('Enter')
  await expect(dialog).toBeHidden()
  expect(await readTasks()).toHaveLength(1)
})
