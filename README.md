# Telemost Backend

Бэкенд сервиса видеоконференций Telemost: REST API для временных комнат и сигнальный WebSocket-слой для прямого WebRTC (P2P). Полное ТЗ — в соседнем репозитории `telemost` (`telemost-tz.md`).

## Ограничения v1

- Не более 2 участников в комнате (лимит задаётся параметром `max_participants` комнаты и проверяется на сервере).
- Длительность встречи не ограничена.
- Запись встречи — только аудио (клиентская запись ещё не реализована; бэкенд принимает готовый файл в S3-совместимое хранилище).
- Хранение записей — 7 дней (автоматическое удаление записей старше 7 дней ещё не реализовано).

## Стек

- Python 3.12, FastAPI, Uvicorn
- PostgreSQL (SQLAlchemy 2 async + asyncpg), таблицы создаются на старте приложения
- JSON-протокол сигналинга поверх WebSocket, REST API

## Структура

```
app/
  __init__.py          фабрика FastAPI-приложения (create_app)
  config.py            настройки из переменных окружения / .env
  db.py                движок SQLAlchemy, init_db, close_db, get_session
  auth.py              OAuth-вход через Яндекс, сессии, история звонков
  models.py            User, AuthSession, Room, Participant, ChatMessage, Recording
  recordings.py        REST записей встреч и presigned URL (S3)
  schemas.py           Pydantic-схемы REST
  security.py          хеширование и проверка пароля комнаты (PBKDF2-SHA256)
  storage.py           клиент S3-совместимого хранилища (boto3)
  turn.py              ICE-серверы и временные учётки coturn (HMAC-SHA1)
  signaling/
    manager.py         ConnectionManager: подключения по комнатам, лимит участников
    router.py          REST комнат и WebSocket-сигналинг
docker-compose.yml     PostgreSQL для локальной разработки
Dockerfile             образ бэкенда
requirements.txt       зависимости Python
.env.example           пример окружения
```

## Запуск

1. Поднять PostgreSQL:

```bash
docker compose up -d postgres
```

2. Создать окружение и установить зависимости:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Скопировать `.env.example` в `.env` при необходимости изменить настройки (по умолчанию значения совпадают с `docker-compose.yml`).

4. Запустить сервер:

```bash
uvicorn app:app --reload --host 0.0.0.0 --port 8000
```

Проверка: `GET http://localhost:8000/health` → `{"status": "ok"}`. Swagger UI: `http://localhost:8000/docs`.

Запуск в Docker:

```bash
docker build -t telemost-backend .
docker run --network host --env-file .env telemost-backend
```

## Окружение

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://telemost:telemost@localhost:5432/telemost` | подключение к PostgreSQL |
| `CORS_ORIGINS` | `http://localhost:5173` | разрешённые origins через запятую |
| `STUN_URLS` | `stun:stun.l.google.com:19302` | STUN-серверы через запятую для ICE |
| `TURN_URLS` | `turn:45.92.140.108:3478,turns:45.92.140.108:5349` | TURN-серверы через запятую для ICE |
| `TURN_SECRET` | пусто | `static-auth-secret` coturn; пока не задан, `GET /api/ice-servers` возвращает только STUN-серверы |
| `TURN_TTL_SECONDS` | `3600` | время жизни временной TURN-учётки |
| `YANDEX_CLIENT_ID` | пусто | client id приложения в Yandex OAuth; пока не задан, вход через Яндекс недоступен (`503`) |
| `YANDEX_CLIENT_SECRET` | пусто | client secret приложения в Yandex OAuth |
| `YANDEX_REDIRECT_URI` | `https://botvgtuguide.ru/api/auth/yandex/callback` | redirect URI, зарегистрированный в Yandex OAuth (для локальной отладки — `http://localhost:8000/api/auth/yandex/callback`) |
| `FRONTEND_URL` | `https://botvgtuguide.ru` | куда перенаправлять после успешного входа |
| `SESSION_TTL_DAYS` | `30` | время жизни сессии в днях |
| `S3_ENDPOINT` | пусто | адрес S3-совместимого хранилища, например облачный S3 MWS |
| `S3_REGION` | пусто | регион бакета для подписи запросов |
| `S3_BUCKET` | пусто | бакет для записей встреч |
| `S3_ACCESS_KEY` | пусто | access key хранилища |
| `S3_SECRET_KEY` | пусто | secret key хранилища |
| `S3_ADDRESSING_STYLE` | `path` | стиль адресации бакета (`path` или `virtual`) |
| `S3_VERIFY_TLS` | `true` | проверка TLS-сертификата хранилища |
| `S3_PRESIGN_PUT_TTL_SECONDS` | `900` | время жизни presigned URL на загрузку записи (15 минут) |
| `S3_PRESIGN_GET_TTL_SECONDS` | `300` | время жизни presigned URL на скачивание записи (5 минут) |
| `RECORDINGS_RETENTION_DAYS` | `7` | срок хранения записей (автоудаление пока не реализовано) |

