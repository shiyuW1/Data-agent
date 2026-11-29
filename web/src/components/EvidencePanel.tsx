import { useState } from 'react'
import { api } from '../api'
import type { EvidenceDetail, EvidenceMeta } from '../types'

const TOOL_LABELS: Record<string, string> = {
  query_data: '数据查询',
  compare_periods: '周期比较',
  decompose_ratio: '比率贡献分解',
  summary: '汇总统计',
  render_chart: '图表渲染',
}

// 单个证据的折叠面板：展开时才拉取数据表与 SQL。
export default function EvidencePanel({
  meta,
  runId,
  sid,
}: {
  meta: EvidenceMeta
  runId: string
  sid: string
}) {
  const [detail, setDetail] = useState<EvidenceDetail | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function load() {
    if (detail) return
    try {
      setDetail(await api.evidence(runId, meta.id, sid))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const rows = detail ? detail.rows.slice(0, 100) : []
  return (
    <details
      className="evidence"
      onToggle={(event) => {
        if (event.currentTarget.open) void load()
      }}
    >
      <summary>
        {meta.id} · {TOOL_LABELS[meta.tool] ?? meta.tool}（{meta.row_count ?? 0} 行）
      </summary>
      {error && <p className="error">{error}</p>}
      {detail && (
        <div className="evidence-body">
          {detail.sql && <pre className="sql">{detail.sql}</pre>}
          {detail.columns.length > 0 && (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    {detail.columns.map((c) => (
                      <th key={c}>
                        {c}
                        {detail.units[c] ? `（${detail.units[c]}）` : ''}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, i) => (
                    <tr key={i}>
                      {detail.columns.map((c) => (
                        <td key={c}>{String(row[c] ?? '')}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {detail.rows.length > 100 && (
            <p className="muted">仅展示前 100 行；完整数据请下载证据 JSON。</p>
          )}
          <a href={api.evidenceUrl(runId, meta.id, sid)}>下载证据 JSON</a>
        </div>
      )}
    </details>
  )
}