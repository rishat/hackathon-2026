#!/usr/bin/env python3
"""
TLS-фронт + мост AOL-флоу для WebAPI open-oscar-server.

libpurple (Adium/Pidgin) логинится по «родному» флоу:
    POST https://api.login.icq.net/auth/clientLogin      -> токен
    GET  https://api.icq.net/aim/startOSCARSession?a=..  -> BOS+cookie
    (коннект к BOS по OSCAR :5190)

Но startOSCARSession сервера требует уже созданную веб-сессию (aimsid),
которую libpurple не создаёт. Прокси это компенсирует: увидев startOSCARSession
с токеном и без aimsid, он сам зовёт /aim/startSession, получает aimsid и
подставляет его в запрос. Сервер при этом не меняется.

Запуск (нужен root — порт 443):
  sudo python3 tls_proxy.py
"""
from __future__ import annotations

import http.server
import json
import socketserver
import ssl
import urllib.parse
import urllib.request

LISTEN = ("127.0.0.1", 443)
BACKEND = "http://127.0.0.1:8081"
CERT = "/tmp/icq_cert.pem"
KEY = "/tmp/icq_key.pem"


def backend_get(path_qs: str):
    with urllib.request.urlopen(BACKEND + path_qs, timeout=30) as r:
        return r.status, dict(r.headers), r.read()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        print("proxy:", self.command, self.path.split("?")[0], flush=True)

    def _relay(self, status, headers, body):
        self.send_response(status)
        ct = headers.get("Content-Type", "text/xml")
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _make_aimsid(self, qs: dict) -> str | None:
        """Создаёт веб-сессию через /aim/startSession из токена клиента."""
        a = qs.get("a", [""])[0]
        k = qs.get("k", [""])[0]
        if not a:
            return None
        params = {
            "a": a, "k": k, "f": "json",
            "clientName": "adium", "clientVersion": "1.0",
            "events": "im,presence,buddylist,sentIM,typing,offlineIM",
        }
        try:
            _, _, body = backend_get("/aim/startSession?" + urllib.parse.urlencode(params))
            data = json.loads(body)["response"]["data"]
            return data.get("aimsid") or data.get("aimSID")
        except Exception as e:
            print("  startSession для моста не удался:", e, flush=True)
            return None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        path = parsed.path

        if path == "/aim/startOSCARSession" and "a" in qs and "aimsid" not in qs:
            aimsid = self._make_aimsid(qs)
            if aimsid:
                new_q = parsed.query + "&aimsid=" + urllib.parse.quote(aimsid)
                print(f"  вставил aimsid={aimsid[:16]}... в startOSCARSession", flush=True)
                try:
                    st, hd, body = backend_get(path + "?" + new_q)
                    return self._relay(st, hd, body)
                except urllib.error.HTTPError as e:
                    return self._relay(e.code, dict(e.headers), e.read())

        # обычная проксировка GET
        try:
            st, hd, body = backend_get(self.path)
            self._relay(st, hd, body)
        except urllib.error.HTTPError as e:
            self._relay(e.code, dict(e.headers), e.read())

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body_in = self.rfile.read(length) if length else None
        req = urllib.request.Request(BACKEND + self.path, data=body_in, method="POST")
        ct = self.headers.get("Content-Type")
        if ct:
            req.add_header("Content-Type", ct)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                self._relay(r.status, dict(r.headers), r.read())
        except urllib.error.HTTPError as e:
            self._relay(e.code, dict(e.headers), e.read())


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT, KEY)
    for ciphers in ("DEFAULT:@SECLEVEL=0", "ALL", "DEFAULT"):
        try:
            ctx.set_ciphers(ciphers); break
        except ssl.SSLError:
            continue

    httpd = ThreadingHTTPServer(LISTEN, Handler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    print(f"TLS-прокси (AOL-мост) слушает {LISTEN} -> {BACKEND}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
