"""Launch cohort identity and first-party, bounded behavioral telemetry."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class LaunchCohort(models.Model):
    name = models.CharField(max_length=100, default='First 100 launch users')
    starts_at = models.DateTimeField(help_text='Only accounts created at or after this launch timestamp qualify.')
    enabled = models.BooleanField(default=False)
    excluded_users = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name='+',
        help_text='Designate QA and test accounts before launch. Staff and internal profiles are excluded automatically.')

    def clean(self):
        if self.pk and self.members.exists():
            previous = type(self).objects.get(pk=self.pk)
            if previous.starts_at != self.starts_at:
                raise ValidationError('The launch timestamp is fixed once enrollment begins.')

    def __str__(self):
        return self.name


class LaunchMember(models.Model):
    cohort = models.ForeignKey(LaunchCohort, on_delete=models.PROTECT, related_name='members')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='launch_memberships')
    position = models.PositiveSmallIntegerField()
    joined_at = models.DateTimeField()
    enrolled_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['cohort', 'position'], name='launch_unique_position'),
            models.UniqueConstraint(fields=['cohort', 'user'], name='launch_unique_user'),
            models.CheckConstraint(condition=Q(position__gte=1, position__lte=100), name='launch_position_1_100'),
        ]


class LaunchEvent(models.Model):
    member = models.ForeignKey(LaunchMember, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=40)
    key = models.CharField(max_length=100)
    occurred_at = models.DateTimeField()
    source = models.CharField(max_length=10, choices=[('server', 'Server'), ('browser', 'Browser')])
    properties = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['member', 'kind', 'key'], name='launch_event_once')]
        indexes = [models.Index(fields=['member', 'kind', 'occurred_at'], name='launch_event_lookup')]
