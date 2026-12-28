# PC Commander for Windows

Give your AI apps a connection to files, PowerShell and system diagnostics on your own Windows PC. **PC MCP Bridge** runs locally and exposes 43 Model Context Protocol (MCP) tools. Start with a shared folder and a Windows confirmation dialog for writes and commands. Add providers and optional automation as you need them.

[Connect your apps](PROVIDERS.md) · [Permissions and monitoring](OPERATIONS.md) · [Upgrade or roll back](MIGRATION.md) · [Instructions for setup agents](AGENTS.md)

## Give this to a setup agent

Use an agent that can run PowerShell **on the target Windows PC**. Copy the whole request below. A web chat without PC access can guide you through the steps.

> Set up https://github.com/Beaulewis1977/pc-commander on my Windows PC. Read README.md, AGENTS.md and PROVIDERS.md first. Check for an existing installation. Ask which AI apps I use, set up each supported route, and preserve my other settings. Start with shared-folder access and manual approvals. Run the standalone check, then verify a real read from each app. Let me handle sign-ins, keys and consent locally. Ask before enabling a public endpoint, startup, broader file access or automatic approvals. Report which connections passed and what still needs me.

Every installation uses its owner's accounts, keys and settings. Cloning this repository grants no access to someone else's PC. The bridge has no subscription or per-call meter. Provider, model, network and account restrictions still apply.

## First install

