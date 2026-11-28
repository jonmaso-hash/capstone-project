import tempfile
import uuid

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Article, Comment

User = get_user_model()


def _ajax_post(client, url):
    """
    shared_utils.middleware.IdempotencyMiddleware caches POST responses per
    (requester, idempotency key) — sending the same key twice is treated as
    a replay of the same logical operation and returns the first response
    instead of re-running the view. Tests that POST to the same toggle
    endpoint more than once (e.g. like then unlike) need a fresh key per
    call so each call actually executes.
    """
    return client.post(
        url,
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        HTTP_X_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class CommentLikeTests(TestCase):
    """
    Comment.likes is new — it's the only way to answer "most liked comment"
    on Profile Analysis, mirroring Article.likes/total_likes() exactly.
    """

    def setUp(self):
        self.author = User.objects.create_user('comment_author', password='x')
        self.liker = User.objects.create_user('comment_liker', password='x')
        self.article = Article.objects.create(title='Post', body='body', author=self.author)
        self.comment = Comment.objects.create(article=self.article, author=self.author, body='Nice post.')

    def test_total_likes_starts_at_zero(self):
        self.assertEqual(self.comment.total_likes(), 0)

    def test_toggle_like_adds_like(self):
        self.client.force_login(self.liker)
        response = _ajax_post(self.client, reverse('blog:toggle_comment_like', args=[self.comment.pk]))
        data = response.json()
        self.assertTrue(data['is_liked'])
        self.assertEqual(data['count'], 1)
        self.assertEqual(self.comment.total_likes(), 1)

    def test_toggle_like_twice_removes_like(self):
        self.client.force_login(self.liker)
        url = reverse('blog:toggle_comment_like', args=[self.comment.pk])
        _ajax_post(self.client, url)
        response = _ajax_post(self.client, url)
        data = response.json()
        self.assertFalse(data['is_liked'])
        self.assertEqual(data['count'], 0)

    def test_anonymous_user_cannot_like(self):
        response = _ajax_post(self.client, reverse('blog:toggle_comment_like', args=[self.comment.pk]))
        self.assertEqual(response.status_code, 302)  # redirected to login
        self.assertEqual(self.comment.total_likes(), 0)

    def test_most_liked_comment_query_orders_by_like_count(self):
        other_comment = Comment.objects.create(article=self.article, author=self.liker, body='Also great.')
        other_comment.likes.add(self.author, self.liker)  # 2 likes
        self.comment.likes.add(self.liker)  # 1 like

        from django.db.models import Count
        top = (
            Comment.objects.filter(article__author=self.author)
            .annotate(like_count=Count('likes'))
            .order_by('-like_count', '-created_on')
            .first()
        )
        self.assertEqual(top.pk, other_comment.pk)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class IdempotencyMiddlewareTests(TestCase):
    """
    shared_utils/middleware.py::IdempotencyMiddleware — regression coverage
    for a cache-key collision bug: the cache key used to be scoped only by
    the client-supplied idempotency key (with X-Requested-With, identical
    for every AJAX client, used as a last-resort fallback), so two different
    users sending the same key could be served each other's cached response.
    """

    def setUp(self):
        self.author = User.objects.create_user('idem_author', password='x')
        self.user_a = User.objects.create_user('idem_user_a', password='x')
        self.user_b = User.objects.create_user('idem_user_b', password='x')
        article = Article.objects.create(title='Idem Post', body='body', author=self.author)
        self.comment_a = Comment.objects.create(article=article, author=self.author, body='a')
        self.comment_b = Comment.objects.create(article=article, author=self.author, body='b')

    def test_same_idempotency_key_does_not_collide_across_users(self):
        client_a, client_b = Client(), Client()
        client_a.force_login(self.user_a)
        client_b.force_login(self.user_b)
        shared_key = 'shared-client-supplied-key'

        response_a = client_a.post(
            reverse('blog:toggle_comment_like', args=[self.comment_a.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest', HTTP_X_IDEMPOTENCY_KEY=shared_key,
        )
        response_b = client_b.post(
            reverse('blog:toggle_comment_like', args=[self.comment_b.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest', HTTP_X_IDEMPOTENCY_KEY=shared_key,
        )
        # If user B's request had been served user A's cached response
        # instead of actually executing, comment_b would never get liked.
        self.assertEqual(response_a.json()['count'], 1)
        self.assertEqual(response_b.json()['count'], 1)
        self.assertEqual(self.comment_a.total_likes(), 1)
        self.assertEqual(self.comment_b.total_likes(), 1)

    def test_repeating_same_key_for_same_user_replays_cached_response(self):
        self.client.force_login(self.user_a)
        url = reverse('blog:toggle_comment_like', args=[self.comment_a.pk])
        key = 'same-user-repeated-key'
        first = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest', HTTP_X_IDEMPOTENCY_KEY=key)
        second = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest', HTTP_X_IDEMPOTENCY_KEY=key)
        # Replayed, not re-executed — the toggle only actually ran once.
        self.assertTrue(first.json()['is_liked'])
        self.assertTrue(second.json()['is_liked'])
        self.assertEqual(self.comment_a.total_likes(), 1)

    def test_ajax_marker_alone_is_never_treated_as_an_idempotency_key(self):
        self.client.force_login(self.user_a)
        url = reverse('blog:toggle_comment_like', args=[self.comment_a.pk])
        first = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        second = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        # Both calls must actually execute (toggle on, then toggle off) —
        # X-Requested-With must never function as an implicit shared key.
        self.assertTrue(first.json()['is_liked'])
        self.assertFalse(second.json()['is_liked'])


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class BlogHighlightSortTests(TestCase):
    """
    Founder Premium's monthly highlight (matchmaking.models.Application.
    is_highlighted) sorts a highlighted author's post above the normal
    newest-first ordering — see blog_view's author_is_highlighted annotate.
    """

    def _founder_user(self, username, **kwargs):
        from unittest import mock
        from matchmaking.models import Application
        with mock.patch('matchmaking.signals.generate_profile_embedding', return_value=[]):
            u = User.objects.create_user(username, password='x')
            defaults = dict(
                company_name=f'{username}Co', founder_name='F', email=f'{username}@t.com',
                description='test', sector='SaaS', stage='Seed',
            )
            defaults.update(kwargs)
            Application.objects.create(user=u, **defaults)
        return u

    def test_highlighted_authors_post_sorts_first_despite_being_older(self):
        from django.utils import timezone
        older_author = self._founder_user('bloghlolder')
        newer_highlighted_author = self._founder_user(
            'bloghlnewer', is_premium=True, last_highlight_at=timezone.now(),
        )
        Article.objects.create(title='Older Post', body='body', author=older_author)
        Article.objects.create(title='Highlighted Post', body='body', author=newer_highlighted_author)

        response = self.client.get(reverse('blog:blog_view'))
        titles = [a.title for a in response.context['blog']]
        self.assertEqual(titles[0], 'Highlighted Post')

    def test_no_highlight_falls_back_to_newest_first(self):
        author = User.objects.create_user('bloghlplain', password='x')
        Article.objects.create(title='First Post', body='body', author=author)
        Article.objects.create(title='Second Post', body='body', author=author)

        response = self.client.get(reverse('blog:blog_view'))
        titles = [a.title for a in response.context['blog']]
        self.assertEqual(titles[0], 'Second Post')


class BlogSearchTests(TestCase):
    """
    blog_view's `q` param — filters across title, body, company_name, and
    author username (templates/blog/article.html's search box, next to the
    newest/oldest sort buttons). Verifies the search actually filters the
    real queryset end to end, not just that the box is present in markup.
    """

    def setUp(self):
        self.author = User.objects.create_user('search_author_findme', password='x')
        self.other_author = User.objects.create_user('search_author_other', password='x')
        self.title_match = Article.objects.create(
            title='Raising a Seed Round the Right Way', body='irrelevant body',
            company_name='Acme Co', author=self.other_author,
        )
        self.body_match = Article.objects.create(
            title='Unrelated Title', body='Some advice about seed fundraising strategy.',
            company_name='Other Co', author=self.other_author,
        )
        self.company_match = Article.objects.create(
            title='Another Post', body='no keyword here', company_name='SeedCo Industries',
            author=self.other_author,
        )
        self.author_match = Article.objects.create(
            title='Yet Another Post', body='no keyword here either', company_name='Nothing Special',
            author=self.author,
        )
        self.no_match = Article.objects.create(
            title='Totally Different', body='nothing relevant', company_name='Whatever Inc',
            author=self.other_author,
        )

    def test_search_matches_title(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'Seed Round'})
        titles = {a.title for a in response.context['blog']}
        self.assertIn(self.title_match.title, titles)
        self.assertNotIn(self.no_match.title, titles)

    def test_search_matches_body(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'fundraising strategy'})
        results = list(response.context['blog'])
        self.assertEqual(results, [self.body_match])

    def test_search_matches_company_name(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'SeedCo'})
        results = list(response.context['blog'])
        self.assertEqual(results, [self.company_match])

    def test_search_matches_author_username(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'findme'})
        results = list(response.context['blog'])
        self.assertEqual(results, [self.author_match])

    def test_search_is_case_insensitive(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'seedco'})
        results = list(response.context['blog'])
        self.assertEqual(results, [self.company_match])

    def test_no_query_returns_everything(self):
        response = self.client.get(reverse('blog:blog_view'))
        self.assertEqual(len(response.context['blog']), 5)

    def test_no_matches_returns_empty_not_an_error(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'zzz_no_such_keyword_zzz'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['blog']), [])

    def test_search_box_and_results_message_render_on_the_page(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'Seed Round'})
        self.assertContains(response, 'value="Seed Round"')
        self.assertContains(response, 'Showing results for')
        self.assertContains(response, 'clear search')

    def test_search_query_persists_across_sort_links(self):
        response = self.client.get(reverse('blog:blog_view'), {'q': 'Seed Round', 'sort': 'oldest'})
        self.assertContains(response, 'sort=newest&q=Seed%20Round')
        self.assertContains(response, 'sort=oldest&q=Seed%20Round')


