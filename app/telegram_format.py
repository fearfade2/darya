"""Convert the model's Markdown to Telegram text and formatting entities."""

import re

from telethon import types
from telethon.extensions import markdown
from telethon.helpers import add_surrogate


FENCE = re.compile(r'^[ \t]*```[ \t]*([A-Za-z0-9_+-]{0,32})[ \t]*\r?\n'
                   r'(.*?)^[ \t]*```[ \t]*(?=\r?$)', re.M | re.S)
HEADING = re.compile(r'^[ \t]{0,3}#{1,6}[ \t]+([^\n]+)$', re.M)
BULLET = re.compile(r'^([ \t]*)[-*][ \t]+', re.M)
HTTPS_LINK = re.compile(r'\[([^\]\n]+)\]\((https?://[^\s)]+)\)', re.I)


def telegram_text(text):
    parts = []
    entities = []
    offset = 0

    def append(value, formatting=()):
        nonlocal offset
        parts.append(value)
        for entity in formatting:
            entity.offset += offset
            entities.append(entity)
        offset += len(add_surrogate(value))

    def prose(value):
        body = value.strip()
        if not body:
            append(value)
            return
        start = len(value) - len(value.lstrip())
        end = len(value.rstrip())
        normalized = HEADING.sub(r'**\1**', value[start:end])
        normalized = BULLET.sub(r'\1• ', normalized)
        plain, formatting = markdown.parse(normalized, url_re=HTTPS_LINK)
        append(value[:start])
        append(plain, formatting)
        append(value[end:])

    position = 0
    for block in FENCE.finditer(text):
        prose(text[position:block.start()])
        code = block[2].removesuffix('\n').removesuffix('\r')
        if code:
            append(code, (types.MessageEntityPre(0, len(add_surrogate(code)), block[1]),))
        position = block.end()
    prose(text[position:])
    formatted = ''.join(parts)
    return (formatted, entities) if formatted.strip() else (text, [])
