"""Native file tools for an authenticated, owner-selected project."""
import asyncio
import base64
from contextlib import contextmanager, ExitStack
import ctypes
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from typing import Annotated, Literal
from zipfile import BadZipFile

from fastmcp.exceptions import ToolError
from fastmcp.tools import Tool, ToolResult
from pydantic import Field, ValidationError
import pywintypes
import win32con
import win32file
import winerror

import folder_archives as archives
from folder_grants import component, load
from permissions import Strict, identity, protected
import runtime as rt

Hash = Annotated[str, Field(pattern="^[0-9a-fA-F]{64}$")]


class Page(Strict):
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=100)


class Tree(Page):
    """Hash regular files recursively. Continue with next_offset. Requires an active folder grant."""
    folder: str


class Zip(Page):
    """Hash ZIP members without extraction. Continue with next_offset. Requires an active folder grant."""
    zip: str


class Copy(Strict):
    """Copy within one folder grant to a new file only. Returns both SHA-256 digests."""
    source: str = Field(alias="from")
    path: str = Field(alias="to")


class Binary(Strict):
    """Stage base64 chunks in order by byte offset. Supply final_sha256 on the last chunk only.
    Existing destinations also need expected_sha256. Requires a folder grant."""
    path: str
    base64: str = Field(max_length=4 * 1024 * 1024)
    offset: int = Field(ge=0, le=archives.LIMIT)
    final_sha256: Hash | None = None
    expected_sha256: Hash | None = None


class Build(Strict):
    """Create a new ZIP from source_zip. changes maps ZIP member names to granted source paths."""
    source: str = Field(alias="source_zip")
    changes: dict[str, str] = Field(max_length=1000)
    path: str = Field(alias="new_zip")


class Replace(Strict):
    """Replace a granted file only if its SHA-256 and a separate existing backup match. Keeps both inputs."""
    path: str
    source: str = Field(alias="with")
    expected_sha256: Hash
    backup: str


class Write(Strict):
    path: str
    content: str
    origin: Literal["ui", "llm"] = "llm"
    mode: Literal["append", "rewrite"] = "rewrite"
    expected_sha256: Hash | None = None


class Edit(Strict):
    path: str = Field(alias="file_path")
    origin: Literal["ui", "llm"] = "llm"
    old_string: str = Field(min_length=1)
    new_string: str
    expected_replacements: int = Field(1, ge=1)
    expected_sha256: Hash


class Directory(Strict):
    path: str


NATIVE = dict(hash_tree=Tree, hash_zip=Zip, copy_file=Copy, write_binary=Binary,
              build_zip=Build, replace_file=Replace)
EXISTING = dict(write_file=Write, edit_block=Edit, create_directory=Directory)


class FolderTool(Tool):
    policy: object = Field(exclude=True)

    async def run(self, arguments):
        return await execute(self.policy, identity(self.policy.mode), self.name, arguments)


def register(server, policy, read_only):
    for name, model in NATIVE.items():
        server.add_tool(FolderTool(name=name, description=model.__doc__, policy=policy,
                                   parameters=model.model_json_schema(),
                                   annotations=read_only if issubclass(model, Page) else None))


async def execute(policy, client, name, arguments):
    try:
        args = (NATIVE | EXISTING)[name].model_validate(arguments)
        result = await asyncio.to_thread(Request(policy, client, name, args).run)
        return ToolResult(structured_content=result)
    except ValidationError as exc:
        key = exc.errors(include_input=False)[0]["loc"]
        raise ToolError(f"Check required inputs and format for {name}: {key}.") from None
    except ToolError:
        raise
    except (OSError, pywintypes.error, ValueError, RuntimeError, BadZipFile, EOFError) as exc:
        raise ToolError(f"File operation failed ({type(exc).__name__}). Check paths, data and locks.") from None


