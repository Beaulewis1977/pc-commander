# Owner controls and unattended operation

Run these commands locally from the **installed** project in your signed-in Windows account. See [provider setup](PROVIDERS.md) and [migration](MIGRATION.md). The owner console does not open a web port. No dedicated MCP administration endpoint is exposed. Approved commands still run as the Windows user.

## Daily use

### Temporary folder grants

Use this option for a job that should run without Windows clicks. Start in scoped mode and check the exact client in `bridge_status`. Choose a real project directory within the worker's existing file scope on the bridge volume. Use a separate grant for each project. All sessions using the same connector identity share its grants.

Run these commands in the installed directory as the local owner. This example assumes an existing project named Demo under the shared folder.

```powershell
$root = (Resolve-Path -LiteralPath .\shared\Demo).Path
.\Manage.ps1 folder-grant claude $root --tree output --tree staging --file README.md --new .zip --new .jpg --minutes 1440
.\Manage.ps1 folders
```

Repeat `--tree` for writable top-level directories, `--file` for exact top-level files and `--new` for new root files with those extensions. Other destinations under the root are blocked. Moves and PDF writes touching this project are refused. File tools never remove a project file. Other clients retain their existing rules. Shell commands, process control and configuration changes receive no automatic approval from this grant. Approved code can still act with the owner's Windows rights.

Use `.\Manage.ps1 folder-revoke ID` with the ID printed above to end just that grant. Each grant expires after 1–1440 minutes. While its record remains, an expired or paused grant refuses project writes. Revocation removes the record and restores ordinary policy, including any pre-existing rules. Check those rules before granting access. `.\Manage.ps1 manual` pauses automation globally and `.\Manage.ps1 emergency` disconnects workers. No MCP tool manages grants. Keep `private\control\folders.dpapi` private and separate from ordinary policy exports. Never restore expired or revoked grants from a backup.

**Instructions for a connected agent**

1. Check `bridge_status.folder_grants` for your client. Use absolute Windows paths within one project. Relative paths still start in the shared folder. Refresh the app's tool list if necessary.
2. Call `hash_tree(folder)` or `hash_zip(zip)` for relative paths, sizes in bytes and hexadecimal SHA-256 values. Pass the returned `next_offset` as `offset` until null. Pages default to 50 entries, maximum 100. ZIPs stream without extraction. Each call reads the current files.
3. Create parent directories first with `create_directory`. Use `write_file` for UTF-8 text and `edit_block` for exact text replacements. Include `expected_sha256` for every existing destination, including appends. Existing root files allowed only by extension cannot be overwritten. Use `write_binary` for non-text formats.
4. For `write_binary(path, base64, offset, final_sha256)`, start at byte offset zero and continue at `next_offset`. Each chunk is independently base64 encoded, up to 4 MiB encoded. Omit `final_sha256` until the last chunk. Supply the full file digest then. For an existing destination send `expected_sha256` with every chunk. Offset zero restarts private staging. Only a verified file is published.
5. Use `copy_file(from, to)` to create a separate backup. Compare `source_sha256` and `destination_sha256`. Use `build_zip(source_zip, changes, new_zip)` with a map such as `{"images/card.jpg":"C:\\Work\\Demo\\output\\card.jpg"}`. Use forward slashes for member names. Both tools require an unused destination.
6. Verify the new file, then call `replace_file(path, with, expected_sha256, backup)`. The existing target and separate backup must both match the supplied digest. The source and backup remain intact.

You can run multiple `hash_tree` and `hash_zip` calls together on the same grant. Writes require exclusive access to that grant. If a read and a write or two writes overlap, the waiting call retries for up to five seconds. If the grant is still busy, retry after the other operation finishes. Send binary chunks in order.

The bridge stages writes privately and checks the grant again before publication. The local journal in `private\control\folder-writes.jsonl` records pending and committed changes with Unix time, client, tool, destination and before/after hashes. Missing files and directories have null digests. A pending row without a commit needs local verification. Partial uploads remain private. Limits include 512 MiB for copies, uploads and expanded ZIP data, 20,000 files or members per listing and 16 MiB for text edits. An external provider may still ask for consent.

### Project, document and download grants

The owner's exact `Projects` folder can contain this installation. An explicit file
grant for that workspace covers descendants including future projects. It never
authorizes the workspace itself or the bridge tree, including its shared folder.
This special case requires installation directly in the owner's `Projects` directory.
Other ancestors remain reserved. Each tool and client still needs its own rule.
Moves require both endpoints under one grant. A grant never authorizes commands.
Keep explicit denies on the PowerShell and WindowsPowerShell trees in Documents.
Edits to project scripts and documents can affect later builds and applications.
No rules ship with the repository. Prefer a single dedicated project over a
whole workspace. An external folder must also be reachable through the startup
file scope. All-drive mode expands reads for every client.

