import { useState } from 'react'

/** What changed between memo versions — on the website only, never inside the memo (deal lead, 23-Dec-26). */
export interface Theme { title: string; effect: 'positive' | 'negative' | 'mixed' | 'neutral'; summary: string; sections: string[]; comment_ids: number[] }
export interface Changes {
  first?: boolean; prev_version?: number; headline?: string; themes?: Theme[]
  trigger?: { mode: string; comments: { id: number; text: string; quote: string; section: string; by: string }[]; files: string[]; instructions: string }
  score?: { before: number; after: number; delta: number; band_before?: string; band_after?: string }
  section_scores?: { section: string; before: number; after: number; delta: number }[]
  net_returns?: { case?: string; moic_before: number | null; moic_after: number | null; irr_before: number | null; irr_after: number | null; on_adcg_terms?: boolean; materials_moic?: number | null; materials_irr?: number | null }
  facts?: { fact: string; before: string | null; after: string | null }[]
  sections?: { section: string; kind: 'rewritten' | 'added' | 'removed'; pct: number }[]
  checks?: { section: string; issue: string; fix?: string; fixed: boolean; by: 'app' | 'review' }[]
}
export interface VersionLite { id: number; number: number; created_at: string; adcg_score: number | null; band: string; changes?: Changes }

const x = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(2)}×`)
const pc = (v: number | null | undefined) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`)
const sign = (v: number) => (v > 0 ? `+${v.toFixed(2)}` : v.toFixed(2))
const when = (iso: string) => new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
const EFFECT: Record<string, string> = { positive: 'Positive', negative: 'Negative', mixed: 'Mixed', neutral: 'Neutral' }
const MODE: Record<string, string> = { revise: 'Revised from comments', update: 'Updated with new files', full: 'Full re-run', repair: 'Structure repaired by the app' }

export function triggerText(c: Changes): string {
  const t = c.trigger
  if (!t) return ''
  const bits = [MODE[t.mode] ?? 'New version']
  if (t.comments?.length) bits.push(`${t.comments.length} comment${t.comments.length === 1 ? '' : 's'}`)
  if (t.files?.length) bits.push(`${t.files.length} new file${t.files.length === 1 ? '' : 's'}`)
  return bits.join(' · ')
}

