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
  UsersRound,
} from 'lucide-react'
import { Icon } from '../../components/ui'
import { presetNames, presets, type Preset } from './presets'

export const presetIcons = { sign: CalendarCheck2, packet: Gift, reply: MessagesSquare }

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
      {preset === 'packet' && (
        <span className="example-packet">
          <span>
            <Icon icon={Gift} size={19} />
            群红包
          </span>
          <span>领取红包</span>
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
    '签到指令应该填什么？',
    '查看群公告或群里其他人的签到消息，按原样填写，例如「签到」或「/checkin」。想先试一次，可以选「仅手动」，保存并启用后，在任务详情里点「执行一次」核对再发送。',
  ],
  [
    '红包的关键词和按钮怎么填？',
    '例如消息是「群红包来啦」，下面的按钮写着「立即抢」，关键词就填「红包」，按钮填「立即抢」。按钮上的表情、标点也要一致。只支持原消息里唯一匹配的回调按钮，跳转链接和答题红包需要手动操作。',
  ],
  [
    '保存后什么时候开始执行？',
    '预设默认存为停用。你可以先核对配置或试算消息，再打开任务开关。启用后，签到按计划运行，抢红包和回复会处理之后收到的新消息和消息编辑。',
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
      <a className="text-link" href="#/accounts">
        前往账号管理 <Icon icon={ArrowRight} size={16} />
      </a>
    </div>
  )
}
