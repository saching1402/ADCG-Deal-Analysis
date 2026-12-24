"""
Analysis pipeline — runs on the background worker, never inside a web request.

  1. digest   each uploaded file → a fact sheet (map step; native PDF reading, parallel, cached per file)
  2. research web search + materials → research dossier + track / headline facts
  3. score    ADCG Buyout or ADCG-VG scorecard JSON → deterministic roll-up (apps.deals.scoring)
  4. memo     IC memo HTML in the skills' mandatory order → assembled into the memo shell + Prior Deals appendix

Why map-reduce: 15-20 CIMs, models and decks can be millions of tokens. Each file is read once by the digest model
and reduced to a ≤2.5K-word fact sheet with page references; later stages read the fact sheets (≈50-80K tokens for
20 files), which fits comfortably and is prompt-cached across stages. Adding files later only digests the new ones.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import F
from datetime import timedelta
from pathlib import Path

from django.utils import timezone

from . import prompts as P
from .extract import Unreadable, digest_ok, fallback_blocks, inspect, prepare
from .models import AnalysisJob, Deal, DealFile, Stage, Status
from .roles import guess_role
from . import extract
from . import fund_analytics as fa
from . import returns as RT
from . import changes as CH
from . import memo_check as MC
from . import spider as SP
from .scoring import ScoringError, score, score_header

log = logging.getLogger('apps.deals')


class AnalysisError(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


class FilesBlocked(RuntimeError):
    """One or more files could not be read; the analysis stops until the deal lead decides."""


KEY_HELP = ('Anthropic rejected the API key ({why}). In Railway → this service → Variables, set ANTHROPIC_API_KEY to the '
            'full key from platform.claude.com → Settings → API keys (it starts with "sk-ant-api03-", no quotes or spaces), '
            'make sure the Console account has credit, redeploy, then press Analyse again — uploaded files are kept.')


TRACKS = ('buyout', 'cv', 'vg', 'fund')

def preflight() -> None:
    """Fail fast with a readable message when the key is missing, wrong or the account can't be billed."""
    if not settings.ANTHROPIC_API_KEY:
        raise AnalysisError('ANTHROPIC_API_KEY is not set on the Railway service.')
    key = settings.ANTHROPIC_API_KEY
    if not key.startswith('sk-ant-'):
        raise AnalysisError(KEY_HELP.format(why=f'the value saved starts with "{key[:6]}…", not "sk-ant-"'))
    import anthropic
    try:
        anthropic.Anthropic(api_key=key, max_retries=2, timeout=30).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise AnalysisError(KEY_HELP.format(why=f'invalid key ending …{key[-4:]}'))
    except anthropic.PermissionDeniedError as e:
        raise AnalysisError(f'The API key is valid but not allowed to use the API ({e}). Check the key\'s workspace and the account\'s credit in the Claude Console.')


# ── Claude call ───────────────────────────────────────────────────────────────
def request_cost(model: str, u) -> tuple[int, int, int, float]:
    p = settings.ANALYSIS_MODELS.get(model, {}).get('price') or (2.0, 10.0, 2.0, 10.0)
    cache_read = getattr(u, 'cache_read_input_tokens', 0) or 0
    cache_write = getattr(u, 'cache_creation_input_tokens', 0) or 0
    tin = (u.input_tokens or 0) + cache_read + cache_write
    tout = u.output_tokens or 0
    searches = getattr(getattr(u, 'server_tool_use', None), 'web_search_requests', 0) or 0
    pin, pout = (p[0], p[1]) if tin <= 100_000 else (p[2], p[3])
    cr = settings.ANALYSIS_MODELS.get(model, {}).get('cache_read', 0.1)   # 5.5 Sonnet/Opus: 0.05× input
    cost = ((u.input_tokens or 0) * pin + cache_read * pin * cr + cache_write * pin * 1.25 + tout * pout) / 1e6 \
        + searches * settings.SEARCH_PRICE
    return tin, tout, searches, cost


def thinking_opts(model: str, max_tokens: int, think: bool) -> tuple[dict, int]:
    """The 5.x models think by default and max_tokens covers thinking + text, so a reply can spend its whole budget
    thinking and return no text. Reading/transcribing (think=False) runs without thinking where the model allows it;
    reasoning stages keep thinking but get extra room for it."""
    m = model.lower()
    if 'haiku-5' in m:
        return ({'thinking': {'type': 'disabled'}}, max_tokens) if not think else \
               ({'output_config': {'effort': 'medium'}}, min(max_tokens + 16000, 64000))
    if 'sonnet-5' in m:
        return ({'thinking': {'type': 'between_tools'}}, max_tokens) if not think else \
               ({'output_config': {'effort': 'medium'}}, min(max_tokens + 16000, 64000))
    if any(x in m for x in ('opus-5', 'fable', 'mythos')):        # thinking cannot be switched off
        return {'output_config': {'effort': 'low' if not think else 'medium'}}, min(max_tokens + 16000, 64000)
    return {}, max_tokens


CONTINUE = 'Continue exactly where you stopped. No preamble, no repetition — pick up mid-sentence if needed.'


def ask(job: AnalysisJob, *, model: str, system, content: list[dict], max_tokens: int,
        searches: int = 0, label: str = '', think: bool = False, seen: dict | None = None) -> str:
    """One conversation turn, streamed. Follows pause_turn (web search). A reply cut off at max_tokens is CONTINUED
    (up to 3 more turns) instead of truncated; a reply with no text at all is retried once with twice the room."""
    if not settings.ANTHROPIC_API_KEY:
        raise AnalysisError('Analysis is off: set ANTHROPIC_API_KEY in the Railway service variables.')
    import anthropic

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, max_retries=4, timeout=1800)
    extra, max_tokens = thinking_opts(model, max_tokens, think)
    tools = [{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': searches}] if searches else []
    base: list[dict[str, Any]] = [{'role': 'user', 'content': content}]   # conversation up to the current user turn
    pending: list[Any] = []        # blocks of the assistant turn in progress
    texts: list[str] = []          # text gathered across continuations
    continuations = grown = 0
    for _ in range(14):
        messages = base + ([{'role': 'assistant', 'content': pending}] if pending else [])
        kwargs = dict(model=model, max_tokens=max_tokens, system=system, messages=messages, **extra)
        if tools:
            kwargs['tools'] = tools
        with client.messages.stream(**kwargs) as stream:
            resp = stream.get_final_message()
        tin, tout, n_search, cost = request_cost(model, resp.usage)
        AnalysisJob.objects.filter(pk=job.pk).update(
            input_tokens=F('input_tokens') + tin, output_tokens=F('output_tokens') + tout,
            searches=F('searches') + n_search, cost=F('cost') + cost)
        job.input_tokens += tin
        job.output_tokens += tout
        job.searches += n_search
        job.cost += cost
        pending.extend(resp.content)
        if seen is not None:                 # web pages the search actually returned (IC Q&A checks links against these)
            for b in resp.content:
                if getattr(b, 'type', '') == 'web_search_tool_result' and isinstance(getattr(b, 'content', None), list):
                    for r in b.content:
                        if getattr(r, 'url', None):
                            from .qa import url_key
                            seen[url_key(r.url)] = getattr(r, 'title', '') or ''
        if resp.stop_reason == 'pause_turn':   # server tool paused the turn: resume it
            check_cancel(job)
            continue
        texts.append(''.join(b.text for b in pending if getattr(b, 'type', '') == 'text'))
        if resp.stop_reason != 'max_tokens':
            break
        if not ''.join(texts).strip() and grown == 0:   # nothing usable yet: start again with more room, once
            grown, max_tokens, texts, pending = 1, min(max_tokens * 2, 64000), [], []
            note(job, f'{label}: no text in the reply; retrying with more room')
            continue
        if continuations >= 3:
            note(job, f'{label}: very long reply stopped after {continuations + 1} parts')
            break
        continuations += 1                               # cut off mid-answer: ask for the rest
        base = base + [{'role': 'assistant', 'content': pending}, {'role': 'user', 'content': CONTINUE}]
        pending = []
        check_cancel(job)
    return ''.join(texts)


def fenced(text: str, lang: str) -> str:
    blocks = re.findall(rf'```{lang}\s*(.*?)```', text, re.S)
    if blocks:
        return max(blocks, key=len).strip() if lang == 'html' else blocks[-1].strip()
    return text.strip()


def parse_json(text: str) -> dict:
    raw = fenced(text, 'json')
    if not raw.startswith('{'):
        raw = text[text.find('{'): text.rfind('}') + 1]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AnalysisError(f'Reply was not valid JSON ({e}).') from e
    if not isinstance(data, dict):
        raise AnalysisError('Reply was not a JSON object.')
    return data


# ── job bookkeeping ───────────────────────────────────────────────────────────
def note(job: AnalysisJob, msg: str) -> None:
    job.log = (job.log or []) + [{'t': timezone.now().isoformat(timespec='seconds'), 'msg': msg}]
    AnalysisJob.objects.filter(pk=job.pk).update(log=job.log)
    log.info('Deal job %s: %s', job.pk, msg)


def set_stage(job: AnalysisJob, stage: str, detail: str = '') -> None:
    check_cancel(job)
    job.stage, job.stage_detail = stage, detail
    AnalysisJob.objects.filter(pk=job.pk).update(stage=stage, stage_detail=detail)


def check_cancel(job: AnalysisJob) -> None:
    if AnalysisJob.objects.filter(pk=job.pk, status=Status.ERROR, error='Cancelled').exists():
        raise Cancelled()


def claim_next() -> AnalysisJob | None:
    with transaction.atomic():
        job = (AnalysisJob.objects.select_for_update(skip_locked=True)
               .filter(status=Status.QUEUED).order_by('created_at').first())
        if job is None:
            return None
        job.status, job.started_at = Status.RUNNING, timezone.now()
        job.save(update_fields=['status', 'started_at'])
        if job.mode not in SIDE_MODES:    # IC Q&A / benchmark refresh run beside the memo — the deal keeps its status
            Deal.objects.filter(pk=job.deal_id).update(status=Status.RUNNING)
        return job


def queue(deal: Deal, user=None, model: str = '', instructions: str = '', allow_partial: bool = False,
          mode: str = 'full') -> AnalysisJob:
    model = model if model in settings.ANALYSIS_MODELS else settings.ANALYSIS_MODEL
    job = AnalysisJob.objects.create(deal=deal, model=model, digest_model=settings.DIGEST_MODEL, mode=mode,
                                     instructions=instructions, allow_partial=allow_partial, created_by=user if getattr(user, 'pk', None) else None)
    deal.status = Status.QUEUED
    deal.save(update_fields=['status', 'updated_at'])
    return job


# ── stage 1: read & verify every file ─────────────────────────────────────────
RETRY_NOTE = ('This part is NOT empty — an earlier read returned nothing usable. Read every page carefully (text, tables, '
              'charts, scanned pages) and write the fact sheet. Only if a page is genuinely blank, say which page.')


def _digest_part(job: AnalysisJob, f: DealFile, prep, part, n: int, k: int) -> tuple[str, str]:
    """Digest one part; verify; retry (page images / stronger model). Returns (text, failure_reason or '')."""
    label = f'{k}/{n} ({part.label})' if n > 1 else ''
    model = job.digest_model or settings.DIGEST_MODEL
    text = ask(job, model=model, system=P.DIGEST_SYSTEM, max_tokens=12000, label=f'digest {f.name} {part.label}',
               content=part.blocks + [{'type': 'text', 'text': P.digest_user(job.deal, f.name, label)}])
    ok, why = digest_ok(text, part)
    if ok:
        return text, ''
    note(job, f'{f.name} — {part.label}: {why}; retrying')
    # retry 1: page images for PDF parts (scans, odd fonts, broken text layers); otherwise same input, stronger model
    calls = []
    try:
        calls = fallback_blocks(prep, part)
    except Exception as e:  # rendering failed — fall through to the stronger-model retry
        log.warning('render fallback failed for %s %s: %s', f.name, part.label, e)
    if calls:
        outs = [ask(job, model=model, system=P.DIGEST_SYSTEM, max_tokens=12000, label=f'digest {f.name} {part.label} images',
                    content=c + [{'type': 'text', 'text': P.digest_user(job.deal, f.name, label) + '\n' + RETRY_NOTE}])
                for c in calls]
        text = '\n\n'.join(o.strip() for o in outs)
    else:
        text = ask(job, model=job.model, system=P.DIGEST_SYSTEM, max_tokens=12000, label=f'digest {f.name} {part.label} retry',
                   content=part.blocks + [{'type': 'text', 'text': P.digest_user(job.deal, f.name, label) + '\n' + RETRY_NOTE}])
    ok, why2 = digest_ok(text, part)
    if ok or (len(text.strip()) >= 800 and 'figures' in why2):
        return text, ''
    return text, why2


def digest_file(job: AnalysisJob, f: DealFile, threaded: bool = True) -> None:
    if threaded:
        close_old_connections()
    try:
        DealFile.objects.filter(pk=f.pk).update(status='digesting', error='')
        try:
            with f.file.open('rb') as fh:
                data = fh.read()
        except (FileNotFoundError, OSError):
            raise Unreadable('The stored copy of this file is missing — it was lost when the server redeployed because '
                             'no persistent storage is attached (Railway Volume at /data). Remove it and upload it again.')
        if not f.readability:
            DealFile.objects.filter(pk=f.pk).update(readability=inspect(f.name, data))
        prep = prepare(f.name, data)
        n = len(prep.parts)
        texts, failed = [], []
        for k, part in enumerate(prep.parts, 1):
            check_cancel(job)
            text, why = _digest_part(job, f, prep, part, n, k)
            if why:
                failed.append({'label': part.label, 'why': why})
            else:
                texts.append(text.strip() if n == 1 else f'### Part {k}/{n} — {part.label}\n{text.strip()}')
        cov = {'parts': n, 'ok': n - len(failed), 'failed': failed, 'notes': prep.notes}
        digest = '\n\n'.join(texts)
        if prep.notes:
            digest += '\n\n> Reading notes: ' + ' '.join(prep.notes)
        if failed and not texts:
            DealFile.objects.filter(pk=f.pk).update(status='error', digest='', coverage=cov, method=prep.method, pages=prep.pages,
                                                    chars=prep.chars, error='Could not read any part: ' + '; '.join(
                                                        f"{x['label']} — {x['why']}" for x in failed))
        elif failed:
            DealFile.objects.filter(pk=f.pk).update(status='partial', digest=digest, coverage=cov, method=prep.method, pages=prep.pages,
                                                    chars=prep.chars, error='Unreadable: ' + '; '.join(
                                                        f"{x['label']} — {x['why']}" for x in failed))
        else:
            DealFile.objects.filter(pk=f.pk).update(status='digested', digest=digest, coverage=cov, method=prep.method,
                                                    pages=prep.pages, chars=prep.chars, error='')
        if not f.role_set_by_user and digest:
            DealFile.objects.filter(pk=f.pk).update(doc_role=guess_role(f.name, digest))
    except Cancelled:
        DealFile.objects.filter(pk=f.pk).update(status='uploaded')
        raise
    except Unreadable as e:
        DealFile.objects.filter(pk=f.pk).update(status='error', error=str(e)[:2000], coverage={'parts': 0, 'ok': 0, 'failed': [{'label': 'whole file', 'why': str(e)}]})
    except Exception as e:  # one bad file must not sink the read of the others — but a bad key / no credit must
        import anthropic
        if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)) or 'credit balance' in str(e).lower():
            DealFile.objects.filter(pk=f.pk).update(status='uploaded', error='')
            raise
        log.exception('Digest failed for %s', f.name)
        DealFile.objects.filter(pk=f.pk).update(status='error', error=f'{type(e).__name__}: {str(e)[:1800]}')
    finally:
        if threaded:
            close_old_connections()


