"""chat_autostart: the chat server starts only for `mkdocs serve` with a chat block."""

import json
import socket
import time
import urllib.request
from pathlib import Path

import chat_autostart


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _kb(tmp_path: Path, chat_block: str) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "index.md").write_text("# Home\n\nHello.\n", encoding="utf-8")
    (tmp_path / "config" / "kb.yaml").write_text("name: Auto-kb\n" + chat_block, encoding="utf-8")
    return tmp_path


def test_not_for_build(tmp_path):
    kb = _kb(tmp_path, f"chat:\n  port: {_free_port()}\n")
    assert chat_autostart.start(kb, "build", log=lambda *_: None) is None
    assert chat_autostart.start(kb, "gh-deploy", log=lambda *_: None) is None


def test_not_without_chat_block(tmp_path):
    kb = _kb(tmp_path, "")
    assert chat_autostart.start(kb, "serve", log=lambda *_: None) is None


def test_not_when_disabled(tmp_path):
    kb = _kb(tmp_path, f"chat:\n  port: {_free_port()}\n  autostart: false\n")
    assert chat_autostart.start(kb, "serve", log=lambda *_: None) is None


def test_not_when_port_taken(tmp_path):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        kb = _kb(tmp_path, f"chat:\n  port: {port}\n")
        msgs = []
        assert chat_autostart.start(kb, "serve", log=msgs.append) is None
        assert "already running" in msgs[0]


def test_serve_starts_and_stop_ends_server(tmp_path):
    port = _free_port()
    # Ollama host that refuses at once: indexing fails fast, the API still serves.
    kb = _kb(tmp_path, f"chat:\n  port: {port}\n  host: http://127.0.0.1:9\n")
    proc = chat_autostart.start(kb, "serve", log=lambda *_: None)
    try:
        assert proc is not None
        assert chat_autostart.start(kb, "serve", log=lambda *_: None) is None  # only once
        health = None
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                    health = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.1)
        assert health and health["name"] == "Auto-kb"
        assert (kb / "logs" / "chat-server.log").exists()
    finally:
        chat_autostart.stop()
    assert proc.poll() is not None
    assert not chat_autostart.port_in_use(port)
