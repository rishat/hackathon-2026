#!/usr/bin/env python3
"""Мини-клиент WebAPI (WIM) open-oscar-server: login -> startSession -> sendIM / fetchEvents.

Это набор примитивов, на которых будет стоять мост со стороны аськи.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8081"


def _get(path: str, params: dict) -> dict:
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=70) as r:
        return json.loads(r.read().decode())


def _post(path: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(f"{BASE}{path}", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def start_session(screen_name: str, password: str = "x") -> str:
    """clientLogin + startSession -> aimsid."""
    login = _post("/auth/clientLogin", {"s": screen_name, "pwd": password, "f": "json"})
    token = login["response"]["data"]["token"]["a"]
    resp = _get("/aim/startSession", {
        "a": token, "f": "json", "clientName": "bridge", "clientVersion": "1.0",
        "events": "myInfo,presence,buddylist,im,offlineIM,typing",
        "format": "json",
    })
    data = resp["response"]["data"]
    aimsid = data.get("aimsid") or data.get("aimSID")
    if not aimsid:
        raise SystemExit(f"нет aimsid в ответе startSession: {json.dumps(resp)[:500]}")
    return aimsid


def send_im(aimsid: str, to: str, message: str) -> dict:
    return _get("/im/sendIM", {"aimsid": aimsid, "t": to, "message": message, "f": "json"})


def fetch_events(aimsid: str, seq: int = 0, timeout_ms: int = 3000) -> dict:
    return _get("/aim/fetchEvents", {"aimsid": aimsid, "seqNum": seq, "timeout": timeout_ms, "f": "json"})


def set_state(aimsid: str, state: str) -> dict:
    """state: online | away | invisible | dnd"""
    return _get("/presence/setState", {"aimsid": aimsid, "state": state, "f": "json"})


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "loop"

    if cmd == "loop":
        me, peer = "100001", "200877"
        print(f"startSession {me} ...")
        sid_me = start_session(me)
        print(f"  aimsid={sid_me[:24]}...")
        print(f"startSession {peer} ...")
        sid_peer = start_session(peer)
        print(f"  aimsid={sid_peer[:24]}...")

        print(f"\n[1] {me} -> {peer}: 'привет от me'")
        print("   ", json.dumps(send_im(sid_me, peer, "привет от me"), ensure_ascii=False)[:200])

        print(f"\n[2] fetchEvents у {peer} (ждём входящее):")
        ev = fetch_events(sid_peer, 0, 4000)
        print("   ", json.dumps(ev, ensure_ascii=False)[:800])

        print(f"\n[3] {peer} -> {me}: 'ответ от peer'")
        send_im(sid_peer, me, "ответ от peer")
        print(f"[4] fetchEvents у {me}:")
        ev = fetch_events(sid_me, 0, 4000)
        print("   ", json.dumps(ev, ensure_ascii=False)[:800])
