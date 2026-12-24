"""Deal pipeline API (all endpoints need a signed-in user; changes need admin/analyst)."""
from __future__ import annotations

import hashlib
import re
import mimetypes

from django.conf import settings
from django.db.models import Count, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import memo_css
from . import engine, suggest, usage
from .extract import ACCEPTED, ext_of, inspect
from .roles import LABEL as ROLE_LABEL, ROLES, guess_role
from .models import AnalysisJob, AppSetting, Deal, DealFile, MemoVersion, Stage, Status, Track

EDIT_FIELDS = ['name', 'website', 'track', 'sponsor', 'sector', 'sub_sector', 'notes', 'stage', 'ev', 'multiple',
               'leverage', 'one_liner', 'recommendation']


def can_edit(user) -> bool:
    return bool(user and (user.is_staff or getattr(user, 'role', '') in ('admin', 'analyst')))


STALL_MIN = 20      # a running job with no logged step for this long is treated as stuck
QUEUE_WAIT_S = 45  # a queued job older than this is explained (waiting behind others / engine not picking up)


def worker_state() -> dict:
    """The analysis engine's heartbeat (written every ~10 s by analysis_worker)."""
    from datetime import datetime
    hb = (AppSetting.objects.filter(key='worker').values_list('value', flat=True).first()) or {}
    try:
        age = (timezone.now() - datetime.fromisoformat(hb['at'])).total_seconds()
    except Exception:
        age = None
    return {'alive': age is not None and age < 60, 'last_seen_s': None if age is None else int(age),
            'running': hb.get('running') or [], 'slots': hb.get('slots') or 0}


def last_activity(j: AnalysisJob):
    from datetime import datetime
    t = j.started_at or j.created_at
    for e in reversed(j.log or []):
        try:
            return max(t, datetime.fromisoformat(e['t']))
        except Exception:
            continue
    return t


def health(j: AnalysisJob) -> dict | None:
    """Plain-English state of a queued / running job: why it is waiting, or that it looks stuck, and what to do."""
    if j.status not in (Status.QUEUED, Status.RUNNING):
        return None
    now = timezone.now()
    w = worker_state()
    if j.status == Status.QUEUED:
        wait = int((now - j.created_at).total_seconds())
        ahead = list(AnalysisJob.objects.filter(status=Status.RUNNING).exclude(pk=j.pk).select_related('deal')
                     .order_by('started_at')[:6])
        queued_before = AnalysisJob.objects.filter(status=Status.QUEUED, created_at__lt=j.created_at).count()
        info = {'state': 'queued', 'wait_s': wait, 'worker': w, 'queued_before': queued_before,
                'ahead': [{'deal': a.deal.name, 'deal_id': str(a.deal_id), 'mode': a.mode, 'stage': a.stage,
                           'since': a.started_at} for a in ahead]}
        if wait < QUEUE_WAIT_S:
            return info
        if not w['alive']:
            info.update(state='engine_down', title='The analysis engine is not picking up runs',
                        detail='It restarts by itself within a minute. If this run has not started by then, press '
                               '“Start again” — nothing is lost: files already read are kept.')
        elif ahead and len(ahead) >= max(1, w['slots']):
            names = ', '.join(f"{a.deal.name}" for a in ahead)
            info.update(state='waiting', title=f'Waiting for {len(ahead)} other run{"s" if len(ahead) > 1 else ""} to finish',
                        detail=f'{names} {"is" if len(ahead) == 1 else "are"} using the analysis slots. This run starts '
                               'automatically as soon as one is free.')
        else:
            info.update(state='engine_down', title='This run has not been picked up',
                        detail='The engine is running but has not started this run. Press “Start again” to put it back '
                               'in the queue — files already read are kept.')
        return info
    quiet = (now - last_activity(j)).total_seconds() / 60
    info = {'state': 'running', 'quiet_min': int(quiet), 'worker': w}
    if quiet >= STALL_MIN or (not w['alive'] and quiet >= 3):
        info.update(state='stalled', title=f'No progress for {int(quiet)} minutes',
                    detail='The run looks stuck. “Restart from here” starts it again and reuses what is already done '
                           '(files read; summary, research and risk review when it stopped later on).')
    return info


def job_json(j: AnalysisJob | None):
    if not j:
        return None
    return {'health': health(j), 'id': j.id, 'status': j.status, 'stage': j.stage, 'stage_detail': j.stage_detail, 'model': j.model,
            'cost': round(j.cost, 4), 'searches': j.searches, 'input_tokens': j.input_tokens, 'output_tokens': j.output_tokens,
            'error': j.error, 'log': j.log[-40:], 'allow_partial': j.allow_partial, 'created_at': j.created_at, 'started_at': j.started_at,
            'finished_at': j.finished_at, 'instructions': j.instructions, 'framework_version': j.framework_version, 'mode': j.mode, 'result': j.result or {}}


def file_missing(f: DealFile) -> bool:
    try:
        return not f.file.storage.exists(f.file.name)
    except Exception:
        return False


def file_json(f: DealFile, check_missing: bool = False):
    return {'missing': file_missing(f) if check_missing and not f.archived_at else False, 'archived_at': f.archived_at,
            'doc_role': f.doc_role or 'other', 'doc_role_label': ROLE_LABEL.get(f.doc_role or 'other', 'Other'),
            'role_set_by_user': f.role_set_by_user,'id': f.id, 'name': f.name, 'size': f.size, 'status': f.status, 'method': f.method, 'pages': f.pages,
            'chars': f.chars, 'error': f.error, 'uploaded_at': f.uploaded_at, 'has_digest': bool(f.digest),
            'readability': f.readability, 'coverage': f.coverage}


