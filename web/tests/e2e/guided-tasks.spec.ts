import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Account, Session, Task } from '../../src/types'

async function workspace(page: Page) {
  await page.goto('/tasks')
  expect((await (await page.request.get('/api/health')).json()).mode).toBe('demo')
  await page.getByRole('button', { name: '进入演示工作台' }).click()
  await expect(page.getByRole('heading', { name: '任务中心' })).toBeVisible()
  const session: Session = await (await page.request.get('/api/session')).json()
  expect(session.authenticated).toBe(true)
  const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': session.csrf_token! }
  const account: Account = await (
    await page.request.post('/api/accounts/demo', {
      headers,
      data: { name: '向导测试 ' + crypto.randomUUID() },
    })
  ).json()
  await page.reload()
  const dialog = page.getByRole('dialog')
  const button = (name: string) => dialog.getByRole('button', { name, exact: true })
  const tasks = async () => {
    const result: { items: Task[] } = await (await page.request.get('/api/tasks')).json()
    return result.items.filter((task) => task.account_id === account.id)
  }
  async function start(preset: string) {
    const direct = page.getByRole('button', { name: preset, exact: true })
    if (!(await direct.isVisible())) {
      await page.getByRole('button', { name: '新建任务', exact: true }).click()
    }
    await page.getByRole('button', { name: preset, exact: true }).click()
    await dialog.getByLabel('执行账号 *').selectOption(account.id)
    await dialog.getByRole('searchbox').fill('打卡')
    await dialog.getByRole('button', { name: /学习打卡群/ }).click()
    await expect(dialog.getByLabel('任务名称 *')).toHaveValue('学习打卡群 · ' + preset)
    await button('下一步').click()
  }
  return { account, button, dialog, tasks, start }
}

test('首次配置直接显示预设，概览快捷入口等待账号加载并可恢复选群失败', async ({ page }) => {
  const { button, dialog } = await workspace(page)
  await page.route('**/api/tasks', (route) => route.fulfill({ json: { items: [] } }))
  await page.reload()
  await expect(page.getByRole('heading', { name: '配置指南' })).toBeVisible()
  await expect(page.getByLabel('搜索任务')).toHaveCount(0)
  await page.getByText('红包和抽奖的关键词怎么填？').click()
  await expect(page.getByText(/按活动类型选择预设/)).toBeVisible()
  await page.route('**/api/overview', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    data.stats.total_tasks = data.stats.enabled_tasks = 0
    await route.fulfill({ json: { ...data, recent_runs: [], upcoming: [] } })
  })
  await page.route(
    '**/api/accounts/*/dialogs',
    (route) =>
      route.fulfill({
        status: 504,
        json: { error: { code: 'dialogs_timeout', message: '加载会话超时' } },
      }),
    { times: 1 },
  )
  await page.goto('/overview')
  await page.getByRole('button', { name: '群组签到', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('加载会话超时')
  await button('重新加载').click()
  await expect(dialog.getByRole('button', { name: /学习打卡群/ })).toBeVisible()
  await button('取消').click()
  await expect(dialog).toHaveCount(0)
})

test('任务筛选下拉箭头内缩，窄屏和类型切换仍能正常使用', async ({ page }) => {
  await workspace(page)
  const filter = page.getByLabel('任务类型筛选')
  const style = await filter.evaluate((el) => {
    const css = getComputedStyle(el)
    return {
      padding: parseInt(css.paddingRight),
      position: css.backgroundPosition,
      appearance: css.appearance,
    }
  })
  expect(style.appearance).toBe('none')
  expect(style.padding).toBeGreaterThanOrEqual(36)
  expect(style.position).toContain('12px')
  await filter.selectOption('red_packet')
  await page.getByLabel('任务状态筛选').selectOption('disabled')
  await page.getByRole('button', { name: '清除筛选' }).click()
  await expect(filter).toHaveValue('all')
  await expect(page.getByLabel('任务状态筛选')).toHaveValue('all')
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth))
    .toBeLessThanOrEqual(1)
})

