import ipaddress
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telethon import types

from app.telegram_api_checks import (
    TelegramApiChecks, ProbeResult, describe_status, probe_catalog, probe_endpoint, probe_sample, public_addresses,
)
from app.group_api_search import api_entries, parse_api_search
from app.privacy import redact_credentials
from app.topic_api_keys import SOURCE_FIELD, configure_topic_key, keys_from_topic_posts, published_post_pairs, topic_keys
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
        self.assertIn('Нужен ключ', result.text)
        self.assertEqual(str(request.url), 'https://93.184.216.34/v1/video')
        self.assertEqual(request.headers['host'], 'api.example.net')
        self.assertEqual(request.extensions['sni_hostname'], 'api.example.net')
        self.assertEqual(request.method, 'HEAD')
        factory.assert_called_once_with(trust_env=False, follow_redirects=False)

    async def test_catalog_uses_read_only_get_and_detects_model_records(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [
                {'id': 'demo-model'}, {'id': 'vendor/second:free'}, {'id': 'demo-model'},
                {'id': 'test-catalog-credential'}, {'id': 'bad`format'}, {'id': 'https://other.example.net'},
            ]})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('app.telegram_api_checks.public_addresses',
                   return_value=[ipaddress.ip_address('93.184.216.34')]), \
                patch('app.telegram_api_checks.httpx.AsyncClient', return_value=client):
            result = await probe_catalog('https://api.example.net/v1', 'test-catalog-credential')
        request, = requests
        self.assertEqual(request.method, 'GET')
        self.assertEqual(request.url.path, '/v1/models')
        self.assertEqual(request.headers['authorization'], 'Bearer test-catalog-credential')
        self.assertTrue(result.verified)
        self.assertEqual(result.model_ids, ('demo-model', 'vendor/second:free'))
        self.assertEqual(result.model_count, 2)
        self.assertNotIn('test-catalog-credential', result.text)

    async def test_blocks_mixed_resolution_to_public_and_private_addresses(self):
        import asyncio
        addresses = [(0, 0, 0, '', (value, 443)) for value in ('93.184.216.34', '127.0.0.1')]
        with patch.object(asyncio.get_running_loop(), 'getaddrinfo', new=AsyncMock(return_value=addresses)):
            with self.assertRaises(ValueError):
                await public_addresses('api.example.net')
            result = await probe_endpoint('https://api.example.net/v1')
            self.assertIn('только публичных', result.text)

    async def test_chat_sample_posts_once_and_masks_a_key_echo_from_provider(self):
        requests = []
        key = 'sample-secret-bearer'

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'choices': [{'message': {'content': 'Привет! ' + key}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('app.telegram_api_checks.public_addresses',
                   return_value=[ipaddress.ip_address('93.184.216.34')]), \
                patch('app.telegram_api_checks.httpx.AsyncClient', return_value=client) as factory:
            result = await probe_sample('https://api.example.net/v1', 'demo/model', 'привет', key)
        request, = requests
        self.assertEqual(request.method, 'POST')
        self.assertEqual(request.url.path, '/v1/chat/completions')
        self.assertEqual(request.headers['host'], 'api.example.net')
        self.assertEqual(request.headers['authorization'], 'Bearer ' + key)
        self.assertEqual(json.loads(request.content)['messages'], [{'role': 'user', 'content': 'привет'}])
        self.assertEqual(result.sample, 'Привет! [скрыт]')
        factory.assert_called_once_with(trust_env=False, follow_redirects=False)

    def test_history_credentials_are_masked_but_base_url_is_kept(self):
        source = ('8932 | 2026-12-05 | я: API-ключ:\n'
                  'an-opaque-test-key254263\n'
                  'Authorization: Bearer sk-myprivatevalue00\n'
                  'Эндпоинт: https://api.example.net/v1?token=testing987')
        masked = redact_credentials(source)
        for value in ('an-opaque-test-key254263', 'sk-myprivatevalue00', 'testing987'):
            self.assertNotIn(value, masked)
        self.assertIn('https://api.example.net/v1', masked)


class TelegramApiCheckTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.GroupConversationTests.asyncSetUp
    asyncTearDown = fixtures.GroupConversationTests.asyncTearDown
    message = fixtures.GroupConversationTests.message
    event = fixtures.GroupConversationTests.event

    @staticmethod
    def tool_step(name, args):
        return {'tool_calls': [{'id': name, 'type': 'function',
                                'function': {'name': name, 'arguments': json.dumps(args)}}]}

    def test_base_urls_do_not_become_guessed_generation_endpoints(self):
        unknown = self.message(70, 'API https://api.example.net/v1\nmodel: grok-imagine-video')
        summary = next(api_entries(unknown)).format()
        self.assertIn('Базовый URL API — https://api.example.net/v1', summary)
        self.assertIn('Точный эндпоинт в посте не указан.', summary)
        self.assertIn('grok-imagine-video', summary)
        agnes = self.message(71, 'API https://apihub.agnes-ai.com/v1\nagnes-video-2.5')
        summary = next(api_entries(agnes)).format()
        self.assertIn('Видео — POST https://apihub.agnes-ai.com/v1/videos', summary)
        self.assertIn('Изображения — POST https://apihub.agnes-ai.com/v1/images/generations', summary)

    def test_api_topic_default_respects_explicit_web_search(self):
        phrase = 'найди апи для генерации видео и фото'
        self.assertIsNone(parse_api_search(phrase))
        self.assertIsNone(parse_api_search(phrase + ' в интернете', topic_default=True))
        local = parse_api_search(phrase, topic_default=True)
        self.assertTrue(local.video and local.image)

    async def test_media_api_request_uses_agent_with_scoped_search_and_preserves_its_draft(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        exact = 'даша найди для видео и фото и напиши сам апи'
        posts = [
            self.message(38, 'API для видео: https://api.video-only.example.net/v1'),
            self.message(37, 'API для фото: https://api.photo-only.example.net/v1'),
            self.message(36, 'API для видео и фото: https://api.media.example.net/v1'),
            self.message(35, 'API для видео и фото: https://api.other-topic.example.net/v1'),
        ]
        for post in posts:
            post.reply_to = types.MessageReplyHeader(reply_to_msg_id=43 if post.id == 35 else 42, forum_topic=True)

        async def history():
            for post in posts:
                yield post

        self.tg.client.iter_messages = Mock(side_effect=lambda *a, **k: history())
        self.tg.send = AsyncMock(return_value=70)
        self.rt.group_admin.dispatch = AsyncMock(side_effect=AssertionError('Should bypass the planner'))
        self.rt.submit_job = AsyncMock(side_effect=AssertionError('Should not submit a background task'))
        plain = self.event(60, exact)
        plain.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        retry = self.event(62, exact.removeprefix('даша '), reply=61)
        retry.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=61, reply_to_top_id=42, forum_topic=True)
        outage = self.message(61, 'Сервис модели временно не отвечает.', sender=fixtures.SELF, out=True)
        outage.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        retry.get_reply_message.return_value = outage
        find = self.tool_step('find_topic_apis', {'media': 'both'})
        draft = {'content': 'Подобрала вариант для видео и изображений: https://api.media.example.net/v1'}
        self.rt.model.completion.side_effect = [find, draft, find, draft]

        await self.tg.on_message(plain)
        await self.tg.on_message(retry)

        self.assertEqual(self.tg.send.await_count, 2)
        for call in self.tg.send.await_args_list:
            text = call.args[1]
            self.assertIn('видео и изображений', text)
            self.assertIn('https://api.media.example.net/v1', text)
            for excluded in ('video-only', 'photo-only', 'other-topic'):
                self.assertNotIn(excluded, text)
        self.rt.group_admin.dispatch.assert_not_awaited()
        self.assertEqual(self.rt.model.completion.await_count, 4)
        tool_outputs = [message['content'] for message in self.rt.model.completion.call_args.args[0]
                        if message['role'] == 'tool']
        self.assertIn('api.media.example.net', tool_outputs[0])
        for excluded in ('video-only', 'photo-only', 'other-topic'):
            self.assertNotIn(excluded, tool_outputs[0])
        self.rt.submit_job.assert_not_awaited()

    async def test_topic_agent_outage_does_not_send_scripted_catalog(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        self.tg.send = AsyncMock(return_value=70)
        self.rt.model.completion.side_effect = ValueError('Provider unavailable')
        self.tg.client.iter_messages = Mock(side_effect=AssertionError('Agent must decide when to search'))
        event = self.event(60, 'Даша, найди API для видео')
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        await self.tg.on_message(event)
        self.assertIn('не смогла завершить', self.tg.send.call_args.args[1])
        self.tg.client.iter_messages.assert_not_called()

    async def test_checking_a_direct_url_in_topic_uses_the_agent_and_that_url(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        url = 'https://public.example.net/ping'
        event = self.event(60, f'Даша, проверь {url}')
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        self.tg.send = AsyncMock(return_value=70)
        self.rt.model.completion.side_effect = [
            self.tool_step('verify_topic_apis', {}), {'content': 'Сервис ответил на запрос.'},
        ]
        with patch('app.telegram_api_checks.probe_endpoint', new=AsyncMock(
            return_value=ProbeResult('Адрес отвечает', 200)
        )) as probe:
            await self.tg.on_message(event)
        probe.assert_awaited_once_with(url)
        self.assertEqual(self.tg.send.call_args.args[1], 'Сервис ответил на запрос.')

    async def test_owner_can_publish_and_unpublish_key_for_one_topic(self):
        user = types.User(fixtures.OWNER, first_name='Владелец')
        self.tg.send = AsyncMock(return_value=62)
        def private_command(command):
            message = types.Message(61, types.PeerUser(user.id), datetime.now(timezone.utc), command,
                                    from_id=types.PeerUser(user.id))
            return SimpleNamespace(id=61, chat_id=user.id, message=message, raw_text=command, is_private=True)

        base = 'https://api.example.net/v1'
        demo = 'demo-test-key123'
        target = f'https://t.me/c/123/42 {base}'
        share = private_command(f'/share_api_key {target} {demo}')
        await configure_topic_key(self.tg, share, types.User(20, first_name='Участник'))
        self.assertEqual(topic_keys(self.db, fixtures.CHAT, 42, [base]), [])
        await configure_topic_key(self.tg, share, user)
        self.assertNotIn(demo, self.tg.send.call_args.args[1])
        self.assertEqual(topic_keys(self.db, fixtures.CHAT, 42, [base + '/videos']), [(base, demo)])
        self.assertEqual(topic_keys(self.db, fixtures.CHAT, 43, [base]), [])
        self.assertEqual(topic_keys(self.db, fixtures.CHAT, 42, ['https://other.example.net/v1']), [])
        self.chat.forum = True
        group_request = self.event(65, 'Даша, дай API-ключ')
        group_request.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        await self.tg.on_message(group_request)
        self.assertEqual(self.tg.send.call_args.kwargs['published_api'], (42, ()))
        await configure_topic_key(self.tg, private_command(f'/unshare_api_key {target}'), user)
        self.assertEqual(topic_keys(self.db, fixtures.CHAT, 42, [base]), [])

    async def test_key_from_daryas_original_publication_is_used_in_enabled_topic(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        self.tg.send = AsyncMock(return_value=62)
        base = 'https://api.example.net/v1'
        demo = 'demo-test-key123'
        event = self.event(60, 'найди для видео и фото и напиши сам апи', reply=40)
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=40, reply_to_top_id=42, forum_topic=True)
        body = f'API-ключ:\n{demo}\n\nЭндпоинт: {base}\nМодели: agnes-video-2.5, agnes-image-2.5-flash'
        post = self.message(40, body, sender=fixtures.SELF, out=True)
        post.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        event.get_reply_message.return_value = post
        self.tg.client.get_messages.side_effect = lambda chat, **kw: [post] if 'ids' in kw else []
        self.rt.model.completion.side_effect = [
            self.tool_step('find_topic_apis', {'media': 'both', 'from_reply': True}),
            self.tool_step('select_topic_api_keys', {'ids': [1]}),
            {'content': f'Вот адрес: {base}. Ключ ниже.'},
        ]

        await self.tg.on_message(event)

        self.assertNotIn(demo, self.tg.send.call_args.args[1])
        attachment = self.tg.send.call_args.kwargs['checked_topic_keys']
        self.assertEqual(await attachment.resolve(self.tg, self.chat, fixtures.CHAT, 60), [(base, demo)])
        self.assertNotIn(demo, str(self.rt.model.completion.await_args_list))
        result = await keys_from_topic_posts(self.tg, self.chat, fixtures.CHAT, 42, 60, (40,), (base,), 0)
        self.assertEqual(result, [(base, demo)])
        self.assertEqual(await keys_from_topic_posts(self.tg, self.chat, fixtures.CHAT, 43, 60, (40,), (base,), 0), [])
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/43': fixtures.OWNER}})
        self.assertEqual(await keys_from_topic_posts(self.tg, self.chat, fixtures.CHAT, 43, 60, (40,), (base,), 0), [])

    def test_posts_from_others_and_history_dumps_are_not_key_sources(self):
        content = 'API-ключ: demo-test-key123\nЭндпоинт: https://api.example.net/v1'
        foreign_author = self.message(40, content, sender=10)
        history_dump = self.message(41, '20 | 2026-12-05 | я: запись\n' + content, sender=fixtures.SELF, out=True)
        mismatched_bases = self.message(42, content + '\nЭндпоинт: https://elsewhere.example.net/v1',
                                       sender=fixtures.SELF, out=True)
        for post in (foreign_author, history_dump, mismatched_bases):
            self.assertEqual(published_post_pairs(post, fixtures.SELF), [])

    async def test_short_api_reply_uses_quoted_list_and_deduplicates_providers(self):
        self.chat.forum = True
        event = self.event(60, 'эндпоинт и апи', reply=59)
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=59, reply_to_top_id=42, forum_topic=True)
        darya = self.message(59, '8932 | 2026-12-05 | я: Нашла API\n'
                             'https://api.example.net/v1\nhttps://second.example.net/v1\n'
                             'https://t.me/c/123/42/20\nhttps://t.me/c/123/42/21',
                             sender=fixtures.SELF, out=True)
        source = self.message(20, 'API https://api.example.net/v1\nPOST /v1/videos')
        duplicate = self.message(21, 'API https://api.example.net/v1 https://second.example.net/v1 '
                                 'https://unrelated.example.net/v1')
        for item in (darya, source, duplicate):
            item.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        event.get_reply_message.return_value = darya
        self.tg.client.get_messages.side_effect = lambda chat, **kw: [source, duplicate] if 'ids' in kw else []
        self.tg.client.iter_messages = Mock(side_effect=AssertionError('Short reply must not read topic history'))
        self.rt.group_admin.dispatch = AsyncMock(side_effect=AssertionError('Short reply must bypass the planner'))
        self.tg.send = AsyncMock(return_value=61)

        await self.tg.on_message(event)

        self.tg.send.assert_awaited_once()
        answer = self.tg.send.call_args.args[1]
        self.assertEqual(answer.count('Базовый URL API — https://api.example.net/v1'), 1)
        self.assertIn('Эндпоинт — POST https://api.example.net/v1/videos', answer)
        self.assertIn('https://second.example.net/v1', answer)
        self.assertNotIn('unrelated', answer)
        self.assertNotIn('8932', answer)
        self.rt.group_admin.dispatch.assert_not_awaited()

    async def test_only_working_omits_failed_checks_and_does_not_claim_generation(self):
        urls = ['https://good.example.net/v1', 'https://bad.example.net/v1/videos']
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(side_effect=[
                ProbeResult('успешный ответ', 200, catalog=True), ProbeResult('каталог не найден', 404)])):
            answer = (await self.tg.api_checks.check_answer(urls, only_working=True)).text
        self.assertIn('good.example.net', answer)
        self.assertNotIn('bad.example.net', answer)
        self.assertIn('Генерацию не запускала', answer)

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

        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(return_value=ProbeResult('адрес отвечает', 200))) as probe:
            await self.tg.on_message(event)
            await self.tg.on_message(event)
        probe.assert_awaited_once_with('https://api.example.net/v1', '')
        self.tg.send.assert_awaited_once()
        self.assertEqual(self.tg.send.call_args.kwargs['reply_to'], 60)
        self.assertNotIn('private', self.tg.send.call_args.args[1])

    async def test_new_private_contact_can_check_a_link(self):
        sender = types.User(20, first_name='Участник')
        message = types.Message(11, types.PeerUser(20), datetime.now(timezone.utc),
                                'Проверь API https://api.example.net/v1', from_id=types.PeerUser(20))
        event = SimpleNamespace(id=11, chat_id=20, message=message, raw_text=message.message, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=12)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(return_value=ProbeResult('адрес отвечает', 200))) as probe:
            await self.tg.on_message(event)
            message.id = event.id = 12
            await self.tg.on_message(event)
            await self.tg.on_message(event)
        self.assertEqual(probe.await_count, 2)
        probe.assert_awaited_with('https://api.example.net/v1', '')
        self.assertEqual(self.tg.send.await_count, 2)

    async def test_uses_key_from_same_private_request_and_explains_unauthorized(self):
        sender = types.User(20, first_name='Участник')
        base = 'https://api.example.net/v1'
        key = 'sk-' + 'samplevalue0123456789'
        request = f'Проверь API {base}\n{key}'
        message = types.Message(11, types.PeerUser(20), datetime.now(timezone.utc), request,
                                from_id=types.PeerUser(20))
        event = SimpleNamespace(id=11, chat_id=20, message=message, raw_text=request, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=12)
        async def reject(url, token=''):
            return ProbeResult(describe_status(401, catalog=True, authenticated=bool(token)), 401)
        with patch('app.telegram_api_checks.probe_catalog', side_effect=reject) as probe:
            await self.tg.on_message(event)
        probe.assert_awaited_once_with(base, key)
        answer = self.tg.send.call_args.args[1]
        self.assertIn('Ключ не принят (HTTP 401)', answer)
        self.assertNotIn(key, answer)
        self.assertNotIn(key, str(self.rt.model.completion.await_args_list))

    async def test_private_question_reuses_saved_models_after_handler_restart(self):
        sender = types.User(20, first_name='Участник')
        base = 'https://api.example.net/v1'
        key = 'sk-' + 'samplevalue0123456789'

        def private(id, text):
            message = types.Message(id, types.PeerUser(20), datetime.now(timezone.utc), text,
                                    from_id=types.PeerUser(20))
            return SimpleNamespace(id=id, chat_id=20, message=message, raw_text=text, mentioned=False,
                                   is_reply=False, is_group=False, is_private=True,
                                   get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))

        self.tg.send = AsyncMock(side_effect=[21, 22])
        catalog = ProbeResult('Каталог моделей доступен · найдено 2', 200, catalog=True,
                              model_ids=('demo/first', 'demo/second'), model_count=2)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(return_value=catalog)) as probe:
            await self.tg.on_message(private(11, f'Проверь API {base}\n{key}'))
            answer = self.tg.send.call_args.args[1]
            self.assertIn('`demo/first`, `demo/second`', answer)
            calls_before = self.rt.model.completion.await_count
            self.tg.api_checks = TelegramApiChecks(self.tg)
            follow_up = private(12, 'какие модели там')
            await self.tg.on_message(follow_up)
            await self.tg.on_message(follow_up)
        probe.assert_awaited_once_with(base, key)
        self.assertEqual(self.tg.send.await_count, 2)
        self.assertEqual(self.rt.model.completion.await_count, calls_before)
        self.assertIn('`demo/first`, `demo/second`', self.tg.send.call_args.args[1])
        history = self.db.context_history(20)
        self.assertEqual([row['role'] for row in history], ['user', 'assistant', 'user', 'assistant'])
        self.assertIn(base, history[0]['text'])
        self.assertIn('demo/first', history[1]['text'])
        self.assertNotIn(key, repr(history))
        self.assertNotIn(key, repr(self.db.rows('SELECT catalogs FROM api_dialog_checks')))
        self.db.archive_contexts()
        self.assertIsNone(self.tg.api_checks.recent_catalogs((self.db.dialog_scope(20, 0), 20, 0)))
        stranger = self.event(60, 'Даша, какие модели там', sender=21)
        self.assertFalse(await self.tg.api_checks.handle(stranger, await stranger.get_sender()))

    async def test_old_report_recovers_private_address_without_retrying_its_key(self):
        sender = types.User(20, first_name='Участник')
        self.db.upsert_contact(20, sender.first_name)
        base = 'https://api.example.net/v1'
        text = 'Проверка API · 21:37:32\nКаталог моделей доступен · найдено 2\nАдрес API'
        report = types.Message(11, types.PeerUser(20), datetime.now(timezone.utc), text, out=True,
                               from_id=types.PeerUser(fixtures.SELF),
                               entities=[types.MessageEntityTextUrl(len(text)-9, 9, base)])
        self.tg.client.get_messages.return_value = [report]
        message = types.Message(12, types.PeerUser(20), datetime.now(timezone.utc), 'какие модели там',
                                from_id=types.PeerUser(20))
        event = SimpleNamespace(id=12, chat_id=20, message=message, raw_text=message.message, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=13)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock()) as probe:
            await self.tg.on_message(event)
        probe.assert_not_awaited()
        self.assertIn(base, self.tg.send.call_args.args[1])
        self.assertIn('названия не сохранились', self.tg.send.call_args.args[1])

    async def test_private_sample_confirmation_keeps_prompt_until_key_arrives(self):
        sender = types.User(20, first_name='Участник')
        base = 'https://api.example.net/v1'
        key = 'sk-' + 'samplevalue0123456789'

        def private(id, text):
            message = types.Message(id, types.PeerUser(20), datetime.now(timezone.utc), text,
                                    from_id=types.PeerUser(20))
            return SimpleNamespace(id=id, chat_id=20, message=message, raw_text=text, mentioned=False,
                                   is_reply=False, is_group=False, is_private=True,
                                   get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))

        self.tg.send = AsyncMock(side_effect=[21, 22, 23, 24, 25])
        self.rt.model.completion.side_effect = [
            {}, {}, self.tool_step('send_api_sample', {}), self.tool_step('send_api_sample', {}),
        ]
        catalog = ProbeResult('Каталог моделей доступен · найдено 2', 200, catalog=True,
                              model_ids=('demo/first', 'demo/second'), model_count=2)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(return_value=catalog)), \
                patch('app.telegram_api_checks.probe_sample',
                      new=AsyncMock(return_value=ProbeResult('Модель ответила.', 200, sample='Привет!'))) as sample:
            await self.tg.on_message(private(11, f'Проверь API {base}\n{key}'))
            sample.assert_not_awaited()
            await self.tg.on_message(private(12, 'проверь запросом: привет'))
            self.assertIn('Привет!', self.tg.send.call_args.args[1])
            await self.tg.on_message(private(13, 'проверь запросом: привет'))
            self.tg.api_checks = TelegramApiChecks(self.tg)
            self.tg.api_checks.model = self.rt.model
            await self.tg.on_message(private(14, 'да из прошлой проверки'))
            self.assertEqual(sample.await_count, 1)
            self.assertIn('Пришли API-ключ отдельным сообщением', self.tg.send.call_args.args[1])
            self.assertIn(base, self.tg.send.call_args.args[1])
            self.assertEqual(self.db.rows('SELECT prompt FROM api_pending_samples'), [{'prompt': 'привет'}])
            await self.tg.on_message(private(15, 'API-ключ: demo-fresh-credential'))
        self.assertEqual([call.args for call in sample.await_args_list],
                         [(base, 'demo/first', 'привет', key), (base, 'demo/first', 'привет', 'demo-fresh-credential')])
        self.assertIn('Привет!', self.tg.send.call_args.args[1])
        self.assertEqual(self.db.rows('SELECT prompt FROM api_pending_samples'), [])
        self.assertNotIn(key, repr(self.db.context_history(20)))
        self.assertNotIn('demo-fresh-credential', repr(self.db.context_history(20)))

    async def test_compound_request_gives_agent_catalog_and_sample_tools_without_the_key(self):
        sender = types.User(20, first_name='Участник')
        base = 'https://api.example.net/v1'
        key = 'sk-' + 'samplevalue9876543210'
        text = f'проверь апи {base}\n{key} запросом привет'
        message = types.Message(11, types.PeerUser(20), datetime.now(timezone.utc), text,
                                from_id=types.PeerUser(20))
        event = SimpleNamespace(id=11, chat_id=20, message=message, raw_text=text, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=21)
        self.rt.model.completion.side_effect = [
            self.tool_step('read_api_catalog', {}),
            self.tool_step('send_api_sample', {'model': 'unknown/never-send'}),
            {'tool_calls': [
                self.tool_step('send_api_sample', {'model': 'demo/second'})['tool_calls'][0],
                {'id': 'duplicate', 'type': 'function', 'function': {
                    'name': 'send_api_sample', 'arguments': '{"model":"demo/first"}',
                }},
            ]},
        ]
        catalog = ProbeResult('Каталог моделей доступен · найдено 2', 200, catalog=True,
                              model_ids=('demo/first', 'demo/second'), model_count=2)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(return_value=catalog)) as check, \
                patch('app.telegram_api_checks.probe_sample',
                      new=AsyncMock(return_value=ProbeResult('Модель ответила.', 200, sample='Привет!'))) as sample:
            await self.tg.on_message(event)
        check.assert_awaited_once_with(base, key)
        sample.assert_awaited_once_with(base, 'demo/second', 'привет', key)
        self.assertIn('demo/second', self.tg.send.call_args.args[1])
        self.assertIn('Привет!', self.tg.send.call_args.args[1])
        self.assertNotIn(key, repr(self.rt.model.completion.await_args_list))
        self.assertNotIn(key, repr(self.db.context_history(20)))
        self.assertIn('demo/second', self.db.rows('SELECT catalogs FROM api_dialog_checks')[0]['catalogs'])

    async def test_confirmation_recovers_sample_previously_routed_as_normal_chat(self):
        sender = types.User(20, first_name='Участник')
        self.db.upsert_contact(20, sender.first_name)
        base = 'https://api.example.net/v1'
        self.db.execute('INSERT INTO api_dialog_checks VALUES (?,?,?,?,?,?,?)',
                        (20, 0, 20, 0, 10, 11, json.dumps([{'url': base, 'ids': ['demo/first'], 'count': 1}])))
        self.db.message(20, 'user', 'проверь запросом: привет', 12)
        self.db.message(20, 'assistant', 'Какой API проверить?', 13)
        request = 'да из прошлой проверки'
        message = types.Message(14, types.PeerUser(20), datetime.now(timezone.utc), request,
                                from_id=types.PeerUser(20))
        event = SimpleNamespace(id=14, chat_id=20, message=message, raw_text=request, mentioned=False,
                                is_reply=False, is_group=False, is_private=True,
                                get_sender=AsyncMock(return_value=sender), get_chat=AsyncMock(return_value=sender))
        self.tg.send = AsyncMock(return_value=15)
        with patch('app.telegram_api_checks.probe_sample', new=AsyncMock()) as sample:
            await self.tg.on_message(event)
        sample.assert_not_awaited()
        self.assertIn('Пришли API-ключ отдельным сообщением', self.tg.send.call_args.args[1])
        self.assertIn(base, self.tg.send.call_args.args[1])
        self.assertEqual(self.db.rows('SELECT prompt FROM api_pending_samples'), [{'prompt': 'привет'}])

    async def test_supplied_key_in_api_topic_is_never_stored_or_attached(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        base = 'https://api.example.net/v1'
        key = 'test-explicit-key-2026'
        event = self.event(60, f'Даша, проверь API {base}/models\nAuthorization: Bearer {key}')
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        self.tg.send = AsyncMock(return_value=61)
        with patch('app.telegram_api_checks.probe_catalog',
                   new=AsyncMock(return_value=ProbeResult('Каталог моделей доступен', 200, catalog=True))) as probe:
            await self.tg.on_message(event)
        probe.assert_awaited_once_with(base, key)
        self.assertIn('Каталог моделей доступен', self.tg.send.call_args.args[1])
        self.assertNotIn('checked_topic_keys', self.tg.send.call_args.kwargs)
        self.assertNotIn(key, str(self.rt.model.completion.await_args_list))
        rows = self.db.group_chain(fixtures.CHAT, 60, 1)
        self.assertIn('[скрыт]', rows[0]['text'])
        self.assertNotIn(key, rows[0]['text'])

    async def test_ambiguous_request_does_not_send_key_to_either_server(self):
        request = ('Даша, проверь API https://api.example.net/v1 https://extra.example.net/v1\n'
                   'API-ключ: demo-bearer-0123456789')
        self.tg.send = AsyncMock(return_value=61)
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock()) as probe:
            await self.tg.on_message(self.event(60, request))
        probe.assert_not_awaited()
        self.assertIn('один ключ и один', self.tg.send.call_args.args[1])

    async def test_agent_calls_tool_and_writes_response_from_fresh_results(self):
        tool = {'id': 'use-tool', 'type': 'function',
                'function': {'name': 'verify_api', 'arguments': '{"ids":[1]}'}}
        self.rt.model.completion.side_effect = [
            {'tool_calls': [tool]}, {'content': '{"intro":"Есть результат по каталогу."}'},
            {'tool_calls': [tool]}, {'content': '{"intro":"Повторила проверку."}'},
        ]
        base = 'https://api.example.net/v1'
        urls = [base, base + '/videos', base + '/images/generations']
        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(side_effect=[
                ProbeResult('Каталог моделей доступен · найдено 6', 200, catalog=True),
                ProbeResult('Лимит запросов исчерпан', 429)])) as probe:
            report = await self.tg.api_checks.check_answer(urls, keys={base: 'private-test-key123'})
            again = (await self.tg.api_checks.check_answer(urls)).text
        answer = report.text
        self.assertEqual(report.bases_with_keys, (base,))
        self.assertEqual(probe.await_count, 2)
        self.assertIn('Есть результат по каталогу.', answer)
        self.assertIn('найдено 6', answer)
        self.assertIn('Повторила проверку.', again)
        self.assertIn('Лимит запросов исчерпан', again)
        self.assertEqual(answer.count('**api.example.net**'), 1)
        plan, draft, _, _ = self.rt.model.completion.await_args_list
        self.assertEqual(plan.kwargs['tool_schema'][0]['function']['name'], 'verify_api')
        facts = next(row['content'] for row in draft.args[0] if row['role'] == 'tool')
        self.assertIn('найдено 6', facts)
        self.assertNotIn('private-test-key123', str(self.rt.model.completion.await_args_list))

    async def test_check_result_attaches_only_unchanged_keys_from_successful_same_topic_services(self):
        self.chat.forum = True
        self.db.update_settings({SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        good = 'https://good.example.net/v1'
        bad = 'https://bad.example.net/v1'
        demo = 'demo-test-key123'
        rejected = 'demo-rejected456'
        lookup = self.message(59, f'Нашла API.\n{good}\n{bad}\nhttps://t.me/c/123/42/20\nhttps://t.me/c/123/42/21',
                              sender=fixtures.SELF, out=True)
        accepted_post = self.message(20, f'API-ключ: {demo}\nЭндпоинт: {good}', sender=fixtures.SELF, out=True)
        rejected_post = self.message(21, f'API-ключ: {rejected}\nЭндпоинт: {bad}', sender=fixtures.SELF, out=True)
        for item in (lookup, accepted_post, rejected_post):
            item.reply_to = types.MessageReplyHeader(reply_to_msg_id=42, forum_topic=True)
        event = self.event(60, 'найди апи и проверь на работоспособность', reply=59)
        event.message.reply_to = types.MessageReplyHeader(reply_to_msg_id=59, reply_to_top_id=42, forum_topic=True)
        event.get_reply_message.return_value = lookup
        self.tg.client.get_messages.side_effect = lambda chat, **kw: [accepted_post, rejected_post] if 'ids' in kw else []
        self.tg.send = AsyncMock(return_value=61)
        self.rt.model.completion.side_effect = [
            self.tool_step('verify_topic_apis', {}),
            self.tool_step('select_topic_api_keys', {}),
            {'content': 'Один каталог ответил. Ключ к нему прикреплю ниже.'},
        ]

        with patch('app.telegram_api_checks.probe_catalog', new=AsyncMock(side_effect=[
                ProbeResult('Каталог моделей доступен', 200, catalog=True), ProbeResult('Ключ не принят', 401)])) as probe:
            await self.tg.on_message(event)

        self.assertEqual([call.args for call in probe.await_args_list], [(good, demo), (bad, rejected)])
        report = self.tg.send.call_args
        attachment = report.kwargs['checked_topic_keys']
        self.assertNotIn(demo, report.args[1])
        self.assertNotIn(demo, str(self.rt.model.completion.await_args_list))
        self.assertEqual(await attachment.resolve(self.tg, self.chat, fixtures.CHAT, 60), [(good, demo)])
        accepted_post.message = f'API-ключ: demo-replaced789\nЭндпоинт: {good}'
        self.assertEqual(await attachment.resolve(self.tg, self.chat, fixtures.CHAT, 60), [])
