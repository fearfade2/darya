import asyncio
from datetime import datetime, timezone
import unittest
from unittest.mock import AsyncMock

from telethon import errors, functions, types

from app.telegram import DeliveryUnconfirmed, Telegram, sent_message_id
from telegram_fixtures import TelegramFixture, GROUP, SELF


class DeliveryConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.request = functions.messages.SendMessageRequest(
            types.InputPeerChannel(100, 123), 'Привет!', random_id=987,
            reply_to=types.InputReplyToMessage(500))

    def updates(self, *values):
        return types.Updates(list(values), [], [], datetime.now(timezone.utc), 0)

    def test_matching_random_id_confirms_send_without_a_message_object(self):
        result = self.updates(types.UpdateMessageID(501, 987), types.UpdateMessageID(999, 123))
        self.assertEqual(sent_message_id(self.request, result), 501)

    def test_original_empty_channel_message_without_random_mapping_is_confirmed(self):
        result = self.updates(types.UpdateNewChannelMessage(types.MessageEmpty(501, types.PeerChannel(100)), 1, 1))
        self.assertEqual(sent_message_id(self.request, result), 501)

    def test_short_private_send_confirmation_is_supported(self):
        result = types.UpdateShortSentMessage(501, 1, 1, datetime.now(timezone.utc), out=True)
        self.assertEqual(sent_message_id(self.request, result), 501)

    def test_other_chat_or_ambiguous_messages_cannot_confirm_this_send(self):
        other = types.UpdateNewChannelMessage(types.MessageEmpty(501, types.PeerChannel(200)), 1, 1)
        first = types.UpdateNewChannelMessage(types.MessageEmpty(502, types.PeerChannel(100)), 1, 1)
        second = types.UpdateNewChannelMessage(types.MessageEmpty(503, types.PeerChannel(100)), 1, 1)
        for result in (self.updates(other), self.updates(first, second), None):
            with self.subTest(result=result), self.assertRaises(DeliveryUnconfirmed):
                sent_message_id(self.request, result)

    def test_full_outgoing_message_matches_text_peer_and_reply(self):
        message = types.Message(501, types.PeerChannel(100), datetime.now(timezone.utc), 'Привет!', out=True,
                                reply_to=types.MessageReplyHeader(reply_to_msg_id=500))
        self.assertEqual(sent_message_id(self.request, self.updates(types.UpdateNewChannelMessage(message, 1, 1))), 501)
        message.out = False
        with self.assertRaises(DeliveryUnconfirmed):
            sent_message_id(self.request, self.updates(types.UpdateNewChannelMessage(message, 1, 1)))


