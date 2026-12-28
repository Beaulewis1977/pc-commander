import hashlib
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

import bridge
from desktop_tools import CORE_TOOLS
from folder_tools import NATIVE
from diagnostics import READ_TOOLS


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp) / "shared"
        self.root.mkdir()
        (self.root / "sample.txt").write_bytes(b"First line\r\nSecond line\r\n")

    def test_relative_paths_and_file_links(self):
        hidden = self.root.parent / "outside.txt"
        hidden.write_text("private", encoding="utf-8")
        os.link(hidden, self.root / "linked.txt")
        for path in ("../outside.txt", str(hidden), "sample.txt:stream", "NUL.txt", "linked.txt"):
            with self.subTest(path=path), self.assertRaises(ToolError):
                bridge.read_shared_text(self.root, path, 1, 10)
        self.assertEqual(bridge.scan_shared(self.root, ".", "", False)["entries"], [
            {"path": "sample.txt", "type": "file"},
        ])

    def test_junction_is_excluded_from_search(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "outside.txt").touch()
        link = self.root / "linked"
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
        self.addCleanup(link.rmdir)
        self.assertEqual(bridge.scan_shared(self.root, ".", "outside", True)["entries"], [])
        with self.assertRaises(ToolError):
            bridge.read_shared_text(self.root, "linked/outside.txt", 1, 10)

    def test_custom_shared_folder_cannot_include_the_installation(self):
        with patch.dict(os.environ, PC_MCP_SHARED_FOLDER=str(self.root)):
            self.assertEqual(bridge.configured_shared_folder(), self.root.resolve())
        with patch.dict(os.environ, PC_MCP_SHARED_FOLDER=str(bridge.PROJECT.parent)):
            with self.assertRaisesRegex(ValueError, "outside the bridge installation"):
                bridge.configured_shared_folder()

    async def test_declined_command_does_not_execute_and_approved_command_runs(self):
        server = bridge.create_server(self.root, "stdio")
        async with Client(server) as client:
            with patch.object(bridge, "request_approval", return_value=False) as prompt:
                response = await client.call_tool("run_powershell", {"command": "New-Item denied.txt"})
                self.assertEqual(response.data["status"], "not_approved")
                self.assertIn("New-Item denied.txt", prompt.call_args.args[0])
                self.assertFalse((self.root / "denied.txt").exists())

            with patch.object(bridge, "request_approval", return_value=True):
                response = await client.call_tool("run_powershell", {"command": "Write-Output 'bridge-ok'"})
                self.assertEqual(response.data["output"].strip(), "bridge-ok")
                self.assertEqual(response.data["exit_code"], 0)

    async def test_powershell_exit_timeout_and_output_limit(self):
        result = await bridge.run_command("Write-Error 'expected error'", self.root, 10)
        self.assertEqual(result["exit_code"], 1)
        self.assertIn("expected error", result["output"])
        result = await bridge.run_command("Start-Sleep -Seconds 60", self.root, 1)
        self.assertEqual(result["status"], "timed_out")
        result = await bridge.run_command("Write-Output ('a' * 30000)", self.root, 10)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["output"]), bridge.OUTPUT_LIMIT)

    async def test_stdio_protocol_tool_discovery(self):
        transport = StdioTransport(
            command=sys.executable, args=["-I", str(bridge.PROJECT / "bridge.py"), "stdio"],
            env={"PC_MCP_SHARED_FOLDER": str(self.root)}, keep_alive=False,
        )
        async with Client(transport) as client:
            names = {tool.name for tool in await client.list_tools()}
            built_in = {"list_files", "find_files", "read_text_file", "run_powershell",
                        "list_devices", "who_am_i", "get_usage_stats"}
            self.assertEqual(names, CORE_TOOLS | built_in | READ_TOOLS | NATIVE.keys())
            result = await client.call_tool("read_text_file", {"path": "sample.txt"})
            self.assertIn("First line", result.data["text"])

    def test_http_requires_key_and_reads_file(self):
        key = secrets.token_urlsafe(32)
        server = bridge.create_server(self.root, "claude", hashlib.sha256(key.encode()).digest())
        app = server.http_app(stateless_http=True, json_response=True, path="/mcp")
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "read_text_file", "arguments": {"path": "sample.txt", "start_line": 2},
        }}
        headers = {"Accept": "application/json, text/event-stream"}
        with TestClient(app) as http:
            self.assertEqual(http.post("/mcp", json=call, headers=headers).status_code, 401)
            headers["Authorization"] = "Bearer " + secrets.token_urlsafe(32)
            self.assertEqual(http.post("/mcp", json=call, headers=headers).status_code, 401)
            headers["Authorization"] = "Bearer " + key
            response = http.post("/mcp", json=call, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["result"]["structuredContent"]["text"], "Second line\r\n")


if __name__ == "__main__":
    unittest.main()
