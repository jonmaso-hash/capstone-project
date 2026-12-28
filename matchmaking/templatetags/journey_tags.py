from django import template

from matchmaking.journey_actions import journey_progress

register = template.Library()


@register.simple_tag(takes_context=True)
def current_journey(context):
    request = context['request']
    from accounts.redirects import safe_destination

    progress = journey_progress(request.user, request.session.get('pending_profile_role'))
    action = progress['next_best_action']
    if action:
        action['action_url'] = safe_destination(action['action_url'], request)
    return progress
