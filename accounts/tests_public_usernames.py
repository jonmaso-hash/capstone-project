from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from .adapters import PublicUsernameAdapter
from .models import LegacyUsername


class PublicUsernameTests(TestCase):
    def test_signup_and_settings_reject_email_shaped_usernames(self):
        response = self.client.post(reverse('accounts:signup'), {
            'username': 'private@example.test',
            'email': 'private@example.test',
            'password1': 'Example-password-for-tests-2026',
            'password2': 'Example-password-for-tests-2026',
            'role': 'founder',
        })
        self.assertContains(response, 'Choose a public username without an @ sign')
        self.assertFalse(get_user_model().objects.exists())

        user = get_user_model().objects.create_user('public-name')
        self.client.force_login(user)
        response = self.client.post(reverse('usersettings:update_username'),
                                    {'username': 'private@example.test'}, follow=True)
        self.assertContains(response, 'Choose a public username without an @ sign')
        user.refresh_from_db()
        self.assertEqual(user.username, 'public-name')

    def test_provider_suggested_email_is_replaced_with_a_public_handle(self):
        user = get_user_model()(username='private@example.test', email='private@example.test')
        PublicUsernameAdapter().populate_username(None, user)
        self.assertTrue(user.username)
        self.assertNotIn('@', user.username)
        self.assertEqual(user.email, 'private@example.test')

    def test_existing_email_username_gets_private_alias_and_can_still_sign_in(self):
        users = get_user_model().objects
        old_username = 'old-sign-in@example.test'
        private_email = 'private-contact@example.test'
        password = 'Example-password-for-tests-2026'
        user = users.create_user(old_username, private_email, password)
        users.create_user(f'Member-{user.pk}')
        viewer = users.create_user('profile-viewer')

        migration = import_module('accounts.migrations.0018_private_legacy_usernames')
        migration.retire_email_shaped_usernames(apps, SimpleNamespace(connection=connection))

        user.refresh_from_db()
        self.assertEqual(user.username, f'member-{user.pk}-2')
        self.assertEqual(user.email, private_email)
        self.assertTrue(LegacyUsername.objects.filter(user=user, username=old_username).exists())

        self.client.force_login(viewer)
        response = self.client.get(reverse('accounts:profile', args=[user.username]))
        self.assertContains(response, user.username)
        self.assertNotContains(response, private_email)
        self.assertNotContains(response, old_username)
        retired_url = reverse('accounts:profile', args=[old_username])
        self.assertEqual(self.client.get(retired_url).status_code, 404)

        self.client.logout()
        response = self.client.post(reverse('login'), {'username': old_username, 'password': password})
        self.assertRedirects(response, reverse('accounts:post_login_router'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))
