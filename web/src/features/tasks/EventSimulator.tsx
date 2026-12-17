import { useState } from 'react'
import { FlaskConical, Send } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { lines } from '../../lib/format'
import { navigate, useMutation } from '../../lib/hooks'
import type { MatchResult, Run, Task } from '../../types'
import { Badge, Button, Dialog, ErrorNotice, Field, Notice } from '../../components/ui'
export function EventSimulator({
  task,
  onClose,
  onEvent,
}: {
  task: Task
  onClose: () => void
  onEvent: () => void
}) {
  const { session } = useWorkbench()
  const [text, setText] = useState('')
  const [buttons, setButtons] = useState('')
  const [sender, setSender] = useState('')
  const [messageId, setMessageId] = useState('')
  const [result, setResult] = useState<MatchResult>()
  const [eventResult, setEventResult] = useState<{ matched: boolean; run?: Run }>()
  const [invalid, setInvalid] = useState('')
  const mutation = useMutation()
  const demo = session.mode === 'demo'
  const reset = () => {
    setResult(undefined)
    setEventResult(undefined)
    setInvalid('')
    mutation.clearError()
  }
  const simulate = () =>
    void mutation.run(
      (signal) =>
        request<MatchResult>(`/tasks/${endpointId(task.id)}/simulate`, {
          method: 'POST',
          body: {
            text,
            buttons: lines(buttons),
            ...(sender.trim() ? { sender: sender.trim() } : {}),
          },
          signal,
        }),
      {
        onSuccess: (data) => {
          setResult(data)
          setEventResult(undefined)
        },
      },
    )
  const emit = () => {
    if (messageId.trim() && (!Number.isSafeInteger(Number(messageId)) || Number(messageId) < 1)) {
      setInvalid('消息 ID 必须是正整数。')
      return
    }
    void mutation.run(
      (signal) =>
        request<{ matched: boolean; run?: Run }>('/demo/events', {
          method: 'POST',
          body: {
            task_id: task.id,
            text,
            buttons: lines(buttons),
            ...(sender.trim() ? { sender: sender.trim() } : {}),
            ...(messageId.trim() ? { message_id: Number(messageId) } : {}),
          },
          signal,
        }),
      {
        onSuccess: (data) => {
          setEventResult(data)
          setResult(undefined)
          onEvent()
        },
      },
    )
  }
  return (
    <Dialog
      title="消息匹配实验室"
      eyebrow={task.name}
      onClose={onClose}
      closeDisabled={mutation.busy}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault()
          simulate()
        }}
      >
        <div className="dialog-body">
          <Notice>
            试算仅检查已保存的匹配规则。
            {demo
              ? '投递虚拟消息会在演示客户端中触发任务，不会访问真实 Telegram。'
              : '试算不会发送真实消息。'}
          </Notice>
          <ErrorNotice error={mutation.error} />
          <fieldset disabled={mutation.busy} className="flat-fieldset">
            <Field label="消息正文" htmlFor="sim-text">
              <textarea
                id="sim-text"
                rows={4}
                value={text}
                onChange={(event) => {
                  setText(event.target.value)
                  reset()
                }}
                placeholder="粘贴一条消息，检查是否命中规则"
              />
            </Field>
            <Field label="消息上的按钮" htmlFor="sim-buttons" hint="每行一个完整按钮文字">
              <textarea
                id="sim-buttons"
                rows={2}
                value={buttons}
                onChange={(event) => {
                  setButtons(event.target.value)
                  reset()
                }}
                placeholder="例如：立即参与"
              />
            </Field>
            <Field
              label="发送者（可选）"
              htmlFor="sim-sender"
              hint="使用发送者 ID 或 @用户名，用于匹配指定发送者的规则。"
            >
              <input
                id="sim-sender"
                value={sender}
                onChange={(event) => {
                  setSender(event.target.value)
                  reset()
                }}
              />
            </Field>
            {demo && (
              <Field
                label="虚拟消息 ID（可选）"
                htmlFor="sim-message-id"
                hint="重复使用同一 ID 可检查事件去重；留空由服务生成。"
                error={invalid}
              >
                <input
                  id="sim-message-id"
                  type="number"
                  min={1}
                  step={1}
                  value={messageId}
                  aria-invalid={!!invalid}
                  aria-describedby={invalid ? 'sim-message-id-error' : 'sim-message-id-hint'}
                  onChange={(event) => {
                    setMessageId(event.target.value)
                    reset()
                  }}
                />
              </Field>
            )}
          </fieldset>
          {result && (
            <div className="simulation-result" role="status">
              <div className="inline-actions">
                <strong>试算结果</strong>
                <Badge tone={result.matched ? 'green' : 'amber'}>
                  {result.matched ? '匹配成功' : '未匹配'}
                </Badge>
              </div>
              {result.reasons.length > 0 && (
                <ul>
                  {result.reasons.map((reason, index) => (
                    <li key={index}>{reason}</li>
                  ))}
                </ul>
              )}
              {result.selected_button && <p>选中按钮：{result.selected_button}</p>}
            </div>
          )}
          {eventResult && (
            <Notice tone={eventResult.matched ? 'success' : 'warning'}>
              <p>
                {eventResult.matched
                  ? eventResult.run
                    ? '虚拟消息已匹配，服务已返回执行记录。'
                    : '消息已匹配，未创建新的执行。可能已去重、达到上限或任务当前不可执行。'
                  : '虚拟消息未匹配，没有创建执行。'}
              </p>
              {eventResult.run && (
                <Button
                  onClick={() => {
                    onClose()
                    navigate('runs', { run: eventResult.run!.id })
                  }}
                >
                  查看本次执行
                </Button>
              )}
            </Notice>
          )}
        </div>
        <div className="dialog-footer">
          <Button type="submit" icon={FlaskConical} busy={mutation.busy}>
            只试算匹配
          </Button>
          {demo && (
            <Button
              variant="primary"
              icon={Send}
              busy={mutation.busy}
              disabled={!task.enabled}
              onClick={emit}
            >
              投递虚拟消息
            </Button>
          )}
        </div>
        {demo && !task.enabled && <p className="footer-hint">启用任务后才能投递虚拟事件。</p>}
      </form>
    </Dialog>
  )
}
