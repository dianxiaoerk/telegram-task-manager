import { useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Copy,
  FlaskConical,
  Pencil,
  Play,
  Plus,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { endpointId, isRevisionConflict, request } from '../lib/api'
import { activityLabel, dateTime, kindLabel, timeOnly, timezoneLabel } from '../lib/format'
import { scheduleTimesLabel, waveTimesFromSteps } from '../lib/signTiming'
import { clickDelayLabel } from '../lib/clickDelay'
import { navigate, navigateTo, useMutation, useResource, useRoute } from '../lib/hooks'
import type { Items, Run, Task } from '../types'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorNotice,
  Icon,
  Loading,
  RouteLink,
  RunBadge,
  SectionHeading,
  TaskKindIcon,
} from '../components/ui'
import { TaskDeleteConfirmation } from '../features/tasks/TaskDeleteConfirmation'
import { TaskEditor } from '../features/tasks/TaskEditor'
import {
  AccountPrompt,
  CustomTaskButton,
  FirstTaskHelp,
  TaskPresets,
} from '../features/tasks/TaskPresets'
import { activityOf, presetNames, taskKindLabel, type Preset } from '../features/tasks/presets'
import { newIdentifier } from '../lib/identifiers'
import { TaskSummary } from '../features/tasks/TaskSummary'
import { RunConfirmation } from '../features/tasks/RunConfirmation'
import { EventSimulator } from '../features/tasks/EventSimulator'

