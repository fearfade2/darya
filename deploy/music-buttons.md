# Кнопки поиска музыки

Для вывода меню в личном чате владельца нужен бот с включённым inline-режимом в BotFather. Бот обрабатывает запросы через свой текущий цикл обновлений. Второй обработчик getUpdates не требуется.

1. Поместите `music_buttons.py` в каталог кода бота. Процессу бота нужен отдельный каталог `/run/tt-music`, который systemd создаёт через `RuntimeDirectory=tt-music`. Код проверяет UID клиента через Linux SO_PEERCRED.
2. Создайте обработчик при запуске. Передайте числовой Telegram ID владельца и системный UID процесса Даши. Метод `api.telegram(method, **payload)` должен вызывать Bot API и возвращать поле `result`. Токен бота остаётся у бота.
3. Подпишитесь на `inline_query` и `callback_query` в дополнение к уже принимаемым событиям.

```python
from music_buttons import MusicButtons

music = MusicButtons(api, owner_id, service_uid).start()
for update in updates:
    if not music.update(update):
        handle_other_updates(update)
```

Даша передаёт боту метаданные результатов и получает случайный идентификатор выдачи для inline-запроса. Для чужого аккаунта ответ пустой. Владелец может выбирать треки и страницы в течение 30 минут. Перезапуск бота очищает меню. Если inline-режим выключен, бот может прислать меню владельцу в уже открытый личный чат. Для диагностики проверьте `getMe.supports_inline_queries` и наличие `/run/tt-music/results.sock`.
