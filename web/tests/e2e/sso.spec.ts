import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { request } from 'node:https'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium, devices, expect, test as base } from '@playwright/test'

const root = fileURLToPath(new URL('../../../', import.meta.url))
const origin = 'https://tg.zhangzk.cn'
const landing = origin + '/sso'
const consume = origin + '/api/auth/sso/consume'

function issue(port: number) {
  return new Promise<string>((resolve, reject) => {
    const req = request(
      {
        hostname: '127.0.0.1',
        port,
        method: 'POST',
        path: '/api/bridge/sso/ticket',
        agent: false,
        rejectUnauthorized: false,
        headers: {
          Host: '127.0.0.1:20228',
          'X-Bridge-Token': 'synthetic-bridge',
          'Content-Type': 'application/json',
          'Content-Length': 2,
        },
      },
      (res) => {
        let body = ''
        res.on('data', (chunk) => (body += chunk))
        res.on('end', () => {
          if (res.statusCode !== 200) return reject(new Error('签发失败'))
          resolve(JSON.parse(body).ticket)
        })
      },
    )
    req.on('error', reject)
    req.end('{}')
  })
}

// Never use E2E_BASE_URL or a developer's browser profile for sign-in.
const test = base.extend<{ port: number; blockCookies: boolean }>({
  blockCookies: [false, { option: true }],
  port: async ({}, use) => {
    const server = spawn(
      'python3',
      [
        '-B',
        '-c',
        'from tests_v3.test_sso import asyncio, serve_https; asyncio.run(serve_https())',
      ],
      { cwd: root, stdio: ['pipe', 'pipe', 'inherit'] },
    )
    const stopped = once(server, 'exit')
    try {
      const line = await Promise.race([once(server.stdout, 'data'), stopped])
      const port = Number(line[0])
      if (!Number.isInteger(port) || port < 1024) throw new Error('本地 HTTPS 服务启动失败')
      await use(port)
    } finally {
      server.stdin.end()
      await stopped
    }
  },
  page: async ({ port, javaScriptEnabled, blockCookies }, use, info) => {
    const profile = await mkdtemp(join(tmpdir(), 'tgm-sso-'))
    try {
      if (blockCookies) {
        await mkdir(join(profile, 'Default'))
        await writeFile(
          join(profile, 'Default', 'Preferences'),
          JSON.stringify({ profile: { default_content_setting_values: { cookies: 2 } } }),
        )
      }
      const device =
        info.project.name === 'mobile' ? devices['iPhone 13'] : devices['Desktop Chrome']
      const context = await chromium.launchPersistentContext(profile, {
        ...device,
        channel: 'chrome',
        javaScriptEnabled,
        ignoreHTTPSErrors: true,
        args: [
          '--no-proxy-server',
          '--disable-background-networking',
          `--host-resolver-rules=MAP tg.zhangzk.cn 127.0.0.1:${port}, MAP * ~NOTFOUND`,
        ],
      })
      try {
        const page = context.pages()[0]
        const probe = await page.goto(origin + '/api/health')
        expect(await probe?.serverAddr()).toMatchObject({ ipAddress: '127.0.0.1', port })
        await use(page)
      } finally {
        await context.close()
      }
    } finally {
      await rm(profile, { recursive: true, force: true })
    }
  },
})

test.use({ trace: 'off' })

test('HTTPS 清址后同源兑换，手动跳转、会话和历史记录', async ({ page, port }) => {
  const ticket = await issue(port)
  let posts = 0
  let leaked = false
  page.on('console', (msg) => {
    if (msg.text().includes(ticket)) leaked = true
  })
  page.on('request', (req) => {
    if (req.url() === consume) posts++
    if (req.url().includes(ticket)) leaked = true
  })
  await page.addInitScript(() => {
    const send = window.fetch
    window.fetch = (...args) => {
      if (location.hash || location.search || location.pathname !== '/sso') {
        if (args[0] === '/api/auth/sso/consume') throw new Error('未清址')
      }
      return send(...args)
    }
  })
  const exchange = page.waitForResponse(consume)
  const entry = await page.goto(landing + '#' + ticket, { waitUntil: 'commit' })
  expect(entry?.headers()['content-security-policy']).toContain("script-src 'sha256-")
  const response = await exchange
  expect((await response.serverAddr())?.ipAddress).toBe('127.0.0.1')
  expect(response.status()).toBe(302)
  expect(response.headers().location).toBe('/')
  expect(response.request().method()).toBe('POST')
  const headers = await response.request().allHeaders()
  expect(headers.origin).toBe(origin)
  expect(headers['sec-fetch-site']).toBe('same-origin')
  expect(headers.referer).toBeUndefined()
  expect(response.headers()['cache-control']).toBe('no-store')
  await expect(page).toHaveURL(origin + '/')
  const cookie = (await page.context().cookies()).find((c) => c.name === 'tgm_session')
  expect(cookie).toMatchObject({
    domain: 'tg.zhangzk.cn',
    path: '/',
    secure: true,
    httpOnly: true,
    sameSite: 'Lax',
  })
  expect(Math.abs(cookie!.expires - Date.now() / 1000 - 43200)).toBeLessThan(30)
  expect(
    await page.evaluate(async () => (await (await fetch('/api/session')).json()).authenticated),
  ).toBe(true)
  await page.reload()
  await page.goBack()
  expect(page.url()).toBe(origin + '/api/health')
  expect(posts).toBe(1)
  expect(leaked).toBe(false)
})

