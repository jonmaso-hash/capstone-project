# Standalone: run with the tree as the working directory (python path/to/seed_base.py).
import os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()

# Runs with the BASE tree (e0b4389) before the upgrade: accounts that exist before launch.
from django.contrib.auth import get_user_model
from matchmaking.models import Application

User = get_user_model()
for i in range(5):
    User.objects.create_user(f'pre_{i}')
User.objects.create_user('pre_staff', is_staff=True)
User.objects.create_user('pre_super', is_superuser=True)
internal = User.objects.create_user('pre_internal')
# bulk_create avoids profile generation signals; this is a database fixture.
Application.objects.bulk_create([Application(user=internal, is_internal_profile=True)])
print('SEED users', User.objects.count())