def stage_digest(job: AnalysisJob) -> list[DealFile]:
    redo = ['uploaded', 'digesting'] + ([] if job.allow_partial else ['error', 'partial'])
    todo = list(job.deal.files.filter(status__in=redo))
    total = job.deal.files.count()
    set_stage(job, 'digest', f'Reading and verifying {len(todo)} file(s) of {total}' if total else 'No data room — skipping file reading')
    if todo and settings.DIGEST_CONCURRENCY <= 1:
        for f in todo:
            digest_file(job, f, threaded=False)
    elif todo:
        with ThreadPoolExecutor(max_workers=settings.DIGEST_CONCURRENCY) as pool:
            list(pool.map(lambda f: digest_file(job, f), todo))
    check_cancel(job)

    # ── gate: every file must be fully read before the analysis starts ──
    files = list(job.deal.files.all())
    bad = [f for f in files if f.status in ('error', 'partial')]
    good = [f for f in files if f.status in ('digested', 'partial')]
    pages = sum(f.pages or 0 for f in files if f.status == 'digested')
    note(job, f'Verified {len([f for f in files if f.status == "digested"])} of {len(files)} file(s) fully read'
              + (f' ({pages:,} PDF pages)' if pages else ''))
    if bad and not job.allow_partial:
        raise FilesBlocked('; '.join(f'{f.name}: {f.error or "unreadable"}' for f in bad))
    if bad:
        note(job, 'Proceeding at the deal lead\'s request without: ' + ', '.join(f.name for f in bad))
    return good


# ── stage 2: summarise the opportunity (materials + web) · stage 3: research & analysis ─────────────────────
OVERVIEW_HEAD = '# Opportunity summary\n\n'
RESEARCH_HEAD = '\n\n---\n\n# Research & analysis\n\n'
OVERVIEW_SEARCHES = 10


def _extra(job: AnalysisJob) -> str:
    return f'\n\nExtra instructions for this run:\n{job.instructions}' if job.instructions else ''


def overview_of(deal: Deal) -> str:
    r = (deal.research or '').split(INTEGRATION_HEAD)[0]
    return r.split(RESEARCH_HEAD)[0].replace(OVERVIEW_HEAD, '', 1).strip() if r.startswith(OVERVIEW_HEAD) else ''


def stage_overview(job: AnalysisJob, files) -> dict:
    """Read the materials and the web TOGETHER and summarise the opportunity — what the company does, how it makes money,
    customers, value chain, competition, history, the deal. The IM usually describes a private company best."""
    deal = job.deal
    set_stage(job, 'overview', 'Summarising the opportunity — the materials and the web together'
              if files else 'Summarising the opportunity from public sources (no data room)')
    content = [P.materials_block(deal, files),
               {'type': 'text', 'text': P.deal_brief(deal) + _extra(job) + '\n\n' + P.task('overview', deal.track)}]
    text = ask(job, model=job.model, system=P.system_blocks('auto' if deal.track == 'auto' else deal.track, P.MEMO_CSS_NOTE),
               content=content, max_tokens=20000, searches=OVERVIEW_SEARCHES, label='overview', think=True)
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
        note(job, 'Opportunity summary had no metadata JSON; using the requested track')
    summary = re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    track = deal.track if deal.track in TRACKS else (meta.get('track') if meta.get('track') in TRACKS else 'buyout')
    deal.research = OVERVIEW_HEAD + summary
    deal.track_resolved = track
    for fld in ('sector', 'sub_sector'):
        val = str(meta.get(fld) or '')[:255]
        if val:
            setattr(deal, fld, val)
    if meta.get('website') and not deal.website:
        deal.website = str(meta['website'])[:500]
    deal.sources = collect_sources(deal.sources, meta.get('sources'), summary)
    deal.save()
    note(job, f'Opportunity summarised → {P.TRACK_NAME[track]} track'
              + (f' ({meta.get("track_reason")})' if meta.get('track_reason') and deal.track == 'auto' else ''))
    return meta


def stage_research(job: AnalysisJob, files) -> dict:
    """Research & analysis with the materials and the web together — tests the materials, fills what they can't say."""
    deal = job.deal
    set_stage(job, 'research', 'Research & analysis — market, competition, comps, people; testing the materials\' claims')
    overview = overview_of(deal)
    content = [P.materials_block(deal, files),
               {'type': 'text', 'text': P.deal_brief(deal) + '\n\n<opportunity_summary>\n' + overview
                + '\n</opportunity_summary>' + _extra(job) + '\n\n' + P.task('research', deal.track_resolved)}]
    text = ask(job, model=job.model, system=P.system_blocks(deal.track_resolved or 'buyout', P.MEMO_CSS_NOTE),
               content=content, max_tokens=32000, label='research', think=True,
               searches=max(settings.ANALYSIS_MAX_SEARCHES, 45) if deal.track_resolved == 'fund' else settings.ANALYSIS_MAX_SEARCHES)
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
    dossier = re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    deal.research = OVERVIEW_HEAD + overview + RESEARCH_HEAD + dossier
    deal.sources = collect_sources(deal.sources, meta.get('sources'), dossier)
    deal.save()
    note(job, 'Research & analysis done')
    return meta


def collect_sources(existing, listed, *texts) -> list:
    urls = [u for u in (listed or []) if isinstance(u, str)]
    for t in texts:
        urls += re.findall(r'https?://[^\s)\]>"]+', t or '')
    return list(dict.fromkeys([*(existing or []), *(u.rstrip('.,;') for u in urls if u.startswith('http'))]))[:250]


INTEGRATION_HEAD = '\n\n---\n\n# Business plan, actuals & reconciliation\n\n'
RETURNS_HEAD = '\n\n---\n\n# Net returns (computed by the app)\n\n'


def fee_sources(deal: Deal, job: AnalysisJob) -> str:
    """Everything the deal lead said that can carry ADCG's own fee terms: notes, run instructions, every comment (oldest first)."""
    rows = []
    if deal.notes:
        rows.append(f'Deal notes: {deal.notes}')
    if job.instructions:
        rows.append(f'Run instructions: {job.instructions}')
    for c in deal.comments.order_by('created_at'):
        rows.append(f'Comment #{c.pk} ({timezone.localtime(c.created_at):%d %b %Y}, {c.status}): {c.text}'
                    + (f' [on: "{c.quote[:200]}"]' if c.quote else ''))
    return '\n'.join(rows)


