import { cloneElement, isValidElement, useEffect, useId, useRef, useState } from 'react'
import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactElement, ReactNode } from 'react'
import {
  AlertCircle,
  ArrowRight,
  CalendarCheck2,
  Check,
  CircleDashed,
  Copy,
  Gift,
  Info,
  LoaderCircle,
  MessagesSquare,
  Radio,
  Ticket,
  X,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { ApiError } from '../lib/api'
import { navigateTo } from '../lib/hooks'
import { runLabel, runTone } from '../lib/format'
import type { ActivityKind, Mode, RunStatus, TaskKind } from '../types'

export function Icon({
  icon: Glyph,
  size = 18,
  className = '',
}: {
  icon: LucideIcon
  size?: number
  className?: string
}) {
  return <Glyph size={size} strokeWidth={1.8} aria-hidden="true" className={className} />
}

export function TaskKindIcon({
  kind,
  activity,
  size = 18,
}: {
  kind: TaskKind
  activity?: ActivityKind
  size?: number
}) {
  const variant = activity ?? kind
  const glyph =
    activity === 'giveaway'
      ? Ticket
      : activity === 'red_packet'
        ? Gift
        : kind === 'sign'
          ? CalendarCheck2
          : kind === 'monitor'
            ? Radio
            : MessagesSquare
  return (
    <span className={`kind-icon kind-${variant}`} aria-hidden="true">
      <Icon icon={glyph} size={size} />
    </span>
  )
}

export function Button({
  children,
  variant = 'secondary',
  busy,
  icon,
  className = '',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger'
  busy?: boolean
  icon?: LucideIcon
}) {
  return (
    <button
      type="button"
      {...props}
      disabled={props.disabled || busy}
      aria-busy={busy || undefined}
      className={`button button-${variant} ${className}`}
    >
      {busy ? <Icon icon={LoaderCircle} className="spin" /> : icon ? <Icon icon={icon} /> : null}
      {children}
    </button>
  )
}

export function CopyButton({ value, label = '复制' }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const timer = setTimeout(() => setCopied(false), 1800)
    return () => clearTimeout(timer)
  }, [copied])
  return (
    <button
      type="button"
      className={`copy-btn ${copied ? 'copied' : ''}`}
      onClick={() => {
        if (navigator.clipboard?.writeText) {
          void navigator.clipboard.writeText(value).then(
            () => setCopied(true),
            () => setCopied(false),
          )
        }
      }}
    >
      <Icon icon={copied ? Check : Copy} size={13} />
      {copied ? '已复制' : label}
    </button>
  )
}

export function Badge({
  children,
  tone = 'neutral',
  dot = false,
  pulse = false,
}: {
  children: ReactNode
  tone?: string
  dot?: boolean
  pulse?: boolean
}) {
  return (
    <span className={`badge badge-${tone} ${pulse ? 'badge-pulse' : ''}`}>
      {dot && <span className="status-dot" aria-hidden="true" />}
      {children}
    </span>
  )
}

export function RunBadge({ status }: { status: RunStatus }) {
  return (
    <Badge tone={runTone[status] || 'neutral'} dot pulse={status === 'running'}>
      {runLabel[status] || status}
    </Badge>
  )
}

export function Environment({ mode }: { mode?: Mode }) {
  return (
    <Badge tone={mode === 'demo' ? 'amber' : 'neutral'} dot>
      {mode === 'demo' ? '演示环境' : mode === 'live' ? '正式环境' : '环境待确认'}
    </Badge>
  )
}

export function ErrorNotice({
  error,
  retry,
  children,
}: {
  error?: ApiError | null
  retry?: () => void
  children?: ReactNode
}) {
  if (!error) return null
  return (
    <div className="notice notice-error" role="alert">
      <Icon icon={AlertCircle} />
      <div>
        <strong>
          {error.status === 404
            ? '未找到记录'
            : error.status === 409
              ? '数据已发生变化'
              : '操作未完成'}
        </strong>
        <p>{error.message}</p>
        {children}
      </div>
      {retry && (
        <Button variant="ghost" onClick={retry}>
          重试
        </Button>
      )}
    </div>
  )
}

export function Notice({
  children,
  tone = 'info',
}: {
  children: ReactNode
  tone?: 'info' | 'warning' | 'success'
}) {
  return (
    <div className={`notice notice-${tone}`}>
      <Icon icon={tone === 'success' ? Check : Info} />
      <div>{children}</div>
    </div>
  )
}

