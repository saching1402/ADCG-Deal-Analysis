"""Net returns on ADCG's own fee terms — computed by the app, never by the model (deal lead, 23-Dec-26).

The materials (PPM / IM / model) often show net returns after THEIR fee stack (e.g. a feeder's fees). When the deal lead
says ADCG has negotiated different terms (in a review comment, the deal notes or the run instructions), the gross cases
are taken from the materials and the net MOIC / IRR are recomputed here on ADCG's terms — so the memo, the key facts and
the score reflect what ADCG actually earns. The model also lists where the Excel model and the IM / PPM differ.
"""
from __future__ import annotations

import html
import math
import re

FEE_TALK = re.compile(r'\b(management fee|mgmt fee|fees?\b|carry|carried interest|promote|hurdle|preferred return|pref\b|'
                      r'catch[- ]?up|net (returns?|irr|moic|multiple)|\d+(\.\d+)?\s*%\s*/\s*\d+\s*%)', re.I)


def _f(x) -> float | None:
    """'2.3x' / '21%' / 0.21 / '1.5' → float (percentages as fractions when given with %)."""
    if x is None or x == '':
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace(',', '')
    m = re.search(r'-?\d+(\.\d+)?', s)
    if not m:
        return None
    v = float(m.group())
    return v / 100 if '%' in s else v


def rate(x) -> float | None:
    """A rate given as 1.5, '1.5%', 0.015 or '20%' → fraction."""
    v = _f(x)
    if v is None:
        return None
    return v / 100 if v > 1 else v


def irr(flows: list[tuple[float, float]]) -> float | None:
    """IRR of (time in years, amount) flows by bisection."""
    def npv(r):
        return sum(a / (1 + r) ** t for t, a in flows)
    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def net_from_gross(gross_moic: float, hold: float, fee: float = 0.0, carry: float = 0.0, hurdle: float = 0.0,
                   catch_up: bool = True, upfront: float = 0.0) -> dict:
    """One investment of 1.0 at t=0, exit at `hold` years for gross_moic. Management fee paid yearly on invested capital
    (part-year pro rata) on top of the investment; carry on total profit (full catch-up) once the LP's post-fee IRR clears
    the hurdle — never taking the LP below the hurdle — or, without catch-up, on the profit above the hurdle."""
    hold = max(0.25, float(hold))
    flows = [(0.0, -1.0 - upfront)]
    t, paid = 0.0, upfront
    while t < hold - 1e-9:
        f = fee * min(1.0, hold - t)
        flows.append((t, -f))
        paid += f
        t += 1.0
    proceeds = gross_moic
    contributed = 1.0 + paid
    profit = proceeds - contributed
    carry_amt = 0.0
    if carry and profit > 0:
        pre = irr(flows + [(hold, proceeds)])
        if pre is not None and pre > hurdle:
            hurdle_value = sum(-a * (1 + hurdle) ** (hold - tt) for tt, a in flows)   # contributions compounded at the hurdle
            if catch_up:
                carry_amt = min(carry * profit, max(0.0, proceeds - hurdle_value))
            else:
                carry_amt = carry * max(0.0, proceeds - hurdle_value)
    dist = proceeds - carry_amt
    r = irr(flows + [(hold, dist)])
    return {'net_moic': round(dist / contributed, 2), 'net_irr': None if r is None else round(r, 4),
            'fees': round(paid, 4), 'carry': round(carry_amt, 4)}


def gross_from_net(net_moic: float, hold: float, fee=0.0, carry=0.0, hurdle=0.0, catch_up=True, upfront=0.0) -> float | None:
    """The gross multiple that nets to `net_moic` under a fee stack (bisection) — used to restate figures the materials
    give only net of THEIR fees."""
    lo, hi = max(0.01, net_moic * 0.5), max(net_moic * 5, 1.5)
    f = lambda g: net_from_gross(g, hold, fee, carry, hurdle, catch_up, upfront)['net_moic'] - net_moic
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid) < 0:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 3)


