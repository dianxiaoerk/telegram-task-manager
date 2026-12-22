import { useId } from 'react'
import {
  Bot,
  Calculator,
  FileText,
  Image,
  MousePointerClick,
  ScanSearch,
  Ticket,
} from 'lucide-react'
import { Field, Icon } from '../../components/ui'
import type { ActivityKind, PacketRule, Settings } from '../../types'
import type { EditorFields } from './TaskFields'
import { packetFlowName } from './presets'
import './packet-flow.css'

const choices = [
  { mode: 'direct', icon: MousePointerClick },
  { mode: 'quiz', icon: Bot },
  { mode: 'mini_app', icon: Ticket },
  { mode: 'auto', icon: ScanSearch },
] as const

const defaults = { bot: '', questions: 1, timeout: 30 }
const questionCounts = [1, 2, 3]

const answerChoices = [
  { value: 'off', title: '本地算术', icon: Calculator },
  { value: 'text', title: 'AI 文字题', icon: FileText },
  { value: 'vision', title: 'AI 文字和图片题', icon: Image },
] as const
const answerPaths = {
  off: '普通算术题会在本地计算，点击唯一答案或按题意回复数字。',
  text: '尝试回答机器人私聊中的普通文字题。算术优先在本地计算。',
  vision: '尝试回答机器人私聊中的普通文字题和图片题。算术优先在本地计算。',
}

