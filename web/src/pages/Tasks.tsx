import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  Clock3,
  FlaskConical,
  ListFilter,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { endpointId, request } from '../lib/api'
import { dateTime, kindLabel, timeOnly } from '../lib/format'
import { navigate, useMutation, useResource, useRoute } from '../lib/hooks'
import type { Items, Run, Task, TaskKind } from '../types'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorNotice,
  Icon,
  Loading,
  RunBadge,
  SectionHeading,
} from '../components/ui'
import { TaskEditor } from '../components/TaskEditor'
import { TaskSummary } from '../components/TaskSummary'
import { RunConfirmation } from '../components/RunConfirmation'
import { EventSimulator } from '../components/EventSimulator'

export function TaskToggle({ task, onUpdated }: { task: Task; onUpdated: () => void }) {
  const mutation = useMutation()
  const [conflict, setConflict] = useState(false)
  return (
    <div className="task-toggle-wrap">
      <button
        type="button"
        role="switch"
        aria-checked={task.enabled}
        aria-label={`${task.enabled ? '停用' : '启用'}任务 ${task.name}`}
        className="switch-button"
        disabled={mutation.busy || conflict}
        aria-busy={mutation.busy || undefined}
        onClick={() =>
          void mutation.run(
            (signal) =>
              request<Task>(`/tasks/${endpointId(task.id)}`, {
                method: 'PATCH',
                body: { revision: task.revision, enabled: !task.enabled },
                signal,
              }),
            {
              onSuccess: onUpdated,
              onError: (error) => {
                if (error.status === 409) setConflict(true)
              },
            },
          )
        }
      >
        <span className={`switch-track ${task.enabled ? 'is-on' : ''}`} aria-hidden="true">
          <span />
        </span>
        <span className="switch-label">
          {mutation.busy ? '更新中' : task.enabled ? '已启用' : '已停用'}
        </span>
      </button>
      {mutation.error && (
        <div className="toggle-error" role="alert">
          <p>{mutation.error.message}</p>
          <Button
            variant="ghost"
            onClick={() => {
              onUpdated()
              setConflict(false)
              mutation.clearError()
            }}
          >
            {conflict ? '刷新版本' : '关闭提示'}
          </Button>
        </div>
      )}
    </div>
  )
}

