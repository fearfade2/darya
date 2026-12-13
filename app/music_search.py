"""Public music metadata. Only explicit search terms leave this process."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from urllib.parse import quote_plus

import httpx

from .privacy import has_location, redact_credentials
from .notebook import SECRET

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
    url: str
    source: str

    def label(self):
        return f"{self.artist} — {self.title} · {self.seconds // 60}:{self.seconds % 60:02d}"

    def detail(self):
        q = quote_plus(f"{self.artist} {self.title}")
        return f"🎵 {self.label()}\n{self.source} → {self.url}\nYouTube Music → https://music.youtube.com/search?q={q}"


def parse(payload, apple=False):
    tracks = []
    for r in payload.get("results" if apple else "data", []):
        try:
            if apple:
                artist, title, number, seconds = (
                    r["artistName"],
                    r["trackName"],
                    int(r["trackId"]),
                    int(r["trackTimeMillis"]) // 1000,
                )
                url, source = f"https://music.apple.com/us/song/{number}", "Apple Music"
            else:
                artist, title, number, seconds = (
                    r["artist"]["name"],
                    r["title"],
                    int(r["id"]),
                    int(r["duration"]),
                )
                url, source = f"https://www.deezer.com/track/{number}", "Deezer"
            artist, title = clean(artist), clean(title)
            if (
                artist
                and title
                and number > 0
                and seconds > 0
                and not re.search(r"https?://|t\.me/|@\w+", artist + title, re.I)
            ):
                tracks.append(Track(artist, title, seconds, url, source))
        except (ValueError, TypeError, KeyError):
            continue
    return tracks


async def search(query):
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        for apple in (False, True):
            try:
                url = (
                    "https://itunes.apple.com/search"
                    if apple
                    else "https://api.deezer.com/search"
                )
                params = (
                    {"term": query, "entity": "song", "limit": 25, "country": "us"}
                    if apple
                    else {"q": query, "limit": 25}
                )
                async with asyncio.timeout(6):
                    r = await client.get(url, params=params)
                    r.raise_for_status()
                    payload = r.json()
                    if not isinstance(payload, dict) or "error" in payload:
                        continue
                    tracks = parse(payload, apple)
            except (TimeoutError, httpx.HTTPError, ValueError, TypeError):
                continue
            terms = set(words(query))

            def score(track):
                found = set(words(track.artist + " " + track.title))
                return (
                    terms <= found,
                    len(terms & found),
                    terms == set(words(track.title)),
                )

            seen = set()
            result = []
            for track in sorted(tracks, key=score, reverse=True):
                key = tuple(words(track.artist + " " + track.title))
                if key in seen or not score(track)[1]:
                    continue
                seen.add(key)
                result.append(track)
            if result:
                return result
    return []


class MusicSearch:
    def __init__(self):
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
        text = re.sub(
            r"^(?:(?:даша|даш|дарья|пожалуйста|можешь)[,\s]+)+",
            "",
            row["text"].strip(),
            flags=re.I,
        ).rstrip("!?. ")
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
                return "Напиши название песни или исполнителя. Поищу в Deezer и Apple Music. Для отмены — «отмена»."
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
                return tracks[index].detail()
            else:
                self.sessions.pop(key, None)
                return
        else:
            return
        self.sessions.pop(key, None)
        query = " ".join(query.strip(' «»"').split())
        if (
            not words(query)
            or len(query) > 120
            or has_location(query)
            or SECRET.search(query)
            or redact_credentials(query) != query
            or re.search(r"@|://|\d{7,}", query)
        ):
            return "Для поиска пришли только название или исполнителя, без ссылок и личных данных."
        async with self.slots:
            tracks = await search(query)
        if not tracks:
            return "Не нашла совпадений в доступных каталогах. Уточни название или добавь исполнителя."
        if buttons:
            return tracks
        return self.page(key, tracks, 0)

    def page(self, key, tracks, start):
        self.sessions[key] = (time.monotonic() + 300, tracks, start)
        if len(tracks) == 1:
            return tracks[0].detail()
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
            + "\n\nПришли номер, и я дам ссылку."
            + more
        )


async def bridge(**payload):
    import json

    async with asyncio.timeout(16):
        reader, writer = await asyncio.open_unix_connection(
            "/run/tt-music/results.sock"
        )
        try:
            writer.write(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
            return json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()


async def deliver_buttons(rt, row, tracks, before):
    """Only a current owner request can place a menu in the owner's conversation."""
    cid, mid = row["contact_id"], row["telegram_id"]

    def guard():
        rt.control.require(cid, mid, True)
        if cid != rt.store.settings()["owner_id"] or not rt.store.scope_active(
            rt.store.record_scope(row)
        ):
            raise asyncio.CancelledError()
        rt.telegram.require_unblocked(cid)

    guard()
    items = [
        dict(name=f"{t.artist} {t.title}", label=t.label(), source=t.source, url=t.url)
        for t in tracks[:25]
    ]
    try:
        info = await bridge(owner=cid, account=rt.telegram.account_id, tracks=items)
    except (OSError, ValueError, TimeoutError):
        info = {}
    if not info.get("ticket"):
        return "Не смогла открыть кнопки. Попробуй поиск ещё раз чуть позже."
    choice = None
    if info.get("inline"):
        try:
            async with asyncio.timeout(12):
                results = await rt.telegram.client.inline_query(
                    info["bot"], info["ticket"], entity=cid
                )
                choice = next((x for x in results if x.result.id == info["ticket"]), None)
        except Exception:
            # No message has been dispatched. A private menu is still safe.
            choice = None
    async with rt.send_lock:
        guard()
        rt.rate_check(cid, time.time(), rt.store.settings())
        before()
        if choice:
            sent = await choice.click(cid, reply_to=mid)
            if sent and getattr(sent, "id", None):
                rt.store.message(cid, "assistant", "🎧 Выбери трек", sent.id, "media")
            return ""
        result = await bridge(op="private", owner=cid, ticket=info["ticket"])
        if result.get("ok"):
            return "🎧 Кнопки с треками в личном чате с @" + info["bot"] + "."
        return "Не получилось открыть кнопки в чате с ботом."
