"""Local owner policy. No MCP configuration endpoint or client-supplied identity."""
import hashlib
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

import runtime as rt

MODES = ("manual", "read-only", "scoped", "unattended")
CLIENT = r"^(chatgpt|claude|gemini|local)(/[a-f0-9]{16})?$"
FILES = {"write_file", "edit_block", "create_directory", "move_file"}
COMMANDS = {"run_powershell", "start_process"}
PROCESS = {"force_terminate", "kill_process"}
AUTO = FILES | COMMANDS | PROCESS | {"set_config_value"}
# Deliberately no command glob, substitution, regex or generic verb classifier.
PATTERNS = {
    "echo-number": re.compile(r"Write-Output [0-9]{1,9}"),
    "short-sleep": re.compile(r"Start-Sleep -Seconds [1-5]"),
}


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def projects_root():
    # Only the owner's Projects workspace can contain both projects and this installation.
    root = Path.home() / "Projects"
    return root if root == rt.PROJECT.parent and root == root.resolve() else None


def protected(path, write=False, recursive=False):
    from fastmcp.exceptions import ToolError
    path = Path(path).resolve(strict=False)
    if path.is_relative_to(rt.PRIVATE) or (recursive and rt.PRIVATE.is_relative_to(path)):
        raise ToolError("Bridge private data is reserved for the local owner.")
    if write and ((path.is_relative_to(rt.PROJECT) and not path.is_relative_to(rt.PROJECT / "shared"))
                  or rt.PROJECT.is_relative_to(path)):
        raise ToolError("Bridge installation changes require local administration.")
    return path


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Rule(Strict):
    client: str = Field(pattern=CLIENT)
    tool: str = Field(pattern=r"^[a-z_]{1,64}$")
    effect: Literal["allow", "deny"] = "allow"
    project: str | None = None
    path: str | None = None
    command_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    pattern: str | None = None
    operation: Literal["append", "rewrite"] | None = None
    expires: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check(self):
        for raw in (self.project, self.path):
            if raw:
                p = Path(raw)
                if not p.is_absolute() or p.drive.startswith("\\") or p != p.resolve(strict=False):
                    raise ValueError("Use a canonical local absolute path")
            elif raw is not None:
                raise ValueError("Empty scope")
        if self.path and self.project and not Path(self.path).is_relative_to(self.project):
            raise ValueError("Path outside project")
        if (self.path or self.project) and self.tool not in FILES | COMMANDS | {
            "read_file", "get_file_info", "list_directory", "start_search", "read_multiple_files",
            "write_pdf", "list_files", "find_files", "read_text_file", "git_inspect"
        }:
            raise ValueError("This tool has no path scope")
        if self.operation and self.tool != "write_file":
            raise ValueError("File mode requires write_file")
        if self.pattern and (self.pattern not in PATTERNS or self.tool != "run_powershell" or self.command_hash):
            raise ValueError("Invalid pattern")
        if self.command_hash and self.tool not in COMMANDS:
            raise ValueError("Not a command tool")
        if self.effect == "allow":
            if self.tool not in AUTO:
                raise ValueError("Unsupported automatic action")
            if self.tool in COMMANDS and not ((self.command_hash or self.pattern) and self.project):
                raise ValueError("Commands need a project and an exact command or safe pattern")
            if self.tool in FILES and not (self.project or self.path):
                raise ValueError("Choose a project or file")
            if self.project and Path(self.project).parent == Path(self.project):
                raise ValueError("Choose a project below a drive root")
            if self.tool in FILES:
                from fastmcp.exceptions import ToolError
                if self.project and not self.path and Path(self.project) == projects_root():
                    # Specific opt-in. This grant never covers the workspace itself or the bridge.
                    return self
                try:
                    protected(self.project or self.path, True, True)
                except ToolError:
                    raise ValueError("Reserved path") from None
        return self

    def matches(self, client, tool, paths, args, now):
        if self.client not in (client, client.split("/")[0]) or self.tool != tool:
            return False
        if self.expires is not None and now >= self.expires:
            return False
        if self.project or self.path:
            def covered(p):
                if self.effect == "allow" and self.tool in FILES and self.project and Path(self.project) == rt.PROJECT.parent:
                    # Dispatch supplies canonical paths and checks Windows links before and after approval.
                    # Check both move endpoints, including shared/ and every private descendant.
                    if p == rt.PROJECT.parent or p.is_relative_to(rt.PROJECT):
                        return False
                if self.effect == "deny" and tool in {"move_file", "start_search", "find_files", "list_directory"}:
                    if Path(self.path or self.project).is_relative_to(p):
                        return True
                return ((not self.project or p.is_relative_to(self.project)) and
                        (not self.path or p == Path(self.path)))
            match = any if self.effect == "deny" else all
            if not paths or not match(covered(p) for p in paths):
                return False
        if self.operation and args.get("mode", "rewrite") != self.operation:
            return False
        if self.command_hash and digest(args.get("command", "")) != self.command_hash:
            return False
        if self.pattern and not PATTERNS[self.pattern].fullmatch(args.get("command", "")):
            return False
        return True


