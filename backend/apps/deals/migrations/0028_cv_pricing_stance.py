"""Deal lead (01-Dec-26): in a CV the lead secondaries investor sets / validates the price — the GP on both sides is
inherent and not a scoring issue. Rewrites the 'price-setting conflict' guidance and weighting rules (ADCG CV and ADCG
Buyout, main and personal copies) as a new framework version."""
from django.db import migrations

NOTE = 'CV pricing stance: the lead secondaries investor sets / validates the price; GP on both sides not penalised (deal lead).'
GUIDE = [('price-setting conflict', 'lead secondaries investor who set / validated the price'),
         ('the price is sponsor-set and the mark is the crux', 'the price is set / validated by the lead secondaries investor; '
          'the thesis is backing a STAR asset'),
         ('mark credibility', 'lead investor quality')]


def _guidance(g: str) -> str:
    for a, b in GUIDE:
        g = g.replace(a, b).replace(a.capitalize(), b[0].upper() + b[1:])
    return g


def forward(apps, schema_editor):
    from apps.deals.framework.defaults import cv_pricing_stance
    Framework = apps.get_model('deals', 'Framework')
    Version = apps.get_model('deals', 'FrameworkVersion')
    Personal = apps.get_model('deals', 'PersonalFramework')
    for fw in Framework.objects.filter(key__in=['cv', 'buyout']):
        cfg, guide = cv_pricing_stance(fw.config), _guidance(fw.guidance or '')
        if cfg == fw.config and guide == (fw.guidance or ''):
            continue
        fw.config, fw.guidance = cfg, guide
        fw.version += 1
        fw.save()
        Version.objects.create(framework=fw, version=fw.version, name=fw.name, description=fw.description,
                               config=fw.config, guidance=fw.guidance, note=NOTE)
    for p in Personal.objects.filter(key__in=['cv', 'buyout']):
        cfg, guide = cv_pricing_stance(p.config), _guidance(p.guidance or '')
        if cfg != p.config or guide != (p.guidance or ''):
            p.config, p.guidance = cfg, guide
            p.save()


class Migration(migrations.Migration):
    dependencies = [('deals', '0027_job_result')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
