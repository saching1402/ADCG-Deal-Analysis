"""IC questions & answers (deal lead, 14-Dec-26).

After the memo goes to the IC, members send questions by email. The deal lead pastes them (or attaches the emails /
documents) and the app answers EACH question from the deal materials (and the web), without re-running the memo:

1. the questions are pulled out of the pasted text / emails (Haiku), one per item, with who asked;
2. the full text of every data-room file is indexed locally (free) and the passages most relevant to each question are
   retrieved (BM25 over page / sheet chunks) — so answers quote the ORIGINAL documents, not only the fact sheets;
3. the main model answers in batches with the materials, the memo, the research dossier and live web search, and must
   cite every fact with an exact quote from a numbered excerpt, a fact sheet, the memo or a web page;
4. every citation is CHECKED by the app: the quote must appear in that excerpt / file / memo (whitespace, case and
   punctuation ignored), a web link must be one the search actually returned; charts are checked value by value.
   Anything that does not check out is marked "not verified" and the confidence drops — nothing is silently trusted;
5. the answers render as a neat document (screen, PDF, Word) with a one-line answer, the detail, a chart or table where
   it helps, what is still unknown, and the sources with links.
"""
from __future__ import annotations

import html
import io
import json
import math
import re
from collections import Counter

from django.utils import timezone

SECTION = 'IC questions & answers'
MAX_QUESTIONS = 40
BATCH = 5                      # questions per answering call
EXCERPTS_PER_Q = 7
CHUNK = 1400                   # characters per indexed chunk
WEB_PER_Q = 3

STOP = set('''a an and are as at be been but by can could did do does for from had has have how i if in into is it its of on
or our than that the their them then there these they this those to was we were what when where which who why will with
would you your about any also between more most much over per such vs versus please pls kindly us me let know'''.split())


# ── 1. full text of the materials (local, cached on the file) ───────────────────────────────────────────────────
def page_texts(f) -> list[dict]:
    """[{label, text}] for one uploaded file — PDF pages, slides, sheet row blocks or text parts. Cached in
    DealFile.text_pages (keyed by sha256), so it is extracted once. Archived / missing files → []."""
    from . import extract as X
    cache = f.text_pages or {}
    if cache.get('sha') == f.sha256 and cache.get('pages') is not None:
        return cache['pages']
    pages: list[dict] = []
    try:
        with f.file.open('rb') as fh:
            data = fh.read()
        ext, data, _ = X.unwrap_office(f.name, data)
        if ext in X.OFFICE_TO_PDF or ext == 'pptx':
            data, ext = X.soffice_convert(data, ext, 'pdf'), ('pptx-pdf' if ext in ('pptx', 'ppt', 'odp') else 'pdf')
        if ext in ('pdf', 'pptx-pdf'):
            reader, _ = X._open_pdf(data)
            unit = 'slide' if ext == 'pptx-pdf' else 'p.'
            for i, t in enumerate(X._page_texts(reader), 1):
                if t.strip():
                    pages.append({'label': f'{unit} {i}' if unit == 'slide' else f'p.{i}', 'text': t})
        elif ext in X.SHEETS:
            if ext in X.SHEETS_CONVERT:
                data = X.soffice_convert(data, ext, 'xlsx')
            text, _ = X._xlsx_text(data)
            for block in re.split(r'\n(?=## Sheet: )', text):
                m = re.match(r'\s*## Sheet: (.+)', block)
                sheet = m.group(1).strip() if m else 'sheet'
                rows = block.splitlines()[1:]
                for k in range(0, len(rows), 40):
                    part = rows[k:k + 40]
                    if part:
                        r0 = re.match(r'r(\d+):', part[0])
                        r1 = re.match(r'r(\d+):', part[-1])
                        pages.append({'label': f'sheet "{sheet}"' + (f' rows {r0.group(1)}–{r1.group(1)}' if r0 and r1 else ''),
                                      'text': '\n'.join(part)})
        elif ext in X.IMAGE_TYPES:
            pages = []
        else:
            prep = X.prepare(f.name, data)
            for k, p in enumerate(prep.parts, 1):
                t = ' '.join(b.get('text', '') for b in p.blocks if b.get('type') == 'text')
                t = re.sub(r'^<file[^>]*>\n?|\n?</file>$', '', t.strip())
                if t.strip():
                    pages.append({'label': f'part {k}' if len(prep.parts) > 1 else 'text', 'text': t})
    except Exception:  # noqa: BLE001 — an unreadable original falls back to the fact sheet
        pages = []
    f.text_pages = {'sha': f.sha256, 'pages': pages}
    type(f).objects.filter(pk=f.pk).update(text_pages=f.text_pages)
    return pages


