from django.db import migrations, models


class Migration(migrations.Migration):
    # After zelda_api 0050 so the release's 0047-0050 stay first in the plan. The database default lets code from
    # before this field (during the rollout, or after a service rollback) keep inserting orders.
    dependencies = [('billing', '0009_zelda_release_opt_in'), ('zelda_api', '0050_insight_stated_source_db_default')]

    operations = [
        migrations.AddField(
            model_name='zeldaorder',
            name='entity_registration',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