def row(d: Deal, job=None):
    return {'id': str(d.id), 'name': d.name, 'website': d.website, 'track': d.track, 'track_resolved': d.track_resolved,
            'sponsor': d.sponsor, 'sector': d.sector, 'sub_sector': d.sub_sector, 'stage': d.stage, 'status': d.status,
            'ev': d.ev, 'multiple': d.multiple, 'leverage': d.leverage, 'one_liner': d.one_liner,
            'adcg_score': d.adcg_score, 'risk_score': d.risk_score, 'band': d.band, 'legacy': d.legacy,
            'file_count': getattr(d, 'n_files', None), 'has_memo': bool(d.memo_html) if hasattr(d, 'memo_html') else None,
            'analyzed_at': d.analyzed_at, 'updated_at': d.updated_at, 'created_at': d.created_at,
            'total_cost': round(d.total_cost, 2), 'job': job}


def meta():
    return {'models': [{'id': k, 'label': v['label']} for k, v in settings.ANALYSIS_MODELS.items()],
            'default_model': settings.ANALYSIS_MODEL, 'digest_model': settings.DIGEST_MODEL,
            'stages': [{'id': s.value, 'label': s.label} for s in Stage],
            'tracks': [{'id': t.value, 'label': t.label} for t in Track],
            'accepted': ACCEPTED, 'max_upload_mb': settings.MAX_UPLOAD_MB, 'max_files': settings.MAX_FILES_PER_DEAL,
            'api_key_set': bool(settings.ANTHROPIC_API_KEY),
            'storage': 's3' if settings.S3_BUCKET else 'disk', 'storage_persistent': settings.STORAGE_PERSISTENT,
            'doc_roles': [{'id': k, 'label': v} for k, v in ROLES],
            'recent_costs': recent_costs()}


def recent_costs() -> dict:
    """Actual cost of the last 10 completed runs per model (calibrates the estimate on the New deal page)."""
    out = {}
    for m in settings.ANALYSIS_MODELS:
        c = list(AnalysisJob.objects.filter(model=m, status=Status.DONE, cost__gt=0).order_by('-finished_at')
                 .values_list('cost', flat=True)[:10])
        if c:
            out[m] = {'n': len(c), 'avg': round(sum(c) / len(c), 2), 'min': round(min(c), 2), 'max': round(max(c), 2)}
    return out


class DealList(APIView):
    def get(self, request):
        qs = Deal.objects.annotate(n_files=Count('files')).defer('research', 'memo_html', 'scorecard')
        running = {j.deal_id: job_json(j) for j in AnalysisJob.objects.filter(status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench'])}
        return Response({'deals': [row(d, running.get(d.id)) for d in qs], 'meta': meta(), 'can_edit': can_edit(request.user)})

    def post(self, request):
        if not can_edit(request.user):
            return Response({'detail': 'Only admins and analysts can add deals.'}, status=403)
        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'detail': 'Company / deal name is required.'}, status=400)
        d = Deal(created_by=request.user)
        for f in EDIT_FIELDS:
            if f in request.data and f != 'stage':
                setattr(d, f, str(request.data.get(f) or '').strip())
        if d.track not in Track.values:
            d.track = Track.AUTO
        d.save()
        return Response(row(d), status=201)


def criteria_basis(d: Deal) -> dict | None:
    """The framework definition this deal was scored against (the version its last scoring run used), so the Criteria tab
    can show which criteria are standard, which were tailored to the deal, and how the weights moved."""
    from .models import FrameworkVersion
    from . import frameworks
    if not (isinstance(d.scorecard, dict) and d.scorecard.get('sections')):
        return None
    key = d.track_resolved if d.track_resolved in frameworks.KEYS else 'buyout'
    fw = frameworks.get(key)
    job = d.jobs.filter(status='done', framework_version__isnull=False).exclude(mode='revise').first() \
        or d.jobs.filter(framework_version__isnull=False).first()
    ver = job.framework_version if job else None
    src = job.framework_source if job else ''
    snap = None if (job and job.framework_config) or src else (FrameworkVersion.objects.filter(framework=fw, version=ver).first() if ver else None)
    cfg = (job.framework_config if job and job.framework_config else None) or (snap.config if snap else fw.config)
    lib = cfg.get('sector_library') or []
    sub = (d.sub_sector or d.scorecard.get('sub_sector') or '').lower()
    match = next((b for b in lib if b.get('name') and any(w in sub for w in b['name'].lower().replace('/', ' ').split() if len(w) > 4)), None)
    return {'key': key, 'name': snap.name if snap else fw.name, 'version': ver or fw.version, 'source': src, 'flex': cfg.get('weights_flex', key != 'vg'),
            'sections': [{'name': s['name'], 'weight': s['weight'], 'description': s.get('description', ''),
                          'criteria': [c['name'] for c in s.get('criteria') or []]} for s in cfg.get('sections') or []],
            'sector_block': match.get('name') if match else None}


