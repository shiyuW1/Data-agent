import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import TaskCard from './components/TaskCard'
import type { Message, Session, Task } from './types'
import { ACTIVE_STATUSES, STATUS_LABELS } from './types'

const DEMO_QUESTIONS = ['比较演示周期各渠道净GMV并生成图表', '澄清演示：比较净GMV']
const SESSION_KEY = 'stayinsight.selectedSession'

export default function App() {
  const [sessions, setSessions] = useState<Session[]>([])
  const [activeSid, setActiveSid] = useState<string | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [latestTask, setLatestTask] = useState<Task | null>(null)
  const [mode, setMode] = useState('')
  const [notice, setNotice] = useState('')
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await api.listSessions())
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  const loadSession = useCallback(async (sid: string) => {
    try {
      const data = await api.session(sid)
      setMessages(data.messages)
      setLatestTask(data.latest_task)
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  useEffect(() => {
    void api
      .config()
      .then((c) => {
        setMode(c.mode)
        setNotice(c.notice)
      })
      .catch(() => {})
    void refreshSessions().then(async () => {
      // 刷新/重开后恢复上次选中的会话（仍存在时）。
      const saved = localStorage.getItem(SESSION_KEY)
      if (!saved) return
      try {
        const list = await api.listSessions()
        if (list.some((s) => s.id === saved)) {
          setActiveSid(saved)
          await loadSession(saved)
        } else {
          localStorage.removeItem(SESSION_KEY)
        }
      } catch {
        /* 恢复失败不阻断页面，用户可手动选择会话。 */
      }
    })
  }, [refreshSessions, loadSession])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages.length, latestTask?.status])

  async function selectSession(sid: string) {
    setActiveSid(sid)
    setError(null)
    // 先清空旧会话内容，避免旧任务卡片拿到新 session_id 发请求（跨会话 404 竞态）。
    setMessages([])
    setLatestTask(null)
    localStorage.setItem(SESSION_KEY, sid)
    await loadSession(sid)
  }

  async function createSession() {
    try {
      const session = await api.createSession()
      await refreshSessions()
      await selectSession(session.id)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const active = latestTask !== null && ACTIVE_STATUSES.includes(latestTask.status)

  async function send(text?: string) {
    const q = (text ?? question).trim()
    if (!q || !activeSid || active || busy) return
    setBusy(true)
    setError(null)
    try {
      await api.submit(activeSid, q)
      setQuestion('')
      await loadSession(activeSid)
      await refreshSessions()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  // 任务状态变化时刷新会话与侧栏角标；保持回调稳定，避免 TaskCard 反复重建 SSE。
  const onTaskStatusChange = useCallback(() => {
    if (activeSid) {
      void loadSession(activeSid)
      void refreshSessions()
    }
  }, [activeSid, loadSession, refreshSessions])

  const userMessages = messages.filter((m) => m.role === 'user')
  const userTaskIds = new Set(userMessages.map((m) => m.task_id))

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          <h1>StayInsight</h1>
          <p className="muted">住宿分销数据分析 · 合成数据</p>
        </div>
        <button className="new-session" type="button" onClick={() => void createSession()}>
          ＋ 新建会话
        </button>
        <ul className="session-list">
          {sessions.map((s) => (
            <li key={s.id}>
              <button
                type="button"
                className={s.id === activeSid ? 'active' : ''}
                onClick={() => void selectSession(s.id)}
              >
                <span className="session-title">{s.title}</span>
                {s.latest_status && (
                  <span
                    className={`dot status-${s.latest_status}`}
                    title={STATUS_LABELS[s.latest_status]}
                  />
                )}
              </button>
            </li>
          ))}
        </ul>
        <p className="muted sidebar-note">本地演示版：owner 是命名空间，不是登录认证。</p>
      </aside>
      <main className="chat">
        {notice && <div className="notice">{notice}</div>}
        {error && (
          <div className="error-banner" onClick={() => setError(null)}>
            {error}（点击关闭）
          </div>
        )}
        <div className="messages">
          {!activeSid && <div className="empty">在左侧新建或选择会话，开始提问。</div>}
          {activeSid && userMessages.length === 0 && (
            <div className="empty">
              <p>输入业务问题开始分析；同一会话内可以直接追问。</p>
              {mode === 'offline' && (
                <div className="demo-chips">
                  {DEMO_QUESTIONS.map((q) => (
                    <button key={q} type="button" onClick={() => void send(q)}>
                      {q}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          {userMessages.map((m) => (
            <div key={m.id} className="turn">
              <div className="user-message">{m.content}</div>
              {m.task_id && activeSid && (
                <TaskCard taskId={m.task_id} sid={activeSid} onStatusChange={onTaskStatusChange} />
              )}
            </div>
          ))}
          {/* 中断恢复任务没有新的用户消息，单独渲染其任务卡片。 */}
          {latestTask && activeSid && !userTaskIds.has(latestTask.id) && (
            <TaskCard taskId={latestTask.id} sid={activeSid} onStatusChange={onTaskStatusChange} />
          )}
          <div ref={bottomRef} />
        </div>
        {activeSid && (
          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault()
              void send()
            }}
          >
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder={
                latestTask?.status === 'awaiting_user'
                  ? '请补充澄清信息，发送后继续本次分析…'
                  : '输入业务问题，例如：比较9月各渠道净GMV…'
              }
              rows={2}
              disabled={active || busy}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  void send()
                }
              }}
            />
            <button type="submit" disabled={active || busy || !question.trim()}>
              {active ? '分析中…' : '发送'}
            </button>
          </form>
        )}
      </main>
    </div>
  )
}