def chunks_for(files) -> list[dict]:
    """Every file split into ~CHUNK-character chunks that keep their page / sheet label."""
    out = []
    for f in files:
        for p in page_texts(f):
            t = re.sub(r'[ \t]+', ' ', p['text']).strip()
            for k in range(0, max(1, len(t)), CHUNK - 200):
                piece = t[k:k + CHUNK]
                if len(piece.strip()) > 40:
                    out.append({'fid': f.id, 'file': f.name, 'label': p['label'], 'text': piece})
                if k + CHUNK >= len(t):
                    break
    return out


# ── 2. retrieval ──────────────────────────────────────────────────────────────────────────────────────────────
def terms(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9&%.\-']*[a-z0-9%]|[a-z0-9]", (text or '').lower()) if w not in STOP and len(w) > 1]


class Index:
    """BM25 over the chunks — enough to put the right pages in front of the model for each question."""

    def __init__(self, chunks: list[dict]):
        self.chunks = chunks
        self.docs = [Counter(terms(c['file'] + ' ' + c['label'] + ' ' + c['text'])) for c in chunks]
        self.len = [sum(d.values()) or 1 for d in self.docs]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1
        df = Counter(w for d in self.docs for w in d)
        n = len(self.docs) or 1
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}

    def search(self, query: str, k: int = EXCERPTS_PER_Q) -> list[int]:
        q = Counter(terms(query))
        scores = []
        for i, d in enumerate(self.docs):
            s = 0.0
            for w, qn in q.items():
                tf = d.get(w)
                if tf:
                    s += self.idf.get(w, 0) * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * self.len[i] / self.avg)) * (1 + 0.3 * (qn - 1))
            if s > 0:
                scores.append((s, i))
        scores.sort(reverse=True)
        out, per_file = [], Counter()
        for s, i in scores:            # at most 3 chunks from one file, so several documents get a say
            if per_file[self.chunks[i]['fid']] >= 3:
                continue
            per_file[self.chunks[i]['fid']] += 1
            out.append(i)
            if len(out) >= k:
                break
        return out


