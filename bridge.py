"""Personal Windows MCP server for shared files and approved PowerShell."""

import argparse
import asyncio
import base64
import ctypes
import hashlib
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import unicodedata
import socket
from pathlib import Path, PureWindowsPath
from typing import Annotated
from urllib.parse import urlsplit


PROJECT = Path(__file__).resolve().parent
SHARED = PROJECT / "shared"
KEY_HASH = PROJECT / "private" / "claude-key.sha256"
PORT = 8765
FILE_LIMIT = 1024 * 1024
SCAN_LIMIT = 5000
OUTPUT_LIMIT = 24_000
APPROVAL_SECONDS = 25


def show_approval() -> int:
    # A separate process lets the server close the dialog if approval expires.
    message = sys.stdin.buffer.read().decode("utf-8")
    yes_no = 0x04
    warning_icon = 0x30
    default_no = 0x100
    foreground = 0x10000
    topmost = 0x40000
    flags = yes_no | warning_icon | default_no | foreground | topmost
    answer = ctypes.windll.user32.MessageBoxW(None, message, "PC MCP Bridge", flags)
    return 0 if answer == 6 else 1  # IDYES is 6.


if __name__ == "__main__" and sys.argv[1:] == ["_approve"]:
    sys.exit(show_approval())


import pyperclip
import pywintypes
import win32api
import win32con
import win32job
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from mcp.types import ToolAnnotations
from pydantic import Field

sys.path.insert(0, str(PROJECT))
from desktop_tools import DesktopToolPolicy, desktop_lifespan
from gemini_auth import GeminiAuthorization, enable_pairing


class ClaudeKeyVerifier(TokenVerifier):
    def __init__(self, key_hash: bytes):
        super().__init__()
        self.key_hash = key_hash

    async def verify_token(self, token: str) -> AccessToken | None:
        if len(token) != 43:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        if not secrets.compare_digest(digest, self.key_hash):
            return None
        return AccessToken(token=token, client_id="personal-connector", scopes=[])


def get_entry_info(path: Path) -> os.stat_result:
    info = path.lstat()
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ToolError("Windows links, junctions, and other reparse points are excluded.")
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info
    if stat.S_ISDIR(info.st_mode):
        return info
    raise ToolError("Only regular files and directories without links are available.")


def path_in_shared(root: Path, relative_path: str) -> tuple[Path, os.stat_result]:
    if not relative_path or len(relative_path) > 500:
        raise ToolError("Use a relative path inside the shared folder.")
    parts = relative_path.replace("\\", "/").split("/")
    if parts == ["."]:
        parts = []
    path = root
    try:
        info = get_entry_info(root)
        for part in parts:
            if (
                not part
                or part.endswith((".", " "))
                or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
                or PureWindowsPath(part).is_reserved()
            ):
                raise ToolError("Use a relative path inside the shared folder.")
            path /= part
            info = get_entry_info(path)
    except OSError:
        raise ToolError("Cannot access that path in the shared folder.") from None
    return path, info


def scan_shared(root: Path, location: str, query: str, recursive: bool) -> dict:
    path, info = path_in_shared(root, location)
    if not stat.S_ISDIR(info.st_mode):
        raise ToolError("Choose a directory.")
    directories = [path]
    results = []
    scanned = 0
    query = query.casefold()
    while directories:
        parent = directories.pop()
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    scanned += 1
                    if scanned > SCAN_LIMIT:
                        return {"entries": results, "truncated": True}
                    child = Path(entry.path)
                    try:
                        child_info = get_entry_info(child)
                    except (OSError, ToolError):
                        continue
                    directory = stat.S_ISDIR(child_info.st_mode)
                    if directory and recursive:
                        directories.append(child)
                    if query in entry.name.casefold():
                        if len(results) == 200:
                            return {"entries": results, "truncated": True}
                        results.append({
                            "path": child.relative_to(root).as_posix(),
                            "type": "directory" if directory else "file",
                        })
        except OSError:
            raise ToolError("A directory could not be listed.") from None
    return {"entries": sorted(results, key=lambda entry: entry["path"].casefold()), "truncated": False}