RETURNS_TALK = re.compile(r'\b(net (moic|irr|multiple|returns?)|moic|irr\b|money multiple|returns? (analysis|case)|sensitivit)|'
                          r'\d(\.\d+)?\s*[x×]\s*/\s*~?\d+(\.\d+)?\s*%', re.I)
SKIP_SWEEP = re.compile(r'^(deal lead review|updates from new materials|appendix|a\.\d)', re.I)


def returns_sections(doc: str) -> list[tuple[str, str]]:
    """(original h2 html, section html) for every memo section outside the scorecard that states returns."""
    out = []
    for start, end, head in memo_sections(doc):
        sec = re.sub(r'<!--rt-->.*?<!--/rt-->|<!--mvc-->.*?<!--/mvc-->', '', doc[start:end], flags=re.S)
        if SKIP_SWEEP.match(head) or not RETURNS_TALK.search(memo_text(sec, 40000)):
            continue
        out.append((head, sec))
    return out


def returns_sweep(job: AnalysisJob, deal: Deal, doc: str, system, done: list[str], passes: int = 2) -> str:
    """Rewrite the returns-bearing sections the revision did not touch, so no section keeps the materials' net figures."""
    for n in range(passes):
        todo = [(h, sec) for h, sec in returns_sections(doc) if h not in done]
        if not todo:
            break
        set_stage(job, 'revise', f'Bringing {len(todo)} more section(s) onto ADCG\'s net returns')
        body = '\n\n'.join(sec for _, sec in todo[:8])
        text = ask(job, model=job.model, system=system, max_tokens=24000, label='revise returns sweep',
                   content=[{'type': 'text', 'text': RT.brief(deal.returns) + '\n\n<sections>\n' + body + '\n</sections>\n\n' + P.RETURNS_SWEEP_TASK}])
        doc, more = apply_sections(doc, re.findall(r'```html\s*(.*?)```', text, re.S))
        note(job, f'Returns sweep {n + 1}: {len(more)} of {len(todo[:8])} section(s) brought onto ADCG\'s net returns'
                  + (': ' + ', '.join(more[:8]) if more else ''))
        done = done + more + [h for h, _ in todo[:8]]   # never loop on a section the model declined to change
    return doc


def stage_returns(job: AnalysisJob, deal: Deal, files, system) -> bool:
    """Extract the returns cases / fee terms / model-vs-IM differences (model) and compute ADCG's nets (app).
    Writes deal.returns and a "Net returns (computed by the app)" section at the end of deal.research. True if done."""
    if (deal.track_resolved or 'buyout') == 'fund' or not files:
        return False
    try:
        text = ask(job, model=job.model, system=system, max_tokens=8000, label='returns',
                   content=[P.materials_block(deal, files), {'type': 'text', 'text': P.deal_brief(deal)
                            + '\n\n<deal_lead_statements>\n' + fee_sources(deal, job) + '\n</deal_lead_statements>\n\n' + P.RETURNS_TASK}])
        data = RT.compute(parse_json(text))
    except Cancelled:
        raise
    except Exception as e:   # never let the returns step stop a run
        log.warning('returns step failed for job %s: %s', job.pk, e)
        note(job, f'Returns cases not extracted ({str(e)[:160]}) — net returns as the materials state them')
        return False
    deal.returns = data
    t0 = data.get('adcg_terms')
    if t0 and data['cases'] and data['cases'][0].get('adcg_net_moic') is not None:   # headline fact: what ADCG earns
        c0 = data['cases'][0]
        fact = {'k': 'Net to ADCG', 'v': f'{RT._x(c0["adcg_net_moic"])} / {RT._p(c0.get("adcg_net_irr"))}', 'src': 'App',
                'note': f'{c0["name"]}, on ADCG\'s terms ({RT.terms_text(t0)}); materials: {RT._x(c0.get("net_moic_materials"))} / {RT._p(c0.get("net_irr_materials"))}'}
        facts = [f for f in (deal.facts or []) if isinstance(f, dict) and f.get('k') != 'Net to ADCG']
        deal.facts = (facts[:5] + [fact]) if len(facts) >= 6 else facts + [fact]
        deal.save(update_fields=['facts'])
    base = deal.research.split(RETURNS_HEAD)[0]
    b = RT.brief(data)
    deal.research = base + (RETURNS_HEAD + b if b else '')
    deal.save(update_fields=['returns', 'research', 'updated_at'])
    t = data.get('adcg_terms')
    if t and data['cases']:
        c = data['cases'][0]
        note(job, f'Net returns recomputed on ADCG\'s terms ({RT.terms_text(t)}): {c["name"]} {RT._x(c.get("adcg_net_moic"))} / '
                  f'{RT._p(c.get("adcg_net_irr"))} vs {RT._x(c.get("net_moic_materials"))} / {RT._p(c.get("net_irr_materials"))} in the materials')
    elif data['cases']:
        note(job, f'{len(data["cases"])} returns case(s) taken from the materials (no ADCG-specific fee terms given)')
    if data.get('model_vs_cim'):
        note(job, f'Model vs IM / PPM: {len(data["model_vs_cim"])} difference(s) listed in §6')
    return True



HEADLINE = (('ev', 'EV'), ('multiple', 'Multiple'), ('leverage', 'Leverage'), ('sponsor', 'Sponsor'), ('one_liner', 'One-liner'))


def refresh_headline(job: AnalysisJob, deal: Deal, meta: dict) -> None:
    """The latest materials replace the headline figures (deal lead, 18-Nov-26): EV, multiple, leverage, sponsor, one-liner
    and the key-facts strip are overwritten by whatever this run found — a ledger deal's or a previous run's numbers never
    survive a re-run that has newer ones. What changed is written to the run log."""
    changed = []
    for fld, label in HEADLINE:
        val = str(meta.get(fld) or '').strip()
        if not val:
            continue
        val = val[:500] if fld in ('one_liner', 'sponsor') else val[:255]
        old = str(getattr(deal, fld) or '')
        if val != old:
            if old and fld != 'one_liner':
                changed.append(f'{label} {old} → {val}')
            setattr(deal, fld, val)
    if isinstance(meta.get('facts'), list) and meta['facts']:
        deal.facts = clean_facts(meta['facts'])
    if changed:
        note(job, 'Headline figures replaced with the latest materials: ' + '; '.join(changed))

def finalise_without_dataroom(job: AnalysisJob, independent: str) -> None:
    """No VDR access: headline facts from public research + what a data room would need to answer."""
    deal = job.deal
    set_stage(job, 'integrate', 'No data room — public-information analysis; finalising headline facts')
    text = ask(job, model=job.model, system=P.system_blocks(deal.track_resolved or 'buyout'), max_tokens=8000,
               content=[{'type': 'text', 'text': P.deal_brief(deal) + '\n\n<independent_research>\n' + independent
                         + '\n</independent_research>\n\n' + P.NO_DATAROOM_TASK}], label='integrate')
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
    deal.research = independent + INTEGRATION_HEAD + '**No data-room access — public-information analysis.**\n\n' + \
        re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    refresh_headline(job, deal, meta)
    items = dict(deal.risk_items or {})
    for r in items.get('risks') or []:
        if isinstance(r, dict):
            r['in_cim'] = 'n/a'
    deal.risk_items = items
    deal.save()
    note(job, 'No data room — analysis based on public information only')


def stage_integrate(job: AnalysisJob, files) -> None:
    """Bring in the data room after the independent view exists: numbers, plan, terms, reconciliation, disclosure."""
    deal = job.deal
    independent = deal.research.split(INTEGRATION_HEAD)[0]
    if not files:
        return finalise_without_dataroom(job, independent)
    fund = deal.track_resolved == 'fund'
    analytics_text = ''
    if fund:   # the app computes the track record from the portfolio workbook before the model reads it
        set_stage(job, 'integrate', 'Track record — computing the deal-by-deal analytics from the portfolio workbook')
        src = fa.from_files(files)
        deal.analytics = fa.recompute(src, {}, manager=deal.sponsor or deal.name) if src else {}
        note(job, f'Track-record analytics: {len(deal.analytics.get("deals") or [])} deals from {src["file"]} / {src["sheet"]}'
             if deal.analytics else 'Track-record analytics: no deal-by-deal schedule found in the workbooks — the model will extract it')
        analytics_text = '\n\n' + fa.brief(deal.analytics)
    set_stage(job, 'integrate', 'Track record, DDQ & ODD — from the data room' if fund
              else 'Business plan, actuals & reconciliation — the materials tested against the research')
    content = [P.materials_block(deal, files),
               {'type': 'text', 'text': P.deal_brief(deal) + '\n\n<research_dossier>\n' + independent
                + '\n</research_dossier>' + risk_context(deal) + analytics_text
                + (f'\n\nExtra instructions for this run:\n{job.instructions}' if job.instructions else '') + '\n\n'
                + P.task('integrate', deal.track_resolved)}]
    text = ask(job, model=job.model, system=P.system_blocks(deal.track_resolved or 'buyout', P.MEMO_CSS_NOTE), content=content,
               max_tokens=24000, searches=6, label='integrate', think=True)
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
        note(job, 'Business plan & reconciliation had no metadata JSON; headline facts not updated')
    part = re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    deal.research = independent + INTEGRATION_HEAD + part
    refresh_headline(job, deal, meta)
    if not fund:   # returns cases + ADCG's own fee terms (notes / instructions / comments) → nets computed by the app
        set_stage(job, 'integrate', 'Returns — gross cases, fee terms and model vs IM / PPM')
        stage_returns(job, deal, files, P.system_blocks(deal.track_resolved or 'buyout', P.MEMO_CSS_NOTE))
    if fund and deal.analytics:   # fill fund / sector / lead / dates the workbook leaves out (never the money columns)
        before = sum(1 for d in deal.analytics.get('deals') or [] for k in ('fund', 'sector', 'lead', 'entry') if d.get(k))
        deal.analytics = fa.recompute(src, dict(deal.analytics, map=fa.qualitative(meta).get('map') or [],
                                                funds=deal.analytics.get('funds') or meta.get('funds') or []),
                                      [x for x in meta.get('deals') or [] if isinstance(x, dict)], manager=deal.sponsor or deal.name)
        for c in deal.analytics.get('data_checks') or []:
            note(job, f'Track-record data check: {c}')
        after = sum(1 for d in deal.analytics.get('deals') or [] for k in ('fund', 'sector', 'lead', 'entry') if d.get(k))
        if after > before:
            note(job, f'Track record: {after - before} missing fund / sector / deal-lead / date fields filled from the other materials')
    if fund and not deal.analytics and meta.get('deals'):   # no parsable workbook: compute from the extracted schedule
        deal.analytics = fa.dumps(fa.compute({'deals': meta['deals'], 'funds': meta.get('funds') or [],
                                              'source': 'the deal schedule in the data room (extracted)'}))
        note(job, f'Track-record analytics computed from {len(deal.analytics.get("deals") or [])} extracted deals')
    if fund:   # vintage-year quartiles: the model supplies the benchmark thresholds, the app places each fund
        funds = fa.merge_funds((deal.analytics or {}).get('funds'), meta.get('funds'), manager=deal.sponsor or deal.name)
        if funds:
            deal.analytics = dict(deal.analytics or {}, funds=funds,
                                  benchmarks=[b for b in meta.get('benchmarks') or [] if isinstance(b, dict)])
            q = fa.benchmark(funds, meta.get('benchmarks') or [])
            deal.analytics['quartiles'] = fa.dumps(q)
            s = q['summary']
            note(job, f'Vintage quartiles: {s["top_quartile"]} of {s["rated"]} funds top quartile vs {q["peer_group"] or "the stated peer group"}'
                 + (f'; no benchmark for {", ".join(map(str, s["no_benchmark"]))}' if s['no_benchmark'] else '')
                 + (f'; manager claim overstated for {", ".join(map(str, s["overstated"]))}' if s['overstated'] else ''))
            deal.research += '\n\n## Vintage-year quartiles (computed by the app)\n\n' + fa.quartile_brief(q)
    if fund:   # qualitative layers for the dashboard + memo (portfolio map, themes, manager, team, background checks)
        ql = fa.qualitative(meta)
        if ql:
            deal.analytics = dict(deal.analytics or {}, **ql)
            c = ql.get('checks') or []
            note(job, f'Portfolio map {len(ql.get("map") or [])} holdings · {len(ql.get("themes") or [])} themes · team {len(ql.get("team") or [])} · '
                 f'background checks {len(c)} ({sum(1 for x in c if x["verdict"] == "flag")} flag(s), {sum(1 for x in c if x["verdict"] == "note")} note(s))')
    # disclosure status of each independent risk + risks only the materials raise
    items = dict(deal.risk_items or {})
    risks = [r for r in items.get('risks') or [] if isinstance(r, dict)]
    flags = {str(x.get('risk', '')).strip().lower(): x.get('in_cim') for x in meta.get('risk_disclosure') or [] if isinstance(x, dict)}
    for r in risks:
        r['in_cim'] = flags.get(str(r.get('risk', '')).strip().lower()) or r.get('in_cim') or 'no'
    risks += [r for r in meta.get('materials_risks') or [] if isinstance(r, dict) and r.get('risk')]
    items['risks'] = risks
    if meta.get('reconciliation'):
        items['reconciliation'] = meta['reconciliation']
    deal.risk_items = items
    deal.sources = collect_sources(deal.sources, meta.get('sources'), part)
    deal.save()
    off = sum(1 for r in risks if r.get('in_cim') in ('no', 'understated'))
    note(job, f'Business plan & reconciliation done — {off} of {len(risks)} risks not disclosed or understated in the materials')


