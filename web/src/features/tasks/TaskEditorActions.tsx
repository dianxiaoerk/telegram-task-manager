import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Eye, Save } from 'lucide-react'
import { Button } from '../../components/ui'

export function TaskEditorActions({
  reviewing,
  batchOpen,
  busy,
  blocked,
  onBack,
  onSave,
  choosing,
  previous,
  enabled,
  onEnable,
}: {
  reviewing: boolean
  batchOpen: boolean
  busy: boolean
  blocked: boolean
  onBack: () => void
  onSave: () => void
  choosing: boolean
  previous?: () => void
  enabled?: boolean
  onEnable: (enabled: boolean) => void
}) {
  const lastTap = useRef<{ x: number; y: number; time: number } | null>(null)
  const feedbackTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const [tapSuppressed, setTapSuppressed] = useState(false)
  useEffect(() => () => clearTimeout(feedbackTimer.current), [])
  return (
    <div className="dialog-footer task-editor-footer">
      <Button
        variant="ghost"
        icon={reviewing ? ArrowLeft : undefined}
        onClick={onBack}
        disabled={busy}
      >
        {reviewing ? '返回编辑' : '取消'}
      </Button>
      {previous && !batchOpen && (
        <Button icon={ArrowLeft} disabled={busy} onClick={previous}>
          上一步
        </Button>
      )}
      {reviewing && enabled !== undefined && (
        <label className="save-enabled">
          <input
            type="checkbox"
            checked={enabled}
            disabled={busy}
            onChange={(event) => onEnable(event.target.checked)}
          />
          保存后启用
        </label>
      )}
      {batchOpen ? (
        <span role="status" className="batch-hint">
          请先应用或取消批量设置
        </span>
      ) : reviewing ? (
        <Button
          key="save"
          variant="primary"
          icon={Save}
          busy={busy}
          disabled={blocked}
          onClick={(event) => {
            const tap = lastTap.current
            // Keyboard and assistive activation have zero detail and need no delay.
            if (
              event.detail > 0 &&
              tap &&
              event.timeStamp - tap.time < 500 &&
              Math.hypot(event.clientX - tap.x, event.clientY - tap.y) < 32
            ) {
              setTapSuppressed(true)
              if (!feedbackTimer.current) {
                const remaining = Math.max(0, 500 - (event.timeStamp - tap.time))
                feedbackTimer.current = setTimeout(() => {
                  feedbackTimer.current = undefined
                  setTapSuppressed(false)
                }, remaining)
              }
              return
            }
            clearTimeout(feedbackTimer.current)
            feedbackTimer.current = undefined
            setTapSuppressed(false)
            onSave()
          }}
        >
          {enabled === undefined ? '确认保存' : enabled ? '保存并启用' : '保存为停用'}
        </Button>
      ) : choosing ? (
        <Button type="submit" variant="primary" icon={ArrowRight} disabled={blocked}>
          下一步
        </Button>
      ) : (
        <Button
          key="preview"
          type="submit"
          variant="primary"
          icon={Eye}
          disabled={blocked}
          onPointerDown={(event) => {
            lastTap.current =
              event.pointerType === 'touch'
                ? { x: event.clientX, y: event.clientY, time: event.timeStamp }
                : null
          }}
        >
          预览任务摘要
        </Button>
      )}
      {reviewing && tapSuppressed && (
        <p className="touch-guard-message" role="status">
          连续点按已忽略。请稍候片刻再确认，或使用键盘激活。
        </p>
      )}
    </div>
  )
}