export function Empty({
  icon = CircleDashed,
  title,
  children,
  action,
}: {
  icon?: LucideIcon
  title: string
  children: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="empty-state">
      <span className="empty-icon">
        <Icon icon={icon} size={24} />
      </span>
      <h3>{title}</h3>
      <p>{children}</p>
      {action}
    </div>
  )
}

export function Loading({ slow, label = '正在读取工作台' }: { slow?: boolean; label?: string }) {
  return (
    <div className="loading-state" role="status">
      <div className="skeleton skeleton-title" />
      <div className="skeleton" />
      <div className="skeleton" />
      <div className="skeleton skeleton-short" />
      <p>
        <Icon icon={LoaderCircle} className="spin" />
        {slow ? '连接比平时慢，仍在等待服务响应…' : label}
      </p>
    </div>
  )
}

export function Dialog({
  title,
  eyebrow,
  children,
  onClose,
  wide = false,
  xl = false,
  closeDisabled = false,
  className = '',
}: {
  title: string
  eyebrow?: string
  children: ReactNode
  onClose: () => void
  wide?: boolean
  xl?: boolean
  closeDisabled?: boolean
  className?: string
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  useEffect(() => {
    const dialog = ref.current
    const previous = document.activeElement as HTMLElement | null
    if (dialog && !dialog.open) {
      dialog.showModal()
      const target =
        dialog.querySelector<HTMLElement>('[data-dialog-focus]') ||
        dialog.querySelector<HTMLElement>(
          '[autofocus], input:not([type="hidden"]), textarea, select',
        )
      target?.focus({ preventScroll: true })
      dialog.scrollTop = 0
    }
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      dialog?.close()
      document.body.style.overflow = overflow
      if (previous?.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])
  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      className={`dialog ${xl ? 'dialog-xl' : wide ? 'dialog-wide' : ''} ${className}`}
      onCancel={(event) => {
        event.preventDefault()
        if (!closeDisabled) onClose()
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !closeDisabled) {
          const rect = event.currentTarget.getBoundingClientRect()
          if (
            event.clientX < rect.left ||
            event.clientX > rect.right ||
            event.clientY < rect.top ||
            event.clientY > rect.bottom
          )
            onClose()
        }
      }}
    >
      <div className="dialog-header">
        <div>
          {eyebrow && <p className="eyebrow">{eyebrow}</p>}
          <h2 id={titleId}>{title}</h2>
        </div>
        <Button
          variant="ghost"
          className="icon-button"
          icon={X}
          aria-label="关闭弹窗"
          onClick={onClose}
          disabled={closeDisabled}
        />
      </div>
      {children}
    </dialog>
  )
}

export function SectionHeading({
  title,
  children,
  action,
}: {
  title: string
  children?: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="section-heading">
      <div>
        <h2>{title}</h2>
        {children && <p>{children}</p>}
      </div>
      {action}
    </div>
  )
}

export function RouteLink({ onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) {
  return (
    <a
      {...props}
      onClick={(event) => {
        onClick?.(event)
        const link = event.currentTarget
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.altKey ||
          event.shiftKey ||
          link.target ||
          link.hasAttribute('download') ||
          link.origin !== window.location.origin
        )
          return
        event.preventDefault()
        navigateTo(link.pathname + link.search + link.hash)
      }}
    />
  )
}

export function TextLink({ children, href }: { children: ReactNode; href: string }) {
  return (
    <RouteLink className="text-link" href={href}>
      {children}
      <Icon icon={ArrowRight} size={15} />
    </RouteLink>
  )
}

export function Field({
  label,
  htmlFor,
  hint,
  error,
  children,
}: {
  label: string
  htmlFor: string
  hint?: string
  error?: string
  children: ReactNode
}) {
  return (
    <div className={`field ${error ? 'field-invalid' : ''}`}>
      <label htmlFor={htmlFor}>{label}</label>
      {isValidElement(children)
        ? cloneElement(children as ReactElement<Record<string, unknown>>, {
            id: htmlFor,
            'aria-invalid': error ? true : undefined,
            'aria-describedby':
              [hint && htmlFor + '-hint', error && htmlFor + '-error'].filter(Boolean).join(' ') ||
              undefined,
          })
        : children}
      {hint && (
        <p id={`${htmlFor}-hint`} className="field-hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${htmlFor}-error`} className="field-error" role="alert">
          {error}
        </p>
      )}
    </div>
  )
}