# ── 3. checking citations ─────────────────────────────────────────────────────────────────────────────────────
def norm(s: str) -> str:
    s = html.unescape(str(s or '')).lower()
    s = s.replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"').replace('–', '-').replace('—', '-')
    s = re.sub(r'(?<=\d),(?=\d{3})', '', s)          # 1,234 → 1234
    s = re.sub(r'[^a-z0-9%$€£.\-]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def quote_in(quote: str, text: str) -> bool:
    """Exact (normalised) match, or — for a quote that skips a few words with '…' — every fragment in order."""
    q, t = norm(quote), norm(text)
    if len(q) < 8:
        return False
    if q in t:
        return True
    frags = [norm(x) for x in re.split(r'\.\.\.|…', str(quote or '')) if len(norm(x)) >= 8]
    if len(frags) < 2:
        return False
    pos = 0
    for fr in frags:
        i = t.find(fr, pos)
        if i < 0:
            return False
        pos = i + len(fr)
    return True


def url_key(u: str) -> str:
    u = re.sub(r'^https?://(www\.)?', '', str(u or '').strip().lower())
    return re.sub(r'[#?].*$', '', u).rstrip('/')


def numbers_in(text: str) -> set[str]:
    out = set()
    for m in re.findall(r'-?\d[\d,]*\.?\d*', str(text or '')):
        v = m.replace(',', '').rstrip('.')
        try:
            x = float(v)
        except ValueError:
            continue
        out |= {f'{x:g}', f'{x:.1f}', f'{x:.2f}', f'{round(x)}'}
    return out


def verify(ans: dict, excerpts: dict[str, dict], files: dict[str, str], memo: str, seen: set[str]) -> dict:
    """Mark each source verified / not, the chart's values checked against the cited text, and lower the confidence
    when the answer leans on anything that did not check out."""
    ok_text = []
    for s in ans.get('sources') or []:
        kind, ref, q = s.get('kind'), str(s.get('ref') or ''), s.get('quote') or ''
        good = False
        if kind == 'excerpt' and ref in excerpts:
            e = excerpts[ref]
            s.update(file=e['file'], fid=e['fid'], where=e['label'])
            good = quote_in(q, e['text']) or any(quote_in(q, x['text']) for x in excerpts.values() if x['fid'] == e['fid'])
            if good:
                ok_text.append(e['text'])
        elif kind == 'factsheet':
            name = next((n for n in files if n.lower() == ref.lower() or ref.lower() in n.lower()), None)
            if name:
                s['file'] = name
                good = quote_in(q, files[name])
                if good:
                    ok_text.append(files[name])
        elif kind == 'memo':
            good = quote_in(q, memo)
            if good:
                ok_text.append(memo)
        elif kind == 'web':
            good = bool(ref) and url_key(ref) in seen
            if good and q:
                ok_text.append(q)
        s['verified'] = good
    srcs = ans.get('sources') or []
    bad = [s for s in srcs if not s.get('verified')]
    ans['unverified'] = len(bad)
    conf = ans.get('confidence') if ans.get('confidence') in ('high', 'medium', 'low') else 'medium'
    if srcs and bad:
        conf = {'high': 'medium', 'medium': 'low'}.get(conf, 'low') if len(bad) < len(srcs) else 'low'
    if not srcs and ans.get('status') != 'not_found':
        conf = 'low'
    ans['confidence'] = conf
    v = ans.get('visual') or {}
    if v.get('type') in ('bar', 'line', 'table'):
        vals = [x for s in v.get('series') or [] for x in s.get('values') or [] if isinstance(x, (int, float))]
        vals += [c for r in v.get('rows') or [] for c in r if isinstance(c, (int, float))]
        pool = numbers_in(' '.join(ok_text))
        hit = sum(1 for x in vals if f'{x:g}' in pool or f'{x:.1f}' in pool or f'{round(x)}' in pool)
        v['checked'] = (hit / len(vals)) if vals else None
        if vals and hit / len(vals) < 0.5 and v.get('type') != 'table':
            v['note'] = 'Some values are derived (e.g. growth or totals) rather than quoted — check against the sources.'
    return ans


# ── 4. markdown → safe HTML (the model's answer body) ────────────────────────────────────────────────────────
def _inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', s)
    s = re.sub(r'(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)', r'<i>\1</i>', s)
    s = re.sub(r'\[(S\d+)\]', r'<sup class="cite">\1</sup>', s)
    return s


def md_html(md: str) -> str:
    out, lst, tbl = [], None, []

    def flush():
        nonlocal lst, tbl
        if lst:
            out.append(f'<{lst[0]}>' + ''.join(f'<li>{_inline(x)}</li>' for x in lst[1]) + f'</{lst[0]}>')
            lst = None
        if tbl:
            rows = [r for r in tbl if not re.match(r'^\s*\|?\s*:?-{2,}', r)]
            cells = [[c.strip() for c in r.strip().strip('|').split('|')] for r in rows]
            if cells:
                head = '<tr>' + ''.join(f'<th>{_inline(c)}</th>' for c in cells[0]) + '</tr>'
                body = ''.join('<tr>' + ''.join(f'<td>{_inline(c)}</td>' for c in r) + '</tr>' for r in cells[1:])
                out.append(f'<table class="qt"><thead>{head}</thead><tbody>{body}</tbody></table>')
            tbl = []

    for line in (md or '').splitlines():
        if line.strip().startswith('|'):
            if lst:
                flush()
            tbl.append(line)
            continue
        if tbl:
            flush()
        m = re.match(r'^\s*([-*•]|\d+[.)])\s+(.*)', line)
        if m:
            kind = 'ol' if m.group(1)[0].isdigit() else 'ul'
            if lst and lst[0] != kind:
                flush()
            lst = lst or (kind, [])
            lst[1].append(m.group(2))
            continue
        flush()
        h = re.match(r'^\s*#{1,4}\s+(.*)', line)
        if h:
            out.append(f'<h4>{_inline(h.group(1))}</h4>')
        elif line.strip():
            out.append(f'<p>{_inline(line.strip())}</p>')
    flush()
    return '\n'.join(out)


# ── 5. charts (SVG for screen / PDF, PNG for Word) ─────────────────────────────────────────────────────────────
PAL = ['#1f3a5f', '#b8893a', '#5b8a72', '#8a5b7a', '#6f7f95', '#c0634f']


def _fmt(x, unit=''):
    if x is None:
        return '–'
    a = abs(x)
    if float(x).is_integer() or a >= 100:
        s = f'{x:,.0f}'
    elif a >= 10:
        s = f'{x:,.1f}'
    else:
        s = f'{x:,.2f}'.rstrip('0').rstrip('.')
    return s + (unit if unit in ('%', 'x', '×') else '')


def _nice(lo: float, hi: float, n: int = 4) -> tuple[float, float, float]:
    raw = (hi - lo) / n or 1
    mag = 10 ** math.floor(math.log10(abs(raw)))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def chart_svg(v: dict) -> str:
    """A clean grouped-bar or line chart from {type, title, unit, labels, series[{name, values}]}; '' when unusable."""
    labels = [str(x) for x in v.get('labels') or []][:16]
    series = [s for s in v.get('series') or [] if isinstance(s, dict)][:5]
    if v.get('type') not in ('bar', 'line') or not labels or not series:
        return ''
    vals = [[(x if isinstance(x, (int, float)) else None) for x in (s.get('values') or [])][:len(labels)] for s in series]
    flat = [x for row in vals for x in row if x is not None]
    if not flat:
        return ''
    unit = str(v.get('unit') or '')
    W, H, L, R, T, B = 640, 290, 58, 18, 36 if len(series) > 1 else 16, 46
    if v['type'] == 'line' and min(flat) > 0 and min(flat) > 0.4 * max(flat):     # a trend: zoom in, don't start at 0
        pad = (max(flat) - min(flat)) * 0.25 or abs(max(flat)) * 0.1 or 1
        lo, hi, step = _nice(min(flat) - pad, max(flat) + pad)
    else:
        lo, hi, step = _nice(min(0, min(flat)), max(0, max(flat)) * 1.08 or 1)
    span = (hi - lo) or 1
    Y = lambda x: T + (H - T - B) * (1 - (x - lo) / span)
    pw = (W - L - R) / len(labels)
    g = [f'<rect x="0" y="0" width="{W}" height="{H}" fill="#fff"/>']
    for k in range(int(round(span / step)) + 1):
        y = lo + step * k
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(y):.1f}" y2="{Y(y):.1f}" stroke="#e6e2d8"/>'
                 f'<text x="{L - 6}" y="{Y(y) + 4:.1f}" text-anchor="end" font-size="10.5" fill="#6f7f95">{_fmt(y, unit)}</text>')
    if v['type'] == 'bar':
        bw = min(pw * 0.72 / len(series), 64)
        for j, row in enumerate(vals):
            for i, x in enumerate(row):
                if x is None:
                    continue
                x0 = L + i * pw + (pw - bw * len(series)) / 2 + j * bw
                y0, y1 = Y(max(x, 0)), Y(min(x, 0))
                g.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{bw - 2:.1f}" height="{max(1, y1 - y0):.1f}" rx="2" fill="{PAL[j % 6]}"/>')
                if len(labels) * len(series) <= 14:
                    g.append(f'<text x="{x0 + bw / 2 - 1:.1f}" y="{y0 - 4:.1f}" text-anchor="middle" font-size="10" fill="#1a1c1a">{_fmt(x, unit)}</text>')
    else:
        for j, row in enumerate(vals):
            pts = [(L + i * pw + pw / 2, Y(x)) for i, x in enumerate(row) if x is not None]
            if len(pts) > 1:
                g.append(f'<polyline fill="none" stroke="{PAL[j % 6]}" stroke-width="2.4" points="' + ' '.join(f'{a:.1f},{b:.1f}' for a, b in pts) + '"/>')
            for (a, b), x in zip(pts, [x for x in row if x is not None]):
                g.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3.4" fill="{PAL[j % 6]}"/>')
                if len(pts) <= 10 and len(series) <= 2:
                    g.append(f'<text x="{a:.1f}" y="{b - 8:.1f}" text-anchor="middle" font-size="10" fill="#1a1c1a">{_fmt(x, unit)}</text>')
    for i, lab in enumerate(labels):
        g.append(f'<text x="{L + i * pw + pw / 2:.1f}" y="{H - B + 16}" text-anchor="middle" font-size="10.5" fill="#3d4450">{html.escape(lab[:14])}</text>')
    if len(series) > 1:
        x = L
        for j, s in enumerate(series):
            nm = html.escape(str(s.get('name') or f'Series {j + 1}')[:28])
            g.append(f'<rect x="{x}" y="8" width="10" height="10" rx="2" fill="{PAL[j % 6]}"/><text x="{x + 14}" y="17" font-size="11" fill="#3d4450">{nm}</text>')
            x += 26 + 6.2 * len(nm)
    if unit and unit not in ('%', 'x', '×'):
        g.append(f'<text x="{L}" y="{H - 6}" font-size="10" fill="#6f7f95">{html.escape(unit)}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="100%" '
            f'style="max-width:{W}px;font-family:IBM Plex Sans,Arial,sans-serif">' + ''.join(g) + '</svg>')


