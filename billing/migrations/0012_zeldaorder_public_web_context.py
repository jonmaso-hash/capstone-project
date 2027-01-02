from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('billing', '0011_report_feedback')]

    operations = [
        migrations.AddField(
            model_name='zeldaorder',
            name='public_web_context',
            field=models.JSONField(blank=True, default=dict, db_default=models.Value({}, output_field=models.JSONField())),
        ),
    ]
