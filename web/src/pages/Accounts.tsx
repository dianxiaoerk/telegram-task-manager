import { useState } from 'react'
import {
  Cable,
  CircleAlert,
  Pencil,
  Plus,
  Power,
  QrCode,
  RefreshCw,
  ShieldCheck,
  Trash2,
  UsersRound,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { endpointId, request } from '../lib/api'
import { dateTime, initial } from '../lib/format'
import { navigate, useMutation, useResource } from '../lib/hooks'
import type { Account, Items, Task } from '../types'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorNotice,
  Field,
  Icon,
  Loading,
  Notice,
} from '../components/ui'
import { QrLogin } from '../components/QrLogin'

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
          <p className="eyebrow">CONNECTIONS</p>
          <h1>账号管理</h1>
          <p>每一个账号，都是任务开始的地方。</p>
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
          <Icon icon={ShieldCheck} size={20} />
          <p>当前使用虚拟客户端。账号、扫码和发送行为都在演示环境中完成。</p>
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
        <Icon icon={Cable} size={20} />
        <div>
          <h3>连接有状态，操作有边界</h3>
          <p>停用账号将阻止新的任务执行。有关联任务的账号受到删除保护，请先调整或删除关联任务。</p>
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
const accountStatus = { online: '在线', offline: '离线', connecting: '连接中', error: '连接异常' }
function AccountCard({ account }: { account: Account }) {
  const { refreshAccounts, notify } = useWorkbench()
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [conflict, setConflict] = useState(false)
  const mutation = useMutation()
  const status = account.enabled ? accountStatus[account.status] : '已停用'
  return (
    <article className="account-card panel">
      <div className="account-card-top">
        <span className={`account-avatar ${account.mode === 'demo' ? 'avatar-blue' : ''}`}>
          {initial(account.name)}
        </span>
        <Badge
          dot
          tone={
            !account.enabled
              ? 'neutral'
              : account.status === 'online'
                ? 'green'
                : account.status === 'error'
                  ? 'red'
                  : 'amber'
          }
        >
          {status}
        </Badge>
      </div>
      <h2>{account.name}</h2>
      <p className="account-username">
        {account.username ? `@${account.username.replace(/^@/, '')}` : '尚无用户名'}
      </p>
      <div className="account-card-meta">
        <span>{account.mode === 'demo' ? '虚拟账号' : 'Telegram 账号'}</span>
        <span>版本 {account.revision}</span>
      </div>
      <p className="account-updated">更新于 {dateTime(account.updated_at)}</p>
      <ErrorNotice error={mutation.error}>
        {conflict && (
          <Button
            icon={RefreshCw}
            onClick={() => {
              refreshAccounts()
              setConflict(false)
              mutation.clearError()
            }}
          >
            刷新账号版本
          </Button>
        )}
      </ErrorNotice>
      <div className="account-card-actions">
        <Button
          icon={Power}
          busy={mutation.busy}
          disabled={conflict}
          onClick={() =>
            void mutation.run(
              (signal) =>
                request<Account>(`/accounts/${endpointId(account.id)}`, {
                  method: 'PATCH',
                  body: { revision: account.revision, enabled: !account.enabled },
                  signal,
                }),
              {
                onSuccess: () => {
                  refreshAccounts()
                  notify(account.enabled ? '账号已停用' : '账号已启用')
                },
                onError: (error) => {
                  if (error.status === 409) setConflict(true)
                },
              },
            )
          }
        >
          {account.enabled ? '停用' : '启用'}
        </Button>
        <Button
          variant="ghost"
          className="icon-button"
          icon={Pencil}
          aria-label={`重命名账号 ${account.name}`}
          onClick={() => setEditing(true)}
        />
        <Button
          variant="ghost"
          className="icon-button danger-text"
          icon={Trash2}
          aria-label={`删除账号 ${account.name}`}
          onClick={() => setDeleting(true)}
        />
      </div>
      {editing && (
        <AccountForm
          account={account}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false)
            refreshAccounts()
            notify('账号名称已更新')
          }}
        />
      )}
      {deleting && <DeleteAccount account={account} onClose={() => setDeleting(false)} />}
    </article>
  )
}
function AccountForm({
  account,
  onClose,
  onSaved,
}: {
  account?: Account
  onClose: () => void
  onSaved: () => void
}) {
  const [name, setName] = useState(account?.name || '')
  const [revision, setRevision] = useState(account?.revision)
  const [invalid, setInvalid] = useState('')
  const [conflict, setConflict] = useState(false)
  const mutation = useMutation()
  const reload = useMutation()
  return (
    <Dialog
      title={account ? '修改账号名称' : '添加演示账号'}
      onClose={onClose}
      closeDisabled={mutation.busy || reload.busy}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault()
          if (!name.trim() || [...name.trim()].length > 80) {
            setInvalid('请填写 1 至 80 个字符的账号名称。')
            return
          }
          void mutation.run(
            (signal) =>
              request<Account>(account ? `/accounts/${endpointId(account.id)}` : '/accounts/demo', {
                method: account ? 'PATCH' : 'POST',
                body: account ? { revision, name: name.trim() } : { name: name.trim() },
                signal,
              }),
            {
              onSuccess: onSaved,
              onError: (error) => {
                if (error.status === 409) setConflict(true)
                if (error.fields.name) setInvalid(error.fields.name)
              },
            },
          )
        }}
      >
        <div className="dialog-body">
          {!account && <Notice>将创建一个已连接的虚拟账号，用于完整体验任务流程。</Notice>}
          <ErrorNotice error={mutation.error} />
          <ErrorNotice error={reload.error} />
          <Field label="账号名称" htmlFor="account-name" error={invalid}>
            <input
              id="account-name"
              autoFocus
              autoComplete="off"
              maxLength={80}
              value={name}
              aria-invalid={!!invalid}
              aria-describedby={invalid ? 'account-name-error' : undefined}
              disabled={mutation.busy}
              onChange={(event) => {
                setName(event.target.value)
                setInvalid('')
              }}
              placeholder="例如：日常任务账号"
            />
          </Field>
          {conflict && (
            <Notice tone="warning">
              <p>账号已有更新。重新加载版本会保留你输入的名称。</p>
              <Button
                busy={reload.busy}
                icon={RefreshCw}
                onClick={() =>
                  void reload.run((signal) => request<Items<Account>>('/accounts', { signal }), {
                    onSuccess: (data) => {
                      const latest = data.items.find((item) => item.id === account?.id)
                      if (latest) {
                        setRevision(latest.revision)
                        setConflict(false)
                        mutation.clearError()
                      } else setInvalid('这个账号已被删除。')
                    },
                  })
                }
              >
                重新加载版本，保留输入
              </Button>
            </Notice>
          )}
        </div>
        <div className="dialog-footer">
          <Button onClick={onClose} disabled={mutation.busy}>
            取消
          </Button>
          <Button
            type="submit"
            variant="primary"
            busy={mutation.busy}
            disabled={conflict || reload.busy}
          >
            {account ? '保存名称' : '添加演示账号'}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
