"""Spider chart of the deal across its framework sections (deal lead, 23-Dec-26).

The shape comes from the app's section scores (exact) on a ZOOMED scale (deal lead, 25-Dec-26 — section scores cluster
around 6–8, so a 0–10 radius drew an almost regular polygon): `scale` maps the deal's own range (and the pipeline
medians) onto the radius with a minimum span, so the strongest and weakest sections clearly differ; a dashed ring shows
the typical deal in our pipeline on the same framework (median per section, ≥3 deals). The chart itself shows NO numbers — each axis carries a short
plain-English note on why it sits where it does ("3.1× leverage vs ~5× for peers", "priced above the comps"). Notes
are written by a cheap model call from the scorecard rationales; a deterministic fallback is used if that fails.
Shown on the deal page, in the snapshot panel and in the memo just before the Pros & Cons.
"""
from __future__ import annotations

import html
import json
import logging
import math
import re

log = logging.getLogger('apps.deals')

SHORT = {'Valuation & Leverage': 'Valuation & leverage', 'Business Quality': 'Business quality', 'Sector Focus': 'Sector',
         'Sponsor Quality': 'Sponsor', 'Trophy Asset': 'Star asset', 'Alignment': 'Alignment',
         'Deal-specific factors': 'Deal-specific', 'Investor Syndicate': 'Syndicate', 'Company & Management': 'Company & team',
         'Valuation & Evolution': 'Valuation', 'Venture Fundamentals': 'Fundamentals', 'Track Record': 'Track record',
         'Underlying Portfolio Quality': 'Portfolio', 'Team & Stability': 'Team', 'DDQ, ODD & Governance': 'DDQ / ODD',
         'Terms & Market Standing': 'Terms & standing', 'Strategy & Positioning': 'Strategy'}


def _first_sentence(t: str, n: int = 90) -> str:
    t = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', t or '')).strip()
    t = re.split(r'(?<=[.;])\s', t)[0]
    return (t[:n - 1] + '…') if len(t) > n else t


def axes(scorecard: dict, summary: dict) -> list[dict]:
    """[{name, label, value 0–10, note}] in framework order (fallback notes from the strongest-weighted rationale)."""
    scores = (summary or {}).get('sections') or {}
    out = []
    for s in (scorecard or {}).get('sections') or []:
        if not isinstance(s, dict) or not s.get('name'):
            continue
        v = scores.get(s['name'], s.get('score'))
        if not isinstance(v, (int, float)):
            continue
        crit = [c for c in s.get('criteria') or [] if isinstance(c, dict) and c.get('rationale') and len(str(c.get('rationale'))) > 3]
        crit.sort(key=lambda c: abs((c.get('score') or v) - 5.5), reverse=True)   # the most telling criterion
        out.append({'name': s['name'], 'label': SHORT.get(s['name'], s['name']), 'value': round(float(v), 2),
                    'note': _first_sentence(crit[0]['rationale']) if crit else ''})
    return out


TASK = """\
SPIDER-CHART NOTES. Above: the deal's framework sections with their scores (0–10), where each sits WITHIN THIS DEAL
(`rank`: strongest / weakest / middle) and against the typical deal in our pipeline (`vs_pipeline`), the scorecard
rationales, the headline facts and net returns. For EACH section write one note of at most 12 words that says why the
deal sits where it does on that axis — the strongest and weakest axes must read clearly different (what makes this one
stand out / hold it back); never write the same kind of note on every axis — concrete and comparative where possible (e.g. "3.1× net leverage vs ~5× for recent peers",
"14.7× EBITDA — above the 10–12× comps", "Investcorp: two adjacent engineering-services platforms"). No scores, no
hedging, no adjectives without a fact. Return ONLY one fenced ```json block: {"notes": {"<section name>": "<note>"}}
"""


def peers(deal) -> tuple[dict, int]:
    """Median section score of the other analysed deals on the same framework → ({section: median}, n deals)."""
    from statistics import median
    from .models import Deal
    track = getattr(deal, 'track_resolved', '') or getattr(deal, 'track', '')
    vals: dict[str, list[float]] = {}
    n = 0
    try:
        qs = Deal.objects.filter(track_resolved=track).exclude(pk=deal.pk).only('summary')[:400]
        for d in qs:
            secs = (d.summary or {}).get('sections') or {}
            got = False
            for k, v in secs.items():
                if isinstance(v, (int, float)):
                    vals.setdefault(k, []).append(float(v))
                    got = True
            n += got
    except Exception as e:  # noqa: BLE001
        log.info('spider peers unavailable: %s', e)
    return {k: round(median(v), 2) for k, v in vals.items() if len(v) >= 3}, n


MIN_SPAN = 2.0   # score points the radius covers at least, so a 0.3-point wobble doesn't look dramatic


