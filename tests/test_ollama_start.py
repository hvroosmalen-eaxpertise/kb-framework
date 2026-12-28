"""Starting Ollama on demand. No real Ollama: a small script plays its part."""
import json
import socket
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import ingest  # noqa: E402
import ollama_start  # noqa: E402

FAKE_OLLAMA = """#!{python}
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
assert sys.argv[1:] == ["serve"]
open({pidfile!r}, "w").write(str(os.getpid()))
class H(BaseHTTPRequestHandler):
    def _reply(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        data = json.dumps({{"message": {{"content": "ANSWER"}}}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    do_GET = do_POST = _reply
    def log_message(self, *a): pass
HTTPServer(("127.0.0.1", {port}), H).serve_forever()
"""


@pytest.fixture
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(sys.platform != "linux", reason="the fake Ollama is a Linux script")
def test_ingest_call_starts_ollama_when_it_is_off(tmp_path, monkeypatch, free_port):
    pidfile = tmp_path / "pid"
    exe = tmp_path / "ollama"
    exe.write_text(FAKE_OLLAMA.format(python=sys.executable, pidfile=str(pidfile), port=free_port))
    exe.chmod(0o755)
    monkeypatch.setattr(ollama_start, "find_ollama", lambda: str(exe))
    try:
        out = ingest.call_ollama("s", "u", model="m", host=f"http://127.0.0.1:{free_port}")
        assert out == "ANSWER"
    finally:
        if pidfile.exists():
            subprocess.run(["kill", pidfile.read_text()])


def test_ollama_not_installed_gives_clear_error(monkeypatch, free_port):
    monkeypatch.setattr(ollama_start, "find_ollama", lambda: None)
    with pytest.raises(RuntimeError, match="unreachable.*not found"):
        ingest.call_ollama("s", "u", model="m", host=f"http://127.0.0.1:{free_port}")


def test_ollama_that_does_not_come_up_gives_clear_error(monkeypatch, free_port):
    monkeypatch.setattr(ollama_start, "find_ollama", lambda: sys.executable)
    monkeypatch.setattr(ollama_start, "launch", lambda exe: None)
    with pytest.raises(RuntimeError, match="did not answer"):
        ollama_start.start(f"http://127.0.0.1:{free_port}", wait=0.1)


@pytest.mark.parametrize("host, reason", [
    ("http://gpu-box:11434", ConnectionRefusedError("refused")),   # another machine
    ("http://localhost:11434", TimeoutError("timed out")),          # running, but slow
])
def test_ollama_is_not_started_when_that_cannot_help(monkeypatch, host, reason):
    def fail(req, timeout):
        raise urllib.error.URLError(reason)
    monkeypatch.setattr("urllib.request.urlopen", fail)
    monkeypatch.setattr(ollama_start, "start", lambda *a, **k: pytest.fail("must not start Ollama"))
    with pytest.raises(RuntimeError, match="unreachable"):
        ingest.call_ollama("s", "u", model="m", host=host)


def test_windows_starts_the_ollama_app_through_its_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(ollama_start.sys, "platform", "win32")
    monkeypatch.setattr(ollama_start.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(ollama_start.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)))
    ollama_start.launch("ollama.exe")
    (cmd, kw), = calls
    assert cmd == ["ollama.exe", "list"]
    assert kw["creationflags"] == 0x08000000


def test_running_ollama_is_used_as_is(monkeypatch):
    class Ollama(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            data = json.dumps({"message": {"content": "ANSWER"}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    monkeypatch.setattr(ollama_start, "start", lambda *a, **k: pytest.fail("must not start Ollama"))
    with HTTPServer(("127.0.0.1", 0), Ollama) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            host = f"http://127.0.0.1:{server.server_port}"
            assert ingest.call_ollama("s", "u", model="m", host=host) == "ANSWER"
        finally:
            server.shutdown()
