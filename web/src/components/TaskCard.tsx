import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { RunResult, SseStatus, StageEvent, Task } from '../types'
import { ACTIVE_STATUSES, STATUS_LABELS } from '../types'
import ResultView from './ResultView'

const STAGE_LABELS: Record<string, string> = {
  task_resolved: '任务解析完成',
  entity_normalized: '实体名称归一化',
  unsupported_request: '目录不支持所请求指标',
  action_interrupted: '行动中断（保守停止）',
}

// 阶段文案来自真实落盘事件，不做定时假进度。
function stageText(event: StageEvent): string {
  const p = event.payload
  switch (event.kind) {
    case 'analyst_decision': {
      const kind = String(p.kind ?? '')
      if (kind === 'request_action') return '分析者委派子任务'
      if (kind === 'propose_finish') return '分析者提出结论'
      if (kind === 'request_user') return '分析者请求澄清'
      if (kind === 'insufficient_evidence') return '分析者判断证据不足'
      return '分析者决策'
    }
    case 'executor_call':
      return `执行者调用 ${String(p.name ?? '工具')}`
    case 'evidence_registered':
      return `登记证据 ${String(p.id ?? '')}（${String(p.tool ?? '')}）`
    case 'evidence_read':
      return `读取证据 ${String(p.evidence_id ?? '')}`
    case 'subtask_method_review':
      return `子任务方法审查：${String(p.verdict ?? '')}`
    case 'finished':
      return `运行结束：${String(p.status ?? '')}`
    default:
      return STAGE_LABELS[event.kind] ?? event.kind
  }
}

const RESULT_STATUSES = ['completed', 'partial', 'failed', 'unsupported']

export default function TaskCard({
  taskId,
  sid,
  onStatusChange,
}: {
  taskId: string
  sid: string
  onStatusChange: () => void
}) {
  const [task, setTask] = useState<Task | null>(null)
  const [stages, setStages] = useState<StageEvent[]>([])
  const [result, setResult] = useState<RunResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const statusRef = useRef<string | null>(null)

  const loadResult = useCallback(
    async (t: Task) => {
      if (t.run_id && RESULT_STATUSES.includes(t.status)) {
        try {
          setResult(await api.result(t.run_id, sid))
        } catch {
          /* 中断等场景结果可能不存在 */
        }
      }
    },
    [sid],
  )

  useEffect(() => {
    let cancelled = false
    let source: EventSource | null = null

    async function start() {
      try {
        const t = await api.task(taskId)
        if (cancelled) return
        setTask(t)
        statusRef.current = t.status
        await loadResult(t)
        if (!ACTIVE_STATUSES.includes(t.status)) return
        // 活跃任务才订阅 SSE；刷新后无 Last-Event-ID 时服务端从水位线回放真实阶段。
        source = new EventSource(`/api/tasks/${taskId}/events`)
        source.addEventListener('status', (e) => {
          const data = JSON.parse((e as MessageEvent).data) as SseStatus
          if (cancelled) return
          setTask((prev) =>
            prev
              ? {
                  ...prev,
                  status: data.status,
                  run_id: data.run_id ?? prev.run_id,
                  clarification: data.clarification,
                  error: data.error,
                }
              : prev,
          )
          if (statusRef.current !== data.status) {
            statusRef.current = data.status
            onStatusChange()
            if (!ACTIVE_STATUSES.includes(data.status)) {
              source?.close()
              void api.task(taskId).then((latest) => {
                if (cancelled) return
                setTask(latest)
                void loadResult(latest)
              })
            }
          }
        })
        source.addEventListener('stage', (e) => {
          const me = e as MessageEvent
          const data = JSON.parse(me.data) as { kind: string; payload: Record<string, unknown> }
          if (cancelled) return
          setStages((prev) => [
            ...prev,
            { id: Number(me.lastEventId || prev.length + 1), kind: data.kind, payload: data.payload },
          ])
        })
        source.addEventListener('end', () => {
          source?.close()
        })
        // 断线时 EventSource 自动携带 Last-Event-ID 重连；重连只补读事件，不会重新执行任务。
      } catch (e) {
        if (!cancelled) setError((e as Error).message)
      }
    }

    void start()
    return () => {
      cancelled = true
      source?.close()
    }
  }, [taskId, sid, loadResult, onStatusChange])

  async function resumeInterrupted() {
    try {
      await api.resume(sid)
      onStatusChange()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (!task) {
    return (
      <div className="task-card">
        <span className="muted">任务加载中…</span>
        {error && <span className="error">{error}</span>}
      </div>
    )
  }
  const active = ACTIVE_STATUSES.includes(task.status)
  return (
    <div className={`task-card status-${task.status}`}>
      <div className="task-head">
        <span className={`status-chip status-${task.status}`}>{STATUS_LABELS[task.status]}</span>
        {task.kind === 'resume' && <span className="muted">恢复任务</span>}
        {active && <span className="spinner" aria-label="运行中" />}
        {error && <span className="error">{error}</span>}
      </div>
      {task.status === 'awaiting_user' && task.clarification && (
        <div className="clarification">
          <strong>需要补充：</strong>
          {task.clarification}
          <p className="muted">直接在下方输入框补充信息并发送，即可继续本次分析。</p>
        </div>
      )}
      {task.status === 'interrupted' && (
        <div className="interrupted">
          <p>{task.error ?? '任务因服务重启中断；不会自动重跑。'}</p>
          <button type="button" onClick={() => void resumeInterrupted()}>
            恢复中断任务
          </button>
        </div>
      )}
      {task.status === 'failed' && task.error && <p className="error">{task.error}</p>}
      {stages.length > 0 && (
        <details className="stages" open={active}>
          <summary>运行进度（{stages.length}）</summary>
          <ol>
            {stages.map((s) => (
              <li key={s.id}>{stageText(s)}</li>
            ))}
          </ol>
        </details>
      )}
      {result && <ResultView result={result} sid={sid} />}
    </div>
  )
}