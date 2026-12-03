from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from telethon import errors, types

from telegram_fixtures import TelegramFixture, GROUP


class GroupWritePermissionsTests(TelegramFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.permissions = NS(participant=NS(banned_rights=None, left=False),
                              is_admin=False, is_creator=False, post_messages=False, has_left=False)
        self.client.get_permissions.return_value = self.permissions

    async def check(self):
        return await self.rt.telegram.group_write_permissions(GROUP)

    async def test_unrestricted_member_can_send(self):
        self.assertTrue((await self.check())['can_send_text'])

    async def test_individual_plain_text_ban_is_detected(self):
        self.permissions.participant.banned_rights = types.ChatBannedRights(None, send_plain=True)
        result = await self.check()
        self.assertFalse(result['can_send_text'])
        self.assertEqual(result['restrictions'], ['send_plain'])
        self.assertIsNone(result['restricted_until'])

    async def test_default_restriction_applies_to_members(self):
        self.channel.default_banned_rights = types.ChatBannedRights(None, send_messages=True)
        self.assertFalse((await self.check())['can_send_text'])

    async def test_administrator_can_send_despite_default_member_restriction(self):
        self.channel.default_banned_rights = types.ChatBannedRights(None, send_plain=True)
        self.permissions.is_admin = True
        result = await self.check()
        self.assertTrue(result['can_send_text'])
        self.assertTrue(result['administrator'])

    async def test_expired_personal_restriction_does_not_block_recovery(self):
        self.permissions.participant.banned_rights = types.ChatBannedRights(
            datetime.now(timezone.utc) - timedelta(seconds=5), send_plain=True)
        self.assertTrue((await self.check())['can_send_text'])

    async def test_permanent_default_ban_dominates_personal_expiry(self):
        self.channel.default_banned_rights = types.ChatBannedRights(None, send_messages=True)
        self.permissions.participant.banned_rights = types.ChatBannedRights(
            datetime.now(timezone.utc) + timedelta(minutes=5), send_plain=True)
        result = await self.check()
        self.assertFalse(result['can_send_text'])
        self.assertIsNone(result['restricted_until'])

    async def test_kicked_member_has_no_write_access(self):
        self.permissions.participant.left = True
        self.assertFalse((await self.check())['can_send_text'])

    async def test_private_group_error_is_reported_as_lost_access(self):
        self.client.get_permissions.side_effect = errors.ChannelPrivateError(None)
        result = await self.check()
        self.assertFalse(result['can_send_text'])
        self.assertEqual(result['restrictions'], ['no_group_access'])

    async def test_channel_info_exposes_current_own_restrictions(self):
        self.channel.default_banned_rights = types.ChatBannedRights(None, send_plain=True)
        self.client.return_value = NS(full_chat=NS(about='', participants_count=12), chats=[self.channel])
        result = await self.execute({'action': 'channel_info', 'recipient': str(GROUP)})
        self.assertFalse(result['own_permissions']['can_send_text'])
        self.assertEqual(result['own_permissions']['restrictions'], ['send_plain'])
        self.rt.telegram.send.assert_not_awaited()