_RANGE = re.compile(r'^(~?[$€£]?\d[\d.,]*)\s*[–—-]\s*[$€£]?\d[\d.,]*\s*(×|x|%|m|bn|k)?', re.I)
_SRC = re.compile(r'\[([^\]]{2,40})\]')


def short_value(v: str) -> tuple[str, str]:
    """(short value ≤ 28 chars, remainder for the note)."""
    full = re.sub(r'\s+', ' ', v).strip()
    t = _SRC.sub('', full).strip()
    m = _RANGE.match(t)
    if m:  # "12.7–13.5× Adj. / 15.2×…" → "12.7×" (range kept in the note)
        return f'{m.group(1)}{m.group(2) or ""}', full
    head = re.split(r'\s*(?:[:;(/]|\s[–—]\s|\s-\s|,\s(?=[a-z]))', t, maxsplit=1)[0].strip()
    head = re.sub(r'\b(headline|approx\.?|c\.)\s*$', '', head, flags=re.I).strip()
    head = re.sub(r'^the\s+', '', head, flags=re.I)
    if len(head) > 28:
        head = head[:27].rsplit(' ', 1)[0] + '…'
    return head or 'n/d', (full if full != head else '')


def clean_facts(raw) -> list[dict]:
    """Headline strip: one short value + source per box; detail moves to the note (shown on hover)."""
    out = []
    for x in raw or []:
        if not isinstance(x, dict) or not x.get('k'):
            continue
        v = re.sub(r'\s+', ' ', str(x.get('v') or 'n/d')).strip()
        src = str(x.get('src') or '').strip()
        note = str(x.get('note') or '').strip()
        if not src:
            m = _SRC.search(v)
            if m:
                src = m.group(1).split(';')[0].split(',')[0].strip()
            elif re.search(r'\bEST\b', v):
                src = 'Est.'
        if len(v) > 22 or _RANGE.match(v):
            short, rest = short_value(v)
            if rest:
                note = (rest if not note else f'{rest} — {note}')
            v = short
        k = re.sub(r'\s*\(.*?\)\s*$', '', str(x['k'])).strip() if len(str(x['k'])) > 22 else str(x['k'])
        out.append({'k': k[:28], 'v': v[:28], 'src': src[:24], 'note': note[:240]})
    return out[:6]


# ── stage 2b: independent risk review ─────────────────────────────────────────
def stage_risk(job: AnalysisJob, files) -> None:
    deal = job.deal
    set_stage(job, 'risk', 'Risk review — sector track record, sponsor record, 2nd/3rd-order risks')
    content = [P.materials_block(deal, files),
               {'type': 'text', 'text': P.deal_brief(deal) + '\n\n<research_dossier>\n'
                + deal.research.split(INTEGRATION_HEAD)[0] + '\n</research_dossier>\n\n' + P.task('risk', deal.track_resolved)}]
    text = ask(job, model=job.model, system=P.system_blocks(deal.track_resolved or 'buyout'), content=content,
               max_tokens=24000, searches=settings.RISK_MAX_SEARCHES, label='risk', think=True)
    try:
        items = parse_json(text)
    except AnalysisError:
        items = {}
        note(job, 'Risk review had no structured table; keeping the written review only')
    deal.risk_review = re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    deal.risk_items = {k: items.get(k) for k in ('risks', 'track_record', 'theme_verdict', 'reconciliation') if items.get(k)}
    deal.sources = collect_sources(deal.sources, [str(r.get('source', '')) for r in (items.get('risks') or []) + (items.get('track_record') or [])
                                                  if isinstance(r, dict)], deal.risk_review)
    deal.save(update_fields=['risk_review', 'risk_items', 'sources', 'updated_at'])
    note(job, f'Independent risk review: {len(items.get("risks") or [])} material risks')


def risk_context(deal: Deal) -> str:
    if not deal.risk_review:
        return ''
    return ('\n\n<independent_risk_review>\n' + deal.risk_review + '\n</independent_risk_review>\n<risk_items_json>\n'
            + json.dumps(deal.risk_items, ensure_ascii=False) + '\n</risk_items_json>')


# ── stage 3: score ────────────────────────────────────────────────────────────
def prior_deals(deal: Deal):
    return list(Deal.objects.exclude(pk=deal.pk).filter(adcg_score__isnull=False).order_by('-analyzed_at', 'name')[:40])


def stage_score(job: AnalysisJob, files) -> tuple[dict, str]:
    deal = job.deal
    track = deal.track_resolved or 'buyout'
    from . import frameworks
    fw = frameworks.get(track)
    src = frameworks.source_of(fw)
    AnalysisJob.objects.filter(pk=job.pk).update(framework_version=fw.version, framework_source=src, framework_config=fw.config)
    set_stage(job, 'score', f'Scoring on {fw.name} (' + (f"{src}'s framework v{fw.version}" if src else f'framework v{fw.version}') + ')')
    content = [P.materials_block(deal, files),
               {'type': 'text', 'text': P.deal_brief(deal) + '\n\n<research_dossier>\n' + deal.research + '\n</research_dossier>'
                + risk_context(deal) + '\n\nKey risks and the risk-related criteria must reflect the independent risk review, not '
                'only the risks the materials disclose.\n\n' + P.ledger_text(prior_deals(deal)) + (f'\n\nExtra instructions for this run (apply them to the scores):\n{job.instructions}'
                                                      if job.instructions else '') + '\n\n' + P.SCORE_TASK[track if track in P.SCORE_TASK else 'buyout']}]
    last_err = None
    for attempt in range(2):
        text = ask(job, model=job.model, system=P.system_blocks(track), content=content, max_tokens=16000, label='score', think=True)
        try:
            data = parse_json(text)
            summary, frag, clean = score(data, track, fw.config, frameworks.house_cfg(track), frameworks.gps_cfg() if track != 'vg' else None)
            break
        except (AnalysisError, ScoringError, KeyError, TypeError) as e:
            last_err = e
            note(job, f'Scorecard attempt {attempt + 1} unusable ({e}); retrying')
    else:
        raise AnalysisError(f'Could not produce a valid scorecard: {last_err}')

    deal.scorecard = clean
    deal.summary = summary
    deal.adcg_score = summary['overall']
    deal.risk_score = None          # ADCG does not score risk — risks are highlighted, not scored
    deal.band = summary['band']
    d = clean.get('deal') or {}
    deal.recommendation = str(d.get('recommendation') or clean.get('recommendation') or '')[:2000]
    if d.get('facts') and not deal.facts:
        deal.facts = clean_facts(d['facts'])
    if clean.get('sub_sector'):
        deal.sub_sector = str(clean['sub_sector'])[:500]
    deal.save()
    note(job, f'Scored {summary["overall"]:.2f} ({summary["band"]})')
    return summary, frag


# ── stage 4: memo ─────────────────────────────────────────────────────────────
def score_context(deal: Deal, summary: dict) -> str:
    return ('<computed_scores>\n' + json.dumps(summary, ensure_ascii=False) + '\n</computed_scores>\n'
            '<scorecard_json>\n' + json.dumps(deal.scorecard, ensure_ascii=False) + '\n</scorecard_json>')



FA_HEAD = re.compile(r'(<h2[^>]*>\s*4\s*·\s*Underlying Portfolio Analysis\s*</h2>)', re.I)
TR_HEAD = re.compile(r'(<h2[^>]*>\s*3\s*·\s*Track Record\s*</h2>)', re.I)


ST_HEAD = re.compile(r'(<h2[^>]*>\s*2\s*·\s*Strategy\s*</h2>)', re.I)
BG_HEAD = re.compile(r'(<h2[^>]*>\s*6\s*·\s*Independent Background Verification\s*</h2>)', re.I)


def insert_fund_blocks(part: str, analytics: dict) -> str:
    """App-built panels: portfolio themes under '2 · Strategy', the background-check register under '6 · …'."""
    a = analytics or {}
    if a.get('map') and 'fa-thm' not in part:
        part = ST_HEAD.sub(lambda m: m.group(1) + fa.theme_block(a), part, count=1)
    if a.get('checks') and 'fa-chk' not in part:
        part = BG_HEAD.sub(lambda m: m.group(1) + fa.checks_block(a), part, count=1)
    return part


def insert_quartiles(part: str, analytics: dict) -> str:
    """Put the app-built vintage-quartile block right under '3 · Track Record'."""
    q = (analytics or {}).get('quartiles')
    if not q or 'fa-q' in part:
        return part
    return TR_HEAD.sub(lambda m: m.group(1) + fa.quartile_block(q), part, count=1)