def calibrate(ref_gross: float, ref_net: float, hold: float, fee: float, carry: float, hurdle: float, upfront: float) -> float:
    """Extra annual drag (admin, cost-of-capital, feeder costs…) so the materials' own fee model reproduces their
    reference case exactly: f(ref_gross) == ref_net."""
    lo, hi = -0.05, 0.25
    f = lambda d: net_from_gross(ref_gross, hold, fee + d, carry, hurdle, True, upfront)['net_moic'] - ref_net
    if f(lo) < 0 or f(hi) > 0:
        return 0.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 5)


def hold_from(moic: float | None, irr_: float | None) -> float | None:
    if moic and irr_ and moic > 0 and irr_ > -0.99 and irr_ != 0:
        return math.log(moic) / math.log(1 + irr_)
    return None


def compute(meta: dict) -> dict:
    """meta from the model: {cases[], materials_fees{}, adcg_fees{}, model_vs_cim[]} → cleaned + ADCG nets per case."""
    adcg = meta.get('adcg_fees') if isinstance(meta.get('adcg_fees'), dict) else {}
    terms = {'fee': rate(adcg.get('mgmt_fee')), 'carry': rate(adcg.get('carry')), 'hurdle': rate(adcg.get('hurdle')),
             'catch_up': adcg.get('catch_up') is not False, 'source': str(adcg.get('source') or '')[:200],
             'fee_basis': str(adcg.get('fee_basis') or 'invested capital')[:80]}
    has_terms = any(terms[k] is not None for k in ('fee', 'carry'))
    cases = []
    for c in meta.get('cases') or []:
        if not isinstance(c, dict):
            continue
        gm, gi = _f(c.get('gross_moic')), rate(c.get('gross_irr'))
        hold = _f(c.get('hold_years')) or hold_from(gm, gi)
        row = {'name': str(c.get('name') or 'Case')[:60], 'gross_moic': gm, 'gross_irr': gi, 'reference': bool(c.get('reference')),
               'hold_years': round(hold, 1) if hold else None,
               'net_moic_materials': _f(c.get('net_moic_materials')), 'net_irr_materials': rate(c.get('net_irr_materials')),
               'basis': str(c.get('basis') or '')[:160], 'source': str(c.get('source') or '')[:120]}
        if not gm and gi and hold:
            row['gross_moic'] = gm = round((1 + gi) ** hold, 2)
        row['level'] = c.get('level') if c.get('level') in ('deal', 'co_investor', 'investor_net') else 'deal'
        # ADCG is the co-investor: its fees apply to the DEAL-level gross only, never on top of another investor's case
        if has_terms and gm and hold and row['level'] == 'deal':
            row.update({'adcg_' + k: v for k, v in net_from_gross(gm, hold, terms['fee'] or 0, terms['carry'] or 0,
                                                                  terms['hurdle'] or 0, terms['catch_up']).items()})
        cases.append(row)
    cases.sort(key=lambda c: c['level'] != 'deal')   # the deal-level case leads (headline "Net to ADCG")
    mf = meta.get('materials_fees') if isinstance(meta.get('materials_fees'), dict) else {}
    # the materials' own fee model, calibrated on a case they give both gross and net for — then figures they give only
    # net (sensitivities, offering case) are restated: implied gross → ADCG net
    m_fee, m_carry, m_hurdle = rate(mf.get('mgmt_fee')) or 0, rate(mf.get('carry') or mf.get('performance_fee')) or 0, rate(mf.get('hurdle')) or 0
    m_up = (rate(mf.get('upfront_fee')) or 0) + (rate(mf.get('underwriting_fee')) or 0)
    m_other = rate(mf.get('other_annual_fees')) or 0
    ref = next((c for c in cases if c.get('reference') and c['gross_moic'] and c['net_moic_materials'] and c['hold_years']), None) \
        or next((c for c in cases if c['gross_moic'] and c['net_moic_materials'] and c['hold_years']), None)
    drag = calibrate(ref['gross_moic'], ref['net_moic_materials'], ref['hold_years'], m_fee + m_other, m_carry, m_hurdle, m_up) if ref else 0.0
    base_hold = (ref or {}).get('hold_years') or next((c['hold_years'] for c in cases if c.get('hold_years')), None)
    sens = []
    for x in meta.get('sensitivities') or []:
        if not isinstance(x, dict) or not x.get('name'):
            continue
        hold = _f(x.get('hold_years')) or base_hold
        nm, ni, gm = _f(x.get('net_moic_materials')), rate(x.get('net_irr_materials')), _f(x.get('gross_moic'))
        implied = False
        if not gm and nm and hold and (ref or m_fee or m_carry):
            gm = gross_from_net(nm, hold, m_fee + m_other + drag, m_carry, m_hurdle, True, m_up)
            implied = gm is not None
        row = {'name': str(x['name'])[:70], 'net_moic_materials': nm, 'net_irr_materials': ni, 'gross_moic': gm,
               'implied_gross': implied, 'hold_years': round(hold, 1) if hold else None, 'source': str(x.get('source') or '')[:80]}
        if has_terms and gm and hold:
            row.update({'adcg_' + k: v for k, v in net_from_gross(gm, hold, terms['fee'] or 0, terms['carry'] or 0,
                                                                  terms['hurdle'] or 0, terms['catch_up']).items()})
        sens.append(row)
    mvc = [{k: str(x.get(k) or '')[:220] for k in ('item', 'model', 'im', 'diff', 'note')}
           for x in meta.get('model_vs_cim') or [] if isinstance(x, dict) and x.get('item')][:14]
    return {'cases': cases, 'sensitivities': sens, 'adcg_terms': terms if has_terms else None,
            'materials_drag': drag if ref else None,
            'materials_fees': {k: str(mf.get(k) or '')[:160] for k in ('mgmt_fee', 'carry', 'hurdle', 'upfront_fee', 'underwriting_fee', 'other_annual_fees', 'basis', 'source')},
            'model_vs_cim': mvc}


