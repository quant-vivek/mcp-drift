"""The server of ``raw_server.py`` with bad manners, which are given as arguments.

- ``banner``: writes lines to stdout that are not messages before it starts.
- ``usage``: writes only how to start it, and stops.
- ``log``: writes many lines to stderr before it starts, and once its stdin is closed.
- ``login``: writes a link to stderr, and needs two seconds more before it starts.
- ``goodbye``: sends many messages once its stdin is closed, and a line that is not UTF-8.
- ``hang``: does not stop when its stdin is closed, nor when it is asked to terminate.
- ``pid=FILE``: writes its process id to a file.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

import raw_server

LOGIN = "Open https://login.test/device?code=AB-12 to log in."
NOT_UTF8 = b"caf\xe9 is open\n"


def _write(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main(manners: list[str]) -> None:
    for word in manners:
        if word.startswith("pid="):
            Path(word.removeprefix("pid=")).write_text(str(os.getpid()))
    if "banner" in manners:
        _write(b"Welcome!\n\n" + NOT_UTF8 + b'{"level": "info"}\n42\n')
    if "usage" in manners:
        _write(b"Usage: rude <command>\n")
        return
    if "log" in manners:
        sys.stderr.write("noise\n" * 300)
    if "login" in manners:
        print(LOGIN, file=sys.stderr, flush=True)
        time.sleep(2)
    if "hang" in manners:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raw_server.main()
    if "log" in manners:
        sys.stderr.write("noise\n" * 300)
    if "goodbye" in manners:
        params = {"level": "info", "data": "shutting down"}
        message = {"jsonrpc": "2.0", "method": "notifications/message", "params": params}
        _write((json.dumps(message) + "\n").encode() * 3000 + NOT_UTF8)
    if "hang" in manners:
        time.sleep(60)


if __name__ == "__main__":
    main(sys.argv[1:])
