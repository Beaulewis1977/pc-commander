"""Bounded diagnostics. Never return raw logs, argv, environment or policy rules."""
import time
from pathlib import Path
from typing import Literal

from fastmcp.exceptions import ToolError
import runtime as rt
from permissions import FILES, MODES, identity, protected

READ_TOOLS = {"list_files", "find_files", "read_text_file", "list_devices", "who_am_i", "get_usage_stats",
              "bridge_status", "system_health", "process_tree", "resource_history", "watchdog_status",
              "bridge_events", "git_inspect"}


def snapshot():
    info = rt.read(rt.STATE / "sample.json", {})
    info["age_seconds"] = int(time.time() - info["at"]) if "at" in info else None
    return info


def register(server, policy, annotations):
    @server.tool(annotations=annotations)
    def bridge_status(path: str | None = None, destination: str | None = None) -> dict:
        """Readiness and caller grants. Supply a path for policy checks and a destination for a move.
        These checks do not write, prompt, verify Windows ACLs or reserve authorization."""
        settings = policy.settings.get()
        client, now = identity(policy.mode), time.time()
        status = {**rt.status(), "client": client, "modes": list(MODES),
                  "mode": settings.active(now), "expires": settings.expires,
                  "invalid_update": policy.settings.invalid}
        if policy.settings.invalid or status["disconnected"]:
            return {**status, "file_policy": {"blocked": True}}
        grants = {r.tool for r in settings.rules if r.effect == "allow" and r.tool in FILES
                  and r.client in (client, client.split("/")[0]) and (r.expires is None or now < r.expires)}
        status["file_policy"] = info = {
            "trusted_for_unattended": settings.trusts(client),
            "tools_with_unexpired_grants": sorted(grants),
            "note": "Grants are scoped. Denies win. Unattended requires trust and a matching grant. Supply path for a policy check.",
        }
        if destination is not None and path is None:
            raise ToolError("Provide the source path when checking a move.")
        if path is not None:
            target = protected(policy.safe_path(path, True), write=True, recursive=destination is not None)
            checks = {}
            for tool, operation in (("create_directory", None), ("write_file", "rewrite"),
                                    ("write_file", "append"), ("edit_block", None), ("move_file", None)):
                paths = [target]
                if tool == "move_file":
                    if destination is None:
                        continue
                    paths.append(protected(policy.safe_path(destination, True), write=True, recursive=True))
                decision, reason = settings.evaluate(client, tool, paths, {"mode": operation}, True, now)
                checks[tool + ("." + operation if operation else "")] = dict(decision=decision, reason=reason)
            info["policy_only"] = checks
        return status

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
