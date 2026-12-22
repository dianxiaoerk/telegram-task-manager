import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ArrowDown, ArrowUp, Check, ListPlus, Plus, Timer, Trash2 } from 'lucide-react'
import { Button, Field, Icon } from '../../components/ui'
import { lines } from '../../lib/format'
import { newIdentifier } from '../../lib/identifiers'
import type { StepInput } from '../../lib/taskForm'
import type { EditorFields } from './TaskFields'
import './sign-sequence.css'

const stepLimit = 20
const waitLimit = 7200
const defaultInterval = '5'
type Delay = Pick<StepInput, 'value' | 'maxValue'>
type BatchMode = 'import' | 'interval'

export function supportsSignSequence(steps: StepInput[]): boolean {
  return (
    steps.length > 0 &&
    steps.length <= stepLimit &&
    steps.every(
      (step, index) =>
        step.type === 'send' || (step.type === 'wait' && steps[index + 1]?.type === 'send'),
    )
  )
}

function longestWait({ value, maxValue }: Delay) {
  return Number(maxValue?.trim() || value)
}

function totalWait(steps: StepInput[]) {
  return steps.reduce((sum, step) => sum + (step.type === 'wait' ? longestWait(step) : 0), 0)
}

function delayError({ value, maxValue }: Delay) {
  const min = Number(value)
  if (!value.trim() || !Number.isFinite(min) || min < 0 || min > 3600)
    return '等待时间请填写 0 至 3600 秒，可填小数。'
  if (maxValue?.trim()) {
    const max = Number(maxValue)
    if (!Number.isFinite(max) || max < min || max > 3600)
      return '随机上限不能小于等待时间，且最多为 3600 秒。'
  }
}

function DelayFields({
  id,
  label,
  delay,
  onChange,
  disabled,
  error = delayError(delay),
}: {
  id: string
  label: string
  delay: Delay
  onChange: (delay: Delay) => void
  disabled?: boolean
  error?: string
}) {
  const input = {
    type: 'number',
    inputMode: 'decimal' as const,
    step: 'any',
    min: 0,
    max: 3600,
    disabled,
    onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => {
      if (event.key === 'Enter') event.preventDefault()
    },
    'aria-invalid': error ? true : undefined,
    'aria-describedby': error ? id + '-error' : undefined,
  }
  return (
    <div className={`sign-delay ${error ? 'field-invalid' : ''}`}>
      <label>
        <span>
          <Icon icon={Timer} size={16} />
          {label}（秒）
        </span>
        <input
          {...input}
          id={id}
          value={delay.value}
          onChange={(event) => onChange({ ...delay, value: event.target.value })}
        />
      </label>
      <label>
        随机上限（秒）
        <input
          {...input}
          id={id + '-max'}
          aria-label={label + '随机上限（秒）'}
          placeholder="留空固定"
          value={delay.maxValue ?? ''}
          onChange={(event) => onChange({ ...delay, maxValue: event.target.value })}
        />
      </label>
      {error && (
        <p className="field-error" role="alert" id={id + '-error'}>
          {error}
        </p>
      )}
    </div>
  )
}

function newWait(delay: Delay): StepInput {
  return { id: newIdentifier(), type: 'wait', ...delay }
}

function limitError(count: number, total: number) {
  if (count > stepLimit) return `共需 ${count} 步，最多 20 步。可减少消息或将间隔设为 0。`
  if (total > waitLimit) return '累计等待最多 7200 秒，随机等待按上限计算。'
}

