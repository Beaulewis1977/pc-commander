"""Per-user supervisor. This process never accepts network commands."""
import http.client
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psutil
import win32event
import win32job
import win32process

import runtime as rt
from watchdog import processes, workers

HEALTH = rt.STATE / "tunnel-url"
PYTHON = rt.PROJECT / ".venv/Scripts/python.exe"
TUNNEL = rt.PRIVATE / "openai/tunnel-client.exe"


class Child:
    """Assign before first instruction. No race with children spawning or exiting."""
    def __init__(self, argv, env, limit=64):
        self.job = rt.job(limit)
        self.proc, thread, self.pid, _ = win32process.CreateProcess(
            str(argv[0]), subprocess.list2cmdline(argv), None, None, False,
            subprocess.CREATE_NO_WINDOW | win32process.CREATE_SUSPENDED | 0x400,
            env, str(rt.PROJECT), win32process.STARTUPINFO())
        try:
            win32job.AssignProcessToJobObject(self.job, self.proc)
            win32process.ResumeThread(thread)
        except BaseException:
            win32process.TerminateProcess(self.proc, 1)
            raise
        finally:
            thread.Close()

    def done(self, ms=0):
        return win32event.WaitForSingleObject(self.proc, ms) == win32event.WAIT_OBJECT_0

    def close(self):
        self.job.Close()
        self.done(3000)
        self.proc.Close()


def check_duplicate(tunnel_id):
    for pid, row in processes().items():
        if row["name"].lower() == "tunnel-client.exe":
            try:
                if any(tunnel_id in arg for arg in psutil.Process(pid).cmdline()):
                    raise RuntimeError("Existing tunnel client")
            except psutil.NoSuchProcess:
                continue


def launch(role):
    from credentials import load_connectors
    env = rt.clean_subprocess_environment()
    if role == "watchdog":
        return Child([PYTHON, "-I", "watchdog.py"], env, 5)
    config = load_connectors()
    if config["folder"]:
        env["PC_MCP_SHARED_FOLDER"] = config["folder"]
    if role == "https":
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", 8765))
        return Child([PYTHON, "-I", "bridge.py", "claude", "--public-url", config["origin"]], env)
    check_duplicate(config["tunnel"])
    HEALTH.unlink(missing_ok=True)
    env["CONTROL_PLANE_API_KEY"] = config["key"]
    return Child([TUNNEL, "run", "--control-plane.tunnel-id", config["tunnel"],
                  "--control-plane.api-key", "env:CONTROL_PLANE_API_KEY", "--mcp.command",
                  "./.venv/Scripts/python.exe -I -u bridge.py stdio --client chatgpt",
                  "--health.listen-addr", "127.0.0.1:0", "--health.url-file", HEALTH], env)


def probe_http(port, path, expected):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path)
        return conn.getresponse().status == expected
    finally:
        conn.close()


def healthy(role, started):
    if role == "watchdog":
        sample = rt.read(rt.STATE / "sample.json", {})
        return sample.get("at", 0) >= max(started, time.time() - 135)
    if any(w["role"] == role and w["at"] >= started and time.time() - w["at"] > 90
           and psutil.pid_exists(w["pid"]) for w in workers()):
        return False
    if role == "chatgpt":
        url = urlsplit(HEALTH.read_text().strip())
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
            return False
        return probe_http(url.port, "/readyz", 200)
    # Stateless JSON transport does not support GET. POST authentication is tested separately.
    return https_ready(8765)


def https_ready(port):
    return probe_http(port, "/mcp", 405)


class Service:
    def __init__(self, role):
        self.role = role
        self.child = None
        self.failures = 0
        self.retry = self.probe_at = 0
        self.bad_since = self.good_since = None
        self.reason = "stopped"
        self.generation = None
        self.tunnel_lock = None

    def stop(self):
        if self.child:
            try:
                if not self.child.done():
                    if self.role == "watchdog":
                        rt.signal("watchdog", 0)
                    else:
                        for worker in workers():
                            if worker["role"] == self.role:
                                rt.signal("worker", worker["pid"])
                    self.child.done(3500 if self.role != "chatgpt" else 500)
            finally:
                self.child.close()
                rt.audit("service_cleanup", role=self.role, child=self.child.pid)
                self.child = None
        if self.tunnel_lock:
            self.tunnel_lock.__exit__(None, None, None)
            self.tunnel_lock = None
        self.reason = "stopped"

    def failed(self, now, reason):
        self.stop()
        self.failures += 1
        delay = min(300, 5 * 2 ** min(self.failures - 1, 6))
        if self.failures >= 6:
            delay = 900
        self.retry = now + delay
        self.reason = "backoff"
        rt.audit("recovery", role=self.role, reason=reason, delay=delay)

    def tick(self, now, generation):
        if generation != self.generation:
            self.stop()
            self.generation = generation
            self.failures = self.retry = 0
        if generation is None:
            return
        if self.child is None:
            if now < self.retry:
                return
            try:
                if self.role == "chatgpt":
                    lock = rt.exclusive("tunnel")
                    lock.__enter__()
                    self.tunnel_lock = lock
                self.child = launch(self.role)
            except Exception as exc:
                self.failed(now, type(exc).__name__)
                return
            self.started = time.time()
            self.probe_at = now + 10
            self.good_since = self.bad_since = None
            self.reason = "starting"
            rt.audit("service_start", role=self.role, child=self.child.pid)
        if self.child.done():
            self.failed(now, "exit")
        elif now >= self.probe_at:
            self.probe_at = now + 10
            try:
                ok = healthy(self.role, self.started)
            except Exception:
                ok = False
            previous = self.reason
            if ok:
                self.bad_since = None
                self.reason = "ready"
                if self.good_since is None:
                    self.good_since = now
                if now - self.good_since >= 300:
                    self.failures = 0
            else:
                self.good_since = None
                self.reason = "degraded"
                if self.bad_since is None:
                    self.bad_since = now
                if now - self.bad_since >= 120:
                    self.failed(now, "stale")
            if previous != self.reason:
                rt.audit("connection", role=self.role, state=self.reason)

    def report(self, now):
        return dict(state=self.reason, pid=self.child.pid if self.child else None,
                    failures=self.failures, retry_seconds=max(0, int(self.retry - now)))


def main():
    services = {role: Service(role) for role in rt.SERVICE_NAMES}
    rt.audit("supervisor_start")
    desired = {}
    last = 0
    try:
        while True:
            now = time.monotonic()
            desired = rt.read(rt.STATE / "desired.json", desired)
            if not desired:
                break
            emergency = (rt.STATE / "emergency").exists()
            for role, service in services.items():
                generation = None if emergency and role != "watchdog" else desired.get(role)
                service.tick(now, generation)
            if now - last >= 5:
                last = now
                try:
                    tailscale = psutil.win_service_get("Tailscale").status()
                except Exception:
                    tailscale = "unknown"
                rt.save(rt.STATE / "status.json", dict(at=time.time(), supervisor=os.getpid(),
                        tailscale=tailscale, services={k: v.report(now) for k, v in services.items()}))
            time.sleep(1)
    finally:
        for service in services.values():
            service.stop()
        rt.save(rt.STATE / "status.json", dict(at=time.time(), services={}))
        rt.audit("supervisor_stop")


if __name__ == "__main__":
    with rt.exclusive("supervisor"):
        try:
            main()
        except Exception as exc:
            rt.audit("supervisor_error", error=type(exc).__name__)
            raise SystemExit(1)