## REST API

Аутентификация — сессионная cookie `telemost_session` (HttpOnly, SameSite=Lax), выдаётся после входа через Яндекс OAuth.

- `GET /api/auth/yandex/login` — начать вход: редирект на страницу согласия Яндекса.
- `GET /api/auth/yandex/callback` — обратный вызов OAuth. Проверяет `state`, создаёт сессию, ставит cookie и перенаправляет в личный кабинет фронтенда (`FRONTEND_URL/account`). `400` — некорректный `code`/`state`, `503` — OAuth не настроен.
- `GET /api/auth/me` — текущий пользователь: `{"id", "display_name", "email", "avatar_url"}`. Без действующей сессии — `401`.
- `POST /api/auth/logout` — завершить сессию и очистить cookie, `204`.
- `GET /api/account/calls` — история звонков пользователя: `{"calls": [{"room_id", "created_at", "has_password", "status", "duration_seconds", "participants": [{"display_name", "joined_at", "left_at"}]}]}` (комнаты, созданные или посещённые пользователем). Требует сессию: анонимный запрос получает `401`.
- `POST /api/rooms` — создать временную комнату. Можно анонимно; если есть действующая сессия, владелец комнаты сохраняется.
  Тело: `{"password": "строка или null", "max_participants": 2}` (оба поля опциональны; `max_participants` от 1 до 50, по умолчанию 2).
  Ответ `201`: `{"id": "<длинный случайный id>", "has_password": false, "max_participants": 2, "created_at": "..."}`.
- `GET /api/rooms/{room_id}` — информация о комнате. `404` — «Комната не найдена».
- `POST /api/rooms/{room_id}/password-check` — проверить пароль.
  Тело: `{"password": "..."}`. Ответ: `{"valid": true|false}`. `404` — «Комната не найдена».
- `GET /api/ice-servers` — ICE-серверы для `RTCPeerConnection`.
  Ответ: `{"ice_servers": [{"urls": ["stun:..."], "username": null, "credential": null}, {"urls": ["turn:...", "turns:..."], "username": "<expiry>:<id>", "credential": "<base64(HMAC-SHA1(secret, username))>"}]}`.
  Учётки временные (`TURN_TTL_SECONDS`), считаются из `TURN_SECRET` по схеме coturn `use-auth-secret`; сам секрет в ответ не попадает. Если `TURN_SECRET` пуст, возвращаются только STUN-серверы.

Записи встреч (все маршруты требуют сессию; `401` без неё, `403` для чужих записей и комнат, `404` для несуществующих):

- `POST /api/recordings` — создать запись. Тело: `{"room_id": "...", "content_type": "audio/webm"}`. Создавать запись может только организатор комнаты (`403` иначе).
  Ответ `201`: `{"id", "room_id", "status": "pending", "content_type", "size_bytes", "created_at", "uploaded_at", "upload_url": "<presigned PUT>", "upload_expires_in_seconds": 900}`. Секреты S3 в тело ответа не попадают.
- `POST /api/recordings/{recording_id}/complete` — подтвердить загрузку (без тела).
  Ответ `200`: `{"id", "status": "uploaded", "size_bytes": ..., "uploaded_at": "..."}`; размер берётся из объекта в хранилище, `409` — объект ещё не загружен.