def read_shared_text(root: Path, location: str, start_line: int, line_count: int) -> dict:
    path, info = path_in_shared(root, location)
    if not stat.S_ISREG(info.st_mode) or info.st_size > FILE_LIMIT:
        raise ToolError("Choose a text file no larger than 1 MiB.")
    try:
        with path.open("rb") as handle:
            opened_info = os.fstat(handle.fileno())
            if not os.path.samestat(info, opened_info) or opened_info.st_nlink != 1:
                raise ToolError("The file changed during opening. Try again.")
            data = handle.read(FILE_LIMIT + 1)
    except OSError:
        raise ToolError("The file could not be read.") from None
    if len(data) > FILE_LIMIT:
        raise ToolError("Choose a text file no larger than 1 MiB.")
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        content = data.decode(encoding)
    except UnicodeError:
        raise ToolError("Choose a UTF-8 or UTF-16 text file.") from None
    if "\x00" in content:
        raise ToolError("Choose a UTF-8 or UTF-16 text file.")
    lines = content.splitlines(keepends=True)
    end_line = start_line - 1 + line_count
    excerpt = "".join(lines[start_line - 1:end_line])
    return {
        "path": path.relative_to(root).as_posix(),
        "text": excerpt[:OUTPUT_LIMIT],
        "line_count": len(lines),
        "truncated": len(excerpt) > OUTPUT_LIMIT,
    }


def clean_subprocess_environment() -> dict[str, str]:
    # Pass normal Windows session settings while keeping connector credentials out.
    inherited = {
        "ALLUSERSPROFILE", "APPDATA", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
        "COMPUTERNAME", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS",
        "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES",
        "PROGRAMFILES(X86)", "PROGRAMW6432", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERDOMAIN",
        "USERNAME", "USERPROFILE", "WINDIR",
    }
    return {name: value for name, value in os.environ.items() if name.upper() in inherited}


