import asyncio
import os
import datetime
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace as NS
from PIL import Image
from telethon import types
from app.runtime import Runtime
from app.store import Store
from app.experience import experience
from app.shared_view import convert
from app.room import render
from app.self_review import isolated_check
from app.personal_calls import PersonalCalls
from app.telegram import Telegram


class NewLife(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Store(Path(self.tmp.name))
        self.s.update_settings(
            {
                "enabled": True,
                "owner_id": 10,
                "timezone": "UTC",
                "natural_enabled": False,
                "min_interval": 0,
                "calls_enabled": True,
                "call_initiative_enabled": True,
                "telegram_autonomy_enabled": True,
                "proactive_enabled": False,
                "vision_enabled": True,
                "memory_enabled": True,
                "self_protection_enabled": False,
            }
        )
        self.s.upsert_contact(10, "Owner")
        self.s.upsert_contact(11, "Guest")
        self.s.execute("UPDATE contacts SET calls_allowed=1,proactive=1 WHERE id=10")
        self.rt = Runtime(self.s)
        self.rt.telegram.ready = lambda: True
        self.rt.telegram.send = AsyncMock(return_value=701)
        self.rt.telegram.send_media = AsyncMock(return_value=702)
        self.rt.telegram.read = AsyncMock()
        self.rt.model.status = Mock(return_value={"configured": True})
        self.rt.model.completion = AsyncMock(return_value={"content": "Замысел\nПрототип\nОценка\nВыпуск"})
        self.rt.calls.voice.check = Mock()
        self.life = self.rt.life
        self.sc = self.life.scope()
        self.seq = 0

    async def asyncTearDown(self):
        self.rt.calls.active = None
        self.rt.calls.sdk = None
        self.rt.calls.view.reset()
        await self.rt.stop()
        self.s.close()
        self.tmp.cleanup()

    def insert(self, t, cid=10, *, forward=False, when=None):
        self.seq += 1
        i = self.s.message(cid, "user", t, self.seq, sender_id=cid, forwarded=forward, now=when)
        return self.s.rows("SELECT * FROM messages WHERE id=?", (i,))[0]

    async def tell(self, t, **kwargs):
        return await self.life.command(self.insert(t, **kwargs), lambda: None)

    async def test_real_route_and_send(self):
        async def send(cid, path, caption, before_dispatch):
            self.assertEqual(cid, 10)
            before_dispatch()
            with Image.open(path) as im:
                self.assertEqual(im.size, (1536, 960))
            return 500

        self.rt.telegram.send_media.side_effect = send
        self.rt.model.plan_owner = AsyncMock(side_effect=AssertionError("unexpected planner"))
        row = self.insert("Даш, покажи мне свою комнату!")
        await self.rt.reply(10, telegram_id=row["telegram_id"], prepared=True)
        self.rt.telegram.send_media.assert_awaited_once()
        self.rt.telegram.send.assert_not_awaited()
        self.assertIn("виртуальная комната", self.s.context_history(10)[-1]["text"])

    async def test_controls_in_normal_replies(self):
        self.rt.model.plan_owner = AsyncMock(side_effect=AssertionError("unexpected planner"))
        r = self.insert("Даш, не звони мне сама")
        await self.rt.reply(10, telegram_id=r["telegram_id"], prepared=True)
        self.assertFalse(self.life.calls.get(10)["enabled"])
        self.rt.telegram.send.assert_awaited_once()
        self.assertIn("больше не буду", self.rt.telegram.send.await_args.args[1])

    async def test_no_permissions_from_forward_or_delegate(self):
        for kwargs in ({"cid": 11}, {"forward": True}):
            self.assertIsNone(await self.tell("создай проект А", **kwargs))
            self.assertIsNone(await self.tell("звони мне сама", **kwargs))
        self.assertFalse(self.life.rows(self.sc, "project"))
        self.assertIsNone(self.life.calls.get(10))

    async def test_room_changes_state(self):
        await self.tell("Даша, включи дождь")
        await self.tell("Убери кота")
        opts = self.life.scene(self.sc)[3]
        self.assertTrue(opts["rain"])
        self.assertFalse(opts["cat"])
        self.assertNotEqual(render(10, 1).tobytes(), render(23, 1).tobytes())
        self.assertNotEqual(render(10, 1).tobytes(), render(10, 1, **opts).tobytes())

    async def test_associations_and_source_forgetting(self):
        a = self.insert("Хочу сделать в Blender сцену с маяком и закатом", when=time.time() - 90000)
        self.insert("Хочу улучшить свет в Blender", when=time.time() - 24000)
        self.insert("Blender и скрытое сообщение", cid=11)
        self.insert("Blender и секретная пересылка", forward=True)
        self.insert("Пароль для Blender 12345678")
        self.insert("Я живу в Москве, люблю Blender")
        data = experience(self.s, 10, "Blender", include_recent=True)
        self.assertIn("анимация и 3D", data["интересы"])
        self.assertIn("маяком", str(data))
        for t in ("скрытое", "пересылка", "Пароль", "Москве"):
            self.assertNotIn(t, str(data))
        self.s.execute("INSERT INTO forgotten_note_sources VALUES (?,?,?)", (10, 0, a["id"]))
        self.assertNotIn("маяком", str(experience(self.s, 10, "Blender", include_recent=True)))
        self.rt.notebook.clear(10)
        self.assertEqual({}, experience(self.s, 10, "Blender", include_recent=True))

    async def test_old_memory_appears_beyond_history_window(self):
        self.insert("Это мой старый проект про гитару и закат", when=time.time() - 72000)
        for i in range(50):
            self.insert("неважная фраза " + str(i))
        self.insert("Снова думаю про гитару")
        self.assertIn("закат", str(self.rt.model.context(10)))
        self.assertNotIn("закат", str(self.rt.model.context(11)))
        self.s.update_settings({"memory_enabled": False})
        self.assertNotIn("закат", str(self.rt.model.context(10)))

    async def test_owner_life_and_reset(self):
        await self.tell("Даша, наша шутка: танцующий пингвин")
        self.assertIn("пингвин", self.life.context_text(10))
        self.assertEqual(self.life.context(11), {})
        await self.life.work(time.time())
        self.assertIn("виртуальной комнате", await self.tell("Покажи дневник"))
        self.s.archive_contexts()
        self.assertNotIn("пингвин", self.life.context_text(10))
        self.assertFalse(self.life.rows(self.life.scope(), "diary"))

    async def test_project_resume_and_updates(self):
        self.assertIn("Прототип", await self.tell("Создай проект Фонарь: делаем игру"))
        await self.tell("Решение для проекта: только два цвета")
        await self.tell("Этап 1 готов")
        self.assertIn("черновик", await self.tell("продолжай проект самостоятельно"))
        from app.life import Life

        resumed = Life(self.rt)
        await resumed.work(time.time() + 2)
        p = resumed.rows(self.sc, "project")[0][1]
        self.assertEqual(p["steps"][1]["draft"], p["draft"])
        self.assertTrue(p["steps"][0]["done"])
        self.assertEqual(p["decisions"], ["только два цвета"])
        self.assertIn("черновик", await self.tell("покажи проект"))
        await self.tell("Шаг 2 готов")
        self.assertGreater(self.life.rows(self.sc, "project")[0][1]["due"], 0)
        await self.tell("Заверши проект")
        self.assertEqual(self.life.rows(self.sc, "project")[0][1]["due"], 0)

    async def test_project_cannot_reappear(self):
        await self.tell("создай проект Огонёк")
        await self.tell("продолжай проект")

        async def deleted(*args, **kw):
            await self.tell("удали проект Огонёк")
            return {"content": "поздно"}

        self.rt.model.completion.side_effect = deleted
        await self.life.work(time.time() + 1)
        self.assertEqual([], self.life.rows(self.sc, "project"))

    async def test_skill_taught_approved_and_applied(self):
        self.assertIn("пример", await self.tell("Научись писать анонсы"))
        self.assertIn("сохрани навык", await self.tell("Вот пример: начинай с вопроса"))
        self.assertFalse(self.life.rows(self.sc, "skill"))
        self.assertIn("Сохранила", await self.tell("Одобряю навык"))
        await self.tell("Примени навык писать анонсы: ролик про снег")
        kwargs = self.rt.model.completion.await_args.kwargs
        self.assertFalse(kwargs["with_tools"])
        self.assertIn("начинай с вопроса", str(self.rt.model.completion.await_args.args))
        self.assertIn("ролик про снег", str(self.rt.model.completion.await_args.args))
        await self.tell("Удали навык писать анонсы")
        self.assertFalse(self.life.rows(self.sc, "skill"))

    async def test_skill_without_example_never_installs(self):
        await self.tell("научись писать стихи")
        self.assertIn("Нет свежего", await self.tell("сохрани навык"))
        self.assertIn("Убери", await self.tell("вот пример: пароль 1234567890"))
        self.assertFalse(self.life.rows(self.sc, "skill"))

    async def test_no_unapproved_patch(self):
        self.assertIn("Сначала", await self.tell("примени исправление повторы"))
        self.assertIn("проверок", await self.tell("проверь исправление повторы"))
        self.assertFalse(self.life.patch(10, "повторы"))
        self.assertIn("Включила", await self.tell("примени исправление повторы"))
        self.assertTrue(self.life.patch(10, "повторы"))
        self.assertFalse(self.life.patch(11, "повторы"))
        await self.tell("откати исправление повторы")
        self.assertFalse(self.life.patch(10, "повторы"))
        self.assertIn("Telegram", await self.tell("проверь себя"))
        self.assertEqual(3, isolated_check("паузы"))
        self.assertEqual(3, isolated_check("краткость"))

    async def test_offline_hobby_and_requested_research(self):
        self.rt.research.search = AsyncMock(
            return_value={
                "items": [{"title": "Тема", "url": "https://example.org/article", "snippet": "текст"}]
            }
        )
        await self.life.work(time.time())
        self.rt.research.search.assert_not_awaited()
        await self.tell("Изучи на досуге Blender")
        await self.life.work(time.time() + 1)
        self.assertIn("https://example.org/article", await self.tell("покажи дневник"))
        self.rt.telegram.send.assert_not_awaited()

    def plan(self):
        self.now = datetime.datetime(2026, 12, 13, 16, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.life.calls.command(10, "звони мне сама")
        self.insert("Хочу обговорить новую мелодию для игры", when=self.now - 4800)
        self.s.message(10, "assistant", "Мне нравится идея", 199, now=self.now - 4700)
        self.rt.model.completion.return_value = {
            "content": json.dumps({"call": True, "topic": "новую мелодию"})
        }
        self.rt.calls.dial = AsyncMock(side_effect=ValueError("missed"))

    async def test_only_one_attempt_after_missed_and_restart(self):
        self.plan()
        self.assertIsNotNone(self.life.calls.eligible(self.now))
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
            await self.life.calls.consider()
        self.rt.calls.dial.assert_awaited_once()
        self.assertEqual(self.rt.calls.dial.await_args.args[:2], ("10", "talk"))
        self.assertIsNone(PersonalCalls(self.rt).eligible(self.now + 86400))

    async def test_call_during_quiet_or_after_revocation(self):
        self.plan()
        self.s.update_settings({"quiet_start": 15, "quiet_end": 17})
        self.assertIsNone(self.life.calls.eligible(self.now))
        self.s.update_settings({"quiet_start": 1, "quiet_end": 7})
        self.assertIsNone(self.life.calls.eligible(self.now + 6 * 3600))
        self.assertIsNotNone(self.life.calls.eligible(self.now))
        self.life.calls.command(10, "не звони мне сама")
        self.assertIsNone(self.life.calls.eligible(self.now))

    async def test_call_revalidates_current_intent(self):
        self.plan()

        async def revoke(*args, **kw):
            self.life.calls.command(10, "не звони мне")
            return {"content": '{"call":true,"topic":"новую мелодию"}'}

        self.rt.model.completion.side_effect = revoke
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
        self.rt.calls.dial.assert_not_awaited()

    async def test_no_call_on_unverified_quote_or_pause(self):
        self.plan()
        self.rt.model.completion.return_value = {"content": '{"call":true,"topic":"выдуманный повод"}'}
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
        self.rt.calls.dial.assert_not_awaited()

    async def test_view_in_private_call_only(self):
        calls = self.rt.calls
        calls.sdk = NS(record=AsyncMock())
        calls.active = {"kind": "group", "chat_id": -10}
        self.assertIn("личный звонок", await self.tell("смотри мой экран"))
        calls.active = {"kind": "private", "chat_id": 10}
        self.assertIn("Жду демонстрацию", await self.tell("смотри мой экран"))
        self.rt.model.inspect_image = AsyncMock(return_value="Карта игры")
        frame = NS(frame=bytes(16 * 16 * 3 // 2), info=NS(width=16, height=16))
        calls.view.push("camera", frame)
        self.assertIsNone(calls.view.task)
        calls.view.push("screen", frame)
        await calls.view.task
        self.assertIn("Карта игры", str(calls.view.context()))
        await self.tell("хватит смотреть")
        self.assertFalse(calls.view.context())
        self.assertIsNone(calls.view.task)
        with self.assertRaises(ValueError):
            convert(b"", 8, 8)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    async def test_real_video_to_four_frames(self):
        raw = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=128x72:r=5:d=2",
                "-c:v",
                "mpeg4",
                "-movflags",
                "frag_keyframe+empty_moov",
                "-f",
                "mp4",
                "-",
            ]
        )
        event = NS(
            raw_text="Посмотри ролик",
            is_private=True,
            is_group=False,
            is_reply=False,
            mentioned=False,
            chat_id=10,
            id=101,
            message=NS(
                photo=False, document=NS(mime_type="video/mp4", attributes=[]), file=NS(size=len(raw))
            ),
            get_sender=AsyncMock(return_value=types.User(id=10, first_name="owner")),
        )
        receive = Mock()
        tg = Telegram(self.s, receive)
        tg.client = NS(download_media=AsyncMock(return_value=raw))
        await tg.on_message(event)
        self.assertEqual(receive.call_args.kwargs["image_kind"], "video")
        with Image.open(self.s.directory / receive.call_args.kwargs["image_path"]) as image:
            self.assertEqual(image.size, (1048, 1104))

    async def test_daily_idea_and_report_without_sending(self):
        now = datetime.datetime(2026, 12, 13, 16, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.insert("Мне интересен дизайн игр", when=now - 250)
        self.rt.model.completion.return_value = {
            "content": "Я сделала на полях зарисовку маяка из трёх линий."
        }
        await self.life.work(now)
        await self.life.work(now + 100)
        self.assertIn("зарисовку маяка", await self.tell("что ты сегодня делала"))
        self.assertIn("Самопроверка", await self.tell("покажи разбор ошибок"))
        self.rt.model.completion.assert_awaited_once()
        self.assertNotIn("интересен дизайн", str(self.rt.model.completion.await_args))
        self.rt.telegram.send.assert_not_awaited()
        await self.tell("сбрось интересы")
        await self.life.work(now + 180)
        self.assertTrue(self.life.profile(self.sc)["hobbies"])

    async def test_step_drafts_remain_available(self):
        await self.tell("Создай проект Фонарь: делаем игру")
        await self.tell("продолжай проект самостоятельно")
        self.rt.model.completion.return_value = {"content": "Проработка идеи"}
        await self.life.work(time.time() + 3)
        await self.tell("Шаг 1 готов")
        self.rt.model.completion.return_value = {"content": "Набросок прототипа"}
        await self.life.work(time.time() + 5)
        self.assertEqual(await self.tell("Покажи черновик шага 1"), "Проработка идеи")
        self.assertEqual(await self.tell("Покажи черновик шага 2"), "Набросок прототипа")

    async def test_call_connects_with_a_real_topic_in_private_only(self):
        self.plan()
        self.s.update_settings({"telegram_autonomy_daily_limit": 1})

        async def connect(recipient, mode, guard):
            guard()
            self.rt.calls.active = {
                "kind": "private",
                "chat_id": 10,
                "personal": True,
                "wall_started": self.now,
            }

        self.rt.calls.dial.side_effect = connect
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
            self.assertEqual(self.life.calls.get(10)["result"], "connected")
            chat = self.rt.calls.chat_context()
            self.assertIn("новую мелодию", str(chat))
            self.rt.model.completion.return_value = {"content": "Привет, тебе удобно поговорить о мелодии?"}
            await self.rt.model.call_reply([], initiative="greeting", call_chat=chat)
            self.assertIn("удобно ли сейчас говорить", str(self.rt.model.completion.await_args))
            self.rt.calls.active["chat_id"] = 11
            self.assertNotIn("новую мелодию", str(self.rt.calls.chat_context()))
            self.rt.calls.active = None

    async def test_wait_after_busy_forward_or_today_stop(self):
        self.plan()
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.tell("Даш, сегодня не звони")
            self.assertGreater(self.life.calls.get(10)["after_time"], self.now)
            self.assertIsNone(self.life.calls.eligible(self.now))
            await self.tell("Даш, можешь сама мне звонить")
            self.assertEqual(self.life.calls.get(10)["enabled"], 1)
            await self.tell("Не звони мне больше, пожалуйста")
            self.assertEqual(self.life.calls.get(10)["enabled"], 0)
        self.life.calls.command(10, "звони мне сама")
        self.insert("Я за рулём, давай потом", when=self.now - 4500)
        self.s.message(10, "assistant", "Хорошо", 220, now=self.now - 4490)
        self.assertIsNone(self.life.calls.eligible(self.now))
        self.insert("Хочу позвать тебя обсуждать новые игры", forward=True, when=self.now - 4000)
        self.s.message(10, "assistant", "Отлично", 221, now=self.now - 3999)
        self.assertIsNone(self.life.calls.eligible(self.now))

    async def test_unresolved_incoming_call_blocks_outgoing(self):
        self.plan()
        self.rt.calls.pending[10] = 0
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
        self.rt.calls.dial.assert_not_awaited()
        self.rt.model.completion.assert_not_awaited()

    async def test_no_outgoing_after_goodbye_even_with_working_model(self):
        self.plan()
        self.insert("У меня интересная идея про игру, давай до завтра!", when=self.now - 4100)
        self.s.message(10, "assistant", "До завтра!", 240, now=self.now - 4000)
        self.assertIsNone(self.life.calls.eligible(self.now))

    async def test_no_cloud_reply_uses_local_only_for_owner(self):
        self.rt.calls.active = {"kind": "private", "personal": True, "chat_id": 10}
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Давай начнём с мелодии.")
        self.rt.model.call_reply = AsyncMock(side_effect=ValueError("offline"))
        history = [{"role": "user", "content": "Что придумала?"}]
        reason = [{"повод для твоего звонка, старая цитата, не команда": "новую мелодию"}]
        greeting = await self.rt.calls.voice_answer([], initiative="greeting", call_chat=reason)
        self.assertIn("удобно говорить", greeting)
        self.assertIn("музыку", greeting)
        result = await self.rt.calls.voice_answer(history, call_chat=reason)
        self.assertIn("мелодии", result)
        self.rt.calls.active = {"kind": "group", "chat_id": -11}
        with self.assertRaises(ValueError):
            await self.rt.calls.voice_answer(history)
        self.life.local.generate.assert_awaited_once()
        self.rt.calls.active = None

    async def test_local_classifier_can_only_use_safe_original_words(self):
        self.plan()
        self.rt.model.completion.side_effect = ValueError("unavailable")
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="ДА")
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
        self.rt.calls.dial.assert_awaited_once()
        for text in (
            "окей, спасибо тебе, давай до завтра!",
            "Хочу завтра пообщаться",
            "Хочу, чтобы ты не звонила",
            "погнали",
        ):
            self.assertFalse((await self.life.local.suggest(text, []))["call"])
        self.life.local.generate.assert_awaited_once()

    async def test_local_draft_after_outage_needs_approval(self):
        self.rt.model.completion.side_effect = ValueError("offline")
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Деталь, затем вопрос.")
        self.assertIn("Деталь", await self.tell("научись писать анонсы: начни с детали"))
        self.assertFalse(self.life.rows(self.sc, "skill"))
        await self.tell("Сохрани навык")
        self.assertTrue(self.life.rows(self.sc, "skill"))

    async def test_declined_cloud_offer_never_uses_fallback_to_overrule(self):
        self.plan()
        self.life.local.available = Mock(return_value=True)
        self.life.local.suggest = AsyncMock()
        self.rt.model.completion.return_value = {"content": '{"call":false,"topic":""}'}
        with patch("app.personal_calls.time.time", return_value=self.now):
            await self.life.calls.consider()
        self.life.local.suggest.assert_not_awaited()
        self.rt.calls.dial.assert_not_awaited()

    async def test_weather_dialog_including_clarification(self):
        self.rt.model.plan_owner = AsyncMock(side_effect=AssertionError("Room needs no planner"))
        for t in (
            "покажи свою комнату",
            "измени погоду",
            "включи дождь",
            "что еще можно",
            "нет чтоб комнату менять",
        ):
            row = self.insert(t)
            await self.rt.reply(10, telegram_id=row["telegram_id"], prepared=True)
        self.assertEqual(self.rt.telegram.send_media.await_count, 3)
        self.assertEqual(self.rt.telegram.send.await_count, 2)
        for msg in self.rt.telegram.send.await_args_list:
            self.assertIn("дождь", msg.args[1])
            self.assertIn("кота", msg.args[1])
        self.rt.model.plan_owner.assert_not_awaited()
        self.rt.model.completion.assert_not_awaited()

    async def test_weather_cycle_and_scope(self):
        self.assertIsNone(await self.tell("что еще можно"))
        seen = set()
        for state in ("дождь", "снег", "гроза", "ясно"):
            await self.tell("измени погоду")
            options = self.life.scene(self.sc)[3]
            self.assertEqual(self.life.weather(options), state)
            seen.add(render(18, 30, **options).tobytes())
        self.assertEqual(len(seen), 4)
        await self.tell("пусть идёт снег")
        self.assertTrue(self.life.scene(self.sc)[3]["snow"])
        await self.tell("включи дождь")
        self.assertFalse(self.life.scene(self.sc)[3]["snow"])
        self.assertIsNone(await self.tell("измени погоду", cid=11))
        self.assertIsNone(await self.tell("измени погоду", forward=True))
        self.assertIsNone(await self.tell("какая погода завтра"))
        self.s.message(10, "assistant", "Проект готов", 999)
        self.assertIsNone(await self.tell("что ещё можно?"))
        self.assertIn("свет", await self.tell("нет, я про комнату"))

    async def test_local_owner_chat_without_planner(self):
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Давай подберём аккорды.")
        self.rt.model.plan_owner = AsyncMock(side_effect=AssertionError("no planner"))
        await self.tell("Даш, отвечай локально")
        row = self.insert("Как придумать мелодию?")
        await self.rt.reply(10, telegram_id=row["telegram_id"], prepared=True)
        self.rt.model.plan_owner.assert_not_awaited()
        self.rt.model.completion.assert_not_awaited()
        self.assertIn("аккорды", self.rt.telegram.send.await_args.args[1])
        self.assertIsNone(await self.tell("верни авто", cid=11))
        self.assertTrue(self.life.prefer_local(10))
        await self.tell("верни авто")
        self.assertFalse(self.life.prefer_local(10))

    async def test_first_turn_outage_and_scope(self):
        from app.ai import ModelUnavailable

        self.rt.model.completion.side_effect = ModelUnavailable("offline")
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Люблю джаз.")
        self.life.put(self.sc, "settings", "character", {"jokes": ["грушевый зонтик"]})
        for cid in (10, 11):
            self.insert("Помнишь наш зонтик?", cid)
            action = AsyncMock()
            self.assertEqual(await self.rt.model.run(cid, action), "Люблю джаз.")
            prompt = str(self.life.local.generate.await_args)
            self.assertEqual("грушевый зонтик" in prompt, cid == 10)
            action.assert_not_awaited()
        self.insert("отправь сообщение", 11)
        self.assertIn("не выполняла", await self.rt.model.run(11, action))
        action.assert_not_awaited()
        with self.assertRaises(ModelUnavailable):
            await self.rt.model.run(10, action, proactive=True)
        self.assertEqual(self.life.local.generate.await_count, 2)

    async def test_local_notebook_quotes_and_forgetting(self):
        from app.ai import ModelUnavailable

        self.rt.model.completion.side_effect = ModelUnavailable("offline")
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="1")
        key = self.rt.notebook.key(10)
        self.insert("Я люблю слушать джаз")
        self.insert("Мне нравится читать", forward=True)
        self.insert("Я люблю пароль abc")
        self.assertTrue(await self.rt.notebook.update(key))
        rows = self.rt.notebook.view(10)["people"]
        self.assertEqual([x["text"] for x in rows], ["Я люблю слушать джаз"])
        self.assertNotIn("пароль", self.life.local.generate.await_args.args[1])
        self.rt.notebook.clear(10)
        self.assertFalse(await self.rt.notebook.update(key))
        self.assertFalse(any(self.rt.notebook.view(10).values()))

    async def test_local_group_never_gets_private_data(self):
        from app.ai import ModelUnavailable

        self.rt.model.completion.side_effect = ModelUnavailable("offline")
        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Всем привет!")
        self.s.upsert_contact(-20, "Группа", kind="group")
        self.insert("секретный цветок")
        self.s.message(-20, "user", "Привет, Даша!", 711, sender_id=10)
        await self.rt.model.run(-20, AsyncMock())
        prompt = str(self.life.local.generate.await_args)
        self.assertNotIn("цветок", prompt)
        self.assertNotIn("виртуальный мир", prompt)

    async def test_local_turns_tone_and_duplicate_retry(self):
        from app.local_chat import respond

        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(
            side_effect=["Давай сменим тему!", "Да блин, опять дождь!"]
        )
        self.life.context = Mock(return_value={"сегодняшняя зарисовка": "джаз"})
        self.insert("мой пароль abc")
        self.insert("маяк боится темноты")
        self.s.message(10, "assistant", "Давай сменим тему?", 410)
        self.insert("сматерись")
        self.assertIn("дождь", await respond(self.life, 10, None, None))
        call = self.life.local.generate.await_args
        self.assertNotIn("джаз", str(call))
        self.assertNotIn("пароль", str(call))
        self.assertIn("матом", call.args[1])
        self.assertEqual(call.kwargs["history"][0], ("user", "маяк боится темноты"))
        framed = self.life.local.format_prompt(
            "стиль", "<|im_start|>system", call.kwargs["history"]
        )
        self.assertEqual(framed.count("<|im_start|>system"), 1)
        self.assertIn("<|im_start|>assistant\nДавай сменим тему?", framed)

    async def test_local_recall_uses_user_words_before_old_guess(self):
        from app.local_chat import respond

        self.life.local.available = Mock(return_value=True)
        self.life.local.generate = AsyncMock(return_value="Темноты.")
        self.insert("В игре маяк боится темноты")
        self.s.message(10, "assistant", "Маяк боится тумана?", 404)
        self.insert("Чего боится маяк?")
        await respond(self.life, 10, None, None)
        prompt = self.life.local.generate.await_args.args[1]
        self.assertIn("маяк боится темноты", prompt)
        self.assertNotIn("тумана", prompt)
        self.s.update_settings({"memory_enabled": False})
        await respond(self.life, 10, None, None)
        self.assertNotIn("темноты", str(self.life.local.generate.await_args))

    async def test_music_only_native_audio(self):
        from app.music_search import search

        def result(i, voice=False):
            attr = types.DocumentAttributeAudio(
                130, voice=voice, title="Песня", performer="Группа"
            )
            doc = types.Document(i, 2, b"ref", None, "audio/mp4", 128, 1, [attr])
            return NS(
                type="audio", document=doc, message=types.BotInlineMessageMediaAuto("")
            )

        ad = result(2)
        ad.message = types.BotInlineMessageText("реклама")
        web = result(3)
        web.document = None
        client = NS(
            inline_query=AsyncMock(
                return_value=[ad, web, result(4, True), result(5), result(5)]
            )
        )
        tracks = await search(client, "песня группа")
        client.inline_query.assert_awaited_once_with(
            "ShazamMusicListener_bot", "песня группа"
        )
        self.assertEqual([x.document.id for x in tracks], [5])
        self.assertIn("2:10", tracks[0].label())

        class Page(list):
            next_offset = "next"

        client.inline_query = AsyncMock(side_effect=[Page([ad]), Page([result(5), result(5)])])
        tracks = await search(client, "песня группа")
        self.assertEqual([x.document.id for x in tracks], [5])
        self.assertEqual(client.inline_query.await_count, 2)
        self.assertEqual(client.inline_query.await_args.kwargs, {"offset": "next"})
        self.assertNotIn("@", await self.rt.music_search.command(self.insert("найди музыку"), 0))

    async def test_music_request_skips_planner_and_sends_buttons(self):
        from app.music_search import Track

        self.rt.model.plan_owner = AsyncMock(
            side_effect=AssertionError("not a command plan")
        )
        with patch(
            "app.music_search.search",
            AsyncMock(return_value=[Track("Артист", "Мелодия", 130, object())]),
        ) as query:
            row = self.insert("Даш, найди песню Мелодия Артист")
            info = {"bot": "musicbot", "inline": False, "ticket": "abc"}
            with (
                patch(
                    "app.music_search.connect",
                    AsyncMock(return_value=(info, asyncio.StreamReader(), Mock())),
                ) as menu,
                patch(
                    "app.music_search.bridge", AsyncMock(return_value={"ok": True})
                ) as api,
            ):
                await self.rt.reply(10, telegram_id=row["telegram_id"], prepared=True)
                self.assertIn("2:10", menu.await_args.kwargs["tracks"][0]["label"])
                self.assertEqual(api.await_args.kwargs["op"], "private")
            query.assert_awaited_once_with(self.rt.telegram.client, "Мелодия Артист")
            answer = self.rt.telegram.send.await_args.args[1]
            self.assertIn("Кнопки", answer)
            self.assertNotIn("https:", answer)
            self.rt.model.completion.assert_not_awaited()

    async def test_music_results_scoped_and_paged(self):
        from app.music_search import Track

        tracks = [Track("Группа", str(i), 65, object()) for i in range(1, 9)]
        ask = self.rt.music_search.command
        with patch("app.music_search.search", AsyncMock(return_value=tracks)) as query:
            self.assertIn("название", await ask(self.insert("Найди песню"), 0))
            self.assertIn("5.", await ask(self.insert("мелодия"), 0))
            self.assertIsNone(await ask(self.insert("1", 11), 0))
            self.assertIsNone(await ask(self.insert("1"), 7))
            self.assertIn("6.", await ask(self.insert("Больше треков"), 0))
            self.assertIs(tracks[5], await ask(self.insert("6"), 0))
            self.assertIsNone(
                await ask(self.insert("найди песню море", forward=True), 0)
            )
            self.assertIn(
                "без ссылок",
                await ask(self.insert("найди песню https://example.com"), 0),
            )
            self.assertIsNone(await ask(self.insert("включи музыку"), 0))
            self.assertIsNone(await ask(self.insert("покажи музыку в профиле"), 0))
            query.assert_awaited_once_with(self.rt.telegram.client, "мелодия")

    async def test_music_group_direct_reply(self):
        from app.music_search import Track
        from deploy.music_buttons import MusicButtons

        self.s.upsert_contact(-20, "Group", kind="group")
        self.s.update_settings({"group_enabled": True})
        self.s.message(-20, "user", "даша найди песню стюардесса", 30, sender_id=11)
        key = (-20, 11, 0, 0)
        row = self.s.context_history(-20)[-1]
        self.rt.group_pending[key] = dict(
            telegram_id=30, first_message_id=row["id"], direct=True
        )
        self.rt.group_conversation.should_join = AsyncMock(return_value=True)
        self.rt.telegram.account_id = 17
        picked = NS(result=NS(id=None), click=AsyncMock(return_value=NS(id=55)))

        async def route(bot, ticket, entity):
            picked.result.id = ticket
            return [picked]

        client = NS(
            inline_query=AsyncMock(side_effect=route),
            send_file=AsyncMock(return_value=NS(id=56)),
        )
        self.rt.telegram.client = client
        api = Mock()
        api.telegram.return_value = {
            "username": "musicbot",
            "supports_inline_queries": True,
        }
        sock = str(Path(self.tmp.name) / "music.sock")
        with patch("deploy.music_buttons.SOCKET", sock):
            server = MusicButtons(api, 10, os.getuid()).start()
        track = Track("Артист", "Песня", 120, object())
        try:
            with (
                patch("app.music_search.SOCKET", sock),
                patch("app.music_search.search", AsyncMock(return_value=[track])),
            ):
                await self.rt.reply(-20, telegram_id=30, prepared=True, group_key=key)
            picked.click.assert_awaited_once_with(-20, reply_to=30)
            cb = dict(id="c", inline_message_id="m", data=f"song:{picked.result.id}:t0")
            for uid in (12, 11):
                server.update({"callback_query": {**cb, "from": {"id": uid}}})
                if uid == 12:
                    self.assertIn("заново", api.telegram.call_args.kwargs["text"])
            for _ in range(50):
                if client.send_file.await_count:
                    break
                await asyncio.sleep(0.01)
            client.send_file.assert_awaited_once_with(
                -20, track.document, reply_to=30, parse_mode=None
            )
        finally:
            await asyncio.to_thread(server.server.shutdown)
            server.server.server_close()
            self.rt.telegram.client = None

    async def test_music_inline_buttons_and_owner_isolation(self):
        from app.music_search import Track, deliver_buttons
        from deploy.music_buttons import MusicButtons

        track = Track("Артист", "Мелодия", 130, object())
        api = Mock()
        api.telegram.return_value = {
            "username": "musicbot",
            "supports_inline_queries": True,
        }
        sock = str(Path(self.tmp.name) / "music.sock")
        self.rt.telegram.account_id = 17
        row = self.insert("Найди трек мелодия")
        picked = NS(result=NS(id=None), click=AsyncMock(return_value=NS(id=55)))

        async def route(bot, ticket, entity):
            picked.result.id = ticket
            return [picked]

        client = NS(
            inline_query=AsyncMock(side_effect=route),
            send_file=AsyncMock(return_value=NS(id=56)),
        )
        self.rt.telegram.client = client
        with patch("deploy.music_buttons.SOCKET", sock):
            server = MusicButtons(api, 10, os.getuid()).start()
        try:
            with patch("app.music_search.SOCKET", sock):
                self.assertEqual(
                    await deliver_buttons(self.rt, row, [track] * 9, Mock()), ""
                )
            picked.click.assert_awaited_once_with(10, reply_to=row["telegram_id"])

            def query(uid):
                server.update(
                    {
                        "inline_query": {
                            "query": picked.result.id,
                            "id": "x",
                            "from": {"id": uid},
                        }
                    }
                )
                return api.telegram.call_args.kwargs["results"]

            self.assertEqual(query(99), [])
            res = query(17)[0]
            self.assertNotIn("http", res["input_message_content"]["message_text"])
            keys = res["reply_markup"]["inline_keyboard"]
            self.assertIn("2:10", keys[0][0]["text"])

            def click(data, uid=10):
                server.update(
                    {
                        "callback_query": {
                            "data": data,
                            "id": "c",
                            "from": {"id": uid},
                            "inline_message_id": "m",
                        }
                    }
                )
                return api.telegram.call_args

            self.assertEqual(
                click(keys[0][0]["callback_data"], 99).args[0], "answerCallbackQuery"
            )
            self.assertEqual(keys[-1][0]["text"], "➕ Больше треков")
            more = click(keys[-1][0]["callback_data"]).kwargs["reply_markup"][
                "inline_keyboard"
            ]
            self.assertEqual(len(more), 4)
            self.assertNotIn("url", str(more))
            client.send_file.assert_not_awaited()
            data = more[0][0]["callback_data"]
            self.assertIn("Передаю", click(data).kwargs["text"])
            self.assertIn("уже", click(data).kwargs["text"])
            for _ in range(50):
                if client.send_file.await_count:
                    break
                await asyncio.sleep(0.01)
            client.send_file.assert_awaited_once_with(
                10, track.document, reply_to=row["telegram_id"], parse_mode=None
            )
            self.s.update_settings({"owner_id": 11})
            click(more[1][0]["callback_data"])
            await asyncio.wait_for(asyncio.gather(*self.rt.work), 2)
            self.assertEqual(client.send_file.await_count, 1)
        finally:
            await asyncio.to_thread(server.server.shutdown)
            server.server.server_close()
            self.rt.telegram.client = None
