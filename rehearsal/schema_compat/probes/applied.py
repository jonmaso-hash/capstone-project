"""The applied migration rows as [app, name] pairs."""
from _boot import emit
from django.db.migrations.recorder import MigrationRecorder

emit(sorted([r.app, r.name] for r in MigrationRecorder.Migration.objects.all()))
