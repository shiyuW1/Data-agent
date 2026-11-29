import type { EvidenceDetail, Message, RunResult, Session, Task } from './types'

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init)
  if (!response.ok) {
    let detail = `请求失败（${response.status}）`
    try {
      const body = await response.json()
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      /* 保留默认错误文案 */
    }
    throw new Error(detail)
  }
  return response.json() as Promise<T>
}

function post<T>(url: string, body?: unknown): Promise<T> {
  return request<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

export const api = {
  config: () => request<{ mode: string; owner: string; notice: string }>('/api/config'),
  listSessions: () => request<Session[]>('/api/sessions'),
  createSession: (title = '') => post<Session>('/api/sessions', { title }),
  session: (sid: string) =>
    request<{ session: Session; messages: Message[]; latest_task: Task | null }>(
      `/api/sessions/${sid}`,
    ),
  submit: (sid: string, question: string) =>
    post<{ task_id: string; kind: string; status: string }>(`/api/sessions/${sid}/messages`, {
      question,
    }),
  resume: (sid: string) => post<{ task_id: string }>(`/api/sessions/${sid}/resume`),
  task: (tid: string) => request<Task>(`/api/tasks/${tid}`),
  result: (runId: string, sid: string) =>
    request<RunResult>(`/api/runs/${runId}/result?session_id=${encodeURIComponent(sid)}`),
  evidence: (runId: string, eid: string, sid: string) =>
    request<EvidenceDetail>(
      `/api/runs/${runId}/evidence/${eid}?session_id=${encodeURIComponent(sid)}`,
    ),
  reportText: async (runId: string, sid: string): Promise<string> => {
    const response = await fetch(api.reportUrl(runId, sid))
    if (!response.ok) throw new Error(`报告读取失败（${response.status}）`)
    return response.text()
  },
  reportUrl: (runId: string, sid: string, download = false) =>
    `/api/runs/${runId}/report?session_id=${encodeURIComponent(sid)}${download ? '&download=1' : ''}`,
  resultUrl: (runId: string, sid: string) =>
    `/api/runs/${runId}/result?session_id=${encodeURIComponent(sid)}&download=1`,
  chartUrl: (runId: string, eid: string, sid: string) =>
    `/api/runs/${runId}/charts/${eid}?session_id=${encodeURIComponent(sid)}`,
  evidenceUrl: (runId: string, eid: string, sid: string) =>
    `/api/runs/${runId}/evidence/${eid}?session_id=${encodeURIComponent(sid)}&download=1`,
}