#!/usr/bin/env python3
"""
МОСТ аська <-> Bitrix24 (нативные личные сообщения, 1-на-1, только вебхук).

Динамический режим:
  - Ты сидишь в аське под ME_UIN.
  - Мост читает ТВОЙ серверный список контактов (роутер) и для каждого контакта
    держит WIM-сессию прокси-аккаунта. Добавил контакт через поиск -> мост сам
    поднимает сессию (без перезапуска).

Маппинг UIN <-> Bitrix ID (единый для identity и offset-аккаунтов директории):
    b24 = uin - 10000000, если uin >= 10000000; иначе b24 = uin.

Направления:
  аська -> B24:  пишешь контакту -> прокси-сессия ловит в fetchEvents
                 -> im.message.add(DIALOG_ID=b24) => в Bitrix сообщение ОТ ТЕБЯ.
  B24 -> аська:  поллинг im.recent.get -> входящее от коллеги
                 -> sendIM(прокси -> ME_UIN) => в аське от контакта; im.dialog.read.

  export B24_WEBHOOK="https://.../rest/<id>/<token>/"
  export BRIDGE_ME_UIN="1329655"
  python3 bridge.py
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request

import wim  # start_session / send_im / fetch_events

B24 = os.environ.get("B24_WEBHOOK", "").rstrip("/")
MGMT = os.environ.get("OSCAR_MGMT", "http://127.0.0.1:8080")
ME_UIN = os.environ.get("BRIDGE_ME_UIN", "1329655")
OFFSET = 10_000_000
POLL_INTERVAL = 3          # сек, поллинг входящих из B24
FETCH_TIMEOUT_MS = 25000   # long-poll аськи

lock = threading.Lock()
proxies: dict[str, str] = {}      # uin -> aimsid
b24_to_uin: dict[str, str] = {}   # bitrix_id -> uin
MY_B24 = str(int(ME_UIN) - OFFSET if int(ME_UIN) >= OFFSET else int(ME_UIN))


def uin_to_b24(uin: str) -> str:
    n = int(uin)
    return str(n - OFFSET if n >= OFFSET else n)


def clear_sessions(uin: str):
    """Снять висячие OSCAR-сессии аккаунта (чтобы не упереться в лимит)."""
    try:
        urllib.request.urlopen(
            urllib.request.Request(f"{MGMT}/session/{uin}", method="DELETE"), timeout=10)
    except Exception:
        pass


def fresh_session(uin: str) -> str:
    """Поднять чистую WIM-сессию: для прокси предварительно чистим старые."""
    if uin != ME_UIN:
        clear_sessions(uin)
    return wim.start_session(uin)


def b24_call(method: str, params: dict) -> dict:
    data = urllib.parse.urlencode(params, doseq=True).encode()
    req = urllib.request.Request(f"{B24}/{method}", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode())
        if isinstance(body, dict) and body.get("error"):
            print(f"[b24] {method}: {body.get('error_description')}", flush=True)
        return body
    except Exception as e:
        print(f"[b24] {method} err: {e}", flush=True)
        return {}


def log(direction: str, who: str, text: str):
    print(f"{time.strftime('%H:%M:%S')} {direction} {who}: {text[:120]}", flush=True)


# ============ аська -> B24 : по одной fetchEvents-петле на прокси ==============
def leg_icq_to_b24(uin: str, aimsid: str):
    b24_id = uin_to_b24(uin)
    seq = 0
    recent: dict[tuple[str, str], float] = {}
    DEDUP = 5.0
    while True:
        try:
            resp = wim.fetch_events(aimsid, seq, FETCH_TIMEOUT_MS)
            events = resp.get("response", {}).get("data", {}).get("events", [])
            now = time.time()
            for ev in events:
                seq = max(seq, ev.get("seqNum", seq))
                if ev.get("type") != "im":
                    continue
                d = ev.get("eventData", {})
                if (d.get("source") or {}).get("aimId") != ME_UIN:
                    continue
                text = d.get("message", "")
                key = (b24_id, text)
                if now - recent.get(key, 0) < DEDUP:
                    continue
                recent[key] = now
                for k, ts in list(recent.items()):
                    if now - ts > DEDUP:
                        del recent[k]
                log("аська→B24", b24_id, text)
                b24_call("im.message.add", {"DIALOG_ID": b24_id, "MESSAGE": text})
        except Exception as e:
            if "401" in str(e):   # сессия протухла -> релогин
                try:
                    aimsid = fresh_session(uin)
                    with lock:
                        proxies[uin] = aimsid
                    seq = 0
                    print(f"[icq→b24 {uin}] релогин ok", flush=True)
                    continue
                except Exception as e2:
                    print(f"[icq→b24 {uin}] релогин не удался: {e2}", flush=True)
            else:
                print(f"[icq→b24 {uin}] {e}; повтор 3с", flush=True)
            time.sleep(3)


# ============ B24 -> аська : один поллер im.recent.get ========================
def leg_b24_to_icq():
    seen: dict[str, int] = {}
    while True:
        try:
            items = b24_call("im.recent.get", {}).get("result", [])
            for item in items:
                if item.get("type") != "user":       # только личные 1-1
                    continue
                if (item.get("user") or {}).get("bot"):  # пропускаем ботов/уведомления
                    continue
                did = str(item.get("id") or "")
                if not did.isdigit() or did == MY_B24:   # пропуск self
                    continue
                msg = item.get("message") or {}
                mid = int(msg.get("id") or 0)
                if mid == 0:
                    continue
                prev = seen.get(did)
                seen[did] = mid
                unread = int(item.get("counter") or 0)
                # новое: либо id вырос, либо на старте есть непрочитанные
                is_new = (mid > prev) if prev is not None else (unread > 0)
                if not is_new:
                    continue
                if str(msg.get("author_id") or 0) != did:   # только ОТ собеседника
                    continue
                text = msg.get("text", "")
                # найдём/создадим прокси-контакт для отправителя
                with lock:
                    uin = b24_to_uin.get(did)
                if not uin:
                    uin = str(int(did) + OFFSET)     # аккаунт директории
                    ensure_proxy(uin)
                with lock:
                    sid = proxies.get(uin)
                if not sid:
                    continue
                log("B24→аська", (item.get("user") or {}).get("name") or did, text)
                wim.send_im(sid, ME_UIN, text)
                b24_call("im.dialog.read", {"DIALOG_ID": did})
        except Exception as e:
            print(f"[b24→icq] {e}", flush=True)
        time.sleep(POLL_INTERVAL)


def ensure_proxy(uin: str):
    if uin == ME_UIN:
        return
    with lock:
        if uin in proxies:
            return
    try:
        sid = fresh_session(uin)
    except Exception as e:
        print(f"[roster] сессия {uin} не поднялась: {e}", flush=True)
        return
    b24_id = uin_to_b24(uin)
    with lock:
        proxies[uin] = sid
        b24_to_uin[b24_id] = uin
    print(f"  контакт uin={uin} (b24={b24_id}) -> сессия онлайн", flush=True)
    threading.Thread(target=leg_icq_to_b24, args=(uin, sid), daemon=True).start()


# ============ читаем ТВОЙ ростер и поднимаем сессии по мере надобности ========
def roster_watcher():
    me_sid = wim.start_session(ME_UIN)
    print(f"ростер-сессия ME={ME_UIN} поднята", flush=True)
    seq = 0
    while True:
        try:
            resp = wim.fetch_events(me_sid, seq, FETCH_TIMEOUT_MS)
            data = resp.get("response", {}).get("data", {})
            seq = data.get("lastSeqNum", seq)
            for ev in data.get("events", []):
                if ev.get("type") != "buddylist":
                    continue
                for grp in ev.get("eventData", {}).get("groups", []):
                    for b in grp.get("buddies", []):
                        uin = str(b.get("aimId") or "")
                        if uin.isdigit():
                            ensure_proxy(uin)
        except Exception as e:
            if "401" in str(e):   # ростер-сессия протухла -> релогин
                try:
                    me_sid = wim.start_session(ME_UIN)
                    seq = 0
                    print("[roster] релогин ok", flush=True)
                    continue
                except Exception as e2:
                    print(f"[roster] релогин не удался: {e2}", flush=True)
            else:
                print(f"[roster] {e}; повтор 3с", flush=True)
            time.sleep(3)


# ============ синк статусов Bitrix -> присутствие прокси в ICQ ===============
def status_sync():
    STATUS_INTERVAL = 30
    last: dict[str, str] = {}
    while True:
        try:
            with lock:
                mapping = dict(b24_to_uin)   # b24 -> uin
            if mapping:
                ids = list(mapping.keys())
                params = {f"ID[{i}]": bid for i, bid in enumerate(ids)}
                res = b24_call("im.user.list.get", params).get("result", {})
                for b24_id, uin in mapping.items():
                    info = res.get(str(b24_id)) or res.get(b24_id) or {}
                    status = info.get("status")
                    idle = info.get("idle")
                    if status == "online" and not idle:
                        state = "online"
                    elif status in ("online", "away", "dnd") and idle:
                        state = "away"
                    elif status in ("away", "dnd"):
                        state = "away"
                    else:                       # offline / нет данных
                        state = "invisible"
                    with lock:
                        sid = proxies.get(uin)
                    if sid and last.get(uin) != state:
                        wim.set_state(sid, state)
                        last[uin] = state
        except Exception as e:
            print(f"[status] {e}", flush=True)
        time.sleep(STATUS_INTERVAL)


def main():
    if not B24:
        raise SystemExit("нет B24_WEBHOOK")
    print(f"Мост (динамический) стартует. ME_UIN={ME_UIN}, OFFSET={OFFSET}", flush=True)
    threading.Thread(target=roster_watcher, daemon=True).start()
    threading.Thread(target=leg_b24_to_icq, daemon=True).start()
    threading.Thread(target=status_sync, daemon=True).start()
    print("Мост работает. Ctrl+C для выхода.", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
