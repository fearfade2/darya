"""A separate image model, with delivery confined to the requesting dialog."""
import asyncio
import base64
import binascii
import hashlib
import io
import json
import logging
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from .settings import validate_url
from .websites import validate_public_url

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FALLBACKS = 3
MAX_GENERATION_SECONDS = 240
MAX_PROVIDER_SECONDS = 90
logger = logging.getLogger(__name__)


class GenerationFailure(ValueError):
    def __init__(self, message, *, kind='provider', fallback=True):
        super().__init__(message)
        self.kind, self.fallback = kind, fallback


def policy_refusal(body):
    if not isinstance(body, dict):
        return False
    error = body.get('error')
    if isinstance(error, dict):
        code = ' '.join(str(error.get(key, '')) for key in ('code', 'type')).lower()
        if any(value in code for value in ('content_policy', 'content_filter', 'safety', 'moderation')):
            return True
    choices = body.get('choices', [])
    for choice in choices if isinstance(choices, list) else []:
        if isinstance(choice, dict) and (choice.get('finish_reason') == 'content_filter' or
                isinstance(choice.get('message'), dict) and choice['message'].get('refusal')):
            return True
    return False


def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 443


def parse_generation_request(text):
    text = re.sub(r'^(?:(?:дарья|даша|даш|дашка|дашенька)[,\s]+)+', '', text.strip(), flags=re.I)
    match = re.fullmatch(
        r'(?:(?:пожалуйста|плиз)[,\s]+)?(?:нарисуй|нарисуйте|сгенерируй|сгенерируйте|'
        r'создай\s+(?:изображение|картинку|фото)|сделай\s+(?:картинку|изображение)|'
        r'(?:можешь|можете)\s+(?:нарисовать|сгенерировать))\s+(.+)', text, re.I | re.S)
    return match[1].strip() if match and match[1].strip() else None


def normalize_image(data):
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError('Провайдер вернул пустое или слишком большое изображение')
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {'PNG', 'JPEG', 'WEBP'} or image.width * image.height > 25_000_000:
                raise ValueError('Неподдерживаемое изображение')
            image.load()
            image.thumbnail((4096, 4096))
            rgba = image.convert('RGBA')
            background = Image.new('RGB', rgba.size, 'white')
            background.paste(rgba, mask=rgba.getchannel('A'))
            output = io.BytesIO()
            background.save(output, 'JPEG', quality=93)
            data = output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError('Провайдер вернул повреждённое изображение') from None
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('Изображение слишком большое для Telegram')
    return data


