from django.apps import AppConfig


class GrowthConfig(AppConfig):
    name = 'growth'

    def ready(self):
        from . import cohort_tracking  # noqa: F401
