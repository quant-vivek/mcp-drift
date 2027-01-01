"""An MCP server written without the SDK, for behaviour that the SDK's own servers do not have.

It offers a client other tools depending on the protocol, as some real servers do. Clients that
start with the ``initialize`` handshake see ``old_only``, and the others see ``new_only``. With
``ONLY_NEW=1`` in the environment it refuses the handshake.

Two of its tools give no usable answer: ``refuse`` and ``garble``.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

HANDSHAKE_VERSION = "2025-06-18"
NEW_VERSION = "2026-07-28"
ONLY_NEW = os.environ.get("ONLY_NEW") == "1"


class RefusalError(Exception):
    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(message)
        self.error = {"code": code, "message": message, "data": data}


def _tools(*names: str) -> dict[str, Any]:
    return {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in names]}


def _call(name: str) -> dict[str, Any]:
    if name == "refuse":
        raise RefusalError(-32603, "this client cannot do that")
    if name == "garble":
        return {"content": "not a list"}
    return {"content": [{"type": "text", "text": "fine"}]}


def _answer(method: str, params: dict[str, Any]) -> dict[str, Any]:
    about = {"name": "raw", "version": "1"}
    is_new = "io.modelcontextprotocol/protocolVersion" in params.get("_meta", {})
    match method:
        case "initialize" if ONLY_NEW:
            raise RefusalError(-32022, "unsupported version", {"supported": [NEW_VERSION]})
        case "initialize":
            return {
                "protocolVersion": HANDSHAKE_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": about,
            }
        case "server/discover":
            return {"supportedVersions": [NEW_VERSION], "capabilities": {"tools": {}}}
        case "tools/list":
            return _tools("echo", "refuse", "garble", "new_only" if is_new else "old_only")
        case "tools/call":
            return _call(params["name"])
    raise RefusalError(-32601, f"Method not found: {method}")


def main() -> None:
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            result = _answer(request["method"], request.get("params") or {})
            server_info = {"io.modelcontextprotocol/serverInfo": {"name": "raw", "version": "1"}}
            common = {"resultType": "complete", "ttlMs": 0, "cacheScope": "private"}
            reply["result"] = {**result, **common, "_meta": server_info}
        except RefusalError as refusal:
            reply["error"] = refusal.error
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
