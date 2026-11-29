import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { api } from '../api'
import type { RunResult } from '../types'
import EvidencePanel from './EvidencePanel'

const CLAIM_LABELS: Record<string, string> = {
  observation: '观察',
  numerical_contribution: '数值贡献',
  hypothesis: '假设',
}

// 终态运行的结果展示：结论摘要 → 图表 → 报告 → 折叠的证据/SQL/统计 → 下载。
export default function ResultView({ result, sid }: { result: RunResult; sid: string }) {
  const [report, setReport] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    if (result.report_available) {
      api
        .reportText(result.run_id, sid)
        .then((text) => {
          if (!cancelled) setReport(text)
        })
        .catch(() => {
          /* 报告缺失时保留其余结果展示 */
        })
    }
    return () => {
      cancelled = true
    }
  }, [result.run_id, result.report_available, sid])

  const charts = result.evidence.filter((e) => e.artifact?.type === 'html' && e.artifact.exists)
  return (
    <div className="result">
      {result.findings.length > 0 && (
        <ul className="findings">
          {result.findings.map((f, i) => (
            <li key={i}>
              <span className="badge">{CLAIM_LABELS[f.claim_type] ?? f.claim_type}</span>
              {f.claim}
              {(f.limitations ?? []).map((l, j) => (
                <div key={j} className="limitation">
                  限制：{l}
                </div>
              ))}
            </li>
          ))}
        </ul>
      )}
      {result.unresolved.length > 0 && (
        <div className="unresolved">
          <strong>限制与未解决问题</strong>
          <ul>
            {result.unresolved.map((u, i) => (
              <li key={i}>{u}</li>
            ))}
          </ul>
        </div>
      )}
      {charts.map((c) => (
        <iframe
          key={c.id}
          className="chart"
          title={`交互图表 ${c.id}`}
          sandbox="allow-scripts"
          src={api.chartUrl(result.run_id, c.id, sid)}
        />
      ))}
      {report && (
        <details className="report" open>
          <summary>完整报告</summary>
          <div className="markdown">
            {/* 报告内的相对链接指向产物文件，这里渲染为纯文本，避免 SPA 内失效跳转；下载走下方按钮。 */}
            <ReactMarkdown components={{ a: ({ children }) => <span>{children}</span> }}>
              {report}
            </ReactMarkdown>
          </div>
        </details>
      )}
      <details className="evidence-list">
        <summary>证据数据与 SQL（{result.evidence.length}）</summary>
        {result.evidence.map((e) => (
          <EvidencePanel key={e.id} meta={e} runId={result.run_id} sid={sid} />
        ))}
      </details>
      <details className="usage">
        <summary>调用统计</summary>
        <p>
          模型调用 {result.usage.model_calls ?? 0} 次 · 工具调用 {result.usage.tool_calls ?? 0} 次 ·
          耗时 {Math.round(result.usage.elapsed ?? 0)} 秒
        </p>
      </details>
      <div className="downloads">
        <a href={api.reportUrl(result.run_id, sid, true)}>下载 report.md</a>
        <a href={api.resultUrl(result.run_id, sid)}>下载 result.json</a>
      </div>
    </div>
  )
}