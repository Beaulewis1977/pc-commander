"""Independent Windows sampler. No shell, tasklist, GPU CLI, or process polling loop."""
from collections import Counter, deque
import ctypes as c
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psutil
import win32api
import win32con
import win32event
import win32process
import win32security

from permissions import Settings
import runtime as rt


class ProcessInfo(c.Structure):
    # SYSTEM_PROCESS_INFORMATION prefix through WorkingSetSize on Windows 10/11.
    _fields_ = [
        ("next", c.c_ulong), ("threads", c.c_ulong), ("reserved", c.c_byte * 24),
        ("created", c.c_longlong), ("user", c.c_longlong), ("kernel", c.c_longlong),
        ("length", c.c_ushort), ("capacity", c.c_ushort), ("image", c.c_void_p),
        ("priority", c.c_long), ("pid", c.c_size_t), ("parent", c.c_size_t),
        ("handles", c.c_ulong), ("session", c.c_ulong), ("key", c.c_size_t),
        ("peak_virtual", c.c_size_t), ("virtual", c.c_size_t), ("faults", c.c_ulong),
        ("peak_rss", c.c_size_t), ("rss", c.c_size_t),
    ]


def processes():
    size = 2 << 20
    needed = c.c_ulong()
    while size <= 64 << 20:
        buffer = c.create_string_buffer(size)
        result = c.windll.ntdll.NtQuerySystemInformation(5, buffer, size, c.byref(needed))
        if result == 0:
            break
        if result != -1073741820:
            raise OSError("Windows process snapshot failed")
        size = max(needed.value + 65536, size * 2)
    else:
        raise OSError("Snapshot too large")
    offset = 0
    rows = {}
    while offset + c.sizeof(ProcessInfo) <= needed.value:
        p = ProcessInfo.from_buffer(buffer, offset)
        if p.pid and p.created:
            name = "system"
            if (p.image and c.addressof(buffer) <= p.image
                    and p.image + p.length <= c.addressof(buffer) + needed.value):
                name = c.wstring_at(p.image, min(128, p.length // 2))
            rows[p.pid] = dict(pid=p.pid, parent=p.parent, name=name, born=p.created,
                               ticks=p.user + p.kernel, mb=p.rss >> 20)
        if not p.next:
            break
        offset += p.next
    return rows


def workers():
    for path in rt.STATE.glob("worker-*.json"):
        entry = rt.read(path)
        if entry:
            yield entry


def same_birth(row, worker):
    return row and abs(row["born"] / 1e7 - 11644473600 - worker["born"]) < .001


def process_owner(handle):
    token = win32security.OpenProcessToken(handle, win32con.TOKEN_QUERY)
    return win32security.GetTokenInformation(token, win32security.TokenUser)[0]


def idle_loop(row, paths):
    # No termination. A pinned, same-user handle can only be demoted, never raised.
    pid = row["pid"]
    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_SET_INFORMATION |
                                  win32con.SYNCHRONIZE, False, pid)
    try:
        born = win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
        if (abs(born - (row["born"] / 1e7 - 11644473600)) > .001
                or process_owner(handle) != process_owner(win32api.GetCurrentProcess())):
            return False
        proc = psutil.Process(pid)
        if (Path(proc.exe()).resolve() not in paths or not empty_loop(proc.cmdline())
                or win32event.WaitForSingleObject(handle, 0) != win32event.WAIT_TIMEOUT
                or win32process.GetPriorityClass(handle) == win32process.IDLE_PRIORITY_CLASS):
            return False
        win32process.SetPriorityClass(handle, win32process.IDLE_PRIORITY_CLASS)
        return True
    finally:
        handle.Close()


def empty_loop(argv):
    return len(argv) == 3 and Path(argv[0]).name.lower() in ("node", "node.exe") and argv[1:] == ["-e", "for(;;){}"]


class Sensors:
    def __init__(self):
        self.cpu = None
        self.nv = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self.nv = pynvml
        except Exception:
            pass

    def temperatures(self):
        # Optional, already installed LibreHardwareMonitor. Isolate slow WMI providers.
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        while True:
            try:
                provider = win32com.client.GetObject(r"winmgmts:\\.\root\LibreHardwareMonitor")
                sensors = provider.ExecQuery("SELECT * FROM Sensor WHERE SensorType='Temperature'")
                self.cpu = (time.monotonic(), max(float(s.Value) for s in sensors if "cpu" in s.Name.lower()))
                time.sleep(10)
            except Exception:
                self.cpu = None
                time.sleep(300)

    def sample(self):
        cpu = self.cpu
        data = {"cpu_c": cpu[1] if cpu and time.monotonic() - cpu[0] < 30 else None, "gpus": []}
        nv = self.nv
        if nv:
            try:
                for i in range(nv.nvmlDeviceGetCount()):
                    h = nv.nvmlDeviceGetHandleByIndex(i)
                    mem = nv.nvmlDeviceGetMemoryInfo(h)
                    try:
                        slow = nv.nvmlDeviceGetTemperatureThreshold(h, nv.NVML_TEMPERATURE_THRESHOLD_SLOWDOWN)
                    except nv.NVMLError:
                        slow = None
                    data["gpus"].append(dict(index=i, gpu=nv.nvmlDeviceGetUtilizationRates(h).gpu,
                        gpu_c=nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU),
                        vram=round(100 * mem.used / mem.total, 1), slowdown_c=slow))
            except nv.NVMLError:
                pass
        return data


