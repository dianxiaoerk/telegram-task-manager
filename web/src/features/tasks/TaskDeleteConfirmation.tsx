import { useState } from 'react'
import { Trash2 } from 'lucide-react'
import { Button, Dialog, Notice } from '../../components/ui'
import { endpointId, isRevisionConflict, request } from '../../lib/api'
import { useMutation } from '../../lib/hooks'
import type { Task } from '../../types'
import { TaskWriteError } from './TaskWriteError'

export function TaskDeleteConfirmation({
  task,
  onClose,
  onRefresh,
  onDeleted,
}: {
  task: Task
  onClose: () => void
  onRefresh: () => void
  onDeleted: () => void
}) {
  // Polling can invalidate the confirmation, but must never change what it authorizes.
  const [seen] = useState(task)
  const remove = useMutation()
  const stale =
    task.id !== seen.id || task.revision !== seen.revision || isRevisionConflict(remove.error)
  const confirm = () => {
    if (stale) return
    void remove.run(
      (signal) =>
        request(`/tasks/${endpointId(seen.id)}`, {
          method: 'DELETE',
          body: { revision: seen.revision },
          signal,
        }),
      {
        onSuccess: onDeleted,
        onError: (error) => {
          if (isRevisionConflict(error) || error.status === 404) onRefresh()
        },
      },
    )
  }
  return (
    <Dialog title="删除这项任务？" onClose={onClose} closeDisabled={remove.busy}>
      <div className="dialog-body">
        <p>
          将删除「{seen.name}」（版本 {seen.revision}）的任务配置。
        </p>
        <p>
          目标对话 <span className="mono">{seen.target}</span>
        </p>
        <p>已有执行记录与撤回义务会保留。</p>
        <TaskWriteError error={remove.error} />
        {stale && (
          <Notice tone="warning">任务已更新。请关闭此窗口，核对最新版本后重新发起删除。</Notice>
        )}
      </div>
      <div className="dialog-footer">
        <Button onClick={onClose} disabled={remove.busy}>
          保留任务
        </Button>
        <Button
          variant="danger"
          icon={Trash2}
          busy={remove.busy}
          disabled={stale}
          onClick={confirm}
        >
          确认删除
        </Button>
      </div>
    </Dialog>
  )
}
