# Reposter

## Описание

`Reposter` — это автоматизированный инструмент для синхронизации и репостинга контента между социальными сетями VK.ru и Telegram. Приложение периодически проверяет новые публикации в указанных источниках VK, обрабатывает их (включая загрузку медиафайлов с помощью yt-dlp) и публикует в целевые каналы Telegram. Поддерживается гибкая настройка правил репостинга и параметров загрузки.

## Возможности

* **Автоматический мониторинг:** Периодическая проверка новых постов в VK (со стен групп или из VK Donut).
* **Гибкие правила репостинга:** Настройка связок (bindings) между источниками VK и целевыми каналами Telegram.
* **Обработка медиа:** Загрузка видео и аудио с различных платформ (через yt-dlp) и их последующая публикация.
* **Поддержка Telegram:** Отправка текстовых сообщений, фото, видео, аудио и документов в каналы Telegram.
* **Управление сессиями:** Использование сессионных файлов для Telegram для сохранения авторизации.
* **Настраиваемые параметры:** Все ключевые параметры работы приложения задаются через файл `config.yaml`.

## Установка

Вы также можете скачать готовое приложение из раздела [Релизы](https://github.com/your-username/reposter/releases).

1. **Клонируйте репозиторий:**

    ```bash
    git clone https://github.com/your-username/reposter.git
    cd reposter
    ```

2. **Создайте виртуальное окружение и установите зависимости:**
    Используйте `uv` (рекомендуется) или `pip`:

    **С помощью uv:**

    ```bash
    uv venv
    source .venv/bin/activate # Linux/macOS
    .venv\Scripts\activate # Windows
    uv pip install -e .
    ```

    **С помощью pip:**

    ```bash
    python -m venv .venv
    source .venv/bin/activate # Linux/macOS
    .venv\Scripts\activate # Windows
    pip install -e .
    ```

## Конфигурация

Основная конфигурация проекта находится в файле `config.yaml`. Создайте этот файл в корневой директории проекта, если его нет, и заполните его следующими данными. Некоторые параметры также могут быть заданы через переменные окружения.

```sh
# Пример .env
# --- Основные токены и ключи (могут быть также заданы через переменные окружения) ---
VK_TOKENIST_KEY: api_key из %APPDATA%\vk-tokenist\config.json
# VK_TOKENIST_URL: http://127.0.0.1:8765 (по умолчанию)
TELEGRAM_API_ID: Ваш API ID для Telegram
TELEGRAM_API_HASH: Ваш API Hash для Telegram
```

```yaml
# Пример config.yaml
# --- Настройки приложения ---
app:
  wait_time_seconds: 600 # Интервал между проверками новых постов (в секундах). Минимум 1.
  state_file: state.yaml # Имя файла для сохранения состояния приложения (например, ID последних постов).
  session_name: user_session # Имя сессии Pyrogram для Telegram.
  binding_pause: # Диапазон случайной паузы между привязками, в секундах.
    min_seconds: 5
    max_seconds: 15
  flood_control: # Экспоненциальные повторы при rate limit / Flood control от VK.
    max_attempts: 6
    initial_delay_seconds: 30
    max_delay_seconds: 300

# --- Правила репостинга (список связок VK -> Telegram) ---
bindings:
  - vk:
      domain: example_vk_group # Короткое имя или ID группы/пользователя VK (например, "apiclub" или "1").
      post_count: 10 # Количество последних постов для проверки. Минимум 1.
      post_source: wall # Источник постов: "wall" (стена) или "donut" (VK Donut).
    telegram:
      channel_ids: # Список ID или @username каналов Telegram, куда будут отправляться посты.
        - -1001234567890 # Пример ID канала (начинается с -100)
        - "@my_telegram_channel" # Пример @username канала
  # - Добавьте здесь другие связки, если необходимо

# --- Настройки загрузчика медиа (yt-dlp) ---
downloader:
  # Откуда брать cookie и какой профиль перезапускать. Формат как у
  # --cookies-from-browser в yt-dlp: browser[:profile[:keyring[:container]]]
  cookies_from_browser: "firefox:default-release-1"
  output_path: downloads # Путь для временных загрузок медиафайлов.
  yt_dlp_opts: # Дополнительные опции для yt-dlp (см. документацию yt-dlp).
    format: bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best
  retries:
    count: 3 # Количество попыток загрузки файла.
    delay_seconds: 10 # Задержка между попытками (в секундах).
  browser_restart_wait_seconds: 30 # Время ожидания после перезапуска браузера.
```

Поле `browser` устарело: если `cookies_from_browser` не задан, используется старое поле (без профиля). Профиль Firefox понимается в любом виде: имя из Firefox (`-P`), имя папки профиля или путь — приложение само резолвит его через `profiles.ini`. Для Firefox перезапускается только указанный профиль; для Chrome/Edge — весь браузер.

### Получение токенов и ключей

#### Telegram (API ID и API Hash)

Для взаимодействия с Telegram API от имени пользователя вам потребуются `api_id` и `api_hash`.

1. Перейдите на сайт [my.telegram.org](https://my.telegram.org/).
2. Войдите в свою учетную запись Telegram.
3. Нажмите "API development tools".
4. Заполните поля:
    * **App title:** `Reposter` (или любое другое название)
    * **Short name:** `reposter`
    * **Platform:** `Desktop`
    * **URL:** (можно оставить пустым)
    * **Description:** (можно оставить пустым)
5. Нажмите "Create app".
6. Вы получите `App api_id` и `App api_hash`. Скопируйте их и вставьте в `config.yaml` в соответствующие поля `TELEGRAM_API_ID` и `TELEGRAM_API_HASH` (или задайте как переменные окружения).

При первом запуске приложения с этими данными, оно запросит ваш номер телефона и код подтверждения для создания сессионного файла (имя которого задается в `app.session_name`), который будет использоваться для дальнейшей авторизации.

#### VK.ru (vk-tokenist)

VK больше не принимает постоянные пользовательские токены. Access token VK ID выдаёт сервис `vk-tokenist`: он сам обновляет токен и отдаёт актуальное значение по HTTP.

1. **Настройте и запустите vk-tokenist:**
    * Следуйте README `vk-tokenist`: настройте приложение VK ID, один раз выполните `vk-tokenist login` и запустите сервис.
    * Возьмите `api_key` из его `config.json` (на Windows — `%APPDATA%\vk-tokenist\config.json`).

2. **Настройте reposter:**
    * Укажите этот `api_key` в `VK_TOKENIST_KEY` в `.env` или переменной окружения.
    * Если сервис слушает нестандартный адрес (по умолчанию `http://127.0.0.1:8765`), задайте также `VK_TOKENIST_URL`.

`reposter` кэширует access token до его `expires_at`, при ошибке авторизации VK (код `5` или HTTP `401`) один раз перечитывает токен и повторяет вызов, а в health-check обращается к `/healthz` сервиса.

Запросы к VK API отправляются не чаще одного раза в секунду (`CALL_INTERVAL_SECONDS = 1.0` в `src/reposter/managers/vk_manager.py`). VK всё равно может ограничивать запросы ошибками rate limit (коды 6, 9 `Flood control`, 29). `reposter` повторяет `wall.get` с экспоненциальной задержкой по настройкам `app.flood_control` (по умолчанию: старт с 30 с, удвоение до 300 с, всего 6 попыток ≈ 12,5 мин ожидания). Если повторы при flood control исчерпаны, ошибка логируется, а оставшиеся привязки текущего цикла пропускаются (следующий цикл начнётся через `app.wait_time_seconds`). Между привязками `reposter` ждёт случайную паузу из `app.binding_pause` (по умолчанию 5–15 с).

## Запуск

После настройки `config.yaml` вы можете запустить приложение:

```bash
uv run python -m src.reposter
```

или

```bash
uv run python main.py
```

Для запуска в режиме отладки используйте флаг `--debug`:

```bash
uv run python -m src.reposter --debug
```

## Разработка

### Запуск тестов

```bash
uv run pytest tests
```

### Проверка линтером (ruff)

```bash
uv run ruff check .
```

### Автоматическое исправление линтером (ruff)

```bash
uv run ruff check --fix .
```

### Проверка форматирования (ruff format)

```bash
uv run ruff format --check .
```

### Автоматическое исправление форматирования (ruff format)

```bash
uv run ruff format .
```

### Проверка типов (pyright)

```bash
uv run pyright
```
