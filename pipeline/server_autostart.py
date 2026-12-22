"""
Start and stop a KB's local helper servers together with ``mkdocs serve``.

Shared by ``chat_autostart`` ("Ask the KB") and ``upload_autostart`` ("Add a
source"). Each helper is one :class:`KbServer`: a script in this folder, the
``config/kb.yaml`` block that switches it on, and its default port.

Rules:
- only for ``mkdocs serve`` (never for ``build`` or ``gh-deploy``);
- only when ``config/kb.yaml`` has the server's block, without ``autostart: false``;
- not when something already listens on its port (a server started by hand
  keeps running and is used as is).

The server runs as a separate process with the same Python as mkdocs; its
output goes to ``<kb>/logs/<block>-server.log``. Standard library and PyYAML
only, so the hook adds nothing to the mkdocs process.
"""

import sys
import atexit
import socket
import subprocess
from pathlib import Path

import yaml


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


class KbServer:
    def __init__(self, block: str, script: str, default_port: int):
        self.block, self.script, self.default_port = block, script, default_port
        self.proc: subprocess.Popen | None = None

    def config(self, kb_root: Path) -> dict | None:
        cfg_file = kb_root / "config" / "kb.yaml"
        if not cfg_file.exists():
            return None
        kb_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        block = kb_cfg.get(self.block)
        return block if isinstance(block, dict) else None

    def start(self, kb_root, command: str, log=print) -> subprocess.Popen | None:
        """Start the server for ``mkdocs serve``; returns the process or None."""
        kb_root = Path(kb_root).resolve()
        if command != "serve" or (self.proc and self.proc.poll() is None):
            return None
        cfg = self.config(kb_root)
        if cfg is None or cfg.get("autostart", True) is False:
            return None
        port = int(cfg.get("port", self.default_port))
        if port_in_use(port):
            log(f"{self.block}: server already running on port {port}; using it")
            return None

        script = Path(__file__).resolve().parent / self.script
        log_file = kb_root / "logs" / f"{self.block}-server.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        out = open(log_file, "a", encoding="utf-8")
        kwargs = {}
        if sys.platform == "win32":
            # Own process group, so the Ctrl+C meant for mkdocs is not also sent here;
            # stop() ends it explicitly.
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(script), "--kb", str(kb_root), "serve"],
            cwd=str(kb_root), stdout=out, stderr=subprocess.STDOUT, **kwargs)
        out.close()  # the child holds its own handle
        atexit.register(self.stop)
        log(f"{self.block}: started {self.block} server on http://127.0.0.1:{port} "
            f"(pid {self.proc.pid}, log {log_file.relative_to(kb_root).as_posix()})")
        return self.proc

    def stop(self) -> None:
        """Stop the server this process started, if it still runs."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
