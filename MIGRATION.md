# Updating a working Windows bridge

A fresh checkout contains no enrollment, permissions or client configuration. Treat upgrades as a separate maintenance task. Run commands from the relevant installation folder. A checkout of a Git commit alone cannot restore a configured PC.

## Before changing files

1. Record `git status --short --branch`, `git rev-parse HEAD`, any intentional local changes, enabled services, desired roles, user task, active local transports, custom shared root, enabled drives, public origin, tunnel identity and emergency state. Check provider reads before maintenance. Keep identifiers and credentials local.
2. On versions with the owner console, inspect `.\Manage.ps1 status`, `.\Manage.ps1 rules` and recent events. Resolve invalid policy warnings first. Save a validated export under a new private name and compare with the actual intended rules, trust, expiries and denies. An empty or fallback display can be misleading after corruption.
3. Create a fresh encrypted, access-restricted backup outside all shared folders and writable projects. Include actual source, Git state, dependency locks and environments, ignored `private` and `shared` directories, any external shared data, task settings and client entries. Preserve the Windows profile needed for DPAPI. Include both policy files when present, encrypted connector enrollment, OAuth state, key hash, tunnel binary and routing details. Preserve prior backups. Test extraction and compare hashes privately.
4. Test the target release in a separate new clone without copying credentials. Verify `.\Start.ps1 Setup` and `.\.venv\Scripts\python.exe -I client_setup.py --check`. Never launch a second copy of a live tunnel or redirect a live route to a test instance.

## Controlled change

1. Save work, hold reconnects, close the affected local MCP connections and foreground terminals, and wait for calls and owned jobs to finish. On a managed installation run `.\Manage.ps1 stop all` after recording the intended roles. Verify workers have exited. A managed stop does not close app-owned stdio. Save newer OAuth, policy and shared data again after quiescence.
2. Reconcile dirty files and any previously untracked files now shipped by the project before updating. If you have a clean, tracked `main` with compatible history, fetch and inspect incoming changes, then use `git pull --ff-only origin main`. Stop on conflicts or unexpected files. Do not reset the installation, remove private state or force a branch update.
3. Run `.\Start.ps1 Setup` in the stopped installation for the updated lockfiles. This replaces installed dependencies. Preserve the original paths, Windows account, working credentials and shared root. Avoid repeating key creation, pairing, enrollment or task installation.
4. Review current rules and denies, mode, drive scope, expiry and client labels locally. Restart only previously requested roles and check each route individually with the [live application checks](PROVIDERS.md#verify-each-application). Restore held clients one at a time. Refresh cached tool lists as needed.

## Rollback

Pause new calls and repeat the drain before restoring the saved runtime and matching dependencies. Preserve the most recent shared data, OAuth state, trust changes and revocations. Validate the latest policy against the old reader in isolated storage before restoring it. Older versions may not understand the Projects companion or may retain old grants on invalid updates. Never silently drop a deny, broaden a grant or restore old authorizations. Stay disconnected if validation fails.

Restore the original task and client entries only where they changed. Bring back the previous roles one at a time. Check authenticated reads, identities, actual permissions, a single listener and a single tunnel. Do not run managed and foreground copies together.
