#!/usr/bin/env python3
"""
МВП: отправка/чтение личных сообщений Bitrix24 через ВХОДЯЩИЙ вебхук.

Сообщения уходят от имени владельца вебхука (im.message.add -> $USER->GetId()),
т.е. выглядят в Bitrix как обычная личная переписка "от меня".

Настройка:
  1. В портале: Разработчикам -> Другое -> Входящий вебхук.
     Права (scope): im, user. Скопируй URL вида:
       https://<your-portal>/rest/123/xxxxxxxxxxxxxxxx/
  2. export B24_WEBHOOK="https://<your-portal>/rest/123/xxxxxxxxxxxxxxxx/"

Примеры:
  python3 b24_send.py whoami                 # кто владелец вебхука
  python3 b24_send.py users                  # список сотрудников (id + имя)
  python3 b24_send.py recent                 # недавние диалоги (кто писал)
  python3 b24_send.py send 42 "привет!"      # написать пользователю с ID 42
  python3 b24_send.py read 42                 # прочитать последние сообщения диалога с 42
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

WEBHOOK = os.environ.get("B24_WEBHOOK", "").rstrip("/")


def call(method: str, params: dict | None = None) -> dict:
    """Вызов REST-метода Bitrix24 через входящий вебхук."""
    if not WEBHOOK:
        sys.exit("Не задан B24_WEBHOOK. См. шапку файла.")
    url = f"{WEBHOOK}/{method}"
    data = urllib.parse.urlencode(params or {}, doseq=True).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        sys.exit(f"HTTP {e.code} при вызове {method}:\n{detail}")

    if isinstance(body, dict) and body.get("error"):
        sys.exit(f"Ошибка {method}: {body.get('error')} — {body.get('error_description')}")
    return body


def cmd_whoami():
    r = call("profile")["result"]
    print(f"Владелец вебхука: ID={r.get('ID')}  {r.get('NAME')} {r.get('LAST_NAME')}  ({r.get('EMAIL')})")


def cmd_users():
    """Список сотрудников: ID + имя. user.get с постраничной выборкой."""
    start = 0
    while True:
        body = call("user.get", {"ACTIVE": "true", "start": start})
        for u in body.get("result", []):
            name = f"{u.get('NAME','')} {u.get('LAST_NAME','')}".strip() or u.get("EMAIL", "")
            print(f"{u['ID']:>6}  {name}")
        nxt = body.get("next")
        if nxt is None:
            break
        start = nxt


def cmd_recent():
    """Недавние диалоги — видно, кто и что написал (для проверки входящих)."""
    body = call("im.recent.get")
    for item in body.get("result", []):
        title = item.get("title") or item.get("chat", {}).get("name") or "?"
        dialog_id = item.get("id") or item.get("dialog_id")
        counter = item.get("counter", 0)
        msg = (item.get("message") or {}).get("text", "")
        print(f"dialog={dialog_id!s:>10}  unread={counter:<3}  {title}: {msg[:60]}")


def cmd_send(dialog_id: str, text: str):
    r = call("im.message.add", {"DIALOG_ID": dialog_id, "MESSAGE": text})
    print(f"Отправлено. ID сообщения: {r.get('result')}")


def cmd_read(dialog_id: str):
    body = call("im.dialog.messages.get", {"DIALOG_ID": dialog_id, "LIMIT": 10})
    res = body.get("result", {})
    users = {u["id"]: u.get("name", "?") for u in res.get("users", [])}
    for m in reversed(res.get("messages", [])):
        who = users.get(m.get("author_id"), m.get("author_id"))
        print(f"[{m.get('id')}] {who}: {m.get('text','')}")


def cmd_poll(dialog_filter, interval=5):
    """Живой поллер входящих: крутит im.recent.get и печатает новые сообщения.

    Без аргументов — все диалоги, только входящие (не мои).
    С аргументами (ID диалогов) — только эти диалоги, все сообщения (и мои, и чужие).
    Это прототип приёмного контура моста (потом вместо print -> WIM sendIM в аську).
    """
    me = int(call("profile")["result"]["ID"])
    watch = set(dialog_filter) if dialog_filter else None
    seen: dict[str, int] = {}
    hdr = f"Слежу за: {', '.join(dialog_filter)}" if watch else "Слежу за всеми диалогами (только входящие)"
    print(f"Поллер запущен, интервал {interval}с. {hdr}. Ctrl+C для выхода.", flush=True)
    while True:
        try:
            items = call("im.recent.get").get("result", [])
        except SystemExit as e:
            print(f"(ошибка запроса, повтор через {interval}с): {e}", flush=True)
            time.sleep(interval)
            continue

        fresh = []
        for item in items:
            did = str(item.get("id") or item.get("dialog_id") or "")
            if not did or (watch and did not in watch):
                continue
            msg = item.get("message") or {}
            mid = int(msg.get("id") or 0)
            if mid == 0:
                continue
            prev = seen.get(did)
            seen[did] = mid
            if prev is None or mid <= prev:
                continue  # базовая линия / ничего нового
            author = int(msg.get("author_id") or 0)
            if not watch and author == me:
                continue  # в режиме "все" свои не показываем
            fresh.append((mid, did, item, msg, author))

        for _mid, did, item, msg, author in sorted(fresh):
            title = (item.get("title") or (item.get("chat") or {}).get("name")
                     or (item.get("user") or {}).get("name") or did)
            arrow = "→" if author == me else "←"
            print(f"{arrow} [{did}] {title}: {msg.get('text', '')[:300]}", flush=True)

        time.sleep(interval)


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    cmd, rest = args[0], args[1:]
    if cmd == "whoami":
        cmd_whoami()
    elif cmd == "users":
        cmd_users()
    elif cmd == "recent":
        cmd_recent()
    elif cmd == "send" and len(rest) >= 2:
        cmd_send(rest[0], " ".join(rest[1:]))
    elif cmd == "read" and rest:
        cmd_read(rest[0])
    elif cmd == "poll":
        cmd_poll(rest, interval=5)
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
