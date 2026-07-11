# seek_you — мост «аська» (ICQ) ⇄ Bitrix24

Превращает классический ICQ-клиент в нативный клиент твоего личного мессенджера Bitrix24:
коллеги из Bitrix — это контакты в аське, переписка 1-на-1 в обе стороны, «от меня / мне»
(без бота). Работает **только через входящий вебхук** Bitrix (приложение не нужно).

## Архитектура

```
ICQ-клиент ──OSCAR:5190──► open-oscar-server (пропатчен) ──WIM HTTP──► bridge.py ──REST/вебхук──► Bitrix24
```

- **open-oscar-server** — self-hosted OSCAR-сервер (форк mk6i/open-oscar-server) с правками (см. ниже).
- **bridge.py** — мост: держит WIM-сессии прокси-аккаунтов (по одному на контакт), релеит сообщения,
  синкает присутствие и читает твой ростер динамически.
- Каждый Bitrix-пользователь ⇄ ICQ UIN по формуле `uin = 10000000 + bitrix_id` (мелкие ID невалидны как UIN).

## Компоненты (Python, без зависимостей)

| Файл | Назначение |
|---|---|
| `wim.py` | Клиент WebAPI (WIM) сервера: `clientLogin/startSession/sendIM/fetchEvents/setState` |
| `b24_send.py` | Утилита/поллер Bitrix REST: `whoami/users/recent/send/read/poll` |
| `bridge.py` | Сам мост (динамический ростер, обе стороны, дедуп, mark-read, статусы, релогин) |
| `sync_directory.py` | Разовая выгрузка всех сотрудников в ICQ-директорию (имя/фамилия/город/пол) |
| `tls_proxy.py` | TLS-фронт для входа libpurple-клиентов (Adium/Pidgin) — опционально |

## Запуск

```bash
# 1. сервер (WebAPI обязателен)
go build -o /tmp/oscar_server ./cmd/server
ENABLE_WEBAPI=1 /tmp/oscar_server -config config/settings.env

# 2. вебхук Bitrix (scope: im, user) и разовая выгрузка директории
export B24_WEBHOOK="https://<portal>/rest/<id>/<token>/"
python3 sync_directory.py

# 3. мост
export BRIDGE_ME_UIN="<твой_bitrix_id>"
python3 bridge.py
```

ICQ-клиент подключить к `OSCAR_ADVERTISED_LISTENERS_PLAIN` (по умолчанию `:5190`),
логин — свой UIN (при `DISABLE_AUTH=true` создастся автоматически).

## Правки сервера (относительно апстрима)

- `wire/snacs.go` — кодировка кириллицы: входящее ICBM декодится из **CP1251**, исходящее
  кодируется в CP1251 (классические клиенты не понимают Unicode-charset); + хелперы для ICQ-строк.
- `foodgroup/icq.go` — поиск по директории: декод запроса из CP1251, кодирование имён в CP1251,
  отключён фильтр «только онлайн» (директория должна искаться всегда).
- `server/webapi/handlers/oscar_bridge.go` — `startOSCARSession` умеет отдавать BOS+cookie для
  сессии, созданной через `startSession` (нативный clientLogin-флоу libpurple).

## Известные ограничения

- Присутствие (онлайн/офлайн «ромашка») у нативного ICQ-клиента может не отображаться —
  прокси презентуются как AIM; ICQ-presence в доработке.
- Один вебхук = один пользователь (гейт персональный).
