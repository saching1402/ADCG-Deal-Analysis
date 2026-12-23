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


def structural(doc: str, scorecard: dict, summary: dict) -> tuple[str, list[dict]]:
    """Dedupe sections, order + renumber Part III, correct the stated section scores / weights. Returns (doc, findings)."""
    found: list[dict] = []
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
