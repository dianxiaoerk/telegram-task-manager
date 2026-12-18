import { useState } from 'react'
import { Calculator, ChevronDown } from 'lucide-react'
import { Button, ErrorNotice, Field, Icon } from '../../components/ui'
import { request } from '../../lib/api'
import { lines } from '../../lib/format'
import { useMutation } from '../../lib/hooks'

export function QuizTrial() {
  const [text, setText] = useState('请计算：6 × 4 + 3 = ?')
  const [options, setOptions] = useState('A. 24\nB. 27\nC. 30')
  const [answer, setAnswer] = useState<string | null>()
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
        <p>可以改成机器人实际发出的普通算术题。只预览会选哪个按钮。</p>
        <fieldset disabled={trial.busy}>
          <Field label="算术题正文" htmlFor="quiz-text">
            <textarea
              rows={2}
              maxLength={256}
              value={text}
              onChange={(event) => {
                setText(event.target.value)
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
                reset()
              }}
            />
          </Field>
          <Button
            icon={Calculator}
            busy={trial.busy}
            disabled={!text.trim() || !options.trim()}
            onClick={() =>
              void trial.run(
                (signal) =>
                  request<{ selected_button: string | null }>('/tasks/simulate-quiz', {
                    method: 'POST',
                    body: { text, buttons: lines(options) },
                    signal,
                  }),
                { onSuccess: (data) => setAnswer(data.selected_button) },
              )
            }
          >
            试算答案
          </Button>
        </fieldset>
        <ErrorNotice error={trial.error} />
        {answer !== undefined && (
          <div className="simulation-result" role="status">
            {answer === null
              ? '无法确定唯一答案，实际执行时将停止并提示手动处理。'
              : `会选择「${answer}」`}
          </div>
        )}
      </div>
    </details>
  )
}
