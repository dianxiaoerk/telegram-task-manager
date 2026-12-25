import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, History, RefreshCw, Search } from 'lucide-react'
import { useWorkbench } from '../context'
import { RunDetails } from '../features/runs/RunDetails'
import { activityLabel, dateTime, runLabel, triggerLabel } from '../lib/format'
import { navigate, useResource, useRoute } from '../lib/hooks'
import type { Items, Run } from '../types'
import { Button, Empty, ErrorNotice, Icon, Loading, RunBadge, TaskKindIcon } from '../components/ui'

type RunTab = 'all' | 'activity' | 'sign' | 'reply' | 'attention'

export function RunsPage() {
  const { accounts, selectedAccountId = '', setSelectedAccountId } = useWorkbench()
  const route = useRoute()
  const taskId = route.params.get('task_id') || ''
  const runId = route.params.get('run')
  const urlStatus = route.params.get('status') || ''

  const [tab, setTab] = useState<RunTab>(() => (urlStatus === 'attention' ? 'attention' : 'all'))
  const [status, setStatus] = useState(() =>
    urlStatus && urlStatus !== 'attention' ? urlStatus : '',
  )
  const [search, setSearch] = useState('')
  const [localAccount, setLocalAccount] = useState('')
  const [before, setBefore] = useState('')
  const [history, setHistory] = useState<string[]>([])

  useEffect(() => {
    if (urlStatus === 'attention') {
      setTab('attention')
      setStatus('')
    } else {
      setTab('all')
      setStatus(urlStatus)
    }
  }, [urlStatus])

  useEffect(() => {
    setBefore('')
    setHistory([])
  }, [taskId, status])

  const effectiveAccount = selectedAccountId || localAccount
  const query = new URLSearchParams({
    limit: '50',
    ...(taskId ? { task_id: taskId } : {}),
    ...(status ? { status } : {}),
    ...(before ? { before } : {}),
  })
  const resource = useResource<Items<Run>>(`/runs?${query}`)
  const allItems = resource.data?.items ?? []

  const filtered = allItems.filter((run) => {
    if (effectiveAccount && run.account_id !== effectiveAccount) return false
    if (tab === 'activity' && !run.activity && run.kind !== 'monitor') return false
    if (tab === 'sign' && run.kind !== 'sign') return false
    if (tab === 'reply' && run.kind !== 'reply') return false
    if (tab === 'attention' && run.status !== 'failed' && run.status !== 'unknown') return false
    if (search.trim()) {
      const needle = search.trim().toLocaleLowerCase()
      const haystack = `${run.current_task_name ?? run.task_name} ${run.account_name} ${run.target} ${run.reason}`
      if (!haystack.toLocaleLowerCase().includes(needle)) return false
    }
    return true
  })

  const activityCount = allItems.filter((run) => !!run.activity || run.kind === 'monitor').length
  const attentionCount = allItems.filter(
    (run) => run.status === 'failed' || run.status === 'unknown',
  ).length
  const hasFilters = Boolean(search || status || effectiveAccount || tab !== 'all' || taskId)

  const clearFilters = () => {
    setSearch('')
    setStatus('')
    setTab('all')
    setLocalAccount('')
    if (selectedAccountId) setSelectedAccountId?.('')
    if (taskId || urlStatus) navigate('runs')
  }

  return (
    <>
      <div className="page-heading">
        <div>
          <h1>运行记录</h1>
          <p>按任务、活动类型或状态筛选，追溯每一步动作与回执。</p>
        </div>
        <Button
          icon={RefreshCw}
          busy={resource.loading && !!resource.data}
          onClick={resource.refresh}
        >
          刷新记录
        </Button>
      </div>
      <ErrorNotice error={resource.error} retry={resource.refresh} />
      <div className="panel">
        <div className="records-toolbar">
          <div className="records-toolbar-top">
            <div className="segmented-tabs" role="tablist" aria-label="记录快捷分类">
              {(
                [
                  { id: 'all', label: '全部记录', count: allItems.length },
                  { id: 'activity', label: '活动追踪（红包/抽奖）', count: activityCount },
                  { id: 'sign', label: '定时签到' },
                  { id: 'reply', label: '自动回复' },
                  { id: 'attention', label: '需关注', count: attentionCount },
                ] as const
              ).map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={tab === item.id}
                  className={`segmented-tab ${tab === item.id ? 'active' : ''}`}
                  onClick={() => {
                    setTab(item.id)
                    if (item.id === 'attention') setStatus('')
                  }}
                >
                  <span>{item.label}</span>
                  {'count' in item && item.count > 0 && (
                    <span className="segmented-tab-count">{item.count}</span>
                  )}
                </button>
              ))}
            </div>
            {taskId && (
              <Button variant="ghost" className="button-sm" onClick={() => navigate('runs')}>
                清除任务筛选
              </Button>
            )}
          </div>
          <div className="records-filters">
            <div className="search-input">
              <Icon icon={Search} size={16} />
              <label className="sr-only" htmlFor="run-search">
                搜索运行记录
              </label>
              <input
                id="run-search"
                type="search"
                value={search}
                placeholder="搜索任务名、群组或账号…"
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>
            {accounts.length > 0 && !selectedAccountId && (
              <>
                <label className="sr-only" htmlFor="run-account">
                  账号筛选
                </label>
                <select
                  id="run-account"
                  value={localAccount}
                  onChange={(event) => setLocalAccount(event.target.value)}
                >
                  <option value="">全部账号</option>
                  {accounts.map((account) => (
                    <option key={account.id} value={account.id}>
                      {account.name}
                    </option>
                  ))}
                </select>
              </>
            )}
            <label className="sr-only" htmlFor="run-status">
              执行状态
            </label>
            <select
              id="run-status"
              value={status}
              onChange={(event) => {
                setStatus(event.target.value)
                if (event.target.value) setTab('all')
              }}
            >
              <option value="">全部状态</option>
              {Object.entries(runLabel).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
            {hasFilters && (
              <Button variant="ghost" onClick={clearFilters}>
                清除筛选
              </Button>
            )}
          </div>
        </div>
        {!resource.data && resource.loading ? (
          <Loading slow={resource.slow} label="正在读取执行轨迹" />
        ) : filtered.length ? (
          <>
            <div className="run-table-heading">
              <span>任务与目标</span>
              <span>触发 / 时间</span>
              <span>执行结果</span>
              <span />
            </div>
            <div className="run-table">
              {filtered.map((run) => (
                <button
                  type="button"
                  className="run-table-row"
                  key={run.id}
                  aria-label={`查看执行 ${run.current_task_name ?? run.task_name} ${dateTime(run.created_at)}`}
                  onClick={() =>
                    navigate('runs', {
                      ...(taskId ? { task_id: taskId } : {}),
                      ...(urlStatus ? { status: urlStatus } : {}),
                      run: run.id,
                    })
                  }
                >
                  <span className="run-task-cell">
                    <TaskKindIcon kind={run.kind} activity={run.activity} />
                    <span>
                      <strong>{run.current_task_name ?? run.task_name}</strong>
                      <small>
                        {run.activity && `${activityLabel[run.activity]} · `}
                        {run.account_name} · <span className="mono">{run.target}</span>
                      </small>
                    </span>
                  </span>
                  <span className="run-trigger-cell">
                    <span>{triggerLabel[run.trigger]}</span>
                    {run.wave && (
                      <span className="wave-badge">
                        时段 {run.wave.time}（{run.wave.index + 1}/{run.wave.total}）
                      </span>
                    )}
                    <small>{dateTime(run.created_at)}</small>
                  </span>
                  <RunBadge status={run.status} />
                  <Icon icon={ArrowRight} size={16} />
                </button>
              ))}
            </div>
            <div className="pagination">
              <span>
                显示 {filtered.length} / {allItems.length} 条 · 第 {history.length + 1} 页
              </span>
              <div>
                <Button
                  icon={ArrowLeft}
                  disabled={!history.length || resource.loading}
                  onClick={() => {
                    setBefore(history[history.length - 1])
                    setHistory((previous) => previous.slice(0, -1))
                  }}
                >
                  上一页
                </Button>
                <Button
                  icon={ArrowRight}
                  disabled={!resource.data?.next_cursor || resource.loading}
                  onClick={() => {
                    setHistory((previous) => [...previous, before])
                    setBefore(resource.data!.next_cursor!)
                  }}
                >
                  下一页
                </Button>
              </div>
            </div>
          </>
        ) : (
          <Empty
            icon={History}
            title={
              resource.error
                ? '暂时无法读取记录'
                : hasFilters
                  ? '当前筛选下没有记录'
                  : '每一次执行，都会留下轨迹'
            }
            action={
              hasFilters ? (
                <Button variant="secondary" onClick={clearFilters}>
                  清除筛选
                </Button>
              ) : undefined
            }
          >
            {resource.error
              ? '请检查服务连接并重试。'
              : hasFilters
                ? '尝试切换分类或清除筛选条件。'
                : '创建并运行签到任务，或让监听与回复任务收到匹配消息。'}
          </Empty>
        )}
      </div>
      <p className="page-footnote">
        时间按当前浏览器时区显示。已提交表示接口已返回；只有服务确认后才会显示已成功。
      </p>
      {runId && (
        <RunDetails
          key={runId}
          runId={runId}
          onClose={() =>
            navigate('runs', {
              ...(taskId ? { task_id: taskId } : {}),
              ...(urlStatus ? { status: urlStatus } : {}),
            })
          }
          onUpdated={resource.refresh}
        />
      )}
    </>
  )
}
