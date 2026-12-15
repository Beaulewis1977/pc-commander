"""Windows primitives shared by the owner CLI, connector workers and supervisor."""
import contextlib
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import tempfile
import threading
import time

import win32api
import win32con
import win32crypt
import win32job
import win32event

PROJECT = Path(__file__).resolve().parent
PRIVATE = PROJECT / "private"
STATE = PRIVATE / "control"
SERVICE_NAMES = ("chatgpt", "https", "watchdog")
_log_lock = threading.Lock()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        for retry in range(6):
            try:
                temp.replace(path)
                break
            except PermissionError:
                if retry == 5:
                    raise
                time.sleep(.02)
    finally:
        temp.unlink(missing_ok=True)


def save(path, value):
    atomic(path, json.dumps(value, separators=(",", ":"), allow_nan=False).encode())


def read(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except (ValueError, OSError):
        return default


def encrypt(data):
    return win32crypt.CryptProtectData(data, "PC MCP Bridge", None, None, None, 1)


def seal(path, data):
    atomic(path, encrypt(data))


def decrypt(data):
    return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]


def unseal(path):
    return decrypt(path.read_bytes())


@contextlib.contextmanager
def exclusive(name, directory=None, wait=False):
    directory = directory or STATE
    directory.mkdir(parents=True, exist_ok=True)
    try:
        stream = (directory / (name + ".lock")).open("a+b")
    except PermissionError:
        raise RuntimeError(f"{name} is already running or busy") from None
    with stream as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError(f"{name} is already running or busy") from None
        yield  # Closing the file also releases the lock on abrupt exit.


def audit(event, **fields):
    # Callers supply only fixed identifiers, numeric measurements and exception types.
    try:
        row = json.dumps(dict(at=round(time.time(), 3), pid=os.getpid(), event=event, **fields))
        with _log_lock, exclusive("audit", wait=True):
            path = STATE / "events.jsonl"
            if path.exists() and path.stat().st_size >= 1024 * 1024:
                for i in range(3, -1, -1):
                    older = path.with_suffix(f".{i}") if i else path
                    if older.exists():
                        older.replace(path.with_suffix(f".{i+1}"))
            with path.open("a", encoding="utf8") as f:
                f.write(row + "\n")
    except (OSError, RuntimeError):
        pass  # A full disk must not break an existing connection.


def recent(limit=30, events=()):
    rows = []
    for suffix in (".jsonl", ".1", ".2", ".3", ".4"):
        try:
            lines = (STATE / ("events" + suffix)).read_bytes().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                row = json.loads(line)
                if not events or row["event"] in events:
                    rows.append(row)
                    if len(rows) >= limit:
                        return rows
            except (ValueError, KeyError, TypeError):
                continue
    return rows


def job(limit):
    handle = win32job.CreateJobObject(None, "")
    kind = win32job.JobObjectExtendedLimitInformation
    settings = win32job.QueryInformationJobObject(handle, kind)
    settings["BasicLimitInformation"].update(
        LimitFlags=win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
        ActiveProcessLimit=limit,
    )
    win32job.SetInformationJobObject(handle, kind, settings)
    return handle


# Keep the sole non-inheritable handle until kernel process teardown.
worker_job = None


def contain_worker():
    global worker_job
    worker_job = job(48)
    win32job.AssignProcessToJobObject(worker_job, win32api.GetCurrentProcess())


def event_handle(role, pid):
    key = hashlib.sha256(str(PROJECT).lower().encode()).hexdigest()[:16]
    return win32event.CreateEvent(None, True, False, f"Local\\PCBridge-{key}-{role}-{pid}")


def signal(role, pid):
    event = event_handle(role, pid)
    win32event.SetEvent(event)
    event.Close()


def signalled(handle):
    return win32event.WaitForSingleObject(handle, 0) == win32con.WAIT_OBJECT_0


def status():
    info = read(STATE / "status.json", {})
    info["stale"] = time.time() - info.get("at", 0) > 30
    info["disconnected"] = (STATE / "emergency").exists()
    info["last_tool_at"] = {}
    for row in recent(500, ("tool",)):
        info["last_tool_at"].setdefault(row["client"], row["at"])
    return info


def clean_subprocess_environment() -> dict[str, str]:
    # Pass normal Windows session settings while keeping connector credentials out.
    inherited = {
        "ALLUSERSPROFILE", "APPDATA", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
        "COMPUTERNAME", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS",
        "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES",
        "PROGRAMFILES(X86)", "PROGRAMW6432", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERDOMAIN",
        "USERNAME", "USERPROFILE", "WINDIR",
    }
    return {name: value for name, value in os.environ.items() if name.upper() in inherited}
