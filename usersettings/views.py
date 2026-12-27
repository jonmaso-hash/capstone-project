import json
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts import deletion
from accounts.forms import ApplicationForm, BuyerForm, InvestorForm, SellerForm, validate_public_username
from accounts.redirects import pop_destination
from growth.services import consume_referral_if_pending
from matchmaking.models import (
    Application, SellerApplication, ProfileVideo,
    NEW_PROFILE_FIELD_VISIBILITY, PROFILE_FIELD_VISIBILITY_CHOICES,
    PROFILE_FIELD_VISIBILITY_LEVELS, SELLER_FIELD_VISIBILITY,
    SELLER_FIELD_VISIBILITY_CHOICES, profile_field_level,
)
from .forms import ProfilePictureForm
from .models import UserSettings


def _onboarding_complete_url(request):
    """
    Where a just-created role profile goes next.

    Always the thank-you page — it is a real onboarding milestone (celebration
    plus a concrete next step read from actual data), so a visitor who arrived
    from a deep link should not silently skip it. Instead the destination they
    were originally heading to rides along as `?next=`, and thank_you_view
    offers it as the primary CTA.

    Popped from the session here, beside consume_referral_if_pending, because
    this is the end of the signup lifecycle that stashed it. Handing it on in
    the URL rather than leaving it in the session means the thank-you page
    survives a refresh with its CTA intact, and re-validates the destination at
    the point of use.
    """
    url = reverse("pages:thank_you")
    destination = pop_destination(request)
    if destination:
        url = f"{url}?next={quote(destination)}"
    return url


def _get_role_profile(user):
    """
    Returns (profile, role_label) for whichever of the four marketplace
    roles this user has — Archive/Delete is generic across all of them
    since Application/InvestorApplication/SellerApplication/BuyerApplication
    all share the same is_archived/archive()/unarchive() shape.
    """
    for attr, label in (
        ('match_founder_profile', 'founder profile'),
        ('match_investor_profile', 'investor mandate'),
        ('match_seller_profile', 'business listing'),
        ('match_buyer_profile', 'acquisition mandate'),
    ):
        profile = getattr(user, attr, None)
        if profile:
            return profile, label
    return None, None


@login_required
@require_POST
def archive_profile(request):
    profile, label = _get_role_profile(request.user)
    if not profile:
        messages.error(request, "No profile found to archive.")
        return redirect('usersettings:home')
    profile.archive()
    messages.success(request, f"Your {label} is archived — hidden from discovery, but every document and report stays intact. Reactivate anytime.")
    return redirect('usersettings:home')


@login_required
@require_POST
def unarchive_profile(request):
    profile, label = _get_role_profile(request.user)
    if not profile:
        messages.error(request, "No profile found to reactivate.")
        return redirect('usersettings:home')
    profile.unarchive()
    messages.success(request, f"Your {label} is active again and visible in discovery.")
    return redirect('usersettings:home')


@login_required
def delete_profile_confirm(request):
    profile, label = _get_role_profile(request.user)
    if not profile:
        messages.error(request, "No profile found to delete.")
        return redirect('usersettings:home')

    if request.method == "POST":
        # Same Stripe cancellation path as deleting the whole account
        # (accounts/deletion.py): the profile's subscription is cancelled
        # before anything is deleted, and nothing is deleted if that fails.
        try:
            deletion.delete_role_profile(request.user, profile)
        except deletion.DeletionBlocked as blocked:
            messages.error(request, blocked.message)
            return redirect('usersettings:home')
        messages.success(request, "Your profile has been permanently deleted.")
        return redirect('accounts:choose_role')

    return render(request, 'usersettings/delete_profile_confirm.html', {
        'role_label': label,
        'company_name': getattr(profile, 'company_name', None),
    })