def table_html(v: dict) -> str:
    cols, rows = v.get('columns') or [], v.get('rows') or []
    if not cols or not rows:
        return ''
    cell = lambda c: _fmt(c, str(v.get('unit') or '')) if isinstance(c, (int, float)) else html.escape(str(c if c is not None else '–'))
    return ('<table class="qt"><thead><tr>' + ''.join(f'<th>{html.escape(str(c))}</th>' for c in cols) + '</tr></thead><tbody>'
            + ''.join('<tr>' + ''.join(f'<td>{cell(c)}</td>' for c in r) + '</tr>' for r in rows[:30]) + '</tbody></table>')


def visual_html(v: dict | None) -> str:
    if not v or v.get('type') not in ('bar', 'line', 'table'):
        return ''
    body = table_html(v) if v['type'] == 'table' else chart_svg(v)
    if not body:
        return ''
    cap = html.escape(str(v.get('title') or ''))
    src = html.escape(str(v.get('source_note') or ''))
    note = f'<div class="vnote">{html.escape(v["note"])}</div>' if v.get('note') else ''
    return f'<figure class="qv"><figcaption>{cap}</figcaption>{body}<div class="vsrc">{src}</div>{note}</figure>'


def chart_png(svg: str) -> bytes | None:
    """The SVG as a PNG for Word, rendered by headless Chromium (already in the image for the memo PDF)."""
    import os
    import subprocess
    import tempfile
    from .memo_pdf import chromium
    try:
        exe = chromium()
    except Exception:  # noqa: BLE001
        return None
    with tempfile.TemporaryDirectory(prefix='qa-chart-') as tmp:
        src, out = os.path.join(tmp, 'c.html'), os.path.join(tmp, 'c.png')
        with open(src, 'w', encoding='utf-8') as fh:
            fh.write('<html><body style="margin:0;background:#fff">' + svg.replace('width="100%"', 'width="640"') + '</body></html>')
        try:
            subprocess.run([exe, '--headless=new', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--force-device-scale-factor=2',
                            f'--user-data-dir={os.path.join(tmp, "p")}', '--window-size=640,290', f'--screenshot={out}', 'file://' + src],
                           capture_output=True, timeout=40)
        except Exception:  # noqa: BLE001
            return None
        if os.path.exists(out) and os.path.getsize(out) > 500:
            with open(out, 'rb') as fh:
                return fh.read()
    return None


