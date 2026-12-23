import CriteriaTab from '../components/CriteriaTab'
import { ActivityFeed } from './ActivityPage'
import MemoReader from '../components/MemoReader'
import ICQA from '../components/ICQA'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { marked } from 'marked'
import { api, errorText } from '../lib/api'
import { startAnalysis } from '../lib/analyze'
import { go } from '../lib/route'
import { STAGE_STEPS, ago, bandClass, bytes } from '../lib/format'
import { UpdateDialog } from '../components/UpdateDialog'
import type { DealDetail, DealFile, Job } from '../types'
import { ChangeCard, ChangesTimeline, jumpInFrame, type Changes } from '../components/WhatChanged'
import { GlanceCard, SnapshotPanel } from '../components/Spider'
import { TrackBadge } from '../components/bits'
import FilePicker from '../components/FilePicker'
import { Logo } from '../components/Logo'
import { type UploadItem, nameKey, rejectedText, replaceFile, uploadAll } from '../lib/upload'

const TABS = [['memo', 'IC memo'], ['changes', 'What changed'], ['qa', 'IC Q&A'], ['criteria', 'Criteria'], ['scorecard', 'Scorecard'], ['risk', 'Risk review'], ['research', 'Research dossier'], ['files', 'Files'], ['runs', 'Runs'], ['activity', 'Activity']] as const

export default function DealPage({ id, tab }: { id: string; tab: string }) {
  const qc = useQueryClient()
  const { data: d, error, refetch } = useQuery({
    queryKey: ['deal', id],
    queryFn: async () => (await api.get<DealDetail>(`/deals/${id}/`)).data,
    refetchInterval: q => {
      const s = q.state.data
      return s && (s.status === 'queued' || s.status === 'running' || s.files.some(f => f.status === 'digesting')) ? 4000 : false
    },
    staleTime: 0,
  })
  const [rerun, setRerun] = useState(() => /[?&]run=1/.test(window.location.hash))
  useEffect(() => {   // "?run=1" (e.g. picked an existing company on the New deal page) opens the run dialog once
    if (/[?&]run=1/.test(window.location.hash)) history.replaceState(null, '', window.location.hash.replace(/[?&]run=1/, ''))
  }, [])
  const [editing, setEditing] = useState(false)
  const [snap, setSnap] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const running = d?.status === 'queued' || d?.status === 'running'
  const prevRunning = useRef(running)
  useEffect(() => {
    if (prevRunning.current && !running) {
      void qc.invalidateQueries({ queryKey: ['memo', id] }); void qc.invalidateQueries({ queryKey: ['deals'] })
      void qc.invalidateQueries({ queryKey: ['comments', id] })
    }
    prevRunning.current = running
  }, [running, id, qc])

  if (error) return <div className="page"><div className="err-box">{errorText(error)}</div></div>
  if (!d) return <div className="empty">Loading deal…</div>

  const track = d.track_resolved || d.track
  async function patch(body: Partial<DealDetail>) {
    try { await api.patch(`/deals/${id}/`, body); await refetch(); void qc.invalidateQueries({ queryKey: ['deals'] }) } catch (e) { setMsg(errorText(e)) }
  }
  async function cancel() { await api.post(`/deals/${id}/cancel/`); await refetch() }
  async function restart() {
    try { await api.post(`/deals/${id}/restart/`); setMsg(null); await refetch(); void qc.invalidateQueries({ queryKey: ['deals'] }) }
    catch (e) { setMsg(errorText(e)) }
  }
  async function remove() {
    if (!window.confirm(`Delete ${d!.name} and all its files? This cannot be undone.`)) return
    await api.delete(`/deals/${id}/`); await qc.invalidateQueries({ queryKey: ['deals'] }); go('pipeline')
  }

  return (
    <div className="page">
            <div className="deal-head">
        <Logo url={d.website} name={d.name} size={64} />
        <div style={{ flex: '1 1 420px', minWidth: 0 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 6 }}>
            <TrackBadge t={track} />
            {d.sub_sector && <span className="note">{d.sub_sector}</span>}
          </div>
          <div className="h1 deal-name" style={{ fontSize: 40 }}>{d.name}</div>
          {d.one_liner && <div className="lead">{d.one_liner}</div>}
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginTop: 12, flexWrap: 'wrap' }}>
            <select className="sel" value={d.stage} disabled={!d.can_edit} onChange={e => void patch({ stage: e.target.value })}>
              {d.meta.stages.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
            {d.can_edit && !running && <button className="btn btn-primary btn-sm" onClick={() => setRerun(true)} disabled={!d.meta.api_key_set}>{d.has_memo || d.legacy ? 'Re-analyse' : 'Analyse'}</button>}
            {d.can_edit && running && <button className="btn btn-sm" onClick={cancel}>Cancel run</button>}
            {d.can_edit && <button className="btn btn-sm" onClick={() => setEditing(true)}>Edit details</button>}
            {d.can_edit && <button className="btn btn-sm btn-ghost btn-danger" onClick={remove}>Delete</button>}
            {d.website && <a className="note" href={/^https?:/.test(d.website) ? d.website : `https://${d.website}`} target="_blank" rel="noreferrer">{d.website}</a>}
          </div>
        </div>
        <div className="big-score">
          <div className="bs"><div className="bs-l">{track === 'vg' ? 'ADCG-VG score' : track === 'fund' ? 'ADCG Fund score' : track === 'cv' ? 'ADCG CV score' : 'ADCG score'}</div>
            <div className={`bs-v`}><span className={`score ${bandClass(d.adcg_score)}`} style={{ fontSize: 24, padding: '2px 10px' }}>{d.adcg_score?.toFixed(2) ?? '—'}</span></div>
            <div className="note" style={{ marginTop: 4 }}>{d.band || 'not scored'}</div>
            {(running || (d.jobs[0] && d.jobs[0].status !== 'done')) && d.adcg_score != null && <div className="prev-note">previous run{d.last_memo_at ? ` · ${ago(d.last_memo_at)}` : ''}</div>}</div>
        </div>
      </div>

      {msg && <div className="err-box" style={{ marginBottom: 12 }}>{msg}</div>}
      {!running && d.files.length > 0 && (d.jobs[0]?.status === 'blocked' || d.files.some(f => f.status !== 'digested' && !f.archived_at))
        ? <FilesStatus d={d} onRun={() => setRerun(true)} onDone={() => { void refetch(); void qc.invalidateQueries({ queryKey: ['deals'] }) }} />
        : (running || d.jobs[0]?.status === 'error') && d.jobs[0] && <><Progress job={d.jobs[0]} canEdit={d.can_edit} onRestart={restart} onRerun={() => setRerun(true)} />
          {running && d.files.length > 0 && <RunFiles d={d} onDone={() => { void refetch() }} />}</>}

      {(d.facts?.length > 0 || d.ev) && (
        <div className="facts2">
          {(d.facts?.length ? d.facts : ([{ k: 'Enterprise value', v: d.ev }, { k: 'Multiple', v: d.multiple }, { k: 'Leverage', v: d.leverage }, { k: 'Sponsor', v: d.sponsor }] as DealDetail['facts']).filter(f => f.v))
            .map(f => (
              <div key={f.k} title={f.note || undefined}>
                <div className="k">{f.k}</div>
                <div className="v">{f.v || 'n/d'}{f.note && <span className="fnote" aria-hidden>ⓘ</span>}</div>
                {f.src && <div className="src">{f.src}</div>}
              </div>
            ))}
        </div>
      )}

      {d.has_memo && !running && <GlanceCard id={d.id} memoKey={`${d.memo_count}-${d.adcg_score}`} onOpen={() => setSnap(true)} />}
      {snap && <SnapshotPanel id={d.id} name={d.name} memoKey={`${d.memo_count}-${d.adcg_score}`} onClose={() => setSnap(false)} />}

      <div className="tabs">
        {TABS.map(([k, l]) => (
          <button key={k} className={`tab${tab === k ? ' on' : ''}`} onClick={() => go(`deal-${id}/${k}`)}>
            {l}{k === 'files' ? ` (${d.files.length})` : ''}
          </button>
        ))}
      </div>

      {tab === 'memo' && <MemoTab d={d} onRun={d.can_edit && !running ? () => setRerun(true) : undefined} onSnapshot={() => setSnap(true)} />}
      {tab === 'changes' && <ChangesTab d={d} />}
      {tab === 'qa' && <ICQA d={d} />}
      {tab === 'criteria' && <CriteriaTab d={d} />}
      {tab === 'scorecard' && <ScorecardTab d={d} />}
      {tab === 'research' && <ResearchTab d={d} />}
      {tab === 'risk' && <RiskTab d={d} />}
      {tab === 'files' && <FilesTab d={d} refetch={() => void refetch()} />}
      {tab === 'runs' && <RunsTab d={d} />}
      {tab === 'activity' && <ActivityFeed dealId={d.id} />}

      {editing && <EditDialog d={d} onClose={() => setEditing(false)} onSave={async b => { await patch(b); setEditing(false) }} />}
      {rerun && <RerunDialog d={d} onClose={() => setRerun(false)} onDone={() => { setRerun(false); void refetch(); void qc.invalidateQueries({ queryKey: ['deals'] }) }} />}
    </div>
  )
}