@login_required
def delete_account(request):
    """
    Self-serve account deletion through accounts/deletion.py. Only a POST
    deletes: the typed username must match, and an account with a password
    must re-enter it. A social-login account has no password to re-enter, so
    its username alone confirms. On success the session ends and the visitor
    goes home; a blocked deletion keeps them signed in and says why.
    """
    user = request.user
    needs_password = user.has_usable_password()

    if request.method == "POST":
        if request.POST.get('confirm_username', '').strip() != user.username:
            messages.error(request, "The username you typed doesn't match yours. Nothing was deleted.")
        elif needs_password and not user.check_password(request.POST.get('password', '')):
            messages.error(request, "That password isn't correct. Nothing was deleted.")
        else:
            try:
                deletion.delete_account(user)
            except deletion.DeletionBlocked as blocked:
                messages.error(request, blocked.message)
            else:
                logout(request)
                messages.success(request, "Your account has been deleted.")
                return redirect('pages:home')
        return redirect('usersettings:delete_account')

    role_profile, role_label = _get_role_profile(user)
    return render(request, 'usersettings/delete_account_confirm.html', {
        'needs_password': needs_password,
        'open_subscriptions': deletion.open_subscriptions(user),
        'role_profile': role_profile,
        'role_label': role_label,
    })


@login_required
def settings_home(request):
    """
    Central settings page: relocated Privacy/DM toggles plus the new
    invitation/follow/blog/profile-visibility toggles.
    """
    user_settings = UserSettings.for_user(request.user)

    application = getattr(request.user, "match_founder_profile", None)
    investor_application = getattr(request.user, "match_investor_profile", None)

    # The same authority the profile page uses. Computed independently here
    # before, and both copies read only founder/investor -- so the toggle and
    # the profile page could disagree about the same user's consent.
    from matchmaking.models import direct_messages_open
    dm_enabled = direct_messages_open(request.user)

    is_private = bool(
        (application and application.is_private) or
        (investor_application and investor_application.is_private)
    )

    # Pitch Videos section — settings live on whichever profile(s) the user
    # has (same "field lives on the role model" pattern as allow_direct_messages
    # above), not on UserSettings, since they're specific to a founder/seller
    # listing rather than an account-wide preference.
    seller_application = getattr(request.user, "match_seller_profile", None)
    pitch_video_profile = application or seller_application
    pitch_video_role = 'founder' if application else ('seller' if seller_application else None)

    elevator_pitch = None
    if pitch_video_profile:
        elevator_pitch = ProfileVideo.objects.filter(
            kind=ProfileVideo.KIND_ELEVATOR_PITCH,
            **{pitch_video_role: pitch_video_profile},
        ).first()

    role_profile, role_label = _get_role_profile(request.user)

    return render(request, "usersettings/settings.html", {
        "user_settings": user_settings,
        "dm_enabled": dm_enabled,
        "is_private": is_private,
        "pitch_video_profile": pitch_video_profile,
        "pitch_video_role": pitch_video_role,
        "elevator_pitch": elevator_pitch,
        "role_profile": role_profile,
        "role_label": role_label,
    })


@login_required
@require_POST
def update_username(request):
    new_username = (request.POST.get('username') or '').strip()
    User = get_user_model()

    if not new_username:
        messages.error(request, "Username can't be blank.")
        return redirect('usersettings:home')

    if new_username == request.user.username:
        return redirect('usersettings:home')

    try:
        validate_public_username(new_username)
        UnicodeUsernameValidator()(new_username)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect('usersettings:home')

    if len(new_username) > User._meta.get_field('username').max_length:
        messages.error(request, "Use 150 characters or fewer for your username.")
        return redirect('usersettings:home')

    if User.objects.filter(username__iexact=new_username).exclude(pk=request.user.pk).exists():
        messages.error(request, f'"{new_username}" is already taken. Please choose another.')
        return redirect('usersettings:home')

    old_username = request.user.username
    request.user.username = new_username
    try:
        with transaction.atomic():
            request.user.save(update_fields=['username'])
    except IntegrityError:
        request.user.username = old_username
        messages.error(request, "That username is already taken. Please choose another.")
        return redirect('usersettings:home')
    messages.success(request, f'Your username is now "{new_username}" — your profile link has changed accordingly.')
    return redirect('usersettings:home')


