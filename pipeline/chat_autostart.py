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

It is switched on by the ``chat:`` block of ``config/kb.yaml``; see
``server_autostart`` for the rules. Output: ``<kb>/logs/chat-server.log``.
"""

from server_autostart import KbServer, port_in_use  # noqa: F401 (port_in_use: public)

DEFAULT_PORT = 8001

_server = KbServer("chat", "chat.py", DEFAULT_PORT)
start = _server.start
stop = _server.stop
