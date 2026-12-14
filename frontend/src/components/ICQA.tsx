import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, errorText } from '../lib/api'
import type { DealDetail } from '../types'

/** IC questions & answers (deal lead, 14-Dec-26): paste the questions the IC sent (or attach the emails), the app
 *  answers each one from the data-room files + the web without re-running the memo, checks every quoted source,
 *  and gives the answers on screen and as a PDF / Word document. */

interface Src { id: string; kind: 'excerpt' | 'factsheet' | 'memo' | 'web'; ref?: string; title?: string; quote?: string; file?: string; fid?: number; where?: string; verified?: boolean }
interface Answer {
  n: number; question: string; asked_by?: string; status: 'answered' | 'partial' | 'not_found'; confidence: 'high' | 'medium' | 'low'
  headline: string; answer_html: string; visual_html?: string; gaps?: string; sources: Src[]; unverified?: number
}
interface Run {
  id: number; status: string; stage: string; stage_detail: string; model: string; cost: number; error: string
  created_at: string; finished_at: string | null; by: string; n_questions: number; files: string[]; web: boolean
  counts: { answered: number; partial: number; not_found: number }; checked?: { sources: number; unverified: number } | null
  preview: string[]; memo_version: number | null; log: string[]
}
interface RunFull extends Run { input: string; answers: Answer[] }
interface QAResp { runs: Run[]; files_ready: number; has_memo: boolean; models: string[]; default_model: string }

const STEPS = [['qa_read', 'Reading the questions'], ['qa_search', 'Searching the data room'], ['qa_answer', 'Answering'], ['qa_check', 'Checking every source']] as const
const ST_LABEL = { answered: 'Answered', partial: 'Partly answered', not_found: 'Not in the materials' }
const CF_LABEL = { high: 'High confidence', medium: 'Medium confidence', low: 'Low confidence' }
const fmtDate = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '')
const inline = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/\[(S\d+)\]/g, '<sup class="cite">$1</sup>')

