"""Offline checks for the generated MCP configuration."""
import json
from pathlib import Path
import tomllib
import unittest

import client_setup


class SetupTests(unittest.TestCase):
    def test_both_formats_preserve_paths_and_label(self):
        root = Path(r"C:\User Files\Demo\pc-commander")
        entry = client_setup.entry(root, "demo-1")
        self.assertEqual(json.loads(client_setup.render(entry, "json"))["mcpServers"]["pc-commander"], entry)
        self.assertEqual(tomllib.loads(client_setup.render(entry, "toml"))["mcp_servers"]["pc-commander"], entry)
        self.assertEqual(entry["command"], str(root / ".venv" / "Scripts" / "python.exe"))
        self.assertEqual(entry["args"], ["-I", "-u", str(root / "bridge.py"), "stdio",
                                         "--local-profile", "demo-1"])