class DealDetail(APIView):
    def get(self, request, pk):
        d = get_object_or_404(Deal, pk=pk)
        out = row(d, job_json(d.jobs.exclude(mode__in=['qa', 'bench']).first()))
        out.update({'notes': d.notes, 'recommendation': d.recommendation, 'facts': d.facts, 'summary': d.summary,
                    'scorecard': d.scorecard, 'research': d.research, 'sources': d.sources,
                    'risk_review': d.risk_review, 'risk_items': d.risk_items,
                    'has_memo': bool(d.memo_html), 'memo_count': d.memos.count(),
                    'has_dashboard': bool(d.analytics), 'analytics_summary': (d.analytics or {}).get('overall') or None,
                    'last_memo_at': d.memos.values_list('created_at', flat=True).first(), 'files': [file_json(f, check_missing=True) for f in d.files.all()],
                    'jobs': [job_json(j) for j in d.jobs.exclude(mode__in=['qa', 'bench'])[:10]], 'can_edit': can_edit(request.user),
                    'open_comments': d.comments.filter(status='open').count(),
                    'criteria_basis': criteria_basis(d),
                    'meta': meta()})
        return Response(out)

    def patch(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        for f in EDIT_FIELDS:
            if f in request.data:
                v = str(request.data.get(f) or '').strip()
                if f == 'stage' and v not in Stage.values:
                    return Response({'detail': 'Unknown stage.'}, status=400)
                if f == 'track' and v not in Track.values:
                    return Response({'detail': 'Unknown track.'}, status=400)
                setattr(d, f, v)
        d.save()
        return Response(row(d))

    def delete(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        for f in d.files.all():
            f.file.delete(save=False)
        d.delete()
        return Response(status=204)


class DealFiles(APIView):
    """One file per request: the browser uploads 15-20 files in parallel with per-file progress and retries."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        up = request.FILES.get('file')
        if not up:
            return Response({'detail': 'No file in the request (field "file").'}, status=400)
        if d.files.count() >= settings.MAX_FILES_PER_DEAL:
            return Response({'detail': f'A deal can hold up to {settings.MAX_FILES_PER_DEAL} files.'}, status=400)
        if up.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
            return Response({'detail': f'{up.name} is over {settings.MAX_UPLOAD_MB} MB.'}, status=400)
        if ext_of(up.name) not in ACCEPTED:
            return Response({'detail': f'{up.name}: file type not supported ({", ".join(ACCEPTED)}).'}, status=400)
        h = hashlib.sha256()
        for chunk in up.chunks():
            h.update(chunk)
        sha = h.hexdigest()
        dup = d.files.filter(sha256=sha).first()
        if dup:   # identical content is kept once; the other name is remembered so the deal lead sees where it went
            if up.name[:255] != dup.name:
                r = dict(dup.readability or {})
                r['same_as'] = sorted(set((r.get('same_as') or []) + [up.name[:255]]))[:20]
                DealFile.objects.filter(pk=dup.pk).update(readability=r)
                dup.readability = r
            return Response({**file_json(dup), 'duplicate_of': dup.name}, status=200)
        # readability check before the file is accepted (local, no API cost)
        up.seek(0)
        chk = inspect(up.name, up.read())
        if chk['status'] == 'block':
            return Response({'detail': f'{up.name}: {chk["summary"]}', 'readability': chk}, status=422)
        up.seek(0)
        f = DealFile(deal=d, name=up.name[:255], size=up.size, content_type=up.content_type or '', sha256=sha,
                     uploaded_by=request.user, readability=chk, doc_role=guess_role(up.name))
        f.file.save(up.name, up, save=False)
        f.save()
        Deal.objects.filter(pk=d.pk).update(updated_at=timezone.now())
        return Response(file_json(f), status=201)


class DealFileDetail(APIView):
    def get(self, request, pk, fid):
        f = get_object_or_404(DealFile, pk=fid, deal_id=pk)
        if request.query_params.get('digest'):
            return Response({'id': f.id, 'name': f.name, 'digest': f.digest})
        if f.archived_at:
            return Response({'detail': 'The original was deleted to free space; its fact sheet is kept.'}, status=410)
        ctype = f.content_type or mimetypes.guess_type(f.name)[0] or 'application/octet-stream'
        return FileResponse(f.file.open('rb'), as_attachment=True, filename=f.name, content_type=ctype)

    def patch(self, request, pk, fid):
        """Set what the document is (e.g. mark the CIM) — the CIM anchors every headline fact."""
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        f = get_object_or_404(DealFile, pk=fid, deal_id=pk)
        role = str(request.data.get('doc_role') or '')
        if role not in ROLE_LABEL:
            return Response({'detail': 'Unknown document type.'}, status=400)
        f.doc_role, f.role_set_by_user = role, True
        f.save(update_fields=['doc_role', 'role_set_by_user'])
        return Response(file_json(f))

    def delete(self, request, pk, fid):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        f = get_object_or_404(DealFile, pk=fid, deal_id=pk)
        f.file.delete(save=False)
        f.delete()
        return Response(status=204)


class DealAnalyze(APIView):
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if not settings.ANTHROPIC_API_KEY:
            return Response({'detail': 'Set ANTHROPIC_API_KEY in the Railway service variables to run analyses.'}, status=400)
        if d.jobs.filter(status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench']).exists():
            return Response({'detail': 'An analysis is already running for this deal.'}, status=409)
        paused = usage.credit_guard()
        if paused and not request.data.get('override_credit'):
            return Response({'detail': paused, 'code': 'credit_paused'}, status=409)
        if request.data.get('redigest'):
            d.files.filter(archived_at__isnull=True).update(status='uploaded', digest='', coverage={}, error='')
        job = engine.queue(d, request.user, request.data.get('model') or '', str(request.data.get('instructions') or '')[:8000],
                           allow_partial=bool(request.data.get('allow_partial')))
        return Response(job_json(job), status=202)


class DealRestart(APIView):
    """Start a stuck / not-picked-up run again: the old one is cancelled, an identical one queued; work done is reused."""
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        old = (d.jobs.filter(status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench'])
               .order_by('-created_at').first())
        if old is None:
            old = d.jobs.exclude(mode__in=['qa', 'bench']).order_by('-created_at').first()
            if old is None:
                return Response({'detail': 'Nothing to restart — run the analysis first.'}, status=400)
        if old.status in (Status.QUEUED, Status.RUNNING):
            AnalysisJob.objects.filter(pk=old.pk).update(status=Status.ERROR, error='Cancelled', finished_at=timezone.now())
            engine.note(old, f'Restarted by {request.user.get_username()} — a new run picks up from here')
        d.files.filter(archived_at__isnull=True, status='digesting').update(status='uploaded')
        job = engine.queue(d, request.user, old.model, old.instructions, allow_partial=old.allow_partial, mode=old.mode)
        if old.result and old.mode in ('revise', 'update'):
            job.result = {k: v for k, v in old.result.items() if k in ('with_materials',)}
            job.save(update_fields=['result'])
        engine.note(job, f'Started again from run #{old.pk}; '
                         'files already read and finished steps are reused')
        return Response(job_json(job), status=202)


class DealCancel(APIView):
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        n = AnalysisJob.objects.filter(deal_id=pk, status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench']).update(
            status=Status.ERROR, error='Cancelled', finished_at=timezone.now())
        Deal.objects.filter(pk=pk, status__in=[Status.QUEUED, Status.RUNNING]).update(status=Status.DRAFT)
        return Response({'cancelled': n})


def memo_meta(m: MemoVersion, n: int, latest_id: int | None) -> dict:
    return {'id': m.id, 'number': n, 'created_at': m.created_at, 'adcg_score': m.adcg_score, 'risk_score': m.risk_score,
            'band': m.band, 'model': m.model, 'framework_version': m.framework_version, 'is_latest': m.id == latest_id,
            'changes': m.changes or {}}


def _items(fragment: str, limit: int = 12) -> list[dict]:
    """<li> items of a list → [{title, text}] (title = the bold lead)."""
    import html as _h
    out = []
    for li in re.findall(r'<li\b[^>]*>(.*?)</li>', fragment, re.S)[:limit]:
        m = re.search(r'<(b|strong)\b[^>]*>(.*?)</\1>', li, re.S)
        title = _h.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip(' .:—-') if m else ''
        rest = li[m.end():] if m else li
        rest = re.sub(r'<(svg|table)\b.*?</\1>', ' ', rest, flags=re.S)
        text = re.sub(r'\s+', ' ', _h.unescape(re.sub(r'<[^>]+>', ' ', rest))).strip(' .:—-')
        if not title:
            title, text = (text[:90] + ('…' if len(text) > 90 else '')), ''
        out.append({'title': title[:140], 'text': text[:320]})
    return out


def pros_cons(doc: str) -> dict:
    """Pros, cons and key risks lifted from the memo's Part II (two stacked numbered lists + the risk list)."""
    m = re.search(r'<h2[^>]*>\s*II\s*·.*?(?=<div class="part-h"><span>III|<h2[^>]*>\s*III\.|<h2 class="part">\s*III|$)', doc or '', re.S)
    part = m.group(0) if m else ''
    if not part:
        return {'pros': [], 'cons': [], 'risks': []}
    risks_m = re.search(r'<(ol|ul)[^>]*class="[^"]*risk-list[^"]*"[^>]*>.*?</\1>', part, re.S)
    risks = _items(risks_m.group(0), 8) if risks_m else []
    body = part.replace(risks_m.group(0), '') if risks_m else part
    lists = re.findall(r'<ol\b[^>]*>.*?</ol>', body, re.S)
    if len(lists) < 2:   # pros / cons under their own headings as <ul>
        lists = re.findall(r'<(?:ol|ul)\b[^>]*>.*?</(?:ol|ul)>', body, re.S)
    if not risks:
        rm = re.search(r'<h3[^>]*>[^<]*Key risks.*?</h3>(.*)', part, re.S | re.I)
        if rm:
            paras = re.findall(r'<p\b[^>]*>(.*?)</p>', rm.group(1), re.S)[:8]
            risks = _items(''.join(f'<li>{p_}</li>' for p_ in paras), 8)
    return {'pros': _items(lists[0]) if lists else [], 'cons': _items(lists[1]) if len(lists) > 1 else [], 'risks': risks}


class DealSnapshot(APIView):
    """GET → the deal at a glance: score, section scores, spider axes, net returns, pros / cons / key risks."""
    def get(self, request, pk):
        d = get_object_or_404(Deal, pk=pk)
        sc, s = d.scorecard or {}, d.summary or {}
        secs = [{'name': x.get('name'), 'weight': x.get('weight'), 'score': (s.get('sections') or {}).get(x.get('name'), x.get('score'))}
                for x in sc.get('sections') or [] if isinstance(x, dict)]
        from .spider import axes, scaled
        spider = sc.get('spider')
        if not spider and secs:
            spider = axes(sc, s)
        spider = scaled(spider or [], d)   # zoomed radius + pipeline medians, always current
        latest = d.memos.only('id').first()
        return Response({'overall': s.get('overall', d.adcg_score), 'band': s.get('band', d.band), 'sections': secs,
                         'spider': spider or [], 'returns': (d.returns or {}).get('cases', [])[:3],
                         'adcg_terms': bool((d.returns or {}).get('adcg_terms')), 'facts': d.facts or [],
                         'memo_version': d.memos.count() if latest else None, **pros_cons(d.memo_html)})


class DealMemo(APIView):
    """GET → latest memo + version list; ?version=<id> → that version; ?list=1 → versions only."""
    def get(self, request, pk):
        d = get_object_or_404(Deal, pk=pk)
        vs = list(d.memos.only('id', 'created_at', 'adcg_score', 'risk_score', 'band', 'model', 'framework_version', 'changes'))
        latest_id = vs[0].id if vs else None
        versions = [memo_meta(m, len(vs) - i, latest_id) for i, m in enumerate(vs)]
        if request.query_params.get('list'):
            return Response({'versions': versions, 'name': d.name})
        want = request.query_params.get('version')
        if want:
            m = get_object_or_404(MemoVersion, pk=want, deal=d)
            cur = next(v for v in versions if v['id'] == m.id)
            return Response({'html': memo_css.patch(m.html), 'name': d.name, 'version': cur, 'versions': versions})
        if vs:
            m = d.memos.first()
            return Response({'html': memo_css.patch(m.html), 'name': d.name, 'version': versions[0], 'versions': versions})
        if d.memo_html:  # legacy memo without a version row
            return Response({'html': memo_css.patch(d.memo_html), 'name': d.name, 'version': None, 'versions': []})
        return Response({'detail': 'No memo yet.'}, status=404)


class DealMemoPdf(APIView):
    """GET → the memo (latest, or ?version=<id>) as a PDF that looks like the preview, named after the asset."""
    def get(self, request, pk):
        from django.http import HttpResponse
        from urllib.parse import quote
        from . import memo_pdf
        d = get_object_or_404(Deal, pk=pk)
        vs = list(d.memos.only('id'))
        want = request.query_params.get('version')
        m = get_object_or_404(MemoVersion, pk=want, deal=d) if want else (d.memos.first() if vs else None)
        html = m.html if m else d.memo_html
        if not html:
            return Response({'detail': 'No memo yet.'}, status=404)
        number = (len(vs) - [v.id for v in vs].index(m.id)) if m else None
        try:
            pdf = memo_pdf.render(memo_css.patch(html))
        except memo_pdf.PdfError as e:
            return Response({'detail': str(e)}, status=503)
        name = memo_pdf.filename(d.name, number)
        resp = HttpResponse(pdf, content_type='application/pdf')
        ascii_name = name.encode('ascii', 'ignore').decode().replace('"', '') or 'memo.pdf'
        resp['Content-Disposition'] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp


class DealDashboard(APIView):
    """GET → the fund manager's track-record dashboard (standalone, sortable HTML) — Fund Manager Evaluation deals."""
    def get(self, request, pk):
        from django.http import HttpResponse
        from urllib.parse import quote
        from . import fund_analytics
        d = get_object_or_404(Deal, pk=pk)
        if not d.analytics:
            return Response({'detail': 'No track-record analytics yet — run the analysis with the portfolio workbook.'}, status=404)
        if d.analytics.get('v') != fund_analytics.VERSION:   # older analytics → re-read the workbooks (local, free) and rebuild
            d.analytics = fund_analytics.refresh(d.analytics, list(d.files.filter(status='digested', archived_at__isnull=True)), manager=d.sponsor or d.name)
            Deal.objects.filter(pk=d.pk).update(analytics=d.analytics)
        name = f'{d.name} – track-record dashboard.html'
        resp = HttpResponse(fund_analytics.dashboard_html(d.name, d.analytics), content_type='text/html; charset=utf-8')
        ascii_name = name.encode('ascii', 'ignore').decode().replace('"', '') or 'dashboard.html'
        resp['Content-Disposition'] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp


class PipelineStats(APIView):
    def get(self, request):
        agg = Deal.objects.aggregate(n=Count('id'), analyzed=Count('id', filter=Q(adcg_score__isnull=False)))
        return Response(agg)


class CompanySuggest(APIView):
    """GET ?q= → {pipeline: [deals matching], companies: [{name, domain, description}]} for the search boxes."""
    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response({'pipeline': [], 'companies': []})
        mine = Deal.objects.filter(Q(name__icontains=q) | Q(website__icontains=q) | Q(sponsor__icontains=q)).only(
            'id', 'name', 'website', 'track', 'track_resolved', 'adcg_score', 'stage')[:6]
        pipeline = [{'id': str(d.id), 'name': d.name, 'domain': suggest.domain_of(d.website), 'track': d.track_resolved or d.track,
                     'adcg_score': d.adcg_score, 'stage': d.stage} for d in mine]
        companies = [] if request.query_params.get('pipeline_only') else suggest.external(q)
        have = {p['domain'] for p in pipeline if p['domain']}
        return Response({'pipeline': pipeline, 'companies': [c for c in companies if c['domain'] not in have]})


class DealFreeSpace(APIView):
    """Delete a deal's original files (fact sheets, research, scores and memo are kept)."""
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if d.status in (Status.QUEUED, Status.RUNNING):
            return Response({'detail': 'Wait for the running analysis to finish.'}, status=409)
        n, freed = usage.archive_deal_files(d)
        return Response({'files': n, 'freed': freed})


class UsageView(APIView):
    def get(self, request):
        out = usage.compute()
        out['can_edit'] = can_edit(request.user)
        return Response(out)

    def patch(self, request):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        try:
            if request.data.get('console_balance') not in (None, ''):
                usage.record_balance(float(request.data['console_balance']), request.user, str(request.data.get('note') or ''))
            elif request.data.get('topup') not in (None, ''):
                if float(request.data['topup']) <= 0:
                    return Response({'detail': 'Enter the amount you added.'}, status=400)
                usage.record_topup(float(request.data['topup']), request.user, str(request.data.get('note') or ''))
            else:
                usage.save_settings(request.data)
        except (TypeError, ValueError) as e:
            return Response({'detail': str(e) if 'Console' in str(e) else 'Enter numbers only.'}, status=400)
        out = usage.compute()
        out['can_edit'] = can_edit(request.user)
        return Response(out)

    def post(self, request):
        """Free space from every approved / passed / on-hold deal (or the given deal ids)."""
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        ids = request.data.get('deal_ids')
        qs = Deal.objects.filter(pk__in=ids) if ids else Deal.objects.filter(stage__in=[Stage.APPROVED, Stage.PASSED, Stage.ON_HOLD])
        n = freed = 0
        for d in qs.exclude(status__in=[Status.QUEUED, Status.RUNNING]):
            a, b = usage.archive_deal_files(d)
            n, freed = n + a, freed + b
        return Response({'files': n, 'freed': freed})


class DealFileReplace(APIView):
    """Re-upload a file into the same slot (lost copy, or a corrected version). Same content → fact sheet kept."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, pk, fid):
        if not can_edit(request.user):
            return Response({'detail': 'Read-only account.'}, status=403)
        f = get_object_or_404(DealFile, pk=fid, deal_id=pk)
        if f.deal.status in (Status.QUEUED, Status.RUNNING):
            return Response({'detail': 'Wait for the running analysis to finish.'}, status=409)
        up = request.FILES.get('file')
        if not up:
            return Response({'detail': 'No file in the request (field "file").'}, status=400)
        if up.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
            return Response({'detail': f'{up.name} is over {settings.MAX_UPLOAD_MB} MB.'}, status=400)
        if ext_of(up.name) not in ACCEPTED:
            return Response({'detail': f'{up.name}: file type not supported.'}, status=400)
        h = hashlib.sha256()
        for chunk in up.chunks():
            h.update(chunk)
        sha = h.hexdigest()
        up.seek(0)
        chk = inspect(up.name, up.read())
        if chk['status'] == 'block':
            return Response({'detail': f'{up.name}: {chk["summary"]}', 'readability': chk}, status=422)
        up.seek(0)
        same = bool(f.sha256) and sha == f.sha256 and f.status == 'digested' and bool(f.digest)
        try:
            if f.file and f.file.storage.exists(f.file.name):
                f.file.delete(save=False)
        except Exception:
            pass
        f.file.save(up.name, up, save=False)
        f.size, f.sha256, f.readability, f.archived_at = up.size, sha, chk, None
        f.content_type = up.content_type or f.content_type
        if not same:  # new content → read and verify again on the next run
            f.name = up.name[:255]
            f.status, f.digest, f.coverage, f.error, f.method, f.pages, f.chars = 'uploaded', '', {}, '', '', None, None
        f.uploaded_by = request.user
        f.save()
        Deal.objects.filter(pk=pk).update(updated_at=timezone.now())
        out = file_json(f, check_missing=True)
        out['kept_fact_sheet'] = same
        return Response(out)


# ── memo review comments + revise-only runs ──────────────────────────────────
def comment_json(c) -> dict:
    return {'id': c.id, 'stance': c.stance, 'text': c.text, 'quote': c.quote, 'section': c.section, 'via': c.via,
            'status': c.status, 'response': c.response, 'memo_id': c.memo_id, 'applied_in': c.applied_in_id,
            'author': (c.author.full_name or c.author.username) if c.author else '', 'author_id': str(c.author_id) if c.author_id else None,
            'created_at': c.created_at, 'updated_at': c.updated_at}


class DealComments(APIView):
    """GET → all review comments on the deal's memos; POST {text, stance, quote, section, via, memo_id} adds one."""
    def get(self, request, pk):
        d = get_object_or_404(Deal, pk=pk)
        return Response({'comments': [comment_json(c) for c in d.comments.select_related('author')]})

    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Your role cannot comment.'}, status=403)
        from .models import MemoComment
        d = get_object_or_404(Deal, pk=pk)
        text = str(request.data.get('text') or '').strip()
        if not text:
            return Response({'detail': 'Write or dictate the comment first.'}, status=400)
        stance = request.data.get('stance') if request.data.get('stance') in MemoComment.STANCES else 'context'
        memo_id = request.data.get('memo_id') or (d.memos.values_list('id', flat=True).first())
        c = MemoComment.objects.create(deal=d, memo_id=memo_id if d.memos.filter(pk=memo_id).exists() else None,
                                       author=request.user, stance=stance, text=text[:8000],
                                       quote=str(request.data.get('quote') or '')[:4000], section=str(request.data.get('section') or '')[:200],
                                       via='voice' if request.data.get('via') == 'voice' else 'typed')
        return Response(comment_json(c), status=201)


class DealCommentDetail(APIView):
    """PATCH {text, stance, status: open|dismissed} · DELETE (author or admin; applied comments stay as history)."""
    def _get(self, request, pk, cid):
        from .models import MemoComment
        return get_object_or_404(MemoComment.objects.select_related('author'), pk=cid, deal_id=pk)

    def patch(self, request, pk, cid):
        c = self._get(request, pk, cid)
        if not can_edit(request.user):
            return Response({'detail': 'Your role cannot edit comments.'}, status=403)
        if c.status == 'applied':
            return Response({'detail': 'This comment is already applied in a memo version; add a new comment instead.'}, status=400)
        from .models import MemoComment
        if 'text' in request.data and str(request.data['text']).strip():
            c.text = str(request.data['text']).strip()[:8000]
        if request.data.get('stance') in MemoComment.STANCES:
            c.stance = request.data['stance']
        if request.data.get('status') in ('open', 'dismissed'):
            c.status = request.data['status']
        c.save()
        return Response(comment_json(c))

    def delete(self, request, pk, cid):
        c = self._get(request, pk, cid)
        from apps.users.views import is_admin
        if c.status == 'applied':
            return Response({'detail': 'Applied comments are kept as the record of the revision.'}, status=400)
        if c.author_id != request.user.pk and not is_admin(request.user):
            return Response({'detail': 'Only the author or an admin can delete a comment.'}, status=403)
        c.delete()
        return Response(status=204)


class DealUpdate(APIView):
    """POST {model} → an update run: reads only the files not yet read, works out what they change, re-scores and
    rewrites only the affected memo sections (open comments are applied in the same pass). No full re-run."""
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Your role cannot run analyses.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if not settings.ANTHROPIC_API_KEY:
            return Response({'detail': 'Set ANTHROPIC_API_KEY in the Railway service variables to run analyses.'}, status=400)
        if not d.memo_html:
            return Response({'detail': 'There is no memo to update yet — run the full analysis first.'}, status=400)
        new = list(d.files.filter(archived_at__isnull=True).exclude(status='digested').values_list('name', flat=True))
        if not new:
            return Response({'detail': 'There are no new files to fold in — add files first.'}, status=400)
        if d.jobs.filter(status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench']).exists():
            return Response({'detail': 'An analysis is already running for this deal.'}, status=409)
        paused = usage.credit_guard()
        if paused and not request.data.get('override_credit'):
            return Response({'detail': paused, 'code': 'credit_paused'}, status=409)
        last = d.jobs.filter(status=Status.DONE).first()
        job = engine.queue(d, request.user, request.data.get('model') or (last.model if last else ''), mode='update',
                           instructions=f'Update the memo with {len(new)} new file(s): ' + ', '.join(new)[:900],
                           allow_partial=bool(request.data.get('allow_partial')))
        return Response(job_json(job), status=202)


class DealRevise(APIView):
    """POST {model} → a revise-only run: re-scores and rewrites the affected memo sections from the open comments."""
    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Your role cannot run analyses.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if not settings.ANTHROPIC_API_KEY:
            return Response({'detail': 'Set ANTHROPIC_API_KEY in the Railway service variables to run analyses.'}, status=400)
        if not d.memo_html:
            return Response({'detail': 'There is no memo to revise yet — run the analysis first.'}, status=400)
        n = d.comments.filter(status='open').count()
        if not n:
            done = d.comments.filter(status='applied').select_related('applied_in').order_by('-created_at').first()
            if done is not None:
                nv = d.memos.filter(created_at__lte=done.applied_in.created_at).count() if done.applied_in else None
                when = timezone.localtime(done.applied_in.created_at).strftime('%d %b %H:%M') if done.applied_in else ''
                msg = (f'Your comments have already been applied{f" in memo v{nv} ({when})" if nv else ""} — there is nothing '
                       'open to revise. Add a new comment to revise again.')
            else:
                msg = 'There are no open comments on this memo yet — highlight a passage and press “Comment on this”, or add a general comment, then revise.'
            return Response({'detail': msg, 'code': 'no_open_comments'}, status=400)
        if d.jobs.filter(status__in=[Status.QUEUED, Status.RUNNING]).exclude(mode__in=['qa', 'bench']).exists():
            return Response({'detail': 'An analysis is already running for this deal.'}, status=409)
        paused = usage.credit_guard()
        if paused and not request.data.get('override_credit'):
            return Response({'detail': paused, 'code': 'credit_paused'}, status=409)
        last = d.jobs.filter(status=Status.DONE).first()
        job = engine.queue(d, request.user, request.data.get('model') or (last.model if last else ''), mode='revise',
                           instructions=f'Revise from {n} review comment(s)')
        return Response(job_json(job), status=202)


# ── IC questions & answers (deal lead, 14-Dec-26) ─────────────────────────────────────────────────────────────
QA_FILE_TYPES = ('pdf', 'docx', 'doc', 'txt', 'eml', 'msg', 'html', 'htm', 'rtf', 'md', 'csv', 'xlsx', 'pptx')


def qa_json(j: AnalysisJob, full: bool = False) -> dict:
    r = j.result or {}
    ans = r.get('answers') or []
    out = {'id': j.id, 'status': j.status, 'stage': j.stage, 'stage_detail': j.stage_detail, 'model': j.model,
           'cost': round(j.cost, 2), 'searches': j.searches, 'error': j.error, 'created_at': j.created_at,
           'started_at': j.started_at, 'finished_at': j.finished_at, 'web': r.get('web', True),
           'by': (j.created_by.full_name or j.created_by.username) if j.created_by else '',
           'n_questions': len(r.get('questions') or []), 'files': r.get('files') or [], 'memo_version': r.get('memo_version'),
           'counts': {k: sum(1 for a in ans if a.get('status') == k) for k in ('answered', 'partial', 'not_found')},
           'checked': r.get('checked'), 'preview': [q.get('question') for q in (r.get('questions') or [])[:3]],
           'log': j.log[-12:] if j.status != 'done' else []}
    if full:
        out.update(input=r.get('input', ''), questions=r.get('questions') or [],
                   answers=[{**a, 'visual_html': __import__('apps.deals.qa', fromlist=['visual_html']).visual_html(a.get('visual'))}
                            for a in ans])
    return out


def _qa_text(up) -> str:
    """Text of an attached email / document with the questions (read locally, not stored)."""
    from . import extract as X
    data = up.read()
    ext = ext_of(up.name)
    if ext == 'msg':
        raise ValueError(f'{up.name}: Outlook .msg files can\'t be read — save the email as PDF or paste its text.')
    if ext in ('txt', 'md'):
        return X._decode(data)
    ext, data, _ = X.unwrap_office(up.name, data)
    if ext in X.OFFICE_TO_PDF or ext == 'pptx':
        data, ext = X.soffice_convert(data, ext, 'pdf'), 'pdf'
    if ext == 'pdf':
        reader, _ = X._open_pdf(data)
        txt = '\n'.join(X._page_texts(reader))
    else:
        prep = X.prepare(up.name, data)
        txt = '\n'.join(b.get('text', '') for p in prep.parts for b in p.blocks if b.get('type') == 'text')
    if not txt.strip():
        raise ValueError(f'{up.name}: no readable text (a scan?) — paste the questions instead.')
    return re.sub(r'</?file[^>]*>', '', txt)


class DealQA(APIView):
    """GET → the deal's IC Q&A runs. POST (multipart or JSON) {text, files[], web, model} → queue a Q&A run."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request, pk):
        d = get_object_or_404(Deal, pk=pk)
        return Response({'runs': [qa_json(j) for j in d.jobs.filter(mode='qa').select_related('created_by')[:30]],
                         'files_ready': d.files.filter(status='digested', archived_at__isnull=True).count(),
                         'has_memo': bool(d.memo_html), 'models': list(settings.ANALYSIS_MODELS), 'default_model': settings.ANALYSIS_MODEL})

    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Your role can view but not run analyses.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if d.jobs.filter(mode='qa', status__in=[Status.QUEUED, Status.RUNNING]).exists():
            return Response({'detail': 'Questions are already being answered for this deal — wait for that run to finish.'}, status=409)
        parts = [str(request.data.get('text') or '').strip()]
        names = []
        for up in request.FILES.getlist('files'):
            if ext_of(up.name) not in QA_FILE_TYPES:
                return Response({'detail': f'{up.name}: attach a PDF, Word, email (.eml) or text file.'}, status=400)
            try:
                parts.append(f'--- From the attached file "{up.name}" ---\n' + _qa_text(up))
            except Exception as e:  # noqa: BLE001
                return Response({'detail': str(e) if isinstance(e, ValueError) else f'{up.name}: could not be read ({e}).'}, status=400)
            names.append(up.name)
        text = '\n\n'.join(p for p in parts if p)
        if len(text) < 10:
            return Response({'detail': 'Paste the questions (or attach the emails) first.'}, status=400)
        if not settings.ANTHROPIC_API_KEY:
            return Response({'detail': 'The Claude API key is not set on the server.'}, status=400)
        web = str(request.data.get('web', 'true')).lower() not in ('false', '0', 'off', 'no')
        model = request.data.get('model') if request.data.get('model') in settings.ANALYSIS_MODELS else settings.ANALYSIS_MODEL
        job = AnalysisJob.objects.create(deal=d, model=model, digest_model=settings.DIGEST_MODEL, mode='qa',
                                         created_by=request.user if getattr(request.user, 'pk', None) else None,
                                         instructions='IC questions & answers',
                                         result={'input': text[:120000], 'files': names, 'web': web, 'memo_version': d.memos.count() or None})
        return Response(qa_json(job), status=201)


class DealQADetail(APIView):
    def get(self, request, pk, jid):
        j = get_object_or_404(AnalysisJob, pk=jid, deal_id=pk, mode='qa')
        return Response(qa_json(j, full=True))

    def delete(self, request, pk, jid):
        if not can_edit(request.user):
            return Response({'detail': 'Your role can view but not delete.'}, status=403)
        j = get_object_or_404(AnalysisJob, pk=jid, deal_id=pk, mode='qa')
        if j.status in (Status.QUEUED, Status.RUNNING):
            j.status, j.error = Status.ERROR, 'Cancelled'
            j.save(update_fields=['status', 'error'])
            return Response(status=204)
        j.delete()
        return Response(status=204)


class DealQAExport(APIView):
    """GET <id>/qa/<jid>/pdf/ or /docx/ → the answers as a document named after the asset."""
    def get(self, request, pk, jid, fmt):
        from django.http import HttpResponse
        from urllib.parse import quote
        from . import memo_pdf, qa
        j = get_object_or_404(AnalysisJob, pk=jid, deal_id=pk, mode='qa')
        if j.status != Status.DONE:
            return Response({'detail': 'The answers are not ready yet.'}, status=409)
        d = j.deal
        if fmt == 'pdf':
            try:
                body, ctype = memo_pdf.render(qa.document(d, j)), 'application/pdf'
            except memo_pdf.PdfError as e:
                return Response({'detail': str(e)}, status=503)
        elif fmt == 'docx':
            body, ctype = qa.docx_bytes(d, j), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        else:
            body, ctype = qa.document(d, j).encode(), 'text/html'
        name = qa.file_name(d, fmt)
        resp = HttpResponse(body, content_type=ctype)
        ascii_name = name.encode('ascii', 'ignore').decode().replace('"', '') or f'answers.{fmt}'
        resp['Content-Disposition'] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'
        resp['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return resp


class DealBenchmarks(APIView):
    """POST → look up the fund's vintage-year quartile thresholds again (fund deals; ~1–3 min, no full re-run).
    GET → the latest refresh {status, stage_detail, error, result}."""
    def get(self, request, pk):
        j = AnalysisJob.objects.filter(deal_id=pk, mode='bench').first()
        return Response({'job': None if not j else {'id': j.id, 'status': j.status, 'stage_detail': j.stage_detail, 'error': j.error,
                                                    'result': j.result, 'finished_at': j.finished_at, 'cost': round(j.cost, 2)}})

    def post(self, request, pk):
        if not can_edit(request.user):
            return Response({'detail': 'Your role can view but not run analyses.'}, status=403)
        d = get_object_or_404(Deal, pk=pk)
        if (d.track_resolved or d.track) != 'fund':
            return Response({'detail': 'Vintage quartiles apply to fund manager evaluations only.'}, status=400)
        if d.jobs.filter(mode='bench', status__in=[Status.QUEUED, Status.RUNNING]).exists():
            return Response({'detail': 'Already looking up the benchmarks for this fund.'}, status=409)
        job = AnalysisJob.objects.create(deal=d, model=settings.ANALYSIS_MODEL, digest_model=settings.DIGEST_MODEL, mode='bench',
                                         created_by=request.user if getattr(request.user, 'pk', None) else None,
                                         instructions='Refresh vintage-year quartile benchmarks', result={})
        return Response({'job': {'id': job.id, 'status': job.status}}, status=201)
