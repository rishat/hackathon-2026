#!/usr/bin/env python3
"""
Разовая выгрузка сотрудников Bitrix -> ICQ-директория open-oscar-server.

Для каждого сотрудника:
  POST /user                 — создать ICQ-аккаунт (UIN = Bitrix ID)
  PUT  /user/{uin}/icq       — имя, фамилия, город, пол, ник, auth_required=false

После этого сотрудники ищутся в ICQ через Find/Add User (по имени/фамилии).

  export B24_WEBHOOK="https://.../rest/<id>/<token>/"
  python3 sync_directory.py [--limit N] [--dry]
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request

B24 = os.environ.get("B24_WEBHOOK", "").rstrip("/")
MGMT = "http://127.0.0.1:8080"
GENDER = {"F": 1, "M": 2}
# ICQ UIN должен быть 10000..2147483646. Bitrix ID бывают мелкие (4,5,7),
# поэтому детерминированный сдвиг: UIN = UIN_OFFSET + bitrix_id (обратимо).
UIN_OFFSET = 10_000_000
ICQ_PASSWORD = "icq1234"  # 6-8 символов — требование сервера


def uin_of(bitrix_id) -> str:
    return str(UIN_OFFSET + int(bitrix_id))


def b24(method: str, params: dict) -> dict:
    data = urllib.parse.urlencode(params, doseq=True).encode()
    r = urllib.request.urlopen(urllib.request.Request(f"{B24}/{method}", data=data), timeout=30)
    return json.loads(r.read())


def mgmt(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(MGMT + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def fetch_all_users() -> list[dict]:
    users, start = [], 0
    while True:
        resp = b24("user.get", {"ACTIVE": "true", "USER_TYPE": "employee", "start": start})
        batch = resp.get("result", [])
        users.extend(batch)
        nxt = resp.get("next")
        if nxt is None:
            break
        start = nxt
    return users


def sync_user(u: dict, dry: bool) -> str:
    uin = uin_of(u["ID"])
    first = (u.get("NAME") or "").strip()
    last = (u.get("LAST_NAME") or "").strip()
    city = (u.get("PERSONAL_CITY") or "").strip()
    gender = GENDER.get(u.get("PERSONAL_GENDER") or "", 0)
    nick = (first or last or uin)[:20]
    if not (first or last):
        return f"{uin}: пропуск (нет имени)"
    if dry:
        return f"{uin}: {first} {last} / {city} / g={gender}  [dry]"

    # 1) создать аккаунт (идемпотентно: 409 если уже есть)
    st, _ = mgmt("POST", "/user", {"screen_name": uin, "password": ICQ_PASSWORD})
    created = "создан" if st in (200, 201) else ("уже был" if st == 409 else f"POST={st}")

    # 2) профиль ICQ
    st2, body2 = mgmt("PUT", f"/user/{uin}/icq", {
        "basic_info": {"nickname": nick, "first_name": first, "last_name": last, "city": city},
        "more_info": {"gender": gender},
        "permissions": {"auth_required": False},
    })
    ok = "ok" if st2 == 200 else f"PUT={st2} {body2[:80]}"
    return f"{uin}: {first} {last} [{created}, {ok}]"


def main():
    if not B24:
        sys.exit("нет B24_WEBHOOK")
    dry = "--dry" in sys.argv
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])

    users = fetch_all_users()
    print(f"Сотрудников в Bitrix: {len(users)}" + (f" (беру {limit})" if limit else ""))
    if limit:
        users = users[:limit]

    done = 0
    for u in users:
        line = sync_user(u, dry)
        done += 1
        print(f"[{done}/{len(users)}] {line}", flush=True)
    print(f"Готово: {done}")


if __name__ == "__main__":
    main()
