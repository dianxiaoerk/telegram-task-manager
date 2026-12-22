import { useState } from 'react'
import { FileText, Image } from 'lucide-react'
import { Badge, Button, ErrorNotice, SectionHeading } from '../../components/ui'
import { ApiError, request } from '../../lib/api'
import { useMutation } from '../../lib/hooks'
import type { Mode, Settings } from '../../types'
import './packet-flow.css'

type TestKind = 'text' | 'vision'
type TestResult = { ok: boolean; elapsed_ms: number }

function ServiceTests({ vision }: { vision: boolean }) {
  const test = useMutation()
  const [kind, setKind] = useState<TestKind>()
  const [elapsed, setElapsed] = useState<number>()

  function run(kind: TestKind) {
    if (test.busy || (kind === 'vision' && !vision)) return
    setKind(kind)
    setElapsed(undefined)
    void test.run(
      async (signal) => {
        const result = await request<TestResult>('/ai/test', {
          method: 'POST',
          body: { kind },
          signal,
        })
        if (
          typeof result?.ok !== 'boolean' ||
          !Number.isFinite(result.elapsed_ms) ||
          result.elapsed_ms < 0
        )
          throw new ApiError('未收到有效的测试结果，请检查服务状态。')
        if (!result.ok)
          throw new ApiError(
            `${kind === 'vision' ? '图片' : '文字'}测试未通过，耗时 ${result.elapsed_ms} 毫秒。`,
          )
        return result.elapsed_ms
      },
      { onSuccess: setElapsed },
    )
  }

  return (
    <div className="ai-service-tests">
      <p id="ai-test-cost">测试只发送合成题，会消耗服务额度。</p>
      <div className="inline-actions">
        <Button
          icon={FileText}
          aria-describedby="ai-test-cost"
          disabled={test.busy}
          busy={test.busy && kind === 'text'}
          onClick={() => run('text')}
        >
          测试文字
        </Button>
        {vision && (
          <Button
            icon={Image}
            aria-describedby="ai-test-cost"
            disabled={test.busy}
            busy={test.busy && kind === 'vision'}
            onClick={() => run('vision')}
          >
            测试图片
          </Button>
        )}
      </div>
      <ErrorNotice error={test.error} />
      {elapsed !== undefined && (
        <p className="ai-test-result" role="status">
          {kind === 'vision' ? '图片' : '文字'}测试通过，耗时 {elapsed} 毫秒。
        </p>
      )}
    </div>
  )
}

export function AISettings({
  settings,
  sessionMode,
  stale,
}: {
  settings: Settings
  sessionMode: Mode
  stale?: boolean
}) {
  const { ai } = settings
  const live = sessionMode === 'live' && settings.mode === 'live'
  const configured = settings.capabilities.ai && ai?.configured
  const enabled = live && !stale && configured && !!ai.host.trim()
  const vision = enabled && ai.vision

  return (
    <section className="panel settings-panel ai-settings" aria-label="AI 答题">
      <SectionHeading
        title="AI 答题"
        action={
          <Badge tone={enabled ? 'green' : 'neutral'} dot>
            {stale ? '配置待确认' : configured ? '已配置' : '未配置'}
          </Badge>
        }
      >
        仅通过服务器的受限配置接入。
      </SectionHeading>
      <div className="ai-settings-body">
        <dl className="ai-settings-facts">
          <div>
            <dt>模型</dt>
            <dd>{ai?.model || '—'}</dd>
          </div>
          <div>
            <dt>服务域名</dt>
            <dd>{ai?.host || '—'}</dd>
          </div>
          <div>
            <dt>请求超时</dt>
            <dd>{ai ? `${ai.timeout} 秒` : '—'}</dd>
          </div>
          <div>
            <dt>答题能力</dt>
            <dd className="inline-actions">
              <Badge tone={enabled ? 'green' : 'neutral'}>
                文字{enabled ? '已启用' : '未启用'}
              </Badge>
              <Badge tone={vision ? 'green' : 'neutral'}>图片{vision ? '已启用' : '未启用'}</Badge>
            </dd>
          </div>
        </dl>
        <div className="ai-settings-guide">
          <p>
            任务默认使用本地算术。在「机器人答题」或「自动识别」中选用 AI
            后，只有指定机器人私聊中的普通选择题才可能发给该服务。算术优先在本地计算，验证码和人机验证仍需手动处理。
          </p>
          {!live ? (
            <p>演示环境不会调用第三方服务，也不提供在线测试。</p>
          ) : enabled ? (
            <ServiceTests
              key={`${ai.host}/${ai.model}/${ai.timeout}/${ai.vision}`}
              vision={ai.vision}
            />
          ) : (
            <p>
              {stale
                ? '请重新读取配置后再测试。'
                : configured
                  ? '缺少服务域名，暂时无法测试。'
                  : '服务器尚未配置 AI 答题，配置后可在这里测试。'}
            </p>
          )}
        </div>
      </div>
    </section>
  )
}
