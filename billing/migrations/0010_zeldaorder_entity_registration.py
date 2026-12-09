from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('billing', '0009_zelda_release_opt_in')]

    operations = [
        migrations.AddField(
            model_name='zeldaorder',
            name='entity_registration',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
