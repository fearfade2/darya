"""Find API references in the Telegram topic where the request was made."""
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from telethon import types, utils

from .group_conversation import topic_id


HISTORY_LIMIT = 500
API = re.compile(r'\b(?:api|апи|апиш\w*|эндпоинт\w*)\b', re.I)
VIDEO = re.compile(r'видео|(?:^|[^a-z])(?:video|veo[23]?|kling|hunyuanvideo|hailuo)(?:[^a-z]|$)', re.I)
IMAGE = re.compile(r'\b(?:фото\w*|картинк\w*|изображени\w*|images?|text-to-image)\b', re.I)
SEARCH = re.compile(r'^\s*(?:найди|поищи|посмотри|покажи|дай|скинь|пришли|покидай|где)\b', re.I)
IN_TOPIC = re.compile(
    r'\b(?:тут|здесь|в эт(?:ой теме|ом чате|ой группе|ом форуме)|'
    r'из эт(?:ой темы|ого чата|ого форума)|в теме|в истории|выше|'
    r'которые?\s+(?:ты\s+)?(?:давал\w*|скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*))\b', re.I)
SELF_POSTS = re.compile(
    r'\bты\s+(?:давал\w*|скидывал\w*|скинул\w*|кидал\w*|присылал\w*|прислал\w*|публиковал\w*)\b', re.I)
EXTERNAL_SEARCH = re.compile(r'\b(?:в интернете|в сети|в гугле|в яндексе|на сайте|веб[- ]поиск)\b', re.I)
URL = re.compile(r'https?://[^\s<>"`«»]+', re.I)
PRIVATE_PATH = re.compile(r'(?:^|[/.])(?:sk-|gh[pousr]_|eyJ)[\w.-]{12,}|[A-Za-z0-9_-]{48,}', re.I)
HTTP_ROUTE = re.compile(r'\b(POST|GET|PUT|PATCH|DELETE)\s+`?(https?://[^\s`<>"»]+|/[a-z0-9_./{}-]+)', re.I)
OPERATION_PATH = re.compile(r'/(?:images?|videos?|generate|generations|chat/completions|responses|models)(?:/|$)', re.I)
MEDIA_MODEL = re.compile(
    r'(?<![\w-])(?:grok-imagine|agnes-(?:image|video)|kling|veo|wan|(?:[a-z][a-z0-9]+[-_]){1,2}(?:image|video))'
    r'[-_.][a-z0-9][a-z0-9_.-]{0,36}(?![\w-])', re.I)
MODEL_FIELD = re.compile(r'["\']model["\']\s*:\s*["\']([a-z0-9][a-z0-9_./:-]{1,63})["\']', re.I)
AGNES_DOCS = 'https://github.com/AgnesAI-Labs/skills/blob/main/agnes-ai-models/SKILL.md'
DOC_PATH = re.compile(r'/(?:docs|wiki|blob)(?:/|$)', re.I)


@dataclass(frozen=True)
class ApiSearch:
    video: bool
    image: bool
    own_posts: bool


def parse_api_search(text, *, topic_default=False):
    if not (SEARCH.search(text) and API.search(text)):
        return None
    if not (IN_TOPIC.search(text) or 'https://t.me/' in text
            or topic_default and not EXTERNAL_SEARCH.search(text)):
        return None
    return ApiSearch(bool(VIDEO.search(text)), bool(IMAGE.search(text)), bool(SELF_POSTS.search(text)))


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


@dataclass(frozen=True)
class ApiEntry:
    host: str
    base: str
    endpoints: tuple[str, ...]
    models: tuple[str, ...]
    docs: str
    source: str

    def format(self):
        lines = [f'**{self.host}**']
        if self.base:
            lines.append(f'Базовый URL API — {self.base}')
        if self.endpoints:
            if self.docs == AGNES_DOCS:
                lines.extend(('Видео — ' + self.endpoints[0], 'Изображения — ' + self.endpoints[1]))
            else:
                lines.extend(f'Эндпоинт — {endpoint}' for endpoint in self.endpoints[:3])
        else:
            lines.append('Точный эндпоинт в посте не указан.')
        if self.models:
            lines.append('Модели из поста — ' + ', '.join(self.models[:5]))
        if self.docs:
            lines.append(f'[Документация]({self.docs})')
        lines.append(f'[Пост в теме]({self.source})' if self.source.startswith('https://') else 'Источник — ' + self.source)
        return '\n'.join(lines)


