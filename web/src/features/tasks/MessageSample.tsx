import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ChevronDown, FlaskConical, Pencil, WandSparkles } from 'lucide-react'
import { Badge, Button, ErrorNotice, Field, Icon } from '../../components/ui'
import { asError, endpointId, request } from '../../lib/api'
import { lines } from '../../lib/format'
import { useMutation } from '../../lib/hooks'
import type { MatchResult, TaskDraft } from '../../types'
import { isPacketTask, packetOf } from './presets'
import { QuizTrial } from './QuizTrial'

type Rule = TaskDraft['match']
type MessageContent = { text: string; buttons: string[]; sender: string | null }
type LinkSource = { link?: string }
type LinkRead = { taskId: string; source: LinkSource } & (
  { message: MessageContent; error?: never } | { message?: never; error: string }
)

export function useLinkedMessage(taskId: string) {
  const [source, setSource] = useState<LinkSource>({})
  const [read, setRead] = useState<LinkRead>()
  const { link } = source
  useEffect(() => {
    if (!link) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const message = await request<MessageContent>(
          `/tasks/${endpointId(taskId)}/message-sample`,
          {
            method: 'POST',
            body: { link },
            signal: controller.signal,
          },
        )
        if (!controller.signal.aborted) setRead({ taskId, source, message })
      } catch (error) {
        if (!controller.signal.aborted) setRead({ taskId, source, error: asError(error).message })
      }
    }, 350)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [link, source, taskId])
  const current = read?.source === source && read.taskId === taskId ? read : undefined
  return {
    link,
    message: current?.message,
    error: current?.error,
    pending: !!link && !current,
    setLink: (value = '') => {
      const text = value.trim()
      // Recognize a standalone message URL. The server validates the path and query.
      const link =
        /^(?:https?:\/\/)?t\.me\/(?:c\/\d+|[a-z][a-z0-9_]*)\/(?:\d+\/)?\d+\/?(?:\?\S*)?$/i.test(
          text,
        )
          ? text
          : undefined
      setSource((previous) => (previous.link === link ? previous : { link }))
    },
    retry: () => setSource({ link }),
  }
}

export function useMessageSample() {
  const [text, setText] = useState('')
  const [buttons, setButtons] = useState<string | string[]>('')
  const [sender, setSender] = useState('')
  const [result, setResult] = useState<MatchResult>()
  return {
    text,
    setText,
    buttons: typeof buttons === 'string' ? buttons : buttons.join('\n'),
    setButtons,
    sender,
    setSender,
    result,
    setResult,
    message: {
      text,
      buttons: typeof buttons === 'string' ? lines(buttons) : buttons,
      sender: sender.trim() || null,
    },
  }
}

export function SampleInputs({
  sample,
  rule,
  reset,
  linkInput,
}: {
  sample: ReturnType<typeof useMessageSample>
  rule: Rule
  reset: () => void
  linkInput?: {
    onChange: (value: string) => void
    error?: string
    detail?: ReactNode
  }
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
          linkInput?.onChange('')
          reset()
        }}
      >
        按规则填入示例
      </Button>
      <Field
        label={linkInput ? '消息正文或 Telegram 消息链接' : '消息正文'}
        htmlFor="sim-text"
        hint={linkInput ? '粘贴完整消息链接，自动读取正文、按钮和发送者。' : undefined}
        error={linkInput?.error}
      >
        <textarea
          data-dialog-focus
          rows={2}
          maxLength={4096}
          value={text}
          placeholder={linkInput ? '粘贴消息正文或 https://t.me/…' : '粘贴消息正文'}
          onChange={(event) => {
            setText(event.target.value)
            linkInput?.onChange(event.target.value)
            reset()
          }}
        />
      </Field>
      {linkInput?.detail ?? (
        <div className={linkInput ? undefined : 'form-grid'}>
          <Field
            label="消息上的按钮"
            htmlFor="sim-buttons"
            hint="手动填写时，每行一个完整按钮文字。"
          >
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
      )}
    </>
  )
}

export function OriginalMessage({
  message,
  onEdit,
}: {
  message: MessageContent
  onEdit: () => void
}) {
  return (
    <section className="message-preview" aria-label="原消息预览">
      <div className="message-preview-heading">
        <strong role="status">已读取原消息</strong>
        <Button variant="ghost" icon={Pencil} onClick={onEdit}>
          编辑样本
        </Button>
      </div>
      <p className="message-preview-text">{message.text || '这条消息没有正文。'}</p>
      <dl className="message-preview-details">
        <dt>消息按钮</dt>
        <dd>
          {message.buttons.length ? (
            <ul className="message-preview-buttons">
              {message.buttons.map((label, index) => (
                <li key={index}>{label}</li>
              ))}
            </ul>
          ) : (
            '无'
          )}
        </dd>
        <dt>发送者</dt>
        <dd>{message.sender || '未提供'}</dd>
      </dl>
    </section>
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
      {isPacketTask(task) && packet?.mode !== 'mini_app' && <QuizTrial />}
    </>
  )
}
