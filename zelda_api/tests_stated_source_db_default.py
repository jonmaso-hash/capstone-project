"""IntelligenceInsight.stated_source keeps a database default (migration 0050).

0048 added the column NOT NULL with a Python default only, and Django drops a field's default from the database
right after ADD COLUMN. The release before 0048 does not know the column, so its insight inserts omit it; without a
database default they fail. 0050 gives the column DEFAULT '' so those inserts succeed (rollback and the window between
0048 and 0050)."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase

from .vector_models import DocumentSource, IntelligenceInsight


class StatedSourceDatabaseDefaultTests(TestCase):
    def test_field_has_python_and_database_default(self):
        field = IntelligenceInsight._meta.get_field('stated_source')
        self.assertEqual(field.default, '')
        self.assertEqual(field.db_default, '')
        self.assertFalse(field.null)

    def test_migration_0050_sets_the_database_default_after_0048_and_0049(self):
        loader = MigrationLoader(None, ignore_no_migrations=True)
        migration = loader.get_migration('zelda_api', '0050_insight_stated_source_db_default')
        self.assertEqual(migration.dependencies, [('zelda_api', '0049_ic_memo_worker_readiness')])
        (op,) = migration.operations
        self.assertEqual((type(op).__name__, op.model_name, op.name), ('AlterField', 'intelligenceinsight', 'stated_source'))
        self.assertEqual(op.field.db_default, '')
        for name in ('0047_document_extraction_coverage', '0048_insight_stated_source', '0049_ic_memo_worker_readiness'):
            self.assertIsNotNone(loader.get_migration('zelda_api', name))

    def test_an_insert_that_omits_the_column_gets_the_empty_string(self):
        # What code written before 0048 sends: every column it knows, none named stated_source.
        user = get_user_model().objects.create_user(username='dbdefault', password='x')
        doc = DocumentSource.objects.create(filename='d.pdf', source_entity='Co', uploaded_by=user)
        insight = IntelligenceInsight.objects.create(document=doc, category='Revenue', insight_text='r',
                                                     confidence_score=0.9, stated_source='kept')
        table = connection.ops.quote_name(IntelligenceInsight._meta.db_table)
        columns = [f.column for f in IntelligenceInsight._meta.concrete_fields
                   if f.column not in ('id', 'stated_source')]
        quoted = ', '.join(connection.ops.quote_name(c) for c in columns)
        with connection.cursor() as cursor:
            cursor.execute(f'INSERT INTO {table} ({quoted}) SELECT {quoted} FROM {table} WHERE id = %s', [insight.pk])
        copy = IntelligenceInsight.objects.exclude(pk=insight.pk).get(document=doc)
        self.assertEqual(copy.stated_source, '')
        self.assertEqual(copy.insight_text, 'r')

    def test_orm_create_still_writes_the_python_default(self):
        user = get_user_model().objects.create_user(username='pydefault', password='x')
        doc = DocumentSource.objects.create(filename='d.pdf', source_entity='Co', uploaded_by=user)
        insight = IntelligenceInsight.objects.create(document=doc, category='Team', insight_text='t', confidence_score=0.5)
        insight.refresh_from_db()
        self.assertEqual(insight.stated_source, '')
