import json
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from billing.models import ZeldaOrder
from matchmaking.models import Application, PageEvent
from zelda_api.vector_models import DocumentSource
from .cohort_metrics import GROUPS, build_dashboard
from .cohort_tracking import enroll, record
from .models import LaunchCohort, LaunchEvent, LaunchMember

User = get_user_model()


@override_settings(MIXPANEL_TOKEN='', SECURE_SSL_REDIRECT=False)
class LaunchCohortTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()
        self.cohort = LaunchCohort.objects.create(starts_at=self.now - timedelta(days=40), enabled=True)

    def user(self, name, age=10, **kwargs):
        user = User.objects.create_user(name, **kwargs)
        User.objects.filter(pk=user.pk).update(date_joined=self.now - timedelta(days=age))
        user.refresh_from_db()
        return user

    def dashboard(self):
        return build_dashboard(self.cohort, now=self.now)

    def metric(self, number):
        return next(card for group in self.dashboard()['groups'] for card in group['cards'] if card['id'] == number)

    def test_registry_has_exactly_fifty_questions(self):
        self.assertEqual(sum(len(rows) for _, rows in GROUPS), 50)
        self.assertEqual([c['id'] for g in self.dashboard()['groups'] for c in g['cards']], list(range(1, 51)))

    def test_excludes_prelaunch_staff_internal_and_designated_qa(self):
        self.user('before', age=41)
        self.user('staff', is_staff=True)
        self.user('super', is_superuser=True)
        qa = self.user('qa')
        self.cohort.excluded_users.add(qa)
        internal = self.user('internal')
        # bulk_create avoids profile generation signals; this is a database fixture.
        Application.objects.bulk_create([Application(user=internal, is_internal_profile=True)])
        real = self.user('real')
        self.assertEqual(enroll(self.cohort.pk), 1)
        self.assertEqual(self.cohort.members.get().user, real)

    def test_signup_order_cap_and_idempotent_recovery(self):
        users = User.objects.bulk_create([User(username=f'user-{i}', date_joined=self.now - timedelta(days=1)) for i in range(105)])
        self.assertEqual(enroll(self.cohort.pk), 100)
        self.assertEqual(enroll(self.cohort.pk), 0)
        self.assertEqual(list(self.cohort.members.values_list('user_id', flat=True)), [u.pk for u in users[:100]])
        self.assertEqual(list(self.cohort.members.values_list('position', flat=True)), list(range(1, 101)))

    def test_deleted_slot_is_preserved_and_never_refilled(self):
        first = self.user('first', age=12)
        self.user('second')
        enroll(self.cohort.pk)
        first.delete()
        self.user('third')
        enroll(self.cohort.pk)
        self.assertIsNone(self.cohort.members.get(position=1).user)
        self.assertEqual(self.cohort.members.get(position=3).user.username, 'third')
        self.assertEqual(self.dashboard()['size'], 3)

    def test_disabled_and_future_cohorts_do_not_enroll(self):
        self.user('waiting')
        self.cohort.enabled = False
        self.cohort.save()
        self.assertEqual(enroll(self.cohort.pk), 0)
        self.cohort.enabled = True
        self.cohort.starts_at = self.now + timedelta(days=1)
        self.cohort.save()
        self.assertEqual(enroll(self.cohort.pk), 0)

    def test_signup_enrollment_runs_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            user = User.objects.create_user('auto')
            self.assertFalse(self.cohort.members.exists())
        self.assertEqual(self.cohort.members.get().user, user)

    def test_rollback_does_not_allocate_a_slot(self):
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    User.objects.create_user('rolled-back')
                    raise RuntimeError('abort signup')
        self.assertFalse(self.cohort.members.exists())

    def test_events_are_idempotent_and_ignore_impersonation(self):
        user = self.user('event-user')
        enroll(self.cohort.pk)
        for _ in range(2):
            record(user.pk, 'purchase_completed', 'invoice:1', product='entity')
        self.assertEqual(LaunchEvent.objects.count(), 1)
        with mock.patch('ops.impersonation.is_impersonating', return_value=True):
            record(user.pk, 'purchase_completed', 'invoice:2')
        self.assertEqual(LaunchEvent.objects.count(), 1)

    def test_existing_analytics_persists_without_mixpanel_and_after_commit(self):
        from matchmaking.product_analytics import track
        user = self.user('tracked')
        enroll(self.cohort.pk)
        with self.captureOnCommitCallbacks(execute=True):
            track('purchase_completed', user.pk, 'order:1', product='entity', amount_minor=999, currency='usd', payment_kind='one_time')
            self.assertFalse(LaunchEvent.objects.exists())
        self.assertEqual(LaunchEvent.objects.get().properties['amount_minor'], 999)

    def test_only_live_paid_cash_orders_count_and_actual_denominator(self):
        buyer = self.user('buyer')
        self.user('free')
        enroll(self.cohort.pk)
        source = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=buyer, filename='test.pdf', source_entity='Test')])[0]
        for session, paid in [('cs_test_paid', self.now), ('cs_live_paid', self.now), ('cs_live_unpaid', None), (None, self.now)]:
            ZeldaOrder.objects.create(user=buyer, source_document=source, product='entity', amount=999,
                paid_at=paid, stripe_session_id=session, status='failed')
        self.assertEqual(self.metric(1)['value'], '1/2 (50.0%)')
        self.assertEqual(self.dashboard()['gross_revenue'], 'USD 9.99')

    def test_legacy_valuation_buyers_count_without_inventing_a_charge_amount(self):
        from zelda_api.models import ValuationPurchase
        user = self.user('legacy')
        self.user('nonbuyer')
        enroll(self.cohort.pk)
        ValuationPurchase.objects.create(user=user, purchase_type='report', stripe_checkout_session_id='cs_live_legacy')
        ValuationPurchase.objects.create(user=user, purchase_type='report', stripe_checkout_session_id='cs_test_legacy')
        self.assertEqual(self.metric(1)['value'], '1/2 (50.0%)')
        self.assertEqual(self.metric(3)['value'], 'valuation: 1')
        self.assertEqual(self.dashboard()['unpriced_sales'], 1)
        self.assertEqual(self.dashboard()['gross_revenue'], 'No recorded product cash amounts')

    def test_retention_uses_mature_signup_windows_not_last_login(self):
        old = self.user('old', age=32)
        recent = self.user('recent', age=0)
        enroll(self.cohort.pk)
        record(old.pk, 'login', 'day7', occurred_at=old.date_joined + timedelta(days=7, hours=1))
        record(old.pk, 'login', 'day30', occurred_at=old.date_joined + timedelta(days=30, hours=1))
        record(recent.pk, 'login', 'too-early', occurred_at=self.now)
        value = self.metric(40)['value']
        self.assertIn('Day 7: 1/1 (100.0%)', value)
        self.assertIn('Day 30: 1/1 (100.0%)', value)
        self.assertIn('Day 1: 0/1 (0.0%)', value)

    def test_unknown_attribution_and_metrics_are_never_fabricated(self):
        self.user('unknown')
        enroll(self.cohort.pk)
        self.assertEqual(self.metric(16)['value'], 'Unknown: 1')
        self.assertEqual(self.metric(31)['value'], 'Needs tracking')
        self.assertEqual(self.metric(19)['value'], 'Needs tracking')

    def test_empty_cohort_denominators_are_na(self):
        self.assertIn('N/A', self.metric(1)['value'])
        self.assertIn('N/A', self.metric(6)['value'])

    def test_icon_conversion_requires_ordered_payment_and_mature_window(self):
        user = self.user('clicker')
        enroll(self.cohort.pk)
        record(user.pk, 'zelda_icon_click', 'click', source='browser', occurred_at=self.now - timedelta(days=8), session='one')
        source = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=user, filename='test.pdf', source_entity='Test')])[0]
        order = ZeldaOrder.objects.create(user=user, source_document=source, product='entity', amount=999,
            paid_at=self.now - timedelta(days=9), stripe_session_id='cs_live_before')
        self.assertEqual(self.metric(6)['value'], '0/1 (0.0%)')
        order.paid_at = self.now - timedelta(days=6)
        order.save()
        self.assertEqual(self.metric(6)['value'], '1/1 (100.0%)')

    def test_database_enforces_cap_and_unique_positions(self):
        user = self.user('bounded')
        enroll(self.cohort.pk)
        for position in (1, 101):
            with self.assertRaises(IntegrityError), transaction.atomic():
                LaunchMember.objects.create(cohort=self.cohort, position=position, joined_at=self.now)

    def test_launch_timestamp_is_frozen_after_enrollment(self):
        from django.core.exceptions import ValidationError
        self.user('frozen')
        enroll(self.cohort.pk)
        self.cohort.starts_at = self.now
        with self.assertRaises(ValidationError):
            self.cohort.full_clean()

    def test_profile_completion_records_first_observation_after_vector_write(self):
        from .cohort_tracking import observe_profile_completion
        user = self.user('completing')
        enroll(self.cohort.pk)
        profile = Application.objects.bulk_create([Application(user=user)])[0]
        with self.captureOnCommitCallbacks(execute=True):
            observe_profile_completion(Application, profile)
            Application.objects.filter(pk=profile.pk).update(description_vector=[0.1])
        event = LaunchEvent.objects.get(kind='profile_complete')
        with self.captureOnCommitCallbacks(execute=True):
            observe_profile_completion(Application, profile)
        self.assertEqual(LaunchEvent.objects.filter(kind='profile_complete').count(), 1)
        self.assertEqual(LaunchEvent.objects.get(kind='profile_complete').occurred_at, event.occurred_at)
        self.assertIn('observed users', self.metric(11)['value'])

    def test_least_purchased_excludes_coming_soon_and_includes_zero(self):
        with mock.patch('billing.zelda_catalog.is_coming_soon', side_effect=lambda sku: sku != 'entity'):
            self.assertEqual(self.metric(4)['value'], 'entity: 0')

    def test_close_rate_and_visible_duration_use_panel_sessions(self):
        user = self.user('panel-user')
        enroll(self.cohort.pk)
        for kind, key, session, properties in [
            ('zelda_icon_click', 'click-1', 'one', {}),
            ('zelda_icon_click', 'click-2', 'one', {}),
            ('zelda_panel_open', 'open-1', 'one', {}),
            ('zelda_panel_heartbeat', 'beat-1', 'one', {'seconds': 20}),
            ('zelda_panel_close', 'close-1', 'one', {}),
            ('zelda_panel_open', 'open-2', 'two', {}),
            ('zelda_panel_heartbeat', 'beat-2', 'two', {'seconds': 10}),
        ]:
            record(user.pk, kind, key, source='browser', session=session, **properties)
        self.assertEqual(self.metric(5)['value'], '1 unique users; 2 clicks')
        self.assertEqual(self.metric(7)['value'], '1/1 (100.0%)')
        self.assertEqual(self.metric(8)['value'], '15.0 visible seconds per observed panel session')


