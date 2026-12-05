import ipaddress
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telethon import types

from app.telegram_api_checks import probe_endpoint, public_addresses
from app.group_api_search import describe_api_post
from tests import test_group_conversation as fixtures


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_pins_public_ip_without_forwarding_query_credentials(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(401)

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('app.telegram_api_checks.public_addresses',
                   return_value=[ipaddress.ip_address('93.184.216.34')]), \
                patch('app.telegram_api_checks.httpx.AsyncClient', return_value=client) as factory:
            result = await probe_endpoint('https://api.example.net/v1/video?key=private')
        request, = requests
        self.assertIn('требуется авторизация', result)
        self.assertEqual(str(request.url), 'https://93.184.216.34/v1/video')
        self.assertEqual(request.headers['host'], 'api.example.net')
        self.assertEqual(request.extensions['sni_hostname'], 'api.example.net')
        self.assertEqual(request.method, 'HEAD')
        factory.assert_called_once_with(trust_env=False, follow_redirects=False)

    async def test_blocks_mixed_resolution_to_public_and_private_addresses(self):
        import asyncio
        addresses = [(0, 0, 0, '', (value, 443)) for value in ('93.184.216.34', '127.0.0.1')]
        with patch.object(asyncio.get_running_loop(), 'getaddrinfo', new=AsyncMock(return_value=addresses)):
            with self.assertRaises(ValueError):
                await public_addresses('api.example.net')
            self.assertIn('только публичных', await probe_endpoint('https://api.example.net/v1'))


class TelegramApiCheckTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.GroupConversationTests.asyncSetUp
    asyncTearDown = fixtures.GroupConversationTests.asyncTearDown
    message = fixtures.GroupConversationTests.message
    event = fixtures.GroupConversationTests.event

    def test_base_urls_do_not_become_guessed_generation_endpoints(self):
        unknown = self.message(70, 'API https://api.example.net/v1\nmodel: grok-imagine-video')
        summary = describe_api_post(unknown)
        self.assertIn('Базовый URL API — https://api.example.net/v1', summary)
        self.assertIn('Точный эндпоинт в посте не указан.', summary)
        self.assertIn('grok-imagine-video', summary)
        agnes = self.message(71, 'API https://apihub.agnes-ai.com/v1\nagnes-video-2.5')
        summary = describe_api_post(agnes)
        self.assertIn('Видео — POST https://apihub.agnes-ai.com/v1/videos', summary)
        self.assertIn('Изображения — POST https://apihub.agnes-ai.com/v1/images/generations', summary)

    async def test_follow_up_from_non_admin_gives_api_and_endpoint_from_original_post(self):
        self.chat.forum = True
        event = self.event(60, 'дай именно саму api из тех которые ты давала', reply=59)
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=59, reply_to_top_id=42, forum_topic=True)
        darya = self.message(59, 'Нашла API.\nhttps://t.me/c/123/42/20', sender=fixtures.SELF, out=True)
        source = self.message(20, 'API https://api.example.net/v1?key=private\nPOST /v1/videos\n'
                              'Модели agnes-video-2.5\nAuthorization: Bearer sk-myprivatevalue00')
        for item in (darya, source):
            item.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        event.get_reply_message.return_value = darya
        self.tg.client.get_messages.side_effect = lambda chat, **kw: [source] if 'ids' in kw else []
        self.tg.send = AsyncMock(return_value=61)

        await self.tg.on_message(event)

        self.tg.send.assert_awaited_once()
        answer = self.tg.send.call_args.args[1]
        self.assertIn('Базовый URL API — https://api.example.net/v1', answer)
        self.assertIn('Эндпоинт — POST https://api.example.net/v1/videos', answer)
        self.assertIn('agnes-video-2.5', answer)
        self.assertIn('https://t.me/c/123/42/20', answer)
        self.assertNotIn('private', answer)
        self.rt.model.completion.assert_not_awaited()

    async def test_non_admin_checks_original_posts_from_daryas_search_result(self):
        self.chat.forum = True
        event = self.event(60, 'проверь их', reply=59)
        darya = self.message(59, 'Нашла API.\nhttps://t.me/c/123/42/20\nhttps://t.me/c/123/42/21',
                             sender=fixtures.SELF, out=True)
        source = self.message(20, 'API https://api.example.net/v1/video?key=private')
        foreign = self.message(21, 'API https://api.other.example.net/v1')
        for item, topic in ((event.message, 42), (darya, 42), (source, 42), (foreign, 43)):
            item.reply_to = types.MessageReplyHeader(reply_to_msg_id=topic, forum_topic=True)
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=59, reply_to_top_id=42, forum_topic=True)
        event.get_reply_message.return_value = darya
        self.tg.client.get_messages.side_effect = lambda chat, **kw: [source, foreign] if 'ids' in kw else []
        self.tg.send = AsyncMock(return_value=61)

        with patch('app.telegram_api_checks.probe_endpoint', new=AsyncMock(return_value='адрес отвечает')) as probe:
            await self.tg.on_message(event)
            await self.tg.on_message(event)
        probe.assert_awaited_once_with('https://api.example.net/v1/video')
        self.tg.send.assert_awaited_once()
        self.assertEqual(self.tg.send.call_args.kwargs['reply_to'], 60)
        self.assertNotIn('private', self.tg.send.call_args.args[1])
        self.rt.model.completion.assert_not_awaited()

    async def test_new_private_contact_can_check_a_link(self):
        sender = types.User(20, first_name='Участник')
        message = types.Message(11, types.PeerUser(20), datetime.now(timezone.utc),
                                'Проверь API https://api.example.net/v1', from_id=types.PeerUser(20))
        event = SimpleNamespace(id=11, chat_id=20, message=message, raw_text=message.message, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=12)
        with patch('app.telegram_api_checks.probe_endpoint', new=AsyncMock(return_value='адрес отвечает')) as probe:
            await self.tg.on_message(event)
        probe.assert_awaited_once_with('https://api.example.net/v1')
        self.tg.send.assert_awaited_once()
