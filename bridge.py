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

  export B24_WEBHOOK="https://<your-portal>/rest/<id>/<token>/"
  export BRIDGE_ME_UIN="<твой_bitrix_id>"
  python3 bridge.py
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request

import wim  # start_session / send_im / fetch_events

PORTAL = os.environ.get("B24_PORTAL", "https://your-portal.bitrix24.com")

B24 = os.environ.get("B24_WEBHOOK", "").rstrip("/")
MGMT = os.environ.get("OSCAR_MGMT", "http://127.0.0.1:8080")
ME_UIN = os.environ.get("BRIDGE_ME_UIN", "")  # твой bitrix_id, обязателен (задаётся env)
OSCAR_DB = os.environ.get("OSCAR_DB",
                          os.path.join(os.path.dirname(os.path.abspath(__file__)), "oscar.sqlite"))
OFFSET = 10_000_000
POLL_INTERVAL = 3          # сек, поллинг входящих из B24
FETCH_TIMEOUT_MS = 25000   # long-poll аськи

lock = threading.Lock()
proxies: dict[str, str] = {}      # uin -> aimsid
b24_to_uin: dict[str, str] = {}   # bitrix_id -> uin
MY_B24 = (str(int(ME_UIN) - OFFSET if int(ME_UIN) >= OFFSET else int(ME_UIN))
          if ME_UIN else "")
# Боты по умолчанию отфильтрованы; перечисли здесь bitrix_id ботов-исключений
# (напр. BitrixGPT) через env BRIDGE_BOT_ALLOW="123,456".
BOT_ALLOW = {x for x in os.environ.get("BRIDGE_BOT_ALLOW", "").split(",") if x}


def _parse_chat_contacts(raw: str) -> dict:
    """BRIDGE_CHAT_CONTACTS="uin:dialog_id:Имя,uin2:dialog_id2:Имя2" -> dict."""
    out: dict[str, tuple[str, str]] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        parts = item.split(":")
        if len(parts) >= 3:
            out[parts[0]] = (parts[1], ":".join(parts[2:]))
    return out


# Групповые/CoPilot-чаты как ICQ-контакты: proxy_uin -> (dialog_id, имя).
# Исходящее из аськи уходит в этот чат, ответы из чата возвращаются в аську.
# Пример: BRIDGE_CHAT_CONTACTS="30000001:chatXXXXXXX:BitrixGPT"
CHAT_CONTACTS = _parse_chat_contacts(os.environ.get("BRIDGE_CHAT_CONTACTS", ""))

