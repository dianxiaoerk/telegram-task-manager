import { Component, useEffect, useRef, useState } from 'react'
import type { ErrorInfo, ReactNode } from 'react'
import {
  Activity,
  ArrowRight,
  ChevronRight,
  CircleAlert,
  LayoutGrid,
  ListChecks,
  LogOut,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Pause,
  Play,
  Search,
  Settings2,
  ShieldCheck,
  Sun,
  UsersRound,
  X,
} from 'lucide-react'
import { Workbench } from './context'
import { ApiError, request, setCsrfToken } from './lib/api'
import { initial, timeOnly } from './lib/format'
import { navigate, navigateTo, useMutation, useResource, useRoute, useSyncStatus } from './lib/hooks'
import type { Page } from './lib/hooks'
import { useTheme } from './lib/theme'
import type { Theme } from './lib/theme'
import type { Account, Items, Overview, Session, Settings } from './types'
import {
  Button,
  Empty,
  Environment,
  ErrorNotice,
  Field,
  Icon,
  Loading,
  Notice,
  RouteLink,
  TaskKindIcon,
} from './components/ui'
import { CommandPalette } from './components/CommandPalette'
import { OverviewPage } from './pages/Overview'
import { TasksPage } from './pages/Tasks'
import { AccountsPage } from './pages/Accounts'
import { RunsPage } from './pages/Runs'
import { SettingsPage } from './pages/Settings'
import { presetNames, presets } from './features/tasks/presets'
import { PendingApps } from './features/runs/MiniApps'

const nav = [
  { page: 'overview' as Page, name: '工作概览', short: '概览', icon: LayoutGrid },
  { page: 'tasks' as Page, name: '任务中心', short: '任务', icon: ListChecks },
  { page: 'runs' as Page, name: '运行记录', short: '记录', icon: Activity },
  { page: 'accounts' as Page, name: '账号管理', short: '账号', icon: UsersRound },
  { page: 'settings' as Page, name: '工作空间设置', short: '设置', icon: Settings2 },
]

function Brand() {
  return (
    <span className="brand">
      <span className="brand-symbol" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
      <span className="brand-text">
        <strong>
          序<span className="brand-dot">.</span>
        </strong>
        <small>Telegram 工作台</small>
      </span>
    </span>
  )
}

export default function App() {
  const resource = useResource<Session>('/session', false)
  const [session, setSession] = useState<Session>()
  const [expired, setExpired] = useState(false)
  const logout = useMutation()
  const route = useRoute()
  const { theme, toggleTheme } = useTheme()

  useEffect(() => {
    if (session?.authenticated && route.page === 'login') navigateTo('/overview', { replace: true })
  }, [session?.authenticated, route.page])

  useEffect(() => {
    if (resource.data) {
      setSession(resource.data)
      setCsrfToken(resource.data.csrf_token)
    }
  }, [resource.data])

  useEffect(() => {
    const unauthorized = () => {
      setExpired(true)
      setSession((previous) => (previous ? { ...previous, authenticated: false } : previous))
      setCsrfToken(undefined)
    }
    window.addEventListener('workbench:unauthorized', unauthorized)
    return () => window.removeEventListener('workbench:unauthorized', unauthorized)
  }, [])

  const authenticated = (data: Session) => {
    setCsrfToken(data.csrf_token)
    setSession(data)
    setExpired(false)
  }

  if (!session?.authenticated)
    return (
      <Login
        session={session}
        loading={!session && resource.loading}
        error={resource.error}
        expired={expired}
        theme={theme}
        onToggleTheme={toggleTheme}
        onRetry={resource.refresh}
        onAuthenticated={authenticated}
      />
    )

  if (route.page === 'login') return <Loading />

  return (
    <Workspace
      page={route.page}
      session={session}
      theme={theme}
      onToggleTheme={toggleTheme}
      logoutBusy={logout.busy}
      logoutError={logout.error}
      onLogout={() =>
        void logout.run((signal) => request('/auth/logout', { method: 'POST', signal }), {
          onSuccess: () => {
            setCsrfToken(undefined)
            setSession({ ...session, authenticated: false })
            setExpired(false)
            navigateTo('/login', { replace: true })
          },
        })
      }
    />
  )
}