def scale(ax: list[dict], peer: dict | None = None, n_peers: int = 0) -> list[dict]:
    """Add r / peer_r (0–1 radius on a zoomed scale), rank (strongest / weakest / middle) and vs_pipeline to each axis."""
    peer = peer or {}
    if len(ax) < 3:
        return ax
    vs = [a['value'] for a in ax]
    pool = vs + [peer[a['name']] for a in ax if a['name'] in peer]
    lo, hi = min(pool), max(pool)
    if hi - lo < MIN_SPAN:   # widen downwards so the strongest point still reaches the outer ring
        lo = max(0.0, hi - MIN_SPAN)
        hi = max(hi, lo + MIN_SPAN)
    lo = max(0.0, lo - 0.1 * (hi - lo))   # some room inside the weakest point
    r = lambda v: round(0.12 + 0.88 * max(0, min(1, (v - lo) / (hi - lo))), 3)
    top, bot, spread = max(vs), min(vs), max(vs) - min(vs)
    out = []
    for a in ax:
        a = dict(a)
        a['r'] = r(a['value'])
        a['rank'] = ('middle' if spread < 0.4 else 'strongest' if a['value'] >= top - 0.15 * spread
                     else 'weakest' if a['value'] <= bot + 0.15 * spread else 'middle')
        if a['name'] in peer:
            p = peer[a['name']]
            a['peer_r'] = r(p)
            a['vs_pipeline'] = 'above' if a['value'] - p >= 0.4 else 'below' if p - a['value'] >= 0.4 else 'in line'
        else:
            a.pop('peer_r', None)
            a.pop('vs_pipeline', None)
        out.append(a)
    if out:
        out[0]['n_peers'] = n_peers if any('peer_r' in a for a in out) else 0
    return out


def scaled(ax: list[dict], deal) -> list[dict]:
    """Scale stored axes at read time (pipeline medians move as deals are added). Never raises."""
    try:
        p, n = peers(deal)
        return scale(ax, p, n)
    except Exception as e:  # noqa: BLE001
        log.info('spider scale failed: %s', e)
        return ax


def refresh(job, deal) -> list[dict]:
    """Recompute the axes (exact) and their notes (cheap model call) → deal.scorecard['spider']. Never raises."""
    from django.conf import settings
    from .engine import ask, parse_json
    try:
        ax = scaled(axes(deal.scorecard or {}, deal.summary or {}), deal)
        if len(ax) < 3:
            return []
        try:
            payload = {'sections': [{'name': s['name'], 'score': s['value'], 'rank': s.get('rank'),
                                     'vs_pipeline': s.get('vs_pipeline', 'no pipeline comparison'),
                                     'rationales': [str(c.get('rationale'))[:300] for c in next((x for x in deal.scorecard['sections'] if x.get('name') == s['name']), {}).get('criteria') or [] if isinstance(c, dict)][:8]}
                                    for s in ax],
                       'facts': deal.facts or [], 'returns': (deal.returns or {}).get('cases', [])[:2]}
            data = parse_json(ask(job, model=job.digest_model or settings.DIGEST_MODEL, system='You write terse, factual chart labels for a PE investment committee.',
                                  max_tokens=1500, label='spider', content=[{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False, default=str)[:30000] + '\n\n' + TASK}]))
            notes = data.get('notes') or {}
            for a in ax:
                n = str(notes.get(a['name']) or '').strip()
                if n:
                    a['note'] = n[:110]
        except Exception as e:  # fallback notes stay
            log.info('spider notes fell back for job %s: %s', getattr(job, 'pk', None), e)
        sc = dict(deal.scorecard or {})
        sc['spider'] = ax
        deal.scorecard = sc
        deal.save(update_fields=['scorecard'])
        return ax
    except Exception as e:  # noqa: BLE001
        log.warning('spider failed for job %s: %s', getattr(job, 'pk', None), e)
        return []


def _wrap(t: str, n: int = 26) -> list[str]:
    words, lines, cur = (t or '').split(), [], ''
    for w in words:
        if len(cur) + len(w) + 1 > n and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f'{cur} {w}'.strip()
    if cur:
        lines.append(cur)
    return lines[:3]


RANK_COL = {'strongest': '#2f8f5b', 'middle': '#c8952b', 'weakest': '#b9473f'}


def legend(ax: list[dict]) -> str:
    n = (ax[0].get('n_peers') if ax else 0) or 0
    peer = (f' · <span style="border-top:2px dashed #6b7894;display:inline-block;width:18px;vertical-align:middle"></span> '
            f'typical deal in our pipeline on this framework ({n} deals)') if n and all('peer_r' in a for a in ax) else ''
    return ('<div style="font:12px/1.5 IBM Plex Sans,Helvetica,Arial,sans-serif;color:#55607a;text-align:center;margin-top:4px">'
            '<b style="color:#2f8f5b">●</b> strongest · <b style="color:#c8952b">●</b> middle · <b style="color:#b9473f">●</b> weakest '
            f'section of this deal{peer}</div>')


