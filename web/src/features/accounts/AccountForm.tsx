import { useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { endpointId, request } from '../../lib/api'
import { useMutation } from '../../lib/hooks'
import type { Account, Items } from '../../types'
import { Button, Dialog, ErrorNotice, Field, Notice } from '../../components/ui'

export function AccountForm({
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
