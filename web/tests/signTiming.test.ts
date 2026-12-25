import { describe, expect, it } from 'vitest'
import {
  formatClockRange,
  computeSignTimeline,
  suggestedAtForStep,
  waveCount,
} from '../src/lib/signTiming'
import { toForm, type StepInput } from '../src/lib/taskForm'

const s = (id: string, value: string, extra: Partial<StepInput> = {}): StepInput => ({
  id,
  type: 'send',
  value,
  ...extra,
})
const w = (id: string, value: string, maxValue?: string): StepInput => ({
  id,
  type: 'wait',
  value,
  maxValue,
})

describe('signTiming 纯函数时间线', () => {
  it('formatClockRange 覆盖整分、非零秒、跨午夜与区间', () => {
    expect(formatClockRange(10 * 3600 + 20 * 60, 10 * 3600 + 20 * 60)).toBe('10:20')
    expect(formatClockRange(11 * 3600 + 20 * 60, 11 * 3600 + 25 * 60)).toBe('11:20–11:25')
    expect(formatClockRange(10 * 3600 + 20 * 60 + 5, 10 * 3600 + 20 * 60 + 5)).toBe('10:20:05')
    expect(formatClockRange(10 * 3600 + 20 * 60, 10 * 3600 + 20 * 60 + 30)).toBe(
      '10:20:00–10:20:30',
    )
    expect(formatClockRange(24 * 3600 + 30 * 60, 24 * 3600 + 30 * 60)).toBe('00:30 (+1天)')
    expect(formatClockRange(24 * 3600 + 30 * 60, 24 * 3600 + 35 * 60)).toBe('00:30–00:35 (+1天)')
    expect(formatClockRange(23 * 3600 + 55 * 60, 24 * 3600 + 5 * 60)).toBe('23:55–00:05 (+1天)')
    expect(formatClockRange(14 * 3600 + 30 * 60, 14 * 3600 + 35 * 60)).toBe('14:30–14:35')
  })

  it('累加前序固定与随机间隔，不再把第 2 条硬编码为主触发时间', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [
        s('a', '/zao'),
        w('w1', '3600'),
        s('b', '打卡'),
        w('w2', '3600', '3900'),
        s('c', '冒泡'),
      ],
    }
    const bubbles = computeSignTimeline(form).rows.filter((r) => r.type === 'bubble')
    expect(bubbles.map((b) => b.timeLabel)).toEqual(['10:20', '11:20', '12:20–12:25'])
  })

  it('指定时间模式重置游标、生成随机延迟标签并输出指定区间', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [
        s('a', '/zao'),
        w('w1', '60'),
        s('b', '早上打卡'),
        s('c', '冒个泡', { at: '14:30', jitter: '120' }),
        w('w2', '30'),
        s('d', '顺便领积分'),
      ],
    }
    const tl = computeSignTimeline(form)
    const atRows = tl.rows.filter((r) => r.type === 'at')
    expect(atRows[0].text).toBe('指定时间 14:30 · 随机延迟 0–120 秒')
    const bubbles = tl.rows.filter((r) => r.type === 'bubble')
    expect(bubbles.map((b) => b.timeLabel)).toEqual([
      '10:20',
      '10:21',
      '14:30–14:32',
      '14:30:30–14:32:30',
    ])
    expect(tl.datePill).toBe('定时触发 · 10:20 / 14:30 (北京时间)')
  })

  it('指定时间留空或无效时，紧随其后的间隔气泡优雅降级且不出现 NaN', () => {
    for (const at of ['', '14:']) {
      const form = {
        ...toForm(),
        scheduled: true,
        time: '10:20',
        steps: [
          s('a', '/zao'),
          s('b', '待填时间', { at }),
          w('w1', '60', '120'),
          s('c', '后续间隔消息'),
        ],
      }
      const tl = computeSignTimeline(form)
      const bubbles = tl.rows.filter((r) => r.type === 'bubble')
      expect(bubbles.map((b) => b.timeLabel)).toEqual(['10:20', '时间待定', '时间待定'])
      for (const b of bubbles) expect(b.timeLabel).not.toContain('NaN')
      expect(tl.datePill).not.toContain('NaN')
    }
  })

  it('跨午夜间隔与波次溢出提示', () => {
    const crossMidnight = {
      ...toForm(),
      scheduled: true,
      time: '23:55',
      steps: [s('a', '晚'), w('w', '0', '600'), s('b', '夜')],
    }
    const b2 = computeSignTimeline(crossMidnight).rows.filter((r) => r.type === 'bubble')[1]
    expect(b2.timeLabel).toBe('23:55–00:05 (+1天)')

    // Wave 0 starts at 10:20 and waits 3600s -> 11:20, Wave 1 at 11:00 overlaps.
    const overlap = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [s('a', '早'), w('w', '3600'), s('b', '午', { at: '11:00' })],
    }
    expect(computeSignTimeline(overlap).warnings[0]).toContain('11:20')
    expect(computeSignTimeline(overlap).warnings[0]).toContain('11:00')
    expect(computeSignTimeline(overlap).warnings[0]).toContain('顺延排队执行')
  })

  it('超过 3 个时段的顶部胶囊与手动模式相对偏移', () => {
    const multi = {
      ...toForm(),
      scheduled: true,
      time: '08:00',
      steps: [
        s('a', '1'),
        s('b', '2', { at: '10:00' }),
        s('c', '3', { at: '14:00' }),
        s('d', '4', { at: '20:00' }),
      ],
    }
    expect(computeSignTimeline(multi).datePill).toBe('定时触发 · 每天 4 个时段 (北京时间)')
    expect(waveCount(multi.steps)).toBe(4)

    const manual = {
      ...toForm(),
      scheduled: false,
      steps: [s('a', '1'), w('w', '60'), s('b', '2')],
    }
    const bubbles = computeSignTimeline(manual).rows.filter((r) => r.type === 'bubble')
    expect(bubbles.map((b) => b.timeLabel)).toEqual(['手动', '手动 +1 分'])
    const manualRange = computeSignTimeline({
      ...manual,
      steps: [s('a', '1'), w('w', '60', '120'), s('b', '2')],
    }).rows.filter((r) => r.type === 'bubble')
    expect(manualRange[1].timeLabel).toBe('手动 +1 分–2 分')
  })

  it('random-send 也计算时间，suggestedAtForStep 根据前序波次推算下一时段', () => {
    const form = {
      ...toForm(),
      scheduled: true,
      time: '10:20',
      steps: [
        s('a', '早'),
        { id: 'r', type: 'random-send' as const, value: '安\n好' },
        s('b', '午', { at: '14:30' }),
        s('c', '晚'),
      ],
    }
    const bubbles = computeSignTimeline(form).rows.filter((r) => r.type === 'bubble')
    expect(bubbles[1].timeLabel).toBe('10:20')
    expect(suggestedAtForStep(form, 3)).toBe('15:30')
    expect(
      suggestedAtForStep(
        { ...form, steps: [s('a', '早'), s('b', '晚', { at: '23:59' }), s('c', '更晚')] },
        2,
      ),
    ).toBe('')
  })
})