def api_models(text):
    models = dict.fromkeys(MODEL_FIELD.findall(text) + MEDIA_MODEL.findall(text))
    return tuple(model for model in models if not PRIVATE_PATH.search(model))


def api_entries(post, prefix='', *, video=False, image=False, explicit=False):
    text = post.message or ''
    urls = list(dict.fromkeys(url for url in api_endpoint_urls(post, video, explicit=explicit) if len(url) <= 180
                             and not DOC_PATH.search(urlsplit(url).path)
                             and not urlsplit(url).netloc.startswith(('docs.', 'wiki.'))))[:8]
    routes = [(method.upper(), target.split('?', 1)[0].split('#', 1)[0].rstrip('.,;)'))
              for method, target in HTTP_ROUTE.findall(text)]
    hosts = list(dict.fromkeys(urlsplit(url).netloc for url in urls))
    link = f'{prefix}{post.id}' if prefix else f'сообщение №{post.id}'
    for host in hosts:
        addresses = [url for url in urls if urlsplit(url).netloc == host]
        origin = urlsplit(addresses[0])._replace(path='').geturl()
        operations = {}
        for method, target in routes:
            endpoint = public_api_url(target if target.startswith(('https://', 'http://')) else origin + target)
            if (endpoint and len(endpoint) <= 180 and urlsplit(endpoint).netloc == host
                    and (len(hosts) == 1 or target.startswith(('http://', 'https://')))):
                operations[endpoint] = f'{method} {endpoint}'
        for url in addresses:
            if OPERATION_PATH.search(urlsplit(url).path):
                operations.setdefault(url, url)
        base = next((address for address in addresses if address not in operations), '')
        if not base:
            version = re.match(r'^/v\d+(?=/|$)', urlsplit(addresses[0]).path)
            base = origin + (version[0] if version else '')
        docs = ''
        if not operations and host == 'apihub.agnes-ai.com' and base.rstrip('/') == 'https://apihub.agnes-ai.com/v1':
            endpoints = ('POST https://apihub.agnes-ai.com/v1/videos',
                         'POST https://apihub.agnes-ai.com/v1/images/generations')
            docs = AGNES_DOCS
        else:
            endpoints = tuple(operations.values())
        model_text = text if len(hosts) == 1 else '\n'.join(line for line in text.splitlines() if host in line)
        media = '\n'.join((model_text, *addresses, *endpoints))
        if (video and not VIDEO.search(media)) or (image and not IMAGE.search(media)):
            continue
        yield ApiEntry(host, base, endpoints, api_models(model_text), docs, link)


def add_api_entries(found, entries, *, allowed_hosts=None):
    for entry in entries:
        if allowed_hosts and entry.host not in allowed_hosts:
            continue
        previous = found.get(entry.host)
        if previous is None or (entry.endpoints and not previous.endpoints):
            found[entry.host] = entry


def format_api_entries(found, limit):
    entries = sorted(found.values(), key=lambda entry: not bool(entry.endpoints))
    return '\n\n'.join(entry.format() for entry in entries[:limit])


async def api_history(client, chat, source, since, *, limit=HISTORY_LIMIT):
    scope_topic = api_topic(chat, source)
    thread = {'reply_to': scope_topic} if scope_topic > 1 else {}
    async for message in client.iter_messages(chat, limit=limit, max_id=source.id, **thread):
        if in_api_topic(chat, source, message, since):
            yield message


async def search_topic_apis(client, chat, source, *, video, own_posts, account_id, image=False, since=0):
    found = {}
    prefix = api_message_prefix(chat, source)
    async for message in api_history(client, chat, source, since):
        if own_posts and not (message.out or message.sender_id == account_id):
            continue
        add_api_entries(found, api_entries(message, prefix, video=video, image=image))
        if sum(bool(entry.endpoints) for entry in found.values()) >= 4:
            break
    place = 'в этой теме' if getattr(chat, 'forum', False) else 'в этом чате'
    if video and image:
        subject = 'API для генерации видео и изображений'
    elif video:
        subject = 'API для генерации видео'
    elif image:
        subject = 'API для генерации изображений'
    else:
        subject = 'API'
    if not found:
        return f'Не нашла {subject} {place} в последних {HISTORY_LIMIT} сообщениях.'
    return f'Нашла {subject} {place}.\n\n' + format_api_entries(found, 4)
