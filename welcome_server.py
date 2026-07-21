#!/usr/bin/env python3
"""Мини HTTP-сервер welcome-страницы для перехваченного web.icq.com.

Слушает :80, на ЛЮБОЙ путь отдаёт welcome.html. Заворот делается через
/etc/hosts (web.icq.com -> 127.0.0.1). Запуск: sudo python3 welcome_server.py
"""
import http.server
import os
import socketserver

PORT = int(os.environ.get("PORT", "80"))
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "welcome.html")


class Handler(http.server.BaseHTTPRequestHandler):
    def _serve(self):
        with open(PAGE, "rb") as f:
            body = f.read()
        print(f"{self.command} {self.headers.get('Host', '')}{self.path}", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    do_GET = _serve
    do_POST = _serve

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("0.0.0.0", PORT), Handler) as httpd:
        print(f"welcome server on :{PORT} -> {PAGE}", flush=True)
        httpd.serve_forever()
