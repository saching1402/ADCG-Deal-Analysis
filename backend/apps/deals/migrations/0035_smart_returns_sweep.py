"""Deal lead (23-Dec-26, 2nd pass): SMART Managed Solutions — the headline and commentary moved to ADCG's net returns but
the sponsor sensitivity table and other sections still carried the PPM's net figures. Queues ONE revise run that restates
the sensitivities (implied gross from the PPM's fee stack → ADCG net) and sweeps every returns-bearing section."""
from django.db import migrations

COMMENT = (
    "Deal lead (23-Dec-26) — bring EVERY section onto ADCG's net returns (1.5% management fee, 20% carry on total profit "
    "over an 8% post-fee hurdle): the sponsor sensitivity table (lower organic growth, no margin expansion, no add-ons, "
    "exit at 11.0x / 10.0x) must show the ADCG net column — restate it from the PPM's fee stack rather than saying it "
    "cannot be quantified — and the valuation, returns, pros & cons, key risks, recommendation and scoring rationales must "
    "all use ADCG's figures (PPM-basis figures quoted once for reference). If ADCG's terms net lower than the PPM in any case, "
    "say so plainly. Re-score where returns move."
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
                           stance='change', text=COMMENT, section='Returns throughout the memo', via='typed', status='open')
    Job.objects.create(deal=deal, model=(last.model if last else 'claude-sonnet-5-5'), digest_model=(last.digest_model if last else ''),
                       mode='revise', status='queued', created_by=user, result={'with_materials': True, 'returns_refresh': True},
                       instructions="Deal lead: ADCG net returns in every section incl. the sensitivity table; re-score")
    deal.status = 'queued'
    deal.save(update_fields=['status'])


class Migration(migrations.Migration):
    dependencies = [('deals', '0034_backfill_memo_changes'), ('users', '0003_username_login')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