function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a'); a.href = url; a.download = name
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function ICQA({ d, compact = false }: { d: DealDetail; compact?: boolean }) {
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [web, setWeb] = useState(true)
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  const pick = useRef<HTMLInputElement>(null)
  const { data } = useQuery({
    queryKey: ['qa', d.id],
    queryFn: async () => (await api.get<QAResp>(`/deals/${d.id}/qa/`)).data,
    refetchInterval: q => ((q.state.data?.runs ?? []).some(r => r.status === 'queued' || r.status === 'running') ? 4000 : false),
  })
  const runs = data?.runs ?? []
  const active = runs.find(r => r.status === 'queued' || r.status === 'running')
  const shown = open ?? runs.find(r => r.status === 'done')?.id ?? null
  const m = model || data?.default_model || ''
  const est = m.includes('opus') ? '$1–4' : m.includes('haiku') ? '$0.10–0.40' : '$0.30–1.50'

  async function run() {
    setErr(''); setBusy(true)
    try {
      const fd = new FormData()
      fd.append('text', text); fd.append('web', String(web)); fd.append('model', m)
      files.forEach(f => fd.append('files', f))
      const r = await api.post<Run>(`/deals/${d.id}/qa/`, fd, { timeout: 120000 })
      setText(''); setFiles([]); setOpen(null)
      qc.setQueryData<QAResp>(['qa', d.id], old => (old ? { ...old, runs: [r.data, ...old.runs] } : old))
      void qc.invalidateQueries({ queryKey: ['qa', d.id] })
    } catch (e) { setErr(errorText(e)) }
    setBusy(false)
  }

  return (
    <div className={`qa${compact ? ' qa-compact' : ''}`} id="ic-qa">
      <div className="qa-hero">
        <div>
          <div className="kpi-lbl" style={{ color: 'var(--gold)' }}>After the IC reads the memo</div>
          <div className="qa-title">IC questions &amp; answers</div>
          <div className="qa-lead">Paste the questions the IC members sent — whole emails are fine — or attach them. Each one is answered from
            the data-room files{web ? ' and the web' : ''} without re-running the memo, with every source quoted and checked.</div>
        </div>
        <ol className="qa-flow">
          <li><b>1</b><span>Paste or attach the questions</span></li>
          <li><b>2</b><span>The app searches every page of the data room{web ? ' + the web' : ''}</span></li>
          <li><b>3</b><span>Answers with charts, sources and ✓ checks</span></li>
          <li><b>4</b><span>Download as PDF or Word</span></li>
        </ol>
      </div>

      {d.can_edit && (
        <div className="qa-compose">
          <textarea className="qa-text" rows={compact ? 7 : 10} value={text} onChange={e => setText(e.target.value)}
            placeholder={'Paste the questions here, e.g.\n\nFrom: Omar\n1. How has gross retention trended by cohort?\n2. Leverage at close — is it 5.1x or 5.4x?\n\nFrom: Sara\nWhat does the QoE say about one-off costs in FY24?'} />
          <div className="qa-bar">
            <input ref={pick} type="file" multiple hidden accept=".pdf,.docx,.doc,.txt,.eml,.html,.htm,.rtf,.md,.pptx,.xlsx,.csv"
              onChange={e => { setFiles(f => [...f, ...Array.from(e.target.files || [])]); e.target.value = '' }} />
            <button className="btn btn-sm" onClick={() => pick.current?.click()}>＋ Attach emails / documents</button>
            {files.map((f, i) => <span key={i} className="qa-chip">{f.name}<button onClick={() => setFiles(fs => fs.filter((_, j) => j !== i))} aria-label="Remove">✕</button></span>)}
            <div className="grow" />
            <label className="qa-tog"><input type="checkbox" checked={web} onChange={e => setWeb(e.target.checked)} /> Also check the web</label>
            {data && data.models.length > 1 && (
              <select className="sel" value={m} onChange={e => setModel(e.target.value)}>
                {data.models.map(x => <option key={x} value={x}>{x.replace('claude-', '')}</option>)}
              </select>
            )}
            <button className="btn btn-primary" disabled={busy || !!active || (!text.trim() && !files.length) || !d.meta.api_key_set} onClick={run}>
              {busy ? 'Starting…' : active ? 'Answering…' : 'Answer these questions'}
            </button>
          </div>
          <div className="note">Usually 2–6 minutes · about {est} on {m.replace('claude-', '')} · {data?.files_ready ?? 0} data-room file(s) will be searched
            {data && !data.has_memo ? ' · no memo yet — answers come from the files and the web' : ''}</div>
          {err && <div className="err-box" style={{ marginTop: 8 }}>{err}</div>}
        </div>
      )}

      {active && <Progress r={active} />}

      {runs.length > 0 && (
        <div className="qa-runs">
          {runs.map(r => (
            <button key={r.id} className={`qa-run${shown === r.id ? ' on' : ''}`} onClick={() => r.status === 'done' && setOpen(r.id)} disabled={r.status !== 'done'}>
              <span className="qa-run-d">{fmtDate(r.created_at)}</span>
              <span className="qa-run-q">{r.n_questions ? `${r.n_questions} question${r.n_questions > 1 ? 's' : ''}` : 'Questions'}{r.by ? ` · ${r.by}` : ''}</span>
              {r.status === 'done' && <span className="qa-run-c"><i className="ok" />{r.counts.answered}<i className="pt" />{r.counts.partial}<i className="nf" />{r.counts.not_found}</span>}
              {r.status === 'error' && <span className="badge" style={{ background: 'var(--red-bg)', color: 'var(--red)' }}>{r.error === 'Cancelled' ? 'Cancelled' : 'Failed'}</span>}
              {(r.status === 'queued' || r.status === 'running') && <span className="badge" style={{ background: 'var(--gold-bg)', color: 'var(--amber)' }}>Running</span>}
            </button>
          ))}
        </div>
      )}
      {runs.find(r => r.id === shown && r.status === 'error' && r.error !== 'Cancelled') && (
        <div className="err-box" style={{ marginTop: 8 }}>{runs.find(r => r.id === shown)!.error}</div>
      )}
      {shown != null && runs.find(r => r.id === shown)?.status === 'done' && <Answers d={d} id={shown} canEdit={d.can_edit} onDeleted={() => { setOpen(null); void qc.invalidateQueries({ queryKey: ['qa', d.id] }) }} />}
    </div>
  )
}

function Progress({ r }: { r: Run }) {
  const at = STEPS.findIndex(s => s[0] === r.stage)
  return (
    <div className="qa-prog">
      <div className="qa-steps">
        {STEPS.map(([k, l], i) => <div key={k} className={i < at ? 'done' : i === at ? 'now' : ''}><b>{i < at ? '✓' : i + 1}</b>{l}</div>)}
      </div>
      <div className="note">{r.status === 'queued' ? 'Waiting for the worker…' : r.stage_detail || 'Working…'}{r.log.length ? ` · ${r.log[r.log.length - 1].replace(/^\[[^\]]*\]\s*/, '')}` : ''}</div>
    </div>
  )
}

