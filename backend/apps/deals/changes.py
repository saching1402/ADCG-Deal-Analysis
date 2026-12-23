"""What changed between memo versions (deal lead, 23-Dec-26) — shown on the website, never inside the memo.

Every new MemoVersion gets a `snapshot` (score, band, section scores, net returns, headline facts) and a `changes`
summary against the version before it: the numbers are diffed by the app (score, sections, net returns, facts, which
memo sections were rewritten and how much), the comments / files that drove the run are listed, and a cheap model call
groups them into a few themes with their direction (positive / negative / mixed) and the sections they moved.
"""
from __future__ import annotations

import difflib
import json
import logging
import re

log = logging.getLogger('apps.deals')


def snapshot(deal) -> dict:
    s = deal.summary or {}
    r = (deal.returns or {}).get('cases') or []
    c0 = r[0] if r else {}
    return {'overall': s.get('overall', deal.adcg_score), 'band': s.get('band', deal.band),
            'sections': {k: v for k, v in (s.get('sections') or {}).items() if isinstance(v, (int, float))},
            'returns': {k: c0.get(k) for k in ('name', 'adcg_net_moic', 'adcg_net_irr', 'net_moic_materials', 'net_irr_materials', 'gross_moic', 'gross_irr')} if c0 else {},
            'adcg_terms': bool((deal.returns or {}).get('adcg_terms')),
            'facts': {f.get('k'): f.get('v') for f in deal.facts or [] if isinstance(f, dict) and f.get('k')}}


def _sections(doc: str) -> dict[str, str]:
    from .engine import memo_sections, memo_text
    out = {}
    import html as _h
    for start, end, head in memo_sections(doc or ''):
        if head.lower().startswith(('deal lead review', 'updates from new materials', 'appendix — prior deals')):
            continue
        m = re.match(r'<h2[^>]*>(.*?)</h2>', doc[start:end], re.S)
        label = re.sub(r'\s+', ' ', _h.unescape(re.sub(r'<[^>]+>', '', m.group(1)))).strip() if m else head
        out[label or head] = memo_text(doc[start:end], 20000)
    return out


def _key(h: str) -> str:
    m = re.match(r'\s*([IVX]+\.\d+|\d+|[IVX]+)\s*·', h)
    return m.group(1) if m else re.sub(r'\s+', ' ', h).strip().lower()


def section_diff(old: str, new: str) -> list[dict]:
    a, b = _sections(old), _sections(new)
    ak = {_key(h): (h, t) for h, t in a.items()}
    out = []
    for h, t in b.items():
        prev = ak.pop(_key(h), None)
        if prev is None:
            out.append({'section': h, 'kind': 'added', 'pct': 100, 'before': '', 'after': t[:900]})
            continue
        ratio = difflib.SequenceMatcher(None, prev[1], t, autojunk=False).ratio() if len(prev[1]) + len(t) < 60000 else (1.0 if prev[1] == t else 0.5)
        if ratio < 0.985:
            out.append({'section': h, 'kind': 'rewritten', 'pct': round((1 - ratio) * 100), 'before': prev[1][:900], 'after': t[:900]})
    for h, t in ak.values():
        out.append({'section': h, 'kind': 'removed', 'pct': 100, 'before': t[:600], 'after': ''})
    return out


def numbers(prev: dict, now: dict) -> dict:
    d = {}
    if prev.get('overall') is not None and now.get('overall') is not None:
        d['score'] = {'before': prev['overall'], 'after': now['overall'], 'delta': round(now['overall'] - prev['overall'], 2),
                      'band_before': prev.get('band'), 'band_after': now.get('band')}
    secs = []
    for k, v in (now.get('sections') or {}).items():
        b = (prev.get('sections') or {}).get(k)
        if b is not None and abs(v - b) >= 0.05:
            secs.append({'section': k, 'before': b, 'after': v, 'delta': round(v - b, 2)})
    d['section_scores'] = secs
    pr, nr = prev.get('returns') or {}, now.get('returns') or {}
    if nr:
        def pick(r):
            return (r.get('adcg_net_moic'), r.get('adcg_net_irr')) if r.get('adcg_net_moic') is not None else (r.get('net_moic_materials'), r.get('net_irr_materials'))
        bm, bi = pick(pr) if pr else (None, None)
        am, ai = pick(nr)
        if (bm, bi) != (am, ai):
            d['net_returns'] = {'case': nr.get('name'), 'moic_before': bm, 'moic_after': am, 'irr_before': bi, 'irr_after': ai,
                                'on_adcg_terms': now.get('adcg_terms'),
                                'materials_moic': nr.get('net_moic_materials'), 'materials_irr': nr.get('net_irr_materials')}
    facts = []
    for k, v in (now.get('facts') or {}).items():
        b = (prev.get('facts') or {}).get(k)
        if b != v:
            facts.append({'fact': k, 'before': b, 'after': v})
    d['facts'] = facts[:8]
    return d


def triggers(deal, job, version, prev=None) -> dict:
    comments = [{'id': c.pk, 'text': c.text[:600], 'quote': (c.quote or '')[:200], 'section': c.section,
                 'by': (c.author.full_name or c.author.username) if c.author else ''}
                for c in deal.comments.filter(applied_in=version).select_related('author')]
    files = list((job.result or {}).get('files') or []) if job else []
    if not files and prev is not None and getattr(job, 'mode', 'full') == 'full':   # a full re-run: files added since the last version
        files = list(deal.files.filter(uploaded_at__gt=prev.created_at, archived_at__isnull=True).values_list('name', flat=True))[:30]
    return {'mode': getattr(job, 'mode', '') or 'full', 'comments': comments, 'files': files,
            'instructions': (getattr(job, 'instructions', '') or '')[:400]}


