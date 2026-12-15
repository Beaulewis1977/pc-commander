"""Exercise the ChatGPT dispatch path in disposable storage with no production policy."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
import bridge
import permissions
import runtime as rt


class WriteAuthorization(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(rt, "STATE", self.root / "owner"))
        self.project = self.root / "project"
        self.project.mkdir()
        self.file = self.project / "example.md"
        self.settings = permissions.Settings()
        self.rules = [dict(tool=name, client="chatgpt", project=str(self.project))
                      for name in sorted(permissions.FILES)]
        self.prompt = self.enterContext(patch.object(bridge, "request_approval", new=AsyncMock(return_value=False)))

    def save(self, mode="unattended", rules=None, trust="chatgpt"):
        self.settings.replace(dict(mode=mode, trusted=[trust], rules=self.rules if rules is None else rules))

    async def connect(self):
        server = bridge.create_server(self.root, "chatgpt", extended=True, local_drives=(Path(self.root.anchor),))
        return await self.enterAsyncContext(Client(server))

    def test_connector_grants_are_independent_and_paired_gemini_inherits(self):
        clients = ["chatgpt", "claude", "gemini"]
        policy = permissions.Policy(mode="unattended", trusted=clients, rules=[
            dict(rule, client=client) for client in clients for rule in self.rules])
        for client in ("chatgpt", "claude", "gemini/0123456789abcdef", "local"):
            for tool in permissions.FILES:
                paths = [self.file]
                if tool == "move_file":
                    paths.append(self.project / "renamed.md")
                expected = "deny" if client == "local" else "auto"
                self.assertEqual(policy.decide(client, tool, paths, {}, True, 1), expected)
                self.assertEqual(policy.decide(client, tool, [self.root / "outside"], {}, True, 1), "deny")
            self.assertEqual(policy.decide(client, "run_powershell", [self.project], {}, True, 1), "deny")
        policy.rules = [rule for rule in policy.rules if rule.client != "claude"]
        self.assertEqual(policy.decide("claude", "write_file", [self.file], {}, True, 1), "deny")

    async def test_zero_grants_reload_and_boundaries(self):
        self.save(rules=[])
        client = await self.connect()
        folder = self.project / "docs"
        outside = self.root / "project-other"
        write = dict(path=str(self.file), content="first")
        async def status():
            result = await client.call_tool("bridge_status", {"path": str(self.file), "destination": str(outside)})
            return result.data["file_policy"]
        initial = await status()
        self.assertTrue(initial["trusted_for_unattended"])
        self.assertEqual(initial["tools_with_unexpired_grants"], [])
        self.assertEqual(initial["policy_only"]["write_file.rewrite"]["reason"], "no_matching_grant")
        for tool, args in (("create_directory", dict(path=str(folder))), ("write_file", write)):
            with self.assertRaisesRegex(ToolError, "no_matching_grant"):
                await client.call_tool(tool, args)
        self.save()
        preview = (await status())["policy_only"]
        self.assertEqual(preview["move_file"]["decision"], "deny")
        self.assertEqual(preview["write_file.append"]["decision"], "auto")
        await client.call_tool("create_directory", dict(path=folder.as_posix()))
        await client.call_tool("write_file", write)
        with self.assertRaisesRegex(ToolError, "file_tool_error"):
            await client.call_tool("write_file", dict(write, content="second"))
        await client.call_tool("write_file", dict(write, content="second", mode="rewrite"))
        await client.call_tool("edit_block", dict(file_path=str(self.file), old_string="second", new_string="edited"))
        await client.call_tool("write_file", dict(write, content="added", mode="append"))
        self.assertIn("added", (await client.call_tool("read_text_file", dict(path=str(self.file)))).data["text"])
        with self.assertRaisesRegex(ToolError, "no_matching_grant"):
            await client.call_tool("move_file", dict(source=str(self.file), destination=str(outside)))
        with self.assertRaisesRegex(ToolError, "no_matching_grant"):
            await client.call_tool("create_directory", dict(path=str(outside)))
        self.assertFalse(outside.exists())
        moved = folder / "final.md"
        await client.call_tool("move_file", dict(source=str(self.file), destination=str(moved)))
        self.assertIn("edited", moved.read_text())
        self.assertFalse(self.file.exists())
        await client.call_tool("list_directory", dict(path=str(folder)))
        self.save(trust="claude")
        with self.assertRaisesRegex(ToolError, "untrusted_client"):
            await client.call_tool("write_file", write)
        self.save(rules=self.rules + [dict(tool="write_file", client="chatgpt", effect="deny", path=str(self.file))])
        with self.assertRaisesRegex(ToolError, "explicit_deny"):
            await client.call_tool("write_file", write)
        self.prompt.assert_not_awaited()

    async def test_modes_and_reasons(self):
        client = await self.connect()
        args = dict(path=str(self.file), content="in scope")
        self.save("read-only")
        await client.call_tool("list_directory", dict(path=str(self.project)))
        with self.assertRaisesRegex(ToolError, "read_only"):
            await client.call_tool("write_file", args)
        self.save("scoped")
        await client.call_tool("write_file", args)
        self.prompt.assert_not_awaited()
        with self.assertRaisesRegex(ToolError, "approval_declined"):
            await client.call_tool("write_file", dict(args, path=str(self.root / "other.md")))
        self.save("manual")
        with self.assertRaisesRegex(ToolError, "approval_declined"):
            await client.call_tool("write_file", args)
        self.prompt.side_effect = TimeoutError()
        with self.assertRaisesRegex(ToolError, "approval_timeout"):
            await client.call_tool("write_file", args)
        self.prompt.side_effect = OSError()
        with self.assertRaisesRegex(ToolError, "approval_unavailable"):
            await client.call_tool("write_file", args)
        self.prompt.side_effect = None
        self.prompt.return_value = True
        await client.call_tool("write_file", dict(args, content="approved", mode="rewrite"))
        self.assertIn("approved", self.file.read_text())
        self.save(rules=[dict(tool="write_file", client="chatgpt", project=str(self.project), operation="append")])
        await client.call_tool("write_file", dict(args, mode="append"))
        with self.assertRaisesRegex(ToolError, "no_matching_grant"):
            await client.call_tool("write_file", args)
        with self.assertRaisesRegex(ToolError, "filesystem_missing"):
            await client.call_tool("read_file", {"path": str(self.project / "absent")})
        self.save()
        with self.assertRaisesRegex(ToolError, "filesystem_error"):
            await client.call_tool("create_directory", {"path": str(self.file)})
        self.assertTrue(self.file.is_file())
        rt.atomic(self.settings.path, b"invalid")
        with self.assertRaisesRegex(ToolError, "invalid_policy"):
            await client.call_tool("write_file", args)
        self.assertTrue((await client.call_tool("bridge_status", {})).data["file_policy"]["blocked"])
        self.assertEqual(self.prompt.await_count, 5)
        denials = [row for row in rt.recent(100, ("approval",)) if row["decision"] == "deny"]
        self.assertTrue({"approval_timeout", "approval_declined", "approval_unavailable", "read_only",
                         "invalid_policy", "no_matching_grant"} <= {row["reason"] for row in denials})
        self.assertNotIn(str(self.project), str(denials))
