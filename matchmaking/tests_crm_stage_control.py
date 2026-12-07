"""Fundraising CRM: every lead's stage can be changed without dragging."""
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from matchmaking.models import Application, FundraisingLead

User = get_user_model()


class CrmStageControlTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        self.user = User.objects.create_user('crm_f', password='x')
        self.app = Application.objects.create(user=self.user, company_name='CrmCo', founder_name='F', email='c@ex.com',
                                              description='A company.', sector='SaaS', stage='Seed')
        self.lead = FundraisingLead.objects.create(founder=self.app, investor_name='Dana Lee')
        self.client.force_login(self.user)

    def test_each_card_has_a_labelled_stage_select_with_its_current_stage(self):
        html = self.client.get(reverse('matchmaking:fundraising_crm')).content.decode()
        self.assertIn(f'<label class="small text-muted mt-2 mb-0" for="lead-stage-{self.lead.id}">Stage</label>', html)
        self.assertIn(f'id="lead-stage-{self.lead.id}"', html)
        self.assertIn('aria-label="Stage for Dana Lee"', html)
        self.assertIn(f'<option value="{self.lead.stage}" selected>', html)
        self.assertIn('id="crm-stage-status"', html)
        self.assertNotIn('alert(', html)

    def test_the_endpoint_the_select_uses_moves_the_lead_for_its_owner_only(self):
        other = next(k for k, _ in FundraisingLead.STAGE_CHOICES if k != self.lead.stage)
        url = reverse('matchmaking:update_lead_stage', args=[self.lead.id])
        self.assertEqual(self.client.post(url, json.dumps({'stage': other}), content_type='application/json').status_code, 200)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.stage, other)
        self.client.force_login(User.objects.create_user('crm_other', password='x'))
        self.assertEqual(self.client.post(url, json.dumps({'stage': self.lead.stage}), content_type='application/json').status_code, 403)
