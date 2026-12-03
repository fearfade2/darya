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


def matching_references(message, video):
    text = message.message or ''
    urls = URL.findall(text)
    if message.entities:
        urls.extend(entity.url for entity in message.entities if isinstance(entity, types.MessageEntityTextUrl))
    references = set()
    for url in urls:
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
        if not (API.search(text) or API.search(shown) or re.search(r'/(?:v\d+|models|docs)(?:/|$)', parts.path)):
            continue
        if not video or VIDEO.search(text) or VIDEO.search(shown):
            references.add((host, parts.path.rstrip('/')))
    if references:
        return references
    if not urls and API.search(text) and (not video or VIDEO.search(text)):
        # A post can name a source without a clickable URL.
        if not REQUEST.search(text) and '?' not in text and re.search(r'\b(?:работает|наш[её]л|проверил\w*|'
                                                                     r'генериру\w*|документаци\w*|эндпоинт\w*)\b', text, re.I):
            return {('', str(message.id))}
    return set()


async def search_topic_apis(client, chat, source, *, video, own_posts, account_id, since=0):
    chat_id = utils.get_peer_id(chat)
    topic = topic_id(source)
    main_topic = 1 if getattr(chat, 'forum', False) else 0
    scope_topic = topic or main_topic
    thread = {'reply_to': scope_topic} if scope_topic > 1 else {}
    seen = set()
    found = []
    async for message in client.iter_messages(chat, limit=HISTORY_LIMIT, max_id=source.id, **thread):
        if (not isinstance(message, types.Message) or utils.get_peer_id(message.peer_id) != chat_id
                or not 0 < message.id < source.id or (topic_id(message) or main_topic) != scope_topic
                or not message.date or message.date.timestamp() < since):
            continue
        if own_posts and not (message.out or message.sender_id == account_id):
            continue
        references = matching_references(message, video)
        if not references - seen:
            continue
        seen.update(references)
        if isinstance(chat, types.Channel):
            prefix = f'https://t.me/{chat.username}' if chat.username else f'https://t.me/c/{chat.id}'
            link = f'{prefix}/{scope_topic}/{message.id}' if scope_topic > 1 else f'{prefix}/{message.id}'
        else:
            link = f'сообщение №{message.id}'
        found.append(f'• {link}')
        if len(found) == 6:
            break
    place = 'в этой теме' if getattr(chat, 'forum', False) else 'в этом чате'
    subject = 'API для генерации видео' if video else 'API'
    if not found:
        return f'Не нашла {subject} {place} в последних {HISTORY_LIMIT} сообщениях.'
    return f'Нашла {subject} {place}. Вот исходные сообщения:\n' + '\n'.join(found)
