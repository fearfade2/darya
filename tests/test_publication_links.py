import unittest

from app.publication_links import clean_referral_url, clean_publication_links
from app.publications import text_links


class PublicationLinkTests(unittest.TestCase):
    def test_referral_query_is_removed_and_useful_parameters_are_preserved(self):
        self.assertEqual(clean_referral_url('https://site.example/docs/page?ref=abc&id=42&%61ff_id=owner&lang=ru'),
                         'https://site.example/docs/page?id=42&lang=ru')
        self.assertEqual(clean_referral_url('https://site.example/?referral_code=123&utm_source=telegram&q=a%2Bb'),
                         'https://site.example/?q=a%2Bb')

    def test_referral_path_is_removed_without_losing_the_article_path(self):
        for path in ('refwqq','ref/abc','referral/abc','ref-abc'):
            self.assertEqual(clean_referral_url('https://site.example/'+path),'https://site.example/')
        self.assertEqual(clean_referral_url('https://site.example/article/123/ref/abc?lang=ru'),
                         'https://site.example/article/123?lang=ru')

    def test_legitimate_reference_pages_and_telegram_source_links_are_preserved(self):
        for value in ('https://site.example/docs/reference','https://site.example/refund',
                      'https://site.example/reform','https://t.me/channel/123?single',
                      'https://site.example/articles/123?category=ai#examples',
                      'https://www.reddit.com/r/MachineLearning',
                      'https://github.com/org/r/model',
                      'https://site.example/r/abc',
                      'https://site.example/docs/reflect',
                      'https://site.example/docs/refine',
                      'https://site.example/reflect',
                      'https://site.example/refine'):
            self.assertEqual(clean_referral_url(value),value)

    def test_cleanup_preserves_markdown_and_punctuation(self):
        self.assertEqual(clean_publication_links('Сайт (https://site.example/refwqq), статья: https://site.example/docs?ref=x&id=2.'),
                         'Сайт (https://site.example/), статья: https://site.example/docs?id=2.')

    def test_extracted_links_are_deduplicated_after_referral_cleanup(self):
        self.assertEqual(text_links('https://site.example/?ref=one https://site.example/?ref=two'),
                         ['https://site.example/'])
