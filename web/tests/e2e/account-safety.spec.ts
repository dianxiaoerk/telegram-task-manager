import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Account, Session, Task } from '../../src/types'

async function enterDemo(page: Page) {
  await page.goto('/#/accounts')
  const health = await page.request.get('/api/health')
  expect(health.ok()).toBeTruthy()
  expect((await health.json()).mode).toBe('demo')
  await page.getByRole('button', { name: '进入演示工作台' }).click()
  await expect(page.getByRole('heading', { level: 1, name: '账号管理' })).toBeVisible()
  const session: Session = await (await page.request.get('/api/session')).json()
  expect(session.authenticated).toBe(true)
  expect(session.csrf_token).toBeTruthy()
  return {
    session,
    headers: { Origin: new URL(page.url()).origin, 'X-CSRF-Token': session.csrf_token! },
  }
}

for (const poll of [true, false]) {
  test(
    poll
      ? '账号删除确认冻结版本，轮询更新后要求重新确认'
      : '账号删除被版本冲突拒绝后不能在旧弹窗中刷新版本重试',
    async ({ page }) => {
      const { headers } = await enterDemo(page)
      const name = '账号删除测试 ' + crypto.randomUUID()
      const created = await page.request.post('/api/accounts/demo', { headers, data: { name } })
      expect(created.status()).toBe(201)
      const account: Account = await created.json()
      await page.reload()
      await page.getByRole('button', { name: '删除账号 ' + name, exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '删除账号', exact: true })
      const confirm = dialog.getByRole('button', { name: '确认删除账号', exact: true })
      await expect(confirm).toBeEnabled()
      if (!poll) {
        const listed = await (await page.request.get('/api/accounts')).json()
        await page.route('**/api/accounts', (route) => route.fulfill({ json: listed }))
      }
      const renamed = name + ' 新版'
      const updated = await page.request.patch('/api/accounts/' + account.id, {
        headers,
        data: { revision: 1, name: renamed },
      })
      expect(updated.status()).toBe(200)
      if (poll) {
        await expect(page.getByRole('heading', { name: renamed, exact: true })).toBeVisible({
          timeout: 10_000,
        })
      } else {
        await confirm.click()
        await expect(dialog.getByRole('alert')).toBeVisible()
      }
      await expect(confirm).toBeDisabled()
      await expect(dialog).toContainText('版本 1')
      await expect(dialog).toContainText(name)
      await expect(dialog).not.toContainText(renamed)
      await expect(dialog).toContainText('重新发起删除')
      await dialog.getByRole('button', { name: '保留账号' }).click()
      if (!poll) await page.unroute('**/api/accounts')
      await page.reload()
      await page.getByRole('button', { name: '删除账号 ' + renamed, exact: true }).click()
      await expect(dialog).toContainText('版本 2')
      await dialog.getByRole('button', { name: '确认删除账号', exact: true }).click()
      await expect(dialog).toBeHidden()
      const remaining = (await (await page.request.get('/api/accounts')).json()).items as Account[]
      expect(remaining.some((item) => item.id === account.id)).toBe(false)
    },
  )
}

test('删除关联任务后可在当前账号删除确认中重新检查保护', async ({ page }) => {
  const { headers } = await enterDemo(page)
  const createdAccount = await page.request.post('/api/accounts/demo', {
    headers,
    data: { name: '关联保护 ' + crypto.randomUUID() },
  })
  expect(createdAccount.status()).toBe(201)
  const account: Account = await createdAccount.json()
  const createdTask = await page.request.post('/api/tasks', {
    headers,
    data: {
      name: '关联任务 ' + crypto.randomUUID(),
      account_id: account.id,
      kind: 'sign',
      target: '@linked_bot',
      steps: [{ type: 'send', text: '/start' }],
    },
  })
  expect(createdTask.status()).toBe(201)
  const task: Task = await createdTask.json()

  await page.reload()
  await page.getByRole('button', { name: '删除账号 ' + account.name, exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '删除账号', exact: true })
  const confirm = dialog.getByRole('button', { name: '确认删除账号', exact: true })
  await expect(confirm).toBeDisabled()
  await expect(dialog).toContainText('仍有 1 项任务使用此账号')

  const deleted = await page.request.delete(`/api/tasks/${task.id}`, {
    headers,
    data: { revision: 1 },
  })
  expect(deleted.status()).toBe(200)
  await dialog.getByRole('button', { name: '重新检查关联任务' }).click()
  await expect(confirm).toBeEnabled()
  await confirm.click()
  await expect(dialog).toBeHidden()
  const remaining = (await (await page.request.get('/api/accounts')).json()).items as Account[]
  expect(remaining.some((item) => item.id === account.id)).toBe(false)
})
