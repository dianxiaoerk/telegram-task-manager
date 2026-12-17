import { Badge, Notice } from '../../components/ui'
import { dateTime } from '../../lib/format'
import type { Retraction } from '../../types'

const states = {
  pending: { label: '等待撤回', tone: 'neutral' },
  deleting: { label: '正在撤回', tone: 'blue' },
  failed: { label: '撤回未提交', tone: 'red' },
  done: { label: '已撤回', tone: 'green' },
  unknown: { label: '撤回结果未知', tone: 'amber' },
}

export function RetractionReceipt({ item }: { item: Retraction }) {
  const { label, tone } = states[item.status]
  const uncertain = item.status === 'unknown'
  return (
    <section aria-label="回复撤回记录">
      <div className="section-heading">
        <h3>自动撤回</h3>
        <Badge tone={tone} dot>
          {label}
        </Badge>
      </div>
      <dl className="run-facts">
        <div>
          <dt>消息 ID</dt>
          <dd className="mono">{item.message_id}</dd>
        </div>
        <div>
          <dt>计划撤回时间</dt>
          <dd>{dateTime(item.due_at, { second: '2-digit' })}</dd>
        </div>
        {item.finished_at && (
          <div>
            <dt>{item.status === 'done' ? '撤回完成时间' : '最近处理时间'}</dt>
            <dd>{dateTime(item.finished_at, { second: '2-digit' })}</dd>
          </div>
        )}
      </dl>
      {uncertain ? (
        <Notice tone="warning">
          <p>{item.reason}</p>
          <p>请在目标对话核对这条消息。系统不会自动重试。</p>
        </Notice>
      ) : item.reason ? (
        <Notice tone={item.status === 'failed' ? 'warning' : 'info'}>{item.reason}</Notice>
      ) : null}
    </section>
  )
}
