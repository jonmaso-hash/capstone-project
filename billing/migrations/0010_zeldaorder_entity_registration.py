from django.db import migrations, models


class Migration(migrations.Migration):
    # After zelda_api 0050 so the release's 0047-0050 stay first in the plan.
    dependencies = [('billing', '0009_zelda_release_opt_in'), ('zelda_api', '0050_insight_stated_source_db_default')]

    operations = [
        migrations.AddField(
            model_name='zeldaorder',
            name='entity_registration',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
