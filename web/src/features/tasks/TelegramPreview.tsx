import {
  Bot,
  CheckCheck,
  Clock3,
  MousePointerClick,
  Send,
  Shuffle,
  Sparkles,
  Ticket,
  Timer,
  Trash2,
} from 'lucide-react'
import { Icon } from '../../components/ui'
import { initial, lines, timezoneLabel } from '../../lib/format'
import { clickDelayPreview } from '../../lib/clickDelay'
import { computeSignTimeline, datePillText } from '../../lib/signTiming'
import { normalizeTarget, toDraft } from '../../lib/taskForm'
import type { TaskForm } from '../../lib/taskForm'
import type { Account } from '../../types'
import { activityOf, packetFlowName } from './presets'

export function TelegramPreview({
  form,
  account,
  targetTitle,
}: {
  form: TaskForm
  account?: Account
  targetTitle?: string
}) {
  const normalizedTarget = normalizeTarget(form.target)
  const chatName = targetTitle || normalizedTarget || '未选择目标对话'
  const accountLabel = account?.name || '待选账号'
  const click = form.steps.find((step) => step.type === 'click')
  const activity = click?.activity ?? activityOf(toDraft(form))
  const packet = form.steps.at(-1)?.packet
  const includeWords = lines(form.include)
  const excludeWords = lines(form.exclude)
  const buttonWords = lines(form.buttons)
  const primaryButton =
    buttonWords[0] ||
    form.steps.find((step) => step.type === 'click')?.value.trim() ||
    (activity === 'giveaway' ? '参与抽奖' : '领取红包')

  return (
    <section className="tg-preview-card" aria-label="Telegram 群消息实时模拟预览">
      <div className="tg-preview-top">
        <span className="tg-preview-badge">
          <Icon icon={Send} size={13} />
          Telegram 实时预览
        </span>
        <span className="tg-preview-state">{form.enabled ? '保存后将启用' : '保存为未启用'}</span>
      </div>

      <div className="tg-chat-frame">
        <header className="tg-chat-header">
          <span className="tg-chat-avatar" aria-hidden="true">
            {initial(chatName)}
          </span>
          <div className="tg-chat-meta">
            <strong>群聊 · {chatName}</strong>
            <small>执行账号：{accountLabel}</small>
          </div>
        </header>

        <div className="tg-chat-body">
          {form.kind === 'sign' &&
            (() => {
              const timeline = computeSignTimeline(form)
              return (
                <>
                  <div className="tg-date-pill">
                    <Icon icon={Clock3} size={12} />
                    {datePillText(form, timezoneLabel(form.timezone))}
                  </div>
                  {timeline.rows.map((row) => {
                    const { key, step, index } = row
                    if (row.type === 'wait') {
                      return (
                        <div key={key} className="tg-system-pill">
                          <Icon icon={Timer} size={12} />
                          {row.text}
                        </div>
                      )
                    }
                    if (row.type === 'at') {
                      return (
                        <div key={key} className="tg-system-pill tg-at-pill">
                          <Icon icon={Clock3} size={12} />
                          {row.text}
                        </div>
                      )
                    }
                    if (row.type === 'click') {
                      return (
                        <div key={key} className="tg-system-pill">
                          <Icon icon={MousePointerClick} size={12} />
                          点击私聊回复按钮「{step.value.trim() || '待填写按钮'}」
                        </div>
                      )
                    }
                    if (step.type === 'random-send') {
                      const choices = lines(step.value)
                      return (
                        <div key={key} className="tg-bubble tg-bubble-out">
                          <span className="tg-bubble-tag">
                            <Icon icon={Shuffle} size={12} />
                            随机发言（{choices.length} 条备选）
                          </span>
                          <p className="pre-wrap">{choices[0] || '请输入至少 2 条备选消息…'}</p>
                          {choices.length > 1 && (
                            <div className="tg-choice-chips">
                              {choices.slice(1, 4).map((choice, idx) => (
                                <span key={idx}>{choice}</span>
                              ))}
                              {choices.length > 4 && <span>+{choices.length - 4}</span>}
                            </div>
                          )}
                          <span className="tg-bubble-time">
                            {row.timeLabel} <Icon icon={CheckCheck} size={13} />
                          </span>
                        </div>
                      )
                    }
                    return (
                      <div key={key} className="tg-bubble tg-bubble-out" data-step-index={index}>
                        <p className="pre-wrap">{step.value.trim() || '待填写签到指令…'}</p>
                        <span className="tg-bubble-time">
                          {row.timeLabel} <Icon icon={CheckCheck} size={13} />
                        </span>
                      </div>
                    )
                  })}
                  {timeline.warnings.length > 0 && (
                    <div className="tg-overlap-warning" role="status">
                      {timeline.warnings.map((warning, idx) => (
                        <p key={idx}>{warning}</p>
                      ))}
                    </div>
                  )}
                </>
              )
            })()}

          {form.kind === 'monitor' && (
            <>
              <div className="tg-date-pill">收到新消息或编辑时实时监听</div>
              <div className="tg-bubble tg-bubble-in">
                <span className="tg-bubble-sender">
                  {form.sender.trim() ||
                    (activity === 'giveaway'
                      ? '活动抽奖机器人'
                      : activity === 'red_packet'
                        ? '群红包助手'
                        : '群内发送者')}
                </span>
                <p>
                  {includeWords.length ? (
                    <>
                      群活动通知：
                      {includeWords.slice(0, 3).map((word, idx) => (
                        <span key={idx}>
                          {idx > 0 ? ' / ' : ''}
                          <mark className="tg-mark">{word}</mark>
                        </span>
                      ))}
                      {includeWords.length > 3 ? ` 等 ${includeWords.length} 个词` : ''}{' '}
                      已开启，点击下方按钮参与。
                    </>
                  ) : (
                    '（正文关键词留空：将按按钮文字或发送者条件匹配群消息）'
                  )}
                </p>
                {excludeWords.length > 0 && (
                  <p className="tg-exclude-note">
                    排除词跳过：{excludeWords.slice(0, 3).join('、')}
                    {excludeWords.length > 3 ? '…' : ''}
                  </p>
                )}
              </div>

              {click && (
                <div className="tg-system-pill">
                  <Icon icon={Timer} size={12} />
                  {clickDelayPreview(click, true)}
                </div>
              )}
              {(buttonWords.length > 0 || form.steps.some((step) => step.type === 'click')) && (
                <div className="tg-inline-keyboard" aria-hidden="true">
                  <div className="tg-kb-btn tg-kb-btn-hit">
                    <span>{primaryButton}</span>
                    <span className="tg-kb-hit-pill">
                      <Icon icon={MousePointerClick} size={12} />
                      {form.button_mode === 'contains' ? '唯一包含' : '精确匹配'}
                    </span>
                  </div>
                  <div className="tg-kb-btn">查看活动说明</div>
                </div>
              )}

              {activity && !packet && (
                <div className="tg-system-pill">仅来源机器人 · 需指定私聊请切换答题模式</div>
              )}
              {packet && (
                <div className="tg-bot-flow-box">
                  <div className="tg-bot-flow-head">
                    <Icon icon={packet.mode === 'mini_app' ? Ticket : Bot} size={14} />
                    <strong>{packetFlowName(packet.mode, activity)}</strong>
                    <span>
                      {packet.private_only ? '仅私聊' : '跟进'} {packet.bot.trim() || '待填机器人'}
                    </span>
                  </div>
                  <div className="tg-bot-flow-tags">
                    <span>等待上限 {packet.timeout || 30}s</span>
                    {packet.mode !== 'mini_app' && (
                      <span>
                        <Icon icon={Sparkles} size={11} />
                        {packet.ai === 'vision'
                          ? 'AI 图文答题'
                          : packet.ai === 'text'
                            ? 'AI 文字答题'
                            : '本地算术'}
                        · 最多 {packet.questions} 题
                      </span>
                    )}
                    <span>私聊按钮「{packet.join_text.trim() || primaryButton}」</span>
                  </div>
                </div>
              )}

              {!packet &&
                form.steps.some((step) => step.type === 'send') &&
                form.steps
                  .filter((step) => step.type === 'send')
                  .map((step) => (
                    <div key={step.id} className="tg-bubble tg-bubble-out">
                      <p className="pre-wrap">{step.value.trim() || '待填写触发后发送内容…'}</p>
                      <span className="tg-bubble-time">
                        自动响应 <Icon icon={CheckCheck} size={13} />
                      </span>
                    </div>
                  ))}
            </>
          )}

          {form.kind === 'reply' && (
            <>
              <div className="tg-date-pill">每日回复上限 {form.daily_limit || '1'} 次</div>
              <div className="tg-bubble tg-bubble-in">
                <span className="tg-bubble-sender">{form.sender.trim() || '群成员'}</span>
                <p>
                  请问一下 <mark className="tg-mark">{includeWords[0] || '触发关键词'}</mark>？
                </p>
              </div>
              <div className="tg-bubble tg-bubble-out">
                <div className="tg-reply-quote">
                  <strong>{form.sender.trim() || '群成员'}</strong>
                  <span>{includeWords[0] || '触发关键词'}</span>
                </div>
                <p className="pre-wrap">{form.reply_text.trim() || '待填写自动回复内容…'}</p>
                <span className="tg-bubble-time">
                  自动回复 <Icon icon={CheckCheck} size={13} />
                </span>
              </div>
              <div className="tg-system-pill">
                <Icon icon={Trash2} size={12} />
                {form.retract_after.trim() === ''
                  ? '发送后保留，不自动撤回'
                  : Number(form.retract_after) === 0
                    ? '发送后立即自动撤回'
                    : `发送后 ${form.retract_after} 秒自动撤回`}
              </div>
            </>
          )}
        </div>
      </div>

      <p className="tg-preview-footnote">
        以上为依据当前表单生成的本地消息示意，不会向 Telegram 发送真实数据。
      </p>
    </section>
  )
}
