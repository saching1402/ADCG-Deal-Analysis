"""Deal lead (01-Dec-26): revise the Walter CV memo under the new CV pricing stance and re-check the debt / leverage
figures by date and basis. Queues ONE revise run (cheap path) with the deal lead's comment; no-op if the deal isn't there
or a run is already queued / running."""
from django.db import migrations
from django.db.models import Q

COMMENT = (
    "Deal lead (01-Dec-26) — two changes to this memo:\n"
    "1) CV pricing: in a CV the GP is on both sides by design; the incoming lead secondaries investor sets / validates the "
    "price (with the fairness opinion and LPAC). Remove every mention that frames the GP as buyer and seller, the sponsor "
    "marking its own asset, a sponsor-set price or a price-setting conflict — as a con, a risk, a theme of the "
    "recommendation or a reason for a lower score. Keep one neutral line on who set / validated the price and the price vs "
    "NAV. Our CV thesis is backing the sponsor's STAR assets, so the tone should rest on the asset's quality, the lead "
    "investor and the terms. Re-score any criterion that was marked down for this.\n"
    "2) Debt / leverage figures: where documents show different debt, net debt or leverage, check the date and basis of "
    "each (Oct vs Nov accounts, signing vs closing, pro forma for the transaction / add-ons, adjusted vs reported EBITDA, "
    "gross vs net, holdco / PIK / RCF included) before calling it a discrepancy. Show a short reconciliation with dates, "
    "use the at-close figures for the transaction, and phrase anything still unexplained as a point to confirm with the "
    "sponsor — no blunt 'figures don't tie' language."
)


def forward(apps, schema_editor):
    Deal = apps.get_model('deals', 'Deal')
    Job = apps.get_model('deals', 'AnalysisJob')
    Comment = apps.get_model('deals', 'MemoComment')
    Version = apps.get_model('deals', 'MemoVersion')
    User = apps.get_model('users', 'User')
    withmemo = Deal.objects.exclude(memo_html='')
    deal = (withmemo.filter(name__icontains='walter').order_by('-updated_at').first()
            or withmemo.filter(Q(track_resolved='cv') | Q(track='cv'), name__icontains='water').order_by('-updated_at').first())
    if not deal or Job.objects.filter(deal=deal, status__in=['queued', 'running']).exists():
        return
    user = User.objects.filter(username='sachin').first()
    last = Job.objects.filter(deal=deal, status='done').order_by('-created_at').first()
    Comment.objects.create(deal=deal, memo=Version.objects.filter(deal=deal).order_by('-created_at').first(), author=user,
                           stance='change', text=COMMENT, section='Whole memo', via='typed', status='open')
    Job.objects.create(deal=deal, model=(last.model if last else 'claude-sonnet-5-5'), digest_model=(last.digest_model if last else ''),
                       mode='revise', status='queued', created_by=user, result={'with_materials': True},
                       instructions='Deal lead: CV pricing stance + debt / leverage reconciliation by date and basis')
    deal.status = 'queued'
    deal.save(update_fields=['status'])


class Migration(migrations.Migration):
    dependencies = [('deals', '0028_cv_pricing_stance'), ('users', '0003_username_login')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
