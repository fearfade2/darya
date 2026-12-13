import asyncio
import sqlite3
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from telethon import types

from app.ai import ModelUnavailable
from app.dialogs import current_dialog
from app.group_conversation import public_request
from app.store import Store
from tests import test_chat_fallback as fallback
from tests import test_forum_routing as forum
from tests import test_group_cadence as cadence

CHAT, SELF = cadence.CHAT, cadence.SELF


class GroupRoutingTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = cadence.GroupCadenceTests.asyncTearDown
    event = cadence.GroupCadenceTests.event
    message = cadence.GroupCadenceTests.message
    forum_event = forum.ForumRoutingTests.forum_event
    finish = cadence.GroupCadenceTests.finish
    receive = cadence.GroupCadenceTests.receive

    async def asyncSetUp(self):
        await cadence.GroupCadenceTests.asyncSetUp(self)
        self.chat.forum = True
        self.db.update_settings({'group_auto_reply_enabled': False, 'group_public_requests_enabled': True})

    async def test_admin_thanks_stays_in_forum_topic_and_is_sent_only_once(self):
        event = self.forum_event(500, 'Всем привет! Хочу сказать огромное спасибо администрации '
                                'этого форума за контент и отличную атмосферу 😁', 390)
        await self.tg.on_message(event)
        await self.tg.on_message(event)
        await self.finish()
        self.rt.model.completion.assert_not_awaited()
        self.rt.model.run.assert_awaited_once()
        self.assertTrue(self.rt.model.run.call_args.kwargs['require_text'])
        self.tg.send.assert_awaited_once()
        self.assertEqual(self.tg.send.call_args.kwargs['reply_to'], 500)
        self.assertEqual(self.db.group_topic(CHAT, 1000), 390)

    async def test_help_and_details_are_batched_by_topic_and_author(self):
        for event in (self.forum_event(500, 'Ребята, подскажите', 390),
                      self.forum_event(501, 'другая тема', 38),
                      self.forum_event(502, 'чужая реплика', 390, sender=11),
                      self.forum_event(503, 'не открывается проект', 390)):
            await self.tg.on_message(event)
        await self.finish()
        self.tg.send.assert_awaited_once()
        self.assertEqual(self.tg.send.call_args.kwargs['reply_to'], 503)
        self.assertEqual([r['telegram_id'] for r in self.db.history(CHAT) if r['role']=='user'], [500, 503])
        self.assertEqual(len(self.db.group_history(CHAT)), 5)

    async def test_disabled_public_still_collects_second_line_after_direct_ping(self):
        self.db.update_settings({'group_public_requests_enabled': False})
        await self.tg.on_message(self.forum_event(500, 'Кто знает, что делать?', 390))
        await self.tg.on_message(self.forum_event(501, 'Даша', 390))
        await self.tg.on_message(self.forum_event(502, 'не получается запустить', 390))
        await self.finish()
        self.tg.send.assert_awaited_once()
        self.assertEqual(self.tg.send.call_args.kwargs['reply_to'], 502)
        self.assertEqual(self.db.rows('SELECT message_id,batch_id FROM direct_requests'),
                         [{'message_id': 501, 'batch_id': 502}])

    async def test_other_people_quotes_forwarded_and_old_messages_are_left_alone(self):
        self.db.group_message(CHAT, 399, 'Обсуждаем проект', sender_id=20, sender_name='Антон', topic_id=390)
        events = [self.forum_event(500, 'Антон, где скачать архив?', 390),
                  self.forum_event(501, 'А как это работает?', 390, parent=399),
                  self.forum_event(502, 'Спасибо админам!', 390),
                  self.forum_event(503, 'Нужна помощь', 390),
                  self.forum_event(504, 'Обычная беседа', 390)]
        events[1].get_reply_message.return_value = self.message(399, 'Архив', sender=20)
        events[2].message.fwd_from = types.MessageFwdHeader(date=events[2].message.date)
        events[3].message.date -= timedelta(minutes=10)
        for event in events:
            await self.tg.on_message(event)
        await self.finish()
        self.tg.send.assert_not_awaited()
        self.rt.model.run.assert_not_awaited()
        self.rt.model.completion.assert_not_awaited()

    async def test_username_and_cached_reply_survive_missing_telegram_metadata(self):
        self.tg.account_username = 'darya_chat'
        await self.tg.on_message(self.forum_event(500, '@Darya_chat2, привет', 390))
        await self.tg.on_message(self.forum_event(501, '@Darya_Chat, привет', 390))
        await self.finish()
        event = self.forum_event(1001, 'Получилось!', 390, parent=1000)
        event.get_reply_message.side_effect = TimeoutError()
        await self.tg.on_message(event)
        await self.finish()
        self.assertEqual([c.kwargs['reply_to'] for c in self.tg.send.await_args_list], [501, 1001])

    async def test_forum_header_takes_priority_over_a_quote_from_another_topic(self):
        self.db.group_message(CHAT, 401, 'Другая тема', sender_id=20, topic_id=38)
        event = self.forum_event(500, 'Даша, помоги', 390, parent=401)
        event.get_reply_message.return_value = self.message(401, 'Другая тема', sender=20)
        await self.tg.on_message(event)
        await self.finish()
        self.assertEqual(self.db.group_topic(CHAT, 500), 390)
        self.assertEqual(self.db.group_topic(CHAT, 1000), 390)

    async def test_explicit_silence_cancels_both_direct_and_public_batches(self):
        await self.tg.on_message(self.forum_event(500, 'Даша, пожалуйста, не отвечай', 390))
        await self.tg.on_message(self.forum_event(501, 'Помогите с проектом', 38))
        await self.tg.on_message(self.forum_event(502, 'не надо отвечать', 38))
        await self.finish()
        self.rt.model.run.assert_not_awaited()
        self.tg.send.assert_not_awaited()

    async def test_expired_group_retry_does_not_send_after_restart(self):
        first = self.db.message(CHAT, 'user', 'Даша, привет', 500, sender_id=10, now=time.time()-360)
        self.db.execute('INSERT INTO pending_replies(contact_id,telegram_id,first_message_id,due) VALUES (?,?,?,0)',
                        (CHAT, 500, first))
        self.rt.start_reply_retry(CHAT, 500)
        await self.finish()
        self.rt.model.run.assert_not_awaited()
        self.assertEqual(self.db.rows('SELECT * FROM pending_replies'), [])

    async def test_public_switch_off_during_generation_cancels_dispatch(self):
        async def send(*args, before_dispatch, **kwargs):
            self.db.update_settings({'group_public_requests_enabled': False})
            before_dispatch()
            self.fail('unexpected delivery')
        self.tg.send.side_effect = send
        await self.tg.on_message(self.forum_event(500, 'Как скачать файл?', 390))
        await self.finish()
        self.tg.send.assert_awaited_once()
        self.assertFalse(self.db.rows("SELECT 1 FROM messages WHERE role='assistant'"))

    async def test_sticker_guard_does_not_replace_text_confirmation(self):
        async def reply(*args, **kwargs):
            self.rt.reply_states[CHAT]['conversation_media'] = 'sticker:1'
            return 'Привет!'
        async def extra(chat, guard, **kwargs):
            guard()
            raise OSError()
        self.rt.model.run.side_effect = reply
        self.rt.telegram_media.send_conversation_media = extra
        self.receive(1, 'Даша, привет', direct=True)
        await self.finish()
        self.assertEqual(self.db.rows('SELECT stage FROM direct_requests'), [{'stage':'Ответ отправлен'}])

    async def test_retry_for_one_person_survives_another_authors_success(self):
        self.rt.model.run.side_effect = [ModelUnavailable('busy', retry_after=1), 'Второй', 'Первый']
        self.receive(500, 'Даша, расскажи', author=10, topic=390, direct=True)
        self.receive(501, 'И мне расскажи', author=20, topic=38, direct=True)
        await asyncio.wait_for(self.finish(), 5)
        self.assertCountEqual([c.kwargs['reply_to'] for c in self.tg.send.await_args_list], [500, 501])
        self.assertEqual(self.db.rows('SELECT * FROM pending_replies'), [])
        self.assertEqual([r['stage'] for r in self.db.rows('SELECT stage FROM direct_requests')], ['Ответ отправлен'] * 2)

    async def test_two_pending_topics_resume_once_and_uncertain_stays_untouched(self):
        for msg, topic, status in [(500, 390, 'pending'), (501, 38, 'pending'), (502, 390, 'uncertain')]:
            self.db.group_message(CHAT, msg, 'Даша, вопрос', sender_id=10, topic_id=topic)
            first = self.db.message(CHAT, 'user', 'Даша, вопрос', msg, sender_id=10)
            self.db.execute('INSERT INTO pending_replies(contact_id,telegram_id,first_message_id,due,status) '
                            'VALUES (?,?,?,?,?)', (CHAT, msg, first, time.time(), status))
        self.rt.start_telegram = AsyncMock()
        self.rt.loop = AsyncMock()
        self.rt.monitor_chat_connection = AsyncMock()
        await self.rt.start()
        await asyncio.wait_for(self.finish(), 5)
        self.assertCountEqual([c.kwargs['reply_to'] for c in self.tg.send.await_args_list], [500, 501])
        self.assertEqual(self.db.rows('SELECT telegram_id,status FROM pending_replies'),
                         [{'telegram_id':502, 'status':'uncertain'}])


