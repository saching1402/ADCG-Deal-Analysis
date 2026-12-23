"""Deal lead (23-Dec-26, SMART v6): repair the order of every deal's latest memo — one copy of each section, the house
order (I 1…n · II · III + score panel · III.1…n · summary · IV · Appendix), Part III renumbered, the scorecard placeholder
removed, the returns table and spider chart re-placed. App-only (no model call); a new memo version is saved only when
something changed, with the fixes listed in its 'What changed' card."""
from django.db import migrations
from django.utils import timezone


def forward(apps, schema_editor):
    from apps.deals import memo_check as MC, returns as RT, spider as SP
    Deal = apps.get_model('deals', 'Deal')
    Version = apps.get_model('deals', 'MemoVersion')
    for d in Deal.objects.exclude(memo_html=''):
        try:
            doc, found = MC.structural(d.memo_html, d.scorecard or {}, d.summary or {})
            if d.returns:
                doc = RT.insert(doc, d.returns)
            ax = (d.scorecard or {}).get('spider')
            if ax:
                doc = SP.insert(doc, ax)
            if doc == d.memo_html or not found:
                continue
            last = Version.objects.filter(deal=d).order_by('-created_at').first()
            n_prev = Version.objects.filter(deal=d).count()
            snap = dict(getattr(last, 'snapshot', None) or {})
            Version.objects.create(deal=d, html=doc, adcg_score=d.adcg_score, band=d.band, model=getattr(last, 'model', '') or '',
                                   framework_version=getattr(last, 'framework_version', None), snapshot=snap,
                                   changes={'first': False, 'prev_version': n_prev, 'prev_id': getattr(last, 'pk', None),
                                            'headline': 'Memo structure repaired — every section once, in the house order (no content or score change)',
                                            'trigger': {'mode': 'repair', 'comments': [], 'files': [], 'instructions': ''},
                                            'checks': found, 'themes': [], 'section_scores': [], 'facts': [], 'sections': []},
                                   created_at=timezone.now())
            d.memo_html = doc
            d.save(update_fields=['memo_html'])
        except Exception:
            pass


class Migration(migrations.Migration):
    dependencies = [('deals', '0037_smart_fixes_revise')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