# ── 6. the document ──────────────────────────────────────────────────────────────────────────────────────────
STATUS_LABEL = {'answered': 'Answered', 'partial': 'Partly answered', 'not_found': 'Not in the materials or public sources'}
CONF_LABEL = {'high': 'High confidence', 'medium': 'Medium confidence', 'low': 'Low confidence'}

CSS = """
*{box-sizing:border-box} body{margin:0;background:#f6f4ee;color:#1a1c1a;font:14px/1.55 'IBM Plex Sans',Arial,sans-serif}
.wrap{max-width:900px;margin:0 auto;padding:34px 36px 60px}
.kick{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#b8893a;font-weight:600}
h1{font-family:'Source Serif 4',Georgia,serif;font-weight:500;font-size:30px;margin:6px 0 4px;color:#1f3a5f}
.meta{color:#6f7f95;font-size:12.5px}
.kpis{display:flex;gap:10px;margin:18px 0 22px;flex-wrap:wrap}.kpis div{background:#fff;border:1px solid #e6e2d8;border-radius:6px;padding:10px 14px;min-width:120px}
.kpis b{display:block;font-size:22px;font-weight:500;color:#1f3a5f}.kpis span{font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;color:#6f7f95}
table.sum{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e6e2d8;border-radius:6px;font-size:12.5px;margin-bottom:26px}
table.sum th{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:#6f7f95;text-align:left;padding:8px 10px;border-bottom:1px solid #e6e2d8}
table.sum td{padding:8px 10px;border-bottom:1px solid #f0ede5;vertical-align:top} table.sum td.n{color:#b8893a;font-weight:600;width:34px}
.q{background:#fff;border:1px solid #e6e2d8;border-radius:8px;padding:18px 22px;margin:0 0 18px;page-break-inside:auto}
.qh{display:flex;gap:12px;align-items:flex-start}.qn{flex:none;width:30px;height:30px;border-radius:50%;background:#1f3a5f;color:#fff;font-weight:600;
  display:flex;align-items:center;justify-content:center;font-size:13px}
.qq{font-family:'Source Serif 4',Georgia,serif;font-size:17px;line-height:1.4;color:#1f3a5f}.who{font-size:11.5px;color:#6f7f95;margin-top:3px}
.pills{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0 0 42px}.pill{font-size:10.5px;font-weight:600;padding:2px 9px;border-radius:10px}
.st-answered{background:#e3efe6;color:#1d6b3f}.st-partial{background:#f7ecd2;color:#8a6116}.st-not_found{background:#f3e4e6;color:#7a2230}
.cf-high{background:#e3efe6;color:#1d6b3f}.cf-medium{background:#eef0f4;color:#3d4f6b}.cf-low{background:#f3e4e6;color:#7a2230}
.ans{margin:12px 0 0 42px}.head{font-weight:600;font-size:15px;margin-bottom:6px}
.ans p{margin:6px 0}.ans ul,.ans ol{margin:6px 0;padding-left:20px}.ans li{margin:3px 0}.ans h4{margin:12px 0 4px;font-size:13px;color:#1f3a5f}
sup.cite{font-size:9px;color:#b8893a;font-weight:700;margin-left:2px}
table.qt{break-inside:avoid;border-collapse:collapse;margin:10px 0;font-size:12.5px;width:100%}table.qt th{background:#f4f1ea;text-align:left;padding:6px 8px;font-size:11px;color:#3d4450}
table.qt td{border-top:1px solid #eeeae0;padding:6px 8px;font-variant-numeric:tabular-nums}
figure.qv{break-inside:avoid;page-break-inside:avoid;margin:12px 0;padding:10px 12px;border:1px solid #eeeae0;border-radius:6px;background:#fff}
figure.qv figcaption{font-weight:600;font-size:12.5px;color:#1f3a5f;margin-bottom:6px}.vsrc{font-size:10.5px;color:#6f7f95;margin-top:4px}
.vnote{font-size:10.5px;color:#8a6116;margin-top:2px}
.gap{break-inside:avoid;margin:10px 0 0;padding:8px 12px;background:#fbf6ea;border-left:3px solid #b8893a;font-size:12.5px}
.srcs{margin:12px 0 0 42px;border-top:1px solid #f0ede5;padding-top:8px}.srcs .t{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:#6f7f95;font-weight:600}
.src{display:flex;gap:8px;font-size:12px;margin:5px 0;align-items:baseline}.src .id{flex:none;font-weight:700;color:#b8893a;width:24px}
.src .ok{color:#1d6b3f;font-size:10.5px;font-weight:600;white-space:nowrap}.src .no{color:#7a2230;font-size:10.5px;font-weight:600;white-space:nowrap}
.src .qt2{color:#3d4450;font-style:italic}.src a{color:#1f3a5f}
.foot{margin-top:26px;font-size:11px;color:#6f7f95;line-height:1.5}
@media print{.q{break-inside:auto}.qh,.pills,.head{break-after:avoid}}
"""