function DeleteAccount({ account, onClose }: { account: Account; onClose: () => void }) {
  const { refreshAccounts, notify } = useWorkbench()
  const tasks = useResource<Items<Task>>('/tasks', false)
  const linked = tasks.data?.items.filter((task) => task.account_id === account.id) ?? []
  const mutation = useMutation()
  const [revision, setRevision] = useState(account.revision)
  const reload = useMutation()
  return (
    <Dialog title="删除账号" onClose={onClose} closeDisabled={mutation.busy || reload.busy}>
      <div className="dialog-body">
        <p>正在检查「{account.name}」的关联任务。</p>
        <ErrorNotice error={tasks.error} retry={tasks.refresh} />
        <ErrorNotice error={mutation.error}>
          {mutation.error?.status === 409 && (
            <Button
              busy={reload.busy}
              onClick={() => {
                tasks.refresh()
                void reload.run((signal) => request<Items<Account>>('/accounts', { signal }), {
                  onSuccess: (data) => {
                    const latest = data.items.find((item) => item.id === account.id)
                    if (latest) setRevision(latest.revision)
                    refreshAccounts()
                    mutation.clearError()
                  },
                })
              }}
            >
              刷新关联任务与版本
            </Button>
          )}
        </ErrorNotice>
        <ErrorNotice error={reload.error} />
        {tasks.loading && !tasks.data ? (
          <Loading label="正在检查删除保护" />
        ) : linked.length ? (
          <Notice tone="warning">
            <strong>这个账号受到删除保护</strong>
            <p>仍有 {linked.length} 项任务使用此账号，请先调整它们。</p>
            <ul>
              {linked.slice(0, 5).map((task) => (
                <li key={task.id}>
                  <button
                    type="button"
                    className="inline-link"
                    onClick={() => {
                      onClose()
                      navigate('tasks', { task: task.id })
                    }}
                  >
                    {task.name}
                  </button>
                </li>
              ))}
            </ul>
            {linked.length > 5 && <p>以及另外 {linked.length - 5} 项任务。</p>}
          </Notice>
        ) : (
          tasks.data && (
            <Notice tone="warning">没有关联任务。删除后此账号将断开连接，操作无法撤销。</Notice>
          )
        )}
      </div>
      <div className="dialog-footer">
        <Button onClick={onClose} disabled={mutation.busy}>
          保留账号
        </Button>
        <Button
          variant="danger"
          icon={linked.length ? CircleAlert : Trash2}
          disabled={
            !tasks.data ||
            !!tasks.error ||
            !!linked.length ||
            tasks.loading ||
            reload.busy ||
            !!mutation.error
          }
          busy={mutation.busy}
          onClick={() =>
            void mutation.run(
              (signal) =>
                request(`/accounts/${endpointId(account.id)}`, {
                  method: 'DELETE',
                  body: { revision },
                  signal,
                }),
              {
                onSuccess: () => {
                  refreshAccounts()
                  notify('账号已删除')
                  onClose()
                },
              },
            )
          }
        >
          确认删除账号
        </Button>
      </div>
    </Dialog>
  )
}
