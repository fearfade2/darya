"""Owner-only music keyboards for a companion bot. No account keys are shared."""

import json
import os
import re
import secrets
import socket
import socketserver
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

SOCKET = "/run/tt-music/results.sock"
PAGE = 3


def keyboard(tracks, ticket, offset=0):
    rows = []

    def cb(label, op):
        return {"text": label, "callback_data": f"song:{ticket}:{op}"}

    text = "🎧 Выбери трек"
    for i, song in enumerate(tracks[offset : offset + PAGE], offset):
        rows.append([cb(song["label"][:61], "t" + str(i))])
    nav = []
    if offset:
        nav.append(cb("‹ Назад", "p" + str(offset - PAGE)))
    if offset + PAGE < len(tracks):
        nav.append(cb("➕ Больше треков", "p" + str(offset + PAGE)))
    if nav:
        rows.append(nav)
    return dict(text=text, reply_markup={"inline_keyboard": rows})


@dataclass
class Menu:
    expires: float
    account: int
    tracks: list
    stream: object
    requester: int
    group: bool
    private: bool = False
    used: set = field(default_factory=set)


class MusicButtons:
    def __init__(self, api, owner, uid):
        self.api, self.owner, self.uid = api, owner, uid
        self.cache = {}
        self.lock = threading.Lock()

    def lookup(self, ticket):
        with self.lock:
            item = self.cache.get(ticket)
        return item if item and item.expires > time.monotonic() else None

    def request(self, req, stream=None):
        if req.get("owner") != self.owner:
            return {}
        if req.get("op") == "status":
            return {
                "ok": True,
                "inline": bool(
                    self.api.telegram("getMe").get("supports_inline_queries")
                ),
            }
        if req.get("op") == "private":
            token = req.get("ticket", "")
            item = self.lookup(token)
            if not item or item.group:
                return {}
            with self.lock:
                if item.private:
                    return {}
                item.private = True
            self.api.telegram(
                "sendMessage", chat_id=self.owner, **keyboard(item.tracks, token)
            )
            return {"ok": True}
        requester = req.get("requester", self.owner)
        if type(requester) is not int or requester <= 0:
            return {}
        tracks = req.get("tracks")
        if (
            req.get("op") != "menu"
            or stream is None
            or not isinstance(tracks, list)
            or not 1 <= len(tracks) <= 25
            or type(req.get("account")) is not int
        ):
            return {}
        for track in tracks:
            if not (
                isinstance(track, dict)
                and set(track) == {"label"}
                and isinstance(track["label"], str)
                and 0 < len(track["label"]) <= 230
            ):
                return {}
        me = self.api.telegram("getMe")
        token = secrets.token_urlsafe(12)
        with self.lock:
            now = time.monotonic()
            self.cache = {k: v for k, v in self.cache.items() if v.expires > now}
            if len(self.cache) >= 64:
                return {}
            self.cache[token] = Menu(
                now + 1800,
                req["account"],
                tracks,
                stream,
                requester,
                "requester" in req,
            )
        return dict(
            ticket=token,
            bot=me["username"],
            inline=bool(me.get("supports_inline_queries")),
        )

    def update(self, update):
        inline = update.get("inline_query")
        if inline:
            token = inline.get("query", "")
            item = self.lookup(token)
            results = []
            if item and inline["from"]["id"] == item.account:
                data = keyboard(item.tracks, token)
                results = [
                    dict(
                        type="article",
                        id=token,
                        title="Музыка",
                        input_message_content={"message_text": data["text"]},
                        reply_markup=data["reply_markup"],
                    )
                ]
            self.api.telegram(
                "answerInlineQuery",
                inline_query_id=inline["id"],
                results=results,
                cache_time=0,
                is_personal=True,
            )
            return True
        cb = update.get("callback_query")
        if not cb:
            return False
        m = re.fullmatch(r"song:([\w-]{16}):([pt])(\d{1,2})", cb.get("data", ""))
        item = self.lookup(m[1]) if m else None
        dest = {}
        if cb.get("inline_message_id"):
            dest["inline_message_id"] = cb["inline_message_id"]
        elif cb.get("message", {}).get("chat", {}).get("id") == self.owner:
            dest = dict(chat_id=self.owner, message_id=cb["message"]["message_id"])
        if (
            not item
            or not dest
            or cb["from"]["id"] != item.requester
            or (item.group and not cb.get("inline_message_id"))
            or int(m[3]) >= len(item.tracks)
            or (m[2] == "p" and int(m[3]) % PAGE)
        ):
            self.api.telegram(
                "answerCallbackQuery",
                callback_query_id=cb["id"],
                text="Запусти поиск заново.",
            )
            return True
        index = int(m[3])
        if m[2] == "t":
            with self.lock:
                if index in item.used:
                    message = "Ты уже выбрал этот трек."
                else:
                    try:
                        item.stream.sendall(
                            json.dumps({"index": index}).encode() + b"\n"
                        )
                    except OSError:
                        message = "Запусти поиск заново."
                    else:
                        item.used.add(index)
                        message = "Передаю Даше."
            self.api.telegram(
                "answerCallbackQuery", callback_query_id=cb["id"], text=message
            )
        else:
            self.api.telegram("answerCallbackQuery", callback_query_id=cb["id"])
            self.api.telegram(
                "editMessageText", **dest, **keyboard(item.tracks, m[1], index)
            )
        return True

    def start(self):
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                _, uid, _ = struct.unpack(
                    "3i",
                    self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12),
                )
                if uid != bridge.uid:
                    return
                self.request.settimeout(4)
                try:
                    data = json.loads(self.rfile.readline(65536))
                    reply = bridge.request(data, self.request)
                except Exception:
                    reply = {}
                token = reply.get("ticket")
                try:
                    self.wfile.write(json.dumps(reply).encode() + b"\n")
                    if token:
                        # Keep the authenticated channel open without polling.
                        self.request.settimeout(1800)
                        self.request.recv(1)
                except OSError:
                    pass
                finally:
                    if token:
                        with bridge.lock:
                            bridge.cache.pop(token, None)

        Path(SOCKET).parent.chmod(0o711)
        Path(SOCKET).unlink(missing_ok=True)
        srv = socketserver.ThreadingUnixStreamServer(SOCKET, Handler)
        srv.daemon_threads = True
        self.server = srv
        os.chmod(SOCKET, 0o666)  # SO_PEERCRED authenticates the requesting service.
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return self
