import { useEffect, useRef, useState } from 'react'
import { Check, LoaderCircle, QrCode, RefreshCw, ShieldCheck } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { dateTime } from '../../lib/format'
import { useMutation, useResource } from '../../lib/hooks'
import type { QrChallenge } from '../../types'
import { Badge, Button, Dialog, ErrorNotice, Field, Icon, Notice } from '../../components/ui'

export function QrLogin({ onClose }: { onClose: () => void }) {
  const { session, refreshAccounts, notify } = useWorkbench()
  const demo = session.mode === 'demo'
  const [challenge, setChallenge] = useState<QrChallenge>()
  const [password, setPassword] = useState('')
  const [qrData, setQrData] = useState<string>()
  const [qrError, setQrError] = useState('')
  const [generation, setGeneration] = useState(0)
  const create = useMutation()
  const cancel = useMutation()
  const verify = useMutation()
  const active = challenge?.status === 'waiting' || challenge?.status === 'password'
  const polled = useResource<QrChallenge>(
    challenge && active ? `/accounts/qr/${endpointId(challenge.id)}` : null,
  )
  const announced = useRef('')
  const start = () => {
    setChallenge(undefined)
    setQrData(undefined)
    setQrError('')
    setPassword('')
    void create.run((signal) => request<QrChallenge>('/accounts/qr', { method: 'POST', signal }), {
      onSuccess: setChallenge,
    })
  }
  useEffect(() => {
    start()
  }, [])
  useEffect(() => {
    const data = polled.data
    if (!data || data.id !== challenge?.id) return
    setChallenge(data)
    if (data.status === 'connected' && announced.current !== data.id) {
      announced.current = data.id
      refreshAccounts()
      notify(demo ? '虚拟扫码账号已连接' : '账号已连接')
    }
  }, [polled.data])
  useEffect(() => {
    setQrData(undefined)
    setQrError('')
    if (demo || !challenge?.url || challenge.status !== 'waiting') return
    let current = true
    const url = challenge.url
    void import('qrcode')
      .then((module) =>
        module.toDataURL(url, {
          width: 240,
          margin: 2,
          errorCorrectionLevel: 'M',
          color: { dark: '#18202e', light: '#ffffff' },
        }),
      )
      .then((data) => {
        if (current) setQrData(data)
      })
      .catch(() => {
        if (current) setQrError('二维码生成失败，请重试。')
      })
    return () => {
      current = false
    }
  }, [demo, challenge?.url, challenge?.status, generation])
  const close = () => {
    if (create.busy || cancel.busy || verify.busy) return
    if (challenge && active)
      void cancel.run(
        (signal) =>
          request(`/accounts/qr/${endpointId(challenge.id)}`, { method: 'DELETE', signal }),
        { onSuccess: onClose },
      )
    else onClose()
  }
  const restart = () => {
    if (challenge && active)
      void cancel.run(
        (signal) =>
          request(`/accounts/qr/${endpointId(challenge.id)}`, { method: 'DELETE', signal }),
        { onSuccess: start },
      )
    else start()
  }
  return (
    <Dialog
      title={demo ? '模拟扫码连接' : '连接 Telegram 账号'}
      eyebrow={demo ? '演示环境 · 模拟登录' : '安全连接'}
      onClose={close}
      closeDisabled={create.busy || cancel.busy || verify.busy}
    >
      <div className="dialog-body">
        <ErrorNotice error={create.error} retry={start} />
        <ErrorNotice error={polled.error} retry={polled.refresh} />
        <ErrorNotice error={cancel.error} />
        <ErrorNotice error={verify.error} />
        {demo && (
          <Notice>
            这是演示登录，不生成真实二维码，也不需要打开
            Telegram。服务会在数秒后模拟完成虚拟账号连接。
          </Notice>
        )}
        {create.busy && (
          <div className="qr-stage" role="status">
            <Icon icon={LoaderCircle} className="spin" size={30} />
            <h3>正在创建连接请求</h3>
            <p>请稍候，当前请求仅属于你的浏览器会话。</p>
          </div>
        )}
        {challenge?.status === 'waiting' && (
          <div className="qr-stage">
            {demo ? (
              <>
                <span className="qr-simulation">
                  <Icon icon={ShieldCheck} size={38} />
                </span>
                <Badge tone="blue" dot>
                  正在模拟连接
                </Badge>
                <h3>让连接，在这里发生</h3>
                <p>无需扫码。正在等待演示客户端返回连接状态。</p>
              </>
            ) : (
              <>
                {qrData ? (
                  <img
                    className="qr-image"
                    src={qrData}
                    width={240}
                    height={240}
                    alt="使用 Telegram 扫描以授权当前账号的登录二维码"
                  />
                ) : qrError ? (
                  <div role="alert">
                    <p>{qrError}</p>
                    <Button icon={RefreshCw} onClick={() => setGeneration((value) => value + 1)}>
                      重试生成二维码
                    </Button>
                  </div>
                ) : (
                  <Icon icon={LoaderCircle} className="spin" size={30} />
                )}
                <h3>用手机上的 Telegram 扫一扫</h3>
                <p>打开设置 → 设备 → 连接桌面设备。</p>
              </>
            )}
            <small>有效期至 {dateTime(challenge.expires_at)}</small>
          </div>
        )}
        {challenge?.status === 'password' && (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (password)
                void verify.run(
                  (signal) =>
                    request<QrChallenge>(`/accounts/qr/${endpointId(challenge.id)}/password`, {
                      method: 'POST',
                      body: { password },
                      signal,
                    }),
                  {
                    onSuccess: (data) => {
                      setPassword('')
                      setChallenge(data)
                      polled.refresh()
                    },
                  },
                )
            }}
          >
            <Notice>
              {challenge.message || '此账号启用了二步验证。请填写 Telegram 二步验证密码。'}
            </Notice>
            <Field label="二步验证密码" htmlFor="qr-password">
              <input
                id="qr-password"
                type="password"
                autoComplete="current-password"
                maxLength={1024}
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                disabled={verify.busy}
              />
            </Field>
            <Button type="submit" variant="primary" busy={verify.busy}>
              验证并连接
            </Button>
          </form>
        )}
        {challenge?.status === 'connected' && (
          <div className="qr-stage" role="status">
            <span className="connection-complete">
              <Icon icon={Check} size={32} />
            </span>
            <Badge tone="green">已连接</Badge>
            <h3>{demo ? '虚拟账号，已准备就绪' : '账号已成功连接'}</h3>
            <p>
              {demo
                ? '模拟登录已完成。现在可以用这个虚拟账号创建与执行演示任务。'
                : '现在可以使用这个账号编排任务。'}
            </p>
          </div>
        )}
        {challenge && ['expired', 'cancelled', 'error'].includes(challenge.status) && (
          <div className="qr-stage">
            <Icon icon={QrCode} size={38} />
            <h3>
              {challenge.status === 'expired'
                ? '连接请求已过期'
                : challenge.status === 'cancelled'
                  ? '本次连接已取消'
                  : '本次连接未完成'}
            </h3>
            <p>{challenge.message || '重新发起连接，以获取新的登录请求。'}</p>
          </div>
        )}
      </div>
      <div className="dialog-footer">
        <Button onClick={close} busy={cancel.busy} disabled={create.busy || verify.busy}>
          {challenge?.status === 'connected' ? '完成' : '取消连接'}
        </Button>
        {challenge && ['expired', 'cancelled', 'error'].includes(challenge.status) && (
          <Button variant="primary" icon={RefreshCw} onClick={restart} busy={create.busy}>
            重新连接
          </Button>
        )}
      </div>
    </Dialog>
  )
}
