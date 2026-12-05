import unittest

from telethon import types
from telethon.helpers import add_surrogate

from app.telegram_format import telegram_text


class TelegramFormatTests(unittest.TestCase):
    def test_code_links_and_headings_are_telegram_entities(self):
        source = ('🐱 **Пример**\n\n- [Документация](https://example.net/docs)\n\n'
                  '```bash\ncurl -H "Authorization: Key $FAL_KEY" \\\n'
                  '  -d \'{"prompt":"кот, собака"}\'\n```\n\nСкопируй `request_id`.')
        text, entities = telegram_text(source)
        wire = add_surrogate(text)
        snippets = {type(entity): wire[entity.offset:entity.offset + entity.length] for entity in entities}
        self.assertEqual(snippets[types.MessageEntityBold], 'Пример')
        self.assertEqual(snippets[types.MessageEntityTextUrl], 'Документация')
        self.assertEqual(snippets[types.MessageEntityCode], 'request_id')
        self.assertIn('кот, собака', snippets[types.MessageEntityPre])
        self.assertEqual(next(entity.language for entity in entities if isinstance(entity, types.MessageEntityPre)), 'bash')
        self.assertIn('• Документация', text)
        self.assertNotIn('```', text)

    def test_plain_text_keeps_its_punctuation(self):
        text = 'Привет! Красный, зелёный, синий.'
        self.assertEqual(telegram_text(text), (text, []))
