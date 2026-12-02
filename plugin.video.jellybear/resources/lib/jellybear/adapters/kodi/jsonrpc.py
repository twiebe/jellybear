"""Kodi JSON-RPC over xbmc.executeJSONRPC."""
from __future__ import annotations

import json
from typing import Any

import xbmc


def call(method: str, **params: Any) -> Any:
    request = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params:
        request["params"] = params
    reply = json.loads(xbmc.executeJSONRPC(json.dumps(request)))
    if "error" in reply:
        err = reply["error"]
        message = err.get("message", "") if isinstance(err, dict) else str(err)
        raise RuntimeError("%s failed: %s" % (method, message))
    return reply.get("result")
