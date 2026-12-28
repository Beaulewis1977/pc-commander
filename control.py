"""Local console for PC MCP Bridge. No network listener."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime as rt
from credentials import enroll
from permissions import Settings, MODES, COMMANDS, digest
import folder_grants

TASK = "PC MCP Bridge - Owner"


def wake():
    # The scheduled task supervises the supervisor too. No automatic task installation.
    if (rt.STATE / "scheduled").exists():
        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/schtasks.exe"), "/Run", "/TN", TASK],
                       check=True, capture_output=True)
    else:
        try:
            with rt.exclusive("supervisor"):
                pass
        except RuntimeError:
            return
        subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")), "-I", str(rt.PROJECT / "supervisor.py")],
                         cwd=rt.PROJECT, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def services(action, target):
    path = rt.STATE / "desired.json"
    with rt.exclusive("desired", wait=True):
        desired = rt.read(path, {})
        for name in (rt.SERVICE_NAMES if target == "all" else [target]):
            if action == "stop":
                desired.pop(name, None)
            elif action == "restart" or name not in desired:
                desired[name] = uuid.uuid4().hex
        rt.save(path, desired)
        rt.audit("owner_service", action=action, target=target)
        if desired and action != "stop":
            wake()


def overview(settings):
    p = settings.get()
    mode = p.active(time.time())
    if mode != "manual":
        print(f"*** AUTOMATIC POLICY ACTIVE  {mode.upper()} ***")
    else:
        print("MANUAL APPROVAL")
    if settings.invalid:
        print("INVALID POLICY UPDATE - inspect events and restore a validated policy")
    sample = rt.read(rt.STATE / "sample.json", {})
    print(json.dumps(dict(status=rt.status(), expires=p.expires, rules=len(p.rules),
                          watch_level=p.watch.level,
                          sample={k: sample.get(k) for k in ("at", "cpu", "ram", "cpu_c", "gpus", "nodes",
                                  "bridge_processes", "node_parents", "starts_per_minute", "warnings")}), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    folder_grants.configure(commands)
    for action in ("enroll", "status", "dashboard", "rules", "manual", "emergency", "resume", "events",
                   "warnings", "calls", "hash-command"):
        commands.add_parser(action)
    for action in ("start", "stop", "restart"):
        commands.add_parser(action).add_argument("service", choices=(*rt.SERVICE_NAMES, "all"), default="all", nargs="?")
    for action in ("apply", "export"):
        commands.add_parser(action).add_argument("filename")
    for action in ("allow", "deny"):
        rule = commands.add_parser(action)
        rule.add_argument("client")
        rule.add_argument("tool")
        rule.add_argument("--project")
        rule.add_argument("--path")
        rule.add_argument("--operation", choices=["append", "rewrite"])
        rule.add_argument("--pattern", choices=["echo-number", "short-sleep"])
        rule.add_argument("--minutes", type=int)
    commands.add_parser("revoke").add_argument("index", type=int)
    commands.add_parser("profile").add_argument("name")
    mode = commands.add_parser("mode")
    mode.add_argument("name", choices=MODES)
    mode.add_argument("--trust", nargs="+", default=[])
    mode.add_argument("--minutes", type=int, choices=None)
    args = parser.parse_args()
    action = args.action
    settings = Settings()
    if action in ("folder-grant", "folder-revoke", "folders"):
        folder_grants.manage(args, settings)
    elif action in ("start", "stop", "restart"):
        services(action, args.service)
        print("Requested", action, args.service)
    elif action == "enroll":
        enroll()
    elif action in ("status", "dashboard"):
        while True:
            overview(settings)
            if action == "status":
                break
            time.sleep(5)
    elif action == "rules":
        for i, rule in enumerate(settings.get().rules):
            print(i, rule.model_dump_json(exclude_none=True))
    elif action in ("allow", "deny"):
        rule = dict(client=args.client, tool=args.tool, effect=action, project=args.project,
                    path=args.path, operation=args.operation, pattern=args.pattern)
        if args.minutes is not None:
            if args.minutes < 1:
                raise ValueError("Choose positive minutes")
            rule["expires"] = time.time() + args.minutes * 60
        if action == "allow" and args.tool in COMMANDS and not args.pattern:
            if not sys.stdin.isatty():
                raise ValueError("Use a local console")
            command = input("Exact one-line command (never include credentials) > ")
            if not command.strip():
                raise ValueError("Empty command")
            rule["command_hash"] = digest(command)
        settings.update(lambda p: p["rules"].append(rule))
        print("Saved rule", len(settings.get().rules)-1, "in", settings.get().active(time.time()), "mode")
    elif action == "revoke":
        settings.update(lambda p: p["rules"].pop(args.index))
    elif action == "profile":
        print("local/" + digest(args.name)[:16])
    elif action == "hash-command":
        import getpass
        print(digest(getpass.getpass("Exact one-line command without secrets > ")))
    elif action in ("calls", "events", "warnings"):
        events = {"calls": ("tool",), "warnings": ("warning", "intervention", "recovery", "tool_error",
                  "invalid_policy", "sample_error")}.get(action, ())
        for row in rt.recent(30, events):
            print(json.dumps(row))
    elif action == "export":
        with Path(args.filename).open("x", encoding="utf8") as f:
            f.write(settings.get().model_dump_json(indent=2))
    elif action == "apply":
        path = Path(args.filename).resolve(strict=True)
        if not path.is_relative_to(rt.PRIVATE) or path.stat().st_size > 512000:
            raise ValueError("Use a small local file in private")
        with rt.exclusive("policy", wait=True):
            settings.replace(json.loads(path.read_text(encoding="utf-8-sig")))
        overview(settings)
    elif action == "resume":
        (rt.STATE / "emergency").unlink(missing_ok=True)
        rt.audit("resume")
    else:
        if action == "emergency":
            rt.atomic(rt.STATE / "emergency", b"offline")
            rt.audit("emergency")
            services("stop", "chatgpt")
            services("stop", "https")
        name = args.name if action == "mode" else "manual"
        minutes = getattr(args, "minutes", None)
        if minutes is not None and minutes <= 0:
            raise ValueError("Choose a positive duration")
        values = dict(mode=name, expires=None if minutes is None else time.time() + minutes * 60,
                      trusted=getattr(args, "trust", []))
        if name == "manual" and settings.get() and settings.invalid:
            settings.replace(values)
        else:
            settings.update(lambda p: p.update(values))
        overview(settings)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        rt.audit("owner_error", error=type(exc).__name__)
        print(f"Command failed ({type(exc).__name__}). Check local inputs, policy fields and task status.", file=sys.stderr)
        if hasattr(exc, "errors"):
            for error in exc.errors(include_input=False, include_context=False):
                print(error["loc"], error["type"], file=sys.stderr)
        sys.exit(1)
