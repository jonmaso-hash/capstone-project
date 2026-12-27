from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from .models import LegacyUsername


class LegacyUsernameBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or '@' not in username or password is None:
            return None

        alias = LegacyUsername.objects.select_related('user').filter(username=username).first()
        if alias is None:
            get_user_model()().set_password(password)
            return None
        if alias.user.check_password(password) and self.user_can_authenticate(alias.user):
            return alias.user
        return None