def _x(v):
    return '—' if v is None else f'{v:.2f}×'


def _p(v):
    return '—' if v is None else f'{v * 100:.1f}%'


def terms_text(t: dict | None) -> str:
    if not t:
        return ''
    bits = []
    if t.get('fee') is not None:
        bits.append(f'{t["fee"] * 100:g}% management fee on {t.get("fee_basis") or "invested capital"}')
    if t.get('carry') is not None:
        bits.append(f'{t["carry"] * 100:g}% carry' + (f' over an {t["hurdle"] * 100:g}% hurdle' if t.get('hurdle') else '')
                    + (' (full catch-up)' if t.get('catch_up') and t.get('hurdle') else ''))
    return ', '.join(bits)


def brief(r: dict | None) -> str:
    """Authoritative text for the prompts."""
    if not r or not r.get('cases'):
        return ''
    t = r.get('adcg_terms')
    lines = ['<net_returns_computed_by_the_app>',
             'AUTHORITATIVE — computed by the app from the materials\' GROSS cases' + (f' on ADCG\'s negotiated terms ({terms_text(t)})' if t else '')
             + '. Use these figures wherever net returns appear (key-facts grid, Deal Overview, §8 Returns, Pros & Cons, '
               'Recommendation) and never repeat the materials\' net figures as ADCG\'s returns. Do not recompute them.']
    for c in r['cases']:
        lines.append(f'- {c["name"]}: gross {_x(c["gross_moic"])} / {_p(c["gross_irr"])} over {c["hold_years"] or "?"} yrs; '
                     f'materials net {_x(c["net_moic_materials"])} / {_p(c["net_irr_materials"])} ({c["basis"] or "materials basis"})'
                     + (f'; ADCG net {_x(c.get("adcg_net_moic"))} / {_p(c.get("adcg_net_irr"))}' if t else ''))
    for x in r.get('sensitivities') or []:
        imp = " (implied from the materials' fee stack)" if x.get('implied_gross') else ''
        lines.append(f'- Sensitivity "{x["name"]}": materials net {_x(x["net_moic_materials"])} / {_p(x["net_irr_materials"])}; '
                     f'gross {_x(x["gross_moic"])}{imp}'
                     + (f'; ADCG net {_x(x.get("adcg_net_moic"))} / {_p(x.get("adcg_net_irr"))}' if t else ''))
    if r.get('model_vs_cim'):
        lines.append('Model vs IM / PPM differences: ' + '; '.join(f'{m["item"]}: model {m["model"]} vs IM {m["im"]}' for m in r['model_vs_cim']))
    lines.append('</net_returns_computed_by_the_app>')
    return '\n'.join(lines)


