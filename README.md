# PC MCP Bridge for Windows

PC MCP Bridge lets ChatGPT, Claude, and supported Gemini clients use files and approved shell commands on your Windows PC. It runs the open-source Desktop Commander engine locally. The bridge has no monthly tool-call meter or separate subscription. It also works without GitHub or Vercel. Your AI provider's plan, model, and connector limits still apply. Claude web and Gemini web can use Tailscale Funnel on the free Personal plan, subject to Funnel limits. [Desktop Commander source](https://github.com/wonderwhy-er/DesktopCommanderMCP) · [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) · [Tailscale plans](https://tailscale.com/pricing)

## Install once

1. Extract the ZIP or clone the source. Open a regular PowerShell window in the project folder.
2. Install [Node.js 22.12 or newer](https://nodejs.org/) and [uv](https://docs.astral.sh/uv/getting-started/installation/) if needed. Reopen PowerShell after installation. Have Chrome installed if you plan to create PDFs.
3. Run the commands below. If Windows blocks `Start.ps1` after download, review the file, then run `Unblock-File -LiteralPath .\Start.ps1` and retry.

```powershell
.\Start.ps1 Setup
```

The setup installs the pinned Python and Node dependencies and puts a plain-text test fixture at `shared\bridge-test.txt`. Put files you want to share in `shared`. You can also add `-SharedFolder 'C:\Projects\Example'` to either of the web start commands. For local stdio clients, set `PC_MCP_SHARED_FOLDER` in that client's server configuration. Each running bridge uses the folder selected at startup.

## Connect ChatGPT web

1. In [OpenAI Platform Tunnels](https://platform.openai.com/settings/organization/tunnels), create a tunnel for the ChatGPT workspace you use. Create a restricted runtime key with **Tunnels Read + Use**. [OpenAI secure MCP tunnels](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
2. Run the command below in a dedicated PowerShell window. The script downloads and checksums the official client on first use. Enter your tunnel ID and runtime key when prompted. Keep the window open. To skip the tunnel ID prompt, add `-TunnelId 'tunnel_…'` with the ID from the platform. Keep the key in your password manager and enter it only in PowerShell.
3. In [ChatGPT Plugins](https://chatgpt.com/plugins), choose **+ → Add custom MCP server → Tunnel**, select the tunnel and name the plugin `PC MCP Bridge`. Use **No authentication** for the MCP server. The OpenAI tunnel authenticates the workspace and uses a private local stdio process. Enable the plugin in a fresh chat. [ChatGPT custom MCP servers](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

```powershell
.\Start.ps1 ChatGPT
```

When updating an existing connector, open its settings and choose **Manage app → Refresh tools**.

## Start the HTTPS bridge for Claude web and Gemini web

Set up [Tailscale for Windows](https://tailscale.com/download/windows) and sign in. Generate your bridge key once during initial setup. This copies the key to the Windows clipboard and saves its hash locally. Save the key somewhere you control. Repeating this command rotates the key and requires updating the Claude connector.

```powershell
.\Start.ps1 NewClaudeKey
tailscale funnel --bg --https=443 8765
tailscale funnel status
```

Copy your `https://<computer>.<tailnet>.ts.net` address from the Funnel output. Start the bridge in a dedicated PowerShell window using your HTTPS origin without `/mcp`. The server listens on `127.0.0.1:8765`. Your connector URL is the same public HTTPS address with `/mcp` appended. Keep the bridge window open. [Tailscale Funnel setup](https://tailscale.com/docs/use-cases/application-testing/share-local-dev-server-with-internet)

```powershell
.\Start.ps1 Claude -PublicUrl 'https://your-computer.your-tailnet.ts.net'
```

After a reboot, sign in to Windows, check `tailscale funnel status`, and rerun the bridge command. Re-enable Funnel only if the 443 route is missing. To stop the web bridge, press `Ctrl+C` in its window. If you also want to turn off this Funnel route, use `tailscale funnel --bg --https=443 8765 off`.

### Claude web

In Claude, open **Customize → Connectors → Add custom connector**. Paste the public URL ending in `/mcp`, choose **API key → Authorization: Bearer**, and paste the bridge key you saved. Enable the connector in your Claude chat. [Claude custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

When updating an existing connector, open its plugin page and choose **More options → Refresh tools list**.

### Gemini web

Gemini's consumer custom apps require an eligible personal account with History enabled. Google currently lists availability for U.S. adults using the English Gemini web or mobile app. [Gemini custom apps requirements](https://support.google.com/gemini/answer/17209137)

1. Open **Customize → Connectors → Create custom app** in [Gemini](https://gemini.google.com/customize/connectors). Enter the same HTTPS URL ending in `/mcp`. The bridge supplies Gemini's OAuth configuration automatically. [Gemini OAuth discovery](https://developers.google.com/connected-apps/mcp/oauth)
2. In a second PowerShell window in the project folder, run `.\Start.ps1 PairGemini` immediately before clicking **Connect** in Gemini. The command opens a five-minute window for one pairing. Review the consent screen. When the local Windows dialog asks to pair Gemini, approve it on the PC. Retry `PairGemini` if you miss the dialog.
3. Once Gemini shows **Save your custom app** with the available actions, click **Connect** to finish. Use the app's `@` mention in a new Gemini chat. Pairing credentials are encrypted under the Windows account and used again after normal restarts. Run `PairGemini` again only if Gemini asks to reconnect.

```powershell
.\Start.ps1 PairGemini
```

### Gemini on the Windows desktop

Google currently documents custom apps for Gemini web and mobile. For a desktop workflow with the custom connector, use Gemini web in your Windows browser. Gemini CLI is a separate local client with MCP support. To use it, sign in interactively, then add this entry to your existing `%USERPROFILE%\.gemini\settings.json` under `mcpServers`, using the absolute paths below. [Gemini custom app availability](https://support.google.com/gemini/answer/17209137) · [Gemini CLI MCP configuration](https://geminicli.com/docs/tools/mcp-server/)

## Claude Desktop and other local MCP clients

In Claude Desktop, add this entry to `%APPDATA%\Claude\claude_desktop_config.json` under `mcpServers`. Preserve the other entries. Replace both example paths with the installation's absolute paths. Exit Claude Desktop from **Menu → File → Exit**, reopen it, and start a fresh chat so it loads the current tools. The client starts the local bridge itself. [Claude Desktop local MCP servers](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)

```json
{
  "mcpServers": {
    "pc-mcp-bridge": {
      "command": "C:\\path\\to\\PC-MCP-Bridge\\.venv\\Scripts\\python.exe",
      "args": ["-I", "-u", "C:\\path\\to\\PC-MCP-Bridge\\bridge.py", "stdio"]
    }
  }
}
```

## What the tools can do

| Work | Tools |
| --- | --- |
| Read files | `read_file`, `read_multiple_files`, `read_text_file`, `get_file_info` |
| Save and edit | `write_file`, `edit_block`, `write_pdf`, `create_directory`, `move_file` |
| Explore and search | `list_directory`, `list_files`, `find_files`, `start_search`, `get_more_search_results`, `list_searches`, `stop_search` |
| Run commands and interact with processes | `run_powershell`, `start_process`, `read_process_output`, `interact_with_process`, `list_sessions`, `list_processes`, `force_terminate`, `kill_process` |
| Inspect the bridge | `get_config`, `set_config_value`, `get_recent_tool_calls`, `list_devices`, `who_am_i`, `get_usage_stats` |

Use `read_file` for Markdown, plain text, code, CSV, JSON, PDF, Word `.docx`, Excel `.xlsx`, and supported images. Use `write_file` for text, Markdown, and supported Office formats, `write_pdf` for PDF creation and editing, and `edit_block` for edits to text files. Client capabilities determine how images and other non-text results appear in chat.

The bridge includes the local Desktop Commander file, search, and process tools. Desktop Commander Remote's hosted support, telemetry, companion panel, remote call review and rerun, stored remote results, and agent shutdown tools are specific to that service. This bridge uses native Windows approval dialogs, local call history, and the PowerShell window for shutdown. Configuration calls can adjust line limits. Set the shared folder through the launcher or the local client configuration.

File tools are scoped to the chosen folder and exclude Windows links. Shell commands run with your Windows user's own permissions. They can reach files outside `shared`. Read each terminal request before approving it. Declining the prompt or letting it expire blocks the action. File contents and command output returned to a web chat are sent to the AI provider. The PC needs to be awake, online, and signed in to Windows to receive prompts.

The pinned Desktop Commander dependency tree still has reported npm advisories in `glob`, `unzipper`, `uuid`, and `zod`. Use a shared folder containing files you trust. [glob advisory](https://github.com/advisories/GHSA-c6wh-w8c3-cv3g) · [unzipper advisory](https://github.com/advisories/GHSA-2756-j7rr-9464) · [uuid advisory](https://github.com/advisories/GHSA-w5hq-g745-h8pq) · [zod advisory](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5)

## Test and share

- Read `bridge-test.txt` from a fresh chat to verify the connection. To verify Markdown editing, have the chat save `bridge-smoke.md` containing `# Bridge smoke test`, approve it, then ask it to read the file back.
- To check the shell, ask it to run `Write-Output 'pc-mcp-shell-ok'` in PowerShell. Approve the exact command when the local Windows prompt appears.
- Run the regression suite from the project directory using `uv run --locked python -X utf8 -m unittest -v`. It uses temporary fixtures and simulates local approvals. PDF rendering uses Chrome.
- The ZIP can be shared or published to GitHub. Each person runs setup on their own PC and creates their own keys, connectors, and tunnels. Ship only the source files. Keep `.venv`, `node_modules`, `private`, and `shared` out of source control.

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
