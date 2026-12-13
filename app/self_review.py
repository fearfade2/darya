"""Reviewable, reversible, local patches. No generated Python or shell is ever run."""

from __future__ import annotations
import asyncio
import inspect
import subprocess
import sys
import tempfile
import time


def trim_echo(text):
    """Remove only adjacent duplicate prose paragraphs in a plain reply."""
    if any(mark in text for mark in ("~~~", chr(96), "<pre>", "://")):
        return text
    parts = []
    for p in text.split("\n\n"):
        if not parts or parts[-1].strip() != p.strip() or len(p.strip()) < 22:
            parts.append(p)
    return "\n\n".join(parts)


def slower_turn(seconds):
    return min(3.0, max(1.05, seconds))


def short_turn(chars):
    return min(chars, 260)


PATCHES = {
    "повторы": (
        trim_echo,
        "Убирать подряд идущие одинаковые абзацы из моих ответов тебе.",
        [
            ("Эта фраза уже прозвучала.\n\nЭта фраза уже прозвучала.", "Эта фраза уже прозвучала."),
            ("Да\n\nДа", "Да\n\nДа"),
            ("обычный ответ", "обычный ответ"),
            ("~~~\nтекст\n~~~", "~~~\nтекст\n~~~"),
        ],
    ),
    "паузы": (
        slower_turn,
        "В наших звонках ждать не меньше 1,05 с тишины, чтобы не обрезать мысль.",
        [(0.4, 1.05), (1.2, 1.2), (3, 3)],
    ),
    "краткость": (
        short_turn,
        "В наших звонках ограничить обычный ответ 260 знаками, сохранив более короткий лимит.",
        [(100, 100), (500, 260), (260, 260)],
    ),
}


def isolated_check(name, directory=None):
    function, _, examples = PATCHES[name]
    # The source comes exclusively from this immutable local registry, not from chats or models.
    source = inspect.getsource(function)
    checks = "\n".join(f"assert {function.__name__}({arg!r}) == {expected!r}" for arg, expected in examples)
    with tempfile.TemporaryDirectory(dir=directory) as work:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", source + "\n" + checks],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=4,
            cwd=work,
            env={},
        )
    if result.returncode:
        raise ValueError("Проверки не пройдены.")
    return len(examples)


def scan(rt, cid):
    s = rt.store
    health = rt.model.status()
    failed = s.rows("SELECT count(*) n FROM events WHERE level='error' AND created>?", (time.time() - 86400,))[0][
        "n"
    ]
    queue = s.rows("SELECT count(*) n FROM pending_replies WHERE status IN ('failed','uncertain')")[0]["n"]
    recent = s.context_history(cid, 60)
    outputs = [v["text"] for v in recent if v["role"] == "assistant"]
    repeated = sum(a == b and len(a) > 21 for a, b in zip(outputs, outputs[1:]))
    doubled = sum(trim_echo(x) != x for x in outputs)
    active = health.get("active_id")
    state = (
        "резерв" if active and active != "primary" else "основная модель" if active else "ответ ещё не подтверждён"
    )
    try:
        rt.calls.voice.check()
        voice = "модели на месте"
    except ValueError:
        voice = "нет локальных моделей"
    reasons = []
    if getattr(getattr(rt, "life", None), "local", None) and rt.life.local.available():
        reasons.append("Локальная модель доступна для переписки, блокнота, звонков и черновиков.")
    if not rt.telegram.ready():
        reasons.append("Нужно восстановить подключение Telegram.")
    if any(x.get("retry_at", 0) > time.time() for x in health.get("connections", [])):
        reasons.append("У одного из API пауза после ошибки. Дождись следующей автоматической проверки.")
    if queue:
        reasons.append("Есть ответы без подтверждения. Не стану отправлять их повторно вслепую.")
    if doubled:
        reasons.append("Вижу одинаковые абзацы. Могу проверить исправление «повторы».")
    if repeated:
        reasons.append("Есть одинаковые ответы на соседних ходах. Надо проверить контекст реплик.")
    return (
        f"Telegram {'подключён' if rt.telegram.ready() else 'отключён'}. Ответы — {state}. Голос — {voice}.\n"
        f"За сутки в журнале {failed} ошибок. Проблемных доставок {queue}. Повторов в недавних ответах {doubled + repeated}.\n"
        + "\n".join(reasons)
    )


async def proposal(name, directory=None):
    import hashlib

    function, description, _ = PATCHES[name]
    n = await asyncio.to_thread(isolated_check, name, directory)
    source = inspect.getsource(function)
    fingerprint = hashlib.sha256(source.encode()).hexdigest()[:8]
    return (
        {"name": name, "version": fingerprint, "expires": time.time() + 900},
        f"Предлагаю исправление «{name}». {description}\n\n{source.strip()}\n\n"
        f"В отдельном процессе прошло {n} проверок. Чтобы включить для нашей лички, скажи «примени исправление {name}» в течение 15 минут.",
    )
