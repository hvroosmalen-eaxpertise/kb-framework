"""
Start a KB's "Ask the KB" chat server together with ``mkdocs serve``.

A KB's ``hooks.py`` calls :func:`start` from its ``on_startup`` hook and
:func:`stop` from ``on_shutdown``. Then ``mkdocs serve`` alone gives both
the site and a working chat button, and stopping mkdocs (Ctrl+C) stops the
chat server it started.

    import chat_autostart                  # kb-framework/pipeline on sys.path

    def on_startup(command, dirty):
        chat_autostart.start(Path(__file__).parent, command)

    def on_shutdown():
        chat_autostart.stop()

Rules:
- only for ``mkdocs serve`` (never for ``build`` or ``gh-deploy``);
- only when the KB's ``config/kb.yaml`` has a ``chat:`` block and
  ``chat.autostart`` is not ``false``;
- not when something already listens on ``chat.port`` (a server started by
  hand keeps running and is used as is).

The server runs as a separate process with the same Python as mkdocs; its
output goes to ``<kb>/logs/chat-server.log``. Standard library only, so the
hook adds nothing to the mkdocs process.
"""

import sys
import atexit
import socket
import subprocess
from pathlib import Path

import yaml

DEFAULT_PORT = 8001

_proc: subprocess.Popen | None = None


def _chat_config(kb_root: Path) -> dict | None:
    cfg_file = kb_root / "config" / "kb.yaml"
    if not cfg_file.exists():
        return None
    kb_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
    chat = kb_cfg.get("chat")
    return chat if isinstance(chat, dict) else None


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def start(kb_root, command: str, log=print) -> subprocess.Popen | None:
    """Start the chat server for ``mkdocs serve``; returns the process or None."""
    global _proc
    kb_root = Path(kb_root).resolve()
    if command != "serve" or (_proc and _proc.poll() is None):
        return None
    chat = _chat_config(kb_root)
    if chat is None or chat.get("autostart", True) is False:
        return None
    port = int(chat.get("port", DEFAULT_PORT))
    if port_in_use(port):
        log(f"chat: server already running on port {port}; using it")
        return None

    script = Path(__file__).resolve().parent / "chat.py"
    log_file = kb_root / "logs" / "chat-server.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    out = open(log_file, "a", encoding="utf-8")
    kwargs = {}
    if sys.platform == "win32":
        # Own process group, so the Ctrl+C meant for mkdocs is not also sent here;
        # stop() ends it explicitly.
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    _proc = subprocess.Popen(
        [sys.executable, "-u", str(script), "--kb", str(kb_root), "serve"],
        cwd=str(kb_root), stdout=out, stderr=subprocess.STDOUT, **kwargs)
    out.close()  # the child holds its own handle
    atexit.register(stop)
    log(f"chat: started chat server on http://127.0.0.1:{port} "
        f"(pid {_proc.pid}, log {log_file.relative_to(kb_root).as_posix()})")
    return _proc


def stop() -> None:
    """Stop the chat server this process started, if it still runs."""
    global _proc
    proc, _proc = _proc, None
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
