import { useState } from 'react'
import { FlaskConical, Send } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import {
  OriginalMessage,
  SampleInputs,
  SampleResult,
  useLinkedMessage,
  useMessageSample,
} from './MessageSample'
import { isPacketTask, packetOf } from './presets'
import { QuizTrial, type DemoQuiz } from './QuizTrial'
import { navigate, useMutation } from '../../lib/hooks'
import type { MatchResult, Run, Task } from '../../types'
import { Button, Dialog, ErrorNotice, Field, Notice } from '../../components/ui'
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
  const sample = useMessageSample()
  const { result, setResult } = sample
  const [quiz, setQuiz] = useState<DemoQuiz>()
  const [entry, setEntry] = useState('start')
  const noQuiz = entry === 'callback_direct' || entry === 'callback_silent'
  const [messageId, setMessageId] = useState('')
  const [eventResult, setEventResult] = useState<{ matched: boolean; run?: Run }>()
  const [invalid, setInvalid] = useState('')
  const mutation = useMutation()
  const linked = useLinkedMessage(task.id)
  const message = linked.link ? linked.message : sample.message
  const demo = session.mode === 'demo'
  const packet = packetOf(task)
  const reset = () => {
    setResult(undefined)
    setEventResult(undefined)
    setInvalid('')
    mutation.clearError()
  }
  const editSample = () => {
    if (!linked.message) return
    sample.setText(linked.message.text)
    sample.setButtons(linked.message.buttons)
    sample.setSender(linked.message.sender ?? '')
    linked.setLink(undefined)
    reset()
  }
  const simulate = () =>
    void mutation.run(
      (signal) =>
        request<MatchResult>(`/tasks/${endpointId(task.id)}/simulate`, {
          method: 'POST',
          body: message,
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
            ...sample.message,
            ...(quiz && !noQuiz ? { quiz } : {}),
            ...(packet && packet.mode !== 'mini_app' ? { entry } : {}),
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
          if (message && !mutation.busy) simulate()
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
            <SampleInputs
              sample={sample}
              rule={task.match}
              reset={reset}
              linkInput={
                session.mode === 'live'
                  ? {
                      onChange: linked.setLink,
                      error: linked.error,
                      detail: linked.message ? (
                        <OriginalMessage message={linked.message} onEdit={editSample} />
                      ) : linked.pending ? (
                        <p className="field-hint" role="status">
                          正在读取 Telegram 原消息…
                        </p>
                      ) : linked.error ? (
                        <Button onClick={linked.retry}>重新读取</Button>
                      ) : undefined,
                    }
                  : undefined
              }
            />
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
          {result && <SampleResult result={result} />}
          {isPacketTask(task) && packet?.mode !== 'mini_app' && (
            <>
              {demo &&
                (packet ? (
                  <Field
                    label="模拟私聊入口"
                    htmlFor="sim-entry"
                    hint={
                      entry === 'callback_silent'
                        ? `按任务设置等待 ${packet.timeout} 秒，未收到题目时按直接提交结束。`
                        : '投递虚拟消息后，在执行详情查看实际步骤。'
                    }
                  >
                    <select
                      value={entry}
                      disabled={mutation.busy}
                      onChange={(event) => {
                        setEntry(event.target.value)
                        if (noQuiz) setQuiz(undefined)
                        reset()
                      }}
                    >
                      <option value="start">群内链接启动机器人</option>
                      <option value="callback_start">群内点击后返回启动链接</option>
                      <option value="callback_dm">群内点击后机器人主动私聊，答题后领取</option>
                      <option value="callback_direct">验证关闭，群内点击后直接返回领取结果</option>
                      <option value="callback_silent">验证关闭，群内点击后无回执</option>
                    </select>
                  </Field>
                ) : (
                  <p className="field-hint">编辑下方题目后投递，可模拟直接领取后的数字验证。</p>
                ))}
              {!noQuiz && (
                <QuizTrial
                  onChange={
                    demo
                      ? (sample) => {
                          setQuiz(sample)
                          reset()
                        }
                      : undefined
                  }
                />
              )}
            </>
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
          <Button type="submit" icon={FlaskConical} busy={mutation.busy} disabled={!message}>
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
