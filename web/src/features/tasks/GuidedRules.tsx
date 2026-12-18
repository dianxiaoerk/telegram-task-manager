import { Button, Field } from '../../components/ui'
import { type EditorFields, ReplyFields, ScheduleFields } from './TaskFields'
import { packetButton, type Preset } from './presets'

function Examples({ values, choose }: { values: string[]; choose: (value: string) => void }) {
  return (
    <div className="example-choices">
      <span>常用写法</span>
      {values.map((value) => (
        <Button key={value} onClick={() => choose(value)}>
          {value}
        </Button>
      ))}
    </div>
  )
}

export function PacketFields({ form, errors, update, change }: EditorFields) {
  function setButton(text: string) {
    change(packetButton(form, text))
  }
  return (
    <>
      <Field
        label="红包关键词"
        htmlFor="task-include"
        error={errors.include}
        hint="从红包正文中挑固定的词。每行一个，包含任意一个即可。留空时只按其他条件判断。"
      >
        <textarea
          rows={2}
          value={form.include}
          placeholder="例如：红包"
          onChange={(event) => update('include', event.target.value)}
        />
      </Field>
      <Field
        label="领取按钮文字 *"
        htmlFor="task-step-0"
        error={errors['step-0'] || errors.buttons}
        hint="按原样填入一个按钮上的全部文字，包括表情和标点。匹配和点击都会用这段文字。"
      >
        <input
          value={form.buttons}
          placeholder="例如：领取红包"
          onChange={(event) => setButton(event.target.value)}
        />
      </Field>
      <Examples values={['领取红包', '抢红包', '立即领取', '领取']} choose={setButton} />
      <div className="form-grid">
        <Field
          label="指定发送者（可选）"
          htmlFor="task-sender"
          error={errors.sender}
          hint="可限制为发红包的机器人，留空表示群内所有发送者。"
        >
          <input
            placeholder="@bot 或数字 ID"
            value={form.sender}
            onChange={(event) => update('sender', event.target.value)}
          />
        </Field>
        <Field
          label="正文排除（可选）"
          htmlFor="task-exclude"
          error={errors.exclude}
          hint="一行一个，出现任意一个词就跳过。"
        >
          <textarea
            rows={3}
            value={form.exclude}
            placeholder="例如：已领完"
            onChange={(event) => update('exclude', event.target.value)}
          />
        </Field>
      </div>
      <p className="rules-explainer">
        只处理新消息和消息编辑。命中时尝试点击原消息中唯一的同名回调按钮一次。网页链接、跳转和答题红包需要手动操作。
      </p>
    </>
  )
}

export function GuidedRules({ preset, ...fields }: EditorFields & { preset: Preset }) {
  const { form, update, errors } = fields
  if (preset === 'packet') return <PacketFields {...fields} />
  if (preset === 'reply')
    return (
      <>
        <Field
          label="触发关键词 *"
          htmlFor="task-include"
          error={errors.include}
          hint="每行一个。群消息包含任一关键词时，回复那条消息。"
        >
          <textarea
            value={form.include}
            placeholder="例如：资料在哪"
            rows={2}
            onChange={(event) => update('include', event.target.value)}
          />
        </Field>
        <ReplyFields {...fields} />
      </>
    )

  function setCommand(text: string) {
    update('steps', [{ ...form.steps[0], value: text }])
  }
  return (
    <>
      <Field
        label="签到指令 *"
        htmlFor="task-step-0"
        error={errors['step-0']}
        hint="看一下群公告，按平常在群里签到时的写法填写。不同群的指令可能不同。"
      >
        <textarea
          value={form.steps[0].value}
          rows={2}
          placeholder="例如：签到 或 /checkin"
          onChange={(event) => setCommand(event.target.value)}
        />
      </Field>
      <Examples values={['签到', '/checkin', '/sign']} choose={setCommand} />
      <ScheduleFields {...fields} />
      <p className="rules-explainer">
        首次测试可以关闭每日计划，启用后在任务详情里选择「执行一次」。有每日计划时，手动与定时签到共用当天的一次机会。
      </p>
    </>
  )
}
