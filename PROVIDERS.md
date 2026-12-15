# Connect your AI apps

Run [first install](README.md#first-install) once on Windows, then choose the routes you actually use. Keep the PC awake and signed in. The owner must be present for Windows confirmations. One person's trusted accounts can share the bridge. Avoid connecting mutually untrusted users. For each provider complete the [live check](#verify-each-application).

## Local apps

Local stdio needs no public URL, tunnel, API key, scheduled task or separate foreground terminal. An app starts its own bridge. Generate the entry from the installation directory. Use a distinct lowercase label for each separate configuration.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -I -X utf8 client_setup.py --profile claude-desktop --format json
& $python -I -X utf8 client_setup.py --profile gemini-cli --format json
& $python -I -X utf8 client_setup.py --profile antigravity --format json
& $python -I -X utf8 client_setup.py --profile codex --format toml
```

1. Back up the existing configuration privately. Check whether the client already has this bridge. Preserve unrelated servers, comments, settings and credentials. Do not add a second copy of the same server.
2. Merge the generated `pc-commander` entry under the existing `mcpServers` object for JSON, or the `[mcp_servers.pc-commander]` table for TOML. A host with a form takes the printed executable and a separate argument for each array item. The executable is Python. The script path, `stdio` and options are arguments.
3. Validate the saved syntax. Reload only that server if the host supports it. Otherwise save work before an approved app restart. The app needs `node.exe` on PATH. Run `.\Manage.ps1 profile codex` with the corresponding label to predict the expected `local/<digest>`. These are permission labels within one Windows account. A program with the same user rights can choose the same label.

| Host | Where to put the entry |
|---|---|
| [Claude Desktop](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop) | Open the desktop app's developer configuration. The usual Windows file is `%APPDATA%\Claude\claude_desktop_config.json`. Merge the JSON entry. |
| [Claude Code](https://code.claude.com/docs/en/mcp) | Prefer the user-scoped CLI command below for native Windows. Project-scoped entries should never put personal paths or keys into a shared repository. |
| [Codex desktop and CLI](https://developers.openai.com/codex/mcp/) | Merge the TOML table into the active Codex home configuration, normally `%USERPROFILE%\.codex\config.toml`. If both apps use that file, add the table once and test each app separately. |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | Use the JSON entry in the active user settings, normally `%USERPROFILE%\.gemini\settings.json`. This is separate from Gemini web. |
| [Google Antigravity](https://antigravity.google/docs/mcp/) | Use the installed edition's MCP server editor. If it accepts stdio JSON, merge the generated entry in the active user configuration. Confirm transport and schema first. |

For Claude Code on Windows, check `claude mcp list` before adding anything. When the owner wants a user-level entry and there is no conflict, run from the bridge directory.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$script = (Resolve-Path .\bridge.py).Path
claude mcp add --transport stdio --scope user pc-commander -- $python -I -u $script stdio --local-profile claude-code
claude mcp list
```

The bridge limits concurrent local stdio transports to eight. A shared profile does not combine processes. If capacity is exhausted, close unused connections through their owning clients. Do not terminate unrelated workers.

## ChatGPT web

This route requires a workspace that supports [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) and custom MCP connections. A local Codex integration uses a separate identity.

1. In the [OpenAI Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels), choose the right organization and workspace. Reuse a dedicated tunnel or create one. Creating or editing requires Tunnels Read + Manage. For the PC use a separate restricted runtime key with Tunnels Read + Use.
2. In a dedicated owner PowerShell window run the following. On first use the script downloads the official tunnel client and verifies the release SHA-256. Enter the tunnel ID and restricted key at the local prompts. The script also honors an existing `CONTROL_PLANE_API_KEY`, so use a clean shell without unrelated credentials.

```powershell
.\Start.ps1 ChatGPT
```

3. Keep the window open. In the [ChatGPT workspace](https://chatgpt.com/plugins), add a custom MCP server using the tunnel, select that tunnel and enable the connector. The tunnel authenticates this route and launches a private stdio process. If asked for separate server authentication, select none **only for this tunnel route**. Never expose an unauthenticated HTTP endpoint.
4. Test in a fresh chat. Expect `chatgpt`. If unavailable, check workspace permissions and provider support. Stop a foreground session with Ctrl+C. Do not start a duplicate tunnel.

## Shared HTTPS

Claude web and Gemini web use one local worker. A public HTTPS endpoint is optional and exposes the listener to internet traffic. Obtain explicit owner approval first. Do not forward router ports, disable authentication or replace an existing route. Keep the bridge on loopback.

1. Install and sign in to [Tailscale](https://tailscale.com/download/windows) if using [Funnel](https://tailscale.com/docs/features/tailscale-funnel). Check existing routes first. Stop if port 443 serves something else or port 8765 is occupied. Use your administrator's guidance on managed networks.
2. For a **new** HTTPS installation generate one local bearer key, even if initially using only Gemini. `NewClaudeKey` copies it to the clipboard and stores its hash. The owner should save it in a password manager and clear clipboard history as appropriate. Repeating the command rotates the key and breaks existing bearer connections after restart.

```powershell
tailscale funnel status
.\Start.ps1 NewClaudeKey
```

3. Only after confirming the route is free and approved, enable it. [Funnel command reference](https://tailscale.com/docs/reference/tailscale-cli/funnel)

```powershell
tailscale funnel --bg --https=443 8765
tailscale funnel status
```

4. Use the actual HTTPS origin displayed by Funnel, **without** `/mcp`. Keep this foreground window open.

```powershell
$origin = (Read-Host 'Public HTTPS origin without /mcp').TrimEnd('/')
.\Start.ps1 Claude -PublicUrl $origin
```

The connector URL is the origin plus `/mcp`. Bare `.\Start.ps1 Claude` provides bearer access without Gemini OAuth. The same engine serves both providers. Only pair accounts trusted with one another's shared sessions and metadata. For local HTTP inspection a compatible host can use `http://127.0.0.1:8765/mcp` with the owner-approved bearer. That grants the same Claude identity.

To stop the foreground bridge use Ctrl+C. If you created this Funnel and want to remove only that route, use `tailscale funnel --bg --https=443 8765 off` and verify with `tailscale funnel status`. Stopping the Python worker alone leaves the public route configured.

## Claude web

After [starting HTTPS](#shared-https), use [Claude custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp). Add the public URL ending in `/mcp`. Choose API key and **Authorization: Bearer**. Paste the raw local bridge key into the provider's secure field. This is distinct from an Anthropic developer API key. Enable the connector in a new conversation. Expect `claude`.

## Gemini web

Check [Google's current custom app requirements](https://support.google.com/gemini/answer/17209137). Use an eligible account and the same [HTTPS worker](#shared-https) with its correct public origin.

1. In [Gemini connectors](https://gemini.google.com/customize/connectors) start creating a custom app at the HTTPS URL ending in `/mcp`. Use OAuth discovery. Do not paste the Claude bearer.
2. Before connecting, open a second local PowerShell window in the bridge folder. Review the enabled file scope and automatic rules first. The pairing dialog describes defaults and can understate previously enabled access.

```powershell
.\Manage.ps1 rules
.\Start.ps1 PairGemini
```

3. Connect immediately. Pairing lasts five minutes and the authorization attempt consumes the window. Accept the Windows prompt only for the connection you just initiated. Finish the Google consent flow. If the window expired, issue a fresh pairing request. Normal restarts reuse encrypted OAuth state.
4. Expect `gemini/<digest>`. Use that exact identity for one registration. A `gemini` grant applies to all paired registrations.

## Other hosts

For any other local MCP host, including a local model manager, check the installed version, transport and actual external tool invocation support. Use a named stdio entry if supported. A connection inspector, internal fixture or tools list alone cannot demonstrate an external tool call. Hosts using WSL, containers or a remote runtime may lack access to native Windows executables. Do not expose the local server to work around this.

## Verify each application

- Ask the app to explicitly use this server for `bridge_status` and `who_am_i`. Check the returned client, effective mode and file scope. A local-only or foreground install may have no supervisor heartbeat. A managed service should have a fresh heartbeat.
- Call `read_text_file` with `path` set to `bridge-test.txt`. The default file reads `The PC MCP Bridge can read this file.` For a custom root use a known non-sensitive fixture there.
- If writes are requested, choose a new unique filename in a disposable authorized folder. In manual mode have the owner decline one request and confirm no file appeared, then approve a fresh request, read it back, append and verify. Avoid live documents. Client-side consent may still appear even with an automatic bridge grant.
- Match the identity and time to `.\Manage.ps1 calls` and `.\Manage.ps1 events`. Record separately whether each provider is supported, configured, connected and verified. After updates, refresh the provider's tools if its catalog is stale.

## Optional background operation

Use foreground mode until the routes work. The owner can opt into a limited, interactive Windows task named `PC MCP Bridge - Owner`. It starts at sign-in and maintains requested roles. A scheduled task, retry after failure and automatic approval are independent choices.

**Watchdog only** works without connector enrollment. Run `.\Manage.ps1 install` once if desired, then `.\Manage.ps1 start watchdog`. The watchdog collects machine-wide resource and process metadata. Avoid duplicate tasks. Use `.\Manage.ps1 status` to verify startup.

**Managed remote roles** currently share one enrollment requiring **both** a tunnel ID and runtime key **and** an HTTPS origin, even when starting just one remote role. For single-provider users without both sets of settings, keep using the foreground commands. The managed tunnel also needs the downloaded binary from the first ChatGPT run. HTTPS needs its existing key hash and route.

1. Stop the matching foreground connectors after saving work. Check port and tunnel availability. Preserve existing credentials and OAuth state.
2. Run `.\Manage.ps1 enroll` interactively as the signed-in owner. Enter the existing tunnel ID, public origin without `/mcp`, optional shared folder and hidden restricted key. This replaces previous enrollment and stores it encrypted for this Windows account.
3. Use `.\Manage.ps1 install` once if the task is absent and startup was requested. Start only requested roles, individually. Wait for ready status and repeat the live checks for each.

```powershell
.\Manage.ps1 start watchdog
.\Manage.ps1 start https
.\Manage.ps1 start chatgpt
.\Manage.ps1 status
```

To retire managed startup after saving work, use `.\Manage.ps1 stop all`, wait for the task to stop, then `.\Manage.ps1 uninstall`. This leaves client-managed stdio, the Funnel route, credentials and owner policy separate. Remove public routes you no longer need.