function Login({
  session,
  loading,
  error,
  expired,
  theme,
  onToggleTheme,
  onRetry,
  onAuthenticated,
}: {
  session?: Session
  loading: boolean
  error?: ApiError
  expired: boolean
  theme: Theme
  onToggleTheme: () => void
  onRetry: () => void
  onAuthenticated: (session: Session) => void
}) {
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [admin, setAdmin] = useState(false)
  const mutation = useMutation()
  const demo = session?.mode === 'demo'

  const login = (path: string, body?: unknown) =>
    void mutation.run(
      async (signal) => {
        const data = await request<Session>(path, { method: 'POST', body, signal })
        const verified =
          data.authenticated && data.csrf_token
            ? data
            : await request<Session>('/session', { signal })
        if (!verified.authenticated || !verified.csrf_token)
          throw new ApiError('没有获得有效会话，请重试登录。', 401, 'invalid_session')
        return verified
      },
      {
        onSuccess: (data) => {
          setPassword('')
          onAuthenticated(data)
        },
      },
    )

  return (
    <div className="login-page">
      <header className="login-top">
        <Brand />
        <div className="login-top-right">
          <Environment mode={session?.mode} />
          <Button
            variant="ghost"
            className="topbar-icon-btn"
            icon={theme === 'dark' ? Sun : Moon}
            aria-label={theme === 'dark' ? '切换浅色主题' : '切换暗色主题'}
            onClick={onToggleTheme}
          />
        </div>
      </header>
      <main className="login-layout">
        <section className="login-intro">
          <h1>
            <span>Telegram</span> 任务工作台
          </h1>
          <p className="login-description">
            多账号统一编排定时签到、红包抽奖追踪与自动回复，每一次动作均可预演、可确认、可追溯。
          </p>
          <div className="login-features">
            {presetNames.map((preset) => (
              <div key={preset} className="login-feature-card">
                <TaskKindIcon
                  kind={preset === 'sign' ? 'sign' : preset === 'reply' ? 'reply' : 'monitor'}
                  activity={
                    preset === 'packet'
                      ? 'red_packet'
                      : preset === 'giveaway'
                        ? 'giveaway'
                        : undefined
                  }
                />
                <div>
                  <strong>{presets[preset].title}</strong>
                  <small>{presets[preset].description}</small>
                </div>
              </div>
            ))}
          </div>
        </section>
        <section className="login-card" aria-labelledby="login-title">
          <div className="login-card-heading">
            <h2 id="login-title">{demo ? '体验工作台' : '管理员登录'}</h2>
            <p>
              {demo
                ? '在隔离演示账号上测试任务配置与执行流程。'
                : '使用工作台的管理员账号和密码登录。'}
            </p>
          </div>
          {expired && <Notice tone="warning">登录会话已过期，请重新登录以继续操作。</Notice>}
          <ErrorNotice error={error} retry={onRetry} />
          <ErrorNotice error={mutation.error} />
          {loading ? (
            <Loading label="正在确认服务环境" />
          ) : demo ? (
            <>
              <div className="login-demo-note">
                <Icon icon={ShieldCheck} size={22} />
                <div>
                  <strong>独立的演示环境</strong>
                  <p>虚拟账号与消息，不连接真实 Telegram。</p>
                </div>
              </div>
              <Button
                className="login-demo-button"
                variant="primary"
                icon={ArrowRight}
                busy={mutation.busy}
                onClick={() => login('/auth/demo')}
              >
                进入演示工作台
              </Button>
              <div className="login-divider">
                <span />或<span />
              </div>
              <Button
                variant="ghost"
                className="full-width"
                onClick={() => setAdmin((value) => !value)}
                aria-expanded={admin}
              >
                {admin ? '收起管理员登录' : '使用管理员账号登录'}
              </Button>
            </>
          ) : null}
          {(!demo || admin) && !loading && (
            <form
              onSubmit={(event) => {
                event.preventDefault()
                login('/auth/login', { username, password })
              }}
            >
              <Field label="用户名" htmlFor="login-username">
                <input
                  id="login-username"
                  autoComplete="username"
                  required
                  maxLength={80}
                  value={username}
                  disabled={mutation.busy}
                  onChange={(event) => setUsername(event.target.value)}
                />
              </Field>
              <Field label="密码" htmlFor="login-password">
                <input
                  id="login-password"
                  autoComplete="current-password"
                  type="password"
                  required
                  maxLength={1024}
                  value={password}
                  disabled={mutation.busy}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </Field>
              <Button type="submit" variant="primary" className="full-width" busy={mutation.busy}>
                登录工作台
              </Button>
            </form>
          )}
          <p className="login-security">
            <Icon icon={ShieldCheck} size={15} />
            同源会话保护 · 无公开注册
          </p>
        </section>
      </main>
      <footer className="login-footer">
        <span>序 · Telegram 工作台</span>
        <span>{session?.version || 'TELEGRAM WORKSPACE'}</span>
      </footer>
    </div>
  )
}