@contextmanager
def grant_lock(grant_id, *, reader, timeout=5):
    # Windows enforces the sharing mode across threads and worker processes.
    # Keep the existing lock file so older workers opening it for write also conflict.
    path = rt.STATE / f"file-{grant_id}.lock"
    share = win32con.FILE_SHARE_READ if reader else 0
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock = win32file.CreateFile(str(path), win32con.GENERIC_READ, share, None,
                                        win32con.OPEN_ALWAYS, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
            break
        except pywintypes.error as exc:
            if exc.winerror != winerror.ERROR_SHARING_VIOLATION:
                raise
            if time.monotonic() >= deadline:
                raise ToolError("Another file operation is using this grant. Retry shortly.") from None
            time.sleep(0.025)
    try:
        yield
    finally:
        lock.Close()


@contextmanager
def handle(path, directory=False, replacing=False):
    # Pin directory names against rename/deletion. Reject reparse points on the opened
    # object too. Data handles deny writers. Only the replacement target shares delete.
    share = win32con.FILE_SHARE_READ
    if directory:
        share |= win32con.FILE_SHARE_WRITE
    if replacing:
        share |= win32con.FILE_SHARE_DELETE
    flags = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS
    h = win32file.CreateFile(str(path), 0 if directory else win32con.GENERIC_READ,
                             share, None, win32con.OPEN_EXISTING, flags, None)
    try:
        info = win32file.GetFileInformationByHandle(h)
        real = win32file.GetFinalPathNameByHandle(h, 0).removeprefix("\\\\?\\")
        if (info[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT or Path(real) != path or
                bool(info[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory or
                (not directory and info[7] != 1)):
            raise ToolError("Use real paths without aliases or links.")
        if directory:
            yield
        else:
            fd = msvcrt.open_osfhandle(h.Detach(), os.O_RDONLY | os.O_BINARY)
            with os.fdopen(fd, "rb") as stream:
                yield stream
    finally:
        h.Close()


def log(grant, tool, path, before, after, phase):
    # Separate from MCP-visible bridge_events. Flush intent before any publication.
    row = dict(at=time.time(), client=grant.client, grant=grant.id, tool=tool,
               path=str(path), before=before, after=after, phase=phase)
    with (rt.STATE / "folder-writes.jsonl").open("a", encoding="utf8") as out:
        out.write(json.dumps(row) + "\n")
        out.flush()
        os.fsync(out.fileno())


def replace_open(staged, target):
    # FileRenameInfoEx with REPLACE_IF_EXISTS | POSIX_SEMANTICS lets us keep
    # the verified target open against writers until the rename completes.
    name = str(target).encode("utf-16-le")

    class Rename(ctypes.Structure):
        _fields_ = [("flags", ctypes.c_uint32), ("root", ctypes.c_void_p),
                    ("length", ctypes.c_uint32), ("name", ctypes.c_ubyte * (len(name) + 2))]

    info = Rename(3, None, len(name))
    ctypes.memmove(ctypes.addressof(info) + Rename.name.offset, name, len(name))
    rename = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    rename.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    h = win32file.CreateFile(str(staged), win32con.DELETE, 0, None, win32con.OPEN_EXISTING, 0, None)
    try:
        if not rename(int(h), 22, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        h.Close()


class Request:
    def __init__(self, policy, client, name, args):
        self.policy, self.client, self.name, self.args = policy, client, name, args
        self.started = time.monotonic()

    def run(self):
        a = self.args
        raw = a.folder if isinstance(a, Tree) else a.zip if isinstance(a, Zip) else a.path
        path = Path(self.policy.safe_path(raw, not isinstance(a, Page)))
        self.grant = next((g for g in load(self.client) if path.is_relative_to(g.root)), None)
        if not self.grant:
            raise ToolError("An active folder grant for this client and path is required.")
        self.root = Path(self.grant.root)
        self.path = path = self.root / path.relative_to(self.root)
        self.validate()
        with grant_lock(self.grant.id, reader=isinstance(a, (Tree, Zip))), ExitStack() as stack:
            # A conflicting operation may have delayed us past expiry or revocation.
            self.validate()
            if self.grant not in load(self.client):
                raise ToolError("Grant changed while waiting for file access.")
            self.stack = stack
            self.pinned = set()
            self.pin(self.root)
            self.check_root()
            if isinstance(a, Tree):
                return self.tree()
            if isinstance(a, Zip):
                with self.read(path) as stream:
                    return archives.hash_zip(stream, a.offset, a.limit)
            if isinstance(a, Directory):
                self.pin(path, create=True)
                return {"path": str(path), "directory": True}
            self.pin(path.parent)
            self.permit(path, write=True)
            exists = path.exists()
            if not self.grant.writable(path, False, exists):
                raise ToolError("This destination is protected or outside the write list.")
            if exists and isinstance(a, (Copy, Build)):
                raise ToolError("Destination already exists.")
            expected = getattr(a, "expected_sha256", None)
            if exists and not expected:
                raise ToolError("Supply expected_sha256 for the existing file.")
            if expected and not exists:
                raise ToolError("The expected file is missing.")
            if isinstance(a, Binary):
                return self.binary()
            with tempfile.NamedTemporaryFile(dir=rt.STATE, delete=False) as temp:
                staged = Path(temp.name)
                stack.callback(staged.unlink, missing_ok=True)
                result = self.prepare(temp)
            return self.publish(staged, result)

    def validate(self):
        settings = self.policy.settings
        self.rules = settings.get()
        now = time.time()
        if (settings.invalid or self.rules.active(now) != "scoped" or not self.grant.active(now)
                or (rt.STATE / "emergency").exists() or time.monotonic() - self.started > 70):
            raise ToolError("Grant expired, paused or disconnected.")

    def check_root(self):
        info = self.policy.check_entry(self.root)
        if (info.st_dev, info.st_ino) != (self.grant.volume, self.grant.directory_id):
            raise ToolError("The granted directory changed.")

    def permit(self, path, write=False):
        if not path.is_relative_to(self.root):
            raise ToolError("All paths must be inside one granted folder.")
        for part in path.relative_to(self.root).parts:
            component(part)
        protected(path, write)
        checks = [self.name]
        if write and self.name in NATIVE:
            checks.append("write_file")
        if not write:
            checks.extend(["read_file", "read_text_file"])
        for name in checks:
            if self.rules.decide(self.client, name, [path], self.args.model_dump(),
                                 write, time.time()) == "deny":
                raise ToolError("An owner rule denies this operation.")

    def pin(self, path, create=False):
        if not path.is_relative_to(self.root):
            raise ToolError("Path outside the granted folder.")
        current = Path(path.anchor)
        for name in path.parts[1:]:
            component(name)
            current /= name
            if current in self.pinned:
                continue
            if create and current.is_relative_to(self.root) and current != self.root:
                self.permit(current, write=True)
                if not self.grant.writable(current, True, current.exists()):
                    raise ToolError("Directory outside writable trees.")
                if not current.exists():
                    self.commit(current, None, None, current.mkdir)
            self.stack.enter_context(handle(current, directory=True))
            self.pinned.add(current)

    def source(self, raw):
        path = Path(self.policy.safe_path(str(raw)))
        self.permit(path)
        return self.root / path.relative_to(self.root)

    @contextmanager
    def read(self, raw, replacing=False):
        path = self.source(raw)
        self.pin(path.parent)
        with handle(path, replacing=replacing) as stream:
            yield stream

    def tree(self):
        self.permit(self.path)
        self.pin(self.path)
        files = []
        def walk(folder):
            for child in folder.iterdir():
                component(child.name)
                info = self.policy.check_entry(child)
                if stat.S_ISDIR(info.st_mode):
                    with handle(child, directory=True):
                        walk(child)
                else:
                    files.append(child)
                    if len(files) > archives.MAX_ENTRIES:
                        raise ToolError("Choose a smaller subtree (20,000 files maximum).")
        walk(self.path)
        def describe(path):
            with self.read(path) as stream:
                return dict(path=path.relative_to(self.path).as_posix(),
                            size=os.fstat(stream.fileno()).st_size, sha256=archives.digest(stream))
        return archives.page(sorted(files), self.args.offset, self.args.limit, describe)

    def prepare(self, temp):
        a = self.args
        if isinstance(a, Build):
            if self.path.suffix.lower() != ".zip":
                raise ToolError("Choose a new .zip file.")
            with self.read(a.source) as src:
                archives.build_zip(src, a.changes, temp, self.read)
        elif isinstance(a, (Replace, Copy)):
            if isinstance(a, Replace):
                backup = self.source(a.backup)
                source = self.source(a.source)
                if len({backup, self.path, source}) != 3:
                    raise ToolError("Use a distinct backup, source and target.")
                saved = self.stack.enter_context(self.read(backup))
                if archives.digest(saved) != a.expected_sha256.lower():
                    raise ToolError("Backup does not match the expected SHA-256.")
            with self.read(a.source) as src:
                if os.fstat(src.fileno()).st_size > archives.LIMIT:
                    raise ToolError("Copy limit is 512 MiB.")
                shutil.copyfileobj(src, temp, 1024 * 1024)
                src.seek(0)
                return {"source_sha256": archives.digest(src)}
        else:
            data = b""
            if isinstance(a, Edit) or (a.mode == "append" and self.path.exists()):
                with self.read(self.path) as src:
                    data = src.read(16 * 1024 * 1024 + 1)
                if len(data) > 16 * 1024 * 1024:
                    raise ToolError("Text editing limit is 16 MiB.")
                if hashlib.sha256(data).hexdigest() != a.expected_sha256.lower():
                    raise ToolError("Current SHA-256 mismatch.")
            if isinstance(a, Edit):
                text = data.decode("utf8")
                if text.count(a.old_string) != a.expected_replacements:
                    raise ToolError("Unexpected number of exact matches.")
                data = text.replace(a.old_string, a.new_string).encode("utf8")
            else:
                data += a.content.encode("utf8")
            temp.write(data)
        return {}

    def binary(self):
        a = self.args
        data = base64.b64decode(a.base64, validate=True)
        key = hashlib.sha256(str(self.path).lower().encode()).hexdigest()
        staged = rt.STATE / f"{self.grant.id}-{key}.part"
        if a.offset + len(data) > archives.LIMIT or (a.offset and
                (not staged.exists() or staged.stat().st_size != a.offset)):
            raise ToolError("Wrong byte offset or upload exceeds 512 MiB.")
        with staged.open("ab" if a.offset else "wb") as stream:
            stream.write(data)
            size = stream.tell()
        if not a.final_sha256:
            return dict(staged=True, next_offset=size)
        try:
            return self.publish(staged, {"size": size})
        finally:
            staged.unlink(missing_ok=True)

    def publish(self, staged, result):
        with staged.open("rb") as stream:
            after = archives.digest(stream)
        expected_output = getattr(self.args, "final_sha256", None) or result.get("source_sha256")
        if expected_output and after != expected_output.lower():
            raise ToolError("Final SHA-256 mismatch. No file published.")
        expected = getattr(self.args, "expected_sha256", None)
        before = None
        if expected:
            target = self.stack.enter_context(self.read(self.path, replacing=True))
            before = archives.digest(target)
            if before != expected.lower():
                raise ToolError("Current SHA-256 mismatch.")

        def publish():
            if expected:
                if not os.path.samestat(os.fstat(target.fileno()), self.policy.check_entry(self.path)):
                    raise ToolError("Destination changed.")
                replace_open(staged, self.path)
            else:
                staged.rename(self.path)  # Windows refuses an existing destination.
        self.commit(self.path, before, after, publish)
        if isinstance(self.args, Copy):
            result["destination_sha256"] = after
        return dict(result, path=str(self.path), before_sha256=before, sha256=after)

    def commit(self, path, before, after, publish):
        with rt.exclusive("folders", wait=True):
            rules = self.rules
            self.validate()
            if self.grant not in load(self.client) or self.rules != rules:
                raise ToolError("Grant or policy changed during the request.")
            self.check_root()
            log(self.grant, self.name, path, before, after, "pending")
            publish()
            log(self.grant, self.name, path, before, after, "committed")
