import { useState } from 'react'
import { Pencil, Power, RefreshCw, Trash2 } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { dateTime, initial } from '../../lib/format'
import { useMutation } from '../../lib/hooks'
import type { Account } from '../../types'
import { Badge, Button, ErrorNotice } from '../../components/ui'
import { AccountDeleteConfirmation } from './AccountDeleteConfirmation'
import { AccountForm } from './AccountForm'

const accountStatus = { online: '在线', offline: '离线', connecting: '连接中', error: '连接异常' }

export function AccountCard({ account }: { account: Account }) {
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
      {deleting && <AccountDeleteConfirmation account={account} onClose={() => setDeleting(false)} />}
    </article>
  )
}