def insert_analytics(part: str, analytics: dict) -> str:
    """Put the app-built track-record block right under '4 · Underlying Portfolio Analysis' (or at the start)."""
    if 'class="fa"' in part:
        return part
    block = fa.memo_block(analytics or {})
    out, n = FA_HEAD.subn(lambda m: m.group(1) + block, part, count=1)
    return out if n else block + part

def stage_memo(job: AnalysisJob, files, summary: dict, frag: str) -> None:
    deal = job.deal
    track = deal.track_resolved or 'buyout'
    system = P.system_blocks(track, P.MEMO_CSS_NOTE)
    base = [P.materials_block(deal, files),
            {'type': 'text', 'text': P.deal_brief(deal) + '\n\n<research_dossier>\n' + deal.research
             + '\n</research_dossier>' + risk_context(deal) + '\n\n' + score_context(deal, summary),
             'cache_control': {'type': 'ephemeral'}}]

    rules = P.MEMO_RULES.format(track_name=P.TRACK_NAME.get(track, 'Buyout'))
    parts: list[str] = []
    sections = [s.get('name', '') for s in (deal.scorecard or {}).get('sections') or [] if isinstance(s, dict)] \
        or list((summary.get('sections') or {}).keys())
    for n, (stage_note, task) in enumerate(P.memo_tasks(track, sections), 1):
        set_stage(job, 'memo', stage_note)
        prev = ''.join(f'<memo_part_{i}>\n{t}\n</memo_part_{i}>\n\n' for i, t in enumerate(parts, 1))
        parts.append(fenced(ask(job, model=job.model, system=system, label=f'memo part {n}', max_tokens=24000,
                                content=base + [{'type': 'text', 'text': prev + task + '\n\n' + rules}]), 'html'))
    head = score_header(deal.scorecard, summary, track)
    p3, n = re.subn(r'(<h2 class="part">\s*III\s*·.*?</h2>|<div class="part-h"><span>III</span>.*?</div>)', lambda m: m.group(1) + head, parts[2], count=1, flags=re.S)
    if not n:   # no banner — put the score panel before the first Part III sub-section
        p3, n = re.subn(r'(<h2[^>]*>\s*III\.1 ·)', lambda m: head + m.group(1), parts[2], count=1)
    parts[2] = p3 if n else parts[2] + head
    if track == 'fund':   # the app's track-record charts sit right under the section-4 heading
        parts[1] = insert_analytics(parts[1], deal.analytics)
        parts[0] = insert_quartiles(parts[0], deal.analytics)
        parts = [insert_fund_blocks(x, deal.analytics) for x in parts]
    top = parts[0] + parts[1] + parts[2]          # I (1–8) · II pros & cons · III sub-sections; the app's summary follows
    body = parts[3]                               # IV recommendation · appendix

    shell = P.fw('memo_shell.html')
    vg = track == 'vg'
    today = dt.date.today().strftime('%d %b %Y')
    title = f'{deal.name} — ' + ('ADCG Venture/Growth IC Memo' if vg else 'ADCG CV IC Memo' if track == 'cv'
                                 else 'ADCG Fund Manager Evaluation' if track == 'fund' else 'ADCG IC Memo')
    subtitle = ' · '.join(x for x in [deal.sub_sector or deal.sector, deal.sponsor[:120], today] if x)
    out = (shell.replace('{{TITLE}}', html.escape(title)).replace('{{SUBTITLE}}', html.escape(subtitle))
           .replace('{{EYEBROW}}', 'Venture / Growth · IC memo' if vg else 'CV · IC memo' if track == 'cv'
                    else 'Fund manager · IC memo' if track == 'fund' else 'Buyout · IC memo')
           .replace('{{CLASSIF}}', 'Confidential · IC Draft')
           .replace('{{SCORECARD}}', top + frag)
           .replace('{{BODY}}', body)
           .replace('{{FOOTER}}', f'ADCG · Mindari / Deal Analysis · skill-derived ({job.model}) — reconcile to live ADCG app · {today}'))
    out = RT.insert(out, deal.returns)
    out = SP.insert(out, SP.refresh(job, deal))   # the deal at a glance, just before the Pros & Cons
    out = cv_language_guard(job, deal, out, system)
    out = MC.run(job, deal, out, system)       # duplicates, Part III order, scores vs scorecard, inconsistencies
    deal.memo_html = out
    deal.save(update_fields=['memo_html', 'updated_at'])
    from .models import MemoVersion
    v = MemoVersion.objects.create(deal=deal, job=job, html=out, adcg_score=deal.adcg_score, risk_score=deal.risk_score,
                                   band=deal.band, model=job.model, framework_version=job.framework_version)
    note(job, 'Memo assembled')
    CH.record(job, v)


# ── CV pricing stance: no "GP on both sides / conflict" framing (deal lead, 01-Dec-26) ────────────────────
FIGURE_TALK = re.compile(r'\b(debt|leverage|ebitda|net debt|figure|number|reconcil|tie|nav|valuation|ev\b|multiple|cash)', re.I)
CV_CONFLICT = re.compile(
    r'both sides of the (deal|trade|transaction)|\b(gp|sponsor|general partner|manager)\b[^.<]{0,60}\bboth sides|(buyer|buy-side) and (the )?(seller|sell-side)|seller and (the )?buyer|'
    r'conflicts? of interest|conflicted|price-setting conflict|inherent conflict|(its|their|the sponsor.s|the gp.s) own (mark|marks|nav|price|valuation)|'
    r'marking (its|their) own|marks? (its|their) own|self-dealing|sponsor-set (price|valuation|nav)|sets? (its|their) own price|'
    r'(gp|sponsor) (is|sits|acts) (as )?(both )?(the )?buyer|governance discount', re.I)


def cv_hits(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in CV_CONFLICT.finditer(re.sub(r'<[^>]+>', ' ', text or ''))})


def cv_language_guard(job: AnalysisJob, deal: Deal, doc: str, system) -> str:
    """CV memos: any section (and any scorecard rationale) that still frames the deal around the GP being on both sides /
    a price-setting conflict is rewritten per P.CV_STANCE; the rest of the memo is untouched. Up to two passes."""
    if (deal.track_resolved or deal.track) != 'cv':
        return doc
    for attempt in (1, 2):
        secs = [(a, b, h) for a, b, h in memo_sections(doc) if cv_hits(doc[a:b])]
        if not secs:
            break
        note(job, f'CV pricing stance: rewriting {len(secs)} section(s) that framed the GP being on both sides as an issue'
                  + (' (second pass)' if attempt == 2 else ''))
        text = ask(job, model=job.model, system=system, max_tokens=24000, label='cv stance',
                   content=[{'type': 'text', 'text': P.CV_STANCE + '\n\n<sections>\n' + '\n\n'.join(doc[a:b] for a, b, _ in secs)
                             + '\n</sections>\n\n' + P.CV_STANCE_TASK}])
        doc, _ = apply_sections(doc, re.findall(r'```html\s*(.*?)```', text, re.S))
    # the scorecard's criterion rationales (Scorecard tab + the rendered fragment)
    sc = deal.scorecard or {}
    bad = [(sec.get('name'), c.get('name'), c.get('rationale')) for sec in sc.get('sections') or [] if isinstance(sec, dict)
           for c in sec.get('criteria') or [] if isinstance(c, dict) and cv_hits(str(c.get('rationale') or ''))]
    if bad:
        text = ask(job, model=job.model, system=system, max_tokens=6000, label='cv stance rationales',
                   content=[{'type': 'text', 'text': P.CV_STANCE + '\n\nRewrite each criterion rationale below per the CV PRICING '
                             'STANCE: drop the GP-on-both-sides / conflict framing, keep every fact, number and the score logic. '
                             'Reply with JSON only: {"rationales": [{"section", "criterion", "rationale"}]}.\n\n'
                             + json.dumps([{'section': a, 'criterion': b, 'rationale': c} for a, b, c in bad], ensure_ascii=False)}])
        try:
            new = {(r.get('section'), r.get('criterion')): str(r.get('rationale') or '') for r in parse_json(text).get('rationales') or []}
        except AnalysisError:
            new = {}
        for sec in sc.get('sections') or []:
            for c in sec.get('criteria') or []:
                r = new.get((sec.get('name'), c.get('name')))
                if r and c.get('rationale'):
                    doc = doc.replace(html.escape(c['rationale']), html.escape(r)).replace(c['rationale'], r)
                    c['rationale'] = r
        if new:
            deal.scorecard = sc
            deal.save(update_fields=['scorecard', 'updated_at'])
    left = cv_hits(doc)
    note(job, 'CV pricing stance: the memo has no GP-on-both-sides / conflict framing' if not left
         else f'CV pricing stance: still found {", ".join(left[:4])} — please check those lines')
    return doc


# ── revise: apply review comments to the latest memo (no research) ───────────
class _Finished(Exception):
    pass


SCORECARD_RE = re.compile(r'<section class="scorecard">.*?</section>', re.S)
SC_PLACEHOLDER = '<p>[SCORECARD — rendered by the app from the scores; do not edit]</p>'


def memo_sections(doc: str) -> list[tuple[int, int, str]]:
    """(start, end, heading text) of every top-level <h2> section, outside the scorecard; ends at the next section,
    the scorecard or the footer."""
    sc = SCORECARD_RE.search(doc)
    stops = sorted([x for x in [sc.start() if sc else None, sc.end() if sc else None, doc.find('<footer')] if x and x > 0])
    heads = [m for m in re.finditer(r'<h2[^>]*>(.*?)</h2>', doc, re.S) if not (sc and sc.start() <= m.start() < sc.end())]
    out = []
    for i, m in enumerate(heads):
        nxt = [heads[i + 1].start()] if i + 1 < len(heads) else []
        end = min([x for x in stops + nxt if x > m.start()] or [len(doc)])
        out.append((m.start(), end, norm_head(m.group(1))))
    return out


def norm_head(h: str) -> str:
    h = html.unescape(re.sub(r'<[^>]+>', '', h))
    return re.sub(r'\s+', ' ', h).strip().lower()


def apply_sections(doc: str, blocks: list[str]) -> tuple[str, list[str]]:
    """Replace each section whose <h2> matches a revised block's first <h2>. Returns (doc, headings replaced).
    A block that holds several sections is split, so each replaces only its own section (never pasted into one slot);
    a section the memo doesn't have is dropped rather than inserted somewhere random; the scorecard placeholder the
    model was shown is never written back."""
    from .memo_check import PLACEHOLDER
    split = []
    for b in blocks:
        b = PLACEHOLDER.sub('', b)
        if 'class="scorecard"' in b:          # the app owns the scorecard fragment
            b = SCORECARD_RE.sub('', b)
        starts = [m.start() for m in re.finditer(r'<h2\b', b)]
        if len(starts) > 1:
            split += [b[a:c] for a, c in zip(starts, starts[1:] + [len(b)])]
        else:
            split.append(b)
    blocks = split
    done = []
    for b in blocks:
        m = re.match(r'\s*<h2[^>]*>(.*?)</h2>', b, re.S)
        if not m:
            continue
        want = norm_head(m.group(1))
        if 'framework scoring summary' in want:   # app-built
            continue
        num = re.match(r'(\d+)\s*·', want)
        p3 = re.match(r'iii\.\d+\s*·\s*(.+)', want)
        for start, end, head in memo_sections(doc):
            h3 = re.match(r'iii\.\d+\s*·\s*(.+)', head)
            if head == want or (num and head.startswith(num.group(1) + ' ·')) or (p3 and h3 and p3.group(1) == h3.group(1)):
                doc = doc[:start] + b.strip() + '\n\n' + doc[end:]
                done.append(head)
                break
    return doc, done