function readSidebarCollapsed() {
  try {
    return window.localStorage.getItem('tgm-sidebar-collapsed') === '1'
  } catch {
    return false
  }
}

function Workspace({
  page,
  session,
  theme,
  onToggleTheme,
  logoutBusy,
  logoutError,
  onLogout,
}: {
  page: string
  session: Session
  theme: Theme
  onToggleTheme: () => void
  logoutBusy: boolean
  logoutError?: ApiError
  onLogout: () => void
}) {
  const accounts = useResource<Items<Account>>('/accounts')
  const settings = useResource<Settings>('/settings', false)
  const overviewStats = useResource<Overview>('/overview')
  const sync = useSyncStatus()
  const [selectedAccountId, setSelectedAccountId] = useState('')
  const [collapsed, setCollapsed] = useState(readSidebarCollapsed)
  const [commandOpen, setCommandOpen] = useState(false)
  const [toast, setToast] = useState('')
  const main = useRef<HTMLElement>(null)

  const accountItems = accounts.data?.items ?? []
  const current = nav.find((item) => item.page === page)
  const online = accounts.data?.items.filter(
    (account) => account.enabled && account.status === 'online',
  ).length
  const errorAccounts = accountItems.filter((account) => account.enabled && account.status === 'error').length
  const attentionRuns = overviewStats.data?.stats.attention_runs ?? 0
  const totalAlerts = errorAccounts + attentionRuns

  useEffect(() => {
    if (selectedAccountId && accounts.data && !accountItems.some((a) => a.id === selectedAccountId)) {
      setSelectedAccountId('')
    }
  }, [selectedAccountId, accounts.data, accountItems])

  useEffect(() => {
    try {
      window.localStorage.setItem('tgm-sidebar-collapsed', collapsed ? '1' : '0')
    } catch {
      /* ignore */
    }
  }, [collapsed])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setCommandOpen((open) => !open)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  useEffect(() => {
    main.current?.focus({ preventScroll: true })
    window.scrollTo({ top: 0, behavior: 'instant' })
    document.title = `${current?.name || '未找到页面'} · 序`
  }, [page])

  useEffect(() => {
    if (!toast) return
    const timer = setTimeout(() => setToast(''), 5000)
    return () => clearTimeout(timer)
  }, [toast])

  return (
    <Workbench.Provider
      value={{
        session,
        accounts: accountItems,
        accountsError: accounts.error,
        accountsLoading: accounts.loading,
        refreshAccounts: accounts.refresh,
        settings: settings.data,
        settingsError: settings.error,
        refreshSettings: settings.refresh,
        notify: setToast,
        selectedAccountId,
        setSelectedAccountId,
        theme,
        toggleTheme: onToggleTheme,
        openCommandPalette: () => setCommandOpen(true),
      }}
    >
      <div className={`app-shell ${collapsed ? 'sidebar-collapsed' : ''}`}>
        <a
          className="skip-link"
          href="#main-content"
          onClick={(event) => {
            event.preventDefault()
            main.current?.focus()
          }}
        >
          跳至主要内容
        </a>
        <aside className="sidebar">
          <div className="sidebar-top">
            <RouteLink href="/overview" aria-label="序，返回概览" className="brand-link">
              <Brand />
            </RouteLink>
            <Button
              variant="ghost"
              className="sidebar-collapse-btn"
              icon={collapsed ? PanelLeftOpen : PanelLeftClose}
              aria-label={collapsed ? '展开侧边栏' : '收起侧边栏'}
              title={collapsed ? '展开侧边栏' : '收起侧边栏'}
              onClick={() => setCollapsed((value) => !value)}
            />
          </div>
          <nav className="desktop-nav" aria-label="主导航">
            {nav.map((item) => (
              <RouteLink
                key={item.page}
                href={`/${item.page}`}
                title={collapsed ? item.name : undefined}
                className={page === item.page ? 'active' : ''}
                aria-current={page === item.page ? 'page' : undefined}
              >
                <Icon icon={item.icon} size={19} />
                <span>{item.name}</span>
              </RouteLink>
            ))}
          </nav>
          <div className="sidebar-bottom">
            <div className="workspace-health" title={online !== undefined ? `${online} 个账号在线` : undefined}>
              <span
                className={
                  accounts.error || errorAccounts > 0
                    ? 'health-dot error'
                    : online
                      ? 'health-dot'
                      : 'health-dot neutral'
                }
              />
              <div>
                <strong>
                  {accounts.error
                    ? '连接需要检查'
                    : online !== undefined
                      ? `${online} 个账号在线`
                      : '正在连接工作空间'}
                </strong>
                <small>{session.mode === 'demo' ? '演示工作空间' : 'Telegram 连接'}</small>
              </div>
            </div>
            <div className="sidebar-user">
              <span className="user-avatar" aria-hidden="true">
                {initial(session.user?.username || 'admin')}
              </span>
              <div>
                <strong>{session.user?.username || '管理员'}</strong>
                <small>管理员</small>
              </div>
              <Button
                variant="ghost"
                className="icon-button"
                icon={LogOut}
                aria-label="退出登录"
                title="退出登录"
                busy={logoutBusy}
                onClick={onLogout}
              />
            </div>
          </div>
        </aside>
        <div className="main-shell">
          <header className="topbar">
            <div className="topbar-left">
              <span className="mobile-brand">
                <Brand />
              </span>
              <span className="desktop-crumb">
                工作空间
                <Icon icon={ChevronRight} size={14} />
                <strong>{current?.name || '未找到页面'}</strong>
              </span>
              {accountItems.length > 0 && (
                <div className="account-switcher">
                  <Icon icon={UsersRound} size={14} className="account-switcher-icon" />
                  <select
                    aria-label="全局账号筛选"
                    className={selectedAccountId ? 'is-filtered' : ''}
                    value={selectedAccountId}
                    onChange={(event) => setSelectedAccountId(event.target.value)}
                  >
                    <option value="">全部账号</option>
                    {accountItems.map((account) => (
                      <option key={account.id} value={account.id}>
                        {account.name}
                        {!account.enabled
                          ? ' · 停用'
                          : account.status !== 'online'
                            ? ' · 离线'
                            : ''}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <div className="topbar-right">
              <button
                type="button"
                className="cmd-trigger"
                aria-label="打开快捷命令"
                onClick={() => setCommandOpen(true)}
              >
                <Icon icon={Search} size={15} />
                <span>快捷搜索</span>
                <kbd>⌘K</kbd>
              </button>
              {totalAlerts > 0 && (
                <button
                  type="button"
                  className="alert-pill"
                  onClick={() =>
                    navigate(attentionRuns > 0 ? 'runs' : 'accounts', attentionRuns > 0 ? { status: 'attention' } : undefined)
                  }
                >
                  <Icon icon={CircleAlert} size={14} />
                  <span className="tabular">{totalAlerts}</span>
                  <span className="alert-pill-text">项需关注</span>
                </button>
              )}
              <button
                type="button"
                className={`sync-pill ${sync.paused ? 'is-paused' : ''}`}
                aria-label={sync.paused ? '已暂停同步，点击恢复' : '自动同步中，点击暂停'}
                title={sync.paused ? '点击恢复每 4 秒同步' : '每 4 秒同步，点击暂停'}
                onClick={sync.togglePaused}
              >
                <span className="sync-dot" aria-hidden="true" />
                <Icon icon={sync.paused ? Play : Pause} size={12} />
                <span className="sync-pill-text">
                  {sync.paused
                    ? '已暂停'
                    : sync.lastSyncedAt
                      ? `同步 ${timeOnly(sync.lastSyncedAt.toISOString(), true)}`
                      : '同步中'}
                </span>
              </button>
              <Button
                variant="ghost"
                className="topbar-icon-btn"
                icon={theme === 'dark' ? Sun : Moon}
                aria-label={theme === 'dark' ? '切换浅色主题' : '切换暗色主题'}
                title={theme === 'dark' ? '切换浅色主题' : '切换暗色主题'}
                onClick={onToggleTheme}
              />
              <Environment mode={session.mode} />
              <Button
                variant="ghost"
                className="topbar-icon-btn mobile-only-btn"
                icon={LogOut}
                aria-label="退出登录"
                busy={logoutBusy}
                onClick={onLogout}
              />
            </div>
          </header>
          <main className="main-content" id="main-content" tabIndex={-1} ref={main}>
            <ErrorNotice error={logoutError} />
            {session.mode === 'live' && <PendingApps />}
            {page === 'overview' ? (
              <OverviewPage />
            ) : page === 'tasks' ? (
              <TasksPage />
            ) : page === 'accounts' ? (
              <AccountsPage />
            ) : page === 'runs' ? (
              <RunsPage />
            ) : page === 'settings' ? (
              <SettingsPage />
            ) : (
              <Empty
                title="这个页面没有找到"
                action={
                  <RouteLink className="button button-primary" href="/overview">
                    返回工作概览
                  </RouteLink>
                }
              >
                请从导航中选择一个页面继续。
              </Empty>
            )}
          </main>
          <footer className="workspace-footer">
            <span>序 · Telegram 工作台</span>
            <span>
              {session.mode === 'demo'
                ? '演示环境 · 虚拟客户端'
                : `版本 ${session.version}`}
            </span>
          </footer>
        </div>
        <nav className="mobile-nav" aria-label="移动端主导航">
          {nav.map((item) => (
            <RouteLink
              href={`/${item.page}`}
              key={item.page}
              aria-current={page === item.page ? 'page' : undefined}
              className={page === item.page ? 'active' : ''}
            >
              <Icon icon={item.icon} size={20} />
              <span>{item.short}</span>
            </RouteLink>
          ))}
        </nav>
        {commandOpen && (
          <CommandPalette
            accounts={accountItems}
            selectedAccountId={selectedAccountId}
            onSelectAccount={setSelectedAccountId}
            theme={theme}
            onToggleTheme={onToggleTheme}
            onClose={() => setCommandOpen(false)}
          />
        )}
        {toast && (
          <div className="toast" role="status">
            <span>
              <Icon icon={ShieldCheck} />
              {toast}
            </span>
            <Button
              variant="ghost"
              className="icon-button"
              icon={X}
              aria-label="关闭通知"
              onClick={() => setToast('')}
            />
          </div>
        )}
      </div>
    </Workbench.Provider>
  )
}

export class AppErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  componentDidCatch(_error: Error, _info: ErrorInfo) {
    /* User data is deliberately not logged. */
  }
  render() {
    return this.state.failed ? (
      <div className="fatal-error">
        <Brand />
        <Empty
          title="页面遇到了一点问题"
          action={<Button onClick={() => window.location.reload()}>重新加载工作台</Button>}
        >
          请重新加载。未完成的写入应先在运行记录中核对。
        </Empty>
      </div>
    ) : (
      this.props.children
    )
  }
}
