from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('zelda_api', '0047_document_extraction_coverage'),
    ]

    operations = [
        migrations.AddField(
            model_name='intelligenceinsight',
            name='stated_source',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
    ]
