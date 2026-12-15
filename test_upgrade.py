import json
import os
from pathlib import Path
import shutil
import socket
import http.client
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import psutil
import pygit2
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

import bridge
import control
import permissions as perm
import runtime as rt
import supervisor as sup
import watchdog as wd


class Isolated(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "control"
        self.enterContext(patch.object(rt, "STATE", self.state))
        self.settings = perm.Settings()
        self.file = self.root / "result.txt"
        self.write = dict(tool="write_file", project=str(self.root), client="local", operation="append")

    def test_atomic_persistent_invalid_and_revoke(self):
        self.settings.replace(dict(mode="scoped", rules=[self.write]))
        reader = perm.Settings()
        self.assertEqual(reader.get().rules[0].project, str(self.root))
        before = reader.path.read_bytes()
        self.assertNotIn(str(self.root).encode(), before)
        with self.assertRaises(ValidationError):
            self.settings.replace({"watch": {"interval": 0}})
        self.assertEqual(reader.path.read_bytes(), before)
        rt.atomic(reader.path, b"incomplete")
        self.assertEqual(reader.get().mode, "scoped")
        self.assertTrue(reader.invalid)
        self.assertEqual(perm.Settings().get().mode, "manual")
        self.settings.replace(dict(mode="manual", watch={"cpu": 88}))
        self.assertEqual(reader.get().watch.cpu, 88)
        self.assertFalse(reader.invalid)
        self.assertTrue(rt.recent(events=("invalid_policy",)))

    def test_scopes_denies_expiration_and_commands(self):
        cmd = "Write-Output 'ok'"
        config = perm.Policy(mode="unattended", trusted=["local"], expires=500, rules=[
            perm.Rule(**self.write, expires=300),
            perm.Rule(client="local", tool="write_file", path=str(self.root / "no"), effect="deny"),
            perm.Rule(client="local", tool="run_powershell", project=str(self.root), command_hash=perm.digest(cmd)),
            perm.Rule(client="local", tool="run_powershell", project=str(self.root), pattern="echo-number"),
            perm.Rule(client="local", tool="kill_process")])
        decision = config.decide
        for path, client, mode, now, expected in (
            (self.file, "local", "append", 299, "auto"), (self.file, "local", "append", 300, "deny"),
            (self.file, "local", "append", 500, "prompt"), (self.file, "local", "rewrite", 50, "deny"),
            (self.root / "no", "local", "append", 50, "deny"), (self.file, "claude", "append", 50, "deny"),
            (self.root.parent / "x", "local", "append", 50, "deny")):
            self.assertEqual(decision(client, "write_file", [path], {"mode": mode}, True, now), expected)
        for command, expected in [(cmd, "auto"), ("Write-Output 4", "auto"), ("Write-Output 4; whoami", "deny"),
                                  ("Write-Output $(whoami)", "deny"), ("Get-Item x | Remove-Item", "deny")]:
            self.assertEqual(decision("local", "run_powershell", [self.root], {"command": command}, True, 1), expected)
        for owned in (False, True):
            self.assertEqual(decision("local", "kill_process", [], {}, True, 1, owned), "auto" if owned else "deny")
        for bad in [dict(tool="start_process"), dict(tool="write_file"), dict(tool="interact_with_process"),
                    dict(tool="run_powershell", project=str(self.root), pattern="*")]:
            with self.assertRaises(ValidationError):
                perm.Rule(client="local", **bad)

    async def test_live_reload_and_emergency_one_session(self):
        prompt = self.enterContext(patch.object(bridge, "request_approval", new=AsyncMock(return_value=False)))
        self.file.write_text("fixture")
        pygit2.init_repository(str(self.root))
        server = bridge.create_server(self.root, "stdio", extended=True)
        async with Client(server) as client:
            self.settings.replace(dict(mode="read-only"))
            for tool in ("system_health", "process_tree", "resource_history", "watchdog_status", "bridge_events",
                         "git_inspect", "bridge_status"):
                await client.call_tool(tool, {})
            self.assertEqual((await client.call_tool("run_powershell", {"command": "Get-Date"})).data["status"],
                             "not_approved")
            self.settings.replace(dict(mode="unattended", trusted=["local"], rules=[self.write]))
            args = dict(path=self.file.name, content="sensitive_fixture_871", mode="append")
            await client.call_tool("write_file", args)
            self.assertIn(args["content"], self.file.read_text())
            self.settings.update(lambda p: p["rules"].clear())
            with self.assertRaises(ToolError):
                await client.call_tool("write_file", args)
            prompt.assert_not_awaited()
            self.settings.replace({})
            with self.assertRaises(ToolError):
                await client.call_tool("write_file", args)
            prompt.assert_awaited_once()
            rt.atomic(self.state / "emergency", b"1")
            with self.assertRaises(ToolError):
                await client.call_tool("list_devices", {})
            self.assertNotIn(args["content"], json.dumps(rt.recent(200)))

    def test_protected_owner_files_and_move_boundaries(self):
        root = rt.PROJECT
        policy = bridge.DesktopToolPolicy(self.root, bridge.get_entry_info, None, (Path(root.anchor),))
        for name, args in (("write_file", {"path": str(root / "bridge.py")}),
                           ("read_file", {"path": str(rt.PRIVATE)}),
                           ("move_file", {"source": str(root), "destination": str(self.file)}),
                           ("start_search", {"path": str(root.parent)})):
            with self.assertRaises(ToolError):
                policy.normalize(name, args)
        with self.assertRaises(ToolError):
            bridge.path_in_shared(Path(root.anchor), str(rt.PRIVATE.relative_to(root.anchor)))

    def test_rotating_logs_and_secret_handling(self):
        marker = os.urandom(32).hex()
        rt.seal(self.state / "secret", marker.encode())
        self.assertEqual(rt.unseal(self.state / "secret"), marker.encode())
        self.assertNotIn(marker.encode(), (self.state / "secret").read_bytes())
        with patch.dict(os.environ, CONTROL_PLANE_API_KEY=marker):
            self.assertNotIn("CONTROL_PLANE_API_KEY", bridge.clean_subprocess_environment())
        (self.state / "events.jsonl").write_bytes(b" " * 1048576)
        rt.audit("rotate_test")
        self.assertTrue((self.state / "events.1").exists())
        self.assertEqual(rt.recent(1)[0]["event"], "rotate_test")

    def test_simulated_runaway_and_legitimate_work(self):
        config = perm.Watch(level=4, duration=10, node_paths=[shutil.which("node")])
        monitor = wd.Monitor()
        def sample(t, cpu=100, born=100):
            rows = {10: dict(pid=10, parent=8, born=born, ticks=int(t*1e7), mb=18, name="node.exe")}
            return monitor.sample(config, t, rows, cpu, 50, dict(cpu_c=None, gpus=[]), [])
        with patch.object(wd, "idle_loop", return_value=True) as idle, patch("win32evtlogutil.ReportEvent"):
            for t in (0, 5, 10, 15, 20):
                sample(t, 60 if t == 5 else 100)
            idle.assert_called_once()
            self.assertEqual(len(rt.recent(events=("intervention",))), 1)
            self.assertTrue(rt.recent(events=("warning",)))
            self.assertEqual(sample(25, born=101)["top"][0]["cpu"], 0)
            config.level = 1
            for t in (30, 35, 40, 45):
                sample(t, born=101)
            idle.assert_called_once()
        self.assertTrue(wd.empty_loop(["node.exe", "-e", "for(;;){}"]))
        for argv in (["node.exe", "build.js"], ["node", "-e", "compile()"], ["other", "-e", "for(;;){}"]):
            self.assertFalse(wd.empty_loop(argv))

    def test_duplicate_lock_and_bounded_recovery(self):
        with rt.exclusive("supervisor"):
            with self.assertRaises(RuntimeError), rt.exclusive("supervisor"):
                pass
        service = sup.Service("chatgpt")
        child = Mock()
        child.done.return_value = False
        child.pid = 100
        with patch.object(sup, "launch", return_value=child) as launch, patch.object(sup, "healthy", return_value=False):
            for now in (0, 10, 90, 130):
                service.tick(now, "one")
            self.assertEqual(service.reason, "backoff")
            service.tick(132, "one")
            self.assertEqual(launch.call_count, 1)
            service.tick(135, "one")
            self.assertEqual(launch.call_count, 2)
            child.done.return_value = True
            for i in range(6):
                service.tick(150 + i * 100, "one")
            self.assertEqual(service.report(550)["retry_seconds"], 900)
            self.assertLess(launch.call_count, 8)

    def test_real_job_cleanup_and_crash_restart(self):
        children = []
        def launch(_):
            child = sup.Child([sys.executable, "-I", "-c", "import time;time.sleep(.3)"], dict(os.environ))
            children.append(child)
            return child
        service = sup.Service("https")
        with patch.object(sup, "launch", side_effect=launch):
            service.tick(0, "one")
            self.assertTrue(service.child.done(5000))
            service.tick(1, "one")
            self.assertEqual(service.reason, "backoff")
            service.tick(6, "one")
            self.assertNotEqual(children[0].pid, children[1].pid)
            service.stop()
        code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c','import time; time.sleep(12)']);time.sleep(10)"
        child = sup.Child([sys.executable, "-I", "-c", code], dict(os.environ))
        try:
            root = psutil.Process(child.pid)
            time.sleep(.8)
            descendants = root.children(recursive=True)
            self.assertGreaterEqual(len(descendants), 2)
        finally:
            child.close()
        self.assertFalse(psutil.wait_procs(descendants, timeout=3)[1])

    def test_launch_credentials_stay_out_of_argv(self):
        config = dict(tunnel="tunnel_fixture", key=os.urandom(30).hex(), folder="", origin="https://example.org")
        with patch("credentials.load_connectors", return_value=config), patch.object(sup, "check_duplicate"), \
                patch.object(sup, "HEALTH", self.root / "health"), patch.object(sup, "Child") as create:
            sup.launch("chatgpt")
            argv, env = create.call_args.args
            self.assertNotIn(config["key"], str(argv))
            self.assertEqual(config["key"], env["CONTROL_PLANE_API_KEY"])
            self.assertIn("--client chatgpt", " ".join(map(str, argv)))
            self.assertIn(config["tunnel"], argv)

    def test_desired_signin_state_and_rollback(self):
        with patch.object(control, "wake"):
            control.services("start", "all")
            desired = rt.read(self.state / "desired.json")
            control.services("restart", "https")
            self.assertEqual(desired["chatgpt"], rt.read(self.state / "desired.json")["chatgpt"])
            control.services("stop", "all")
            self.assertFalse(rt.read(self.state / "desired.json"))

    def test_real_stdio_worker_crash_cleans_desktop_node(self):
        # Only use process objects created below. Never look up a production worker by name.
        cmd = [sys.executable, "-I", str(rt.PROJECT / "bridge.py"), "stdio"]
        env = dict(bridge.clean_subprocess_environment(), PC_MCP_SHARED_FOLDER=str(self.root))
        process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=env)
        try:
            parent = psutil.Process(process.pid)
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                nodes = [p for p in parent.children(recursive=True) if p.name().lower() == "node.exe"]
                if nodes:
                    break
                time.sleep(.2)
            self.assertEqual(len(nodes), 1)
            worker = nodes[0].parent()
            self.assertIn(worker.pid, [parent.pid] + [x.pid for x in parent.children(recursive=True)])
            self.assertEqual(worker.name().lower(), "python.exe")
            worker.kill()
            process.wait(timeout=6)
            self.assertFalse(psutil.wait_procs(nodes, timeout=4)[1])
        finally:
            process.stdin.close()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=4)

    def test_loopback_http_on_ephemeral_port(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        fixture = """
import sys,hashlib,os
from pathlib import Path
sys.path.insert(0,os.getcwd())
import bridge,runtime as rt
rt.STATE = Path(sys.argv[1]) / 'test-control'
rt.contain_worker()
server = bridge.create_server(Path(sys.argv[1]), 'claude', hashlib.sha256(b'x'*43).digest(), extended=True)
server.run(transport='http', host='127.0.0.1', port=int(sys.argv[2]), path='/mcp',
           stateless_http=True, json_response=True, show_banner=False, uvicorn_config={'access_log':False})
"""
        child = sup.Child([sys.executable, "-I", "-c", fixture, str(self.root), str(port)],
                          bridge.clean_subprocess_environment())
        try:
            for _ in range(25):
                if child.done(200):
                    self.fail("Fixture exited before readiness")
                try:
                    if sup.https_ready(port):
                        break
                except OSError:
                    continue
            else:
                self.fail("Loopback health check failed")
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "bridge_status", "arguments": {}}})
                connection.request("POST", "/mcp", body, {"Accept": "application/json, text/event-stream",
                             "Authorization": "Bearer " + "x"*43, "Content-Type": "application/json"})
                result = json.loads(connection.getresponse().read())
                self.assertEqual(result["result"]["structuredContent"]["client"], "claude")
            finally:
                connection.close()
        finally:
            child.close()