Inspect and revoke rules through the local console. Preserve both
`private\control\policy.dpapi` and `private\control\policy.projects.dpapi`
together. The latter contains only Projects workspace allows bound to the exact
encrypted main policy. Existing readers still see all denies and ordinary grants.
An older writer, missing companion or interrupted save can disable workspace
allows. Review the current rules before reauthorizing anything. Export only with
current code and keep plaintext private. Never restore a stale policy over newer
denies or revocations.

```powershell
.\Manage.ps1 status
.\Manage.ps1 dashboard
.\Manage.ps1 start all
.\Manage.ps1 restart chatgpt
.\Manage.ps1 restart https
.\Manage.ps1 stop watchdog
.\Manage.ps1 start watchdog
.\Manage.ps1 stop all
```

Closing the dashboard with Ctrl+C leaves the background services alone. `https` is shared by Claude and Gemini. Local stdio servers live with their own clients. `status` distinguishes local readiness, Tailscale service state and timestamps of authenticated calls. A stale heartbeat or old GPU sample is historical. A ready listener cannot establish that a particular remote account is online. Timestamps use Unix seconds.

```powershell
.\Manage.ps1 calls
.\Manage.ps1 warnings
.\Manage.ps1 events
.\Manage.ps1 rules
.\Manage.ps1 revoke 0
.\Manage.ps1 manual
.\Manage.ps1 emergency
```

`revoke` removes the listed zero-based rule. Check the list again before removing another. `manual` disables automatic grants while retaining valid saved rules. Denies remain effective. Changes govern subsequent calls. They cannot undo a submitted write or cancel a job already started. On a corrupt policy the manual command can replace existing rules including denies. Preserve protected copies and reconcile locally before recovery.

**Emergency** attempts to block dispatch, stop workers, clear managed connector requests and restore manual mode. The watchdog can continue. An active bridge-owned task may be interrupted. Keep clients disconnected. Verify the latch, worker exits, valid manual policy, denies, empty trust and no queued connector starts. Check for missing project folders if a policy edit fails. Do not queue starts while blocked. Resolve any failure before using `.\Manage.ps1 resume`, which clears the block without checking the policy. Restart only previously intended roles one at a time.

## Permission examples

1. `.\Manage.ps1 mode read-only` keeps ordinary reads available and rejects requests that formerly needed confirmation. No PowerShell script gets classified as a read. Use `git_inspect`, `system_health` and `bridge_events`.
2. To save a rule, use `allow` or `deny` in the local console. The Windows Yes/No prompt is still for one request. The default answer and a timeout both decline.
3. `.\Manage.ps1 mode scoped` enables matching grants. Unmatched sensitive calls still ask locally. A deny takes priority. To prevent prompts while away, use unattended mode.

The following examples use the existing shared folder. Replace it with an existing canonical local project path if that path is already accessible to file tools. Review each grant separately.

```powershell
$project = (Resolve-Path .\shared).Path
.\Manage.ps1 allow chatgpt write_file --project $project --operation append
.\Manage.ps1 allow claude edit_block --path (Join-Path $project 'notes.md')
.\Manage.ps1 allow gemini create_directory --project $project --minutes 30
.\Manage.ps1 allow chatgpt run_powershell --project $project
.\Manage.ps1 allow local run_powershell --project $project --pattern echo-number
.\Manage.ps1 deny claude kill_process
.\Manage.ps1 mode scoped
```

The command grant asks locally for the exact single line. Enter only the intended command, for example `Write-Output 'bridge-ok'`. Never enter credentials. The saved rule contains a SHA-256 digest. Exact commands can also use `start_process` with its default shell and the configured shared working root. Custom shells and arbitrary terminal input always require a person or are denied. The only command patterns are `echo-number` for `Write-Output` plus 1–9 decimal digits, and `short-sleep` for `Start-Sleep -Seconds` plus one digit from 1 to 5. Both require one space at each separation and a full match.

File grants require a path or project. `write_file` supports `append` and `rewrite`. Without an operation both qualify. `move_file` must cover both endpoints. Other grantable tools include `edit_block`, `create_directory` and the existing bounded line-limit `set_config_value`. `kill_process` and `force_terminate` automatic grants require a still-live process handle recorded for the same client in this worker's Windows job. Do not use them for external processes. PDF generation, raw tool history and interactive terminal input remain manual. A denial on one tool does not restrict other tools or implement filesystem isolation.

### Choosing clients and durations

```powershell
.\Manage.ps1 mode unattended --trust chatgpt claude --minutes 90
.\Manage.ps1 mode unattended --trust chatgpt
.\Manage.ps1 manual
```

These are separate choices. The second runs **indefinitely** until changed. Unattended mode requires both a trusted identity and a matching rule for sensitive operations. Other sensitive calls fail closed. Normal read access remains as configured for the authenticated connectors, including other clients. Mode expiration returns to manual. Individual grants and denies may also expire independently. `--minutes` never elevates Windows privileges.