class Monitor:
    def __init__(self):
        self.previous = {}
        self.last = None
        self.starts = deque()
        self.since = {}
        self.cooldown = {}
        self.alerts = set()
        self.history = deque(maxlen=301)

    def sustained(self, key, condition, now, duration):
        if not condition:
            self.since.pop(key, None)
            return False
        return now - self.since.setdefault(key, now) >= duration

    def sample(self, config, now, rows, cpu, ram, sensors, owners):
        gap = now - self.last if self.last is not None else 0
        if gap <= 0 or gap > config.interval * 3:
            self.since.clear()
            self.previous.clear()
            self.starts.clear()
        self.last = now
        self.cooldown = {k: v for k, v in self.cooldown.items() if now < v}
        roots = set()
        warnings = []
        for worker in owners:
            pid = worker["pid"]
            if not same_birth(rows.get(pid), worker):
                continue
            roots.add(pid)
            if time.time() - worker["at"] > 90:
                warnings.append("stale_worker")
            if worker["role"].startswith("local") and config.level >= 3:
                parent = worker.get("launcher")
                if (parent and not same_birth(rows.get(parent["pid"]), parent)
                        and now - worker["started"] > 60 and pid not in self.cooldown):
                    # The event only asks this bridge to exit. No PID-based kill.
                    rt.signal("worker", pid)
                    self.cooldown[pid] = now + 600
                    rt.audit("abandoned_cleanup", child=pid, reason="stdio_launcher_gone")
        new = 0
        active = set()
        for pid, row in rows.items():
            key = (pid, row["born"])
            active.add(key)
            before = self.previous.get(pid)
            row["cpu"] = 0.
            if before and before["born"] == row["born"] and gap > 0:
                row["cpu"] = round(max(0, (row["ticks"] - before["ticks"]) / 1e5 / gap / psutil.cpu_count()), 2)
            elif self.previous:
                new += 1
            parent = rows.get(row["parent"])
            if parent and parent["born"] > row["born"]:
                row["parent"] = 0
            cursor = pid
            for _ in range(32):
                if cursor in roots or cursor not in rows:
                    break
                cursor = rows[cursor]["parent"]
            row["bridge"] = cursor in roots
        self.since = {k: v for k, v in self.since.items() if isinstance(k, str) or k in active}
        self.starts.append((now, new))
        while self.starts[0][0] <= now - 60:
            self.starts.popleft()
        starts = sum(x[1] for x in self.starts)
        self.previous = rows
        overload = self.sustained("cpu", cpu >= config.cpu, now, config.duration)
        if overload:
            warnings.append("sustained_cpu")
        if ram >= config.ram:
            warnings.append("ram")
        if starts >= config.starts_per_minute:
            warnings.append("process_creation")
        if len(rows) >= config.process_count:
            warnings.append("process_count")
        if config.cpu_c and (sensors["cpu_c"] or 0) >= config.cpu_c:
            warnings.append("cpu_temperature")
        for g in sensors["gpus"]:
            threshold = config.gpu_c or g["slowdown_c"]
            if threshold and g["gpu_c"] >= threshold:
                warnings.append("gpu_temperature")
            if g["vram"] >= config.vram:
                warnings.append("gpu_memory")
            if self.sustained(f"gpu{g['index']}", g["gpu"] >= config.gpu, now, config.duration):
                warnings.append("gpu_utilization")
        ordered = sorted(rows.values(), key=lambda r: (r["cpu"], r["mb"]), reverse=True)
        nodes = [p for p in ordered if p["name"].lower() == "node.exe"]
        paths = {Path(path).resolve() for path in config.node_paths}
        attempts = 0
        for row in nodes:
            key = (row["pid"], row["born"])
            if not self.sustained(key, row["cpu"] * psutil.cpu_count() >= 85, now, config.duration):
                continue
            warnings.append("sustained_node_core")
            if not (config.level == 4 and overload and paths and key not in self.cooldown and attempts < 2):
                continue
            self.cooldown[key] = now + 600
            attempts += 1
            try:
                if idle_loop(row, paths):
                    rt.audit("intervention", action="idle_priority", child=row["pid"],
                             reason="authorized_empty_loop_sustained_cpu")
            except Exception as exc:
                rt.audit("intervention_failed", child=row["pid"], error=type(exc).__name__)
        alerts = set(warnings)
        for reason in alerts - self.alerts:
            rt.audit("warning", reason=reason, cpu=cpu, ram=ram, starts=starts)
            if config.level >= 2:
                try:
                    import win32evtlogutil
                    win32evtlogutil.ReportEvent("PC MCP Bridge", 1, eventType=2, strings=[reason])
                except Exception as exc:
                    rt.audit("alert_failed", error=type(exc).__name__)
        self.alerts = alerts
        summary = dict(at=round(time.time(), 2), cpu=cpu, ram=ram, count=len(rows), starts_per_minute=starts,
                       cpu_seconds=int(now - self.since.get("cpu", now)), nodes=len(nodes),
                       bridge_processes=sum(p["bridge"] for p in ordered), warnings=sorted(alerts), **sensors)
        self.history.append(dict(summary, busiest=[{k: p[k] for k in ("pid", "parent", "name", "cpu", "bridge")}
                                                    for p in ordered[:3]]))
        parents = Counter(p["parent"] for p in nodes)
        return dict(summary, top=ordered[:10], node_parents=parents.most_common(12), processes=ordered)


def main():
    stop = rt.event_handle("watchdog", 0)
    settings = Settings()
    sensors = Sensors()
    threading.Thread(target=sensors.temperatures, daemon=True).start()
    monitor = Monitor()
    rt.audit("watchdog_start")
    psutil.cpu_percent()
    while not rt.signalled(stop):
        config = settings.get().watch
        try:
            sample = monitor.sample(config, time.monotonic(), processes(), psutil.cpu_percent(),
                                    psutil.virtual_memory().percent, sensors.sample(), list(workers()))
            rt.save(rt.STATE / "sample.json", sample)
            rt.save(rt.STATE / "history.json", list(monitor.history))
        except Exception as exc:
            rt.audit("sample_error", error=type(exc).__name__)
        win32event.WaitForSingleObject(stop, config.interval * 1000)
    rt.audit("watchdog_stop")


if __name__ == "__main__":
    with rt.exclusive("watchdog-worker"):
        main()
