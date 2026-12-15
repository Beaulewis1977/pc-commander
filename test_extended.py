import base64
import hashlib
import json
import re
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from starlette.testclient import TestClient

import bridge
from gemini_auth import GeminiAuthorization, enable_pairing


class ExtendedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def setup_client(self, local_drives=()):
        self.approval = self.enterContext(patch.object(bridge, "request_approval", return_value=True))
        server = bridge.create_server(self.root, "stdio", extended=True, local_drives=local_drives)
        return await self.enterAsyncContext(Client(server))

    async def text(self, client, tool, **arguments):
        response = await client.call_tool(tool, arguments)
        return "\n".join(block.text for block in response.content if block.type == "text")

    async def test_local_drive_mode_reaches_a_sibling_and_still_approves_writes(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sample = outside / "outside.md"
        sample.write_text("External folder fixture", encoding="utf-8")
        (self.root / "inside.txt").write_text("Shared folder fixture", encoding="utf-8")
        drive = Path(outside.anchor)
        client = await self.setup_client((drive,))

        self.assertIn("External folder fixture", await self.text(client, "read_file", path=str(sample)))
        result = (await client.call_tool("read_text_file", {"path": str(sample)})).data
        self.assertEqual(result["path"], str(sample))
        self.assertTrue((await client.call_tool("list_files", {"folder": str(drive)})).data["entries"])
        self.assertIn("outside.md", await self.text(client, "list_directory", path=str(outside), depth=1))
        found = await client.call_tool("find_files", {"folder": str(outside), "query": "outside"})
        self.assertEqual(found.data["entries"], [{"path": str(sample), "type": "file"}])
        self.assertIn("Shared folder fixture", await self.text(client, "read_file", path="inside.txt"))
        self.assertEqual((await client.call_tool("who_am_i", {})).data["local_drives"], [str(drive)])

        written = outside / "approved.txt"
        self.approval.return_value = False
        with self.assertRaisesRegex(ToolError, "declined"):
            await self.text(client, "write_file", path=str(written), content="approved edit")
        self.assertFalse(written.exists())
        self.approval.return_value = True
        await self.text(client, "write_file", path=str(written), content="approved edit")
        self.assertEqual(written.read_text(encoding="utf-8").strip(), "approved edit")
        with self.assertRaisesRegex(ToolError, "local Windows drive"):
            await self.text(client, "read_file", path=r"\\server\share\outside.md")
        with self.assertRaises(ToolError):
            await self.text(client, "read_file", path="../outside.md")
        shell = await client.call_tool("run_powershell", {"folder": str(outside), "command": "(Get-Location).Path"})
        self.assertEqual(shell.data["output"].strip(), str(outside))

    async def test_read_edit_save_and_rename_multiple_formats(self):
        client = await self.setup_client()
        await self.text(client, "create_directory", path="docs")
        await self.text(client, "write_file", path="docs/note.md", content="# Bridge Markdown\nFirst draft\n")
        await self.text(client, "write_file", path="docs/note.md", content="Appended paragraph\n", mode="append")
        self.assertIn("Appended paragraph", await self.text(client, "read_file", path="docs/note.md"))
        await self.text(client, "edit_block", file_path="docs/note.md", old_string="First draft", new_string="Final draft")
        await self.text(client, "move_file", source="docs/note.md", destination="docs/final.md")
        self.assertIn("Final draft", (self.root / "docs/final.md").read_text())
        self.assertIn("final.md", await self.text(client, "list_directory", path="docs", depth=1))
        self.assertIn("isFile: true", await self.text(client, "get_file_info", path="docs/final.md"))
        self.assertIn("Final draft", await self.text(client, "read_multiple_files", paths=["docs/final.md"]))

        await self.text(client, "write_file", path="office.docx", content="# Word fixture\nDocument body marker.")
        self.assertIn("Document body marker", await self.text(client, "read_file", path="office.docx"))
        await self.text(client, "write_file", path="table.xlsx", content='[["Cell marker",42]]')
        self.assertIn("Cell marker", await self.text(client, "read_file", path="table.xlsx"))
        (self.root / "pixel.png").write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        ))
        image = await client.call_tool("read_file", {"path": "pixel.png"})
        self.assertTrue(any(block.type == "image" for block in image.content))

        pdf = await self.text(client, "write_pdf", path="guide.pdf", content="# PDF fixture\nLocal PDF marker.")
        self.assertTrue((self.root / "guide.pdf").exists(), pdf)
        self.assertIn("Local PDF marker", await self.text(client, "read_file", path="guide.pdf"))

        self.approval.return_value = False
        with self.assertRaisesRegex(ToolError, "declined"):
            await self.text(client, "write_file", path="declined.md", content="should stay absent")
        self.assertFalse((self.root / "declined.md").exists())
        with self.assertRaises(ToolError):
            await self.text(client, "read_file", path="../outside.md")

    async def test_search_and_persistent_terminal_tools(self):
        client = await self.setup_client()
        (self.root / "hit.md").write_text("unique_bridge_search_marker", encoding="utf-8")
        started = await self.text(client, "start_search", path=".", pattern="unique_bridge_search_marker",
                                  searchType="content", literalSearch=True, timeout_ms=1000)
        session = re.search(r"search_[\w-]+", started)
        self.assertIsNotNone(session, started)
        search_id = session.group()
        self.assertIn(search_id, await self.text(client, "list_searches"))
        self.assertIn("hit.md", await self.text(client, "get_more_search_results", sessionId=search_id))
        await self.text(client, "stop_search", sessionId=search_id)

        process = await self.text(client, "start_process", command="node -i", timeout_ms=1500)
        pid_match = re.search(r"PID[: ]+(\d+)", process, re.IGNORECASE)
        self.assertIsNotNone(pid_match, process)
        pid = int(pid_match[1])
        self.assertIn(str(pid), await self.text(client, "list_sessions"))
        interaction = await self.text(client, "interact_with_process", pid=pid,
                                      input="console.log('bridge-interactive-ok')", timeout_ms=4000)
        tail = await self.text(client, "read_process_output", pid=pid, offset=-20)
        self.assertIn("bridge-interactive-ok", interaction + tail)
        self.assertTrue(await self.text(client, "list_processes"))
        self.assertTrue(await self.text(client, "force_terminate", pid=pid))
        process_two = await self.text(client, "start_process", command="node -i", timeout_ms=1200)
        pid_two = re.search(r"PID[: ]+(\d+)", process_two, re.IGNORECASE)
        self.assertIsNotNone(pid_two, process_two)
        self.assertTrue(await self.text(client, "kill_process", pid=int(pid_two[1])))
        config = await self.text(client, "get_config")
        self.assertEqual(json.loads(config.split("\n", 1)[1])["allowedDirectories"], [str(self.root)])
        self.assertTrue(await self.text(client, "set_config_value", key="fileReadLineLimit", value=400))
        self.assertTrue(await self.text(client, "get_recent_tool_calls", maxResults=3))

    async def test_google_pairing_denies_others_and_survives_restart(self):
        key = secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(key.encode()).digest()
        approve = AsyncMock(return_value=True)
        auth = GeminiAuthorization("https://example.com", self.root, key_hash, approve)
        callback = AnyUrl("https://oauth-redirect.googleusercontent.com/r/bridge-test")
        client = OAuthClientInformationFull(client_id="test-client", redirect_uris=[callback])
        invalid = OAuthClientInformationFull(client_id="invalid", redirect_uris=[AnyUrl("https://example.org/r/test")])
        with self.assertRaises(RegistrationError):
            await auth.register_client(invalid)
        with self.assertRaises(RegistrationError):
            await auth.register_client(client)
        params = AuthorizationParams(state="state", scopes=[], code_challenge="A" * 43,
                                     redirect_uri=callback, redirect_uri_provided_explicitly=True)
        with self.assertRaises(AuthorizeError):
            await auth.authorize(client, params)
        enable_pairing(self.root)
        await auth.register_client(client)
        redirect = await auth.authorize(client, params)
        code = parse_qs(urlsplit(redirect).query)["code"][0]
        token = await auth.exchange_authorization_code(client, await auth.load_authorization_code(client, code))
        self.assertIsNone(await auth.load_authorization_code(client, code))
        recovered = GeminiAuthorization("https://example.com", self.root, key_hash, approve)
        self.assertIsNotNone(await recovered.load_access_token(token.access_token))
        self.assertIsNotNone(await recovered.load_access_token(key))
        self.assertNotIn(token.access_token.encode(), recovered.store.read_bytes())
        self.assertEqual(approve.await_count, 1)

    def test_http_oauth_discovery_pkce_and_authenticated_tools(self):
        origin = "https://example.com"
        resource = origin + "/mcp"
        callback = "https://oauth-redirect.googleusercontent.com/r/bridge-test"
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        key = secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(key.encode()).digest()
        auth = GeminiAuthorization(origin, self.root, key_hash, AsyncMock(return_value=True))
        server = bridge.create_server(self.root, "claude", key_hash, extended=True, auth_provider=auth)
        app = server.http_app(stateless_http=True, json_response=True, path="/mcp")
        options = {"client_name": "Gemini", "redirect_uris": [callback], "token_endpoint_auth_method": "none"}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        headers = {"Accept": "application/json, text/event-stream"}
        with TestClient(app, base_url=origin) as http:
            self.assertEqual(http.post("/mcp", json=call, headers=headers).status_code, 401)
            self.assertEqual(http.get("/.well-known/oauth-protected-resource/mcp").json()["resource"], resource)
            metadata = http.get("/.well-known/oauth-authorization-server").json()
            self.assertIn("S256", metadata["code_challenge_methods_supported"])
            self.assertEqual(http.post(metadata["registration_endpoint"], json=options).status_code, 400)
            enable_pairing(self.root)
            registered = http.post(metadata["registration_endpoint"], json=options)
            self.assertEqual(registered.status_code, 201)
            client_id = registered.json()["client_id"]
            authorized = http.get(metadata["authorization_endpoint"], params={
                "client_id": client_id, "redirect_uri": callback, "response_type": "code", "state": "test",
                "resource": resource, "code_challenge_method": "S256", "code_challenge": challenge,
            }, follow_redirects=False)
            code = parse_qs(urlsplit(authorized.headers["location"]).query)["code"][0]
            data = {"grant_type": "authorization_code", "client_id": client_id, "code": code,
                    "redirect_uri": callback, "resource": resource}
            invalid = http.post(metadata["token_endpoint"], data={**data, "code_verifier": secrets.token_urlsafe(48)})
            self.assertIn(invalid.status_code, (400, 401))
            self.assertEqual(invalid.json()["error"], "invalid_grant")
            tokens = http.post(metadata["token_endpoint"], data={**data, "code_verifier": verifier})
            self.assertEqual(tokens.status_code, 200, tokens.text if tokens.status_code != 200 else None)
            for bearer in (tokens.json()["access_token"], key):
                result = http.post("/mcp", json=call, headers={**headers, "Authorization": "Bearer " + bearer})
                self.assertEqual(result.status_code, 200)
                self.assertIn("write_file", {tool["name"] for tool in result.json()["result"]["tools"]})
                status = http.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "bridge_status", "arguments": {}}},
                    headers={**headers, "Authorization": "Bearer " + bearer})
                actual = status.json()["result"]["structuredContent"]["client"]
                self.assertEqual(actual.split("/")[0], "claude" if bearer == key else "gemini")