- `GET /api/recordings?room_id=...` — список записей пользователя (фильтр по комнате опционален): `{"recordings": [{"id", "room_id", "status", "content_type", "size_bytes", "created_at", "uploaded_at"}]}`.
- `GET /api/recordings/{recording_id}/download` — presigned URL на скачивание: `{"url": "<presigned GET>", "expires_in_seconds": 300}`; `409` — запись ещё не загружена.
- `DELETE /api/recordings/{recording_id}` — удалить запись (объект в S3 и строку в БД), `204`.

Ошибки возвращаются в стандартном формате FastAPI: `{"detail": "текст на русском"}`.

## Протокол сигналинга (WebSocket)

Подключение: `ws://<host>:8000/ws/rooms/{room_id}`. Транспорт — текстовые JSON-сообщения с обязательным полем `type`.

Первым сообщением клиент отправляет `join`; до него сервер другие сообщения не принимает и при нарушении присылает `error` и закрывает соединение.

### Клиент → сервер

| `type` | Поля | Описание |
|---|---|---|
| `join` | `password?`, `display_name?` | Вход в комнату. Проверяются существование комнаты, пароль (если задан) и лимит `max_participants`. |
| `offer` | `to` (participant_id получателя), `sdp` | SDP offer, ретранслируется указанному участнику. |
| `answer` | `to`, `sdp` | SDP answer, ретранслируется указанному участнику. |
| `ice-candidate` | `to`, `candidate` | ICE-кандидат, ретранслируется указанному участнику. |
| `leave` | — | Выход из комнаты (соединение также закрывается при разрыве WebSocket). |
| `chat-message` | `text` | Зарезервировано под будущий чат (ТЗ 4.2). Принимается, но не реализовано: сервер отвечает `error` с кодом `chat_not_implemented` и продолжает соединение. |

Поля внутри `offer`/`answer`/`ice-candidate` (кроме `to`) сервер передаёт получателю как есть и добавляет поле `from` с `participant_id` отправителя. Протокол не ограничен парой участников: ретрансляция идёт по явному `to`, число подключений в комнате ограничено только `max_participants`.

### Сервер → клиент

| `type` | Поля | Описание |
|---|---|---|
| `joined` | `room_id`, `participant_id`, `participants` | Ответ на `join`: назначенный id и список уже находящихся в комнате участников (`[{participant_id, display_name}]`). |
| `participant-joined` | `participant: {participant_id, display_name}` | Уведомление остальным о новом участнике. |
| `participant-left` | `participant_id` | Уведомление остальным о выходе участника. |
| `offer` / `answer` / `ice-candidate` | поля отправителя + `from` | Ретрансляция сигнального сообщения. |
| `error` | `code`, `message` | Ошибка. При фатальных ошибках после неё соединение закрывается. |

Коды ошибок и коды закрытия WebSocket:

| `code` | Закрытие | Причина |
|---|---|---|
| `room_not_found` | 4404 | Комната не найдена |
| `join_required` | 4400 | Первое сообщение не `join` |
| `invalid_message` | 4400 | Некорректный JSON / не объект |
| `invalid_password` | 4403 | Неверный пароль комнаты |
| `room_full` | 4402 | Достигнут лимит участников |
| `participant_not_found` | — | Получатель `to` не найден или это сам отправитель |
| `unknown_type` | — | Неизвестный тип сообщения |
| `chat_not_implemented` | — | Тип `chat-message` зарезервирован, чат в v1 не поддерживается |

`invalid_message` для последующих сообщений (после входа) приходит без закрытия соединения.

### Пример обмена

```json
{"type": "join", "display_name": "Анна", "password": "секрет"}
{"type": "joined", "room_id": "...", "participant_id": "A", "participants": []}
```

Второй участник:

```json
{"type": "join", "display_name": "Иван", "password": "секрет"}
{"type": "joined", "room_id": "...", "participant_id": "B", "participants": [{"participant_id": "A", "display_name": "Анна"}]}
```

Первый получает `{"type": "participant-joined", "participant": {"participant_id": "B", "display_name": "Иван"}}`, после чего обмен SDP/ICE идёт с указанием `to`.

## Что ещё не реализовано в этом срезе

Личный кабинет (интерфейс), расшифровка Whisper на MWS и конспект, rate limiting, автоматическое удаление записей через 7 дней, CI/CD, описание OpenAPI (генерируется FastAPI автоматически на `/openapi.json`).
