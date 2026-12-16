"""Synthetic Windows volumes, no live drive enumeration, engine or policy."""
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import win32con as win
from fastmcp import Client
from fastmcp.exceptions import ToolError

import bridge
import desktop_tools as dt
import permissions as perm
import runtime as rt


C, D, E, F = map(Path, ("C:\\", "D:\\", "E:\\", "F:\\"))


class DriveTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.volumes = {C: (win.DRIVE_FIXED, "system", 1), D: (win.DRIVE_REMOVABLE, "disk", 2)}
        self.enterContext(patch.object(dt.win32api, "GetLogicalDriveStrings",
                                       lambda: "\0".join(map(str, self.volumes)) + "\0"))
        self.enterContext(patch.object(dt.win32file, "GetDriveType",
                                       lambda d: self.volumes.get(Path(d), (0,))[0]))
        self.enterContext(patch.object(dt.win32file, "GetVolumeNameForVolumeMountPoint",
                                       lambda d: self.volumes[Path(d)][1]))
        self.enterContext(patch.object(dt.win32api, "GetVolumeInformation",
                                       lambda d: ("", self.volumes[Path(d)][2])))
        self.enterContext(patch.object(Path, "resolve", lambda p, **kw: p))
        self.enterContext(patch.object(Path, "exists", return_value=False))
        self.enterContext(patch.object(rt, "audit"))
        self.enterContext(patch.object(rt, "PROJECT", C / "app"))
        self.enterContext(patch.object(rt, "PRIVATE", rt.PROJECT / "private"))
        self.drives = dt.LocalDrives()
        self.engine = self.drives.upstream = AsyncMock()
        self.settings = Mock()
        self.settings.get.return_value = perm.Policy()
        self.approve = AsyncMock(return_value=True)
        self.policy = dt.DesktopToolPolicy(C / "share", Mock(), self.approve, self.drives,
                                           settings=self.settings)
        self.forward = AsyncMock()

    async def call(self, name, **args):
        context = Mock()
        context.message.arguments = args
        await self.policy.dispatch(context, self.forward, "chatgpt", name)

    def grant(self, tool, root=D, **kw):
        self.settings.get.return_value = perm.Policy(mode="unattended", trusted=["chatgpt"], rules=[
            perm.Rule(client="chatgpt", tool=tool, project=str(root / "work"), **kw),
            perm.Rule(client="chatgpt", tool=tool, project=str(root / "work/blocked"), effect="deny")])

    async def test_attach_read_and_engine_scope(self):
        self.volumes[E] = (win.DRIVE_FIXED, "external", 3)
        self.volumes[F] = (win.DRIVE_REMOTE, "network", 4)
        for name in ("list_files", "find_files", "git_inspect"):
            await self.call(name, folder=str(E / "work"))
        for name in ("read_text_file", "list_directory", "read_file", "get_file_info", "start_search"):
            await self.call(name, path=str(E / "work"))
        await self.call("read_multiple_files", paths=[str(E / "a"), str(D / "b")])
        self.engine.call_tool.assert_awaited_once_with("set_config_value", {
            "key": "allowedDirectories", "value": list(map(str, (C, D, E)))})
        self.assertEqual(bridge.file_location(self.policy.root, str(E / "work"), self.drives),
                         (E, "work", True))
        with self.assertRaises(ToolError):
            await self.call("read_file", path=str(F / "file"))
        with self.assertRaises(ToolError):
            await self.call("set_config_value", key="allowedDirectories", value=[])

    async def test_native_mcp_refresh(self):
        with (patch.object(bridge, "get_entry_info"),
              patch.object(perm.Settings, "get", return_value=perm.Policy()),
              patch.object(bridge, "read_shared_text", return_value={"text": "fixture"}) as read):
            server = bridge.create_server(C / "share", "chatgpt", local_drives=self.drives)
            async with Client(server) as client:
                self.volumes[E] = (win.DRIVE_REMOVABLE, "late", 6)
                info = (await client.call_tool("who_am_i", {})).data
                self.assertEqual(info["local_drives"], list(map(str, (C, D, E))))
                args = {"path": str(E / "work/a")}
                self.assertEqual((await client.call_tool("read_text_file", args)).data["text"], "fixture")
                del self.volumes[E]
                with self.assertRaises(ToolError):
                    await client.call_tool("read_text_file", args)
                read.assert_called_once_with(E, "work/a", 1, 200, full_path=True)

    async def test_unready_volume_and_removal_during_update(self):
        self.volumes[E] = (win.DRIVE_REMOVABLE, "late", 6)
        with patch.object(dt.win32api, "GetVolumeInformation", side_effect=OSError("unready")):
            self.assertNotIn(E, self.drives.snapshot(self.drives.media))
        self.engine.call_tool.side_effect = lambda *_: self.volumes.pop(E)
        with self.assertRaises(ToolError):
            await self.call("read_file", path=str(E / "a"))
        self.forward.assert_not_awaited()

    async def test_removal_reuse_and_reconnect(self):
        original = self.volumes.pop(D)
        await self.call("who_am_i")
        self.assertEqual(tuple(self.drives), (C,))
        for disk in [(win.DRIVE_REMOTE, "disk", 2), (win.DRIVE_REMOVABLE, "other", 2),
                     (win.DRIVE_REMOVABLE, "disk", 3), (win.DRIVE_REMOVABLE, "disk", 0)]:
            self.volumes[D] = disk
            with self.assertRaises(ToolError):
                await self.call("read_text_file", path=str(D / "a"))
            with self.assertRaises(ToolError):
                bridge.file_location(self.policy.root, str(D / "a"), self.drives)
        self.volumes[D] = original
        await self.call("read_file", path=str(D / "a"))
        self.volumes.clear()
        with self.assertRaises(ToolError):
            await self.call("who_am_i")
        self.assertTrue(all(c.args[1]["value"] for c in self.engine.call_tool.await_args_list))

    async def test_late_media_requires_one_time_approval(self):
        self.volumes[E] = (win.DRIVE_REMOVABLE, "new", 5)
        self.grant("write_file", E)
        with self.assertRaises(ToolError):
            await self.call("write_file", path=str(E / "work/a"))
        self.approve.assert_not_awaited()
        self.settings.get.return_value.mode = "scoped"
        await self.call("write_file", path=str(E / "work/a"))
        self.approve.assert_awaited_once()
        with self.assertRaises(ToolError):
            await self.call("write_file", path=str(E / "work/blocked/a"))
        self.approve.assert_awaited_once()

    async def test_letter_change_does_not_transfer_grant_or_expand_shell(self):
        self.grant("write_file")
        self.volumes[E] = self.volumes.pop(D)
        await self.call("read_file", path=str(E / "work/a"))
        with self.assertRaises(ToolError):
            await self.call("write_file", path=str(E / "work/a"))
        with patch.object(bridge, "run_command") as execute:
            server = bridge.create_server(C / "share", "chatgpt", local_drives=self.drives)
            async with Client(server) as client:
                with self.assertRaisesRegex(ToolError, "file tools only"):
                    await client.call_tool("run_powershell", {"folder": str(E / "work"), "command": "unused"})
            execute.assert_not_called()

    async def test_read_denies_and_read_only_mode(self):
        self.settings.get.return_value = perm.Policy(mode="read-only", rules=[
            perm.Rule(client="chatgpt", tool=name, effect="deny", project=str(D / "work"))
            for name in ("read_text_file", "read_multiple_files", "start_search")])
        for name, args in [("read_text_file", dict(path=str(D / "work/a"))),
                           ("read_multiple_files", dict(paths=[str(C / "a"), str(D / "work/a")])),
                           ("start_search", dict(path=str(D))),
                           ("write_file", dict(path=str(D / "other")))]:
            with self.assertRaises(ToolError):
                await self.call(name, **args)
        self.forward.assert_not_awaited()
        self.approve.assert_not_awaited()

    async def test_swap_during_prompt(self):
        def swap(_):
            self.volumes[D] = (win.DRIVE_REMOVABLE, "replacement", 9)
            return True
        self.approve.side_effect = swap
        with self.assertRaises(ToolError):
            await self.call("move_file", source=str(C / "share/a"), destination=str(D / "work/a"))
        self.forward.assert_not_awaited()

    async def test_existing_rules(self):
        a = str(D / "work/a")
        self.grant("write_file", operation="append")
        await self.call("write_file", path=a, mode="append")
        with self.assertRaises(ToolError):
            await self.call("write_file", path=a, mode="rewrite")
        with self.assertRaises(ToolError):
            await self.call("edit_block", file_path=a)
        self.settings.get.return_value.trusted = ["local"]
        with self.assertRaises(ToolError):
            await self.call("write_file", path=a, mode="append")
        for tool, args in [("edit_block", dict(file_path=a)), ("create_directory", dict(path=a)),
                           ("write_file", dict(path=a, mode="rewrite")),
                           ("move_file", dict(source=a, destination=str(D / "work/b")))]:
            self.grant(tool)
            await self.call(tool, **args)
        for dest in (C / "work/b", D / "work/blocked/b", D / "other/b"):
            for src, dst in [(a, str(dest)), (str(dest), a)]:
                with self.assertRaises(ToolError):
                    await self.call("move_file", source=src, destination=dst)
        self.approve.assert_not_awaited()

    async def test_shared_and_protected(self):
        self.assertEqual(bridge.configured_local_drives(), ())
        for path in (rt.PRIVATE / "x", D / "work/../x", D / "work/x:stream"):
            with self.assertRaises(ToolError):
                await self.call("read_file", path=str(path))
        with self.assertRaises(ToolError):
            await self.call("write_file", path=str(rt.PROJECT / "bridge.py"))
        self.policy.local_drives = ()
        for tool in ("read_file", "read_text_file", "write_file"):
            with self.assertRaises(ToolError):
                await self.call(tool, path=str(D / "x"))
        self.engine.call_tool.assert_not_awaited()

    async def test_engine_failure_and_windows_error(self):
        self.volumes[E] = (win.DRIVE_FIXED, "new", 8)
        self.engine.call_tool.side_effect = ToolError("config failure")
        with self.assertRaises(ToolError):
            await self.call("read_file", path=str(E / "file"))
        self.forward.assert_not_awaited()
        self.engine.call_tool.side_effect = None
        self.forward.side_effect = PermissionError("read-only")
        with self.assertRaises(PermissionError):
            await self.call("write_file", path=str(E / "file"))
        self.assertEqual(self.engine.call_tool.await_count, 2)
        self.forward.assert_awaited_once()
