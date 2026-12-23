"""python manage.py analysis_worker — runs queued deal analyses (started and kept alive by start.sh).

Each slot is refilled as soon as its run finishes (a long run never holds up the queue), a crash in one run is
recorded on that run and never stops the worker, and a heartbeat lets the site tell the deal lead when the
engine is not picking runs up.
"""
import datetime as dt
import logging
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from apps.deals import engine
from apps.deals.models import AnalysisJob, AppSetting, Deal, DealFile, Status

log = logging.getLogger('apps.deals')
HEARTBEAT_KEY = 'worker'


def heartbeat(running: list[int], slots: int) -> None:
    try:
        AppSetting.objects.update_or_create(key=HEARTBEAT_KEY, defaults={'value': {
            'at': timezone.now().isoformat(), 'running': running, 'slots': slots, 'pid': os.getpid()}})
    except Exception as e:   # the heartbeat must never take the worker down
        log.warning('worker heartbeat failed: %s', e)


def run_one(job: AnalysisJob) -> None:
    """Run a claimed job; any crash is written on the job (and the deal) instead of killing the worker."""
    close_old_connections()
    try:
        log.info('Analysis %s started: %s', job.id, job.deal.name)
        engine.run_job(job)
        log.info('Analysis %s finished: %s', job.id, job.status)
    except Exception as e:
        log.error('Analysis %s crashed: %s\n%s', job.id, e, traceback.format_exc())
        try:
            AnalysisJob.objects.filter(pk=job.pk, status__in=[Status.QUEUED, Status.RUNNING]).update(
                status=Status.ERROR, error=f'The run stopped unexpectedly: {e}'[:2000], finished_at=timezone.now())
            if job.mode not in engine.SIDE_MODES:
                Deal.objects.filter(pk=job.deal_id, status=Status.RUNNING).update(status=Status.ERROR)
        except Exception:
            pass
    finally:
        close_old_connections()


def requeue_orphans(older_than_s: int = 120) -> int:
    """Runs left 'running' by a previous container (redeploy / crash) go back to the queue; digests already done are kept."""
    stale = timezone.now() - dt.timedelta(seconds=older_than_s)
    ids = list(AnalysisJob.objects.filter(status=Status.RUNNING, started_at__lt=stale).values_list('id', flat=True))
    if ids:
        AnalysisJob.objects.filter(id__in=ids).update(status=Status.QUEUED)
        for j in AnalysisJob.objects.filter(id__in=ids):
            engine.note(j, 'The analysis engine restarted — this run was put back in the queue and resumes automatically')
        DealFile.objects.filter(status='digesting').update(status='uploaded')
        log.info('Re-queued %s interrupted analyses', len(ids))
    return len(ids)


class Command(BaseCommand):
    help = 'Process queued deal analyses.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Drain the queue once, then exit')

    def handle(self, once=False, **opts):
        requeue_orphans()
        slots = max(1, settings.ANALYSIS_CONCURRENCY)
        self.stdout.write(f'Analysis worker running ({slots} parallel, model {settings.ANALYSIS_MODEL}, '
                          f'API key {"set" if settings.ANTHROPIC_API_KEY else "MISSING"})')
        running: dict[int, object] = {}
        last_beat = 0.0
        with ThreadPoolExecutor(max_workers=slots) as pool:
            while True:
                for jid in [j for j, fut in running.items() if fut.done()]:
                    running.pop(jid)
                claimed = False
                while len(running) < slots:
                    try:
                        close_old_connections()
                        job = engine.claim_next()
                    except Exception as e:     # database hiccup — wait and try again, never exit
                        log.warning('claim failed: %s', e)
                        job = None
                    if job is None:
                        break
                    running[job.id] = pool.submit(run_one, job)
                    claimed = True
                if time.time() - last_beat > 10 or claimed:
                    heartbeat(sorted(running), slots)
                    last_beat = time.time()
                if once and not running:
                    return
                time.sleep(0.5 if once else 2)
