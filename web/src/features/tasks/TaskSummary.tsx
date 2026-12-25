import { Clock3, MessageSquare, MousePointer2, UserRound } from 'lucide-react'
import { stepLabel, timezoneLabel } from '../../lib/format'
import { scheduleTimesLabel } from '../../lib/signTiming'
import { clickDelayLabel } from '../../lib/clickDelay'
import type { Account, TaskDraft } from '../../types'
import { Badge, Icon } from '../../components/ui'
import { isPacketTask, activityOf, packetFlowName, packetOf, taskKindLabel } from './presets'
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
  const packet = packetOf(task)
  const activity = activityOf(task)
  const messages = task.steps.filter((step) => step.type === 'send').length
  const hasRandomMessages = task.steps.some((step) => 'choices' in step)
  return (
    <div className="task-summary">
      <div className="summary-title">
        <h3>{task.name}</h3>
        <Badge tone="blue">{taskKindLabel(task)}</Badge>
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
                ? `${task.steps.some((s) => s.type === 'send' && s.at !== undefined) ? scheduleTimesLabel(task.schedule, task.steps) : `每日 ${task.schedule.time}`} · ${timezoneLabel(task.schedule.timezone)}`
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
            <p>
              {task.match.button_mode === 'contains'
                ? `仅匹配唯一包含「${task.match.buttons[0]}」的按钮，忽略空格。`
                : `消息里要有且只有一个按钮与「${task.match.buttons.join('」或「')}」完全相同。`}
            </p>
          )}
          <p>{task.match.sender ? `只匹配来自 ${task.match.sender} 的消息。` : '不限发送者。'}</p>
        </div>
      )}
      {isPacketTask(task) && !packet && (
        <div className="summary-rule">
          <h4>{packetFlowName('direct', activity)}</h4>
          <p>
            仅跟进可核实的来源机器人，最多等待 15 秒处理 1
            道数字题。如需指定私聊机器人，请选「机器人答题」或「自动识别」。
          </p>
        </div>
      )}
      {packet && (
        <div className="summary-rule">
          <h4>{packetFlowName(packet.mode, activity)}</h4>
          <p>
            {packet.private_only ? `仅在 ${packet.bot} 私聊答题` : `跟进机器人 ${packet.bot}`}
            ，最多等待 {packet.timeout} 秒。
          </p>
          {packet.mode === 'auto' && (
            <p>
              群主开启验证时自动跟进私聊答题，关闭验证时直接
              {activity === 'giveaway' ? '参与' : '领取'}
              ，无需改配置。收到明确结果即结束。群内点击后若无验证要求、题目或回执，等待窗口结束后仅记为已提交。
            </p>
          )}
          <p>遇到匹配的启动链接时，向该机器人发送带活动参数的 /start 指令。</p>
          {packet.mode !== 'mini_app' && (
            <p>
              最多处理 {packet.questions} 道题。
              {packet.private_only ? '等待机器人主动私聊或更新题目。' : '可处理群内和私聊题目。'}
              本地计算算术题，点击唯一选项或回复数字。答题后可点击「{packet.join_text}
              」或常用领取按钮，也可按明确提示回点原群入口一次。
            </p>
          )}
          {(packet.ai === 'text' || packet.ai === 'vision') && (
            <p>
              第三方 AI 将收到本轮普通活动题的题干、选项
              {packet.ai === 'vision' ? '和符合条件的题图' : ''}。模型选出唯一选项时会自动点击。
            </p>
          )}
          {packet.mode !== 'quiz' && (
            <p>查找「{packet.join_text}」按钮。遇到小程序时，在执行详情中确认打开。</p>
          )}
        </div>
      )}
      {task.kind === 'sign' && messages > 1 && (
        <div className="summary-rule">
          <h4>
            {hasRandomMessages ? '共发送' : '按顺序发送'} {messages} 条消息
          </h4>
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
              <span className="pre-wrap">
                {step.type === 'click' && task.kind === 'monitor' && (
                  <>
                    {clickDelayLabel(step.delay_seconds, step.delay_max_seconds)}
                    <br />
                  </>
                )}
                {stepLabel(step)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