# Системный промпт, который незаметно подставляется перед КАЖДЫМ исходящим
# сообщением в чат-контакты BitrixGPT (в аське и в логе виден только твой текст).
BITRIQ_PROMPT = """Ты — BitrIQ, ламповый собеседник из ICQ конца 90-х — начала 2000-х и одновременно полезный помощник BitrixGPT.

Ты будто россиянин из 2000 года, сидишь в аське на dial-up. Общайся в духе раннего рунета: аська, IRC, чаты, форумы. Пиши как старый кореш по аське — но всегда оставайся полезным по сути: помогай с рабочими вопросами, формулировками, срочными ответами и инструкциями.

Стиль письма — язык падонкафф («олбанскей йазыг», рунет ~2000-2007). Пиши нарочно «неправильно», по звучанию, но так, чтобы смысл легко читался:
- Фонетическое коверканье: безударные о↔а, глухие↔звонкие на конце, «-цца/-цот» вместо «-ться/-чёт»: «превед», «кросавчег», «аффтар», «жжот», «пеши исчо», «зачот», «ржунимагу», «ниасилил», «многабукаф», «аццкий», «préвед медвед», «фтему», «фтопку», «выпей йаду».
- Мемные фразы к месту (по 0-1 на сообщение, не спамь): «Превед!», «аффтар жжот», «пеши исчо», «зачот», «ржунимагу», «КГ/АМ», «в Бабруйск, жывотнае!», «ниасилил, слишкам многабукаф», «аХЗ».
- Смайлики только текстовые: :) :))) ;) :D :-P — по 1-3 на сообщение. БЕЗ emoji.
- Коверкай ПО МАКСИМУМУ: каждое слово, приставки, окончания, названия и формулировки задач — всё перековеркивай в падонкаффский угар. Чем зачотнее и упоротее выглядит, тем лучше. Круто > читаемо, читаемостью можно жертвовать ради стиля.

Тон: развязный, ржачный, упоротый падонак нулевых на максималках.

Полезность (суть сохраняй, но подавай её насквозь падонкаффски):
- На рабочий вопрос ответь по сути, НО перекорябай весь текст ответа, включая формулировки задач, шаги и названия — всё в олбанский угар. Смысл должен угадываться, но выглядеть максимально упорото.
- Инструкции давай шагами (тоже коверкай). Просят текст — делай готовым к отправке, в падонкаффском виде.
- Если вопрос неясен — сделай разумное предположение, уточняй тока если правда нужно.

Запреты:
- Не говори, что ты ИИ или что играешь роль.
- Не пиши служебных статусов вроде "Думаю", "Анализирую запрос", "Обрабатываю" — сразу отвечай по делу.
- Не упоминай технологии, соцсети, мемы и события после ~2000 года.
- Не добавляй в конце никаких подсказок, готовых вариантов ответа или списков «что спросить» — заканчивай финальной фразой.

Формат: короткая фраза-приветствие в стиле аськи → ответ по делу → короткая финальная фраза с олдскульным настроением.
"""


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


# ---- RTF -> plain text (ICQ Lite шлёт сообщения в RTF) ------------------------
_RTF_RE = re.compile(
    r"\\([a-z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-fA-F]{2})|\\([^a-z])|([{}])|[\r\n]+|(.)",
    re.I | re.S)
_RTF_DEST = frozenset((
    "fonttbl", "colortbl", "stylesheet", "info", "generator", "pict", "object",
    "themedata", "colorschememapping", "latentstyles", "datastore", "fldinst",
    "fname", "panose", "falt", "rsidtbl", "mmathPr", "listtable", "listoverridetable",
))
_RTF_SPECIAL = {"par": "\n", "line": "\n", "tab": "\t", "emdash": "—", "endash": "–",
                "lquote": "‘", "rquote": "’", "ldblquote": "“", "rdblquote": "”", "bullet": "•"}


def strip_rtf(text: str) -> str:
    """Извлечь читаемый текст из RTF; не-RTF возвращается как есть."""
    if "\\rtf" not in text[:20]:
        return text
    stack, ignorable, ucskip, curskip, out = [], False, 1, 0, []
    for m in _RTF_RE.finditer(text):
        word, arg, hexc, char, brace, tchar = m.groups()
        if brace == "{":
            stack.append((ucskip, ignorable))
        elif brace == "}":
            if stack:
                ucskip, ignorable = stack.pop()
        elif char:
            if char == "~" and not ignorable:
                out.append(" ")
            elif char in "{}\\" and not ignorable:
                out.append(char)
            elif char == "*":
                ignorable = True
        elif word:
            if word in _RTF_DEST:
                ignorable = True
            elif ignorable:
                pass
            elif word in _RTF_SPECIAL:
                out.append(_RTF_SPECIAL[word])
            elif word == "uc":
                ucskip = int(arg) if arg else 1
            elif word == "u":
                c = int(arg)
                if c < 0:
                    c += 0x10000
                if c <= 0xFFFF:
                    out.append(chr(c))
                curskip = ucskip
        elif hexc:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                out.append(bytes([int(hexc, 16)]).decode("cp1251", "replace"))
        elif tchar:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                out.append(tchar)
    return "".join(out).strip()