/** One version's change briefing. `onJump(section)` scrolls the memo to that section. */
export function ChangeCard({ v, onJump, compact, onClose }: { v: VersionLite; onJump?: (section: string) => void; compact?: boolean; onClose?: () => void }) {
  const c = v.changes || {}
  const [more, setMore] = useState(!compact)
  if (c.first || !c.prev_version) return null
  const byId = new Map((c.trigger?.comments ?? []).map(k => [k.id, k]))
  const s = c.score
  const r = c.net_returns
  const moved = (c.section_scores ?? []).filter(q => Math.abs(q.delta) >= 0.05)
  const rew = (c.sections ?? []).filter(q => q.kind !== 'removed')
  const Jump = ({ sec }: { sec: string }) => onJump
    ? <button className="wc-sec" onClick={() => onJump(sec)} title="Show this section in the memo">{sec} ↗</button>
    : <span className="wc-sec">{sec}</span>
  return (
    <div className={`wc${compact ? ' wc-compact' : ''}`}>
      <div className="wc-top">
        <div>
          <div className="wc-eyebrow">What changed in v{v.number} <span>vs v{c.prev_version} · {when(v.created_at)} · {triggerText(c)}</span></div>
          {c.headline && <div className="wc-head">{c.headline}</div>}
        </div>
        {onClose && <button className="wc-x" onClick={onClose} aria-label="Hide">✕</button>}
      </div>

      <div className="wc-kpis">
        {s && <div className={`wc-kpi ${s.delta > 0.005 ? 'up' : s.delta < -0.005 ? 'down' : ''}`}>
          <span>ADCG score</span><b>{s.before.toFixed(2)} → {s.after.toFixed(2)}</b>
          <i>{Math.abs(s.delta) < 0.005 ? 'unchanged' : sign(s.delta)}{s.band_before && s.band_after && s.band_before !== s.band_after ? ` · ${s.band_before} → ${s.band_after}` : ''}</i></div>}
        {r && <div className={`wc-kpi ${(r.moic_after ?? 0) > (r.moic_before ?? 0) ? 'up' : (r.moic_after ?? 0) < (r.moic_before ?? 0) ? 'down' : ''}`}>
          <span>Net returns{r.on_adcg_terms ? ' to ADCG' : ''}{r.case ? ` · ${r.case}` : ''}</span>
          <b>{x(r.moic_before)} / {pc(r.irr_before)} → {x(r.moic_after)} / {pc(r.irr_after)}</b>
          <i>{r.on_adcg_terms && r.materials_moic != null ? `materials: ${x(r.materials_moic)} / ${pc(r.materials_irr)}` : 'as the materials state them'}</i></div>}
        {moved.length > 0 && <div className="wc-kpi wide"><span>Section scores</span>
          <div className="wc-moves">{moved.map(q => <em key={q.section} className={q.delta > 0 ? 'up' : 'down'}>{q.section} {q.before.toFixed(1)} → {q.after.toFixed(1)}</em>)}</div></div>}
        {(c.checks ?? []).length > 0 && <div className="wc-kpi"><span>Quality check</span><b>{(c.checks ?? []).filter(k => k.fixed).length} of {(c.checks ?? []).length} fixed</b><i>see details</i></div>}
        {rew.length > 0 && <div className="wc-kpi"><span>Memo sections</span><b>{rew.length} rewritten</b><i>{(c.sections ?? []).length - rew.length ? `${(c.sections ?? []).length - rew.length} removed` : 'see below'}</i></div>}
      </div>

      {(c.themes ?? []).length > 0 && (
        <div className="wc-themes">
          {(c.themes ?? []).map((t, i) => (
            <div key={i} className={`wc-theme ${t.effect}`}>
              <div className="wc-theme-h"><b>{t.title}</b><span className={`wc-eff ${t.effect}`}>{EFFECT[t.effect]}</span></div>
              <div className="wc-theme-s">{t.summary}</div>
              {(t.sections.length > 0 || t.comment_ids.length > 0) && <div className="wc-theme-f">
                {t.sections.map(sec => <Jump key={sec} sec={sec} />)}
                {t.comment_ids.filter(id => byId.has(id)).map(id => <span key={id} className="wc-com" title={byId.get(id)!.text}>“{byId.get(id)!.text.slice(0, 70)}{byId.get(id)!.text.length > 70 ? '…' : ''}”</span>)}
              </div>}
            </div>
          ))}
        </div>
      )}

      {compact && <button className="wc-more" onClick={() => setMore(m => !m)}>{more ? 'Hide details' : 'Every section, figure and comment →'}</button>}
      {more && (
        <div className="wc-detail">
          {rew.length > 0 && <div className="wc-block"><div className="wc-lbl">Sections rewritten</div>
            <div className="wc-chips">{(c.sections ?? []).map(q => (
              <span key={q.section} className={`wc-chip ${q.kind}`}>
                {onJump && q.kind !== 'removed' ? <button onClick={() => onJump(q.section)}>{q.section} ↗</button> : q.section}
                <i>{q.kind === 'rewritten' ? `${Math.max(1, q.pct)}% changed` : q.kind}</i></span>))}</div></div>}
          {(c.checks ?? []).length > 0 && <div className="wc-block"><div className="wc-lbl">Quality check — caught before the memo was saved</div>
            <ul className="wc-checks">{c.checks!.map((k, i) => <li key={i} className={k.fixed ? 'ok' : 'open'}>
              <b>{k.fixed ? '✓' : '!'}</b> {onJump ? <button className="wc-sec" onClick={() => onJump(k.section)}>{k.section} ↗</button> : <span className="wc-sec">{k.section}</span>} {k.issue}{!k.fixed && ' — not fixed automatically, check this'}</li>)}</ul></div>}
          {(c.facts ?? []).length > 0 && <div className="wc-block"><div className="wc-lbl">Headline figures</div>
            <table className="wc-t"><tbody>{(c.facts ?? []).map(f => <tr key={f.fact}><td>{f.fact}</td><td className="muted">{f.before ?? '—'}</td><td>→</td><td><b>{f.after ?? '—'}</b></td></tr>)}</tbody></table></div>}
          {(c.trigger?.comments ?? []).length > 0 && <div className="wc-block"><div className="wc-lbl">Comments applied</div>
            <ol className="wc-coms">{c.trigger!.comments.map(k => <li key={k.id}>{k.quote && <q>{k.quote.slice(0, 140)}</q>}{k.text}{k.by && <span> — {k.by}</span>}</li>)}</ol></div>}
          {(c.trigger?.files ?? []).length > 0 && <div className="wc-block"><div className="wc-lbl">New files</div>
            <div className="wc-chips">{c.trigger!.files.map(f => <span key={f} className="wc-chip">{f}</span>)}</div></div>}
        </div>
      )}
    </div>
  )
}

