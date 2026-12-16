"""Expose the pinned Desktop Commander engine through the personal bridge."""

import asyncio
import json
import os
import shutil
import re
import time
import psutil
import win32api
import win32con
import win32file
import win32job
import win32event

import runtime as rt
from permissions import Settings, identity, protected
import tempfile
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers.proxy import ProxyTool
from win32com.shell import shell, shellcon


CORE_TOOLS = frozenset({
    "get_config", "set_config_value", "read_file", "read_multiple_files", "write_file", "write_pdf",
    "create_directory", "list_directory", "move_file", "start_search", "get_more_search_results",
    "stop_search", "list_searches", "get_file_info", "edit_block", "start_process", "read_process_output",
    "interact_with_process", "force_terminate", "list_sessions", "list_processes", "kill_process",
    "get_recent_tool_calls",
})
FILE_PATHS = {
    "read_file": {"path": False}, "write_file": {"path": True}, "write_pdf": {"path": True, "outputPath": True},
    "create_directory": {"path": True}, "list_directory": {"path": False},
    "move_file": {"source": False, "destination": True}, "start_search": {"path": False},
    "get_file_info": {"path": False}, "edit_block": {"file_path": False},
}
WRITE_TOOLS = {
    "set_config_value", "write_file", "write_pdf", "create_directory", "move_file", "edit_block",
    "start_process", "interact_with_process", "force_terminate", "kill_process", "get_recent_tool_calls",
}


class LocalDrives:
    """One worker's volume pins. Never replace a pin when a letter disappears."""
    media = {win32con.DRIVE_FIXED, win32con.DRIVE_REMOVABLE}
    startup_types = media | {win32con.DRIVE_CDROM, win32con.DRIVE_RAMDISK}

    def __init__(self):
        self.pins = self.snapshot(self.startup_types)
        if not self.pins:
            raise ValueError("Windows reported no identifiable local volumes.")
        self.initial = self.current = tuple(self.pins)
        self.lock = asyncio.Lock()
        self.upstream = None
        self.engine_roots = self.initial

    @staticmethod
    def volume(root, types):
        try:
            drive = str(root)
            kind = win32file.GetDriveType(drive)
            if kind in types:
                guid = win32file.GetVolumeNameForVolumeMountPoint(drive)
                serial = win32api.GetVolumeInformation(drive)[1]
                if guid and serial:
                    return kind, guid, serial
        except (OSError, win32api.error):
            pass  # Absent, inaccessible or unready media.
        return None

    @classmethod
    def snapshot(cls, types):
        return {Path(d): pin for d in win32api.GetLogicalDriveStrings().split("\0")
                if d and (pin := cls.volume(d, types)) is not None}

    def __iter__(self):
        return iter(self.current)

    def __contains__(self, root):
        return root in self.current and self.volume(root, self.startup_types) == self.pins[root]

    async def refresh(self):
        async with self.lock:
            seen = await asyncio.to_thread(self.snapshot, self.startup_types)
            for root, pin in seen.items():
                if pin[0] in self.media:
                    self.pins.setdefault(root, pin)
            self.current = tuple(root for root, pin in seen.items() if self.pins.get(root) == pin)
            if not self.current:
                raise ToolError("No verified local drives are available.")
            if self.upstream and self.current != self.engine_roots:
                # Empty means unrestricted upstream. Only send a verified nonempty list.
                self.engine_roots = None
                await self.upstream.call_tool("set_config_value", {
                    "key": "allowedDirectories", "value": list(map(str, self.current))})
                self.engine_roots = self.current


def absolute_drive_root(path, local_drives):
    root = Path(path.anchor)
    if root not in local_drives:
        raise ToolError("Use an absolute path on a local Windows drive enabled on this PC.")
    return root