def block_html(r: dict | None) -> str:
    """The app-built returns table (inside <!--rt--> markers) for §8."""
    if not r or not r.get('cases'):
        return ''
    t = r.get('adcg_terms')
    e = html.escape
    head = ('<tr><th>Case</th><th>Gross MOIC / IRR</th><th>Hold</th><th>Net in the materials</th>'
            + ('<th>ADCG net on negotiated terms</th><th>Δ vs materials</th>' if t else '') + '</tr>')
    rows = []
    for c in r['cases']:
        d = ''
        if t and c.get('adcg_net_moic') is not None and c.get('net_moic_materials') is not None:
            dm = c['adcg_net_moic'] - c['net_moic_materials']
            di = (c.get('adcg_net_irr') or 0) - (c.get('net_irr_materials') or 0) if c.get('net_irr_materials') is not None else None
            d = f'{dm:+.2f}×' + (f' / {di * 100:+.1f} pts' if di is not None else '')
        src = f'<div class="rt-src">{e(c["source"])}</div>' if c.get('source') else ''
        lvl = {'co_investor': 'co-investor case as the materials show it — ADCG fees not applied on top',
               'investor_net': 'an investor\'s net view — for reference'}.get(c.get('level', 'deal'))
        if lvl:
            src = (src or '') + f'<div class="rt-src">{e(lvl)}</div>'
        adcg = (f'<td class="rt-adcg">{_x(c.get("adcg_net_moic"))} / {_p(c.get("adcg_net_irr"))}</td><td>{d}</td>' if t else '')
        rows.append(f'<tr><td><b>{e(c["name"])}</b>{src}</td>'
                    f'<td>{_x(c["gross_moic"])} / {_p(c["gross_irr"])}</td><td>{c["hold_years"] or "—"} yrs</td>'
                    f'<td>{_x(c["net_moic_materials"])} / {_p(c["net_irr_materials"])}</td>' + adcg + '</tr>')
    srows = []
    for x in r.get('sensitivities') or []:
        d = ''
        if t and x.get('adcg_net_moic') is not None and x.get('net_moic_materials') is not None:
            d = f'{x["adcg_net_moic"] - x["net_moic_materials"]:+.2f}×'
            if x.get('adcg_net_irr') is not None and x.get('net_irr_materials') is not None:
                d += f' / {(x["adcg_net_irr"] - x["net_irr_materials"]) * 100:+.1f} pts'
        g = _x(x['gross_moic']) + (' <span class="rt-imp">implied</span>' if x.get('implied_gross') else '')
        srows.append(f'<tr><td><b>{e(x["name"])}</b></td><td>{_x(x["net_moic_materials"])} / {_p(x["net_irr_materials"])}</td><td>{g}</td>'
                     + (f'<td class="rt-adcg">{_x(x.get("adcg_net_moic"))} / {_p(x.get("adcg_net_irr"))}</td><td>{d}</td>' if t else '') + '</tr>')
    sens = ('<div class="rt-sub">Sensitivities</div><table class="rt-t"><tr><th>Sensitivity</th><th>Net in the materials</th><th>Gross</th>'
            + ('<th>ADCG net on negotiated terms</th><th>Δ vs materials</th>' if t else '') + '</tr>' + ''.join(srows) + '</table>') if srows else ''
    mf = r.get('materials_fees') or {}
    mat = ', '.join(x for x in (mf.get('mgmt_fee') and f'{mf["mgmt_fee"]} fee', mf.get('carry') and f'{mf["carry"]} carry',
                                mf.get('hurdle') and f'{mf["hurdle"]} hurdle') if x)
    tsrc = f' ({e(t["source"])})' if t and t.get('source') else ''
    cap = (f'Net returns recomputed by the app from the materials\' gross cases on <b>ADCG\'s negotiated terms</b> — '
           f'{e(terms_text(t))}{tsrc}. ' if t else 'Returns as presented in the materials. ')
    cap += (f'The materials\' net figures assume {e(mat)}{" — " + e(mf["basis"]) if mf.get("basis") else ""}. ' if mat else '')
    if srows and any(x.get('implied_gross') for x in r.get('sensitivities') or []):
        cap += ('"Implied" gross figures are backed out of the materials\' own fee stack, calibrated so it reproduces their base case '
                'exactly, then re-netted on ADCG\'s terms. ')
    cap += 'Single-cheque approximation: fees yearly on invested capital, carry at exit; confirm against the final LPA / side letter.'
    return ('<!--rt--><div class="rt"><div class="rt-h">Net returns — ' + ('ADCG terms vs the materials' if t else 'as presented')
            + '</div><table class="rt-t">' + head + ''.join(rows) + '</table>' + sens + f'<div class="rt-cap">{cap}</div></div><!--/rt-->')


