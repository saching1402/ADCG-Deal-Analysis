"""Deal lead (23-Dec-26): SMART Managed Solutions — the memo repeated the PPM feeder's net returns although ADCG's own terms
(1.5% management fee, 20% carry on total profit over an 8% post-fee hurdle) were given in a comment. Queues ONE revise
run that re-extracts the gross cases, recomputes ADCG's net returns in the app, lists model-vs-PPM differences, rewrites
the affected sections and re-scores. No-op if the deal isn't there or a run is already queued / running."""
from django.db import migrations

COMMENT = (
    "Deal lead (23-Dec-26) — net returns on ADCG's terms: ADCG's negotiated terms are a 1.5% annual management fee and 20% "
    "carry on total profit once the post-fee IRR exceeds an 8% hurdle (they replace the PPM feeder fee stack for ADCG). "
    "Take the gross returns cases from the model / PPM, recompute ADCG's net MOIC and IRR on these terms, and use them in "
    "the key facts, Deal Overview, §8 Returns, Pros & Cons and the Recommendation (quote the PPM-basis net once for "
    "reference). Flag where the Excel model and the PPM differ. Re-score the criteria that rest on returns, fees and "
    "alignment so the final score reflects the higher net returns."
)


def forward(apps, schema_editor):
    Deal = apps.get_model('deals', 'Deal')
    Job = apps.get_model('deals', 'AnalysisJob')
    Comment = apps.get_model('deals', 'MemoComment')
    Version = apps.get_model('deals', 'MemoVersion')
    User = apps.get_model('users', 'User')
    deal = Deal.objects.exclude(memo_html='').filter(name__icontains='smart managed').order_by('-updated_at').first()
    if not deal or Job.objects.filter(deal=deal, status__in=['queued', 'running']).exclude(mode__in=['qa', 'bench']).exists():
        return
    user = User.objects.filter(username='sachin').first()
    last = Job.objects.filter(deal=deal, status='done').exclude(mode__in=['qa', 'bench']).order_by('-created_at').first()
    Comment.objects.create(deal=deal, memo=Version.objects.filter(deal=deal).order_by('-created_at').first(), author=user,
                           stance='change', text=COMMENT, section='Returns & fees', via='typed', status='open')
    Job.objects.create(deal=deal, model=(last.model if last else 'claude-sonnet-5-5'), digest_model=(last.digest_model if last else ''),
                       mode='revise', status='queued', created_by=user, result={'with_materials': True, 'returns_refresh': True},
                       instructions="Deal lead: recompute net returns on ADCG's negotiated fee terms; model vs PPM; re-score")
    deal.status = 'queued'
    deal.save(update_fields=['status'])


class Migration(migrations.Migration):
    dependencies = [('deals', '0031_deal_returns'), ('users', '0003_username_login')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