function BatchPanel({
  steps,
  mode,
  apply,
  close,
}: {
  steps: StepInput[]
  mode: BatchMode
  apply: (next: StepInput[]) => void
  close: () => void
}) {
  const importing = mode === 'import'
  const messages = steps.filter((step) => step.type === 'send')
  const [text, setText] = useState('')
  const [replace, setReplace] = useState(messages.length === 1 && !messages[0].value.trim())
  const [delay, setDelay] = useState<Delay>({ value: defaultInterval })
  const values = lines(text)
  const append = importing && !replace
  const base = append ? steps : steps.slice(0, steps[0].type === 'wait' ? 1 : 0)
  const count = importing ? values.length : messages.length
  const gaps = Math.max(0, count - (append ? 0 : 1))
  const needsWait = Number(delay.value) !== 0 || !!delay.maxValue
  const invalidDelay = gaps > 0 && !!delayError(delay)
  const tooLong = values.findIndex((line) => [...line].length > 4096)
  const error =
    tooLong >= 0
      ? `第 ${tooLong + 1} 条导入消息超过 4096 个字符，请缩短后再导入。`
      : !invalidDelay &&
        limitError(
          base.length + count + (needsWait ? gaps : 0),
          totalWait(base) + gaps * longestWait(delay),
        )
  const importAction = append ? '追加' : '替换'
  const action = importing
    ? count
      ? `${append ? '追加' : '替换为'} ${count} 条消息`
      : importAction + '消息'
    : `应用到 ${gaps} 个间隔`

  function submit() {
    const next = [...base]
    for (let i = 0; i < count; i++) {
      if (needsWait && (append || i > 0)) next.push(newWait(delay))
      next.push(importing ? { id: newIdentifier(), type: 'send', value: values[i] } : messages[i])
    }
    apply(next)
    close()
  }

  return (
    <div className="sign-batch">
      {importing ? (
        <>
          <Field
            label="每行一条消息"
            htmlFor="sign-import"
            hint="忽略空行，保留重复消息。首条前延迟不变。"
          >
            <textarea
              rows={4}
              value={text}
              placeholder={'签到\n/checkin\n/sign'}
              onChange={(event) => setText(event.target.value)}
            />
          </Field>
          <label className="sign-replace">
            <input
              type="checkbox"
              checked={replace}
              onChange={(event) => setReplace(event.target.checked)}
            />
            替换现有消息
          </label>
        </>
      ) : (
        <p>统一设置消息之间的间隔，首条前延迟不变。</p>
      )}
      {(!importing || append || count !== 1) && (
        <DelayFields
          id="sign-batch-delay"
          label={importing ? '新增间隔' : '统一间隔'}
          delay={delay}
          onChange={setDelay}
        />
      )}
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
      <div className="sign-actions">
        <Button
          icon={Check}
          variant="primary"
          disabled={!count || invalidDelay || !!error}
          onClick={submit}
        >
          {action}
        </Button>
        <Button variant="ghost" onClick={close}>
          {importing ? '取消导入' : '取消批量设置'}
        </Button>
      </div>
    </div>
  )
}