class ImageGenerator:
    def __init__(self, runtime):
        self.runtime, self.store = runtime, runtime.store
        self.lock = asyncio.Lock()
        self.previews = {}
        self.last_provider = None

    def connection(self, overrides=None):
        saved = self.store.settings()
        values = {
            'base_url': saved['image_generation_base_url'] or saved['ai_base_url'],
            'model': saved['image_generation_model'],
            'api_mode': saved['image_generation_api_mode'],
        }
        fallback_id = overrides.get('fallback_id') if overrides else None
        if fallback_id:
            row = next((row for row in saved['image_generation_fallbacks'] if row['id'] == fallback_id), None)
            if row is None:
                raise ValueError('Резервный API не найден')
            values.update({key: row[key] for key in values})
        if overrides:
            values.update({key: value for key, value in overrides.items()
                           if key in values and value is not None})
        values['base_url'] = (values['base_url'] or saved['ai_base_url']).rstrip('/')
        validate_url(values['base_url'])
        if values['api_mode'] not in {'images', 'chat'}:
            raise ValueError('Выберите формат API генерации изображений')
        credentials = self.store.secrets()
        separate_key = credentials.get('image_generation_key', '')
        bound = credentials.get('image_generation_key_origin')
        key = separate_key if bound == list(origin(values['base_url'])) else ''
        if fallback_id:
            record = credentials.get('image_generation_fallback_keys', {}).get(fallback_id, {})
            if record.get('origin') == list(origin(values['base_url'])):
                key = record.get('key', '') or key
        if not key and origin(values['base_url']) == origin(saved['ai_base_url']):
            key = self.runtime.model.key()
        if overrides and overrides.get('key', '').strip():
            key = overrides['key'].strip()
        if not key:
            raise ValueError('Укажите API-ключ для генерации изображений на сайте')
        return values, key

    def status(self):
        saved = self.store.settings()
        try:
            values, key = self.connection()
            primary = bool(values['model'].strip() and key)
        except ValueError:
            primary = False
        fallback_ids = []
        for row in saved['image_generation_fallbacks'][:MAX_FALLBACKS]:
            if not row.get('enabled', True):
                continue
            try:
                values, _ = self.fallback_connection(row)
                if values['model'].strip():
                    fallback_ids.append(row['id'])
            except ValueError:
                pass
        return {'configured': primary or bool(fallback_ids and saved['image_generation_fallback_enabled']),
                'primary_configured': primary, 'enabled': saved['image_generation_enabled'],
                'fallback_enabled': saved['image_generation_fallback_enabled'],
                'fallback_count': len(fallback_ids), 'configured_fallback_ids': fallback_ids}

    def fallback_connection(self, row):
        values = {key: row[key] for key in ('base_url', 'model', 'api_mode')}
        values['fallback_id'] = row['id']
        return self.connection(values)

    def candidates(self, overrides=None):
        rows, errors, seen = [], [], set()
        def add(name, connect, *, fallback=False):
            try:
                values, key = connect()
                if not values['model'].strip():
                    raise ValueError('Модель генерации изображений ещё не указана на сайте')
                fingerprint = (values['base_url'], values['model'], values['api_mode'],
                               hashlib.sha256(key.encode()).digest())
                if fingerprint not in seen:
                    rows.append((name, values | {'fallback': fallback}, key))
                    seen.add(fingerprint)
            except ValueError as error:
                errors.append(error)
        add('Основной API', lambda: self.connection(overrides))
        # A panel probe must test exactly the connection being edited.
        if overrides is None and self.store.settings()['image_generation_fallback_enabled']:
            for row in self.store.settings()['image_generation_fallbacks'][:MAX_FALLBACKS]:
                if row.get('enabled', True):
                    add(row.get('name') or 'Резервный API', lambda row=row: self.fallback_connection(row), fallback=True)
        if not rows:
            raise errors[0] if errors else ValueError('Нет настроенных API генерации изображений')
        return rows

    def configuration_fingerprint(self):
        saved = self.store.settings()
        settings = {key: value for key, value in saved.items()
                    if key.startswith('image_generation_') or key == 'ai_base_url'}
        credentials = {key: value for key, value in self.store.secrets().items()
                       if key.startswith('image_generation_') or key in {'ai_key', 'ai_key_host'}}
        return hashlib.sha256(json.dumps([settings, credentials], sort_keys=True).encode()).digest()

    async def discover(self, overrides=None):
        values, key = self.connection(overrides)
        try:
            response = await self.runtime.model.http.get(values['base_url']+'/models',
                headers={'Authorization': 'Bearer '+key})
            if response.status_code != 200:
                raise ValueError(f'Список моделей не получен: API вернул {response.status_code}. Модель можно вписать вручную')
            body = response.json()
            rows = body.get('data', body.get('models', []))
            models, image_models = set(), set()
            for row in rows:
                name = row.get('id') if isinstance(row, dict) else row
                if not isinstance(name, str) or not 0 < len(name) <= 200 or name.startswith('sk-'):
                    continue
                models.add(name)
                architecture = row.get('architecture', {}) if isinstance(row, dict) else {}
                if 'image' in architecture.get('output_modalities', []) or re.search(
                        r'gpt-image|dall-e|flux|imagen|stable-diffusion|image-preview|image-generation', name, re.I):
                    image_models.add(name)
            if not models:
                raise ValueError('API не вернул моделей. Впишите модель вручную')
            return {'models': sorted(models)[:1000], 'image_models': sorted(image_models)[:1000]}
        except httpx.HTTPError:
            raise ValueError('API не ответил при поиске моделей') from None
        except (AttributeError, TypeError):
            raise ValueError('API вернул неподдерживаемый список моделей') from None

    async def generate(self, prompt, *, overrides=None, guard=lambda: None):
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
            raise ValueError('Опишите изображение текстом длиной до 4000 символов')
        if not self.store.settings()['image_generation_enabled']:
            raise ValueError('Генерация изображений выключена на сайте')
        candidates = self.candidates(overrides)
        last_error = None
        async with self.lock:
            guard()
            deadline = time.monotonic() + MAX_GENERATION_SECONDS
            for position, (name, values, key) in enumerate(candidates):
                guard()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    # Each saved connection is attempted once, including after a timeout.
                    timeout = min(MAX_PROVIDER_SECONDS if len(candidates) > 1 else 180, remaining)
                    data = await asyncio.wait_for(
                        self.generate_once(prompt.strip(), values, key, guard, timeout), timeout)
                except TimeoutError:
                    last_error = GenerationFailure('API генерации не ответил', kind='timeout')
                except GenerationFailure as error:
                    if not error.fallback:
                        raise
                    last_error = error
                else:
                    guard()
                    self.last_provider = {'name': name, 'base_url': values['base_url'],
                                          'model': values['model'], 'fallback': values['fallback'],
                                          'attempts': position + 1}
                    return data
                guard()
                logger.warning('Image generation connection failed: attempt=%s kind=%s',
                               position + 1, last_error.kind)
        if len(candidates) == 1 and last_error:
            raise last_error
        raise ValueError('Не удалось создать изображение: основной и резервные API не ответили корректно. Попробуй позже')

    async def generate_once(self, prompt, values, key, guard, timeout):
        guard()
        if values['api_mode'] == 'images':
            path = '/images/generations'
            payload = {'model': values['model'], 'prompt': prompt, 'n': 1}
        else:
            path = '/chat/completions'
            payload = {'model': values['model'], 'messages': [{'role': 'user', 'content': prompt}],
                       'modalities': ['image', 'text']}
        try:
            response = await self.runtime.model.http.post(values['base_url']+path, json=payload,
                headers={'Authorization': 'Bearer '+key}, timeout=httpx.Timeout(timeout, connect=min(15, timeout)))
        except httpx.HTTPError:
            raise GenerationFailure('API генерации не ответил', kind='transport') from None
        guard()
        try:
            body = response.json()
        except ValueError:
            body = None
        if policy_refusal(body):
            raise GenerationFailure('Провайдер отклонил сюжет изображения. Переформулируй просьбу',
                                    kind='policy', fallback=False)
        if response.status_code != 200:
            raise GenerationFailure(f'Изображение не создано: API вернул {response.status_code}. Проверьте модель и формат API на сайте',
                                    kind='http_'+str(response.status_code))
        try:
            if values['api_mode'] == 'images':
                row = body['data'][0]
                value = row.get('b64_json') or row.get('url')
                encoded = bool(row.get('b64_json'))
            else:
                message = body['choices'][0]['message']
                content = message.get('content', [])
                content = content if isinstance(content, list) else []
                images = message.get('images') or [part for part in content
                          if isinstance(part, dict) and part.get('type') in {'image_url', 'image'}]
                row = images[0]
                value = row.get('image_url', row.get('url'))
                value = value.get('url') if isinstance(value, dict) else value
                encoded = False
            if not isinstance(value, str) or not value:
                raise GenerationFailure('Модель не вернула изображение. Проверьте, что выбранная модель умеет рисовать')
            if value.startswith('data:image/'):
                prefix, value = value.split(',', 1)
                if ';base64' not in prefix:
                    raise GenerationFailure('Неподдерживаемый формат изображения')
                encoded = True
            if encoded:
                if len(value) > (MAX_IMAGE_BYTES * 4 // 3 + 8):
                    raise GenerationFailure('Провайдер вернул слишком большое изображение')
                data = base64.b64decode(value, validate=True)
            else:
                try:
                    await validate_public_url(value)
                except ValueError:
                    raise GenerationFailure('Провайдер вернул недоступный адрес изображения') from None
                # Download public image bytes without the provider's API key.
                async with self.runtime.model.http.stream('GET', value, headers={'Authorization': ''},
                        follow_redirects=False, timeout=45) as download:
                    if download.status_code != 200:
                        raise GenerationFailure('Не удалось скачать созданное изображение')
                    data = bytearray()
                    async for chunk in download.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_IMAGE_BYTES:
                            raise GenerationFailure('Провайдер вернул слишком большое изображение')
        except httpx.HTTPError:
            raise GenerationFailure('Не удалось скачать созданное изображение', kind='download') from None
        except GenerationFailure:
            raise
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise GenerationFailure('Модель не вернула корректное изображение') from None
        guard()
        try:
            data = await asyncio.to_thread(normalize_image, data)
        except ValueError as error:
            raise GenerationFailure(str(error), kind='image') from None
        guard()
        return data

    async def execute(self, chat_id, args, guard, *, source=None):
        if set(args) != {'prompt'}:
            raise ValueError('Укажите только сюжет изображения; чат выбирает сервер')
        state = self.runtime.reply_states.get(chat_id)
        if state and state.get('media_sent'):
            raise ValueError('В этой реплике изображение уже отправлено')
        if state and state.get('image_generation_started'):
            raise ValueError('Генерация в этой реплике уже запускалась; автоматически не повторяю')
        model_fingerprint = self.configuration_fingerprint()
        def check():
            guard()
            current = self.store.settings()
            if model_fingerprint != self.configuration_fingerprint():
                raise ValueError('Настройки генерации изменились; задай запрос снова')
            self.runtime.telegram.require_unblocked(chat_id)
            if self.store.contact(chat_id)['kind'] == 'group' and not current['group_enabled']:
                raise ValueError('Ответы в группах выключены')
        check()
        self.runtime.rate_check(chat_id, time.time(), self.store.settings())
        if state:
            state['image_generation_started'] = True
        data = await self.generate(args['prompt'], guard=check)
        folder = self.store.directory/'generated'
        folder.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix='.jpg', dir=folder, delete=False) as file:
            file.write(data)
            path = Path(file.name)
        try:
            async with self.runtime.send_lock:
                check()
                if state and state.get('media_sent'):
                    raise ValueError('В этой реплике медиа уже отправлено')
                self.runtime.rate_check(chat_id, time.time(), self.store.settings())
                reply_to = source['telegram_id'] if source and source['contact_id'] == chat_id else None
                message_id = await self.runtime.telegram.send_media(chat_id, path, 'Создано Дарьей',
                    before_dispatch=check, reply_to=reply_to)
                if type(message_id) is not int:
                    raise ValueError('Telegram не подтвердил отправку; автоматически не повторяю')
                if state:
                    state['media_sent'] = True
                self.store.message(chat_id, 'assistant', '[Созданное изображение]', message_id, 'photo',
                                   reply_to_telegram_id=reply_to)
                return {'sent': True, 'telegram_id': message_id, 'kind': 'photo', 'generated': True}
        finally:
            path.unlink(missing_ok=True)
