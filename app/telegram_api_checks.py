"""On-demand checks of public HTTPS endpoints mentioned in Telegram."""

import asyncio
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import httpx
from telethon import errors, types, utils

from .behavior import alias_names
from .group_api_search import (
    API, IMAGE, PRIVATE_PATH, SEARCH, VIDEO, ApiSearch, add_api_entries, api_endpoint_urls, api_entries, api_history, api_topic,
    api_message_prefix, api_source_ids, format_api_entries, in_api_topic, message_urls, parse_api_search,
    search_topic_apis,
)
from .group_conversation import topic_root_reply
from .topic_api_keys import api_base, matches_topic_api, published_post_pairs, topic_keys, topic_posts_enabled
from .websites import _public_ip


CHECK = re.compile(r'^проверь(?:те)?\b', re.I)
THESE = re.compile(r'^проверь(?:те)?\s+(?:их|эти|те|все)\b', re.I)
AND_CHECK = re.compile(r'\bи\s+проверь(?:те)?\b', re.I)
FIND_ABOVE = re.compile(r'\b(?:выше\s+поищи|поищи\s+выше|найди\s+выше)\b', re.I)
ASK_KEY = re.compile(r'\b(?:ключ\w*|api\s*key|сам[уо]\s+(?:api|апи))\b', re.I)
SHORT_DETAILS = re.compile(r'(?:эндпоинт\w*\s+(?:и\s+)?(?:api|апи)|'
                           r'(?:api|апи)\s+(?:и\s+)?эндпоинт\w*)[\s.!?]*', re.I)
ONLY_WORKING = re.compile(r'\bтолько\s+(?:рабоч\w*|работающ\w*|доступн\w*)\b', re.I)
CHECK_ALL = re.compile(r'\bпроверь(?:те)?\s+все\b', re.I)
KEY_TARGET = re.compile(r'\b(?:от|для)\s+([a-z][a-z0-9._-]{1,39})(?![a-z0-9._-])', re.I)
MAX_ENDPOINTS = 4
MAX_ALL_ENDPOINTS = 12
GLOBAL_IPV6 = ipaddress.ip_network('2000::/3')


