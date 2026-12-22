import { act, renderHook } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { navigate, readRoute, useRoute } from '../src/lib/hooks'

afterEach(() => window.history.replaceState(null, '', '/'))

it('读取根路径、嵌套详情和查询参数', () => {
  expect(readRoute().page).toBe('overview')
  window.history.replaceState(null, '', '/tasks/t%201/')
  expect(readRoute().page).toBe('tasks')
  expect(readRoute().params.get('task')).toBe('t 1')
  window.history.replaceState(null, '', '/runs/r1?task_id=t%2B1&status=attention')
  expect(readRoute().params.get('run')).toBe('r1')
  expect(readRoute().params.get('task_id')).toBe('t+1')
  expect(readRoute().params.get('status')).toBe('attention')
  window.history.replaceState(null, '', '/tasks/%invalid')
  expect(readRoute().page).toBe('tasks')
})

it('导航同步所有订阅者，重复导航不产生多余历史记录', () => {
  const first = renderHook(useRoute)
  const second = renderHook(useRoute)
  const length = window.history.length
  act(() => navigate('tasks', { task: 'a&b' }))
  expect(window.location.pathname).toBe('/tasks')
  expect(window.location.search).toBe('?task=a%26b')
  expect(window.location.hash).toBe('')
  expect(first.result.current.params.get('task')).toBe('a&b')
  expect(second.result.current.page).toBe('tasks')
  act(() => navigate('tasks', { task: 'a&b' }))
  expect(window.history.length).toBe(length + 1)
  act(() => {
    window.history.replaceState(null, '', '/accounts')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(first.result.current.page).toBe('accounts')
  expect(second.result.current.page).toBe('accounts')
})

it('浏览器恢复旧书签时原位转换查询参数并保留普通锚点', () => {
  const route = renderHook(useRoute)
  const length = window.history.length
  act(() => {
    window.history.replaceState(null, '', '/#/tasks?task=a%2Bb&filter=x?y')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(window.location.pathname).toBe('/tasks')
  expect(window.location.hash).toBe('')
  expect(route.result.current.params.get('task')).toBe('a+b')
  expect(route.result.current.params.get('filter')).toBe('x?y')
  expect(window.history.length).toBe(length)
  act(() => {
    window.history.replaceState(null, '', '/accounts#main-content')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(route.result.current.page).toBe('accounts')
  expect(window.location.hash).toBe('#main-content')
})