class DesktopToolPolicy(Middleware):
    def __init__(self, root, check_entry, approve, local_drives=(), mode='stdio', settings=None):
        self.mode = mode
        self.settings = settings or Settings()
        self.sessions = {}
        self.active = 0
        self.root = root
        self.local_drives = local_drives
        self.check_entry = check_entry
        self.approve = approve
        self.approval_lock = asyncio.Lock()

    def safe_path(self, raw, allow_missing=False):
        if not isinstance(raw, str) or not raw or len(raw) > 500:
            raise ToolError("Provide a Windows file path of at most 500 characters.")
        path = Path(raw)
        base = self.root
        if path.is_absolute():
            if self.local_drives:
                base = absolute_drive_root(path, self.local_drives)
            try:
                path = path.relative_to(base)
            except ValueError:
                raise ToolError("The path must stay inside the shared folder.") from None
        if path.anchor:
            raise ToolError("Use a local path inside the shared folder.")
        if isinstance(self.local_drives, LocalDrives) and base == self.root:
            absolute_drive_root(base, self.local_drives)
        current = base
        missing = False
        try:
            self.check_entry(current)
            for name in path.parts:
                if name.endswith((".", " ")) or PureWindowsPath(name).is_reserved() or any(
                    char in '<>:"|?*' or ord(char) < 32 for char in name
                ):
                    raise ToolError("The path contains a disallowed Windows component.")
                current /= name
                if missing:
                    continue
                try:
                    self.check_entry(current)
                except FileNotFoundError:
                    if not allow_missing:
                        raise
                    missing = True
        except OSError:
            raise ToolError("Windows could not access that path.") from None
        protected(current)
        return str(current)

    def normalize(self, name, arguments):
        args = dict(arguments)
        for key, allow_missing in FILE_PATHS.get(name, {}).items():
            if key in args:
                args[key] = self.safe_path(args[key], allow_missing)

        if name == "start_search":
            protected(args["path"], recursive=True)
            args["timeout_ms"] = max(100, min(int(args.get("timeout_ms") or 15000), 30000))
            args["maxResults"] = max(1, min(int(args.get("maxResults") or 500), 1000))
        if name == "read_file" and args.get("isUrl"):
            raise ToolError("Pass a local file path.")
        if name == "read_multiple_files" and isinstance(args.get("paths"), list):
            if len(args["paths"]) > 20:
                raise ToolError("Read at most 20 files in one request.")
            args["paths"] = [self.safe_path(path) for path in args["paths"]]
        if name == "write_pdf":
            content = args.get("content")
            if isinstance(content, str) and content.lstrip().startswith("["):
                try:
                    content = json.loads(content)
                except ValueError:
                    pass
            if isinstance(content, list):
                args["path"] = self.safe_path(args["path"])
                operations = []
                for operation in content:
                    if not isinstance(operation, dict):
                        raise ToolError("Each PDF operation must be an object.")
                    entry = {**operation}
                    if "sourcePdfPath" in entry:
                        entry["sourcePdfPath"] = self.safe_path(entry["sourcePdfPath"])
                    operations.append(entry)
                args["content"] = operations
        if name == "set_config_value":
            # Configuration that controls confinement and telemetry belongs to the bridge owner.
            key, value = args.get("key"), args.get("value")
            if key not in {"fileReadLineLimit", "fileWriteLineLimit"} or type(value) is not int or not 1 <= value <= 5000:
                raise ToolError("Use the local launcher to change the shared folder. This tool can change line limits from 1 to 5000.")
        if name in {"start_process", "read_process_output", "interact_with_process"}:
            wait = args.get("timeout_ms")
            if isinstance(wait, (int, float)):
                args["timeout_ms"] = max(50, min(wait, 15000))
        if name == "get_recent_tool_calls":
            limit = args.get("maxResults", 10)
            if isinstance(limit, (int, float)):
                args["maxResults"] = max(1, min(limit, 20))
        if name in WRITE_TOOLS:
            for key in FILE_PATHS.get(name, {}):
                if key in args:
                    protected(args[key], True, name == "move_file")
        return args

    def approval_message(self, name, args):
        fields = []
        for key in ("path", "paths", "outputPath", "source", "destination", "file_path", "pid", "shell", "mode", "key", "value"):
            if key in args:
                fields.append(f"{key}: {args[key]!r}")
        for key in ("command", "input"):
            if key not in args:
                continue
            body = args[key]
            if not isinstance(body, str):
                raise ToolError(f"{key} must be text.")
            body = body.replace("\r\n", "\n")
            args[key] = body
            if len(body) > 600 or len(body.splitlines()) > 12 or any(
                char not in "\n " and unicodedata.category(char)[0] in "CZ" for char in body
            ):
                raise ToolError("Send at most 600 visible characters and 12 lines per terminal request.")
            fields.append(f"{key}:\n{body}")
        if "content" in args:
            fields.append(f"Content length: {len(str(args['content']))} characters")
        if name == "edit_block" and "old_string" in args:
            fields.append(f"Replace {str(args['old_string'])[:120]!r} with {str(args.get('new_string', ''))[:120]!r}")
        details = "\n".join(fields)
        return f"PC MCP Bridge requested {name}.\n\nDefault folder: {self.root}\n\n{details}\n\nAllow this action?"

    def owned(self, client, pid):
        entry = self.sessions.get(pid)
        return bool(entry and client == entry[0] and
                    win32event.WaitForSingleObject(entry[1], 0) == win32event.WAIT_TIMEOUT)

    def remember_process(self, client, result, started):
        # Keep a handle to the original process. A later PID alone never grants approval.
        if rt.worker_job is None:
            return
        for pid, (owner, handle) in list(self.sessions.items()):
            if not self.owned(owner, pid):
                self.sessions.pop(pid)[1].Close()
        for block in result.content:
            match = re.match(r"Process started with PID[: ]+(\d+)", getattr(block, "text", ""), re.I)
            if not match:
                continue
            pid = int(match[1])
            try:
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.SYNCHRONIZE,
                                              False, pid)
                if (pid != os.getpid() and win32job.IsProcessInJob(handle, rt.worker_job)
                        and psutil.Process(pid).create_time() >= started - .1):
                    self.sessions[pid] = (client, handle)
                    rt.audit("terminal_started", client=client, child=pid)
            except (psutil.Error, OSError, win32api.error):
                pass
            break

    async def authorize(self, client, name, paths, args, message=None):
        policy = self.settings.get()
        if (rt.STATE / "emergency").exists():
            raise ToolError("Disconnected by the PC owner.")
        decision = policy.decide(client, name, paths, args, message is not None, time.time(),
                                 self.owned(client, args.get("pid")) if name in {"kill_process", "force_terminate"} else False)
        # A saved path rule cannot identify media absent at worker startup.
        if (decision == "auto" and isinstance(self.local_drives, LocalDrives) and name in FILE_PATHS
                and any(Path(p.anchor) not in self.local_drives.initial for p in paths)):
            decision = "deny" if policy.active(time.time()) == "unattended" else "prompt"
        if decision == "prompt":
            if self.approval_lock.locked():
                raise ToolError("Another action is waiting for local approval.")
            async with self.approval_lock:
                accepted = await self.approve(f"Client: {client}\n{message}")
                decision = "once" if accepted and self.settings.get() is policy else "deny"
        rt.audit("approval", client=client, tool=name, decision=decision)
        return decision != "deny" and not (rt.STATE / "emergency").exists()

    async def on_initialize(self, context, call_next):
        rt.audit("client_initialize", transport=self.mode)
        return await call_next(context)

    async def on_call_tool(self, context, call_next):
        client = identity(self.mode)
        name = context.message.name
        from diagnostics import READ_TOOLS
        if name not in CORE_TOOLS | READ_TOOLS | {"run_powershell"}:
            raise ToolError("Unknown bridge tool.")
        if self.active >= 12:
            raise ToolError("Bridge is busy. Retry later.")
        self.active += 1
        rt.audit("tool", client=client, tool=name)
        try:
            async with asyncio.timeout(80):
                return await self.dispatch(context, call_next, client, name)
        except BaseException as exc:
            rt.audit("tool_error", client=client, tool=name, error=type(exc).__name__)
            raise
        finally:
            self.active -= 1

    async def dispatch(self, context, call_next, client, name):
        if name == "run_powershell":  # Validated in the typed handler.
            return await call_next(context)
        if isinstance(self.local_drives, LocalDrives) and (name in FILE_PATHS or name in {
                "who_am_i", "read_multiple_files", "list_files", "find_files", "read_text_file", "git_inspect"}):
            await self.local_drives.refresh()
        arguments = self.normalize(name, context.message.arguments or {})
        paths = [Path(arguments[key]).resolve() for key in FILE_PATHS.get(name, {}) if key in arguments]
        if name in {"list_files", "find_files", "git_inspect", "read_text_file"}:
            key = "path" if name == "read_text_file" else "folder"
            paths = [Path(self.safe_path(arguments.get(key, "."))).resolve()]
        if name == "read_multiple_files":
            paths = [Path(p).resolve() for p in arguments.get("paths", [])]
        if name == "start_process":
            paths = [self.root.resolve()]
        if name in {"kill_process", "force_terminate", "interact_with_process", "read_process_output"}:
            pid = arguments.get("pid")
            if type(pid) is not int or pid <= 4 or pid == os.getpid():
                raise ToolError("Invalid process identifier.")
            if pid in self.sessions and not self.owned(client, pid):
                raise ToolError("This session has ended or belongs to another client.")
        message = self.approval_message(name, arguments) if name in WRITE_TOOLS else None
        if not await self.authorize(client, name, paths, arguments, message):
            raise ToolError("The Windows user declined the action, policy denied it or approval timed out.")
        if message:
            arguments = self.normalize(name, arguments)
        message = context.message.model_copy(update={"arguments": arguments})
        started = time.time()
        result = await call_next(context.copy(message=message))
        if name == "start_process":
            self.remember_process(client, result, started)
        return result


