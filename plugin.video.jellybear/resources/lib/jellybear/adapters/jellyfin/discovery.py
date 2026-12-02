"""Find Jellyfin servers in the LAN: UDP broadcast on 7359, as JellyCon's server_detect."""
from __future__ import annotations

import json
import socket
import time
from typing import Callable, Dict, List, Tuple

from ... import log

_LOG = log.get("discovery")
MESSAGE = b"who is JellyfinServer?"
TARGET = ("255.255.255.255", 7359)
MAX_ERRORS = 5          # receive errors in a row before giving up (a broken socket)


def _udp_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def _parse(data: bytes):
    try:
        answer = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(answer, dict):
        return None
    server_id, name, address = answer.get("Id"), answer.get("Name"), answer.get("Address")
    if not isinstance(server_id, str) or not server_id or not isinstance(address, str):
        return None
    if not address.startswith(("http://", "https://")):
        return None
    return server_id, name if isinstance(name, str) else "", address


def find(timeout: float = 2.0, make_socket: Callable[[], socket.socket] = _udp_socket,
         now: Callable[[], float] = time.monotonic) -> List[Tuple[str, str, str]]:
    """(id, name, address) of every server that answered within ``timeout``, in answer
    order. Garbage answers are skipped; without network the list is empty."""
    found: Dict[str, Tuple[str, str, str]] = {}
    try:
        sock = make_socket()
    except OSError as exc:
        _LOG.info("no discovery socket: %s", exc)
        return []
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.sendto(MESSAGE, TARGET)
        deadline = now() + timeout
        errors = 0
        while True:
            left = deadline - now()
            if left <= 0:
                break
            sock.settimeout(left)
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            except OSError as exc:      # e.g. an ICMP error from one host: keep listening
                errors += 1
                _LOG.debug("discovery receive failed: %s", exc)
                if errors >= MAX_ERRORS:
                    break
                continue
            errors = 0
            server = _parse(data)
            if server is not None and server[0] not in found:
                found[server[0]] = server
    except OSError as exc:
        _LOG.info("discovery failed: %s", exc)
    finally:
        sock.close()
    return list(found.values())
