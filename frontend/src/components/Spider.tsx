import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'

/** The deal at a glance — framework sections as a spider chart (shape only, no numbers) + one note per axis. */
export interface Axis { name: string; label: string; value: number; note: string; r?: number; peer_r?: number; rank?: 'strongest' | 'middle' | 'weakest'; vs_pipeline?: string; n_peers?: number }
export interface Snapshot {
  overall: number | null; band: string; sections: { name: string; weight: number | null; score: number | null }[]
  spider: Axis[]; returns: { name: string; level?: string; gross_moic: number | null; gross_irr: number | null; net_moic_materials: number | null; net_irr_materials: number | null; adcg_net_moic?: number; adcg_net_irr?: number | null }[]
  adcg_terms: boolean; facts: { k: string; v: string; src?: string }[]; memo_version: number | null
  pros: { title: string; text: string }[]; cons: { title: string; text: string }[]; risks: { title: string; text: string }[]
}

export function useSnapshot(id: string, key: unknown) {
  return useQuery({ queryKey: ['snapshot', id, key], queryFn: async () => (await api.get<Snapshot>(`/deals/${id}/snapshot/`)).data, staleTime: 0 })
}

const wrap = (t: string, n: number) => {
  const out: string[] = []; let cur = ''
  for (const w of (t || '').split(/\s+/)) {
    if (cur && (cur + ' ' + w).length > n) { out.push(cur); cur = w } else cur = (cur ? cur + ' ' : '') + w
  }
  if (cur) out.push(cur)
  return out.slice(0, 3)
}
const RANK: Record<string, string> = { strongest: '#2f8f5b', middle: '#c8952b', weakest: '#b9473f' }
const dot = (a: Axis) => RANK[a.rank || 'middle'] || '#c8952b'

export function SpiderChart({ axes, size = 460, notes = true }: { axes: Axis[]; size?: number; notes?: boolean }) {
  const [hover, setHover] = useState<number | null>(null)
  if (!axes || axes.length < 3) return null
  const W = size + (notes ? 300 : 120), H = size, cx = W / 2, cy = H / 2 + 4, R = size * 0.33, n = axes.length
  const ang = (i: number) => -Math.PI / 2 + (2 * Math.PI * i) / n
  const pt = (i: number, r: number): [number, number] => [cx + r * Math.cos(ang(i)), cy + r * Math.sin(ang(i))]
  const val = (a: Axis) => (typeof a.r === 'number' ? a.r : Math.max(0.04, Math.min(1, a.value / 10)))
  const hasPeer = axes.every(a => typeof a.peer_r === 'number')
  const peer = hasPeer ? axes.map((a, i) => pt(i, R * (a.peer_r as number)).map(v => v.toFixed(1)).join(',')).join(' ') : ''
  const ring = (k: number) => axes.map((_, i) => pt(i, R * k).map(v => v.toFixed(1)).join(',')).join(' ')
  const shape = axes.map((a, i) => pt(i, R * val(a)).map(v => v.toFixed(1)).join(',')).join(' ')
  return (
    <svg className="spider-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Deal profile across the framework sections">
      <defs>
        <radialGradient id="sp-fill" cx="50%" cy="50%" r="60%"><stop offset="0%" stopColor="#e9c86b" stopOpacity="0.55" /><stop offset="100%" stopColor="#b8923a" stopOpacity="0.28" /></radialGradient>
      </defs>
      {[0.25, 0.5, 0.75, 1].map(k => <polygon key={k} points={ring(k)} fill={k === 1 ? '#faf7ef' : 'none'} stroke="#e2dccb" strokeWidth={k === 1 ? 1.2 : 0.8} />)}
      {axes.map((_, i) => { const [x, y] = pt(i, R); return <line key={i} x1={cx} y1={cy} x2={x} y2={y} stroke="#e2dccb" strokeWidth={0.8} /> })}
      {hasPeer && <polygon points={peer} fill="none" stroke="#6b7894" strokeWidth={1.6} strokeDasharray="6 5" />}
      <polygon points={shape} fill="url(#sp-fill)" stroke="#9a7a2c" strokeWidth={2.2} strokeLinejoin="round" className="spider-shape" />
      {axes.map((a, i) => {
        const [x, y] = pt(i, R * val(a))
        let [lx, ly] = pt(i, R + 26)
        const anchor = Math.abs(lx - cx) < 20 ? 'middle' : lx > cx ? 'start' : 'end'
        if (ly < cy - R * 0.6) ly -= notes ? 22 : 4
        const on = hover === i
        return (
          <g key={a.name} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} style={{ cursor: 'default' }}>
            <circle cx={x} cy={y} r={on ? 7 : 5} fill={dot(a)} stroke="#fff" strokeWidth={1.5} />
            <text x={lx} y={ly} textAnchor={anchor} className="spider-lbl" style={a.rank && a.rank !== 'middle' ? { fill: dot(a) } : undefined}>{a.label}</text>
            {notes && wrap(a.note, 30).map((l, j) => <text key={j} x={lx} y={ly + 16 + j * 14} textAnchor={anchor} className="spider-note">{l}</text>)}
            {!notes && on && a.note && <title>{a.note}</title>}
            {a.vs_pipeline && <title>{`${a.label}: ${a.rank === 'middle' ? 'middle of this deal' : a.rank + ' section of this deal'} · ${a.vs_pipeline} the typical pipeline deal`}</title>}
          </g>
        )
      })}
    </svg>
  )
}

