"""Streaming ZIP operations. Never extract an entry or interpret a member as a host path."""
import copy
import hashlib
import shutil
import stat
from zipfile import ZipFile, ZIP_DEFLATED

from fastmcp.exceptions import ToolError

from folder_grants import component

LIMIT = 512 * 1024 * 1024
MAX_ENTRIES = 20000


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def member(name, directory=False):
    if len(name) > 500 or "\\" in name or "\0" in name:
        raise ToolError("Invalid archive member.")
    for part in (name.removesuffix("/") if directory else name).split("/"):
        component(part)
    return name.rstrip("/").casefold()


def entries(archive):
    result = {}
    total = 0
    for info in archive.infolist():
        key = member(info.orig_filename, info.is_dir())
        total += info.file_size
        if total > LIMIT or len(result) >= MAX_ENTRIES:
            raise ToolError("Archive exceeds 512 MiB expanded or 20,000 entries.")
        if (key in result or info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16)
                or (info.is_dir() and info.file_size)):
            raise ToolError("Ambiguous, encrypted or linked ZIP member.")
        result[key] = info
    return result


def page(items, offset, count, describe):
    end = offset + count
    return dict(entries=[describe(item) for item in items[offset:end]], total=len(items),
                next_offset=end if end < len(items) else None)


def hash_zip(source, offset, count):
    with ZipFile(source) as archive:
        def describe(info):
            with archive.open(info) as stream:
                return dict(path=info.filename, size=info.file_size, sha256=digest(stream))
        return page(list(entries(archive).values()), offset, count, describe)


def build_zip(source, changes, output, read):
    with ZipFile(source) as old, ZipFile(output, "w", ZIP_DEFLATED, compresslevel=1) as new:
        index = entries(old)
        new.comment = old.comment
        replacements = {}
        for name, path in changes.items():
            key = member(name)
            if key in replacements or (key in index and name != index[key].filename):
                raise ToolError("Use the exact ZIP member name once.")
            replacements[key] = (name, path)
        if len(index.keys() | replacements.keys()) > MAX_ENTRIES:
            raise ToolError("Too many entries.")
        total = 0
        for key, info in index.items():
            if key not in replacements:
                total += info.file_size
                with old.open(info) as src, new.open(copy.copy(info), "w") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        for name, path in replacements.values():
            with read(path) as src:
                total += src.seek(0, 2)
                if total > LIMIT:
                    raise ToolError("Result exceeds 512 MiB expanded.")
                src.seek(0)
                with new.open(name, "w") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
