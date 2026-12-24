"""Deal lead (24-Dec-26): Part III must be named like II and IV — '<h2 class="part">III · ADCG … Deal Scoring</h2>' before
III.1. Re-runs the app-only structure repair (0038) on every deal's latest memo; a new version only where it changes."""
import importlib
from django.db import migrations


def forward(apps, schema_editor):
    importlib.import_module('apps.deals.migrations.0038_memo_order_repair').forward(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [('deals', '0038_memo_order_repair')]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
