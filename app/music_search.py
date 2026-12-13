"""Telegram audio search. Only explicit search terms leave this process."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass

from telethon import errors, types

from .notebook import SECRET
from .privacy import has_location, redact_credentials

LOOKUP = re.compile(
    r"(?:(?:найди|поищи|отыщи|скинь|пришли|покажи|включи)(?: мне)? (?:песню|трек|музыку|песенку|композицию|песни|треки)"
    r"|(?:поиск музыки|найти песню|музыка|трек|песня|/music))"
    r"(?: по названию)?(?:[\s:,-]+(.+))?",
    re.I,
)
PAGE = 5


def words(s):
    return re.findall(r"\w+", s.casefold().replace("ё", "е"))


def clean(s):
    return " ".join(str(s or "").split())[:100]


@dataclass(frozen=True)
class Track:
    artist: str
    title: str
    seconds: int
    document: types.Document

    def label(self):
        return f"{self.artist} — {self.title} · {self.seconds // 60}:{self.seconds % 60:02d}"


async def search(client, query):
    """Only reuse actual Telegram audio. Never follow web results or click provider actions."""
    async with asyncio.timeout(12):
        results = await client.inline_query("ShazamMusicListener_bot", query)
    tracks = []
    seen = set()
    offsets = set()
    # Inline pages can contain only a few usable documents among web results.
    # Preserve earlier audio even if a subsequent page stalls.
    try:
        async with asyncio.timeout(6):
            for _ in range(5):
                collect_audio(results, tracks, seen)
                offset = getattr(results, "next_offset", None)
                if (
                    not offset
                    or offset in offsets
                    or len(tracks) >= 25
                    or len(offsets) == 4
                ):
                    break
                offsets.add(offset)
                results = await client.inline_query(
                    "ShazamMusicListener_bot", query, offset=offset
                )
    except (TimeoutError, OSError, ValueError, errors.RPCError):
        if not tracks:
            raise
    return tracks


def collect_audio(results, tracks, seen):
    for item in results:
        if item.type != "audio" or not isinstance(
            item.message, types.BotInlineMessageMediaAuto
        ):
            continue
        doc = item.document
        if (
            not isinstance(doc, types.Document)
            or doc.id in seen
            or not doc.mime_type.startswith("audio/")
        ):
            continue
        attr = next(
            (a for a in doc.attributes if isinstance(a, types.DocumentAttributeAudio)),
            None,
        )
        if not attr or attr.voice or attr.duration <= 0:
            continue
        artist, title = clean(attr.performer), clean(attr.title or item.title)
        if not title or re.search(r"https?://|t\.me/|@\w+", artist + title, re.I):
            continue
        seen.add(doc.id)
        tracks.append(
            Track(artist or "Без исполнителя", title, int(attr.duration), doc)
        )
        if len(tracks) == 25:
            break


def music_text(text, username=""):
    text = text.strip()
    if username:
        text = re.sub(
            r"^@" + re.escape(username.lstrip("@")) + r"[,\s:]+", "", text, flags=re.I
        )
    return re.sub(
        r"^(?:(?:даша|даш|дарья|дашка|дашенька|пожалуйста|можешь)[,\s:]+)+",
        "",
        text,
        flags=re.I,
    ).rstrip("!?. ")


class MusicSearch:
    def __init__(self, telegram):
        self.telegram = telegram
        self.sessions = {}
        self.slots = asyncio.Semaphore(2)

    async def command(self, row, topic, *, buttons=False):
        if (
            not row
            or row["forwarded"]
            or row["image_path"]
            or row["kind"] not in ("chat", "voice")
            or not row["sender_id"]
        ):
            return
        key = (row["contact_id"], row["sender_id"], topic, row["context_generation"])
        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
        text = music_text(row["text"], self.telegram.account_username)
        match = LOOKUP.fullmatch(text)
        session = self.sessions.get(key)
        if match:
            query = match[1]
            if query and re.match(
                r"^(?:в профиле|из профиля|в комнате|у себя|из видео|в моём профиле)\b",
                query,
                re.I,
            ):
                return
            if len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            if not query:
                if text.casefold() in ("включи музыку", "включи пластинку"):
                    return
                self.sessions[key] = (now + 90, None, 0)
                return "Напиши название песни или исполнителя. Для отмены — «отмена»."
        elif session:
            _, tracks, start = session
            if text.casefold() in ("отмена", "отмени поиск", "останови поиск"):
                self.sessions.pop(key, None)
                return "Закрыла поиск музыки."
            if tracks is None:
                self.sessions.pop(key, None)
                if re.match(
                    r"^(?:покажи|измени|включи|выключи|позвони|удали|отправь|напиши|верни|ответь|как|что|где|зачем|когда|привет|создай|проверь|забудь|не надо)\b",
                    text,
                    re.I,
                ):
                    return
                query = text
            elif re.fullmatch(
                r"(?:еще|ещё|больше треков|еще треки|ещё треки|дальше)", text, re.I
            ):
                if start + PAGE >= len(tracks):
                    return "Это все найденные треки. Попробуй добавить имя исполнителя."
                return self.page(key, tracks, start + PAGE)
            elif choice := re.fullmatch(
                r"(?:(?:номер|выбери|открой|трек номер)\s+|№\s*)?(\d{1,2})", text, re.I
            ):
                index = int(choice[1]) - 1
                if not 0 <= index < len(tracks):
                    return f"Выбери номер от 1 до {len(tracks)}."
                return tracks[index]
            else:
                self.sessions.pop(key, None)
                return
        else:
            return
        self.sessions.pop(key, None)
        query = " ".join(query.strip(' «»"').split())
        cities = self.telegram.store.location_cities(row["contact_id"])
        if (
            not words(query)
            or len(query) > 120
            or has_location(query, cities)
            or SECRET.search(query)
            or redact_credentials(query) != query
            or re.search(r"@|://|\d{7,}", query)
        ):
            return "Для поиска пришли только название или исполнителя, без ссылок и личных данных."
        async with self.slots:
            try:
                tracks = await search(self.telegram.client, query)
            except (TimeoutError, OSError, ValueError, errors.RPCError):
                return "Музыкальный бот сейчас недоступен. Попробуй чуть позже."
        tracks = [t for t in tracks if not has_location(t.label(), cities)]
        if not tracks:
            return "Не нашла аудиозаписей. Уточни название или добавь исполнителя."
        if buttons:
            return tracks
        return self.page(key, tracks, 0)

    def page(self, key, tracks, start):
        if len(tracks) == 1:
            return tracks[0]
        self.sessions[key] = (time.monotonic() + 300, tracks, start)
        lines = [
            f"{i}. {t.label()}"
            for i, t in enumerate(tracks[start : start + PAGE], start + 1)
        ]
        more = (
            " Для следующей страницы напиши «больше треков»."
            if start + PAGE < len(tracks)
            else ""
        )
        return (
            "🎵 Нашла такие треки\n"
            + "\n".join(lines)
            + "\n\nПришли номер, и я пришлю аудио."
            + more
        )


SOCKET = "/run/tt-music/results.sock"


async def connect(**payload):
    async with asyncio.timeout(16):
        reader, writer = await asyncio.open_unix_connection(SOCKET)
        try:
            writer.write(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
            return json.loads(await reader.readline()), reader, writer
        except BaseException:
            writer.close()
            raise


async def bridge(**payload):
    result, _, writer = await connect(**payload)
    writer.close()
    return result


def guard(rt, row, owner):
    cid = row["contact_id"]
    settings = rt.store.settings()
    contact = rt.store.contact(cid)
    if owner and contact["kind"] == "group":
        if (
            not row["sender_id"]
            or row["sender_id"] <= 0
            or row["forwarded"]
            or not rt.store.rows(
                "SELECT 1 FROM messages WHERE id=? AND contact_id=? AND telegram_id=? AND sender_id=? AND role='user' AND forwarded=0",
                (row["id"], cid, row["telegram_id"], row["sender_id"]),
            )
        ):
            raise ValueError("Поиск закрыт")
    elif owner:
        rt.control.require(cid, row["telegram_id"], True)
        if cid != settings["owner_id"] or contact["kind"] != "private":
            raise ValueError("Поиск закрыт")
    if (
        not settings["enabled"]
        or not contact["enabled"]
        or not rt.telegram.ready()
        or not rt.store.context_record_active(row)
        or (contact["kind"] == "group" and not settings["group_enabled"])
    ):
        raise ValueError("Поиск закрыт")
    rt.telegram.require_unblocked(cid)


async def deliver_track(rt, row, track, before=None):
    cid = row["contact_id"]
    async with rt.send_lock:
        guard(rt, row, owner=before is None)
        rt.rate_check(cid, time.time(), rt.store.settings())
        if before is not None:
            before()
        sent = await rt.telegram.client.send_file(
            cid, track.document, reply_to=row["telegram_id"], parse_mode=None
        )
        rt.store.message(
            cid,
            "assistant",
            "🎵 " + track.label(),
            sent.id,
            "media",
            reply_to_telegram_id=row["telegram_id"],
        )
    return ""


async def selections(rt, row, tracks, account, reader, writer):
    # The companion can select an index, never a document or a destination.
    used = set()
    try:
        async with asyncio.timeout(1800):
            while line := await reader.readline():
                index = json.loads(line).get("index")
                if (
                    type(index) is not int
                    or not 0 <= index < len(tracks)
                    or index in used
                ):
                    continue
                if account != rt.telegram.account_id:
                    break
                used.add(index)
                await deliver_track(rt, row, tracks[index])
    except (TimeoutError, ConnectionError):
        pass
    except Exception as exc:
        rt.store.event("Выбор музыки: " + type(exc).__name__, "error")
    finally:
        writer.close()


async def deliver_buttons(rt, row, tracks, before):
    """Bind the keyboard to one authenticated request and the original chat."""
    cid, mid = row["contact_id"], row["telegram_id"]
    guard(rt, row, owner=True)
    group = rt.store.contact(cid)["kind"] == "group"
    owner_id = rt.store.settings()["owner_id"]
    account = rt.telegram.account_id
    items = [dict(label=t.label()) for t in tracks[:25]]
    try:
        info, reader, writer = await connect(
            op="menu",
            owner=owner_id,
            account=account,
            tracks=items,
            **({"requester": row["sender_id"]} if group else {}),
        )
    except (OSError, ValueError, TimeoutError):
        return "Не смогла открыть кнопки. Попробуй поиск ещё раз чуть позже."
    listening = False
    try:
        if not info.get("ticket"):
            return "Не смогла открыть кнопки. Повтори поиск."
        choice = None
        if info.get("inline"):
            try:
                async with asyncio.timeout(12):
                    results = await rt.telegram.client.inline_query(
                        info["bot"], info["ticket"], entity=cid
                    )
                    choice = next(
                        (x for x in results if x.result.id == info["ticket"]), None
                    )
            except Exception:
                # The menu hasn't been sent yet. Try the owner's private bot chat.
                pass
        if group and not choice:
            return "В этой группе не удалось открыть кнопки для музыки."
        async with rt.send_lock:
            guard(rt, row, owner=True)
            rt.rate_check(cid, time.time(), rt.store.settings())
            before()
            if choice:
                sent = await choice.click(cid, reply_to=mid)
                if sent and getattr(sent, "id", None):
                    rt.store.message(
                        cid,
                        "assistant",
                        "🎧 Выбери трек",
                        sent.id,
                        "media",
                        reply_to_telegram_id=mid,
                    )
                answer = ""
            else:
                result = await bridge(op="private", owner=cid, ticket=info["ticket"])
                if not result.get("ok"):
                    return "Не получилось открыть кнопки в чате с ботом."
                answer = "🎧 Кнопки с треками в личном чате с @" + info["bot"] + "."
        rt.spawn(selections(rt, row, tracks[:25], account, reader, writer))
        listening = True
        return answer
    finally:
        if not listening:
            writer.close()
