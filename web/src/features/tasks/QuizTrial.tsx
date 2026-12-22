import { useState } from 'react'
import { Calculator, ChevronDown } from 'lucide-react'
import { Button, ErrorNotice, Field, Icon } from '../../components/ui'
import { request } from '../../lib/api'
import { lines } from '../../lib/format'
import { useMutation } from '../../lib/hooks'

export type DemoQuiz = { text: string; buttons: string[] }
type TrialResult = { selected_button: string | null; reply_text: string | null }

export function QuizTrial({ onChange }: { onChange?: (value: DemoQuiz) => void }) {
  const [text, setText] = useState('请计算：6 × 4 + 3 = ?')
  const [options, setOptions] = useState('A. 24\nB. 27\nC. 30')
  const [answer, setAnswer] = useState<TrialResult>()
  const trial = useMutation()
  function reset() {
    setAnswer(undefined)
    trial.clearError()
  }
  return (
    <details className="draft-trial">
      <summary>
        <Icon icon={Calculator} />
        试算机器人题目
        <Icon icon={ChevronDown} size={16} />
      </summary>
      <div>
        <p>可填写私聊中的普通算式或「请点击数字 12」等提示。选项留空可试算数字回复。逐位键盘和验证码需本人处理。</p>
        <fieldset disabled={trial.busy}>
          <Field label="算术题正文" htmlFor="quiz-text">
            <textarea
              rows={2}
              maxLength={256}
              value={text}
              onChange={(event) => {
                setText(event.target.value)
                onChange?.({ text: event.target.value, buttons: lines(options) })
                reset()
              }}
            />
          </Field>
          <Field label="选项按钮（每行一个）" htmlFor="quiz-options">
            <textarea
              rows={3}
              value={options}
              onChange={(event) => {
                setOptions(event.target.value)
                onChange?.({ text, buttons: lines(event.target.value) })
                reset()
              }}
            />
          </Field>
          <Button
            icon={Calculator}
            busy={trial.busy}
            disabled={!text.trim()}
            onClick={() =>
              void trial.run(
                (signal) =>
                  request<TrialResult>('/tasks/simulate-quiz', {
                    method: 'POST',
                    body: { text, buttons: lines(options) },
                    signal,
                  }),
                { onSuccess: setAnswer },
              )
            }
          >
            试算答案
          </Button>
        </fieldset>
        <ErrorNotice error={trial.error} />
        {answer !== undefined && (
          <div className="simulation-result" role="status">
            {answer.selected_button
              ? `会选择「${answer.selected_button}」`
              : answer.reply_text != null
                ? `会回复数字「${answer.reply_text}」`
                : '本地无法确定唯一答案，验证码、人机验证和有歧义的题目需手动处理。'}
          </div>
        )}
      </div>
    </details>
  )
}