/** The whole timeline (deal tab "What changed"). */
export function ChangesTimeline({ versions, onJump }: { versions: VersionLite[]; onJump: (versionId: number, section: string) => void }) {
  const withChanges = versions.filter(v => v.changes && !v.changes.first && v.changes.prev_version)
  if (!versions.length) return <div className="panel empty">No memo yet — the change history starts with the second version.</div>
  return (
    <div>
      <div className="wc-intro">
        <div className="kpi-lbl" style={{ color: 'var(--gold)' }}>Every new version, in brief</div>
        <div className="qa-title" style={{ fontSize: 24 }}>What changed</div>
        <div className="qa-lead">Each time comments, new files or a re-run produce a new memo, this shows how the score and the net returns
          moved, which themes drove it (and whether for better or worse), and which sections were rewritten — click a section to open it.</div>
      </div>
      {withChanges.length === 0 && <div className="panel note">Only one memo version so far ({versions.length ? `v${versions[0].number}` : ''}). The next revision, update or re-run will appear here.</div>}
      {withChanges.map(v => <ChangeCard key={v.id} v={v} onJump={s => onJump(v.id, s)} />)}
      {versions.length > 0 && <div className="wc-origin">v{versions[versions.length - 1].number} — first memo, {when(versions[versions.length - 1].created_at)}
        {versions[versions.length - 1].adcg_score != null && <> · ADCG {versions[versions.length - 1].adcg_score!.toFixed(2)}</>}</div>}
    </div>
  )
}

/** Scroll the memo frame to a section heading and flash it. */
export function jumpInFrame(frame: HTMLIFrameElement | null, section: string): boolean {
  const doc = frame?.contentDocument
  if (!doc) return false
  const norm = (s: string) => s.replace(/\s+/g, ' ').replace(/&amp;/g, '&').trim().toLowerCase()
  const want = norm(section)
  const num = /^([IVX]+\.\d+|\d+|[IVX]+)\s*·/i.exec(section)?.[1]
  const hs = Array.from(doc.querySelectorAll('h2'))
  const h = hs.find(e => norm(e.textContent || '') === want) ?? (num ? hs.find(e => norm(e.textContent || '').startsWith(num.toLowerCase() + ' ·')) : undefined)
    ?? hs.find(e => norm(e.textContent || '').includes(want.slice(0, 24)))
  if (!h) return false
  frame!.scrollIntoView({ behavior: 'smooth', block: 'start' })
  h.scrollIntoView({ behavior: 'smooth', block: 'start' })
  const el = h as HTMLElement
  const old = el.style.cssText
  el.style.cssText = old + ';background:#fff3c4;box-shadow:0 0 0 6px #fff3c4;transition:background 1.2s'
  setTimeout(() => { el.style.cssText = old }, 2200)
  return true
}