const REVISE_STEPS = [{ id: 'rescore', label: 'Re-score from your notes' }, { id: 'revise', label: 'Rewrite affected sections' }]
const UPDATE_STEPS = [{ id: 'digest', label: 'Read the new files' }, { id: 'update', label: 'Work out what changed' },
  { id: 'rescore', label: 'Re-score' }, { id: 'revise', label: 'Rewrite affected sections' }]

/** Live list of the files a run is using — what's read, what's being read, what can't be read — with ✕ to drop one. */
function RunFiles({ d, onDone }: { d: DealDetail; onDone: () => void }) {
  const [busy, setBusy] = useState<number | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const live = d.files.filter(f => !f.archived_at)
  const bad = live.filter(f => f.status === 'error' || f.status === 'partial' || f.missing)
  async function remove(f: DealFile) {
    if (!window.confirm(`Remove ${f.name} from this deal?${f.status === 'digested' ? '' : ' The run carries on with the other files.'}`)) return
    setBusy(f.id); setErr(null)
    try { await api.delete(`/deals/${d.id}/files/${f.id}/`) } catch (e) { setErr(errorText(e)) }
    setBusy(null); onDone()
  }
  const state = (f: DealFile) => f.missing ? <span className="badge badge-red">Missing — re-upload</span>
    : f.status === 'digested' ? <span className="badge badge-green">✓ Read{f.pages ? ` · ${f.pages} pages` : ''}</span>
      : f.status === 'digesting' ? <span className="badge badge-run"><span className="dot" />Reading</span>
        : f.status === 'error' ? <span className="badge badge-red">Can’t be read</span>
          : f.status === 'partial' ? <span className="badge badge-red">Partly unreadable</span>
            : <span className="badge badge-gray">Waiting to be read</span>
  return (
    <div className="panel runfiles">
      <div className="panel-t" style={{ marginBottom: 4 }}>Files in this run · {live.filter(f => f.status === 'digested').length} of {live.length} read
        {bad.length > 0 && <span style={{ color: 'var(--red)' }}> · {bad.length} can’t be read</span>}</div>
      <div className="sub" style={{ marginBottom: 8 }}>Only these files are used — a file rejected at upload never reaches the deal.
        {bad.length > 0 ? ' Remove an unreadable file with ✕ (or wait: the run stops before research and lets you re-upload or run without it).' : ''}</div>
      {live.map(f => (
        <div key={f.id} className={`rf-row${f.status === 'error' || f.status === 'partial' ? ' bad' : ''}`}>
          <span className="rf-name" title={f.name}>{f.name}{sameAs(f) && <span className="rf-same">identical to {sameAs(f)} — read once</span>}</span>
          {state(f)}
          {d.can_edit && <button className="x" title={`Remove ${f.name}`} aria-label={`Remove ${f.name}`} disabled={busy === f.id} onClick={() => void remove(f)}>{busy === f.id ? '…' : '✕'}</button>}
          {(f.status === 'error' || f.status === 'partial') && f.error && <div className="rf-why">{f.error.slice(0, 300)}</div>}
        </div>
      ))}
      {err && <div className="err-box" style={{ marginTop: 8 }}>{err}</div>}
    </div>
  )
}

const STAGE_NAME = (id: string) => [...UPDATE_STEPS, ...STAGE_STEPS, ...REVISE_STEPS].find(x => x.id === id)?.label ?? ''

/** Plain-English notice for a run that is waiting, not being picked up, stuck or failed — with the one action that fixes it. */
function RunNotice({ job, canEdit, onRestart, onRerun }: { job: Job; canEdit: boolean; onRestart: () => Promise<void>; onRerun: () => void }) {
  const [busy, setBusy] = useState(false)
  const h = job.health
  const failed = job.status === 'error' && job.error !== 'Cancelled'
  const act = async () => { setBusy(true); try { await onRestart() } finally { setBusy(false) } }
  if (failed) {
    const resumable = ['integrate', 'score', 'memo'].includes(job.stage)
    return (
      <div className="run-notice bad">
        <div className="rn-ic">!</div>
        <div className="rn-body">
          <div className="rn-t">The run stopped{job.stage ? ` at “${STAGE_NAME(job.stage) || job.stage}”` : ''}</div>
          <div className="rn-d">{job.error.slice(0, 400)}</div>
          <div className="rn-d muted">{resumable ? 'Trying again picks up at this step — the files, summary, research and risk review are reused, so it costs a fraction of a full run.' : 'Trying again keeps every file already read.'}</div>
        </div>
        {canEdit && <div className="rn-acts">
          <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void act()}>{busy ? 'Starting…' : resumable ? 'Try again from here' : 'Try again'}</button>
          <button className="btn btn-sm btn-ghost" onClick={onRerun}>Change files or settings…</button>
        </div>}
      </div>
    )
  }
  if (!h || !h.title) {
    if (h?.state === 'queued') return <div className="rn-inline note">Queued {h.queued_before ? `behind ${h.queued_before} other run${h.queued_before > 1 ? 's' : ''}` : '— starting in a few seconds'}…</div>
    return null
  }
  const warn = h.state === 'engine_down' || h.state === 'stalled'
  return (
    <div className={`run-notice${warn ? ' warn' : ''}`}>
      <div className="rn-ic">{warn ? '!' : '⏳'}</div>
      <div className="rn-body">
        <div className="rn-t">{h.title}</div>
        <div className="rn-d">{h.detail}</div>
        {h.state === 'waiting' && h.ahead && h.ahead.length > 0 && <div className="rn-ahead">
          {h.ahead.map((a, i) => <a key={i} href={`#deal-${a.deal_id}`}>{a.deal}{a.mode === 'qa' ? ' · IC Q&A' : a.mode === 'bench' ? ' · quartiles' : ''}{a.stage ? ` · ${STAGE_NAME(a.stage) || a.stage}` : ''}</a>)}
        </div>}
        {h.state === 'engine_down' && <div className="rn-d muted">Engine last seen {h.worker.last_seen_s == null ? 'never' : h.worker.last_seen_s < 90 ? `${h.worker.last_seen_s}s ago` : `${Math.round(h.worker.last_seen_s / 60)} min ago`} · waiting {Math.round((h.wait_s ?? 0) / 60) || '<1'} min</div>}
      </div>
      {canEdit && warn && <div className="rn-acts">
        <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void act()}>{busy ? 'Starting…' : h.state === 'stalled' ? 'Restart from here' : 'Start again'}</button>
      </div>}
    </div>
  )
}

const sameAs = (f: DealFile) => ((f.readability as { same_as?: string[] } | null)?.same_as ?? []).join(', ')

function Progress({ job, canEdit, onRestart, onRerun }: { job: Job; canEdit: boolean; onRestart: () => Promise<void>; onRerun: () => void }) {
  const STEPS = job.mode === 'revise' ? REVISE_STEPS : job.mode === 'update' ? UPDATE_STEPS : STAGE_STEPS
  const idx = STEPS.findIndex(s => s.id === job.stage)
  const failed = job.status === 'error'
  return (
    <div className="panel">
      <RunNotice job={job} canEdit={canEdit} onRestart={onRestart} onRerun={onRerun} />
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div className="panel-t" style={{ marginBottom: 0 }}>{failed ? (job.error === 'Cancelled' ? 'Run cancelled' : job.mode === 'revise' ? 'Revision failed' : job.mode === 'update' ? 'Update failed' : 'Analysis failed') : job.status === 'queued' ? 'Queued' : job.mode === 'revise' ? 'Revising the memo with your notes' : job.mode === 'update' ? 'Updating the memo with the new files' : 'Analysing'}</div>
        {!failed && <span className="dot" />}
        <div className="grow" />
        <span className="note">{job.model} · {job.searches} searches · ${job.cost.toFixed(2)}</span>
      </div>
      <div className="steps">
        {STEPS.map((s, i) => (
          <div key={s.id} className={`step${i < idx || job.status === 'done' ? ' done' : i === idx && !failed ? ' cur' : ''}`}>
            <span className="n">{i < idx ? '✓' : i + 1}</span>{s.label}{i < STEPS.length - 1 && <span className="ln" />}
          </div>
        ))}
      </div>
      {job.stage_detail && !failed && <div className="note" style={{ marginBottom: 8 }}>{job.stage_detail}</div>}
      {job.log.length > 0 && <div className="log">{job.log.map((l, i) => <div key={i}>{l.t.slice(11, 19)} · {l.msg}</div>)}</div>}
    </div>
  )
}

