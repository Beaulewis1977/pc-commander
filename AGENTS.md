# Setting up PC Commander for someone else

This guide is for an agent running on the owner's Windows PC. If you only have a web chat, explain which steps the owner must perform locally. Do not claim system access you do not have.

## First conversation

Ask which apps and accounts the owner wants to connect, whether they already use this bridge, what folder to share and whether they want sign-in startup. Offer the shared folder, manual approvals and a single local client as the first test. Discover installed apps without searching unrelated user files or printing config contents. Do not assume every provider supports MCP on the user's plan.

## Install and verify

1. Read [README.md](README.md), [provider instructions](PROVIDERS.md) and [operations](OPERATIONS.md). For existing installs, follow [migration](MIGRATION.md). Check for the owner task, existing local server entries, the target directory and a listener at 8765. Do not run setup in a working installation.
2. Verify Git, Node.js 22.12 or later, npm.cmd and uv. Use ordinary PowerShell. Ask before installing system prerequisites or changing security settings. Never disable execution policy or use a downloaded script without reviewing it.
3. Use the first-install commands in README.md in a new permanent local directory. Record the source URL and commit. Check exit codes. Run `.\.venv\Scripts\python.exe -I client_setup.py --check` before enrolling providers. Require the expected 37 tools, manual policy and fixture read. Never use a live installation for regression tests.
4. For local apps use `client_setup.py --format json` or `--format toml` with a separate `--profile` label, using the installation's Python. Inspect only the relevant configuration section. Preserve a private backup and merge the one server entry without replacing other settings. Confirm the correct native client, config scope and working path. Reload only the connection the owner authorized.
5. For web apps follow the exact route in PROVIDERS.md. Let the owner perform logins and enter secrets in the app or local masked prompt. Never retrieve clipboard data or put secrets, OAuth state, raw configuration, logs or policy exports into chat, Git or command arguments. Do not regenerate existing keys.
6. Get explicit consent before exposing a public endpoint, installing a task, enabling all drives, changing permission mode, granting automatic actions or interrupting active work. Keep the default monitor-only watchdog. Use the owner's specific client, project, tool and duration for any grants. Never grant command execution as a workaround for a denied file operation.
7. Ask each app to call the bridge itself. Record the identity, mode, fixture result and matching event. A command-line probe and a successful application call prove different things. Test a write only in a disposable agreed location. Leave unsupported clients marked unverified.

## Handoff

Show the owner their installation path, supported providers, verified calls, unresolved account steps, effective folder and permissions, any public route and task, and how to stop access. Explain `.\Manage.ps1 manual` and `.\Manage.ps1 emergency`. Avoid publishing their configuration or including personal data in issue reports.