test('无票、错格式、查询、嵌框均不兑换，失败后刷新不重试', async ({ page, port }) => {
  const ticket = await issue(port)
  let posts = 0
  page.on('request', (req) => {
    if (req.url() === consume) posts++
  })
  for (const suffix of ['', '#oops', '?next=bad#' + ticket]) {
    await page.goto(landing + suffix)
    await expect(page).toHaveURL(landing)
    await expect(page.getByRole('link', { name: '密码登录' })).toBeVisible()
  }
  await page.goto('about:blank')
  await page.setContent(`<iframe src="${landing}#${ticket}"></iframe>`)
  expect(posts).toBe(0)
  const failure = page.waitForResponse(consume)
  await page.goto(landing + '#' + 'z'.repeat(43))
  expect((await failure).status()).toBe(401)
  await expect(page.locator('#status')).toContainText('重新打开')
  await page.reload()
  expect(posts).toBe(1)
  await page.goto('about:blank')
  await page.goto(landing + '#' + ticket, { waitUntil: 'commit' })
  await expect(page).toHaveURL(origin + '/')
})

test('隐藏和预渲染状态等到激活可见，只发起一次请求', async ({ page, port }) => {
  await page.addInitScript(() => {
    Object.defineProperties(document, {
      visibilityState: { configurable: true, value: 'hidden' },
      prerendering: { configurable: true, value: true },
    })
  })
  let posts = 0
  page.on('request', (req) => {
    if (req.url() === consume) posts++
  })
  await page.goto(landing + '#' + (await issue(port)))
  await expect(page).toHaveURL(landing)
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { value: 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
  })
  expect(posts).toBe(0)
  await page.evaluate(() => {
    Object.defineProperty(document, 'prerendering', { value: false })
    document.dispatchEvent(new Event('prerenderingchange'))
    document.dispatchEvent(new Event('visibilitychange'))
  })
  await expect(page).toHaveURL(origin + '/')
  expect(posts).toBe(1)
})

test.describe('禁用脚本', () => {
  test.use({ javaScriptEnabled: false })
  test('只显示密码入口', async ({ page, port }) => {
    let posts = 0
    page.on('request', (req) => {
      if (req.url() === consume) posts++
    })
    await page.goto(landing + '#' + (await issue(port)))
    await expect(page.getByRole('link', { name: '密码登录' })).toBeVisible()
    expect(posts).toBe(0)
  })
})

test.describe('禁用 Cookie', () => {
  test.use({ blockCookies: true })
  test('兑换后仍需密码登录', async ({ page, port }) => {
    const exchange = page.waitForResponse(consume)
    await page.goto(landing + '#' + (await issue(port)), { waitUntil: 'commit' })
    expect((await exchange).status()).toBe(302)
    await expect(page.getByRole('heading', { name: '管理员登录' })).toBeVisible()
    expect(await page.context().cookies()).toHaveLength(0)
  })
})

test('密码会话保持 Strict，兑换和重放均不重写 Cookie', async ({ page, port }) => {
  const loggedIn = await page.evaluate(async () => {
    const login = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: 'admin', password: 'synthetic-test-password' }),
    })
    return login.ok
  })
  expect(loggedIn).toBe(true)
  const [before] = await page.context().cookies()
  expect(before.sameSite).toBe('Strict')
  const ticket = await issue(port)
  for (const status of [302, 401]) {
    const exchange = page.waitForResponse(consume)
    await page.goto(landing + '#' + ticket, { waitUntil: 'commit' })
    const response = await exchange
    expect(response.status()).toBe(status)
    expect(await response.headerValue('set-cookie')).toBeNull()
    await expect(page).toHaveURL(status === 302 ? origin + '/' : landing)
    const [after] = await page.context().cookies()
    expect(after.value === before.value).toBe(true)
    expect(after.sameSite).toBe('Strict')
    expect(after.expires).toBe(before.expires)
  }
})

test('无法清址时禁止提交', async ({ page, port }) => {
  await page.addInitScript(() => {
    history.replaceState = () => {
      throw new Error('blocked')
    }
  })
  let posts = 0
  page.on('request', (req) => {
    if (req.url() === consume) posts++
  })
  await page.goto(landing + '#' + (await issue(port)))
  await expect(page.getByRole('link', { name: '密码登录' })).toBeVisible()
  expect(posts).toBe(0)
})
