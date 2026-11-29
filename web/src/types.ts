export interface Session {
  id: string
  owner: string
  title: string
  created_at: string
  latest_status?: TaskStatus | null
}

export interface Message {
  id: number
  session_id: string
  role: 'user' | 'assistant'
  task_id: string | null
  content: string
  created_at: string
}

export type TaskStatus =
  | 'queued'
  | 'running'
  | 'awaiting_user'
  | 'completed'
  | 'partial'
  | 'failed'
  | 'unsupported'
  | 'interrupted'

export interface Task {
  id: string
  session_id: string
  run_id: string | null
  kind: 'start' | 'resume'
  question: string | null
  status: TaskStatus
  clarification: string | null
  error: string | null
  created_at: string
  updated_at: string
}

export interface EvidenceMeta {
  id: string
  tool: string
  columns: string[]
  row_count: number | null
  units: Record<string, string>
  parents: string[]
  artifact?: { type: string; path: string; exists: boolean } | null
  applied_spec?: Record<string, unknown> | null
}

export interface Finding {
  claim: string
  claim_type: string
  evidence_ids: string[]
  limitations?: string[]
}

export interface Usage {
  model_calls?: number
  tool_calls?: number
  elapsed?: number
}

export interface RunResult {
  run_id: string
  status: string
  question: string
  task: {
    objective?: string
    metric_ids?: string[]
    periods?: { column: string; start: string; end: string }[]
    filters?: Record<string, unknown>
    dimensions?: string[]
  }
  findings: Finding[]
  unresolved: string[]
  usage: Usage
  evidence: EvidenceMeta[]
  report_available: boolean
}

export interface EvidenceDetail {
  evidence_id: string
  tool: string
  columns: string[]
  rows: Record<string, unknown>[]
  units: Record<string, string>
  sql?: string | null
  params?: Record<string, unknown> | null
  summary?: Record<string, unknown>
  chart_spec?: Record<string, unknown> | null
  parents: string[]
}

export interface StageEvent {
  id: number
  kind: string
  payload: Record<string, unknown>
}

export interface SseStatus {
  status: TaskStatus
  run_id: string | null
  kind: string
  clarification: string | null
  error: string | null
}

export const ACTIVE_STATUSES: TaskStatus[] = ['queued', 'running']

export const STATUS_LABELS: Record<TaskStatus, string> = {
  queued: '排队中',
  running: '分析中',
  awaiting_user: '等待补充',
  completed: '已完成',
  partial: '部分完成',
  failed: '失败',
  unsupported: '不支持的指标',
  interrupted: '已中断',
}