@login_required
@require_POST
def update_profile_picture(request):
    picture = request.FILES.get('profile_picture')
    if not picture:
        messages.error(request, "Please choose an image to upload.")
        return redirect('usersettings:home')

    form = ProfilePictureForm(files=request.FILES)
    if not form.is_valid():
        messages.error(request, form.errors['profile_picture'][0])
        return redirect('usersettings:home')

    user_settings = UserSettings.for_user(request.user)
    user_settings.profile_picture = form.cleaned_data['profile_picture']
    user_settings.save(update_fields=['profile_picture', 'updated_at'])
    messages.success(request, "Profile picture updated.")
    return redirect('usersettings:home')


@login_required
@require_POST
def toggle_setting(request):
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"status": "error", "message": "Invalid request body."}, status=400)

    field = payload.get("field")
    value = payload.get("value")

    if field not in UserSettings.TOGGLE_FIELDS:
        return JsonResponse({"status": "error", "message": "Unknown setting."}, status=400)

    user_settings = UserSettings.for_user(request.user)
    setattr(user_settings, field, bool(value))
    user_settings.save(update_fields=[field, "updated_at"])

    return JsonResponse({"status": "success", "field": field, "value": bool(value)})


def _apply_visibility_selections(profile, post, policy_defaults):
    """
    Merge the editor's visibility__<field> selections into profile.field_visibility.

    Only known field/level pairs are accepted; anything else is dropped rather
    than stored, so a hand-crafted POST cannot reach the model validator and
    turn the page into a 500. Merged rather than replaced so a field absent
    from the form keeps whatever the owner already chose.

    This only ever writes field_visibility. Access to anything with its own
    gate -- a CIM, a data room, a deal workspace, whether a profile is private
    -- is decided elsewhere and is not reachable from here.
    """
    submitted = {
        name: post.get(f'visibility__{name}')
        for name in policy_defaults
        if post.get(f'visibility__{name}') in PROFILE_FIELD_VISIBILITY_LEVELS
    }
    if submitted:
        merged = dict(profile.field_visibility or {})
        merged.update(submitted)
        profile.field_visibility = merged


@login_required
def edit_founder_profile(request):
    """
    Canonical founder profile editor. Match-vector fields (description,
    sector, stage, extra_info, reason_for_capital, geography) lock for
    30 days after they're last changed — display fields stay editable.
    """
    application = getattr(request.user, "match_founder_profile", None)
    is_new_submission = application is None
    is_locked = bool(application and application.vector_fields_locked)

    if request.method == "POST":
        form = ApplicationForm(request.POST, request.FILES, instance=application, lock_vector_fields=is_locked)
        if form.is_valid():
            app = form.save(commit=False)
            app.user = request.user

            vector_changed = any(f in form.changed_data for f in Application.VECTOR_FIELDS)
            if vector_changed:
                app.vector_fields_updated_at = timezone.now()

            if 'pitch_deck' in form.changed_data:
                app.pitch_deck_uploaded_at = timezone.now()

            _apply_visibility_selections(app, request.POST, NEW_PROFILE_FIELD_VISIBILITY)

            app.save()

            cache.delete(f"startup_data_{app.id}")

            if is_new_submission:
                consume_referral_if_pending(request, app)
                return redirect(_onboarding_complete_url(request))

            messages.success(request, "Founder profile updated.")
            return redirect("accounts:profile", username=request.user.username)
    else:
        form = ApplicationForm(instance=application, lock_vector_fields=is_locked)

    # One row per controllable field, carrying the level in force now -- the
    # founder's own choice where they made one, the declared default where they
    # have not. Built here rather than in the template so the page shows the
    # same answer the authority would give.
    visibility_rows = [
        {
            'name': name,
            'label': name.replace('_', ' ').title(),
            'level': profile_field_level(application, name) if application else default,
            'default': default,
        }
        for name, default in NEW_PROFILE_FIELD_VISIBILITY.items()
    ]

    return render(request, "usersettings/edit_founder_profile.html", {
        "form": form,
        "application": application,
        "is_locked": is_locked,
        "unlock_at": application.vector_fields_unlock_at if application else None,
        "visibility_rows": visibility_rows,
        "visibility_choices": PROFILE_FIELD_VISIBILITY_CHOICES,
    })


