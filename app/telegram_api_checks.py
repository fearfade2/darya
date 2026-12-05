"""On-demand checks of public HTTPS endpoints mentioned in Telegram."""

import asyncio
import ipaddress
import re
import socket
import time
from urllib.parse import unquote, urlsplit

import httpx
from telethon import errors, types, utils

from .behavior import alias_names
from .group_api_search import (
    API, VIDEO, api_endpoint_urls, api_history, api_message_prefix, in_api_topic, message_urls, parse_api_search,
)
from .group_conversation import topic_root_reply
from .websites import _public_ip


CHECK = re.compile(r'^проверь(?:те)?\b', re.I)
THESE = re.compile(r'^проверь(?:те)?\s+(?:их|эти|те|все)\b', re.I)
AND_CHECK = re.compile(r'\bи\s+проверь(?:те)?\b', re.I)
SECRET_PATH = re.compile(r'(?:^|/)(?:sk-|gh[pousr]_|eyJ)[\w.-]{12,}|[A-Za-z0-9_-]{64,}')
MAX_ENDPOINTS = 4
GLOBAL_IPV6 = ipaddress.ip_network('2000::/3')


async def public_addresses(host):
    rows = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = sorted({ipaddress.ip_address(row[4][0]) for row in rows}, key=lambda ip: (ip.version, int(ip)))
    if not addresses or any(
        not _public_ip(str(ip)) or ip.is_multicast or (
            ip.version == 6 and (ip not in GLOBAL_IPV6 or ip.sixtofour or ip.teredo)
        )
        for ip in addresses
    ):
        raise ValueError('Адрес должен быть публичным')
    return addresses


async def probe_endpoint(url):
    parsed = urlsplit(url)
    try:
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.port not in (None, 443)
                or parsed.username is not None or SECRET_PATH.search(unquote(parsed.path))):
            raise ValueError()
        async with asyncio.timeout(7):
            addresses = await public_addresses(parsed.hostname)
            # Connect to the validated IP, preserving the original TLS name and HTTP Host.
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                for ip in addresses[:2]:
                    authority = f'[{ip}]' if ip.version == 6 else str(ip)
                    target = parsed._replace(netloc=authority, query='', fragment='').geturl()
                    try:
                        response = await client.request('HEAD', target, headers={'Host': parsed.hostname},
                                                        extensions={'sni_hostname': parsed.hostname})
                        return describe_status(response.status_code)
                    except httpx.ConnectError:
                        continue
        return 'соединение не установлено'
    except ValueError:
        return 'доступна проверка только публичных HTTPS-адресов без секретов'
    except socket.gaierror:
        return 'домен не разрешается'
    except (OSError, TimeoutError, httpx.HTTPError):
        return 'сервер не ответил вовремя или соединение прервалось'


def describe_status(code):
    if 200 <= code < 300:
        text = 'адрес отвечает'
    elif 300 <= code < 400:
        text = 'сервер перенаправляет'
    elif code == 401:
        text = 'требуется авторизация'
    elif code == 403:
        text = 'сервер ограничил доступ'
    elif code == 404:
        text = 'сервер ответил, путь не найден'
    elif code == 405:
        text = 'сервер ответил, метод проверки не поддерживается'
    elif code == 429:
        text = 'сервер ограничил частоту запросов'
    elif code >= 500:
        text = 'ошибка на стороне сервера'
    else:
        text = 'сервер отклонил проверку'
    return f'{text} (HTTP {code})'


