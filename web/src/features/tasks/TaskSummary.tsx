import { Clock3, MessageSquare, MousePointer2, UserRound } from 'lucide-react'
import { kindLabel, stepLabel } from '../../lib/format'
import type { Account, TaskDraft } from '../../types'
import { Badge, Icon } from '../../components/ui'
import { isPacketTask } from './presets'
export function TaskSummary({
  task,
  accounts,
  targetTitle,
}: {
  task: TaskDraft
  accounts: Account[]
  targetTitle?: string
}) {
  const account = accounts.find((item) => item.id === task.account_id)
  return (
    <div className="task-summary">
      <div className="summary-title">
        <h3>{task.name}</h3>
        <Badge tone="blue">{isPacketTask(task) ? '群组抢红包' : kindLabel[task.kind]}</Badge>
        <Badge tone={task.enabled ? 'green' : 'neutral'}>{task.enabled ? '启用' : '停用'}</Badge>
      </div>
      <dl className="summary-grid">
        <div>
          <dt>
            <Icon icon={UserRound} size={16} />
            执行账号
          </dt>
          <dd>{account?.name || task.account_id}</dd>
        </div>
        <div>
          <dt>
            <Icon icon={MessageSquare} size={16} />
            目标对话
          </dt>
          <dd>
            {targetTitle && <strong>{targetTitle} </strong>}
            <span className="mono">{task.target}</span>
          </dd>
        </div>
        <div>
          <dt>
            <Icon icon={Clock3} size={16} />
            触发方式
          </dt>
          <dd>
            {task.kind === 'sign'
              ? task.schedule
                ? `每日 ${task.schedule.time} · ${task.schedule.timezone}`
                : '仅手动执行'
              : '收到匹配消息时'}
          </dd>
        </div>
      </dl>
      {task.kind !== 'sign' && (
        <div className="summary-rule">
          <h4>消息匹配</h4>
          <p>
            {task.match.include.length
              ? `正文包含「${task.match.include.join('」或「')}」`
              : '正文不限'}
            {task.match.exclude.length > 0 &&
              `，遇到「${task.match.exclude.join('」或「')}」就跳过`}
            。
          </p>
          {task.match.buttons.length > 0 && (
            <p>消息里要有且只有一个按钮与「{task.match.buttons.join('」或「')}」完全相同。</p>
          )}
          <p>{task.match.sender ? `只匹配来自 ${task.match.sender} 的消息。` : '不限发送者。'}</p>
        </div>
      )}
      {task.kind === 'reply' ? (
        <div className="summary-rule">
          <h4>回复内容</h4>
          <p className="pre-wrap">{task.reply.text}</p>
          <small>
            每日最多 {task.reply.daily_limit} 次
            {task.reply.retract_after != null
              ? ` · ${task.reply.retract_after} 秒后撤回${task.reply.retract_after === 0 ? '（立即撤回）' : ''}`
              : ' · 不自动撤回'}
          </small>
        </div>
      ) : (
        <ol className="step-list">
          {task.steps.map((step, index) => (
            <li key={index}>
              <span className="step-number">{index + 1}</span>
              <Icon
                icon={
                  step.type === 'wait'
                    ? Clock3
                    : step.type === 'send'
                      ? MessageSquare
                      : MousePointer2
                }
                size={16}
              />
              <span>{stepLabel(step)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