def svg(ax: list[dict], size: int = 500) -> str:
    """Radar chart: framework sections as axes, filled shape from the scores (0–10), no numbers; short note per axis."""
    if len(ax) < 3:
        return ''
    e = html.escape
    W, H = size + 220, size
    cx, cy, R = W / 2, H / 2 + 8, size * 0.30
    n = len(ax)
    ang = [-math.pi / 2 + 2 * math.pi * i / n for i in range(n)]
    pt = lambda i, r: (cx + r * math.cos(ang[i]), cy + r * math.sin(ang[i]))
    out = [f'<svg viewBox="0 0 {W:.0f} {H:.0f}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Deal profile across the framework sections" style="width:100%;max-width:760px;height:auto;display:block;margin:0 auto;font-family:IBM Plex Sans,Helvetica,Arial,sans-serif">']
    for k in (0.25, 0.5, 0.75, 1.0):   # rings (no labels)
        ring = ' '.join(f'{pt(i, R * k)[0]:.1f},{pt(i, R * k)[1]:.1f}' for i in range(n))
        out.append(f'<polygon points="{ring}" fill="{"#f7f3e8" if k == 1.0 else "none"}" stroke="#d9d2bf" stroke-width="{1.2 if k == 1.0 else 0.8}"/>')
    for i in range(n):
        x, y = pt(i, R)
        out.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke="#d9d2bf" stroke-width="0.8"/>')
    if 'r' not in ax[0]:
        ax = scale(ax)
    if all('peer_r' in a for a in ax):
        pr = ' '.join(f'{pt(i, R * a["peer_r"])[0]:.1f},{pt(i, R * a["peer_r"])[1]:.1f}' for i, a in enumerate(ax))
        out.append(f'<polygon points="{pr}" fill="none" stroke="#6b7894" stroke-width="1.6" stroke-dasharray="6 5"/>')
    shape = ' '.join(f'{pt(i, R * a["r"])[0]:.1f},{pt(i, R * a["r"])[1]:.1f}' for i, a in enumerate(ax))
    out.append(f'<polygon points="{shape}" fill="rgba(184,146,58,0.28)" stroke="#9a7a2c" stroke-width="2.2" stroke-linejoin="round"/>')
    for i, a in enumerate(ax):
        x, y = pt(i, R * a['r'])
        col = RANK_COL.get(a.get('rank'), '#c8952b')
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}" stroke="#fff" stroke-width="1.5"/>')
        lx, ly = pt(i, R + 30)
        anchor = 'middle' if abs(lx - cx) < 20 else ('start' if lx > cx else 'end')
        if ly < cy - R * 0.6:
            ly -= 40
        out.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" font-size="18" font-weight="700" fill="{col if a.get("rank") != "middle" else "#0f1f3d"}">{e(a["label"])}</text>')
        for j, line in enumerate(_wrap(a.get('note') or '', 24)):
            out.append(f'<text x="{lx:.1f}" y="{ly + 19 + j * 16:.1f}" text-anchor="{anchor}" font-size="14" fill="#55607a">{e(line)}</text>')
    out.append('</svg>')
    return ''.join(out)


def block(ax: list[dict]) -> str:
    s = svg(ax)
    if not s:
        return ''
    return ('<!--spider--><figure class="fig spider" style="margin:18px 0 22px;padding:14px 16px;border:1px solid #e2dccb;border-radius:4px;background:#fffdf7">'
            '<div class="spider-h" style="font:600 11px/1.3 IBM Plex Mono,monospace;letter-spacing:.12em;text-transform:uppercase;color:#8a6d1f">The deal at a glance</div>' + s
            + legend(ax if 'r' in (ax[0] if ax else {}) else scale(ax))
            + '<figcaption>Shape from the ADCG section scores, on a scale zoomed to this deal so its strong and weak sections '
              'stand apart (further out = stronger); notes give the main reason on each axis. ADCG analysis.</figcaption></figure><!--/spider-->')


PROS_HEAD = re.compile(r'(<h2[^>]*class="part"[^>]*>\s*II\b)', re.I)


def insert(doc: str, ax: list[dict]) -> str:
    """Put (or refresh) the chart just before Part II · Investment Pros and Cons."""
    doc = re.sub(r'<!--spider-->.*?<!--/spider-->', '', doc, flags=re.S)
    b = block(ax)
    if not b:
        return doc
    doc, n = PROS_HEAD.subn(lambda m: b + m.group(1), doc, count=1)
    if not n:
        doc, n = re.subn(r'(<h2[^>]*>\s*II\s*·)', lambda m: b + m.group(1), doc, count=1)
    return doc