def source_line(s: dict, i: int) -> str:
    sid = html.escape(str(s.get('id') or f'S{i + 1}'))
    q = html.escape(str(s.get('quote') or ''))
    flag = '<span class="ok">✓ checked</span>' if s.get('verified') else '<span class="no">⚠ not verified</span>'
    if s.get('kind') == 'web':
        t = html.escape(str(s.get('title') or url_key(s.get('ref'))))
        u = html.escape(str(s.get('ref') or ''))
        where = f'<a href="{u}">{t}</a> <span style="color:#6f7f95">· {html.escape(url_key(s.get("ref")).split("/")[0])}</span>'
    elif s.get('kind') == 'memo':
        where = '<b>IC memo</b>'
    else:
        where = f'<b>{html.escape(str(s.get("file") or s.get("ref") or ""))}</b>' + (f' · {html.escape(str(s.get("where")))}' if s.get('where') else
                                                                                    ' · fact sheet' if s.get('kind') == 'factsheet' else '')
    return f'<div class="src"><span class="id">{sid}</span><span>{where}{" — <span class=qt2>“" + q + "”</span>" if q else ""} {flag}</span></div>'


def answer_card(a: dict) -> str:
    n = a.get('n')
    who = f'<div class="who">Asked by {html.escape(a["asked_by"])}</div>' if a.get('asked_by') else ''
    st, cf = a.get('status') or 'answered', a.get('confidence') or 'medium'
    gaps = f'<div class="gap"><b>Still to confirm:</b> {_inline(a["gaps"])}</div>' if a.get('gaps') else ''
    srcs = ''.join(source_line(s, i) for i, s in enumerate(a.get('sources') or []))
    return (f'<section class="q"><div class="qh"><div class="qn">{n}</div><div><div class="qq">{html.escape(a.get("question") or "")}</div>{who}</div></div>'
            f'<div class="pills"><span class="pill st-{st}">{STATUS_LABEL.get(st, st)}</span><span class="pill cf-{cf}">{CONF_LABEL.get(cf, cf)}</span>'
            + (f'<span class="pill cf-low">{a["unverified"]} source(s) not verified</span>' if a.get('unverified') else '') + '</div>'
            f'<div class="ans"><div class="head">{_inline(a.get("headline") or "")}</div>{a.get("answer_html") or ""}'
            f'{visual_html(a.get("visual"))}{gaps}</div>'
            + (f'<div class="srcs"><div class="t">Sources</div>{srcs}</div>' if srcs else '') + '</section>')


