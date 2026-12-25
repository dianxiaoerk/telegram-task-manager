import { useState } from 'react'
import {
  Check,
  ChevronDown,
  Clock3,
  ExternalLink,
  MessageSquare,
  MousePointer2,
  Square,
} from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { activityLabel, dateTime, durationLabel, kindLabel, triggerLabel } from '../../lib/format'
import { useMutation, useResource } from '../../lib/hooks'
import type { AppPrompt, Run, RunDetail, RunStatus } from '../../types'
import {
  Badge,
  Button,
  CopyButton,
  Dialog,
  ErrorNotice,
  Icon,
  Loading,
  Notice,
  RunBadge,
} from '../../components/ui'
import { RetractionReceipt } from './RetractionReceipt'
import { MiniAppPrompt } from './MiniApps'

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
  const [opening, setOpening] = useState<AppPrompt>()
  const resource = useResource<RunDetail>(`/runs/${endpointId(runId)}`)
  const prompt = opening ?? resource.data?.mini_app
  const mutation = useMutation()
  const { notify } = useWorkbench()
  const run = resource.data?.run
  const [confirmCancel, setConfirmCancel] = useState(false)
  const totalDuration = run ? durationLabel(run.started_at || run.created_at, run.finished_at) : ''

  return (
    <Dialog
      title="执行详情"
      eyebrow={run ? (run.current_task_name ?? run.task_name) : undefined}
      onClose={onClose}
      wide
      closeDisabled={mutation.busy || !!opening}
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
              {run.wave && (
                <Badge tone="blue">
                  时段 {run.wave.time}（{run.wave.index + 1}/{run.wave.total}）
                </Badge>
              )}
              {totalDuration && <Badge>耗时 {totalDuration}</Badge>}
              <span>任务版本 {run.task_revision}</span>
            </div>
            <dl className="run-facts">
              {run.current_task_name && (
                <div>
                  <dt>执行时的任务名称</dt>
                  <dd>{run.task_name}</dd>
                </div>
              )}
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
                <dd>{run.activity ? activityLabel[run.activity] : kindLabel[run.kind]}</dd>
              </div>
              {run.activity === 'giveaway' && (
                <>
                  <div>
                    <dt>报名结果</dt>
                    <dd>待活动回执确认</dd>
                  </div>
                  <div>
                    <dt>开奖结果</dt>
                    <dd>到活动中查看</dd>
                  </div>
                </>
              )}
              <div>
                <dt>创建时间</dt>
                <dd className="tabular">{dateTime(run.created_at, { second: '2-digit' })}</dd>
              </div>
              <div>
                <dt>开始 / 结束时间</dt>
                <dd className="tabular">
                  {dateTime(run.started_at, { second: '2-digit' })} →{' '}
                  {dateTime(run.finished_at, { second: '2-digit' })}
                </dd>
              </div>
            </dl>
            {prompt && !confirmCancel && (
              <MiniAppPrompt
                prompt={prompt}
                onOpening={(busy) => setOpening(busy ? prompt : undefined)}
                onChange={() => {
                  resource.refresh()
                  onUpdated()
                }}
              />
            )}
            {run.reason && !resource.data?.mini_app && (
              <Notice
                tone={run.status === 'failed' || run.status === 'unknown' ? 'warning' : 'info'}
              >
                {run.reason}
              </Notice>
            )}
            {run.status === 'submitted' && (
              <Notice>
                {run.activity === 'giveaway'
                  ? '活动操作已提交，报名和开奖结果以活动方的回执为准。'
                  : run.activity === 'red_packet'
                    ? '领取流程的操作已提交，红包结果以 Telegram 回执为准。'
                    : '接口已经返回。本次记录尚未表示签到或业务操作成功。'}
              </Notice>
            )}
            {run.status === 'unknown' && (
              <Notice tone="warning">
                服务无法确定远端结果，因此没有自动重试。请先核对结果，再决定下一步操作。
              </Notice>
            )}
            {resource.data?.source_url && (
              <a
                className="text-link"
                href={resource.data.source_url}
                rel="noreferrer"
                target="_blank"
              >
                在 Telegram 查看原消息 <Icon icon={ExternalLink} size={15} />
              </a>
            )}
            <div className="section-heading">
              <div>
                <h3>逐步动作</h3>
                <p>按执行顺序查看发送、等待和点击的结果与耗时。</p>
              </div>
              <Badge>{resource.data?.actions.length ?? 0} 个动作</Badge>
            </div>
            {resource.data?.actions.length ? (
              <ol className="action-timeline">
                {resource.data.actions.map((action) => {
                  const elapsed = durationLabel(action.created_at, action.finished_at)
                  return (
                    <li key={action.id}>
                      <span
                        className={`action-marker ${
                          action.status === 'failed'
                            ? 'failed'
                            : action.status === 'unknown'
                              ? 'attention'
                              : ''
                        }`}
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
                          size={15}
                        />
                      </span>
                      <div>
                        <div className="action-title">
                          <strong>
                            {action.step_index + 1}. {actionLabel[action.type] || action.type}
                          </strong>
                          <Badge
                            dot
                            pulse={action.status === 'running' || action.status === 'sending'}
                            tone={
                              action.status === 'failed'
                                ? 'red'
                                : action.status === 'unknown'
                                  ? 'amber'
                                  : action.status === 'running' || action.status === 'sending'
                                    ? 'sky'
                                    : action.status === 'submitted'
                                      ? 'blue'
                                      : action.status === 'succeeded' || action.status === 'done'
                                        ? 'green'
                                        : 'neutral'
                            }
                          >
                            {action.status === 'sending' && action.type === 'wait'
                              ? '等待中'
                              : actionStatus[action.status] || action.status}
                          </Badge>
                        </div>
                        <p className="action-reason">{action.reason || '已按步骤处理'}</p>
                        <div className="action-meta">
                          <span>{dateTime(action.created_at, { second: '2-digit' })}</span>
                          {elapsed && <span>· 耗时 {elapsed}</span>}
                          {action.message_id != null && <span>· 消息 #{action.message_id}</span>}
                        </div>
                        <details className="tech-details">
                          <summary>
                            技术详情
                            <Icon icon={ChevronDown} size={14} />
                          </summary>
                          <div className="tech-details-body">
                            <span className="mono">
                              动作 ID · {action.id}
                              {action.message_id != null ? ` · 消息 ID ${action.message_id}` : ''}
                            </span>
                            <CopyButton value={action.id} label="复制 ID" />
                          </div>
                        </details>
                      </div>
                    </li>
                  )
                })}
              </ol>
            ) : (
              <p className="field-hint">尚无动作记录。排队或取消的执行可能没有发出动作。</p>
            )}
            {resource.data?.retractions?.map((item) => (
              <RetractionReceipt item={item} key={item.message_id} />
            ))}
            <div className="record-id-bar">
              <span className="mono">执行 ID · {run.id}</span>
              <CopyButton value={run.id} label="复制执行 ID" />
            </div>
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
        <Button onClick={onClose} disabled={mutation.busy || !!opening}>
          关闭
        </Button>
        {run &&
          !opening &&
          (['queued', 'running'] as RunStatus[]).includes(run.status) &&
          !confirmCancel && (
            <Button icon={Square} onClick={() => setConfirmCancel(true)}>
              取消后续动作
            </Button>
          )}
      </div>
    </Dialog>
  )
}
