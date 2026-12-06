import json
import time
import unittest
from unittest.mock import AsyncMock, Mock

from telethon import types

from app.ai import ModelUnavailable
from app.topic_api_keys import SOURCE_FIELD
from app.topic_api_moderation import PLAN_VERSION, preview_response
from tests import test_group_admin as fixtures


class TopicApiModerationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.GroupAdminTests.asyncSetUp
    asyncTearDown = fixtures.GroupAdminTests.asyncTearDown
    event = fixtures.GroupAdminTests.event
    message = fixtures.GroupAdminTests.message
    entity = fixtures.GroupAdminTests.entity
    rpc = fixtures.GroupAdminTests.rpc

    def enable(self):
        self.chat.forum = True
        self.store.update_settings({'enabled': True, 'group_enabled': True,
                                    SOURCE_FIELD: {f'{fixtures.CHAT}/42': fixtures.OWNER}})
        self.tg.send = AsyncMock(side_effect=[70, 71, 72, 73])

    def in_topic(self, message, topic=42, reply=None):
        message.reply_to = types.MessageReplyHeader(
            reply_to_msg_id=reply or topic, reply_to_top_id=topic if reply else None, forum_topic=True
        )
        return message

    def cleanup_event(self, text='даша очисти все сообщения которые не по теме', **values):
        event = self.event(text, reply_user=None, **values)
        self.in_topic(event.message)
        return event

    async def test_agent_previews_then_accepts_confirmation_from_screenshot(self):
        self.enable()
        ordinary = self.in_topic(self.message(29, 10, 'Не прост спросить решил'))
        edited = self.in_topic(self.message(28, 10, 'Шутка про кота'))
        api = self.in_topic(self.message(27, 10, 'API-ключ: demo-test-key123\nЭндпоинт: https://api.example.net/v1'))
        nested = self.in_topic(self.message(26, 10, 'Проверь вот этот'), reply=27)
        other_topic = self.in_topic(self.message(25, 10, 'С праздником!'), topic=43)
        greeting = self.in_topic(self.message(30, 10, 'Привет!'), reply=27)
        old_command = self.in_topic(self.message(31, fixtures.OWNER, 'даша очисти все сообщения которые не по теме'))
        off_topic_link = self.in_topic(self.message(32, 10, 'Мем про кота: https://example.net/fun'))
        async def history():
            for message in (off_topic_link, old_command, greeting, ordinary, edited, api, nested, other_topic):
                yield message
        self.client.iter_messages = Mock(return_value=history())
        self.rt.model.completion.return_value = {'content': '{"off_topic_ids":[29,28,30,32]}'}
        event = self.cleanup_event(id=60)
        self.tg.api_checks.handle = AsyncMock(side_effect=AssertionError('Cleanup must bypass the API agent'))
        await self.tg.on_message(event)
        self.client.delete_messages.assert_not_awaited()
        self.tg.api_checks.handle.assert_not_awaited()
        self.assertIn('Предпросмотр очистки', self.tg.send.call_args.args[1])
        request = json.loads(self.rt.model.completion.call_args.args[0][-1]['content'])
        self.assertEqual({row['id'] for row in request}, {26, 28, 29, 30, 32})
        self.assertEqual(next(row['reply_to'] for row in request if row['id'] == 30), '[публикация с данными API]')
        self.assertNotIn('demo-test-key123', json.dumps(request))
        self.assertIn('https://t.me/c/123/42/30', self.tg.send.call_args.args[1])

        updated = self.in_topic(self.message(28, 10, 'Новый API https://api.changed.example.net/v1'))
        self.client.get_messages.side_effect = lambda chat, **kw: [ordinary, updated] if 'ids' in kw else []
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(1, 1)]
        confirmation = self.event('да все кроме публикаций ключей удали', id=63)
        self.in_topic(confirmation.message, reply=70)
        wrong_reply = self.event(confirmation.raw_text, id=62)
        self.in_topic(wrong_reply.message, reply=61)
        await self.tg.on_message(wrong_reply)
        self.client.delete_messages.assert_not_awaited()
        self.tg.api_checks.handle.assert_not_awaited()
        self.assertIn('[предпросмотр](https://t.me/c/123/42/70)', self.tg.send.call_args.args[1])
        self.assertTrue(await self.admin.api_moderation.handle(confirmation, await confirmation.get_sender()))
        self.client.delete_messages.assert_awaited_once_with(self.chat, [29], revoke=True)
        self.assertIn('Удалила сообщений: 1', self.tg.send.call_args.args[1])
        self.assertTrue(await self.admin.api_moderation.handle(confirmation, await confirmation.get_sender()))
        self.client.delete_messages.assert_awaited_once()

    def test_preview_confirmation_recognizes_explicit_intent_without_accepting_scope_changes(self):
        for wording in ('Да.', 'Да, удаляй', 'Удали эти сообщения', 'Подтверждаю очистку',
                        'Да, всё кроме публикаций ключей удали', 'Да, удали все кроме ключей и моделей'):
            self.assertEqual(preview_response(wording), 'confirm', wording)
        self.assertEqual(preview_response('да, но не удаляй'), 'cancel')
        self.assertEqual(preview_response('нет'), 'cancel')
        self.assertEqual(preview_response('нет там еще есть сообщения не по теме'), 'review')
        self.assertIsNone(preview_response('нет, там больше нет сообщений не по теме'))
        self.assertEqual(preview_response('да, удали еще сообщения в другой теме'), 'clarify')
        self.assertIsNone(preview_response('удали?'))

    async def test_affirmative_reply_needs_the_current_preview_and_preserves_a_changed_scope(self):
        self.enable()
        self.store.execute('INSERT INTO api_topic_cleanup_plans VALUES (?,?,?,?,?,?,?,?)',
                           (fixtures.CHAT, 42, fixtures.OWNER, 0, 60, 70,
                            json.dumps({'version': PLAN_VERSION, 'items': {'29': 'digest'}}), time.time()+300))
        stray = self.event('да удали всё', id=61)
        self.in_topic(stray.message, reply=68)
        self.assertTrue(await self.admin.api_moderation.handle(stray, await stray.get_sender()))
        self.assertIn('https://t.me/c/123/42/70', self.tg.send.call_args.args[1])
        changed = self.event('да удали еще всё в другой теме', id=62)
        self.in_topic(changed.message, reply=70)
        self.assertTrue(await self.admin.api_moderation.handle(changed, await changed.get_sender()))
        self.assertIn('этого предпросмотра', self.tg.send.call_args.args[1])
        self.client.delete_messages.assert_not_awaited()
        self.assertEqual(len(self.store.rows('SELECT preview_id FROM api_topic_cleanup_plans')), 1)

    async def test_confirmation_without_preview_explains_how_to_start(self):
        self.enable()
        ordinary = self.event('да', id=61)
        self.in_topic(ordinary.message, reply=68)
        self.assertFalse(await self.admin.api_moderation.handle(ordinary, await ordinary.get_sender()))
        confirmation = self.event('да все кроме публикаций ключей удали', id=62)
        self.in_topic(confirmation.message, reply=68)
        self.assertTrue(await self.admin.api_moderation.handle(confirmation, await confirmation.get_sender()))
        self.assertIn('Сначала нужен предпросмотр очистки', self.tg.send.call_args.args[1])
        self.client.delete_messages.assert_not_awaited()

    async def test_expired_preview_reports_expiry_without_deleting(self):
        self.enable()
        self.store.execute('INSERT INTO api_topic_cleanup_plans VALUES (?,?,?,?,?,?,?,?)',
                           (fixtures.CHAT, 42, fixtures.OWNER, 0, 60, 70,
                            json.dumps({'version': PLAN_VERSION, 'items': {'29': 'digest'}}), time.time()-2))
        confirmation = self.event('Да, удаляй', id=61)
        self.in_topic(confirmation.message, reply=70)
        self.assertTrue(await self.admin.api_moderation.handle(confirmation, await confirmation.get_sender()))
        self.assertIn('Срок предпросмотра истёк', self.tg.send.call_args.args[1])
        self.client.delete_messages.assert_not_awaited()

    async def test_clarification_from_screenshot_previews_and_rejects_another_participant(self):
        self.enable()
        command = 'удалять всё, кроме публикаций ключей/эндпоинтов/моделей'
        other = self.cleanup_event(command, id=60, user=20)
        self.assertFalse(await self.admin.api_moderation.handle(other, await other.get_sender()))
        self.rt.model.completion.assert_not_awaited()
        sender = self.cleanup_event(command, id=61)
        async def history():
            yield self.in_topic(self.message(30, 10, 'Привет!'))
        self.client.iter_messages = Mock(return_value=history())
        self.rt.model.completion.return_value = {'content': '{"off_topic_ids":[30]}'}
        self.assertTrue(await self.admin.api_moderation.handle(sender, await sender.get_sender()))
        self.rt.model.completion.assert_not_awaited()
        self.client.delete_messages.assert_not_awaited()
        self.assertIn('Привет', self.tg.send.call_args.args[1])

    async def test_publications_only_cleans_full_history_after_context_reset_in_batches(self):
        self.enable()
        self.store.execute('INSERT INTO dialog_contexts VALUES (?,0,0,?)', (fixtures.CHAT, time.time()+30))
        chatter = [self.in_topic(self.message(mid, fixtures.OWNER if mid % 2 else fixtures.SELF, 'Привет!'))
                   for mid in range(600, 94, -1)]
        api = self.in_topic(self.message(94, fixtures.OWNER, 'Ключ: demo_only_0123456789'))
        endpoint = self.in_topic(self.message(93, fixtures.SELF, 'POST /chat/completions'))
        pin = self.in_topic(self.message(92, fixtures.SELF, 'Закреплённое сообщение'))
        pin.pinned = True
        attachment = self.in_topic(self.message(91, fixtures.OWNER, ''))
        attachment.media = types.MessageMediaPhoto(photo=types.PhotoEmpty(111))
        neighbor = self.in_topic(self.message(90, fixtures.OWNER, 'Привет из другой темы'), topic=43)
        messages = {message.id: message for message in (*chatter, api, endpoint, pin, attachment, neighbor)}

        async def history():
            for message in messages.values():
                yield message

        self.client.iter_messages = Mock(return_value=history())
        event = self.cleanup_event('удали всё кроме публикаций ключей', id=650)
        await self.tg.on_message(event)
        self.client.iter_messages.assert_called_once_with(self.chat, limit=None, max_id=650, reply_to=42)
        self.assertIn('506 сообщений', self.tg.send.call_args.args[1])
        self.assertIn('https://t.me/c/123/42/95', self.tg.send.call_args.args[1])
        self.rt.model.completion.assert_not_awaited()
        self.client.delete_messages.assert_not_awaited()

        updated = self.in_topic(self.message(96, fixtures.SELF, 'Модели: gpt-demo'))
        messages[updated.id] = updated
        self.client.get_messages.side_effect = lambda chat, ids: [messages[mid] for mid in ids]
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(1, 1)]
        confirmation = self.event('Да, удаляй', id=651)
        self.in_topic(confirmation.message, reply=70)
        await self.tg.on_message(confirmation)
        batches = [call.args[1] for call in self.client.delete_messages.await_args_list]
        self.assertEqual(list(map(len, batches)), [100, 100, 100, 100, 100, 5])
        self.assertEqual({mid for batch in batches for mid in batch}, set(range(95, 601)) - {96})
        self.assertIn('Удалила сообщений: 505', self.tg.send.call_args.args[1])

    async def test_publications_only_replaces_old_preview_and_includes_both_requested_authors(self):
        self.enable()
        self.store.execute('INSERT INTO api_topic_cleanup_plans VALUES (?,?,?,?,?,?,?,?)',
                           (fixtures.CHAT, 42, fixtures.OWNER, 0, 60, 68,
                            json.dumps({'version': PLAN_VERSION, 'items': {'29': 'digest'}}), time.time()+300))
        bot = self.in_topic(self.message(29, fixtures.SELF, 'Не смогла разобрать историю темы.'))
        owner = self.in_topic(self.message(28, fixtures.OWNER, 'Да, удаляй'))
        other = self.in_topic(self.message(27, 10, 'Добрый вечер!'))
        api = self.in_topic(self.message(26, fixtures.OWNER, 'Эндпоинт: https://api.example.net/v1'))

        async def history():
            for message in (bot, owner, other, api):
                yield message

        self.client.iter_messages = Mock(return_value=history())
        event = self.event('удали также свои и мои сообщения не по теме публикации ключей', id=69)
        self.in_topic(event.message, reply=68)
        await self.tg.on_message(event)
        plan = self.store.rows('SELECT preview_id,fingerprints FROM api_topic_cleanup_plans')[0]
        self.assertEqual(plan['preview_id'], 70)
        self.assertEqual(set(json.loads(plan['fingerprints'])['items']), {'28', '29'})
        self.assertIn('Твои и мои сообщения', self.tg.send.call_args.args[1])
        self.client.delete_messages.assert_not_awaited()
        self.rt.model.completion.assert_not_awaited()

    async def test_cleanup_of_bot_and_requester_filters_authors_and_retries_invalid_classification(self):
        self.enable()
        bot = self.in_topic(self.message(29, fixtures.SELF, 'Привет!'))
        owner = self.in_topic(self.message(28, fixtures.OWNER, 'Анекдот про кота'))
        other = self.in_topic(self.message(27, 10, 'Добрый вечер!'))
        api = self.in_topic(self.message(26, fixtures.OWNER, 'Эндпоинт: https://api.example.net/v1'))
        async def history():
            for message in (bot, owner, other, api):
                yield message
        self.client.iter_messages = Mock(return_value=history())
        self.rt.model.completion.side_effect = [
            {'content': '{"off_topic_ids":[29,28,27]}'},
            {'content': '```json\n{"off_topic_ids":[29,28]}\n```'},
        ]
        event = self.cleanup_event('удали также свои и мои сообщения не по теме', id=60)
        self.tg.api_checks.handle = AsyncMock(side_effect=AssertionError('Cleanup must bypass the API agent'))
        await self.tg.on_message(event)
        self.tg.api_checks.handle.assert_not_awaited()
        self.assertIn('Твои и мои сообщения', self.tg.send.call_args.args[1])
        self.assertEqual(self.rt.model.completion.await_count, 2)
        for call in self.rt.model.completion.call_args_list:
            data = json.loads(call.args[0][-1]['content'])
            self.assertEqual({row['id'] for row in data}, {28, 29})
        self.client.delete_messages.assert_not_awaited()
        self.client.get_messages.side_effect = lambda chat, ids: [bot, owner, other, api]
        self.client.delete_messages.return_value = [types.messages.AffectedMessages(1, 1)]
        confirmation = self.event('Да, удаляй', id=61)
        self.in_topic(confirmation.message, reply=70)
        await self.tg.on_message(confirmation)
        self.client.delete_messages.assert_awaited_once_with(self.chat, [29, 28], revoke=True)

    async def test_reply_about_missed_messages_replaces_legacy_preview_for_the_same_authors(self):
        self.enable()
        bot = self.in_topic(self.message(29, fixtures.SELF, 'Привет!'))
        owner = self.in_topic(self.message(28, fixtures.OWNER, 'Анекдот про кота'))
        other = self.in_topic(self.message(27, 10, 'Добрый вечер!'))
        error = self.in_topic(self.message(26, fixtures.SELF, 'Не смогла разобрать историю темы. Ничего не удалила.'))

        async def history():
            for message in (bot, owner, other, error):
                yield message

        self.client.iter_messages = Mock(side_effect=lambda *args, **kwargs: history())
        self.rt.model.completion.side_effect = [
            {'content': '{"off_topic_ids":[29]}'},
            {'content': '{"off_topic_ids":[29,28]}'},
        ]
        self.tg.api_checks.handle = AsyncMock(side_effect=AssertionError('Cleanup must bypass the API agent'))
        source = self.cleanup_event('удали также свои и мои сообщения не по теме', id=60)
        await self.tg.on_message(source)
        plan = self.store.rows('SELECT fingerprints FROM api_topic_cleanup_plans')[0]
        data = json.loads(plan['fingerprints'])
        self.assertEqual(data.pop('authors'), [fixtures.OWNER, fixtures.SELF])
        self.store.execute('UPDATE api_topic_cleanup_plans SET fingerprints=?', (json.dumps(data),))
        self.client.get_messages.side_effect = lambda chat, ids: source.message

        feedback = self.event('нет там еще есть сообщения не по теме', id=71)
        self.in_topic(feedback.message, reply=70)
        await self.tg.on_message(feedback)
        self.tg.api_checks.handle.assert_not_awaited()
        request = self.rt.model.completion.call_args.args[0]
        self.assertIn('Перепроверь каждый пункт', request[0]['content'])
        self.assertEqual({row['id'] for row in json.loads(request[-1]['content'])}, {28, 29})
        plan = self.store.rows('SELECT preview_id, fingerprints FROM api_topic_cleanup_plans')[0]
        self.assertEqual(plan['preview_id'], 71)
        self.assertEqual(set(json.loads(plan['fingerprints'])['items']), {'28', '29'})
        self.assertIn('Твои и мои сообщения', self.tg.send.call_args.args[1])

        rejected = self.event('Да, удаляй', id=73)
        self.in_topic(rejected.message, reply=70)
        await self.tg.on_message(rejected)
        self.client.delete_messages.assert_not_awaited()

    async def test_unavailable_model_never_creates_a_plan_and_explains_the_failure(self):
        self.enable()
        async def history():
            yield self.in_topic(self.message(29, 10, 'Привет!'))
        self.client.iter_messages = Mock(return_value=history())
        self.rt.model.completion.side_effect = ModelUnavailable('Provider offline')
        event = self.cleanup_event(id=60)
        with self.assertLogs('app.topic_api_moderation', level='WARNING') as logs:
            await self.admin.api_moderation.handle(event, await event.get_sender())
        self.assertEqual(self.store.rows('SELECT preview_id FROM api_topic_cleanup_plans'), [])
        self.client.delete_messages.assert_not_awaited()
        self.assertIn('ModelUnavailable', logs.output[0])
        self.assertIn('Модель не ответила', self.tg.send.call_args.args[1])
        self.assertIn('Ничего не удалила', self.tg.send.call_args.args[1])

    async def test_old_preview_cannot_delete_after_policy_change(self):
        self.enable()
        self.store.execute('INSERT INTO api_topic_cleanup_plans VALUES (?,?,?,?,?,?,?,?)',
                           (fixtures.CHAT, 42, fixtures.OWNER, 0, 60, 70, '{"29":"old-digest"}', time.time()+300))
        confirmation = self.event('Подтверждаю', id=61)
        self.in_topic(confirmation.message, reply=70)
        handled = await self.admin.api_moderation.handle(confirmation, await confirmation.get_sender())
        self.assertTrue(handled)
        self.assertIn('старому отбору', self.tg.send.call_args.args[1])
        self.client.delete_messages.assert_not_awaited()
