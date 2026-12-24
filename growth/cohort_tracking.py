import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db import transaction
from django.db.models import Max
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .models import LaunchCohort, LaunchEvent, LaunchMember

logger = logging.getLogger(__name__)


def enroll(cohort_id):
    """Serialize enrollment across web workers; never reuse a deleted user's slot."""
    with transaction.atomic():
        cohort = LaunchCohort.objects.select_for_update().get(pk=cohort_id)
        if not cohort.enabled or cohort.starts_at > timezone.now():
            return 0
        last = cohort.members.aggregate(last=Max('position'))['last'] or 0
        if last >= 100:
            return 0
        candidates = get_user_model().objects.filter(
            date_joined__gte=cohort.starts_at, is_staff=False, is_superuser=False,
        ).exclude(pk__in=cohort.excluded_users.values('pk')).exclude(
            pk__in=cohort.members.exclude(user=None).values('user_id'))
        # Internal/demo marketplace profiles must never fill launch slots.
        for relation in ('match_founder_profile', 'match_investor_profile', 'match_seller_profile', 'match_buyer_profile'):
            candidates = candidates.exclude(**{f'{relation}__is_internal_profile': True})
        candidates = list(candidates.order_by('date_joined', 'pk')[:100 - last])
        LaunchMember.objects.bulk_create([
            LaunchMember(cohort=cohort, user=user, joined_at=user.date_joined, position=last + i + 1)
            for i, user in enumerate(candidates)
        ])
        return len(candidates)


def safely_enroll():
    try:
        for cohort_id in LaunchCohort.objects.filter(enabled=True).values_list('pk', flat=True):
            enroll(cohort_id)
    except Exception:
        # Analytics must never prevent account creation. The admin backfill
        # action recovers enrollment in date_joined, pk order after an outage.
        logger.warning('Launch cohort enrollment unavailable')


@receiver(post_save, sender=get_user_model(), dispatch_uid='launch_cohort_signup')
def signup(sender, instance, created, raw=False, **kwargs):
    if created and not raw and not instance.is_staff:
        transaction.on_commit(safely_enroll)


def record(user_id, kind, key, *, source='server', occurred_at=None, **properties):
    from ops.impersonation import is_impersonating
    if is_impersonating():
        return
    try:
        for member in LaunchMember.objects.filter(user_id=user_id, cohort__enabled=True):
            LaunchEvent.objects.get_or_create(member=member, kind=kind, key=str(key)[:100], defaults={
                'source': source, 'occurred_at': occurred_at or timezone.now(), 'properties': properties,
            })
    except Exception:
        logger.warning('Launch event recording unavailable: %s', kind)


@receiver(user_logged_in, dispatch_uid='launch_cohort_login')
def login(sender, request, user, **kwargs):
    import uuid
    user_id, key, occurred_at = user.pk, uuid.uuid4(), timezone.now()
    transaction.on_commit(lambda: record(user_id, 'login', key, occurred_at=occurred_at))


def observe_profile_completion(sender, instance, raw=False, **kwargs):
    if raw:
        return
    user_id, profile_id = instance.user_id, instance.pk
    role = {'application': 'Founder', 'investorapplication': 'Investor',
            'sellerapplication': 'Seller', 'buyerapplication': 'Buyer'}[sender._meta.model_name]
    vector = 'description_vector' if role in ('Founder', 'Seller') else 'focus_vector'

    def after_commit():
        try:
            # Existing vector signals use QuerySet.update(), so refetch after
            # their write rather than inspecting the stale signal instance.
            profile = sender.objects.filter(pk=profile_id).values(vector).first()
            if profile and profile[vector] is not None:
                record(user_id, 'profile_complete', f'{role}:{profile_id}', role=role)
        except Exception:
            logger.warning('Launch profile completion observation unavailable')
    transaction.on_commit(after_commit)


from matchmaking.models import Application, InvestorApplication, SellerApplication, BuyerApplication

for _profile in (Application, InvestorApplication, SellerApplication, BuyerApplication):
    post_save.connect(observe_profile_completion, sender=_profile, dispatch_uid=f'launch_complete_{_profile._meta.model_name}')
