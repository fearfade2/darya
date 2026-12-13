"""Private, explicitly entered owner mode. No model or Telegram action can invoke it."""
from __future__ import annotations

import asyncio
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import time

from telethon import types

from .privacy import redact_credentials, redact_locations

SOCKET = '/run/darya-codex.sock'
TTL = 1800
HELLO = ('Codex включён на сервере. Напиши задачу обычным текстом.\n'
         '.status — состояние, .diff — правки, .apply — применить и перезапустить Дашу.\n'
         '.cancel — отменить задачу и сбросить копию. .exit — вернуться к Даше.\n'
         'После 30 минут простоя режим закроется. Не присылай секреты.')
COMMANDS = {'.codex', '.exit', '.cancel', '.status', '.diff', '.apply', '.restart', '.help'}


def clean(text):
    return redact_locations(redact_credentials(text))


def original(message):
    if any(getattr(message, key, None) for key in (
            'out', 'post', 'fwd_from', 'via_bot_id', 'via_business_bot_id', 'edit_date',
            'from_scheduled', 'quick_reply_shortcut_id', 'action', 'via_bot_name')):
        return False
    if getattr(message, 'media', None) and not isinstance(message.media, types.MessageMediaWebPage):
        return False
    return not any(isinstance(e, (types.MessageEntityBlockquote, types.MessageEntityPre,
                                  types.MessageEntityCode)) for e in (message.entities or []))