async def request_approval(message: str) -> bool:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(Path(__file__).resolve()), "_approve",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        env=clean_subprocess_environment(),
    )
    try:
        await asyncio.wait_for(process.communicate(message.encode("utf-8")), APPROVAL_SECONDS)
        return process.returncode == 0
    except TimeoutError:
        return False
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def run_command(command: str, cwd: Path, timeout: int) -> dict:
    powershell = Path(win32api.GetSystemDirectory()) / "WindowsPowerShell/v1.0/powershell.exe"
    # Wait for an input byte before running the script so the parent can attach the job.
    script = (
        "if ([Console]::Read() -ne 89) { exit 1 }\n"
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
        "$ProgressPreference = 'SilentlyContinue'\n"
        "$ErrorActionPreference = 'Stop'\n"
        f"try {{ & {{\n{command}\n}}\n"
        "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n"
        "} catch { [Console]::Error.WriteLine($_.ToString()); exit 1 }"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    job = win32job.CreateJobObject(None, "")
    process = None
    output = bytearray()
    truncated = False
    timed_out = False
    try:
        job_settings = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        job_settings["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, job_settings)
        process = await asyncio.create_subprocess_exec(
            str(powershell), "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", encoded,
            cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
            env=clean_subprocess_environment(),
        )
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
        except pywintypes.error:
            raise ToolError("PowerShell could not be attached to the Windows job. The command was skipped.") from None
        process.stdin.write(b"Y")
        await process.stdin.drain()
        process.stdin.close()

        try:
            async with asyncio.timeout(timeout):
                while chunk := await process.stdout.read(4096):
                    remaining = OUTPUT_LIMIT - len(output)
                    output.extend(chunk[:remaining])
                    truncated |= len(chunk) > remaining
                await process.wait()
        except TimeoutError:
            timed_out = True
    finally:
        job.Close()
        if process and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    return {
        "status": "timed_out" if timed_out else "finished",
        "exit_code": None if timed_out else process.returncode,
        "output": output.decode("utf-8", errors="replace"),
        "truncated": truncated,
    }


def create_server(root: Path, mode: str, key_hash: bytes | None = None, *, extended: bool = False, auth_provider=None) -> FastMCP:
    if mode == "claude" and not key_hash:
        raise ValueError("The HTTP server requires a connector key.")
    label = "Claude / HTTPS" if mode == "claude" else "Local MCP connection"
    auth = auth_provider or (ClaudeKeyVerifier(key_hash) if key_hash else None)
    server = FastMCP(
        "PC MCP Bridge", version="1.0.0", auth=auth,
        lifespan=desktop_lifespan(PROJECT, root, clean_subprocess_environment()) if extended else None,
        middleware=[DesktopToolPolicy(root, get_entry_info, request_approval)] if extended else None,
        instructions="Files are relative to the shared folder. File writes and terminal actions require approval on the host PC. Ask the user to watch for the Windows prompt before invoking them.",
    )
    shell_lock = asyncio.Lock()
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=read_only)
    def list_files(folder: str = ".") -> dict:
        """List directories and files in a shared folder. Use '.' to list the root."""
        return scan_shared(root, folder, "", recursive=False)

    @server.tool(annotations=read_only)
    def find_files(query: Annotated[str, Field(min_length=1, max_length=200)], folder: str = ".") -> dict:
        """Find files and directories by a case-insensitive substring in their names."""
        return scan_shared(root, folder, query, recursive=True)

    @server.tool(annotations=read_only)
    def read_text_file(
        path: str,
        start_line: Annotated[int, Field(ge=1)] = 1,
        line_count: Annotated[int, Field(ge=1, le=500)] = 200,
    ) -> dict:
        """Read a range of lines from a UTF-8 or UTF-16 shared file up to 1 MiB."""
        return read_shared_text(root, path, start_line, line_count)

    @server.tool(annotations=read_only)
    def list_devices() -> dict:
        """List the Windows PC hosting this personal bridge."""
        return {"devices": [{"name": socket.gethostname(), "online": True, "platform": "Windows"}]}

    @server.tool(annotations=read_only)
    def who_am_i() -> dict:
        """Show the local bridge and its configured shared folder."""
        return {"service": "PC MCP Bridge", "connection": label, "shared_folder": str(root)}

    @server.tool(annotations=read_only)
    def get_usage_stats() -> dict:
        """Report the self-hosted bridge's tool quota."""
        return {"service": "PC MCP Bridge", "monthly_tool_call_limit": None}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))
    async def run_powershell(
        command: Annotated[str, Field(min_length=1, max_length=600)],
        folder: str = ".",
        timeout_seconds: Annotated[int, Field(ge=1, le=45)] = 20,
    ) -> dict:
        """Run PowerShell on the host when the person at the PC approves the exact command."""
        command = command.replace("\r\n", "\n")
        if (
            not command.strip()
            or len(command.split("\n")) > 12
            or any(len(line) > 120 for line in command.split("\n"))
            or any(char != "\n" and unicodedata.category(char)[0] in "CZ" and char != " " for char in command)
        ):
            raise ToolError("Use a visible command of at most 12 lines and 120 characters per line.")
        cwd, info = path_in_shared(root, folder)
        if not stat.S_ISDIR(info.st_mode):
            raise ToolError("Choose a working directory inside the shared folder.")
        if shell_lock.locked():
            raise ToolError("Another PowerShell request is active. Wait for it to finish.")
        async with shell_lock:
            message = (
                f"{label} requested PowerShell on this PC.\n\n"
                f"Working folder: {cwd}\nTime limit: {timeout_seconds} seconds\n\n"
                f"Command:\n{command}\n\nRun this exact command?"
            )
            if not await request_approval(message):
                return {"status": "not_approved"}
            cwd, info = path_in_shared(root, folder)
            if not stat.S_ISDIR(info.st_mode):
                raise ToolError("The working directory changed before execution.")
            return await run_command(command, cwd, timeout_seconds)

    return server


