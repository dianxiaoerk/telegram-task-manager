import { useLayoutEffect, useRef, useState } from 'react'
import { ListPlus, Plus, Timer } from 'lucide-react'
import { Button } from '../../components/ui'
import { newIdentifier } from '../../lib/identifiers'
import { computeSignTimeline } from '../../lib/signTiming'
import { BatchPanel, limitError } from './SignBatchPanel'
import { MessageCard, type MessageSlot } from './SignMessageCard'
import {
  supportsSignSequence,
  moveMessageSlot,
  removeMessageSlot,
  switchMessageMode,
  waveWorstWaits,
} from './signWaves'
import type { EditorFields } from './TaskFields'
import './sign-sequence.css'

export { supportsSignSequence }
const stepLimit = 20
const defaultInterval = '5'

function OverviewBar({
  leading,
  full,
  messageCount,
  waveCount,
  stepCount,
  maxWaveWait,
  onToggleLeading,
}: {
  leading: boolean
  full: boolean
  messageCount: number
  waveCount: number
  stepCount: number
  maxWaveWait: number
  onToggleLeading: () => void
}) {
  return (
    <div className="sign-overview">
      <label>
        <input
          type="checkbox"
          checked={leading}
          disabled={!leading && full}
          onChange={onToggleLeading}
        />
        首条前延迟
      </label>
      <span aria-live="polite">
        {messageCount} 条消息 · {waveCount > 1 ? `${waveCount} 个时段 · ` : ''}
        {stepCount} / {stepLimit} 步
        {maxWaveWait > 0 && ` · 最长等待 ${Number(maxWaveWait.toPrecision(12))} 秒`}
      </span>
    </div>
  )
}

export function SignSequence({ form, errors, update, onBatchChange }: EditorFields) {
  const { steps } = form
  const [batch, setBatch] = useState<'import' | 'interval'>()
  useLayoutEffect(() => {
    onBatchChange?.(!!batch)
    return () => onBatchChange?.(false)
  }, [batch, onBatchChange])
  const focusTarget = useRef<string | null>(null)
  useLayoutEffect(() => {
    if (focusTarget.current) document.getElementById(focusTarget.current)?.focus()
    focusTarget.current = null
  }, [steps, batch])

  const messages: MessageSlot[] = steps.flatMap((step, index) => {
    const wait = steps[index - 1]?.type === 'wait' ? steps[index - 1] : undefined
    return step.type === 'send' ? [{ step, index, wait }] : []
  })
  const single = messages.length === 1
  const leading = messages[0]?.wait
  const full = steps.length >= stepLimit
  const worstWaits = waveWorstWaits(steps)
  const maxWaveWait = Math.max(0, ...worstWaits)
  const wavesCount = worstWaits.length
  const error = errors.steps || limitError(steps.length, maxWaveWait, wavesCount > 1)
  const addWithWait =
    steps.length + 2 <= stepLimit &&
    worstWaits[worstWaits.length - 1] + Number(defaultInterval) <= 7200
  const overlapWarnings = computeSignTimeline(form).warnings
  const setSteps = (next: typeof steps) => update('steps', next)
  const patchStepAt = (index: number, patch: Partial<MessageSlot['step']>) =>
    setSteps(steps.map((step, at) => (at === index ? { ...step, ...patch } : step)))

  function changeBatch(mode?: 'import' | 'interval') {
    focusTarget.current = mode
      ? mode === 'import'
        ? 'sign-import'
        : 'sign-batch-delay'
      : `sign-${batch}-button`
    setBatch(mode)
  }

  function editDelay(position: number, delay: { value: string; maxValue?: string }) {
    const { index, wait } = messages[position]
    const next = [...steps]
    const skip = position > 0 && delay.value === '0' && !delay.maxValue
    const replacement = skip
      ? []
      : [wait ? { ...wait, ...delay } : { id: newIdentifier(), type: 'wait' as const, ...delay }]
    next.splice(wait ? index - 1 : index, wait ? 1 : 0, ...replacement)
    setSteps(next)
  }

  function remove(position: number) {
    const { index, wait } = messages[position]
    const start = position > 0 && wait ? index - 1 : index
    if (messages.length === 2 && batch === 'interval') setBatch(undefined)
    const next = removeMessageSlot(steps, messages, position)
    const from = Math.min(start, next.length - 1)
    const following = next.findIndex((step, at) => at >= Math.max(0, from) && step.type === 'send')
    focusTarget.current = `task-step-${following < 0 ? next.length - 1 : following}`
    setSteps(next)
  }

  function append() {
    const next = [...steps]
    if (addWithWait) next.push({ id: newIdentifier(), type: 'wait', value: defaultInterval })
    next.push({ id: newIdentifier(), type: 'send', value: '' })
    focusTarget.current = `task-step-${next.length - 1}`
    setSteps(next)
  }

  return (
    <div className="sign-sequence">
      <OverviewBar
        leading={!!leading}
        full={full}
        messageCount={messages.length}
        waveCount={wavesCount}
        stepCount={steps.length}
        maxWaveWait={maxWaveWait}
        onToggleLeading={() =>
          setSteps(
            leading
              ? steps.slice(1)
              : [{ id: newIdentifier(), type: 'wait', value: '0' }, ...steps],
          )
        }
      />
      {!single && (
        <p className="field-hint">
          按顺序发送，同一输入框内换行仍是一条消息。间隔填 0
          可连续发送，填写上限后在两者之间随机等待；也可为第 2 条起的消息指定发送时间。
        </p>
      )}
      {error && (
        <p id="task-steps" role="alert" tabIndex={-1} className="field-error">
          {error}
        </p>
      )}
      <div className="sign-message-list">
        {messages.map((slot, position) => (
          <MessageCard
            key={slot.step.id}
            slot={slot}
            position={position}
            count={messages.length}
            form={form}
            errors={errors}
            full={full}
            onSwitch={(mode) =>
              setSteps(switchMessageMode(steps, position, mode, form.time || '09:00'))
            }
            onDelay={(delay) => editDelay(position, delay)}
            onPatch={(patch) => patchStepAt(slot.index, patch)}
            onEdit={(value) => patchStepAt(slot.index, { value })}
            onMove={(direction) => setSteps(moveMessageSlot(steps, messages, position, direction))}
            onRemove={() => remove(position)}
          />
        ))}
      </div>
      {overlapWarnings.length > 0 && (
        <div className="sign-overlap-warnings" role="status">
          {overlapWarnings.map((text, i) => (
            <p key={i} className="sign-overlap-warning">
              {text}
            </p>
          ))}
        </div>
      )}
      {batch ? (
        <BatchPanel steps={steps} mode={batch} apply={setSteps} close={() => changeBatch()} />
      ) : (
        <div className="sign-actions">
          <Button icon={Plus} onClick={append} disabled={full}>
            添加消息
          </Button>
          <Button id="sign-import-button" icon={ListPlus} onClick={() => changeBatch('import')}>
            按行导入
          </Button>
          {!single && (
            <Button id="sign-interval-button" icon={Timer} onClick={() => changeBatch('interval')}>
              批量设置间隔
            </Button>
          )}
        </div>
      )}
      {full && <p className="field-hint">已达 20 步。删除消息或将间隔设为 0 可腾出步骤。</p>}
      {!full && !addWithWait && (
        <p className="field-hint">当前时段剩余步数或等待时间不足，新增消息将无间隔发送。</p>
      )}
    </div>
  )
}
