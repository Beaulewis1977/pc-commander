"""Only disposable roots, owner policies and isolated MCP requests."""
from pathlib import Path
import tempfile
import time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch, AsyncMock
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

import bridge
import permissions as perm
import runtime as rt


class WorkspaceTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.roots = [self.home/name for name in ("Projects", "Documents", "Downloads")]
        for path in self.roots:
            path.mkdir()
        self.projects, self.docs, self.downloads = self.roots
        self.app = self.projects/"pc-commander"
        (self.app/"shared").mkdir(parents=True)
        self.enterContext(patch.object(rt, "PROJECT", self.app))
        self.enterContext(patch.object(rt, "PRIVATE", self.app/"private"))
        self.enterContext(patch.object(rt, "STATE", rt.PRIVATE/"control"))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.settings = perm.Settings()
        self.clients = ["chatgpt", "claude", "gemini"]
        self.rows = [dict(client=c, tool=t, project=str(path), effect=effect)
                     for c in self.clients for t in sorted(perm.FILES)
                     for effect, paths in (("allow", self.roots), ("deny", [self.docs/"PowerShell",
                                                                              self.docs/"WindowsPowerShell"]))
                     for path in paths]
        self.data = dict(mode="unattended", trusted=self.clients, rules=self.rows)
        self.settings.replace(self.data)

    def test_nested_installation_and_every_client(self):
        policy = perm.Settings().get()
        self.assertEqual(policy, perm.Policy.model_validate(self.data))
        for c in ["chatgpt", "claude", "gemini/0123456789abcdef", "local", "local/123456789abcdef0"]:
            for tool in sorted(perm.FILES):
                def check(*paths):
                    return policy.decide(c, tool, list(paths), {}, True, time.time())
                for root in self.roots:
                    self.assertEqual(check(root/"new"/"test"), "deny" if c.startswith("local") else "auto")
                for denied in (self.app, self.app/"shared"/"test", self.app/"private"/"control",
                               self.app/"bridge.py", self.projects, self.home/"outside", self.docs/"PowerShell"/"profile.ps1",
                               self.docs/"WindowsPowerShell"/"profile.ps1", self.home/"Projects-backup"/"file"):
                    self.assertEqual(check(denied), "deny")
                if tool == "move_file":
                    self.assertEqual(check(self.projects/"one", self.app/"destination"), "deny")
                    self.assertEqual(check(self.docs/"one", self.downloads/"two"), "deny")
        with self.assertRaises(ValidationError):
            perm.Rule(client="chatgpt",tool="write_file",project=str(self.home))
        self.assertEqual(policy.decide("claude","run_powershell",[self.docs],{},True,time.time()),"deny")

    def test_companion_revocation_and_old_reader(self):
        old = perm.Policy.model_validate_json(rt.unseal(self.settings.path))
        self.assertEqual(len(old.rules),48)
        self.assertFalse(any(perm.workspace_allow(r) for r in old.rules))
        reader = perm.Settings()
        self.assertEqual(len(reader.get().rules),60)
        previous = self.settings.workspace.read_bytes()
        self.settings.update(lambda p: p["rules"].pop(0))
        self.assertEqual(len(reader.get().rules),59)
        self.assertEqual(reader.get().decide("chatgpt","create_directory",[self.projects/"new"],{},True,1),"deny")
        rt.atomic(self.settings.workspace, previous)
        self.assertEqual(reader.get(),old)
        self.settings.replace(self.data)
        self.assertEqual(len(reader.get().rules),60)
        rt.seal(self.settings.path,old.model_dump_json().encode())
        self.assertEqual(reader.get(),old)
        self.settings.replace(self.data)
        self.assertEqual(len(reader.get().rules),60)
        rt.atomic(self.settings.workspace,b'corrupt')
        self.assertEqual(reader.get().active(1),"read-only")
        self.assertTrue(reader.invalid)

    async def test_create_future_project_write_and_move(self):
        prompt=self.enterContext(patch.object(bridge,"request_approval",new=AsyncMock(return_value=False)))
        server=bridge.create_server(self.app/"shared","chatgpt",extended=True,local_drives=(Path(self.home.anchor),))
        async with Client(server) as client:
            for root in self.roots:
                folder=root/"future"
                await client.call_tool("create_directory",dict(path=str(folder)))
                await client.call_tool("write_file",dict(path=str(folder/"one"),content="written"))
                await client.call_tool("move_file",dict(source=str(folder/"one"),destination=str(folder/"two")))
                self.assertIn("written",(folder/"two").read_text())
            for path in (self.app/"private"/"file",self.app/"bridge.py",self.app/"shared"/"file",
                         self.docs/"PowerShell"/"profile.ps1",self.home/"other"):
                with self.assertRaises(ToolError):
                    await client.call_tool("write_file",dict(path=str(path),content="blocked"))
            self.settings.update(lambda p: p.update(mode="read-only"))
            with self.assertRaises(ToolError):
                await client.call_tool("create_directory",dict(path=str(self.projects/"blocked")))
            prompt.assert_not_awaited()