TASK = """\
WHAT CHANGED IN THE NEW MEMO VERSION — a short briefing for the deal lead on the website (not for the memo).
Above: what triggered the run (comments / new files / a full re-run), the numbers the app diffed (score, section scores,
net returns, headline facts) and the memo sections that were rewritten (before / after excerpts).

Group the changes into 2–5 THEMES a busy IC member would recognise (e.g. "Net returns on ADCG's fee terms", "Market
growth assumptions", "Valuation & exit", "Management", "Risks"). For each theme: what changed and why, in 1–2 plain
sentences with the key numbers; its effect on the investment case — "positive", "negative", "mixed" or "neutral"; the
memo sections it touched (use the section headings exactly as given); and the comment ids behind it.
No praise, no filler, never invent a number that is not in the input.

Return ONLY one fenced ```json block:
{"headline": "≤ 200 chars: the one-line story of this version (score move + the main reason)",
 "themes": [{"title": "...", "effect": "positive|negative|mixed|neutral", "summary": "...", "sections": ["..."], "comment_ids": [1]}]}
"""


def narrate(job, payload: dict) -> dict:
    from django.conf import settings
    from .engine import ask, parse_json
    try:
        text = ask(job, model=job.digest_model or settings.DIGEST_MODEL, system='You brief a private-equity deal lead precisely and briefly.',
                   max_tokens=3000, label='changes',
                   content=[{'type': 'text', 'text': '<change_input>\n' + json.dumps(payload, ensure_ascii=False, default=str)[:60000]
                             + '\n</change_input>\n\n' + TASK}])
        data = parse_json(text)
    except Exception as e:  # the briefing never stops a run
        log.warning('change summary failed for job %s: %s', getattr(job, 'pk', None), e)
        return {}
    themes = [{'title': str(t.get('title') or '')[:80], 'effect': t.get('effect') if t.get('effect') in ('positive', 'negative', 'mixed', 'neutral') else 'neutral',
               'summary': str(t.get('summary') or '')[:600], 'sections': [str(s)[:120] for s in t.get('sections') or []][:6],
               'comment_ids': [int(x) for x in t.get('comment_ids') or [] if str(x).isdigit()][:20]}
              for t in data.get('themes') or [] if isinstance(t, dict) and t.get('title')][:6]
    return {'headline': str(data.get('headline') or '')[:240], 'themes': themes}


def fallback_headline(n: dict, trig: dict) -> str:
    bits = []
    s = n.get('score')
    if s and abs(s['delta']) >= 0.01:
        bits.append(f'Score {s["before"]:.2f} → {s["after"]:.2f}')
    elif s:
        bits.append(f'Score unchanged at {s["after"]:.2f}')
    r = n.get('net_returns')
    if r and r.get('moic_after') is not None:
        bits.append(f'net {r["moic_before"] or "—"}× → {r["moic_after"]}×')
    why = (f'{len(trig["comments"])} comment(s)' if trig['comments'] else '') + (' and ' if trig['comments'] and trig['files'] else '') \
        + (f'{len(trig["files"])} new file(s)' if trig['files'] else '')
    return ' · '.join(bits) + (f' — from {why}' if why else '')


def record(job, version, narrate_it: bool = True) -> None:
    """Snapshot this version and summarise what changed since the previous one. Never raises."""
    try:
        deal = version.deal
        snap = snapshot(deal)
        prev = deal.memos.filter(created_at__lt=version.created_at).exclude(pk=version.pk).order_by('-created_at').first()
        ch = {'first': prev is None, 'trigger': triggers(deal, job, version, prev),
              'checks': list((getattr(job, 'result', None) or {}).get('checks') or [])[:20]}
        if prev is not None:
            psnap = prev.snapshot or {'overall': prev.adcg_score, 'band': prev.band}
            num = numbers(psnap, snap)
            secs = section_diff(prev.html, version.html)
            n_prev = deal.memos.filter(created_at__lte=prev.created_at).count()
            ch.update(prev_version=n_prev, prev_id=prev.pk, **num,
                      sections=[{k: s[k] for k in ('section', 'kind', 'pct')} for s in secs])
            story = narrate(job, {'trigger': ch['trigger'], 'numbers': num, 'sections_rewritten': secs[:14]}) if (narrate_it and job and (secs or num.get('score'))) else {}
            ch['headline'] = story.get('headline') or fallback_headline(num, ch['trigger'])
            labels = {_key(x['section']): x['section'] for x in secs}
            for t in story.get('themes') or []:   # only real headings, spelled as in the memo (so the site can jump to them)
                t['sections'] = list(dict.fromkeys(labels[_key(x)] for x in t['sections'] if _key(x) in labels))
            ch['themes'] = story.get('themes') or []
        version.snapshot, version.changes = snap, ch
        version.save(update_fields=['snapshot', 'changes'])
    except Exception as e:  # noqa: BLE001
        log.warning('change record failed for version %s: %s', getattr(version, 'pk', None), e)
