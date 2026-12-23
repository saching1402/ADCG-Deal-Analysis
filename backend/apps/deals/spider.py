"""Spider chart of the deal across its framework sections (deal lead, 23-Dec-26).

The shape comes from the app's section scores (exact); the chart itself shows NO numbers — each axis carries a short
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
SPIDER-CHART NOTES. Above: the deal's framework sections with their scores (0–10) and the scorecard rationales, plus the
headline facts and net returns. For EACH section write one note of at most 12 words that says why the deal sits where it
does on that axis — concrete and comparative where possible (e.g. "3.1× net leverage vs ~5× for recent peers",
"14.7× EBITDA — above the 10–12× comps", "Investcorp: two adjacent engineering-services platforms"). No scores, no
hedging, no adjectives without a fact. Return ONLY one fenced ```json block: {"notes": {"<section name>": "<note>"}}
"""


def refresh(job, deal) -> list[dict]:
    """Recompute the axes (exact) and their notes (cheap model call) → deal.scorecard['spider']. Never raises."""
    from django.conf import settings
    from .engine import ask, parse_json
    try:
        ax = axes(deal.scorecard or {}, deal.summary or {})
        if len(ax) < 3:
            return []
        try:
            payload = {'sections': [{'name': s['name'], 'score': s['value'],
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
    shape = ' '.join(f'{pt(i, R * max(0.04, min(1, a["value"] / 10)))[0]:.1f},{pt(i, R * max(0.04, min(1, a["value"] / 10)))[1]:.1f}' for i, a in enumerate(ax))
    out.append(f'<polygon points="{shape}" fill="rgba(184,146,58,0.28)" stroke="#9a7a2c" stroke-width="2.2" stroke-linejoin="round"/>')
    for i, a in enumerate(ax):
        x, y = pt(i, R * max(0.04, min(1, a['value'] / 10)))
        col = '#2f8f5b' if a['value'] >= 6.5 else '#c8952b' if a['value'] >= 5 else '#b9473f'
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}" stroke="#fff" stroke-width="1.5"/>')
        lx, ly = pt(i, R + 30)
        anchor = 'middle' if abs(lx - cx) < 20 else ('start' if lx > cx else 'end')
        if ly < cy - R * 0.6:
            ly -= 40
        out.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" font-size="18" font-weight="700" fill="#0f1f3d">{e(a["label"])}</text>')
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
            + '<figcaption>Shape from the ADCG section scores (further out = stronger); notes give the main reason on each axis. '
              'ADCG analysis.</figcaption></figure><!--/spider-->')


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