test('新任务输入后，关闭、取消和 Escape 直接退出，草稿可撤销且没有写入', async ({ page }) => {
  const { button, dialog, tasks, account } = await workspace(page)
  await page.getByRole('button', { name: '新建任务', exact: true }).click()
  await button('自定义任务').click()
  await dialog.getByLabel('执行账号 *').selectOption(account.id)
  const name = dialog.getByLabel('任务名称 *')
  await name.fill('未保存的内容')
  for (const method of ['关闭弹窗', '取消', 'Escape']) {
    if (method === 'Escape') await page.keyboard.press(method)
    else await button(method).click()
    await expect(dialog).toHaveCount(0)
    await page.getByRole('button', { name: '恢复草稿' }).click()
    await expect(name).toHaveValue('未保存的内容')
  }
  await button('取消').click()
  await page.getByRole('button', { name: '丢弃草稿' }).click()
  await expect(page.getByRole('button', { name: '恢复草稿' })).toHaveCount(0)
  expect(await tasks()).toHaveLength(0)
})

test('群组签到按账号选群，前进后退保留设置，停用保存后启用并手动执行', async ({ page }) => {
  const { start, dialog, button, tasks } = await workspace(page)
  await start('群组签到')
  await expect(dialog.getByLabel('执行时间')).toHaveValue('09:00')
  await button('/checkin').click()
  await dialog.getByText('每天在指定时间运行').click()
  await button('上一步').click()
  await expect(dialog.getByText('学习打卡群', { exact: true })).toBeVisible()
  await button('下一步').click()
  await expect(dialog.getByLabel('签到指令 *')).toHaveValue('/checkin')
  await button('预览任务摘要').click()
  await expect(dialog.getByText('仅手动执行')).toBeVisible()
  await button('保存为停用').click()
  await expect(dialog).toHaveCount(0)
  expect(await tasks()).toMatchObject([
    {
      target: '-1002000000001',
      kind: 'sign',
      enabled: false,
      schedule: null,
      steps: [{ type: 'send', text: '/checkin' }],
    },
  ])
  const detail = page.locator('.task-detail')
  await expect(detail.getByRole('button', { name: '执行一次' })).toBeDisabled()
  await detail.getByRole('switch').click()
  await detail.getByRole('button', { name: '执行一次' }).click()
  await button('确认执行').click()
  await expect(page.getByRole('dialog', { name: '执行详情' })).toBeVisible()
})

test('红包预设只填一处按钮，保存前试算，实际模拟事件只点击对应回调', async ({ page }) => {
  const { start, button, dialog, tasks } = await workspace(page)
  await start('群组抢红包')
  await dialog.getByLabel('领取按钮文字 *').fill('  🎁 立即抢  ')
  await button('预览任务摘要').click()
  await dialog.getByText('用群消息试算').click()
  await button('按规则填入示例').click()
  await dialog.getByLabel('消息正文').fill('红包已领完')
  await button('只试算匹配').click()
  await expect(dialog.getByText('未匹配', { exact: true })).toBeVisible()
  await dialog.getByLabel('消息正文').fill('群红包来了')
  await button('只试算匹配').click()
  await expect(dialog.getByText('匹配成功', { exact: true })).toBeVisible()
  expect(await tasks()).toHaveLength(0)
  await dialog.getByText('保存后启用', { exact: true }).click()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  expect(await tasks()).toMatchObject([
    {
      kind: 'monitor',
      enabled: true,
      match: { buttons: ['🎁 立即抢'] },
      steps: [{ type: 'click', text: '🎁 立即抢' }],
    },
  ])
  await page.getByRole('button', { name: '匹配试算' }).click()
  await button('按规则填入示例').click()
  await button('投递虚拟消息').click()
  await button('查看本次执行').click()
  await expect(page.getByRole('dialog', { name: '执行详情' })).toContainText('已提交')
})