class BlogShareButtonTests(TestCase):
    """The internal-sharing Share button on the blog list page (sharing app)."""

    def setUp(self):
        self.author = User.objects.create_user('bsb_author', password='x')
        self.viewer = User.objects.create_user('bsb_viewer', password='x')
        self.article = Article.objects.create(title='Shareable Post', body='body', author=self.author)

    def test_share_button_renders_for_authenticated_user(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('blog:blog_view'))
        self.assertContains(response, f"openContentShare('BLOG', {self.article.pk}")

    def test_share_button_hidden_for_anonymous_visitor(self):
        response = self.client.get(reverse('blog:blog_view'))
        self.assertNotContains(response, "openContentShare('BLOG'")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ArticleImageStorageCleanupTests(TestCase):
    """
    blog/signals.py::delete_article_image_from_storage — same orphaned-
    file-on-delete gap found and fixed for DataRoomDocument also existed
    for Article.image; this is the mirrored fix for the blog app.
    """

    def test_deleting_article_removes_image_from_storage(self):
        author = User.objects.create_user('image_cleanup_author', password='x')
        article = Article.objects.create(
            title='Post', body='body', author=author,
            image=SimpleUploadedFile('cover.jpg', b'x' * 10, content_type='image/jpeg'),
        )
        storage, path = article.image.storage, article.image.name
        self.assertTrue(storage.exists(path))

        # Stored files are removed once the deletion commits (shared_utils/file_cleanup.py).
        with self.captureOnCommitCallbacks(execute=True):
            article.delete()

        self.assertFalse(storage.exists(path))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(),
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class StateChangingTogglesRequirePostTests(TestCase):
    """
    like_article, toggle_favorite and toggle_comment_like used to change state
    on any method. A GET carries no CSRF check, so a link or <img> on another
    site could make a signed-in visitor like or favorite an article -- and send
    its author a notification in their name. They now answer GET with 405.
    """

    def setUp(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.author = User.objects.create_user('toggle_author', password='x')
        self.article = Article.objects.create(author=self.author, title='T', body='b',
                                              image=SimpleUploadedFile('a.gif', b'GIF89a', content_type='image/gif'))
        self.comment = Comment.objects.create(article=self.article, author=self.author, body='c')
        self.visitor = User.objects.create_user('toggle_visitor', password='x')
        self.client.force_login(self.visitor)

    def _state(self):
        from notifications.models import Notification
        return (self.article.likes.filter(pk=self.visitor.pk).exists(),
                self.article.favorites.filter(pk=self.visitor.pk).exists(),
                self.comment.likes.filter(pk=self.visitor.pk).exists(),
                Notification.objects.filter(recipient=self.author).count())

    def _urls(self):
        return (reverse('blog:like_article', args=[self.article.pk]),
                reverse('blog:toggle_favorite', args=[self.article.pk]),
                reverse('blog:toggle_comment_like', args=[self.comment.pk]))

    def test_a_get_changes_nothing(self):
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self._state(), (False, False, False, 0))

    def test_a_post_still_toggles_and_notifies(self):
        for url in self._urls():
            self.assertIn(self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, (200, 302))
        self.assertEqual(self._state(), (True, True, True, 2))

    def test_a_cross_site_post_without_a_token_is_refused(self):
        from django.test import Client
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.visitor)
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(csrf_client.post(url).status_code, 403)
        self.assertEqual(self._state(), (False, False, False, 0))

    def test_signed_out_visitors_are_still_sent_to_sign_in(self):
        self.client.logout()
        for url in self._urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response.url)