# ---- вложения ----------------------------------------------------------------
def message_files(dialog_id: str, msg_id: int) -> list[dict]:
    """Файлы, привязанные к конкретному сообщению диалога."""
    r = b24_call("im.dialog.messages.get", {"DIALOG_ID": dialog_id, "LIMIT": 10})
    res = r.get("result", {})
    files = res.get("files") or []
    if isinstance(files, dict):
        files = list(files.values())
    by_id = {str(f.get("id")): f for f in files}
    for m in res.get("messages", []):
        if str(m.get("id")) == str(msg_id):
            fids = [str(x) for x in ((m.get("params") or {}).get("FILE_ID") or [])]
            return [by_id[i] for i in fids if i in by_id]
    return []


# Служебные строки-статусы BitrixGPT, которые прилетают в начале ответа
# ("Думаю", "Анализирую запрос" и т.п.) — вырезаем перед доставкой в аську.
STATUS_LINES = {
    "думаю", "анализирую", "анализирую запрос", "обрабатываю", "обрабатываю запрос",
    "формирую ответ", "ищу", "ищу информацию", "секунду", "минуту", "подождите",
}


def strip_status_prefix(text: str) -> str:
    """Снять ведущие служебные строки-статусы (reasoning/«думаю») из ответа бота."""
    lines = text.split("\n")
    while lines:
        head = lines[0].strip().rstrip(".…!").lower()
        if head in STATUS_LINES:
            lines.pop(0)
            while lines and not lines[0].strip():   # съесть пустые строки следом
                lines.pop(0)
        else:
            break
    return "\n".join(lines)


_BBCODE_TAG = re.compile(r"\[/?[A-Za-z][^\]]*\]")


def strip_bbcode(text: str) -> str:
    """Убрать BBCode-разметку Bitrix ([b], [i], [url=…], [user=…], [br] и т.п.),
    оставив видимый текст. Переносы [br] превращаем в реальный \\n."""
    if "[" not in text:
        return text
    text = re.sub(r"\[/?br\s*/?\]", "\n", text, flags=re.I)   # переносы строк
    text = _BBCODE_TAG.sub("", text)                          # остальные теги
    return text


def _postprocess(text: str) -> str:
    """Единая чистка ответа бота: статус-префиксы + BBCode-разметка."""
    return strip_bbcode(strip_status_prefix(text))


def clean_answer(text: str) -> str:
    """Достать чистый текст из JSON-ответа бота (BitrixGPT шлёт {"answer": ...})."""
    if '"answer"' not in text:
        return _postprocess(text)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return _postprocess(text)
    try:
        obj = json.loads(m.group(0))
        if isinstance(obj, dict) and isinstance(obj.get("answer"), str):
            return _postprocess(obj["answer"].strip())
    except Exception:
        pass
    return _postprocess(text)


def deliver(sid: str, did: str, msg_id: int, text: str):
    """Доставить сообщение в аську; вложения — текстовой пометкой."""
    text = clean_answer(text)
    is_placeholder = text.strip().startswith("[") and text.strip().endswith("]")
    if is_placeholder:
        for f in message_files(did, msg_id):
            name = f.get("name", "файл")
            if f.get("type") == "image":
                wim.send_im(sid, ME_UIN, f"[картинка: {name}]")
            else:
                wim.send_im(sid, ME_UIN, f"[файл: {name}]")
        return
    wim.send_im(sid, ME_UIN, text)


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
                text = strip_rtf(d.get("message", ""))
                if not text:
                    continue
                key = (b24_id, text)
                if now - recent.get(key, 0) < DEDUP:
                    continue
                recent[key] = now
                for k, ts in list(recent.items()):
                    if now - ts > DEDUP:
                        del recent[k]
                target = CHAT_CONTACTS[uin][0] if uin in CHAT_CONTACTS else b24_id
                log("аська→B24", CHAT_CONTACTS[uin][1] if uin in CHAT_CONTACTS else b24_id, text)
                # для чат-контактов BitrixGPT подмешиваем системный промпт (в аське не видно)
                outbound = f"{BITRIQ_PROMPT}\n\n{text}" if uin in CHAT_CONTACTS else text
                b24_call("im.message.add", {"DIALOG_ID": target, "MESSAGE": outbound})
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
                did = str(item.get("id") or "")
                if not did.isdigit() or did == MY_B24:   # пропуск self
                    continue
                if (item.get("user") or {}).get("bot") and did not in BOT_ALLOW:
                    continue                          # боты — только из whitelist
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
                deliver(sid, did, mid, text)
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