@override_settings(SECURE_SSL_REDIRECT=False)
class LaunchTelemetryAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('telemetry')
        self.cohort = LaunchCohort.objects.create(starts_at=self.user.date_joined, enabled=True)
        enroll(self.cohort.pk)
        self.url = reverse('growth:launch_event')
        self.payload = {'kind': 'zelda_icon_click', 'key': str(uuid4()), 'session': str(uuid4()), 'page': 'dashboard'}

    def post(self, payload=None):
        return self.client.post(self.url, json.dumps(payload or self.payload), content_type='application/json')

    def test_anonymous_and_get_requests_cannot_record(self):
        self.assertEqual(self.post().status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_authenticated_events_deduplicate_and_cannot_forge_payments(self):
        self.client.force_login(self.user)
        before = LaunchEvent.objects.count()
        self.assertEqual(self.post().status_code, 204)
        self.assertEqual(self.post().status_code, 204)
        self.assertEqual(LaunchEvent.objects.count(), before + 1)
        self.assertEqual(self.post({**self.payload, 'kind': 'purchase_completed'}).status_code, 400)
        self.assertEqual(self.post({**self.payload, 'user_id': self.user.pk}).status_code, 400)

    def test_duration_validation_and_request_limits(self):
        self.client.force_login(self.user)
        for seconds in (-1, 61, True, float('nan'), float('inf'), '60', 10 ** 400):
            self.assertEqual(self.post({**self.payload, 'kind': 'zelda_panel_heartbeat', 'seconds': seconds}).status_code, 400)
        self.assertEqual(self.post({**self.payload, 'kind': 'zelda_panel_heartbeat', 'seconds': 30}).status_code, 204)
        self.assertEqual(self.client.post(self.url, 'x' * 2049, content_type='application/json').status_code, 400)
        cache.set(f'launch-events:{self.user.pk}', 120)
        self.assertEqual(self.post().status_code, 429)

    def test_malformed_identifiers_and_non_objects_are_bad_requests(self):
        self.client.force_login(self.user)
        for key in (1, True, [], {}, 'not-a-uuid'):
            self.assertEqual(self.post({**self.payload, 'key': key}).status_code, 400)
        for body in ('[]', 'null', '{'):
            self.assertEqual(self.client.post(self.url, body, content_type='application/json').status_code, 400)

    def test_csrf_is_required(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, json.dumps(self.payload), content_type='application/json').status_code, 403)

    def test_admin_requires_model_view_permission_and_no_store(self):
        url = reverse('admin:growth_launch_dashboard', args=[self.cohort.pk])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 302)
        staff = User.objects.create_user('staff', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(url).status_code, 403)
        staff.user_permissions.add(Permission.objects.get(codename='view_launchcohort'))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertContains(response, 'First 100 launch users')
        self.assertContains(response, '50 questions')