class GroupDeliveryTests(TelegramFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store.update_settings({'group_auto_reply_enabled': True, 'group_burst_window': 0,
                                    'online_during_reply': False, 'read_receipts_enabled': False})
        self.rt.telegram.send = Telegram.send.__get__(self.rt.telegram, Telegram)
        self.client.get_input_entity.return_value = types.InputPeerChannel(100, 123)
        self.client.get_input_entity.side_effect = None
        self.rt.model.run = AsyncMock(return_value='Привет!')
        self.client.get_messages.return_value = types.Message(
            501, types.PeerChannel(100), datetime.now(timezone.utc), 'Привет!', out=True,
            from_id=types.PeerUser(SELF), reply_to=types.MessageReplyHeader(reply_to_msg_id=500))
        self.sends = []
        self.confirm = True

        async def request(value):
            if isinstance(value, functions.messages.SendMessageRequest):
                self.sends.append(value)
                updates = ([types.UpdateNewChannelMessage(types.MessageEmpty(501, types.PeerChannel(100)), 1, 1)]
                           if self.confirm else [])
                return types.Updates(updates, [], [], datetime.now(timezone.utc), 0)
            return True

        self.client.side_effect = request

    async def receive_greeting(self, telegram_id=500):
        self.store.group_message(GROUP, telegram_id, 'Даша привет', sender_id=20, sender_name='Саша')
        self.rt.receive(GROUP, 'Даша привет', telegram_id, sender_id=20, sender_name='Саша', group_direct=True)
        await asyncio.wait_for(asyncio.gather(*list(self.rt.work), return_exceptions=True), 5)

    async def test_explicit_rejection_is_failed_and_new_reply_resumes_after_permissions_recover(self):
        original = self.client.side_effect
        rejected = []
        async def blocked(request):
            if isinstance(request, functions.messages.SendMessageRequest):
                rejected.append(request)
                raise errors.UserBannedInChannelError(None)
            return await original(request)
        self.client.side_effect = blocked
        await self.receive_greeting()
        self.assertEqual(self.store.rows('SELECT status FROM pending_replies'), [{'status': 'failed'}])
        self.assertGreater(self.store.rows('SELECT telegram_ms FROM direct_requests')[0]['telegram_ms'], 0)
        self.assertLessEqual(self.rt.write_forbidden_until[GROUP] - __import__('time').time(), 30)
        self.assertEqual(self.store.rows("SELECT id FROM messages WHERE role='assistant'"), [])
        self.rt.telegram.group_write_permissions = AsyncMock(return_value={'can_send_text': True})
        await self.receive_greeting(600)
        self.rt.telegram.group_write_permissions.assert_not_awaited()
        self.rt.model.run.assert_awaited_once()
        self.assertEqual(len(rejected), 1)
        self.rt.write_forbidden_until[GROUP] = 0
        self.client.side_effect = original
        self.client.get_messages.return_value.reply_to = types.MessageReplyHeader(reply_to_msg_id=700)
        await self.receive_greeting(700)
        self.rt.telegram.group_write_permissions.assert_awaited_once_with(GROUP)
        self.assertNotIn(GROUP, self.rt.write_forbidden_until)
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0].reply_to.reply_to_msg_id, 700)
        self.assertEqual(self.store.rows('SELECT * FROM pending_replies'), [])

    async def test_remaining_restrictions_stop_generation_and_retry_only_the_permission_read(self):
        self.rt.write_forbidden_until[GROUP] = 0
        self.rt.telegram.group_write_permissions = AsyncMock(return_value={'can_send_text': False})
        await self.receive_greeting()
        await self.receive_greeting(600)
        self.rt.telegram.group_write_permissions.assert_awaited_once_with(GROUP)
        self.rt.model.run.assert_not_awaited()
        self.client.assert_not_awaited()
        self.assertEqual(self.rt.group_pending, {})

    async def test_permission_read_failure_cannot_reenable_a_forbidden_send(self):
        self.rt.write_forbidden_until[GROUP] = 0
        self.rt.telegram.group_write_permissions = AsyncMock(side_effect=ValueError('Telegram не ответил'))
        await self.receive_greeting()
        self.rt.model.run.assert_not_awaited()
        self.client.assert_not_awaited()
        self.assertIn(GROUP, self.rt.write_forbidden_until)

    async def test_group_reply_is_sent_once_and_saved_after_empty_confirmation(self):
        await self.receive_greeting()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0].reply_to.reply_to_msg_id, 500)
        self.client.get_messages.assert_awaited_once_with(types.InputPeerChannel(100, 123), ids=501)
        self.assertEqual(self.store.rows('SELECT * FROM pending_replies'), [])
        saved = self.store.rows("SELECT telegram_id,text FROM messages WHERE role='assistant'")
        self.assertEqual(saved, [{'telegram_id': 501, 'text': 'Привет!'}])
        self.rt.group_conversation.remember(GROUP, types.MessageEmpty(501, types.PeerChannel(100)))
        history = self.store.group_history(GROUP)[-1]
        self.assertEqual((history['text'], history['reply_to'], history['outgoing'], history['sender_id']),
                         ('Привет!', 500, 1, SELF))

    async def test_missing_confirmation_preserves_uncertainty_and_never_resends(self):
        self.confirm = False
        await self.receive_greeting()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.store.rows('SELECT status FROM pending_replies'), [{'status': 'uncertain'}])
        self.assertEqual(self.store.rows("SELECT id FROM messages WHERE role='assistant'"), [])
        self.assertFalse(self.rt.receive(GROUP, 'Даша привет', 500, sender_id=20, group_direct=True))
        self.assertEqual(len(self.sends), 1)

    async def test_empty_confirmation_for_an_absent_message_is_not_reported_as_delivered(self):
        self.client.get_messages.return_value = None
        await self.receive_greeting()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.store.rows('SELECT status FROM pending_replies'), [{'status': 'uncertain'}])
        self.assertEqual(self.store.rows("SELECT id FROM messages WHERE role='assistant'"), [])
        self.assertIn('ответ отсутствует в чате', self.store.rows('SELECT error FROM pending_replies')[0]['error'])

    async def test_read_failure_after_dispatch_does_not_repeat_the_send(self):
        self.client.get_messages.side_effect = TimeoutError()
        await self.receive_greeting()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.store.rows('SELECT status FROM pending_replies'), [{'status': 'uncertain'}])