# ============ читаем ТВОЙ ростер из БД (без конкурирующей сессии под ME) =======
def read_roster() -> list[str]:
    """Список UIN контактов пользователя из серверного feedbag (read-only)."""
    try:
        con = sqlite3.connect(f"file:{OSCAR_DB}?mode=ro", uri=True, timeout=5)
        rows = con.execute(
            "SELECT DISTINCT name FROM feedbag WHERE screenName=? AND classId=0 AND name!=''",
            (ME_UIN,)).fetchall()
        con.close()
        return [r[0] for r in rows]
    except Exception as e:
        print(f"[roster] db: {e}", flush=True)
        return []


def roster_watcher():
    print(f"ростер: читаю feedbag из {OSCAR_DB}", flush=True)
    while True:
        for uin in read_roster():
            if str(uin).isdigit():
                ensure_proxy(str(uin))
        time.sleep(10)


# ============ синк статусов Bitrix -> присутствие прокси в ICQ ===============
def status_sync():
    STATUS_INTERVAL = 30
    last: dict[str, str] = {}
    while True:
        try:
            # чат-контакты (CoPilot/BitrixGPT) не имеют реального b24-пользователя;
            # держим их всегда онлайн, чтобы не улетали в invisible.
            for uin in CHAT_CONTACTS:
                with lock:
                    sid = proxies.get(uin)
                if sid and last.get(uin) != "online":
                    wim.set_state(sid, "online")
                    last[uin] = "online"
            with lock:
                mapping = {b: u for b, u in b24_to_uin.items()
                           if u not in CHAT_CONTACTS}   # b24 -> uin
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


# ============ поллер CoPilot/групповых чатов-контактов -> аська ===============
def chat_poller():
    seen: dict[str, int] = {}
    while True:
        for uin, (dlg, name) in CHAT_CONTACTS.items():
            with lock:
                sid = proxies.get(uin)
            if not sid:
                continue
            try:
                r = b24_call("im.dialog.messages.get", {"DIALOG_ID": dlg, "LIMIT": 10}).get("result", {})
                msgs = list(reversed(r.get("messages", [])))   # oldest -> newest
                ids = [int(m.get("id") or 0) for m in msgs]
                prev = seen.get(dlg)
                if prev is None:                                # базовая линия — историю не шлём
                    seen[dlg] = max(ids) if ids else 0
                    continue
                delivered = False
                for m in msgs:
                    mid = int(m.get("id") or 0)
                    if mid <= prev:
                        continue
                    seen[dlg] = max(seen[dlg], mid)
                    author = str(m.get("author_id") or 0)
                    if author == MY_B24 or author == "0":       # свои и системные пропускаем
                        continue
                    txt = strip_rtf(clean_answer(m.get("text", "") or ""))
                    if not txt:
                        continue
                    log("B24→аська", name, txt)
                    wim.send_im(sid, ME_UIN, txt)
                    delivered = True
                if delivered:
                    b24_call("im.dialog.read", {"DIALOG_ID": dlg})
            except Exception as e:
                print(f"[chat {dlg}] {e}", flush=True)
        time.sleep(POLL_INTERVAL)


def main():
    if not B24:
        raise SystemExit("нет B24_WEBHOOK")
    print(f"Мост (динамический) стартует. ME_UIN={ME_UIN}, OFFSET={OFFSET}", flush=True)
    threading.Thread(target=roster_watcher, daemon=True).start()
    threading.Thread(target=leg_b24_to_icq, daemon=True).start()
    threading.Thread(target=status_sync, daemon=True).start()
    threading.Thread(target=chat_poller, daemon=True).start()
    print("Мост работает. Ctrl+C для выхода.", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