def revision_notes(deal: Deal) -> str:
    applied = list(deal.comments.filter(status='applied').select_related('author', 'applied_in'))
    if not applied:
        return ''
    nums = {m.pk: i for i, m in enumerate(reversed(list(deal.memos.all())), 1)}
    rows = ''.join(
        f'<tr><td>v{nums.get(c.applied_in_id, "?")}</td><td>{html.escape((c.author.full_name or c.author.username) if c.author else "")}</td>'
        f'<td>{html.escape(c.text[:600])}'
        + (f'<div class="sub"><i>On:</i> “{html.escape(c.quote[:200])}”</div>' if c.quote else '')
        + f'</td><td>{html.escape(c.response[:400])}</td></tr>' for c in applied)
    return ('<h2>Deal lead review — comments applied</h2><table><tr><th>Memo</th><th>By</th><th>Comment</th>'
            '<th>How the memo addressed it</th></tr>' + rows + '</table>')


UPDATES_HEAD = '# Updates from new materials'


def update_notes(deal: Deal, current: AnalysisJob | None = None) -> str:
    """Memo log of every update run (incl. the one finishing now): memo version · date · files · what changed."""
    from django.db.models import Q
    q = Q(status=Status.DONE) | (Q(pk=current.pk) if current else Q(pk=None))
    jobs = [j for j in deal.jobs.filter(q, mode='update').order_by('created_at') if (j.result or {}).get('files')]
    if not jobs:
        return ''
    rows = ''.join(f'<tr><td>v{j.result.get("version", "?")}</td><td>{j.created_at:%d %b %Y}</td>'
                   f'<td>{html.escape(", ".join(j.result["files"])[:500])}</td><td>{html.escape(str(j.result.get("summary") or "")[:600])}</td></tr>'
                   for j in jobs)
    return ('<h2>Updates from new materials</h2><table><tr><th>Memo</th><th>Date</th><th>New files</th><th>What changed</th></tr>'
            + rows + '</table>')


def memo_text(doc: str, limit: int = 60000) -> str:
    """The memo as plain text (for prompts): headings kept, tags and charts dropped."""
    body = doc[doc.find('<div class="wrap">'):] if '<div class="wrap">' in doc else doc
    body = re.sub(r'<(svg|style|script)\b.*?</\1>', ' ', body, flags=re.S | re.I)
    body = re.sub(r'<h([1-3])[^>]*>', lambda m: '\n\n' + '#' * int(m.group(1)) + ' ', body)
    body = re.sub(r'</(p|div|tr|li|h[1-6]|table)>', '\n', body)
    body = re.sub(r'<[^>]+>', ' ', body)
    body = html.unescape(re.sub(r'[ \t]+', ' ', body))
    return re.sub(r'\n\s*\n+', '\n\n', body).strip()[:limit]


def stage_update(job: AnalysisJob) -> None:
    """Fold a few NEW files into the existing memo: read only the unread files (same readability gate), work out what
    they change against the research / memo / scores, then re-score and rewrite only the affected sections (the
    comments path). No overview, research, risk review or full integration — typically a few dollars at most."""
    deal = job.deal
    if not deal.memo_html:
        raise AnalysisError('There is no memo to update yet — run the full analysis first.')
    before = set(deal.files.filter(status='digested').values_list('id', flat=True))
    stage_digest(job)                                      # reads only files not yet read; unreadable → blocked
    new = [f for f in deal.files.filter(status='digested').exclude(id__in=before)]
    if not new:
        raise AnalysisError('No new files to fold in — add files to the deal first (files already read are in the memo).')
    names = [f.name for f in new]
    set_stage(job, 'update', f'Working out what {len(new)} new file(s) change')
    track = deal.track_resolved or 'buyout'
    newmat = '\n\n'.join(f'<new_file name="{html.escape(f.name)}" type="{f.doc_role or "other"}">\n{f.digest}\n</new_file>' for f in new)
    scores = json.dumps({'overall': deal.adcg_score, 'band': deal.band,
                         'sections': [{'name': x.get('name'), 'score': x.get('score')} for x in (deal.scorecard or {}).get('sections') or []
                                      if isinstance(x, dict)]}, ensure_ascii=False)
    text = ask(job, model=job.model, system=P.system_blocks(track), max_tokens=16000, label='update', think=True,
               content=[{'type': 'text', 'text': P.deal_brief(deal) + '\n\n<research_dossier>\n' + deal.research + '\n</research_dossier>'
                         + '\n\n<current_memo_text>\n' + memo_text(deal.memo_html) + '\n</current_memo_text>'
                         + '\n\n<current_scores>\n' + scores + '\n</current_scores>'
                         + '\n\n<new_materials>\n' + newmat + '\n</new_materials>\n\n' + P.UPDATE_TASK}])
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
    md = re.sub(r'```json.*?```', '', text, flags=re.S).strip()
    stamp = timezone.now().strftime('%d %b %Y')
    if UPDATES_HEAD not in deal.research:
        deal.research = deal.research.rstrip() + '\n\n' + UPDATES_HEAD
    deal.research += f'\n\n## {stamp} — {", ".join(names)}\n\n' + md
    refresh_headline(job, deal, meta.get('headline') if isinstance(meta.get('headline'), dict) else {})
    job.result = {'files': names, 'summary': str(meta.get('summary') or '')[:600],
                  'changes': [c for c in meta.get('changes') or [] if isinstance(c, dict)][:40],
                  'answered': [str(x)[:200] for x in meta.get('answered') or []][:20]}
    if track == 'fund' and any(Path(f.name).suffix.lower().lstrip('.') in extract.SHEETS for f in new):
        src = fa.from_files(list(deal.files.filter(status='digested')))
        if src:                                            # a new track-record workbook → recompute the app's analytics
            deal.analytics = fa.recompute(src, deal.analytics or {}, manager=deal.sponsor or deal.name)
            job.result['analytics_changed'] = True
            note(job, 'Track-record analytics recomputed from the new workbook')
    deal.save()
    AnalysisJob.objects.filter(pk=job.pk).update(result=job.result)
    n = len(job.result['changes'])
    note(job, f'New materials read: {", ".join(names)} — {n} change(s) found' + (f'; {len(job.result["answered"])} open point(s) addressed' if job.result['answered'] else ''))
    stage_revise(job, update=md)


