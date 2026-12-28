"""Short-lived, local-owner grants, independent of the ordinary bridge policy."""
from datetime import datetime
import json
from pathlib import Path, PureWindowsPath
import re
import time
from typing import Literal
import uuid

from fastmcp.exceptions import ToolError
from pydantic import Field, TypeAdapter

from permissions import CLIENT, Strict, protected
import runtime as rt


def component(name):
    if (not name or name.endswith((".", " ")) or PureWindowsPath(name).is_reserved()
            or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
            or re.search(r"~[0-9]", name)):
        raise ToolError("Use long, ordinary Windows names without links, streams or traversal.")


class Grant(Strict):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    client: str = Field(pattern=CLIENT)
    root: str
    directory_id: int
    volume: int
    trees: list[str]
    files: list[str]
    new_extensions: list[Literal[".jpg", ".zip"]]
    issued: float
    expires: float

    def active(self, now):
        return self.issued <= now < self.expires <= self.issued + 86400

    def writable(self, path, directory, exists):
        parts = path.relative_to(self.root).parts
        if not parts:
            return False
        first = parts[0].lower()
        if first in self.trees:
            return directory or len(parts) > 1
        return (not directory and len(parts) == 1 and
                (first in self.files or (not exists and path.suffix.lower() in self.new_extensions)))


def store():
    return rt.STATE / "folders.dpapi"


GRANTS = TypeAdapter(list[Grant])


def load(client=None):
    try:
        rows = GRANTS.validate_json(rt.unseal(store()))
    except FileNotFoundError:
        return []
    except Exception:
        raise ToolError("Folder controls unavailable. Check the local console.") from None
    return [g for g in rows if client is None or g.client == client]


def configure(parser):
    add = parser.add_parser("folder-grant", help="Create a scoped file grant for at most 24 hours")
    add.add_argument("client")
    add.add_argument("root")
    add.add_argument("--tree", action="append", default=[])
    add.add_argument("--file", action="append", default=[])
    add.add_argument("--new", action="append", choices=[".zip", ".jpg"], default=[])
    add.add_argument("--minutes", type=int, required=True)
    parser.add_parser("folder-revoke").add_argument("id")
    parser.add_parser("folders")


def issue(args, settings):
    from bridge import get_entry_info
    now = time.time()
    policy = settings.get()
    if (policy.active(now) != "scoped" or settings.invalid or
            (rt.STATE / "emergency").exists() or not 1 <= args.minutes <= 1440):
        raise ValueError("Requires active scoped mode and 1 to 1440 minutes.")
    if policy.expires and now + args.minutes * 60 > policy.expires:
        raise ValueError("Grant would outlast scoped mode.")
    root = Path(args.root)
    if not root.is_absolute() or root.drive.startswith("\\") or root == root.parent:
        raise ValueError("Choose an absolute project directory on a local drive.")
    current = Path(root.anchor)
    for name in root.parts[1:]:
        component(name)
        current /= name
        info = get_entry_info(current)
    if (not root.is_dir() or root != root.resolve(strict=True)
            or info.st_dev != rt.STATE.stat().st_dev):
        raise ValueError("Choose a real directory on the bridge volume for atomic publishing.")
    protected(root, True, True)
    for name in args.tree + args.file:
        component(name)
    if not (args.tree or args.file or args.new):
        raise ValueError("Select at least one directory, file or new extension.")
    return Grant(id=uuid.uuid4().hex, client=args.client, root=str(root.resolve(strict=True)),
                 volume=info.st_dev, directory_id=info.st_ino,
                 trees=[n.lower() for n in args.tree], files=[n.lower() for n in args.file],
                 new_extensions=args.new, issued=now, expires=now + args.minutes * 60)


def manage(args, settings):
    with rt.exclusive("folders", wait=True):
        rows = load()
        if args.action == "folders":
            for g in rows:
                print(g.id, g.client, g.root, "active" if g.active(time.time()) and
                      settings.get().active(time.time()) == "scoped" and not settings.invalid and
                      not (rt.STATE / "emergency").exists() else "inactive",
                      datetime.fromtimestamp(g.expires).astimezone().isoformat(timespec="seconds"),
                      "trees", g.trees, "files", g.files, "new only", g.new_extensions)
            return
        if args.action == "folder-grant":
            grant = issue(args, settings)
            rows = [g for g in rows if g.expires > time.time()]
            for g in rows:
                if g.client == grant.client and (Path(grant.root).is_relative_to(g.root)
                                                 or Path(g.root).is_relative_to(grant.root)):
                    raise ValueError("Revoke the overlapping folder first.")
            rows.append(grant)
        else:
            grant = next(g for g in rows if g.id == args.id)
            rows.remove(grant)
        rt.seal(store(), json.dumps([g.model_dump() for g in rows]).encode())
        rt.audit("folder_control", action=args.action, client=grant.client, grant=grant.id)
        print(args.action, grant.id, "expiry", datetime.fromtimestamp(grant.expires).astimezone().isoformat())
