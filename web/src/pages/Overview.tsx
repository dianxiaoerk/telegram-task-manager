import {
  Activity,
  ArrowUpRight,
  CalendarClock,
  ChevronRight,
  CircleAlert,
  Clock3,
  Filter,
  Layers3,
  Plus,
  ShieldCheck,
  UsersRound,
} from 'lucide-react'
import { useWorkbench } from '../context'
import { TaskPresets } from '../features/tasks/TaskPresets'
import { dateTime, formatHHMMInZone, kindLabel, timeOnly, timezoneLabel } from '../lib/format'
import { navigate, useResource } from '../lib/hooks'
import type { Overview } from '../types'
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Icon,
  Loading,
  RunBadge,
  SectionHeading,
  TaskKindIcon,
  TextLink,
} from '../components/ui'

export function OverviewPage() {
  const resource = useResource<Overview>('/overview')
  const { session, accounts, selectedAccountId = '', setSelectedAccountId } = useWorkbench()
  const data = resource.data
  const selectedAccount = accounts.find((account) => account.id === selectedAccountId)
  const errorAccounts = accounts.filter((account) => account.enabled && account.status === 'error')
  const recentRuns = data
    ? selectedAccountId
      ? data.recent_runs.filter((run) => run.account_id === selectedAccountId)
      : data.recent_runs
    : []
  const upcoming = data
    ? selectedAccountId
      ? data.upcoming.filter((task) => task.account_id === selectedAccountId)
      : data.upcoming
    : []
  const needsAttention = (data?.stats.attention_runs ?? 0) > 0 || errorAccounts.length > 0

  return (
    <>
      <div className="page-heading">
        <div>
          <h1>工作概览</h1>
          <p>实时掌握账号连接、今日执行与定时签到计划。</p>
        </div>
        <Button variant="primary" icon={Plus} onClick={() => navigate('tasks', { new: '1' })}>
          新建任务
        </Button>
      </div>
      {selectedAccount && setSelectedAccountId && (
        <div className="account-filter-banner">
          <span>
            <Icon icon={Filter} size={15} />
            当前按账号筛选：<strong>{selectedAccount.name}</strong>
            （上方指标为工作空间总览，下方列表已按此账号聚焦）
          </span>
          <Button variant="ghost" className="button-sm" onClick={() => setSelectedAccountId('')}>
            查看全部账号
          </Button>
        </div>
      )}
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
          <section className="kpi-grid" aria-label="工作台统计">
            <button type="button" className="kpi-card" onClick={() => navigate('tasks')}>
              <div className="kpi-top">
                <span>全部任务</span>
                <span className="kpi-icon kpi-icon-blue">
                  <Icon icon={Layers3} size={16} />
                </span>
              </div>
              <strong className="kpi-value">
                {data.stats.total_tasks.toLocaleString('zh-CN')}
              </strong>
              <span className="kpi-detail">{data.stats.enabled_tasks} 项已启用</span>
            </button>
            <button type="button" className="kpi-card" onClick={() => navigate('accounts')}>
              <div className="kpi-top">
                <span>在线账号</span>
                <span className="kpi-icon kpi-icon-green">
                  <Icon icon={UsersRound} size={16} />
                </span>
              </div>
              <strong className="kpi-value">
                {data.stats.online_accounts.toLocaleString('zh-CN')}
              </strong>
              <span className="kpi-detail">
                {data.stats.online_accounts > 0 && <span className="live-dot" aria-hidden="true" />}
                共 {accounts.length} 个账号连接
              </span>
            </button>
            <button type="button" className="kpi-card" onClick={() => navigate('runs')}>
              <div className="kpi-top">
                <span>今日执行</span>
                <span className="kpi-icon kpi-icon-blue">
                  <Icon icon={Activity} size={16} />
                </span>
              </div>
              <strong className="kpi-value">{data.stats.today_runs.toLocaleString('zh-CN')}</strong>
              <span className="kpi-detail">含手动、定时和消息触发</span>
            </button>
            <button
              type="button"
              className={`kpi-card ${data.stats.attention_runs > 0 ? 'kpi-attention' : ''}`}
              onClick={() => navigate('runs', { status: 'attention' })}
            >
              <div className="kpi-top">
                <span>需要关注</span>
                <span className="kpi-icon kpi-icon-amber">
                  <Icon icon={CircleAlert} size={16} />
                </span>
              </div>
              <strong className="kpi-value">
                {data.stats.attention_runs.toLocaleString('zh-CN')}
              </strong>
              <span className={`kpi-detail ${data.stats.attention_runs > 0 ? 'warning-text' : ''}`}>
                {data.stats.attention_runs > 0 ? '点击排查失败或未知结果' : '目前运行平稳'}
              </span>
            </button>
          </section>

          {needsAttention && (
            <section className="attention-card" aria-label="需你处理">
              <div className="attention-card-main">
                <span className="attention-card-icon">
                  <Icon icon={CircleAlert} size={19} />
                </span>
                <div>
                  <strong>需你处理的异常项</strong>
                  <p>
                    {data.stats.attention_runs > 0 &&
                      `${data.stats.attention_runs} 条执行失败或结果未知`}
                    {data.stats.attention_runs > 0 && errorAccounts.length > 0 && '；'}
                    {errorAccounts.length > 0 && `${errorAccounts.length} 个账号连接异常`}。
                  </p>
                </div>
              </div>
              <div className="inline-actions">
                {data.stats.attention_runs > 0 && (
                  <Button
                    variant="secondary"
                    className="button-sm"
                    onClick={() => navigate('runs', { status: 'attention' })}
                  >
                    查看异常记录
                  </Button>
                )}
                {errorAccounts.length > 0 && (
                  <Button
                    variant="secondary"
                    className="button-sm"
                    onClick={() => navigate('accounts')}
                  >
                    检查账号连接
                  </Button>
                )}
              </div>
            </section>
          )}

          {session.mode === 'demo' && (
            <div className="demo-inline">
              <span className="demo-inline-icon">
                <Icon icon={ShieldCheck} size={20} />
              </span>
              <div>
                <strong>当前处于演示工作空间</strong>
                <p>账号、群消息与发送操作由隔离虚拟客户端模拟，不会连接真实 Telegram。</p>
              </div>
              <Badge tone="amber">演示环境</Badge>
            </div>
          )}

          {!data.stats.total_tasks && (
            <section className="overview-start">
              <h2>{data.stats.online_accounts ? '创建第一个任务' : '先连接执行账号'}</h2>
              {data.stats.online_accounts ? (
                <TaskPresets onChoose={(preset) => navigate('tasks', { new: '1', preset })} />
              ) : (
                <TextLink href="/accounts">前往账号管理</TextLink>
              )}
            </section>
          )}

          {(data.stats.total_tasks > 0 || data.recent_runs.length > 0) && (
            <div className="overview-grid">
              <section className="panel activity-panel">
                <SectionHeading
                  title="最近的执行"
                  action={<TextLink href="/runs">全部记录</TextLink>}
                />
                {recentRuns.length ? (
                  <div className="activity-list">
                    {recentRuns.map((run) => (
                      <button
                        type="button"
                        className="activity-row"
                        key={run.id}
                        onClick={() => navigate('runs', { run: run.id })}
                      >
                        <TaskKindIcon kind={run.kind} activity={run.activity} />
                        <span className="activity-main">
                          <strong>{run.current_task_name ?? run.task_name}</strong>
                          <small>
                            {run.account_name} · {dateTime(run.created_at)}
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
                    title={selectedAccount ? '此账号暂时没有近期记录' : '暂时没有运行记录'}
                    action={<TextLink href="/tasks">前往任务中心</TextLink>}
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
                {upcoming.length ? (
                  <div className="upcoming-list">
                    {upcoming.map((task) => (
                      <button
                        type="button"
                        className="upcoming-row"
                        key={task.id}
                        onClick={() => navigate('tasks', { task: task.id })}
                      >
                        <span className="upcoming-time">
                          <strong>
                            {task.schedule
                              ? task.next_run_at
                                ? formatHHMMInZone(task.next_run_at, task.schedule.timezone)
                                : task.schedule.time
                              : timeOnly(task.next_run_at)}
                          </strong>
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
                        <Icon icon={ArrowUpRight} size={16} />
                      </button>
                    ))}
                  </div>
                ) : (
                  <Empty icon={Clock3} title="暂时没有定时计划">
                    签到任务开启每日计划后，这里会显示下次执行时间。
                  </Empty>
                )}
                <div className="panel-bottom-note">
                  <Icon icon={Clock3} size={14} />
                  <span>
                    单时段每日计划的手动与定时执行共享当日一次预留；多时段任务各时段独立预留。
                  </span>
                </div>
              </section>
            </div>
          )}

          <div className="overview-footnote">
            <span>「已提交」表示客户端已响应请求，最终业务结果以目标对话回执为准。</span>
            <span>可在顶栏随时暂停或恢复自动同步</span>
          </div>
        </>
      )}
    </>
  )
}
