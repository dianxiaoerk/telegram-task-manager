import {
  Activity,
  ArrowUpRight,
  CalendarClock,
  CheckCheck,
  ChevronRight,
  CircleAlert,
  Clock3,
  Layers3,
  Plus,
  ShieldCheck,
  UsersRound,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { TaskPresets } from '../features/tasks/TaskPresets'
import { dateTime, kindLabel, timeOnly, timezoneLabel } from '../lib/format'
import { navigate, useResource } from '../lib/hooks'
import type { Overview } from '../types'
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Icon,
  Loading,
  Notice,
  RunBadge,
  SectionHeading,
  TextLink,
} from '../components/ui'
export function OverviewPage() {
  const resource = useResource<Overview>('/overview')
  const { session, accounts } = useWorkbench()
  const data = resource.data
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>工作概览</h1>
          <p>查看账号连接、今日执行和接下来的签到计划。</p>
        </div>
        <Button variant="primary" icon={Plus} onClick={() => navigate('tasks', { new: '1' })}>
          新建任务
        </Button>
      </div>
      <ErrorNotice error={resource.error} retry={resource.refresh} />
      {!data ? (
        resource.loading ? (
          <Loading slow={resource.slow} />
        ) : (
          <div className="panel">
            <Empty title="工作台暂时无法连接">确认本地服务已运行，然后重试。</Empty>
          </div>
        )
      ) : (
        <>
          <section className="metrics-strip" aria-label="工作台统计">
            {[
              {
                label: '全部任务',
                value: data.stats.total_tasks,
                icon: Layers3,
                detail: `${data.stats.enabled_tasks} 项已启用`,
                tone: 'blue',
              },
              {
                label: '在线账号',
                value: data.stats.online_accounts,
                icon: UsersRound,
                detail: '可用的执行连接',
                tone: 'green',
              },
              {
                label: '今日执行',
                value: data.stats.today_runs,
                icon: Activity,
                detail: '含手动、定时和消息触发',
                tone: 'blue',
              },
              {
                label: '需要关注',
                value: data.stats.attention_runs,
                icon: CircleAlert,
                detail: '失败或结果不确定',
                tone: 'amber',
              },
            ].map((item) => (
              <div className="metric" key={item.label}>
                <div className="metric-label">
                  <span>{item.label}</span>
                  <Icon icon={item.icon} size={17} />
                </div>
                <strong>{item.value.toLocaleString('zh-CN')}</strong>
                <span
                  className={`metric-detail ${item.tone === 'amber' && item.value > 0 ? 'warning-text' : ''}`}
                >
                  {item.tone === 'green' && item.value > 0 && (
                    <span className="live-dot" aria-hidden="true" />
                  )}
                  {item.detail}
                </span>
              </div>
            ))}
          </section>
          {session.mode === 'demo' && (
            <div className="demo-inline">
              <span className="demo-inline-icon">
                <Icon icon={ShieldCheck} size={22} />
              </span>
              <div>
                <strong>放心探索，这里是演示工作空间</strong>
                <p>账号与消息由虚拟客户端模拟。你可以完整体验任务流程。</p>
              </div>
              <Badge tone="amber">不会连接真实 Telegram</Badge>
            </div>
          )}
          {!data.stats.total_tasks && (
            <section className="overview-start">
              <h2>{data.stats.online_accounts ? '创建第一个任务' : '先连接执行账号'}</h2>
              {data.stats.online_accounts ? (
                <TaskPresets onChoose={(preset) => navigate('tasks', { new: '1', preset })} />
              ) : (
                <TextLink href="#/accounts">前往账号管理</TextLink>
              )}
            </section>
          )}
          {(data.stats.total_tasks > 0 || data.recent_runs.length > 0) && (
            <div className="overview-grid">
              <section className="panel activity-panel">
                <SectionHeading
                  title="最近的执行"
                  action={<TextLink href="#/runs">全部记录</TextLink>}
                />
                {data.recent_runs.length ? (
                  <div className="activity-list">
                    {data.recent_runs.map((run) => (
                      <button
                        type="button"
                        className="activity-row"
                        key={run.id}
                        onClick={() => navigate('runs', { run: run.id })}
                      >
                        <span className="activity-mark">
                          <Icon icon={run.kind === 'sign' ? CheckCheck : Activity} size={18} />
                        </span>
                        <span className="activity-main">
                          <strong>{run.current_task_name ?? run.task_name}</strong>
                          <small>
                            {run.account_name} <span>·</span> {dateTime(run.created_at)}
                          </small>
                        </span>
                        <RunBadge status={run.status} />
                        <Icon icon={ChevronRight} size={16} />
                      </button>
                    ))}
                  </div>
                ) : (
                  <Empty
                    icon={Activity}
                    title="暂时没有运行记录"
                    action={<TextLink href="#/tasks">前往任务中心</TextLink>}
                  >
                    任务开始运行后，最近的执行会出现在这里。
                  </Empty>
                )}
              </section>
              <section className="panel upcoming-panel">
                <SectionHeading
                  title="接下来的计划"
                  children="按任务配置的时区准时触发。"
                  action={<Icon icon={CalendarClock} />}
                />
                {data.upcoming.length ? (
                  <div className="upcoming-list">
                    {data.upcoming.map((task) => (
                      <button
                        type="button"
                        className="upcoming-row"
                        key={task.id}
                        onClick={() => navigate('tasks', { task: task.id })}
                      >
                        <span className="upcoming-time">
                          <strong>{task.schedule?.time || timeOnly(task.next_run_at)}</strong>
                          <span>
                            {task.schedule ? timezoneLabel(task.schedule.timezone) : '本地时间'}
                          </span>
                        </span>
                        <span>
                          <strong>{task.name}</strong>
                          <small>
                            {accounts.find((account) => account.id === task.account_id)?.name ||
                              kindLabel[task.kind]}
                          </small>
                        </span>
                        <Icon icon={ArrowUpRight} size={17} />
                      </button>
                    ))}
                  </div>
                ) : (
                  <Empty icon={Clock3} title="暂时没有定时计划">
                    签到任务开启每日计划后，这里会显示下次执行时间。
                  </Empty>
                )}
                <div className="panel-bottom-note">
                  <Icon icon={Clock3} size={15} />
                  <span>每日计划的手动与定时执行共享当日预留。</span>
                </div>
              </section>
            </div>
          )}
          <div className="overview-footer">
            <Notice>「已提交」表示客户端已响应请求。请在目标对话核对签到或领取结果。</Notice>
            <span className="sync-note">页面可见时，每 4 秒同步</span>
          </div>
        </>
      )}
    </>
  )
}