def stage_revise(job: AnalysisJob, update: str = '') -> None:
    """Re-score and rewrite only the affected memo sections — from the open review comments and/or (update runs) what a
    few NEW data-room files changed. No research, risk review or integration — the cheap path."""
    from . import frameworks
    from .models import MemoComment, MemoVersion
    deal = job.deal
    comments = list(deal.comments.filter(status='open').select_related('author'))
    # older memos carried a copy of the whole memo inside the shell's head comment — drop it before revising
    deal.memo_html = re.sub(r'<!--\s*ADCG Score \+ Risk Package — memo shell.*?-->', '', deal.memo_html, count=1, flags=re.S)
    if (not comments and not update) or not deal.memo_html:
        raise AnalysisError('Nothing to revise: there are no open comments or no memo yet.')
    track = deal.track_resolved or 'buyout'
    fw = frameworks.get(track)
    AnalysisJob.objects.filter(pk=job.pk).update(framework_version=fw.version, framework_source=frameworks.source_of(fw),
                                                 framework_config=fw.config)
    system = P.system_blocks(track, P.MEMO_CSS_NOTE)
    fee_talk = (bool(job.result.get('returns_refresh')) or any(RT.FEE_TALK.search(c.text or '') for c in comments)
                or bool(update and re.search(r'\b(model|irr|moic|returns?|fees?|carry|hurdle)\b', update, re.I)))
    figures = fee_talk or bool(job.result.get('with_materials')) or any(FIGURE_TALK.search(c.text or '') for c in comments)
    files = list(deal.files.filter(status='digested', archived_at__isnull=True)) if figures else []
    if files:
        note(job, f'Comments touch the figures — the {len(files)} data-room fact sheet(s) are included to re-check them')
    returns_changed = False
    if fee_talk and track != 'fund':
        set_stage(job, 'rescore', 'Recomputing net returns on the terms in your comments')
        returns_changed = stage_returns(job, deal, files, P.system_blocks(track, P.MEMO_CSS_NOTE)) and bool((deal.returns or {}).get('adcg_terms'))
    ctx = (P.deal_brief(deal) + '\n\n<research_dossier>\n' + deal.research + '\n</research_dossier>' + risk_context(deal)
           + ('\n\n' + P.comments_block(comments) if comments else '')
           + ('\n\n' + RT.brief(deal.returns) if returns_changed else '')
           + ('\n\n<new_materials_update>\n' + update + '\n</new_materials_update>\n\n' + P.UPDATE_REVISE_NOTE if update else ''))
    why = ' and '.join(x for x in (f'{len(comments)} comment(s)' if comments else '', 'the new materials' if update else '') if x)

    set_stage(job, 'rescore', f'Re-scoring with {why}')
    summary, frag, changes = None, None, []
    if deal.scorecard:
        text = ask(job, model=job.model, system=system, max_tokens=16000, label='revise score', think=True,
                   content=([P.materials_block(deal, files)] if files else []) + [{'type': 'text', 'text': ctx + '\n\n<scorecard_json>\n' + json.dumps(deal.scorecard, ensure_ascii=False)
                             + '\n</scorecard_json>\n\n' + (P.RETURNS_SCORE_NOTE + '\n' if returns_changed else '') + P.REVISE_SCORE_TASK}])
        try:
            data = parse_json(text)
            changes = [c for c in data.pop('changes', []) or [] if isinstance(c, dict)]
            summary, frag, clean = score(data, track, fw.config, frameworks.house_cfg(track), frameworks.gps_cfg() if track != 'vg' else None)
            deal.scorecard, deal.summary = clean, summary
            deal.adcg_score, deal.band, deal.risk_score = summary['overall'], summary['band'], None
            deal.save(update_fields=['scorecard', 'summary', 'adcg_score', 'band', 'risk_score', 'updated_at'])
            note(job, f'Re-scored: {summary["overall"]:.2f} ({summary["band"]}) — {len(changes)} criterion change(s)')
        except (AnalysisError, ScoringError, KeyError, TypeError) as e:
            note(job, f'Scores kept as they were ({e})')

    set_stage(job, 'revise', 'Rewriting the affected memo sections')
    doc = deal.memo_html
    if frag:
        doc = re.sub(r'(<h2>(?:6 · ADCG(?:-VG)? scoring|III\.\d+ · Framework Scoring Summary)</h2>\s*)?<section class="scorecard">.*?</section>', lambda _: frag, doc, count=1, flags=re.S)
    view = SCORECARD_RE.sub(SC_PLACEHOLDER, doc, count=1)
    body = view[view.find('<div class="wrap">'):view.find('<footer')] if '<div class="wrap">' in view else view
    score_note = ('\n\n<score_changes>\n' + json.dumps({'new_scores': summary, 'changes': changes}, ensure_ascii=False)
                  + '\n</score_changes>') if summary else ''
    text = ask(job, model=job.model, system=system, max_tokens=24000, label='revise memo',
               content=([P.materials_block(deal, files)] if files else []) + [{'type': 'text', 'text': ctx + score_note + '\n\n<current_memo>\n' + body + '\n</current_memo>\n\n'
                         + (P.RETURNS_REVISE_NOTE + '\n' if returns_changed else '') + P.REVISE_MEMO_TASK}])
    blocks = re.findall(r'```html\s*(.*?)```', text, re.S)
    doc, done = apply_sections(doc, blocks)
    if deal.track_resolved == 'fund' and job.result.get('analytics_changed'):   # new workbook → fresh charts
        doc = re.sub(r'<!--fa-->.*?<!--/fa-->', lambda _: fa.memo_block(deal.analytics or {}), doc, count=1, flags=re.S)
    if deal.track_resolved == 'fund' and 'class="fa"' not in doc:   # a revised section 4 keeps the app's charts
        doc = FA_HEAD.sub(lambda m: m.group(1) + fa.memo_block(deal.analytics or {}), doc, count=1)
    if deal.track_resolved == 'fund':
        doc = insert_quartiles(doc, deal.analytics)
        doc = insert_fund_blocks(doc, deal.analytics)
    try:
        meta = parse_json(text)
    except AnalysisError:
        meta = {}
    note(job, f'Revised {len(done)} section(s): ' + ', '.join(done[:8]) if done else 'No section text changed')
    if returns_changed:   # every section that talks returns must carry ADCG's figures — sweep the ones the rewrite skipped
        doc = returns_sweep(job, deal, doc, system, done)
    if deal.returns or '<!--rt-->' in doc:
        doc = RT.insert(doc, deal.returns)
    if deal.scorecard and (summary or not (deal.scorecard or {}).get('spider')):   # scores moved → fresh chart
        SP.refresh(job, deal)
    doc = SP.insert(doc, SP.scaled((deal.scorecard or {}).get('spider') or [], deal))
    doc = cv_language_guard(job, deal, doc, system)
    doc = MC.run(job, deal, doc, system)       # every revision / update is checked too

    responses = {str(r.get('id')): str(r.get('response') or '') for r in meta.get('responses') or [] if isinstance(r, dict)}
    version = MemoVersion(deal=deal, job=job, html='', adcg_score=deal.adcg_score, band=deal.band, model=job.model,
                          framework_version=fw.version)
    version.save()
    for c in comments:
        c.status, c.applied_in, c.response = 'applied', version, responses.get(str(c.pk), '')[:2000] or 'Considered in this revision.'
        c.save(update_fields=['status', 'applied_in', 'response', 'updated_at'])
    # refresh the review-notes section (all applied comments) at the end of the memo
    doc = re.sub(r'<h2>Deal lead review — comments applied</h2>.*?</table>', '', doc, flags=re.S)
    doc = re.sub(r'<h2>Updates from new materials</h2>.*?</table>', '', doc, flags=re.S)
    doc = re.sub(r'<h2>Appendix — Prior Deals</h2>.*?</table>', '', doc, flags=re.S)   # older memos
    if update:
        job.result = dict(job.result or {}, version=deal.memos.count(), summary=str(meta.get('summary') or job.result.get('summary') or '')[:600])
        AnalysisJob.objects.filter(pk=job.pk).update(result=job.result)
    doc = doc.replace('<footer', update_notes(deal, job) + revision_notes(deal) + '<footer', 1)
    version.html = doc
    version.save(update_fields=['html'])
    deal.memo_html = doc
    deal.save(update_fields=['memo_html', 'updated_at'])
    set_stage(job, 'revise', 'Summarising what changed')
    CH.record(job, version)
    note(job, f'Memo v{deal.memos.count()} saved — ' + (f'{len(comments)} comment(s) applied' if comments else 'updated from the new materials')
         + (' and the new materials folded in' if update and comments else ''))


# ── orchestration ─────────────────────────────────────────────────────────────
STAGE_LABEL = {'integrate': 'Business plan & reconciliation', 'score': 'Score', 'memo': 'Write memo'}


def resumable(job: AnalysisJob) -> AnalysisJob | None:
    """The previous full run of this deal if it failed at integrate / score / memo within 7 days, every file is still
    read and none was added or changed since — then its summary, research and risk review can be reused as they are."""
    deal = job.deal
    prev = deal.jobs.exclude(pk=job.pk).filter(mode='full').order_by('-created_at').first()
    if not prev or prev.status != Status.ERROR or prev.stage not in STAGE_LABEL or job.allow_partial:
        return None
    if prev.created_at < timezone.now() - timedelta(days=7):
        return None
    if RESEARCH_HEAD.strip() not in (deal.research or '') or not deal.risk_items:
        return None
    live = deal.files.filter(archived_at__isnull=True)
    if live.exclude(status='digested').exists() or live.filter(uploaded_at__gt=prev.created_at).exists():
        return None
    return prev


def run_job(job: AnalysisJob) -> None:
    """Runs with the framework of the person who started it: their personal copy where they have one, else the main."""
    from . import frameworks
    token = frameworks.ACTIVE_USER.set(job.created_by_id)
    try:
        _run_job(job)
    finally:
        frameworks.ACTIVE_USER.reset(token)


def _run_job(job: AnalysisJob) -> None:
    deal = job.deal
    if job.mode == 'qa':
        return run_qa(job)
    if job.mode == 'bench':
        return run_bench(job)
    try:
        if job.mode == 'revise':
            preflight()
            stage_revise(job)
            raise _Finished
        if job.mode == 'update':
            set_stage(job, 'digest', 'Checking the Anthropic API key')
            preflight()
            stage_update(job)
            raise _Finished
        set_stage(job, 'digest', 'Checking the Anthropic API key')
        preflight()
        files = stage_digest(job)
        prev = resumable(job)
        if prev:   # last run failed after the risk review with the same files → reuse summary, research and risks
            note(job, f'Resuming the run of {timezone.localtime(prev.created_at):%d %b %H:%M} at "{STAGE_LABEL.get(prev.stage, prev.stage)}" — '
                      'files, opportunity summary, research and risk review are reused (no new cost for those steps)')
        else:
            stage_overview(job, files)
            stage_research(job, files)
            stage_risk(job, files)
        stage_integrate(job, files)
        summary, frag = stage_score(job, files)
        stage_memo(job, files, summary, frag)
        raise _Finished
    except _Finished:
        job.status, job.stage, job.stage_detail = Status.DONE, 'done', ''
        deal.refresh_from_db()
        deal.status = Status.DONE
        deal.analyzed_at = timezone.now()
        deal.legacy = False          # a full run replaces the prior ledger record (scores only)
        if deal.stage == Stage.NEW:
            deal.stage = Stage.ANALYZED
    except Cancelled:
        job.status, job.error = Status.ERROR, 'Cancelled'
        deal.refresh_from_db()
        deal.status = Status.DONE if deal.memo_html else Status.DRAFT
    except FilesBlocked as e:
        job.status, job.error = Status.BLOCKED, str(e)[:4000]
        note(job, 'Stopped before research: some files could not be read. Fix or remove them, or choose to run without them.')
        deal.refresh_from_db()
        deal.status = Status.BLOCKED
    except Exception as e:
        log.exception('Deal job %s failed', job.pk)
        import anthropic
        msg = str(e)
        if isinstance(e, anthropic.AuthenticationError):
            msg = KEY_HELP.format(why='invalid x-api-key')
        elif 'credit balance' in msg.lower():
            msg = 'The Claude Console account is out of credit — add credit at platform.claude.com → Billing, then press Analyse again.'
        job.status, job.error = Status.ERROR, msg[:4000]
        deal.refresh_from_db()
        deal.status = Status.ERROR
    job.finished_at = timezone.now()
    job.save(update_fields=['status', 'stage', 'stage_detail', 'error', 'finished_at'])
    newer = (deal.jobs.exclude(pk=job.pk).exclude(mode__in=SIDE_MODES)
             .filter(status__in=[Status.QUEUED, Status.RUNNING]).order_by('-created_at').first())
    if newer is not None:     # this run was restarted — the new run owns the deal's status
        deal.status = newer.status
    deal.total_cost = sum(AnalysisJob.objects.filter(deal=deal).values_list('cost', flat=True))
    deal.save()
    from apps.audit.models import record
    who = job.created_by
    if job.status == Status.DONE:
        n = deal.memos.count()
        if job.mode == 'revise':
            k = deal.comments.filter(applied_in=deal.memos.first()).count()
            record('analysis.revised', f'IC memo v{n} revised from {k} review comment(s) — ADCG '
                   f'{deal.adcg_score if deal.adcg_score is not None else "–"} ({job.model}, ${job.cost:.2f})',
                   actor=who, actor_name=f'{(who.full_name or who.username) if who else "system"} (revision run)', deal=deal,
                   changes={'job': job.pk, 'cost': round(job.cost, 2), 'memo_version': n})
        elif job.mode == 'update':
            record('analysis.updated', f'IC memo v{n} updated with new files: ' + ', '.join((job.result or {}).get('files') or [])[:300]
                   + f' — ADCG {deal.adcg_score if deal.adcg_score is not None else "–"} ({job.model}, ${job.cost:.2f})',
                   actor=who, actor_name=f'{(who.full_name or who.username) if who else "system"} (update run)', deal=deal,
                   changes={'job': job.pk, 'cost': round(job.cost, 2), 'memo_version': n, 'files': (job.result or {}).get('files')})
        else:
            record('analysis.done', f'IC memo v{n} generated — ADCG {deal.adcg_score if deal.adcg_score is not None else "–"} '
                   f'({job.model}, ${job.cost:.2f})',
                   actor=who, actor_name=f'{(who.full_name or who.username) if who else "system"} (analysis run)', deal=deal,
                   changes={'job': job.pk, 'cost': round(job.cost, 2), 'memo_version': n})
    elif job.error != 'Cancelled':
        record('analysis.blocked' if job.status == Status.BLOCKED else 'analysis.failed',
               ('Stopped — files need attention: ' if job.status == Status.BLOCKED else 'Analysis failed: ') + job.error[:500],
               actor=who, actor_name=f'{(who.full_name or who.username) if who else "system"} (analysis run)', deal=deal,
               ok=False, changes={'job': job.pk, 'cost': round(job.cost, 2)})


