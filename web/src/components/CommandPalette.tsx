import { useEffect, useRef, useState } from 'react'
import {
  Activity,
  LayoutGrid,
  ListChecks,
  Moon,
  Pause,
  Play,
  Plus,
  Search,
  Settings2,
  Sun,
  UsersRound,
} from 'lucide-react'
import { navigate, useSyncStatus } from '../lib/hooks'
import type { Account } from '../types'
import type { Theme } from '../lib/theme'
import { Icon } from './ui'
import { presetNames, presets } from '../features/tasks/presets'
import { presetIcons } from '../features/tasks/TaskPresets'

interface CommandItem {
  id: string
  group: string
  label: string
  hint?: string
  icon: typeof Search
  run: () => void
}

export function CommandPalette({
  accounts,
  selectedAccountId,
  onSelectAccount,
  theme,
  onToggleTheme,
  onClose,
}: {
  accounts: Account[]
  selectedAccountId: string
  onSelectAccount: (accountId: string) => void
  theme: Theme
  onToggleTheme: () => void
  onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [query, setQuery] = useState('')
  const sync = useSyncStatus()

  useEffect(() => {
    const dialog = ref.current
    const previous = document.activeElement as HTMLElement | null
    if (dialog && !dialog.open) {
      dialog.showModal()
      dialog.querySelector<HTMLInputElement>('input')?.focus()
    }
    return () => {
      dialog?.close()
      if (previous?.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])

  const items: CommandItem[] = [
    {
      id: 'nav-overview',
      group: '页面导航',
      label: '工作概览',
      hint: '#/overview',
      icon: LayoutGrid,
      run: () => navigate('overview'),
    },
    {
      id: 'nav-tasks',
      group: '页面导航',
      label: '任务中心',
      hint: '#/tasks',
      icon: ListChecks,
      run: () => navigate('tasks'),
    },
    {
      id: 'nav-runs',
      group: '页面导航',
      label: '运行记录',
      hint: '#/runs',
      icon: Activity,
      run: () => navigate('runs'),
    },
    {
      id: 'nav-accounts',
      group: '页面导航',
      label: '账号管理',
      hint: '#/accounts',
      icon: UsersRound,
      run: () => navigate('accounts'),
    },
    {
      id: 'nav-settings',
      group: '页面导航',
      label: '工作空间设置',
      hint: '#/settings',
      icon: Settings2,
      run: () => navigate('settings'),
    },
    ...presetNames.map((preset) => ({
      id: `new-${preset}`,
      group: '快速新建任务',
      label: `新建 ${presets[preset].title}`,
      hint: presets[preset].description,
      icon: presetIcons[preset],
      run: () => navigate('tasks', { new: '1', preset }),
    })),
    {
      id: 'new-custom',
      group: '快速新建任务',
      label: '新建自定义任务',
      hint: '自由组合发送、等待与点击步骤',
      icon: Plus,
      run: () => navigate('tasks', { new: '1' }),
    },
    {
      id: 'account-all',
      group: '账号上下文筛选',
      label: '查看全部账号',
      hint: selectedAccountId ? '清除账号筛选' : '当前已选',
      icon: UsersRound,
      run: () => onSelectAccount(''),
    },
    ...accounts.map((account) => ({
      id: `account-${account.id}`,
      group: '账号上下文筛选',
      label: `仅看账号：${account.name}`,
      hint: selectedAccountId === account.id ? '当前已选' : account.status === 'online' ? '在线' : '未在线',
      icon: UsersRound,
      run: () => onSelectAccount(account.id),
    })),
    {
      id: 'toggle-theme',
      group: '工作台偏好',
      label: theme === 'dark' ? '切换为浅色主题' : '切换为暗色主题',
      icon: theme === 'dark' ? Sun : Moon,
      run: onToggleTheme,
    },
    {
      id: 'toggle-sync',
      group: '工作台偏好',
      label: sync.paused ? '恢复 4 秒自动同步' : '暂停自动同步',
      icon: sync.paused ? Play : Pause,
      run: sync.togglePaused,
    },
  ]

  const keyword = query.trim().toLocaleLowerCase()
  const filtered = keyword
    ? items.filter((item) =>
        `${item.label} ${item.hint || ''} ${item.group}`.toLocaleLowerCase().includes(keyword),
      )
    : items

  const groups = Array.from(new Set(filtered.map((item) => item.group)))

  return (
    <dialog
      ref={ref}
      aria-label="快捷命令"
      className="dialog command-dialog"
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          const rect = event.currentTarget.getBoundingClientRect()
          if (
            event.clientX < rect.left ||
            event.clientX > rect.right ||
            event.clientY < rect.top ||
            event.clientY > rect.bottom
          )
            onClose()
        }
      }}
    >
      <div className="command-input-wrap">
        <Icon icon={Search} size={18} />
        <input
          type="search"
          value={query}
          placeholder="搜索页面、新建任务、切换账号或偏好…"
          aria-label="搜索快捷命令"
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && filtered[0]) {
              event.preventDefault()
              filtered[0].run()
              onClose()
            }
          }}
        />
      </div>
      <div className="command-list">
        {groups.length ? (
          groups.map((group) => (
            <div key={group}>
              <p className="command-group-label">{group}</p>
              {filtered
                .filter((item) => item.group === group)
                .map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="command-item"
                    onClick={() => {
                      item.run()
                      onClose()
                    }}
                  >
                    <Icon icon={item.icon} size={17} />
                    <span>{item.label}</span>
                    {item.hint && <small>{item.hint}</small>}
                  </button>
                ))}
            </div>
          ))
        ) : (
          <p className="field-hint" style={{ padding: '20px 12px', textAlign: 'center' }}>
            没有匹配的快捷命令。
          </p>
        )}
      </div>
    </dialog>
  )
}
