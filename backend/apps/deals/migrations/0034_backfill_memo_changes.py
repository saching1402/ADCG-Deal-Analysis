"""Backfill 'what changed' for memo versions that existed before the feature (no model call: numbers + sections only)."""
from django.db import migrations


def forward(apps, schema_editor):
    from apps.deals.changes import fallback_headline, section_diff
    Version = apps.get_model('deals', 'MemoVersion')
    Comment = apps.get_model('deals', 'MemoComment')
    Deal = apps.get_model('deals', 'Deal')
    for deal in Deal.objects.exclude(memo_html='').only('id'):
        prev, n = None, 0
        for v in Version.objects.filter(deal=deal).order_by('created_at'):
            n += 1
            if v.changes:
                prev = v
                continue
            try:
                coms = [{'id': c.pk, 'text': c.text[:600], 'quote': (c.quote or '')[:200], 'section': c.section, 'by': ''}
                        for c in Comment.objects.filter(applied_in=v)]
                mode = getattr(v.job, 'mode', '') if v.job_id else ''
                trig = {'mode': mode or 'full', 'comments': coms, 'files': list((getattr(v.job, 'result', None) or {}).get('files') or []) if v.job_id else [], 'instructions': ''}
                ch = {'first': prev is None, 'trigger': trig}
                if prev is not None:
                    num = {'section_scores': [], 'facts': []}
                    if prev.adcg_score is not None and v.adcg_score is not None:
                        num['score'] = {'before': prev.adcg_score, 'after': v.adcg_score, 'delta': round(v.adcg_score - prev.adcg_score, 2),
                                        'band_before': prev.band, 'band_after': v.band}
                    secs = section_diff(prev.html, v.html)
                    ch.update(prev_version=n - 1, prev_id=prev.pk, **num, sections=[{k: s[k] for k in ('section', 'kind', 'pct')} for s in secs],
                              headline=fallback_headline(num, trig), themes=[])
                v.changes = ch
                v.save(update_fields=['changes'])
            except Exception:
                pass
            prev = v


class Migration(migrations.Migration):
    dependencies = [('deals', '0033_memo_changes')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