class OwnerCodex:
    def __init__(self, telegram):
        self.tg = telegram
        pin = os.environ.get('DARYA_CODEX_OWNER', '')
        self.pin = int(pin) if pin.isdecimal() else 0
        self.reader = self.writer = self.task = self.timer = None
        self.account = self.last_id = 0
        self.patch = {}
        self.deadline = 0
        self.lock = asyncio.Lock()

    def valid(self):
        return (self.pin > 0 and self.tg.store.settings()['owner_id'] == self.pin
                and self.account and self.account == self.tg.account_id)

    def close(self):
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()
        if self.timer:
            self.timer.cancel()
        if self.writer:
            self.writer.close()
        self.timer = self.writer = self.reader = self.task = None
        self.account = 0
        self.patch = {}

    def touch(self):
        if self.timer:
            self.timer.cancel()
        self.deadline = time.time() + TTL
        self.timer = asyncio.get_running_loop().call_later(TTL, self.close)

    async def say(self, text):
        if not self.valid():
            return
        text = clean(text)
        for pos in range(0, min(len(text), 12000), 2000):
            if not self.valid():
                break
            await self.tg.client.send_message(self.pin, text[pos:pos+2000], parse_mode=None, link_preview=False)

    async def open(self):
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_unix_connection(SOCKET, limit=2_500_000), 5)
        self.writer.write(b'OPEN\n')
        await self.writer.drain()
        reply = json.loads(await asyncio.wait_for(self.reader.readline(), 15))
        if not reply.get('ready'):
            if reply.get('error') == 'login':
                await self.say('Нужен вход в Codex на сервере. Пароль в чат не отправляй.')
                self.close()
                return
            raise ConnectionError
        self.touch()
        await self.say(HELLO)

    async def run(self, prompt):
        try:
            self.patch = {}
            await self.say('Codex · Задача принята. Для отмены — .cancel')
            if not self.valid():
                self.close()
                return
            self.writer.write((json.dumps(prompt, ensure_ascii=False) + '\n').encode())
            await self.writer.drain()
            reply = json.loads(await asyncio.wait_for(self.reader.readline(), 915))
            if not self.valid():
                self.close()
                return
            if 'answer' not in reply:
                raise RuntimeError
            self.touch()
            await self.say('Codex · ' + reply['answer'])
            if reply.get('blocked'):
                await self.say('В копии есть недопустимые изменения или ошибка синтаксиса. Применение заблокировано. Попроси исправить или введи .cancel.')
            elif reply.get('changes'):
                self.patch = reply['changes']
                await self.say('Только в копии проекта\n' + '\n'.join(sorted(self.patch)) +
                               '\n.diff — проверить. .apply — применить на сервере и перезапустить Дашу. .exit — отбросить.')
        except Exception as exc:
            self.tg.store.event('Codex · ' + type(exc).__name__, 'error')
            try:
                await self.say('Задача прервана. На сервер ничего не применено. Вернулась в обычный режим. Для новой сессии — .codex')
            finally:
                self.close()
        finally:
            if self.task is asyncio.current_task():
                self.task = None

    def diff(self):
        rows = []
        for name, (_, text) in self.patch.items():
            if not re.fullmatch(r'(?:app|tests|web)/[a-zA-Z0-9_.-]+', name):
                raise ValueError
            path = Path(__file__).resolve().parents[1] / name
            if path.is_symlink():
                raise ValueError
            before = path.read_text().splitlines() if path.exists() else []
            rows.extend(difflib.unified_diff(before, text.splitlines(), name, name, n=2, lineterm=''))
        result = '\n'.join(rows)
        return result[:10800] + ('\n… Большая правка. Попроси Codex объяснить детали.' if len(result) > 10800 else '')

    async def deploy(self, restart):
        folder = self.tg.store.directory
        target = folder / 'codex-request.json'
        if target.exists() or (folder / 'codex-running.json').exists():
            await self.say('Предыдущая установка ещё не завершена.')
            return
        if not restart and not self.patch:
            await self.say('Нет готовых изменений.')
            return
        if restart and self.patch:
            await self.say('Есть правки. Используй .apply или сначала отбрось их через .cancel.')
            return
        await self.say('Передаю запрос на перезапуск. Режим закроется. Итог можно проверить командой .status.')
        if not self.valid():
            return
        request = dict(owner=self.pin, created=time.time(), changes=self.patch, restart=restart)
        tmp = target.with_suffix('.tmp')
        tmp.write_text(json.dumps(request, ensure_ascii=False))
        tmp.replace(target)
        self.close()

    async def handle(self, event, sender):
        text = (getattr(event, 'raw_text', None) or '').strip()
        if self.account and not self.valid():
            self.close()
        if not self.pin or getattr(sender, 'id', None) != self.pin or not event.is_private or event.is_group:
            return text.casefold() == '.codex'
        async with self.lock:
            return await self._handle(event, sender, text)

    async def _handle(self, event, sender, text):
        cmd = text.casefold()
        if self.account and (not self.valid() or time.time() >= self.deadline):
            self.close()
            if cmd != '.codex':
                return True
        if not self.account and cmd not in COMMANDS:
            return False
        msg = event.message
        if not (self.pin > 0 and event.is_private and not event.is_group
                and isinstance(sender, types.User) and not sender.bot
                and self.pin == self.tg.store.settings()['owner_id'] == sender.id
                == event.sender_id == event.chat_id == getattr(msg.peer_id, 'user_id', None)
                and self.tg.account_id and self.tg.account_id != self.pin):
            return cmd == '.codex'
        if not self.account and cmd not in ('.codex', '.status'):
            return cmd in COMMANDS
        if not msg.date or abs(time.time() - msg.date.timestamp()) > 120 or msg.id <= self.last_id:
            return True
        self.last_id = msg.id
        if not original(msg) or not text:
            if self.account and not getattr(msg, 'edit_date', None):
                await self.say('Codex принимает только прямой текст без пересылок, цитат и вложений.')
            return True
        if not self.account and cmd == '.status':
            result = self.tg.store.directory / 'codex-result.txt'
            busy = any((self.tg.store.directory / name).exists() for name in ('codex-running.json', 'codex-request.json'))
            self.account = self.tg.account_id
            try:
                await self.say('Идёт установка.' if busy else 'Обычный режим. ' + (result.read_text() if result.is_file() else 'Вход — .codex'))
            finally:
                self.close()
            return True
        if self.account and cmd in ('.exit', '.cancel'):
            account = self.account
            self.close()
            self.account = account
            self.touch()
            if cmd == '.exit':
                try:
                    await self.say('Сессия Codex закрыта. Снова обычный режим Даши.')
                finally:
                    self.close()
                return True
            cmd = '.codex'
        if cmd == '.codex' and not self.writer:
            self.account = self.tg.account_id
            self.touch()
            self.task = asyncio.current_task()
            try:
                await self.open()
            except Exception:
                try:
                    await self.say('Codex сейчас недоступен. Осталась в обычном режиме.')
                finally:
                    self.close()
            finally:
                if self.task is asyncio.current_task():
                    self.task = None
            return True
        self.touch()
        if cmd == '.status':
            free = shutil.disk_usage(self.tg.store.directory).free / 2**30
            load = os.getloadavg()[0]
            await self.say(f'Codex · {"работаю" if self.task else "готов"} · изменено файлов {len(self.patch)}\n'
                           f'Свободно {free:.1f} ГБ · нагрузка за минуту {load:.2f}')
        elif self.task:
            await self.say('Codex занят. Дождись ответа или введи .cancel. Сообщение не поставлено в очередь.')
        elif cmd in ('.codex', '.help'):
            await self.say(HELLO)
        elif cmd == '.diff':
            await self.say(self.diff() or 'В копии нет готовых правок.')
        elif cmd in ('.apply', '.restart'):
            await self.deploy(cmd == '.restart')
        elif len(text) > 8192 or clean(text) != text:
            await self.say('Сократи запрос или убери приватные данные. Текст в Codex не передан.')
        elif text.startswith('.'):
            await self.say('Неизвестная команда. Список — .help')
        else:
            self.task = asyncio.create_task(self.run(text))
        return True