Use a signed-in Windows session and ordinary PowerShell. Install [Git](https://git-scm.com/download/win), [Node.js 22.12+ with npm](https://nodejs.org/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Reopen PowerShell after installing them. uv manages Python 3.12. PDF rendering also needs Chrome. If you already have a bridge, follow [migration](MIGRATION.md) first.

```powershell
$install = Join-Path $HOME 'Projects\pc-commander'
if (Test-Path -LiteralPath $install) { throw 'Existing folder. See MIGRATION.md before continuing.' }
git clone https://github.com/Beaulewis1977/pc-commander.git $install
if ($LASTEXITCODE) { throw 'Clone failed' }
Set-Location -LiteralPath $install
.\Start.ps1 Setup
if ($LASTEXITCODE) { throw 'Setup failed' }
.\.venv\Scripts\python.exe -I client_setup.py --check
```

If you downloaded a ZIP, extract it to a permanent local folder, open PowerShell there and run the last three lines. Review downloaded scripts before unblocking individual files. Keep the installation out of synced folders. Setup uses the lockfiles, creates `shared\bridge-test.txt` if missing and leaves all connectors, drive expansion, startup and automatic grants off on a fresh installation.

**Expected result** — `Standalone stdio OK | 43 tools`, a local profile ID, `manual` and `shared fixture OK`. The check starts and closes a temporary local worker. It does not configure an application. Run all subsequent commands from the installation folder.

## Choose your providers

| App | Connection | Setup |
|---|---|---|
| ChatGPT web | OpenAI Secure MCP Tunnel to local stdio | [Create or reuse a tunnel](PROVIDERS.md#chatgpt-web) |
| Claude web | Authenticated public HTTPS with a bearer key | [Start HTTPS](PROVIDERS.md#shared-https) and [connect Claude](PROVIDERS.md#claude-web) |
| Gemini web | Same HTTPS endpoint with OAuth and a one-time local approval | [Start HTTPS](PROVIDERS.md#shared-https) and [pair Gemini](PROVIDERS.md#gemini-web) |
| Claude Desktop, Claude Code, Gemini CLI, Google Antigravity | App-launched local stdio if supported by the installed client | [Generate JSON](PROVIDERS.md#local-apps) |
| Codex desktop and CLI | Local stdio via the active Codex configuration | [Generate TOML](PROVIDERS.md#local-apps) |
| Other MCP hosts, including local model managers | Depends on the host's transport and ability to call external tools | [Check compatibility](PROVIDERS.md#other-hosts) |

For a quick local connection, generate **one** snippet for the host you use. These commands print absolute paths for this machine. They never write app settings.

```powershell
.\.venv\Scripts\python.exe -I -X utf8 client_setup.py --profile claude-desktop --format json
.\.venv\Scripts\python.exe -I -X utf8 client_setup.py --profile codex --format toml
```

Merge only the new server entry. Then ask **each app**, in its own chat, to use PC Commander to call `bridge_status`, `who_am_i` and `read_text_file` on `bridge-test.txt`. Expect `The PC MCP Bridge can read this file.` Verify the client label and a fresh event with `.\Manage.ps1 calls`. A service can be ready even if the app has no working connection.

## What you can do

| Task | Tools |
|---|---|
| Browse and search | `list_files`, `find_files`, `list_directory`, `start_search`, `get_more_search_results`, `list_searches`, `stop_search` |
| Read files and metadata | `read_text_file`, `read_file`, `read_multiple_files`, `get_file_info` |
| Create, edit and organize | `create_directory`, `write_file`, `edit_block`, `move_file`, `write_pdf` |
| [Temporary project access](OPERATIONS.md#temporary-folder-grants) | `hash_tree`, `hash_zip`, `copy_file`, `write_binary`, `build_zip`, `replace_file` |
| Run PowerShell and work with terminal sessions | `run_powershell`, `start_process`, `read_process_output`, `interact_with_process`, `list_sessions`, `list_processes`, `force_terminate`, `kill_process` |
| Inspect configuration and usage | `get_config`, `set_config_value`, `get_recent_tool_calls`, `list_devices`, `who_am_i`, `get_usage_stats` |
| Diagnose the PC and bridge | `bridge_status`, `system_health`, `process_tree`, `resource_history`, `watchdog_status`, `bridge_events`, `git_inspect` |

The bridge combines native Windows tools with the pinned [Desktop Commander engine](https://github.com/wonderwhy-er/DesktopCommanderMCP). Read text, Markdown, code, CSV, JSON, supported images, Word, Excel and PDF files. Use `edit_block` for targeted edits. For an existing nonempty file, explicitly choose `append` or `rewrite`. Rewrite replaces the contents. Moves require one rule covering both paths. Git inspection supports status, HEAD and branches in ordinary checkouts.

## Choose how writes work

| Mode | Sensitive actions |
|---|---|
| Manual, the default | Ask on the PC. One approval covers one request. |
| Read-only | Refuse writes and commands. Some read tools still expose system information. |
| Scoped | Automatically approve matching grants and ask about other sensitive calls. |
| Unattended | Require **both** a trusted client and a matching grant. Otherwise deny without prompting. |

Explicit denies win. Ordinary reads remain available inside the configured boundary unless denied. Trust alone gives no write permission. A provider's own approval controls are independent. `bridge_status` shows the current mode, not a guarantee that an individual path or tool is allowed.

For a single project job in scoped mode, [issue a temporary folder grant](OPERATIONS.md#temporary-folder-grants). The owner picks one client, writable names and an expiry up to 24 hours away. Matching file calls run without Windows prompts. Existing files require their current SHA-256.

**Example for the owner** — on a fresh installation, allow ChatGPT to create folders, write, append, edit and move items in one disposable folder for 15 minutes. Changing mode affects the whole bridge. Review existing rules and trust before using this on a configured PC.

```powershell
$folder = New-Item -ItemType Directory -Path (Join-Path .\shared ('Trial-' + [guid]::NewGuid().ToString('N')))
foreach ($tool in 'create_directory','write_file','edit_block','move_file') {
    .\Manage.ps1 allow chatgpt $tool --project $folder.FullName --minutes 15
    if ($LASTEXITCODE) { throw 'Review rules before continuing' }
}
.\Manage.ps1 rules
.\Manage.ps1 mode unattended --trust chatgpt --minutes 15
$folder.Name
```

Ask ChatGPT to create a new note inside the printed folder, append one line and read it back. Use `.\Manage.ps1 manual` to stop automatic approvals immediately. See [owner controls](OPERATIONS.md) for revocation, other clients, time limits and project grants.

**Other folders** — use a dedicated shared root for a specific project whenever possible. `.\Start.ps1 UseAllLocalDrives` expands file access for **every connector** after restart, including reads outside write grants. `.\Start.ps1 UseSharedFolder` reverses that setting after restart. The Projects, Documents and Downloads permissions in the operations guide are optional. No personal paths or grants are bundled.

## Background operation and recovery

The [optional supervisor](PROVIDERS.md#optional-background-operation) manages separate ChatGPT, HTTPS and watchdog jobs, checks readiness, retries failures with backoff and can start after Windows sign-in. Local stdio workers belong to their apps. The watchdog records CPU, RAM, process activity and available GPU and temperature readings. Start with monitoring only. [Watchdog settings and limits](OPERATIONS.md#watchdog-and-diagnostics)

```powershell
.\Manage.ps1 status
.\Manage.ps1 calls
.\Manage.ps1 warnings
.\Manage.ps1 help
```

For urgent disconnection use `.\Manage.ps1 emergency`. It can interrupt active work. Verify the block and review [recovery steps](OPERATIONS.md) before resuming. Keep a separate backup of important files.

## Security and troubleshooting

- **Dependency warning** — on December 14, 2026, `npm.cmd audit --omit=dev` reported four high and six moderate findings, including affected parent packages in the pinned Desktop Commander tree. See the advisories for [glob](https://github.com/advisories/GHSA-c6wh-w8c3-cv3g), [unzipper](https://github.com/advisories/GHSA-2756-j7rr-9464), [uuid](https://github.com/advisories/GHSA-w5hq-g745-h8pq) and [zod](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5). Keep the share limited to trusted files. Avoid processing untrusted documents or archives.
- Use this as a **personal bridge**. Only connect accounts you control and trust. Connectors on the same HTTPS worker share an engine. Treat session history, searches, process details and diagnostic metadata as potentially visible across those clients.
- A shared folder constrains direct file operations. Approved shell commands and native agent tools can reach anything your Windows account can access. Code in writable projects can run later during builds. Keep credentials, backups, profiles and startup files outside grants. Content returned to an AI app may go to its provider.
- **Write denied immediately** — check `.\Manage.ps1 rules`, `.\Manage.ps1 events`, the caller, path, both move endpoints, operation and expiry. The running release uses a combined error for policy denial, rejection and timeout. Confirm the actual audit decision.
- **No tools or failed standalone check** — verify `node.exe --version` and `uv --version` in a new PowerShell window, use a fresh install for `--check` and verify the app's executable and script paths. A missing watchdog is normal before starting it. Check local prompts, provider eligibility and tool refresh separately.
- **Maintenance** — review the pinned dependency tree before handling sensitive files. Use `npm.cmd audit --omit=dev` to check advisories. Avoid automatic dependency changes on a running installation. For a regression run in a separate unconfigured clone use `uv run --locked python -X utf8 -m unittest discover -v` after setup. Tests use temporary files and local processes.
- Share the GitHub URL or its source archive. Never distribute an installed folder, `private`, `shared`, logs, generated client settings or policy exports.

---

## Author and support

**Designed and built by Beau Lewis**
📧 [BLewisxx@gmail.com](mailto:BLewisxx@gmail.com)

If PC Commander helps you and you'd like to support more projects like this, any contribution is
hugely appreciated. Your support goes directly toward building more tools that help real people.

<p align="left">
  <a href="https://venmo.com/u/beauintulsa"><img src="https://img.shields.io/badge/Venmo-%40beauintulsa-3D95CE?logo=venmo&logoColor=white&style=for-the-badge" alt="Venmo @beauintulsa" /></a>
  &nbsp;
  <a href="https://ko-fi.com/beaulewis"><img src="https://img.shields.io/badge/Ko--fi-%2Fbeaulewis-FF5E5B?logo=ko-fi&logoColor=white&style=for-the-badge" alt="Ko-fi /beaulewis" /></a>
</p>

- **Venmo** [@beauintulsa](https://venmo.com/u/beauintulsa)
- **Ko-fi** [ko-fi.com/beaulewis](https://ko-fi.com/beaulewis)

Thank you for checking out PC Commander. 💚
