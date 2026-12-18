# Вдвоём — исправленный проект

## Что было исправлено
- Бэкенд (`backend/app.py`) теперь автоматически создаёт таблицу `vdvoem_items` при первом запросе (раньше её отсутствие давало `psycopg.Error` → HTTP 503 при сохранении/загрузке событий).
- Локальный вариант Android-приложения (`android/`) настроен на локальный бэкенд `http://10.0.2.2:8080`.
- Проверено end-to-end: сохранение события возвращает HTTP 200 и `true`.

## Запуск локально
1. PostgreSQL должен быть запущен (пользователь `anastisia`, БД `vdvoem`).
2. Запустить бэкенд:
   ```bash
   cd backend
   ./run.sh
   ```
3. Установить APK из `android/app/build/outputs/apk/debug/app-debug.apk` на эмулятор/устройство.
4. В приложении ввести код, сгенерированный командой:
   ```bash
   cd backend
   env ... python -c "import app; print(app.issue_link(1))"
   ```

## Автономный режим (без Telegram)
- В `VdvoemFixed` бэкенд работает в автономном режиме: Android-приложение не требует Telegram.
- Переменная `STANDALONE=1` (по умолчанию) включает этот режим.

## Продакшен (Amvera/Render)
- Используйте `outputs/app.py` (там тоже добавлено создание `vdvoem_items`).
- В Android-приложении верните `PAGE` на production-URL и `usesCleartextTraffic="false"`.
- Обязательные env: `BOT_TOKEN`, `APP_URL` (https), `TELEGRAM_USER_IDS` (два ID), `DATABASE_URL`.