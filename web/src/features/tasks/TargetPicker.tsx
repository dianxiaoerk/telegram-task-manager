import { useState } from 'react'
import {
  Bot,
  ChevronDown,
  LoaderCircle,
  Megaphone,
  RefreshCw,
  Search,
  UsersRound,
} from 'lucide-react'
import { Button, Icon } from '../../components/ui'
import { endpointId } from '../../lib/api'
import { useResource } from '../../lib/hooks'
import { initial } from '../../lib/format'
import type { Account } from '../../types'

interface Conversation {
  id: string
  title: string
  username: string
  kind: 'group' | 'channel' | 'bot'
}
interface Dialogs {
  items: Conversation[]
  truncated: boolean
}

export interface TargetChoice {
  accountId: string
  id: string
  title: string
}

const kinds = {
  group: { label: '群组', icon: UsersRound },
  bot: { label: '机器人', icon: Bot },
  channel: { label: '频道', icon: Megaphone },
}

interface TargetProps {
  account?: Account
  value: string
  choice?: TargetChoice
  onChange: (value: string, title?: string) => void
  error?: string
  guided?: boolean
}

export function TargetPicker({ account, value, choice, onChange, error, guided }: TargetProps) {
  const online = account?.enabled && account.status === 'online'
  const [manual, setManual] = useState(() => !guided || (!!value && !choice))
  const [search, setSearch] = useState('')
  const list = useResource<Dialogs>(
    online && !manual && !choice ? `/accounts/${endpointId(account.id)}/dialogs` : null,
    false,
  )
  const query = search.trim().toLocaleLowerCase()
  const results =
    list.data?.items.filter((item) =>
      `${item.title} @${item.username} ${item.id}`.toLocaleLowerCase().includes(query),
    ) ?? []
  if (guided) results.sort((a, b) => Number(b.kind === 'group') - Number(a.kind === 'group'))

  if (choice) {
    return (
      <div className="field">
        <p className="picker-caption">已选对话</p>
        <button
          id="task-target"
          type="button"
          className="chosen-target"
          onClick={() => {
            setManual(false)
            onChange('')
          }}
        >
          <span className="target-avatar" aria-hidden="true">
            {initial(choice.title)}
          </span>
          <span>
            <strong>{choice.title}</strong>
            <small>{choice.id}</small>
          </span>
          <span>
            更换 <Icon icon={ChevronDown} size={16} />
          </span>
        </button>
        {error && (
          <p className="field-error" role="alert">
            {error}
          </p>
        )}
      </div>
    )
  }

  function switchMode() {
    setManual(!manual)
    setSearch('')
    if (value) onChange('')
  }

  return (
    <div className="target-picker">
      <div className="target-picker-heading">
        {manual ? (
          <label className="picker-caption" htmlFor="task-target">
            目标对话 *
          </label>
        ) : (
          <span className="picker-caption">从最近对话中选择</span>
        )}
        <Button variant="ghost" onClick={switchMode} disabled={manual && !online}>
          {manual ? '从最近对话选择' : '手动输入'}
        </Button>
      </div>
      {manual ? (
        <div>
          <input
            id="task-target"
            placeholder="@groupname 或 -1001234567890"
            value={value}
            autoComplete="off"
            spellCheck={false}
            maxLength={200}
            aria-invalid={!!error}
            aria-describedby={error ? 'task-target-error' : 'task-target-hint'}
            onChange={(event) => onChange(event.target.value)}
          />
          {error && (
            <p id="task-target-error" className="field-error" role="alert">
              {error}
            </p>
          )}
          <p className="field-hint" id="task-target-hint">
            可填 @群用户名、公开群链接 t.me/groupname 或数字 ID。私有群可以从最近对话选择。
          </p>
        </div>
      ) : (
        <>
          <div className="search-input">
            <Icon icon={Search} />
            <label className="sr-only" htmlFor="task-target">
              搜索群组或机器人
            </label>
            <input
              id="task-target"
              type="search"
              autoComplete="off"
              aria-invalid={!!error}
              aria-describedby={error ? 'task-target-error' : undefined}
              value={search}
              placeholder="搜索群名、@用户名或 ID"
              disabled={!online}
              onChange={(event) => setSearch(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') event.preventDefault()
              }}
            />
            <Button
              variant="ghost"
              icon={RefreshCw}
              aria-label="刷新最近对话"
              disabled={!online || list.loading}
              onClick={list.refresh}
            />
          </div>
          {error && (
            <p id="task-target-error" className="field-error" role="alert">
              {error}
            </p>
          )}
          <div className="target-list" aria-label="最近对话" role="group" aria-busy={list.loading}>
            {!online ? (
              <p className="target-feedback">请选择在线账号。</p>
            ) : list.loading ? (
              <p className="target-feedback" role="status">
                <Icon icon={LoaderCircle} className="spin" />
                {list.slow ? '正在向 Telegram 获取对话，请稍候…' : '正在读取最近对话…'}
              </p>
            ) : list.error ? (
              <div className="target-feedback" role="alert">
                <p>{list.error.message} 也可以手动输入目标。</p>
                <Button icon={RefreshCw} onClick={list.refresh}>
                  重新加载
                </Button>
              </div>
            ) : results.length ? (
              results.map((item) => {
                const kind = kinds[item.kind]
                return (
                  <button
                    key={item.id}
                    type="button"
                    className="target-option"
                    onClick={() => {
                      onChange(item.id, item.title)
                      setSearch('')
                    }}
                  >
                    <span className={`target-avatar target-${item.kind}`}>
                      <Icon icon={kind.icon} />
                    </span>
                    <span>
                      <strong>{item.title}</strong>
                      <small>
                        {kind.label} · {item.username ? '@' + item.username : item.id}
                      </small>
                    </span>
                  </button>
                )
              })
            ) : (
              <div className="target-feedback">
                <p>{query ? '最近对话中找不到这个名称。' : '暂时没有可选的群组、频道或机器人。'}</p>
                <Button onClick={switchMode}>改用用户名或 ID</Button>
              </div>
            )}
          </div>
          {online && (
            <p className="field-hint">
              {list.data?.truncated ? '已筛选最近 100 个对话。' : ''}
              找不到群？先确认这个账号已经入群，或手动填写群的 @用户名。
            </p>
          )}
        </>
      )}
    </div>
  )
}
