import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { TelegramPreview } from '../src/features/tasks/TelegramPreview'
import { toForm, type StepInput } from '../src/lib/taskForm'

const send = (id: string, value: string, extra: Partial<StepInput> = {}): StepInput => ({
  id,
  type: 'send',
  value,
  ...extra,
})

const wait = (id: string, value: string, maxValue?: string): StepInput => ({
  id,
  type: 'wait',
  value,
  ...(maxValue ? { maxValue } : {}),
})

describe('TelegramPreview 时间戳 Bug 修复', () => {
  it('第 1 条 10:20 + 间隔 3600 秒后第 2 条显示 11:20 而不是 10:20', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [send('a', '/zao'), wait('w', '3600'), send('b', '早上打卡')],
    }
    render(<TelegramPreview form={form} />)
    const bubbles = document.querySelectorAll('.tg-bubble-out .tg-bubble-time')
    expect(bubbles[0].textContent).toContain('10:20')
    expect(bubbles[1].textContent).toContain('11:20')
    expect(bubbles[1].textContent).not.toContain('10:20')
  })

  it('随机间隔区间、指定时间分隔标签与气泡时间均正确渲染', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [
        { id: 'r0', type: 'random-send' as const, value: '早安\n早' },
        wait('w', '3600', '3900'),
        send('b', '早上打卡'),
        send('c', '冒个泡', { at: '14:30', jitter: '120' }),
      ],
    }
    const { container } = render(<TelegramPreview form={form} />)
    expect(container.querySelector('.tg-date-pill')?.textContent).toContain('10:20 / 14:30')
    const bubbles = container.querySelectorAll('.tg-bubble-out')
    expect(bubbles[0].querySelector('.tg-bubble-time')?.textContent).toContain('10:20')
    expect(bubbles[1].querySelector('.tg-bubble-time')?.textContent).toContain('11:20–11:25')
    expect(bubbles[2].querySelector('.tg-bubble-time')?.textContent).toContain('14:30–14:32')
    const atPills = screen.getAllByText(/指定时间 14:30/)
    expect(atPills[0].textContent).toContain('随机延迟 0–120 秒')
  })

  it('预览展示跨午夜标注与溢出非阻塞提示', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [send('a', '早'), wait('w', '3600'), send('b', '午', { at: '11:00' })],
    }
    const { container } = render(<TelegramPreview form={form} />)
    expect(container.querySelector('.tg-overlap-warning')?.textContent).toContain('顺延排队执行')
  })
})
