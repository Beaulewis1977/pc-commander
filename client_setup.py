"""Generate a local MCP entry or check a fresh Windows installation without editing clients."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
SERVER = "pc-commander"
FIXTURE = "The PC MCP Bridge can read this file."


def entry(root, profile):
    python = root / ".venv" / "Scripts" / "python.exe"
    return {"command": str(python),
            "args": ["-I", "-u", str(root / "bridge.py"), "stdio", "--local-profile", profile]}


def render(config, fmt):
    if fmt == "json":
        return json.dumps({"mcpServers": {SERVER: config}}, indent=2)
    # JSON double-quoted strings and arrays are valid for these TOML values.
    return "[mcp_servers.pc-commander]\n" + "\n".join(
        f"{name} = {json.dumps(value, ensure_ascii=False)}" for name, value in config.items())


async def check(config, profile):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    # Do not print file content, other client activity or host details.
    transport = StdioTransport(**config, cwd=str(ROOT), keep_alive=False)
    expected = "local/" + hashlib.sha256(profile.encode()).hexdigest()[:16]
    async with asyncio.timeout(60), Client(transport) as client:
        tools = {tool.name for tool in await client.list_tools()}
        required = {"bridge_status", "who_am_i", "list_directory", "read_text_file",
                    "create_directory", "edit_block", "write_file", "move_file", "run_powershell",
                    "hash_tree", "hash_zip", "copy_file", "write_binary", "build_zip", "replace_file"}
        if not required.issubset(tools):
            raise RuntimeError("Incomplete tool catalog. Check Node.js and the pinned dependencies.")
        state = (await client.call_tool("bridge_status", {})).data
        if (state["client"] != expected or state["mode"] != "manual"
                or state["invalid_update"] or state["disconnected"]):
            raise RuntimeError("Unexpected identity or policy. Inspect the local console.")
        scope = (await client.call_tool("who_am_i", {})).data
        if Path(scope["shared_folder"]) != ROOT / "shared" or scope.get("local_drives"):
            raise RuntimeError("Unexpected file scope. Inspect the local configuration.")
        result = await client.call_tool("read_text_file", {"path": "bridge-test.txt"})
        if result.data["text"].strip() != FIXTURE:
            raise RuntimeError("Unexpected fixture. No file was changed.")
    print(f"Standalone stdio OK | {len(tools)} tools | {expected} | manual | shared fixture OK")
    print("Verify a separate call from each configured application.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="setup-check", help="Nonsecret label for this local launcher")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--format", choices=["json", "toml"], help="Print a configuration snippet only")
    mode.add_argument("--check", action="store_true", help="Probe a fresh, default installation over stdio")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.profile):
        parser.error("Choose a short lowercase label with letters, numbers, underscores or hyphens.")
    config = entry(ROOT, args.profile)
    if not Path(config["command"]).is_file() or not (ROOT / "bridge.py").is_file():
        parser.error("Run Start.ps1 Setup in a fresh checkout first.")
    if args.check:
        private = ROOT / "private"
        if ((private / "all-local-drives.enabled").exists()
                or any((private / "control" / name).exists() for name in
                       ("policy.dpapi", "policy.projects.dpapi", "folders.dpapi", "connectors.dpapi",
                        "scheduled", "emergency"))):
            parser.error("Use --check only on a fresh installation. Existing settings have been preserved.")
        if Path(sys.executable) != Path(config["command"]):
            parser.error("Use the installed .venv Python interpreter.")
        try:
            asyncio.run(check(config, args.profile))
        except Exception as exc:
            parser.exit(1, f"Standalone check failed ({type(exc).__name__}). See README troubleshooting.\n")
    else:
        print(render(config, args.format))


if __name__ == "__main__":
    main()
