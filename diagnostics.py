"""Bounded diagnostics. Never return raw logs, argv, environment or policy rules."""
import time
from pathlib import Path
from typing import Literal

from fastmcp.exceptions import ToolError
import runtime as rt
import folder_grants
from permissions import MODES, identity, protected

READ_TOOLS = {"list_files", "find_files", "read_text_file", "list_devices", "who_am_i", "get_usage_stats",
              "bridge_status", "system_health", "process_tree", "resource_history", "watchdog_status",
              "bridge_events", "git_inspect"}


def snapshot():
    info = rt.read(rt.STATE / "sample.json", {})
    info["age_seconds"] = int(time.time() - info["at"]) if "at" in info else None
    return info


def register(server, policy, annotations):
    @server.tool(annotations=annotations)
    def bridge_status() -> dict:
        """Connector readiness, client identity, mode and this client's active folder grants (Unix expiry)."""
        settings = policy.settings.get()
        client = identity(policy.mode)
        now = time.time()
        status = rt.status()
        grants = []
        if settings.active(now) == "scoped" and not policy.settings.invalid and not status["disconnected"]:
            grants = [g.model_dump(include={"root", "trees", "files", "new_extensions", "expires"})
                      for g in folder_grants.load(client) if g.active(now)]
        return {**status, "client": client, "modes": list(MODES), "folder_grants": grants,
                "mode": settings.active(now), "expires": settings.expires,
                "invalid_update": policy.settings.invalid}

    @server.tool(annotations=annotations)
    def system_health() -> dict:
        """Cached CPU, GPU, temperature, memory, process count, warnings and busiest processes."""
        info = snapshot()
        info.pop("processes", None)
        return info

    @server.tool(annotations=annotations)
    def process_tree(pid: int = 0, limit: int = 40) -> dict:
        """Busiest processes or a PID, its ancestors and descendants. No command lines."""
        info = snapshot()
        rows = info.get("processes", [])
        if pid:
            index = {p["pid"]: p for p in rows}
            chain = []
            cursor = pid
            while cursor in index and cursor not in chain:
                chain.append(cursor)
                cursor = index[cursor]["parent"]
            children = {pid}
            for _ in range(24):
                more = {p["pid"] for p in rows if p["parent"] in children}
                if more <= children:
                    break
                children.update(more)
            rows = [index[k] for k in chain] + [p for p in rows if p["pid"] in children - {pid}]
        return {"age_seconds": info["age_seconds"], "rows": rows[:max(1, min(200, limit))]}

    @server.tool(annotations=annotations)
    def resource_history(minutes: int = 10) -> dict:
        """Up to ten minutes of sampled system utilization, including sustained CPU time."""
        since = time.time() - 60 * min(10, max(1, minutes))
        return {"samples": [r for r in rt.read(rt.STATE / "history.json", []) if r["at"] >= since]}

    @server.tool(annotations=annotations)
    def watchdog_status() -> dict:
        """Watchdog heartbeat, warnings, protection level and recent interventions."""
        info = snapshot()
        return {"age_seconds": info["age_seconds"], "level": policy.settings.get().watch.level,
                "warnings": info.get("warnings", []),
                "actions": rt.recent(20, ("intervention", "intervention_failed", "abandoned_cleanup"))}

    @server.tool(annotations=annotations)
    def bridge_events(limit: int = 20) -> dict:
        """Recent structured bridge events without arguments, command lines or contents."""
        return {"events": rt.recent(min(100, max(1, limit)))}

    @server.tool(annotations=annotations)
    def git_inspect(folder: str = ".", operation: Literal["status", "head", "branches"] = "status") -> dict:
        """Read Git metadata in an ordinary checkout using libgit2, without shell commands or hooks."""
        import pygit2
        path = Path(policy.safe_path(folder))
        protected(path, recursive=True)
        try:
            dot = path / ".git"
            if not dot.is_dir() or dot.is_junction() or dot.is_symlink():
                raise ToolError("Choose an ordinary repository root with a .git directory.")
            repo = pygit2.Repository(str(path), flags=pygit2.enums.RepositoryOpenFlag.NO_SEARCH)
            if not repo.workdir or Path(repo.workdir).resolve() != path.resolve():
                raise ToolError("Repository redirects are disabled.")
            if operation == "head":
                return {"head": None if repo.head_is_unborn else str(repo.head.target)}
            if operation == "branches":
                return {"branches": list(repo.branches.local)[:200]}
            changes = repo.status(untracked_files="normal")
            return {"changes": [{"path": name, "flags": int(flags)} for name, flags in list(changes.items())[:200]],
                    "truncated": len(changes) > 200}
        except (ValueError, KeyError, OSError, pygit2.GitError):
            raise ToolError("Git metadata unavailable.") from None
