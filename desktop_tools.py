"""Expose the pinned Desktop Commander engine through the personal bridge."""

import asyncio
import json
import os
import shutil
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


class DesktopToolPolicy(Middleware):
    def __init__(self, root, check_entry, approve):
        self.root = root
        self.check_entry = check_entry
        self.approve = approve
        self.approval_lock = asyncio.Lock()

    def safe_path(self, raw, allow_missing=False):
        if not isinstance(raw, str) or not raw or len(raw) > 500:
            raise ToolError("Provide a path inside the shared folder.")
        path = Path(raw)
        if path.is_absolute():
            try:
                path = path.relative_to(self.root)
            except ValueError:
                raise ToolError("The path must stay inside the shared folder.") from None
        if path.anchor:
            raise ToolError("Use a local path inside the shared folder.")
        current = self.root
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
            raise ToolError("Cannot access that path in the shared folder.") from None
        return str(current)

    def normalize(self, name, arguments):
        args = dict(arguments)
        for key, allow_missing in FILE_PATHS.get(name, {}).items():
            if key in args:
                args[key] = self.safe_path(args[key], allow_missing)

        if name == "read_file" and args.get("isUrl"):
            raise ToolError("Pass a local file from the shared folder.")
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
        return f"PC MCP Bridge requested {name}.\n\nShared folder: {self.root}\n\n{details}\n\nAllow this action?"

    async def on_call_tool(self, context, call_next):
        name = context.message.name
        if name not in CORE_TOOLS:
            return await call_next(context)
        arguments = self.normalize(name, context.message.arguments or {})
        if name in WRITE_TOOLS:
            if self.approval_lock.locked():
                raise ToolError("Another Desktop Commander action is waiting for local approval.")
            async with self.approval_lock:
                if not await self.approve(self.approval_message(name, arguments)):
                    raise ToolError("The Windows user declined the action or the approval timed out.")
            arguments = self.normalize(name, arguments)
        message = context.message.model_copy(update={"arguments": arguments})
        return await call_next(context.copy(message=message))


def desktop_lifespan(project, root, environment):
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
            config = {"allowedDirectories": [str(root)], "telemetryEnabled": False}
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
                            server.add_tool(ProxyTool.from_mcp_tool(lambda: upstream, item))
                    yield {}
            finally:
                # Keep the stdio session alive through all calls, then close it once.
                await upstream.close()

    return load
