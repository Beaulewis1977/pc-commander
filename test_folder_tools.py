"""End-to-end authenticated HTTPS handler with disposable owner state and files."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from starlette.testclient import TestClient
from fastmcp.exceptions import ToolError

import bridge
import control
import folder_grants
import folder_tools
from permissions import Settings
import runtime as rt


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.enterClassContext(patch.object(rt, "STATE", cls.temp / "state"))
        cls.settings = Settings()
        cls.settings.replace(dict(mode="scoped"))
        cls.prompt = cls.enterClassContext(patch.object(bridge, "request_approval", AsyncMock(return_value=False)))
        key = secrets.token_urlsafe(32)
        server = bridge.create_server(cls.temp, "claude", bytes.fromhex(sha(key.encode())), extended=True)
        cls.app = cls.enterClassContext(TestClient(server.http_app(
            stateless_http=True, json_response=True, path="/mcp")))
        cls.app.headers.update({"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key})

    def owner(self, *args):
        with patch("sys.argv", ["control.py", *args]), patch("builtins.print"):
            control.main()

    def setUp(self):
        self.root = self.temp / self._testMethodName
        self.root.mkdir()
        self.game = self.root / "game"
        self.prompt.reset_mock()
        self.owner("folder-grant", "claude", str(self.root), "--tree", "game", "--tree", "how-it-was-made",
                   "--tree", "_transfer", "--file", "HANDOFF.md", "--file", "README.md",
                   "--file", "warm-road-source.zip", "--new", ".zip", "--new", ".jpg", "--minutes", "1440")
        self.grant = folder_grants.load("claude")[-1]
        self.assertEqual(self.grant.expires - self.grant.issued, 86400)
        self.assertFalse(folder_grants.load("chatgpt"))

    def rpc(self, method, params):
        reply = self.app.post("/mcp", json=dict(jsonrpc="2.0", id=1, method=method, params=params))
        self.assertEqual(reply.status_code, 200)
        return reply.json()["result"]

    def call(self, name, denied=False, **args):
        args = {k: str(v) if isinstance(v, Path) else v for k, v in args.items()}
        result = self.rpc("tools/call", dict(name=name, arguments=args))
        self.assertEqual(bool(result.get("isError")), denied, (name, result["content"][:1]))
        return result.get("structuredContent")

    def test_roundtrip(self):
        catalog = {t["name"]: t["inputSchema"]["properties"] for t in self.rpc("tools/list", {})["tools"]}
        self.assertIn("expected_sha256", catalog["edit_block"])
        self.assertIn("from", catalog["copy_file"])
        self.assertIn("with", catalog["replace_file"])
        self.call("create_directory", path=self.game / "nested")
        path = self.game / "draft"
        self.call("write_file", path=path, content="draft")
        self.call("edit_block", file_path=path, old_string="draft", new_string="done",
                  expected_sha256=sha(b"draft"))
        self.call("write_file", path=path, content="!", mode="append", expected_sha256=sha(b"done"))
        self.assertEqual(path.read_bytes(), b"done!")
        original = self.root / "warm-road-source.zip"
        backup = self.root / "warm-road-source-before-now.zip"
        with ZipFile(original, "w") as z:
            z.writestr("keep", b"keep")
            z.writestr("draft", b"old")
        before = sha(original.read_bytes())
        hashes = self.call("copy_file", **{"from": original, "to": backup})
        self.assertEqual(hashes["source_sha256"], before)
        self.assertEqual(hashes["sha256"], before)
        updated = self.root / "new.zip"
        self.call("build_zip", source_zip=original, new_zip=updated,
                  changes={"draft": str(path), "new": str(path)})
        rows = self.call("hash_zip", zip=updated)["entries"]
        self.assertEqual({i["path"]: i["sha256"] for i in rows},
                         dict(keep=sha(b"keep"), draft=sha(b"done!"), new=sha(b"done!")))
        self.call("replace_file", path=original, backup=backup, expected_sha256=before, **{"with": updated})
        self.assertEqual(original.read_bytes(), updated.read_bytes())
        self.assertEqual(sha(backup.read_bytes()), before)
        page = self.call("hash_tree", folder=self.root, limit=1)
        self.assertEqual(page["next_offset"], 1)
        self.assertEqual(len(self.call("hash_tree", folder=self.root, offset=1)["entries"]), 3)
        self.assertEqual(self.call("hash_tree", folder=self.game)["entries"],
                         [dict(path="draft", size=5, sha256=sha(b"done!"))])
        rows = [json.loads(r) for r in (rt.STATE / "folder-writes.jsonl").read_text().splitlines()]
        self.assertEqual((rows[-1]["tool"], rows[-1]["path"], rows[-1]["before"], rows[-1]["after"]),
                         ("replace_file", str(original), before, sha(original.read_bytes())))
        self.assertEqual(rows[-1]["phase"], "committed")
        self.prompt.assert_not_awaited()

    def test_binary(self):
        photo = self.root / "new.jpg"
        data = base64.b64encode(b"123").decode()
        self.call("write_binary", True, path=photo, base64=data, offset=0, final_sha256=sha(b"wrong"))
        self.assertFalse(photo.exists())
        self.assertEqual(self.call("write_binary", path=photo, base64=data, offset=0)["next_offset"], 3)
        self.assertFalse(photo.exists())
        self.call("write_binary", True, path=photo, base64=data, offset=2)
        self.call("write_binary", path=photo, base64=data, offset=3, final_sha256=sha(b"123123"))
        self.assertEqual(photo.read_bytes(), b"123123")
        self.call("write_binary", True, path=photo, base64=data, offset=0, final_sha256=sha(b"123"),
                  expected_sha256=sha(b"123123"))
        self.assertEqual(photo.read_bytes(), b"123123")
        self.prompt.assert_not_awaited()

    def test_protection(self):
        self.game.mkdir()
        path = self.game / "draft"
        path.write_bytes(b"original")
        link = self.game / "junction"
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(self.temp)], check=True, capture_output=True)
        self.addCleanup(link.rmdir)
        saved = self.root / "warm-road-source-before-yesterday.zip"
        saved.write_bytes(b"old")
        new = self.game / "new"
        new.write_bytes(b"new")
        for target in [self.root / name for name in ("Warm Road test cards.pdf", "clips/a",
                       "shared-photo-samples/a", "_ref/a", "other.txt", "game/../oops", "game/a:stream",
                       "game/SHORTN~1/x", "game/junction/out")] + [saved, r"\\server\share\x"]:
            kwargs = {"expected_sha256": sha(b"old")} if target == saved else {}
            self.call("write_file", True, path=target, content="bad", **kwargs)
        self.call("create_directory", True, path=self.root / "clips")
        self.call("create_directory", True, path=self.game / "junction" / "bad")
        self.call("write_file", True, path=path, content="bad")
        self.call("write_file", True, path=path, content="bad", expected_sha256=sha(b"wrong"))
        self.call("copy_file", True, **{"from": path, "to": saved})
        self.call("copy_file", True, **{"from": saved, "to": path})
        self.call("copy_file", True, **{"from": saved, "to": self.temp / "out"})
        self.call("move_file", True, source=path, destination=saved)
        self.call("write_pdf", True, path=self.root / "Warm Road test cards.pdf", content="x")
        self.call("replace_file", True, path=path, backup=saved, expected_sha256=sha(b"original"),
                  **{"with": new})
        self.call("replace_file", True, path=path, backup=saved, expected_sha256=sha(b"old"), **{"with": new})
        self.assertEqual(saved.read_bytes(), b"old")
        self.assertEqual(path.read_bytes(), b"original")
        self.assertFalse((self.temp / "out").exists())
        self.prompt.assert_not_awaited()
        self.call("write_file", True, path=self.temp / "outside", content="x")
        self.assertFalse((self.temp / "outside").exists())
        self.assertEqual(self.prompt.await_count, 1)
        self.assertEqual(self.call("run_powershell", command="Write-Output 1")["status"], "not_approved")
        self.assertEqual(self.prompt.await_count, 2)

    def test_expiry_revocation_and_deny(self):
        target = self.root / "README.md"
        self.settings.update(lambda p: p["rules"].append(
            dict(client="claude", tool="write_file", path=str(target), effect="deny")))
        self.call("write_file", True, path=target, content="x")
        self.settings.update(lambda p: p.update(rules=[]))
        rows = folder_grants.load()
        rows[-1].issued -= 86401
        rows[-1].expires -= 86401
        rt.seal(folder_grants.store(), folder_grants.GRANTS.dump_json(rows))
        self.call("write_file", True, path=target, content="x")
        self.call("hash_tree", True, folder=self.root)
        self.assertFalse(self.grant.active(self.grant.expires))
        self.owner("folder-revoke", self.grant.id)
        self.call("hash_tree", True, folder=self.root)
        self.assertFalse(target.exists())
        self.prompt.assert_not_awaited()

    def test_mid_write_revoke(self):
        target = self.root / "README.md"
        original = folder_tools.Request.prepare

        def revoke_after_staging(request, temp):
            data = original(request, temp)
            self.owner("folder-revoke", self.grant.id)
            return data

        with patch.object(folder_tools.Request, "prepare", revoke_after_staging):
            self.call("write_file", True, path=target, content="x")
        self.assertFalse(target.exists())
        self.prompt.assert_not_awaited()

    def test_client_and_mode(self):
        state = self.call("bridge_status")
        self.assertEqual(state["client"], "claude")
        self.assertIn(str(self.root), [g["root"] for g in state["folder_grants"]])
        server = bridge.create_server(self.temp, "chatgpt")
        with TestClient(server.http_app(stateless_http=True, json_response=True, path="/mcp")) as other:
            other.headers.update({"Accept": "application/json, text/event-stream"})
            with patch.object(self, "app", other):
                self.assertEqual(self.call("bridge_status")["folder_grants"], [])
                self.call("hash_tree", True, folder=self.root)
                self.call("write_binary", True, path=self.root / "other.jpg", offset=0,
                          base64="eA==", final_sha256=sha(b"x"))
        self.settings.update(lambda p: p.update(mode="manual"))
        try:
            self.call("write_file", True, path=self.root / "README.md", content="x")
        finally:
            self.settings.update(lambda p: p.update(mode="scoped"))
        self.prompt.assert_not_awaited()

    def test_move_no_overwrite_even_if_approved(self):
        source, dest = self.temp / "one", self.temp / "two"
        source.write_bytes(b"a")
        dest.write_bytes(b"b")
        with patch.object(bridge, "request_approval", AsyncMock(return_value=True)):
            self.call("move_file", True, source=source, destination=dest)
        self.assertEqual((source.read_bytes(), dest.read_bytes()), (b"a", b"b"))

    def test_parallel_hashes_same_grant(self):
        archive = self.root / "sample.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("entry", b"sample")
        digest = folder_tools.archives.digest
        entered, release = Event(), Event()

        def hold_first(stream):
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(15))
            return digest(stream)

        # Hold one ZIP reader open while both kinds of reader hash the same file.
        with patch.object(folder_tools.archives, "digest", hold_first), ThreadPoolExecutor(6) as pool:
            first = pool.submit(self.call, "hash_zip", zip=archive)
            try:
                self.assertTrue(entered.wait(5))
                trees = [pool.submit(self.call, "hash_tree", folder=self.root) for _ in range(3)]
                zips = [pool.submit(self.call, "hash_zip", zip=archive) for _ in range(2)]
                for job in trees:
                    self.assertEqual(job.result(timeout=5)["entries"][0]["sha256"], sha(archive.read_bytes()))
                for job in zips:
                    self.assertEqual(job.result(timeout=5)["entries"][0]["sha256"], sha(b"sample"))
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["entries"][0]["sha256"], sha(b"sample"))
        self.prompt.assert_not_awaited()

    def test_hash_locks_exclude_writers(self):
        lock = folder_tools.grant_lock
        with lock(self.grant.id, reader=True), lock(self.grant.id, reader=True):
            with self.assertRaisesRegex(ToolError, "Retry shortly"):
                with lock(self.grant.id, reader=False, timeout=0):
                    self.fail("Writer entered while hashes were active")
        with lock(self.grant.id, reader=False):
            for reader in (True, False):
                with self.assertRaisesRegex(ToolError, "Retry shortly"):
                    with lock(self.grant.id, reader=reader, timeout=0):
                        self.fail("Concurrent access during a write")
        self.call("write_file", path=self.root / "README.md", content="released")

    def test_queued_hash_rechecks_revocation(self):
        lock = folder_tools.grant_lock
        queued = Event()

        def observed_lock(*args, **kwargs):
            queued.set()
            return lock(*args, **kwargs)

        with ThreadPoolExecutor(1) as pool, patch.object(folder_tools, "grant_lock", observed_lock):
            with lock(self.grant.id, reader=False):
                pending = pool.submit(self.call, "hash_tree", True, folder=self.root)
                self.assertTrue(queued.wait(5))
                self.owner("folder-revoke", self.grant.id)
            pending.result(timeout=3)
        self.prompt.assert_not_awaited()

    def test_large_zip(self):
        source = self.root / "old.zip"
        dest = self.root / "out.zip"
        h = hashlib.sha256()
        with ZipFile(source, "w") as z, z.open("big", "w") as f:
            for _ in range(90):
                block = os.urandom(1024 * 1024)
                h.update(block)
                f.write(block)
        start = time.monotonic()
        self.call("build_zip", source_zip=source, changes={}, new_zip=dest)
        middle = time.monotonic()
        self.assertEqual(self.call("hash_zip", zip=dest)["entries"][0]["sha256"], h.hexdigest())
        end = time.monotonic()
        print(f"90 MiB ZIP build {middle-start:.2f}s hash {end-middle:.2f}s")
        self.assertLess(max(middle-start, end-middle), 25)
        self.call("build_zip", True, source_zip=source, changes={}, new_zip=dest)
        self.prompt.assert_not_awaited()
