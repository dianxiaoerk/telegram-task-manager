import { useEffect, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Clock3,
  History,
  MessageSquare,
  MousePointer2,
  RefreshCw,
  Square,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { endpointId, request } from '../lib/api'
import { dateTime, kindLabel, runLabel, triggerLabel } from '../lib/format'
import { navigate, useMutation, useResource, useRoute } from '../lib/hooks'
import type { Items, Run, RunDetail, RunStatus } from '../types'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorNotice,
  Icon,
  Loading,
  Notice,
  RunBadge,
} from '../components/ui'

export function RunsPage() {
  const route = useRoute()
  const taskId = route.params.get('task_id') || ''
  const runId = route.params.get('run')
  const [status, setStatus] = useState('')
  const [before, setBefore] = useState('')
  const [history, setHistory] = useState<string[]>([])
  useEffect(() => {
    setBefore('')
    setHistory([])
  }, [taskId, status])
  const query = new URLSearchParams({
    limit: '50',
    ...(taskId ? { task_id: taskId } : {}),
    ...(status ? { status } : {}),
    ...(before ? { before } : {}),
  })
  const resource = useResource<Items<Run>>(`/runs?${query}`)
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">ACTIVITY</p>
          <h1>运行记录</h1>
          <p>从触发到每一步动作，完整了解任务的执行过程。</p>
        </div>
        <Button
          icon={RefreshCw}
          busy={resource.loading && !!resource.data}
          onClick={resource.refresh}
        >
          刷新记录
        </Button>
      </div>
      <ErrorNotice error={resource.error} retry={resource.refresh} />
      <div className="panel">
        <div className="records-toolbar">
          <div className="inline-actions">
            <Icon icon={History} />
            <strong>{taskId ? '指定任务的执行记录' : '全部执行记录'}</strong>
            {taskId && (
              <Button variant="ghost" onClick={() => navigate('runs')}>
                清除任务筛选
              </Button>
            )}
          </div>
          <div className="inline-actions">
            <label htmlFor="run-status">执行状态</label>
            <select
              id="run-status"
              value={status}
              onChange={(event) => setStatus(event.target.value)}
            >
              <option value="">全部状态</option>
              {Object.entries(runLabel).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        </div>
        {!resource.data && resource.loading ? (
          <Loading slow={resource.slow} label="正在读取执行轨迹" />
        ) : resource.data?.items.length ? (
          <>
            <div className="run-table-heading">
              <span>任务</span>
              <span>触发 / 时间</span>
              <span>执行结果</span>
              <span />
            </div>
            <div className="run-table">
              {resource.data.items.map((run) => (
                <button
                  type="button"
                  className="run-table-row"
                  key={run.id}
                  aria-label={`查看执行 ${run.task_name} ${dateTime(run.created_at)}`}
                  onClick={() =>
                    navigate('runs', { ...(taskId ? { task_id: taskId } : {}), run: run.id })
                  }
                >
                  <span className="run-task-cell">
                    <span className={`kind-icon kind-${run.kind}`}>
                      <Icon
                        icon={
                          run.kind === 'sign'
                            ? Clock3
                            : run.kind === 'monitor'
                              ? MousePointer2
                              : MessageSquare
                        }
                      />
                    </span>
                    <span>
                      <strong>{run.task_name}</strong>
                      <small>
                        {run.account_name} · {run.target}
                      </small>
                    </span>
                  </span>
                  <span className="run-trigger-cell">
                    <span>{triggerLabel[run.trigger]}</span>
                    <small>{dateTime(run.created_at)}</small>
                  </span>
                  <RunBadge status={run.status} />
                  <Icon icon={ArrowRight} size={17} />
                </button>
              ))}
            </div>
            <div className="pagination">
              <span>
                当前显示 {resource.data.items.length} 条 · 第 {history.length + 1} 页
              </span>
              <div>
                <Button
                  icon={ArrowLeft}
                  disabled={!history.length || resource.loading}
                  onClick={() => {
                    setBefore(history[history.length - 1])
                    setHistory((previous) => previous.slice(0, -1))
                  }}
                >
                  上一页
                </Button>
                <Button
                  icon={ArrowRight}
                  disabled={!resource.data.next_cursor || resource.loading}
                  onClick={() => {
                    setHistory((previous) => [...previous, before])
                    setBefore(resource.data!.next_cursor!)
                  }}
                >
                  下一页
                </Button>
              </div>
            </div>
          </>
        ) : (
          <Empty
            icon={History}
            title={
              resource.error
                ? '暂时无法读取记录'
                : status
                  ? '没有这个状态的执行'
                  : '每一次执行，都会留下轨迹'
            }
          >
            {resource.error
              ? '请检查服务连接并重试。'
              : status
                ? '选择其他状态，或等待任务产生新的执行。'
                : '创建并运行签到任务，或让监听与回复任务收到匹配消息。'}
          </Empty>
        )}
      </div>
      <p className="page-footnote">
        时间按当前浏览器时区显示。已提交表示接口已返回；只有服务确认后才会显示已成功。
      </p>
      {runId && (
        <RunDetails
          key={runId}
          runId={runId}
          onClose={() => navigate('runs', taskId ? { task_id: taskId } : undefined)}
          onUpdated={resource.refresh}
        />
      )}
    </>
  )
}
const actionLabel: Record<string, string> = {
  send: '发送消息',
  wait: '等待',
  click: '点击按钮',
  reply: '回复消息',
  retract: '撤回消息',
  delete: '撤回消息',
}
const actionStatus: Record<string, string> = {
  queued: '排队中',
  sending: '发送意图已记录',
  running: '进行中',
  submitted: '已提交',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
  unknown: '结果未知',
  done: '已完成',
}
export function RunDetails({
  runId,
  onClose,
  onUpdated,
}: {
  runId: string
  onClose: () => void
  onUpdated: () => void
}) {
  const resource = useResource<RunDetail>(`/runs/${endpointId(runId)}`)
  const mutation = useMutation()
  const { notify } = useWorkbench()
  const run = resource.data?.run
  const [confirmCancel, setConfirmCancel] = useState(false)
  return (
    <Dialog
      title="执行详情"
      eyebrow={run ? run.task_name : 'RUN DETAILS'}
      onClose={onClose}
      wide
      closeDisabled={mutation.busy}
    >
      <div className="dialog-body">
        <ErrorNotice error={resource.error} retry={resource.refresh} />
        <ErrorNotice error={mutation.error} />
        {!resource.data && resource.loading && (
          <Loading slow={resource.slow} label="正在读取本次执行" />
        )}
        {run && (
          <>
            <div className="run-detail-status">
              <RunBadge status={run.status} />
              <Badge>{triggerLabel[run.trigger]}</Badge>
              <span>任务版本 {run.task_revision}</span>
            </div>
            <dl className="run-facts">
              <div>
                <dt>执行账号</dt>
                <dd>{run.account_name}</dd>
              </div>
              <div>
                <dt>目标对话</dt>
                <dd className="mono">{run.target}</dd>
              </div>
              <div>
                <dt>任务类型</dt>
                <dd>{kindLabel[run.kind]}</dd>
              </div>
              <div>
                <dt>创建时间</dt>
                <dd>{dateTime(run.created_at, { second: '2-digit' })}</dd>
              </div>
              <div>
                <dt>开始时间</dt>
                <dd>{dateTime(run.started_at, { second: '2-digit' })}</dd>
              </div>
              <div>
                <dt>结束时间</dt>
                <dd>{dateTime(run.finished_at, { second: '2-digit' })}</dd>
              </div>
            </dl>
            {run.reason && (
              <Notice
                tone={run.status === 'failed' || run.status === 'unknown' ? 'warning' : 'info'}
              >
                {run.reason}
              </Notice>
            )}
            {run.status === 'submitted' && (
              <Notice>接口已经返回。本次记录尚未表示签到或业务操作成功。</Notice>
            )}
            {run.status === 'unknown' && (
              <Notice tone="warning">
                服务无法确定远端结果，因此没有自动重试。请先核对结果，再决定下一步操作。
              </Notice>
            )}
            <div className="section-heading">
              <div>
                <h3>逐步动作</h3>
                <p>动作意图先记录，再向远端提交。</p>
              </div>
              <Badge>{resource.data?.actions.length ?? 0} 个动作</Badge>
            </div>
            {resource.data?.actions.length ? (
              <ol className="action-timeline">
                {resource.data.actions.map((action, index) => (
                  <li key={action.id}>
                    <span
                      className={`action-marker ${action.status === 'failed' || action.status === 'unknown' ? 'attention' : ''}`}
                    >
                      <Icon
                        icon={
                          action.type === 'wait'
                            ? Clock3
                            : action.type === 'click'
                              ? MousePointer2
                              : action.status === 'succeeded'
                                ? Check
                                : MessageSquare
                        }
                        size={16}
                      />
                    </span>
                    <div>
                      <div className="action-title">
                        <strong>
                          {index + 1}. {actionLabel[action.type] || action.type}
                        </strong>
                        <Badge
                          tone={
                            action.status === 'failed'
                              ? 'red'
                              : action.status === 'unknown'
                                ? 'amber'
                                : action.status === 'submitted'
                                  ? 'blue'
                                  : 'neutral'
                          }
                        >
                          {actionStatus[action.status] || action.status}
                        </Badge>
                      </div>
                      <p>{action.reason || '没有补充信息'}</p>
                      <small>
                        {dateTime(action.created_at, { second: '2-digit' })}
                        {action.message_id != null ? ` · 消息 ID ${action.message_id}` : ''}
                      </small>
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="field-hint">尚无动作记录。排队或取消的执行可能没有发出动作。</p>
            )}
            <p className="record-id mono">执行 ID · {run.id}</p>
            {confirmCancel && (
              <Notice tone="warning">
                <p>将取消尚未发出的后续动作。已在网络中的操作会如实保留结果。</p>
                <div className="inline-actions">
                  <Button onClick={() => setConfirmCancel(false)} disabled={mutation.busy}>
                    继续等待
                  </Button>
                  <Button
                    variant="danger"
                    busy={mutation.busy}
                    onClick={() =>
                      void mutation.run(
                        (signal) =>
                          request<Run>(`/runs/${endpointId(runId)}/cancel`, {
                            method: 'POST',
                            signal,
                          }),
                        {
                          onSuccess: () => {
                            setConfirmCancel(false)
                            resource.refresh()
                            onUpdated()
                            notify('取消请求已处理，请查看最新状态')
                          },
                        },
                      )
                    }
                  >
                    确认取消执行
                  </Button>
                </div>
              </Notice>
            )}
          </>
        )}
      </div>
      <div className="dialog-footer">
        <Button onClick={onClose} disabled={mutation.busy}>
          关闭
        </Button>
        {run && (['queued', 'running'] as RunStatus[]).includes(run.status) && !confirmCancel && (
          <Button icon={Square} onClick={() => setConfirmCancel(true)}>
            取消后续动作
          </Button>
        )}
      </div>
    </Dialog>
  )
}
