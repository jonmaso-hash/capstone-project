from allauth.account.signals import user_signed_up
from django.dispatch import receiver


@receiver(user_signed_up)
def track_social_signup(sender, request, user, **kwargs):
    # allauth sends user_signed_up only when it creates an account (here: a
    # first social login), never on a returning sign-in. The role is picked
    # afterwards on choose_role, so the row has none. record_signup_completed
    # (shared with the password form) keeps it to one row per account and
    # stamps the visitor's first-touch source.
    from matchmaking.models import record_signup_completed
    from matchmaking.product_analytics import track
    if request is not None:
        record_signup_completed(request, user)
    track('signup_completed', user.pk, f'user:{user.pk}', occurred_at=user.date_joined, method='allauth')
