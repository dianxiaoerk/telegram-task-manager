import { Component, useEffect, useRef, useState } from 'react'
import type { ErrorInfo, ReactNode } from 'react'
import {
  Activity,
  ArrowRight,
  CheckCheck,
  ChevronRight,
  Ellipsis,
  LayoutGrid,
  ListChecks,
  LogOut,
  Radio,
  Settings2,
  ShieldCheck,
  UsersRound,
  X,
} from 'lucide-react'
import { Workbench } from './context'
import { ApiError, request, setCsrfToken } from './lib/api'
import { initial } from './lib/format'
import { useMutation, useResource, useRoute } from './lib/hooks'
import type { Page } from './lib/hooks'
import type { Account, Items, Session, Settings } from './types'
import {
  Button,
  Dialog,
  Empty,
  Environment,
  ErrorNotice,
  Field,
  Icon,
  Loading,
  Notice,
} from './components/ui'
import { OverviewPage } from './pages/Overview'
import { TasksPage } from './pages/Tasks'
import { AccountsPage } from './pages/Accounts'
import { RunsPage } from './pages/Runs'
import { SettingsPage } from './pages/Settings'

const nav = [
  { page: 'overview' as Page, name: '工作概览', short: '概览', icon: LayoutGrid },
  { page: 'tasks' as Page, name: '任务中心', short: '任务', icon: ListChecks },
  { page: 'accounts' as Page, name: '账号管理', short: '账号', icon: UsersRound },
  { page: 'runs' as Page, name: '运行记录', short: '记录', icon: Activity },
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
      <span>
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
        onRetry={resource.refresh}
        onAuthenticated={authenticated}
      />
    )
  return (
    <Workspace
      session={session}
      logoutBusy={logout.busy}
      logoutError={logout.error}
      onLogout={() =>
        void logout.run((signal) => request('/auth/logout', { method: 'POST', signal }), {
          onSuccess: () => {
            setCsrfToken(undefined)
            setSession({ ...session, authenticated: false })
            setExpired(false)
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
  onRetry,
  onAuthenticated,
}: {
  session?: Session
  loading: boolean
  error?: ApiError
  expired: boolean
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
        <Environment mode={session?.mode} />
      </header>
      <main className="login-layout">
        <section className="login-intro">
          <p className="eyebrow">A LITTLE ORDER, EVERY DAY.</p>
          <h1>
            让每一件小事，
            <br />
            都有自己的<span>节奏。</span>
          </h1>
          <p className="login-description">
            签到、监听、回复。
            <br />
            一个清晰的工作空间，安排你的 Telegram 日常。
          </p>
          <div className="login-features">
            {[
              { icon: CheckCheck, title: '日常有序', text: '把重复操作编排为可控的任务' },
              { icon: Radio, title: '响应及时', text: '让匹配的消息触发合适的动作' },
              { icon: Activity, title: '过程清晰', text: '从触发到结果，每一步都有记录' },
            ].map((item) => (
              <div key={item.title}>
                <span>
                  <Icon icon={item.icon} size={22} />
                </span>
                <p>
                  <strong>{item.title}</strong>
                  <small>{item.text}</small>
                </p>
              </div>
            ))}
          </div>
        </section>
        <section className="login-card" aria-labelledby="login-title">
          <div className="login-card-heading">
            <span className="eyebrow">WELCOME TO YOUR WORKSPACE</span>
            <h2 id="login-title">让日常，从容开始</h2>
            <p>
              {demo
                ? '进入演示工作台，探索完整的任务流程。'
                : '登录你的工作空间，继续安排今天的日常。'}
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
        <span>序 · 把日常交给秩序</span>
        <span>{session?.version || 'TELEGRAM WORKSPACE'}</span>
      </footer>
    </div>
  )
}
function Workspace({
  session,
  logoutBusy,
  logoutError,
  onLogout,
}: {
  session: Session
  logoutBusy: boolean
  logoutError?: ApiError
  onLogout: () => void
}) {
  const accounts = useResource<Items<Account>>('/accounts')
  const settings = useResource<Settings>('/settings', false)
  const route = useRoute()
  const [more, setMore] = useState(false)
  const [toast, setToast] = useState('')
  const main = useRef<HTMLElement>(null)
  const current = nav.find((item) => item.page === route.page)
  const online = accounts.data?.items.filter(
    (account) => account.enabled && account.status === 'online',
  ).length
  useEffect(() => {
    main.current?.focus({ preventScroll: true })
    window.scrollTo({ top: 0, behavior: 'instant' })
    document.title = `${current?.name || '未找到页面'} · 序`
  }, [route.page])
  useEffect(() => {
    if (!toast) return
    const timer = setTimeout(() => setToast(''), 5000)
    return () => clearTimeout(timer)
  }, [toast])
  return (
    <Workbench.Provider
      value={{
        session,
        accounts: accounts.data?.items ?? [],
        accountsError: accounts.error,
        accountsLoading: accounts.loading,
        refreshAccounts: accounts.refresh,
        settings: settings.data,
        settingsError: settings.error,
        refreshSettings: settings.refresh,
        notify: setToast,
      }}
    >
      <div className="app-shell">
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
          <a href="#/overview" aria-label="序，返回概览" className="brand-link">
            <Brand />
          </a>
          <div className="workspace-label">
            工作空间<span>WORKSPACE</span>
          </div>
          <nav className="desktop-nav" aria-label="主导航">
            {nav.map((item) => (
              <a
                key={item.page}
                href={`#/${item.page}`}
                className={route.page === item.page ? 'active' : ''}
                aria-current={route.page === item.page ? 'page' : undefined}
              >
                <Icon icon={item.icon} size={20} />
                <span>{item.name}</span>
                {item.page === 'tasks' && (
                  <ChevronRight size={14} aria-hidden="true" className="nav-arrow" />
                )}
              </a>
            ))}
          </nav>
          <div className="sidebar-bottom">
            <div className="workspace-health">
              <span
                className={
                  accounts.error ? 'health-dot error' : online ? 'health-dot' : 'health-dot neutral'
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
                <small>{session.mode === 'demo' ? '演示工作空间' : '本地工作空间'}</small>
              </div>
            </div>
            <div className="sidebar-user">
              <span className="user-avatar">{initial(session.user?.username || 'admin')}</span>
              <div>
                <strong>{session.user?.username || '管理员'}</strong>
                <small>工作空间管理员</small>
              </div>
              <Button
                variant="ghost"
                className="icon-button"
                icon={LogOut}
                aria-label="退出登录"
                busy={logoutBusy}
                onClick={onLogout}
              />
            </div>
          </div>
        </aside>
        <div className="main-shell">
          <header className="topbar">
            <div className="topbar-breadcrumb">
              <span className="mobile-brand">
                <Brand />
              </span>
              <span className="desktop-crumb">
                工作空间
                <Icon icon={ChevronRight} size={14} />
                <strong>{current?.name || '未找到页面'}</strong>
              </span>
            </div>
            <div className="topbar-right">
              <span className="today-label">
                {new Intl.DateTimeFormat('zh-CN', {
                  month: 'long',
                  day: 'numeric',
                  weekday: 'short',
                }).format(new Date())}
              </span>
              <Environment mode={session.mode} />
              <span
                className="topbar-avatar"
                aria-label={`当前用户 ${session.user?.username || '管理员'}`}
              >
                {initial(session.user?.username || 'admin')}
              </span>
            </div>
          </header>
          <main className="main-content" id="main-content" tabIndex={-1} ref={main}>
            <ErrorNotice error={logoutError} />
            {route.page === 'overview' ? (
              <OverviewPage />
            ) : route.page === 'tasks' ? (
              <TasksPage />
            ) : route.page === 'accounts' ? (
              <AccountsPage />
            ) : route.page === 'runs' ? (
              <RunsPage />
            ) : route.page === 'settings' ? (
              <SettingsPage />
            ) : (
              <Empty
                title="这个页面没有找到"
                action={
                  <a className="button button-primary" href="#/overview">
                    返回工作概览
                  </a>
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
                ? '演示环境 · 所有操作仅使用虚拟客户端'
                : `版本 ${session.version}`}
            </span>
          </footer>
        </div>
        <nav className="mobile-nav" aria-label="移动端主导航">
          {nav.slice(0, 3).map((item) => (
            <a
              href={`#/${item.page}`}
              key={item.page}
              aria-current={route.page === item.page ? 'page' : undefined}
              className={route.page === item.page ? 'active' : ''}
            >
              <Icon icon={item.icon} size={22} />
              <span>{item.short}</span>
            </a>
          ))}
          <button
            type="button"
            onClick={() => setMore(true)}
            aria-haspopup="dialog"
            aria-expanded={more}
            className={route.page === 'runs' || route.page === 'settings' ? 'active' : ''}
          >
            <Icon icon={Ellipsis} size={22} />
            <span>更多</span>
          </button>
        </nav>
        {more && (
          <Dialog title="更多工作空间功能" onClose={() => setMore(false)}>
            <div className="more-menu">
              {nav.slice(3).map((item) => (
                <a
                  key={item.page}
                  href={`#/${item.page}`}
                  onClick={() => setMore(false)}
                  aria-current={route.page === item.page ? 'page' : undefined}
                >
                  <Icon icon={item.icon} size={21} />
                  <span>{item.name}</span>
                  <Icon icon={ChevronRight} size={18} />
                </a>
              ))}
              <div className="more-environment">
                <Environment mode={session.mode} />
                <span>{session.user?.username || '管理员'}</span>
              </div>
              <ErrorNotice error={logoutError} />
              <Button icon={LogOut} busy={logoutBusy} onClick={onLogout}>
                退出登录
              </Button>
            </div>
          </Dialog>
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