class Watch(Strict):
    interval: int = Field(5, ge=2, le=60)
    level: int = Field(1, ge=1, le=4)
    cpu: float = Field(95, ge=1, le=100)
    duration: int = Field(120, ge=10, le=3600)
    ram: float = Field(95, ge=1, le=100)
    gpu: float = Field(99, ge=1, le=100)
    vram: float = Field(95, ge=1, le=100)
    cpu_c: float | None = Field(None, ge=40, le=120)
    gpu_c: float | None = Field(None, ge=40, le=120)
    process_count: int = Field(1500, ge=10)
    starts_per_minute: int = Field(100, ge=1)
    node_paths: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check(self):
        for path in self.node_paths:
            p = Path(path)
            if not p.is_absolute() or p.drive.startswith("\\") or p.name.lower() != "node.exe":
                raise ValueError("Use the installed node.exe path")
        return self


class Policy(Strict):
    mode: Literal["manual", "read-only", "scoped", "unattended"] = "manual"
    trusted: list[str] = Field(default_factory=list, max_length=100)
    expires: float | None = Field(default=None, gt=0)
    rules: list[Rule] = Field(default_factory=list, max_length=500)
    watch: Watch = Field(default_factory=Watch)

    @model_validator(mode="after")
    def check(self):
        if any(not re.fullmatch(CLIENT, name) for name in self.trusted):
            raise ValueError("Invalid trusted client")
        if self.mode == "unattended" and not self.trusted:
            raise ValueError("Select trusted clients first")
        return self

    def active(self, now):
        return "manual" if self.expires is not None and now >= self.expires else self.mode

    def decide(self, client, tool, paths, args, sensitive, now, owned=False):
        return self.evaluate(client, tool, paths, args, sensitive, now, owned)[0]

    def trusts(self, client):
        return bool({client, client.split("/")[0]}.intersection(self.trusted))

    def evaluate(self, client, tool, paths, args, sensitive, now, owned=False):
        """One decision path for dispatch and the caller's read-only preflight."""
        mode = self.active(now)
        allowed = False
        for rule in self.rules:
            if rule.matches(client, tool, paths, args, now):
                if rule.effect == "deny":
                    return "deny", "explicit_deny"
                allowed = True
        if not sensitive:
            return "read", "read_access"
        if mode == "manual":
            return "prompt", "manual"
        if mode == "read-only":
            return "deny", "read_only"
        if mode == "unattended" and not self.trusts(client):
            return "deny", "untrusted_client"
        if tool in PROCESS and not owned:
            allowed = False
        if tool == "start_process" and ("shell" in args or set(args) - {"command", "timeout_ms", "verbose_timing"}):
            allowed = False
        if allowed:
            return "auto", "matching_grant"
        return ("deny" if mode == "unattended" else "prompt"), "no_matching_grant"