export function SignSequence({ form, errors, update, onBatchChange }: EditorFields) {
  const { steps } = form
  const [batch, setBatch] = useState<BatchMode>()
  useLayoutEffect(() => {
    onBatchChange?.(!!batch)
    return () => onBatchChange?.(false)
  }, [batch, onBatchChange])
  const focusTarget = useRef<string | null>(null)
  useLayoutEffect(() => {
    if (focusTarget.current) document.getElementById(focusTarget.current)?.focus()
    focusTarget.current = null
  }, [steps, batch])
  const messages = steps.flatMap((step, index) => {
    const wait = steps[index - 1]?.type === 'wait' ? steps[index - 1] : undefined
    return step.type === 'send' ? [{ step, index, wait }] : []
  })
  const single = messages.length === 1
  const leading = messages[0]?.wait
  const full = steps.length >= stepLimit
  const total = totalWait(steps)
  const addWithWait = steps.length + 2 <= stepLimit && total + Number(defaultInterval) <= waitLimit
  const error = errors.steps || limitError(steps.length, total)

  function changeBatch(mode?: BatchMode) {
    focusTarget.current = mode
      ? mode === 'import'
        ? 'sign-import'
        : 'sign-batch-delay'
      : `sign-${batch}-button`
    setBatch(mode)
  }

  function editMessage(index: number, value: string) {
    update(
      'steps',
      steps.map((step, at) => (at === index ? { ...step, value } : step)),
    )
  }

  function editDelay(position: number, delay: Delay) {
    const { index, wait } = messages[position]
    const next = [...steps]
    // 输入 0.05 时，不能把中间的 0.0 重新渲染成 0。
    const skip = position > 0 && delay.value === '0' && !delay.maxValue
    const replacement = skip ? [] : [wait ? { ...wait, ...delay } : newWait(delay)]
    next.splice(wait ? index - 1 : index, wait ? 1 : 0, ...replacement)
    update('steps', next)
  }

  function move(position: number, direction: number) {
    // 交换发送步骤，首条延迟和每个间隔都留在原来的位置。
    const from = messages[position].index
    const to = messages[position + direction].index
    const next = [...steps]
    next[from] = steps[to]
    next[to] = steps[from]
    update('steps', next)
  }

  function remove(position: number) {
    const { index, wait } = messages[position]
    // 删除首条时移除它后面的间隔，其他消息连同前面的间隔一起移除。
    const start = position > 0 && wait ? index - 1 : index
    const end = position === 0 ? messages[1].index : index + 1
    if (messages.length === 2 && batch === 'interval') setBatch(undefined)
    const next = [...steps.slice(0, start), ...steps.slice(end)]
    const following = next.findIndex((step, at) => at >= start && step.type === 'send')
    focusTarget.current = `task-step-${following < 0 ? next.length - 1 : following}`
    update('steps', next)
  }

  function append() {
    const next = [...steps]
    if (addWithWait) next.push(newWait({ value: defaultInterval }))
    next.push({ id: newIdentifier(), type: 'send', value: '' })
    focusTarget.current = `task-step-${next.length - 1}`
    update('steps', next)
  }

  return (
    <div className="sign-sequence">
      <div className="sign-overview">
        <label>
          <input
            type="checkbox"
            checked={!!leading}
            disabled={!leading && full}
            onChange={() =>
              update('steps', leading ? steps.slice(1) : [newWait({ value: '0' }), ...steps])
            }
          />
          首条前延迟
        </label>
        <span aria-live="polite">
          {messages.length} 条消息 · {steps.length} / {stepLimit} 步
          {total > 0 && ` · 最长等待 ${Number(total.toPrecision(12))} 秒`}
        </span>
      </div>
      {!single && (
        <p className="field-hint">
          按顺序发送，同一输入框内换行仍是一条消息。间隔填 0
          可连续发送，填写上限后在两者之间随机等待。
        </p>
      )}
      {error && (
        <p id="task-steps" role="alert" tabIndex={-1} className="field-error">
          {error}
        </p>
      )}
      {messages.map(({ step, index, wait }, position) => {
        const label = single ? '签到指令' : `第 ${position + 1} 条消息`
        return (
          <div className="sign-message" key={step.id}>
            {(position > 0 || wait) && (
              <DelayFields
                id={wait ? `task-step-${index - 1}` : `sign-gap-${step.id}`}
                label={position === 0 ? '首条前延迟' : `第 ${position + 1} 条前间隔`}
                delay={wait ?? { value: '0' }}
                onChange={(delay) => editDelay(position, delay)}
                disabled={full && !wait}
                error={wait ? errors[`step-${index - 1}`] : undefined}
              />
            )}
            <div className="sign-content">
              <Field
                label={label + ' *'}
                htmlFor={`task-step-${index}`}
                hint={single ? '按群公告填写签到指令。同一输入框内换行仍是一条消息。' : undefined}
                error={errors[`step-${index}`]}
              >
                <textarea
                  rows={2}
                  value={step.value}
                  placeholder="例如：签到 或 /checkin"
                  onChange={(event) => editMessage(index, event.target.value)}
                />
              </Field>
              {!single && (
                <div className="sign-message-actions">
                  <Button
                    variant="ghost"
                    className="icon-button"
                    icon={ArrowUp}
                    aria-label={'上移' + label}
                    disabled={position === 0}
                    onClick={() => move(position, -1)}
                  />
                  <Button
                    variant="ghost"
                    className="icon-button"
                    icon={ArrowDown}
                    aria-label={'下移' + label}
                    disabled={position === messages.length - 1}
                    onClick={() => move(position, 1)}
                  />
                  <Button
                    variant="ghost"
                    className="icon-button danger-text"
                    icon={Trash2}
                    aria-label={'删除' + label}
                    onClick={() => remove(position)}
                  />
                </div>
              )}
            </div>
            {single && (
              <div className="example-choices">
                <span>常用写法</span>
                {['签到', '/checkin', '/sign'].map((value) => (
                  <Button key={value} onClick={() => editMessage(index, value)}>
                    {value}
                  </Button>
                ))}
              </div>
            )}
          </div>
        )
      })}
      {batch ? (
        <BatchPanel
          steps={steps}
          mode={batch}
          apply={(next) => update('steps', next)}
          close={() => changeBatch()}
        />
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
        <p className="field-hint">剩余步数或等待时间不足，新增消息将无间隔发送。</p>
      )}
    </div>
  )
}
