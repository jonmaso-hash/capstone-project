from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def retire_email_shaped_usernames(apps, schema_editor):
    user_model = apps.get_model(settings.AUTH_USER_MODEL)
    aliases = apps.get_model('accounts', 'LegacyUsername').objects.using(schema_editor.connection.alias)
    users = user_model.objects.using(schema_editor.connection.alias)
    legacy_users = list(users.filter(username__contains='@').values_list('pk', 'username'))
    for user_id, previous_username in legacy_users:
        base = f'member-{user_id}'
        username = base
        suffix = 1
        while users.filter(username__iexact=username).exists():
            suffix += 1
            username = f'{base}-{suffix}'
        aliases.create(user_id=user_id, username=previous_username)
        users.filter(pk=user_id).update(username=username)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0017_personprofile_is_public')]
    operations = [
        migrations.CreateModel(
            name='LegacyUsername',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('username', models.CharField(max_length=150, unique=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.RunPython(retire_email_shaped_usernames),
    ]