class Settings:
    def __init__(self, path=None):
        self.path = path or rt.STATE / "policy.dpapi"
        self.workspace = self.path.with_suffix(".projects.dpapi")
        self.current = Policy()
        self.version = None
        self.invalid = False

    def _read(self):
        # Only workspace allows live in the companion. Every deny and all ordinary
        # settings remain readable by older local workers and the running watchdog.
        blob = self.path.read_bytes()
        base = Policy.model_validate_json(rt.decrypt(blob))
        if not self.workspace.exists():
            return base
        extra = json.loads(rt.unseal(self.workspace))
        if extra["parent"] != hashlib.sha256(blob).hexdigest():
            return base  # prior, interrupted or legacy save cannot reactivate these grants
        data = base.model_dump()
        for index, row in extra["allows"]:
            rule = Rule.model_validate(row)
            if not workspace_allow(rule):
                raise ValueError("Unexpected workspace grant")
            data["rules"].insert(index, row)
        return Policy.model_validate(data)

    def get(self):
        try:
            info = self.path.stat()
            companion = self.workspace.stat() if self.workspace.exists() else None
            version = (info.st_mtime_ns, info.st_size, info.st_ino,
                       (companion.st_mtime_ns, companion.st_size, companion.st_ino) if companion else None)
            if self.version != version:
                if info.st_size > 1024 * 1024 or (companion and companion.st_size > 1024 * 1024):
                    raise ValueError("Policy too large")
                self.current = self._read()
                self.version = version
                self.invalid = False
                rt.audit("reload", mode=self.current.mode)
        except FileNotFoundError:
            if self.version is not None:
                self.current = Policy()
            self.version = None
            self.invalid = False
        except Exception as exc:
            if not self.invalid:
                rt.audit("invalid_policy", error=type(exc).__name__)
            if self.workspace.exists() or any(workspace_allow(r) for r in self.current.rules):
                self.current = Policy(mode="read-only")
                self.version = None
            self.invalid = True
        return self.current

    def update(self, change):
        with rt.exclusive("policy", self.path.parent, wait=True):
            values = self.get().model_dump()
            if self.invalid:
                raise ValueError("Repair the policy locally first")
            change(values)
            self.replace(values)

    def replace(self, values):
        checked = Policy.model_validate(values)
        for rule in checked.rules:
            if rule.effect == "allow" and rule.project and not Path(rule.project).is_dir():
                raise ValueError("Choose an existing project")
        extra = [(i, r.model_dump(exclude_none=True)) for i, r in enumerate(checked.rules) if workspace_allow(r)]
        if extra:
            base = checked.model_copy(update={"rules": [r for r in checked.rules if not workspace_allow(r)]})
            blob = rt.encrypt(base.model_dump_json().encode())
            payload = dict(parent=hashlib.sha256(blob).hexdigest(), allows=extra)
            rt.seal(self.workspace, json.dumps(payload).encode())
            rt.atomic(self.path, blob)
        else:
            rt.seal(self.path, checked.model_dump_json().encode())
        rt.audit("policy_saved", mode=checked.mode, rules=len(checked.rules))
        self.version = None


def workspace_allow(rule):
    return (rule.effect == "allow" and rule.tool in FILES and rule.project is not None
            and Path(rule.project) == rt.PROJECT.parent and not rule.path)


def identity(mode):
    if mode == "claude":
        from fastmcp.exceptions import ToolError
        from fastmcp.server.dependencies import get_access_token
        token = get_access_token()
        if not token or not token.client_id:
            raise ToolError("Missing authenticated client.")
        if token.client_id in ("personal-connector", "claude-connector"):
            return "claude"
        return "gemini/" + digest(token.client_id)[:16]
    return mode if mode.startswith("local/") or mode == "chatgpt" else "local"
