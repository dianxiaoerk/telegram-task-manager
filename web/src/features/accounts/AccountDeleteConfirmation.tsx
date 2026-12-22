import { useState } from 'react'
import { CircleAlert, RefreshCw, Trash2 } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { navigate, useMutation, useResource } from '../../lib/hooks'
import type { Account, Items, Task } from '../../types'
import { Button, Dialog, ErrorNotice, Loading, Notice } from '../../components/ui'

export function AccountDeleteConfirmation({ account, onClose }: { account: Account; onClose: () => void }) {
  const { refreshAccounts, notify } = useWorkbench()
  const [seen] = useState(account)
  const tasks = useResource<Items<Task>>('/tasks')
  const linked = tasks.data?.items.filter((task) => task.account_id === seen.id) ?? []
  const mutation = useMutation()
  const stale = account.revision !== seen.revision || mutation.error?.status === 409
  const blocked = stale || !tasks.data || !!tasks.error || !!linked.length || tasks.loading
  return (
    <Dialog title="删除账号" onClose={onClose} closeDisabled={mutation.busy}>
      <div className="dialog-body">
        <p>将删除「{seen.name}」（版本 {seen.revision}）的账号配置。</p>
        <ErrorNotice error={tasks.error} retry={tasks.refresh} />
        <ErrorNotice error={mutation.error} />
        {stale && (
          <Notice tone="warning">账号或关联状态已更新。请关闭此窗口，核对最新状态后重新发起删除。</Notice>
        )}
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
            <Button icon={RefreshCw} busy={tasks.loading} onClick={tasks.refresh}>
              重新检查关联任务
            </Button>
          </Notice>
        ) : (
          tasks.data && (
            <Notice tone="warning">删除后会断开连接并清除本机授权会话。正在执行的动作和未完成的撤回也会受到删除保护。</Notice>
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
          disabled={blocked}
          busy={mutation.busy}
          onClick={() => {
            if (blocked) return
            void mutation.run(
              (signal) => request('/accounts/' + endpointId(seen.id), {
                method: 'DELETE',
                body: { revision: seen.revision },
                signal,
              }),
              {
                onSuccess: () => {
                  refreshAccounts()
                  notify('账号已删除')
                  onClose()
                },
                onError: () => refreshAccounts(),
              },
            )
          }}
        >
          确认删除账号
        </Button>
      </div>
    </Dialog>
  )
}
