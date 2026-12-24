def launch_tracking(request):
    if not request.user.is_authenticated:
        return {}
    from ops.impersonation import is_impersonating
    if is_impersonating():
        return {}
    from .models import LaunchMember
    try:
        enabled = LaunchMember.objects.filter(user=request.user, cohort__enabled=True).exists()
    except Exception:
        # A rolling deploy may render pages before migrations have run.
        enabled = False
    return {'launch_tracking_enabled': enabled}
