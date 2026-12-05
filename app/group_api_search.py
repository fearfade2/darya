"""Find API references in the Telegram topic where the request was made."""
import re
from urllib.parse import urlsplit

from telethon import types, utils

from .group_conversation import topic_id


HISTORY_LIMIT = 500
API = re.compile(r'\b(?:api|апи|апиш\w*|эндпоинт\w*)\b', re.I)
VIDEO = re.compile(r'видео|(?:^|[^a-z])(?:video|veo[23]?|kling|hunyuanvideo|hailuo)(?:[^a-z]|$)', re.I)
SEARCH = re.compile(r'^\s*(?:найди|поищи|посмотри|покажи|скинь|пришли|покидай|где)\b', re.I)
IN_TOPIC = re.compile(
    r'\b(?:тут|здесь|в эт(?:ой теме|ом чате|ой группе)|в теме|в истории|выше|'
    r'которые?\s+(?:ты\s+)?(?:скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*))\b', re.I)
SELF_POSTS = re.compile(
    r'\bты\s+(?:скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*)\b', re.I)
URL = re.compile(r'https?://[^\s<>"`«»]+', re.I)
REQUEST = re.compile(r'\b(?:найди|поищи|подскажите?|нуж[еаы]н?\w*|ищу|скиньте|дайте|есть у кого)\b', re.I)


def parse_api_search(text):
    if not (SEARCH.search(text) and API.search(text) and IN_TOPIC.search(text)):
        return None
    return bool(VIDEO.search(text)), bool(SELF_POSTS.search(text))


def message_urls(message):
    urls = URL.findall(message.message or '')
    if message.entities:
        urls.extend(entity.url for entity in message.entities if isinstance(entity, types.MessageEntityTextUrl))
    return urls


def api_endpoint_urls(message, video=False, *, explicit=False):
    text = message.message or ''
    for url in message_urls(message):
        try:
            parts = urlsplit(url.rstrip('.,;!…)]'))
            host = parts.hostname or ''
        except ValueError:
            continue
        if (parts.scheme not in {'http', 'https'} or parts.username is not None
                or not re.fullmatch(r'[a-z0-9.-]{1,253}', host)
                or '.' not in host or host in {'t.me', 'telegram.me', 'www.t.me'}):
            continue
        shown = parts._replace(query='', fragment='').geturl()
        if not (explicit or API.search(text) or API.search(shown) or re.search(r'/(?:v\d+|models|docs)(?:/|$)', parts.path)):
            continue
        if not video or VIDEO.search(text) or VIDEO.search(shown):
            yield shown


def matching_references(message, video):
    text = message.message or ''
    references = {(parts.hostname, parts.path.rstrip('/'))
                  for parts in map(urlsplit, api_endpoint_urls(message, video))}
    if references:
        return references
    if not message_urls(message) and API.search(text) and (not video or VIDEO.search(text)):
        # A post can name a source without a clickable URL.
        if not REQUEST.search(text) and '?' not in text and re.search(r'\b(?:работает|наш[её]л|проверил\w*|'
                                                                     r'генериру\w*|документаци\w*|эндпоинт\w*)\b', text, re.I):
            return {('', str(message.id))}
    return set()


def api_topic(chat, message):
    return topic_id(message) or int(bool(getattr(chat, 'forum', False)))


def in_api_topic(chat, source, message, since):
    return (isinstance(message, types.Message) and message.chat_id == utils.get_peer_id(chat)
            and 0 < message.id < source.id and api_topic(chat, message) == api_topic(chat, source)
            and message.date and message.date.timestamp() >= since)


def api_message_prefix(chat, source):
    if not isinstance(chat, types.Channel):
        return ''
    prefix = f'https://t.me/{chat.username}' if chat.username else f'https://t.me/c/{chat.id}'
    topic = api_topic(chat, source)
    return f'{prefix}/{topic}/' if topic > 1 else f'{prefix}/'


async def api_history(client, chat, source, since):
    scope_topic = api_topic(chat, source)
    thread = {'reply_to': scope_topic} if scope_topic > 1 else {}
    async for message in client.iter_messages(chat, limit=HISTORY_LIMIT, max_id=source.id, **thread):
        if in_api_topic(chat, source, message, since):
            yield message


async def search_topic_apis(client, chat, source, *, video, own_posts, account_id, since=0):
    seen = set()
    found = []
    prefix = api_message_prefix(chat, source)
    async for message in api_history(client, chat, source, since):
        if own_posts and not (message.out or message.sender_id == account_id):
            continue
        references = matching_references(message, video)
        if not references - seen:
            continue
        seen.update(references)
        link = f'{prefix}{message.id}' if prefix else f'сообщение №{message.id}'
        found.append(f'• {link}')
        if len(found) == 6:
            break
    place = 'в этой теме' if getattr(chat, 'forum', False) else 'в этом чате'
    subject = 'API для генерации видео' if video else 'API'
    if not found:
        return f'Не нашла {subject} {place} в последних {HISTORY_LIMIT} сообщениях.'
    return f'Нашла {subject} {place}. Вот исходные сообщения:\n' + '\n'.join(found)