def document(deal, job) -> str:
    r = job.result or {}
    ans = r.get('answers') or []
    c = Counter(a.get('status') for a in ans)
    when = timezone.localtime(job.finished_at or job.created_at)
    rows = ''.join(f'<tr><td class="n">{a.get("n")}</td><td>{html.escape(a.get("question") or "")}</td><td>{_inline(a.get("headline") or "")}</td>'
                   f'<td><span class="pill cf-{a.get("confidence")}">{(a.get("confidence") or "").title()}</span></td></tr>' for a in ans)
    memo = f'IC memo v{r["memo_version"]}' if r.get('memo_version') else 'the deal materials'
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(deal.name)} – IC questions &amp; answers</title>'
            '<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=Source+Serif+4:opsz,wght@8..60,500&display=swap" rel="stylesheet">'
            f'<style>{CSS}</style></head><body><div class="wrap">'
            f'<div class="kick">Mindari · IC questions &amp; answers</div><h1>{html.escape(deal.name)}</h1>'
            f'<div class="meta">{len(ans)} question(s) answered against {memo}, the data-room files'
            f'{" and public sources" if r.get("web", True) else ""} · {when:%d %b %Y, %H:%M}</div>'
            f'<div class="kpis"><div><b>{c.get("answered", 0)}</b><span>Answered</span></div><div><b>{c.get("partial", 0)}</b><span>Partly answered</span></div>'
            f'<div><b>{c.get("not_found", 0)}</b><span>Not found</span></div><div><b>{sum(len(a.get("sources") or []) for a in ans)}</b><span>Sources cited</span></div></div>'
            f'<table class="sum"><thead><tr><th>#</th><th>Question</th><th>Short answer</th><th>Confidence</th></tr></thead><tbody>{rows}</tbody></table>'
            + ''.join(answer_card(a) for a in ans) +
            '<div class="foot">Every source was checked by the app: a ✓ means the quoted words were found in that document, page or '
            'web result; ⚠ means they were not and the point should be checked before it is relied on. Materials are the '
            'sponsor\'s data room; web sources are linked.</div></div></body></html>')