def initialize() -> None:
    SHARED.mkdir(exist_ok=True)
    get_entry_info(SHARED)
    try:
        with (SHARED / "bridge-test.txt").open("x", encoding="utf-8") as welcome:
            welcome.write("The PC MCP Bridge can read this file.\n")
    except FileExistsError:
        pass


def configured_shared_folder() -> Path:
    override = os.environ.get("PC_MCP_SHARED_FOLDER")
    if not override:
        get_entry_info(SHARED)
        return SHARED
    folder = Path(override)
    if not folder.is_absolute() or folder.drive.startswith("\\\\"):
        raise ValueError("Choose an absolute path on this PC, such as C:\\Projects\\Example.")
    folder = folder.resolve(strict=True)
    if PROJECT.is_relative_to(folder) or (folder.is_relative_to(PROJECT) and not folder.is_relative_to(SHARED)):
        raise ValueError("Choose the shared folder or a folder outside the bridge installation.")
    if not stat.S_ISDIR(get_entry_info(folder).st_mode):
        raise ValueError("Choose an existing folder.")
    return folder


def new_claude_key() -> None:
    KEY_HASH.parent.mkdir(exist_ok=True)
    get_entry_info(KEY_HASH.parent)
    key = secrets.token_urlsafe(32)
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=KEY_HASH.parent, delete=False) as handle:
        pending = Path(handle.name)
        handle.write(hashlib.sha256(key.encode("ascii")).hexdigest())
    try:
        pending.replace(KEY_HASH)
    finally:
        pending.unlink(missing_ok=True)
    pyperclip.copy(key)
    print("New Claude key copied to the Windows clipboard. Paste it into the Claude connector.")
    print("If the Claude server is running, restart it to use the new key.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("init", "new-claude-key", "pair-gemini", "stdio", "claude"))
    parser.add_argument("--public-url", help="The HTTPS origin for Gemini OAuth, with no /mcp path")
    args = parser.parse_args()
    if args.mode == "init":
        initialize()
    elif args.mode == "new-claude-key":
        new_claude_key()
    elif args.mode == "pair-gemini":
        enable_pairing(KEY_HASH.parent)
        print("One Gemini pairing enabled for five minutes. Approve the pairing prompt on this PC.")
    else:
        try:
            root = configured_shared_folder()
        except (OSError, ValueError, ToolError) as error:
            parser.error(str(error))
        if args.mode == "stdio":
            create_server(root, "stdio", extended=True).run(transport="stdio", show_banner=False)
        else:
            try:
                key_hash = bytes.fromhex(KEY_HASH.read_text(encoding="ascii"))
            except (OSError, ValueError):
                parser.error("Run 'bridge.py new-claude-key' before starting the Claude server.")
            if len(key_hash) != 32:
                parser.error("Create a new Claude key. The saved key hash is invalid.")
            auth = None
            if args.public_url:
                origin = urlsplit(args.public_url)
                if (origin.scheme != "https" or not origin.hostname or origin.path not in ("", "/")
                        or origin.query or origin.fragment or origin.username or origin.password):
                    parser.error("Use an HTTPS origin, such as https://machine.example.ts.net, with no /mcp path.")
                auth = GeminiAuthorization(args.public_url.rstrip("/"), KEY_HASH.parent, key_hash, request_approval)
            create_server(root, "claude", key_hash, extended=True, auth_provider=auth).run(
                transport="http", host="127.0.0.1", port=PORT, path="/mcp",
                stateless_http=True, json_response=True, show_banner=False,
            )


if __name__ == "__main__":
    main()
