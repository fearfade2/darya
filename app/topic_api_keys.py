"""Keys the owner has made available to participants in one forum topic."""

import re
import time
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit

from telethon import types, utils

from .group_api_search import public_api_url
from .group_conversation import topic_id as message_topic


STORE_FIELD = 'published_topic_api_keys'
SOURCE_FIELD = 'api_keys_from_topic_posts'
TOPIC_LINK = re.compile(r'https://t\.me/c/([0-9]{1,14})/([0-9]{1,10})/?')
KEY = re.compile(r'[A-Za-z0-9_.+/=-]{8,300}')
SHARE = '/share_api_key'
UNSHARE = '/unshare_api_key'
POST_KEY = re.compile(
    r'^\s*(?:api[ _-]?(?:key|ключ)|ключ[ \t]+api)[ \t]*[:=—][ \t]*\n?[ \t]*'
    r'`?([A-Za-z0-9_.+/=-]{8,300})`?[ \t]*$', re.I | re.M)
POST_ENDPOINT = re.compile(
    r'^[ \t]*(?:эндпоинт|endpoint|base[ _-]?(?:url|address)|базовый[ \t]+url(?:[ \t]+api)?)'
    r'[ \t]*[:=—][ \t]*`?(https://[^\s`<>]+)', re.I | re.M)
HISTORY_DUMP = re.compile(r'^\s*\d{1,15}\s*\|\s*\d{4}-\d\d-\d\d', re.M)


def api_base(value):
    cleaned = public_api_url(value)
    if not cleaned:
        return ''
    parts = urlsplit(cleaned)
    if parts.scheme != 'https' or parts.port not in (None, 443):
        return ''
    return parts._replace(netloc=parts.hostname, path=parts.path.rstrip('/')).geturl()


def topic_keys(store, chat_id, topic_id, urls=()):
    saved = store.secrets().get(STORE_FIELD, {})
    owner = store.settings()['owner_id']
    topic = saved.get(f'{chat_id}/{topic_id}', {})
    targets = {base for value in urls if (base := api_base(value))}
    approved = [(base, item['key']) for base, item in topic.items() if item['owner'] == owner
                and (not targets or any(url == base or url.startswith(base + '/') for url in targets))]
    return approved if targets or len(approved) == 1 else []


def topic_posts_enabled(store, chat_id, topic_id):
    grants = store.settings().get(SOURCE_FIELD, {})
    return bool(topic_id and grants.get(f'{chat_id}/{topic_id}') == store.settings()['owner_id'])


def published_post_pairs(post, account_id):
    """Read only a standalone publication authored by this Telegram account."""
    if (not isinstance(post, types.Message) or post.sender_id != account_id or not post.out
            or post.fwd_from or post.via_bot_id
            or any(isinstance(entity, types.MessageEntityBlockquote) for entity in post.entities or [])):
        return []
    text = post.message or ''
    if HISTORY_DUMP.search(text):
        return []
    keys = list(POST_KEY.finditer(text))
    pairs = []
    for index, key in enumerate(keys):
        end = keys[index + 1].start() if index + 1 < len(keys) else len(text)
        urls = {base for match in POST_ENDPOINT.finditer(text, key.end(), end) if (base := api_base(match[1]))}
        if len(urls) == 1:
            pairs.append((urls.pop(), key[1]))
    return pairs


def matches_topic_api(base, urls):
    return not urls or any(target == base or target.startswith(base + '/') for target in urls)


@dataclass(frozen=True)
class CheckedTopicKeys:
    topic: int
    post_ids: tuple[int, ...]
    since: float
    fingerprints: dict[str, str]

    @classmethod
    def from_check(cls, topic, post_ids, since, bases, keys):
        fingerprints = {base: sha256(keys[base].encode()).hexdigest() for base in bases}
        return cls(topic, post_ids, since, fingerprints)

    async def resolve(self, telegram, peer, chat_id, before_id):
        if not topic_posts_enabled(telegram.store, chat_id, self.topic):
            return []
        targets = tuple(self.fingerprints)
        keys = dict(await keys_from_topic_posts(
            telegram, peer, chat_id, self.topic, before_id, self.post_ids, targets, self.since
        ))
        keys.update(topic_keys(telegram.store, chat_id, self.topic, targets))
        if not topic_posts_enabled(telegram.store, chat_id, self.topic):
            return []
        return [(base, keys[base]) for base in targets if base in keys
                and sha256(keys[base].encode()).hexdigest() == self.fingerprints[base]]


async def keys_from_topic_posts(telegram, peer, chat_id, topic_id, before_id, post_ids, urls, since):
    if not post_ids or not topic_posts_enabled(telegram.store, chat_id, topic_id):
        return []
    posts = await telegram.client.get_messages(peer, ids=list(post_ids))
    keys = {}
    for post in posts:
        if (not isinstance(post, types.Message) or post.id not in post_ids or post.id >= before_id
                or post.chat_id != chat_id or not post.date or post.date.timestamp() < since
                or (message_topic(post) or 1) != topic_id):
            continue
        for base, key in published_post_pairs(post, telegram.account_id):
            if matches_topic_api(base, urls):
                keys.setdefault(base, key)
    if not topic_posts_enabled(telegram.store, chat_id, topic_id):
        return []
    return list(keys.items()) if urls or len(keys) == 1 else []


async def configure_topic_key(telegram, event, sender):
    parts = (getattr(event, 'raw_text', '') or '').split()
    if not parts or parts[0].lower() not in {SHARE, UNSHARE}:
        return False
    store = telegram.store
    msg = event.message
    if (not event.is_private or not isinstance(sender, types.User) or sender.id != store.settings()['owner_id']
            or sender.id != event.chat_id or msg.fwd_from or msg.via_bot_id or msg.edit_date
            or not msg.date or abs(time.time() - msg.date.timestamp()) > 300):
        return True
    sharing = parts[0].lower() == SHARE
    target = TOPIC_LINK.fullmatch(parts[1]) if len(parts) > 1 else None
    base = api_base(parts[2]) if len(parts) > 2 else ''
    key = parts[3] if len(parts) == 4 else ''
    if (not target or int(target[1]) <= 0 or int(target[2]) <= 0 or not base or len(base) > 160
            or base != parts[2].rstrip('/')
            or (sharing and not KEY.fullmatch(key)) or (not sharing and len(parts) != 3)):
        answer = ('Формат: /share_api_key ссылка_на_тему базовый_HTTPS_адрес ключ_для_публикации\n'
                  'Чтобы снять с публикации: /unshare_api_key ссылка_на_тему базовый_HTTPS_адрес')
    else:
        chat_id = utils.get_peer_id(types.PeerChannel(int(target[1])))
        scope = f'{chat_id}/{int(target[2])}'
        saved = store.secrets().get(STORE_FIELD, {})
        topic = saved.get(scope, {})
        if sharing:
            topic[base] = {'owner': sender.id, 'key': key}
            saved[scope] = topic
            answer = f'Разрешила выдавать ключ для {base} в указанной теме по запросу.'
        else:
            topic.pop(base, None)
            if not topic:
                saved.pop(scope, None)
            answer = f'Сняла ключ для {base} с публикации в этой теме.'
        store.update_secrets({STORE_FIELD: saved})
    store.upsert_contact(sender.id, sender.first_name or 'Владелец', sender.username or '')
    await telegram.send(sender.id, answer, immediate=True, reply_to=event.id)
    return True