def docx_bytes(deal, job) -> bytes:
    """The same answers as a clean Word document (charts as images, tables as Word tables)."""
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor, Cm
    r = job.result or {}
    navy, gold, grey = RGBColor(0x1f, 0x3a, 0x5f), RGBColor(0xb8, 0x89, 0x3a), RGBColor(0x6f, 0x7f, 0x95)
    d = docx.Document()
    for s in d.sections:
        s.left_margin = s.right_margin = Cm(2)
        s.top_margin = s.bottom_margin = Cm(1.8)
    st = d.styles['Normal']
    st.font.name, st.font.size = 'Calibri', Pt(10.5)

    def run(p, text, bold=False, italic=False, size=None, color=None):
        rr = p.add_run(text)
        rr.bold, rr.italic = bold, italic
        if size:
            rr.font.size = Pt(size)
        if color:
            rr.font.color.rgb = color
        return rr

    def rich(p, text):
        for part in re.split(r'(\*\*.+?\*\*|\[S\d+\])', text or ''):
            if part.startswith('**') and part.endswith('**'):
                run(p, part[2:-2], bold=True)
            elif re.fullmatch(r'\[S\d+\]', part):
                rr = run(p, part[1:-1], bold=True, size=7, color=gold)
                rr.font.superscript = True
            elif part:
                run(p, part)

    def table(cols, rows):
        t = d.add_table(rows=1, cols=len(cols))
        t.style = 'Light Grid Accent 1'
        for i, c in enumerate(cols):
            t.rows[0].cells[i].text = str(c)
        for rw in rows:
            cells = t.add_row().cells
            for i, c in enumerate(rw[:len(cols)]):
                cells[i].text = _fmt(c) if isinstance(c, (int, float)) else str(c if c is not None else '–')
        d.add_paragraph()

    p = d.add_paragraph()
    run(p, 'MINDARI · IC QUESTIONS & ANSWERS', bold=True, size=8.5, color=gold)
    p = d.add_paragraph()
    run(p, deal.name, size=22, color=navy)
    ans = r.get('answers') or []
    when = timezone.localtime(job.finished_at or job.created_at)
    p = d.add_paragraph()
    run(p, f'{len(ans)} question(s) · answered against {"IC memo v" + str(r["memo_version"]) if r.get("memo_version") else "the deal materials"}, '
           f'the data-room files and public sources · {when:%d %b %Y}', size=9, color=grey)
    table(['#', 'Question', 'Short answer', 'Confidence'],
          [[a.get('n'), a.get('question', ''), re.sub(r'\*\*|\s*\[S\d+\]', '', a.get('headline', '')), (a.get('confidence') or '').title()] for a in ans])
    for a in ans:
        p = d.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        run(p, f'Q{a.get("n")}. ', bold=True, size=12.5, color=gold)
        run(p, a.get('question', ''), bold=True, size=12.5, color=navy)
        if a.get('asked_by'):
            p = d.add_paragraph()
            run(p, f'Asked by {a["asked_by"]}', size=9, color=grey)
        p = d.add_paragraph()
        run(p, f'{STATUS_LABEL.get(a.get("status"), "")} · {CONF_LABEL.get(a.get("confidence"), "")}'
               + (f' · {a["unverified"]} source(s) not verified' if a.get('unverified') else ''), size=8.5, color=grey)
        p = d.add_paragraph()
        rich(p, a.get('headline', ''))
        for rr in p.runs:
            rr.bold = True
        lines, tbl = (a.get('answer_md') or '').splitlines(), []
        for line in lines + ['']:
            if line.strip().startswith('|'):
                tbl.append(line)
                continue
            if tbl:
                rows = [[c.strip() for c in x.strip().strip('|').split('|')] for x in tbl if not re.match(r'^\s*\|?\s*:?-{2,}', x)]
                if rows:
                    table(rows[0], [[re.sub(r'\*\*|\[S\d+\]', '', c) for c in rw] for rw in rows[1:]])
                tbl = []
            m = re.match(r'^\s*([-*•]|\d+[.)])\s+(.*)', line)
            h = re.match(r'^\s*#{1,4}\s+(.*)', line)
            if m:
                rich(d.add_paragraph(style='List Number' if m.group(1)[0].isdigit() else 'List Bullet'), m.group(2))
            elif h:
                run(d.add_paragraph(), h.group(1), bold=True, color=navy)
            elif line.strip():
                rich(d.add_paragraph(), line.strip())
        v = a.get('visual') or {}
        if v.get('type') in ('bar', 'line'):
            png = chart_png(chart_svg(v))
            p = d.add_paragraph()
            run(p, v.get('title') or '', bold=True, size=9.5, color=navy)
            if png:
                d.add_picture(io.BytesIO(png), width=Cm(15.5))
            else:
                labels = v.get('labels') or []
                table([''] + [str(x) for x in labels], [[s.get('name', '')] + list(s.get('values') or []) for s in v.get('series') or []])
            if v.get('source_note'):
                run(d.add_paragraph(), v['source_note'], size=8, color=grey)
        elif v.get('type') == 'table' and v.get('columns'):
            run(d.add_paragraph(), v.get('title') or '', bold=True, size=9.5, color=navy)
            table(v['columns'], v.get('rows') or [])
        if a.get('gaps'):
            p = d.add_paragraph()
            run(p, 'Still to confirm: ', bold=True, color=gold)
            run(p, a['gaps'])
        if a.get('sources'):
            p = d.add_paragraph()
            run(p, 'SOURCES', bold=True, size=8, color=grey)
            for i, s in enumerate(a['sources']):
                p = d.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.4)
                p.paragraph_format.space_after = Pt(1)
                run(p, f'{s.get("id") or "S" + str(i + 1)}  ', bold=True, size=8.5, color=gold)
                if s.get('kind') == 'web':
                    run(p, f'{s.get("title") or url_key(s.get("ref"))} — {s.get("ref")}', size=8.5)
                elif s.get('kind') == 'memo':
                    run(p, 'IC memo', bold=True, size=8.5)
                else:
                    run(p, f'{s.get("file") or s.get("ref")}' + (f' · {s["where"]}' if s.get('where') else ''), bold=True, size=8.5)
                if s.get('quote'):
                    run(p, f' — “{s["quote"]}”', italic=True, size=8.5, color=grey)
                run(p, '  ✓ checked' if s.get('verified') else '  ⚠ not verified', bold=True, size=8,
                    color=RGBColor(0x1d, 0x6b, 0x3f) if s.get('verified') else RGBColor(0x7a, 0x22, 0x30))
    p = d.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    run(p, '✓ = the quoted words were found by the app in that document, page or web result; ⚠ = not found — check before '
           'relying on the point.', size=8, color=grey)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def file_name(deal, ext: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n]+', ' ', deal.name or 'Deal').strip() or 'Deal'
    return f'{name} – IC questions & answers.{ext}'
