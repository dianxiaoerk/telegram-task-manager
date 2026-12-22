import { useState } from 'react'
import { Cable, Plus, QrCode, ShieldCheck, UsersRound } from 'lucide-react'
import { useWorkbench } from '../context'
import { Badge, Button, Empty, ErrorNotice, Icon, Loading, Notice, RouteLink } from '../components/ui'
import { AccountCard } from '../features/accounts/AccountCard'
import { AccountForm } from '../features/accounts/AccountForm'
import { QrLogin } from '../features/accounts/QrLogin'

export function AccountsPage() {
  const {
    session,
    accounts,
    accountsError,
    accountsLoading,
    refreshAccounts,
    settings,
    settingsError,
    refreshSettings,
    notify,
  } = useWorkbench()
  const [adding, setAdding] = useState(false)
  const [qr, setQr] = useState(false)
  const demo = session.mode === 'demo'

  return (
    <>
      <div className="page-heading">
        <div>
          <h1>账号管理</h1>
          <p>扫码连接 Telegram，管理在线状态与执行权限。</p>
        </div>
        <div className="heading-actions">
          {settings?.capabilities.qr_login && (
            <Button
              icon={QrCode}
              variant={demo ? 'secondary' : 'primary'}
              onClick={() => setQr(true)}
            >
              {demo ? '模拟扫码连接' : '扫码连接账号'}
            </Button>
          )}
          {demo && (
            <Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>
              添加演示账号
            </Button>
          )}
        </div>
      </div>
      <ErrorNotice error={accountsError} retry={refreshAccounts} />
      <ErrorNotice error={settingsError} retry={refreshSettings} />
      {demo && (
        <div className="account-environment-note">
          <Icon icon={ShieldCheck} size={19} />
          <p>当前使用虚拟客户端。账号、扫码和发送行为都在隔离演示环境中完成。</p>
          <Badge tone="amber">演示环境</Badge>
        </div>
      )}
      {!settings?.capabilities.qr_login && !demo && settings && (
        <Notice>当前服务未开放扫码连接。请由管理员检查 Telegram 接入配置。</Notice>
      )}
      <div className="section-caption">
        <span>
          全部账号 <strong>{accounts.length}</strong>
        </span>
        <span>
          {accounts.filter((account) => account.enabled && account.status === 'online').length}{' '}
          个在线
        </span>
      </div>
      {accountsLoading && !accounts.length ? (
        <div className="panel">
          <Loading />
        </div>
      ) : !accounts.length ? (
        <div className="panel">
          <Empty
            icon={UsersRound}
            title="连接你的第一个账号"
            action={
              demo ? (
                <Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>
                  添加演示账号
                </Button>
              ) : settings?.capabilities.qr_login ? (
                <Button variant="primary" icon={QrCode} onClick={() => setQr(true)}>
                  扫码连接账号
                </Button>
              ) : undefined
            }
          >
            账号连接完成后，就可以为它安排签到、消息监听和自动回复。
          </Empty>
        </div>
      ) : (
        <div className="accounts-grid">
          {accounts.map((account) => (
            <AccountCard key={account.id} account={account} />
          ))}
        </div>
      )}
      <div className="connection-notes">
        <Icon icon={Cable} size={19} />
        <div>
          <h3>账号与任务关联</h3>
          <p>停用账号会暂停其名下新任务的执行；删除账号前，请先调整或删除关联任务。</p>
          {accounts.some((account) => account.enabled && account.status === 'online') && (
            <RouteLink className="text-link" href="/tasks">
              前往任务中心编排任务
            </RouteLink>
          )}
        </div>
      </div>
      {adding && (
        <AccountForm
          onClose={() => setAdding(false)}
          onSaved={() => {
            setAdding(false)
            refreshAccounts()
            notify('演示账号已添加')
          }}
        />
      )}
      {qr && <QrLogin onClose={() => setQr(false)} />}
    </>
  )
}