class TelegramApiChecks:
    def __init__(self, telegram):
        self.telegram = telegram
        self.slots = asyncio.Semaphore(2)
        self.cooldowns = {}

    async def urls(self, event, chat, source, reply, since):
        urls = list(api_endpoint_urls(source, explicit=True))
        if urls:
            return urls[:MAX_ENDPOINTS]
        client = self.telegram.client
        if in_api_topic(chat, source, reply, since):
            urls = list(api_endpoint_urls(reply, explicit=True))
            if not urls and reply.sender_id == self.telegram.account_id and (reply.message or '').startswith('Нашла API'):
                prefix = api_message_prefix(chat, source)
                ids = [int(raw_id) for url in message_urls(reply)
                       if prefix and (raw_id := url.removeprefix(prefix)) != url and re.fullmatch(r'[0-9]{1,10}', raw_id)
                       and 0 < int(raw_id) < reply.id][:6]
                if ids:
                    for post in await client.get_messages(chat, ids=ids):
                        if in_api_topic(chat, source, post, since) and post.id in ids:
                            urls.extend(api_endpoint_urls(post))
            return urls
        if event.is_group and not event.is_reply:
            video = bool(VIDEO.search(source.message or ''))
            async for post in api_history(client, chat, source, since):
                urls.extend(api_endpoint_urls(post, video))
                if len(dict.fromkeys(urls)) >= MAX_ENDPOINTS:
                    break
        return urls

    async def handle(self, event, sender):
        tg, source = self.telegram, event.message
        text = event.raw_text or ''
        settings = tg.store.settings()
        names = alias_names(settings['group_aliases'])
        if tg.account_username:
            names.add('@' + tg.account_username.lower())
        prefix = '|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True))
        address = re.match(r'^\s*(?:' + prefix + r')[,\s:]+', text, re.I) if prefix else None
        command = text[address.end():] if address else text.lstrip()
        search_and_check = event.is_group and AND_CHECK.search(command) and parse_api_search(command) is not None
        if (not (CHECK.match(command) or search_and_check) or not isinstance(sender, types.User) or sender.bot
                or source.fwd_from or source.via_bot_id or source.edit_date or not source.date
                or abs(time.time() - source.date.timestamp()) > 300
                or not settings['enabled'] or event.is_group and not settings['group_enabled']
                or tg.store.dialog_blocked(event.chat_id) or tg.store.dialog_blocked(sender.id)):
            return False
        has_target = bool(API.search(command) or THESE.match(command) or message_urls(source))
        replying = event.is_reply and not topic_root_reply(source)
        if not (has_target or replying):
            return False
        direct = ((address and not text.lstrip().startswith('@') and settings['group_names_enabled'])
                  or (event.mentioned and settings['group_mentions_enabled']))
        reply = await event.get_reply_message() if replying else None
        if (event.is_group and not direct and not
                (reply and reply.sender_id == tg.account_id and settings['group_replies_enabled'])):
            return False
        if not has_target and not (reply and (API.search(reply.message or '') or message_urls(reply))):
            return False
        if event.is_private and sender.id == event.chat_id:
            name = ' '.join(filter(None, (sender.first_name, sender.last_name))) or 'Собеседник'
            tg.store.upsert_contact(sender.id, name, sender.username or '')
        if not tg.store.contact(event.chat_id)['enabled']:
            return True

        now = time.monotonic()
        self.cooldowns = {key: value for key, value in self.cooldowns.items() if value[0] > now}
        last = self.cooldowns.get(sender.id)
        if last and last[1] == (event.chat_id, event.id):
            return True
        if last or self.slots.locked():
            return True
        self.cooldowns[sender.id] = (now + 30, (event.chat_id, event.id))
        scope = tg.store.dialog_scope(event.chat_id, 0)
        reset = tg.store.rows('SELECT started FROM dialog_contexts WHERE contact_id=? AND sender_id=0', (event.chat_id,))
        async with self.slots:
            try:
                async with asyncio.timeout(15):
                    chat = await event.get_chat()
                    if chat is None or utils.get_peer_id(chat) != event.chat_id:
                        return True
                    urls = await self.urls(event, chat, source, reply, reset[0]['started'] if reset else 0)
            except (TimeoutError, errors.RPCError, OSError):
                answer = 'Не смогла прочитать исходное сообщение в Telegram.'
            else:
                endpoints = list(dict.fromkeys(urls))[:MAX_ENDPOINTS]
                if endpoints:
                    results = await asyncio.gather(*(probe_endpoint(url) for url in endpoints))
                    lines = [f'• {urlsplit(url).hostname} — {result}' for url, result in zip(endpoints, results)]
                    answer = '\n'.join(['Проверила доступность адресов:', *lines, '',
                                        'Проверка показывает ответ сервера. Для проверки генерации обычно нужен ключ.'])
                else:
                    answer = 'Не нашла адрес API. Пришли ссылку или ответь на сообщение с адресом.'
            settings = tg.store.settings()
            if (tg.store.scope_active(scope) and not tg.store.dialog_blocked(event.chat_id)
                    and settings['enabled'] and (not event.is_group or settings['group_enabled'])):
                await tg.send(event.chat_id, answer, immediate=True, reply_to=event.id)
        return True