export function TasksPage() {
  const resource = useResource<Items<Task>>('/tasks')
  const { accounts, accountsError, accountsLoading, refreshAccounts, settings, notify } =
    useWorkbench()
  const route = useRoute()
  const selectedId = route.params.get('task')
  const [editing, setEditing] = useState<Task | 'new'>()
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState('all')
  const [status, setStatus] = useState('all')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  useEffect(() => {
    if (route.params.get('new') === '1') {
      setEditing('new')
      navigate('tasks')
    }
  }, [route.params.toString()])
  const tasks = resource.data?.items ?? []
  const filtered = tasks.filter(
    (task) =>
      (kind === 'all' || task.kind === kind) &&
      (status === 'all' || task.enabled === (status === 'enabled')) &&
      `${task.name} ${task.target} ${accounts.find((account) => account.id === task.account_id)?.name || ''}`
        .toLocaleLowerCase()
        .includes(search.trim().toLocaleLowerCase()),
  )
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const currentPage = Math.min(page, totalPages)
  const visible = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)
  const selected = tasks.find((task) => task.id === selectedId)
  const clearFilters = () => {
    setSearch('')
    setKind('all')
    setStatus('all')
    setPage(1)
  }
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">TASKS</p>
          <h1>任务中心</h1>
          <p>把重复的事交给流程，把注意力留给重要的事。</p>
        </div>
        <Button variant="primary" icon={Plus} onClick={() => setEditing('new')}>
          新建任务
        </Button>
      </div>
      <ErrorNotice error={resource.error} retry={resource.refresh} />
      <ErrorNotice error={accountsError} retry={refreshAccounts} />
      <div className={`task-workspace ${selectedId ? 'has-detail' : ''}`}>
        <section className="task-list-panel panel" aria-label="任务列表">
          <div className="task-toolbar">
            <div className="search-input">
              <Icon icon={Search} />
              <label className="sr-only" htmlFor="task-search">
                搜索任务
              </label>
              <input
                id="task-search"
                type="search"
                value={search}
                placeholder="搜索任务、目标或账号…"
                onChange={(event) => {
                  setSearch(event.target.value)
                  setPage(1)
                }}
              />
            </div>
            <div className="filter-row">
              <Icon icon={ListFilter} size={16} />
              <label className="sr-only" htmlFor="task-kind-filter">
                任务类型筛选
              </label>
              <select
                id="task-kind-filter"
                value={kind}
                onChange={(event) => {
                  setKind(event.target.value)
                  setPage(1)
                }}
              >
                <option value="all">全部类型</option>
                {Object.entries(kindLabel).map(([value, text]) => (
                  <option key={value} value={value}>
                    {text}
                  </option>
                ))}
              </select>
              <label className="sr-only" htmlFor="task-status-filter">
                任务状态筛选
              </label>
              <select
                id="task-status-filter"
                value={status}
                onChange={(event) => {
                  setStatus(event.target.value)
                  setPage(1)
                }}
              >
                <option value="all">全部状态</option>
                <option value="enabled">已启用</option>
                <option value="disabled">已停用</option>
              </select>
              <span className="list-count">{filtered.length} 项任务</span>
            </div>
          </div>
          {!resource.data && resource.loading ? (
            <Loading slow={resource.slow} label="正在读取任务" />
          ) : !resource.data && resource.error ? (
            <Empty title="暂时无法读取任务">请检查服务连接后重试。</Empty>
          ) : !filtered.length ? (
            <Empty
              icon={ClipboardList}
              title={tasks.length ? '没有找到匹配的任务' : '从第一项任务开始'}
              action={
                tasks.length ? (
                  <Button onClick={clearFilters}>清除筛选</Button>
                ) : (
                  <Button variant="primary" icon={Plus} onClick={() => setEditing('new')}>
                    创建第一项任务
                  </Button>
                )
              }
            >
              {tasks.length
                ? '试试其他关键词，或调整类型与状态。'
                : '定时签到、消息监听和自动回复，都可以在这里有序安排。'}
            </Empty>
          ) : (
            <>
              <div className="task-list-header">
                <span>任务 / 执行账号</span>
                <span>计划 / 最近执行</span>
                <span>运行状态</span>
              </div>
              <div className="task-rows">
                {visible.map((task) => {
                  const account = accounts.find((item) => item.id === task.account_id)
                  return (
                    <div
                      key={task.id}
                      className={`task-row ${task.id === selectedId ? 'is-selected' : ''}`}
                      data-testid="task-row"
                    >
                      <button
                        type="button"
                        className="task-open"
                        aria-label={`查看任务 ${task.name}`}
                        aria-current={task.id === selectedId ? 'true' : undefined}
                        onClick={() => navigate('tasks', { task: task.id })}
                      >
                        <span className={`kind-icon kind-${task.kind}`}>
                          <Icon
                            icon={
                              task.kind === 'sign'
                                ? Clock3
                                : task.kind === 'monitor'
                                  ? Search
                                  : ClipboardList
                            }
                          />
                        </span>
                        <span className="task-row-main">
                          <strong>{task.name}</strong>
                          <span className="task-row-meta">
                            <span>{kindLabel[task.kind as TaskKind]}</span>
                            <span className="meta-dot">·</span>
                            <span>{account?.name || '账号不可用'}</span>
                          </span>
                          <span className="task-target mono">{task.target}</span>
                        </span>
                      </button>
                      <div className="task-row-schedule">
                        <strong>
                          {task.schedule
                            ? task.schedule.time
                            : task.kind === 'sign'
                              ? '手动执行'
                              : '事件触发'}
                        </strong>
                        <small>
                          {task.schedule?.timezone ||
                            (task.last_run ? dateTime(task.last_run.created_at) : '还没有执行记录')}
                        </small>
                        {task.last_run && <RunBadge status={task.last_run.status} />}
                      </div>
                      <TaskToggle task={task} onUpdated={resource.refresh} />
                    </div>
                  )
                })}
              </div>
              <div className="pagination">
                <div>
                  <span>共 {filtered.length} 项</span>
                  <label className="sr-only" htmlFor="task-page-size">
                    每页任务数
                  </label>
                  <select
                    id="task-page-size"
                    value={pageSize}
                    onChange={(event) => {
                      setPageSize(Number(event.target.value))
                      setPage(1)
                    }}
                  >
                    {[20, 25, 50].map((size) => (
                      <option key={size} value={size}>
                        {size} 项 / 页
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <Button
                    variant="ghost"
                    className="icon-button"
                    icon={ChevronLeft}
                    aria-label="上一页任务"
                    disabled={currentPage <= 1}
                    onClick={() => setPage(currentPage - 1)}
                  />
                  <span aria-live="polite">
                    {currentPage} / {totalPages}
                  </span>
                  <Button
                    variant="ghost"
                    className="icon-button"
                    icon={ChevronRight}
                    aria-label="下一页任务"
                    disabled={currentPage >= totalPages}
                    onClick={() => setPage(currentPage + 1)}
                  />
                </div>
              </div>
            </>
          )}
        </section>
        {selectedId &&
          (selected ? (
            <TaskDetail
              key={selected.id}
              task={selected}
              onUpdated={resource.refresh}
              onEdit={() => setEditing(selected)}
            />
          ) : (
            <aside className="task-detail panel">
              <div className="detail-topline">
                <Button variant="ghost" icon={ArrowLeft} onClick={() => navigate('tasks')}>
                  返回任务列表
                </Button>
              </div>
              {resource.loading ? (
                <Loading />
              ) : (
                <Empty
                  title="这项任务已不存在"
                  action={<Button onClick={() => navigate('tasks')}>返回任务列表</Button>}
                >
                  任务可能已被删除，请选择其他任务。
                </Empty>
              )}
            </aside>
          ))}
      </div>
      {editing && (
        <TaskEditor
          task={editing === 'new' ? undefined : editing}
          accounts={accounts}
          timezone={settings?.timezone || 'Asia/Shanghai'}
          onClose={() => setEditing(undefined)}
          onSaved={(task) => {
            setEditing(undefined)
            resource.refresh()
            notify('任务配置已保存')
            navigate('tasks', { task: task.id })
          }}
        />
      )}
      {accountsLoading && !accounts.length && (
        <p className="visually-muted" role="status">
          正在读取可用账号…
        </p>
      )}
    </>
  )
}

function TaskDetail({
  task,
  onUpdated,
  onEdit,
}: {
  task: Task
  onUpdated: () => void
  onEdit: () => void
}) {
  const { accounts, notify, session } = useWorkbench()
  const account = accounts.find((item) => item.id === task.account_id)
  const runs = useResource<Items<Run>>(`/runs?task_id=${endpointId(task.id)}&limit=5`)
  const [confirmRun, setConfirmRun] = useState(false)
  const [simulate, setSimulate] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const remove = useMutation()
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus({ preventScroll: true })
  }, [])
  const runnable = task.enabled && !!account?.enabled && account.status === 'online'
  return (
    <aside className="task-detail panel" aria-labelledby="task-detail-title">
      <div className="detail-topline">
        <span>任务详情</span>
        <Button
          variant="ghost"
          className="icon-button"
          icon={X}
          aria-label="关闭任务详情"
          onClick={() => navigate('tasks')}
        />
      </div>
      <div className="detail-content">
        <div className="detail-heading">
          <div className="inline-actions">
            <Badge tone="blue">{kindLabel[task.kind]}</Badge>
            <Badge>版本 {task.revision}</Badge>
          </div>
          <h2 id="task-detail-title" tabIndex={-1} ref={heading}>
            {task.name}
          </h2>
          <p className="mono">{task.target}</p>
        </div>
        <div className="detail-actions">
          <Button icon={Pencil} onClick={onEdit}>
            编辑配置
          </Button>
          {task.kind === 'sign' ? (
            <Button
              variant="primary"
              icon={Play}
              disabled={!runnable}
              onClick={() => setConfirmRun(true)}
            >
              执行一次
            </Button>
          ) : (
            <Button variant="primary" icon={FlaskConical} onClick={() => setSimulate(true)}>
              匹配试算
            </Button>
          )}
        </div>
        {task.kind === 'sign' && !runnable && (
          <p className="field-hint">启用任务，并让执行账号在线后即可手动执行。</p>
        )}
        {task.kind !== 'sign' && (
          <p className="field-hint">
            此任务由消息事件触发。{session.mode === 'demo' ? '可在匹配试算中投递虚拟消息。' : ''}
          </p>
        )}
        <div className="detail-section">
          <TaskSummary task={task} accounts={accounts} />
        </div>
        <div className="detail-section">
          <SectionHeading
            title="最近执行"
            action={
              <a className="text-link" href={`#/runs?task_id=${endpointId(task.id)}`}>
                全部记录
              </a>
            }
          />
          <ErrorNotice error={runs.error} retry={runs.refresh} />
          {runs.data?.items.length ? (
            <div className="mini-runs">
              {runs.data.items.map((run) => (
                <button
                  className="mini-run"
                  type="button"
                  key={run.id}
                  onClick={() => navigate('runs', { run: run.id })}
                >
                  <span>
                    <strong>{timeOnly(run.created_at)}</strong>
                    <small>
                      {dateTime(run.created_at, {
                        month: '2-digit',
                        day: '2-digit',
                        hour: undefined,
                        minute: undefined,
                      })}
                    </small>
                  </span>
                  <RunBadge status={run.status} />
                  <Icon icon={ChevronRight} size={16} />
                </button>
              ))}
            </div>
          ) : runs.loading ? (
            <p className="field-hint">正在读取执行记录…</p>
          ) : (
            <p className="field-hint">还没有执行记录，执行后会在这里留下轨迹。</p>
          )}
        </div>
        <div className="detail-section detail-metadata">
          <p>
            <span>配置更新</span>
            <time>{dateTime(task.updated_at)}</time>
          </p>
          <p>
            <span>下次计划</span>
            <time>{task.next_run_at ? dateTime(task.next_run_at) : '暂无计划'}</time>
          </p>
          <div className="detail-bottom-actions">
            <TaskToggle task={task} onUpdated={onUpdated} />
            <Button
              variant="ghost"
              className="danger-text"
              icon={Trash2}
              onClick={() => setDeleting(true)}
            >
              删除任务
            </Button>
          </div>
        </div>
      </div>
      {confirmRun && (
        <RunConfirmation
          task={task}
          onClose={() => setConfirmRun(false)}
          onRefresh={onUpdated}
          onRun={(run) => {
            setConfirmRun(false)
            onUpdated()
            runs.refresh()
            notify('已收到执行记录，可查看逐步动作')
            navigate('runs', { run: run.id })
          }}
        />
      )}
      {simulate && (
        <EventSimulator
          task={task}
          onClose={() => setSimulate(false)}
          onEvent={() => {
            runs.refresh()
            onUpdated()
          }}
        />
      )}
      {deleting && (
        <Dialog
          title="删除这项任务？"
          onClose={() => setDeleting(false)}
          closeDisabled={remove.busy}
        >
          <div className="dialog-body">
            <p>将删除「{task.name}」的任务配置。已有执行记录与撤回义务会保留。</p>
            <ErrorNotice error={remove.error}>
              {remove.error?.status === 409 && (
                <Button
                  icon={RefreshCw}
                  onClick={() => {
                    onUpdated()
                    remove.clearError()
                  }}
                >
                  刷新任务版本
                </Button>
              )}
            </ErrorNotice>
          </div>
          <div className="dialog-footer">
            <Button onClick={() => setDeleting(false)} disabled={remove.busy}>
              保留任务
            </Button>
            <Button
              variant="danger"
              icon={Trash2}
              busy={remove.busy}
              onClick={() =>
                void remove.run(
                  (signal) =>
                    request(`/tasks/${endpointId(task.id)}`, {
                      method: 'DELETE',
                      body: { revision: task.revision },
                      signal,
                    }),
                  {
                    onSuccess: () => {
                      setDeleting(false)
                      onUpdated()
                      notify('任务已删除')
                      navigate('tasks')
                    },
                  },
                )
              }
            >
              确认删除
            </Button>
          </div>
        </Dialog>
      )}
    </aside>
  )
}
