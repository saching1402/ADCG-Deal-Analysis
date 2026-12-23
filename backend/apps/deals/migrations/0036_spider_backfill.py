"""Spider-chart axes for deals scored before the chart existed (app-only: scores + rationale notes, no model call)."""
from django.db import migrations


def forward(apps, schema_editor):
    from apps.deals.spider import axes
    Deal = apps.get_model('deals', 'Deal')
    for d in Deal.objects.exclude(scorecard={}).only('id', 'scorecard', 'summary'):
        try:
            sc = dict(d.scorecard or {})
            if sc.get('spider'):
                continue
            ax = axes(sc, d.summary or {})
            if len(ax) >= 3:
                sc['spider'] = ax
                d.scorecard = sc
                d.save(update_fields=['scorecard'])
        except Exception:
            pass


class Migration(migrations.Migration):
    dependencies = [('deals', '0035_smart_returns_sweep')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