@dataclass(frozen=True)
class ProbeResult:
    text: str
    status_code: int = 0

    @property
    def reachable(self):
        return 200 <= self.status_code < 300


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
                or parsed.username is not None or PRIVATE_PATH.search(unquote(parsed.path))):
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
                        return ProbeResult(describe_status(response.status_code), response.status_code)
                    except httpx.ConnectError:
                        continue
        return ProbeResult('соединение не установлено')
    except ValueError:
        return ProbeResult('доступна проверка только публичных HTTPS-адресов без секретов')
    except socket.gaierror:
        return ProbeResult('домен не разрешается')
    except (OSError, TimeoutError, httpx.HTTPError):
        return ProbeResult('сервер не ответил вовремя или соединение прервалось')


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
        text = 'сервер ответил на HEAD, работа эндпоинта не подтверждена'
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

    async def referenced_posts(self, chat, source, reply, since):
        ids = api_source_ids(chat, source, reply)
        if not ids:
            return []
        posts = await self.telegram.client.get_messages(chat, ids=ids)
        return [post for post in posts if in_api_topic(chat, source, post, since) and post.id in ids]

    async def key_source_posts(self, chat, source, reply, since, urls, command):
        tg = self.telegram
        preferred = []
        if in_api_topic(chat, source, reply, since):
            preferred = [reply, *await self.referenced_posts(chat, source, reply, since)]
        label = KEY_TARGET.search(command) if not urls else None
        term = label[1].casefold() if label else ''
        found = {}

        def consider(post):
            for base, _ in published_post_pairs(post, tg.account_id):
                if matches_topic_api(base, urls) and (not term or term in post.message.casefold()):
                    found.setdefault(base, post.id)

        for post in preferred:
            consider(post)
        def all_targets_found():
            return bool(urls) and all(any(matches_topic_api(base, (url,)) for base in found) for url in urls)

        if not found or urls and not all_targets_found():
            async for post in api_history(tg.client, chat, source, since):
                consider(post)
                if len(found) >= 3 or all_targets_found():
                    break
        if not urls and len(found) != 1:
            return (), ()
        selected = tuple(list(found)[:3])
        return tuple(dict.fromkeys(found[base] for base in selected)), selected

    async def details(self, chat, source, reply, since, search, command, *, only_reply=False):
        intent = search or ApiSearch(bool(VIDEO.search(command)), bool(IMAGE.search(command)), False)
        requested = {'video': intent.video, 'image': intent.image}
        prefix = api_message_prefix(chat, source)
        prefer_reply = search is None or intent.own_posts or only_reply or ASK_KEY.search(command)
        if prefer_reply and in_api_topic(chat, source, reply, since):
            posts = await self.referenced_posts(chat, source, reply, since)
            reply_entries = list(api_entries(reply, prefix, **requested))
            hosts = {entry.host for entry in reply_entries}
            found = {}
            for post in posts:
                add_api_entries(found, api_entries(post, prefix, **requested), allowed_hosts=hosts)
            add_api_entries(found, reply_entries)
            if found:
                heading = 'Вот API и эндпоинты из сообщения, на которое ты ответил.'
                return heading + '\n\n' + format_api_entries(found, 3 if only_reply else 4)
        if only_reply:
            return 'Ответь «эндпоинт и апи» на сообщение со списком API или с адресом нужного сервиса.'
        return await search_topic_apis(self.telegram.client, chat, source, own_posts=intent.own_posts,
                                       account_id=self.telegram.account_id, since=since, **requested)

    async def urls(self, event, chat, source, reply, since, limit):
        urls = list(api_endpoint_urls(source, explicit=True))
        if urls:
            return urls
        client = self.telegram.client
        if in_api_topic(chat, source, reply, since):
            urls = list(api_endpoint_urls(reply, explicit=True))
            if not urls and reply.sender_id == self.telegram.account_id:
                for post in await self.referenced_posts(chat, source, reply, since):
                    urls.extend(api_endpoint_urls(post))
            return urls
        if event.is_group and not event.is_reply:
            video = bool(VIDEO.search(source.message or ''))
            async for post in api_history(client, chat, source, since):
                urls.extend(api_endpoint_urls(post, video))
                if len(dict.fromkeys(urls)) >= limit:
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
        source_access = event.is_group and topic_posts_enabled(tg.store, event.chat_id, api_topic(None, source) or 1)
        explicit_search = parse_api_search(command) if event.is_group else None
        search = explicit_search or (parse_api_search(command, topic_default=True) if source_access else None)
        check = CHECK.match(command) or (search is not None and AND_CHECK.search(command))
        check_limit = MAX_ALL_ENDPOINTS if CHECK_ALL.search(command) else MAX_ENDPOINTS
        short_details = bool(SHORT_DETAILS.fullmatch(command))
        replying = event.is_reply and not topic_root_reply(source)
        key_request = bool(event.is_group and SEARCH.match(command) and ASK_KEY.search(command)
                           and (API.search(command) or replying or source_access))
        follow_up = replying and (SEARCH.match(command) and (API.search(command) or ASK_KEY.search(command))
                                  or FIND_ABOVE.search(command))
        if (not (check or search is not None or follow_up or short_details or key_request)
                or not isinstance(sender, types.User) or sender.bot
                or source.fwd_from or source.via_bot_id or source.edit_date or not source.date
                or abs(time.time() - source.date.timestamp()) > 300
                or not settings['enabled'] or event.is_group and not settings['group_enabled']
                or tg.store.dialog_blocked(event.chat_id) or tg.store.dialog_blocked(sender.id)):
            return False
        has_target = bool(API.search(command) or THESE.match(command) or message_urls(source))
        if not (has_target or replying or key_request):
            return False
        direct = ((address and not text.lstrip().startswith('@') and settings['group_names_enabled'])
                  or (event.mentioned and settings['group_mentions_enabled']))
        reply = await event.get_reply_message() if replying else None
        if (event.is_group and not direct and not
                (reply and reply.sender_id == tg.account_id and settings['group_replies_enabled'])):
            return False
        if not (has_target or key_request) and not (reply and (API.search(reply.message or '') or message_urls(reply))):
            return False
        if not (check or short_details or key_request) and search is None and not (
            reply and (API.search(reply.message or '') or any(api_endpoint_urls(reply)))
        ):
            return False
        if event.is_private and sender.id == event.chat_id:
            name = ' '.join(filter(None, (sender.first_name, sender.last_name))) or 'Собеседник'
            tg.store.upsert_contact(sender.id, name, sender.username or '')
        if not tg.store.contact(event.chat_id)['enabled']:
            return True

        now = time.monotonic()
        self.cooldowns = {key: value for key, value in self.cooldowns.items() if value[0] > now}
        cooldown_key = (sender.id, bool(check))
        last = self.cooldowns.get(cooldown_key)
        if last and last[1] == (event.chat_id, event.id):
            return True
        if (last and check) or self.slots.locked():
            return True
        self.cooldowns[cooldown_key] = (now + 30, (event.chat_id, event.id))
        scope = tg.store.dialog_scope(event.chat_id, 0)
        reset = tg.store.rows('SELECT started FROM dialog_contexts WHERE contact_id=? AND sender_id=0', (event.chat_id,))
        async with self.slots:
            published_api = None
            topic_post_keys = None
            try:
                async with asyncio.timeout(15):
                    chat = await event.get_chat()
                    if chat is None or utils.get_peer_id(chat) != event.chat_id:
                        return True
                    since = reset[0]['started'] if reset else 0
                    if check:
                        urls = await self.urls(event, chat, source, reply, since, check_limit)
                    else:
                        direct_key = (key_request and not replying and explicit_search is None
                                      and not (search and (search.video or search.image)))
                        answer = '' if direct_key else await self.details(
                            chat, source, reply, since, search, command, only_reply=short_details)
                        if event.is_group and (key_request or short_details or ASK_KEY.search(command)):
                            origin = source if direct_key else SimpleNamespace(message=answer, entities=[])
                            urls = tuple(api_endpoint_urls(origin, explicit=True))
                            topic = api_topic(chat, source)
                            if source_access and getattr(chat, 'forum', False) and (urls or direct_key or key_request):
                                bases = tuple(dict.fromkeys(base for url in urls if (base := api_base(url))))
                                post_ids, selected = await self.key_source_posts(chat, source, reply, since, bases, command)
                                if post_ids:
                                    topic_post_keys = (topic, selected, post_ids, since)
                                    if not answer:
                                        answer = 'Вот ключ из моей публикации в этой теме.'
                            if not topic_post_keys and (urls or direct_key) and topic_keys(tg.store, event.chat_id, topic, urls):
                                published_api = (topic, urls)
                                if not answer:
                                    answer = 'API-ключ, опубликованный для этой темы.'
                            elif not topic_post_keys and key_request:
                                note = 'Не нашла подходящий ключ в своих публикациях в этой теме. Укажи адрес API или ответь на пост с ним.'
                                answer = answer + '\n\n' + note if answer else note
            except (TimeoutError, errors.RPCError, OSError):
                answer = 'Не смогла прочитать исходное сообщение в Telegram.'
            else:
                if check:
                    answer = await self.check_answer(urls, limit=check_limit, only_working=bool(ONLY_WORKING.search(command)))
            settings = tg.store.settings()
            if (tg.store.scope_active(scope) and not tg.store.dialog_blocked(event.chat_id)
                    and settings['enabled'] and (not event.is_group or settings['group_enabled'])):
                shared = {}
                if topic_post_keys:
                    shared['topic_post_keys'] = topic_post_keys
                elif published_api:
                    shared['published_api'] = published_api
                await tg.send(event.chat_id, answer[:2500] if shared else answer[:3800],
                              immediate=True, reply_to=event.id, **shared)
        return True

    async def check_answer(self, urls, *, limit=MAX_ENDPOINTS, only_working=False):
        unique = list(dict.fromkeys(urls))
        endpoints = unique[:limit]
        if not endpoints:
            return 'Не нашла адрес API. Пришли ссылку или ответь на сообщение с адресом.'
        results = []
        for i in range(0, len(endpoints), MAX_ENDPOINTS):
            batch = endpoints[i:i + MAX_ENDPOINTS]
            results.extend(zip(batch, await asyncio.gather(*(probe_endpoint(url) for url in batch))))
        lines = [f'• {url} — {result.text}' for url, result in results if result.reachable or not only_working]
        limit_note = f'Проверила первые {len(endpoints)} адресов из {len(unique)}.' if len(unique) > limit else ''
        if only_working and not lines:
            return 'Ни один из проверенных адресов не получил успешного ответа на HEAD. Рабочую генерацию подтвердить не удалось.' + (
                '\n' + limit_note if limit_note else '')
        heading = 'Адреса, успешно ответившие на HEAD:' if only_working else 'Результаты проверки доступности:'
        notes = [part for part in (limit_note, 'Это проверка доступности по HEAD. Генерацию не запускала.') if part]
        return '\n'.join([heading, *lines, '', *notes])
