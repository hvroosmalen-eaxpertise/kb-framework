"""
Start a KB's "Add a source" upload server together with ``mkdocs serve``.

Used like ``chat_autostart``: call :func:`start` from the ``on_startup`` hook
and :func:`stop` from ``on_shutdown``. Switched on by the ``upload:`` block of
``config/kb.yaml``; see ``server_autostart`` for the rules. Output:
``<kb>/logs/upload-server.log``.
"""

from server_autostart import KbServer

DEFAULT_PORT = 8005

_server = KbServer("upload", "upload.py", DEFAULT_PORT)
start = _server.start
stop = _server.stop