def mvc_html(r: dict | None) -> str:
    """Model vs IM / PPM differences (inside <!--mvc--> markers) for §6 — easy to check and to re-run."""
    rows = (r or {}).get('model_vs_cim') or []
    if not rows:
        return ''
    e = html.escape
    body = ''.join(f'<tr><td><b>{e(m["item"])}</b></td><td>{e(m["model"])}</td><td>{e(m["im"])}</td><td>{e(m["diff"])}</td>'
                   f'<td>{e(m["note"])}</td></tr>' for m in rows)
    return ('<!--mvc--><div class="rt mvc"><div class="rt-h">Model vs IM / PPM — where they differ</div><table class="rt-t">'
            '<tr><th>Item</th><th>Excel model</th><th>IM / PPM</th><th>Difference</th><th>Likely reason / what to confirm</th></tr>'
            + body + '</table><div class="rt-cap">Listed by the app from the data room; the memo grounds on the IM / PPM and '
            'notes where the model differs.</div></div><!--/mvc-->')


CSS = ('<style id="rt-css">.rt{margin:14px 0 18px;border:1px solid #d9d3c3;border-radius:4px;background:#fffdf7;padding:12px 14px}'
       '.rt-h{font:600 11px/1.3 "IBM Plex Mono",monospace;letter-spacing:.12em;text-transform:uppercase;color:#8a6d1f;margin-bottom:8px}'
       '.rt-t{width:100%;border-collapse:collapse;font-size:13px}.rt-t th{text-align:left;font-weight:600;font-size:11px;color:#5a6378;'
       'border-bottom:1px solid #d9d3c3;padding:5px 6px}.rt-t td{border-bottom:1px solid #eee7d6;padding:6px;vertical-align:top}'
       '.rt-adcg{font-weight:700;color:#0f1f3d;background:#f4efe0}.rt-src{font-size:10.5px;color:#8a8f9c}'
       '.rt-cap{font-size:11.5px;color:#6b7183;margin-top:8px;line-height:1.45}.rt-sub{font-weight:600;font-size:12px;color:#0f1f3d;margin:12px 0 4px}'
       '.rt-imp{font-size:9.5px;padding:0 5px;border-radius:8px;background:#eee7d6;color:#7a6a3c;margin-left:4px}</style>')

RET_HEAD = re.compile(r'(<h2[^>]*>\s*(?:8|7|III?)\s*·[^<]*Returns[^<]*</h2>)', re.I)
FIN_HEAD = re.compile(r'(<h2[^>]*>\s*(?:6|5)\s*·[^<]*(?:Financials|Business Plan)[^<]*</h2>)', re.I)


def insert(doc: str, r: dict | None) -> str:
    """Put (or refresh) the returns table under the Returns heading and the model-vs-IM table under the Financials heading."""
    doc = re.sub(r'<!--rt-->.*?<!--/rt-->', '', doc, flags=re.S)
    doc = re.sub(r'<!--mvc-->.*?<!--/mvc-->', '', doc, flags=re.S)
    blk, mvc = block_html(r), mvc_html(r)
    if not blk and not mvc:
        return doc
    if 'id="rt-css"' not in doc:
        doc = doc.replace('</head>', CSS + '</head>', 1) if '</head>' in doc else CSS + doc
    if blk:
        doc, n = RET_HEAD.subn(lambda m: m.group(1) + blk, doc, count=1)
        if not n:
            doc = re.sub(r'(<h2 class="part">\s*II\b)', lambda m: blk + m.group(1), doc, count=1)
    if mvc:
        doc, n = FIN_HEAD.subn(lambda m: m.group(1) + mvc, doc, count=1)
        if not n and blk:
            doc = doc.replace('<!--/rt-->', '<!--/rt-->' + mvc, 1)
    return doc