# ── IC questions & answers (deal lead, 14-Dec-26) ─────────────────────────────────────────────────────────────
QA_STEPS = ['qa_read', 'qa_search', 'qa_answer', 'qa_check']


def run_qa(job: AnalysisJob) -> None:
    """Answer the IC's questions from the materials + web without touching the memo or the deal's status."""
    deal = job.deal
    try:
        preflight()
        stage_qa(job)
        job.status, job.stage, job.stage_detail = Status.DONE, 'done', ''
    except Cancelled:
        job.status, job.error = Status.ERROR, 'Cancelled'
    except Exception as e:  # noqa: BLE001
        log.exception('IC Q&A job %s failed', job.pk)
        msg = str(e)
        if 'credit balance' in msg.lower():
            msg = 'The Claude Console account is out of credit — add credit at platform.claude.com → Billing, then try again.'
        job.status, job.error = Status.ERROR, msg[:4000]
    job.finished_at = timezone.now()
    job.save(update_fields=['status', 'stage', 'stage_detail', 'error', 'finished_at', 'result'])
    Deal.objects.filter(pk=deal.pk).update(total_cost=sum(AnalysisJob.objects.filter(deal=deal).values_list('cost', flat=True)))
    from apps.audit.models import record
    who = job.created_by
    r = job.result or {}
    if job.status == Status.DONE:
        record('analysis.qa', f'IC questions answered: {len(r.get("answers") or [])} question(s) '
               f'({sum(1 for a in r.get("answers") or [] if a.get("status") == "answered")} fully) — {job.model}, ${job.cost:.2f}',
               actor=who, actor_name=f'{(who.full_name or who.username) if who else "system"} (IC Q&A)', deal=deal,
               changes={'job': job.pk, 'cost': round(job.cost, 2), 'questions': len(r.get('answers') or [])})


def stage_qa(job: AnalysisJob) -> None:
    from . import qa
    deal = job.deal
    r = dict(job.result or {})
    from . import fund_analytics as fa
    track = deal.track_resolved if deal.track_resolved in ('buyout', 'cv', 'vg', 'fund') else 'buyout'
    system = P.system_blocks(track)

    # 1 — the questions
    set_stage(job, 'qa_read', 'Reading the questions')
    text = ask(job, model=settings.DIGEST_MODEL or job.model, system=P.QA_PARSE_SYSTEM, max_tokens=6000, label='qa questions',
               content=[{'type': 'text', 'text': '<incoming>\n' + (r.get('input') or '')[:60000] + '\n</incoming>\n\n' + P.QA_PARSE_TASK}])
    qs = [q for q in (parse_json(text).get('questions') or []) if isinstance(q, dict) and str(q.get('question') or '').strip()]
    if not qs:
        raise AnalysisError('No questions could be found in the text — paste the questions (or the emails) and try again.')
    qs = qs[:qa.MAX_QUESTIONS]
    for i, q in enumerate(qs, 1):
        q['n'] = i
    r['questions'] = qs
    note(job, f'{len(qs)} question(s) found' + (f' from {len(set(q.get("asked_by") for q in qs if q.get("asked_by")))} people' if any(q.get('asked_by') for q in qs) else ''))

    # 2 — the materials, full text, retrieved per question
    set_stage(job, 'qa_search', 'Searching the data-room files')
    files = list(deal.files.filter(status__in=['digested', 'partial'], archived_at__isnull=True))
    chunks = qa.chunks_for(files)
    idx = qa.Index(chunks)
    note(job, f'Indexed {len(files)} file(s) — {len(chunks)} passages of the original documents')
    memo = memo_text(deal.memo_html or '', 50000)
    facts = {f.name: f.digest or '' for f in deal.files.filter(archived_at__isnull=True) if f.digest}
    ctx = [P.materials_block(deal, list(deal.files.filter(status__in=['digested', 'partial'], archived_at__isnull=True)))]
    ctx.append({'type': 'text', 'text': P.deal_brief(deal) + '\n\n<ic_memo>\n' + (memo or '(no memo yet)') + '\n</ic_memo>\n\n<research_dossier>\n'
                + (deal.research or '')[:60000] + '\n</research_dossier>' + ('\n\n' + fa.brief(deal.analytics) if deal.analytics else ''),
                'cache_control': {'type': 'ephemeral'}})

    # 3 — answers, in batches
    set_stage(job, 'qa_answer', 'Answering from the materials' + (' and the web' if r.get('web', True) else ''))
    answers, seen, n_ex = [], {}, 0
    for b in range(0, len(qs), qa.BATCH):
        batch = qs[b:b + qa.BATCH]
        check_cancel(job)
        excerpts, lines = {}, []
        for q in batch:
            for i in idx.search(q['question'] + ' ' + ' '.join(q.get('keywords') or []), qa.EXCERPTS_PER_Q):
                if any(v is chunks[i] for v in excerpts.values()):
                    continue
                n_ex += 1
                eid = f'E{n_ex}'
                excerpts[eid] = chunks[i]
                if True:
                    lines.append(f'<excerpt id="{eid}" file="{chunks[i]["file"]}" where="{chunks[i]["label"]}">\n{chunks[i]["text"]}\n</excerpt>')
        set_stage(job, 'qa_answer', f'Answering questions {b + 1}–{b + len(batch)} of {len(qs)}')
        ql = '\n'.join(f'{q["n"]}. {q["question"]}' + (f'  (asked by {q["asked_by"]})' if q.get('asked_by') else '') for q in batch)
        out = ask(job, model=job.model, system=system, max_tokens=16000, label=f'qa answers {b + 1}',
                  searches=(qa.WEB_PER_Q * len(batch) if r.get('web', True) else 0), seen=seen, think=True,
                  content=ctx + [{'type': 'text', 'text': '<excerpts>\n' + ('\n\n'.join(lines) or '(no matching passages in the files)')
                                  + '\n</excerpts>\n\n<questions>\n' + ql + '\n</questions>\n\n' + P.QA_ANSWER_TASK
                                  + ('' if r.get('web', True) else '\nWeb search is OFF for this run — answer from the materials only.')}])
        got = {int(a.get('n')): a for a in parse_json(out).get('answers') or [] if isinstance(a, dict) and str(a.get('n', '')).isdigit()}
        for q in batch:
            a = got.get(q['n']) or {'status': 'not_found', 'headline': 'Not answered in this run — please ask again.', 'answer_md': '', 'sources': []}
            a.update(n=q['n'], question=q['question'], asked_by=q.get('asked_by') or '')
            for k, s in enumerate(a.get('sources') or []):
                s.setdefault('id', f'S{k + 1}')
            # 4 — check every citation and chart against the text it claims to come from
            qa.verify(a, excerpts, facts, memo, set(seen))
            for s in a.get('sources') or []:
                if s.get('kind') == 'web' and not s.get('title'):
                    s['title'] = seen.get(qa.url_key(s.get('ref')), '')
            a['answer_html'] = qa.md_html(a.get('answer_md') or '')
            answers.append(a)
        r['answers'] = answers
        job.result = r
        AnalysisJob.objects.filter(pk=job.pk).update(result=r)
    set_stage(job, 'qa_check', 'Checking every source')
    bad = sum(a.get('unverified') or 0 for a in answers)
    total = sum(len(a.get('sources') or []) for a in answers)
    note(job, f'Sources checked: {total - bad} of {total} confirmed in the documents / search results'
              + (f'; {bad} marked "not verified"' if bad else ''))
    r['checked'] = {'sources': total, 'unverified': bad}
    job.result = r


SIDE_MODES = ('qa', 'bench')


def run_bench(job: AnalysisJob) -> None:
    """Fund deals: look up the vintage-year quartile thresholds again (materials first, then the web), re-place every
    fund, and refresh the quartile block in the memo and the dashboard — no full re-run."""
    from . import fund_analytics as fa
    deal = job.deal
    try:
        preflight()
        files = list(deal.files.filter(status__in=['digested', 'partial'], archived_at__isnull=True))
        a = fa.refresh(dict(deal.analytics or {}), files, manager=deal.sponsor or deal.name)   # re-read the workbooks with the latest parser
        funds = fa.merge_funds(a.get('funds'), manager=deal.sponsor or deal.name)
        if not funds:
            raise AnalysisError('No funds with a vintage or performance were found in the track record — nothing to benchmark.')
        set_stage(job, 'bench', f'Looking up vintage quartiles for {len(funds)} fund(s)')
        flist = '\n'.join(f'- {f["fund"]}: vintage {f.get("vintage") or "?"}, net IRR {f.get("net_irr")}, net TVPI {f.get("net_tvpi")}, '
                          f'DPI {f.get("dpi")}, manager claims "{f.get("quartile") or ""}"' for f in funds)
        track = 'fund'
        out = ask(job, model=job.model, system=P.system_blocks(track), max_tokens=12000, label='benchmarks', think=True,
                  searches=14, content=([P.materials_block(deal, files)] if files else []) + [{'type': 'text', 'text':
                  P.deal_brief(deal) + '\n\n<funds>\n' + flist + '\n</funds>\n\n' + P.BENCH_TASK}])
        meta = parse_json(out)
        bm = [b for b in meta.get('benchmarks') or [] if isinstance(b, dict)]
        q = fa.benchmark(funds, bm)
        q['peer_group'] = q['peer_group'] or meta.get('peer_group') or ''
        a.update(funds=funds, benchmarks=bm, quartiles=fa.dumps(q))
        deal.analytics = a
        s = q['summary']
        note(job, f'Vintage quartiles: {s["rated"]} of {s["funds"]} funds placed; {s["top_quartile"]} top quartile'
                  + (f'; no benchmark for {", ".join(map(str, s["no_benchmark"]))}' if s['no_benchmark'] else ''))
        fields = ['analytics', 'updated_at']
        if deal.memo_html:
            html_ = fa.strip_div(deal.memo_html, '<div class="fa fa-q">')
            new = insert_quartiles(html_, deal.analytics)
            new = re.sub(r'<!--fa-->.*?<!--/fa-->', lambda _: fa.memo_block(deal.analytics), new, count=1, flags=re.S)
            if new != deal.memo_html:
                deal.memo_html = new
                fields.append('memo_html')
                from .models import MemoVersion
                last = deal.memos.order_by('-created_at').first()
                v = MemoVersion.objects.create(deal=deal, job=job, html=new, model=job.model, adcg_score=getattr(last, 'adcg_score', None),
                                               band=getattr(last, 'band', '') or '', framework_version=getattr(last, 'framework_version', None))
                CH.record(job, v, narrate_it=False)
        deal.save(update_fields=fields)
        job.result = {'benchmarks': len(bm), 'rated': s['rated'], 'funds': s['funds']}
        job.status, job.stage, job.stage_detail = Status.DONE, 'done', ''
    except Exception as e:  # noqa: BLE001
        log.exception('benchmark job %s failed', job.pk)
        job.status, job.error = Status.ERROR, str(e)[:4000]
    job.finished_at = timezone.now()
    job.save(update_fields=['status', 'stage', 'stage_detail', 'error', 'finished_at', 'result'])
