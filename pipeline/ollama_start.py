"""
Start Ollama on this machine when an ingest needs it and it is not running.

On Windows and macOS any ``ollama`` command that needs the server starts the
Ollama app, so ``ollama list`` is used: the app then runs with the user's own
settings (such as the model folder), as if started from the Start menu. On
Linux that does not happen, so ``ollama serve`` runs in the background.

Ollama keeps running afterwards; nothing here stops it.
"""

import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def can_start(host: str, reason) -> bool:
    """True when nothing listens at ``host`` and ``host`` is this machine."""
    return isinstance(reason, ConnectionRefusedError) and urlsplit(host).hostname in LOCAL_HOSTS


def find_ollama() -> str | None:
    exe = shutil.which("ollama")
    if not exe and sys.platform == "win32":
        default = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        exe = str(default) if default.is_file() else None
    return exe


def launch(exe: str) -> None:
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
             "stderr": subprocess.DEVNULL}
    if sys.platform.startswith("linux"):
        subprocess.Popen([exe, "serve"], start_new_session=True, **quiet)
        return
    if sys.platform == "win32":
        quiet["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        # The exit code says nothing useful: the command gives up after 5 seconds,
        # while the app may need longer. start() checks the server itself.
        subprocess.run([exe, "list"], timeout=30, **quiet)
    except subprocess.TimeoutExpired:
        pass


def _answers(host: str) -> bool:
    try:
        with urllib.request.urlopen(host, timeout=2):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def start(host: str, wait: float = 60) -> None:
    """Start Ollama and return once it answers at ``host``; RuntimeError if it does not."""
    exe = find_ollama()
    if not exe:
        raise RuntimeError("the ollama program was not found on this machine")
    print(f"Ollama is not running at {host}; starting it", flush=True)
    try:
        launch(exe)
    except OSError as e:
        raise RuntimeError(f"starting Ollama failed: {e}") from e
    deadline = time.monotonic() + wait
    while not _answers(host):
        if time.monotonic() > deadline:
            raise RuntimeError(f"started Ollama, but it did not answer within {wait:g} seconds")
        time.sleep(0.5)
    print("Ollama is running", flush=True)
