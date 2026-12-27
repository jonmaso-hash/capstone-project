from django import template

from jobs.models import JobListing
from matchmaking.models import Application, SellerApplication

register = template.Library()


@register.simple_tag
def show_bulletin(user):
    acquisition_role = (
        not getattr(user, 'match_founder_profile', None)
        and not getattr(user, 'match_investor_profile', None)
        and (getattr(user, 'match_seller_profile', None) or getattr(user, 'match_buyer_profile', None))
    )
    model = SellerApplication if acquisition_role else Application
    return model.objects.discoverable().exclude(review_status='DENIED').exists()


@register.simple_tag
def show_jobs():
    return JobListing.objects.open().exists()