@login_required
def edit_investor_profile(request):
    if hasattr(request.user, "match_founder_profile"):
        messages.warning(request, "Founders cannot submit investor profiles.")
        return redirect("accounts:profile", username=request.user.username)

    investor_profile = getattr(request.user, "match_investor_profile", None)
    is_new_submission = investor_profile is None

    if request.method == "POST":
        form = InvestorForm(request.POST, instance=investor_profile)
        if form.is_valid():
            app = form.save(commit=False)
            app.user = request.user
            app.save()

            if is_new_submission:
                consume_referral_if_pending(request, app)
                return redirect(_onboarding_complete_url(request))

            messages.success(request, "Investment mandate updated successfully.")
            return redirect("accounts:profile", username=request.user.username)
    else:
        form = InvestorForm(instance=investor_profile)

    return render(request, "usersettings/edit_investor_profile.html", {"form": form})


@login_required
def edit_seller_profile(request):
    """
    Canonical seller (business-for-sale) profile editor. Match-vector fields
    (description, industry, geography, reason_for_sale, extra_info) lock for
    30 days after they're last changed — deal economics stay editable, same
    pattern as edit_founder_profile.
    """
    seller_profile = getattr(request.user, "match_seller_profile", None)
    is_new_submission = seller_profile is None
    is_locked = bool(seller_profile and seller_profile.vector_fields_locked)

    if request.method == "POST":
        form = SellerForm(request.POST, request.FILES, instance=seller_profile, lock_vector_fields=is_locked)
        if form.is_valid():
            app = form.save(commit=False)
            app.user = request.user

            vector_changed = any(f in form.changed_data for f in SellerApplication.VECTOR_FIELDS)
            if vector_changed:
                app.vector_fields_updated_at = timezone.now()

            _apply_visibility_selections(app, request.POST, SELLER_FIELD_VISIBILITY)

            app.save()

            if is_new_submission:
                consume_referral_if_pending(request, app)
                return redirect(_onboarding_complete_url(request))

            messages.success(request, "Business listing updated.")
            return redirect("accounts:profile", username=request.user.username)
    else:
        form = SellerForm(instance=seller_profile, lock_vector_fields=is_locked)

    # As on the founder page: the level in force now, from the authority. The
    # label is the form's own, so each select reads like the input it governs.
    visibility_rows = [
        {
            'name': name,
            'label': form.fields[name].label,
            'level': profile_field_level(seller_profile, name) if seller_profile else default,
            'default': default,
        }
        for name, default in SELLER_FIELD_VISIBILITY.items()
    ]

    return render(request, "usersettings/edit_seller_profile.html", {
        "form": form,
        "seller_profile": seller_profile,
        "is_locked": is_locked,
        "unlock_at": seller_profile.vector_fields_unlock_at if seller_profile else None,
        "visibility_rows": visibility_rows,
        "visibility_choices": SELLER_FIELD_VISIBILITY_CHOICES,
    })


@login_required
def edit_buyer_profile(request):
    buyer_profile = getattr(request.user, "match_buyer_profile", None)
    is_new_submission = buyer_profile is None

    if request.method == "POST":
        form = BuyerForm(request.POST, instance=buyer_profile)
        if form.is_valid():
            app = form.save(commit=False)
            app.user = request.user
            app.save()

            if is_new_submission:
                consume_referral_if_pending(request, app)
                return redirect(_onboarding_complete_url(request))

            messages.success(request, "Acquisition mandate updated successfully.")
            return redirect("accounts:profile", username=request.user.username)
    else:
        form = BuyerForm(instance=buyer_profile)

    return render(request, "usersettings/edit_buyer_profile.html", {"form": form})