export function PacketFlowFields({
  form,
  errors,
  update,
  aiSettings,
  activity,
}: EditorFields & { aiSettings?: Settings['ai']; activity?: ActivityKind }) {
  const group = useId()
  const step = form.steps[0]
  const packet = step.packet
  const category = activity ?? step.activity
  const giveaway = category === 'giveaway'
  const defaultButton = category === 'red_packet' ? '领取红包' : '参与抽奖'
  const mode = packet?.mode ?? 'direct'
  const quiz = mode === 'quiz' || mode === 'auto'
  const miniApp = mode === 'mini_app' || mode === 'auto'
  const ai = packet?.ai ?? 'off'
  const service = aiSettings?.configured ? aiSettings.host.trim() : ''
  const allowVision = !!service && !!aiSettings?.vision
  const aiUnavailable = (ai === 'text' && !service) || (ai === 'vision' && !allowVision)

  function setPacket(next: PacketRule) {
    const { ai, ...rule } = next
    if (rule.mode === 'mini_app' || !rule.private_only) delete rule.private_only
    const packet =
      rule.mode !== 'mini_app' && (ai === 'text' || ai === 'vision') ? { ...rule, ai } : rule
    update('steps', [{ ...step, packet }])
  }

  function choose(mode: 'direct' | PacketRule['mode']) {
    if (mode === 'direct') {
      const direct = { ...step }
      delete direct.packet
      update('steps', [direct])
      return
    }
    const next = { ...defaults, join_text: defaultButton, ...packet, mode }
    if (!packet || packet.mode === 'mini_app') {
      if (mode !== 'mini_app') next.private_only = true
      delete next.ai
    }
    // Recover usable default values when switching modes.
    if (mode === 'quiz' && (!next.join_text.trim() || [...next.join_text.trim()].length > 120))
      next.join_text = defaultButton
    if (mode === 'mini_app' && !questionCounts.includes(next.questions))
      next.questions = defaults.questions
    setPacket(next)
  }

  return (
    <div className="packet-flow">
      <fieldset>
        <legend>{giveaway ? '参与方式' : '领取方式'}</legend>
        <div className="packet-flow-options">
          {choices.map((choice) => (
            <label key={choice.mode}>
              <Icon icon={choice.icon} />
              {packetFlowName(choice.mode, category)}
              <input
                type="radio"
                name={group}
                value={choice.mode}
                checked={mode === choice.mode}
                onChange={() => choose(choice.mode)}
              />
            </label>
          ))}
        </div>
      </fieldset>
      <div className="rules-explainer packet-flow-path" aria-live="polite">
        {mode === 'direct' && (
          <p>
            直接模式只跟进群内回调按钮或启动链接的来源机器人。需要去指定机器人私聊答题时，请选「机器人答题」或「自动识别」，并填写出题机器人的用户名。
          </p>
        )}
        {mode === 'direct' && (
          <p>直接模式最多等待 15 秒，处理 1 道数字题。验证码和人机验证需手动处理。</p>
        )}
        {mode === 'auto' && (
          <p>
            填好指定机器人后，群主开启验证时自动去机器人私聊答题，关闭验证时直接
            {giveaway ? '参与' : '领取'}。点击唯一回调按钮后，收到明确结果就结束，无需改配置。
          </p>
        )}
        {quiz && (
          <p>若群内点击没有明确提示，等待窗口内也未收到验证题或回执，会记为「已提交」，不代表已到账。</p>
        )}
        {quiz && (
          <p>
            可按启动链接或机器人主动私聊开始答题，答对后按提示领取。
            {!aiUnavailable && answerPaths[ai]}
            验证码、人机验证{ai !== 'vision' || aiUnavailable ? '、图片题' : ''}
            、逐位键盘和有歧义的题目需手动处理。
          </p>
        )}
        {miniApp && <p>小程序入口会在工作台显示为待确认。打开后，以活动页面的回执为准。</p>}
      </div>
      {packet && (
        <>
          <Field
            label={giveaway ? '抽奖机器人 *' : '领取机器人 *'}
            htmlFor="task-packet_bot"
            error={errors.packet_bot}
            hint={
              quiz
                ? '填写实际发来私聊题目的 @用户名或数字 ID，可与群内发帖者不同。保存时核验并固定机器人 ID。'
                : '可与群消息发送者不同。保存时核验机器人并固定 ID。'
            }
          >
            <input
              required
              autoCapitalize="none"
              spellCheck={false}
              placeholder="@用户名或正整数 ID"
              value={packet.bot}
              onChange={(event) => setPacket({ ...packet, bot: event.target.value })}
            />
          </Field>
          {quiz && (
            <label className="check-row">
              <input
                type="checkbox"
                checked={!!packet.private_only}
                onChange={(event) => setPacket({ ...packet, private_only: event.target.checked })}
              />
              <span>仅在指定机器人私聊答题</span>
            </label>
          )}
          <div className={`packet-flow-settings packet-flow-${mode}`}>
            <Field
              label="等待回复（秒）"
              htmlFor="task-packet_timeout"
              hint="5–300 秒，包含答题后等待领取按钮的时间。"
              error={errors.packet_timeout}
            >
              <input
                type="number"
                inputMode="numeric"
                required
                min={5}
                max={300}
                step={1}
                value={Number.isNaN(packet.timeout) ? '' : packet.timeout}
                onChange={(event) => setPacket({ ...packet, timeout: event.target.valueAsNumber })}
              />
            </Field>
            {quiz && (
              <Field
                label="答题上限"
                htmlFor="task-packet_questions"
                error={errors.packet_questions}
              >
                <select
                  value={packet.questions}
                  onChange={(event) =>
                    setPacket({ ...packet, questions: Number(event.target.value) })
                  }
                >
                  {!questionCounts.includes(packet.questions) && (
                    <option disabled value={packet.questions}>
                      请选择题数
                    </option>
                  )}
                  {questionCounts.map((count) => (
                    <option key={count} value={count}>
                      {count} 题
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <Field
              label={
                mode === 'quiz'
                  ? '答题后按钮文字 *'
                  : category === 'red_packet'
                    ? '私聊领取按钮文字 *'
                    : '私聊抽奖按钮文字 *'
              }
              htmlFor="task-packet_join_text"
              hint={
                quiz
                  ? '填写私聊中的领取或参与按钮原文。答题后也会识别唯一的「立即领取」等常用按钮。'
                  : '照抄机器人私聊中的按钮文字，含表情和标点。'
              }
              error={errors.packet_join_text}
            >
              <input
                required
                placeholder={defaultButton}
                value={packet.join_text}
                onChange={(event) => setPacket({ ...packet, join_text: event.target.value })}
              />
            </Field>
          </div>
          {quiz && (
            <fieldset
              id="task-packet_ai"
              className="packet-flow-ai"
              tabIndex={-1}
              aria-invalid={errors.packet_ai ? true : undefined}
              aria-describedby={
                errors.packet_ai
                  ? 'task-packet_ai-hint task-packet_ai-error'
                  : 'task-packet_ai-hint'
              }
            >
              <legend>答题方式</legend>
              <div className="packet-flow-options">
                {answerChoices.map(({ value, title, icon }) => (
                  <label key={value}>
                    <Icon icon={icon} />
                    {title}
                    <input
                      type="radio"
                      name={`${group}-ai`}
                      value={value}
                      checked={ai === value}
                      disabled={value === 'vision' ? !allowVision : value === 'text' && !service}
                      onChange={() => setPacket({ ...packet, ai: value })}
                    />
                  </label>
                ))}
              </div>
              <div className="field-hint" id="task-packet_ai-hint" aria-live="polite">
                {!service ? (
                  <p>
                    {aiSettings?.configured
                      ? '缺少服务域名，无法启用 AI。'
                      : '服务器未配置 AI 答题，可使用本地算术。'}
                  </p>
                ) : (
                  <p>
                    选择 AI 即同意将普通题的题文和选项按需发送给第三方服务{' '}
                    <strong>{service}</strong>。
                    {allowVision ? '图片模式还可能发送题图。' : '服务器未启用图片答题。'}
                  </p>
                )}
                {aiUnavailable && (
                  <p className="warning-text">
                    原任务选择的 AI 方式当前不可用，请重新选择答题方式。
                  </p>
                )}
              </div>
              {errors.packet_ai && (
                <p className="field-error" id="task-packet_ai-error" role="alert">
                  {errors.packet_ai}
                </p>
              )}
            </fieldset>
          )}
        </>
      )}
    </div>
  )
}
