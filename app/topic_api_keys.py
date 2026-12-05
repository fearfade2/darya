"""Keys the owner explicitly publishes for participants in one forum topic."""

import re
import time
from urllib.parse import urlsplit

from telethon import types, utils

from .group_api_search import public_api_url


STORE_FIELD = 'published_topic_api_keys'
TOPIC_LINK = re.compile(r'https://t\.me/c/([0-9]{1,14})/([0-9]{1,10})/?')
KEY = re.compile(r'[A-Za-z0-9_.+/=-]{8,300}')
SHARE = '/share_api_key'
UNSHARE = '/unshare_api_key'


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
