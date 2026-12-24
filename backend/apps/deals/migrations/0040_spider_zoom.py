"""Deal lead (25-Dec-26): the spider looked like a regular polygon on every deal (section scores cluster around 6–8 on a
0–10 radius). Re-draws the chart in every latest memo on the zoomed scale with the pipeline-median ring (in place — the
text and scores don't change, so no new version)."""
from statistics import median
from django.db import migrations


def forward(apps, schema_editor):
    from apps.deals import spider as SP
    Deal = apps.get_model('deals', 'Deal')
    by_track: dict = {}
    for d in Deal.objects.only('id', 'track_resolved', 'summary'):
        by_track.setdefault(d.track_resolved, []).append(d)
    for track, deals in by_track.items():
        for d in deals:
            d = Deal.objects.get(pk=d.pk)
            ax = (d.scorecard or {}).get('spider') or SP.axes(d.scorecard or {}, d.summary or {})
            if len(ax) < 3:
                continue
            vals: dict = {}
            n = 0
            for o in deals:
                if o.pk == d.pk:
                    continue
                secs = (o.summary or {}).get('sections') or {}
                got = [vals.setdefault(k, []).append(float(v)) for k, v in secs.items() if isinstance(v, (int, float))]
                n += bool(got)
            peer = {k: round(median(v), 2) for k, v in vals.items() if len(v) >= 3}
            ax = SP.scale(ax, peer, n)
            sc = dict(d.scorecard or {})
            sc['spider'] = ax
            d.scorecard = sc
            fields = ['scorecard']
            if d.memo_html and '<!--spider-->' in d.memo_html:
                d.memo_html = SP.insert(d.memo_html, ax)
                fields.append('memo_html')
                mv = d.memos.order_by('-created_at').first() if hasattr(d, 'memos') else None
                if mv and '<!--spider-->' in (mv.html or ''):
                    mv.html = SP.insert(mv.html, ax)
                    mv.save(update_fields=['html'])
            d.save(update_fields=fields)


class Migration(migrations.Migration):
    dependencies = [('deals', '0039_part3_heading')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
