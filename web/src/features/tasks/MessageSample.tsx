import { useEffect, useRef, useState } from 'react'
import { ChevronDown, FlaskConical, WandSparkles } from 'lucide-react'
import { Badge, Button, ErrorNotice, Field, Icon } from '../../components/ui'
import { request } from '../../lib/api'
import { lines } from '../../lib/format'
import { useMutation } from '../../lib/hooks'
import type { MatchResult, TaskDraft } from '../../types'
import { packetOf } from './presets'
import { QuizTrial } from './QuizTrial'

type Rule = TaskDraft['match']

export function useMessageSample() {
  const [text, setText] = useState('')
  const [buttons, setButtons] = useState('')
  const [sender, setSender] = useState('')
  const [result, setResult] = useState<MatchResult>()
  return {
    text,
    setText,
    buttons,
    setButtons,
    sender,
    setSender,
    result,
    setResult,
    message: { text, buttons: lines(buttons), sender: sender.trim() || null },
  }
}

export function SampleInputs({
  sample,
  rule,
  reset,
}: {
  sample: ReturnType<typeof useMessageSample>
  rule: Rule
  reset: () => void
}) {
  const { text, setText, buttons, setButtons, sender, setSender } = sample
  return (
    <>
      <Button
        variant="ghost"
        icon={WandSparkles}
        className="fill-example"
        onClick={() => {
          setText(rule.include[0] || '这是一条测试消息')
          setButtons(rule.buttons[0] || '')
          setSender(rule.sender || '')
          reset()
        }}
      >
        按规则填入示例
      </Button>
      <Field label="消息正文" htmlFor="sim-text">
        <textarea
          id="sim-text"
          rows={2}
          maxLength={4096}
          value={text}
          placeholder="粘贴一条群消息，看看能否触发"
          onChange={(event) => {
            setText(event.target.value)
            reset()
          }}
        />
      </Field>
      <div className="form-grid">
        <Field label="消息上的按钮" htmlFor="sim-buttons" hint="每行一个完整按钮文字">
          <textarea
            id="sim-buttons"
            rows={2}
            value={buttons}
            placeholder="例如：领取红包"
            onChange={(event) => {
              setButtons(event.target.value)
              reset()
            }}
          />
        </Field>
        <Field
          label="发送者（可选）"
          htmlFor="sim-sender"
          hint={
            rule.sender
              ? `当前规则指定了 ${rule.sender}，试算时请用相同格式。`
              : '可填写发送者 ID 或 @用户名。'
          }
        >
          <input
            id="sim-sender"
            value={sender}
            maxLength={80}
            onChange={(event) => {
              setSender(event.target.value)
              reset()
            }}
          />
        </Field>
      </div>
    </>
  )
}

export function SampleResult({ result }: { result: MatchResult }) {
  const output = useRef<HTMLDivElement>(null)
  useEffect(() => {
    output.current?.scrollIntoView({ block: 'nearest' })
  }, [result])
  return (
    <div className="simulation-result" role="status" ref={output}>
      <div className="inline-actions">
        <strong>试算结果</strong>
        <Badge tone={result.matched ? 'green' : 'amber'}>
          {result.matched ? '匹配成功' : '未匹配'}
        </Badge>
      </div>
      {result.reasons.length > 0 && (
        <ul>
          {result.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      {result.selected_button && <p>选中按钮「{result.selected_button}」</p>}
      {result.matched && <p>试算只核对匹配条件。是否能点击取决于原消息的按钮类型和账号权限。</p>}
    </div>
  )
}

export function DraftTrial({ task }: { task: TaskDraft }) {
  const rule = task.match
  const packet = packetOf(task)
  const sample = useMessageSample()
  const mutation = useMutation()
  return (
    <>
      <details className="draft-trial">
        <summary>
          <Icon icon={FlaskConical} />
          用群消息试算
          <Icon icon={ChevronDown} size={16} />
        </summary>
        <div>
          <p>可填入实际消息或使用示例。试算期间不会发送消息、点击按钮或保存任务。</p>
          <ErrorNotice error={mutation.error} />
          <fieldset disabled={mutation.busy}>
            <SampleInputs
              rule={rule}
              sample={sample}
              reset={() => {
                sample.setResult(undefined)
                mutation.clearError()
              }}
            />
            <Button
              icon={FlaskConical}
              busy={mutation.busy}
              onClick={() =>
                void mutation.run(
                  (signal) =>
                    request<MatchResult>('/tasks/simulate', {
                      method: 'POST',
                      body: { match: rule, ...sample.message },
                      signal,
                    }),
                  { onSuccess: sample.setResult },
                )
              }
            >
              只试算匹配
            </Button>
          </fieldset>
          {sample.result && <SampleResult result={sample.result} />}
        </div>
      </details>
      {packet && packet.mode !== 'mini_app' && <QuizTrial />}
    </>
  )
}