export function TaskToggle({ task, onUpdated }: { task: Task; onUpdated: () => void }) {
  const mutation = useMutation()
  const conflict = isRevisionConflict(mutation.error)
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
            { onSuccess: onUpdated },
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
              if (conflict) onUpdated()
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
  const {
    accounts,
    accountsError,
    accountsLoading,
    refreshAccounts,
    settings,
    notify,
    selectedAccountId = '',
    setSelectedAccountId,
  } = useWorkbench()
  const route = useRoute()
  const selectedId = route.params.get('task')
  const [editing, setEditing] = useState<{
    key: string
    task?: Task
    preset?: Preset
    duplicateFrom?: Task
  }>()
  const [picker, setPicker] = useState(false)
  const [quickRunTask, setQuickRunTask] = useState<Task>()

  function openEditor(preset?: Preset, task?: Task, duplicateFrom?: Task) {
    setPicker(false)
    setEditing({ key: newIdentifier(), task, preset, duplicateFrom })
  }

  const [search, setSearch] = useState('')
  const [kind, setKind] = useState('all')
  const [status, setStatus] = useState('all')
  const [localAccount, setLocalAccount] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)

  const effectiveAccount = selectedAccountId || localAccount

  useEffect(() => {
    if (route.params.get('new') === '1') {
      const selectedPreset = presetNames.find((name) => route.params.get('preset') === name)
      if (selectedPreset) openEditor(selectedPreset)
      else setPicker(true)
      navigateTo('/tasks', { replace: true })
    }
  }, [route.params.toString()])

  const tasks = resource.data?.items ?? []
  const firstTask = !!resource.data && !tasks.length && !selectedId
  const online = accounts.some((account) => account.enabled && account.status === 'online')
  const filtered = tasks.filter(
    (task) =>
      (!effectiveAccount || task.account_id === effectiveAccount) &&
      (kind === 'all' || task.kind === kind || activityOf(task) === kind) &&
      (status === 'all' || task.enabled === (status === 'enabled')) &&
      `${task.name} ${task.target} ${accounts.find((account) => account.id === task.account_id)?.name || ''}`
        .toLocaleLowerCase()
        .includes(search.trim().toLocaleLowerCase()),
  )
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const currentPage = Math.min(page, totalPages)
  const visible = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)
  const selected = tasks.find((task) => task.id === selectedId)

  const hasFilters = Boolean(search || kind !== 'all' || status !== 'all' || effectiveAccount)
  const clearFilters = () => {
    setSearch('')
    setKind('all')
    setStatus('all')
    setLocalAccount('')
    if (selectedAccountId) setSelectedAccountId?.('')
    setPage(1)
  }

  return (
    <>
      <div className="page-heading task-heading">
        <div>
          <h1>任务中心</h1>
          {resource.data && (
            <p>
              {firstTask
                ? '选择一个预设，跟着指引创建你的第一个任务。'
                : `共 ${tasks.length} 个任务，${tasks.filter((task) => task.enabled).length} 个已启用`}
            </p>
          )}
        </div>
        <Button variant="primary" icon={Plus} onClick={() => setPicker(true)}>
          新建任务
        </Button>
      </div>
      <ErrorNotice error={resource.error} retry={resource.refresh} />
      <ErrorNotice error={accountsError} retry={refreshAccounts} />
      {!online && !accountsLoading && !accountsError && !selectedId && <AccountPrompt />}
      {firstTask ? (
        <div className="first-task">
          <TaskPresets onChoose={openEditor} />
          <CustomTaskButton onClick={() => openEditor()} />
          <FirstTaskHelp />
        </div>
      ) : (
        <div className="task-workspace">
          <section className="task-list-panel panel" aria-label="任务列表">
            <div className="task-toolbar">
              <div className="search-input">
                <Icon icon={Search} size={16} />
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
                {accounts.length > 0 && !selectedAccountId && (
                  <>
                    <label className="sr-only" htmlFor="task-account-filter">
                      执行账号筛选
                    </label>
                    <select
                      id="task-account-filter"
                      value={localAccount}
                      onChange={(event) => {
                        setLocalAccount(event.target.value)
                        setPage(1)
                      }}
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
                  <option value="red_packet">{activityLabel.red_packet}</option>
                  <option value="giveaway">{activityLabel.giveaway}</option>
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
                {hasFilters && (
                  <Button variant="ghost" onClick={clearFilters}>
                    清除筛选
                  </Button>
                )}
              </div>
            </div>
            {!resource.data && resource.loading ? (
              <Loading slow={resource.slow} label="正在读取任务" />
            ) : !resource.data && resource.error ? (
              <Empty title="暂时无法读取任务">请检查服务连接后重试。</Empty>
            ) : !filtered.length ? (
              <Empty
                title={tasks.length ? '没有找到匹配的任务' : '暂无任务'}
                action={
                  hasFilters ? (
                    <Button variant="secondary" onClick={clearFilters}>
                      重置筛选
                    </Button>
                  ) : undefined
                }
              >
                {tasks.length
                  ? '试试其他关键词，或清除筛选条件。'
                  : '点击右上角「新建任务」开始配置。'}
              </Empty>
            ) : (
              <>
                <div className="task-list-header">
                  <span>任务名称</span>
                  <span>账号与目标</span>
                  <span>触发方式</span>
                  <span>最近执行</span>
                  <span>状态与操作</span>
                </div>
                <div className="task-rows">
                  {visible.map((task) => {
                    const account = accounts.find((item) => item.id === task.account_id)
                    const activity = activityOf(task)
                    const step = task.steps[0]
                    const delay =
                      task.kind === 'monitor' && task.steps.length === 1 && step?.type === 'click'
                        ? clickDelayLabel(step.delay_seconds, step.delay_max_seconds)
                        : undefined
                    const runnable =
                      task.kind === 'sign' &&
                      task.enabled &&
                      !!account?.enabled &&
                      account.status === 'online'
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
                          <TaskKindIcon kind={task.kind} activity={activity} />
                          <span className="task-row-main">
                            <strong>{task.name}</strong>
                            <span className="task-row-meta">
                              {taskKindLabel(task)}
                              <span className="compact-schedule">
                                {' '}
                                ·{' '}
                                {task.schedule
                                  ? task.steps.some((s) => s.type === 'send' && s.at !== undefined)
                                    ? waveTimesFromSteps(
                                        task.schedule.time,
                                        task.steps.map((s) => ({
                                          type: s.type,
                                          at: s.type === 'send' ? s.at : undefined,
                                        })),
                                      ).join('、')
                                    : task.schedule.time
                                  : task.kind === 'sign'
                                    ? '手动执行'
                                    : delay || '事件触发'}
                              </span>
                            </span>
                          </span>
                          <span className="task-account">
                            <span>{account?.name || '账号不可用'}</span>
                            <span className="task-target mono">{task.target}</span>
                          </span>
                          <span className="task-row-schedule">
                            <strong>
                              {task.schedule
                                ? scheduleTimesLabel(task.schedule, task.steps)
                                : task.kind === 'sign'
                                  ? '手动执行'
                                  : '消息触发'}
                            </strong>
                            {task.schedule && (
                              <small>{timezoneLabel(task.schedule.timezone)}</small>
                            )}
                            {delay && <small>{delay}</small>}
                          </span>
                          <span className="task-last-run">
                            {task.last_run ? (
                              <>
                                <RunBadge status={task.last_run.status} />
                                <small>{dateTime(task.last_run.created_at)}</small>
                              </>
                            ) : (
                              <span className="visually-muted">暂无记录</span>
                            )}
                          </span>
                        </button>
                        <div className="task-row-controls">
                          <div className="row-quick-actions">
                            {task.kind === 'sign' && (
                              <Button
                                variant="ghost"
                                className="icon-button row-action-btn"
                                icon={Play}
                                aria-label={`快捷执行 ${task.name}`}
                                title={runnable ? '执行一次' : '需启用任务且账号在线'}
                                disabled={!runnable}
                                onClick={() => setQuickRunTask(task)}
                              />
                            )}
                            <Button
                              variant="ghost"
                              className="icon-button row-action-btn"
                              icon={Copy}
                              aria-label={`复制任务 ${task.name}`}
                              title="复制任务"
                              onClick={() => openEditor(undefined, undefined, task)}
                            />
                          </div>
                          <TaskToggle task={task} onUpdated={resource.refresh} />
                        </div>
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

          {selectedId && (
            <>
              <div
                className="drawer-backdrop"
                aria-hidden="true"
                onClick={() => navigate('tasks')}
              />
              {selected ? (
                <TaskDetail
                  key={selected.id}
                  task={selected}
                  onUpdated={resource.refresh}
                  onEdit={() => openEditor(undefined, selected)}
                  onDuplicate={() => openEditor(undefined, undefined, selected)}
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
              )}
            </>
          )}
        </div>
      )}
      {picker && (
        <Dialog title="新建任务" onClose={() => setPicker(false)}>
          <div className="dialog-body preset-picker">
            <TaskPresets compact onChoose={openEditor} />
            <CustomTaskButton onClick={() => openEditor()} />
          </div>
          <div className="dialog-footer">
            <Button variant="ghost" onClick={() => setPicker(false)}>
              取消
            </Button>
          </div>
        </Dialog>
      )}
      {editing && (
        <TaskEditor
          key={editing.key}
          task={editing.task}
          preset={editing.preset}
          duplicateFrom={editing.duplicateFrom}
          tasks={tasks}
          accounts={accounts}
          timezone={settings?.timezone || 'Asia/Shanghai'}
          onClose={() => setEditing(undefined)}
          onSaved={(task) => {
            setEditing(undefined)
            resource.refresh()
            clearFilters()
            notify(task.enabled ? '任务已保存并启用' : '任务已保存，可在详情中启用')
            navigate('tasks', { task: task.id })
          }}
        />
      )}
      {quickRunTask && (
        <RunConfirmation
          task={quickRunTask}
          onClose={() => setQuickRunTask(undefined)}
          onRefresh={resource.refresh}
          onRun={(run) => {
            setQuickRunTask(undefined)
            resource.refresh()
            notify('已收到执行记录，可查看逐步动作')
            navigate('runs', { run: run.id })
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
  onDuplicate,
}: {
  task: Task
  onUpdated: () => void
  onEdit: () => void
  onDuplicate: () => void
}) {
  const { accounts, notify, session } = useWorkbench()
  const account = accounts.find((item) => item.id === task.account_id)
  const runs = useResource<Items<Run>>(`/runs?task_id=${endpointId(task.id)}&limit=5`)
  const [confirmRun, setConfirmRun] = useState(false)
  const [simulate, setSimulate] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    heading.current?.focus({ preventScroll: true })
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !confirmRun && !simulate && !deleting) {
        if (!document.querySelector('dialog[open]')) {
          navigate('tasks')
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [confirmRun, simulate, deleting])

  const runnable = task.enabled && !!account?.enabled && account.status === 'online'
  return (
    <aside className="task-detail panel" aria-labelledby="task-detail-title">
      <div className="detail-topline">
        <div className="inline-actions">
          <Button
            variant="ghost"
            className="detail-back-btn"
            icon={ArrowLeft}
            onClick={() => navigate('tasks')}
          >
            返回列表
          </Button>
          <span className="detail-topline-title">任务详情</span>
        </div>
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
            <Badge tone="blue">{taskKindLabel(task)}</Badge>
            <Badge>版本 {task.revision}</Badge>
          </div>
          <h2 id="task-detail-title" tabIndex={-1} ref={heading}>
            {task.name}
          </h2>
          <p className="mono">{task.target}</p>
        </div>
        <div className="detail-state">
          <span>运行状态</span>
          <TaskToggle task={task} onUpdated={onUpdated} />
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
            {task.enabled
              ? '收到匹配的新消息或编辑时自动执行。'
              : '先试算消息规则，再打开上方开关开始监听。'}
            {session.mode === 'demo' && '可在匹配试算中投递虚拟消息。'}
          </p>
        )}
        <div className="detail-section">
          <TaskSummary task={task} accounts={accounts} />
        </div>
        <div className="detail-section">
          <SectionHeading
            title="最近执行"
            action={
              <RouteLink className="text-link" href={`/runs?task_id=${endpointId(task.id)}`}>
                全部记录
              </RouteLink>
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
            <time className="tabular">{dateTime(task.updated_at)}</time>
          </p>
          <p>
            <span>下次计划</span>
            <time className="tabular">
              {task.next_run_at ? dateTime(task.next_run_at) : '暂无计划'}
            </time>
          </p>
          <div className="detail-bottom-actions">
            <Button variant="ghost" icon={Copy} onClick={onDuplicate}>
              复制任务
            </Button>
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
        <TaskDeleteConfirmation
          task={task}
          onClose={() => setDeleting(false)}
          onRefresh={onUpdated}
          onDeleted={() => {
            setDeleting(false)
            onUpdated()
            notify('任务已删除')
            navigate('tasks')
          }}
        />
      )}
    </aside>
  )
}
