"""Insert one IntelligenceInsight with this image's own ORM, the way its pipeline does
(IntelligenceInsight.objects.create(document=..., insight_type='statement', category=..., insight_text=...,
confidence_score=..., source_attribution=...)). argv: tag. The DocumentSource is made with bulk_create so no
post_save signal queues work."""
import sys

from _boot import emit
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from zelda_api.vector_models import DocumentSource, IntelligenceInsight

tag = sys.argv[1]
res = {'tag': tag, 'knows_stated_source': any(f.name == 'stated_source' for f in IntelligenceInsight._meta.fields)}
with connection.cursor() as c:
    c.execute('select current_user')
    res['db_user'] = c.fetchone()[0]
user, _ = get_user_model().objects.get_or_create(username='compat_probe', defaults={'email': 'compat-probe@example.test'})
DocumentSource.objects.bulk_create([DocumentSource(filename=f'{tag}.pdf', source_entity='Compat Probe Co', uploaded_by=user)])
doc = DocumentSource.objects.filter(filename=f'{tag}.pdf').order_by('-id').first()
try:
    with transaction.atomic():
        insight = IntelligenceInsight.objects.create(
            document=doc, insight_type='statement', category='Revenue', insight_text=f'{tag} insight',
            confidence_score=0.8, source_attribution='Extracted from: compat probe')
    res['ok'] = True
    with connection.cursor() as c:
        c.execute("select 1 from information_schema.columns where table_name = 'zelda_api_intelligenceinsight' "
                  "and column_name = 'stated_source'")
        if c.fetchone():
            c.execute('select stated_source from zelda_api_intelligenceinsight where id = %s', [insight.pk])
            res['stated_source'] = c.fetchone()[0]
        else:
            res['stated_source'] = '<no column>'
except Exception as exc:  # noqa: BLE001
    res['ok'] = False
    res['error'] = type(exc).__name__
    res['cause'] = type(exc.__cause__).__name__ if exc.__cause__ else None
    res['message'] = str(exc).splitlines()[0][:220]
emit(res)
