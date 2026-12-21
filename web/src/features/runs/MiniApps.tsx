import { useEffect, useState } from 'react'
import { ArrowUpRight, ExternalLink, Ticket } from 'lucide-react'
import { Button, ErrorNotice, Icon, Notice } from '../../components/ui'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { dateTime } from '../../lib/format'
import { navigate, useMutation, useResource } from '../../lib/hooks'
import type { AppPrompt, Items } from '../../types'
import './mini-apps.css'

export function PendingApps() {
  const { data, refresh } =
    useResource<Items<Pick<AppPrompt, 'task_name' | 'run_id'>>>('/runs/pending-apps')
  useEffect(() => {
    window.addEventListener('mini-app-changed', refresh)
    return () => window.removeEventListener('mini-app-changed', refresh)
  }, [refresh])
  if (!data?.items.length) return null
  return (
    <aside className="pending-apps" aria-label="待确认的小程序">
      <div role="status">
        <Icon icon={Ticket} />有 {data.items.length} 个抽奖小程序等待确认
      </div>
      {data.items.map((item) => (
        <button
          key={item.run_id}
          type="button"
          onClick={() => navigate('runs', { run: item.run_id })}
        >
          <strong>{item.task_name}</strong>
          <span>
            查看入口 <Icon icon={ArrowUpRight} size={16} />
          </span>
        </button>
      ))}
    </aside>
  )
}

export function MiniAppPrompt({
  prompt,
  onChange,
  onOpening,
}: {
  prompt: AppPrompt
  onChange: () => void
  onOpening: (busy: boolean) => void
}) {
  const demo = useWorkbench().session.mode === 'demo'
  const mutation = useMutation()
  const [warning, setWarning] = useState('')
  function confirm() {
    if (mutation.busy) return
    if (demo) {
      void mutation.run(
        (signal) =>
          request(`/runs/${endpointId(prompt.run_id)}/open-app`, {
            method: 'POST',
            body: { request_id: prompt.request_id },
            signal,
          }),
        {
          onSuccess: () => {
            onChange()
            window.dispatchEvent(new Event('mini-app-changed'))
          },
        },
      )
      return
    }
    const tab = window.open('about:blank', '_blank')
    if (!tab) {
      setWarning('浏览器阻止了新窗口。请允许工作台打开新标签页后再试。')
      return
    }
    tab.opener = null
    tab.document.title = '正在核对活动入口'
    tab.document.body.textContent = '正在向 Telegram 核对活动入口…'
    onOpening(true)
    setWarning('')
    void mutation.run(
      async (signal) => {
        try {
          const response = await request<{ url: string }>(
            `/runs/${endpointId(prompt.run_id)}/open-app`,
            {
              method: 'POST',
              body: { request_id: prompt.request_id },
              signal,
            },
          )
          const link = new URL(response.url)
          if (
            link.protocol !== 'https:' ||
            link.origin !== prompt.origin ||
            link.username ||
            link.password ||
            (prompt.telegram && link.hostname !== 't.me')
          ) {
            throw new Error('小程序地址与确认内容不符，请在 Telegram 内核对。')
          }
          if (tab.closed) throw new Error('新窗口已关闭，请到 Telegram 核对参与结果。')
          tab.location.replace(link.href)
        } catch (error) {
          tab.close()
          throw error
        } finally {
          onOpening(false)
          window.dispatchEvent(new Event('mini-app-changed'))
        }
      },
      { onSuccess: onChange },
    )
  }
  return (
    <section className="app-confirm">
      <h3>
        <Icon icon={Ticket} />
        确认打开抽奖小程序
      </h3>
      <p>
        机器人 {prompt.username ? '@' + prompt.username : prompt.bot} · {prompt.origin}
      </p>
      <p>
        {demo
          ? '仅模拟打开，不访问外部站点。'
          : prompt.telegram
            ? '将通过 Telegram 打开，请确认当前客户端选中了本次执行账号。'
            : '将为本次执行账号申请小程序页面，打开时会向该应用提供 Telegram 登录信息。'}
        {!demo && '打开后可能自动参与抽奖。'}入口有效至{' '}
        {dateTime(prompt.expires_at, { second: '2-digit' })}。
      </p>
      <ErrorNotice error={mutation.error} />
      {warning && <Notice tone="warning">{warning}</Notice>}
      <Button
        variant="primary"
        icon={ExternalLink}
        busy={mutation.busy || prompt.opening}
        onClick={confirm}
      >
        确认打开小程序
      </Button>
    </section>
  )
}
