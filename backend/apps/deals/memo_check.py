"""Memo quality check — run on every new memo version (full run, revise, update) before it is saved (deal lead, 23-Dec-26).

1. Structural fixes by the app (free, exact): a section that appears twice is kept once; Part III sub-sections are put
   back in the framework's order and renumbered III.1…; each sub-section's stated score and weight are corrected to the
   scorecard — the memo can never show a score the app did not compute.
2. A consistency review by the model: figures that contradict each other across sections, statements that contradict
   the scores / net returns / terms, house rules broken (ADCG governance, CV stance, returns basis…). The sections it
   flags are rewritten (one pass). Every finding is recorded so the site can show what was caught and fixed.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape as html_escape

log = logging.getLogger('apps.deals')

PART3 = re.compile(r'^\s*III\.(\d+)\s*·\s*(.+)$', re.I)


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', (s or '').lower()).strip()


def _sections(doc: str):
    from .engine import memo_sections
    import html as _h
    out = []
    for start, end, head in memo_sections(doc):
        m = re.match(r'<h2[^>]*>(.*?)</h2>', doc[start:end], re.S)
        label = re.sub(r'\s+', ' ', _h.unescape(re.sub(r'<[^>]+>', '', m.group(1)))).strip() if m else head
        out.append((start, end, label))
    return out


def _key(label: str) -> str:
    m = re.match(r'\s*([IVX]+\.\d+|\d+|[IVX]+|A\.\d+)\s*·', label)
    return m.group(1).upper() if m else _norm(label)


def _match_section(label: str, names: list[str]) -> int | None:
    """Index of the framework section a Part III heading is about (by name, not by its number)."""
    m = PART3.match(label)
    t = _norm(m.group(2) if m else label)
    for i, n in enumerate(names):
        if _norm(n) == t:
            return i
    for i, n in enumerate(names):
        a, b = set(_norm(n).split()), set(t.split())
        if a and len(a & b) / len(a) >= 0.6:
            return i
    return None


PLACEHOLDER = re.compile(r'(<p>)?\s*\[SCORECARD[^\]]*\]\s*(</p>)?', re.I)
BANNER = re.compile(r'<div class="part-h"><span>([IVX]+|A)</span>(.*?)</div>', re.S)


def _balanced_div(html_: str, start: int) -> int:
    """End index of the <div …> that opens at `start` (nested divs counted)."""
    depth, i = 0, start
    for m in re.finditer(r'<div\b|</div>', html_[start:]):
        depth += 1 if m.group(0).startswith('<div') else -1
        if depth == 0:
            return start + m.end()
    return len(html_)


def _head_text(block: str) -> str:
    import html as _h
    m = re.match(r'\s*<h2[^>]*>(.*?)</h2>', block, re.S)
    return re.sub(r'\s+', ' ', _h.unescape(re.sub(r'<[^>]+>', '', m.group(1)))).strip() if m else ''


def _classify(head: str, names: list[str]):
    h = head.strip()
    low = h.lower()
    if low.startswith('deal lead review'):
        return ('Z', 1)
    if low.startswith('updates from new materials'):
        return ('Z', 2)
    if re.match(r'^III\s*·', h):
        return ('IIIH', 0)
    m = re.match(r'^III\.(\d+)\s*·\s*(.*)$', h, re.I)
    if m:
        if 'framework scoring summary' in low:
            return ('SUM', 0)
        i = _match_section(h, names) if names else None
        return ('III', i if i is not None else 900 + int(m.group(1)))
    if re.match(r'^IV\s*·', h):
        return ('IV', 0)
    if re.match(r'^II\s*·', h):
        return ('II', 0)
    m = re.match(r'^A\.(\d+)\s*·', h, re.I)
    if m:
        return ('A', int(m.group(1)))
    m = re.match(r'^(\d+)\s*·', h)
    if m:
        return ('I', int(m.group(1)))
    return None


PART_ORDER = {'I': 1, 'II': 2, 'IIIH': 2.5, 'III': 3, 'SUM': 4, 'IV': 5, 'A': 6, 'Z': 7}


def part3_title(names: list[str], banner: str = '', head: str = '') -> str:
    """'ADCG Buyout Deal Scoring' etc. — from the memo's own banner / heading, else from the framework's sections."""
    import html as _h
    for t in (head, re.sub(r'<span>III</span>', '', banner)):
        t = re.sub(r'^\s*III\s*·\s*', '', _h.unescape(re.sub(r'<[^>]+>', '', t or ''))).strip()
        if t:
            return t
    from .prompts import scoring_title
    n = set(names)
    track = 'vg' if 'Theme' in n else 'fund' if 'Track Record' in n else 'cv' if 'Trophy Asset' in n else 'buyout'
    return scoring_title(track)


def canonical(doc: str, scorecard: dict, summary: dict) -> tuple[str, list[dict]]:
    """Put the WHOLE memo back in the house order — I (1…n) · II · III banner + score panel + III.1…III.n in framework
    order + the app's Framework Scoring Summary · IV · Appendix (A.1, A.2) · the app's review tables — keeping one copy of
    every section. Free, exact, safe to run on any memo (older memos without parts keep their numeric order)."""
    found: list[dict] = []
    hs = doc.find('</header>')
    bs = hs + len('</header>') if hs >= 0 else doc.find('<div class="wrap">')
    be = doc.rfind('<footer')
    if bs < 0 or be <= bs:
        return doc, found
    body = doc[bs:be]
    if PLACEHOLDER.search(body):
        body = PLACEHOLDER.sub('', body)
        found.append({'section': 'Part III', 'issue': 'A scorecard placeholder line had been copied into the memo — removed', 'fixed': True, 'by': 'app'})
    # the score panel and the part banners are re-placed by the app
    panel = ''
    while True:
        i = body.find('<div class="sc-head"')
        if i < 0:
            break
        j = _balanced_div(body, i)
        panel = panel or body[i:j]
        body = body[:i] + body[j:]
    banners: dict[str, str] = {}
    for m in BANNER.finditer(body):
        banners.setdefault(m.group(1), m.group(0))
    body = BANNER.sub('', body)
    # a scorecard fragment that lost its heading still belongs to the summary
    secs = (scorecard or {}).get('sections') or []
    names = [x.get('name', '') for x in secs if isinstance(x, dict)]
    starts = [m.start() for m in re.finditer(r'<h2\b', body)]
    if not starts:
        return doc, found
    pre = body[:starts[0]]
    raw = [body[a:b] for a, b in zip(starts, starts[1:] + [len(body)])]
    blocks: list[tuple[tuple, str, str]] = []      # (key, heading, html)
    for b in raw:
        head = _head_text(b)
        key = _classify(head, names)
        if key is None and blocks:                  # an unnumbered sub-heading stays with its section
            k, h, prev = blocks[-1]
            blocks[-1] = (k, h, prev + b)
            continue
        blocks.append((key or ('I', 999), head, b))
    seen_order = [k for k, _, _ in blocks]
    # one copy of each section
    best: dict[tuple, tuple[str, str]] = {}
    count: dict[tuple, int] = {}
    scores = dict((summary or {}).get('sections') or {})
    for key, head, b in blocks:
        count[key] = count.get(key, 0) + 1
        def q(hb):
            h_, b_ = hb
            hit = 0
            if key[0] == 'III' and key[1] < len(names):
                want = scores.get(names[key[1]])
                hit = int(bool(want is not None and re.search(rf'\b{want:.1f}\d?\s*/\s*10', b_)))
            if key[0] == 'SUM':
                hit = int('class="scorecard"' in b_)
            return (hit, len(re.sub(r'<[^>]+>', '', b_)))
        if key not in best or q((head, b)) > q(best[key]):
            best[key] = (head, b)
    for key, n in count.items():
        if n > 1:
            found.append({'section': best[key][0], 'issue': f'Appeared {n} times — kept once', 'fixed': True, 'by': 'app'})
    keys = sorted(best, key=lambda k: (PART_ORDER.get(k[0], 9), k[1]))
    if [k for k in dict.fromkeys(seen_order)] != keys:
        moved = [best[k][0] for k in keys if keys.index(k) != list(dict.fromkeys(seen_order)).index(k)][:6]
        found.append({'section': 'Memo order', 'issue': 'Sections out of order — put back in the house order'
                      + (f' ({", ".join(moved)}…)' if moved else ''), 'fixed': True, 'by': 'app'})
    n_iii = len(names) if names else len([k for k in keys if k[0] == 'III'])
    out = [pre]
    placed = set()
    for k in keys:
        head, b = best[k]
        if k[0] == 'I' and 'I' not in placed:
            out.append(banners.get('I', ''))
            placed.add('I')
        if k[0] == 'IIIH':          # rebuilt below as a proper Part III heading
            continue
        if k[0] in ('III', 'SUM') and 'III' not in placed:
            title = part3_title(names, banners.get('III', ''), best.get(('IIIH', 0), ('', ''))[0])
            out.append(f'<h2 class="part">III · {html_escape(title)}</h2>' + panel)
            placed.add('III')
        if k[0] == 'A' and 'A' not in placed:
            out.append(banners.get('A', ''))
            placed.add('A')
        if k[0] == 'III' and k[1] < 900:
            b = re.sub(r'(<h2[^>]*>\s*)III\.\d+(\s*·)', rf'\g<1>III.{k[1] + 1}\g<2>', b, count=1)
        if k[0] == 'SUM':
            b = re.sub(r'(<h2[^>]*>\s*)III\.\d+(\s*·\s*Framework Scoring Summary)', rf'\g<1>III.{n_iii + 1}\g<2>', b, count=1)
        out.append(b)
    if 'III' not in placed and panel:
        out.append(panel)
    if 'III' in placed and not banners.get('III') and ('IIIH', 0) not in best:
        found.append({'section': 'Part III', 'issue': 'Part III had no heading — added', 'fixed': True, 'by': 'app'})
    return doc[:bs] + ''.join(out) + doc[be:], found


def structural(doc: str, scorecard: dict, summary: dict) -> tuple[str, list[dict]]:
    """Whole-memo order + dedupe (canonical), then Part III order, stated section scores / weights. Returns (doc, findings)."""
    doc, found = canonical(doc, scorecard, summary)
    secs = (scorecard or {}).get('sections') or []
    names = [s.get('name', '') for s in secs if isinstance(s, dict)]
    scores = dict((summary or {}).get('sections') or {})
    weights = {s.get('name'): s.get('weight') for s in secs if isinstance(s, dict)}

    # 1. duplicates: same number / heading (Part III also by the framework section it covers) → keep the best one
    groups: dict[str, list[tuple[int, int, str]]] = {}
    for st, en, lab in _sections(doc):
        k = _key(lab)
        m = PART3.match(lab)
        if m and names and 'framework scoring summary' not in lab.lower():
            i = _match_section(lab, names)
            k = f'III:{i}' if i is not None else k
        groups.setdefault(k, []).append((st, en, lab))
    drop = []
    for k, items in groups.items():
        if len(items) < 2:
            continue
        def quality(it):
            st, en, lab = it
            body = doc[st:en]
            i = _match_section(lab, names) if k.startswith('III:') else None
            want = scores.get(names[i]) if i is not None else None
            hit = bool(want is not None and re.search(rf'\b{want:.1f}\d?\s*/\s*10', body))
            return (hit, en - st)
        keep = max(items, key=quality)
        for it in items:
            if it is not keep:
                drop.append(it)
        found.append({'section': keep[2], 'issue': f'Appeared {len(items)} times — kept once', 'fixed': True, 'by': 'app'})
    for st, en, _ in sorted(drop, reverse=True):
        doc = doc[:st] + doc[en:]

    # 2. Part III order + numbering (framework order), the app's summary sub-section stays last
    if names:
        p3 = [(st, en, lab) for st, en, lab in _sections(doc) if PART3.match(lab) and 'framework scoring summary' not in lab.lower()]
        if p3:
            items = []
            for st, en, lab in p3:
                i = _match_section(lab, names)
                items.append((i if i is not None else 99, st, en, lab))
            contiguous = all(p3[j][1] == p3[j + 1][0] for j in range(len(p3) - 1))
            order = sorted(items, key=lambda x: (x[0], x[1]))
            if contiguous and [x[1] for x in order] != [x[1] for x in items]:
                found.append({'section': 'Part III', 'issue': 'Sub-sections out of framework order — reordered', 'fixed': True, 'by': 'app'})
            seq = order if contiguous else items
            new = []
            for n, (idx, st, en, _) in enumerate(seq, 1):
                num = idx + 1 if idx != 99 else n          # III.k = the framework section's position
                new.append(re.sub(r'(<h2[^>]*>\s*)III\.\d+(\s*·)', rf'\g<1>III.{num}\g<2>', doc[st:en], count=1))
            if contiguous:
                doc = doc[:p3[0][0]] + ''.join(new) + doc[p3[-1][1]:]
            else:
                for (st, en, _), b in sorted(zip(p3, new), reverse=True):
                    doc = doc[:st] + b + doc[en:]
            # the app-built summary keeps the next number
            doc = re.sub(r'(<h2[^>]*>\s*)III\.\d+(\s*·\s*Framework Scoring Summary)', rf'\g<1>III.{len(names) + 1}\g<2>', doc, count=1)

    # 3. stated section score / weight = the scorecard
    for st, en, lab in sorted(_sections(doc), reverse=True):
        if not PART3.match(lab) or 'framework scoring summary' in lab.lower():
            continue
        i = _match_section(lab, names)
        if i is None:
            continue
        name = names[i]
        body = doc[st:en]
        want, w = scores.get(name), weights.get(name)
        changed = []
        if want is not None:
            m = re.search(r'(\d+(?:\.\d+)?)(\s*/\s*10)', body)
            if m and abs(float(m.group(1)) - want) > 0.05:
                body = body[:m.start()] + f'{want:.1f}' + m.group(2) + body[m.end():]
                changed.append(f'score {m.group(1)} → {want:.1f}')
        if w is not None:
            m = re.search(r'(weight\s*)(\d+(?:\.\d+)?)(\s*%)', body, re.I)
            if m and abs(float(m.group(2)) - float(w)) > 0.05:
                body = body[:m.start()] + m.group(1) + f'{float(w):g}' + m.group(3) + body[m.end():]
                changed.append(f'weight {m.group(2)}% → {float(w):g}%')
        if changed:
            doc = doc[:st] + body + doc[en:]
            found.append({'section': lab, 'issue': 'Stated ' + ' and '.join(changed) + ' to match the scorecard', 'fixed': True, 'by': 'app'})
    return doc, found


REVIEW_TASK = """\
QUALITY CHECK OF A FINISHED IC MEMO (you are the reviewer, not the author). Above: the memo as text, the scores the app
computed (authoritative), ADCG's net returns computed by the app (authoritative, when present) and the headline facts.
Find only REAL problems a careful IC member would catch:
- a figure that contradicts the same figure elsewhere (EV, EBITDA, multiple, leverage, returns, ownership, dates);
- text that contradicts the computed scores, band, section scores or ADCG's net returns / fee terms;
- a section repeated, or content in the wrong section; a conclusion that contradicts the analysis;
- house rules broken: ADCG's lack of its own governance / exit rights presented as a risk (ADCG is a 1–3% co-investor —
  only the LEAD's rights matter); ADCG's fees applied on top of a co-investor case; sponsor experience judged on an
  identical business instead of adjacent ones; a missing-information gap scored low; a CV framed as a buyer/seller conflict.
