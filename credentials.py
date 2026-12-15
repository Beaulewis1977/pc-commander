"""Owner-only interactive enrollment. Never pass the runtime key in argv."""
import getpass
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

import runtime as rt


def enroll():
    if not sys.stdin.isatty():
        raise ValueError("Use the local interactive console")
    tunnel = input("Existing tunnel ID > ").strip()
    origin = input("Existing HTTPS origin without /mcp > ").strip().rstrip("/")
    folder = input("Existing shared folder (blank for default) > ").strip()
    parsed = urlsplit(origin)
    if not re.fullmatch(r"tunnel_[a-zA-Z0-9]+", tunnel):
        raise ValueError("Invalid tunnel ID")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query
            or parsed.fragment or parsed.username or parsed.password):
        raise ValueError("Invalid origin")
    if folder and (not Path(folder).is_absolute() or not Path(folder).is_dir()):
        raise ValueError("Invalid shared folder")
    key = getpass.getpass("Existing restricted runtime key (hidden) > ")
    if not key:
        raise ValueError("Empty key")
    rt.seal(rt.STATE / "connectors.dpapi",
            json.dumps(dict(tunnel=tunnel, origin=origin, folder=folder, key=key)).encode())
    rt.audit("connector_enrollment")


def load_connectors():
    return json.loads(rt.unseal(rt.STATE / "connectors.dpapi"))
