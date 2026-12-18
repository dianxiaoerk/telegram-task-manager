import { ErrorNotice, Notice } from '../../components/ui'
import { isRevisionConflict, type ApiError } from '../../lib/api'

export function TaskWriteError({ error }: { error?: ApiError }) {
  if (error?.status !== 409 || isRevisionConflict(error)) return <ErrorNotice error={error} />
  return (
    <div role="alert">
      <Notice tone="warning">
        <strong>{error.code === 'gateway_rejected' ? '请检查账号和目标对话' : '操作未完成'}</strong>
        {error.message}
      </Notice>
    </div>
  )
}