Ignore style. At most 10 findings, most important first; [] when the memo is consistent.
Return ONLY one fenced ```json block:
{"findings": [{"section": "the section heading exactly as in the memo", "issue": "≤ 200 chars, with the numbers", "fix": "≤ 200 chars"}]}
"""

FIX_TASK = """\
FIX THESE SECTIONS. Above: the reviewer's findings and the sections they point to (HTML), plus the authoritative scores
and returns. Rewrite each section so every finding is resolved — correct the numbers and statements, keep everything else
(house style, components, source tags) as it is. Output each section as its own ```html block starting with its original
<h2> exactly as given. No other text.
"""


def review_and_fix(job, deal, doc: str, system, brief: str) -> tuple[str, list[dict]]:
    from .engine import apply_sections, ask, memo_text, note, parse_json
    found: list[dict] = []
    try:
        ctx = (brief + '\n\n<memo_text>\n' + memo_text(doc, 70000) + '\n</memo_text>\n\n' + REVIEW_TASK)
        data = parse_json(ask(job, model=job.model, system=system, max_tokens=6000, label='memo check', content=[{'type': 'text', 'text': ctx}]))
        items = [f for f in data.get('findings') or [] if isinstance(f, dict) and f.get('section') and f.get('issue')][:10]
    except Exception as e:  # the check never stops a run
        log.warning('memo check failed for job %s: %s', getattr(job, 'pk', None), e)
        note(job, f'Memo quality check skipped ({str(e)[:120]})')
        return doc, found
    if not items:
        return doc, found
    secs = _sections(doc)
    picked, seen = [], set()
    for f in items:
        want = _key(f['section'])
        hit = next(((st, en, lab) for st, en, lab in secs if _key(lab) == want or _norm(lab) == _norm(f['section'])), None)
        if hit and hit[2] not in seen:
            seen.add(hit[2])
            picked.append(hit)
    fixed: set[str] = set()
    if picked:
        try:
            body = '\n\n'.join(doc[st:en] for st, en, _ in picked[:8])
            text = ask(job, model=job.model, system=system, max_tokens=24000, label='memo fix',
                       content=[{'type': 'text', 'text': brief + '\n\n<findings>\n' + json.dumps(items, ensure_ascii=False)
                                 + '\n</findings>\n\n<sections>\n' + body + '\n</sections>\n\n' + FIX_TASK}])
            doc, done = apply_sections(doc, re.findall(r'```html\s*(.*?)```', text, re.S))
            fixed = {_key(h) for h in done} | {_norm(h) for h in done}
        except Exception as e:  # noqa: BLE001
            log.warning('memo fix failed for job %s: %s', getattr(job, 'pk', None), e)
    for f in items:
        ok = _key(f['section']) in fixed or _norm(f['section']) in fixed
        found.append({'section': str(f['section'])[:120], 'issue': str(f['issue'])[:240], 'fix': str(f.get('fix') or '')[:240],
                      'fixed': ok, 'by': 'review'})
    return doc, found


def run(job, deal, doc: str, system) -> str:
    """Structural fixes + review; findings saved on job.result['checks'] and noted in the run log."""
    from . import returns as RT
    from .engine import note, set_stage
    from .models import AnalysisJob
    set_stage(job, job.stage or 'memo', 'Checking the memo for inconsistencies')
    doc, found = structural(doc, deal.scorecard or {}, deal.summary or {})
    s = deal.summary or {}
    brief = ('<computed_scores>\n' + json.dumps({'overall': s.get('overall'), 'band': s.get('band'), 'sections': s.get('sections')}, ensure_ascii=False)
             + '\n</computed_scores>\n\n' + RT.brief(deal.returns)
             + '\n\n<headline_facts>\n' + json.dumps(deal.facts or [], ensure_ascii=False)[:3000] + '\n</headline_facts>')
    doc, more = review_and_fix(job, deal, doc, system, brief)
    found += more
    job.result = dict(job.result or {}, checks=found)
    AnalysisJob.objects.filter(pk=job.pk).update(result=job.result)
    fixed = sum(1 for f in found if f.get('fixed'))
    note(job, f'Memo quality check: {len(found)} issue(s) found, {fixed} fixed' if found else 'Memo quality check: no inconsistencies found')
    return doc
