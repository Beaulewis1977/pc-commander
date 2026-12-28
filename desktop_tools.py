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
import win32job
import win32event

import runtime as rt
import folder_grants
import folder_tools
from permissions import Settings, identity, protected
import tempfile
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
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
                    real = protected(args[key], True, name == "move_file")
                    if real != Path(args[key]):
                        raise ToolError("Use long paths without aliases.")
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
        if (decision == "auto" and name in {"run_powershell", "start_process", "interact_with_process",
                                            "kill_process", "force_terminate", "set_config_value"}
                and any(g.active(time.time()) for g in folder_grants.load(client))):
            decision = "prompt" if policy.active(time.time()) == "scoped" else "deny"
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
        if name not in CORE_TOOLS | READ_TOOLS | folder_tools.NATIVE.keys() | {"run_powershell"}:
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
        if name == "run_powershell" or name in folder_tools.NATIVE:  # Validated in the typed handler.
            return await call_next(context)
        arguments = self.normalize(name, context.message.arguments or {})
        paths = [Path(arguments[key]).resolve() for key in FILE_PATHS.get(name, {}) if key in arguments]
        if name in WRITE_TOOLS and paths:
            for grant in folder_grants.load(client):
                if any(p.is_relative_to(grant.root) or
                       (name == "move_file" and Path(grant.root).is_relative_to(p)) for p in paths):
                    if name not in folder_tools.EXISTING:
                        raise ToolError("This operation is not available in the granted folder.")
                    return await folder_tools.execute(self, client, name, arguments)
            if "expected_sha256" in arguments:
                raise ToolError("Hash-checked writes require a folder grant.")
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
        if name == "move_file":
            # The upstream implementation can replace a destination or copy then
            # delete across volumes. Windows rename is a single no-clobber move.
            try:
                os.rename(arguments["source"], arguments["destination"])
            except OSError:
                raise ToolError("Choose an unused destination on the same volume.") from None
            return ToolResult(content="Moved without overwriting.")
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
                    advertised = await upstream.list_tools()
                    for description in advertised:
                        if description.name in CORE_TOOLS:
                            # The bridge presents standard MCP tools without the vendor's companion UI.
                            item = description.model_copy(update={"meta": None})
                            if item.name in ("write_file", "edit_block"):
                                item.input_schema["properties"]["expected_sha256"] = {
                                    "type": "string", "pattern": "^[a-fA-F0-9]{64}$",
                                    "description": "Required for existing files under a temporary folder grant."}
                                item.description += " In a folder grant use exact UTF-8 text and supply expected_sha256 for existing files."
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