function Answers({ d, id, canEdit, onDeleted }: { d: DealDetail; id: number; canEdit: boolean; onDeleted: () => void }) {
  const { data: r } = useQuery({ queryKey: ['qa-run', d.id, id], queryFn: async () => (await api.get<RunFull>(`/deals/${d.id}/qa/${id}/`)).data })
  const [dl, setDl] = useState('')
  const [err, setErr] = useState('')
  if (!r) return <div className="empty">Loading the answers…</div>
  const base = `${d.name.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'Deal'} – IC questions & answers`
  async function download(fmt: 'pdf' | 'docx') {
    setDl(fmt); setErr('')
    try { save((await api.get(`/deals/${d.id}/qa/${id}/${fmt}/`, { responseType: 'blob', timeout: 180000 })).data as Blob, `${base}.${fmt}`) }
    catch (e) { setErr(errorText(e)) }
    setDl('')
  }
  async function del() {
    if (!window.confirm('Delete these answers? The questions and answers will be removed.')) return
    try { await api.delete(`/deals/${d.id}/qa/${id}/`); onDeleted() } catch (e) { setErr(errorText(e)) }
  }
  async function openFile(s: Src) {
    if (!s.fid) return
    try {
      const res = await api.get(`/deals/${d.id}/files/${s.fid}/`, { responseType: 'blob', timeout: 120000 })
      const page = /^p\.(\d+)/.exec(s.where || '')?.[1] || /^slide (\d+)/.exec(s.where || '')?.[1]
      window.open(URL.createObjectURL(res.data as Blob) + (page ? `#page=${page}` : ''), '_blank')
    } catch (e) { setErr(errorText(e)) }
  }
  const n = r.answers.length
  const srcN = r.checked?.sources ?? r.answers.reduce((a, x) => a + x.sources.length, 0)
  return (
    <div className="qa-out">
      <div className="qa-out-h">
        <div className="qa-kpis">
          <div><b>{n}</b><span>Questions</span></div>
          <div className="ok"><b>{r.counts.answered}</b><span>Answered</span></div>
          <div className="pt"><b>{r.counts.partial}</b><span>Partly</span></div>
          <div className="nf"><b>{r.counts.not_found}</b><span>Not found</span></div>
          <div><b>{srcN - (r.checked?.unverified ?? 0)}/{srcN}</b><span>Sources ✓ checked</span></div>
        </div>
        <div className="grow" />
        <button className="btn btn-sm btn-primary" onClick={() => download('pdf')} disabled={!!dl}>{dl === 'pdf' ? 'Preparing…' : 'Download PDF'}</button>
        <button className="btn btn-sm" onClick={() => download('docx')} disabled={!!dl}>{dl === 'docx' ? 'Preparing…' : 'Download Word'}</button>
        {canEdit && <button className="btn btn-sm" onClick={del}>Delete</button>}
      </div>
      <div className="note" style={{ margin: '2px 0 12px' }}>Answered {fmtDate(r.finished_at)}{r.by ? ` for ${r.by}` : ''} against {r.memo_version ? `IC memo v${r.memo_version}` : 'the deal materials'}, the data room{r.web ? ' and the web' : ''} · {r.model.replace('claude-', '')} · ${r.cost.toFixed(2)}</div>
      {err && <div className="err-box" style={{ marginBottom: 10 }}>{err}</div>}

      <div className="qa-index">
        {r.answers.map(a => (
          <a key={a.n} href={`#qa-${id}-${a.n}`} onClick={e => { e.preventDefault(); document.getElementById(`qa-${id}-${a.n}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>
            <i className={`dot st-${a.status}`} /><b>{a.n}</b><span>{a.question}</span>
          </a>
        ))}
      </div>

      {r.answers.map(a => (
        <section key={a.n} id={`qa-${id}-${a.n}`} className="qa-card">
          <div className="qa-q"><span className="qa-n">{a.n}</span>
            <div><div className="qa-qt">{a.question}</div>{a.asked_by && <div className="sub">Asked by {a.asked_by}</div>}</div>
          </div>
          <div className="qa-pills">
            <span className={`qa-pill st-${a.status}`}>{ST_LABEL[a.status] ?? a.status}</span>
            <span className={`qa-pill cf-${a.confidence}`}>{CF_LABEL[a.confidence] ?? a.confidence}</span>
            {!!a.unverified && <span className="qa-pill cf-low">{a.unverified} source{a.unverified > 1 ? 's' : ''} not verified</span>}
          </div>
          <div className="qa-a">
            <div className="qa-head" dangerouslySetInnerHTML={{ __html: inline(a.headline || '') }} />
            <div className="qa-body" dangerouslySetInnerHTML={{ __html: a.answer_html || '' }} />
            {a.visual_html && <div className="qa-vis" dangerouslySetInnerHTML={{ __html: a.visual_html }} />}
            {a.gaps && <div className="qa-gap"><b>Still to confirm:</b> {a.gaps}</div>}
          </div>
          {a.sources.length > 0 && (
            <div className="qa-srcs">
              <div className="kpi-lbl">Sources</div>
              {a.sources.map(s => (
                <div key={s.id} className="qa-src">
                  <span className="qa-sid">{s.id}</span>
                  <div>
                    {s.kind === 'web'
                      ? <a href={s.ref} target="_blank" rel="noreferrer">{s.title || s.ref}</a>
                      : s.kind === 'memo' ? <b>IC memo</b>
                        : s.fid ? <button className="qa-link" onClick={() => openFile(s)}>{s.file}{s.where ? ` · ${s.where}` : ''} ↗</button>
                          : <b>{s.file || s.ref}{s.kind === 'factsheet' ? ' · fact sheet' : ''}</b>}
                    {s.quote && <div className="qa-quote">“{s.quote}”</div>}
                  </div>
                  <span className={s.verified ? 'qa-ok' : 'qa-no'} title={s.verified ? 'The quoted words were found in this source by the app' : 'The quoted words were NOT found in this source — check before relying on it'}>
                    {s.verified ? '✓ checked' : '⚠ not verified'}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      ))}
      <details className="qa-input"><summary>The questions as received</summary><pre>{r.input}</pre></details>
    </div>
  )
}
