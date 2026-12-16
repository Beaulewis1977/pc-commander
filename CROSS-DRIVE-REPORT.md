# Cross-drive review and isolated implementation

December 15, 2026. Development only. The code on this branch has not been deployed.

## Checkout and scope

- Branch `codex/cross-drive-support` started from `dcbcd33796d982da1c6e6a578df6f0549fa7c81e` in a clean, isolated worktree.
- The running installation, private policy and separate controls upgrade are outside this change.
- Changed files are bridge.py (startup, native paths and shell guard), desktop_tools.py (volume discovery, engine synchronization and authorization guard), test_cross_drive.py (isolated fixtures) and CROSS-DRIVE-REPORT.md. Ignored .venv contains offline dependencies, cached vendor source and scratch. No dependency or policy format changes.

## What already worked

All-local-drives mode was already opt-in for every connector. At startup Windows supplied fixed, removable, optical and RAM drive letters. Native list, find and text reads and Desktop Commander file tools could use absolute paths on those drives. Relative requests used the share. Desktop Commander 0.3.6 accepts drive roots in allowedDirectories. That list sets reachability. Automatic writes separately require the appropriate mode and matching rule, including trust in unattended mode. Denies take precedence. The special owner Projects rule does not cover similarly named folders on another volume.

When a read succeeds but a write fails, check the caller, project, tool, operation, expiry, denies and Windows permissions. This change adds no grants. A move requires both endpoints under one rule. A cross-volume move may also fail in the engine or OS. No copy/delete fallback was added.

## Defect and changes

The startup tuple and the engine's separate startup configuration stayed stale after attachment or removal. A replacement at a known letter could inherit path reachability. The candidate keeps each worker's first observed drive type, volume GUID and nonzero filesystem serial per letter. File requests and who_am_i refresh the list on demand. Newly identified fixed and removable volumes join the list. Startup optical and RAM volumes remain eligible when identifiable. Unready or unidentified volumes and network mappings are excluded. A different identity on a pinned letter stays excluded for that worker. An original volume returning on its original letter can resume. The engine receives changed nonempty lists through its own internal configuration API, serialized per worker. Clients still cannot set allowedDirectories. Failed updates stop dispatch and are retried on a later request.

The bridge checks the target again during path handling, including after a write prompt. Shared-only mode keeps its existing boundary. New letters do not expand PowerShell working folders. No rule, trust, operation, path protection or Windows access check was relaxed. A letter first identified after startup cannot use automatic file approvals in that worker, even if a saved path matches. Unattended denies those writes. Manual or scoped modes can ask once per eligible action. Explicit denies and read-only restrictions remain effective. PDF writes retain their existing approval requirements. Readable media can still reject writes.

## Verification

14 passed, 0 failed, 0 skipped. Python 3.12.10 with locked packages from offline cache. TEMP and TMP pointed at .venv\scratch in this checkout. git diff --check passed for tracked edits.

    .\.venv\Scripts\python.exe -B -X utf8 -m unittest -v test_cross_drive test_workspace_access.WorkspaceTests.test_nested_installation_and_every_client test_workspace_access.WorkspaceTests.test_companion_revocation_and_old_reader test_bridge.BridgeTests.test_relative_paths_and_file_links

Eleven new tests use synthetic Win32 responses, mock file access, policy fixtures and a simulated Desktop Commander upstream. In-process FastMCP checks covered drive reporting, native text routing, removal and rejection of a new shell working folder before execution. Tests covered fixed and removable attachment, reuse, reconnection, letter changes, network exclusion, failure during refresh, swap during approval, shared-only access, protected paths, client trust, read denies, read-only mode, tool and operation limits, writes, edits, directory creation, both move endpoints and propagation of a Windows-style failure. Three existing tests exercised disposable Projects grants, revocation, companion compatibility and native link/path checks.

The pinned engine's configuration setter, schema and path checks were inspected from the offline npm cache. No Node engine, live provider, hardware, real external write, PDF conversion, physical swap, full regression suite, workload or service test was run. Engine integration and hardware behavior remain unverified.

## Limits and owner decisions

- **Pins last only for one worker.** Existing encrypted grants have no historical volume identifier. A new or independently started worker can see a different disk as its startup disk and apply an old path rule. This includes automatic restarts. Durable binding requires separate owner-approved grant enrollment and migration. Never rely on letter identity for unattended access to interchangeable media. Keep those letters free of automatic grants and use one-time approvals on a verified dedicated project or an isolated share. Review path-specific denies too if a disk moves to another letter.
- Discovery expands ordinary reads for all connected clients in opted-in mode. Use shared-only access if new media should remain private. No claim of atomic protection against removal after final validation, ongoing searches, cloned identifiers or concurrent Windows remapping. End active operations before changing media. Enumeration on file calls can incur latency on slow devices. Volumes reporting no usable identity are unavailable.
- Any deployment, restart, change of mode or drive scope, or client-specific time-limited project grant requires separate owner approval. Before considering rollout, validate the real engine and representative media in a disposable installation and review saved scopes locally. Do not grant a drive root or use commands to bypass a file denial.

## Rollback

The running installation needs no rollback for this branch. If the code is merged, revert the cross-drive change in a separate checkout and verify the previous startup-only behavior before any approved deployment. Keep current permissions, credentials and client settings intact.
