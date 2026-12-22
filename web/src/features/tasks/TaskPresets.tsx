import {
  ArrowRight,
  CalendarCheck2,
  CheckCheck,
  ChevronDown,
  Gift,
  MessagesSquare,
  MousePointer2,
  Send,
  SlidersHorizontal,
  Ticket,
  UsersRound,
} from 'lucide-react'
import { Icon, RouteLink } from '../../components/ui'
import { isActivityPreset, presetNames, presets, type Preset } from './presets'

export const presetIcons = {
  sign: CalendarCheck2,
  packet: Gift,
  giveaway: Ticket,
  reply: MessagesSquare,
}

function Example({ preset }: { preset: Preset }) {
  return (
    <span className={`example-scene scene-${preset}`} aria-hidden="true">
      {preset === 'sign' && (
        <>
          <span className="example-date">
            <Icon icon={CalendarCheck2} size={26} />
            每天 09:00
          </span>
          <span className="example-sent">
            签到 <Icon icon={CheckCheck} size={16} />
          </span>
        </>
      )}
      {isActivityPreset(preset) && (
        <span className="example-packet">
          <span>
            <Icon icon={presetIcons[preset]} size={19} />
            {preset === 'giveaway' ? '群抽奖' : '群红包'}
          </span>
          <span>{preset === 'giveaway' ? '参与抽奖' : '领取红包'}</span>
          <Icon icon={MousePointer2} size={24} />
        </span>
      )}
      {preset === 'reply' && (
        <>
          <span className="example-received">资料在哪？</span>
          <span className="example-sent">
            请看群公告 <Icon icon={Send} size={15} />
          </span>
        </>
      )}
    </span>
  )
}

export function TaskPresets({
  compact = false,
  onChoose,
}: {
  compact?: boolean
  onChoose: (preset: Preset) => void
}) {
  return (
    <section aria-label="快速创建任务" className={`preset-grid${compact ? ' compact' : ''}`}>
      {presetNames.map((preset) => (
        <button
          type="button"
          className={`preset-card preset-${preset}`}
          key={preset}
          data-dialog-focus={compact && preset === 'sign' ? true : undefined}
          aria-label={presets[preset].title}
          onClick={() => onChoose(preset)}
        >
          {!compact && <Example preset={preset} />}
          <span className="preset-description">
            <span className="preset-title">
              <Icon icon={presetIcons[preset]} size={20} />
              <strong>{presets[preset].title}</strong>
            </span>
            <span className="preset-explanation">{presets[preset].description}</span>
            <span className="preset-action">
              {!compact && presets[preset].action}
              <Icon icon={ArrowRight} size={17} />
            </span>
          </span>
        </button>
      ))}
    </section>
  )
}

export function CustomTaskButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="custom-task-button" onClick={onClick} aria-label="自定义任务">
      <Icon icon={SlidersHorizontal} size={19} />
      <span>
        <strong>自定义任务</strong>
        <small>自由组合发消息、等待和点击按钮等步骤</small>
      </span>
      <Icon icon={ArrowRight} size={17} />
    </button>
  )
}

const questions = [
  [
    '怎样找到要执行的群？',
    '选择执行账号后，在最近对话里搜索群名、用户名或 ID。找不到时，点「手动输入」，填写群的 @用户名、公开群链接或数字 ID。私有群可以先在 Telegram 里置顶，回到这里刷新列表。',
  ],
  [
    '怎样连续发多条签到消息？',
    '按群公告填写第一条指令，例如「签到」或「/checkin」。点「添加消息」为下一条设置等待秒数。点「按行导入」可以一次添加多条。同一个输入框里的换行会保留在一条消息里。',
  ],
  [
    '红包和抽奖的关键词怎么填？',
    '按活动类型选择预设，填写群消息按钮中稳定的文字。例如红包填「立即抢」，抽奖填「参与抽奖」。包含匹配可适配表情、空格和人数后缀。完全相同模式需照抄原文。',
  ],
  [
    '点击后跳转机器人，应该选哪一种？',
    '需要到指定机器人私聊答题时，选择「机器人答题」或「自动识别」，填写实际出题机器人的 @用户名。算术题在本地计算，知识题和看图题可在「答题方式」选用 AI。填写私聊中领取按钮的文字。遇到小程序时选「自动识别」或小程序方式，在工作台确认后打开。',
  ],
  [
    '保存后什么时候开始执行？',
    '预设默认存为停用。你可以先核对配置或试算消息，再打开任务开关。启用后，签到按计划运行，红包、抽奖和回复任务会处理之后收到的新消息和消息编辑。',
  ],
]

export function FirstTaskHelp() {
  return (
    <section className="first-task-help panel" aria-labelledby="first-task-heading">
      <h2 id="first-task-heading">配置指南</h2>
      {questions.map(([title, description]) => (
        <details key={title}>
          <summary>
            {title}
            <Icon icon={ChevronDown} size={16} />
          </summary>
          <p>{description}</p>
        </details>
      ))}
    </section>
  )
}

export function AccountPrompt() {
  return (
    <div className="account-prompt">
      <Icon icon={UsersRound} />
      <p>先连接一个 Telegram 账号，才能选择它已加入的群组。</p>
      <RouteLink className="text-link" href="/accounts">
        前往账号管理 <Icon icon={ArrowRight} size={16} />
      </RouteLink>
    </div>
  )
}
