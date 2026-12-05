"""Find API references in the Telegram topic where the request was made."""
import re
from urllib.parse import unquote, urlsplit

from telethon import types, utils

from .group_conversation import topic_id


HISTORY_LIMIT = 500
API = re.compile(r'\b(?:api|апи|апиш\w*|эндпоинт\w*)\b', re.I)
VIDEO = re.compile(r'видео|(?:^|[^a-z])(?:video|veo[23]?|kling|hunyuanvideo|hailuo)(?:[^a-z]|$)', re.I)
SEARCH = re.compile(r'^\s*(?:найди|поищи|посмотри|покажи|дай|скинь|пришли|покидай|где)\b', re.I)
IN_TOPIC = re.compile(
    r'\b(?:тут|здесь|в эт(?:ой теме|ом чате|ой группе)|в теме|в истории|выше|'
    r'которые?\s+(?:ты\s+)?(?:давал\w*|скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*))\b', re.I)
SELF_POSTS = re.compile(
    r'\bты\s+(?:давал\w*|скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*)\b', re.I)
URL = re.compile(r'https?://[^\s<>"`«»]+', re.I)
REQUEST = re.compile(r'\b(?:найди|поищи|подскажите?|нуж[еаы]н?\w*|ищу|скиньте|дайте|есть у кого)\b', re.I)
PRIVATE_PATH = re.compile(r'(?:^|[/.])(?:sk-|gh[pousr]_|eyJ)[\w.-]{12,}|[A-Za-z0-9_-]{48,}', re.I)
HTTP_ROUTE = re.compile(r'\b(POST|GET|PUT|PATCH|DELETE)\s+`?(https?://[^\s`<>"»]+|/[a-z0-9_./{}-]+)', re.I)
OPERATION_PATH = re.compile(r'/(?:images?|videos?|generate|generations|chat/completions|responses|models)(?:/|$)', re.I)
MEDIA_MODEL = re.compile(
    r'(?<![\w-])(?:grok-imagine|agnes-(?:image|video)|kling|veo|wan|(?:[a-z][a-z0-9]+[-_]){1,2}(?:image|video))'
    r'[-_.][a-z0-9][a-z0-9_.-]{0,36}(?![\w-])', re.I)
MODEL_FIELD = re.compile(r'["\']model["\']\s*:\s*["\']([a-z0-9][a-z0-9_./:-]{1,63})["\']', re.I)
AGNES_DOCS = 'https://github.com/AgnesAI-Labs/skills/blob/main/agnes-ai-models/SKILL.md'


def parse_api_search(text):
    if not (SEARCH.search(text) and API.search(text)
            and (IN_TOPIC.search(text) or 'https://t.me/' in text)):
        return None
    return bool(VIDEO.search(text)), bool(SELF_POSTS.search(text))


def message_urls(message):
    urls = URL.findall(message.message or '')
    if message.entities:
        urls.extend(entity.url for entity in message.entities if isinstance(entity, types.MessageEntityTextUrl))
    return urls


def public_api_url(url):
    try:
        parts = urlsplit(url.rstrip('.,;!…)]'))
        host = parts.hostname or ''
        if (parts.scheme in {'http', 'https'} and parts.username is None and parts.port in (None, 443, 80)
                and re.fullmatch(r'[a-z0-9.-]{1,253}', host) and '.' in host
                and host not in {'t.me', 'telegram.me', 'www.t.me'}
                and not PRIVATE_PATH.search(host + unquote(parts.path))):
            return parts._replace(query='', fragment='').geturl()
    except ValueError:
        pass
    return ''


def api_endpoint_urls(message, video=False, *, explicit=False):
    text = message.message or ''
    for url in message_urls(message):
        shown = public_api_url(url)
        if not shown:
            continue
        parts = urlsplit(shown)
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


def api_source_ids(chat, source, reply):
    prefix = api_message_prefix(chat, source)
    if not prefix:
        return []
    ids = []
    for url in message_urls(reply):
        raw_id = urlsplit(url.rstrip('.,;)]')).path.rsplit('/', 1)[-1] if url.startswith(prefix) else ''
        if re.fullmatch(r'[0-9]{1,10}', raw_id) and 0 < int(raw_id) < reply.id:
            ids.append(int(raw_id))
    return list(dict.fromkeys(ids))[:6]


def describe_api_post(post, prefix='', *, video=False):
    text = post.message or ''
    urls = list(dict.fromkeys(url for url in api_endpoint_urls(post, video) if len(url) <= 180))[:5]
    routes = [(method.upper(), target.split('?', 1)[0].split('#', 1)[0].rstrip('.,;)'))
              for method, target in HTTP_ROUTE.findall(text)]
    models = list(dict.fromkeys(MODEL_FIELD.findall(text) + MEDIA_MODEL.findall(text)))
    models = [model for model in models if not PRIVATE_PATH.search(model)][:8]
    lines = []
    for host in dict.fromkeys(urlsplit(url).netloc for url in urls):
        addresses = [url for url in urls if urlsplit(url).netloc == host]
        api_urls = [url for url in addresses if not OPERATION_PATH.search(urlsplit(url).path)
                    and not re.search(r'/(?:docs|wiki)(?:/|$)', urlsplit(url).path, re.I)]
        origin = urlsplit(addresses[0])._replace(path='').geturl()
        if api_urls:
            lines.append(f'Базовый URL API — {api_urls[0]}')
        elif any(OPERATION_PATH.search(urlsplit(url).path) for url in addresses):
            version = re.match(r'^/v\d+(?=/|$)', urlsplit(addresses[0]).path)
            lines.append('Базовый URL API — ' + origin + (version[0] if version else ''))
        operations = {}
        for method, target in routes:
            endpoint = public_api_url(target if target.startswith(('https://', 'http://')) else origin + target)
            if (endpoint and len(endpoint) <= 180 and urlsplit(endpoint).netloc == host
                    and (len({urlsplit(url).netloc for url in urls}) == 1 or target.startswith(('http://', 'https://')))):
                operations[endpoint] = f'{method} {endpoint}'
        for url in addresses:
            if OPERATION_PATH.search(urlsplit(url).path) and '/docs/' not in urlsplit(url).path:
                operations.setdefault(url, url)
        if operations:
            lines.append('Эндпоинт — ' + ', '.join(list(operations.values())[:3]))
        elif host == 'apihub.agnes-ai.com' and 'https://apihub.agnes-ai.com/v1' in addresses:
            lines.append('Видео — POST https://apihub.agnes-ai.com/v1/videos')
            lines.append('Изображения — POST https://apihub.agnes-ai.com/v1/images/generations')
            lines.append('Документация — ' + AGNES_DOCS)
        else:
            lines.append('Точный эндпоинт в посте не указан.')
    if models:
        lines.append('Модели из поста — ' + ', '.join(models))
    link = f'{prefix}{post.id}' if prefix else f'сообщение №{post.id}'
    lines.append('Источник — ' + link)
    return '\n'.join(lines)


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
        found.append(describe_api_post(message, prefix, video=video))
        if len(found) == 4:
            break
    place = 'в этой теме' if getattr(chat, 'forum', False) else 'в этом чате'
    subject = 'API для генерации видео' if video else 'API'
    if not found:
        return f'Не нашла {subject} {place} в последних {HISTORY_LIMIT} сообщениях.'
    return f'Нашла {subject} {place}.\n\n' + '\n\n'.join(found)
