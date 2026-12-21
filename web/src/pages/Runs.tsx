import { useEffect, useState } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Clock3,
  History,
  MessageSquare,
  MousePointer2,
  RefreshCw,
} from 'lucide-react'
import { RunDetails } from '../features/runs/RunDetails'
import { activityLabel, dateTime, runLabel, triggerLabel } from '../lib/format'
import { navigate, useResource, useRoute } from '../lib/hooks'
import type { Items, Run } from '../types'
import { Button, Empty, ErrorNotice, Icon, Loading, RunBadge } from '../components/ui'

export function RunsPage() {
  const route = useRoute()
  const taskId = route.params.get('task_id') || ''
  const runId = route.params.get('run')
  const [status, setStatus] = useState('')
  const [before, setBefore] = useState('')
  const [history, setHistory] = useState<string[]>([])
  useEffect(() => {
    setBefore('')
    setHistory([])
  }, [taskId, status])
  const query = new URLSearchParams({
    limit: '50',
    ...(taskId ? { task_id: taskId } : {}),
    ...(status ? { status } : {}),
    ...(before ? { before } : {}),
  })
  const resource = useResource<Items<Run>>(`/runs?${query}`)
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>运行记录</h1>
          <p>选择一次执行，查看触发原因和每一步的结果。</p>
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
          <div className="inline-actions">
            <Icon icon={History} />
            <strong>{taskId ? '指定任务的执行记录' : '全部执行记录'}</strong>
            {taskId && (
              <Button variant="ghost" onClick={() => navigate('runs')}>
                清除任务筛选
              </Button>
            )}
          </div>
          <div className="inline-actions">
            <label htmlFor="run-status">执行状态</label>
            <select
              id="run-status"
              value={status}
              onChange={(event) => setStatus(event.target.value)}
            >
              <option value="">全部状态</option>
              {Object.entries(runLabel).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        </div>
        {!resource.data && resource.loading ? (
          <Loading slow={resource.slow} label="正在读取执行轨迹" />
        ) : resource.data?.items.length ? (
          <>
            <div className="run-table-heading">
              <span>任务</span>
              <span>触发 / 时间</span>
              <span>执行结果</span>
              <span />
            </div>
            <div className="run-table">
              {resource.data.items.map((run) => (
                <button
                  type="button"
                  className="run-table-row"
                  key={run.id}
                  aria-label={`查看执行 ${run.current_task_name ?? run.task_name} ${dateTime(run.created_at)}`}
                  onClick={() =>
                    navigate('runs', { ...(taskId ? { task_id: taskId } : {}), run: run.id })
                  }
                >
                  <span className="run-task-cell">
                    <span className={`kind-icon kind-${run.kind}`}>
                      <Icon
                        icon={
                          run.kind === 'sign'
                            ? Clock3
                            : run.kind === 'monitor'
                              ? MousePointer2
                              : MessageSquare
                        }
                      />
                    </span>
                    <span>
                      <strong>{run.current_task_name ?? run.task_name}</strong>
                      <small>
                        {run.activity && `${activityLabel[run.activity]} · `}
                        {run.account_name} · {run.target}
                      </small>
                    </span>
                  </span>
                  <span className="run-trigger-cell">
                    <span>{triggerLabel[run.trigger]}</span>
                    <small>{dateTime(run.created_at)}</small>
                  </span>
                  <RunBadge status={run.status} />
                  <Icon icon={ArrowRight} size={17} />
                </button>
              ))}
            </div>
            <div className="pagination">
              <span>
                当前显示 {resource.data.items.length} 条 · 第 {history.length + 1} 页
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
                  disabled={!resource.data.next_cursor || resource.loading}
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
                : status
                  ? '没有这个状态的执行'
                  : '每一次执行，都会留下轨迹'
            }
          >
            {resource.error
              ? '请检查服务连接并重试。'
              : status
                ? '选择其他状态，或等待任务产生新的执行。'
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
          onClose={() => navigate('runs', taskId ? { task_id: taskId } : undefined)}
          onUpdated={resource.refresh}
        />
      )}
    </>
  )
}
