from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings

from zelda_api.firecrawl import SEARCH_URL, search_company


@override_settings(FIRECRAWL_API_KEY='ci-search-key')
class FirecrawlSearchTests(SimpleTestCase):
    @patch('zelda_api.firecrawl.requests.post')
    def test_sends_only_name_and_keeps_attributed_safe_links(self, post):
        response = post.return_value
        response.status_code = 200
        response.json.return_value = {'success': True, 'data': {'web': [
            {'title': 'Acme Robotics details', 'url': 'https://publisher.com/article#part', 'description': 'A profile'},
            {'title': 'Acme Robotics duplicate', 'url': 'https://publisher.com/article'},
            {'title': 'Acme Robotics local', 'url': 'http://172.16.0.1/metrics'},
            {'title': 'Acme Robotics credentials', 'url': 'https://user:password@publisher.com/'},
            {'title': 'Other Acme company', 'url': 'https://publisher.com/unrelated'},
        ]}}
        result = search_company('Acme Robotics')
        self.assertEqual(result['status'], 'found')
        self.assertEqual(result['sources'], [
            {'title': 'Acme Robotics details', 'url': 'https://publisher.com/article',
             'snippet': 'A profile', 'publisher': 'publisher.com'},
        ])
        self.assertEqual(post.call_args.args, (SEARCH_URL,))
        self.assertEqual(post.call_args.kwargs['json']['query'], '"acme robotics"')
        self.assertFalse(post.call_args.kwargs['allow_redirects'])

    @patch('zelda_api.firecrawl.requests.post')
    def test_empty_response_and_provider_failure_have_different_outcomes(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'success': True, 'data': {'web': []}}
        self.assertEqual(search_company('Acme Robotics')['status'], 'no_results')
        post.side_effect = requests.Timeout
        with self.assertLogs('zelda_api.firecrawl', 'WARNING'):
            self.assertEqual(search_company('Acme Robotics')['status'], 'unavailable')

    @override_settings(FIRECRAWL_API_KEY='')
    @patch('zelda_api.firecrawl.requests.post')
    def test_missing_key_skips_network(self, post):
        self.assertEqual(search_company('Acme Robotics')['status'], 'unavailable')
        post.assert_not_called()