class PublicRequestTests(unittest.TestCase):
    def test_questions_help_and_thanks(self):
        for text in ['Где взять инструкцию?', 'Кто подскажет как собрать проект', 'Как подключить бота',
                     'Помогите с установкой', 'Есть у кого рабочий пример?', 'У всех сервер работает?',
                     'Благодарю администрацию форума', 'Админам огромное спасибо за помощь!']:
            with self.subTest(text=text):
                self.assertTrue(public_request(text))

    def test_not_a_general_request(self):
        for text in ['Спасибо!', '@ivan, помогите', 'Ты где?', 'Не нужна помощь', 'Привет всем',
                     'Он сказал «помогите»', 'Пример https://example.com/?q=test', '???', 'Не отвечайте, как это?']:
            with self.subTest(text=text):
                self.assertFalse(public_request(text))

    def test_legacy_queue_migration_preserves_private_and_group_records(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Store(Path(folder))
            db.upsert_contact(10, 'Private')
            db.upsert_contact(CHAT, 'Group', kind='group')
            db.db.executescript("""DROP TABLE pending_replies;
                CREATE TABLE pending_replies (contact_id INTEGER PRIMARY KEY, telegram_id INTEGER,
                first_message_id INTEGER, due REAL, attempts INTEGER, status TEXT, error TEXT);
                INSERT INTO pending_replies VALUES (10,1,1,0,2,'running','old');""")
            db.execute("INSERT INTO pending_replies VALUES (?,2,2,0,1,'dispatch','')", (CHAT,))
            db.close()
            db = Store(Path(folder))
            try:
                self.assertEqual(db.rows('SELECT status,attempts FROM pending_replies ORDER BY telegram_id'),
                                 [{'status':'pending','attempts':2}, {'status':'uncertain','attempts':1}])
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute('INSERT INTO pending_replies(contact_id,telegram_id,first_message_id,due) VALUES(10,3,3,0)')
            finally:
                db.close()


class BackgroundRequestTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fallback.ChatFallbackTests.asyncSetUp
    asyncTearDown = fallback.ChatFallbackTests.asyncTearDown
    backup = fallback.ChatFallbackTests.backup
    transport = fallback.ChatFallbackTests.transport

    async def test_group_uses_live_backup_until_monitor_confirms_recovery(self):
        primary, backup = self.model.configured_connections()
        self.model.provider_succeeded(primary)
        self.model.provider_failed(primary, ModelUnavailable('timeout'))
        self.model.provider_succeeded(backup)
        self.model.provider_health[primary['signature']]['retry_at'] = time.time() - 1
        self.transport(lambda request: fallback.answer('DARYAOK'))
        token = current_dialog.set((CHAT, 10, 0))
        try:
            await self.model.completion([])
            self.assertEqual([r.url.host for r in self.calls], ['backup.example.com'])
            await self.model.maintain_chat_connection()
            self.assertEqual(self.model.status()['active_id'], 'primary')
            self.assertEqual(len(self.calls), 2)
            self.assertIn('DARYAOK', self.calls[-1].content.decode())
            await self.model.completion([])
            self.assertEqual(self.calls[-1].url.host, 'primary.example.com')
        finally:
            current_dialog.reset(token)

    async def test_group_can_leave_a_failing_active_backup(self):
        self.model.provider_succeeded(self.model.configured_connections()[1])
        self.transport(lambda request: httpx.Response(503) if request.url.host == 'backup.example.com'
                       else fallback.answer())
        token = current_dialog.set((CHAT, 10, 0))
        try:
            await self.model.completion([])
        finally:
            current_dialog.reset(token)
        self.assertEqual([r.url.host for r in self.calls], ['backup.example.com', 'primary.example.com'])

    async def test_rejected_background_format_does_not_disable_chat(self):
        self.transport(lambda request: httpx.Response(400) if len(self.calls) == 1 else fallback.answer())
        await self.model.completion([], background=True, with_tools=False)
        await self.model.completion([])
        self.assertEqual([r.url.host for r in self.calls],
                         ['primary.example.com', 'backup.example.com', 'primary.example.com'])
