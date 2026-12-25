import { Button, Field } from '../../components/ui'
import {
  ButtonMode,
  DelayFields,
  type EditorFields,
  ReplyFields,
  ScheduleFields,
} from './TaskFields'
import { activityDefaults, isActivityPreset, packetButton, type Preset } from './presets'
import { SignSequence } from './SignSequence'
import { PacketFlowFields } from './PacketFlowFields'
import { useWorkbench } from '../../context'
import type { ActivityKind } from '../../types'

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

export function PacketFields({ activity, ...fields }: EditorFields & { activity?: ActivityKind }) {
  const { form, errors, update, change } = fields
  const { settings } = useWorkbench()
  const category = activity ?? form.steps[0].activity ?? 'red_packet'
  const giveaway = category === 'giveaway'
  const defaults = activityDefaults[category]
  function setButton(text: string) {
    change(packetButton(form, text))
  }
  return (
    <>
      <PacketFlowFields {...fields} activity={category} aiSettings={settings?.ai} />
      <DelayFields {...fields} index={0} />
      <Field
        label={giveaway ? '抽奖关键词' : '红包关键词'}
        htmlFor="task-include"
        error={errors.include}
        hint="按群里的实际消息填写。每行一个，命中任意一个即可。留空表示正文不限。"
      >
        <textarea
          rows={2}
          value={form.include}
          placeholder={`例如：${defaults.keyword}`}
          onChange={(event) => update('include', event.target.value)}
        />
      </Field>
      <ButtonMode {...fields} />
      <Field
        label={giveaway ? '参与按钮文字 *' : '领取按钮文字 *'}
        htmlFor="task-step-0"
        error={errors['step-0'] || errors.buttons}
        hint={
          form.button_mode === 'contains'
            ? '填写按钮中稳定且能区分其他操作的文字。'
            : '填写完整文字，包括表情和标点。'
        }
      >
        <input
          value={form.buttons}
          placeholder={`例如：${defaults.button}`}
          onChange={(event) => setButton(event.target.value)}
        />
      </Field>
      <Examples
        values={
          giveaway
            ? ['参与抽奖', '立即参与', '报名抽奖']
            : ['领取红包', '抢红包', '立即领取', '领取']
        }
        choose={setButton}
      />
      <div className="form-grid">
        <Field
          label="指定发送者（可选）"
          htmlFor="task-sender"
          error={errors.sender}
          hint="仅筛选群内发帖者。私聊答题机器人请在上方领取或参与方式中指定。"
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
            placeholder={giveaway ? '例如：已开奖' : '例如：已领完'}
            onChange={(event) => update('exclude', event.target.value)}
          />
        </Field>
      </div>
    </>
  )
}

export function GuidedRules({ preset, ...fields }: EditorFields & { preset: Preset }) {
  const { form, update, errors } = fields
  if (isActivityPreset(preset)) return <PacketFields {...fields} />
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

  return (
    <>
      <SignSequence {...fields} />
      <ScheduleFields {...fields} />
      <p className="rules-explainer">
        首次测试可以关闭每日计划，启用后在任务详情里选择「执行一次」。有每日计划时，手动与定时签到按时段共用当天的预留（单时段即当天一次机会）。
      </p>
    </>
  )
}
