"""Against a small local server, never the real Telegram."""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pocket_timers.telegram import (CHAT_VARIABLE, MAX_TEXT, TOKEN_VARIABLE,
                                    Telegram)

TOKEN = "12345:SECRET"


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            server.requests.append((self.path, json.loads(self.rfile.read(size))))
            status, answer = server.answer
            self.send_response(status)
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.answer = [], (200, b'{"ok": true}')
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_a_message_arrives(server):
    assert Telegram(TOKEN, "42", server.url).send("title", "a <b> & c")
    assert server.requests == [
        (f"/bot{TOKEN}/sendMessage", {"chat_id": "42", "text": "title\na <b> & c"})]


def test_long_messages_are_cut(server):
    Telegram(TOKEN, "42", server.url).send("title", "x" * 10_000)
    assert len(server.requests[0][1]["text"]) == MAX_TEXT


@pytest.mark.parametrize("answer, reason", [
    ((401, b'{"ok": false, "description": "Unauthorized"}'), "Unauthorized"),
    ((502, b"<html>bad gateway"), "HTTP 502"),
    ((200, b"not json"), "JSONDecodeError"),
])
def test_a_refusal_is_false_with_a_reason(server, caplog, answer, reason):
    server.answer = answer
    assert Telegram(TOKEN, "42", server.url).send("t", "b") is False
    assert reason in caplog.text


@pytest.mark.parametrize("token, url", [
    (TOKEN, "http://127.0.0.1:1"),              # nothing listens there
    ("12345:SEC RET", "http://127.0.0.1:1"),    # this error quotes the URL
])
def test_errors_never_show_the_token(caplog, token, url):
    caplog.set_level(logging.DEBUG)
    assert Telegram(token, "42", url).send("t", "b") is False
    assert "alert not sent" in caplog.text and token not in caplog.text


def test_it_is_off_unless_both_variables_are_set(monkeypatch):
    monkeypatch.delenv(CHAT_VARIABLE, raising=False)
    monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
    assert Telegram.from_env() is None
    monkeypatch.setenv(CHAT_VARIABLE, " 42\n")
    assert Telegram.from_env().chat_id == "42"
