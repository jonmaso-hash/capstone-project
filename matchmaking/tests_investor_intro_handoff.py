"""Investor -> founder handoff from Recommended Companies.

The card name opens the founder's read-only profile; the introduction stays a
POST on the card (card -> profile -> back -> Request Introduction). A repeat
submission leaves one request, one notification and one interest event, so the
founder's two intro counts agree. Cards render as siblings.
"""
from html.parser import HTMLParser
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase, override_settings
from django.urls import reverse

from matchmaking.models import (
    AcquisitionInterestEvent, Application, Connection, InvestorApplication, InvestorInterestEvent,
    SellerApplication,
)
from notifications.models import Notification

User = get_user_model()


class _MatchCards(HTMLParser):
    """Records, for each .match-card, how many .match-card elements enclose it and the intro forms inside it."""

    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}

    def __init__(self):
        super().__init__()
        self.stack = []  # (tag, card_index or None)
        self.cards = []  # dicts: depth, forms, title

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        attrs = dict(attrs)
        card = None
        if 'match-card' in (attrs.get('class') or '').split():
            depth = sum(1 for _, c in self.stack if c is not None)
            card = len(self.cards)
            self.cards.append({'depth': depth, 'forms': [], 'title': ''})
        self.stack.append((tag, card))
        if tag == 'form' and 'intro/request' in (attrs.get('action') or ''):
            owner = next((c for _, c in reversed(self.stack) if c is not None), None)
            if owner is not None:
                self.cards[owner]['forms'].append(attrs['action'])

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        owner = next((c for _, c in reversed(self.stack) if c is not None), None)
        if owner is not None and self.stack and self.stack[-1][0] == 'a' and not self.cards[owner]['title']:
            self.cards[owner]['title'] = data.strip()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class InvestorIntroHandoffTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        self.lumen_user = User.objects.create_user('ih_lumenfold', password='x')
        self.lumen = Application.objects.create(
            user=self.lumen_user, company_name='Lumenfold', founder_name='L', email='l@t.com',
            description='Energy software that schedules building loads around grid carbon intensity.',
            sector='Climate Tech', stage='Seed', raising_amount=1_000_000, is_premium=True,
        )
        self.tide_user = User.objects.create_user('ih_tidewell', password='x')
        self.tide = Application.objects.create(
            user=self.tide_user, company_name='Tidewell', founder_name='T', email='t@t.com',
            description='Tide-aware scheduling software for small marinas.',
            sector='Climate Tech', stage='Seed', raising_amount=400_000,
        )
        self.avery_user = User.objects.create_user('ih_avery', password='x')
        self.avery = InvestorApplication.objects.create(
            user=self.avery_user, full_name='Avery Lund', company_name='Northpass Capital', email='a@t.com',
            investment_focus='Climate Tech, energy software', investment_stage='Seed',
            ticket_size_min=250_000, ticket_size_max=1_500_000, is_premium=True,
        )
        for obj, field in ((self.avery, 'focus_vector'), (self.lumen, 'description_vector'),
                           (self.tide, 'description_vector')):
            setattr(obj, field, [0.2, 0.1])
            obj.save(update_fields=[field])

    def dashboard(self):
        self.client.force_login(self.avery_user)
        with mock.patch('matchmaking.views.calculate_similarity', return_value=0.6):
            return self.client.get(reverse('matchmaking:investor_dashboard'))

    def request_intro(self, founder=None):
        self.client.force_login(self.avery_user)
        return self.client.post(reverse('matchmaking:request_intro', args=[(founder or self.lumen).id, self.avery.id]))

    def counts(self):
        return (
            Connection.objects.filter(investor=self.avery, founder=self.lumen).count(),
            Notification.objects.filter(recipient=self.lumen_user, sender=self.avery_user,
                                        notification_type='INTRO_REQUEST').count(),
            InvestorInterestEvent.objects.filter(investor=self.avery_user, founder=self.lumen,
                                                 event_type='intro_request').count(),
        )

    # --- 1. one request, one notification, one event -------------------------------------------------------------

    def test_first_submission_writes_one_request_notification_and_event(self):
        response = self.request_intro()
        self.assertRedirects(response, reverse('matchmaking:investor_dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_repeat_submission_leaves_exactly_one_of_each(self):
        self.request_intro()
        response = self.request_intro()
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assertIn('You have already requested an introduction to this founder.',
                      [str(m) for m in get_messages(response.wsgi_request)])

    def test_founder_insights_show_one_in_both_intro_counts_after_a_repeat(self):
        self.request_intro()
        self.request_intro()
        self.client.force_login(self.lumen_user)
        response = self.client.get(reverse('accounts:profile_analysis', args=['ih_lumenfold']))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['network_summary']['pending_requests'], 1)
        self.assertEqual(response.context['engagement']['Intro Requests Received'], 1)

    def test_a_second_founder_still_gets_their_own_event(self):
        self.request_intro()
        self.request_intro(self.tide)
        self.assertEqual(InvestorInterestEvent.objects.filter(investor=self.avery_user,
                                                              event_type='intro_request').count(), 2)

    # --- 2. founder label ----------------------------------------------------------------------------------------

    def test_founder_engagement_label_names_investors(self):
        self.client.force_login(self.lumen_user)
        response = self.client.get(reverse('accounts:profile_analysis', args=['ih_lumenfold']))
        self.assertIn('Marked relevant by investors', response.context['engagement'])
        self.assertNotIn('Marked Relevant by Buyers', response.context['engagement'])
        self.assertContains(response, 'Marked relevant by investors')

    def test_founder_label_counts_investor_thumbs_up(self):
        InvestorInterestEvent.objects.create(investor=self.avery_user, founder=self.lumen, event_type='thumbs_up')
        self.client.force_login(self.lumen_user)
        response = self.client.get(reverse('accounts:profile_analysis', args=['ih_lumenfold']))
        self.assertEqual(response.context['engagement']['Marked relevant by investors'], 1)

    def test_seller_label_still_names_buyers(self):
        seller_user = User.objects.create_user('ih_seller', password='x')
        seller = SellerApplication.objects.create(user=seller_user, company_name='Harbor Goods', is_premium=True)
        buyer_user = User.objects.create_user('ih_buyer', password='x')
        AcquisitionInterestEvent.objects.create(buyer=buyer_user, seller=seller, event_type='thumbs_up')
        self.client.force_login(seller_user)
        response = self.client.get(reverse('accounts:profile_analysis', args=['ih_seller']))
        self.assertEqual(response.context['engagement']['Marked Relevant by Buyers'], 1)

    # --- 3. sibling cards ----------------------------------------------------------------------------------------

    def test_recommended_companies_render_as_sibling_cards(self):
        parser = _MatchCards()
        parser.feed(self.dashboard().content.decode())
        self.assertEqual(sorted(c['title'] for c in parser.cards), ['Lumenfold', 'Tidewell'])
        self.assertEqual([c['depth'] for c in parser.cards], [0, 0])

    def test_each_card_holds_only_its_own_intro_form(self):
        parser = _MatchCards()
        parser.feed(self.dashboard().content.decode())
        forms = {c['title']: c['forms'] for c in parser.cards}
        self.assertEqual(forms['Lumenfold'], [reverse('matchmaking:request_intro', args=[self.lumen.id, self.avery.id])])
        self.assertEqual(forms['Tidewell'], [reverse('matchmaking:request_intro', args=[self.tide.id, self.avery.id])])

    # --- QA handoff path: card -> profile -> back -> Request Introduction ------------------------------------------

    def test_card_profile_back_request_introduction(self):
        html = self.dashboard().content.decode()
        profile_url = reverse('accounts:profile', args=['ih_lumenfold'])
        self.assertIn(f'href="{profile_url}"', html)
        profile = self.client.get(profile_url)
        self.assertEqual(profile.status_code, 200)
        self.assertNotContains(profile, 'intro/request/')  # the profile stays read-only
        self.request_intro()
        after = self.dashboard()
        self.assertContains(after, 'Introduction Requested')
        parser = _MatchCards()
        parser.feed(after.content.decode())
        self.assertEqual({c['title']: c['forms'] for c in parser.cards}['Lumenfold'], [])
        self.assertEqual(self.counts(), (1, 1, 1))