export function SpiderLegend({ axes }: { axes: Axis[] }) {
  if (!axes || axes.length < 3) return null
  const n = axes[0]?.n_peers || 0, peer = n > 0 && axes.every(a => typeof a.peer_r === 'number')
  return (
    <div className="spider-legend">
      <span><i style={{ background: RANK.strongest }} />strongest</span><span><i style={{ background: RANK.middle }} />middle</span>
      <span><i style={{ background: RANK.weakest }} />weakest section</span>
      {peer && <span><b className="dash" />typical deal in our pipeline ({n})</span>}
    </div>
  )
}

/** Deal-page card: the spider + the top pros and cons, linking to the full snapshot. */
export function GlanceCard({ id, memoKey, onOpen }: { id: string; memoKey: unknown; onOpen: () => void }) {
  const { data } = useSnapshot(id, memoKey)
  if (!data || data.spider.length < 3) return null
  return (
    <div className="glance">
      <div className="glance-chart">
        <div className="glance-h">The deal at a glance</div>
        <SpiderChart axes={data.spider} size={330} /><SpiderLegend axes={data.spider} />
        <div className="glance-legend"><i style={{ background: '#2f8f5b' }} />strength <i style={{ background: '#c8952b' }} />neutral <i style={{ background: '#b9473f' }} />weakness · further out = stronger</div>
      </div>
      <div className="glance-side">
        {data.pros.length > 0 && <div><div className="glance-k up">Top pros</div><ol>{data.pros.slice(0, 3).map((p, i) => <li key={i}><b>{p.title}</b></li>)}</ol></div>}
        {data.cons.length > 0 && <div><div className="glance-k down">Top cons</div><ol>{data.cons.slice(0, 3).map((p, i) => <li key={i}><b>{p.title}</b></li>)}</ol></div>}
        <button className="btn btn-sm" onClick={onOpen}>Open the snapshot →</button>
      </div>
    </div>
  )
}

const x = (v?: number | null) => (v == null ? '—' : `${v.toFixed(2)}×`)
const p = (v?: number | null) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`)

/** Slide-out: score, section scores, spider, net returns, every pro / con / key risk. */
export function SnapshotPanel({ id, name, memoKey, onClose }: { id: string; name: string; memoKey: unknown; onClose: () => void }) {
  const { data, isLoading } = useSnapshot(id, memoKey)
  return (
    <div className="snap-shade" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <aside className="snap" role="dialog" aria-label="Deal snapshot">
        <div className="snap-top">
          <div><div className="wc-eyebrow">Snapshot{data?.memo_version ? ` · memo v${data.memo_version}` : ''}</div><div className="snap-title">{name}</div></div>
          <button className="wc-x" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {isLoading || !data ? <div className="empty">Loading…</div> : <>
          <div className="snap-score">
            <div className="snap-big"><span>ADCG score</span><b>{data.overall?.toFixed(2) ?? '—'}</b><i>{data.band}</i></div>
            <div className="snap-bars">{data.sections.map(s => (
              <div key={s.name} className="snap-bar"><span>{s.name}{s.weight != null ? <em> · {s.weight}%</em> : null}</span>
                <div><i style={{ width: `${Math.max(2, (s.score ?? 0) * 10)}%`, background: dot(data.spider.find(a => a.name === s.name) || { name: '', label: '', value: 0, note: '' }) }} /></div><b>{s.score?.toFixed(1) ?? '—'}</b></div>))}</div>
          </div>
          {data.spider.length >= 3 && <div className="snap-sec"><SpiderChart axes={data.spider} size={360} /><SpiderLegend axes={data.spider} /></div>}
          {data.returns.length > 0 && <div className="snap-sec"><div className="glance-k">Returns{data.adcg_terms ? ' — net to ADCG on its terms' : ''}</div>
            <table className="wc-t snap-t"><tbody>{data.returns.map(r => (
              <tr key={r.name}><td><b>{r.name}</b></td><td className="muted">gross {x(r.gross_moic)} / {p(r.gross_irr)}</td>
                <td className="muted">materials net {x(r.net_moic_materials)} / {p(r.net_irr_materials)}</td>
                {data.adcg_terms && <td><b>{r.adcg_net_moic != null ? `ADCG ${x(r.adcg_net_moic)} / ${p(r.adcg_net_irr)}` : '—'}</b></td>}</tr>))}</tbody></table></div>}
          <div className="snap-pc">
            <div><div className="glance-k up">Pros</div><ol>{data.pros.map((q, i) => <li key={i}><b>{q.title}</b>{q.text && <span>{q.text}</span>}</li>)}</ol>{!data.pros.length && <div className="note">Not found in the memo.</div>}</div>
            <div><div className="glance-k down">Cons</div><ol>{data.cons.map((q, i) => <li key={i}><b>{q.title}</b>{q.text && <span>{q.text}</span>}</li>)}</ol>{!data.cons.length && <div className="note">Not found in the memo.</div>}</div>
          </div>
          {data.risks.length > 0 && <div className="snap-sec"><div className="glance-k down">Key risks</div><ol className="snap-risks">{data.risks.map((q, i) => <li key={i}><b>{q.title}</b>{q.text && <span> — {q.text}</span>}</li>)}</ol></div>}
        </>}
      </aside>
    </div>
  )
}
