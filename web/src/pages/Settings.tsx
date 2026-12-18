import { Bot, Cable, Database, Globe2, HardDrive, Info, QrCode, ShieldCheck } from 'lucide-react'
import { useWorkbench } from '../context'
import { AISettings } from '../features/tasks/AISettings'
import { timezoneLabel } from '../lib/format'
import { useResource } from '../lib/hooks'
import { Badge, Empty, ErrorNotice, Icon, Loading, Notice, SectionHeading } from '../components/ui'
export function SettingsPage() {
  const { session, settings, settingsError, refreshSettings } = useWorkbench()
  const health = useResource<{ status: string; version: string; mode: string }>('/health')
  const capabilities = [
    {
      key: 'qr_login' as const,
      title: session.mode === 'demo' ? '模拟扫码连接' : '二维码登录',
      icon: QrCode,
      description:
        session.mode === 'demo'
          ? '通过会话独立的扫码流程，模拟连接虚拟账号。'
          : '通过 Telegram 扫码与二步验证完成账号连接。',
    },
    {
      key: 'live_execution' as const,
      title: '真实 Telegram 执行',
      icon: Cable,
      description:
        session.mode === 'demo'
          ? '演示环境使用虚拟客户端，不开放真实账号执行。'
          : '使用已连接的 Telegram 账号执行任务。',
    },
    {
      key: 'bot_management' as const,
      title: 'Bot 管理',
      icon: Bot,
      description: settings?.capabilities.bot_management
        ? '管理员可在 Telegram 私聊管理 Bot 查看任务及运行记录，确认启停和手动签到。'
        : '管理 Bot 当前未连接。',
    },
    {
      key: 'backup' as const,
      title: '备份与恢复',
      icon: HardDrive,
      description: '当前服务尚未提供网页备份与恢复接口。',
    },
  ]
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>工作空间设置</h1>
          <p>查看运行环境、Telegram 连接和 AI 答题配置。</p>
        </div>
        <Badge>只读配置</Badge>
      </div>
      <ErrorNotice error={settingsError} retry={refreshSettings} />
      {!settings ? (
        settingsError ? (
          <Empty title="无法读取工作空间配置">请重试以获取服务端的实际能力。</Empty>
        ) : (
          <Loading />
        )
      ) : (
        <div className="settings-layout">
          <AISettings settings={settings} sessionMode={session.mode} stale={!!settingsError} />
          <section className="panel settings-panel">
            <SectionHeading title="运行环境" children="这些信息来自当前连接的服务。" />
            <dl className="settings-facts">
              <div>
                <dt>
                  <Icon icon={ShieldCheck} />
                  环境模式
                </dt>
                <dd>
                  <Badge tone={settings.mode === 'demo' ? 'amber' : 'blue'}>
                    {settings.mode === 'demo' ? '演示环境 · 虚拟客户端' : '正式环境'}
                  </Badge>
                </dd>
              </div>
              <div>
                <dt>
                  <Icon icon={Globe2} />
                  服务时区
                </dt>
                <dd>{timezoneLabel(settings.timezone)}</dd>
              </div>
              <div>
                <dt>
                  <Icon icon={Database} />
                  数据存储
                </dt>
                <dd>
                  {settings.storage.engine.toUpperCase()}{' '}
                  <span className="visually-muted">· Schema {settings.storage.schema_version}</span>
                </dd>
              </div>
              <div>
                <dt>
                  <Icon icon={Cable} />
                  Telegram 接入配置
                </dt>
                <dd>
                  {settings.telegram_configured ? '服务端已配置' : '服务端未配置'}
                  {settings.mode === 'demo' && <small>演示环境无需真实接入凭据</small>}
                </dd>
              </div>
              <div>
                <dt>
                  <Icon icon={Info} />
                  服务版本
                </dt>
                <dd className="mono">{session.version}</dd>
              </div>
              <div>
                <dt>
                  <Icon icon={ShieldCheck} />
                  服务健康状态
                </dt>
                <dd>
                  {health.error ? (
                    '暂时无法确认'
                  ) : health.data?.status === 'ok' ? (
                    <Badge tone="green" dot>
                      服务正常
                    </Badge>
                  ) : (
                    '正在读取'
                  )}
                </dd>
              </div>
            </dl>
            <ErrorNotice error={health.error} retry={health.refresh} />
            <div className="settings-note">
              配置由服务端管理。当前 API 提供配置读取，不提供在线修改。
            </div>
          </section>
          <div className="settings-capabilities">
            <section className="panel settings-panel">
              <SectionHeading title="当前可用" children="仅列出服务声明已开放的能力。" />
              <div className="capability-list">
                {capabilities
                  .filter((item) => settings.capabilities[item.key])
                  .map((item) => (
                    <div className="capability" key={item.key}>
                      <span className="capability-icon">
                        <Icon icon={item.icon} size={21} />
                      </span>
                      <div>
                        <h3>{item.title}</h3>
                        <p>{item.description}</p>
                      </div>
                      <Badge tone="green">可用</Badge>
                    </div>
                  ))}
              </div>
            </section>
            <section className="panel settings-panel future-panel">
              <SectionHeading title="后续能力" children="当前环境未开放，按服务能力逐步接入。" />
              <div className="capability-list">
                {capabilities
                  .filter((item) => !settings.capabilities[item.key])
                  .map((item) => (
                    <div className="capability" key={item.key}>
                      <span className="capability-icon">
                        <Icon icon={item.icon} size={21} />
                      </span>
                      <div>
                        <h3>{item.title}</h3>
                        <p>{item.description}</p>
                      </div>
                      <Badge>未开放</Badge>
                    </div>
                  ))}
              </div>
            </section>
          </div>
        </div>
      )}
      <div className="settings-footer">
        <Notice>登录使用同源会话，写入操作由 CSRF 令牌保护。账号与密钥配置在服务端管理。</Notice>
      </div>
    </>
  )
}
