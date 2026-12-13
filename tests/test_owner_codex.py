import asyncio
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
from telethon import types
from app.owner_codex import OwnerCodex
from deploy.codex import apply as release


class OwnerModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = NS(settings=lambda: dict(owner_id=42), directory=self.path, event=Mock())
        self.tg = NS(account_id=7, store=self.store, client=NS(send_message=AsyncMock()))
        self.mode = OwnerCodex(self.tg)
        self.mode.pin = 42
        self.addCleanup(self.mode.close)
        self.reader, self.writer = asyncio.StreamReader(), Mock(drain=AsyncMock())
        self.reader.feed_data(b'{"ready":true}\n')
        p = patch('asyncio.open_unix_connection', new=AsyncMock(return_value=(self.reader,self.writer)))
        self.connect = p.start()
        self.addCleanup(p.stop)
        self.seq = 0

    async def send(self, text, uid=42, group=False, age=0, **extra):
        self.seq += 1
        msg = NS(id=self.seq, date=datetime.now(timezone.utc)-timedelta(seconds=age),
                 peer_id=types.PeerUser(uid), entities=[], **extra)
        event = NS(raw_text=text, is_private=not group, is_group=group, chat_id=uid, sender_id=uid, message=msg)
        return await self.mode.handle(event, types.User(id=uid))

    async def test_only_direct_owner(self):
        for kwargs in [dict(uid=11),dict(group=True),dict(age=600),dict(out=True),dict(edit_date=1),
                       dict(fwd_from=1),dict(via_bot_id=1),dict(from_scheduled=True),dict(media=1)]:
            await self.send('.codex', **kwargs)
        self.connect.assert_not_called()
        self.assertFalse(await self.send('объясни .codex'))
        self.assertTrue(await self.send('.codex'))
        self.assertFalse(await self.send('hello',uid=11))
        self.assertFalse(await self.send('hello',group=True))
        await self.send('hello',fwd_from=1)
        self.writer.write.assert_called_once_with(b'OPEN\n')
        self.store.settings=lambda: dict(owner_id=11)
        await self.send('.codex',uid=11)
        self.writer.close.assert_called_once()
        self.assertFalse(self.mode.account)

    async def test_continue_and_exit(self):
        await self.send('.codex')
        for prompt in ('проверь код', 'продолжай'):
            self.reader.feed_data(b'{"answer":"ok","changes":{}}\n')
            await self.send(prompt)
            await self.mode.task
            self.assertEqual(json.loads(self.writer.write.call_args.args[0]),prompt)
        self.connect.assert_awaited_once()
        await self.send('.exit')
        self.assertFalse(await self.send('привет'))
        self.writer.close.assert_called_once()

    async def test_explicit_confirmation(self):
        await self.send('.codex')
        self.reader.feed_data(b'{"answer":"ok","changes":{"tests/temp.py":[null,"n=3"]}}\n')
        await self.send('сделай')
        await self.mode.task
        file = self.path / 'codex-request.json'
        await self.send('.apply', uid=11)
        await self.send('.apply', group=True)
        await self.send('.apply', fwd_from=1)
        self.assertFalse(file.exists())
        await self.send('.apply')
        self.assertEqual(json.loads(file.read_text())['owner'],42)
        self.assertFalse(self.mode.account)

    async def test_exit_aborts(self):
        await self.send('.codex')
        await self.send('проверь')
        task=self.mode.task
        await self.send('.exit')
        await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertFalse(self.mode.account)

    async def test_paths_and_rollback(self):
        for name in ['../bad.py','app/telegram.py','data/key.py','app/../user.py','app/owner_codex.py']:
            with self.assertRaises(ValueError):
                release.validate(self.path,{name:[None,'a=1']})
        (self.path/'app').mkdir()
        f=self.path/'app/example.py'
        f.write_text('n=1')
        with self.assertRaises(ValueError):
            release.validate(self.path,{'app/example.py':['wrong','n=2']})
        with patch.object(release,'service'),patch.object(release,'healthy',side_effect=[False,True,True]):
            change={'app/example.py':[release.digest(f),'n=2']}
            release.install(self.path,change)
            self.assertEqual(f.read_text(),'n=1')
            release.install(self.path,change)
            self.assertEqual(f.read_text(),'n=2')