test('抽奖预设用参与文案并按独立类型保存', async ({ page }) => {
  const { start, button, dialog, tasks } = await workspace(page)
  await page.getByRole('button', { name: '新建任务', exact: true }).click()
  await expect(dialog.getByRole('button', { name: '群组抢红包', exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await start('群组抽奖')
  await expect(dialog.getByRole('radio', { name: '直接参与' })).toBeChecked()
  await expect(dialog.getByLabel('抽奖关键词')).toHaveValue('抽奖')
  await expect(dialog.getByLabel('参与按钮文字 *')).toHaveValue('参与抽奖')
  await button('预览任务摘要').click()
  await dialog.getByText('用群消息试算').click()
  await button('按规则填入示例').click()
  await button('只试算匹配').click()
  await expect(dialog.getByText('匹配成功', { exact: true })).toBeVisible()
  await button('保存为停用').click()
  await expect(dialog).toHaveCount(0)
  expect(await tasks()).toMatchObject([
    {
      name: '学习打卡群 · 群组抽奖',
      enabled: false,
      steps: [{ type: 'click', text: '参与抽奖', activity: 'giveaway' }],
    },
  ])
  const detail = page.locator('.task-detail')
  await detail.getByRole('switch').click()
  await detail.getByRole('button', { name: '匹配试算' }).click()
  await button('按规则填入示例').click()
  await button('投递虚拟消息').click()
  await button('查看本次执行').click()
  const run = page.getByRole('dialog', { name: '执行详情' })
  await expect(run.getByText('报名结果', { exact: true })).toBeVisible()
  await expect(run.getByText('开奖结果', { exact: true })).toBeVisible()
  await expect(run.getByText('待活动回执确认', { exact: true })).toBeVisible()
})

test('多条签到按行导入，随机间隔与多行单条保存、回读和执行一致', async ({ page }) => {
  const { start, dialog, button, tasks } = await workspace(page)
  await start('群组签到')
  await dialog.getByText('每天在指定时间运行').click()
  await dialog.getByLabel('签到指令 *').fill('签到\n早上好')
  await button('按行导入').click()
  await dialog.getByLabel('每行一条消息').fill('/checkin\n打卡')
  await expect(button('预览任务摘要')).toHaveCount(0)
  await dialog.getByLabel('新增间隔（秒）', { exact: true }).fill('0.05')
  await dialog.getByLabel('新增间隔随机上限（秒）').fill('0.15')
  await button('追加 2 条消息').click()
  await dialog.getByLabel('第 3 条前间隔随机上限（秒）').fill('')
  await dialog.getByLabel('第 3 条前间隔（秒）', { exact: true }).fill('0.2')
  await dialog.getByLabel('首条前延迟', { exact: true }).check()
  await dialog.getByLabel('首条前延迟（秒）', { exact: true }).fill('0.1')
  await button('预览任务摘要').click()
  await expect(dialog.getByText('按顺序发送 3 条消息')).toBeVisible()
  await expect(dialog.getByText('随机等待 0.05–0.15 秒')).toBeVisible()
  await dialog.getByLabel('保存后启用').check()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  const [task] = await tasks()
  expect(task.steps).toEqual([
    { type: 'wait', seconds: 0.1 },
    { type: 'send', text: '签到\n早上好' },
    { type: 'wait', seconds: 0.05, max_seconds: 0.15 },
    { type: 'send', text: '/checkin' },
    { type: 'wait', seconds: 0.2 },
    { type: 'send', text: '打卡' },
  ])
  const detail = page.locator('.task-detail')
  await detail.getByRole('button', { name: '编辑配置' }).click()
  await expect(dialog.getByLabel('第 2 条前间隔随机上限（秒）')).toHaveValue('0.15')
  await expect(dialog.getByLabel('第 1 条消息 *')).toHaveValue('签到\n早上好')
  await button('取消').click()
  await detail.getByRole('button', { name: '执行一次' }).click()
  await button('确认执行').click()
  await expect(dialog.locator('.action-timeline li')).toHaveCount(6)
  await expect(dialog.locator('.action-timeline li').last()).toContainText('已提交')
})

test('机器人答题预设验证、试算、修改按钮以及小程序模式切换', async ({ page }) => {
  const { start, dialog, button, tasks } = await workspace(page)
  await start('群组抢红包')
  await dialog.getByRole('radio', { name: '机器人答题' }).check()
  await button('预览任务摘要').click()
  await expect(dialog.locator('#task-packet_bot')).toHaveAttribute('aria-invalid', 'true')
  await dialog.locator('#task-packet_bot').fill('@test_packet_bot')
  await dialog.getByLabel('答题上限').selectOption('2')
  await dialog.getByLabel('领取按钮文字 *').fill('抢一个')
  await button('预览任务摘要').click()
  await dialog.getByText('试算机器人题目').click()
  await button('试算答案').click()
  await expect(dialog.getByText('会选择「B. 27」')).toBeVisible()
  await dialog.getByLabel('选项按钮（每行一个）').fill('27\n27')
  await button('试算答案').click()
  await expect(dialog.getByText(/无法确定唯一答案/)).toBeVisible()
  expect(await tasks()).toHaveLength(0)
  await button('保存为停用').click()
  await expect(dialog).toHaveCount(0)
  expect((await tasks())[0].steps).toMatchObject([
    {
      type: 'click',
      text: '抢一个',
      packet: { bot: '@test_packet_bot', mode: 'quiz', questions: 2 },
    },
  ])
  await page.locator('.task-detail').getByRole('button', { name: '编辑配置' }).click()
  await expect(dialog.getByRole('radio', { name: '机器人答题' })).toBeChecked()
  await dialog.getByRole('radio', { name: '小程序领取' }).check()
  await dialog.locator('#task-packet_join_text').fill('🎁 立即参与')
  await dialog.locator('#task-packet_timeout').fill('45')
  await button('预览任务摘要').click()
  await expect(dialog.getByText(/查找「🎁 立即参与」/)).toBeVisible()
  await button('确认保存').click()
  await expect(dialog).toHaveCount(0)
  expect((await tasks())[0].steps).toMatchObject([
    {
      type: 'click',
      text: '抢一个',
      packet: { bot: '@test_packet_bot', mode: 'mini_app', timeout: 45, join_text: '🎁 立即参与' },
    },
  ])
})

test('选择目标后切换账号须重新选群，找不到群可用公开群链接', async ({ page }) => {
  const { start, dialog, button, tasks, account } = await workspace(page)
  await start('关键词回复')
  await button('上一步').click()
  const select = dialog.getByLabel('执行账号 *')
  await select.selectOption({ index: 1 })
  await expect(select).not.toHaveValue(account.id)
  await button('下一步').click()
  await expect(dialog.getByText(/请先选择一个对话/).first()).toBeVisible()
  await select.selectOption(account.id)
  await button('手动输入').click()
  await dialog.getByLabel('目标对话 *').fill('https://t.me/demo_group')
  await button('下一步').click()
  await dialog.getByLabel('触发关键词 *').fill('资料在哪')
  await dialog.getByLabel('回复内容 *').fill('请看群公告')
  await button('预览任务摘要').click()
  await button('保存为停用').click()
  await expect(dialog).toHaveCount(0)
  expect(await tasks()).toMatchObject([
    {
      kind: 'reply',
      target: '@demo_group',
      enabled: false,
      match: { include: ['资料在哪'] },
      reply: { text: '请看群公告', daily_limit: 1 },
    },
  ])
})

test('点击前等待在桌面和移动端可编辑、可保存并回显', async ({ page }) => {
  const { account, start, button, dialog, tasks } = await workspace(page)
  await start('群组抽奖')
  const delay = dialog.getByRole('group', { name: '点击前等待' })
  const immediate = delay.getByRole('radio', { name: '立即执行' })
  const fixed = delay.getByRole('radio', { name: '固定延迟' })
  const random = delay.getByRole('radio', { name: '随机区间' })
  await expect(immediate).toBeChecked()
  await expect(delay.getByRole('spinbutton')).toHaveCount(0)
  await fixed.check()
  await expect(delay.getByLabel('固定等待（秒）')).toHaveValue('2')
  await expect(delay.getByRole('status')).toContainText('每次固定等待 2 秒后执行')
  await random.check()
  const shortest = delay.getByLabel('最短等待（秒）')
  const longest = delay.getByLabel('最长等待（秒）')
  await expect(shortest).toHaveValue('2')
  await shortest.fill('1')
  await longest.fill('0.5')
  await button('预览任务摘要').click()
  await expect(longest).toHaveAccessibleDescription('最长等待时间不能短于最短等待时间。')
  await longest.fill('5')
  await expect(delay.getByRole('status')).toContainText('每次在 1～5 秒之间随机等待后执行')
  const minBox = (await shortest.boundingBox())!
  const maxBox = (await longest.boundingBox())!
  expect(minBox.y).toBe(maxBox.y)
  expect(minBox.x + minBox.width).toBeLessThan(maxBox.x)
  expect(maxBox.x + maxBox.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('随机等待 1～5 秒')
  await button('保存为停用').click()
  await expect(dialog).toHaveCount(0)
  const [saved] = await tasks()
  expect(saved.steps[0]).toMatchObject({ delay_seconds: 1, delay_max_seconds: 5 })
  const detail = page.locator('.task-detail')
  await expect(detail.locator('.task-summary')).toContainText('随机等待 1～5 秒')
  await detail.getByRole('button', { name: '编辑配置' }).click()
  await expect(random).toBeChecked()
  await expect(shortest).toHaveValue('1')
  await expect(longest).toHaveValue('5')

  await fixed.check()
  await expect(delay.getByLabel('固定等待（秒）')).toHaveValue('1')
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('固定等待 1 秒')
  await button('返回编辑').click()
  await immediate.check()
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('立即执行')
  await button('确认保存').click()
  await expect(dialog).toHaveCount(0)
  const [updated] = await tasks()
  expect(updated.steps[0]).toMatchObject({ delay_seconds: 0 })
  expect(updated.steps[0]).not.toHaveProperty('delay_max_seconds')
  await detail.getByRole('button', { name: '关闭任务详情' }).click()
  await page.getByLabel('执行账号筛选').selectOption(account.id)
  const row = page.getByTestId('task-row').filter({ hasText: account.name })
  await expect(row.getByText('立即执行').filter({ visible: true })).toBeVisible()
})

test('动态活动按钮、随机延迟和无按钮数字验证贯通预览及执行记录', async ({ page, isMobile }) => {
  if (!isMobile) await page.setViewportSize({ width: 1050, height: 740 })
  const { start, button, dialog, tasks } = await workspace(page)
  await start('群组抢红包')
  await dialog.getByRole('radio', { name: '自动识别' }).check()
  await dialog.locator('#task-packet_bot').fill('@demo_packet_bot')
  await dialog.getByRole('radio', { name: '随机区间' }).check()
  await dialog.getByLabel('最短等待（秒）').fill('0.05')
  await dialog.getByLabel('最长等待（秒）').fill('0.1')
  if (isMobile) await dialog.getByRole('tab', { name: '消息预览' }).click()
  const preview = dialog.locator('.tg-preview-card')
  await expect(preview).toContainText('随机等待 0.05～0.1 秒')
  await expect(preview).toBeVisible()
  expect(
    await preview.evaluate((card) => {
      const box = card.getBoundingClientRect()
      const chat = card.querySelector('.tg-chat-body')!
      return box.left >= 0 && box.right <= innerWidth && chat.scrollWidth <= chat.clientWidth
    }),
  ).toBe(true)
  if (isMobile) await dialog.getByRole('tab', { name: '配置表单' }).click()
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('随机等待 0.05～0.1 秒')
  await dialog.getByText('保存后启用', { exact: true }).click()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  expect((await tasks())[0]).toMatchObject({
    match: { button_mode: 'contains' },
    steps: [{ delay_seconds: 0.05, delay_max_seconds: 0.1, packet: { mode: 'auto' } }],
  })
  await page.getByRole('button', { name: '匹配试算' }).click()
  await button('按规则填入示例').click()
  await dialog.getByLabel('消息上的按钮').fill('详情\n🧧 领取 红包 (2/8)')
  await button('只试算匹配').click()
  await expect(dialog.getByText('选中按钮「🧧 领取 红包 (2/8)」')).toBeVisible()
  await dialog.getByText('试算机器人题目').click()
  await dialog.getByLabel('算术题正文').fill('数字验证：请计算（２加３）乘以２减３＝？请回复数字')
  await dialog.getByLabel('选项按钮（每行一个）').fill('')
  await button('试算答案').click()
  await expect(dialog.getByText('会回复数字「7」')).toBeVisible()
  await button('投递虚拟消息').click()
  await button('查看本次执行').click()
  const actions = page.locator('.action-timeline li')
  await expect(actions).toHaveCount(3)
  await expect(actions.nth(0)).toContainText(/领取前等待 0\.\d+ 秒/)
  await expect(actions.nth(1)).toContainText('发送启动指令')
  await expect(actions.nth(2)).toContainText('私聊回复数字')
  await expect(actions.nth(2)).toContainText('已提交')
})

test('指定机器人主动私聊，开始验证、装饰数字选项与答题后领取逐步留痕', async ({ page }) => {
  const { start, button, dialog, tasks } = await workspace(page)
  await start('群组抢红包')
  await expect(dialog.getByText(/指定机器人私聊.*机器人答题.*自动识别/)).toBeVisible()
  await dialog.getByRole('radio', { name: '机器人答题' }).check()
  await expect(dialog.getByLabel('仅在指定机器人私聊答题')).toBeChecked()
  await dialog.getByLabel('领取机器人 *').fill('@demo_quiz_bot')
  await dialog.getByLabel('指定发送者（可选）').fill('@group_poster')
  await dialog.getByLabel('答题后按钮文字 *').fill('收下奖励')
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('仅在 @demo_quiz_bot 私聊答题')
  await dialog.getByText('保存后启用', { exact: true }).click()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  expect((await tasks())[0]).toMatchObject({
    match: { sender: '@group_poster' },
    steps: [
      {
        packet: { mode: 'quiz', bot: '@demo_quiz_bot', private_only: true, join_text: '收下奖励' },
      },
    ],
  })
  await page.getByRole('button', { name: '匹配试算' }).click()
  await button('按规则填入示例').click()
  await dialog.getByLabel('模拟私聊入口').selectOption('callback_dm')
  await dialog.getByText('试算机器人题目').click()
  await dialog.getByLabel('算术题正文').fill('🔢 请点击对应的数字「12」完成验证！')
  await dialog.getByLabel('选项按钮（每行一个）').fill('15\n✅ 12\n18')
  await button('试算答案').click()
  await expect(dialog.getByText('会选择「✅ 12」')).toBeVisible()
  await button('投递虚拟消息').click()
  await button('查看本次执行').click()
  const actions = page.locator('.action-timeline li')
  await expect(actions).toHaveCount(4)
  await expect(actions.nth(0)).toContainText('群消息')
  await expect(actions.nth(1)).toContainText('私聊点击开始答题')
  await expect(actions.nth(2)).toContainText('私聊点击唯一匹配选项')
  await expect(actions.nth(3)).toContainText('答题后的领取')
  await expect(actions.nth(3)).toContainText('已提交')
})

test('自动识别在群主关闭验证时可模拟直接领取，不创建私聊答题步骤', async ({ page }) => {
  const { start, button, dialog } = await workspace(page)
  await start('群组抢红包')
  await dialog.getByRole('radio', { name: '自动识别' }).check()
  await expect(dialog.getByText(/开启验证.*私聊答题.*关闭验证.*直接领取.*无需改配置/)).toBeVisible()
  await dialog.locator('#task-packet_bot').fill('@demo_packet_bot')
  await button('预览任务摘要').click()
  await expect(dialog.locator('.task-summary')).toContainText('无需改配置')
  await dialog.getByText('保存后启用', { exact: true }).click()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  await page.getByRole('button', { name: '匹配试算' }).click()
  await button('按规则填入示例').click()
  await dialog.getByLabel('模拟私聊入口').selectOption('callback_direct')
  await button('投递虚拟消息').click()
  await button('查看本次执行').click()
  const run = page.getByRole('dialog', { name: '执行详情' })
  await expect(run).toContainText('直接领取')
  const actions = run.locator('.action-timeline li')
  await expect(actions).toHaveCount(1)
  await expect(actions.first()).toContainText('已点击群消息')
  await expect(actions.first()).toContainText('已提交')
})

test('多时段签到创建、实时预览时间修复、按时段手动执行与时段徽标', async ({ page, isMobile }) => {
  const { start, dialog, button, tasks } = await workspace(page)
  await start('群组签到')
  await dialog.getByLabel('执行时间').fill('10:20')
  await dialog.getByLabel('签到指令 *').fill('/zao')
  await button('添加消息').click()
  await dialog.getByLabel('第 2 条消息 *').fill('下午打卡')
  await dialog.getByLabel('第 2 条前间隔（秒）', { exact: true }).fill('3600')

  if (isMobile) await dialog.getByRole('tab', { name: '消息预览' }).click()
  const preview = dialog.locator('.tg-preview-card')
  await expect(preview.locator('.tg-bubble-time').nth(0)).toContainText('10:20')
  await expect(preview.locator('.tg-bubble-time').nth(1)).toContainText('11:20')
  await expect(preview.locator('.tg-bubble-time').nth(1)).not.toContainText('10:20')
  if (isMobile) await dialog.getByRole('tab', { name: '配置表单' }).click()

  await dialog.getByRole('radio', { name: '指定发送时间' }).check()
  await expect(dialog.getByLabel('第 2 条发送时间')).toHaveValue('11:20')
  await dialog.getByLabel('第 2 条发送时间').fill('14:30')
  await dialog.getByLabel('随机延迟上限（秒）').fill('120')

  if (isMobile) await dialog.getByRole('tab', { name: '消息预览' }).click()
  await expect(preview).toContainText('指定时间 14:30 · 随机延迟 0–120 秒')
  await expect(preview.locator('.tg-bubble-time').nth(1)).toContainText('14:30–14:32')
  await expect(preview.locator('.tg-date-pill')).toContainText('10:20 / 14:30')
  if (isMobile) await dialog.getByRole('tab', { name: '配置表单' }).click()

  await button('预览任务摘要').click()
  await dialog.getByLabel('保存后启用').check()
  await button('保存并启用').click()
  await expect(dialog).toHaveCount(0)
  expect(new URL(page.url()).hash).toBe('')

  const [saved] = await tasks()
  expect(saved.schedule).toEqual({ time: '10:20', timezone: expect.any(String) })
  expect(saved.steps).toEqual([
    { type: 'send', text: '/zao' },
    { type: 'send', text: '下午打卡', at: '14:30', jitter_seconds: 120 },
  ])
  await expect(page.locator('.task-detail .task-summary')).toContainText('每天 10:20、14:30')

  await page.locator('.task-detail').getByRole('button', { name: '执行一次' }).click()
  const confirm = page.getByRole('dialog', { name: '确认本次执行' })
  await expect(confirm.getByRole('group', { name: '选择执行时段' })).toBeVisible()
  await confirm.getByRole('radio', { name: /14:30/ }).check()
  await button('确认执行').click()

  const detail = page.getByRole('dialog', { name: '执行详情' })
  await expect(detail).toBeVisible()
  expect(new URL(page.url()).hash).toBe('')
  expect(page.url()).toContain('/runs')
  await expect(detail).toContainText('时段 14:30（2/2）')
  await expect(detail.locator('.action-timeline li')).toHaveCount(1)
  await expect(detail.locator('.action-timeline')).not.toContainText('指定时间随机延迟')

  await detail.getByRole('button', { name: '关闭弹窗' }).click()
  await expect(detail).toHaveCount(0)
  expect(new URL(page.url()).hash).toBe('')
  await expect(page.locator('.run-table-row').first()).toContainText('时段 14:30（2/2）')
})