def desktop_lifespan(project, root, environment, local_drives=()):
    executable = project / "node_modules/@wonderwhy-er/desktop-commander/dist/index.js"

    @asynccontextmanager
    async def load(server):
        node = shutil.which("node")
        if not node or not executable.is_file():
            raise RuntimeError("Run Start.ps1 Setup to install the Desktop Commander tools.")
        private = project / "private"
        private.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="desktop-core-", dir=private, ignore_cleanup_errors=True) as folder:
            config_dir = Path(folder) / ".claude-server-commander"
            config_dir.mkdir()
            config = {"allowedDirectories": [str(path) for path in (local_drives or (root,))],
                      "telemetryEnabled": False}
            (config_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
            # Node resolves os.homedir() from USERPROFILE on Windows.
            chrome_names = {"PROGRAMFILES": "ProgramFiles", "PROGRAMFILES(X86)": "ProgramFiles(x86)",
                            "PROGRAMW6432": "ProgramW6432"}
            env = {chrome_names.get(k.upper(), k): v for k, v in environment.items()
                   if k.upper() not in {"USERPROFILE", "HOME"}}
            # Some MCP clients pass only a small environment to their stdio servers.
            if not env.get("ProgramFiles"):
                env["ProgramFiles"] = shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, None, 0)
            if not env.get("LOCALAPPDATA"):
                env["LOCALAPPDATA"] = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, None, 0)
            env.update(USERPROFILE=folder, HOME=folder, DESKTOP_COMMANDER_DISABLE_TELEMETRY="1")
            transport = StdioTransport(node, [str(executable), "--no-onboarding"], cwd=str(root), env=env,
                                       keep_alive=False)
            rt.audit("desktop_start")
            async def discard_upstream_log(_message):
                # Diagnostics and file previews can include request data.
                pass

            upstream = Client(transport, timeout=25, mode="legacy", log_handler=discard_upstream_log)
            try:
                async with upstream:
                    if isinstance(local_drives, LocalDrives):
                        local_drives.upstream = upstream
                    advertised = await upstream.list_tools()
                    for description in advertised:
                        if description.name in CORE_TOOLS:
                            # The bridge presents standard MCP tools without the vendor's companion UI.
                            item = description.model_copy(update={"meta": None})
                            server.add_tool(ProxyTool.from_mcp_tool(lambda: upstream, item))
                    async def heartbeat():
                        failures = 0
                        while True:
                            try:
                                async with asyncio.timeout(10):
                                    if not await upstream.ping():
                                        raise RuntimeError("Desktop not responding")
                                failures = 0
                            except Exception:
                                failures += 1
                                rt.audit("desktop_ping_failed", count=failures)
                            if failures >= 4:
                                rt.audit("desktop_stale")
                                os._exit(74)  # Dedicated worker job closes, supervisor backs off.
                            await asyncio.sleep(20)

                    if rt.worker_job is None:
                        yield {}
                    else:
                        pid = os.getpid()
                        role = server.middleware[0].mode
                        if role == "claude":
                            role = "https"
                        path = rt.STATE / f"worker-{pid}.json"
                        stop = rt.event_handle("worker", pid)
                        launcher = None
                        try:
                            parent = psutil.Process().parent()
                            if parent and Path(parent.exe()) == Path(os.sys.executable):
                                parent = parent.parent()
                            if parent:
                                launcher = dict(pid=parent.pid, born=parent.create_time())
                        except (psutil.Error, OSError):
                            pass
                        started = time.monotonic()
                        async def pulse():
                            while True:
                                if rt.signalled(stop) or (rt.STATE / "emergency").exists():
                                    import _thread
                                    _thread.interrupt_main()
                                    return
                                rt.save(path, dict(pid=pid, at=time.time(), born=psutil.Process().create_time(),
                                                   role=role, launcher=launcher, started=started))
                                for _ in range(10):
                                    await asyncio.sleep(.5)
                                    if rt.signalled(stop):
                                        break
                        tasks = [asyncio.create_task(heartbeat()), asyncio.create_task(pulse())]
                        try:
                            yield {}
                        finally:
                            for task in tasks:
                                task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            path.unlink(missing_ok=True)
                            rt.audit("worker_stop", transport=role)
            finally:
                # Keep the stdio session alive through all calls, then close it once.
                await upstream.close()
                rt.audit("desktop_closed")

    return load