The trusted launch path identifies ChatGPT. Claude uses the existing verified bearer key. Gemini uses the registered OAuth client ID, displayed as `gemini/<digest>`. Use the full client identifier from `bridge_status` for one registration, or `gemini` for all paired registrations. Existing stdio clients are grouped under `local`. To distinguish a local launcher, append `--local-profile editor` after `stdio` in that launcher's arguments and run `.\Manage.ps1 profile editor` to see its identifier. Local profiles are labels within the same Windows user's trust boundary. Client-provided MCP metadata cannot choose a profile.

**Treat any approved command as code running with your account.** A project limits the working directory, not what a shell can reach. A build command can execute scripts from a writable repository. Never grant commands that execute agent-editable code unless you trust that code with your Windows account. Do not grant startup folders, broad user profiles or configuration directories. Same-account code execution can bypass file controls and access user-bound DPAPI data. Use a separate restricted account for adversarial workloads. Bridge private files, installation writes outside `shared` and searches spanning private state are excluded from direct file tools, including in all-drive mode.

## Editing settings live

```powershell
.\Manage.ps1 export .\private\review.json
notepad.exe .\private\review.json
.\Manage.ps1 apply .\private\review.json
.\Manage.ps1 status
```

Choose a new export filename each time. Review locally before applying. Never use a file prepared by a remote agent as owner policy. The export is plaintext and includes rule scopes and command digests. Keep it private. Workers check the policy files for each request and the watchdog checks on its next sample. Invalid data can leave a running reader on prior settings or read-only mode, while a fresh reader may fall back to defaults. An `invalid_policy` event requires local review. Keep clients disconnected until the encrypted state and a known good export agree. In JSON, `expires` is a Unix timestamp or `null`. Prefer `--minutes` for temporary grants.

Changes to mode, trust, rule scope inside the existing filesystem boundary and monitoring thresholds are live. Changing the shared root, enabling drives, changing launcher profiles, replacing code, installing packages or changing connector enrollment requires restarting the affected workers. There is no unattended update mechanism.

## Watchdog and diagnostics

Use level 1 for normal operation. Levels 3 and 4 can affect legitimate work when a launcher exits or a test resembles a loop. High utilization alone is not proof of abandonment. CPU temperature is the maximum reported by matching LibreHardwareMonitor temperature names containing CPU. Verify the source separately before relying on a reading. This version has no HWiNFO CSV reader, sustained temperature timer or independent thermal protection.

Edit the `watch` section of an export. Defaults use `interval` 5 seconds, `cpu` 95%, `duration` 120 seconds, `ram` and `vram` 95%, `gpu` 99%, `starts_per_minute` 100 and `process_count` 1500. Windows supplies one process snapshot per sample. The creation count captures observed births. Very short processes can escape sampling. An interrupted sampling interval clears sustained evidence.

| Level | Behavior |
|---|---|
| 1 | Monitor only. Write warnings to the rotating local event log. |
| 2 | Also send warning transitions to Windows Application events. |
| 3 | Also request shutdown of an abandoned local stdio worker after its recorded launcher disappears and the worker has run for at least a minute. |
| 4 | Also lower priority for the one explicitly supported Node empty-loop signature, only for selected executables. |

For level 4, list exact absolute executable paths in `watch.node_paths`, for example `["C:\\Program Files\\nodejs\\node.exe"]` only if that is the real installed path. An empty list authorizes no external action. The detector requires sustained system overload and sustained use of at least 85% of one logical core, a matching executable and the exact three arguments corresponding to the reported empty loop. It verifies the creation time and owner through a Windows process handle and changes priority to idle. No external process is killed. At most two candidates are checked per sample with a ten-minute cooldown per identity. Priority reduction may leave high utilization when nothing else needs the CPU. The watchdog cannot guarantee application checkpoints.

NVIDIA utilization, VRAM and temperature come from NVML when available. The GPU warning uses the reported slowdown temperature unless `gpu_c` is configured. CPU readings need an already-running LibreHardwareMonitor WMI provider. Choose `cpu_c` from the installed hardware's limit. Null means no supported reading or no threshold. No drivers are installed and thermal controls are unchanged.

MCP clients can use `system_health`, `process_tree(pid)`, `resource_history(minutes)`, `watchdog_status`, `bridge_status` and `bridge_events` without a shell. History covers up to ten minutes since the current watchdog started. `git_inspect` handles status, HEAD and local branches in ordinary checkouts with a real `.git` directory. It uses libgit2. Linked worktrees require another method. Event files rotate at 1 MiB with four backups. Audit fields omit arguments, file contents, raw process command lines, keys and tokens. Data returned by ordinary file and terminal tools is still shared with the invoking client.