interface MemoVer { id: number; number: number; created_at: string; adcg_score: number | null; risk_score: number | null; band: string; model: string; framework_version: number | null; is_latest: boolean; changes?: Changes }
interface MemoResp { html: string; name: string; version: MemoVer | null; versions: MemoVer[] }
const when = (iso: string) => new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

function MemoTab({ d, onRun, onSnapshot }: { d: DealDetail; onRun?: () => void; onSnapshot?: () => void }) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [pick, setPick] = useState<number | null>(null)       // a version chosen from History
  const [pdf, setPdf] = useState<{ busy: boolean; err: string }>({ busy: false, err: '' })
  const [dash, setDash] = useState(false)
  const qcl = useQueryClient()
  const isFund = (d.track_resolved || d.track) === 'fund'
  const { data: bench } = useQuery({
    queryKey: ['bench', d.id], enabled: isFund,
    queryFn: async () => (await api.get<{ job: { status: string; stage_detail: string; error: string; result: { rated?: number; funds?: number } } | null }>(`/deals/${d.id}/benchmarks/`)).data.job,
    refetchInterval: q => (q.state.data && ['queued', 'running'].includes(q.state.data.status) ? 4000 : false),
  })
  const benchBusy = !!bench && ['queued', 'running'].includes(bench.status)
  const wasBusy = useRef(false)
  useEffect(() => {
    if (wasBusy.current && !benchBusy) { void qcl.invalidateQueries({ queryKey: ['deal', d.id] }); void qcl.invalidateQueries({ queryKey: ['memo', d.id] }) }
    wasBusy.current = benchBusy
  }, [benchBusy, d.id, qcl])
  async function refreshBench() {
    if (!window.confirm('Re-read the track-record workbooks and look up the vintage-year quartiles again (materials first, then the web)? About 1–3 minutes, ~$0.20–0.60. The memo\'s track-record section and the dashboard are refreshed; nothing else changes.')) return
    try { await api.post(`/deals/${d.id}/benchmarks/`); void qcl.invalidateQueries({ queryKey: ['bench', d.id] }) }
    catch (e) { setPdf({ busy: false, err: errorText(e) }) }
  }
  const job = d.jobs[0]
  const inFlight = d.status === 'running' || d.status === 'queued'
  const unfinished = !!job && job.status !== 'done' && !(job.status === 'error' && job.error === 'Cancelled' && !inFlight)
  // while a run is in progress (or the latest run didn't finish), never show the previous memo unless asked
  const showLatest = !unfinished
  const { data: list } = useQuery({
    queryKey: ['memo-list', d.id, d.memo_count], enabled: d.has_memo,
    queryFn: async () => (await api.get<MemoResp>(`/deals/${d.id}/memo/?list=1`)).data,
  })
  const wantId = pick ?? (showLatest ? list?.versions[0]?.id ?? -1 : null)
  const { data, isLoading } = useQuery({
    queryKey: ['memo', d.id, wantId, d.memo_count], enabled: d.has_memo && wantId !== null,
    queryFn: async () => (await api.get<MemoResp>(`/deals/${d.id}/memo/${wantId && wantId > 0 ? `?version=${wantId}` : ''}`)).data,
  })
  const versions = list?.versions ?? []
  // a section picked on the "What changed" tab: open that version and scroll the memo to it
  useEffect(() => {
    const raw = sessionStorage.getItem('memo-jump')
    if (!raw) return
    const j = JSON.parse(raw) as { deal: string; version: number; section: string; latest: boolean }
    if (j.deal !== d.id) return
    if (!j.latest && pick !== j.version) { setPick(j.version); return }
    if (!data) return
    sessionStorage.removeItem('memo-jump')
    let n = 0
    const t = window.setInterval(() => { if (jumpInFrame(frame.current, j.section) || ++n > 20) window.clearInterval(t) }, 300)
    return () => window.clearInterval(t)
  }, [d.id, data, pick])
  const [hidden, setHidden] = useState<Record<number, boolean>>(() => { try { return JSON.parse(localStorage.getItem('wc-hidden') || '{}') } catch { return {} } })
  const hide = (id: number) => { const h = { ...hidden, [id]: true }; setHidden(h); try { localStorage.setItem('wc-hidden', JSON.stringify(h)) } catch { /* private mode */ } }

  const History = () => versions.length > 0 ? (
    <div className="memo-hist">
      <div className="kpi-lbl" style={{ marginBottom: 6 }}>Memo history</div>
      {versions.map(v => (
        <button key={v.id} className={`memo-ver${data?.version?.id === v.id && wantId !== null ? ' on' : ''}`} onClick={() => setPick(v.id)}>
          <b>v{v.number}</b><span>{when(v.created_at)}</span><span className="sub">{ago(v.created_at)}</span>
          {v.adcg_score != null && <span className={`score ${bandClass(v.adcg_score)}`}>{v.adcg_score.toFixed(2)}</span>}
          <span className="sub">{v.model.replace('claude-', '')}</span>
          {v.is_latest && <span className="badge badge-green">latest</span>}
        </button>
      ))}
    </div>
  ) : null

  if (!d.has_memo && !inFlight) {
    return (
      <div className="panel empty">
        <div className="h1">No IC memo yet</div>
        <div>{d.legacy ? 'This deal came from the prior ADCG ledger (scores only). Run the analysis from scratch to generate the full memo here — add the data-room files first if you have them.' : 'Run it with data-room files if you have VDR access, or on public information only.'}</div>
        {onRun && <div style={{ marginTop: 16 }}>
          <button className="btn btn-primary" onClick={onRun} disabled={!d.meta.api_key_set}>{d.files.length ? 'Run the analysis →' : 'Add files & run the analysis →'}</button>
          {!d.meta.api_key_set && <div className="note" style={{ marginTop: 6 }}>The Claude API key is not set on the server.</div>}
        </div>}
      </div>
    )
  }
  if (wantId === null) {
    const last = versions[0]
    return (
      <div>
        <div className={`panel memo-wait ${inFlight ? '' : 'stopped'}`}>
          <div className="panel-t">{inFlight ? 'A new memo is being generated' : 'The latest run did not finish'}</div>
          <div className="sub" style={{ color: 'var(--text)' }}>
            {inFlight
              ? <>Started {ago(job?.started_at || job?.created_at)} · now: {[...(job?.mode === 'update' ? UPDATE_STEPS : []), ...STAGE_STEPS, ...REVISE_STEPS].find(x => x.id === job?.stage)?.label ?? 'queued'}. It will appear here when it is done ({job?.mode === 'revise' ? 'usually 2–5 minutes — only the sections your notes touch are rewritten' : job?.mode === 'update' ? 'usually 3–8 minutes — only the new files are read and only the sections they change are rewritten' : 'usually 15–25 minutes'}).</>
              : <>See the status above. Nothing newer than the previous memo exists yet.</>}
            {last && <> The previous memo (v{last.number}, {ago(last.created_at)}) is kept in the history below — open it only if you need it.</>}
          </div>
        </div>
        <History />
      </div>
    )
  }
  if (isLoading || !data) return <div className="empty">Loading memo…</div>
  const v = data.version
  const old = v && !v.is_latest
  // Downloads are named after the asset: "KSFM Solutions – Mindari IC memo v3.pdf"
  const fileName = (ext: string) => `${d.name.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'Deal'} – Mindari IC memo${v ? ` v${v.number}` : ''}.${ext}`
  function save(blob: Blob, name: string) {
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a'); a.href = url; a.download = name
    document.body.appendChild(a); a.click(); a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  function download() { save(new Blob([data!.html], { type: 'text/html' }), fileName('html')) }
  async function downloadDashboard() {
    setDash(true)
    try {
      const r = await api.get(`/deals/${d.id}/dashboard/`, { responseType: 'blob', timeout: 60000 })
      save(r.data as Blob, `${d.name.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'Fund'} – track-record dashboard.html`)
    } catch (e) { setPdf({ busy: false, err: errorText(e) }) }
    setDash(false)
  }
  async function downloadPdf() {
    setPdf({ busy: true, err: '' })
    try {
      const r = await api.get(`/deals/${d.id}/memo/pdf/`, { params: v ? { version: v.id } : {}, responseType: 'blob', timeout: 180000 })
      save(r.data as Blob, fileName('pdf'))
      setPdf({ busy: false, err: '' })
    } catch (e) {
      let msg = errorText(e)
      const blob = (e as { response?: { data?: unknown } }).response?.data
      if (blob instanceof Blob) { try { msg = JSON.parse(await blob.text()).detail || msg } catch { /* not JSON */ } }
      setPdf({ busy: false, err: msg })
    }
  }
  return (
    <div>
      {(old || unfinished) && (
        <div className="memo-old">
          <b>{old ? `Older memo — v${v!.number}, generated ${when(v!.created_at)} (${ago(v!.created_at)}).` : `Previous memo — generated ${v ? when(v.created_at) : ''}.`}</b>
          {' '}{unfinished ? 'A newer run is in progress or did not finish.' : 'Not the latest version.'}
          {!unfinished && <button className="btn btn-sm" style={{ marginLeft: 10 }} onClick={() => setPick(null)}>Back to latest</button>}
          {unfinished && <button className="btn btn-sm" style={{ marginLeft: 10 }} onClick={() => setPick(null)}>Close</button>}
        </div>
      )}
      <div className="toolbar">
        {v && <span className="memo-tag">v{v.number}{v.is_latest ? ' · latest' : ''}</span>}
        <span className="note">{v ? `Generated ${when(v.created_at)} (${ago(v.created_at)}) · ${v.model.replace('claude-', '')}${v.framework_version ? ` · framework v${v.framework_version}` : ''}` : ''}</span>
        <div className="grow" />
        {versions.length > 1 && (
          <select className="sel" value={v?.id ?? ''} onChange={e => setPick(Number(e.target.value))}>
            {versions.map(x => <option key={x.id} value={x.id}>v{x.number} · {when(x.created_at)}{x.is_latest ? ' (latest)' : ''}</option>)}
          </select>
        )}
        {onSnapshot && !old && <button className="btn btn-sm snap-btn" onClick={onSnapshot} title="Score, spider chart, pros & cons and key risks at a glance">◈ Snapshot</button>}
        <button className="btn btn-sm btn-primary" onClick={downloadPdf} disabled={pdf.busy}>{pdf.busy ? 'Preparing PDF…' : 'Download PDF'}</button>
        <button className="btn btn-sm" onClick={download}>Download HTML</button>
        {d.has_dashboard && <button className="btn btn-sm" onClick={downloadDashboard} disabled={dash}>{dash ? 'Preparing…' : 'Track-record dashboard'}</button>}
        {isFund && d.can_edit && <button className="btn btn-sm" onClick={refreshBench} disabled={benchBusy}
          title={bench?.status === 'error' ? bench.error : bench?.status === 'done' ? `Last refresh: ${bench.result?.rated ?? 0} of ${bench.result?.funds ?? 0} funds placed` : 'Look up vintage-year quartiles again'}>
          {benchBusy ? 'Refreshing quartiles…' : 'Refresh vintage quartiles'}</button>}
        <button className="btn btn-sm" onClick={() => document.getElementById('ic-qa')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>IC Q&amp;A ↓</button>
      </div>
      {pdf.err && <div className="err-box" style={{ marginBottom: 10 }}>Couldn't create the PDF: {pdf.err}</div>}
      {v && v.changes?.prev_version && !hidden[v.id] && (
        <ChangeCard v={v} compact onJump={sec => jumpInFrame(frame.current, sec)} onClose={() => hide(v.id)} />
      )}
      {v && v.changes?.prev_version && hidden[v.id] && (
        <button className="wc-show" onClick={() => { const h = { ...hidden }; delete h[v.id]; setHidden(h); try { localStorage.setItem('wc-hidden', JSON.stringify(h)) } catch { /* */ } }}>
          What changed in v{v.number} ↓</button>
      )}
      <MemoReader d={d} html={data.html} memoId={v?.id ?? null} isLatest={!old && !unfinished} frameRef={frame} />
      {!old && <div className="qa-below"><ICQA d={d} compact /></div>}
    </div>
  )
}

function ChangesTab({ d }: { d: DealDetail }) {
  const { data: list, isLoading } = useQuery({
    queryKey: ['memo-list', d.id, d.memo_count], enabled: d.has_memo,
    queryFn: async () => (await api.get<MemoResp>(`/deals/${d.id}/memo/?list=1`)).data,
  })
  if (!d.has_memo) return <div className="panel empty">No memo yet — the change history starts once there are two versions.</div>
  if (isLoading || !list) return <div className="empty">Loading…</div>
  return <ChangesTimeline versions={list.versions} onJump={(versionId, section) => {
    const latest = list.versions[0]?.id === versionId
    sessionStorage.setItem('memo-jump', JSON.stringify({ deal: d.id, version: versionId, section, latest }))
    go(`deal-${d.id}/memo`)
  }} />
}

function ScorecardTab({ d }: { d: DealDetail }) {
  const sc = d.scorecard
  if (!sc?.sections?.length) {
    return <div className="panel">{d.summary?.sections ? null : <div className="note">{d.legacy ? 'Ledger deal: headline scores only — re-analyse for the full 25/30-criteria scorecard.' : 'Not scored yet.'}</div>}</div>
  }
  const col = (s: number | null | undefined) => (s == null ? 'var(--subtle)' : s >= 6.5 ? 'var(--green)' : s >= 5 ? 'var(--gold)' : 'var(--red)')
  return (
    <div>
      {sc.key_risks && sc.key_risks.length > 0 && (
        <div className="panel">
          <div className="panel-t">Key risks driving the score</div>
          <table className="tbl"><tbody>
            {sc.key_risks.map((r, i) => (
              <tr key={i} style={{ cursor: 'default' }}><td style={{ width: 120 }}><span className={`badge ${/HIGH/.test(r.severity) && !/MEDIUM/.test(r.severity) ? 'badge-red' : 'badge-buyout'}`}>{r.severity}</span></td>
                <td><strong>{r.criterion}</strong><div className="co-sub" style={{ maxWidth: 'none' }}>{r.why}</div></td></tr>
            ))}
          </tbody></table>
          <div className="note" style={{ marginTop: 8 }}>Disagree with a score? Add a comment in the IC memo's Comments panel and press <b>Revise memo with your comments</b> — it re-scores without re-running the research.</div>
        </div>
      )}
      <div className="panel">
        <div className="panel-t">Sections &amp; criteria</div>
        {sc.sections.map(s => (
          <div className="sc-sec" key={s.name}>
            <div className="sc-sec-h">
              <span className="t">{s.name}</span><span className="note">weight {s.weight}%</span>
              <div className="meter"><div style={{ width: `${(s.score ?? 0) * 10}%`, background: col(s.score) }} /></div>
              <span className="mono" style={{ color: col(s.score), fontWeight: 600 }}>{s.score?.toFixed(2)}</span>
            </div>
            <table className="tbl"><tbody>
              {s.criteria.map((c, i) => (
                <tr key={i} style={{ cursor: 'default' }}>
                  <td style={{ width: '32%' }}>{c.name}</td>
                  <td className="r mono" style={{ width: 60, color: col(c.score), fontWeight: 600 }}>{c.score == null ? 'n/d' : c.score.toFixed(1)}</td>
                  <td className="co-sub" style={{ maxWidth: 'none' }}>{c.rationale}</td>
                </tr>
              ))}
            </tbody></table>
          </div>
        ))}
        {d.summary?.vjr_text && <div className="note">VJR: {d.summary.vjr_text}</div>}
        {sc.investors && sc.investors.length > 0 && (
          <div style={{ marginTop: 12 }}>
            <div className="panel-t" style={{ fontSize: 13 }}>Marquee GP Index{d.summary?.marquee_pts != null ? ` — ${d.summary.marquee_pts} pts → ${d.summary.marquee_score}/10` : ''}</div>
            <table className="tbl"><thead><tr><th>Investor</th><th>Tier</th><th>Role</th></tr></thead><tbody>
              {sc.investors.filter(x => !x.prior_round_only).map((x, i) => <tr key={i} style={{ cursor: 'default' }}><td>{x.name}</td><td className="mono">{x.tier}</td><td>{x.role ?? 'participant'}</td></tr>)}
            </tbody></table>
          </div>
        )}
        {sc.calibration && <div className="note" style={{ marginTop: 6 }}>Calibration: {sc.calibration}</div>}
      </div>
      {sc.weights_rationale && sc.weights_rationale.length > 0 && (
        <div className="panel">
          <div className="panel-t">Section weightings &amp; why</div>
          <table className="tbl"><thead><tr><th>Section</th><th className="r">Default</th><th className="r">This deal</th><th>Why</th></tr></thead><tbody>
            {sc.weights_rationale.map((w, i) => <tr key={i} style={{ cursor: 'default' }}><td>{w.section}</td><td className="r mono">{w.default}</td><td className="r mono">{w.deal}</td><td className="co-sub" style={{ maxWidth: 'none' }}>{w.why}</td></tr>)}
          </tbody></table>
        </div>
      )}
    </div>
  )
}

function ResearchTab({ d }: { d: DealDetail }) {
  const html = useMemo(() => (d.research ? marked.parse(d.research, { async: false }) as string : ''), [d.research])
  if (!d.research) return <div className="panel note">The research dossier appears here after the web-research stage.</div>
  return (
    <div>
      <div className="panel"><div className="md" dangerouslySetInnerHTML={{ __html: html }} /></div>
      {d.sources.length > 0 && (
        <div className="panel"><details><summary className="panel-t" style={{ cursor: 'pointer' }}>Sources ({d.sources.length})</summary>
          <ul style={{ paddingLeft: 18, marginTop: 6 }}>{d.sources.map(u => <li key={u} style={{ margin: '2px 0' }}><a href={u} target="_blank" rel="noreferrer">{u}</a></li>)}</ul>
        </details></div>
      )}
    </div>
  )
}

function FilesTab({ d, refetch }: { d: DealDetail; refetch: () => void }) {
  const [items, setItems] = useState<UploadItem[]>([])
  const [upd, setUpd] = useState(false)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<number | null>(null)
  const [digest, setDigest] = useState<string>('')
  const patchItem = (key: string, p: Partial<UploadItem>) => setItems(xs => xs.map(x => (x.key === key ? { ...x, ...p } : x)))

  async function upload() {
    setBusy(true)
    // a file with the same name as a missing / unreadable one goes back into that slot instead of becoming a duplicate
    const slots = new Map(d.files.filter(f => f.missing || f.status === 'error' || f.status === 'partial').map(f => [nameKey(f.name), f]))
    const fresh: UploadItem[] = []
    for (const it of items.filter(x => x.state !== 'done')) {
      const slot = slots.get(nameKey(it.file.name))
      if (!slot) { fresh.push(it); continue }
      slots.delete(nameKey(it.file.name))
      patchItem(it.key, { state: 'uploading', progress: 0, error: undefined })
      try {
        await replaceFile(d.id, slot.id, it.file, p => patchItem(it.key, { progress: p }))
        patchItem(it.key, { state: 'done', progress: 1 })
      } catch (e) { patchItem(it.key, { state: 'error', error: errorText(e) }) }
    }
    if (fresh.length) await uploadAll(d.id, fresh, patchItem)
    setBusy(false)
    setItems(xs => xs.filter(x => x.state !== 'done'))
    refetch()
  }
  async function download(f: DealFile) {
    const r = await api.get(`/deals/${d.id}/files/${f.id}/`, { responseType: 'blob', timeout: 0 })
    const url = URL.createObjectURL(r.data as Blob)
    const a = document.createElement('a'); a.href = url; a.download = f.name; a.click(); URL.revokeObjectURL(url)
  }
  async function del(f: DealFile) {
    if (!window.confirm(`Remove ${f.name}?`)) return
    await api.delete(`/deals/${d.id}/files/${f.id}/`); refetch()
  }
  async function show(f: DealFile) {
    if (open === f.id) { setOpen(null); return }
    const r = await api.get<{ digest: string }>(`/deals/${d.id}/files/${f.id}/?digest=1`)
    setDigest(r.data.digest); setOpen(f.id)
  }
  const undigested = d.files.filter(f => f.status !== 'digested').length
  const missing = d.files.filter(f => f.missing)
  const hasCim = d.files.some(f => f.doc_role === 'cim')
  async function setRole(f: DealFile, role: string) {
    await api.patch(`/deals/${d.id}/files/${f.id}/`, { doc_role: role }); refetch()
  }
  const [rep, setRep] = useState<Record<number, string>>({})   // per-file re-upload progress / result
  const [repMsg, setRepMsg] = useState<string | null>(null)
  async function reupload(f: DealFile, file: File) {
    setRep(r => ({ ...r, [f.id]: '0%' }))
    try {
      const out = await replaceFile(d.id, f.id, file, p => setRep(r => ({ ...r, [f.id]: `${Math.round(p * 100)}%` })))
      setRep(r => ({ ...r, [f.id]: out.kept_fact_sheet ? 'Restored · fact sheet kept' : 'Uploaded · will be read' }))
    } catch (e) { setRep(r => ({ ...r, [f.id]: `Failed: ${errorText(e)}` })) }
    refetch()
  }
  async function reuploadMany(list: FileList | null) {
    if (!list?.length) return
    const byExact = new Map(missing.map(f => [f.name.toLowerCase(), f]))
    const byKey = new Map(missing.map(f => [nameKey(f.name), f]))
    const extras: File[] = []
    let matched = 0
    for (const file of Array.from(list)) {
      const hit = byExact.get(file.name.toLowerCase()) ?? byKey.get(nameKey(file.name))
      if (hit) { matched++; byExact.delete(hit.name.toLowerCase()); byKey.delete(nameKey(hit.name)); await reupload(hit, file) }
      else extras.push(file)
    }
    if (extras.length && window.confirm(`${extras.length} file(s) did not match a missing file by name:\n${extras.map(x => x.name).join('\n')}\n\nAdd them to this deal as new files?`)) {
      const items = extras.map(f => ({ key: `${f.name}-${f.size}`, file: f, progress: 0, state: 'waiting' as const }))
      await uploadAll(d.id, items, () => {})
    }
    const left = missing.length - matched
    setRepMsg(`${matched} missing file(s) re-uploaded${left > 0 ? ` · ${left} still missing` : ''}.`)
    refetch()
  }
  async function freeSpace() {
    if (!window.confirm(`Delete the original files of ${d.name}? Fact sheets, research, scores and the memo are kept; re-analysis still works from the fact sheets.`)) return
    await api.post(`/deals/${d.id}/free-space/`); refetch()
  }

  return (
    <div>
      {d.files.length > 0 && !hasCim && (
        <div className="warn-box" style={{ marginBottom: 12 }}><b>No file is marked as the CIM.</b> Every headline fact is taken from the CIM and the other files are reconciled to it —
          set the right file to “CIM / information memorandum” in the Document type column before running the analysis.</div>
      )}
      {missing.length > 0 && (
        <div className="panel blocked">
          <div className="panel-t" style={{ color: 'var(--red)' }}>{missing.length} file{missing.length === 1 ? ' is' : 's are'} missing from storage</div>
          <div className="sub" style={{ color: 'var(--text)', marginBottom: 10 }}>The stored copies were lost (most likely a redeploy before a storage volume was attached). Re-upload the same files:
            they go back into their original place, and when the content is identical the existing fact sheet is kept, so nothing is re-read or re-charged.</div>
          {d.can_edit && <label className="btn btn-primary btn-sm" style={{ cursor: 'pointer' }}>
            Re-upload missing files…
            <input type="file" multiple hidden accept={d.meta.accepted.map(e => `.${e}`).join(',')} onChange={e => { void reuploadMany(e.target.files); e.target.value = '' }} />
          </label>}
          <span className="sub" style={{ marginLeft: 10 }}>Select several at once — they are matched to the missing files by name.</span>
          {repMsg && <div className="ok-box" style={{ marginTop: 10 }}>{repMsg}</div>}
        </div>
      )}
      {d.can_edit && (
        <div className="panel">
          <div className="panel-t">Add materials</div>
          <FilePicker meta={d.meta} items={items} setItems={setItems} disabled={busy} existing={d.files.length} />
          {items.some(x => x.state !== 'done') && (
            <div style={{ display: 'flex', gap: 10, marginTop: 10 }}>
              <button className="btn btn-primary btn-sm" onClick={upload} disabled={busy}>{busy ? 'Uploading…' : items.some(x => x.state === 'error') ? `Retry ${items.filter(x => x.state !== 'done').length} file(s)` : `Upload ${items.filter(x => x.state !== 'done').length} file(s)`}</button>
              <button className="btn btn-sm" onClick={() => setItems([])} disabled={busy}>Clear</button>
            </div>
          )}
          {d.files.some(f => !f.archived_at && f.has_digest) && (
            <div className="free-row">
              <span className="sub">Done with this deal? Delete the original files to free storage — fact sheets, research, scores and the memo are kept.</span>
              <button className="btn btn-sm" disabled={busy} onClick={() => void freeSpace()}>Free up {bytes(d.files.filter(f => !f.archived_at && f.has_digest).reduce((a, f) => a + f.size, 0))}</button>
            </div>
          )}
          {undigested > 0 && !items.length && (d.has_memo
            ? <div className="upd-cta"><div><b>{undigested} file{undigested === 1 ? '' : 's'} not yet in the memo.</b>
                <span className="sub"> Update reads only {undigested === 1 ? 'it' : 'them'}, works out what changed and rewrites only the affected sections.</span></div>
                <button className="btn btn-primary btn-sm" disabled={d.status === 'running' || d.status === 'queued'} onClick={() => setUpd(true)}>Update memo with {undigested === 1 ? 'this file' : `these ${undigested} files`}</button></div>
            : <div className="note" style={{ marginTop: 10 }}>{undigested} file(s) not yet read — press Run analysis to read them.</div>)}
          {d.has_memo && !undigested && !items.length && (
            <div className="note" style={{ marginTop: 10 }}>Adding a revised model, QoE or answers to the memo’s questions? Upload them here, then <b>Update memo</b> — only the new files are read and only what they change is rewritten.</div>
          )}
          {upd && <UpdateDialog d={d} onClose={() => { setUpd(false); refetch() }} />}
        </div>
      )}
      <div className="tbl-wrap">
        <table className="tbl">
          <thead><tr><th>File</th><th>Document type</th><th className="r">Size</th><th>Readability check</th><th>Status</th><th>Uploaded</th><th /></tr></thead>
          <tbody>
            {d.files.length === 0 && <tr><td colSpan={7} className="note" style={{ textAlign: 'center', padding: 30 }}>No files yet.</td></tr>}
            {d.files.map(f => (
              <Fragment key={f.id}>
                <tr style={{ cursor: 'default' }}>
                  <td><div className="co-name" style={{ fontWeight: 500 }}>{f.name}</div>{sameAs(f) && <span className="rf-same">identical to {sameAs(f)} — read once</span>}
                    {f.missing ? <div className="co-sub" style={{ color: 'var(--red)' }}>Stored copy missing — re-upload this file.</div>
                      : f.error && <div className="co-sub" style={{ color: 'var(--red)', maxWidth: 520 }}>{f.error.slice(0, 400)}</div>}
                    {rep[f.id] && <div className="co-sub" style={{ color: rep[f.id].startsWith('Failed') ? 'var(--red)' : 'var(--green)' }}>{rep[f.id]}</div>}</td>
                  <td>
                    <select className={`sel role-sel${f.doc_role === 'cim' ? ' is-cim' : ''}`} value={f.doc_role} disabled={!d.can_edit}
                      onChange={e => void setRole(f, e.target.value)} title={f.role_set_by_user ? 'Set by you' : 'Detected from the file name and content — change if wrong'}>
                      {d.meta.doc_roles.map(r => <option key={r.id} value={r.id}>{r.label}</option>)}
                    </select>
                  </td>
                  <td className="r note">{bytes(f.size)}</td>
                  <td style={{ maxWidth: 380 }}><Readable f={f} /></td>
                  <td>{f.archived_at ? <span className="badge badge-gray" title="Original deleted to free space; its fact sheet is kept">Original freed · fact sheet kept</span> : f.missing ? <span className="badge badge-red" title="The stored copy was lost — upload it again">File missing — re-upload</span> : f.status === 'digested' ? <span className="badge badge-green">✓ Read &amp; verified</span>
                    : f.status === 'digesting' ? <span className="badge badge-run"><span className="dot" />Reading</span>
                      : f.status === 'partial' ? <span className="badge badge-red">Partly unreadable</span>
                        : f.status === 'error' ? <span className="badge badge-red">Unreadable</span>
                          : <span className="badge badge-gray">Not read yet</span>}</td>
                  <td className="note">{ago(f.uploaded_at)}</td>
                  <td className="r" style={{ whiteSpace: 'nowrap' }}>
                    {f.has_digest && <button className="btn btn-sm btn-ghost" onClick={() => void show(f)}>{open === f.id ? 'Hide' : 'Fact sheet'}</button>}
                    {d.can_edit && (f.missing || f.status === 'error' || f.status === 'partial') && (
                      <label className="btn btn-sm" style={{ cursor: 'pointer' }} title="Upload this file again into the same slot">
                        Re-upload
                        <input type="file" hidden accept={d.meta.accepted.map(e => `.${e}`).join(',')} onChange={e => { const x = e.target.files?.[0]; if (x) void reupload(f, x); e.target.value = '' }} />
                      </label>
                    )}
                    {!f.archived_at && !f.missing && <button className="btn btn-sm btn-ghost" onClick={() => void download(f)}>Download</button>}
                    {d.can_edit && <button className="btn btn-sm btn-ghost btn-danger" onClick={() => void del(f)}>Remove</button>}
                  </td>
                </tr>
                {open === f.id && <tr><td colSpan={7} style={{ background: 'var(--surface2)' }}><div className="md" dangerouslySetInnerHTML={{ __html: marked.parse(digest, { async: false }) as string }} /></td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function RunsTab({ d }: { d: DealDetail }) {
  if (!d.jobs.length) return <div className="panel note">No analysis runs yet.</div>
  return (
    <div className="tbl-wrap">
      <table className="tbl">
        <thead><tr><th>Started</th><th>Model</th><th>Status</th><th className="r">Searches</th><th className="r">Tokens in / out</th><th className="r">Cost</th><th>Notes</th></tr></thead>
        <tbody>
          {d.jobs.map(j => (
            <tr key={j.id} style={{ cursor: 'default' }}>
              <td className="note">{ago(j.created_at)}</td><td className="mono">{j.model}</td>
              <td>{j.status === 'done' ? <span className="badge badge-green">Done</span> : j.status === 'error' ? <span className="badge badge-red" title={j.error}>{j.error === 'Cancelled' ? 'Cancelled' : 'Error'}</span> : <span className="badge badge-run">{j.status}</span>}</td>
              <td className="r mono">{j.searches}</td>
              <td className="r mono">{(j.input_tokens / 1000).toFixed(0)}k / {(j.output_tokens / 1000).toFixed(0)}k</td>
              <td className="r mono">${j.cost.toFixed(2)}</td>
              <td className="co-sub">{j.instructions || (j.error && j.error !== 'Cancelled' ? j.error.slice(0, 160) : '')}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="note" style={{ padding: '8px 12px' }}>Total spend on this deal: ${d.total_cost.toFixed(2)}</div>
    </div>
  )
}

function RerunDialog({ d, onClose, onDone }: { d: DealDetail; onClose: () => void; onDone: () => void }) {
  const [model, setModel] = useState(d.jobs[0]?.model || d.meta.default_model)
  const [instructions, setInstructions] = useState('')
  const [redigest, setRedigest] = useState(false)
  const [items, setItems] = useState<UploadItem[]>([])
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const patchItem = (key: string, p: Partial<UploadItem>) => setItems(xs => xs.map(x => (x.key === key ? { ...x, ...p } : x)))
  const fresh = !d.has_memo || d.legacy
  async function go2() {
    setErr(null)
    try {
      const pending = items.filter(x => x.state !== 'done')
      if (pending.length) {
        setBusy(`Uploading and checking ${pending.length} file(s)…`)
        const r = await uploadAll(d.id, items, patchItem)
        if (r.failed) {   // never start with a file that failed its readability check
          setErr(rejectedText(r.rejected))
          setBusy(null); return
        }
      }
      setBusy('Starting…')
      await startAnalysis(d.id, { model, instructions, redigest }); onDone()
    } catch (e) { setErr(errorText(e)); setBusy(null) }
  }
  return (
    <div className="overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal" style={{ maxWidth: 680 }}>
        <div className="modal-h"><div className="grow"><div className="eyebrow">{fresh ? 'Run the analysis from scratch' : 'Re-analyse'}</div><div className="h1" style={{ fontSize: 19 }}>{d.name}</div></div>
          <button className="x" onClick={onClose}>✕</button></div>
        <div className="modal-b">
          <div className="field">
            <label className="lbl">Data-room files</label>
            <div className="sub" style={{ marginBottom: 6 }}>{d.files.length ? `${d.files.length} file(s) already on this deal — add any new ones here.` : 'None yet — drop in the IM, model, QoE and other materials, or run on public information only.'}</div>
            <FilePicker meta={d.meta} items={items} setItems={setItems} disabled={!!busy} existing={d.files.length} />
          </div>
          <div className="field">
            <label className="lbl" htmlFor="rr-model">Model</label>
            <select id="rr-model" className="sel" style={{ width: '100%' }} value={model} onChange={e => setModel(e.target.value)}>
              {d.meta.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select>
          </div>
          <div className="field">
            <label className="lbl" htmlFor="rr-ins">Your rationale / steer for this run (optional)</label>
            <textarea id="rr-ins" className="inp" rows={5} value={instructions} onChange={e => setInstructions(e.target.value)}
              placeholder="e.g. Management confirmed organic growth was 7% not 2% (see QoE p.14) — rescore Business Quality. Treat leverage as 4.5x after the equity cure. Focus the gates on customer concentration." />
          </div>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5, cursor: 'pointer' }}>
            <input type="checkbox" checked={redigest} onChange={e => setRedigest(e.target.checked)} />
            Re-read every file from scratch (otherwise only new files are read)
          </label>
          {err && <div className="err-box" style={{ marginTop: 10 }}>{err}</div>}
          {!busy && items.some(x => x.state === 'error') && (
            <button className="btn btn-sm" style={{ marginTop: 8 }} onClick={() => setItems(xs => xs.filter(x => x.state !== 'error'))}>
              Continue without the rejected file{items.filter(x => x.state === 'error').length === 1 ? '' : 's'}</button>
          )}
          {(d.ev || d.multiple || d.leverage || d.sponsor || d.facts?.length > 0) && (
            <div className="note rr-replace">ⓘ The headline figures — {[d.ev && `EV ${d.ev}`, d.multiple && `multiple ${d.multiple}`, d.leverage && `leverage ${d.leverage}`, d.sponsor && `sponsor ${d.sponsor}`].filter(Boolean).join(', ') || 'EV, multiple, leverage, sponsor'} and the key facts — will be replaced by what this run finds in the latest materials. The run log lists every change.</div>
          )}
        </div>
        <div className="modal-f"><div className="grow" /><button className="btn" onClick={onClose} disabled={!!busy}>Cancel</button>
          <button className="btn btn-primary" onClick={go2} disabled={!!busy}>{busy ?? (items.length || d.files.length ? 'Run analysis →' : 'Run — public info only →')}</button></div>
      </div>
    </div>
  )
}

function EditDialog({ d, onClose, onSave }: { d: DealDetail; onClose: () => void; onSave: (b: Partial<DealDetail>) => Promise<void> }) {
  const [f, setF] = useState({ name: d.name, website: d.website, sponsor: d.sponsor, sector: d.sector, ev: d.ev, multiple: d.multiple, leverage: d.leverage, one_liner: d.one_liner, notes: d.notes })
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setF(s => ({ ...s, [k]: e.target.value }))
  const fld = (k: keyof typeof f, l: string, ph = '') => (
    <div className="field"><label className="lbl">{l}</label><input className="inp" value={f[k]} onChange={set(k)} placeholder={ph} /></div>
  )
  return (
    <div className="overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal" style={{ maxWidth: 640 }}>
        <div className="modal-h"><div className="grow"><div className="eyebrow">Edit details</div><div className="h1" style={{ fontSize: 19 }}>{d.name}</div></div>
          <button className="x" onClick={onClose}>✕</button></div>
        <div className="modal-b">
          <div className="grid2">{fld('name', 'Name')}{fld('website', 'Website', 'company.com')}</div>
          <div className="grid2">{fld('sponsor', 'Sponsor / round')}{fld('sector', 'Sector')}</div>
          <div className="grid2">{fld('ev', 'EV / post-money')}{fld('multiple', 'Multiple')}</div>
          <div className="grid2">{fld('leverage', 'Leverage')}{fld('one_liner', 'One-liner')}</div>
          <div className="field"><label className="lbl">Terms &amp; notes (fed to the next analysis)</label><textarea className="inp" rows={3} value={f.notes} onChange={set('notes')} /></div>
        </div>
        <div className="modal-f"><div className="grow" /><button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" disabled={busy || !f.name.trim()} onClick={async () => { setBusy(true); await onSave(f); setBusy(false) }}>Save</button></div>
      </div>
    </div>
  )
}

function Readable({ f }: { f: DealFile }) {
  const r = f.readability as Partial<import('../types').Readability>
  const c = f.coverage as Partial<import('../types').Coverage>
  return (
    <div className="sub" style={{ color: 'var(--text)' }}>
      {r?.summary ? <div>{r.status === 'warn' ? '⚠ ' : ''}{r.summary}</div> : <div className="note">checked when read</div>}
      {r?.notes?.map((n, i) => <div key={i} className="note">{n}</div>)}
      {c?.parts ? <div className={c.failed?.length ? '' : 'note'} style={c.failed?.length ? { color: 'var(--red)' } : undefined}>
        Read {c.ok}/{c.parts} part{c.parts > 1 ? 's' : ''}{c.failed?.length ? ` — not read: ${c.failed.map(x => x.label).join(', ')}` : ' — all verified'}
      </div> : null}
    </div>
  )
}

/** A file only blocks the analysis if it still has to be read and can't be: unreadable, partly read, or its stored copy is gone. */
const needsFix = (f: DealFile) => f.status === 'error' || f.status === 'partial' || (f.missing && f.status !== 'digested')

function FilesStatus({ d, onRun, onDone }: { d: DealDetail; onRun: () => void; onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null)
  const [busyF, setBusyF] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const fix = d.files.filter(needsFix)
  const ready = d.files.filter(f => !needsFix(f))
  const toRead = ready.filter(f => f.status !== 'digested' && !f.archived_at).length
  const job = d.jobs[0]
  async function again(f: DealFile, file: File) {
    setBusyF(f.id); setErr(null)
    try { await replaceFile(d.id, f.id, file) } catch (e) { setErr(errorText(e)) }
    setBusyF(null); onDone()
  }
  async function remove(f: DealFile) {
    if (!window.confirm(`Remove ${f.name} from this deal?`)) return
    await api.delete(`/deals/${d.id}/files/${f.id}/`); onDone()
  }
  const [adding, setAdding] = useState<string | null>(null)
  const [addErr, setAddErr] = useState<string | null>(null)
  async function addFiles(list: FileList | null) {
    if (!list?.length) return
    setAddErr(null)
    const its: UploadItem[] = Array.from(list).map(f => ({ key: `${f.name}-${f.size}-${f.lastModified}`, file: f, progress: 0, state: 'waiting' }))
    setAdding(`Uploading ${its.length}…`)
    const r = await uploadAll(d.id, its, () => {})
    setAdding(null)
    if (r.failed) setAddErr(rejectedText(r.rejected))
    onDone()
  }
  async function runWithout() {
    if (!window.confirm(`Run without ${fix.length === 1 ? fix[0].name : `these ${fix.length} files`}? The memo will state what was not read.`)) return
    setBusy(true); setErr(null)
    try {
      if (job?.mode === 'update' && d.has_memo) await api.post(`/deals/${d.id}/update/`, { model: job.model, allow_partial: true })
      else await startAnalysis(d.id, { model: job?.model, instructions: job?.instructions, allow_partial: true })
      onDone()
    }
    catch (e) { setErr(errorText(e)) }
    setBusy(false)
  }
  const ok = fix.length === 0
  const missing = fix.filter(f => f.missing).length
  const [upd, setUpd] = useState(false)
  const quick = ok && d.has_memo && toRead > 0              // new files on a deal with a memo → the quick update path
  const canRetry = !ok && missing === 0          // read failures (not lost files) are re-read on the next run
  return (
    <div className={`panel fstat ${ok ? 'ok' : 'warn'}`}>
      <div className="fstat-h">
        <div>
          <div className="fstat-t">{ready.length} of {d.files.length} files ready{ok ? '' : ` · ${fix.length} need${fix.length === 1 ? 's' : ''} attention`}</div>
          <div className="sub">{ok
            ? (quick ? `${toRead} new file(s) not yet in the memo. Update reads only them and rewrites only what they change (a few dollars); a full re-run redoes the research, scoring and the whole memo.`
              : toRead ? `${toRead} new file(s) will be read and verified first; ${ready.length - toRead} already read are reused.` : 'All files are read and verified — re-running reuses them, so only research, scoring and the memo are redone.')
            : canRetry ? `Re-read ${fix.length === 1 ? 'this file' : `these ${fix.length} files`} and run, or re-upload / remove them. Nothing is researched or scored until every file is read.`
            : 'Re-upload or remove the missing files, or run without them. Nothing is researched or scored until every file is read.'}</div>
        </div>
        <div className="grow" />
        {d.can_edit && quick && <button className="btn btn-primary" onClick={() => setUpd(true)} disabled={!d.meta.api_key_set}
          title="Reads only the new files and rewrites only what they change">Update memo with {toRead} new file{toRead === 1 ? '' : 's'}</button>}
        {d.can_edit && <button className={`btn ${quick ? '' : 'btn-primary'}`} onClick={onRun} disabled={!(ok || canRetry) || !d.meta.api_key_set}>{canRetry ? `Re-read ${fix.length} file${fix.length === 1 ? '' : 's'} & run` : d.has_memo ? (quick ? 'Full re-run' : 'Re-run analysis') : 'Run analysis'}</button>}
      </div>
      <div className="fstat-list">
        {d.files.map(f => {
          const bad = needsFix(f)
          return (
            <div key={f.id} className={`fstat-row${bad ? ' bad' : ''}`}>
              <span className="fstat-ic">{bad ? '!' : '✓'}</span>
              <span className="fstat-name" title={f.name}>{f.name}</span>
              <span className={`badge ${f.doc_role === 'cim' ? 'badge-buyout' : 'badge-gray'}`}>{f.doc_role_label}</span>
              <span className="sub fstat-why">{bad ? (f.missing ? 'Stored copy missing — re-upload' : (f.error || 'Unreadable').slice(0, 140))
                : f.status === 'digested' ? (f.pages ? `${f.pages} pages read` : 'Read') : 'Will be read on the next run'}</span>
              {bad && d.can_edit && <>
                <label className="btn btn-sm" style={{ cursor: 'pointer' }}>{busyF === f.id ? 'Uploading…' : 'Re-upload'}
                  <input type="file" hidden accept={d.meta.accepted.map(e => `.${e}`).join(',')} onChange={e => { const x = e.target.files?.[0]; if (x) void again(f, x); e.target.value = '' }} />
                </label>
                <button className="btn btn-sm btn-ghost btn-danger" onClick={() => void remove(f)}>Remove</button>
              </>}
            </div>
          )
        })}
      </div>
      {upd && <UpdateDialog d={d} onClose={() => { setUpd(false); onDone() }} />}
      {err && <div className="err-box" style={{ marginTop: 8 }}>{err}</div>}
      {d.can_edit && (
        <div className="fstat-add">
          <label className="btn btn-sm" style={{ cursor: 'pointer' }}>{adding ?? 'Add files…'}
            <input type="file" multiple hidden onChange={e => { void addFiles(e.target.files); e.target.value = '' }} />
          </label>
          <span className="sub">Add more materials or a readable copy of a rejected file — each is checked on upload.</span>
        </div>
      )}
      {addErr && <div className="err-box" style={{ marginTop: 8 }}>{addErr}</div>}
      {!ok && d.can_edit && ready.some(f => f.status === 'digested') && (
        <button className="btn btn-sm btn-ghost" style={{ marginTop: 8 }} disabled={busy} onClick={() => void runWithout()}>Run without the files that need attention</button>
      )}
    </div>
  )
}

function RiskTab({ d }: { d: DealDetail }) {
  const r = d.risk_items || {}
  const [full, setFull] = useState(false)
  const html = useMemo(() => (d.risk_review ? marked.parse(d.risk_review, { async: false }) as string : ''), [d.risk_review])
  if (!d.risk_review) return <div className="panel note">The independent risk review appears here after the analysis runs. It looks beyond the seller and sponsor materials — sector track record, macro, competition, regulation — for risks the CIM understates or leaves out.</div>
  const sev = (x?: string) => (x === 'HIGH' ? 'badge-red' : x === 'MEDIUM' ? 'badge-buyout' : 'badge-gray')
  const FOUND: Record<string, string> = { sponsor: 'Flagged by the sponsor', materials: 'Found in the materials', independent: 'Found by the independent review' }
  const cim = (x?: string) => (x === 'n/a' ? <span className="badge badge-gray">No data room</span> : x === 'no' ? <span className="badge badge-red">Not in CIM</span> : x === 'understated' ? <span className="badge badge-buyout">Understated</span> : <span className="badge badge-gray">In CIM</span>)
  const out = (x?: string) => (/bankrupt|restruct|loss|write/i.test(x || '') ? 'badge-red' : /good/i.test(x || '') ? 'badge-green' : 'badge-gray')
  return (
    <div>
      {r.theme_verdict && <div className="panel verdict-panel"><div className="kpi-lbl">Sub-sector verdict</div><div style={{ fontSize: 14, color: 'var(--navy)', fontWeight: 600, marginTop: 4 }}>{r.theme_verdict}</div></div>}
      {r.risks && r.risks.length > 0 && (
        <div className="panel">
          <div className="panel-t">Material risks — ranked</div>
          <div className="sub" style={{ marginBottom: 8 }}>{r.risks.every(x => x.in_cim === 'n/a') ? 'Researched independently on the web — no data room for this deal.'
            : `${r.risks.filter(x => x.in_cim === 'no' || x.in_cim === 'understated').length} of ${r.risks.length} are not disclosed or are understated in the seller / sponsor materials.`}</div>
          <table className="tbl"><thead><tr><th>Risk</th><th>Severity</th><th>Likelihood</th><th>Materials</th><th>Mitigant · diligence question</th></tr></thead><tbody>
            {r.risks.map((x, i) => (
              <tr key={i} style={{ cursor: 'default' }}>
                <td style={{ maxWidth: 420 }}><div className="nm" style={{ fontSize: 12.5 }}>{x.risk}</div>
                  <div className="co-sub" style={{ maxWidth: 'none' }}>{x.why}{x.source && /^https?:/.test(x.source) && <> · <a href={x.source} target="_blank" rel="noreferrer">source</a></>}{x.source && !/^https?:/.test(x.source) && <> · {x.source}</>}</div>
                  <div className="sub">{[x.flagged_by && FOUND[x.flagged_by], x.category, x.order && `${x.order}-order`].filter(Boolean).join(' · ')}</div></td>
                <td><span className={`badge ${sev(x.severity)}`}>{x.severity}</span></td>
                <td><span className={`badge ${sev(x.likelihood)}`}>{x.likelihood}</span></td>
                <td>{cim(x.in_cim)}</td>
                <td className="co-sub" style={{ maxWidth: 320 }}>{x.mitigant}{x.diligence && <div style={{ marginTop: 3, color: 'var(--navy)' }}>Ask: {x.diligence}</div>}</td>
              </tr>
            ))}
          </tbody></table>
        </div>
      )}
      {r.track_record && r.track_record.length > 0 && (
        <div className="panel">
          <div className="panel-t">How sponsors have fared in this sub-sector</div>
          <table className="tbl"><thead><tr><th>Deal</th><th>Sponsor</th><th>Years</th><th>Outcome</th><th>Lesson</th></tr></thead><tbody>
            {r.track_record.map((x, i) => (
              <tr key={i} style={{ cursor: 'default' }}>
                <td className="nm" style={{ fontSize: 12.5 }}>{x.source ? <a href={x.source} target="_blank" rel="noreferrer">{x.deal}</a> : x.deal}</td>
                <td className="cell-sm">{x.sponsor}</td><td className="sub">{x.years}</td>
                <td><span className={`badge ${out(x.outcome)}`}>{x.outcome}</span></td>
                <td className="co-sub" style={{ maxWidth: 380 }}>{x.lesson}</td>
              </tr>
            ))}
          </tbody></table>
        </div>
      )}
      {r.reconciliation && r.reconciliation.length > 0 && (
        <div className="panel">
          <div className="panel-t">CIM reconciliation</div>
          <table className="tbl"><thead><tr><th>Metric</th><th>CIM</th><th>Other documents</th><th>Gap</th><th>Comment</th></tr></thead><tbody>
            {r.reconciliation.map((x, i) => <tr key={i} style={{ cursor: 'default' }}><td className="nm" style={{ fontSize: 12.5 }}>{x.metric}</td><td className="mono">{x.cim}</td><td className="cell-sm">{x.other}</td><td className="mono">{x.gap}</td><td className="co-sub" style={{ maxWidth: 360 }}>{x.comment}</td></tr>)}
          </tbody></table>
        </div>
      )}
      <div className="panel">
        <button className="btn btn-sm" onClick={() => setFull(f => !f)}>{full ? 'Hide' : 'Show'} the full written review</button>
        {full && <div className="md" style={{ marginTop: 12 }} dangerouslySetInnerHTML={{ __html: html }} />}
      </div>
    </div>
  )
}
