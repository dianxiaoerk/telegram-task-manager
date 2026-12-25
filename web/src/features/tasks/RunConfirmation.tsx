import { useEffect, useState } from 'react'
import { Play, RefreshCw } from 'lucide-react'
import { useWorkbench } from '../../context'
import { endpointId, request } from '../../lib/api'
import { dateTime } from '../../lib/format'
import { useMutation } from '../../lib/hooks'
import type { Run, RunPreview, Task } from '../../types'
import { Button, Dialog, ErrorNotice, Loading, Notice } from '../../components/ui'
import { TaskSummary } from './TaskSummary'
export function RunConfirmation({
  task,
  onClose,
  onRun,
  onRefresh,
}: {
  task: Task
  onClose: () => void
  onRun: (run: Run) => void
  onRefresh: () => void
}) {
  const { accounts, session } = useWorkbench()
  const [preview, setPreview] = useState<RunPreview>()
  const [clock, setClock] = useState(Date.now())
  const [uncertain, setUncertain] = useState(false)
  const [waveIndex, setWaveIndex] = useState<number>(0)
  const load = useMutation()
  const execute = useMutation()
  const getPreview = () => {
    setPreview(undefined)
    setUncertain(false)
    execute.clearError()
    void load.run(
      (signal) =>
        request<RunPreview>(`/tasks/${endpointId(task.id)}/preview`, {
          method: 'POST',
          body: { revision: task.revision },
          signal,
        }),
      {
        onSuccess: (data) => {
          setPreview(data)
          setWaveIndex(data.default_wave_index ?? 0)
        },
        onError: (error) => {
          if (error.status === 409 || error.status === 404) onRefresh()
        },
      },
    )
  }
  useEffect(() => {
    getPreview()
  }, [])
  useEffect(() => {
    if (!preview) return
    const tick = () => {
      if (document.visibilityState !== 'hidden') setClock(Date.now())
    }
    tick()
    const timer = setInterval(tick, 1000)
    document.addEventListener('visibilitychange', tick)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', tick)
    }
  }, [preview])
  const expired =
    !!preview &&
    (!Number.isFinite(Date.parse(preview.expires_at)) || Date.parse(preview.expires_at) <= clock)
  const run = () => {
    if (!preview || expired || execute.busy) return
    void execute.run(
      (signal) =>
        request<{ run: Run }>(`/tasks/${endpointId(preview.task.id)}/run`, {
          method: 'POST',
          body: {
            revision: preview.task.revision,
            token: preview.token,
            ...(preview.waves ? { wave_index: waveIndex } : {}),
          },
          signal,
        }),
      {
        onSuccess: (data) => onRun(data.run),
        onError: (error) => {
          if (error.status === 409 || error.status === 404) {
            setPreview(undefined)
            onRefresh()
          }
          if (error.status === 0) setUncertain(true)
        },
      },
    )
  }
  return (
    <Dialog
      title="确认本次执行"
      eyebrow={session.mode === 'demo' ? '演示环境 · 虚拟执行' : '执行预览'}
      onClose={onClose}
      closeDisabled={execute.busy}
    >
      <div className="dialog-body">
        <ErrorNotice error={load.error} retry={getPreview} />
        <ErrorNotice error={execute.error} />
        {load.busy && <Loading label="正在生成本次执行预览" />}
        {preview && (
          <>
            <TaskSummary task={preview.task} accounts={accounts} />
            {preview.warnings.length > 0 && (
              <Notice tone="warning">
                <strong>执行前请确认</strong>
                <ul>
                  {preview.warnings.map((warning, index) => (
                    <li key={index}>{warning}</li>
                  ))}
                </ul>
              </Notice>
            )}
            {preview.waves && preview.waves.length > 1 && (
              <fieldset className="wave-select" aria-label="选择执行时段">
                <legend>选择本次手动执行的时段</legend>
                {preview.waves.map((wave) => (
                  <label key={wave.index} className="wave-option">
                    <input
                      type="radio"
                      name="manual-wave"
                      checked={waveIndex === wave.index}
                      onChange={() => setWaveIndex(wave.index)}
                    />
                    <span className="wave-option-body">
                      <strong>
                        {wave.time}
                        {wave.jitter_seconds > 0 ? `（定时随机 0–${wave.jitter_seconds} 秒）` : ''}
                      </strong>
                      <small>{wave.summary}</small>
                    </span>
                    <span className={`wave-state ${wave.reserved_today ? 'is-used' : ''}`}>
                      {wave.reserved_today ? '今日已预留' : '今日未预留'}
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            <Notice>
              “已提交”表示接口已返回，业务结果仍需服务确认。
              {preview.waves
                ? '多时段任务按所选时段单独执行；所选时段当日与定时共用一次预留，其余时段不受影响。'
                : preview.task.schedule
                  ? '每日计划的手动与定时执行共用当日一次预留。'
                  : '没有每日计划，每次新确认都可以发起一次执行。'}
            </Notice>
            <p className="field-hint">
              确认有效期至 {dateTime(preview.expires_at)}。
              {expired ? '当前确认已过期，请重新预览。' : '此确认仅对应上方版本的配置。'}
            </p>
          </>
        )}
        {uncertain && (
          <Notice tone="warning">
            结果尚未确认。可以先关闭窗口查看运行记录；再次确认会使用同一
            token，服务会返回同一次执行。
          </Notice>
        )}
      </div>
      <div className="dialog-footer">
        <Button onClick={onClose} disabled={execute.busy}>
          返回
        </Button>
        {expired || !preview ? (
          <Button variant="primary" icon={RefreshCw} busy={load.busy} onClick={getPreview}>
            重新生成预览
          </Button>
        ) : (
          <Button variant="primary" icon={Play} busy={execute.busy} onClick={run}>
            {uncertain ? '查询并确认同次执行' : '确认执行'}
          </Button>
        )}
      </div>
    </Dialog>
  )
}
