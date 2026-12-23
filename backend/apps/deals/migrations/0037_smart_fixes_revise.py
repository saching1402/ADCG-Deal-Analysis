"""Deal lead (23-Dec-26, 3rd pass): SMART Managed Solutions — Part III repeated / out of order, ADCG governance rights
flagged as a risk, sponsor experience judged on identical businesses, ADCG fees layered on the co-investor case, no spider
chart. Queues ONE revise run with the deal lead's comment; the memo quality check, returns re-extraction and spider chart
run inside it."""
from django.db import migrations

COMMENT = (
    "Deal lead (23-Dec-26) — four changes. (1) Part III: each framework section once, in order III.1–III.n, with the scores "
    "the scorecard shows. (2) Investcorp's relevant experience is ADJACENT businesses — BCTS and its other engineering / "
    "technical-services and HVAC / maintenance platforms count; don't mark it down for not owning an identical M&E "
    "contractor. (3) Governance: ADCG is a ~1-3% co-investor alongside Investcorp, which holds the control rights; remove "
    "ADCG's own lack of board / exit / information rights as a risk, con or score reason — judge Investcorp's rights instead. "
    "(4) Returns: ADCG is the co-investor — apply ADCG's 1.5% / 20% over 8% to Investcorp's deal-level GROSS returns, never on "
    "top of the co-investor case; restate every returns figure and sensitivity on that basis and re-score accordingly."
)


def forward(apps, schema_editor):
    Deal = apps.get_model('deals', 'Deal')
    Job = apps.get_model('deals', 'AnalysisJob')
    Comment = apps.get_model('deals', 'MemoComment')
    Version = apps.get_model('deals', 'MemoVersion')
    User = apps.get_model('users', 'User')
    deal = Deal.objects.exclude(memo_html='').filter(name__icontains='smart managed').order_by('-updated_at').first()
    if not deal:
        return
    user = User.objects.filter(username='sachin').first()
    Comment.objects.create(deal=deal, memo=Version.objects.filter(deal=deal).order_by('-created_at').first(), author=user,
                           stance='change', text=COMMENT, section='Scoring, governance, sponsor experience, returns', via='typed', status='open')
    active = Job.objects.filter(deal=deal, status__in=['queued', 'running'], mode__in=['revise', 'update']).first()
    if active:   # a queued / interrupted revision picks the new comment up when it runs
        active.result = dict(active.result or {}, with_materials=True, returns_refresh=True)
        active.save(update_fields=['result'])
        return
    if Job.objects.filter(deal=deal, status__in=['queued', 'running']).exclude(mode__in=['qa', 'bench']).exists():
        return   # a full re-run is under way; the comment waits for the next revision
    last = Job.objects.filter(deal=deal, status='done').exclude(mode__in=['qa', 'bench']).order_by('-created_at').first()
    Job.objects.create(deal=deal, model=(last.model if last else 'claude-sonnet-5-5'), digest_model=(last.digest_model if last else ''),
                       mode='revise', status='queued', created_by=user, result={'with_materials': True, 'returns_refresh': True},
                       instructions="Deal lead: Part III fix, sponsor adjacency, minority governance, co-investor returns basis; re-score")
    deal.status = 'queued'
    deal.save(update_fields=['status'])


class Migration(migrations.Migration):
    dependencies = [('deals', '0036_spider_backfill'), ('users', '0003_username_login')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
